"""Production wiring for the dedicated close pass (PR-D, design D-D).

Builds the close pass's dependencies from the same stores
``execute_approved`` uses, and runs ONE visit for ONE sprint (the
``sprint_close`` job's payload names tenant, project, decision and
visit). Each chain stage reuses the existing sweep implementation,
scoped to the one decision through a filtering store proxy — so the
close pass and the (now claim-sharing) ``execute_approved`` sections
run exactly the same stage code, under the same claim.

Store selection: with a database configured, the claim / receipt /
terminal stores are the Postgres implementations (migration 0058);
without one they are process-level in-memory stores (dev/tests).
"""

from __future__ import annotations

import inspect
import logging
import os
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from minions.models.decision import Decision
from minions.sprint_audit import close_pass
from minions.sprint_audit.close_pass import (
    CloseContext,
    CloseDeps,
    StageResult,
)

logger = logging.getLogger(__name__)

_memory_receipts = close_pass.InMemoryReceiptStore()
_memory_claims = close_pass.InMemoryClaimStore()
_memory_terminal = close_pass.InMemoryTerminalStore()


def make_close_stores() -> tuple[Any, Any, Any]:
    """(receipts, claims, terminal) stores for the close pass."""
    dsn = os.environ.get("MINIONS_DATABASE_URL")
    if dsn:
        return (
            close_pass.PostgresReceiptStore(dsn),
            close_pass.PostgresClaimStore(dsn),
            close_pass.PostgresTerminalStore(dsn),
        )
    return (_memory_receipts, _memory_claims, _memory_terminal)


class OneDecisionStore:
    """A decision-store proxy whose ``list_all`` returns one decision.

    The existing close-stage sweeps iterate ``store.list_all()``; the
    close pass runs them for exactly one sprint, under its claim, by
    handing them this proxy. Every other method delegates."""

    def __init__(self, store: Any, decision: Decision) -> None:
        self._store = store
        self._decision = decision

    def list_all(self) -> list[Decision]:
        return [self._decision]

    def list_by_status(self, status: Any) -> list[Decision]:
        return [self._decision] if self._decision.status == status else []

    def all_decisions(self) -> list[Decision]:
        """Every decision in the underlying store, for counts that need the
        project's history (which sprint was its first), not just this one."""
        return list(self._store.list_all())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


class FilteredStore:
    """A decision-store proxy whose ``list_all`` returns a fixed set —
    used by ``execute_approved``'s close sections so they run only for
    sprints whose close claim this sweep holds (D-D2 single writer)."""

    def __init__(self, store: Any, decisions: Sequence[Decision]) -> None:
        self._store = store
        self._decisions = list(decisions)

    def list_all(self) -> list[Decision]:
        return list(self._decisions)

    def list_by_status(self, status: Any) -> list[Decision]:
        return [d for d in self._decisions if d.status == status]

    def all_decisions(self) -> list[Decision]:
        """Every decision in the underlying store (PR-D3b rider).

        The claimed/write set above is the filtered list; counts that
        need the project's complete scoped history — which sprint was
        its first, so the floor target matches the full sweep's — must
        read THIS, never the filtered list. Without it the dedicated
        close computed target 1 where the sweep computed 2 (Dot,
        comment 114)."""
        return list(self._store.list_all())

    def __getattr__(self, name: str) -> Any:
        return getattr(self._store, name)


