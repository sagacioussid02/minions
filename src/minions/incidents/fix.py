"""Tested fixes for diagnosed incidents (openspec self-healing-ops D6).

The flow, one step per worker pass:

1. **Propose.** A diagnosis that finished ``done`` (not ``needs_human``) with
   a proposed fix becomes a high-risk ``bug`` Decision for
   ``minions-platform``, sent to the operator like any other. A diagnosis
   whose fix names a protected path (the safety rules, the GitHub client,
   approvals, migrations, the merge freeze, redaction) is not proposed: those
   stay with people.
2. **Write.** Once the operator approves, the Engineer-tier model writes the
   fix and a new test from the diagnosis and the full text of the files it
   names. It never sees the raw sample errors (they name customers); its
   output is refused if it names a known customer identifier anyway.
3. **Prove.** In a scratch copy of main, with secrets stripped from the
   environment and the network cut where the runner allows it, the new test
   must FAIL with only the test applied and PASS with the fix applied. A fix
   whose test already passes on main proves nothing and opens no PR.
4. **Open.** The engineer crew opens a draft PR that says ``Fixes #N`` (the
   incident's issue). Nothing merges it: the platform has no manifest, so the
   PR review loop's auto-merge never sees it. The operator merges by hand,
   and D6a links the PR to the incident and records the lesson once the
   failures stop.

Spend is capped like diagnosis: the worst case of one call is reserved before
it is made, against the fix ($3 by default) and the last 24 h ($10).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from minions.incidents.diagnosis import PLATFORM_PROJECT, Call
from minions.incidents.diagnosis_store import DiagnosisStore
from minions.incidents.fix_store import FixRecord, FixStore, fix_claimable
from minions.incidents.models import Incident
from minions.incidents.redaction import redact
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.roles import ModelTier

if TYPE_CHECKING:
    from minions.crews.engineer import EngineerOutput, EngineerResult, FilePatch

logger = logging.getLogger(__name__)

MAX_PROMPT_CHARS = 80_000
MAX_FILE_CHARS = 30_000
MAX_CONTEXT_FILES = 6
MAX_OUTPUT_TOKENS = 16_000
MAX_TAIL_CHARS = 3_000
TEST_TIMEOUT_SECONDS = 300
FIX_AGENT_ID = "principal@minions-platform"
FIX_TIER = ModelTier.SONNET

# Paths an automated fix never touches (spec D6). Prefix match on the
# repo-relative path.
PROTECTED_PATHS: tuple[str, ...] = (
    "src/minions/agents/safety.py",
    "src/minions/github/client.py",
    "src/minions/approval/",
    "src/minions/db/migrations/",
    "src/minions/merge_freeze/",
    "src/minions/incidents/redaction.py",
    ".github/",
)

_PATH = re.compile(r"\b((?:src|tests)/[\w./-]+\.py)\b")

Notify = Callable[[str, str], None]
Submit = Callable[[Decision], object]
RunTests = Callable[[list["FilePatch"], list[str]], "TestRun"]
OpenPr = Callable[[Decision, "EngineerOutput"], "EngineerResult"]


def _env_usd(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def fix_cap_usd() -> float:
    return _env_usd("MINIONS_FIX_INCIDENT_CAP_USD", 3.0)


def fix_daily_cap_usd() -> float:
    return _env_usd("MINIONS_FIX_DAILY_CAP_USD", 10.0)


def is_protected(path: str) -> bool:
    p = path.strip()
    while p.startswith("./"):  # a prefix only: lstrip("./") ate the dot of .github/
        p = p[2:]
    p = p.lstrip("/")
    return any(p == pre or p.startswith(pre) for pre in PROTECTED_PATHS)


def named_paths(*texts: str) -> list[str]:
    """Repo paths a diagnosis names, in order, without repeats."""
    seen: list[str] = []
    for text in texts:
        for m in _PATH.finditer(text or ""):
            if m.group(1) not in seen:
                seen.append(m.group(1))
    return seen


def leaks(text: str, known: Iterable[str]) -> bool:
    lowered = text.lower()
    return any(k.strip().lower() in lowered for k in known if k and len(k.strip()) >= 3)


# --- 1. propose ---------------------------------------------------------------


def propose_fixes(
    *,
    incidents: list[Incident],
    diagnoses: DiagnosisStore,
    fixes: FixStore,
    submit: Submit,
    now: datetime,
    notify: Notify,
) -> list[FixRecord]:
    """A fix Decision for every open incident with a finished, actionable
    diagnosis and no fix yet. Returns the rows proposed."""
    proposed: list[FixRecord] = []
    for inc in incidents:
        if inc.status == "resolved" or fixes.get(str(inc.id)) is not None:
            continue
        diag = diagnoses.get(str(inc.id))
        if diag is None or diag.state != "done":
            continue
        r = diag.result
        fix, test = str(r.get("fix") or ""), str(r.get("test") or "")
        if not fix or not test or r.get("needs_human"):
            continue
        decision = fix_decision(inc, r)
        rec = FixRecord(
            incident_id=str(inc.id),
            decision_id=str(decision.id),
            state="proposed",
            created_at=now,
        )
        protected = [p for p in named_paths(fix, test) if is_protected(p)]
        if protected:
            rec.state, rec.finished_at = "declined", now
            rec.error = f"the fix touches protected paths: {', '.join(protected)}"
        if not fixes.propose(rec):
            continue  # another run proposed it first
        if rec.state == "declined":
            fixes.finish(rec)
            _tell(notify, inc, rec, "not attempted", rec.error or "")
            continue
        try:
            submit(decision)
        except Exception as e:  # noqa: BLE001 - the Decision is saved; HQ shows it
            logger.warning("fix decision for %s: notification failed: %s", inc.id, e)
        proposed.append(rec)
    return proposed


def fix_decision(inc: Incident, result: dict[str, object]) -> Decision:
    """The operator's approval gate for one fix. Private: the diagnosis was
    written from raw evidence."""
    cause, fix, test = (str(result.get(k) or "") for k in ("cause", "fix", "test"))
    plan = "\n\n".join(
        [
            f"Incident `{inc.id}` ({inc.severity}), {inc.occurrences} failures.",
            f"**Cause:** {cause}",
            f"**Fix:** {fix}",
            f"**Test:** {test}",
            "On approval the engineer writes the fix and the test. A draft PR "
            "opens only if the new test fails on main and passes with the fix. "
            "You merge it.",
        ]
    )
    return Decision(
        id=uuid4(),
        project=PLATFORM_PROJECT,
        type=DecisionType.BUG,
        summary=f"Fix incident: {inc.summary[:160]}",
        rationale=cause or fix,
        diff_or_plan=plan,
        risk="high",
        priority="p1" if inc.severity in ("critical", "high") else "p2",
        proposer_role="principal",
        proposer_agent_id=FIX_AGENT_ID,
        proposer_display_name="On-call principal",
    )


# --- 2. write -------------------------------------------------------------------


def context_files(root: Path, paths: list[str]) -> list[tuple[str, str]]:
    """The full text of the files a diagnosis names (those that exist)."""
    out: list[tuple[str, str]] = []
    for rel in paths:
        if len(out) >= MAX_CONTEXT_FILES:
            break
        path = (root / rel).resolve()
        if not path.is_relative_to(root.resolve()) or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_FILE_CHARS:
            text = text[:MAX_FILE_CHARS] + "\n# [... truncated]\n"
        out.append((rel, text))
    return out


def build_fix_messages(
    inc: Incident,
    decision: Decision,
    result: dict[str, object],
    files: list[tuple[str, str]],
    known: Iterable[str],
    previous_failure: str | None = None,
) -> list[dict[str, str]]:
    known = list(known)

    def safe(key: str) -> str:
        return redact(str(result.get(key) or ""), known)

    blocks = [
        "## Incident",
        f"Summary (redacted): {inc.summary}",
        f"Severity: {inc.severity}. Failing job kinds: "
        + (", ".join(sorted({i.kind for i in inc.impacts})) or "unknown"),
        "## Approved diagnosis",
        f"Cause: {safe('cause')}",
        f"Fix: {safe('fix')}",
        f"Test: {safe('test')}",
        "## Operator's approval note",
        redact(decision.resolved_reason or "(none)", known),
    ]
    if previous_failure:
        blocks += [
            "## Your previous attempt was refused",
            previous_failure[-MAX_TAIL_CHARS:],
        ]
    blocks.append("## Files (complete current contents on main)")
    for rel, text in files:
        blocks.append(f"### `{rel}`\n```python\n{text}\n```")
    if not files:
        blocks.append("(none of the named files exist; locate the code from the summary)")
    user = "\n\n".join(blocks)[:MAX_PROMPT_CHARS]
    system = (
        "You are the engineer fixing an incident in the minions platform, a "
        "Python 3.12 package under src/minions with pytest tests under tests/. "
        "The fix was approved; implement exactly it, nothing more.\n\n"
        "Rules:\n"
        "- Add or change ONE test file under tests/ (named test_*.py) with a "
        "test that FAILS on the current code and PASSES with your fix. It is "
        "run on its own, without network, secrets or a database.\n"
        "- Each file you return is its COMPLETE new content, not a diff. Keep "
        "everything you are not changing exactly as it is.\n"
        "- Never touch: " + ", ".join(PROTECTED_PATHS) + ".\n"
        "- Never write a customer's project name, repository, URL, email or id "
        "anywhere: say 'the project'. The PR is public.\n\n"
        "Reply with ONE JSON object and nothing else:\n"
        '{"pr_title": "fix: <what was broken>",\n'
        ' "pr_body": "<markdown: cause, change, the test>",\n'
        ' "files": [{"path": "...", "content": "...", "operation": "create"|"update"}]}'
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_fix_reply(text: str) -> EngineerOutput:
    from minions.crews.engineer import EngineerOutput

    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        raise ValueError("the reply holds no JSON object")
    raw: Any = json.loads(match.group(0))
    return EngineerOutput.model_validate(raw)


def worst_case_usd(model: str) -> float:
    from minions.cost import estimate_cost_usd

    return estimate_cost_usd(model, MAX_PROMPT_CHARS // 3 + 1_500, MAX_OUTPUT_TOKENS)


# --- 3. prove -------------------------------------------------------------------


@dataclass(frozen=True)
class TestRun:
    __test__ = False  # not a pytest class

    ok: bool
    tail: str


def new_tests(files: Iterable[FilePatch]) -> list[str]:
    return [
        f.path
        for f in files
        if f.path.startswith("tests/")
        and Path(f.path).name.startswith("test_")
        and f.path.endswith(".py")
    ]


def check_output(output: EngineerOutput, known: Iterable[str]) -> str | None:
    """Why this output can't become a PR, or None."""
    from minions.crews.engineer import is_forbidden_path

    known = list(known)
    for f in output.files:
        if is_protected(f.path):
            return f"the fix touches a protected path: {f.path}"
        if is_forbidden_path(f.path):
            return f"the fix touches a forbidden path: {f.path}"
    texts = [output.pr_title, output.pr_body, *(f.content for f in output.files)]
    if any(leaks(t, known) for t in texts):
        return "the fix's text names a customer identifier"
    return None


