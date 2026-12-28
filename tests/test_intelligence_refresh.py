"""company-knowledge K-1/K-2: the refresh function.

Each test names the scenario it covers in
openspec/changes/company-knowledge-sprint-contract/specs/company-knowledge/spec.md.
"""

from __future__ import annotations

import subprocess
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.intelligence.collect import GitHubInputs, GitSnapshot, OwnerInputs
from minions.intelligence.query import pin, query
from minions.intelligence.refresh import (
    SWITCH,
    gather_github,
    gather_owner,
    input_fingerprint,
    refresh,
)
from minions.intelligence.store import IntelligenceStore
from minions.startup.identity import ProjectRef

AT = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
T2 = "22042ccc-806e-4a95-97d8-cc3339d23023"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
REF = ProjectRef(tenant_id=T, project_id=P, name="go-tally", generation=1)

GO_REPO = {
    "README.md": "# go-tally\n\nSplit a bill between friends.\n",
    "go.mod": "module github.com/x/go-tally\n\ngo 1.22\n",
    "main.go": "package main\n",
    "tally/split_test.go": "package tally\n",
    ".github/workflows/ci.yml": "on: push\n",
}


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def repo(tmp_path: Path, files: dict[str, str]) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t")
    _git(root, "config", "user.name", "T")
    return root, commit(root, files)


def commit(root: Path, files: dict[str, str]) -> str:
    for path, text in files.items():
        p = root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    _git(root, "add", "-A")
    _git(root, "commit", "-qm", "change")
    return _git(root, "rev-parse", "HEAD")


def gh(sha: str, *, revision: str = "gh@09:00", checks: bool = True) -> GitHubInputs:
    return GitHubInputs(
        check_runs=(
            [{"name": "ci", "head_sha": sha, "status": "completed", "conclusion": "success"}]
            if checks
            else None
        ),
        deployments=[],
        open_issues=[{"number": 3}],
        open_prs=[],
        revision=revision,
    )


OWNER = OwnerInputs(goals=["ship v1"], roster={"po": "Sidd"}, revision="d1")


@pytest.fixture(autouse=True)
def _switch_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SWITCH, raising=False)


def run(store: Any, root: Path, sha: str, **kw: Any) -> Any:
    ref = kw.pop("ref", REF)
    base: dict[str, Any] = {
        "snapshot": GitSnapshot(root, sha), "github": gh(sha), "owner": OWNER,
        "reason": "manual", "now": AT,
    }  # fmt: skip
    base.update(kw)
    return refresh(store, ref, **base)


