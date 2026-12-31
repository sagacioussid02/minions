"""Production wiring for the K-4 retro: scope, inputs, drift and the owner
answer, read from the records the terminal close already binds."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import UUID

from minions.retro.build import (
    MergeInput,
    OwnerAnswer,
    PreflightInput,
    RetroInputs,
    RevertInput,
    RunInput,
)
from minions.retro.hook import CloseRetro
from minions.retro.model import RetroScope, answer_revision
from minions.retro.store import RetroStoreLike

PREFLIGHT_FAILED = "preflight_failed"


def _same_uuid(a: object, b: object) -> bool:
    try:
        return UUID(str(a)) == UUID(str(b))
    except ValueError:
        return False


def plan_pin(decision: Any) -> dict[str, Any]:
    """The server's knowledge stamp on the sprint's plan, or {}."""
    plan = getattr(decision, "structured_plan", None)
    stamp = getattr(plan, "knowledge", None) if plan is not None else None
    return dict(stamp) if isinstance(stamp, Mapping) else {}


def scope_for_manifest(
    manifest: Any,
    decision: Any,
    window: Any,
    *,
    resolve: Callable[[Any], tuple[Any, str]] | None = None,
    enabled: Callable[[str, str], tuple[bool, str]] | None = None,
) -> tuple[RetroScope | None, str]:
    """The retro's scope, or None and why. Outside the cohort, or with the
    switch off, nothing is written. The generation is the one the sprint
    was planned in, from the plan's own knowledge stamp, never the current
    one: a sprint planned without an enabled stamp gets no retro, and a
    stamp for another tenant or project is refused."""
    if manifest is None:
        return None, "no_manifest"
    if not decision.tenant_id:
        return None, "no_tenant"
    if resolve is None:
        from minions.intelligence.live import resolve_canonical

        resolve = resolve_canonical
    if enabled is None:
        from minions.intelligence.cohort import enabled as cohort_enabled

        enabled = cohort_enabled
    canonical, _ = resolve(manifest)
    if canonical is None:
        return None, "no_identity"
    ref = canonical.ref
    if not _same_uuid(ref.tenant_id, decision.tenant_id):
        return None, "tenant_mismatch"
    on, _why = enabled(str(ref.tenant_id), str(ref.project_id))
    if not on:
        return None, "not_enabled"
    pin = plan_pin(decision)
    if not pin.get("enabled"):
        return None, "not_pinned"
    if not _same_uuid(pin.get("tenant_id"), ref.tenant_id) or not _same_uuid(
        pin.get("project_id"), ref.project_id
    ):
        return None, "pin_other_scope"
    generation = pin.get("generation")
    if not isinstance(generation, int) or generation < 1:
        return None, "pin_without_generation"
    return (
        RetroScope(
            tenant_id=str(ref.tenant_id),
            project_id=str(ref.project_id),
            project=str(decision.project),
            generation=generation,
            decision_id=str(decision.id),
            window_start=window.start,
        ),
        "",
    )


def drift_for_plan(
    plan_knowledge: Mapping[str, Any] | None,
    scope: RetroScope,
    current: Any,
    current_generation: int | None = None,
) -> dict[str, object]:
    """Drift between the version the plan pinned and the current version at
    close. ``current`` is the store's pointer for the pinned generation, None
    when there is none, or an exception when it could not be read.
    ``current_generation`` is the project's generation now, when known."""
    k = dict(plan_knowledge or {})
    if not k.get("enabled"):
        return {"state": "not_pinned"}
    pinned = {
        "pinned_baseline_id": k.get("baseline_id"),
        "pinned_version": k.get("version"),
        "pinned_generation": k.get("generation"),
    }
    if not _same_uuid(k.get("tenant_id"), scope.tenant_id) or not _same_uuid(
        k.get("project_id"), scope.project_id
    ):
        return {"state": "other_scope", **pinned}
    if k.get("generation") != scope.generation:
        return {"state": "other_scope", **pinned}
    if current_generation is not None and current_generation != scope.generation:
        return {"state": "generation_changed", **pinned, "current_generation": current_generation}
    if isinstance(current, BaseException) or current is None:
        return {"state": "unknown", **pinned}
    now = {"current_baseline_id": current.baseline_id, "current_version": current.version}
    if str(current.baseline_id) == str(k.get("baseline_id")):
        return {"state": "none", **pinned, **now}
    if isinstance(k.get("version"), int) and current.version > k["version"]:
        return {"state": "drifted", **pinned, **now}
    return {"state": "unknown", **pinned, **now}


