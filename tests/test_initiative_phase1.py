"""Crew initiative phase 1 (#337): records, store, manifest block, capacity."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from minions.initiative import capacity as cap_mod
from minions.initiative.capacity import CapacityInputs, assess, gather
from minions.initiative.models import (
    Evidence,
    InitiativeError,
    InitiativeItem,
    InitiativePause,
    signature_for,
)
from minions.initiative.store import COOL_OFF_DAYS, InitiativeStore
from minions.models.manifest import Manifest

REPO_ROOT = Path(__file__).resolve().parents[1]
T0 = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)
TENANT = "11111111-1111-1111-1111-111111111111"
OTHER = "22222222-2222-2222-2222-222222222222"


def _manifest(**over: object) -> Manifest:
    raw: dict[str, object] = {
        "name": "demo-app",
        "description": "a demo",
        "source": {"kind": "github", "repo": "acme/demo-app"},
        "weekly_budget_usd": 5,
        "monthly_budget_usd": 20,
        "owner": "owner@example.test",
        "tenant_id": TENANT,
    }
    raw.update(over)
    return Manifest.model_validate(raw)


def _item(**over: object) -> InitiativeItem:
    base: dict[str, object] = {
        "tenant_id": TENANT,
        "project": "demo-app",
        "signature": "sig-1",
        "source": "health",
        "kind": "bug",
        "tier": "auto",
        "score": 0.8,
        "title": "Add the missing /health route",
        "proposer_role": "manager",
        "delegate_role": "engineer",
        "evidence": [Evidence(id="e1", kind="sample", ref="4894")],
        "created_at": T0,
    }
    base.update(over)
    return InitiativeItem.model_validate(base)


# ---- records ---------------------------------------------------------------


def test_signature_is_stable_and_ignores_cosmetic_differences() -> None:
    a = signature_for("health", "demo-app", "/health", "404")
    assert a == signature_for("health", "demo-app", " /HEALTH ", "404")
    assert a != signature_for("health", "demo-app", "/health", "500")
    assert a != signature_for("health", "other-app", "/health", "404")
    assert len(a) == 24


# ---- JSON store --------------------------------------------------------------


@pytest.fixture
def store(tmp_path: Path) -> InitiativeStore:
    return InitiativeStore(tmp_path / "initiative.json")


def test_an_open_signature_is_held_until_the_item_ends(store: InitiativeStore) -> None:
    first = store.save(_item())
    with pytest.raises(InitiativeError):
        store.save(_item())
    # Another tenant, or a dropped record, doesn't collide.
    store.save(_item(tenant_id=OTHER))
    store.save(_item(state="dropped", reason="ungrounded"))
    store.update(first.id, state="merged", pr_url="https://example.test/pr/1", now=T0)
    store.save(_item())  # free again once the first one ended
    assert store.open_signatures(TENANT, "demo-app") == {"sig-1"}


def test_terminal_states_stamp_resolved_at_and_keep_earlier_fields(
    store: InitiativeStore,
) -> None:
    item = store.save(_item())
    started = store.update(item.id, state="pr_open", pr_url="https://example.test/pr/7")
    assert started is not None and started.resolved_at is None
    done = store.update(item.id, state="closed_by_owner", reason="not now", now=T0)
    assert done is not None
    assert done.resolved_at == T0
    assert done.pr_url == "https://example.test/pr/7"
    assert done.reason == "not now"
    assert store.update(uuid4(), state="merged") is None


def test_declined_signatures_cool_off_for_thirty_days(store: InitiativeStore) -> None:
    recent = store.save(_item(signature="recent"))
    old = store.save(_item(signature="old"))
    merged = store.save(_item(signature="merged"))
    store.update(recent.id, state="closed_by_owner", now=T0 - timedelta(days=2))
    store.update(old.id, state="closed_by_owner", now=T0 - timedelta(days=COOL_OFF_DAYS + 1))
    store.update(merged.id, state="merged", now=T0)
    assert store.cooled_signatures(TENANT, "demo-app", now=T0) == {"recent"}


def test_counts_for_caps_and_in_flight(store: InitiativeStore) -> None:
    store.save(_item(signature="a", state="started"))
    store.save(_item(signature="b", state="pr_open"))
    store.save(_item(signature="c"))
    store.save(_item(signature="d", state="dropped"))
    store.save(_item(signature="e", state="deferred"))
    store.save(_item(signature="f", created_at=T0 - timedelta(days=8)))
    store.save(_item(signature="g", project="other-app"))
    assert store.count_in_flight(TENANT, "demo-app") == 2
    week_ago = T0 - timedelta(days=7)
    # Dropped and deferred records never count against a cap.
    assert store.count_filed_since(TENANT, week_ago, project="demo-app") == 3
    assert store.count_filed_since(TENANT, week_ago) == 4
    assert store.count_filed_since(OTHER, week_ago) == 0


def test_recent_outcomes_newest_first(store: InitiativeStore) -> None:
    for n, state in enumerate(["merged", "closed_by_owner", "reverted", "proposed"]):
        it = store.save(_item(signature=f"s{n}"))
        if state != "proposed":
            store.update(it.id, state=state, now=T0 + timedelta(hours=n))  # type: ignore[arg-type]
    got = store.recent_outcomes(TENANT, "demo-app")
    assert [i.state for i in got] == ["reverted", "closed_by_owner", "merged"]


def test_pause_and_resume_per_tenant_and_project(store: InitiativeStore) -> None:
    store.save(_item())
    store.pause(InitiativePause(tenant_id=TENANT, project="demo-app", reason="reverted PR 9"))
    store.pause(InitiativePause(tenant_id=TENANT, project="demo-app", reason="again"))
    paused = store.paused(TENANT, "demo-app")
    assert paused is not None and paused.reason == "again"
    assert store.paused(OTHER, "demo-app") is None
    assert store.resume(TENANT, "demo-app") is True
    assert store.resume(TENANT, "demo-app") is False
    assert store.paused(TENANT, "demo-app") is None
    assert store.open_signatures(TENANT, "demo-app") == {"sig-1"}  # items untouched


# ---- manifest ----------------------------------------------------------------


def test_manifest_initiative_defaults_and_overrides() -> None:
    m = _manifest()
    assert m.initiative.enabled is True
    assert (m.initiative.max_in_flight, m.initiative.ready_floor) == (1, 2)
    assert m.initiative.max_filed_per_week == 3
    assert m.initiative.default_yes_hours == 72
    m2 = _manifest(initiative={"enabled": False, "max_in_flight": 2})
    assert m2.initiative.enabled is False and m2.initiative.max_in_flight == 2
    with pytest.raises(ValueError, match="default_yes_hours"):
        _manifest(initiative={"default_yes_hours": 1})


# ---- capacity: the verdict -----------------------------------------------------


def test_a_free_project_has_capacity() -> None:
    c = assess("demo-app", CapacityInputs())
    assert c.has_capacity and c.reasons == ()
    assert c.summary().startswith("free:")


def test_every_reason_is_reported_not_just_the_first() -> None:
    c = assess(
        "demo-app",
        CapacityInputs(
            enabled=False,
            paused_reason="reverted PR 9",
            war_room_outcome="checkout works",
            budget_state="warn",
            in_flight=1,
            ready_unclaimed=2,
            open_prs=5,
            unreadable=("tasks",),
        ),
    )
    assert not c.has_capacity
    assert c.reasons == (
        "initiative is off",
        "paused: reverted PR 9",
        "war room live: checkout works",
        "budget warn",
        "1 in flight (cap 1)",
        "2 ready item(s) waiting (floor 2)",
        "5 open PRs (cap 5)",
        "could not read tasks",
    )


def test_max_in_flight_zero_means_never() -> None:
    assert not assess("p", CapacityInputs(max_in_flight=0)).has_capacity


# ---- capacity: reading the stores ----------------------------------------------


class _Tasks:
    def __init__(self, tasks: list[SimpleNamespace]) -> None:
        self.tasks = tasks

    def list_by_project(self, project: str) -> list[SimpleNamespace]:
        return [t for t in self.tasks if t.project == project]


class _Decisions:
    def __init__(self, tenants: dict[str, str]) -> None:
        self.tenants = tenants

    def get(self, decision_id: str) -> SimpleNamespace | None:
        t = self.tenants.get(decision_id)
        return SimpleNamespace(tenant_id=t) if t else None


class _Rooms:
    def __init__(self, project: str | None) -> None:
        self.project = project

    def live(self, tenant_id: str, now: datetime | None = None) -> SimpleNamespace | None:
        if self.project is None:
            return None
        return SimpleNamespace(project=self.project, outcome="checkout works")


def _task(decision: str, status: str) -> SimpleNamespace:
    return SimpleNamespace(project="demo-app", decision_id=decision, status=status)


def _gather(store: InitiativeStore, **kw: object) -> cap_mod.Capacity:
    args: dict[str, object] = {
        "initiative_store": store,
        "war_room_store": _Rooms(None),
        "budget_state": lambda m: "ok",
    }
    args.update(kw)
    manifest = args.pop("manifest", _manifest())
    return gather(manifest, **args)  # type: ignore[arg-type]


def test_gather_free_project(store: InitiativeStore) -> None:
    assert _gather(store).has_capacity


def test_gather_counts_only_this_tenants_tasks(store: InitiativeStore) -> None:
    tasks = _Tasks(
        [_task("mine", "in_progress"), _task("theirs", "in_progress"), _task("theirs", "queued")]
    )
    decisions = _Decisions({"mine": TENANT, "theirs": OTHER})
    c = _gather(store, task_store=tasks, decision_store=decisions)
    assert c.inputs.in_flight == 1 and c.inputs.ready_unclaimed == 0
    assert c.reasons == ("1 in flight (cap 1)",)


def test_gather_without_decisions_ignores_name_matched_tasks_for_tenants(
    store: InitiativeStore,
) -> None:
    tasks = _Tasks([_task("x", "in_progress")])
    assert _gather(store, task_store=tasks).has_capacity


def test_gather_adds_initiative_items_in_flight(store: InitiativeStore) -> None:
    store.save(_item(state="pr_open"))
    c = _gather(store)
    assert c.reasons == ("1 in flight (cap 1)",)


def test_gather_respects_pause_war_room_and_budget(store: InitiativeStore) -> None:
    store.pause(InitiativePause(tenant_id=TENANT, project="demo-app", reason="revert"))
    c = _gather(store, war_room_store=_Rooms("demo-app"), budget_state=lambda m: "breach")
    assert c.reasons == ("paused: revert", "war room live: checkout works", "budget breach")


def test_kill_switch_and_manifest_switch(
    store: InitiativeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_INITIATIVE", "off")
    assert _gather(store).reasons == ("initiative is off",)
    monkeypatch.delenv("MINIONS_INITIATIVE")
    off = _gather(store, manifest=_manifest(initiative={"enabled": False}))
    assert off.reasons == ("initiative is off",)


def test_an_unreadable_store_refuses_capacity(store: InitiativeStore) -> None:
    class _Broken:
        def list_by_project(self, project: str) -> list[object]:
            raise RuntimeError("db down")

    def _budget(m: Manifest) -> str:
        raise RuntimeError("cost log down")

    c = _gather(store, task_store=_Broken(), budget_state=_budget)
    assert not c.has_capacity
    assert "could not read tasks" in c.reasons
    assert "could not read budget" in c.reasons


def test_founder_project_needs_a_tenant_to_file_under(
    store: InitiativeStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MINIONS_FOUNDER_TENANT_ID", raising=False)
    c = _gather(store, manifest=_manifest(tenant_id=None))
    assert not c.has_capacity and "no tenant" in c.reasons[0]
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", TENANT)
    tasks = _Tasks([_task("x", "queued"), _task("y", "queued")])
    founder = _gather(store, manifest=_manifest(tenant_id=None), task_store=tasks)
    # A founder project (no tenant on the manifest) counts its tasks by name.
    assert founder.reasons == ("2 ready item(s) waiting (floor 2)",)


def test_open_prs_use_the_flow_control_count(store: InitiativeStore) -> None:
    runs = SimpleNamespace(
        list_all=lambda: [
            SimpleNamespace(project="demo-app", tenant_id=TENANT, pr_number=n, pr_state="open")
            for n in range(5)
        ]
    )
    c = _gather(store, engineer_runs_store=runs)
    assert c.reasons == ("5 open PRs (cap 5)",)


# ---- migration and Postgres store ----------------------------------------------


def test_migration_holds_one_open_signature_and_is_tenant_isolated() -> None:
    sql = (REPO_ROOT / "src/minions/db/migrations/0040_initiative.sql").read_text()
    assert "CREATE TABLE IF NOT EXISTS initiative_items" in sql
    assert "CREATE TABLE IF NOT EXISTS initiative_pauses" in sql
    assert "WHERE state IN ('proposed', 'started', 'pr_open')" in sql
    assert sql.count("FORCE ROW LEVEL SECURITY") == 2
    assert "tenant_isolation" in sql


def test_postgres_reads_are_tenant_scoped() -> None:
    src = (REPO_ROOT / "src/minions/initiative/store_postgres.py").read_text()
    for query in ("open_signatures", "cooled_signatures", "count_in_flight", "recent_outcomes"):
        body = src.split(f"def {query}", 1)[1].split("\n    def ", 1)[0]
        assert "tenant_id = %s" in body, query


def test_web_tenant_scoping_guard_knows_the_new_tables() -> None:
    guard = (REPO_ROOT / "web/scripts/check-tenant-scoping.mjs").read_text()
    assert '"initiative_items"' in guard and '"initiative_pauses"' in guard


# ---- CLI -------------------------------------------------------------------------


def test_cli_capacity_reports_each_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from typer.testing import CliRunner

    import minions.__main__ as cli

    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    monkeypatch.setattr(cli, "load_active_manifests", lambda _d: {"demo-app": _manifest()})
    monkeypatch.setattr(cli, "TASKS_PATH", tmp_path / "tasks.json")
    monkeypatch.setattr(cli, "DECISION_STORE_PATH", tmp_path / "decisions.json")
    monkeypatch.setattr(cli, "ENGINEER_RUNS_PATH", tmp_path / "runs.json")
    monkeypatch.setattr(
        "minions.initiative.store_factory.make_initiative_store",
        lambda: InitiativeStore(tmp_path / "initiative.json"),
    )
    monkeypatch.setattr("minions.budget.evaluate", lambda m: SimpleNamespace(state="ok"))
    monkeypatch.setattr("minions.war_room.store_factory.make_war_room_store", lambda: _Rooms(None))
    result = CliRunner().invoke(cli.app, ["initiative", "capacity"])
    assert result.exit_code == 0, result.output
    assert "demo-app" in result.output and "free:" in result.output