def build_close_deps(
    *,
    store: Any,
    task_store: Any,
    engineer_runs_store: Any,
    manifests_by_key: dict[tuple[str | None, str], Any],
    open_github_client: Any,
    holder: str = "sprint_close",
) -> CloseDeps:
    """The close pass's deps over the production stores."""
    from pathlib import Path

    from minions import activity
    from minions.questions import make_question_store
    from minions.runs.api import resolve_tenant
    from minions.scheduled import execute_approved as ea
    from minions.sprint_audit.close import audit_closed_sprints, gave_up
    from minions.sprint_audit.lead import floor_result_from_entry
    from minions.sprint_audit.store_factory import make_sprint_audit_store
    from minions.sprints.window import SprintWindow, effective_cadence_hours, sprint_window

    receipts, claims, terminal = make_close_stores()
    audit_store = make_sprint_audit_store()
    questions_store = make_question_store(
        Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
    )
    questions = questions_store.list_all()
    clients: dict[tuple[str | None, str], Any] = {}

    def github_for(d: Decision) -> Any:
        key = (d.tenant_id, d.project)
        if key not in clients:
            manifest = manifests_by_key.get(key)
            clients[key] = open_github_client(manifest) if manifest is not None else None
        return clients[key]

    def tasks_for(d: Decision) -> list[Any]:
        return list(task_store.list_by_decision(d.id))

    def window_for(d: Decision) -> SprintWindow | None:
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        if manifest is None:
            return None
        return sprint_window(
            d,
            effective_cadence_hours(
                manifest, settings_override=ea._settings_cadence_hours(manifest)
            ),
        )

    def _activity_run_ids(event: str, decision_id: object) -> list[str]:
        """Run ids of ``event`` activity records for one decision, in
        record order — the ids a stage receipt links (PR-D3 (a))."""
        try:
            return [
                e.run_id for e in activity.read_events([event]) if e.decision_id == str(decision_id)
            ]
        except Exception:  # noqa: BLE001 - an unreadable log links nothing
            return []

    def _learning_ids_for(d: Decision) -> list[str]:
        """Ids of the sprint_close learning rows for this sprint's
        tasks — the learning ids the lead receipt links (PR-D3 (a))."""
        from pathlib import Path as _Path

        from minions.learning.sprint_close import SOURCE_TYPE as _SRC
        from minions.learning.store_factory import make_agent_learning_store

        try:
            rows = make_agent_learning_store(
                _Path(__file__).resolve().parents[3] / "data" / "local" / "agent_learning.json"
            ).list_all()
        except Exception:  # noqa: BLE001 - learning rows are a read, never a blocker
            return []
        task_ids = {str(t.id) for t in tasks_for(d)}
        return [str(r.id) for r in rows if r.source_type == _SRC and r.source_id in task_ids]

    def stage_audit(ctx: CloseContext) -> StageResult:
        d = ctx.decision
        if ctx.phase == "midpoint":
            # PR-D3 (c): the audit is CLOSED-ONLY — it can only audit a
            # sprint that has closed, so a healthy in-window midpoint
            # visit must not run it (it read "GitHub could not be read"
            # and halted the chain). Midpoint runs floor/steer/lead on
            # the exact open window [window.start, window.end); the
            # audit runs at the terminal visit for the same window.
            return StageResult(
                outcome="evaluated",
                reason=(
                    "no-op: audit-terminal-only — audit is terminal-only; midpoint visit "
                    f"[{ctx.window.start.isoformat()}, {ctx.window.end.isoformat()}) "
                    "runs floor/steer/lead in-window"
                ),
            )
        written = audit_closed_sprints(
            decisions=[d],
            tasks_for=tasks_for,
            github_for=github_for,
            audit_store=audit_store,
            decision_store=store,
            decision_pr=lambda dd: (
                r.pr_number if (r := engineer_runs_store.get(str(dd.id))) is not None else None
            ),
            window_for=window_for,
        )
        tenant = resolve_tenant(d.tenant_id)
        has_row = tenant is not None and audit_store.for_decision(tenant, str(d.id)) is not None
        if written:
            return StageResult(outcome="evaluated", written_ids=(str(written[0].id),))
        if has_row:
            return StageResult(outcome="evaluated", reason="audit row already on record")
        if gave_up(store.get(d.id) or d):
            # Retries remain vs give-up is the pass's A3 exit, which runs
            # before the chain; reaching here means the read failed this
            # visit — surface it as a failure receipt, not silence.
            raise RuntimeError("GitHub could not be read for the audit (attempts exhausted)")
        raise RuntimeError("GitHub could not be read for the audit")

    def _sweep(fn: Any, ctx: CloseContext) -> StageResult:
        offered: dict[str, Any] = {
            "store": OneDecisionStore(store, ctx.decision),
            "task_store": task_store,
            "engineer_runs_store": engineer_runs_store,
            "manifests_by_key": manifests_by_key,
            "github_for": github_for,
            "tasks_for": tasks_for,
            "window_for": window_for,
            "audit_store": audit_store,
        }
        # Pass each sweep only the arguments it takes: the steer sweep
        # has no engineer_runs_store, and offering it raised TypeError on
        # every terminal visit, so the chain stopped at steer and the
        # learning and lead stages never ran (Dec 27).
        params = inspect.signature(fn).parameters
        if not any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            offered = {k: v for k, v in offered.items() if k in params}
        fn(**offered)
        return StageResult(outcome="evaluated")

    def stage_floor(ctx: CloseContext) -> StageResult:
        # PR-D3 (a): the receipt links the floor record the sweep wrote
        # (or the latest one already on record). No floor record at all
        # is missing records, not an evaluated floor.
        before = _activity_run_ids("sprint_floor", ctx.decision.id)
        _sweep(ea._evaluate_sprint_floors, ctx)
        after = _activity_run_ids("sprint_floor", ctx.decision.id)
        new = [r for r in after if r not in before]
        ids = new or after[-1:]
        if not ids:
            return StageResult(
                outcome="unverified",
                reason="missing floor record: the floor sweep wrote no sprint_floor record",
            )
        return StageResult(outcome="evaluated", written_ids=tuple(ids))

    def stage_replan(ctx: CloseContext) -> StageResult:
        before = _activity_run_ids("sprint_lead", ctx.decision.id)
        ea._replan_blocked_orders(
            store=OneDecisionStore(store, ctx.decision),
            task_store=task_store,
            manifests_by_key=manifests_by_key,
            github_for=github_for,
            tasks_for=tasks_for,
            window_for=window_for,
        )
        after = _activity_run_ids("sprint_lead", ctx.decision.id)
        new = [r for r in after if r not in before]
        if new:
            return StageResult(outcome="evaluated", written_ids=tuple(new))
        return StageResult(
            outcome="evaluated",
            reason="no-op: no-blocked-orders — no blocked order was replanned this visit",
        )

    def stage_steer(ctx: CloseContext) -> StageResult:
        # PR-D3 (a): steer derives from the floor record. With NO floor
        # record the sweep writes nothing — that is missing records,
        # not a completed steer. With a floor record, a steer that
        # appended no order and emitted no decision entry is a named
        # legitimate no-op.
        if not _activity_run_ids("sprint_floor", ctx.decision.id):
            _sweep(ea._steer_in_window_sprints, ctx)
            return StageResult(
                outcome="unverified",
                reason="missing floor record: steering wrote no records",
            )
        before_lead = _activity_run_ids("sprint_lead", ctx.decision.id)
        before_tasks = {str(t.id) for t in tasks_for(ctx.decision)}
        _sweep(ea._steer_in_window_sprints, ctx)
        after_lead = _activity_run_ids("sprint_lead", ctx.decision.id)
        new = [r for r in after_lead if r not in before_lead]
        new += [str(t.id) for t in tasks_for(ctx.decision) if str(t.id) not in before_tasks]
        if new:
            return StageResult(outcome="evaluated", written_ids=tuple(new))
        return StageResult(
            outcome="evaluated",
            reason="no-op: steering-no-change — steering made no change "
            "(not triggered, or no candidate passed)",
        )

    def stage_learning(ctx: CloseContext) -> StageResult:
        ea._learn_from_closed_sprints(
            store=OneDecisionStore(store, ctx.decision),
            task_store=task_store,
            audit_store=audit_store,
        )
        ids = _learning_ids_for(ctx.decision)
        if ids:
            return StageResult(outcome="evaluated", written_ids=tuple(ids))
        if not tasks_for(ctx.decision):
            return StageResult(
                outcome="evaluated",
                reason="no-op: no-tasks-to-learn — the sprint has no tasks to learn from",
            )
        return StageResult(
            outcome="unverified",
            reason="missing learning records: the learning sweep wrote no rows for this sprint",
        )

    def stage_lead(ctx: CloseContext) -> StageResult:
        # PR-D3 (a): the lead receipt must record the lead activity id
        # + the learning ids. With NO floor record the lead sweep
        # follows the floor and writes nothing — missing records, not
        # a completed lead. A snapshot already on record still links:
        # written_ids names the existing snapshot, not only new writes.
        if not _activity_run_ids("sprint_floor", ctx.decision.id):
            ea._evaluate_sprint_leads(
                store=OneDecisionStore(store, ctx.decision),
                task_store=task_store,
                tasks_for=tasks_for,
                audit_store=audit_store,
                engineer_runs_store=engineer_runs_store,
            )
            return StageResult(
                outcome="unverified",
                reason="missing floor record: the lead wrote no sprint_lead record",
            )
        before = _activity_run_ids("sprint_lead", ctx.decision.id)
        ea._evaluate_sprint_leads(
            store=OneDecisionStore(store, ctx.decision),
            task_store=task_store,
            tasks_for=tasks_for,
            audit_store=audit_store,
            engineer_runs_store=engineer_runs_store,
        )
        after = _activity_run_ids("sprint_lead", ctx.decision.id)
        snapshots = [r for r in after if "-decision-" not in r]
        lead_id = snapshots[-1] if snapshots else (after[-1] if after else None)
        if lead_id is None:
            return StageResult(
                outcome="unverified",
                reason="missing lead record: the lead sweep wrote no sprint_lead record",
            )
        _ = before
        return StageResult(
            outcome="evaluated",
            written_ids=(lead_id, *_learning_ids_for(ctx.decision)),
        )

    def audit_state_for(d: Decision) -> tuple[bool, int]:
        tenant = resolve_tenant(d.tenant_id)
        has_row = tenant is not None and audit_store.for_decision(tenant, str(d.id)) is not None
        current = store.get(d.id) or d
        extra = current.__pydantic_extra__ or {}
        try:
            attempts = int(extra.get("sprint_audit_attempts", 0))
        except (TypeError, ValueError):
            attempts = 0
        return (has_row, attempts)

    def terminal_receipt_for(ctx: CloseContext) -> Any:
        # Happy-path cost (steering, Dec 26): ZERO extra GitHub
        # round-trips. The receipt is built from records the close
        # already produced — the terminal sprint_floor record, the
        # audit row's per-PR facts, and the engineer runs' synced
        # pr_state / merged_at / gh_head_sha. A field with no pinned
        # record (e.g. the merge SHA, which runs do not carry) is
        # recorded "unverified" (A10), never re-fetched at close time.
        d = ctx.decision
        entries = [
            e
            for e in activity.read_events(["sprint_floor"])
            if e.decision_id == str(d.id) and (e.extra or {}).get("closed") is True
        ]
        if not entries:
            return None
        floor = floor_result_from_entry(entries[-1])
        if floor is None:
            return None
        tasks = tasks_for(d)
        runs = {r.task_id: r for r in engineer_runs_store.list_all() if getattr(r, "task_id", None)}
        from minions.sprint_audit.rules import SprintPR

        prs: list[Any] = []
        facts: dict[int, dict[str, Any]] = {}
        for t in tasks:
            if t.pr_number is None:
                continue
            run = runs.get(str(t.id))
            merged = bool(run is not None and getattr(run, "pr_state", None) == "merged")
            prs.append(SprintPR(t.pr_number, merged, (), str(t.id)))
            facts[t.pr_number] = {
                "reviewed_head": getattr(run, "gh_head_sha", None) if run else None,
                "merge_sha": None,
                "merged_at": getattr(run, "merged_at", None) if run else None,
                "merged_at_evidence": (
                    "verified"
                    if run is not None and getattr(run, "merged_at", None)
                    else "unverified"
                ),
                "evidence": (
                    "verified"
                    if run is not None and getattr(run, "merged_at", None)
                    else "unverified"
                ),
            }
        receipt = close_pass.build_terminal_receipt(
            decision=d,
            window=ctx.window,
            floor=floor,
            tasks=tasks,
            prs=prs,
            questions=questions,
            pr_facts=facts,
            evidence={"github_merge_times": "verified"} if facts else {},
            now=ctx.now,
        )
        # Per-order classification from the audit row's own judge_pr
        # facts (already computed by the audit stage from the PR files
        # it fetched) — not a second fetch, and not the PR's title.
        tenant = resolve_tenant(d.tenant_id)
        audit = audit_store.for_decision(tenant, str(d.id)) if tenant else None
        if audit is not None and audit.prs:
            by_task = {str(t.id): t for t in tasks}
            per_order: list[dict[str, Any]] = []
            for row in audit.prs:
                task = by_task.get(str(row.get("task"))) if row.get("task") else None
                per_order.append(
                    {
                        "pr_number": row.get("number"),
                        "task_id": row.get("task"),
                        "order_title": task.title if task is not None else None,
                        "order_category": task.category if task is not None else None,
                        "classes": list(row.get("classes") or []),
                        "lines": row.get("lines"),
                        "meaningful": row.get("meaningful"),
                        "classification": row.get("why"),
                    }
                )
            receipt = receipt.model_copy(update={"per_order": per_order})
        return receipt

    def late_merges_for(d: Decision, receipt: Any) -> Sequence[Any]:
        gh = github_for(d)
        if gh is None:
            return []
        out: list[Any] = []
        known = {p["pr_number"] for p in receipt.prs}
        for t in tasks_for(d):
            if t.pr_number is None or t.pr_number in known:
                continue
            try:
                raw = gh.get_pull_request(t.pr_number)
            except Exception:  # noqa: BLE001 - a read failure appends nothing
                continue
            merged_at = getattr(raw, "merged_at", None)
            parsed = None
            if isinstance(merged_at, str) and merged_at:
                parsed = datetime.fromisoformat(merged_at.replace("Z", "+00:00"))
            elif isinstance(merged_at, datetime):
                parsed = merged_at
            if parsed is None or parsed <= receipt.cutoff:
                continue
            head_at_merge = getattr(raw, "head_sha", None) or ""
            merge_sha = getattr(raw, "merge_commit_sha", None) or ""
            if not head_at_merge or not merge_sha:
                # PR-D3b (iii): no SHA/head read back from GitHub —
                # an unverified candidate, never a fulfillment.
                continue
            out.append(
                close_pass.Fulfillment(
                    tenant_id=d.tenant_id or "",
                    project=d.project,
                    decision_id=str(d.id),
                    pr_number=t.pr_number,
                    head_at_merge=head_at_merge,
                    merge_sha=merge_sha,
                    merged_at=parsed,
                    terminal_receipt_id=receipt.id,
                )
            )
        return out

    def close_attempts_for(d: Decision) -> int:
        current = store.get(d.id) or d
        extra = current.__pydantic_extra__ or {}
        try:
            return int(extra.get("sprint_close_attempts", 0))
        except (TypeError, ValueError):
            return 0

    def learning_correction_for(d: Decision, record: Any) -> Sequence[str]:
        """PR-D3 (b): a late merge falsified the at-close learning fact
        for its order (e.g. FormatMoney "ended as review" though its PR
        later merged). Supersede that order's sprint_close learning
        row with a merged fact — an append, never a rewrite of the
        terminal receipt. Returns the new row ids ([] when the order
        has no learning row to correct)."""
        from pathlib import Path as _Path

        from minions.learning.sprint_close import (
            SOURCE_TYPE as _SRC,
        )
        from minions.learning.sprint_close import (
            sprint_close_record,
        )
        from minions.learning.store_factory import make_agent_learning_store

        task = next(
            (t for t in tasks_for(d) if t.pr_number == record.pr_number),
            None,
        )
        if task is None:
            return []
        learning_store = make_agent_learning_store(
            _Path(__file__).resolve().parents[3] / "data" / "local" / "agent_learning.json"
        )
        active = [
            r
            for r in learning_store.list_all(include_inactive=True)
            if r.source_type == _SRC and r.source_id == str(task.id) and r.superseded_by is None
        ]
        if not active:
            return []
        corrected_task = task.model_copy(update={"status": "done"})
        new = sprint_close_record(d.project, corrected_task)
        if any(r.fact == new.fact for r in active):
            return []
        learning_store.save(new)
        learning_store.supersede(active[0].id, new.id)
        return [str(new.id)]

    return CloseDeps(
        receipts=receipts,
        claims=claims,
        terminal=terminal,
        stages={
            "audit": stage_audit,
            "floor": stage_floor,
            "replan": stage_replan,
            "steer": stage_steer,
            "learning": stage_learning,
            "lead": stage_lead,
        },
        tasks_for=tasks_for,
        questions=questions,
        save_question=questions_store.save,
        audit_state_for=audit_state_for,
        terminal_receipt_for=terminal_receipt_for,
        late_merges_for=late_merges_for,
        close_attempts_for=close_attempts_for,
        learning_correction_for=learning_correction_for,
        retro=_close_retro(
            manifests_by_key=manifests_by_key,
            engineer_runs_store=engineer_runs_store,
            questions=questions,
            tasks_for=tasks_for,
            decision_store=store,
        ),
        holder=holder,
    )


