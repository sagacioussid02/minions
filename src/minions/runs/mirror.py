"""Sprint task, PR, review and merge runs, mirrored from engineer run records
(openspec run-records task 3).

Every sweep that touches a PR (execute, review loop, owner sweep, PR sync,
autonomy) writes an ``EngineerRunRecord`` through the store factory. The
factory wraps that store so each write calls :func:`mirror_engineer_record`,
which moves the matching runs to the state the record implies. One choke
point, so no sweep can forget to record.

Run ids are derived from what identifies the work (the task, the PR URL, the
reviewer and round, the merge attempt), so separate sweeps find the same run
without storing new ids. A run only changes, and only gets an event, when
its state or what it waits on changes; a sweep that sees nothing new writes
nothing.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from minions.runs.api import RunHandle, resolve_tenant, start_run
from minions.runs.classify import skip_failure_kind
from minions.runs.model import TERMINAL, FailureKind, RunKind, RunState, WaitKind
from minions.runs.store import RunStoreLike

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord

logger = logging.getLogger(__name__)

_NS = UUID("6f1c2a7e-5b0d-4c1e-9a3f-2d8e7b6c5a40")


def _id(*parts: object) -> UUID:
    return uuid.uuid5(_NS, "|".join("" if p is None else str(p) for p in parts))


def task_run_id(tenant: str, decision_id: str, task_id: str | None) -> UUID:
    return _id("task", tenant, decision_id, task_id)


def pr_run_id(tenant: str, pr_url: str) -> UUID:
    return _id("pr", tenant, pr_url)


def review_run_id(tenant: str, pr_url: str, role: str, review_round: int) -> UUID:
    return _id("review", tenant, pr_url, role, review_round)


def merge_run_id(tenant: str, pr_url: str, attempted_at: object) -> UUID:
    return _id("merge", tenant, pr_url, attempted_at)


@dataclass(frozen=True)
class Target:
    state: RunState
    wait_kind: WaitKind | None = None
    summary: str = ""
    ref: str | None = None
    step: str = "run"
    failure_kind: FailureKind = "work"


def ensure(
    store: RunStoreLike,
    run_id: UUID,
    kind: RunKind,
    title: str,
    *,
    tenant: str,
    project: str | None,
    parent: UUID | None = None,
    subject: dict[str, Any] | None = None,
    actor: str | None = None,
) -> RunHandle:
    """The run with this id, created (and started) if it doesn't exist yet."""
    existing = store.get(tenant, run_id)
    if existing is not None:
        return RunHandle(existing, store)
    return start_run(
        kind, title, tenant_id=tenant, project=project, parent=parent, inherit_parent=False,
        subject=subject, actor=actor, store=store, run_id=run_id,
    )  # fmt: skip


def apply(handle: RunHandle, t: Target) -> None:
    """Move the run to ``t`` unless it is already there (or already finished)."""
    r = handle.run
    if r.state in TERMINAL:
        return
    if t.state == "waiting":
        assert t.wait_kind is not None
        if (
            r.state == "waiting"
            and r.waiting_on is not None
            and (r.waiting_on.kind, r.waiting_on.summary) == (t.wait_kind, t.summary[:200])
        ):
            return
        handle.wait(t.wait_kind, t.summary[:200], ref=t.ref)
    elif t.state == "running":
        if r.state != "running":
            handle.resume()
    elif t.state == "succeeded":
        handle.succeed()
    elif t.state == "cancelled":
        handle.cancel(t.summary)
    elif t.state == "failed":
        handle.fail(t.step, t.failure_kind, t.summary)


def _pr_name(rec: EngineerRunRecord) -> str:
    return f"PR #{rec.pr_number}" if rec.pr_number else "the PR"


