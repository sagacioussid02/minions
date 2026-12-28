"""Post-deploy verification sweep.

For each active project with ``deploy.target != none``:

1. Find the most recently merged PR on the project's default branch.
2. Look up the matching Vercel deployment by sha.
3. Wait until it reaches a terminal state (READY / ERROR / CANCELED).
4. Run the deterministic health-check verifier.
5. If status is UNHEALTHY → file a ``risk=high`` revert Decision (deduped).
6. Persist the DeploymentRecord (idempotent by sha — re-runs UPDATE).

Failures are caught per-project. No LLM. Cost: zero Anthropic, a
handful of HTTP requests per project per tick.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from minions.approval.service import submit_for_approval
from minions.approval.store import DecisionStore
from minions.crews.work_order_checks import CheckResult, evaluate_work_order_checks
from minions.deployments.revert import (
    file_revert_decision,
    find_open_revert_decision,
)
from minions.deployments.store_factory import DeploymentStoreLike
from minions.deployments.verifier import run_health_checks
from minions.models.decision import Decision, DecisionType
from minions.models.deployment import (
    DeploymentReceipt,
    DeploymentRecord,
    DeploymentStatus,
    ResolvedDeployment,
)
from minions.models.manifest import Manifest, load_active_manifests
from minions.models.sprint_plan import WorkCheck, render_work_check
from minions.notify.base import Notifier

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord
    from minions.crews.engineer_runs_store_factory import EngineerRunStoreLike
    from minions.deployments.receipt import DeploymentReceiptStore
    from minions.github.client import GitHubClient
    from minions.models.task import Task
    from minions.tasks.store_factory import TaskStoreLike

logger = logging.getLogger(__name__)


class DeploymentOutcome(BaseModel):
    project: str
    status: Literal[
        "healthy",
        "unhealthy",
        "failed",
        "abandoned",
        "skipped",
        "error",
    ]
    merge_sha: str | None = None
    pr_number: int | None = None
    revert_decision_id: str | None = None
    failed_probes: int = 0
    total_probes: int = 0
    reason: str | None = None
    # Sweep verdicts are never acceptance-grade (D8): the sweep reads the
    # latest head and may fall back to URL probes, so its "healthy" can
    # attach to the wrong release. Only ``verify_deployment_receipt``,
    # keyed to a specific merge commit, issues an acceptance receipt.
    acceptance_grade: bool = False


class WorkOrderCheckOutcome(BaseModel):
    """One merged run's work-order re-evaluation on main (task 7)."""

    project: str
    pr_number: int | None = None
    task_id: str | None = None
    # passed: every check passed. failed: a check failed, or stayed
    # unknown once a main-branch test record existed. pending: checks
    # are unknown and no test record exists yet — re-checked next sweep.
    status: Literal["passed", "failed", "pending"]
    merge_sha: str | None = None
    failure_decision_id: str | None = None
    checks_total: int = 0
    checks_failed: int = 0
    reason: str | None = None


class DeploymentSweepReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[DeploymentOutcome] = Field(default_factory=list)
    work_order_outcomes: list[WorkOrderCheckOutcome] = Field(default_factory=list)

    @property
    def unhealthy(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "unhealthy")

    @property
    def healthy(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "healthy")


def run_post_deploy_verify(
    *,
    projects_dir: Path,
    deployment_store: DeploymentStoreLike,
    decision_store: DecisionStore,
    notifier: Notifier,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    dry_run: bool = True,
    projects: list[str] | None = None,
    runs_store: EngineerRunStoreLike | None = None,
    task_store: TaskStoreLike | None = None,
    work_order_limit: int = 20,
) -> DeploymentSweepReport:
    """Run the verifier sweep across active projects.

    When ``runs_store`` and ``task_store`` are given (and this is not a
    dry run), the sweep additionally re-runs merged work orders' checks
    on main (work-orders-plan-gate task 7) — see
    ``_check_work_orders_for_project``. The deploy probes stay
    founder-only; the work-order pass covers tenant projects as well,
    each through its own manifest's client. Without the stores the
    sweep behaves exactly as it did before work orders.
    """
    started = datetime.now(tz=UTC).isoformat()
    # Founder projects only for the DEPLOY probes: tenant deploys are
    # checked by the tenant Site Sentry job through the safe client
    # (#262). The work-order re-check below is a different pass — it
    # covers tenant projects too, through each manifest's own
    # (installation-scoped) GitHub client (test-evidence fix, Dec 28:
    # tenant work orders previously never got a post-merge evaluation
    # at all, because both this filter and the run filter in
    # _check_work_orders_for_project excluded every tenant row).
    all_manifests = load_active_manifests(projects_dir)
    manifests = {n: m for n, m in all_manifests.items() if m.tenant_id is None}
    if projects:
        wanted = {p.lower() for p in projects}
        manifests = {n: m for n, m in manifests.items() if n.lower() in wanted}
        work_order_manifests = {n: m for n, m in all_manifests.items() if n.lower() in wanted}
    else:
        work_order_manifests = all_manifests

    outcomes: list[DeploymentOutcome] = []
    for name, manifest in manifests.items():
        outcomes.append(
            _run_one(
                manifest=manifest,
                deployment_store=deployment_store,
                decision_store=decision_store,
                notifier=notifier,
                open_github_client=open_github_client,
                dry_run=dry_run,
            )
        )
        _ = name

    work_order_outcomes: list[WorkOrderCheckOutcome] = []
    if runs_store is not None and task_store is not None and not dry_run:
        for manifest in work_order_manifests.values():
            work_order_outcomes.extend(
                _check_work_orders_for_project(
                    manifest=manifest,
                    runs_store=runs_store,
                    task_store=task_store,
                    decision_store=decision_store,
                    notifier=notifier,
                    open_github_client=open_github_client,
                    limit=work_order_limit,
                )
            )

    return DeploymentSweepReport(
        started_at=started,
        finished_at=datetime.now(tz=UTC).isoformat(),
        outcomes=outcomes,
        work_order_outcomes=work_order_outcomes,
    )


