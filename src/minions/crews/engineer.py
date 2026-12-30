"""Engineer crew — picks up an approved Decision and opens a draft PR.

Flow:
  1. Engineer (Haiku in v0) reads the Decision's plan + a small context
     window of the repo (README, package config, top-level docs).
  2. Engineer produces a structured EngineerOutput with PR title, body, and
     up to MAX_FILES_PER_PR file patches.
  3. Orchestrator filters forbidden paths (CI / secrets / .github), creates
     a feature branch from origin/<default_branch>, and commits each file
     via the Contents API.
  4. Orchestrator opens a draft PR.
  5. TTL (Haiku) reads the diff summary and posts a review comment on the PR.
  6. Decision is mutated to status=EXECUTED with pr_url set.

Safety layers (in addition to the safety preamble in every system prompt):
  - GitHubClient refuses to push to main/master and has no merge method.
  - Forbidden-path filter rejects writes to .github/, .env*, secrets/, etc.
  - Hard cap MAX_FILES_PER_PR = 5.
  - Branch-exists check prevents accidental overwrites.
  - PR is always opened in DRAFT mode.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import textwrap
from collections.abc import Callable
from contextlib import suppress
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field, model_validator

from minions.activity import crew_run
from minions.agents.base import MinionAgent
from minions.agents.roster import build_named_agent
from minions.budget import assert_can_run_engineer
from minions.budget import evaluate as evaluate_budget
from minions.cost import clear_attribution, set_attribution
from minions.crews.api_surface import ApiSurfaceDiff
from minions.crews.skip_reasons import UNREAD_FILE
from minions.crews.suite_counts import SuiteCounts
from minions.github.client import GitHubClient, GitHubError
from minions.github.reconcile import AmbiguousOutcomeError
from minions.models.decision import Decision, DecisionStatus
from minions.models.roles import Role
from minions.observability import add_metadata, observe_crew
from minions.war_room.priority import GITHUB_LABELS, PRIORITIES, WarRoomPriority

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from minions.crews.base_test_check import BaseTestResult
    from minions.crews.work_order_checks import CheckResult
    from minions.models.manifest import Manifest
    from minions.models.sprint_plan import WorkCheck
    from minions.models.task import Task as SprintTask


MAX_FILES_PER_PR = 5
MAX_CONTEXT_FILES = 6
MAX_CONTEXT_CHARS_PER_FILE = 3000

CONTEXT_PRIORITY_PATHS: tuple[str, ...] = (
    "README.md",
    "README.rst",
    "README",
    "pyproject.toml",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "tsconfig.json",
    "requirements.txt",
    "CONTRIBUTING.md",
    "ARCHITECTURE.md",
    "DESIGN.md",
)

# Path prefixes the engineer is NEVER allowed to write to. Filtered at the
# orchestrator level even if the LLM tries.
FORBIDDEN_PATH_PREFIXES: tuple[str, ...] = (
    ".github/",
    ".env",
    "secrets/",
    ".aws/",
    ".ssh/",
)
FORBIDDEN_PATH_SUBSTRINGS: tuple[str, ...] = ("credentials",)
FORBIDDEN_PATH_SUFFIXES: tuple[str, ...] = (
    ".pem",
    ".key",
)
# Files that LOOK forbidden by the `.env` prefix but are documentation templates
# (no real secrets). Explicit allowlist — keep narrow.
FORBIDDEN_PATH_ALLOWLIST: tuple[str, ...] = (
    ".env.example",
    ".env.sample",
    ".env.template",
    ".env.dist",
)


class FilePatch(BaseModel):
    path: str = Field(..., description="Repo-relative path, e.g. 'README.md'")
    content: str = Field(..., description="Full file contents AFTER the change. Not a diff.")
    operation: Literal["create", "update"] = Field(
        "create", description="create for new files, update for existing"
    )


class EngineerOutput(BaseModel):
    pr_title: str = Field(..., description="Conventional Commit-style title")
    pr_body: str = Field(..., description="Markdown PR description")
    files: list[FilePatch] = Field(default_factory=list, max_length=MAX_FILES_PER_PR)
    # Beta design rule 3: the paths whose whole current content was in the
    # prompt. Set by the run after parsing, never by the model; None when the
    # output didn't come from a prompt this run built (an override, a dry run).
    read_in_full: list[str] | None = Field(default=None, exclude=True)
    # work-orders-plan-gate D5: rendered per-check results of the task's
    # work order, evaluated by the claim gate against the PR head. Set by
    # the run after the gate, never by the model; None when the task
    # carries no work order (or the gate never ran).
    work_order_check_results: list[str] | None = Field(default=None, exclude=True)
    # Repair A round 2: typed receipts for the post-preflight evaluation
    # (``_check_receipts``). Set by the run, never by the model.
    work_order_check_receipts: list[dict[str, Any]] | None = Field(default=None, exclude=True)
    work_order_receipts_stamp: dict[str, Any] | None = Field(default=None, exclude=True)

    @model_validator(mode="before")
    @classmethod
    def _drop_trusted_fields(cls, data: Any) -> Any:
        """Repair A round 3 (Dot): check results and receipts are set by
        the run after its own checks, never parsed from model output.
        ``exclude=True`` only hides them on output, so they are dropped
        from every input here (model JSON, structured output, overrides)."""
        if isinstance(data, dict):
            data = {
                k: v
                for k, v in data.items()
                if k
                not in (
                    "work_order_check_results",
                    "work_order_check_receipts",
                    "work_order_receipts_stamp",
                )
            }
        return data

    # pr-claims-verification task 4: rendered lines of the base-test
    # verdict (crews/base_test_check.py), evaluated by the run against
    # the base tree. Set by the run, never by the model; None when the
    # check never ran.
    base_test_check_results: list[str] | None = Field(default=None, exclude=True)


class EngineerResult(BaseModel):
    """Outcome of one engineer crew run."""

    decision_id: str
    task_id: str | None = None
    pr_url: str | None = None
    pr_number: int | None = None
    branch_name: str | None = None
    files_changed: list[str] = Field(default_factory=list)
    files_rejected: list[str] = Field(default_factory=list)
    review_comment: str | None = None
    operator_comment_posted: bool = False  # §3.4 PR notifier comment
    skipped: bool = False
    skip_reason: str | None = None
    # crew-ships-end-to-end D5: the stable code for skip_reason, set at
    # the skip site (crews/skip_reasons.py). Counting is by code, never
    # by prose; None only for results built outside run_engineer_crew.
    skip_reason_code: str | None = None
    dry_run: bool = False
    # Preflight surface (Phase 4 of engineer-preflight-execution). Populated
    # when preflight ran; None for dry-runs, in-place fixes, and projects
    # with ``preflight.enabled=false``.
    preflight_attempted: bool = False
    preflight_ok: bool | None = None
    preflight_failure_step: str | None = None
    preflight_failure_tail: str | None = None
    # #423: the failing step's command, so an escalation can name what
    # actually ran instead of only the step's label.
    preflight_failure_command: str | None = None
    preflight_retries: int = 0
    # #428: profile adjustments in play for this run — steps dropped as
    # inapplicable to the project (learned earlier or during this run),
    # rendered via ProfileAdjustment.describe(). Loud by design: they ride
    # on the run record instead of vanishing into a log line.
    preflight_adjustments: list[str] = Field(default_factory=list)
    # D4 crash reconciliation (One Source of Truth PR 4): this result
    # adopted the PR an earlier attempt opened before its outcome was
    # recorded, instead of creating (or duplicating) one.
    reconciled: bool = False
    # #290: false claims the deterministic check found in the docs and PR
    # body before the PR opened (after the engineer's one retry).
    claim_violations: list[str] = Field(default_factory=list)
    # work-orders-plan-gate D5: the task's work-order checks as evaluated
    # at PR time by the claim gate, rendered "check: status — detail".
    # An "unknown" entry is recorded here and never counts as a pass;
    # empty when the task carries no work order.
    work_order_checks: list[str] = Field(default_factory=list)
    # Repair A round 2: typed receipts for those checks, one per check,
    # bound to the order revision and the tested SHA and tree. Empty when
    # the post-preflight re-evaluation did not run.
    work_order_check_receipts: list[dict[str, Any]] = Field(default_factory=list)
    # The run-level stamp written beside them by the same re-evaluation:
    # the tested SHA and tree the receipts must name (repair A round 3).
    work_order_receipts_stamp: dict[str, Any] | None = None
    # #427: public-API removals / dangling re-exports the API guard found
    # in the change set (after any plan excuse). Non-empty with
    # skipped=True means the guard blocked the PR.
    api_violations: list[str] = Field(default_factory=list)
    # Beta design rule 2: existing test assertions this change drops that
    # neither the task nor the review asked for. Non-empty means the PR was
    # labelled minions:needs-approval and the owner was told which ones.
    held_assertions: list[str] = Field(default_factory=list)
    # pr-claims-verification task 4: the base-test verdict as rendered
    # lines, beside work_order_checks. An "unknown" entry is recorded
    # here and never counts as a pass; empty when the check never ran.
    base_test_checks: list[str] = Field(default_factory=list)
    # pr-claims-verification task 5 (D5): suite counts parsed from the
    # preflight test step — head counts from the patched tree's run,
    # base counts from one counts-only run on the unpatched base tree
    # (attempted only when the head counts parsed). Either may be None:
    # unrecorded, never zero and never a verified pass.
    suite_counts_base: SuiteCounts | None = None
    suite_counts_head: SuiteCounts | None = None
    # pr-claims-verification task 6 (D6): the head SHA the preflight
    # counts above were measured on (preflight's ``tested_sha``). The
    # merge recheck trusts the counts only when this equals the SHA
    # being merged; a mismatch makes the counts read as missing.
    tested_sha: str | None = None
    # Sticky owner agent id (e.g. ``engineer@Demo``) — the seat that opened
    # the PR is accountable for it for the PR's lifetime. The owner sweep
    # re-dispatches THIS exact agent on retry.
    owner_agent_id: str | None = None


def slugify(text: str, max_len: int = 40) -> str:
    """Branch-friendly slug — alphanumerics + dashes, max 40 chars."""
    s = re.sub(r"[^a-zA-Z0-9_]+", "-", text.strip().lower())
    s = re.sub(r"-+", "-", s).strip("-")
    return s[:max_len] or "change"


def branch_name_for_decision(decision: Decision) -> str:
    """Stable branch name that stays unique across repeated sprint summaries."""
    return f"minions/eng/{slugify(decision.summary)}-{str(decision.id)[:8]}"


def branch_name_for_task(decision: Decision, task: SprintTask) -> str:
    """Stable branch name for one refined Task under a sprint Decision."""
    return f"minions/eng/{slugify(task.title)}-{str(task.id)[:8]}"


_MINIONS_RUN_ID_TRAILER = re.compile(r"^Minions-Run-Id:\s*\S+\s*$", re.MULTILINE)


def _branch_has_operator_commits(github: GitHubClient, branch: str) -> bool:
    """True iff a commit this branch adds lacks our ``Minions-Run-Id`` trailer.

    The engineer crew + branch sweeper share this rule: a single
    operator-authored commit (no trailer) makes the branch off-limits
    forever. Prevents the in-place fix path from clobbering manual
    operator edits. Only commits ahead of the default branch count: the
    history the branch shares with it is full of other people's commits.
    """
    try:
        commits = github.list_commits_ahead_of(base=github.get_default_branch(), head=branch)
    except Exception:  # noqa: BLE001 — refuse to act on uncertain state
        return True
    for c in commits:
        message = ((c.get("commit") or {}).get("message")) or ""
        if not _MINIONS_RUN_ID_TRAILER.search(message):
            return True
    return False


# The autonomy conflict step asks the same question before queueing a resolution.
branch_has_operator_commits = _branch_has_operator_commits


def is_forbidden_path(path: str) -> bool:
    # Normalize without stripping the leading dot of dotfiles like '.env'.
    p = path.lower()
    if p.startswith("./"):
        p = p[2:]
    elif p.startswith("/"):
        p = p[1:]
    # Allowlist wins over the `.env` prefix rule — these files are templates,
    # not real secret stores.
    if p in FORBIDDEN_PATH_ALLOWLIST:
        return False
    if any(p.startswith(prefix) for prefix in FORBIDDEN_PATH_PREFIXES):
        return True
    if any(sub in p for sub in FORBIDDEN_PATH_SUBSTRINGS):
        return True
    return any(p.endswith(suffix) for suffix in FORBIDDEN_PATH_SUFFIXES)


# Correction attempts after the first pre-push gate failure (#428). The
# engineer gets the gate output back and may fix its own change set this
# many times within the same run before the run fails loudly.
MAX_PREFLIGHT_CORRECTIONS = 2


def _run_preflight_gate(
    *,
    decision: Decision,
    manifest: Manifest,
    github: GitHubClient,
    api_key: str | None,
    eng_min: MinionAgent,
    allowed_files: list[FilePatch],
    task: SprintTask | None,
    retry_attempt: int,
    adjustment_store: object | None = None,
    target_branch: str | None = None,
    read_branch: str | None = None,
    existing_pr_number: int | None = None,
    is_conflict_resolution: bool = False,
    is_review_response: bool = False,
) -> tuple[list[FilePatch], dict[str, object], str | None]:
    """Validate ``allowed_files`` against the project's gates BEFORE any push.

    In-place runs (a repair or retry on an existing PR, ``target_branch``
    set) are checked against a checkout of the PR's own head, and their
    correction attempts keep the run's mode and read the PR branch. A
    repair that can't be checked out is not pushed unverified: the run
    skips. ``state["tested_sha"]`` is the head the gate ran on, so the push
    can refuse to land on a head that moved since.

    The step list is the project's derived execution profile (#428):
    the approved plan's declared gates win, then the manifest, then the
    repo's CI workflows, then autodetect — minus the steps previous runs
    learned are inapplicable to this project. Steps found inapplicable
    during this run are recorded as profile adjustments (persisted, and
    surfaced on the run record), never as failures and never silently.

    On a genuine gate failure the engineer gets the gate output back for
    up to ``MAX_PREFLIGHT_CORRECTIONS`` correction attempts within the
    same run. Still red after that: the run fails loudly — ``skip_reason``
    carries the failing step and the gate output — and no push or PR
    happens.

    Returns ``(files_to_use, state, skip_reason)``. ``skip_reason`` is
    None on success; otherwise the engineer caller surfaces it as a
    skipped EngineerResult with no PR opened.
    """
    from pathlib import Path

    from minions.preflight.adjustments_store import (
        ProfileAdjustmentStore,
        default_store,
    )
    from minions.preflight.profile import derive_profile
    from minions.preflight.runner import run_preflight
    from minions.working_tree import resolve_working_tree

    state: dict[str, object] = {
        "attempted": True,
        "ok": None,
        "step": None,
        "tail": None,
        "command": None,
        "retries": 0,
        "adjustments": [],
        # Per-step outcomes of the most recent gate run (#427): the PR
        # body's Verification section cites these, never the engineer's
        # own claims about its gates.
        "steps": [],
        "tested_sha": None,
        # Suite counts (pr-claims-verification task 5, D5): head parsed
        # from the most recent gate run's test step; base from one
        # counts-only pass over the unpatched tree, attempted only when
        # the head counts parsed. None = unrecorded.
        "suite_counts_head": None,
        "suite_counts_base": None,
        # Repair A round 2 (Dot, Dec 28): the base run's own per-test
        # receipts (no extra run: the base-counts pass already runs the
        # test step), and whether the checked-out tree was clean at
        # tested_sha. A dirty tree's receipts are never bound to it.
        "test_receipts_base": None,
        "tested_tree_clean": False,
    }
    try:
        cache_dir = Path(__file__).resolve().parents[3] / "data" / "local" / "clones"
        repo_clone = resolve_working_tree(manifest, cache_dir=cache_dir, ref=target_branch)
    except Exception as e:  # noqa: BLE001 — clone failure is the operator's signal
        if target_branch is not None:
            # A repair is only pushed once the repo's own checks pass on it.
            logger.warning("preflight: could not check out %s (%s)", target_branch, e)
            state["ok"] = False
            state["step"] = "checkout"
            state["tail"] = str(e)[-2000:]
            return (
                allowed_files,
                state,
                f"could not check out branch {target_branch!r} to verify the repair, "
                f"so nothing was pushed: {e}",
            )
        logger.warning("preflight: could not resolve working tree (%s); skipping", e)
        state["ok"] = None
        state["attempted"] = False
        return allowed_files, state, None
    state["tested_sha"] = _head_sha(repo_clone)
    state["tested_tree_clean"] = bool(
        isinstance(state["tested_sha"], str)
        and state["tested_sha"]
        and _checkout_is(repo_clone, str(state["tested_sha"]))
    )

    store: ProfileAdjustmentStore = (
        adjustment_store if adjustment_store is not None else default_store()  # type: ignore[assignment]
    )
    profile = derive_profile(
        manifest=manifest,
        repo_root=repo_clone,
        decision=decision,
        store=store,
    )
    config = profile.to_config(manifest.preflight)
    adjustments_seen: list[str] = [a.describe() for a in profile.adjustments]
    state["adjustments"] = adjustments_seen

    # Suite counts, base side (task 5): one counts-only pass over the
    # unpatched base tree, attempted at most once per gate run and only
    # when the head counts parsed — an unparseable head summary means
    # no base pass is attempted at all.
    base_counts_attempted = False

    def _ensure_base_counts() -> None:
        nonlocal base_counts_attempted
        if base_counts_attempted or state["suite_counts_head"] is None:
            return
        base_counts_attempted = True
        base_receipts: dict[str, Any] = {}
        state["suite_counts_base"] = _run_base_suite_counts(
            manifest=manifest, repo_clone=repo_clone, config=config, receipts_out=base_receipts
        )
        state["test_receipts_base"] = base_receipts.get("receipts")

    def _persist(report_adjustments: list) -> None:
        for adjustment in report_adjustments:
            with suppress(Exception):
                store.record(adjustment)
            described = adjustment.describe()
            if described not in adjustments_seen:
                adjustments_seen.append(described)
        state["adjustments"] = adjustments_seen

    files = allowed_files
    attempts = 0
    # Paths a correction attempt tried to sneak outside the allowlist
    # (#427). The partial subset is never adopted; the paths are fed
    # back with the next correction attempt and named if attempts run out.
    pending_rejected: list[str] = []
    report = None
    while True:
        if not pending_rejected:
            report = run_preflight(
                patches=files,
                manifest=manifest,
                repo_clone=repo_clone,
                config_override=config,
            )
            _persist(report.adjustments)
            state["steps"] = [
                {
                    "step": s.step,
                    "command": s.command,
                    "ok": s.ok,
                    "test_receipts": s.test_receipts,
                }
                for s in report.steps
            ]
            # Head suite counts from this attempt's test step (task 5):
            # the most recent gate run is the head that would be pushed,
            # so its counts replace any earlier attempt's.
            from minions.crews.suite_counts import parse_suite_counts

            test_step = next((s for s in report.steps if s.step == "test"), None)
            state["suite_counts_head"] = (
                parse_suite_counts(f"{test_step.stdout_tail}\n{test_step.stderr_tail}")
                if test_step is not None
                else None
            )
            # Repair A round 4 (Dot): the copy preflight actually tested
            # must be the tested SHA plus these patches. A report whose
            # scratch commit differs, or whose scratch was not verified,
            # leaves the evidence unbound (credit only; delivery goes on).
            if getattr(report, "commit_sha", None) != state["tested_sha"] or (
                getattr(report, "scratch_verified", None) is not True
            ):
                state["tested_tree_clean"] = False
            if report.ok:
                state["ok"] = True
                state["retries"] = attempts
                _ensure_base_counts()
                # Repair A round 3: the cache must still be the clean
                # tested SHA after every copy this gate made (attempts and
                # the base pass), or the receipts are not bound to it.
                if state["tested_tree_clean"] and not _checkout_is(
                    repo_clone, str(state["tested_sha"])
                ):
                    state["tested_tree_clean"] = False
                return files, state, None

            failed = report.failed_step
            state["step"] = failed.step if failed else "unknown"
            state["tail"] = (failed.stderr_tail or failed.stdout_tail)[-2000:] if failed else None
            state["command"] = failed.command if failed else None

        # If we have no api_key (e.g. an output_override flow), can't retry.
        if api_key is None:
            state["ok"] = False
            state["retries"] = attempts
            _ensure_base_counts()
            if pending_rejected:
                return (
                    files,
                    state,
                    _allowlist_skip_reason(pending_rejected, attempts=attempts, no_retry=True),
                )
            return (
                files,
                state,
                (
                    f"preflight failed on step '{state['step']}' "
                    f"(command: {state['command'] or 'unavailable \u2014 no command was recorded for this step'}) "
                    "and no api_key for retry\n\n"
                    f"Gate output:\n{state['tail'] or 'unavailable \u2014 no output was captured for this step'}"
                ),
            )

        if attempts >= MAX_PREFLIGHT_CORRECTIONS:
            state["ok"] = False
            state["retries"] = attempts
            _ensure_base_counts()
            if pending_rejected:
                return (
                    files,
                    state,
                    _allowlist_skip_reason(pending_rejected, attempts=attempts, no_retry=False),
                )
            return (
                files,
                state,
                (
                    f"preflight failed on step '{state['step']}' after {attempts} "
                    "correction attempts — operator action required\n\n"
                    f"Command: {state['command'] or 'unavailable \u2014 no command was recorded for this step'}\n"
                    f"Gate output:\n{state['tail'] or 'unavailable \u2014 no output was captured for this step'}"
                ),
            )

        # Correction attempt — feed the gate failure back into the engineer.
        attempts += 1
        retry_output = _run_engineer_llm(
            decision,
            manifest,
            eng_min,
            github,
            read_branch or github.get_repo().default_branch,
            api_key,
            task=task,
            retry_attempt=retry_attempt + attempts,
            is_conflict_resolution=is_conflict_resolution,
            is_review_response=is_review_response,
            existing_pr_number=existing_pr_number,
            preflight_failure=report,
            allowlist_failure=pending_rejected or None,
        )
        state["retries"] = attempts
        retry_allowed, retry_rejected = filter_files(retry_output.files)
        if retry_rejected:
            pending_rejected = retry_rejected
            continue
        if not retry_allowed:
            state["ok"] = False
            _ensure_base_counts()
            return files, state, "preflight retry produced no allowed files"
        files = retry_allowed
        pending_rejected = []


# ---------------------------------------------------------------------------
# Suite counts, base side (pr-claims-verification task 5, design D5)
# ---------------------------------------------------------------------------


def _run_base_suite_counts(
    *,
    manifest: Manifest,
    repo_clone: Any,
    config: Any,
    receipts_out: dict[str, Any] | None = None,
) -> SuiteCounts | None:
    """One counts-only test step run on the unpatched base tree.

    ``repo_clone`` is the working tree the preflight gate resolved at
    the base ref — preflight applies the run's patches only to its own
    scratch copy, so this tree is still unpatched. The profile's test
    step runs once on a scratch copy of it, under preflight's timeout
    and network posture, and its output is parsed with the same parser
    as the head counts. Any failure to make the run (no test step,
    disabled config, tool error) returns None: base counts unrecorded,
    never invented.
    """
    import shutil
    import tempfile
    from pathlib import Path

    from minions.crews.suite_counts import parse_suite_counts
    from minions.preflight.runner import _populate_scratch, _run_step

    if not getattr(config, "enabled", False) or not getattr(config, "test", None):
        return None
    scratch = Path(tempfile.mkdtemp(prefix="minions-base-counts-"))
    try:
        _populate_scratch(repo_clone, scratch)
        pinned = _head_sha(repo_clone)
        verified = bool(pinned) and _scratch_is_pin_plus(scratch, str(pinned), [])
        result = _run_step(
            step="test",
            command=config.test,
            scratch=scratch,
            timeout=config.timeout_seconds,
            network=config.network,
        )
        if receipts_out is not None and verified and isinstance(result.test_receipts, dict):
            # The same run's per-test receipts: the base inventory that
            # full-suite proof compares the head against (repair A).
            receipts_out["receipts"] = result.test_receipts
        return parse_suite_counts(f"{result.stdout_tail}\n{result.stderr_tail}")
    except Exception:  # noqa: BLE001 — an unmade run is unrecorded, not a crash
        logger.warning("suite-counts base pass failed", exc_info=True)
        return None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# ---------------------------------------------------------------------------
# Base-test production runner (pr-claims-verification task 4, design D4)
#
# The evaluator in crews/base_test_check.py is pure and takes an injected
# runner; this is the production runner it injects in a real engineer
# run, built beside _run_preflight_gate from the same machinery: the
# working tree resolved at the base ref (the branch the run read from —
# the default branch for a fresh PR, the PR's own branch for an in-place
# repair, whose change set is then re-evaluated against that head), only
# the test-file patches applied on a scratch copy, and the profile's
# test step run scoped to the changed test files under preflight's
# timeout and network posture.
#
# RED-TEAM ADAPTATION (Claude P4, accepted): where the profile's test
# step is a direct pytest / vitest / go test invocation, the scoped
# command carries a machine-readable reporter so an assertion failure is
# distinguishable from any other failure — pytest --junitxml (a
# testcase's <failure> is an assertion, <error> is an error), vitest
# --reporter=json with --outputFile (per-test status; a suite that fails
# with no per-test results is an error for that file's candidates), and
# go test -json (per-test fail events; a package build failure errors
# every candidate). Where the step's shape cannot carry the reporter
# flags (a chained or scripted command), the runner falls back to the
# spec's log-line parsing of the step's output.
# ---------------------------------------------------------------------------

_BASE_TEST_REPORT_PYTEST = ".minions-base-junit.xml"
_BASE_TEST_REPORT_VITEST = ".minions-base-vitest.json"
_BASE_TEST_REPORT_GO = ".minions-base-go.jsonl"


def _base_test_lines(result: BaseTestResult | None) -> list[str]:
    """The verdict as rendered lines for the run record ([] when not run)."""
    if result is None:
        return []
    from minions.crews.base_test_check import rendered_lines

    return rendered_lines(result)


def _work_order_adds_symbols_for(task: SprintTask | None) -> list[str]:
    """The work order's ``adds_symbols`` (for the unknown-reason record).

    Same carrier as the checks: ``payload["work_order"]["adds_symbols"]``.
    Anything malformed is dropped, like every other work-order field.
    """
    if task is None:
        return []
    order = task.payload.get("work_order")
    if not isinstance(order, dict):
        return []
    raw = order.get("adds_symbols")
    if not isinstance(raw, list):
        return []
    return [s for s in raw if isinstance(s, str) and s]


def _base_test_changes(
    github: GitHubClient,
    files: list[FilePatch],
    *,
    read_branch: str,
) -> list[Any]:
    """The whole change set as TestFileChanges (head vs base content).

    Base content is read from ``read_branch`` — the branch the run
    branched from. An update whose base cannot be read is recorded with
    base == head, so it contributes no candidates: unverified, never
    invented evidence.
    """
    from minions.crews.base_test_check import TestFileChange

    changes: list[Any] = []
    for f in files:
        base: str | None = None
        if f.operation == "update":
            with suppress(Exception):
                base = github.get_text_file(path=f.path, branch=read_branch)
            if base is None:
                base = f.content
        changes.append(TestFileChange(path=f.path, head=f.content, base=base))
    return changes


def _run_base_test_check(
    *,
    github: GitHubClient,
    manifest: Manifest,
    decision: Decision,
    allowed_files: list[FilePatch],
    read_branch: str,
    task: SprintTask | None,
    target_branch: str | None = None,
    run_on_base: Callable[[list[str]], Any] | None = None,
) -> Any:
    """Compute the base-test verdict for this run's change set.

    ``run_on_base`` is the injected runner (tests pass a fake); when it
    is None the production runner is built. Any failure in the wiring
    itself is an ``unknown`` verdict, never a crash and never a pass.
    In-place (repair) runs call this with their own change set and
    ``read_branch`` set to the PR branch, so the verdict is recomputed
    for the repair, not inherited from the original run.
    """
    from minions.crews.base_test_check import BaseTestResult, evaluate_base_tests

    try:
        changes = _base_test_changes(github, allowed_files, read_branch=read_branch)
        runner = run_on_base
        if runner is None:
            runner = _make_base_test_runner(
                manifest=manifest,
                decision=decision,
                allowed_files=allowed_files,
                changes=changes,
                target_branch=target_branch,
            )
        return evaluate_base_tests(
            changes,
            checks=_work_order_checks_for(task),
            run_on_base=runner,
            adds_symbols=_work_order_adds_symbols_for(task),
        )
    except Exception:  # noqa: BLE001 — a broken check is unknown, never a pass
        logger.warning("base-test check failed to run", exc_info=True)
        return BaseTestResult(
            "unknown",
            "the base-test check could not run, so the new tests are unverified",
        )


# ---------------------------------------------------------------------------
# Head-test evidence (test-evidence fix, Dec 28)
#
# The claim gate evaluates a work order's checks BEFORE preflight, with
# no test evidence, so test_passes / base_tests_pass could only read
# unknown — and unknown never counts at sprint close, which made every
# test-carrying order uncountable (go-tally Sprint 5 closed 0/2 with
# both PRs merged in-window). After the preflight gate passes, the
# run re-evaluates the order's checks against the FINAL file set with
# the evidence captured here (crews/test_evidence.py): the final
# preflight test step's own outcome, plus a scoped reporter run of the
# changed test files on the final tree, parsed by the same parsers the
# base-test runner above uses. The re-evaluation replaces the recorded
# results — it is the evaluation the sprint floor reads at close. It
# never blocks the run: preflight already gated the push, and a check
# the evidence cannot decide stays unknown, exactly as before.
# ---------------------------------------------------------------------------

# Bound on test files read while collecting the final tree's defined
# test-case names — the same bound as the post-merge sweep's scan.
_MAX_EVIDENCE_TEST_FILES = 100


def _after_merge_reader(
    github: GitHubClient,
    files: list[FilePatch],
    branch: str,
    repo_files: list[str] | None = None,
) -> tuple[Callable[[str], str | None], list[str]]:
    """(read_file, file_list) for the tree as it would be after merging.

    The repo's files on ``branch`` with the patch's contents overlaid —
    the claim gate's snapshot construction, shared with the
    post-preflight re-evaluation so both evaluations read the same
    tree. ``github.list_files`` may raise; callers treat that as an
    unreadable tree.
    """
    if repo_files is None:
        repo_files = github.list_files(branch=branch)
    by_path = {f.path: f.content for f in files}
    present = set(repo_files)

    def read_file(path: str) -> str | None:
        if path in by_path:
            return by_path[path]
        if path not in present:
            return None
        try:
            return github.get_text_file(path=path, branch=branch)
        except Exception:  # noqa: BLE001 - unreadable is unknown, never a violation
            return None

    after_merge = [*repo_files, *(f.path for f in files if f.path not in present)]
    return read_file, after_merge


def _evidence_revision(checks: list[WorkCheck], evidence: object) -> str:
    """The order revision an evaluation was judged under (see
    ``test_evidence.order_revision``, shared with the sprint floor)."""
    from minions.crews.test_evidence import order_revision

    return order_revision(checks, getattr(evidence, "tree_digest", None))


def _write_fresh_files(
    github: Any,
    *,
    branch: str,
    files: list[FilePatch],
    message: str,
    base_sha: str | None,
) -> tuple[str | None, bool]:
    """Write ``files`` onto a fresh branch, one Contents commit each, and
    return (the last write's commit, whether the writes provably chain).

    Repair A round 5 (Dot): each write's own response names its commit and
    parents. The chain is proven only when every commit's sole parent is
    the previous write (the first one's is ``base_sha``), so no other
    commit landed in between. A client with no write receipt, or any
    break in the chain, is (None, False): delivery goes on, evidence is
    unbound."""
    prev: str | None = base_sha
    chain_ok = bool(files)
    receipt_write = getattr(github, "update_file_commit", None)
    for f in files:
        existing_sha = github.get_file_sha(path=f.path, branch=branch)
        if callable(receipt_write):
            receipt = receipt_write(
                branch=branch, path=f.path, content=f.content, message=message, sha=existing_sha
            )
            sha_now = receipt.get("sha") if isinstance(receipt, dict) else None
            parents = receipt.get("parents") if isinstance(receipt, dict) else None
            if not isinstance(sha_now, str) or parents != [prev]:
                chain_ok = False
            prev = sha_now if isinstance(sha_now, str) else None
        else:
            github.update_file(
                branch=branch, path=f.path, content=f.content, message=message, sha=existing_sha
            )
            chain_ok = False
    return (prev, True) if chain_ok and prev else (None, False)


def _bind_stamp_to_push(
    *,
    stamp: dict[str, Any] | None,
    write_sha: str | None,
    in_place: bool,
    base_sha: str | None,
) -> dict[str, Any] | None:
    """The receipts stamp with the commit this run's own write produced
    (its verified write response), or None."""
    if not isinstance(stamp, dict) or not stamp.get("tested_sha") or not write_sha:
        return None
    if not in_place and base_sha != stamp.get("tested_sha"):
        return None
    return {**stamp, "pushed_head_sha": write_sha}


def _final_or_unknown(
    results: list[CheckResult] | None, checks: list[WorkCheck]
) -> list[CheckResult]:
    """Repair A: when re-evaluation could not run, every check is
    unknown. The claim gate's earlier lines describe the pre-correction
    file set and are never reused."""
    if results is not None:
        return results
    from minions.crews.work_order_checks import CheckResult

    return [
        CheckResult(c, "unknown", "re-evaluation could not run; not reusing gate lines")
        for c in checks
    ]


def _check_receipts(
    results: list[CheckResult],
    *,
    checks: list[WorkCheck],
    evidence: object,
    decision: Decision,
    task: Any,
) -> list[dict[str, Any]]:
    """Typed check receipts (repair A round 2, Dot): one per evaluated
    check, keyed by its exact (kind, arg, text), the order revision, the
    task and decision, and the tested SHA and tree the evidence was
    bound to. The sprint floor reads these, never the rendered text."""
    from minions.crews.test_evidence import order_revision

    tested_sha = getattr(evidence, "tested_sha", None)
    tree = getattr(evidence, "tree_digest", None)
    rev = order_revision(checks, tree)
    return [
        {
            "decision_id": str(decision.id),
            "task_id": str(getattr(task, "id", "") or "") or None,
            "project": decision.project,
            "order_revision": rev,
            "kind": r.check.kind,
            "arg": r.check.arg,
            "text": r.check.text,
            "status": r.status,
            "tested_sha": tested_sha,
            "tree_digest": tree,
        }
        for r in results
    ]


def _reevaluate_work_order_checks(
    *,
    github: GitHubClient,
    files: list[FilePatch],
    branch: str,
    checks: list[WorkCheck],
    evidence: object,
) -> list[CheckResult] | None:
    """Re-evaluate ``checks`` against the final tree, with test evidence.

    None when the tree cannot be read or the evaluation itself breaks;
    the caller then records every check as unknown (repair A: the claim
    gate's earlier lines are never reused). A broken re-evaluation is
    never a pass and never a crash.

    Evidence is bound to the exact tree it was captured from (Dot #747
    point 4): when the evidence carries a tree digest and the file set
    here digests differently — a repair, a correction, a moved head —
    its test verdicts are downgraded to unknown rather than retained
    as final truth, and every test-check line records the evidence
    SHA / tree digest / order revision it was judged under.
    """
    from minions.crews.test_evidence import tree_digest_for
    from minions.crews.work_order_checks import CheckResult, evaluate_work_order_checks

    try:
        expected_digest = getattr(evidence, "tree_digest", None)
        tested_sha = getattr(evidence, "tested_sha", None)
        if not tested_sha:
            # Repair A round 2: no pinned SHA, no verified read; the
            # caller records every check unknown (never a branch read).
            return None
        # Repair A (Dot, Dec 28): the tree is read at the exact SHA the
        # evidence was captured on, never at the moving branch: a branch
        # that moved since preflight would describe a different tree.
        read_file, file_list = _after_merge_reader(github, files, tested_sha)
        ev = evidence
        if expected_digest:
            actual = tree_digest_for([(f.path, f.content) for f in files], tested_sha=tested_sha)
            if actual != expected_digest:
                # Receipts for a different tree decide nothing here.
                ev = _NullEvidence()
        results = evaluate_work_order_checks(
            checks,
            read_file=read_file,
            files=file_list,
            test_evidence=ev,  # type: ignore[arg-type]
        )
        revision = _evidence_revision(checks, evidence)
        annotated: list[CheckResult] = []
        for r in results:
            if r.check.kind in ("test_passes", "base_tests_pass"):
                annotated.append(
                    CheckResult(
                        r.check,
                        r.status,
                        f"{r.detail} [evidence tested_sha={tested_sha or 'none'} "
                        f"tree={expected_digest or 'none'} rev={revision}]",
                    )
                )
            else:
                annotated.append(r)
        return annotated
    except Exception:  # noqa: BLE001 — a broken check is unknown, never a pass
        logger.warning("work-order check re-evaluation failed", exc_info=True)
        return None


class _NullEvidence:
    """Evidence that decides nothing (used when receipts cannot bind)."""

    def test_passed(self, name: str) -> bool | None:
        return None

    def base_tests_passed(self) -> bool | None:
        return None


def _make_head_test_runner(
    *,
    manifest: Manifest,
    decision: Decision,
    allowed_files: list[FilePatch],
    target_branch: str | None,
    pin_sha: str | None = None,
) -> Callable[[], Any] | None:
    """The scoped reporter run on the FINAL tree, or None.

    Mirrors ``_make_base_test_runner``, but the scratch tree is the
    base checkout with the run's FULL final patch set applied — the
    tests execute against the code as it will be pushed — and the
    scoped command covers the changed test files. None when there are
    no changed test files or no test step to scope; the returned
    callable returns None whenever its run cannot be made or parsed.
    """
    from minions.crews.api_surface import is_test_path
    from minions.crews.base_test_check import extract_test_case_names

    test_files = [f.path for f in allowed_files if is_test_path(f.path)]
    if not test_files:
        return None
    names_by_file: dict[str, list[str]] = {}
    for f in allowed_files:
        if f.path in test_files:
            names = extract_test_case_names(f.path, f.content)
            if names:
                names_by_file[f.path] = names

    def run() -> Any:
        import shutil
        import tempfile
        from pathlib import Path

        from minions.preflight.adjustments_store import default_store
        from minions.preflight.profile import derive_profile
        from minions.preflight.runner import _apply_patches, _populate_scratch, _run_step
        from minions.working_tree import resolve_working_tree

        if not pin_sha:
            # Repair A: receipts are bound to the exact tested SHA; with
            # none there is nothing to pin the run to, so no run.
            return None
        try:
            cache_dir = Path(__file__).resolve().parents[3] / "data" / "local" / "clones"
            repo_clone = resolve_working_tree(manifest, cache_dir=cache_dir, ref=pin_sha)
        except Exception:  # noqa: BLE001 — no tree, no run
            logger.warning("head-test runner: could not resolve tree", exc_info=True)
            return None
        if not _checkout_is(repo_clone, pin_sha):
            # The checkout is not the SHA the evidence will be bound to
            # (a moved branch, a failed fetch): its receipts prove nothing.
            logger.warning("head-test runner: checkout is not %s", pin_sha)
            return None
        try:
            profile = derive_profile(
                manifest=manifest,
                repo_root=repo_clone,
                decision=decision,
                store=default_store(),
            )
            config = profile.to_config(manifest.preflight)
        except Exception:  # noqa: BLE001 — no profile, no test step to run
            logger.warning("head-test runner: could not derive profile", exc_info=True)
            return None
        if not config.enabled or not config.test:
            return None
        scoped = _scoped_base_test_command(config.test, test_files)
        if scoped is None:
            return None
        scratch = Path(tempfile.mkdtemp(prefix="minions-head-test-"))
        try:
            if not _checkout_is(repo_clone, pin_sha):
                return None
            _populate_scratch(repo_clone, scratch)
            if not _checkout_is(repo_clone, pin_sha):
                # The checkout moved or changed while it was being copied.
                return None
            _apply_patches(list(allowed_files), scratch)
            if not _scratch_is_pin_plus(scratch, pin_sha, list(allowed_files)):
                logger.warning("head-test runner: scratch tree is not the final tree")
                return None
            result = _run_step(
                step="test",
                command=scoped.command,
                scratch=scratch,
                timeout=config.timeout_seconds,
                network=config.network,
            )
            output = f"{result.stdout_tail}\n{result.stderr_tail}"
            if scoped.reporter == "pytest-junit":
                report = scratch / _BASE_TEST_REPORT_PYTEST
                if not report.exists():
                    return None
                return _parse_pytest_junitxml(report.read_text(errors="replace"))
            if scoped.reporter == "vitest-json":
                report = scratch / _BASE_TEST_REPORT_VITEST
                if not report.exists():
                    return None
                return _parse_vitest_json(
                    report.read_text(errors="replace"),
                    candidates_by_file=names_by_file,
                )
            if scoped.reporter == "go-json":
                report = scratch / _BASE_TEST_REPORT_GO
                if not report.exists():
                    return None
                all_names = [n for names in names_by_file.values() for n in names]
                return _parse_go_test_json(
                    report.read_text(errors="replace"),
                    candidates=all_names,
                    fallback_output=output,
                )
            return _parse_scoped_output_fallback(output, scoped.stack)
        except Exception:  # noqa: BLE001 — an unmade run is no evidence, not a crash
            logger.warning("head-test runner failed", exc_info=True)
            return None
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    return run


def _checkout_is(root: Any, sha: str) -> bool:
    """Whether the working tree at ``root`` is a CLEAN checkout of ``sha``.

    Repair A round 2 (Dot): HEAD alone is not the tree. A tracked file
    modified in place, or an untracked file that is not ignored, would
    be copied into the tested scratch tree, so either means the tree is
    not ``sha``. Ignored files (installed dependencies) are not part of
    the source tree and do not count."""
    import subprocess

    try:
        head = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=all"],
            check=True,
            capture_output=True,
            text=True,
            timeout=60,
        ).stdout.strip()
    except Exception:  # noqa: BLE001 — unreadable is not the pinned SHA
        return False
    return bool(head) and head == sha and not dirty


def _scratch_is_pin_plus(scratch: Any, sha: str, files: list[FilePatch]) -> bool:
    """Whether the WHOLE scratch tree is ``sha`` plus exactly ``files``
    (repair A round 3, Dot): the scratch copy keeps ``.git``, so Git
    itself compares every tracked file against the commit's objects. The
    only differences allowed are the patched paths, each holding exactly
    its patch content; any other modified or untracked file fails."""
    import subprocess
    from pathlib import Path

    root = str(scratch)
    try:
        head = subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout.strip()
        # Re-hash every file rather than trusting copied stat data.
        subprocess.run(
            ["git", "-C", root, "update-index", "-q", "--really-refresh"],
            check=False,
            capture_output=True,
            timeout=120,
        )
        status = subprocess.run(
            ["git", "-C", root, "status", "--porcelain", "--untracked-files=all"],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        ).stdout
    except Exception:  # noqa: BLE001 — unverifiable is not the pinned tree
        return False
    if head != sha:
        return False
    changed = {line[3:].strip().strip('"') for line in status.splitlines() if line.strip()}
    if not changed <= {f.path for f in files}:
        return False
    for f in files:
        try:
            if (Path(root) / f.path).read_text() != f.content:
                return False
        except OSError:
            return False
    return True


def _scratch_digest(scratch: Any, files: list[FilePatch], tested_sha: str) -> str | None:
    """The digest of what the scratch tree ACTUALLY holds at the patched
    paths, read back from disk (repair A round 2): never recomputed from
    the intended patches alone. Anything unreadable is None."""
    from pathlib import Path

    from minions.crews.test_evidence import tree_digest_for

    pairs: list[tuple[str, str]] = []
    for f in files:
        path = Path(scratch) / f.path
        try:
            pairs.append((f.path, path.read_text()))
        except OSError:
            return None
    return tree_digest_for(pairs, tested_sha=tested_sha)


_SELECTOR_SUFFIXES = (".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".go")
_INTERPRETERS = frozenset({"python", "python3", "node", "bun", "deno"})
_TEST_RUNNERS = frozenset({"pytest", "py.test", "vitest", "jest", "mocha"})
_RUNNER_SUBCOMMANDS = frozenset({"run", "test"})
_WHOLE_TREE = frozenset({".", "./", "./..."})


# Repair A round 4 (Dot): no selector found is not proof of the whole
# suite (``--ignore``, ``npm test -- src/unit``, an opaque script or a
# runner config can all select). Full-suite coverage is claimed only for
# a runner invoked on the whole tree with flags known not to select.
_NEUTRAL_FLAGS = frozenset({"-q", "-v", "-vv", "-race", "-count=1"})


def _known_full_suite(command: str | None) -> bool:
    if not command:
        return False
    parts = command.split()
    at = _runner_index(parts)
    if at is None:
        return False
    if parts[0] == "go":
        rest = parts[2:]
        return at == 1 and rest[-1:] == ["./..."] and all(t in _NEUTRAL_FLAGS for t in rest[:-1])
    if at != _runner_start(parts) or parts[at] not in ("pytest", "py.test"):
        return False
    return all(t in _NEUTRAL_FLAGS for t in parts[at + 1 :])


def _runner_start(parts: list[str]) -> int:
    """Where a pytest runner must sit: first, or after ``python -m``."""
    if len(parts) >= 3 and parts[0].rsplit("/", 1)[-1] in _INTERPRETERS and parts[1] == "-m":
        return 2
    return 0


def _runner_index(parts: list[str]) -> int | None:
    """Where the test runner itself sits in a command, or None."""
    for i, tok in enumerate(parts):
        name = tok.rsplit("/", 1)[-1]
        if name in _TEST_RUNNERS:
            return i
        if name == "go" and parts[i + 1 : i + 2] == ["test"]:
            return i + 1
    return None


def _test_command_filtered(command: str | None) -> bool:
    """True when a test command selects a subset (``-k``, ``--deselect``,
    a scoped ``go test -run``): its green result is not the full suite."""
    if not command:
        return True
    if " -k " in f" {command} " or "--deselect" in command or " -k=" in command:
        return True
    # Repair A: a positional selection of a test file or a
    # ``file::test`` node id runs a subset too. A directory (``tests``,
    # ``./...``) may be the whole suite and is left to the inventory
    # check below.
    parts = command.split()
    # Repair A round 3 (Dot): for a test runner itself, ANY positional
    # argument selects a subset (``pytest tests/unit``), since there is
    # no independent proof that the selection is the whole suite. Script
    # runners (npm test, make test, manage.py test) carry no selection.
    runner_at = _runner_index(parts)
    if runner_at is not None:
        for tok in parts[runner_at + 1 :]:
            if tok.startswith("-") or tok in _WHOLE_TREE or tok in _RUNNER_SUBCOMMANDS:
                continue
            return True
    args = parts[1:]
    if parts and parts[0].rsplit("/", 1)[-1] in _INTERPRETERS:
        # ``python manage.py test``: the first positional is the script.
        positional = [i for i, t in enumerate(args) if not t.startswith("-")]
        if positional and args[positional[0] - 1 : positional[0]] != ["-m"]:
            args = args[: positional[0]] + args[positional[0] + 1 :]
    for tok in args:
        if tok.startswith("-"):
            continue
        if "::" in tok or tok.endswith(_SELECTOR_SUFFIXES):
            return True
    if "-run" in command and "-run ./" not in command and "-run=./" not in command:
        # A named -run pattern scopes go tests; ``go test ./...`` has none.
        import re as _re

        m = _re.search(r"-run[= ]+(\S+)", command)
        if m and m.group(1) not in (".", ".*", "./..."):
            return True
    return False


def _receipt_ids(receipts: Any, bucket: str) -> set[str]:
    """One bucket of a receipts dict, preferring full ids."""
    if not isinstance(receipts, dict):
        return set()
    full = receipts.get(f"{bucket}_ids")
    raw = full if isinstance(full, list) and full else receipts.get(bucket)
    return {str(n) for n in raw} if isinstance(raw, list) else set()


def _base_inventory_covered(*, base: Any, head: Any) -> bool:
    """Whether the head receipts cover the base run's executed tests."""
    base_exec = (
        _receipt_ids(base, "passed") | _receipt_ids(base, "failed") | _receipt_ids(base, "errored")
    )
    base_skip = _receipt_ids(base, "skipped")
    head_exec = (
        _receipt_ids(head, "passed") | _receipt_ids(head, "failed") | _receipt_ids(head, "errored")
    )
    head_skip = _receipt_ids(head, "skipped")
    if not base_exec or not head_exec:
        return False
    # A base run with failures or errors is not a usable inventory, and a
    # head run with any is not a full-suite pass.
    if _receipt_ids(base, "failed") or _receipt_ids(base, "errored"):
        return False
    if _receipt_ids(head, "failed") or _receipt_ids(head, "errored"):
        return False
    if not base_exec <= head_exec:
        return False
    # Skips on the head are allowed only where the base skipped too.
    return head_skip <= base_skip


def _capture_head_test_evidence(
    *,
    manifest: Manifest,
    decision: Decision,
    github: GitHubClient,
    allowed_files: list[FilePatch],
    read_branch: str,
    target_branch: str | None,
    preflight_state: dict[str, object],
    run_head_tests: Callable[[], Any] | None = None,
    checks: list[WorkCheck] | None = None,
) -> Any:
    """Build the final head's ``HeadTestEvidence``. Never raises.

    Receipts come FIRST from the actual final-preflight test step:
    ``preflight_state["steps"]`` carries that step's parsed per-test
    execution receipts (the runner attached a machine-readable reporter
    to the step itself). The bounded scoped reporter run is used ONLY
    when a named ``test_passes`` check needs a test those receipts do
    not decide AND the exact tree is verified (a ``tested_sha`` plus
    the final file set's digest). When the order carries no test check
    at all, neither the scoped run nor any test-file scan happens
    (Dot #747 point 1 waste fix). A definition is never evidence, so
    no definition scan is performed at all.
    """
    from minions.crews.test_evidence import HeadTestEvidence, tree_digest_for

    steps = preflight_state.get("steps")
    test_step = (
        next((s for s in steps if isinstance(s, dict) and s.get("step") == "test"), None)
        if isinstance(steps, list)
        else None
    )
    suite_passed: bool | None = None
    command: str | None = None
    receipts: dict[str, Any] = {}
    if test_step is not None:
        if test_step.get("ok") is not None:
            suite_passed = bool(test_step.get("ok"))
        command = test_step.get("command")  # type: ignore[assignment]
        raw_receipts = test_step.get("test_receipts")
        if isinstance(raw_receipts, dict):
            receipts = raw_receipts

    if receipts and (receipts.get("failed") or receipts.get("errored")):
        # Repair A round 3: a failed or errored head receipt is a real
        # failure, whatever the wrapper's exit code said (``|| true``).
        suite_passed = False
    _raw_sha = preflight_state.get("tested_sha")
    tested_sha: str | None = _raw_sha if isinstance(_raw_sha, str) else None
    if preflight_state.get("tested_tree_clean") is not True:
        # Repair A round 2: receipts from a dirty or unverified tree are
        # not bound to tested_sha; the evidence is unbound (unknown).
        tested_sha = None
    digest = tree_digest_for([(f.path, f.content) for f in allowed_files], tested_sha=tested_sha)

    def _names(key: str) -> set[str]:
        raw = receipts.get(key) or []
        return {str(n) for n in raw} if isinstance(raw, list) else set()

    passed = _names("passed")
    failed = _names("failed")
    errored = _names("errored")
    skipped = _names("skipped")
    passed_ids = _names("passed_ids")
    failed_ids = _names("failed_ids")
    errored_ids = _names("errored_ids")
    skipped_ids = _names("skipped_ids")

    # Base coverage (repair A round 2, Dot): the full unfiltered step
    # ran, and every test the BASE run executed (its own receipts, the
    # independently collected inventory) has an executed outcome on the
    # head. A base test missing on the head, or skipped on the head but
    # executed on base, is not proven to have run: unknown. A head skip
    # is allowed only where the base skipped the same test too (the
    # pre-existing skip policy). Counts alone never prove coverage.
    base_cov = _base_inventory_covered(
        base=preflight_state.get("test_receipts_base"), head=receipts
    )
    base_coverage_complete = bool(
        receipts
        and suite_passed is not None
        and not _test_command_filtered(command)
        and _known_full_suite(command)
        and base_cov
    )

    # Which named tests still need a verdict?
    named_needed: list[str] = []
    if checks is None:
        named_needed = ["*"]  # legacy callers: preserve the injected-runner path
    else:
        for c in checks:
            if c.kind == "test_passes" and c.arg:
                decided = (
                    c.arg in passed or c.arg in failed or c.arg in passed_ids or c.arg in failed_ids
                )
                if not decided:
                    named_needed.append(c.arg)
    needs_test_evidence = checks is None or any(
        c.kind in ("test_passes", "base_tests_pass") for c in checks
    )

    if named_needed and needs_test_evidence and tested_sha:
        runner = run_head_tests
        if runner is None:
            runner = _make_head_test_runner(
                manifest=manifest,
                decision=decision,
                allowed_files=allowed_files,
                target_branch=target_branch,
                pin_sha=tested_sha,
            )
        if runner is not None:
            with suppress(Exception):
                run = runner()
                if run is not None:
                    passed.update(str(n) for n in run.passed)
                    failed.update(str(n) for n in run.failed_assertion)
                    errored.update(str(n) for n in run.error_texts())
                    skipped.update(str(n) for n in getattr(run, "skipped", ()) or ())
                    ids = getattr(run, "execution_ids", {}) or {}
                    status_by_name = {}
                    for n in run.passed:
                        status_by_name[str(n)] = "passed_ids"
                    for n in run.failed_assertion:
                        status_by_name[str(n)] = "failed_ids"
                    for n in getattr(run, "skipped", ()) or ():
                        status_by_name[str(n)] = "skipped_ids"
                    for n in run.error_texts():
                        status_by_name[str(n)] = "errored_ids"
                    for name, bucket in status_by_name.items():
                        full = ids.get(name) if isinstance(ids, dict) else None
                        if full:
                            {
                                "passed_ids": passed_ids,
                                "failed_ids": failed_ids,
                                "skipped_ids": skipped_ids,
                                "errored_ids": errored_ids,
                            }[bucket].add(str(full))
    return HeadTestEvidence(
        tested_sha=tested_sha,
        suite_passed=suite_passed,
        passed=frozenset(passed),
        failed=frozenset(failed),
        errored=frozenset(errored),
        skipped=frozenset(skipped),
        passed_ids=frozenset(passed_ids),
        failed_ids=frozenset(failed_ids),
        errored_ids=frozenset(errored_ids),
        skipped_ids=frozenset(skipped_ids),
        tree_digest=digest,
        base_coverage_complete=base_coverage_complete,
    )


def _make_base_test_runner(
    *,
    manifest: Manifest,
    decision: Decision,
    allowed_files: list[FilePatch],
    changes: list[Any],
    target_branch: str | None,
) -> Callable[[list[str]], Any] | None:
    """The production BaseRunner: run the new tests on the base tree.

    Lazy: nothing is resolved or executed until the evaluator calls the
    runner (exempt and candidate-less change sets never call it). The
    runner returns None whenever the run cannot be made — no test step,
    checkout failure, missing tool, unparseable output — which the
    evaluator records as unknown.
    """
    from minions.crews.api_surface import is_test_path
    from minions.crews.base_test_check import extract_candidates

    patches_by_path = {f.path: f for f in allowed_files}
    candidates_by_file: dict[str, list[str]] = {}
    for change in changes:
        if is_test_path(change.path):
            names = extract_candidates([change])
            if names:
                candidates_by_file[change.path] = names

    def run_on_base(files: list[str]) -> Any:
        import shutil
        import tempfile
        from pathlib import Path

        from minions.preflight.adjustments_store import default_store
        from minions.preflight.profile import derive_profile
        from minions.preflight.runner import _apply_patches, _populate_scratch, _run_step
        from minions.working_tree import resolve_working_tree

        test_patches = [patches_by_path[p] for p in files if p in patches_by_path]
        if not test_patches:
            return None
        try:
            cache_dir = Path(__file__).resolve().parents[3] / "data" / "local" / "clones"
            repo_clone = resolve_working_tree(manifest, cache_dir=cache_dir, ref=target_branch)
        except Exception:  # noqa: BLE001 — no base tree, no run
            logger.warning("base-test runner: could not resolve base tree", exc_info=True)
            return None
        try:
            profile = derive_profile(
                manifest=manifest,
                repo_root=repo_clone,
                decision=decision,
                store=default_store(),
            )
            config = profile.to_config(manifest.preflight)
        except Exception:  # noqa: BLE001 — no profile, no test step to run
            logger.warning("base-test runner: could not derive profile", exc_info=True)
            return None
        if not config.enabled or not config.test:
            return None
        scoped = _scoped_base_test_command(config.test, [f.path for f in test_patches])
        if scoped is None:
            return None
        scratch = Path(tempfile.mkdtemp(prefix="minions-base-test-"))
        try:
            _populate_scratch(repo_clone, scratch)
            _apply_patches(test_patches, scratch)
            result = _run_step(
                step="test",
                command=scoped.command,
                scratch=scratch,
                timeout=config.timeout_seconds,
                network=config.network,
            )
            output = f"{result.stdout_tail}\n{result.stderr_tail}"
            if scoped.reporter == "pytest-junit":
                report = scratch / _BASE_TEST_REPORT_PYTEST
                if not report.exists():
                    return None
                return _parse_pytest_junitxml(report.read_text(errors="replace"))
            if scoped.reporter == "vitest-json":
                report = scratch / _BASE_TEST_REPORT_VITEST
                if not report.exists():
                    return None
                return _parse_vitest_json(
                    report.read_text(errors="replace"),
                    candidates_by_file=candidates_by_file,
                )
            if scoped.reporter == "go-json":
                report = scratch / _BASE_TEST_REPORT_GO
                if not report.exists():
                    return None
                all_candidates = [n for names in candidates_by_file.values() for n in names]
                return _parse_go_test_json(
                    report.read_text(errors="replace"),
                    candidates=all_candidates,
                    fallback_output=output,
                )
            return _parse_scoped_output_fallback(output, scoped.stack)
        except Exception:  # noqa: BLE001 — an unmade run is unknown, not a crash
            logger.warning("base-test runner failed", exc_info=True)
            return None
        finally:
            shutil.rmtree(scratch, ignore_errors=True)

    return run_on_base


class _ScopedCommand:
    """A test-step command scoped to files, with its parse strategy."""

    def __init__(self, command: str, stack: str, reporter: str) -> None:
        self.command = command
        self.stack = stack
        self.reporter = reporter


def _detect_test_stack(command: str) -> str | None:
    c = command.lower()
    if "pytest" in c:
        return "pytest"
    if "vitest" in c:
        return "vitest"
    if re.search(r"\bgo\s+test\b", c):
        return "go"
    if "jest" in c:
        return "jest"
    return None


def _go_packages(files: list[str]) -> list[str]:
    """The go packages holding ``files``: ``./<dir>`` per directory."""
    packages: list[str] = []
    for path in files:
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        package = f"./{parent}" if parent else "."
        if package not in packages:
            packages.append(package)
    return packages


def _scoped_base_test_command(test_command: str, files: list[str]) -> _ScopedCommand | None:
    """Scope the profile's test step to the changed test files.

    Returns the command to run, the stack, and the reporter strategy:
    a machine-readable reporter when the step is a direct invocation
    that can carry the flags (the red-team adaptation named above),
    otherwise ``fallback`` log-line parsing of the plain scoped run.
    None when no stack is recognisable at all.
    """
    import shlex

    stack = _detect_test_stack(test_command)
    if stack is None or not files:
        return None
    quoted = " ".join(shlex.quote(f) for f in files)
    try:
        tokens = shlex.split(test_command)
    except ValueError:
        tokens = []
    chained = any(sep in test_command for sep in ("&&", ";", "|", ">", "<", "`", "$("))
    has_reporter = any(
        flag in test_command for flag in ("--junitxml", "--reporter", "--outputFile", " -json")
    )
    direct = False
    if tokens and not chained:
        if stack == "pytest":
            direct = "pytest" in tokens or any(
                tokens[i : i + 2] == ["-m", "pytest"] for i in range(len(tokens) - 1)
            )
        elif stack == "vitest":
            direct = "vitest" in tokens
        elif stack == "go":
            direct = tokens[:2] == ["go", "test"]
    if direct and not has_reporter:
        if stack == "pytest":
            return _ScopedCommand(
                f"{test_command} --junitxml={_BASE_TEST_REPORT_PYTEST} {quoted}",
                stack,
                "pytest-junit",
            )
        if stack == "vitest":
            command = test_command
            if "run" not in tokens:
                command = test_command.replace("vitest", "vitest run", 1)
            return _ScopedCommand(
                f"{command} --reporter=json --outputFile={_BASE_TEST_REPORT_VITEST} {quoted}",
                stack,
                "vitest-json",
            )
        if stack == "go":
            packages = " ".join(shlex.quote(p) for p in _go_packages(files))
            return _ScopedCommand(
                f"{test_command} -json {packages} > {_BASE_TEST_REPORT_GO}",
                stack,
                "go-json",
            )
    # Fallback: the spec's scoped log-line run (D4 step 4).
    if stack == "pytest":
        return _ScopedCommand(f"{test_command} -rf {quoted}", stack, "fallback")
    if stack in ("vitest", "jest"):
        return _ScopedCommand(f"{test_command} {quoted}", stack, "fallback")
    if stack == "go":
        packages = " ".join(shlex.quote(p) for p in _go_packages(files))
        return _ScopedCommand(f"{test_command} -v {packages}", stack, "fallback")
    return None


def _parse_pytest_junitxml(text: str) -> Any:
    """Per-test outcomes from pytest's JUnit XML.

    A testcase's ``<failure>`` child is an assertion failure; an
    ``<error>`` child is an error (collection/import/setup), recorded
    with its text. Anything unparseable returns None.
    """
    import xml.etree.ElementTree as ET

    from minions.crews.base_test_check import BaseRun

    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    failed: list[str] = []
    passed: list[str] = []
    skipped: list[str] = []
    errored: dict[str, str] = {}
    execution_ids: dict[str, str] = {}
    seen = False
    for case in root.iter("testcase"):
        name = case.get("name")
        if not name:
            continue
        seen = True
        classname = case.get("classname")
        execution_ids[name] = f"{classname}::{name}" if classname else name
        failure = case.find("failure")
        error = case.find("error")
        if failure is not None:
            failed.append(name)
        elif error is not None:
            errored[name] = ((error.get("message") or "") + "\n" + (error.text or ""))[:500]
        elif case.find("skipped") is not None:
            # A skipped testcase did NOT execute: it is a skipped
            # receipt, never a pass (Dot #747 probe 1).
            skipped.append(name)
        else:
            passed.append(name)
    if not seen:
        return None
    return BaseRun(
        failed_assertion=failed, errored=errored, passed=passed,
        skipped=skipped, execution_ids=execution_ids,
    )  # fmt: skip


def _parse_vitest_json(text: str, *, candidates_by_file: dict[str, list[str]]) -> Any:
    """Per-test outcomes from vitest's JSON reporter.

    ``assertionResults`` carry each test's status: ``failed`` is an
    assertion failure (vitest's JSON does not separate assertion from
    other per-test failures; suite-level failures — a file that could
    not even run — arrive as a failed ``testResults`` entry with no
    assertion results and are recorded as errors for that file's
    candidates). Unparseable output returns None.
    """
    from minions.crews.base_test_check import BaseRun

    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    suites = data.get("testResults") if isinstance(data, dict) else None
    if not isinstance(suites, list):
        return None
    failed: list[str] = []
    passed: list[str] = []
    skipped: list[str] = []
    errored: dict[str, str] = {}
    execution_ids: dict[str, str] = {}
    seen = False
    for suite in suites:
        if not isinstance(suite, dict):
            continue
        results = suite.get("assertionResults")
        if isinstance(results, list) and results:
            for entry in results:
                if not isinstance(entry, dict):
                    continue
                title = entry.get("title")
                if not isinstance(title, str) or not title:
                    continue
                seen = True
                suite_name = str(suite.get("name") or "")
                execution_ids[title] = f"{suite_name}::{title}" if suite_name else title
                status = entry.get("status")
                if status == "passed":
                    passed.append(title)
                elif status == "failed":
                    failed.append(title)
                elif status in ("skipped", "pending", "todo"):
                    skipped.append(title)
            continue
        if suite.get("status") == "failed":
            suite_path = str(suite.get("name") or "")
            message = str(suite.get("message") or "test file failed to run")[:500]
            for path, names in candidates_by_file.items():
                if suite_path.endswith(path):
                    seen = True
                    for name in names:
                        errored[name] = message
    if not seen:
        return None
    return BaseRun(
        failed_assertion=failed,
        errored=errored,
        passed=passed,
        skipped=skipped,
        execution_ids=execution_ids,
    )


def _parse_go_test_json(text: str, *, candidates: list[str], fallback_output: str = "") -> Any:
    """Per-test outcomes from ``go test -json``.

    A test's ``fail`` action is an assertion failure (its output rides
    along as the record). A package-level ``fail`` with a build/setup
    failure in the output — or no test events at all on a failed run —
    errors every candidate: the tests never executed. Output with no
    parseable events returns None.
    """
    from minions.crews.base_test_check import BaseRun

    failed: list[str] = []
    passed: list[str] = []
    skipped: list[str] = []
    outputs: dict[str, list[str]] = {}
    package_output: list[str] = []
    package_failed = False
    seen_event = False
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or "Action" not in event:
            continue
        seen_event = True
        action = event.get("Action")
        test = event.get("Test")
        output = event.get("Output") or ""
        if action == "output":
            if isinstance(test, str) and test:
                outputs.setdefault(test, []).append(str(output))
            else:
                package_output.append(str(output))
        elif action == "fail" and isinstance(test, str) and test:
            if test not in failed:
                failed.append(test)
        elif action == "pass" and isinstance(test, str) and test:
            if test not in passed:
                passed.append(test)
        elif action == "skip" and isinstance(test, str) and test:
            if test not in skipped:
                skipped.append(test)
        elif action == "fail" and not test:
            package_failed = True
    if not seen_event:
        return None
    combined = "".join(package_output) + fallback_output
    build_failed = "build failed" in combined or "setup failed" in combined
    errored: dict[str, str] = {}
    if candidates and (build_failed or (package_failed and not failed and not passed)):
        evidence = ("".join(package_output) or fallback_output)[:500]
        errored = dict.fromkeys(candidates, evidence)
    return BaseRun(
        failed_assertion=failed,
        errored=errored,
        passed=passed,
        skipped=skipped,
        execution_ids={n: n for n in [*passed, *failed, *skipped]},
    )


_GO_FALLBACK_RE = re.compile(r"^---\s+(FAIL|PASS):\s+(\w+)", re.MULTILINE)
_PYTEST_FALLBACK_RE = re.compile(r"^(FAILED|ERROR)\s+(\S+)", re.MULTILINE)
_VITEST_FALLBACK_RE = re.compile(r"^\s*[✓✔]\s+(.+?)\s*$|^\s*[×✕]\s+(.+?)\s*$", re.MULTILINE)


def _parse_scoped_output_fallback(output: str, stack: str) -> Any:
    """The spec's log-line parsing (D4), when no reporter could be carried.

    pytest ``-rf`` FAILED/ERROR lines, ``go test -v`` --- FAIL/PASS
    lines, vitest/jest ✓/× listing lines. Nothing recognised → None →
    the verdict is unknown.
    """
    from minions.crews.base_test_check import BaseRun

    failed: list[str] = []
    passed: list[str] = []
    errored: dict[str, str] = {}
    if stack == "go":
        for verdict, name in _GO_FALLBACK_RE.findall(output):
            (failed if verdict == "FAIL" else passed).append(name)
    elif stack == "pytest":
        for kind, nodeid in _PYTEST_FALLBACK_RE.findall(output):
            name = nodeid.split("::")[-1]
            if kind == "FAILED":
                failed.append(name)
            else:
                errored[name] = f"pytest reported ERROR for {nodeid}"
    elif stack in ("vitest", "jest"):
        for passed_name, failed_name in _VITEST_FALLBACK_RE.findall(output):
            if passed_name:
                passed.append(passed_name.strip())
            elif failed_name:
                failed.append(failed_name.strip())
    if not failed and not passed and not errored:
        return None
    return BaseRun(failed_assertion=failed, errored=errored, passed=passed)


def base_test_hold_comment(result: Any) -> str:
    """The hold comment for a base-test fail: the tests that passed on base."""
    from minions.crews.assertion_guard import MAX_LISTED

    passed = list(result.passed_on_base)
    shown = passed[:MAX_LISTED]
    more = len(passed) - len(shown)
    lines = "\n".join(f"- `{name}`" for name in shown)
    tail = f"\n- and {more} more" if more > 0 else ""
    return (
        "⏸️ **Held for your approval: new tests pass without the change**\n\n"
        "These new tests were run against the base code (before this change) "
        "and passed there too, so they do not test what this pull request "
        "changes. This pull request won't be merged automatically.\n\n"
        f"{lines}{tail}\n\n"
        "Merge it if the tests are still worth having, or request changes "
        "so the tests fail on the old code first."
    )


def _hold_for_base_tests(github: GitHubClient, number: int, result: Any) -> None:
    """Label the PR so nothing merges it automatically, and say why.

    The same ensure-label + comment path as _hold_for_changed_assertions.
    """
    from minions.crews.assertion_guard import HOLD_LABEL

    try:
        github.ensure_label(
            name=HOLD_LABEL, color="d93f0b", description="Waiting for the owner's approval"
        )
        github.add_labels(number=number, labels=[HOLD_LABEL])
        github.comment_on_pull_request(number=number, body=base_test_hold_comment(result))
    except Exception:  # noqa: BLE001 - logged; the run record still names the hold
        logger.warning("could not hold PR #%s for base-test fail", number, exc_info=True)


class RepairHeadMovedError(RuntimeError):
    """The PR branch moved after the repair was verified; nothing was pushed."""


def _commit_in_place(
    github: GitHubClient,
    *,
    branch: str,
    files: list[FilePatch],
    message: str,
    expected_head: str | None,
) -> str:
    """Land an in-place change set as ONE commit on ``branch``.

    One commit means CI runs once, on the whole change, instead of once per
    file on half-patched trees (wordtally #5 got five). The commit's parent
    is the head the preflight verified, and the ref update is not forced,
    so a branch that moved in between refuses the push rather than landing
    an unverified combination.
    """
    head = github.get_branch_ref(branch).sha
    if expected_head is not None and head != expected_head:
        raise RepairHeadMovedError(
            f"branch {branch!r} moved from {expected_head[:12]} to {head[:12]} "
            "after the repair was verified; nothing was pushed"
        )
    tree = github.create_tree(
        base_tree=github.get_commit_tree_sha(head),
        entries=[
            {"path": f.path, "mode": "100644", "type": "blob", "content": f.content} for f in files
        ],
    )
    sha = github.create_commit(message=message, tree=tree, parents=[head])
    github.update_branch_ref(branch=branch, sha=sha)
    return sha


def _comment_repair_not_pushed(
    github: GitHubClient, pr_number: int, state: dict[str, object], reason: str
) -> None:
    """Say on the PR that a repair attempt was held back, and why. Best effort."""
    step = state.get("step") or "a check"
    tail = str(state.get("tail") or "").strip()
    body = (
        "🛑 **Repair attempt not pushed**\n\n"
        f"The crew's fix for the requested changes did not pass `{step}` on this "
        "branch, so nothing was pushed. The branch is unchanged."
    )
    if tail:
        body += (
            "\n\n<details><summary>Check output</summary>\n\n```\n"
            + tail[-1500:]
            + "\n```\n</details>"
        )
    del reason
    with suppress(Exception):
        github.comment_on_pull_request(number=pr_number, body=body)


def _head_sha(repo_clone: object) -> str | None:
    """The commit a preflight checkout is on, or None when unreadable."""
    import subprocess

    try:
        out = subprocess.run(
            ["git", "-C", str(repo_clone), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except Exception:  # noqa: BLE001 - no sha, no head check
        return None
    return out.stdout.strip() or None


PR_BODY_NAME = "PR description.md"  # the PR body, checked like a doc file


def claim_violations(
    files: list[FilePatch],
    pr_body: str,
    github: GitHubClient,
    branch: str,
    *,
    work_order_checks: list[WorkCheck] | None = None,
    check_results_out: list[CheckResult] | None = None,
) -> list[str] | None:
    """False claims in the docs and PR body, against the repo as it would
    be after merging (#290). None when the repo tree can't be read: unknown,
    not clean.

    When the run's task carries a work order (``work_order_checks``), its
    DONE WHEN checks are evaluated against the same post-merge snapshot
    (work-orders-plan-gate D5): a failed check is a claim violation here,
    and every result is appended to ``check_results_out`` so the caller
    can record the unknowns on the run — an unknown is never a pass.
    Test checks get no evidence provider at this site: the claim gate
    runs before preflight and before the PR exists, so no test-run
    record for this head exists yet and they evaluate to unknown.
    """
    from minions.crews.pr_reviewer import _is_doc_file, find_unverifiable_claims

    try:
        repo_files = github.list_files(branch=branch)
    except Exception:  # noqa: BLE001 - no tree, no verdict
        return None
    protected: bool | None = None
    with suppress(Exception):
        protected = github.branch_protected(branch)
    pr_files: list[dict[str, object]] = []
    for f in files:
        entry: dict[str, object] = {"filename": f.path, "status": "added", "patch": ""}
        if _is_doc_file(f.path):
            old = None
            if f.operation == "update":
                with suppress(Exception):
                    old = github.get_text_file(path=f.path, branch=branch)
            before = set((old or "").splitlines())
            added = [line for line in f.content.splitlines() if line not in before]
            entry["patch"] = "\n".join("+" + line for line in added)
            entry["status"] = "modified" if old is not None else "added"
        pr_files.append(entry)
    pr_files.append(
        {
            "filename": PR_BODY_NAME,
            "status": "added",
            "patch": "\n".join("+" + line for line in pr_body.splitlines()),
        }
    )
    found = find_unverifiable_claims(
        pr_files, repo_files, branch_protected=protected, branch=branch
    )
    from minions.crews.change_claims import change_claim_violations

    # First-user test B2: the body's account of the change must match it.
    found = [*found, *change_claim_violations(pr_body, files)]

    # Beta R7 (ts-tally #4): a doc example may only import what the project
    # exports, as it will be after the merge.
    from minions.crews.doc_examples import doc_example_violations

    _read_after_merge, after_merge = _after_merge_reader(
        github, files, branch, repo_files=repo_files
    )

    with suppress(Exception):
        found = [*found, *doc_example_violations(files, _read_after_merge)]

    if work_order_checks:
        from minions.crews.work_order_checks import check_failures, evaluate_work_order_checks

        try:
            # The post-merge tree: the repo's files plus the ones this patch
            # creates. Without the new ones an `exports` check on a symbol
            # the patch adds in a new file always failed (go-tally
            # FormatMoney in format_money.go, Sprint 0 and Sprint 1, Dec 26).
            results = evaluate_work_order_checks(
                work_order_checks, read_file=_read_after_merge, files=after_merge
            )
        except Exception:  # noqa: BLE001 - a broken check never crashes the gate
            logger.warning("work-order check evaluation failed", exc_info=True)
            results = []
        if check_results_out is not None:
            check_results_out.extend(results)
        found = [*found, *check_failures(results)]
    return [v.replace(f"`{PR_BODY_NAME}`", "The PR description") for v in found]


def _record_guardrail_block(
    decision: Decision,
    manifest: Manifest,
    *,
    crew: str,
    agent: str,
    run_prefix: str,
    items: list[str],
    reason: str,
) -> None:
    """A guardrail stop, in the project's own activity feed. Never raises."""
    try:
        from datetime import UTC, datetime

        from minions.activity import ActivityEntry, append

        append(
            ActivityEntry(
                timestamp=datetime.now(tz=UTC),
                event="guardrail_blocked",
                run_id=f"{run_prefix}-{decision.id}",
                crew=crew,
                project=manifest.name,
                decision_id=str(decision.id),
                agents=(agent, "engineer"),
                error=reason[:200],
                tenant_id=manifest.tenant_id,
                extra={"claims": [v[:200] for v in items[:5]]},
            )
        )
    except Exception:  # noqa: BLE001
        logger.debug("guardrail activity entry failed", exc_info=True)


def _record_claim_block(
    decision: Decision, manifest: Manifest, violations: list[str], reason: str
) -> None:
    """The claim-check stop, in the project's own activity feed (#290)."""
    _record_guardrail_block(
        decision,
        manifest,
        crew="guardrail:claim_check",
        agent="claim_check",
        run_prefix="claim-check",
        items=violations,
        reason=reason,
    )


def _format_claims(violations: list[str]) -> str:
    """Claim violations with stable per-run ids (#423): ``[claim-1]``,
    ``[claim-2]``, ... in the order the claim check reported them, so an
    escalation names the claim it means instead of "the named claim"."""
    return "; ".join(f"[claim-{i}] {v}" for i, v in enumerate(violations, start=1))


def _work_order_checks_for(task: SprintTask | None) -> list[WorkCheck]:
    """The task's work-order DONE WHEN checks (work-orders-plan-gate D1/D5).

    Refinement stamps them as dicts under ``payload["work_order"]["checks"]``;
    an entry that no longer parses is dropped, like every other malformed
    work-order field. No task / no order / no checks → empty: the claim
    gate then behaves exactly as it did before work orders.
    """
    if task is None:
        return []
    order = task.payload.get("work_order")
    if not isinstance(order, dict):
        return []
    raw = order.get("checks")
    if not isinstance(raw, list):
        return []
    from minions.models.sprint_plan import WorkCheck

    out: list[WorkCheck] = []
    for entry in raw:
        with suppress(Exception):
            out.append(WorkCheck.model_validate(entry))
    return out


def _run_claim_gate(
    *,
    decision: Decision,
    manifest: Manifest,
    github: GitHubClient,
    api_key: str | None,
    eng_min: MinionAgent,
    output: EngineerOutput,
    allowed_files: list[FilePatch],
    base_branch: str,
    task: SprintTask | None,
    retry_attempt: int,
    existing_pr_number: int | None,
) -> tuple[EngineerOutput, list[FilePatch], list[str] | None, str | None]:
    """Check the PR's claims before it exists; on failure, retry once (#290).

    Returns ``(output, files, violations, skip_reason)``; violations is None
    when the repo tree couldn't be read (unchecked). A second failure
    opens no PR: a claim about CI, protection or files the repo lacks is
    false today, whatever later sprints plan.

    The task's work-order checks ride the same gate (work-orders-plan-gate
    D5): a failed check is a claim violation like any other, and every
    check result — pass, fail or unknown — is rendered onto the returned
    output's ``work_order_check_results`` for the run record.
    """
    order_checks = _work_order_checks_for(task)
    check_results: list[CheckResult] = []
    violations = claim_violations(
        allowed_files,
        output.pr_body,
        github,
        base_branch,
        work_order_checks=order_checks,
        check_results_out=check_results,
    )
    output.work_order_check_results = [r.render() for r in check_results]
    if not violations:
        return output, allowed_files, violations, None
    logger.warning("claim check failed for %s: %s", decision.id, "; ".join(violations))
    if api_key is None:
        return (
            output,
            allowed_files,
            violations,
            ("claim check failed and no api_key for retry: " + _format_claims(violations)),
        )
    retry = _run_engineer_llm(
        decision,
        manifest,
        eng_min,
        github,
        base_branch,
        api_key,
        task=task,
        retry_attempt=retry_attempt + 1,
        existing_pr_number=existing_pr_number,
        claim_failure=violations,
    )
    retry_files, retry_rejected = filter_files(retry.files)
    if retry_rejected:
        # A retry that steps outside the allowlist is a failed retry —
        # the allowed subset is never pushed on its own (#427).
        return (
            output,
            allowed_files,
            violations,
            (
                "claim-check retry produced files outside the file allowlist "
                f"({', '.join(retry_rejected)}); no PR opened"
            ),
        )
    if not retry_files:
        return output, allowed_files, violations, "claim-check retry produced no allowed files"
    retry_results: list[CheckResult] = []
    again = claim_violations(
        retry_files,
        retry.pr_body,
        github,
        base_branch,
        work_order_checks=order_checks,
        check_results_out=retry_results,
    )
    retry.work_order_check_results = [r.render() for r in retry_results]
    if not again:
        return retry, retry_files, again, None
    return (
        retry,
        retry_files,
        again,
        ("claim check failed twice; no PR opened: " + _format_claims(again)),
    )


def filter_files(files: list[FilePatch]) -> tuple[list[FilePatch], list[str]]:
    allowed: list[FilePatch] = []
    rejected: list[str] = []
    for f in files[:MAX_FILES_PER_PR]:
        if is_forbidden_path(f.path):
            rejected.append(f.path)
        else:
            allowed.append(f)
    # Over-cap files are named as rejected too (#427): a path the
    # orchestrator drops must never vanish silently — under the old
    # slice they did, and a partial change set reached the PR.
    rejected.extend(f.path for f in files[MAX_FILES_PER_PR:])
    return allowed, rejected


# Regeneration attempts when the engineer's change set steps outside the
# file allowlist (#427). Same bound as the preflight correction loop: the
# engineer is told exactly which paths were rejected and must produce the
# complete change set again inside the allowed set.
MAX_ALLOWLIST_REGENERATIONS = 2


def _allowlist_skip_reason(rejected: list[str], *, attempts: int, no_retry: bool) -> str:
    paths = ", ".join(rejected)
    if no_retry:
        return (
            f"file allowlist rejected {len(rejected)} path(s) and no api_key "
            f"for regeneration: {paths} — no PR opened "
            "(a partial change set is never pushed)"
        )
    return (
        f"file allowlist rejected {len(rejected)} path(s) the engineer could "
        f"not route around after {attempts} regeneration attempt(s): {paths} "
        "— no PR opened (a partial change set is never pushed)"
    )


def _run_allowlist_gate(
    *,
    decision: Decision,
    manifest: Manifest,
    github: GitHubClient,
    api_key: str | None,
    eng_min: MinionAgent,
    output: EngineerOutput,
    base_branch: str,
    task: SprintTask | None,
    retry_attempt: int,
    existing_pr_number: int | None,
) -> tuple[EngineerOutput, list[FilePatch], list[str], str | None]:
    """No partial change sets (#427): every path must pass the allowlist.

    The old flow filtered forbidden paths out and pushed what remained —
    the engineer's local tree and the pushed tree diverged, silently.
    Now a rejected path sends the whole change set back: the engineer
    regenerates within the allowed set (bounded attempts, rejected paths
    named in the feedback), or the run fails loudly with the paths named
    in ``skip_reason``. Returns ``(output, allowed, rejected, skip)``;
    on success ``rejected`` is empty.
    """
    allowed, rejected = filter_files(output.files)
    attempts = 0
    while rejected:
        if api_key is None:
            return (
                output,
                allowed,
                rejected,
                _allowlist_skip_reason(rejected, attempts=attempts, no_retry=True),
            )
        if attempts >= MAX_ALLOWLIST_REGENERATIONS:
            return (
                output,
                allowed,
                rejected,
                _allowlist_skip_reason(rejected, attempts=attempts, no_retry=False),
            )
        attempts += 1
        retry = _run_engineer_llm(
            decision,
            manifest,
            eng_min,
            github,
            base_branch,
            api_key,
            task=task,
            retry_attempt=retry_attempt + attempts,
            existing_pr_number=existing_pr_number,
            allowlist_failure=rejected,
        )
        retry_allowed, retry_rejected = filter_files(retry.files)
        output, allowed, rejected = retry, retry_allowed, retry_rejected
        if not allowed and not rejected:
            return (
                output,
                allowed,
                rejected,
                "allowlist regeneration produced no files at all — no PR opened",
            )
    if not allowed:
        return output, allowed, rejected, "engineer produced no allowed file changes"
    return output, allowed, rejected, None


# ---------------------------------------------------------------------------
# Public-API guard (#427)
# ---------------------------------------------------------------------------

_API_REMOVAL_VERBS: tuple[str, ...] = (
    "remove",
    "rename",
    "replace",
    "drop",
    "delete",
    "deprecat",
    "retire",
    "eliminate",
)


def _plan_text(decision: Decision, task: SprintTask | None) -> str:
    parts = [decision.summary, decision.rationale or "", decision.diff_or_plan or ""]
    if task is not None:
        parts.extend([task.title, task.description or "", task.acceptance_criteria or ""])
    return "\n".join(parts)


def _plan_excuses_removal(plan_text: str, name: str) -> bool:
    """True when the approved plan names this export together with a
    removal verb — i.e. the API change is the plan, not an accident."""
    for m in re.finditer(re.escape(name), plan_text):
        window = plan_text[max(0, m.start() - 160) : m.end() + 160].lower()
        if any(verb in window for verb in _API_REMOVAL_VERBS):
            return True
    return False


_API_CHANGE_VERBS = (
    *_API_REMOVAL_VERBS,
    "change the signature",
    "signature change",
    "breaking change",
    "change the interface",
    "replace the interface",
)


def _plan_excuses_change(plan_text: str, name: str) -> bool:
    """True when the approved plan names this function together with a
    signature-change verb (first-user test B2: ``main(argv) -> int`` became
    ``main()`` with no plan item asking for it)."""
    for m in re.finditer(rf"\b{re.escape(name)}\b", plan_text):
        window = plan_text[max(0, m.start() - 160) : m.end() + 160].lower()
        if any(verb in window for verb in _API_CHANGE_VERBS):
            return True
    return False


def _run_api_guard(
    *,
    decision: Decision,
    github: GitHubClient,
    allowed_files: list[FilePatch],
    base_branch: str,
    task: SprintTask | None,
) -> tuple[ApiSurfaceDiff | None, list[str], str | None]:
    """Compare the change set's public API surface against the base (#427).

    Returns ``(diff, violations, skip_reason)``. ``diff`` is None when
    the repo tree could not be read — unchecked, not clean (the claim
    gate's rule). A removal the approved plan explicitly calls for is
    excused and reported on the diff, not in ``violations``; a dangling
    re-export is never excused — the tree is broken either way.
    """
    from minions.crews.api_surface import diff_public_api, is_source_path

    source_files = [f for f in allowed_files if is_source_path(f.path)]
    if not source_files:
        return ApiSurfaceDiff(checked=False), [], None
    try:
        tree_paths = set(github.list_files(branch=base_branch))
        changed: list[tuple[str, str | None, str]] = []
        new_contents: dict[str, str] = {}
        for f in allowed_files:
            new_contents[f.path] = f.content
        for f in source_files:
            base_content: str | None = None
            if f.operation == "update":
                base_content = github.get_text_file(path=f.path, branch=base_branch)
                if base_content is None:
                    # An update whose base we cannot read: the surface
                    # comparison would be guesswork. Unchecked.
                    return None, [], None
            changed.append((f.path, base_content, f.content))
    except Exception:  # noqa: BLE001 — no tree, no verdict
        return None, [], None
    tree_paths.update(new_contents)

    def read_tree_file(path: str) -> str | None:
        if path in new_contents:
            return new_contents[path]
        with suppress(Exception):
            return github.get_text_file(path=path, branch=base_branch)
        return None

    diff = diff_public_api(
        changed=changed,
        tree_paths=tree_paths,
        read_tree_file=read_tree_file,
    )
    plan = _plan_text(decision, task)
    violations: list[str] = []
    excused: list[str] = []
    for entry in diff.removed:
        name = entry.rsplit(": ", 1)[-1]
        if _plan_excuses_removal(plan, name):
            excused.append(entry)
        else:
            violations.append(f"public export removed or renamed: `{entry}`")
    excused_changes: list[str] = []
    for entry in diff.changed:
        # "path: name(old) -> name(new) (why)": the name is after the path.
        name = entry.split(": ", 1)[-1].split("(", 1)[0]
        if _plan_excuses_change(plan, name):
            excused_changes.append(entry)
        else:
            violations.append(f"public signature changed incompatibly: `{entry}`")
    violations.extend(diff.dangling)
    if excused:
        diff.removed = [e for e in diff.removed if e not in excused]
        diff.excused_removals = excused
    if excused_changes:
        diff.changed = [e for e in diff.changed if e not in excused_changes]
        diff.excused_changes = excused_changes
    if not violations:
        return diff, [], None
    reason = (
        "public-API guard blocked this PR: "
        + "; ".join(violations)
        + " — no PR opened. A public-API rename or removal must be called "
        "for by the approved plan or approved by the owner explicitly."
    )
    return diff, violations, reason


@observe_crew("engineer_crew")
def run_engineer_crew(
    decision: Decision,
    manifest: Manifest,
    *,
    github: GitHubClient,
    dry_run: bool = True,
    api_key: str | None = None,
    output_override: EngineerOutput | None = None,
    cost_log_path: Path | None = None,
    task: SprintTask | None = None,
    target_branch: str | None = None,
    existing_pr_number: int | None = None,
    retry_attempt: int = 0,
    is_conflict_resolution: bool = False,
    is_review_response: bool = False,
) -> EngineerResult:
    """Run the engineer crew for an approved Decision. Opens a draft PR.

    ``output_override`` short-circuits the LLM and uses the provided output
    directly — for tests and for replaying past decisions.
    """
    add_metadata(
        crew="engineer",
        project=manifest.name,
        decision_id=str(decision.id),
        decision_type=decision.type.value,
        decision_risk=decision.risk,
        dry_run=dry_run,
        repo=manifest.source.repo,
        task_id=str(task.id) if task else None,
    )
    set_attribution(
        project=manifest.name,
        decision_id=str(decision.id),
        role="engineer",
        tenant_id=manifest.tenant_id,
        founder=manifest.tenant_id is None,
    )
    _READ_WHOLE.set(())

    # §6.5 budget guard — refuse engineer runs once a project has breached its
    # monthly cap. Dry runs are free, so they're always permitted (useful for
    # diagnosing what *would* have happened post-cap).
    if not dry_run:
        bstate = evaluate_budget(manifest, cost_log_path=cost_log_path)
        assert_can_run_engineer(bstate)

    # APPROVED is required to OPEN a new PR. In-place mode (owner-sweep
    # retries, conflict resolution, CI fix) re-uses an existing branch +
    # PR, so the Decision is already EXECUTED — accept it. The PR's
    # existence is itself evidence of prior operator approval.
    allowed_statuses = (
        {DecisionStatus.APPROVED, DecisionStatus.EXECUTED}
        if target_branch is not None
        else {DecisionStatus.APPROVED}
    )
    if decision.status not in allowed_statuses:
        return EngineerResult(
            decision_id=str(decision.id),
            skipped=True,
            skip_reason=f"decision status is {decision.status.value}, must be APPROVED",
            skip_reason_code="decision_not_approved",
            dry_run=dry_run,
        )

    repo = github.get_repo()
    base_branch = repo.default_branch
    base_ref = github.get_branch_ref(base_branch)
    base_sha = base_ref.sha
    # The branch the change lands on, and so the one the engineer reads and
    # the gates check: the PR's own branch for an in-place run. Reading the
    # default branch there let a repair rewrite PR files it never saw.
    read_branch = target_branch or base_branch

    eng_min = build_named_agent(
        Role.ENGINEER,
        project=manifest.name,
        manifest=manifest,
        cadence=manifest.cadence_profile,
    )

    if output_override is not None:
        output = output_override
        # Repair A round 3: whatever an override carries, the run's own
        # checks are the only source of check results and receipts.
        output.work_order_check_results = None
        output.work_order_check_receipts = None
        output.work_order_receipts_stamp = None
    elif dry_run:
        output = _dry_run_output(decision, task=task)
    else:
        if api_key is None:
            raise ValueError("api_key is required when dry_run=False")
        output = _run_engineer_llm(
            decision,
            manifest,
            eng_min,
            github,
            read_branch,
            api_key,
            task=task,
            retry_attempt=retry_attempt,
            is_conflict_resolution=is_conflict_resolution,
            is_review_response=is_review_response,
            existing_pr_number=existing_pr_number,
        )
        output, read_skip = _run_read_gate(
            output=output,
            github=github,
            base_branch=read_branch,
            retry=lambda extra: _run_engineer_llm(
                decision,
                manifest,
                eng_min,
                github,
                read_branch,
                api_key,
                task=task,
                retry_attempt=retry_attempt,
                is_conflict_resolution=is_conflict_resolution,
                is_review_response=is_review_response,
                existing_pr_number=existing_pr_number,
                extra_files=extra,
            ),
        )
        if read_skip is not None:
            return EngineerResult(
                decision_id=str(decision.id),
                task_id=str(task.id) if task else None,
                skipped=True,
                skip_reason=read_skip,
                skip_reason_code=UNREAD_FILE,
                dry_run=False,
            )

    allowed_files, rejected = filter_files(output.files)
    if not dry_run:
        # Allowlist gate (#427): a rejected path is never filtered out
        # silently while the rest ships. The engineer regenerates the
        # whole change set inside the allowed set, or the run fails
        # loudly with the paths named. Dry runs push nothing, so they
        # keep the plain filter + report below.
        output, allowed_files, rejected, allowlist_skip = _run_allowlist_gate(
            decision=decision,
            manifest=manifest,
            github=github,
            api_key=api_key if output_override is None else None,
            eng_min=eng_min,
            output=output,
            base_branch=read_branch,
            task=task,
            retry_attempt=retry_attempt,
            existing_pr_number=existing_pr_number,
        )
        if allowlist_skip is not None:
            return EngineerResult(
                decision_id=str(decision.id),
                task_id=str(task.id) if task else None,
                files_rejected=rejected,
                skipped=True,
                skip_reason=allowlist_skip,
                skip_reason_code="guardrail_allowlist",
                dry_run=False,
            )
    if not allowed_files:
        return EngineerResult(
            decision_id=str(decision.id),
            task_id=str(task.id) if task else None,
            files_rejected=rejected,
            skipped=True,
            skip_reason_code="no_allowed_changes",
            skip_reason=(
                "engineer produced no allowed file changes"
                + (
                    f" ({len(rejected)} forbidden paths rejected: {', '.join(rejected)})"
                    if rejected
                    else ""
                )
            ),
            dry_run=dry_run,
        )

    # Claim gate (#290): the docs and PR body may only state what the repo
    # makes true. Before preflight, so a retried file set is preflighted too.
    claims: list[str] | None = None
    wo_check_results: list[str] = []
    if not dry_run:
        output, allowed_files, claims, claim_skip = _run_claim_gate(
            decision=decision,
            manifest=manifest,
            github=github,
            api_key=api_key if output_override is None else None,
            eng_min=eng_min,
            output=output,
            allowed_files=allowed_files,
            base_branch=read_branch,
            task=task,
            retry_attempt=retry_attempt,
            existing_pr_number=existing_pr_number,
        )
        if claim_skip is not None:
            _record_claim_block(decision, manifest, claims or [], claim_skip)
            return EngineerResult(
                decision_id=str(decision.id),
                task_id=str(task.id) if task else None,
                files_rejected=rejected,
                skipped=True,
                skip_reason=claim_skip,
                skip_reason_code="guardrail_claims",
                claim_violations=claims or [],
                work_order_checks=list(output.work_order_check_results or []),
                dry_run=False,
            )
    # The claim gate's work-order check results (work-orders-plan-gate
    # D5), carried onto every later run record from this run.
    wo_check_results = list(output.work_order_check_results or [])

    # Rule 3 safety net: a retry above must not have rewritten a file it
    # couldn't see whole either.
    if not dry_run and output.read_in_full is not None:
        with suppress(Exception):
            late = unread_updates(output, set(github.list_files(branch=read_branch)))
            if late:
                return EngineerResult(
                    decision_id=str(decision.id),
                    task_id=str(task.id) if task else None,
                    files_rejected=rejected,
                    skipped=True,
                    skip_reason=(
                        f"a retry rewrote {', '.join(late)} without reading it whole; "
                        "nothing was pushed"
                    ),
                    skip_reason_code=UNREAD_FILE,
                    work_order_checks=wo_check_results,
                    work_order_check_receipts=list(output.work_order_check_receipts or []),
                    work_order_receipts_stamp=output.work_order_receipts_stamp,
                    dry_run=False,
                )

    # Preflight gate (Phase 4 of engineer-preflight-execution; #428 for
    # the profile + correction loop). Runs the project's derived gate
    # steps against a scratch checkout with the engineer's patches
    # applied, BEFORE anything is pushed. Skipped for dry-runs and projects
    # with ``preflight.enabled=false``. In-place fixes run it too, against
    # the PR's own head: CI only reports after a push, and a repair that
    # pushed red tests (wordtally #5) is worse than no repair. On failure, the engineer gets the gate
    # output back for up to MAX_PREFLIGHT_CORRECTIONS correction attempts;
    # still red, the run fails loudly and the PR is NOT opened.
    preflight_state: dict[str, object] = {
        "attempted": False,
        "ok": None,
        "step": None,
        "tail": None,
        "command": None,
        "retries": 0,
        "adjustments": [],
        "steps": [],
        "tested_sha": None,
        "suite_counts_head": None,
        "suite_counts_base": None,
    }
    if (
        not dry_run
        and getattr(manifest, "preflight", None) is not None
        and manifest.preflight.enabled
    ):
        allowed_files, preflight_state, preflight_skip = _run_preflight_gate(
            decision=decision,
            manifest=manifest,
            github=github,
            api_key=api_key,
            eng_min=eng_min,
            allowed_files=allowed_files,
            task=task,
            retry_attempt=retry_attempt,
            target_branch=target_branch,
            read_branch=read_branch,
            existing_pr_number=existing_pr_number,
            is_conflict_resolution=is_conflict_resolution,
            is_review_response=is_review_response,
        )
        if preflight_skip is not None:
            if target_branch is not None and existing_pr_number is not None:
                _comment_repair_not_pushed(
                    github, existing_pr_number, preflight_state, preflight_skip
                )
            return EngineerResult(
                decision_id=str(decision.id),
                task_id=str(task.id) if task else None,
                files_rejected=rejected,
                skipped=True,
                skip_reason=preflight_skip,
                skip_reason_code="preflight_failed",
                tested_sha=preflight_state.get("tested_sha"),  # type: ignore[arg-type]
                work_order_checks=wo_check_results,
                work_order_check_receipts=list(output.work_order_check_receipts or []),
                work_order_receipts_stamp=output.work_order_receipts_stamp,
                dry_run=False,
                preflight_attempted=True,
                preflight_ok=False,
                preflight_failure_step=preflight_state["step"],  # type: ignore[arg-type]
                preflight_failure_tail=preflight_state["tail"],  # type: ignore[arg-type]
                preflight_failure_command=preflight_state["command"],  # type: ignore[arg-type]
                preflight_retries=int(preflight_state["retries"] or 0),
                preflight_adjustments=list(preflight_state.get("adjustments") or []),  # type: ignore[arg-type]
                suite_counts_head=preflight_state.get("suite_counts_head"),  # type: ignore[arg-type]
                suite_counts_base=preflight_state.get("suite_counts_base"),  # type: ignore[arg-type]
            )

    # Post-preflight work-order re-evaluation (test-evidence fix,
    # Dec 28): the claim gate ran BEFORE preflight, so its test checks
    # could only read unknown (no test-run record for the head existed
    # yet) and its other results describe the pre-correction file set —
    # preflight corrections replace files inside the gate. When the
    # gate passed and the task's order carries checks, re-evaluate the
    # whole set against the FINAL files with the final head's test
    # evidence, and record THAT evaluation: it is the one the sprint
    # floor reads at close. Record-only — preflight already gated the
    # push, and a check the evidence cannot decide stays unknown.
    if not dry_run and preflight_state.get("ok") is True:
        order_checks = _work_order_checks_for(task)
        if order_checks:
            evidence = _capture_head_test_evidence(
                manifest=manifest,
                decision=decision,
                github=github,
                allowed_files=allowed_files,
                read_branch=read_branch,
                target_branch=target_branch,
                preflight_state=preflight_state,
                checks=order_checks,
            )
            final_results = _reevaluate_work_order_checks(
                github=github,
                files=allowed_files,
                branch=read_branch,
                checks=order_checks,
                evidence=evidence,
            )
            final_results = _final_or_unknown(final_results, order_checks)
            wo_check_results = [r.render() for r in final_results]
            output.work_order_receipts_stamp = {
                "tested_sha": getattr(evidence, "tested_sha", None),
                "tree_digest": getattr(evidence, "tree_digest", None),
                "decision_id": str(decision.id),
                "task_id": str(getattr(task, "id", "") or "") or None,
                "project": decision.project,
            }
            output.work_order_check_receipts = _check_receipts(
                final_results,
                checks=order_checks,
                evidence=evidence,
                decision=decision,
                task=task,
            )
            output.work_order_check_results = wo_check_results

    # Public-API guard (#427): the final change set's exported surface
    # is compared against the base before anything is pushed. A removal
    # or rename the approved plan does not call for — or a barrel
    # re-export pointing at a module that will not exist — blocks the
    # PR with the exports named. Fresh-PR path only: in-place fixes
    # answer to the existing PR's review loop instead.
    api_diff: ApiSurfaceDiff | None = None
    api_violations: list[str] = []
    if not dry_run and target_branch is None:
        api_diff, api_violations, api_skip = _run_api_guard(
            decision=decision,
            github=github,
            allowed_files=allowed_files,
            base_branch=base_branch,
            task=task,
        )
        if api_skip is not None:
            _record_guardrail_block(
                decision,
                manifest,
                crew="guardrail:api_guard",
                agent="api_guard",
                run_prefix="api-guard",
                items=api_violations,
                reason=api_skip,
            )
            return EngineerResult(
                decision_id=str(decision.id),
                task_id=str(task.id) if task else None,
                files_rejected=rejected,
                skipped=True,
                skip_reason=api_skip,
                skip_reason_code="guardrail_public_api",
                tested_sha=preflight_state.get("tested_sha"),  # type: ignore[arg-type]
                api_violations=api_violations,
                work_order_checks=wo_check_results,
                work_order_check_receipts=list(output.work_order_check_receipts or []),
                work_order_receipts_stamp=output.work_order_receipts_stamp,
                dry_run=False,
                preflight_attempted=bool(preflight_state["attempted"]),
                preflight_ok=preflight_state["ok"],  # type: ignore[arg-type]
                preflight_failure_step=preflight_state["step"],  # type: ignore[arg-type]
                preflight_failure_tail=preflight_state["tail"],  # type: ignore[arg-type]
                preflight_failure_command=preflight_state["command"],  # type: ignore[arg-type]
                preflight_retries=int(preflight_state["retries"] or 0),
                preflight_adjustments=list(preflight_state.get("adjustments") or []),  # type: ignore[arg-type]
                suite_counts_head=preflight_state.get("suite_counts_head"),  # type: ignore[arg-type]
                suite_counts_base=preflight_state.get("suite_counts_base"),  # type: ignore[arg-type]
            )

    # In-place mode: caller supplied an existing branch (typically from
    # pr_followup / pr_review_loop's fix Decision). Engineer commits onto
    # that branch instead of creating a fresh one, and we do NOT open a
    # new PR — the existing PR's CI re-runs on push.
    in_place = target_branch is not None
    branch_name = (
        target_branch
        if in_place
        else (branch_name_for_task(decision, task) if task else branch_name_for_decision(decision))
    )

    if in_place:
        # In-place path: verify the branch + (if present) PR still exist
        # before we waste an LLM call. Skip cleanly if the parent state is
        # gone — operator may have closed/merged the PR while the fix
        # Decision was queued.
        try:
            github.get_branch_ref(branch_name)
        except GitHubError as e:
            if e.status_code == 404:
                return EngineerResult(
                    decision_id=str(decision.id),
                    task_id=str(task.id) if task else None,
                    branch_name=branch_name,
                    skipped=True,
                    skip_reason=f"in-place target branch {branch_name!r} no longer exists",
                    skip_reason_code="target_branch_missing",
                    dry_run=dry_run,
                )
            raise
        # Guard against operator-touched branches (any commit without our
        # Minions-Run-Id trailer). Same rule the branch sweeper enforces.
        if _branch_has_operator_commits(github, branch_name):
            return EngineerResult(
                decision_id=str(decision.id),
                task_id=str(task.id) if task else None,
                branch_name=branch_name,
                skipped=True,
                skip_reason=(
                    f"branch {branch_name!r} has operator-authored commits; "
                    "in-place fix declines to overwrite"
                ),
                skip_reason_code="branch_has_operator_commits",
                dry_run=dry_run,
            )
    else:
        # Fresh-PR path. A branch with our deterministic name already
        # existing means an earlier attempt got partway — classically,
        # it opened the PR and died before recording it (D4, PR 4).
        # Reconcile against GitHub before refusing: adopt the PR it
        # finds; only a branch with no PR is truly stranded.
        try:
            github.get_branch_ref(branch_name)
        except GitHubError as e:
            if e.status_code != 404:
                raise
        else:
            from minions.github.reconcile import adopt_existing_pull_request

            try:
                found = adopt_existing_pull_request(
                    github,
                    head=branch_name,
                    operation=f"engineer decision {decision.id}",
                )
            except AmbiguousOutcomeError as held:
                return EngineerResult(
                    decision_id=str(decision.id),
                    task_id=str(task.id) if task else None,
                    branch_name=branch_name,
                    files_rejected=rejected,
                    skipped=True,
                    skip_reason=f"held for a human: {held}",
                    skip_reason_code="held_for_human",
                    dry_run=dry_run,
                )
            if found is not None:
                return EngineerResult(
                    decision_id=str(decision.id),
                    task_id=str(task.id) if task else None,
                    pr_url=found.pr.html_url,
                    pr_number=found.pr.number,
                    branch_name=branch_name,
                    files_rejected=rejected,
                    review_comment=(
                        "Reconciled with the PR an earlier attempt opened "
                        "before its outcome was recorded (D4); nothing "
                        "was re-created."
                    ),
                    reconciled=True,
                    dry_run=dry_run,
                )
            return EngineerResult(
                decision_id=str(decision.id),
                task_id=str(task.id) if task else None,
                branch_name=branch_name,
                files_rejected=rejected,
                skipped=True,
                skip_reason=f"branch {branch_name!r} already exists; resolve manually before retry",
                skip_reason_code="branch_already_exists",
                dry_run=dry_run,
            )

    if dry_run:
        dry_summary = (
            f"[DRY RUN] would append commit to existing PR #{existing_pr_number} "
            f"on branch {branch_name} ({len(allowed_files)} files, retry {retry_attempt})"
            if in_place
            else f"[DRY RUN] would open draft PR for branch {branch_name} "
            f"({len(allowed_files)} files)"
        )
        return EngineerResult(
            decision_id=str(decision.id),
            task_id=str(task.id) if task else None,
            pr_url=dry_summary,
            pr_number=existing_pr_number,
            branch_name=branch_name,
            files_changed=[f.path for f in allowed_files],
            files_rejected=rejected,
            review_comment="[DRY RUN] no review run",
            dry_run=True,
        )

    # Live path — bracket the whole branch+commit+PR+review block as a
    # single "engineer is running" activity event so the dashboard's
    # running-now badge stays lit until the PR is open.
    held_assertions = _held_assertions(
        github,
        allowed_files,
        read_branch=read_branch,
        plan_text=_plan_text(decision, task),
        review_pr=existing_pr_number if is_review_response else None,
    )

    # Base-test check (pr-claims-verification task 4): the run's new
    # tests are run against the base tree; the verdict is recorded on
    # the run record beside the work-order check results, and a fail
    # holds the PR after it exists (inside the live path). In-place
    # runs recompute it for their own change set against the PR head.
    base_test_result: BaseTestResult | None = None
    if not dry_run:
        base_test_result = _run_base_test_check(
            github=github,
            manifest=manifest,
            decision=decision,
            allowed_files=allowed_files,
            read_branch=read_branch,
            task=task,
            target_branch=target_branch,
        )
        from minions.crews.base_test_check import rendered_lines as _base_rendered

        output.base_test_check_results = _base_rendered(base_test_result)

    with crew_run(
        crew="engineer",
        project=manifest.name,
        agents=["engineer", "tech_team_lead"] if api_key is not None else ["engineer"],
        decision_id=str(decision.id),
        tenant_id=manifest.tenant_id,
    ) as run_id:
        return _run_engineer_live_path(
            decision=decision,
            manifest=manifest,
            github=github,
            api_key=api_key,
            branch_name=branch_name,
            base_branch=base_branch,
            base_sha=base_sha,
            allowed_files=allowed_files,
            rejected=rejected,
            output=output,
            run_id=run_id,
            task=task,
            in_place=in_place,
            existing_pr_number=existing_pr_number,
            retry_attempt=retry_attempt,
            preflight_state=preflight_state,
            claim_check=(
                "passed: every doc and PR-body claim checked against the repo"
                if claims is not None
                else "could not run (repo tree unreadable): check claims yourself"
            ),
            api_diff=api_diff,
            owner_agent_id=eng_min.name,
            held_assertions=held_assertions,
            work_order_checks=wo_check_results,
            base_test_result=base_test_result,
        )


def war_room_priority_for(decision: Decision, task: SprintTask | None) -> WarRoomPriority | None:
    """The war-room label a PR carries (#178 D2): its task's, else its Decision's."""
    if task is not None:
        value = task.payload.get("war_room_priority")
        for p in PRIORITIES:
            if value == p:
                return p
    return decision.war_room_priority


def _held_assertions(
    github: GitHubClient,
    files: list[FilePatch],
    *,
    read_branch: str,
    plan_text: str,
    review_pr: int | None,
) -> list[str]:
    """Rule 2: existing assertions this change drops without being asked."""
    from minions.crews.assertion_guard import combined_findings, may_change_tests

    feedback = ""
    if review_pr is not None:
        with suppress(Exception):
            feedback = render_review_feedback(_gather_review_comments(github, review_pr))
    if may_change_tests(plan_text, feedback):
        return []

    def read_base(path: str) -> str | None:
        with suppress(Exception):
            return github.get_text_file(path=path, branch=read_branch)
        return None

    try:
        return combined_findings(((f.path, f.content) for f in files), read_base)
    except Exception:  # noqa: BLE001 - an unreadable base never blocks the run
        logger.warning("assertion check failed", exc_info=True)
        return []


def _hold_for_changed_assertions(github: GitHubClient, number: int, held: list[str]) -> None:
    """Label the PR so nothing merges it automatically, and say why."""
    from minions.crews.assertion_guard import HOLD_LABEL, hold_comment

    try:
        github.ensure_label(
            name=HOLD_LABEL, color="d93f0b", description="Waiting for the owner's approval"
        )
        github.add_labels(number=number, labels=[HOLD_LABEL])
        github.comment_on_pull_request(number=number, body=hold_comment(held))
    except Exception:  # noqa: BLE001 - logged; the run record still names the hold
        logger.warning("could not hold PR #%s for changed assertions", number, exc_info=True)


def _label_war_room_pr(
    github: GitHubClient, number: int, *, decision: Decision, task: SprintTask | None
) -> None:
    """Best effort: a label failure never fails the run."""
    priority = war_room_priority_for(decision, task)
    if priority is None:
        return
    name, color, description = GITHUB_LABELS[priority]
    try:
        github.ensure_label(name=name, color=color, description=description)
        github.add_labels(number=number, labels=[name])
    except Exception:  # noqa: BLE001
        logger.warning("war room: could not label PR #%s with %s", number, name, exc_info=True)


def _run_engineer_live_path(
    *,
    decision: Decision,
    manifest: Manifest,
    github: GitHubClient,
    api_key: str | None,
    branch_name: str,
    base_branch: str,
    base_sha: str,
    allowed_files: list[FilePatch],
    rejected: list[str],
    output: EngineerOutput,
    run_id: str,
    task: SprintTask | None = None,
    in_place: bool = False,
    existing_pr_number: int | None = None,
    retry_attempt: int = 0,
    preflight_state: dict[str, object] | None = None,
    claim_check: str = "not run",
    api_diff: ApiSurfaceDiff | None = None,
    owner_agent_id: str | None = None,
    held_assertions: list[str] | None = None,
    work_order_checks: list[str] | None = None,
    base_test_result: BaseTestResult | None = None,
) -> EngineerResult:
    """Live-path body — extracted so the activity bracket above is one block.

    Two modes:
      * Fresh-PR (default): create_branch + commit files + open_pull_request.
        On failure, delete the branch we just created (in-process rollback).
      * In-place (``in_place=True``): commit additional files onto an
        existing branch and skip open_pull_request. The existing PR
        re-runs CI on push. Rollback does NOT delete the branch — the
        operator's branch survives the failure intact.

    Every commit carries ``Minions-Run-Id`` + ``Minions-Decision-Id``
    trailers so the branch sweeper can prove ownership before deleting.
    """
    title_for_commit = (
        f"{output.pr_title} (retry {retry_attempt})"
        if in_place and retry_attempt > 0
        else output.pr_title
    )
    commit_message = (
        f"{title_for_commit}\n\n"
        f"(role: engineer; decision: {decision.id})\n\n"
        f"Minions-Run-Id: {run_id}\n"
        f"Minions-Decision-Id: {decision.id}\n"
    )

    if not in_place:
        github.create_branch(name=branch_name, base_sha=base_sha)

    # Repair A round 5 (Dot): the pushed head is the write's own result,
    # never a later branch read. In place: the one commit ``_commit_in_place``
    # made on the verified head. Fresh: each Contents write's receipt must
    # chain onto the previous one from ``base_sha``; a receipt that can't
    # be read or doesn't chain leaves the evidence unbound.
    write_sha: str | None = None
    write_chain_ok = False
    try:
        if in_place:
            try:
                write_sha = _commit_in_place(
                    github,
                    branch=branch_name,
                    files=allowed_files,
                    message=commit_message,
                    expected_head=(preflight_state or {}).get("tested_sha"),  # type: ignore[arg-type]
                )
                write_chain_ok = bool(write_sha)
            except RepairHeadMovedError as moved:
                return EngineerResult(
                    decision_id=str(decision.id),
                    task_id=str(task.id) if task else None,
                    branch_name=branch_name,
                    files_rejected=rejected,
                    skipped=True,
                    skip_reason=str(moved),
                    skip_reason_code="repair_head_moved",
                    tested_sha=(preflight_state or {}).get("tested_sha"),  # type: ignore[arg-type]
                    dry_run=False,
                    base_test_checks=_base_test_lines(base_test_result),
                    suite_counts_head=(preflight_state or {}).get("suite_counts_head"),  # type: ignore[arg-type]
                    suite_counts_base=(preflight_state or {}).get("suite_counts_base"),  # type: ignore[arg-type]
                )
        else:
            write_sha, write_chain_ok = _write_fresh_files(
                github,
                branch=branch_name,
                files=allowed_files,
                message=commit_message,
                base_sha=base_sha,
            )

        if in_place:
            # Skip open_pull_request — CI re-runs on the existing PR
            # automatically when GitHub sees the push on the branch.
            pr_url = f"https://github.com/{github.repo}/pull/{existing_pr_number}"
            pr_number = existing_pr_number
        else:
            from minions.initiative.filing import pr_preamble

            # The Verification section is generated HERE, from the
            # pushed change set and the gates' real results (#427) —
            # the engineer's own body above was written before either
            # existed and is not evidence of anything.
            verification = _build_verification_section(
                preflight_state=preflight_state,
                claim_check=claim_check,
                api_diff=api_diff,
                base_branch=base_branch,
                files_changed=[f.path for f in allowed_files],
            )
            body = (
                pr_preamble(decision)
                + output.pr_body
                + verification
                + "\n\n---\n"
                + f"**Source Decision:** `{decision.id}`\n"
                + (f"**Source Task:** `{task.id}` — {task.title}\n" if task else "")
                + f"**Proposer:** {decision.proposer_display_name or decision.proposer_agent_id}"
            )
            # D4 (PR 4): reconcile the create against GitHub. If an
            # earlier attempt's create landed while its response was
            # lost, this adopts that PR instead of duplicating it; if
            # the outcome cannot be proved, AmbiguousOutcomeError holds
            # the operation for a human (handled below — the branch is
            # NOT rolled back, it may carry the landed work).
            from minions.github.reconcile import ensure_pull_request

            reconciled_pr = ensure_pull_request(
                github,
                head=branch_name,
                base=base_branch,
                title=output.pr_title,
                body=body,
                draft=True,
                operation=f"engineer decision {decision.id}",
            )
            pr = reconciled_pr.pr
            pr_url = pr.html_url
            pr_number = pr.number
            _label_war_room_pr(github, pr_number, decision=decision, task=task)
    except AmbiguousOutcomeError:
        # The PR create's outcome is unprovable; the branch may carry
        # the landed work. Never delete it — the operation is held for
        # a human with the error's evidence.
        raise
    except Exception:
        # Rollback policy differs by mode:
        #   * Fresh-PR: delete the branch we just created (stranded branch
        #     would otherwise block the next sweep with "branch already
        #     exists"). Branch sweeper catches what we miss.
        #   * In-place: do NOT delete — the branch existed before us and
        #     belongs to the original PR. Failed commit is a no-op as long
        #     as the file update was atomic (it is, per GitHub Contents API).
        if not in_place:
            with suppress(Exception):
                github.delete_branch(name=branch_name)
        raise

    # Repair A round 4/5 (Dot): bind the receipts to the commit this run
    # itself wrote (its write response, not a later read); a fresh branch
    # must also sit on the tested base. Anything else leaves the receipts
    # without a stamp (their checks read unknown).
    receipts_stamp = _bind_stamp_to_push(
        stamp=getattr(output, "work_order_receipts_stamp", None),
        write_sha=write_sha if write_chain_ok else None,
        in_place=in_place,
        base_sha=base_sha,
    )
    held = list(held_assertions or [])
    hold_target = existing_pr_number if in_place else pr_number
    if held and hold_target is not None:
        _hold_for_changed_assertions(github, hold_target, held)

    # Base-test hold (task 4): only a fail holds — the PR's new tests
    # passed on base, so they do not test the change. Pass, unknown and
    # exempt never hold. Applied here, after the PR exists (or, in
    # place, after the repair commit landed on the existing PR).
    if (
        base_test_result is not None
        and base_test_result.status == "fail"
        and hold_target is not None
    ):
        _hold_for_base_tests(github, hold_target, base_test_result)

    # §3.4 — operator-review notifier comment. Distinct from the TTL code review
    # below: this is a one-paragraph briefing for the human, posted whether or
    # not the LLM-based TTL review runs. In-place retries skip the operator
    # briefing — the original PR already has it and a retry note would be
    # noise.
    operator_comment_posted = False
    if not in_place and pr_number is not None:
        try:
            github.comment_on_pull_request(
                number=pr_number,
                body=_build_operator_review_comment(
                    decision,
                    manifest,
                    output,
                    allowed_files,
                    task=task,
                ),
            )
            operator_comment_posted = True
        except GitHubError:
            operator_comment_posted = False

    review_comment = None
    if api_key is not None and pr_number is not None and pr_url is not None:
        review_comment = _run_ttl_review(
            decision,
            manifest,
            output,
            allowed_files,
            pr_url,
            api_key,
            claim_check=claim_check,
            repo_facts=_repo_facts(github, base_branch),
        )
        try:
            github.comment_on_pull_request(number=pr_number, body=review_comment)
        except GitHubError:
            # Don't fail the whole flow if the review comment can't be posted.
            review_comment = (review_comment or "") + "\n\n[note: comment post failed]"

    # Phase 3 of crew-transcripts: persist the engineer's narrative
    # (pr_body) + TTL review as transcript messages. Best-effort.
    if run_id:
        from minions.transcripts.capture import record_task_default

        eng_narrative = (output.pr_body or "").strip() or output.pr_title
        record_task_default(
            run_id=run_id,
            project=manifest.name,
            crew="engineer",
            agent_role="engineer",
            agent_display_name=owner_agent_id,  # already namespaced (e.g. "engineer@Demo#1")
            sequence=0,
            role_in_conversation="task_output",
            task_output=eng_narrative,
            decision_id=str(decision.id),
        )
        if review_comment:
            record_task_default(
                run_id=run_id,
                project=manifest.name,
                crew="engineer",
                agent_role="tech_team_lead",
                agent_display_name=None,
                sequence=1,
                role_in_conversation="review",
                task_output=review_comment,
                decision_id=str(decision.id),
            )

    return EngineerResult(
        decision_id=str(decision.id),
        task_id=str(task.id) if task else None,
        pr_url=pr_url,
        pr_number=pr_number,
        branch_name=branch_name,
        files_changed=[f.path for f in allowed_files],
        files_rejected=rejected,
        review_comment=review_comment,
        operator_comment_posted=operator_comment_posted,
        dry_run=False,
        preflight_attempted=bool((preflight_state or {}).get("attempted")),
        preflight_ok=(preflight_state or {}).get("ok"),  # type: ignore[arg-type]
        preflight_failure_step=(preflight_state or {}).get("step"),  # type: ignore[arg-type]
        preflight_failure_tail=(preflight_state or {}).get("tail"),  # type: ignore[arg-type]
        preflight_failure_command=(preflight_state or {}).get("command"),  # type: ignore[arg-type]
        preflight_retries=int((preflight_state or {}).get("retries") or 0),
        preflight_adjustments=list((preflight_state or {}).get("adjustments") or []),
        owner_agent_id=owner_agent_id,
        held_assertions=held,
        work_order_checks=list(work_order_checks or []),
        work_order_check_receipts=list(getattr(output, "work_order_check_receipts", None) or []),
        work_order_receipts_stamp=receipts_stamp,
        base_test_checks=_base_test_lines(base_test_result),
        tested_sha=(preflight_state or {}).get("tested_sha"),  # type: ignore[arg-type]
        suite_counts_head=(preflight_state or {}).get("suite_counts_head"),  # type: ignore[arg-type]
        suite_counts_base=(preflight_state or {}).get("suite_counts_base"),  # type: ignore[arg-type]
    )


# =============================================================================
# PR-body Verification section (#427)
# =============================================================================


def _build_verification_section(
    *,
    preflight_state: dict[str, object] | None,
    claim_check: str,
    api_diff: ApiSurfaceDiff | None,
    base_branch: str,
    files_changed: list[str],
) -> str:
    """The PR body's ground truth, generated by the orchestrator.

    The engineer's narrative is written from its local tree before any
    gate runs; ts-tally PR #3 claimed "CI green / APIs unchanged" for a
    tree that could not compile. This section is built AFTER the gates,
    from the change set that was actually pushed and the results the
    gates actually produced — step names and outcomes, never adjectives.
    Where the narrative and this section disagree, this section wins.
    """
    lines = [
        "",
        "---",
        "",
        "## Verification",
        "",
        "_Generated by the orchestrator from the change set that was actually "
        "pushed and the gate results it actually produced. Where the "
        "description above disagrees with this section, this section wins._",
        "",
        f"- **File allowlist:** all {len(files_changed)} file(s) in this PR "
        "passed the allowlist — no path was dropped silently (#427).",
    ]
    state = preflight_state or {}
    if state.get("attempted"):
        steps = state.get("steps") or []
        if state.get("ok"):
            if steps:
                lines.append("- **Preflight gates** (run against this change set before push):")
                for s in steps:  # type: ignore[union-attr]
                    verdict = "passed" if s["ok"] else "FAILED"
                    lines.append(f"  - `{s['step']}` — `{s['command']}` — {verdict}")
            else:
                lines.append("- **Preflight gates:** passed (no step detail recorded).")
            retries = int(state.get("retries") or 0)
            if retries:
                lines.append(
                    f"  - The engineer needed {retries} correction attempt(s) "
                    "to reach green; the files above are the final attempt's."
                )
        else:
            lines.append(
                "- **Preflight gates:** the final gate run did not pass; "
                "this PR should not have opened — treat as a bug."
            )
        for adjustment in state.get("adjustments") or []:  # type: ignore[union-attr]
            lines.append(f"  - Profile adjustment: {adjustment}")
    else:
        lines.append(
            "- **Preflight gates:** not run for this PR (preflight disabled "
            "for the project, or no working tree available). No gate result "
            "is claimed."
        )
    lines.append(f"- **Claim check (#290):** {claim_check}")
    if api_diff is None:
        lines.append(
            "- **Public API:** could not be checked (repo tree unreadable) "
            "— verify API compatibility yourself."
        )
    elif not api_diff.checked:
        # Say what is true: the guard reads TS/JS, Go and Python. Before
        # (first-user test B2) this line said "no source files changed"
        # while three Python source files had changed.
        lines.append(
            "- **Public API:** not compared — none of the changed files is a "
            "TypeScript/JavaScript, Go or Python source file the guard reads."
        )
    else:
        if api_diff.excused_removals or api_diff.excused_changes:
            lines.append("- **Public API changed**, as called for by the approved plan:")
            for entry in api_diff.excused_removals:
                lines.append(f"  - removed/renamed: `{entry}`")
            for entry in api_diff.excused_changes:
                lines.append(f"  - signature changed: `{entry}`")
        if api_diff.unverifiable:
            lines.append(
                "- **Public API:** could not be fully verified — these base "
                "exports sit behind a wildcard re-export whose target could "
                "not be read: " + ", ".join(f"`{e}`" for e in api_diff.unverifiable)
            )
        if (
            not api_diff.excused_removals
            and not api_diff.excused_changes
            and not api_diff.unverifiable
        ):
            lines.append(
                f"- **Public API:** unchanged — {len(api_diff.verified)} "
                f"export(s) in the changed files were compared against "
                f"`{base_branch}` and every one is still exported."
            )
        if api_diff.added:
            lines.append("  - new exports: " + ", ".join(f"`{e}`" for e in api_diff.added))
    return "\n".join(lines)


# =============================================================================
# Operator review comment builder (§3.4)
# =============================================================================


def _build_operator_review_comment(
    decision: Decision,
    manifest: Manifest,
    output: EngineerOutput,
    allowed_files: list[FilePatch],
    task: SprintTask | None = None,
) -> str:
    """One-paragraph operator briefing posted as a PR comment.

    Distinct from the LLM TTL review — this fires whether or not Claude is
    available, and is aimed at the human rather than the codebase. Includes
    the source Decision id (so the operator can trace back to the email),
    the risk level, and a clear "Review and merge" call to action.
    """
    proposer = decision.proposer_display_name or decision.proposer_agent_id
    files_block = "\n".join(f"  - `{f.path}`" for f in allowed_files) or "  - _(none)_"
    task_row = f"| **Task** | `{task.id}` · {task.title} |\n" if task else ""
    if task and task.sprint_number is not None:
        sprint = task.sprint_number
    else:
        sprint = decision.sprint_number
    sprint_row = f"| **Sprint** | {sprint} |\n" if sprint is not None else ""
    return (
        "## 🤖 Operator review requested\n\n"
        f"This draft PR was opened by the **engineer crew** for project "
        f"`{manifest.name}` based on an approved Decision Record.\n\n"
        f"| | |\n"
        f"|---|---|\n"
        f"| **Decision** | `{decision.id}` |\n"
        f"{task_row}"
        f"{sprint_row}"
        f"| **Type** | {decision.type.value} |\n"
        f"| **Risk** | {decision.risk} |\n"
        f"| **Proposer** | {proposer} ({decision.proposer_role}) |\n"
        f"| **Files** | {len(allowed_files)} |\n\n"
        "### Files changed\n"
        f"{files_block}\n\n"
        "### Next step — operator action\n" + _operator_next_steps(manifest)
    )


def _operator_next_steps(manifest: Manifest) -> str:
    """What the owner does next, for where they actually work.

    First-user test (minor): a hosted owner was told to run
    ``minions decisions reject <id>`` — a CLI they do not have — and that the
    agent "has no merge capability", which is not true once they let the crew
    merge. A hosted (tenant) project gets HQ and GitHub steps instead.
    """
    if manifest.tenant_id is not None:
        return (
            "1. Review the diff here on GitHub.\n"
            "2. If it needs changes, use **Review changes → Request changes** on "
            "this PR: the crew reads your review and pushes a fix to this same PR.\n"
            "3. If it looks good, merge it. The crew merges by itself only if you "
            "turned that on in the project's settings in HQ.\n"
            "4. If you no longer want this change, close the PR.\n"
        )
    return (
        "1. Review the diff. The agent has **no merge capability** by design.\n"
        "2. If it looks good, mark the PR ready-for-review and merge.\n"
        "3. If not, close the PR and reject the underlying Decision with "
        '`minions decisions reject <id> -r "…"` so the rationale is captured '
        "in the audit log.\n"
    )


# =============================================================================
# Internals — LLM invocations, parsing, dry-run stubs
# =============================================================================


def _dry_run_output(decision: Decision, *, task: SprintTask | None = None) -> EngineerOutput:
    """Synthetic engineer output for --dry-run; lets the orchestrator demonstrate the
    full flow (file paths, branch name) without invoking Claude or mutating the repo."""
    title = task.title if task else decision.summary
    if task:
        plan = textwrap.dedent(
            f"""\
            Task: {task.title}

            Description:
            {task.description}

            Acceptance criteria:
            {task.acceptance_criteria or "(none)"}
            """
        ).strip()
    else:
        plan = decision.diff_or_plan or "(none)"
    return EngineerOutput(
        pr_title=f"[DRY RUN] {title[:60]}",
        pr_body=textwrap.dedent(
            f"""\
            DRY RUN — no LLM was invoked, no files would change.

            **Source Decision:** `{decision.id}`

            ## Plan
            {plan}
            """
        ).strip(),
        files=[
            FilePatch(
                path="DRYRUN.md",
                content=(
                    f"# Dry Run\n\nDecision: {decision.id}\n"
                    f"Project: {decision.project}\n"
                    f"This file would not actually be committed.\n"
                ),
                operation="create",
            )
        ],
    )


_CONFLICT_MARKER_RE = re.compile(r"^<{4,}\s|^={4,}\s|^>{4,}\s", re.MULTILINE)


def _gather_conflict_files(
    github: GitHubClient, pr_number: int, base_branch: str
) -> list[tuple[str, str]]:
    """Return up to MAX_CONTEXT_FILES (path, content) tuples where ``content``
    contains git-style conflict markers.

    Reads the file list from the PR, then fetches each file from the PR's
    head branch and scans for conflict markers. Truncates per-file content
    the same way ``_gather_context_files`` does so we stay within token
    budget.
    """
    out: list[tuple[str, str]] = []
    try:
        files = github.list_pull_request_files(number=pr_number)
    except (GitHubError, AttributeError):
        return out
    try:
        pr = github.get_pull_request(pr_number)
        head_ref = pr.head
    except GitHubError:
        head_ref = base_branch
    for f in files:
        if len(out) >= MAX_CONTEXT_FILES:
            break
        path = getattr(f, "path", None) or (f.get("filename") if isinstance(f, dict) else None)
        if not path:
            continue
        try:
            content = github.get_text_file(path=path, branch=head_ref)
        except GitHubError:
            continue
        if not content or not _CONFLICT_MARKER_RE.search(content):
            continue
        if len(content) > MAX_CONTEXT_CHARS_PER_FILE:
            content = content[:MAX_CONTEXT_CHARS_PER_FILE] + "\n\n[... truncated]\n"
        out.append((path, content))
    return out


def _gather_ci_failure_excerpt(github: GitHubClient, pr_number: int) -> str | None:
    """Pull a short excerpt of the failing CI check for the engineer's retry
    context. Best-effort; returns None on any error so the engineer can
    proceed using just the Acceptance criteria.
    """
    try:
        conclusion, details_url = github.get_pr_check_status(pr_number)
    except GitHubError:
        return None
    if conclusion != "failure":
        return None
    if not details_url:
        return None
    return (
        f"CI failed (latest run: {details_url}). The orchestrator can not "
        "fetch the run logs over the API without extra scopes — open the URL "
        "above to see the full trace. Diagnose the failure from the failing "
        "PR's diff + acceptance criteria and produce a targeted fix."
    )


def _is_bot_login(login: str, user_type: str = "") -> bool:
    return user_type.lower() == "bot" or login.endswith("[bot]")


# Status lines the crew posts about its own workflow. They are not review
# feedback, and in the last-N window they crowded out the real verdicts.
_STATUS_COMMENT_PREFIXES = (
    "🤖 **Addressing review feedback",
    "🤖 **Crew review started",
    "🤖 **Fix decision filed",
    "🤖 **Operator review requested",
    "🅿️",
)

MAX_FEEDBACK_CHARS_PER_ITEM = 3000
MAX_FEEDBACK_ITEMS = 12


def _gather_review_comments(github: GitHubClient, pr_number: int) -> list[dict[str, str]]:
    """Every piece of review feedback the repair must answer (first-user B3).

    The old version read only issue comments, so a person's GitHub review
    ("Request changes" with its body and inline comments) never reached the
    engineer, and the last five comments were mostly crew status lines.
    Now:

    * people's submitted reviews (their latest decisive one, plus any later
      comments) and their inline comments come first, tagged ``owner``;
    * the crew's review comments follow, tagged ``crew``; the crew's own
      status lines are dropped.

    Best-effort: any read that fails is skipped, never raised.
    """
    out: list[dict[str, str]] = []
    reviews: list[dict[str, Any]] = []
    with suppress(Exception):
        reviews = list(github.list_pull_request_reviews(pr_number))
    human_reviews = [
        r
        for r in reviews
        if not _is_bot_login(str(r.get("user", "")), str(r.get("user_type", "")))
        and (str(r.get("body") or "").strip() or r.get("state") == "CHANGES_REQUESTED")
    ]
    for r in human_reviews:
        out.append(
            {
                "source": "owner",
                "user": str(r.get("user", "?")),
                "created_at": str(r.get("submitted_at", "?")),
                "state": str(r.get("state", "")),
                "body": str(r.get("body") or "(no summary; see inline comments)"),
            }
        )
    inline: list[dict[str, Any]] = []
    with suppress(Exception):
        inline = list(github.list_pull_request_review_comments(pr_number))
    for c in inline:
        if _is_bot_login(str(c.get("user", ""))):
            continue
        where = f"`{c.get('path', '?')}`" + (f" line {c['line']}" if c.get("line") else "")
        out.append(
            {
                "source": "owner",
                "user": str(c.get("user", "?")),
                "created_at": str(c.get("created_at", "?")),
                "state": "INLINE",
                "body": f"On {where}: {c.get('body', '')}",
            }
        )
    comments: list[dict[str, Any]] = []
    with suppress(Exception):
        comments = list(github.list_issue_comments(number=pr_number))
    for c in comments:
        body = str(c.get("body", "") or "")
        if body.lstrip().startswith(_STATUS_COMMENT_PREFIXES):
            continue
        login = str(c.get("user", ""))
        out.append(
            {
                "source": "crew" if _is_bot_login(login) else "owner",
                "user": login or "?",
                "created_at": str(c.get("created_at", "?")),
                "state": "COMMENT",
                "body": body,
            }
        )
    owner = [f for f in out if f["source"] == "owner"]
    crew = [f for f in out if f["source"] == "crew"]
    kept = owner[-MAX_FEEDBACK_ITEMS:] + crew[-max(MAX_FEEDBACK_ITEMS - len(owner), 3) :]
    for f in kept:
        if len(f["body"]) > MAX_FEEDBACK_CHARS_PER_ITEM:
            f["body"] = f["body"][:MAX_FEEDBACK_CHARS_PER_ITEM] + "\n[... truncated]"
    return kept


def render_review_feedback(feedback: list[dict[str, str]]) -> str:
    """The review-response prompt block: the owner's words first, binding."""
    owner = [f for f in feedback if f.get("source") == "owner"]
    crew = [f for f in feedback if f.get("source") != "owner"]
    parts: list[str] = []
    if owner:
        parts.append(
            "### The owner's review (binding: address every point, or say in the "
            "PR body exactly which point you could not address and why)"
        )
        parts.extend(
            f"#### {f.get('user', '?')} · {f.get('state', '')} · {f.get('created_at', '?')}\n"
            f"{f.get('body', '')}"
            for f in owner
        )
    if crew:
        parts.append("### Crew reviewer feedback")
        parts.extend(
            f"#### {f.get('user', '?')} · {f.get('created_at', '?')}\n{f.get('body', '')}"
            for f in crew
        )
    return (
        "\n\n".join(parts) or "(no review feedback available — diagnose from acceptance criteria)"
    )


# First-user test B2: the engineer wrote "COMPLETE post-change content"
# for files it had never been shown (only README / pyproject / … were
# fetched), so it rewrote `main()` from memory and broke the CLI. It now
# reads the current content of the source files it is likely to change.
SOURCE_EXTS: tuple[str, ...] = (
    ".py",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".go",
    ".rs",
    ".rb",
    ".java",
    ".kt",
    ".cs",
)
_SKIP_DIRS = ("node_modules/", "vendor/", "dist/", "build/", ".venv/", "__pycache__/", ".git/")
SMALL_REPO_SOURCE_FILES = 25
MAX_SOURCE_FILES = 10
MAX_SOURCE_CHARS_PER_FILE = 12000
MAX_SOURCE_CHARS_TOTAL = 60000


def pick_source_files(paths: list[str], plan_text: str) -> list[str]:
    """Which source files the engineer must read before writing (pure).

    A small repo (at most ``SMALL_REPO_SOURCE_FILES`` source files) is read
    whole: every file is a candidate for change, and reading all of them is
    cheap. Otherwise the files the plan or task names (by path, file name or
    module stem) come first, then the package entry points.
    """
    source = [
        p
        for p in paths
        if p.endswith(SOURCE_EXTS) and not any(f"/{d}" in f"/{p}" for d in _SKIP_DIRS)
    ]
    if len(source) <= SMALL_REPO_SOURCE_FILES:
        return sorted(source, key=lambda p: (p.count("/"), p))[:SMALL_REPO_SOURCE_FILES]
    text = plan_text.lower()

    def score(path: str) -> int:
        name = path.rsplit("/", 1)[-1].lower()
        stem = name.rsplit(".", 1)[0]
        if path.lower() in text:
            return 3
        if name in text:
            return 2
        if len(stem) > 3 and re.search(rf"\b{re.escape(stem)}\b", text):
            return 1
        return 0

    ranked = sorted((p for p in source if score(p) > 0), key=lambda p: (-score(p), p.count("/"), p))
    entry_points = [
        p
        for p in source
        if p.rsplit("/", 1)[-1] in ("__init__.py", "__main__.py", "cli.py", "main.py", "index.ts")
        and p not in ranked
    ]
    return [*ranked, *entry_points][:MAX_SOURCE_FILES]


_TRUNCATED_MARK = "[... truncated]\n"
# The longest file the read gate will put in a prompt whole. A longer file
# can't be rewritten safely as a whole-file patch, so an update to it is refused.
MAX_FULL_READ_CHARS = 60_000


def _shown_in_full(files: list[tuple[str, str]]) -> set[str]:
    """Paths whose whole content a prompt block showed (not cut short)."""
    return {path for path, content in files if not content.endswith(_TRUNCATED_MARK)}


def unread_updates(output: EngineerOutput, tree: set[str]) -> list[str]:
    """Existing files ``output`` rewrites without having read them whole (rule 3).

    A path already in the tree is an update whatever operation the model
    labelled it with. Outputs not built from this run's prompt (None) are
    not checked here.
    """
    if output.read_in_full is None:
        return []
    seen = set(output.read_in_full)
    return sorted({f.path for f in output.files if f.path in tree and f.path not in seen})


# Files the read gate fetched whole for this run. Every later prompt in the
# same run (allowlist, claim and preflight retries) shows them too, so a retry
# never rewrites a file it can no longer see.
_READ_WHOLE: ContextVar[tuple[tuple[str, str], ...]] = ContextVar("_READ_WHOLE", default=())


def _run_read_gate(
    *,
    output: EngineerOutput,
    github: GitHubClient,
    base_branch: str,
    retry: Callable[[list[tuple[str, str]]], EngineerOutput],
) -> tuple[EngineerOutput, str | None]:
    """Rule 3: the model never rewrites a file it hasn't read whole.

    An existing file the output rewrites without having seen all of it is
    fetched whole and the model is asked once more with it in the prompt.
    Still unread, or too long to show whole, the run stops before anything
    is pushed (go-tally, Dec 21: an edit anchored in a file the model never
    saw).
    """
    if output.read_in_full is None:
        return output, None
    try:
        tree = set(github.list_files(branch=base_branch))
    except Exception:  # noqa: BLE001 - no tree: the later gates fail loudly anyway
        return output, None
    unseen = unread_updates(output, tree)
    if not unseen:
        return output, None
    extra: list[tuple[str, str]] = list(_READ_WHOLE.get())
    too_long: list[str] = []
    for path in unseen:
        content: str | None = None
        with suppress(Exception):
            content = github.get_text_file(path=path, branch=base_branch)
        if content is None or len(content) > MAX_FULL_READ_CHARS:
            too_long.append(path)
        else:
            extra.append((path, content))
    if too_long:
        return output, (
            f"the engineer rewrote {', '.join(too_long)} without reading it whole, and it is "
            "too long to show whole; nothing was pushed"
        )
    _READ_WHOLE.set(tuple(extra))
    again = retry(extra)
    still = unread_updates(again, tree)
    if still:
        return again, (
            "the engineer rewrote files it hadn't read whole, twice: "
            f"{', '.join(still)}; nothing was pushed"
        )
    return again, None


def _gather_source_files(
    github: GitHubClient, base_branch: str, plan_text: str
) -> list[tuple[str, str]]:
    """Current content of the source files the engineer may change."""
    try:
        paths = list(github.list_files(branch=base_branch))
    except Exception:  # noqa: BLE001 - no tree, no source context
        return []
    out: list[tuple[str, str]] = []
    total = 0
    for path in pick_source_files(paths, plan_text):
        content: str | None = None
        with suppress(Exception):
            content = github.get_text_file(path=path, branch=base_branch)
        if not content:
            continue
        if len(content) > MAX_SOURCE_CHARS_PER_FILE:
            content = content[:MAX_SOURCE_CHARS_PER_FILE] + "\n\n[... truncated]\n"
        if total + len(content) > MAX_SOURCE_CHARS_TOTAL:
            break
        total += len(content)
        out.append((path, content))
    return out


def _gather_context_files(github: GitHubClient, base_branch: str) -> list[tuple[str, str]]:
    """Best-effort fetch of likely-relevant context files. Skips on error."""
    out: list[tuple[str, str]] = []
    for path in CONTEXT_PRIORITY_PATHS:
        if len(out) >= MAX_CONTEXT_FILES:
            break
        try:
            sha = github.get_file_sha(path=path, branch=base_branch)
            if sha is None:
                continue
            r = github._request(
                "GET",
                f"/repos/{github.repo}/contents/{path}",
                params={"ref": base_branch},
            )
            body = r.json()
            content = base64.b64decode(body["content"]).decode("utf-8", errors="replace")
            if len(content) > MAX_CONTEXT_CHARS_PER_FILE:
                content = content[:MAX_CONTEXT_CHARS_PER_FILE] + "\n\n[... truncated]\n"
            out.append((path, content))
        except (GitHubError, ValueError, KeyError):
            continue
    return out


def _run_engineer_llm(
    decision: Decision,
    manifest: Manifest,
    eng_min: MinionAgent,
    github: GitHubClient,
    base_branch: str,
    api_key: str,
    task: SprintTask | None = None,
    retry_attempt: int = 0,
    is_conflict_resolution: bool = False,
    is_review_response: bool = False,
    existing_pr_number: int | None = None,
    preflight_failure: object | None = None,
    claim_failure: list[str] | None = None,
    allowlist_failure: list[str] | None = None,
    extra_files: list[tuple[str, str]] | None = None,
) -> EngineerOutput:
    from crewai import Crew, Process, Task

    from minions.crews.factory import make_crewai_agent

    # Engineer output is whole-file JSON blobs (up to MAX_FILES_PER_PR files)
    # plus the PR title/body. The default 4096 max_tokens truncates the
    # structured payload mid-string for sprints with several files. Bump the
    # cap so Anthropic returns the whole EngineerOutput.
    eng = make_crewai_agent(eng_min, api_key=api_key, max_tokens=16384)

    context_files = _gather_context_files(github, base_branch)
    context_block = (
        "\n\n".join(f"### `{path}`\n```\n{content}\n```" for path, content in context_files)
        or "(no priority context files found)"
    )
    source_files = _gather_source_files(github, base_branch, _plan_text(decision, task))
    merged_extra = dict(_READ_WHOLE.get())
    merged_extra.update(dict(extra_files or []))
    extra = list(merged_extra.items())
    extra_paths = {path for path, _ in extra}
    context_files = [(p, c) for p, c in context_files if p not in extra_paths]
    source_files = [(p, c) for p, c in source_files if p not in extra_paths]
    shown = {path for path, _ in context_files}
    source_block = (
        "\n\n".join(
            f"### `{path}`\n```\n{content}\n```"
            for path, content in source_files
            if path not in shown
        )
        or "(no source files could be read)"
    )
    extra_block = (
        "\n\n## Files you are changing, in full (your update must keep everything "
        "here you aren't asked to change)\n"
        + "\n\n".join(f"### `{path}`\n```\n{content}\n```" for path, content in extra)
        if extra
        else ""
    )
    read_in_full = _shown_in_full(context_files) | _shown_in_full(source_files) | extra_paths

    task_block = (
        textwrap.dedent(
            f"""\
            ## Refined Task
            Task id: {task.id}
            Sprint: {task.sprint_number}
            Category: {task.category}
            Owner: {task.owner_display_name or task.owner_agent_id} ({task.owner_role})
            Title: {task.title}
            Description:
            {task.description}

            Acceptance criteria:
            {task.acceptance_criteria or "(none)"}
            """
        )
        if task
        else ""
    )
    implementation_target = "the Refined Task above" if task else "ONE concrete item from the plan"

    # Retry / conflict context — if we're here because a prior attempt failed
    # CI or a merge conflict opened, pull the actual signal the engineer
    # needs to fix it: CI failure log + (for conflicts) the file list with
    # `<<<<<<< / =======` markers from the current branch tip.
    mode_block = ""
    if is_conflict_resolution and existing_pr_number is not None:
        conflict_files = _gather_conflict_files(github, existing_pr_number, base_branch)
        read_in_full |= _shown_in_full(conflict_files)
        marker_block = (
            "\n\n".join(
                f"### `{path}` (has merge conflict markers)\n```\n{content}\n```"
                for path, content in conflict_files
            )
            or "(could not fetch conflict markers — proceed using the description)"
        )
        mode_block = textwrap.dedent(
            f"""\
            ## MODE: merge conflict resolution

            PR #{existing_pr_number} cannot merge: its branch has fallen behind
            `{base_branch}` and one or more files contain conflict markers
            (`<<<<<<<`, `=======`, `>>>>>>>`). Your job is to resolve those
            markers IN PLACE — keep the meaningful changes from both sides
            where possible, drop the markers, and produce the merged file
            contents.

            **DO NOT** open a new PR. DO NOT introduce unrelated changes.
            Touch ONLY the files with conflicts.

            ## Files with conflicts
            {marker_block}
            """
        )
    elif allowlist_failure:
        listed_paths = "\n".join(f"- `{p}`" for p in allowlist_failure)
        mode_block = (
            textwrap.dedent(
                f"""\
            ## MODE: file-allowlist retry (attempt #{retry_attempt})

            Your previous file set included paths the file allowlist
            REJECTS (CI config, secrets, credential stores, or files over
            the per-PR cap). Those files were NOT pushed, and a partial
            change set is never pushed: the PR has NOT been opened.
            Produce the COMPLETE change set again without the rejected
            paths. If the plan needs the work that lived in a rejected
            file, give it an allowed home (a module under `src/`, an
            existing writable file) and update every reference — a change
            set that quietly drops half the work is as wrong as one that
            ships it.

            ## Rejected paths
            """
            )
            + listed_paths
        )
    elif claim_failure:
        listed = "\n".join(f"- {c}" for c in claim_failure)
        mode_block = (
            textwrap.dedent(
                f"""\
            ## MODE: claim-check retry (attempt #{retry_attempt})

            Your previous file set states things that are NOT true of this
            repo. The PR has NOT been opened. Every sentence in the docs and
            the PR description must be true of the repo as it will be after
            this PR merges. CI, branch protection, commands and files that
            don't exist are false today; "until CI lands" or "once confirmed"
            doesn't make them true. Either remove the claim, state plainly
            that the thing doesn't exist yet, or add the missing file in this
            PR.

            ## False claims found
            """
            )
            + listed
        )
    elif preflight_failure is not None:
        failed_step = getattr(getattr(preflight_failure, "failed_step", None), "step", "build")
        stderr_tail = getattr(getattr(preflight_failure, "failed_step", None), "stderr_tail", "")
        stdout_tail = getattr(getattr(preflight_failure, "failed_step", None), "stdout_tail", "")
        mode_block = textwrap.dedent(
            f"""\
            ## MODE: preflight retry (attempt #{retry_attempt})

            Your previous file set FAILED the project's own preflight on the
            **{failed_step}** step. The PR has NOT been opened. Read the
            failure output below, fix the root cause (often a missing
            dependency, an import that doesn't exist, or a type error), and
            produce a new file set that will pass.

            Common patterns:
            * If the error is "Cannot find module 'X'", add X to
              ``package.json`` (or `pyproject.toml`) AND include the lockfile
              update in your patch set.
            * If the error is a TypeScript type mismatch, fix the offending
              type — do NOT suppress with `any` or `@ts-ignore`.
            * If the error is from a test, fix the production code, not the
              assertion, unless the assertion is wrong.

            ## Preflight failure ({failed_step})
            stderr:
            ```
            {(stderr_tail or "(empty)")[-2000:]}
            ```
            stdout:
            ```
            {(stdout_tail or "(empty)")[-1000:]}
            ```
            """
        )
    elif is_review_response and existing_pr_number is not None:
        comments_block = render_review_feedback(_gather_review_comments(github, existing_pr_number))
        mode_block = textwrap.dedent(
            f"""\
            ## MODE: review response (round #{retry_attempt})

            Reviewers requested changes on PR #{existing_pr_number}. Read
            their feedback below and produce the smallest possible commit on
            this same branch that addresses every legitimate concern. The
            owner's review outranks the crew's: where they disagree, follow
            the owner.

            **DO NOT** open a new PR. DO NOT rewrite unrelated code. If a
            reviewer comment is out of scope for this PR, ignore it here — it
            will be re-classified separately.

            ## Reviewer feedback to address
            {comments_block}
            """
        )
    elif retry_attempt > 0 and existing_pr_number is not None:
        ci_log_excerpt = _gather_ci_failure_excerpt(github, existing_pr_number)
        mode_block = textwrap.dedent(
            f"""\
            ## MODE: CI fix retry (attempt #{retry_attempt})

            A previous engineer attempt landed on this branch but CI failed.
            The PR is #{existing_pr_number}. Read the failing CI excerpt below
            and produce the smallest possible commit that turns CI green.

            **DO NOT** rewrite unrelated code. DO NOT open a new PR. Push
            ONLY the files that need to change to fix the failing checks.

            ## Failing CI excerpt
            ```
            {ci_log_excerpt or "(CI log not available — diagnose from the Acceptance criteria)"}
            ```
            """
        )

    if allowlist_failure and preflight_failure is not None:
        # A preflight correction that also stepped outside the allowlist:
        # the engineer is fixing both at once, so it hears about both.
        listed_paths = "\n".join(f"- `{p}`" for p in allowlist_failure)
        mode_block += (
            "\n\n## Also: file-allowlist rejections\n\n"
            "Your last correction attempt ALSO included paths the file "
            "allowlist rejects. They were not pushed and the partial set "
            "was not adopted. Keep every file inside the allowed set:\n" + listed_paths
        )

    # Category-aware guidance — drives the engineer to actually implement
    # features/bugs in real source code instead of defaulting to docs.
    category = task.category if task else None
    category_hint = ""
    example_title = "docs: clarify setup steps"
    if category == "feature":
        category_hint = (
            "This is a FEATURE. Modify real source code (controllers, models, "
            "services, components, tests). Add the new capability described in "
            "the acceptance criteria. A docs-only PR for a feature is a FAILURE."
        )
        example_title = "feat: <one-line description of the new capability>"
    elif category == "bug":
        category_hint = (
            "This is a BUG. Find the root cause in the existing code and patch "
            "it. Add or update a test that proves the fix. A docs-only PR for a "
            "bug is a FAILURE."
        )
        example_title = "fix: <one-line description of what was broken>"
    elif category == "tech_debt":
        category_hint = (
            "This is TECH DEBT. Refactor / clean up existing code; do not change "
            "behaviour. Tests must still pass. README/CONTRIBUTING-only changes "
            "are not enough — touch the real code."
        )
        example_title = "refactor: <what you cleaned up>"
    elif category == "ops":
        category_hint = (
            "This is OPS work. Touch infra / deploy / configuration. CI config "
            "is still off-limits (see forbidden paths) — focus on app-level "
            "configuration."
        )
        example_title = "chore: <ops change>"
    elif category == "docs":
        category_hint = "This is a DOCS task. README, CONTRIBUTING, ADRs, runbooks are appropriate."
        example_title = "docs: <what was clarified>"

    # engineer-learning D2: what this seat's recent reviews kept raising.
    from minions.learning.reviews import guidance_text

    seat = getattr(eng_min, "name", None)
    guidance = (guidance_text(seat) if seat else "") or "(no repeated review feedback yet)"

    # First-user test M2: with a task, the sprint plan is context, not the
    # assignment. The engineer saw the whole plan under "Plan / rationale"
    # and bundled four tasks into one PR, so three tasks stayed "Queued"
    # on the board while their changes sat in that PR.
    plan_heading = (
        "Sprint plan (context only: every other item has its own task; "
        "implement ONLY the Refined Task below):"
        if task is not None
        else "Plan / rationale:"
    )

    description = textwrap.dedent(
        f"""\
        You are an ENGINEER implementing an APPROVED change in project '{manifest.name}'.
        Your code becomes a real PR that ships. Doc-only output for a feature
        or bug task is a failed implementation — the operator will reject it.

        {mode_block}

        ## Approved Decision
        Title: {decision.summary}
        {plan_heading}
        {decision.diff_or_plan or decision.rationale}

        ## The owner's approval note
        {decision.resolved_reason or "(none)"}
        The owner wrote this when approving. Where it narrows the plan (skip
        an item, keep an item for a later sprint, add a constraint such as
        "no new dependencies"), follow it: it wins over the plan text above.
        It cannot widen the approved scope or override safety rules. If the
        note says this task should not be done now, output no files and say
        so in pr_body.

        {task_block}

        {guidance}

        ## Category guidance
        {category_hint or "Match your change to the type of work the plan asks for."}

        ## Repo context (read-only, for grounding)
        Default branch: {base_branch}
        {context_block}

        ## Current source files (read these before you change any of them)
        {source_block}{extra_block}

        ## Your task
        Implement {implementation_target}. The PR must satisfy the acceptance
        criteria above. Code changes go to real source files (e.g. `src/...`,
        `app/...`, `lib/...`, `backend/...`, `frontend/...`), not README.

        Hard rules:
          - Do NOT modify CI config (`.github/`, `.gitlab/`, `ci/`).
          - Do NOT delete files.
          - Do NOT touch `.env*` (the forbidden-path filter rejects them anyway).
          - Stay within {MAX_FILES_PER_PR} files.
          - Each file is the COMPLETE post-change content (not a diff).
          - Only change an existing file whose whole content is shown above.
            A file marked "[... truncated]" is not shown whole: don't rewrite it.
          - A file you "update" must be the current content shown above with
            your change applied. Keep every existing public function and its
            signature, CLI flags and arguments, output format and encoding
            unless the task explicitly asks to change them.
          - Do NOT rewrite existing tests to fit your change. Add new tests;
            change an existing assertion only when the task says the old
            behaviour was wrong, and say so in the PR body.
          - The PR body may only describe files that are in `files` and
            functions that exist in them.
          - If you cannot ground the change in the repo context above, prefer
            a minimal, well-tested first cut over a sprawling rewrite.

        ## Output schema (EngineerOutput)
        {{
          "pr_title": "<conventional commit, e.g. '{example_title}'>",
          "pr_body": "<markdown body: context, change, files touched, testing approach>",
          "files": [
            {{"path": "...", "content": "...", "operation": "create"|"update"}}
          ]
        }}
        """
    )

    task = Task(
        description=description,
        agent=eng,
        expected_output=(
            f"An EngineerOutput JSON with pr_title, pr_body, and up to {MAX_FILES_PER_PR} files. "
            "Each file's content must be the complete file, not a diff."
        ),
        output_pydantic=EngineerOutput,
    )
    crew = Crew(agents=[eng], tasks=[task], process=Process.sequential, verbose=False)
    try:
        result = crew.kickoff()
    finally:
        clear_attribution()

    pydantic_out = getattr(result, "pydantic", None)
    out = (
        pydantic_out
        if isinstance(pydantic_out, EngineerOutput)
        else _parse_output_loose(str(result))
    )
    out.read_in_full = sorted(read_in_full)
    return out


def _parse_output_loose(text: str) -> EngineerOutput:
    """Best-effort JSON parse from a text blob (CrewAI may not always return strict structured)."""
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    body = m.group(1) if m else text
    try:
        data = json.loads(body)
        return EngineerOutput.model_validate(data)
    except (ValueError, json.JSONDecodeError):
        return EngineerOutput(
            pr_title="(unparseable engineer output)",
            pr_body=(
                "Engineer output could not be parsed as EngineerOutput JSON.\n\n"
                "Raw output (truncated):\n```\n" + text[:1500] + "\n```"
            ),
            files=[],
        )


def _repo_facts(github: GitHubClient, branch: str) -> str:
    """What the repo has today, for the reviewer (#290). Best-effort."""
    lines: list[str] = []
    try:
        files = github.list_files(branch=branch)
        workflows = [f for f in files if f.startswith(".github/workflows/")]
        lines.append(
            "- CI workflows: " + (", ".join(workflows) if workflows else "none (no CI exists)")
        )
        manifests = [
            m
            for m in ("package.json", "requirements.txt", "pyproject.toml", "go.mod", "Makefile")
            if m in files
        ]
        lines.append("- Package manifests: " + (", ".join(manifests) or "none"))
    except Exception:  # noqa: BLE001
        lines.append("- Repo tree: could not be read")
    protected: bool | None = None
    with suppress(Exception):
        protected = github.branch_protected(branch)
    lines.append(
        f"- `{branch}` branch protection: " + {True: "on", False: "off", None: "unknown"}[protected]
    )
    return "\n".join(lines)


_TTL_CONTENT_BUDGET = 12_000  # chars of file content shown to the reviewer


def _ttl_file_block(allowed_files: list[FilePatch]) -> str:
    """The files themselves, not their sizes: a review that can't read the
    diff approves whatever the PR body says (#290)."""
    out: list[str] = []
    budget = _TTL_CONTENT_BUDGET
    for f in allowed_files:
        body = f.content if len(f.content) <= budget else f.content[:budget] + "\n…(truncated)"
        budget = max(0, budget - len(body))
        out.append(f"### {f.operation} `{f.path}`\n```\n{body}\n```")
    return "\n\n".join(out)


def _run_ttl_review(
    decision: Decision,
    manifest: Manifest,
    output: EngineerOutput,
    allowed_files: list[FilePatch],
    pr_url: str,
    api_key: str,
    *,
    claim_check: str = "not run",
    repo_facts: str = "(unknown)",
) -> str:
    from crewai import Crew, Process, Task

    from minions.crews.factory import make_crewai_agent

    ttl_min = build_named_agent(
        Role.TTL,
        project=manifest.name,
        manifest=manifest,
        cadence=manifest.cadence_profile,
    )
    ttl = make_crewai_agent(ttl_min, api_key=api_key)

    files_block = _ttl_file_block(allowed_files)

    description = textwrap.dedent(
        f"""\
        You are reviewing a draft PR opened by an Engineer in project '{manifest.name}'.

        ## PR
        URL: {pr_url}
        Title: {output.pr_title}

        Body:
        {output.pr_body}

        ## Repo facts (current default branch)
        {repo_facts}

        ## Automated claim check
        {claim_check}

        ## Files changed ({len(allowed_files)})
        {files_block}

        ## Source Decision
        {decision.summary}
        Plan: {decision.diff_or_plan or decision.rationale}

        ## Your task
        Write a short PR review comment in Markdown. Cover:
          - Does the change address the approved Decision faithfully?
          - Is every statement in the files and the PR body true of the repo
            after merge? Check them against the repo facts. A doc that
            describes CI, branch protection, commands or files that don't
            exist is false, not "provisional": never approve it on the hope
            that later work makes it true, and never invent a caveat the PR
            doesn't contain.
          - Any concerns: scope creep, missing tests, risky paths, breaking changes?
          - Verdict: **APPROVE** or **REQUEST_CHANGES** (only flag issues that would block merge).

        End with: "— {ttl_min.label} (Tech Team Lead)"
        """
    )

    task = Task(
        description=description,
        agent=ttl,
        expected_output="Short Markdown PR review with a verdict and signature.",
    )
    crew = Crew(agents=[ttl], tasks=[task], process=Process.sequential, verbose=False)
    # The engineer's attribution is cleared once its own crew finishes, so this
    # review set none and its cost was logged with no project (#166).
    set_attribution(
        project=manifest.name,
        decision_id=str(decision.id),
        role="tech_team_lead",
        tenant_id=manifest.tenant_id,
        founder=manifest.tenant_id is None,
    )
    try:
        return str(crew.kickoff())
    finally:
        clear_attribution()