# --- the step -------------------------------------------------------------------


@dataclass
class FixDeps:
    """What fixing needs from the outside world; injected for tests."""

    call: Call
    model: str
    repo_root: Path
    run_tests: RunTests
    open_pr: OpenPr
    known: list[str]


def fix_next(
    *,
    incidents: list[Incident],
    diagnoses: DiagnosisStore,
    fixes: FixStore,
    get_decision: Callable[[str], Decision | None],
    deps: FixDeps,
    now: datetime,
    notify: Notify,
    per_fix_cap: float | None = None,
    daily_cap: float | None = None,
) -> FixRecord | None:
    """Settle rejected or stale fixes, then run at most one approved fix.
    Returns its record, or None when there was nothing to run."""
    per_cap = fix_cap_usd() if per_fix_cap is None else per_fix_cap
    day_cap = fix_daily_cap_usd() if daily_cap is None else daily_cap
    worst = worst_case_usd(deps.model)
    by_id = {str(i.id): i for i in incidents}

    ready: list[tuple[FixRecord, Decision, Incident]] = []
    for rec in fixes.pending():
        inc = by_id.get(rec.incident_id)
        decision = get_decision(rec.decision_id)
        reason = None
        if decision is None:
            reason = "the fix Decision is gone"
        elif decision.status == DecisionStatus.REJECTED:
            rec.state, rec.finished_at = "rejected", now
            fixes.finish(rec)
            continue
        elif decision.status != DecisionStatus.APPROVED:
            continue  # pending (or already executed elsewhere)
        elif inc is None or inc.status == "resolved":
            reason = "the incident resolved before the fix ran"
        elif rec.cost_usd + worst > per_cap:
            reason = f"the ${per_cap:.2f} cap for this fix is reached"
        if reason is not None:
            rec.state, rec.finished_at, rec.error = "declined", now, reason
            fixes.finish(rec)
            if inc is not None:
                _tell(notify, inc, rec, "not attempted", reason)
            continue
        if fix_claimable(rec, now) and decision is not None and inc is not None:
            ready.append((rec, decision, inc))

    if not ready:
        return None
    if fixes.spent_since(now - timedelta(hours=24)) + worst > day_cap:
        logger.info("incident fixes wait: the daily cap of $%.2f is reached", day_cap)
        return None

    pending, decision, inc = ready[0]
    claimed = fixes.claim(pending.incident_id, now, worst)
    if claimed is None:
        return None
    rec = claimed
    try:
        _attempt(rec, decision, inc, diagnoses, deps, previous=pending.error)
    except Exception as e:  # noqa: BLE001 - recorded, refunded, retried
        rec.state, rec.finished_at = "failed", now
        rec.error = f"{type(e).__name__}: {e}"[:2_000]
        if _provider_outage(e):
            rec.cost_usd = max(0.0, rec.cost_usd - worst)  # a refused call bills nothing
            rec.attempts -= 1
    rec.finished_at = now
    fixes.finish(rec)
    head = {
        "opened": f"draft PR #{rec.pr_number} is ready for your review",
        "no_test": "no PR: the test doesn't prove the fix",
        "failed": "no PR: the fix didn't pass its test",
        "declined": "not attempted",
    }.get(rec.state, rec.state)
    _tell(notify, inc, rec, head, rec.error or "")
    return rec