def _run_one(
    *,
    manifest: Manifest,
    deployment_store: DeploymentStoreLike,
    decision_store: DecisionStore,
    notifier: Notifier,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    dry_run: bool,
) -> DeploymentOutcome:
    project = manifest.name
    cfg = manifest.deploy

    if cfg.target == "none":
        return DeploymentOutcome(
            project=project,
            status="skipped",
            reason="deploy.target=none",
        )
    if cfg.target not in {"vercel", "generic"}:
        return DeploymentOutcome(
            project=project,
            status="skipped",
            reason=f"deploy.target={cfg.target!r} not supported yet",
        )
    if not cfg.production_url:
        return DeploymentOutcome(
            project=project,
            status="skipped",
            reason="no production_url configured",
        )
    if manifest.source.kind != "github" or not manifest.source.repo:
        return DeploymentOutcome(
            project=project,
            status="skipped",
            reason="non-github project — cannot resolve merge sha",
        )

    github = open_github_client(manifest)
    if github is None:
        return DeploymentOutcome(
            project=project,
            status="error",
            reason="failed to open GitHub client",
        )

    # Find the most-recent merged-to-main commit sha.
    try:
        with github:
            branch_ref = github.get_branch_ref(manifest.source.default_branch)
            merge_sha = branch_ref.sha
    except Exception as e:  # noqa: BLE001
        return DeploymentOutcome(
            project=project,
            status="error",
            reason=f"github head lookup failed: {e}",
        )

    # Idempotent: one row per (project, merge_sha). If we already verified
    # this sha, re-use that record so we never spam duplicate revert
    # Decisions.
    record = deployment_store.find_by_sha(project, merge_sha) or DeploymentRecord(
        project=project,
        merge_sha=merge_sha,
        deploy_target=cfg.target,
        production_url=cfg.production_url,
    )

    if record.status == DeploymentStatus.HEALTHY:
        return DeploymentOutcome(
            project=project,
            status="healthy",
            merge_sha=merge_sha,
            total_probes=len(record.health_check_results),
            reason="already verified healthy",
        )

    if dry_run:
        return DeploymentOutcome(
            project=project,
            status="skipped",
            merge_sha=merge_sha,
            reason="dry-run — would probe production_url",
        )

    # Vercel readiness gate: when target=vercel and a token is available,
    # poll the Vercel API until the deployment matching this sha reaches a
    # terminal state. On ERROR/CANCELED we file the revert immediately
    # without bothering with HTTP probes. On token-missing or sha-not-found
    # we fall through to direct URL probing (same as generic).
    if cfg.target == "vercel":
        poll_outcome = _poll_vercel(record=record, project=project, merge_sha=merge_sha)
        if poll_outcome is not None:
            with suppress(Exception):
                deployment_store.save(record)
            if poll_outcome.status == "unhealthy":
                _file_revert_if_new(
                    record=record,
                    project=project,
                    merge_sha=merge_sha,
                    decision_store=decision_store,
                    notifier=notifier,
                    deployment_store=deployment_store,
                    outcome=poll_outcome,
                )
                _emit_learning(record=record, healthy=False)
            return poll_outcome

    record.status = DeploymentStatus.CHECKING
    record = run_health_checks(config=cfg, record=record)
    with suppress(Exception):
        deployment_store.save(record)

    if record.status == DeploymentStatus.HEALTHY:
        _emit_learning(record=record, healthy=True)
        return DeploymentOutcome(
            project=project,
            status="healthy",
            merge_sha=merge_sha,
            total_probes=len(record.health_check_results),
            failed_probes=0,
        )

    # Unhealthy — dedupe against existing revert decision for this sha.
    existing = find_open_revert_decision(
        project=project,
        merge_sha=merge_sha,
        decision_store=decision_store,
    )
    if existing is not None:
        return DeploymentOutcome(
            project=project,
            status="unhealthy",
            merge_sha=merge_sha,
            total_probes=len(record.health_check_results),
            failed_probes=record.failed_count,
            revert_decision_id=str(existing.id),
            reason="revert decision already pending/approved",
        )

    try:
        decision = file_revert_decision(
            record=record,
            decision_store=decision_store,
            notifier=notifier,
        )
        record.revert_decision_id = str(decision.id)
        with suppress(Exception):
            deployment_store.save(record)
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "post-deploy: revert-decision filing failed for %s: %s",
            project,
            e,
            exc_info=True,
        )
        return DeploymentOutcome(
            project=project,
            status="error",
            merge_sha=merge_sha,
            total_probes=len(record.health_check_results),
            failed_probes=record.failed_count,
            reason=f"revert decision filing failed: {e}",
        )

    _emit_learning(record=record, healthy=False)
    return DeploymentOutcome(
        project=project,
        status="unhealthy",
        merge_sha=merge_sha,
        total_probes=len(record.health_check_results),
        failed_probes=record.failed_count,
        revert_decision_id=record.revert_decision_id,
    )


