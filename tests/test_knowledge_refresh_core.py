"""Company knowledge task 1 (cohort, switch and refresh core), spec #753 rev 3.

The negative fixtures named in tasks.md for this task, against the JSON
backend and fake sources (no network, no model).
"""

from __future__ import annotations

import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.intelligence import cohort
from minions.intelligence.collect import GitHubInputs, GitSnapshot, OwnerInputs, collect_devops
from minions.intelligence.fingerprint import evidence_fingerprint, roster_hash
from minions.intelligence.model import Baseline
from minions.intelligence.refresh import NoAccess, SourceInputs, refresh
from minions.intelligence.store import IntegrityError, IntelligenceStore
from minions.intelligence.versioning import DomainRead, FactDraft
from minions.startup.identity import ProjectRef

T = "11111111-1111-4111-8111-111111111111"
P = "22222222-2222-4222-8222-222222222222"
ON = {cohort.COHORT: f"{T}:{P}"}
T0 = datetime(2026, 12, 29, 1, 0, tzinfo=UTC)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / "README.md").write_text("# Demo\n\nA demo project.\n")
    (root / "app.py").write_text("print('hi')\n")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root, _git(root, "rev-parse", "HEAD")


class _Source:
    def __init__(self, root: Path, sha: str, **kw: Any) -> None:
        self.root, self.sha = root, sha
        self.issues = kw.get("issues", [{"number": 3}])
        self.roster = kw.get("roster", {"engineer": "engineer"})
        self.direction = kw.get("direction", "d1:v1")
        self.verdict = kw.get("verdict", "ok")
        self.on_inputs = kw.get("on_inputs")
        self.reads = 0

    repo = "o/r"

    def head(self, fence: Any) -> str | None:
        fence.check()
        return self.sha

    def inputs(self, sha: str, fence: Any) -> SourceInputs:
        fence.check()
        self.reads += 1
        if self.on_inputs:
            self.on_inputs()
        return SourceInputs(
            snapshot=GitSnapshot(self.root, sha),
            github=GitHubInputs(
                check_runs=[
                    {"name": "ci", "status": "completed", "conclusion": "success", "head_sha": sha}
                ],
                deployments=[],
                open_issues=self.issues,
                open_prs=[],
                revision="read-at-x",
            ),  # fmt: skip
            owner=OwnerInputs(goals=["ship"], roster=self.roster, revision=self.direction),
            direction_revision=self.direction,
            roster_digest=roster_hash(self.roster),
        )

    def reverify(self, sha: str, roster: str | None, direction: str | None, fence: Any) -> str:
        return str(self.verdict)


class _Clock:
    def __init__(self) -> None:
        self.t = T0

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=1)
        return self.t


def _ref(**kw: Any) -> ProjectRef:
    return ProjectRef(tenant_id=T, project_id=P, name="demo", **kw)


def _run(store: IntelligenceStore, src: Any, *, env: dict[str, str] | None = ON, **kw: Any) -> Any:
    return refresh(
        kw.pop("ref", _ref()),
        reason="manual",
        store=store,  # type: ignore[arg-type]
        source_for=lambda _r, _f: src,
        recheck=kw.pop("recheck", lambda _c: None),
        now=kw.pop("now", _Clock()),
        env=env,
        **kw,
    )


# ---- K-0 cohort and switch -----------------------------------------------------------


@pytest.mark.parametrize(
    "env",
    [
        {},
        {cohort.COHORT: ""},
        {cohort.COHORT: "not-a-key"},
        {cohort.COHORT: f"{T}:{P},broken"},  # never partly applied
        {cohort.COHORT: "*"},
    ],
)
def test_unset_empty_or_malformed_cohort_enables_nothing(env: dict[str, str]) -> None:
    assert cohort.enabled(T, P, env)[0] is False


def test_the_kill_switch_stops_a_cohort_project() -> None:
    assert cohort.enabled(T, P, ON)[0] is True
    assert cohort.enabled(T, P, {**ON, cohort.SWITCH: "off"})[0] is False


def test_a_malformed_switch_fails_closed_and_is_reported() -> None:
    on, why = cohort.enabled(T, P, {**ON, cohort.SWITCH: "maybe"})
    assert on is False and "treated as off" in why


def test_a_disabled_project_reads_nothing(tmp_path: Path, repo: tuple[Path, str]) -> None:
    src = _Source(*repo)
    out = _run(IntelligenceStore(tmp_path / "i.json"), src, env={})
    assert (out.outcome, out.reason_code, src.reads) == ("skipped", "disabled", 0)


# ---- the write path ------------------------------------------------------------------