def test_first_refresh_writes_and_promotes_v1(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    r = run(store, root, sha)
    assert (r.outcome, r.version, r.disposition) == ("written", 1, "verified")
    cur = store.current(T, P, 1)
    assert cur is not None and cur.baseline_id == r.baseline_id
    got = store.get_version(r.baseline_id)
    assert got is not None
    b, facts, scores = got
    assert b.repo_sha == sha and b.rubric_version and facts and scores


def test_nothing_changed_writes_nothing_even_a_day_later(tmp_path: Path) -> None:
    """Scenario: Nothing changed since the last version."""
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    first = run(store, root, sha)
    again = run(store, root, sha, now=AT + timedelta(days=1), github=gh(sha, revision="gh@next"))
    assert again.outcome == "unchanged" and again.version == 1
    cur = store.current(T, P, 1)
    assert cur is not None and cur.baseline_id == first.baseline_id


def test_a_merge_writes_the_next_version(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    run(store, root, sha)
    sha2 = commit(root, {"tally/split.go": "package tally\n"})
    r = run(store, root, sha2, github=gh(sha2), reason="merge")
    assert (r.outcome, r.version, r.previous_version) == ("written", 2, 1)
    b = store.get_version(r.baseline_id)
    assert b is not None and b[0].repo_sha == sha2


def test_an_unreadable_source_is_a_gap_not_absent(tmp_path: Path) -> None:
    """Scenario: A source cannot be read."""
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    r = run(store, root, sha, github=gh(sha, checks=False))
    assert r.outcome == "written" and r.disposition == "partial"
    assert any("check runs" in g for g in r.gaps)
    got = store.get_version(r.baseline_id)
    assert got is not None
    subjects = {(f.domain, f.subject) for f in got[1]}
    assert ("devops", "checks_on_revision") not in subjects


def test_nothing_readable_is_never_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.intelligence import refresh as mod
    from minions.intelligence.collect import DOMAINS
    from minions.intelligence.versioning import DomainRead

    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    monkeypatch.setattr(
        mod, "collect_all", lambda *a: [DomainRead(d, False, gap=f"{d} unread") for d in DOMAINS]
    )
    r = run(store, root, sha)
    assert r.outcome == "failed" and r.baseline_id is None
    assert store.current(T, P, 1) is None


def test_switched_off_does_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scenario: Refresh is switched off."""
    monkeypatch.setenv(SWITCH, " OFF ")
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    r = run(store, root, sha)
    assert r.outcome == "skipped" and SWITCH in r.reason
    assert store.current(T, P, 1) is None


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    r = run(store, root, sha, dry_run=True)
    assert r.outcome == "would_write" and r.version == 1
    assert store.current(T, P, 1) is None
    assert not (tmp_path / "i.json").exists()


def test_two_refreshes_race_one_wins(tmp_path: Path) -> None:
    """Scenario: Two refreshes race. Both read v1 as current; the second to
    write loses cleanly and the winner stays current."""
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    run(store, root, sha)
    sha2 = commit(root, {"a.go": "package main\n"})

    gate = threading.Barrier(2)
    real_current = store.current

    def slow_current(*a: Any) -> Any:
        got = real_current(*a)
        gate.wait(timeout=5)  # both read v1 before either writes
        return got

    store.current = slow_current  # type: ignore[method-assign]
    out: list[Any] = []
    threads = [
        threading.Thread(target=lambda: out.append(run(store, root, sha2, reason="merge")))
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    store.current = real_current  # type: ignore[method-assign]
    assert sorted(r.outcome for r in out) == ["lost_race", "written"]
    winner = next(r for r in out if r.outcome == "written")
    cur = store.current(T, P, 1)
    assert cur is not None and (cur.baseline_id, cur.version) == (winner.baseline_id, 2)


class _Conn:
    def __init__(self) -> None:
        self.rolled_back = False

    def rollback(self) -> None:
        self.rolled_back = True


def test_a_lost_promotion_rolls_back_its_insert(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    conn = _Conn()

    @contextmanager
    def tx() -> Iterator[_Conn]:
        yield conn

    store.promote = lambda *a, **k: False  # type: ignore[method-assign]
    r = run(store, root, sha, transaction=tx)
    assert r.outcome == "lost_race" and conn.rolled_back


def test_a_legacy_project_keeps_its_identity(tmp_path: Path) -> None:
    """Scenario: A legacy project. The ref is unchanged and no starting
    snapshot is written (weekly planning owns that)."""
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    legacy = ProjectRef(tenant_id=T, project_id=P, name="go-tally", generation=1)
    r = run(store, root, sha, ref=legacy)
    assert r.outcome == "written"
    assert legacy.startup_mode == "legacy" and not legacy.enrolled
    got = store.get_version(r.baseline_id)
    assert got is not None and got[0].snapshot_project is None


def test_another_tenant_never_reads_this_baseline(tmp_path: Path) -> None:
    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    r = run(store, root, sha)
    assert pin(store, tenant_id=T2, project_id=P, generation=1) is None
    assert query(store, tenant_id=T2, project_id=P, baseline_id=r.baseline_id, role="po") is None
    mine = query(store, tenant_id=T, project_id=P, baseline_id=r.baseline_id, role="po")
    assert mine is not None and mine.items


def test_fingerprint_ignores_read_times_only(tmp_path: Path) -> None:
    from minions.intelligence.collect import collect_all

    root, sha = repo(tmp_path, GO_REPO)
    snap = GitSnapshot(root, sha)
    a = input_fingerprint(collect_all(snap, gh(sha), OWNER, AT), 1)
    b = input_fingerprint(collect_all(snap, gh(sha, revision="later"), OWNER, AT + timedelta(1)), 1)
    c = input_fingerprint(collect_all(snap, gh(sha, checks=False), OWNER, AT), 1)
    assert a == b and a != c
    assert a != input_fingerprint(collect_all(snap, gh(sha), OWNER, AT), 2)


# ---- live inputs ---------------------------------------------------------------------


class _Issue:
    def __init__(self, n: int) -> None:
        self.number = n


class _Client:
    def __init__(self, *, deny: tuple[str, ...] = ()) -> None:
        self.deny = deny

    def _maybe(self, name: str) -> None:
        if name in self.deny:
            raise RuntimeError("403")

    def list_commit_check_runs(self, sha: str) -> list[dict[str, Any]]:
        self._maybe("checks")
        return [{"name": "ci", "status": "completed", "conclusion": "success"}]

    def latest_production_deployment(self) -> Any:
        self._maybe("deployments")
        return ("https://x", "t", "abc")

    def list_open_issues(self) -> list[_Issue]:
        self._maybe("issues")
        return [_Issue(4)]

    def list_open_pull_requests(self) -> list[dict[str, Any]]:
        self._maybe("prs")
        return [{"number": 9, "title": "secret claims"}]


def test_gather_github_records_each_failed_read_as_a_gap() -> None:
    got = gather_github(_Client(deny=("deployments",)), "abc", at=AT)
    assert got.check_runs == [
        {"name": "ci", "status": "completed", "conclusion": "success", "head_sha": "abc"}
    ]
    assert got.deployments is None
    assert got.open_issues == [{"number": 4}]
    assert got.open_prs == [{"number": 9}]  # numbers only, never a PR's claims
    assert gather_github(None, "abc") == GitHubInputs()


def test_gather_owner_separates_unread_from_none_approved() -> None:
    assert gather_owner(direction=None, direction_read=False, roster=None).goals is None
    none = gather_owner(direction=None, direction_read=True, roster={"po": "x"})
    assert none.goals == [] and none.revision

    class _G:
        text = "ship v1"

    class _B:
        goals = [_G()]

    class _D:
        id = "d-1"
        version = 2
        body = _B()

    got = gather_owner(direction=_D(), direction_read=True, roster={"po": "x"})
    assert got.goals == ["ship v1"] and got.revision and "d-1:v2" in got.revision


# ---- the production entry point ------------------------------------------------------


def _manifest(path: Path) -> Any:
    from minions.models.manifest import Manifest

    return Manifest.model_validate(
        {
            "name": "go-tally",
            "description": "test",
            "source": {"kind": "local", "path": str(path), "default_branch": "main"},
            "weekly_budget_usd": 2.5,
            "monthly_budget_usd": 10.0,
            "owner": "owner@example.com",
            "tenant_id": T,
        }
    )


@pytest.fixture
def _no_db(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("MINIONS_DATABASE_URL", "DATABASE_URL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")


@pytest.mark.usefixtures("_no_db")
def test_refresh_for_manifest_reads_the_checkout_head(tmp_path: Path) -> None:
    from minions.intelligence.live import refresh_for_manifest

    root, sha = repo(tmp_path, GO_REPO)
    store = IntelligenceStore(tmp_path / "i.json")
    m = _manifest(root)
    r = refresh_for_manifest(
        m,
        reason="manual",
        dry_run=False,
        store=store,
        resolve=lambda _m: (REF, ""),
        working_tree=lambda _m: root,
    )
    assert r.outcome == "written"
    got = store.get_version(r.baseline_id)
    assert got is not None and got[0].repo_sha == sha
    # No GitHub client: every GitHub source is a recorded gap, not "none".
    assert any("check runs" in g for g in r.gaps)


@pytest.mark.usefixtures("_no_db")
def test_refresh_for_manifest_without_identity_is_skipped(tmp_path: Path) -> None:
    from minions.intelligence.live import refresh_for_manifest, resolve_ref

    root, _ = repo(tmp_path, GO_REPO)
    m = _manifest(root)
    ref, why = resolve_ref(m)
    assert ref is None and "no project identity" in why
    r = refresh_for_manifest(m, reason="planning", dry_run=False)
    assert r.outcome == "skipped" and "no project identity" in r.reason


@pytest.mark.usefixtures("_no_db")
def test_refresh_for_manifest_without_a_checkout_is_skipped(tmp_path: Path) -> None:
    from minions.intelligence.live import refresh_for_manifest

    def broken(_m: Any) -> Path:
        raise RuntimeError("clone failed")

    r = refresh_for_manifest(
        _manifest(tmp_path),
        reason="daily",
        dry_run=False,
        store=IntelligenceStore(tmp_path / "i.json"),
        resolve=lambda _m: (REF, ""),
        working_tree=broken,
    )
    assert r.outcome == "skipped" and "checkout unavailable" in r.reason


def test_cli_lists_refresh_and_show() -> None:
    from typer.testing import CliRunner

    from minions.__main__ import app

    out = CliRunner().invoke(app, ["intelligence", "--help"])
    assert out.exit_code == 0 and "refresh" in out.output and "show" in out.output


def test_a_postgres_race_leaves_no_orphan_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scenario: Two refreshes race, on Postgres in one transaction each."""
    import os

    db = os.environ.get("MINIONS_TEST_DATABASE_URL")
    if not db:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.db.connection import connect
    from minions.intelligence.store_postgres import PostgresIntelligenceStore
    from tests.test_intelligence_records import P as PG_P
    from tests.test_intelligence_records import T as PG_T
    from tests.test_intelligence_records import _bootstrap

    monkeypatch.setenv("MINIONS_DATABASE_URL", db)
    with psycopg.connect(db, autocommit=True) as conn:
        _bootstrap(conn)
    ref = ProjectRef(tenant_id=PG_T, project_id=PG_P, name="go-tally", generation=1)
    store = PostgresIntelligenceStore()
    root, sha = repo(tmp_path, GO_REPO)
    first = run(store, root, sha, ref=ref, transaction=connect)
    assert first.outcome == "written"
    sha2 = commit(root, {"a.go": "package main\n"})

    gate = threading.Barrier(2)
    real_current = store.current

    def slow_current(*a: Any) -> Any:
        got = real_current(*a)
        gate.wait(timeout=10)
        return got

    store.current = slow_current  # type: ignore[method-assign]
    out: list[Any] = []
    threads = [
        threading.Thread(
            target=lambda: out.append(run(store, root, sha2, ref=ref, transaction=connect))
        )
        for _ in range(2)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    store.current = real_current  # type: ignore[method-assign]
    assert sorted(r.outcome for r in out) == ["lost_race", "written"]
    with psycopg.connect(db) as conn:
        versions = conn.execute(
            "SELECT version FROM project_intelligence_baselines WHERE project_id = %s "
            "ORDER BY version",
            (PG_P,),
        ).fetchall()
    assert [v[0] for v in versions] == [1, 2]


def test_postgres_reads_string_facts_back_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A fact whose value is a JSON string ("1.22", a README line) reads back
    as that same string. Before this change the Postgres store parsed it a
    second time: a README line raised and "1.22" came back as a float."""
    import os

    db = os.environ.get("MINIONS_TEST_DATABASE_URL")
    if not db:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.db.connection import connect
    from minions.intelligence.store_postgres import PostgresIntelligenceStore
    from tests.test_intelligence_records import P as PG_P
    from tests.test_intelligence_records import T as PG_T
    from tests.test_intelligence_records import _bootstrap

    monkeypatch.setenv("MINIONS_DATABASE_URL", db)
    with psycopg.connect(db, autocommit=True) as conn:
        _bootstrap(conn)
    ref = ProjectRef(tenant_id=PG_T, project_id=PG_P, name="go-tally", generation=1)
    store = PostgresIntelligenceStore()
    root, sha = repo(tmp_path, GO_REPO)
    r = run(store, root, sha, ref=ref, transaction=connect)
    got = store.get_version(r.baseline_id)
    assert got is not None
    by = {(f.domain, f.subject): f.value for f in got[1]}
    assert by[("code", "go_version")] == "1.22"
    assert by[("product", "readme_summary")] == "Split a bill between friends."
    again = run(store, root, sha, ref=ref, transaction=connect, now=AT + timedelta(days=1))
    assert again.outcome == "unchanged"


# ---- task 2: the after-merge trigger never fails its host job -----------------------


def test_refresh_quietly_reports_a_written_version(tmp_path: Path) -> None:
    from minions.intelligence.live import refresh_quietly
    from minions.intelligence.refresh import RefreshResult

    def ok(*_a: Any, **_k: Any) -> RefreshResult:
        return RefreshResult("written", "merge", version=3, disposition="verified", facts=40)

    line = refresh_quietly(_manifest(tmp_path), reason="merge", run=ok)
    assert line == "knowledge wrote v3, verified, 40 facts (merge)"


def test_refresh_quietly_turns_any_error_into_one_line(tmp_path: Path) -> None:
    from minions.intelligence.live import refresh_quietly

    def boom(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("clone timed out")

    line = refresh_quietly(_manifest(tmp_path), reason="merge", run=boom)
    assert line.startswith("knowledge refresh failed: RuntimeError: clone timed out")


@pytest.mark.usefixtures("_no_db")
def test_refresh_quietly_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from minions.intelligence.live import refresh_quietly

    monkeypatch.setenv(SWITCH, "off")
    assert "skipped" in refresh_quietly(_manifest(tmp_path), reason="merge")
