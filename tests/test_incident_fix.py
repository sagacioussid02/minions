"""Tested incident fixes (self-healing-ops D6): proposed for approval, written
only once approved, proven by a test that fails on main and passes with the
fix, opened as a draft PR that a person merges."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.crews.engineer import EngineerOutput, EngineerResult, FilePatch
from minions.incidents.diagnosis import PLATFORM_PROJECT
from minions.incidents.diagnosis_store import DiagnosisRecord, InMemoryDiagnosisStore
from minions.incidents.fix import (
    FIX_TIER,
    FixDeps,
    TestRun,
    build_fix_messages,
    fix_next,
    named_paths,
    platform_manifest,
    propose_fixes,
    sandbox_tests,
    worst_case_usd,
)
from minions.incidents.fix_store import MAX_FIX_ATTEMPTS, FixRecord, InMemoryFixStore
from minions.incidents.models import Impact, Incident
from minions.models.decision import Decision, DecisionStatus
from minions.models.roles import Role, resolve_model_id

NOW = datetime(2026, 12, 10, 21, 0, tzinfo=UTC)
TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"
KNOWN = ["demo-site", "acme-labs/demo-site", "owner@acme-labs.dev", TENANT]
RAW = f"project 'demo-site' not found in tenant manifests (tenant {TENANT})"
MODEL = resolve_model_id(Role.ENGINEER, tier=FIX_TIER)
WORST = worst_case_usd(MODEL)

FIX_TEXT = "Look the project up by tenant and name in src/minions/scheduled/worker.py."
TEST_TEXT = "tests/test_worker_lookup.py: a scrum job for a renamed project finds it."


def _incident(*, status: str = "open", issue: int | None = 42) -> Incident:
    first = datetime(2026, 12, 10, 4, 36, tzinfo=UTC)
    inc = Incident(
        signature="01fd74ff97e6",
        summary="project <name> not found in tenant manifests",
        severity="high",
        first_seen=first,
        last_seen=first + timedelta(hours=14),
        status=status,  # type: ignore[arg-type]
        issue_number=issue,
    )
    inc.impacts.append(
        Impact(TENANT, "demo-site", "scrum", ["j1", "j2", "j3"], RAW, first, inc.last_seen)
    )
    return inc


def _diagnosed(inc: Incident, **over: object) -> InMemoryDiagnosisStore:
    store = InMemoryDiagnosisStore()
    result: dict[str, object] = {
        "suspected_pr": None,
        "cause": "The worker looks projects up by name alone.",
        "fix": FIX_TEXT,
        "test": TEST_TEXT,
        "needs_human": False,
        "reason": "",
    }
    result.update(over)
    store.finish(
        DiagnosisRecord(
            incident_id=str(inc.id),
            state="needs_human" if result["needs_human"] else "done",
            started_at=NOW - timedelta(hours=1),
            attempts=1,
            finished_at=NOW - timedelta(hours=1),
            result=result,
        )
    )
    return store


class World:
    """An incident, its diagnosis, the fix store, decisions and mail."""

    def __init__(self, inc: Incident | None = None, **diag: object) -> None:
        self.inc = inc or _incident()
        self.diagnoses = _diagnosed(self.inc, **diag)
        self.fixes = InMemoryFixStore()
        self.decisions: dict[str, Decision] = {}
        self.mail: list[tuple[str, str]] = []
        self.calls: list[list[dict[str, str]]] = []
        self.test_runs: list[list[str]] = []
        self.opened: list[EngineerOutput] = []
        self.reply = _good_reply()
        self.main_passes = False
        self.fix_passes = True

    def submit(self, d: Decision) -> None:
        self.decisions[str(d.id)] = d

    def notify(self, subject: str, body: str) -> None:
        self.mail.append((subject, body))

    def propose(self) -> list[FixRecord]:
        return propose_fixes(
            incidents=[self.inc],
            diagnoses=self.diagnoses,
            fixes=self.fixes,
            submit=self.submit,
            now=NOW,
            notify=self.notify,
        )

    def resolve(self, status: DecisionStatus, reason: str | None = None) -> Decision:
        (d,) = self.decisions.values()
        d.status, d.resolved_reason = status, reason
        return d

    def deps(self, root: Path = Path("/nonexistent")) -> FixDeps:
        def call(messages: list[dict[str, str]], incident_id: str) -> str:
            self.calls.append(messages)
            return self.reply

        def run_tests(patches: list[FilePatch], tests: list[str]) -> TestRun:
            self.test_runs.append([p.path for p in patches])
            only_tests = all(p.path in tests for p in patches)
            ok = self.main_passes if only_tests else self.fix_passes
            return TestRun(ok, "" if ok else "E   AssertionError: lookup failed")

        def open_pr(decision: Decision, output: EngineerOutput) -> EngineerResult:
            self.opened.append(output)
            return EngineerResult(decision_id=str(decision.id), pr_number=301, pr_url="u")

        return FixDeps(
            call=call,
            model=MODEL,
            repo_root=root,
            run_tests=run_tests,
            open_pr=open_pr,
            known=KNOWN,
        )

    def run(self, *, now: datetime = NOW, **caps: float) -> FixRecord | None:
        return fix_next(
            incidents=[self.inc],
            diagnoses=self.diagnoses,
            fixes=self.fixes,
            get_decision=self.decisions.get,
            deps=self.deps(),
            now=now,
            notify=self.notify,
            **caps,  # type: ignore[arg-type]
        )


def _good_reply(**over: object) -> str:
    body: dict[str, object] = {
        "pr_title": "fix: find projects by tenant and name",
        "pr_body": "The worker looked projects up by name alone.",
        "files": [
            {
                "path": "src/minions/scheduled/worker.py",
                "content": "def lookup():\n    return True\n",
                "operation": "update",
            },
            {
                "path": "tests/test_worker_lookup.py",
                "content": "def test_lookup():\n    assert True\n",
                "operation": "create",
            },
        ],
    }
    body.update(over)
    return json.dumps(body)


# --- propose -------------------------------------------------------------------


def test_a_finished_diagnosis_becomes_a_high_risk_fix_decision() -> None:
    w = World()
    (rec,) = w.propose()
    d = w.decisions[rec.decision_id]
    assert (d.project, d.type.value, d.risk, d.priority) == (PLATFORM_PROJECT, "bug", "high", "p1")
    assert d.status == DecisionStatus.PENDING
    assert FIX_TEXT in (d.diff_or_plan or "") and TEST_TEXT in (d.diff_or_plan or "")
    assert rec.state == "proposed"
    assert w.propose() == []  # never proposed twice
    assert len(w.decisions) == 1


@pytest.mark.parametrize(
    "diag",
    [{"needs_human": True}, {"test": ""}, {"fix": ""}],
)
def test_no_fix_is_proposed_without_an_actionable_diagnosis(diag: dict[str, object]) -> None:
    w = World(**diag)
    assert w.propose() == [] and not w.decisions


def test_a_resolved_incident_gets_no_fix() -> None:
    w = World(_incident(status="resolved"))
    assert w.propose() == [] and not w.decisions


def test_a_fix_in_a_protected_path_is_left_to_people() -> None:
    w = World(fix="Loosen the check in src/minions/approval/service.py.")
    assert w.propose() == []
    assert not w.decisions
    rec = w.fixes.get(str(w.inc.id))
    assert rec is not None and rec.state == "declined"
    assert "src/minions/approval/service.py" in (rec.error or "")
    assert "not attempted" in w.mail[0][0]


# --- run ------------------------------------------------------------------------


def test_nothing_runs_until_the_operator_approves() -> None:
    w = World()
    w.propose()
    assert w.run() is None
    assert w.calls == []


def test_a_rejected_fix_is_closed_without_spending() -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.REJECTED)
    assert w.run() is None
    rec = w.fixes.get(str(w.inc.id))
    assert rec is not None and rec.state == "rejected" and rec.cost_usd == 0
    assert w.calls == []


def test_an_approved_fix_with_a_proving_test_opens_a_draft_pr() -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED, "keep it small")
    rec = w.run()
    assert rec is not None and rec.state == "opened" and rec.pr_number == 301
    # the test alone first (must fail on main), then everything (must pass)
    assert w.test_runs == [
        ["tests/test_worker_lookup.py"],
        ["src/minions/scheduled/worker.py", "tests/test_worker_lookup.py"],
    ]
    body = w.opened[0].pr_body
    assert "Fixes #42" in body
    assert "fails on main and passes on this branch" in body
    assert "draft PR #301" in w.mail[-1][0]
    assert rec.cost_usd == pytest.approx(WORST)


def test_without_an_issue_the_pr_closes_nothing() -> None:
    w = World(_incident(issue=None))
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    w.run()
    assert "Fixes #" not in w.opened[0].pr_body


def test_a_test_that_already_passes_on_main_proves_nothing() -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    w.main_passes = True
    rec = w.run()
    assert rec is not None and rec.state == "no_test"
    assert w.opened == []


def test_a_fix_without_a_test_opens_no_pr() -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    w.reply = _good_reply(files=[{"path": "src/minions/scheduled/worker.py", "content": "x = 1\n"}])
    rec = w.run()
    assert rec is not None and rec.state == "no_test"
    assert w.test_runs == [] and w.opened == []


def test_a_failing_fix_is_retried_once_with_its_failure_then_stops() -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    w.fix_passes = False
    rec = w.run()
    assert rec is not None and rec.state == "failed"
    assert "AssertionError" in (rec.error or "")
    assert w.run(now=NOW + timedelta(minutes=5)) is None  # too soon
    later = NOW + timedelta(hours=1)
    rec = w.run(now=later)
    assert rec is not None and rec.attempts == 2
    assert "previous attempt was refused" in w.calls[-1][1]["content"]
    assert MAX_FIX_ATTEMPTS == 2
    assert w.run(now=later + timedelta(hours=1)) is None
    assert len(w.calls) == 2 and w.opened == []


@pytest.mark.parametrize(
    ("files", "why"),
    [
        (
            [
                {"path": "src/minions/agents/safety.py", "content": "x = 1\n"},
                {"path": "tests/test_safety_x.py", "content": "def test_x(): pass\n"},
            ],
            "protected path",
        ),
        (
            [
                {"path": "src/minions/scheduled/worker.py", "content": "# acme-labs/demo-site\n"},
                {"path": "tests/test_worker_lookup.py", "content": "def test_x(): pass\n"},
            ],
            "customer identifier",
        ),
    ],
)
def test_unsafe_output_never_reaches_a_pr(files: list[dict[str, str]], why: str) -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    w.reply = _good_reply(files=files)
    rec = w.run()
    assert rec is not None and rec.state == "declined" and why in (rec.error or "")
    assert w.test_runs == [] and w.opened == []


def test_the_per_fix_cap_declines_and_the_daily_cap_waits() -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    assert w.run(daily_cap=WORST / 2) is None
    assert w.fixes.get(str(w.inc.id)).state == "proposed"  # type: ignore[union-attr]
    rec = w.run(per_fix_cap=WORST / 2)
    assert rec is None
    stored = w.fixes.get(str(w.inc.id))
    assert stored is not None and stored.state == "declined" and "cap" in (stored.error or "")
    assert w.calls == []


def test_an_incident_that_resolved_first_is_not_fixed() -> None:
    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    w.inc.status = "resolved"
    assert w.run() is None
    assert w.fixes.get(str(w.inc.id)).state == "declined"  # type: ignore[union-attr]
    assert w.calls == []


def test_a_provider_outage_costs_nothing_and_no_attempt() -> None:
    from minions.llm_failover import LLMProvidersExhaustedError

    w = World()
    w.propose()
    w.resolve(DecisionStatus.APPROVED)
    deps = w.deps()

    def down(messages: list[dict[str, str]], incident_id: str) -> str:
        raise LLMProvidersExhaustedError("no credit")

    deps.call = down
    rec = fix_next(
        incidents=[w.inc],
        diagnoses=w.diagnoses,
        fixes=w.fixes,
        get_decision=w.decisions.get,
        deps=deps,
        now=NOW,
        notify=w.notify,
    )
    assert rec is not None and rec.state == "failed"
    assert rec.attempts == 0 and rec.cost_usd == 0


# --- the prompt -----------------------------------------------------------------


def test_the_fix_prompt_never_carries_raw_customer_evidence(tmp_path: Path) -> None:
    w = World(cause=f"Project demo-site of tenant {TENANT} is missing.")
    w.propose()
    d = w.resolve(DecisionStatus.APPROVED, "ok for demo-site")
    worker = tmp_path / "src/minions/scheduled/worker.py"
    worker.parent.mkdir(parents=True)
    worker.write_text("def lookup(name):\n    return name\n")
    from minions.incidents.fix import context_files

    files = context_files(tmp_path, named_paths(FIX_TEXT, TEST_TEXT, "src/../../etc/passwd.py"))
    assert files == [("src/minions/scheduled/worker.py", "def lookup(name):\n    return name\n")]
    rec = w.diagnoses.get(str(w.inc.id))
    assert rec is not None
    messages = build_fix_messages(w.inc, d, rec.result, files, KNOWN)
    text = json.dumps(messages)
    assert "demo-site" not in text and TENANT not in text
    assert "def lookup(name)" in text


def test_a_fix_and_its_retry_fit_under_the_default_cap() -> None:
    from minions.incidents.fix import fix_cap_usd

    assert MODEL == "claude-sonnet-4-6"
    assert fix_cap_usd() > 2 * WORST


def test_the_platform_manifest_is_built_not_loaded() -> None:
    # The PR review loop merges only for manifests it loads from projects/ and
    # the tenant table; this one lives in code, so its PRs are never auto-merged.
    m = platform_manifest("acme-labs/platform")
    assert m.name == PLATFORM_PROJECT and not m.preflight.enabled
    assert not any(p.stem == PLATFORM_PROJECT for p in Path("projects").glob("*.yaml"))


# --- the sandbox ----------------------------------------------------------------


def test_sandbox_tests_prove_a_fix_on_a_real_checkout(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / "src/calc").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "src/calc/__init__.py").write_text("def add(a, b):\n    return a - b\n")
    (repo / "tests/__init__.py").write_text("")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run(
        [*git, "-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "init"],
        check=True,
    )
    test = FilePatch(
        path="tests/test_add.py",
        content="from calc import add\n\n\ndef test_add():\n    assert add(2, 2) == 4\n",
        operation="create",
    )
    fix = FilePatch(
        path="src/calc/__init__.py",
        content="def add(a, b):\n    return a + b\n",
        operation="update",
    )
    run = sandbox_tests(repo)
    before = run([test], ["tests/test_add.py"])
    after = run([test, fix], ["tests/test_add.py"])
    assert not before.ok and "assert 0 == 4" in before.tail
    assert after.ok, after.tail
    assert (repo / "src/calc/__init__.py").read_text().endswith("a - b\n")  # main untouched