def _attempt(
    rec: FixRecord,
    decision: Decision,
    inc: Incident,
    diagnoses: DiagnosisStore,
    deps: FixDeps,
    previous: str | None,
) -> None:
    """Write, prove and open one fix; sets ``rec``'s outcome."""
    diag = diagnoses.get(rec.incident_id)
    result = diag.result if diag is not None else {}
    paths = named_paths(str(result.get("fix") or ""), str(result.get("test") or ""))
    files = context_files(deps.repo_root, paths)
    messages = build_fix_messages(inc, decision, result, files, deps.known, previous)
    output = parse_fix_reply(deps.call(messages, rec.incident_id))

    refusal = check_output(output, deps.known)
    if refusal is not None:
        rec.state, rec.error = "declined", refusal
        return
    tests = new_tests(output.files)
    if not tests:
        rec.state, rec.error = "no_test", "the fix adds no test under tests/"
        return
    test_files = [f for f in output.files if f.path in tests]
    before = deps.run_tests(test_files, tests)
    if before.ok:
        rec.state = "no_test"
        rec.error = "the new test already passes on main, so it doesn't prove the fix"
        return
    after = deps.run_tests(list(output.files), tests)
    if not after.ok:
        rec.state = "failed"
        rec.error = "the new test still fails with the fix:\n" + after.tail[-MAX_TAIL_CHARS:]
        return

    output.pr_body = pr_body(output.pr_body, inc, tests)
    opened = deps.open_pr(decision, output)
    if opened.skipped or opened.pr_number is None:
        rec.state, rec.error = "failed", f"no PR: {opened.skip_reason or 'unknown'}"
        return
    rec.state, rec.pr_number, rec.error = "opened", opened.pr_number, None