def classify_run(
    *,
    human_steps: list[str] | tuple[str, ...] = (),
    human_merged: bool = False,
    human_deployed: bool = False,
    human_verified: bool = False,
) -> Literal["acceptance", "recovery_test"]:
    """Close-out classification (D8): any human step = recovery test."""
    steps = _human_steps(
        human_steps=human_steps,
        human_merged=human_merged,
        human_deployed=human_deployed,
        human_verified=human_verified,
    )
    return "recovery_test" if steps else "acceptance"


def _human_steps(
    *,
    human_steps: list[str] | tuple[str, ...] = (),
    human_merged: bool = False,
    human_deployed: bool = False,
    human_verified: bool = False,
) -> list[str]:
    steps = list(human_steps)
    for flag, name in (
        (human_merged, "merge"),
        (human_deployed, "deploy"),
        (human_verified, "verify"),
    ):
        if flag and name not in steps:
            steps.append(name)
    return steps


def verify_deployment_receipt(
    *,
    project: str,
    pr_number: int,
    reviewed_head_sha: str,
    merge_commit_sha: str,
    deployment_store: DeploymentStoreLike | None = None,
    receipt_store: DeploymentReceiptStore | None = None,
    deployment: ResolvedDeployment | None = None,
    deployment_lookup: Callable[[str], ResolvedDeployment | None] | None = None,
    probe_healthy: bool = False,
    human_steps: list[str] | tuple[str, ...] = (),
    human_merged: bool = False,
    human_deployed: bool = False,
    human_verified: bool = False,
    now: datetime | None = None,
) -> DeploymentReceipt | None:
    """Issue a deployment receipt for one specific merge, or return None.

    The deployment is resolved *for the merge commit* — via the explicit
    ``deployment``, via ``deployment_lookup(merge_commit_sha)``, or via an
    already-verified ``DeploymentRecord`` whose SHA is the merge commit.
    A receipt is issued only when all of these hold:

    * a deployment was resolved (a URL probe alone, however healthy,
      resolves no deployment — ``probe_healthy`` never substitutes);
    * the deployment carries a build identifier;
    * the deployment's commit is exactly ``merge_commit_sha`` — never
      the reviewed head (the squash case) and never a later head that
      moved after the merge;
    * verification against that build is healthy.

    On success the receipt is persisted to ``receipt_store`` when one
    is given. A human-performed step does not block the receipt — it
    reclassifies it: ``receipt.classification`` is ``recovery_test``
    and ``receipt.is_acceptance_pass`` is False.
    """
    resolved = deployment
    if resolved is None and deployment_lookup is not None:
        resolved = deployment_lookup(merge_commit_sha)
    if resolved is None and deployment_store is not None:
        # An already-healthy record counts only when its SHA *is* the
        # merge commit — find_by_sha is keyed by exactly that SHA, so a
        # healthy record for a moved head or the reviewed head is never
        # picked up here.
        record = deployment_store.find_by_sha(project, merge_commit_sha)
        if record is not None:
            resolved = ResolvedDeployment(
                build_id=record.target_deploy_id,
                commit_sha=record.merge_sha,
                healthy=record.status == DeploymentStatus.HEALTHY,
                verification_result=record.status.value,
            )
    if resolved is None:
        # Probe-only health (probe_healthy=True) reaches here with no
        # resolved deployment and never produces a receipt on its own.
        _ = probe_healthy
        return None
    if not resolved.build_id:
        return None
    if resolved.commit_sha != merge_commit_sha:
        return None
    if not resolved.healthy or resolved.verification_result != "healthy":
        return None

    issued = now or datetime.now(tz=UTC)
    receipt = DeploymentReceipt(
        project=project,
        pr_number=pr_number,
        reviewed_head_sha=reviewed_head_sha,
        merge_commit_sha=merge_commit_sha,
        deployed_build_id=resolved.build_id,
        deployed_commit_sha=resolved.commit_sha,
        verification_result=resolved.verification_result,
        human_steps=_human_steps(
            human_steps=human_steps,
            human_merged=human_merged,
            human_deployed=human_deployed,
            human_verified=human_verified,
        ),
        issued_at=issued,
        verified_at=issued,
    )
    if receipt_store is not None:
        with suppress(Exception):
            receipt_store.save(receipt)
    return receipt