def _close_retro(
    *,
    manifests_by_key: dict[tuple[str | None, str], Any],
    engineer_runs_store: Any,
    questions: Sequence[Any],
    tasks_for: Any,
    decision_store: Any,
) -> Any:
    """The K-4 retro hook (company-knowledge), or None when no project is in
    the knowledge cohort. Nothing here can fail an ordinary close: the store
    is built inside the hook's own error boundary, and a failure to set the
    hook up leaves the close exactly as it was."""
    try:
        from minions.intelligence.cohort import read_state

        state = read_state()
        if not state.switch_on or not state.keys:
            return None
        from pathlib import Path

        from minions.deployments.store_factory import make_deployment_store
        from minions.intelligence.live import resolve_canonical
        from minions.intelligence.store_factory import make_intelligence_store
        from minions.retro.live import make_close_retro
        from minions.retro.store_factory import make_retro_store
    except Exception:  # noqa: BLE001 - no retro is the close as it was
        logger.warning("retro hook unavailable; closes proceed without it", exc_info=True)
        return None

    data = Path(__file__).resolve().parents[3] / "data" / "local"

    def deployments_for(d: Decision) -> list[Any] | None:
        try:
            return list(
                make_deployment_store(data / "deployments.json").list_for_project(d.project)
            )
        except Exception:  # noqa: BLE001 - unreadable deploys leave reverts unverified
            return None

    def revert_state_for(d: Decision, revert_id: str, merge_sha: str, cutoff: Any) -> str:
        """Conservative: the records here never prove that a rollback
        actually reversed this merge (a deploy-revert decision can be
        resolved by an unrelated hotfix, in another repository). So a
        deploy-revert decision for this exact merge SHA in this project is
        ``proposed`` while nothing under it has merged, and ``unverified``
        once something has; it is never ``merged``. Anything else is
        ``unverified``."""
        try:
            from minions.deployments.revert import KIND as REVERT_KIND

            found = decision_store.get(revert_id)
            if found is None or found.project != d.project:
                return "unverified"
            extra = found.model_extra or {}
            if extra.get("kind") != REVERT_KIND or extra.get("merge_sha") != merge_sha:
                return "unverified"
            for r in engineer_runs_store.list_all():
                if str(getattr(r, "decision_id", "")) == revert_id and (
                    getattr(r, "pr_state", None) == "merged"
                ):
                    return "unverified"
            return "proposed"
        except Exception:  # noqa: BLE001
            return "unverified"

    def current_generation_for(d: Decision) -> int | None:
        found, _ = resolve_canonical(manifests_by_key.get((d.tenant_id, d.project)))
        return int(found.ref.generation) if found is not None else None

    def lessons_for(retro: Any) -> str:
        """K-5's first producer: record and bind the retro's lessons. The
        stores are built here, inside the hook's error boundary."""
        from datetime import UTC
        from datetime import datetime as _dt

        from minions.learning.store_factory import make_agent_learning_store
        from minions.lessons.producer import produce
        from minions.lessons.store_factory import make_lesson_store

        return produce(
            retro,
            learning=make_agent_learning_store(data / "agent_learning.json"),
            lessons=make_lesson_store(),
            retros=make_retro_store(),
            now=_dt.now(UTC),
        ).code()

    return make_close_retro(
        store_for=make_retro_store,
        manifest_for=lambda d: manifests_by_key.get((d.tenant_id, d.project)),
        runs_for=lambda: list(engineer_runs_store.list_all()),
        deployments_for=deployments_for,
        revert_state_for=revert_state_for,
        questions=questions,
        task_ids_for=lambda d: {str(t.id) for t in tasks_for(d)},
        current_for=lambda scope: make_intelligence_store().current(
            scope.tenant_id, scope.project_id, scope.generation
        ),
        current_generation_for=current_generation_for,
        lessons_for=lessons_for,
    )