def pr_body(body: str, inc: Incident, tests: list[str]) -> str:
    lines = [
        body.strip(),
        "",
        "---",
        "Automated fix for an incident. The new test "
        + ", ".join(f"`{t}`" for t in tests)
        + " fails on main and passes on this branch. A person reviews and merges it.",
    ]
    if inc.issue_number:
        lines += ["", f"Fixes #{inc.issue_number}"]
    return "\n".join(lines)


def _provider_outage(e: BaseException) -> bool:
    from minions.llm_failover import LLMProvidersExhaustedError

    return isinstance(e, LLMProvidersExhaustedError)


def _tell(notify: Notify, inc: Incident, rec: FixRecord, head: str, detail: str) -> None:
    subject = f"[minions] Incident fix: {head}"
    body = "\n".join(
        [
            f"Incident {inc.id} ({inc.severity}): {inc.summary}",
            f"Fix Decision {rec.decision_id}, attempt {rec.attempts}, "
            f"${rec.cost_usd:.2f} reserved so far.",
            "",
            detail or "",
        ]
    )
    try:
        notify(subject, body + "\n")
    except Exception as e:  # noqa: BLE001 - the record is the source of truth
        logger.warning("fix email for %s failed: %s", inc.id, e)


# --- production wiring ------------------------------------------------------------


def engineer_call() -> tuple[Call, str]:
    """The engineer at the Sonnet tier (the platform's own code deserves more
    than the frugal default; ``MODEL_ENGINEER`` still overrides), with
    failover, spend attributed to the platform."""
    from minions.cost import clear_attribution, set_attribution
    from minions.llm import llm_for_role
    from minions.models.roles import Role, resolve_model_id
    from minions.secrets import get_anthropic_api_key

    model = resolve_model_id(Role.ENGINEER, tier=FIX_TIER)
    llm = llm_for_role(
        Role.ENGINEER,
        api_key=get_anthropic_api_key(),
        tier=FIX_TIER,
        max_tokens=MAX_OUTPUT_TOKENS,
        temperature=0.1,
    )

    def _call(messages: list[dict[str, str]], incident_id: str) -> str:
        set_attribution(
            project=PLATFORM_PROJECT,
            decision_id=incident_id,
            role=Role.ENGINEER.value,
            founder=True,
        )
        try:
            payload: Any = messages
            return str(llm.call(payload))
        finally:
            clear_attribution()

    return _call, model