def _poll_vercel(
    *,
    record: DeploymentRecord,
    project: str,
    merge_sha: str,
) -> DeploymentOutcome | None:
    """Poll Vercel for the deployment matching this sha.

    Returns:
      - None when polling cannot run (no token / sha not found) — caller
        falls through to direct URL probing.
      - DeploymentOutcome(status="unhealthy") when Vercel reports
        ERROR/CANCELED — caller files the revert without HTTP probes.
      - None when state reaches READY — caller proceeds to HTTP probes.
      - DeploymentOutcome(status="abandoned") on timeout.
    """
    from minions.deployments.vercel import (
        TERMINAL_STATES,
        find_deployment_by_sha,
        wait_until_terminal,
    )
    from minions.secrets import get_vercel_token

    token = get_vercel_token(project)
    if not token:
        logger.info("post-deploy: no VERCEL_TOKEN for %s — skipping readiness poll", project)
        return None
    handle = find_deployment_by_sha(token=token, sha=merge_sha)
    if handle is None:
        logger.info("post-deploy: vercel had no deployment for sha %s (%s)", merge_sha[:8], project)
        return None
    if handle.state not in TERMINAL_STATES:
        handle = wait_until_terminal(token=token, deployment_id=handle.id)
    if handle.state in {"ERROR", "CANCELED"}:
        record.status = DeploymentStatus.UNHEALTHY
        record.target_deploy_id = handle.id
        record.findings_md = (
            f"Vercel reported state={handle.state} for deployment {handle.id}; "
            "no HTTP probes were run (build did not reach READY)."
        )
        return DeploymentOutcome(
            project=project,
            status="unhealthy",
            merge_sha=merge_sha,
            reason=f"vercel state={handle.state}",
        )
    if handle.state != "READY":
        return DeploymentOutcome(
            project=project,
            status="abandoned",
            merge_sha=merge_sha,
            reason=f"vercel state={handle.state} after timeout",
        )
    return None


def _file_revert_if_new(
    *,
    record: DeploymentRecord,
    project: str,
    merge_sha: str,
    decision_store: DecisionStore,
    notifier: Notifier,
    deployment_store: DeploymentStoreLike,
    outcome: DeploymentOutcome,
) -> None:
    existing = find_open_revert_decision(
        project=project,
        merge_sha=merge_sha,
        decision_store=decision_store,
    )
    if existing is not None:
        outcome.revert_decision_id = str(existing.id)
        outcome.reason = "revert decision already pending/approved"
        return
    try:
        decision = file_revert_decision(
            record=record,
            decision_store=decision_store,
            notifier=notifier,
        )
        record.revert_decision_id = str(decision.id)
        outcome.revert_decision_id = str(decision.id)
        with suppress(Exception):
            deployment_store.save(record)
    except Exception as e:  # noqa: BLE001
        logger.warning(
            "post-deploy: revert-decision filing failed for %s: %s",
            project,
            e,
            exc_info=True,
        )


# ---------------------------------------------------------------------------
# Work orders: checks re-run on main after merge (work-orders-plan-gate D5,
# task 7). A merged crew PR whose task carries a work order gets its checks
# re-evaluated against the default branch; a fail — or an unknown once a
# main-branch test record exists — files an owner-visible failure through
# the same Decision surfacing the revert path uses, plus an activity
# record naming the order, the check and the PR. A pass is recorded on
# the run's record. Runs whose task has no work order are untouched.
#
# Tenant runs (test-evidence fix, Dec 28) get the same re-evaluation
# through their own manifest's installation client, but file no owner
# Decision — the outcome lands on the run's stamps and the tenant's
# activity feed. Either way the post-merge results are stored in
# ``work_order_post_merge_results``, never over the PR-time receipt in
# ``work_order_check_results``.
# ---------------------------------------------------------------------------