def test_a_refresh_writes_then_unchanged_content_writes_nothing(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    first = _run(store, _Source(*repo))
    assert first.outcome == "written" and first.version == 1
    again = _run(store, _Source(*repo))
    assert again.outcome == "unchanged"
    assert store.current(T, P, 1).version == 1  # type: ignore[union-attr]
    outcomes = [r.outcome for r in store.refresh_receipts(T, P, 1)]
    assert outcomes == ["written", "unchanged"]


def test_two_refreshes_racing_one_is_in_flight(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    store.claim_refresh(tenant_id=T, project_id=P, generation=1, reason="other",
                        lease_seconds=900, now=T0 + timedelta(seconds=1))  # fmt: skip
    src = _Source(*repo)
    out = _run(store, src)
    assert (out.outcome, out.reason_code, src.reads) == ("skipped", "in_flight", 0)


def test_lease_expiry_takeover_fences_the_old_worker(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")

    def takeover() -> None:
        # The first worker's lease expires and a second claims a higher epoch.
        store.claim_refresh(tenant_id=T, project_id=P, generation=1, reason="takeover",
                            lease_seconds=900, now=T0 + timedelta(hours=2))  # fmt: skip

    clock = _Clock()
    src = _Source(*repo, on_inputs=takeover)
    out = _run(store, src, now=clock, lease_seconds=60)
    clock.t = T0 + timedelta(hours=2, seconds=5)
    assert out.outcome == "superseded" and out.reason_code == "lease_lost"
    assert store.current(T, P, 1) is None  # no newer baseline, and nothing committed


def test_a_delayed_worker_never_regresses_a_newer_current(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    root, sha = repo

    def newer() -> None:
        b = Baseline(tenant_id=T, project_id=P, generation=1, version=1,
                     input_fingerprint="newer", disposition="partial")  # fmt: skip
        store.insert_version(b)
        store.promote(b, expected_baseline_id=None)

    out = _run(store, _Source(root, sha, on_inputs=newer))
    assert out.outcome == "superseded" and out.reason_code == "newer_version"
    assert store.current(T, P, 1).input_fingerprint == "newer"  # type: ignore[union-attr]


def test_an_interrupted_unpromoted_version_never_blocks_the_next(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    orphan = Baseline(tenant_id=T, project_id=P, generation=1, version=1,
                      input_fingerprint="orphan", disposition="partial")  # fmt: skip
    store.insert_version(orphan)  # inserted, never promoted
    out = _run(store, _Source(*repo))
    assert out.outcome == "written" and out.version == 2


def test_a_generation_bump_mid_refresh_fails_closed(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    out = _run(store, _Source(*repo), recheck=lambda _c: "generation_changed")
    assert (out.outcome, out.reason_code) == ("failed", "generation_changed")
    assert store.current(T, P, 1) is None


@pytest.mark.parametrize(
    ("verdict", "outcome", "code"),
    [
        ("no_access", "failed", "no_access"),  # grant revoked during collection
        ("moved", "superseded", "source_moved"),  # head moved, no newer version
        ("unavailable", "failed", "unverified"),  # re-read unavailable
    ],
)
def test_the_source_is_reverified_before_commit(
    tmp_path: Path, repo: tuple[Path, str], verdict: str, outcome: str, code: str
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    out = _run(store, _Source(*repo, verdict=verdict))
    assert (out.outcome, out.reason_code) == (outcome, code)
    assert store.current(T, P, 1) is None
    assert store.refresh_receipts(T, P, 1)[-1].outcome == outcome


def test_an_integrity_error_is_failed_not_a_lost_race(
    tmp_path: Path, repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")

    def boom(*_a: Any, **_k: Any) -> Any:
        raise IntegrityError("duplicate key value violates unique constraint")

    monkeypatch.setattr(store, "commit_refresh", boom)
    out = _run(store, _Source(*repo))
    assert (out.outcome, out.reason_code) == ("failed", "storage")


def test_a_token_in_an_exception_is_never_stored(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")

    def leak() -> None:
        raise RuntimeError("clone https://x-access-token:ghs_SECRETSECRETSECRET@github.com/o/r")

    out = _run(store, _Source(*repo, on_inputs=leak))
    assert out.outcome == "failed"
    stored = (tmp_path / "i.json").read_text()
    assert "ghs_SECRETSECRETSECRET" not in stored and "ghs_SECRET" not in out.message


def test_an_enrolled_project_before_beta_is_skipped(tmp_path: Path, repo: tuple[Path, str]) -> None:
    src = _Source(*repo)
    out = _run(IntelligenceStore(tmp_path / "i.json"), src, ref=_ref(startup_mode="beta"))
    assert (out.outcome, out.reason_code, src.reads) == ("skipped", "enrolled_before_beta", 0)


def test_no_identity_is_skipped(tmp_path: Path) -> None:
    out = refresh(
        None, reason="manual", store=IntelligenceStore(tmp_path / "i.json"),  # type: ignore[arg-type]
        source_for=lambda _r, _f: None, recheck=lambda _c: None, env=ON,  # type: ignore[arg-type,return-value]
    )  # fmt: skip
    assert (out.outcome, out.reason_code) == ("skipped", "no_identity")


def test_a_dry_run_writes_nothing(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    out = _run(store, _Source(*repo), dry_run=True)
    assert out.outcome == "would_write"
    assert store.current(T, P, 1) is None and store.refresh_receipts(T, P, 1) == []


def test_no_access_from_the_source_is_skipped(tmp_path: Path) -> None:
    def no(_r: Any, _f: Any) -> Any:
        raise NoAccess("no installation grant for this tenant")

    out = refresh(
        _ref(), reason="manual", store=IntelligenceStore(tmp_path / "i.json"),  # type: ignore[arg-type]
        source_for=no, recheck=lambda _c: None, env=ON,
    )  # fmt: skip
    assert (out.outcome, out.reason_code) == ("skipped", "no_access")


# ---- authorized inputs ---------------------------------------------------------------


def _manifest(repo: str = "o/r") -> Any:
    from types import SimpleNamespace

    return SimpleNamespace(
        name="demo", tenant_id=T, source=SimpleNamespace(repo=repo, default_branch="main")
    )


def _fence(holds: Any = lambda: True) -> Any:
    from minions.intelligence.refresh import Fence

    return Fence(deadline=datetime.now(tz=UTC) + timedelta(minutes=5),
                 now=lambda: datetime.now(tz=UTC), holds=holds)  # fmt: skip


def _tenant_source(**kw: Any) -> Any:
    from types import SimpleNamespace

    from minions.intelligence.sources import TenantSource

    return TenantSource(
        kw.get("manifest", _manifest()),
        _ref(),
        kw.get("fence", _fence()),
        repo=kw.get("repo", "o/r"),
        token_for=kw.get("token_for", lambda _t, _fresh, _f: "ghs_token"),
        covers=kw.get("covers", lambda _tok, _repo, _f: True),
        client_for=kw.get("client_for", lambda _tok, repo, _f: SimpleNamespace(repo=repo)),
        manifest_now=kw.get("manifest_now", _manifest),
        roster_for=kw.get("roster_for", lambda _m: {"engineer@demo": "Alice"}),
        direction_for=lambda _t, _p: (None, True),
    )


def test_a_client_for_another_repo_is_refused(repo: tuple[Path, str]) -> None:
    from types import SimpleNamespace

    src = _tenant_source(client_for=lambda _tok, _repo, _f: SimpleNamespace(repo="other/repo"))
    src._checkout = lambda _sha, _f: repo[0]  # type: ignore[method-assign]
    with pytest.raises(NoAccess):
        src.inputs(repo[1], _fence())


def test_a_missing_grant_has_no_fallback() -> None:
    def none(_t: str, _fresh: bool, _f: Any) -> str:
        raise RuntimeError("no installation")

    with pytest.raises(NoAccess):
        _tenant_source(token_for=none)


def test_the_working_tree_is_keyed_by_tenant_project_and_generation() -> None:
    src = _tenant_source()
    assert src.tree.parts[-3:] == (T, P, "g1")


# ---- check evidence ------------------------------------------------------------------


def _checks(runs: list[dict[str, Any]], repo: tuple[Path, str]) -> Any:
    root, sha = repo
    read = collect_devops(GitSnapshot(root, sha), GitHubInputs(check_runs=runs), T0)
    return next(f for f in read.facts if f.subject == "checks_on_revision").value


def test_sha_less_runs_are_unknown_and_never_match(repo: tuple[Path, str]) -> None:
    run = {"name": "ci", "status": "completed", "conclusion": "success"}
    assert _checks([run], repo) == "unknown"


def test_runs_for_another_sha_do_not_count(repo: tuple[Path, str]) -> None:
    run = {"name": "ci", "status": "completed", "conclusion": "success", "head_sha": "f" * 40}
    assert _checks([run], repo) == "none"


def test_skipped_only_runs_are_not_a_pass(repo: tuple[Path, str]) -> None:
    sha = repo[1]
    runs = [{"name": "a", "status": "completed", "conclusion": "skipped", "head_sha": sha},
            {"name": "b", "status": "completed", "conclusion": "neutral", "head_sha": sha}]  # fmt: skip
    assert _checks(runs, repo) == "skipped_only"
    mixed = [*runs, {"name": "c", "status": "completed", "conclusion": "success", "head_sha": sha}]
    assert _checks(mixed, repo) == "partial"  # Dot: "all success" is strict
    ok = {"name": "c", "status": "completed", "conclusion": "success", "head_sha": sha}
    assert _checks([ok], repo) == "passed"
    # A success beside a run with no SHA is an incomplete inventory.
    assert _checks([ok, {"name": "d", "status": "completed", "conclusion": "success"}], repo) == (
        "unknown"
    )


def test_the_client_keeps_each_runs_head_sha() -> None:
    import httpx

    from minions.github.client import GitHubClient

    def handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"check_runs": [
            {"name": "ci", "status": "completed", "conclusion": "success", "head_sha": "abc"}]})  # fmt: skip

    gh = GitHubClient(token="t", repo="o/r", transport=httpx.MockTransport(handler))
    assert gh.list_commit_check_runs("abc")[0]["head_sha"] == "abc"


# ---- fingerprint ---------------------------------------------------------------------


def _fp(issues: list[int], roster: dict[str, str], direction: str | None) -> str:
    facts = (FactDraft("backlog", "open_issues", len(issues), "observed", "corroborated",
                       "api", "github_issues", "read-at-1", T0,
                       locator={"numbers": issues}),)  # fmt: skip
    return evidence_fingerprint(
        [DomainRead("backlog", True, facts)], analyzed_sha="a" * 40,
        direction_revision=direction, roster_digest=roster_hash(roster),
    )  # fmt: skip


def test_same_sha_with_changed_issues_roster_or_direction_changes_the_fingerprint() -> None:
    base = _fp([3], {"engineer": "e"}, "d1:v1")
    assert _fp([4], {"engineer": "e"}, "d1:v1") != base  # same count, other issue
    assert _fp([3], {"engineer": "e", "qa": "q"}, "d1:v1") != base
    assert _fp([3], {"engineer": "e"}, "d1:v2") != base
    assert _fp([3], {"engineer": "e"}, "d1:v1") == base  # read time is not content


# ---- both backends -------------------------------------------------------------------


@pytest.fixture(params=["json", "postgres"])
def both(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    if request.param == "json":
        return IntelligenceStore(tmp_path / "i.json")
    from tests.test_intelligence_records import MIGRATIONS, TEST_DB, _bootstrap

    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg

    from minions.intelligence.store_postgres import PostgresIntelligenceStore

    monkeypatch.setenv("MINIONS_DATABASE_URL", TEST_DB)
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute("DROP TABLE IF EXISTS project_intelligence_refresh_receipts CASCADE")
        _bootstrap(conn)
        sql = (MIGRATIONS / "0068_project_intelligence_refresh_receipts.sql").read_text()
        conn.execute(sql)
        conn.execute(sql)  # idempotent
    return PostgresIntelligenceStore()


def test_claims_fence_and_epochs_only_grow(both: Any) -> None:
    from tests.test_intelligence_records import P as RP
    from tests.test_intelligence_records import T as RT

    a = both.claim_refresh(tenant_id=RT, project_id=RP, generation=1, reason="a",
                           lease_seconds=60, now=T0)  # fmt: skip
    assert a is not None and a.epoch == 1
    assert both.claim_refresh(tenant_id=RT, project_id=RP, generation=1, reason="b",
                              lease_seconds=60, now=T0) is None  # fmt: skip
    later = T0 + timedelta(minutes=5)  # a's lease has expired
    b = both.claim_refresh(tenant_id=RT, project_id=RP, generation=1, reason="b",
                           lease_seconds=60, now=later)  # fmt: skip
    assert b is not None and b.epoch == 2
    assert both.claim_holds(a, later) is False and both.claim_holds(b, later) is True
    base = Baseline(tenant_id=RT, project_id=RP, generation=1, version=1,
                    input_fingerprint="fp", disposition="partial")  # fmt: skip
    out = both.commit_refresh(a, base, [], [], expected_current_id=None,
                              recheck=lambda _c: None, now=later)  # fmt: skip
    assert out[:2] == ("superseded", "lease_lost")
    out = both.commit_refresh(b, base, [], [], expected_current_id=None,
                              recheck=lambda _c: None, now=later)  # fmt: skip
    assert out[0] == "written" and out[2] is not None and out[2].version == 1
    assert both.current(RT, RP, 1).baseline_id == out[2].id
    rows = {r.reason: r.outcome for r in both.refresh_receipts(RT, RP, 1)}
    assert rows == {"a": "superseded", "b": "written"}


def test_refresh_end_to_end_on_both_backends(both: Any, repo: tuple[Path, str]) -> None:
    from tests.test_intelligence_records import P as RP
    from tests.test_intelligence_records import T as RT

    ref = ProjectRef(tenant_id=RT, project_id=RP, name="go-tally")
    env = {cohort.COHORT: f"{RT}:{RP}"}
    orphan = Baseline(tenant_id=RT, project_id=RP, generation=1, version=1,
                      input_fingerprint="orphan", disposition="partial")  # fmt: skip
    both.insert_version(orphan)  # an interrupted, unpromoted version
    first = _run(both, _Source(*repo), ref=ref, env=env)
    assert (first.outcome, first.version) == ("written", 2)
    again = _run(both, _Source(*repo), ref=ref, env=env)
    assert again.outcome == "unchanged"
    issues = _run(both, _Source(*repo, issues=[{"number": 4}]), ref=ref, env=env)
    assert (issues.outcome, issues.version) == ("written", 3), issues.message


# ---- round 1 (Dot's hold on #761) ----------------------------------------------------


def test_the_strict_grant_never_falls_back_for_the_founder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from minions.github import app_auth

    def missing(_t: str) -> int:
        raise app_auth.TenantInstallationMissingError("no installation")

    monkeypatch.setattr(app_auth, "_load_installation_id", missing)
    monkeypatch.setattr("minions.tenants.founder_on_worker", lambda: True)
    monkeypatch.setattr("minions.tenants.founder_tenant_id", lambda: T)
    with pytest.raises(app_auth.TenantInstallationMissingError):
        app_auth.get_installation_token_strict(T)


def test_an_installation_that_does_not_list_the_repo_is_no_access() -> None:
    with pytest.raises(NoAccess):
        _tenant_source(covers=lambda _tok, _repo, _f: False)


def test_a_grant_revoked_with_an_unchanged_head_fails_reverification() -> None:
    calls: list[bool] = []

    def token_for(_t: str, fresh: bool, _f: Any) -> str:
        calls.append(fresh)
        if fresh:
            raise RuntimeError("installation suspended")
        return "ghs_token"

    src = _tenant_source(token_for=token_for)
    src._head_with = lambda _tok, _f: "a" * 40  # type: ignore[method-assign]
    assert src.reverify("a" * 40, None, "no-approved-direction", _fence()) == "no_access"
    assert calls == [False, True]  # a fresh grant was minted, not the cached one reused


def test_reverification_reads_membership_again() -> None:
    answers = iter([True, False])
    src = _tenant_source(covers=lambda _tok, _repo, _f: next(answers))
    src._head_with = lambda _tok, _f: "a" * 40  # type: ignore[method-assign]
    assert src.reverify("a" * 40, None, "no-approved-direction", _fence()) == "no_access"


def test_a_manifest_for_another_repo_or_tenant_is_refused() -> None:
    from types import SimpleNamespace

    with pytest.raises(NoAccess):
        _tenant_source(repo="o/other")
    other = SimpleNamespace(name="demo", tenant_id=P, source=_manifest().source)
    with pytest.raises(NoAccess):
        _tenant_source(manifest=other)


def test_a_takeover_stops_every_further_read() -> None:
    from minions.intelligence.refresh import Fenced
    from minions.intelligence.sources import gather_github

    state = {"mine": True}
    reads: list[str] = []

    class _GH:
        def list_commit_check_runs(self, _sha: str) -> list[Any]:
            reads.append("checks")
            state["mine"] = False  # another worker takes the project over
            return []

        def latest_production_deployment(self) -> Any:
            reads.append("deployments")

        def list_open_issues(self) -> list[Any]:
            reads.append("issues")
            return []

        def list_open_pull_requests(self) -> list[Any]:
            reads.append("prs")
            return []

    with pytest.raises(Fenced):
        gather_github(_GH(), "a" * 40, revision="r", fence=_fence(lambda: state["mine"]))
    assert reads == ["checks"]


def test_a_lost_claim_closes_its_own_receipt_once(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    clock = _Clock()

    def takeover() -> None:
        clock.t = T0 + timedelta(hours=2)
        store.claim_refresh(tenant_id=T, project_id=P, generation=1, reason="takeover",
                            lease_seconds=900, now=clock.t)  # fmt: skip

    out = _run(store, _Source(*repo, on_inputs=takeover), now=clock, lease_seconds=60,
               deadline_seconds=86400)  # fmt: skip
    assert (out.outcome, out.reason_code) == ("superseded", "lease_lost")
    rows = {r.reason: r.outcome for r in store.refresh_receipts(T, P, 1)}
    assert rows == {"manual": "superseded", "takeover": "in_flight"}  # newer untouched


def test_refresh_runs_in_the_callers_tenant_scope(tmp_path: Path, repo: tuple[Path, str]) -> None:
    from minions.db import connection

    seen: list[Any] = []

    def look() -> None:
        seen.append(connection._active_tenant.get())

    with connection.tenant_scope(T):
        _run(IntelligenceStore(tmp_path / "i.json"), _Source(*repo, on_inputs=look))
    assert seen == [T]


def test_a_successful_receipt_keeps_its_source_fields(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    out = _run(store, _Source(*repo))
    r = store.refresh_receipts(T, P, 1)[-1]
    assert out.outcome == r.outcome == "written"
    assert r.observed_sha == repo[1] and r.fingerprint and r.roster_hash
    assert r.direction_revision == "d1:v1"


def test_an_unavailable_store_is_a_typed_failure(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")

    def down(**_kw: Any) -> Any:
        raise OSError("connection to server at db://u:p@host failed")

    store.claim_refresh = down  # type: ignore[method-assign]
    out = _run(store, _Source(*repo))
    assert (out.outcome, out.reason_code) == ("failed", "storage")
    assert "u:p@" not in out.message


def test_an_orphan_beta_version_is_not_beta_evidence(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    orphan = Baseline(tenant_id=T, project_id=P, generation=1, version=1,
                      input_fingerprint="o", disposition="partial")  # fmt: skip
    store.insert_version(orphan)  # stored, never promoted, no starting snapshot
    src = _Source(*repo)
    out = _run(store, src, ref=_ref(startup_mode="beta"))
    assert (out.outcome, out.reason_code, src.reads) == ("skipped", "enrolled_before_beta", 0)
    linked = Baseline(tenant_id=T, project_id=P, generation=1, version=1,
                      input_fingerprint="b", disposition="partial",
                      snapshot_project="demo")  # fmt: skip
    store2 = IntelligenceStore(tmp_path / "j.json")
    store2.insert_version(linked)
    store2.promote(linked, expected_baseline_id=None)
    assert _run(store2, _Source(*repo), ref=_ref(startup_mode="beta")).outcome == "written"


def test_the_roster_hash_sees_names_and_seats() -> None:
    one = roster_hash({"engineer@demo": "Alice"})
    assert one != roster_hash({"engineer@demo": "Bob", "engineer@demo#1": "Carol"})
    assert one != roster_hash({"engineer@demo": "Bob"})


def test_reverification_reads_the_fresh_roster() -> None:
    from types import SimpleNamespace

    fresh = SimpleNamespace(**{**vars(_manifest()), "agents": "changed"})
    src = _tenant_source(
        manifest_now=lambda: fresh,
        roster_for=lambda m: {"engineer@demo": "Bob" if getattr(m, "agents", "") else "Alice"},
    )
    src._head_with = lambda _tok, _f: "a" * 40  # type: ignore[method-assign]
    before = roster_hash({"engineer@demo": "Alice"})
    assert src.reverify("a" * 40, before, "no-approved-direction", _fence()) == "moved"


def test_the_production_roster_is_seat_by_seat() -> None:
    from minions.intelligence.sources import roster_of
    from minions.models.manifest import load_active_manifests
    from tests.test_pr_review_loop import PROJECTS_DIR

    m = next(iter(load_active_manifests(PROJECTS_DIR).values()))
    seats = roster_of(m)
    assert seats and all("@" in k for k in seats)


def test_a_stale_repo_is_caught_inside_the_commit() -> None:
    from types import SimpleNamespace

    from minions.intelligence.live import Canonical, recheck_for

    c = Canonical(_ref(), "o/r")
    moved = Canonical(_ref(), "o/replacement")
    assert recheck_for(c, lambda: (moved, ""))(None) == "repo_changed"
    bumped = Canonical(ProjectRef(tenant_id=T, project_id=P, name="demo", generation=2), "o/r")
    assert recheck_for(c, lambda: (bumped, ""))(None) == "generation_changed"
    assert recheck_for(c, lambda: (c, ""))(None) is None

    class _Cur:
        def __init__(self, row: Any) -> None:
            self.row, self.sql = row, ""

        def execute(self, sql: str, _p: Any) -> None:
            self.sql = sql

        def fetchone(self) -> Any:
            return self.row

    cur = _Cur((P, 1, "O/Replacement"))
    assert recheck_for(c, lambda: (c, ""))(cur) == "repo_changed"
    assert "FOR SHARE" in cur.sql
    assert recheck_for(c, lambda: (c, ""))(_Cur((P, 1, "o/r"))) is None
    _ = SimpleNamespace


def test_the_repo_recheck_reads_the_row_in_the_commit_transaction(both: Any) -> None:
    if isinstance(both, IntelligenceStore):
        pytest.skip("the row read is Postgres's")
    from minions.db.connection import connect
    from minions.intelligence.live import Canonical, recheck_for
    from tests.test_intelligence_records import P as RP
    from tests.test_intelligence_records import T as RT

    c = Canonical(ProjectRef(tenant_id=RT, project_id=RP, name="go-tally"), "o/r")
    with connect() as conn, conn.cursor() as cur:
        cur.execute(
            'UPDATE tenant_projects SET manifest_json = \'{"source": {"repo": "O/R"}}\'::jsonb '
            "WHERE project_id = %s",
            (RP,),
        )
        assert recheck_for(c, lambda: (c, ""))(cur) is None
        cur.execute(
            "UPDATE tenant_projects SET manifest_json = "
            '\'{"source": {"repo": "o/replacement"}}\'::jsonb WHERE project_id = %s',
            (RP,),
        )
        assert recheck_for(c, lambda: (c, ""))(cur) == "repo_changed"


# ---- round 2 (Dot's hold at 5d022e5) -------------------------------------------------


def test_the_fence_stops_a_follow_up_request_inside_one_client_call() -> None:
    import httpx

    from minions.github.client import GitHubClient
    from minions.intelligence.refresh import Fenced
    from minions.intelligence.sources import gather_github

    state = {"mine": True}
    paths: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        paths.append(req.url.path)
        if req.url.path.endswith("/check-runs"):
            return httpx.Response(200, json={"check_runs": []})
        if req.url.path.endswith("/deployments"):
            state["mine"] = False  # taken over while this request is answered
            return httpx.Response(200, json=[{"id": 1, "sha": "a" * 40, "created_at": "x"}])
        return httpx.Response(200, json=[])

    fence = _fence(lambda: state["mine"])
    gh = GitHubClient(token="t", repo="o/r", transport=httpx.MockTransport(handler),
                      before_request=fence.check, timeout_for=lambda: fence.timeout(15.0))  # fmt: skip
    with pytest.raises(Fenced):
        gather_github(gh, "a" * 40, revision="r", fence=fence)
    assert not any("statuses" in p for p in paths)
    assert not any(p.endswith(("/issues", "/pulls")) for p in paths)


def test_membership_pages_are_fenced_one_by_one(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx

    from minions.github import app_auth
    from minions.intelligence.refresh import Fenced

    pages: list[int] = []
    state = {"mine": True}

    def get(_url: str, *, params: dict[str, Any], **_kw: Any) -> httpx.Response:
        pages.append(params["page"])
        state["mine"] = False
        req = httpx.Request("GET", "https://api.github.com/installation/repositories")
        return httpx.Response(
            200, json={"repositories": [{"full_name": f"o/x{i}"} for i in range(100)]}, request=req
        )

    monkeypatch.setattr(app_auth.httpx, "get", get)
    fence = _fence(lambda: state["mine"])
    with pytest.raises(Fenced):
        app_auth.installation_covers_repo(
            "t", "o/r", before_request=fence.check, timeout_for=lambda: fence.timeout(10.0)
        )
    assert pages == [1]


def test_a_fenced_grant_stops_and_is_not_no_access() -> None:
    from minions.intelligence.refresh import Fenced

    def lost(_t: str, _fresh: bool, _f: Any) -> str:
        raise Fenced("lease_lost")

    with pytest.raises(Fenced):
        _tenant_source(token_for=lost)


def test_a_step_with_no_time_left_gets_no_grace() -> None:
    from minions.intelligence.refresh import Fence, Fenced

    t = {"now": T0}
    fence = Fence(deadline=T0 + timedelta(seconds=0.2), now=lambda: t["now"], holds=lambda: True)
    assert fence.timeout(10.0) == pytest.approx(0.2)
    t["now"] = T0 + timedelta(seconds=1)
    with pytest.raises(Fenced):
        fence.timeout(10.0)


def test_git_reads_are_clamped_to_the_time_left(repo: tuple[Path, str]) -> None:
    caps: list[float] = []

    def clamp(cap: float) -> float:
        caps.append(cap)
        return 0.25

    snap = GitSnapshot(repo[0], repo[1], timeout_for=clamp)
    assert snap.files() and snap.read("README.md")
    assert caps == [30, 10]


def test_a_takeover_after_the_last_collector_is_never_unchanged(
    tmp_path: Path, repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from minions.intelligence import refresh as r

    store = IntelligenceStore(tmp_path / "i.json")
    assert _run(store, _Source(*repo)).outcome == "written"
    clock = _Clock()
    original = r._collectors

    def with_takeover(inp: Any, at: datetime) -> Any:
        out = list(original(inp, at))
        name, last = out[-1]

        def then_takeover() -> Any:
            read = last()
            clock.t = T0 + timedelta(hours=3)  # the lease expires and a successor claims
            store.claim_refresh(tenant_id=T, project_id=P, generation=1, reason="successor",
                                lease_seconds=900, now=clock.t)  # fmt: skip
            return read

        out[-1] = (name, then_takeover)
        return out

    monkeypatch.setattr(r, "_collectors", with_takeover)
    out = _run(store, _Source(*repo), now=clock, lease_seconds=60, deadline_seconds=86400)
    assert (out.outcome, out.reason_code) == ("superseded", "lease_lost")
    rows = [(x.reason, x.outcome) for x in store.refresh_receipts(T, P, 1)]
    assert rows[-2:] == [("manual", "superseded"), ("successor", "in_flight")]


def test_a_racing_takeover_at_finalization_is_closed_superseded(both: Any) -> None:
    store = both
    a = store.claim_refresh(tenant_id=T, project_id=P, generation=1, reason="a",
                            lease_seconds=60, now=T0)  # fmt: skip
    assert a is not None
    later = T0 + timedelta(minutes=5)
    store.claim_refresh(tenant_id=T, project_id=P, generation=1, reason="b",
                        lease_seconds=60, now=later)  # fmt: skip
    got = store.finish_refresh(a, outcome="unchanged", if_holds_at=later, finished_at=later)
    assert got == "superseded"
    rows = {x.reason: (x.outcome, x.reason_code) for x in store.refresh_receipts(T, P, 1)}
    assert rows == {"a": ("superseded", "lease_lost"), "b": ("in_flight", None)}


def test_a_current_read_failure_after_the_claim_closes_the_claim(
    tmp_path: Path, repo: tuple[Path, str]
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")

    def down(*_a: Any, **_k: Any) -> Any:
        raise OSError("db://u:p@host unavailable")

    store.current = down  # type: ignore[method-assign]
    out = _run(store, _Source(*repo))
    assert (out.outcome, out.reason_code) == ("failed", "storage")
    assert out.receipt_id is not None and "u:p@" not in out.message
    (only,) = store.refresh_receipts(T, P, 1)
    assert (only.outcome, only.reason_code) == ("failed", "storage")


def test_a_changed_default_branch_is_not_accepted() -> None:
    from types import SimpleNamespace

    m = _manifest()
    fresh = SimpleNamespace(name="demo", tenant_id=T,
                            source=SimpleNamespace(repo="o/r", default_branch="release"))  # fmt: skip
    src = _tenant_source(manifest=m, manifest_now=lambda: fresh)
    src._head_with = lambda _tok, _f: "a" * 40  # type: ignore[method-assign]
    roster = roster_hash({"engineer@demo": "Alice"})
    assert src.reverify("a" * 40, roster, "no-approved-direction", _fence()) == "moved"
    same = _tenant_source(manifest=m, manifest_now=_manifest)
    same._head_with = lambda _tok, _f: "a" * 40  # type: ignore[method-assign]
    assert same.reverify("a" * 40, roster, "no-approved-direction", _fence()) == "ok"


# ---- round 3 (Dot's hold at afbbedb) -------------------------------------------------


def _stall_in_lock(store: IntelligenceStore, clock: _Clock, method: str) -> None:
    """The clock passes the lease while ``method`` waits for the scope lock."""
    import contextlib

    armed = {"on": False}
    original_lock, original = store._locked, getattr(store, method)

    @contextlib.contextmanager
    def slow_lock() -> Any:
        if armed["on"]:
            armed["on"] = False
            clock.t += timedelta(hours=1)
        with original_lock() as data:
            yield data

    def wrapped(*a: Any, **k: Any) -> Any:
        armed["on"] = True
        return original(*a, **k)

    store._locked = slow_lock  # type: ignore[method-assign]
    setattr(store, method, wrapped)


def test_promotion_reads_the_clock_under_the_lock(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    clock = _Clock()
    _stall_in_lock(store, clock, "commit_refresh")
    out = _run(store, _Source(*repo), now=clock, lease_seconds=60, deadline_seconds=86400)
    assert (out.outcome, out.reason_code) == ("superseded", "lease_lost")
    assert store.current(T, P, 1) is None
    (only,) = store.refresh_receipts(T, P, 1)
    assert (only.outcome, only.reason_code) == ("superseded", "lease_lost")


def test_unchanged_reads_the_clock_under_the_lock(tmp_path: Path, repo: tuple[Path, str]) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    assert _run(store, _Source(*repo)).outcome == "written"
    clock = _Clock()
    clock.t = T0 + timedelta(days=1)
    _stall_in_lock(store, clock, "finish_refresh")
    out = _run(store, _Source(*repo), now=clock, lease_seconds=60, deadline_seconds=86400)
    assert (out.outcome, out.reason_code) == ("superseded", "lease_lost")
    assert store.refresh_receipts(T, P, 1)[-1].outcome == "superseded"


def test_a_store_clock_is_read_inside_the_scope(both: Any) -> None:
    store = both
    a = store.claim_refresh(tenant_id=T, project_id=P, generation=1, reason="a",
                            lease_seconds=60, now=T0)  # fmt: skip
    reads: list[datetime] = []

    def late() -> datetime:
        reads.append(T0 + timedelta(hours=1))
        return reads[-1]

    assert store.finish_refresh(a, outcome="unchanged", if_holds_at=late,
                                finished_at=T0) == "superseded"  # fmt: skip
    assert len(reads) == 1


@pytest.mark.parametrize("failure", ["raises", "no_row"])
def test_unchanged_is_never_claimed_unless_stored(
    tmp_path: Path, repo: tuple[Path, str], failure: str
) -> None:
    store = IntelligenceStore(tmp_path / "i.json")
    assert _run(store, _Source(*repo)).outcome == "written"
    original = store.finish_refresh

    def broken(*a: Any, **k: Any) -> Any:
        if k.get("outcome") != "unchanged":
            return original(*a, **k)
        if failure == "raises":
            raise OSError("disk")
        return None

    store.finish_refresh = broken  # type: ignore[method-assign]
    out = _run(store, _Source(*repo), now=lambda: T0 + timedelta(days=1))
    assert (out.outcome, out.reason_code) == ("failed", "storage")
    assert out.receipt_id is not None and "in flight" in out.message