def platform_manifest(repo: str) -> Any:
    """A manifest for the platform's own repo, built here, never loaded: no
    cron finds it, so nothing plans for it and nothing auto-merges its PRs.
    Preflight is off: ``sandbox_tests`` is this flow's gate."""
    from minions.models.manifest import Manifest
    from minions.preflight.models import PreflightConfig

    return Manifest.model_validate(
        {
            "name": PLATFORM_PROJECT,
            "description": "The minions platform itself (incident fixes).",
            "source": {"kind": "github", "repo": repo},
            "weekly_budget_usd": 25.0,
            "monthly_budget_usd": 100.0,
            "owner": "operator@example.com",
            "preflight": PreflightConfig(enabled=False).model_dump(),
        }
    )


def engineer_open_pr(repo: str, token: str, save: Callable[[Decision], None]) -> OpenPr:
    """Open the draft PR through the engineer crew's own PR path."""
    from minions.crews.engineer import run_engineer_crew
    from minions.github.client import GitHubClient

    gh = GitHubClient(token=token, repo=repo)
    manifest = platform_manifest(repo)

    def _open(decision: Decision, output: EngineerOutput) -> EngineerResult:
        result = run_engineer_crew(
            decision, manifest, github=gh, dry_run=False, output_override=output, api_key=None
        )
        if not result.skipped and result.pr_url:
            decision.status = DecisionStatus.EXECUTED
            decision.pr_url = result.pr_url
            save(decision)
        return result

    return _open


def sandbox_tests(repo_root: Path) -> RunTests:
    """Run the given tests in a scratch copy of ``repo_root``'s HEAD with the
    patches applied: secrets stripped, network cut where the runner allows."""

    def _run(patches: list[FilePatch], tests: list[str]) -> TestRun:
        from minions.preflight.runner import _apply_patches, _safe_env

        _ensure_pytest()
        scratch = Path(tempfile.mkdtemp(prefix="minions-fix-"))
        try:
            _snapshot(repo_root, scratch)
            _apply_patches(patches, scratch)
            env = _safe_env()
            env.update(PYTHONPATH="src", PYTHONDONTWRITEBYTECODE="1")
            prefix = _network_cut(env)
            cmd = [*prefix, sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *tests]
            try:
                proc = subprocess.run(  # noqa: S603 - fixed argv, no shell
                    cmd,
                    cwd=scratch,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=TEST_TIMEOUT_SECONDS,
                    check=False,
                )
            except subprocess.TimeoutExpired:
                return TestRun(False, f"timed out after {TEST_TIMEOUT_SECONDS}s")
            tail = (proc.stdout + "\n" + proc.stderr)[-MAX_TAIL_CHARS:]
            return TestRun(proc.returncode == 0, tail)
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    return _run


def _snapshot(repo_root: Path, dest: Path) -> None:
    """HEAD's tracked files only: no .git (with its credentials), no venv."""
    archive = dest / "_head.tar"
    subprocess.run(  # noqa: S603
        ["git", "-C", str(repo_root), "archive", "--format=tar", "-o", str(archive), "HEAD"],
        check=True,
        capture_output=True,
        timeout=60,
    )
    with tarfile.open(archive) as tar:
        tar.extractall(dest, filter="data")
    archive.unlink()


def _ensure_pytest() -> None:
    """The worker installs the package without dev extras; fetch pytest the
    first time a fix needs it (outside the sandbox: it needs the network)."""
    import importlib.util

    if importlib.util.find_spec("pytest") is None:
        subprocess.run(  # noqa: S603
            [sys.executable, "-m", "pip", "install", "-q", "pytest>=9.1.1"],
            check=True,
            capture_output=True,
            timeout=300,
        )


def _network_cut(env: dict[str, str]) -> list[str]:
    """A command prefix with no network, or proxy variables to a dead port."""
    if shutil.which("unshare"):
        for prefix in (["unshare", "-rn"], ["unshare", "-n"]):
            probe = subprocess.run(  # noqa: S603
                [*prefix, "true"], capture_output=True, timeout=10, check=False
            )
            if probe.returncode == 0:
                return prefix
    logger.warning("incident fix tests: no network namespace; using a dead proxy instead")
    dead = "http://127.0.0.1:1"
    env.update(HTTP_PROXY=dead, HTTPS_PROXY=dead, http_proxy=dead, https_proxy=dead, NO_PROXY="")
    return []