WORK_ORDER_FAILURE_KIND = "work_order_check_failed"

# Conclusions that mean a completed check run did not pass. Mirrors the
# aggregation in ``GitHubClient.get_commit_check_status`` /
# ``initiative.collectors`` (no single named "tests" check exists in
# this codebase — CI state is the aggregate of a commit's check runs).
_FAILED_CHECK_CONCLUSIONS = frozenset(
    {"failure", "timed_out", "cancelled", "action_required", "startup_failure"}
)

# Bound on test files read while looking for a named test on main.
MAX_TEST_FILES_SCANNED = 100


def _is_test_path(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    name = parts[-1]
    if any(p in {"tests", "test", "__tests__"} for p in parts[:-1]):
        return True
    return name.startswith("test_") or name.endswith(
        ("_test.py", "_test.go", ".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx")
    )


class MainTestEvidence:
    """Test evidence for a merge commit, from its GitHub check runs.

    Commit-scoped: built from ``list_commit_check_runs(merge_sha)`` —
    the post-merge CI record for that exact commit on main.

    A *record* exists only when at least one completed check run
    actually executed and reported an outcome — a success, or one of
    the failure conclusions. Completed runs that were skipped or
    neutral are not a test record: the earlier version of this class
    treated any completed run as one, so a skipped lint run made the
    base suite read as passed (Dot's replay, Dec 28). The base suite
    verdict is then: any completed failure → the suite did not pass;
    otherwise (at least one success, no failures) → it passed.

    A named test counts as passed only when the suite passed AND the
    name is a test-case *definition* in a test file on main, extracted
    with the stack-aware patterns in
    ``base_test_check.extract_test_case_names`` — never when the name
    merely appears in the file's text (a comment mentioning the test
    used to return pass here). Absent → None (unverifiable, never a
    pass), so the run is left for a later sweep instead of being
    failed on a guess.
    """

    def __init__(
        self,
        check_runs: list[dict[str, Any]],
        *,
        read_file: Callable[[str], str | None],
        files: list[str],
    ) -> None:
        self._completed = [r for r in check_runs if str(r.get("status") or "") == "completed"]
        self._read_file = read_file
        self._files = files

    @property
    def _executed(self) -> list[dict[str, Any]]:
        """Completed runs that actually executed: success or a failure."""
        return [
            r
            for r in self._completed
            if str(r.get("conclusion") or "") == "success"
            or str(r.get("conclusion") or "") in _FAILED_CHECK_CONCLUSIONS
        ]

    @property
    def has_record(self) -> bool:
        """True once a main-branch test record exists (see class docstring)."""
        return bool(self._executed)

    def base_tests_passed(self) -> bool | None:
        if not self._executed:
            return None
        return not any(
            str(r.get("conclusion") or "") in _FAILED_CHECK_CONCLUSIONS for r in self._executed
        )

    def test_passed(self, name: str) -> bool | None:
        base = self.base_tests_passed()
        if base is None:
            return None
        if not base:
            return False
        # The suite passed on main; the named test counts as passed only
        # when it is a test-case definition in a test file on main.
        # Absent → None (unverifiable, never a pass).
        from minions.crews.base_test_check import extract_test_case_names

        scanned = 0
        for path in self._files:
            if not _is_test_path(path):
                continue
            if scanned >= MAX_TEST_FILES_SCANNED:
                break
            scanned += 1
            content = self._read_file(path)
            if content is not None and name in extract_test_case_names(path, content):
                return True
        return None


def _work_order_checks_for_task(task: Task | None) -> list[WorkCheck]:
    """The task's work-order checks, rehydrated from its payload.

    Same drop-don't-fail convention as the PR-time resolver in
    ``crews/engineer.py``: no task / no order / no checks → empty.
    """
    if task is None:
        return []
    order = task.payload.get("work_order")
    if not isinstance(order, dict):
        return []
    raw = order.get("checks")
    if not isinstance(raw, list):
        return []
    out: list[WorkCheck] = []
    for entry in raw:
        with suppress(Exception):
            out.append(WorkCheck.model_validate(entry))
    return out


def find_open_work_order_failure(
    *,
    project: str,
    task_id: str,
    pr_number: int,
    check_rendered: str,
    decision_store: DecisionStore,
) -> Decision | None:
    """Dedupe: an open failure Decision for this (run's order, check, PR)."""
    from minions.models.decision import DecisionStatus

    open_statuses = (DecisionStatus.PENDING, DecisionStatus.APPROVED)
    for d in decision_store.list_all():
        if d.project != project or d.status not in open_statuses:
            continue
        extras = getattr(d, "model_extra", None) or {}
        if extras.get("kind") != WORK_ORDER_FAILURE_KIND:
            continue
        if (
            extras.get("task_id") == task_id
            and extras.get("pr_number") == pr_number
            and extras.get("check") == check_rendered
        ):
            return d
    return None


def file_work_order_failure_decision(
    *,
    project: str,
    run: EngineerRunRecord,
    merge_sha: str,
    result: CheckResult,
    all_results: list[CheckResult],
    decision_store: DecisionStore,
    notifier: Notifier,
) -> Decision:
    """File the owner-visible failure for one check that broke on main.

    Same surfacing as the sweep's revert path: a ``risk=high`` Decision
    submitted for approval (which also notifies the owner). An unknown
    result reaches here only once a main test record exists, and is
    worded as unverifiable, never as a plain failure.
    """
    rendered = render_work_check(result.check)
    unverifiable = result.status == "unknown"
    verdict = "could not be verified on main" if unverifiable else "failed on main"
    summary = f"work-order check {verdict}: {project} PR #{run.pr_number} — {rendered}"
    rationale = (
        f"The post-merge sweep re-ran work order (task {run.task_id})'s "
        f"checks against main after PR #{run.pr_number} merged "
        f"(merge commit {merge_sha[:12]}). Check `{rendered}` {verdict}: "
        f"{result.detail}. Either fix main forward or revert the merge."
    )
    body_lines = [
        f"## Work-order check {verdict} — {project}",
        "",
        f"- order (task id): `{run.task_id}`",
        f"- PR: #{run.pr_number}",
        f"- merge sha: `{merge_sha}`",
        f"- check: `{rendered}`",
        f"- result: {result.status} — {result.detail}",
        "",
        "### All checks for this order on main",
        "",
        *[f"- {r.render()}" for r in all_results],
        "",
        "### Suggested operator action",
        "",
        "1. Confirm the breakage on main.",
        "2. Either fix forward, or revert the merge commit "
        f"(`git revert {merge_sha[:12]}` + open a PR).",
    ]
    decision = Decision(
        project=project,
        type=DecisionType.BUG,
        risk="high",
        summary=summary,
        rationale=rationale,
        diff_or_plan="\n".join(body_lines),
        proposer_role="cloud_devops",
        proposer_agent_id=f"post_deploy_verify@{project}",
        requested_by_role="cloud_devops",
        priority="p1",
        expedited=True,
        pr_url=run.pr_url,
    )
    decision.__pydantic_extra__ = {
        "kind": WORK_ORDER_FAILURE_KIND,
        "task_id": run.task_id,
        "pr_number": run.pr_number,
        "merge_sha": merge_sha,
        "check": rendered,
        "check_status": result.status,
    }
    submit_for_approval(decision, store=decision_store, notifier=notifier)
    return decision


def _record_work_order_failure_activity(
    *,
    manifest: Manifest,
    run: EngineerRunRecord,
    merge_sha: str,
    result: CheckResult,
    decision_id: str | None,
) -> None:
    """The activity record naming the order, the check and the PR.

    ``decision_id`` is the filed failure Decision for founder runs;
    tenant runs file none (see ``_check_one_work_order``), and their
    record simply omits the key.
    """
    from minions import activity

    rendered = render_work_check(result.check)
    extra: dict[str, Any] = {
        "task_id": run.task_id,
        "pr_number": run.pr_number,
        "merge_sha": merge_sha,
        "check": rendered,
        "check_status": result.status,
    }
    if decision_id is not None:
        extra["failure_decision_id"] = decision_id
    with suppress(Exception):
        activity.append(
            activity.ActivityEntry(
                timestamp=datetime.now(tz=UTC),
                event="work_order_check_failed",
                run_id=f"work-order-check-{run.decision_id}",
                crew="post_deploy_verify",
                project=manifest.name,
                decision_id=run.decision_id,
                agents=(f"post_deploy_verify@{manifest.name}",),
                error=(
                    f"work-order check {rendered} "
                    f"{'could not be verified on main' if result.status == 'unknown' else 'failed on main'} "
                    f"(PR #{run.pr_number}): {result.detail}"
                )[:500],
                tenant_id=manifest.tenant_id,
                extra=extra,
            )
        )


def _finalized_work_order_outcome(
    run: EngineerRunRecord, *, checks_total: int
) -> WorkOrderCheckOutcome:
    """The report outcome for a run already finalized for its merge.

    Built from the run's stamps alone — the terminal
    ``work_order_checked_key`` ("<merge_sha>:pass" / ":failed") is the
    record of the evaluation that finalized it, so no GitHub visit is
    needed (or wanted: finalized runs must not consume the sweep's
    evaluation window).
    """
    key = run.work_order_checked_key or ""
    merge_sha, _, verdict = key.rpartition(":")
    return WorkOrderCheckOutcome(
        project=run.project,
        pr_number=run.pr_number,
        task_id=run.task_id,
        status="failed" if verdict == "failed" else "passed",
        merge_sha=merge_sha or None,
        failure_decision_id=run.work_order_failure_decision_id,
        checks_total=checks_total,
        reason="already evaluated for this merge",
    )


def _check_work_orders_for_project(
    *,
    manifest: Manifest,
    runs_store: EngineerRunStoreLike,
    task_store: TaskStoreLike,
    decision_store: DecisionStore,
    notifier: Notifier,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    limit: int,
) -> list[WorkOrderCheckOutcome]:
    project = manifest.name
    if manifest.source.kind != "github" or not manifest.source.repo:
        return []

    # Candidates first (task load is local): only merged crew runs of
    # THIS manifest's tenant whose task actually carries checks can
    # need a GitHub visit. (The run filter used to require
    # ``tenant_id is None``, which excluded every tenant run — tenant
    # work orders never got a post-merge evaluation at all.)
    #
    # Fair cursor: runs already finalized for their merge (a terminal
    # ``work_order_checked_key``) and runs whose task carries no
    # checks are excluded BEFORE the limit is applied, so a window
    # full of settled runs cannot starve older unresolved ones.
    # Finalized runs still appear in the report — as stamp-only
    # outcomes built from the record, with no GitHub visit.
    candidates: list[tuple[EngineerRunRecord, list[WorkCheck]]] = []
    finalized: list[WorkOrderCheckOutcome] = []
    runs = [
        r
        for r in runs_store.list_by_project(project)
        if r.tenant_id == manifest.tenant_id
        and r.pr_state == "merged"
        and r.pr_number is not None
        and r.task_id is not None
    ]
    runs.sort(key=lambda r: r.merged_at or r.completed_at, reverse=True)
    for run in runs:
        checks = _work_order_checks_for_task(task_store.get(run.task_id or ""))
        if not checks:
            continue
        if run.work_order_checked_key:
            finalized.append(_finalized_work_order_outcome(run, checks_total=len(checks)))
            continue
        if len(candidates) < limit:
            candidates.append((run, checks))
    if not candidates:
        return finalized

    github = open_github_client(manifest)
    if github is None:
        return finalized + [
            WorkOrderCheckOutcome(
                project=project,
                pr_number=run.pr_number,
                task_id=run.task_id,
                status="pending",
                reason="failed to open GitHub client",
            )
            for run, _ in candidates
        ]

    branch = manifest.source.default_branch
    outcomes: list[WorkOrderCheckOutcome] = list(finalized)
    with github:
        try:
            files = github.list_files(branch=branch)
        except Exception as e:  # noqa: BLE001
            logger.warning("work-order sweep: list_files failed for %s: %s", project, e)
            return outcomes + [
                WorkOrderCheckOutcome(
                    project=project,
                    pr_number=run.pr_number,
                    task_id=run.task_id,
                    status="pending",
                    reason=f"github file list failed: {e}",
                )
                for run, _ in candidates
            ]

        def read_file(path: str) -> str | None:
            with suppress(Exception):
                return github.get_text_file(path=path, branch=branch)
            return None

        for run, checks in candidates:
            outcomes.append(
                _check_one_work_order(
                    manifest=manifest,
                    run=run,
                    checks=checks,
                    github=github,
                    read_file=read_file,
                    files=files,
                    runs_store=runs_store,
                    decision_store=decision_store,
                    notifier=notifier,
                )
            )
    return outcomes


def _check_one_work_order(
    *,
    manifest: Manifest,
    run: EngineerRunRecord,
    checks: list[WorkCheck],
    github: GitHubClient,
    read_file: Callable[[str], str | None],
    files: list[str],
    runs_store: EngineerRunStoreLike,
    decision_store: DecisionStore,
    notifier: Notifier,
) -> WorkOrderCheckOutcome:
    project = manifest.name
    base = WorkOrderCheckOutcome(
        project=project, pr_number=run.pr_number, task_id=run.task_id, status="pending"
    )
    try:
        pr = github.get_pull_request(run.pr_number or 0)
    except Exception as e:  # noqa: BLE001 - looked at again next sweep
        return base.model_copy(update={"reason": f"PR lookup failed: {e}"})
    if not pr.merged or not pr.merge_commit_sha:
        return base.model_copy(update={"reason": "PR is not merged"})
    merge_sha = pr.merge_commit_sha
    base = base.model_copy(update={"merge_sha": merge_sha, "checks_total": len(checks)})

    # Terminal verdict already recorded for this merge: never re-file.
    if run.work_order_checked_key and run.work_order_checked_key.startswith(f"{merge_sha}:"):
        status = "failed" if run.work_order_checked_key.endswith(":failed") else "passed"
        return base.model_copy(
            update={
                "status": status,
                "failure_decision_id": run.work_order_failure_decision_id,
                "reason": "already evaluated for this merge",
            }
        )

    check_runs: list[dict[str, Any]] = []
    with suppress(Exception):
        check_runs = github.list_commit_check_runs(merge_sha)
    evidence = MainTestEvidence(check_runs, read_file=read_file, files=files)
    results = evaluate_work_order_checks(
        checks, read_file=read_file, files=files, test_evidence=evidence
    )
    # The post-merge receipt lives in its OWN field: it never
    # overwrites the PR-time evaluation in ``work_order_check_results``
    # (the sprint floor reads that field as the PR-time outcome, and
    # this sweep used to replace it — the two receipts are separate
    # records of two different evaluations).
    run.work_order_post_merge_results = [r.render() for r in results]

    failed = [r for r in results if r.status == "fail"]
    unknown = [r for r in results if r.status == "unknown"]
    # An unknown counts as a failure only once a main-branch test record
    # exists; before that the run stays pending and is re-checked.
    bad = failed + (unknown if evidence.has_record else [])
    if bad:
        first_decision_id = run.work_order_failure_decision_id
        # Tenant runs record the outcome on the run and in the tenant's
        # own activity feed only. Filing an owner Decision in the
        # shared store (and notifying on it) would put a tenant failure
        # in front of the founder's approval queue — an owner ask this
        # sweep must not widen. The run still gets its terminal stamps,
        # which is what the sprint floor reads.
        file_decisions = manifest.tenant_id is None
        for result in bad:
            rendered = render_work_check(result.check)
            filed_id: str | None = None
            if file_decisions:
                existing = find_open_work_order_failure(
                    project=project,
                    task_id=run.task_id or "",
                    pr_number=run.pr_number or 0,
                    check_rendered=rendered,
                    decision_store=decision_store,
                )
                if existing is not None:
                    first_decision_id = first_decision_id or str(existing.id)
                    continue
                try:
                    decision = file_work_order_failure_decision(
                        project=project,
                        run=run,
                        merge_sha=merge_sha,
                        result=result,
                        all_results=results,
                        decision_store=decision_store,
                        notifier=notifier,
                    )
                except Exception as e:  # noqa: BLE001
                    logger.warning(
                        "work-order sweep: failure filing failed for %s PR #%s: %s",
                        project,
                        run.pr_number,
                        e,
                        exc_info=True,
                    )
                    continue
                first_decision_id = first_decision_id or str(decision.id)
                filed_id = str(decision.id)
            _record_work_order_failure_activity(
                manifest=manifest,
                run=run,
                merge_sha=merge_sha,
                result=result,
                decision_id=filed_id,
            )
        run.work_order_failure_decision_id = first_decision_id
        run.work_order_checked_key = f"{merge_sha}:failed"
        with suppress(Exception):
            runs_store.update(run)
        return base.model_copy(
            update={
                "status": "failed",
                "checks_failed": len(bad),
                "failure_decision_id": first_decision_id,
            }
        )

    if not unknown:
        run.work_order_checked_key = f"{merge_sha}:pass"
        with suppress(Exception):
            runs_store.update(run)
        return base.model_copy(update={"status": "passed"})

    # Unknown with no test record yet: record the results but leave the
    # run unmarked so a later sweep re-checks it once CI on main lands.
    with suppress(Exception):
        runs_store.update(run)
    return base.model_copy(update={"reason": "checks unknown; no main-branch test record yet"})


def _emit_learning(*, record: DeploymentRecord, healthy: bool) -> None:
    """Phase 6: tag deploy outcomes for CTO (failures) and CEO (stable)."""
    with suppress(Exception):
        from minions.db.connection import has_database_url
        from minions.learning.capture import capture_deploy_outcome
        from minions.learning.store import AgentLearningStore
        from minions.learning.store_postgres import PostgresAgentLearningStore

        store: AgentLearningStore | PostgresAgentLearningStore
        if has_database_url():
            store = PostgresAgentLearningStore()
        else:
            from minions.__main__ import AGENT_LEARNING_PATH

            store = AgentLearningStore(AGENT_LEARNING_PATH)
        capture_deploy_outcome(record=record, healthy=healthy, store=store)
