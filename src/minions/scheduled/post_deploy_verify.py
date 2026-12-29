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
from collections.abc import Callable, Iterable
from contextlib import nullcontext, suppress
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
    # recorded (repair A round 2): a verdict written by an earlier pass,
    # reported as history; it is NOT re-verified in this pass.
    status: Literal["passed", "failed", "pending", "recorded"]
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
        try:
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
        except Exception as e:  # noqa: BLE001 — isolated per project (Dot #747.3)
            outcomes.append(
                DeploymentOutcome(
                    project=manifest.name, status="error", reason=f"sweep failed: {e}"
                )
            )
        _ = name

    work_order_outcomes: list[WorkOrderCheckOutcome] = []
    if runs_store is not None and task_store is not None and not dry_run:
        for manifest in work_order_manifests.values():
            try:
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
            except Exception as e:  # noqa: BLE001 — isolated per project
                work_order_outcomes.append(
                    WorkOrderCheckOutcome(
                        project=manifest.name,
                        status="pending",
                        reason=f"work-order sweep failed: {e}",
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

    try:
        github = open_github_client(manifest)
    except Exception as e:  # noqa: BLE001 — isolated per project (Dot #747.3)
        return DeploymentOutcome(
            project=project, status="error", reason=f"failed to open GitHub client: {e}"
        )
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


# Check-run names that count as the required test suite for a merge.
# A lint/typecheck-only record is NOT a test record (Dot #747 point 2).
# Repair A round 2 (Dot): exact names only. A name that merely contains
# "test" ("lint test config") and a generic "ci" run are not test-suite
# executions; a failure is read only from these exact suite names.
_SUITE_CHECK_NAMES = frozenset(
    {"tests", "test", "pytest", "tests + lint + types", "test + lint + types"}
)


def _is_suite_check(name: str, required: frozenset[str] | None = None) -> bool:
    n = name.strip().lower()
    if required is not None:
        return n in required
    return n in _SUITE_CHECK_NAMES


class MainTestEvidence:
    """Test evidence for a merge commit, from its GitHub check runs.

    Dot #747 point 2: only the exact merge SHA's applicable required
    suite/result qualifies, plus a matching collected named test
    record. Concretely:

    - A *record* exists only when an applicable SUITE check run (a
      test-named run, not lint/typecheck) for this commit has
      COMPLETED. Any applicable run still in progress, or a record
      made only of lint / skipped runs, is no record at all:
      ``base_tests_passed()`` is None (pending/unverified — never a
      pass, never a failure).
    - ``base_tests_passed()`` is True only when the required suite
      inventory is known and every required suite run completed
      successfully; False when an exact-named suite completed with a
      failure conclusion; None otherwise (no inventory, a missing or
      skipped suite included).
    - ``test_passed(name)`` is True only from a per-test execution
      receipt in ``test_receipts`` saying it passed, and False only from
      one saying it failed (repair A). A check run's title, a failed or
      green aggregate, a skip and a test *definition* never decide it.
    """

    def __init__(
        self,
        check_runs: list[dict[str, Any]],
        *,
        read_file: Callable[[str], str | None] | None = None,
        files: list[str] | None = None,
        test_receipts: dict[str, str] | None = None,
        required_suites: Iterable[str] | None = None,
    ) -> None:
        self._runs = check_runs
        self._receipts = test_receipts or {}
        # Repair A round 2: the repo's required test-suite inventory (exact
        # check names). Only with it can a full-suite PASS be proven.
        self._required = (
            frozenset(n.strip().lower() for n in required_suites)
            if required_suites is not None
            else None
        )
        # Retained for call-site compatibility; definitions are not
        # evidence and are never consulted for a verdict.
        self._read_file = read_file
        self._files = files or []

    @property
    def _suite_runs(self) -> list[dict[str, Any]]:
        return [r for r in self._runs if _is_suite_check(str(r.get("name") or ""), self._required)]

    @property
    def has_record(self) -> bool:
        """True once an applicable suite run for this commit completed."""
        suite = self._suite_runs
        if not suite:
            return False
        if any(str(r.get("status") or "") != "completed" for r in suite):
            return False
        return any(
            str(r.get("conclusion") or "") == "success"
            or str(r.get("conclusion") or "") in _FAILED_CHECK_CONCLUSIONS
            for r in suite
        )

    def base_tests_passed(self) -> bool | None:
        if not self.has_record:
            return None
        conclusions = [str(r.get("conclusion") or "") for r in self._suite_runs]
        if any(c in _FAILED_CHECK_CONCLUSIONS for c in conclusions):
            return False
        # Repair A (Dot, Dec 28): every applicable suite must have run
        # and passed. A skipped, neutral or otherwise inconclusive suite
        # beside a green one is not a full-suite pass: unknown.
        # Round 2: green CI is not proof of suite execution without the
        # required inventory: a pass needs every required suite present,
        # completed and successful. Without an inventory: unknown.
        if self._required is None or not self._required:
            return None
        seen = {str(r.get("name") or "").strip().lower() for r in self._suite_runs}
        if not self._required <= seen:
            return None
        if all(c == "success" for c in conclusions):
            return True
        return None

    def test_passed(self, name: str) -> bool | None:
        # Repair A: only an explicit per-test execution receipt decides.
        # "failed" is the only failure; skipped, errored and anything
        # else are unknown. A check run's title is not proof the test
        # was collected, and a failed suite says nothing about a test it
        # may never have run.
        receipt = self._receipts.get(name)
        if receipt == "passed":
            return True
        if receipt == "failed":
            return False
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
    parts = key.split(":")
    merge_sha, verdict = (parts[0], parts[-1]) if len(parts) >= 2 else ("", "")
    # Repair A round 2 (Dot): this shortcut makes no GitHub read, so it
    # cannot verify the merge the key names. It reports the earlier
    # verdict as history ("recorded"), never as a pass or failure
    # verified now; it only keeps the run out of this pass's window.
    legacy = len(parts) == 2
    return WorkOrderCheckOutcome(
        project=run.project,
        pr_number=run.pr_number,
        task_id=run.task_id,
        status="recorded",
        merge_sha=merge_sha or None,
        failure_decision_id=run.work_order_failure_decision_id,
        checks_total=checks_total,
        reason=(
            f"recorded earlier as {verdict} for merge {merge_sha[:12]}"
            + (" (before order binding)" if legacy else "")
            + "; not re-verified in this pass"
        ),
    )


def _pr_number_from_pr_url(pr_url: str | None) -> int | None:
    """The PR number a canonical GitHub PR URL names, or None."""
    found = _github_pr_parts(pr_url)
    return found[1] if found else None


def _order_key_revision(checks: list[WorkCheck]) -> str:
    """The order revision a finalized key belongs to (repair A)."""
    from minions.crews.test_evidence import order_revision

    return order_revision(checks, None)


def _key_finalized_for(key: str | None, checks: list[WorkCheck]) -> bool:
    """Whether ``work_order_checked_key`` finalizes THIS order revision.

    New keys are ``<merge_sha>:<order_rev>:<verdict>``: a key written
    for another revision of the order (its checks changed) is not this
    order's verdict. A legacy two-part key predates order binding and
    stays final for its merge, as it was."""
    if not key:
        return False
    parts = key.split(":")
    # Repair A round 2: only the two terminal verdicts finalize. A key
    # whose verdict is anything else ("unknown", empty) was never final.
    if parts[-1] not in _FINAL_VERDICTS or not parts[0]:
        return False
    if len(parts) == 2:
        return True
    return len(parts) == 3 and parts[1] == _order_key_revision(checks)


_FINAL_VERDICTS = frozenset({"pass", "failed"})


def _github_pr_parts(pr_url: str | None) -> tuple[str, int] | None:
    """``(owner/repo, number)`` from a canonical GitHub PR URL, or None.

    Repair A round 2 (Dot): the URL must be ``https://github.com/<owner>/
    <repo>/pull/<number>`` exactly (optionally with a trailing slash or a
    sub-page like ``/files``). Any other host, scheme or shape, including
    ``github.com`` embedded in another URL's path, names no PR."""
    if not pr_url:
        return None
    from urllib.parse import urlparse

    try:
        parsed = urlparse(pr_url)
    except ValueError:
        return None
    if parsed.scheme != "https" or (parsed.hostname or "").lower() != "github.com":
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    if port is not None or parsed.username or parsed.password:
        return None
    parts = [seg for seg in parsed.path.split("/") if seg]
    if len(parts) < 4 or parts[2] != "pull" or not parts[3].isdigit():
        return None
    return f"{parts[0]}/{parts[1]}", int(parts[3])


def _repo_slug_from_pr_url(pr_url: str | None) -> str | None:
    """``owner/repo`` from a canonical GitHub PR URL, or None."""
    found = _github_pr_parts(pr_url)
    return found[0] if found else None


def _identity_mismatch(
    *, manifest: Manifest, run: EngineerRunRecord, task: Task | None
) -> str | None:
    """Why this run cannot be bound to this manifest's order, or None.

    Repair A (Dot, Dec 28): the run's PR URL must name the manifest's
    repo AND the run's PR number, and the task must belong to the run's
    decision. A missing URL or slug is not a match."""
    slug = _repo_slug_from_pr_url(run.pr_url)
    if slug is None:
        return "run has no PR URL naming its repo"
    if slug != manifest.source.repo:
        return f"run PR repo {slug} does not match manifest repo {manifest.source.repo}"
    url_number = _pr_number_from_pr_url(run.pr_url)
    if url_number is None or url_number != run.pr_number:
        return f"run PR URL names PR {url_number}, not PR {run.pr_number}"
    if task is not None and str(task.decision_id) != str(run.decision_id):
        return "task belongs to another decision than the run"
    return None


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
    # Tenant identity join (Dot #747 point 3): every store touch for a
    # tenant project happens inside that tenant's scope, so RLS and
    # attribution agree with the manifest being evaluated.
    ctx: Any = nullcontext()
    if manifest.tenant_id:
        from minions.db.connection import tenant_scope

        ctx = tenant_scope(manifest.tenant_id)
    with ctx:
        return _check_work_orders_scoped(
            manifest=manifest,
            runs_store=runs_store,
            task_store=task_store,
            decision_store=decision_store,
            notifier=notifier,
            open_github_client=open_github_client,
            limit=limit,
        )


def _check_work_orders_scoped(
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
    # Fair rotation (Dot #747 point 5): unresolved rows are ordered by
    # fewest prior attempts, then oldest merge first — a bounded
    # rotating cursor persisted on each run record
    # (``work_order_check_attempts``), so a permanently pending newest
    # row cannot starve older rows sweep after sweep, and vice versa.
    runs.sort(
        key=lambda r: (
            int(getattr(r, "work_order_check_attempts", 0) or 0),
            r.merged_at or r.completed_at,
        )
    )
    for run in runs:
        task = task_store.get(run.task_id or "")
        checks = _work_order_checks_for_task(task)
        if not checks:
            continue
        # Canonical identity join: tenant/project/repo/task must all
        # agree before any evidence is borrowed. A run whose PR URL
        # names a different repo, or whose task belongs to a different
        # project, is read-unverified — never stamped from another
        # repo's evidence (the PR's own fixture bug: an o/demo run
        # stamped by o/tenantproj's client).
        if task is not None and task.project != project:
            finalized.append(
                WorkOrderCheckOutcome(
                    project=project,
                    pr_number=run.pr_number,
                    task_id=run.task_id,
                    status="pending",
                    reason="task project does not match manifest project; read unverified",
                )
            )
            continue
        mismatch = _identity_mismatch(manifest=manifest, run=run, task=task)
        if mismatch is not None:
            finalized.append(
                WorkOrderCheckOutcome(
                    project=project,
                    pr_number=run.pr_number,
                    task_id=run.task_id,
                    status="pending",
                    reason=f"{mismatch}; read unverified",
                )
            )
            continue
        if _key_finalized_for(run.work_order_checked_key, checks):
            finalized.append(_finalized_work_order_outcome(run, checks_total=len(checks)))
            continue
        candidates.append((run, checks))
    candidates = candidates[:limit]
    if not candidates:
        return finalized

    # Client-open failure is isolated per project (Dot #747 point 3):
    # a revoked installation records its candidates read-unverified
    # and the sweep continues with the next project — it never aborts
    # the sweep (the CLI's required=True opener raises typer.Exit).
    try:
        github = open_github_client(manifest)
    except Exception as e:  # noqa: BLE001 — isolated per project
        logger.warning("work-order sweep: client open failed for %s: %s", project, e)
        github = None
    if github is None:
        return finalized + [
            WorkOrderCheckOutcome(
                project=project,
                pr_number=run.pr_number,
                task_id=run.task_id,
                status="pending",
                reason="failed to open GitHub client; read unverified",
            )
            for run, _ in candidates
        ]
    client_repo = getattr(github, "repo", None)
    if client_repo != manifest.source.repo:
        # Repair A: a client that does not say which repo it reads is not
        # bound to this manifest either.
        return finalized + [
            WorkOrderCheckOutcome(
                project=project,
                pr_number=run.pr_number,
                task_id=run.task_id,
                status="pending",
                reason=(
                    f"client repo {client_repo} does not match manifest repo "
                    f"{manifest.source.repo}; read unverified"
                ),
            )
            for run, _ in candidates
        ]

    outcomes: list[WorkOrderCheckOutcome] = list(finalized)
    with github:
        tree_cache: dict[str, tuple[list[str], Callable[[str], str | None]]] = {}
        for run, checks in candidates:
            outcomes.append(
                _check_one_work_order(
                    manifest=manifest,
                    run=run,
                    checks=checks,
                    github=github,
                    tree_cache=tree_cache,
                    runs_store=runs_store,
                    decision_store=decision_store,
                    notifier=notifier,
                )
            )
    return outcomes


def _tree_at_ref(
    github: GitHubClient,
    ref: str,
    cache: dict[str, tuple[list[str], Callable[[str], str | None]]],
) -> tuple[list[str], Callable[[str], str | None]]:
    """(files, read_file) at an immutable ref (the merge commit).

    Dot #747 point 4: content is read at the merge SHA, never at the
    moving default branch — a symbol that only exists on today's main
    must not stamp an old merge as passing.
    """
    if ref in cache:
        return cache[ref]
    files = github.list_files(branch=ref)

    def read_file(path: str) -> str | None:
        with suppress(Exception):
            return github.get_text_file(path=path, branch=ref)
        return None

    cache[ref] = (files, read_file)
    return cache[ref]


def _check_one_work_order(
    *,
    manifest: Manifest,
    run: EngineerRunRecord,
    checks: list[WorkCheck],
    github: GitHubClient,
    tree_cache: dict[str, tuple[list[str], Callable[[str], str | None]]] | None = None,
    read_file: Callable[[str], str | None] | None = None,
    files: list[str] | None = None,
    runs_store: EngineerRunStoreLike,
    decision_store: DecisionStore,
    notifier: Notifier,
) -> WorkOrderCheckOutcome:
    # One more attempt on this row, persisted even for pending
    # outcomes — this is the rotating cursor's state.
    run.work_order_check_attempts = int(getattr(run, "work_order_check_attempts", 0) or 0) + 1
    outcome = _check_one_work_order_inner(
        manifest=manifest,
        run=run,
        checks=checks,
        github=github,
        tree_cache=tree_cache if tree_cache is not None else {},
        read_file=read_file,
        files=files,
        runs_store=runs_store,
        decision_store=decision_store,
        notifier=notifier,
    )
    if outcome.status == "pending":
        with suppress(Exception):
            runs_store.update(run)
    return outcome


def _check_one_work_order_inner(
    *,
    manifest: Manifest,
    run: EngineerRunRecord,
    checks: list[WorkCheck],
    github: GitHubClient,
    tree_cache: dict[str, tuple[list[str], Callable[[str], str | None]]],
    read_file: Callable[[str], str | None] | None,
    files: list[str] | None,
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
    if pr.number != run.pr_number:
        return base.model_copy(update={"reason": "GitHub returned another PR; read unverified"})
    reviewed = getattr(run, "reviewed_head_sha", None)
    merged_head = getattr(pr, "head_sha", None)
    if not reviewed or not merged_head:
        # Repair A round 2 (Dot): verified delivery needs BOTH heads known
        # and equal. An unreviewed or historical run is read-unverified,
        # never stamped; nothing else is blocked by it.
        return base.model_copy(
            update={
                "reason": (
                    "reviewed head not recorded" if not reviewed else "merged head not readable"
                )
                + "; unreviewed or historical delivery, read unverified"
            }
        )
    if reviewed != merged_head:
        # Repair A: what merged is not the head that was reviewed and
        # tested, so this run's order cannot be judged from this merge.
        return base.model_copy(
            update={
                "reason": (
                    f"merged head {(merged_head or 'unknown')[:12]} is not the reviewed head "
                    f"{reviewed[:12]}; read unverified"
                )
            }
        )
    merge_sha = pr.merge_commit_sha
    order_rev = _order_key_revision(checks)
    base = base.model_copy(update={"merge_sha": merge_sha, "checks_total": len(checks)})

    if _key_finalized_for(run.work_order_checked_key, checks) and (
        run.work_order_checked_key or ""
    ).startswith(f"{merge_sha}:"):
        status = "failed" if (run.work_order_checked_key or "").endswith(":failed") else "passed"
        return base.model_copy(
            update={
                "status": status,
                "failure_decision_id": run.work_order_failure_decision_id,
                "reason": "already evaluated for this merge",
            }
        )

    # Read the tree at the immutable merge commit, not current main.
    if files is None or read_file is None:
        try:
            files, read_file = _tree_at_ref(github, merge_sha, tree_cache)
        except Exception as e:  # noqa: BLE001
            return base.model_copy(update={"reason": f"github file list failed: {e}"})

    check_runs: list[dict[str, Any]] = []
    with suppress(Exception):
        check_runs = github.list_commit_check_runs(merge_sha)
    evidence = MainTestEvidence(check_runs, read_file=read_file, files=files)
    results = evaluate_work_order_checks(
        checks, read_file=read_file, files=files, test_evidence=evidence
    )
    run.work_order_post_merge_results = [
        f"{r.render()} [evidence merge_sha={merge_sha}]" for r in results
    ]

    failed = [r for r in results if r.status == "fail"]
    unknown = [r for r in results if r.status == "unknown"]
    # Evidence statuses are preserved end to end (Dot #747 point 2):
    # only an actual FAIL terminalizes. An unknown — incomplete,
    # lint-only, skipped, or no collected record — stays pending and
    # unmarked, whatever other runs have finished; it is never
    # promoted to a failure merely because a record exists.
    bad = failed
    if bad:
        first_decision_id = run.work_order_failure_decision_id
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
        run.work_order_checked_key = f"{merge_sha}:{order_rev}:failed"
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
        if run.work_order_failure_decision_id:
            # Repair A round 2: a failure filed for an earlier order
            # revision is history, not this revision's active failure.
            run.work_order_failure_history.append(run.work_order_failure_decision_id)
            run.work_order_failure_decision_id = None
        run.work_order_checked_key = f"{merge_sha}:{order_rev}:pass"
        with suppress(Exception):
            runs_store.update(run)
        return base.model_copy(update={"status": "passed"})

    with suppress(Exception):
        runs_store.update(run)
    return base.model_copy(
        update={"reason": "checks unknown; evidence incomplete or unverified for this merge"}
    )


def run_tenant_post_merge_work_order_checks(
    *,
    manifests: Iterable[Manifest],
    runs_store: EngineerRunStoreLike,
    task_store: TaskStoreLike,
    decision_store: DecisionStore,
    notifier: Notifier,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    limit: int = 5,
) -> list[WorkOrderCheckOutcome]:
    """Bounded post-merge verification from the tenant PR review sweep.

    Dot #747 point 5: the tenant path must not wait for the weekly
    founder post-deploy workflow. This runs the SAME work-order pass
    the post-deploy sweep uses, bounded per project and isolated per
    project, from the tenant review sweep (where merge evidence
    arrives). No deploy probes, no delivery-schedule change, and —
    for tenant manifests — no owner Decision is filed (the pass
    itself enforces that).
    """
    outcomes: list[WorkOrderCheckOutcome] = []
    for manifest in manifests:
        if manifest.tenant_id is None:
            continue
        try:
            outcomes.extend(
                _check_work_orders_for_project(
                    manifest=manifest,
                    runs_store=runs_store,
                    task_store=task_store,
                    decision_store=decision_store,
                    notifier=notifier,
                    open_github_client=open_github_client,
                    limit=limit,
                )
            )
        except Exception as e:  # noqa: BLE001 — isolated per project
            logger.warning(
                "tenant post-merge check failed for %s: %s", manifest.name, e, exc_info=True
            )
            outcomes.append(
                WorkOrderCheckOutcome(
                    project=manifest.name,
                    status="pending",
                    reason=f"post-merge check failed: {e}",
                )
            )
    return outcomes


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