def pr_target(rec: EngineerRunRecord) -> Target:
    """What the PR is doing or waiting on, from its record."""
    n = _pr_name(rec)
    if rec.pr_state == "merged" or rec.review_status == "merged":
        return Target("succeeded")
    if rec.review_status == "superseded" or rec.superseded_by_pr_url:
        return Target(
            "cancelled", summary=f"superseded by {rec.superseded_by_pr_url or 'a newer PR'}"
        )
    if rec.pr_state == "closed":
        return Target("cancelled", summary="closed without merging")
    if rec.escalated_question_id:
        return Target(
            "waiting", "owner_answer", f"Owner's answer on {n}", ref=rec.escalated_question_id
        )
    handoff = getattr(rec, "owner_action_handoff", None)
    if handoff:
        # Repair B round 5: shown as the owner's action, never merge-ready.
        why = str(handoff.get("reason") or "left for you")
        return Target("waiting", "owner_approval", f"Owner action on {n}: {why}")
    if rec.owner_must_merge or rec.review_status == "merge_blocked":
        why = rec.merge_blocked_reason or "the crew resolved a merge conflict"
        return Target("waiting", "owner_approval", f"Owner merges {n}: {why}")
    if rec.review_status == "conflict_queued":
        return Target("waiting", "external", f"Merge conflict on {n} queued for resolution")
    if rec.ci_conclusion == "failure":
        return Target("waiting", "ci", f"CI failed on {n}; the engineer is fixing it")
    if rec.review_status in ("changes_requested", "creator_responded"):
        return Target(
            "waiting", "review",
            f"Engineer addressing review comments on {n} (round {rec.review_round})",
        )  # fmt: skip
    if rec.review_status in ("crew_approved", "merge_attempted"):
        if rec.ci_conclusion in ("success", "none"):
            return Target("waiting", "external", f"{n} approved; waiting for the merge pass")
        return Target("waiting", "ci", f"CI on {n}")
    if rec.review_status in ("assigned", "reviewing"):
        pending = [r.display_name for r in rec.reviewers if r.status == "assigned"]
        who = ", ".join(pending) if pending else "in progress"
        return Target("waiting", "review", f"Crew review on {n}: {who}")
    if rec.ci_conclusion in (None, "pending"):
        return Target("waiting", "ci", f"CI on {n}")
    return Target("waiting", "review", f"Crew review on {n} not started")


def task_target(rec: EngineerRunRecord, pr: Target | None, pr_id: UUID | None) -> Target:
    if rec.skipped and not rec.pr_url:
        reason = rec.skip_reason or "engineer crew skipped"
        return Target(
            "failed", summary=reason, step="engineer", failure_kind=skip_failure_kind(reason)
        )
    if pr is None:
        if rec.repair_of_decision_id is not None:
            # A stripped in-place repair row: mark_in_place_repair removed
            # its PR identity because the repair pushed and the original
            # row owns the PR now. That is finished work, not work in
            # flight — mapping it to "running" resurrects its task run,
            # which then reads stalled forever (nothing closes it).
            return Target("succeeded")
        return Target("running")
    if pr.state == "succeeded":
        return Target("succeeded")
    if pr.state == "cancelled":
        if rec.superseded_by_pr_url:
            return Target("cancelled", summary=pr.summary)
        return Target("failed", summary="its PR was closed without merging", step="pr")
    return Target(
        "waiting", "run", f"{_pr_name(rec)}: {pr.summary}", ref=str(pr_id) if pr_id else None
    )