def owner_answer_from(
    questions: Sequence[Any], decision: Any, task_ids: set[str] | None = None
) -> OwnerAnswer | None:
    """The newest answered sprint review for this sprint: same decision and
    same project. Only thumbs for this sprint's own orders are kept, and an
    answer with none of them still counts as read (so it is applied once,
    with no line). Its revision is :func:`answer_revision`, the one the
    scheduler computes too."""
    from minions.learning.sprint_close import extract_thumbs

    best: OwnerAnswer | None = None
    for q in questions:
        if str(getattr(q, "related_decision_id", "")) != str(decision.id):
            continue
        if str(getattr(q, "project", "")) != str(decision.project):
            continue
        if getattr(q, "kind", None) != "sprint_review" or str(getattr(q, "status", "")) != (
            "answered"
        ):
            continue
        answered_at = getattr(q, "answered_at", None)
        if answered_at is None:
            continue
        thumbs = {
            k: v for k, v in extract_thumbs(q).items() if task_ids is None or str(k) in task_ids
        }
        answer = OwnerAnswer(
            receipt_id=f"question:{q.id}",
            revision=answer_revision(q.id, answered_at),
            thumbs=dict(thumbs),
            answered_at=answered_at,
        )
        if best is None or (best.answered_at and answered_at > best.answered_at):
            best = answer
    return best


def _iso(value: Any) -> str:
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


def state_at_close(run: Any, cutoff: Any) -> str:
    """A run's state at the frozen close boundary. Runs are last-write-wins,
    so only what the record proves as of the cutoff counts; anything else is
    ``unverified``."""
    completed = getattr(run, "completed_at", None)
    if completed is None or cutoff is None or completed > cutoff:
        return "after_close"
    if getattr(run, "skipped", False):
        return "skipped"
    merged_at = getattr(run, "merged_at", None)
    if getattr(run, "pr_state", None) == "merged" and merged_at is not None:
        return "merged" if merged_at <= cutoff else "open"
    return "unverified"


def _stage_cite(stage: str, receipt: Any) -> list[str]:
    """Cite the actual stage receipt: its identity and the ids it wrote."""
    key = "|".join(str(p) for p in receipt.key)
    ident = f"stage:{key}|{_iso(receipt.created_at)}"
    return [ident, *(f"stage:{stage}:{i}" for i in receipt.written_ids)]