def run_sprint_close_visit(
    *,
    store: Any,
    task_store: Any,
    engineer_runs_store: Any,
    manifests_by_key: dict[tuple[str | None, str], Any],
    open_github_client: Any,
    tenant_id: str,
    project: str,
    decision_id: str,
    visit: str,
    now: datetime | None = None,
) -> str:
    """Run one ``sprint_close`` job: one visit for one sprint."""
    from minions.scheduled import execute_approved as ea
    from minions.sprints.window import effective_cadence_hours

    now = now or datetime.now(tz=UTC)
    decision = store.get(decision_id)
    if decision is None:
        return f"sprint_close: decision {decision_id} not found"
    if visit == "grace":
        # PR-D3 (d): count this grace attempt on the decision record —
        # the bounded retry's counter. At MAX_CLOSE_ATTEMPTS the close
        # pass lands the explicit unverified exit instead of re-running.
        extra = dict(decision.__pydantic_extra__ or {})
        try:
            extra["sprint_close_attempts"] = int(extra.get("sprint_close_attempts", 0)) + 1
            decision.__pydantic_extra__ = extra
            store.save(decision)
        except Exception:  # noqa: BLE001 - an uncounted attempt retries, never blocks
            logger.warning("could not count close attempt for %s", decision.id, exc_info=True)
    deps = build_close_deps(
        store=store,
        task_store=task_store,
        engineer_runs_store=engineer_runs_store,
        manifests_by_key=manifests_by_key,
        open_github_client=open_github_client,
        holder=f"sprint_close:{os.getpid()}",
    )

    def window_for(d: Decision) -> Any:
        frozen = close_pass.frozen_window(d)
        if frozen is not None:
            return frozen
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        if manifest is None:
            return None
        cadence = effective_cadence_hours(
            manifest, settings_override=ea._settings_cadence_hours(manifest)
        )
        # Freeze at (first) close materialization: the window is derived
        # from the approval timestamp (resolved_at) + the cadence
        # resolved now, then persisted on the record — after this the
        # frozen window never moves, whatever cadence changes follow.
        window = close_pass.freeze_window(d, cadence)
        try:
            store.save(d)
        except Exception:  # noqa: BLE001 - the derived window still serves this visit
            logger.warning("could not persist frozen window for %s", d.id, exc_info=True)
        return window

    report = close_pass.run_close_visit(
        deps=deps, decisions=[decision], visit=visit, now=now, window_for=window_for
    )
    parts = [
        f"visited {len(report.visited)}",
        f"receipts {len(report.receipts_written)}",
        f"terminal {len(report.terminal_written)}",
        f"fulfillments {len(report.fulfillments_written)}",
        f"questions {len(report.questions_filed)}",
    ]
    # K-4: the retro's own typed outcome (written, pending, unverified,
    # waiting_for_lead, disabled, store_unavailable, error).
    for entry in report.retros:
        parts.append(f"retro {entry.split(':', 1)[1] if ':' in entry else entry}")
    if report.skipped_claim:
        parts.append(f"skipped (claim held): {report.skipped_claim}")
    return "sprint_close " + ", ".join(parts) + f" for sprint {decision.sprint_number}"