def mirror_engineer_record(rec: EngineerRunRecord, store: RunStoreLike) -> None:
    """Bring the record's sprint task, PR, review and merge runs up to date."""
    tenant = resolve_tenant(rec.tenant_id)
    if tenant is None or rec.dry_run:
        return
    task_id = task_run_id(tenant, rec.decision_id, rec.task_id)
    actor = rec.owner_agent_id or f"engineer@{rec.project}"
    task = ensure(
        store, task_id, "sprint_task",
        f"Sprint task in {rec.project}" + (f" ({rec.task_id[:8]})" if rec.task_id else ""),
        tenant=tenant, project=rec.project, actor=actor,
        subject={"decision_id": rec.decision_id, "task_id": rec.task_id},
    )  # fmt: skip

    pr_t: Target | None = None
    pr_id: UUID | None = None
    if rec.pr_url:
        pr_id = pr_run_id(tenant, rec.pr_url)
        pr = ensure(
            store, pr_id, "pr", f"{_pr_name(rec)} in {rec.project}",
            tenant=tenant, project=rec.project, parent=task_id, actor=actor,
            subject={"pr_url": rec.pr_url, "pr_number": rec.pr_number,
                     "decision_id": rec.decision_id},
        )  # fmt: skip
        pr_t = pr_target(rec)
        for reviewer in rec.reviewers:
            review = ensure(
                store, review_run_id(tenant, rec.pr_url, reviewer.role, rec.review_round),
                "review", f"{reviewer.display_name} reviews {_pr_name(rec)}",
                tenant=tenant, project=rec.project, parent=pr_id, actor=reviewer.agent_id,
                subject={"pr_url": rec.pr_url, "role": reviewer.role,
                         "round": rec.review_round},
            )  # fmt: skip
            if reviewer.status == "assigned":
                apply(review, Target("waiting", "review", f"{reviewer.display_name} to review"))
            else:
                if review.run.state not in TERMINAL:
                    review.note(f"verdict: {reviewer.verdict or reviewer.status}")
                apply(review, Target("succeeded"))
        if rec.merge_attempted_at is not None:
            merge = ensure(
                store, merge_run_id(tenant, rec.pr_url, rec.merge_attempted_at.isoformat()),
                "merge", f"Merge {_pr_name(rec)}",
                tenant=tenant, project=rec.project, parent=pr_id, actor="merge",
                subject={"pr_url": rec.pr_url},
            )  # fmt: skip
            if rec.pr_state == "merged" or rec.review_status == "merged":
                apply(merge, Target("succeeded"))
            elif rec.merge_refused_by:
                apply(
                    merge,
                    Target(
                        "failed", step="merge.permit", failure_kind="policy",
                        summary=rec.merge_blocked_reason or f"refused by {rec.merge_refused_by}",
                    ),
                )  # fmt: skip
            elif rec.review_status == "merge_blocked":
                apply(
                    merge,
                    Target(
                        "failed", step="merge.github", failure_kind="policy",
                        summary=rec.merge_blocked_reason or "GitHub did not merge the PR",
                    ),
                )  # fmt: skip
        apply(pr, pr_t)
    _chain(store, task, tenant, rec)
    apply(task, task_target(rec, pr_t, pr_id))


def _chain(store: RunStoreLike, task: RunHandle, tenant: str, rec: EngineerRunRecord) -> None:
    """Each step of the task (engineer-loop D3) as one event on its run."""
    from minions.engineer.requirements import chain_events

    steps = chain_events(rec)
    if not steps:
        return
    seen = {e.detail.get("key") for e in store.events(tenant, task.id)}
    for key, step, text in steps:
        if key not in seen:
            task.mark(step, text, key=key)


class MirroredEngineerRunStore:
    """Engineer run store that mirrors each write into run records.

    Mirroring never breaks the write: its errors are logged.
    """

    def __init__(self, inner: Any, runs: RunStoreLike) -> None:
        self.inner = inner
        self._runs = runs

    @property
    def runs(self) -> RunStoreLike:
        return self._runs

    def _mirror(self, rec: EngineerRunRecord) -> None:
        try:
            mirror_engineer_record(rec, self._runs)
        except Exception:  # noqa: BLE001 — recording must not break the work
            logger.warning("could not mirror runs for %s", rec.decision_id, exc_info=True)

    def save(
        self,
        result: Any,
        *,
        project: str,
        tenant_id: str | None = None,
        repo: str | None = None,
    ) -> EngineerRunRecord:
        rec: EngineerRunRecord = self.inner.save(
            result, project=project, tenant_id=tenant_id, repo=repo
        )
        self._mirror(rec)
        return rec

    def update(self, record: EngineerRunRecord) -> EngineerRunRecord:
        rec: EngineerRunRecord = self.inner.update(record)
        self._mirror(rec)
        return rec

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


def task_run_for(
    engineer_runs_store: Any,
    *,
    tenant_id: str | None,
    project: str,
    decision_id: str,
    task_id: str | None,
    title: str,
    actor: str | None = None,
) -> RunHandle | None:
    """The sprint task's run, opened before the engineer works so its LLM spend
    is metered to it. None when the store isn't mirrored or there's no tenant."""
    runs = getattr(engineer_runs_store, "runs", None)
    tenant = resolve_tenant(tenant_id)
    if runs is None or tenant is None:
        return None
    try:
        handle = ensure(
            runs, task_run_id(tenant, decision_id, task_id), "sprint_task", title,
            tenant=tenant, project=project, actor=actor or f"engineer@{project}",
            subject={"decision_id": decision_id, "task_id": task_id},
        )  # fmt: skip
        run = handle.run
        if run.state == "failed" and run.failure is not None:
            handle.retried(run.failure)  # the earlier failure stays as an event
        elif run.state in TERMINAL:
            return None
        if handle.run.state != "running":
            handle.start()
        return handle
    except Exception:  # noqa: BLE001
        logger.warning("could not open the task run for %s", decision_id, exc_info=True)
        return None