def inputs_from(
    *,
    decision: Any,
    receipt: Any,
    runs: Sequence[Any],
    stages: Mapping[str, Any],
    deployments: Sequence[Any] | None,
    revert_state_for: Callable[[str, str, Any], str] | None = None,
    task_ids: set[str] | None = None,
) -> RetroInputs:
    """Inputs from the records the terminal receipt binds, as of its cutoff.
    A run counts only when it is a real (not dry) run of one of this
    sprint's own orders; anything else is left out and counted.
    ``deployments`` is None when they could not be read; reverts are then
    unverified. ``revert_state_for(revert_id, merge_sha, cutoff)`` proves a
    rollback merged, or says it is only proposed or unverified."""
    from minions.sprint_audit.close_pass import stage_receipt_satisfies

    tenant = str(decision.tenant_id or "")
    cutoff = getattr(receipt, "cutoff", None)
    mine = [
        r
        for r in runs
        if str(getattr(r, "decision_id", "")) == str(decision.id)
        and str(getattr(r, "tenant_id", "") or "") == tenant
        and str(getattr(r, "project", "")) == str(decision.project)
    ]
    run_inputs: list[RunInput] = []
    late = unbound = 0
    for r in mine:
        if getattr(r, "dry_run", False) or (
            task_ids is not None and str(getattr(r, "task_id", None)) not in task_ids
        ):
            unbound += 1
            continue
        state = state_at_close(r, cutoff)
        if state == "after_close":
            late += 1
            continue
        run_inputs.append(
            RunInput(
                receipt_id=(
                    f"run:{decision.id}:{getattr(r, 'task_id', None) or 'decision'}:"
                    f"{_iso(r.completed_at)}"
                ),
                task_id=getattr(r, "task_id", None),
                state=state,
                reason_code=getattr(r, "skip_reason_code", None),
            )
        )
    preflight = [
        PreflightInput(receipt_id=ri.receipt_id)
        for ri in run_inputs
        if ri.state == "skipped" and ri.reason_code == PREFLIGHT_FAILED
    ]
    merges = [
        MergeInput(
            pr_number=int(p["pr_number"]),
            receipt_id=f"terminal:{receipt.id}#pr:{p['pr_number']}",
            merge_sha=p.get("merge_sha"),
        )
        for p in getattr(receipt, "prs", []) or []
        if p.get("pr_number") is not None
    ]
    sources = {
        "runs": "read" if not any(ri.state == "unverified" for ri in run_inputs) else "partial",
        "merges": "read",
        "preflight": "read",
    }
    if late:
        sources["runs_after_close"] = str(late)
    if unbound:
        sources["runs_not_this_sprint"] = str(unbound)
    stage_ids: dict[str, list[str]] = {}
    for stage in ("floor", "lead"):
        sr = stages.get(stage)
        if sr is not None and stage_receipt_satisfies(sr):
            stage_ids[stage] = _stage_cite(stage, sr)
            sources[stage] = str(sr.outcome)
        else:
            sources[stage] = "unverified"
    reverts: list[RevertInput] = []
    shas = {m.merge_sha: m for m in merges if m.merge_sha}
    if not merges:
        sources["reverts"] = "not_applicable"
    elif deployments is None or len(shas) < len(merges):
        # Without the exact merge SHA a deploy cannot be joined to this PR.
        sources["reverts"] = "unverified"
    else:
        sources["reverts"] = "read"
        seen: set[tuple[int, str]] = set()
        for dep in deployments:
            m = shas.get(str(getattr(dep, "merge_sha", "") or ""))
            revert_id = getattr(dep, "revert_decision_id", None)
            if m is None or not revert_id or getattr(dep, "pr_number", None) != m.pr_number:
                continue
            if (m.pr_number, str(revert_id)) in seen:
                continue
            seen.add((m.pr_number, str(revert_id)))
            state = (
                revert_state_for(str(revert_id), str(m.merge_sha), cutoff)
                if revert_state_for
                else "unverified"
            )
            reverts.append(
                RevertInput(pr_number=m.pr_number, receipt_id=f"revert:{revert_id}", state=state)
            )
    return RetroInputs(
        terminal_receipt_id=str(receipt.id),
        runs=run_inputs,
        merges=merges,
        reverts=reverts,
        preflight=preflight,
        floor_ids=stage_ids.get("floor", []),
        lead_ids=stage_ids.get("lead", []),
        sources=sources,
    )


def make_close_retro(
    *,
    store_for: Callable[[], RetroStoreLike],
    manifest_for: Callable[[Any], Any],
    runs_for: Callable[[], Sequence[Any]],
    deployments_for: Callable[[Any], Sequence[Any] | None],
    revert_state_for: Callable[[Any, str, str, Any], str],
    questions: Sequence[Any],
    task_ids_for: Callable[[Any], set[str]],
    current_for: Callable[[RetroScope], Any],
    current_generation_for: Callable[[Any], int | None],
    lessons_for: Callable[[Any], str] | None = None,
) -> CloseRetro:
    def scope_for(decision: Any, window: Any) -> tuple[RetroScope | None, str]:
        return scope_for_manifest(manifest_for(decision), decision, window)

    def inputs_for(
        ctx: Any, receipt: Any, scope: RetroScope, stages: Mapping[str, Any]
    ) -> RetroInputs:
        return inputs_from(
            decision=ctx.decision,
            receipt=receipt,
            runs=runs_for(),
            stages=stages,
            deployments=deployments_for(ctx.decision),
            revert_state_for=lambda rid, sha, cutoff: revert_state_for(
                ctx.decision, rid, sha, cutoff
            ),
            task_ids=task_ids_for(ctx.decision),
        )

    def drift_for(decision: Any, scope: RetroScope) -> Mapping[str, object]:
        try:
            current = current_for(scope)
        except Exception as e:  # noqa: BLE001 - unreadable current is unknown drift
            current = e
        try:
            generation = current_generation_for(decision)
        except Exception:  # noqa: BLE001 - unknown generation is not a change
            generation = None
        return drift_for_plan(plan_pin(decision), scope, current, generation)

    return CloseRetro(
        store_for=store_for,
        scope_for=scope_for,
        inputs_for=inputs_for,
        drift_for=drift_for,
        owner_answer_for=lambda d: owner_answer_from(questions, d, task_ids_for(d)),
        lessons_for=lessons_for,
    )
