"""Production wiring for the K-4 retro: scope, inputs, drift and the owner
answer, read from the records the terminal close already binds."""

from __future__ import annotations

import hashlib
import json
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
from minions.retro.model import RetroScope
from minions.retro.store import RetroStoreLike

PREFLIGHT_FAILED = "preflight_failed"


def scope_for_manifest(
    manifest: Any,
    decision: Any,
    window: Any,
    *,
    resolve: Callable[[Any], tuple[Any, str]] | None = None,
    enabled: Callable[[str, str], tuple[bool, str]] | None = None,
) -> tuple[RetroScope | None, str]:
    """The retro's canonical scope, or None and why. Outside the cohort, or
    with the switch off, nothing is written."""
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
    try:
        same = UUID(str(ref.tenant_id)) == UUID(str(decision.tenant_id))
    except ValueError:
        same = False
    if not same:
        return None, "tenant_mismatch"
    on, _why = enabled(str(ref.tenant_id), str(ref.project_id))
    if not on:
        return None, "not_enabled"
    return (
        RetroScope(
            tenant_id=str(ref.tenant_id),
            project_id=str(ref.project_id),
            project=str(decision.project),
            generation=int(ref.generation),
            decision_id=str(decision.id),
            window_start=window.start,
        ),
        "",
    )


def drift_for_plan(
    plan_knowledge: Mapping[str, Any] | None, scope: RetroScope, current: Any
) -> dict[str, object]:
    """Drift between the version the plan pinned and the current version at
    close. ``current`` is the store's pointer, None when there is none, or an
    exception when it could not be read."""
    k = dict(plan_knowledge or {})
    if not k.get("enabled"):
        return {"state": "not_pinned"}
    pinned = {
        "pinned_baseline_id": k.get("baseline_id"),
        "pinned_version": k.get("version"),
        "pinned_generation": k.get("generation"),
    }
    if str(k.get("tenant_id")) != scope.tenant_id or str(k.get("project_id")) != scope.project_id:
        return {"state": "other_scope", **pinned}
    if k.get("generation") != scope.generation:
        return {"state": "generation_changed", **pinned, "current_generation": scope.generation}
    if isinstance(current, BaseException) or current is None:
        return {"state": "unknown", **pinned}
    now = {"current_baseline_id": current.baseline_id, "current_version": current.version}
    if str(current.baseline_id) == str(k.get("baseline_id")):
        return {"state": "none", **pinned, **now}
    if isinstance(k.get("version"), int) and current.version > k["version"]:
        return {"state": "drifted", **pinned, **now}
    return {"state": "unknown", **pinned, **now}


def owner_answer_from(questions: Sequence[Any], decision: Any) -> OwnerAnswer | None:
    """The newest answered sprint review for this decision, with a revision
    that changes whenever the answer does."""
    from minions.learning.sprint_close import extract_thumbs

    best: OwnerAnswer | None = None
    for q in questions:
        if str(getattr(q, "related_decision_id", "")) != str(decision.id):
            continue
        thumbs = extract_thumbs(q)
        answered_at = getattr(q, "answered_at", None)
        if not thumbs or answered_at is None:
            continue
        digest = hashlib.sha256(
            json.dumps([str(q.id), answered_at.isoformat(), thumbs], sort_keys=True).encode()
        ).hexdigest()[:16]
        answer = OwnerAnswer(
            receipt_id=f"question:{q.id}",
            revision=digest,
            thumbs=dict(thumbs),
            answered_at=answered_at,
        )
        if best is None or (best.answered_at and answered_at > best.answered_at):
            best = answer
    return best


def _state(run: Any) -> str:
    if getattr(run, "skipped", False):
        return "skipped"
    return str(getattr(run, "pr_state", None) or "unknown")


def inputs_from(
    *,
    decision: Any,
    receipt: Any,
    runs: Sequence[Any],
    stage_ids: Mapping[str, Sequence[str]],
    deployments: Sequence[Any] | None,
) -> RetroInputs:
    """Inputs from the records the terminal receipt binds. ``deployments``
    is None when they could not be read; reverts are then unverified."""
    tenant = str(decision.tenant_id or "")
    mine = [
        r
        for r in runs
        if str(getattr(r, "decision_id", "")) == str(decision.id)
        and str(getattr(r, "tenant_id", "") or "") == tenant
    ]
    run_inputs = [
        RunInput(
            receipt_id=f"run:{decision.id}:{getattr(r, 'task_id', None) or 'decision'}",
            task_id=getattr(r, "task_id", None),
            state=_state(r),
            reason_code=getattr(r, "skip_reason_code", None),
        )
        for r in mine
    ]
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
    sources = {"runs": "read", "merges": "read", "preflight": "read"}
    reverts: list[RevertInput] = []
    shas = {m.merge_sha: m for m in merges if m.merge_sha}
    if not merges:
        sources["reverts"] = "not_applicable"
    elif deployments is None or len(shas) < len(merges):
        # Without the exact merge SHA a deploy cannot be joined to this PR.
        sources["reverts"] = "unverified"
    else:
        sources["reverts"] = "read"
        for dep in deployments:
            m = shas.get(str(getattr(dep, "merge_sha", "") or ""))
            if (
                m is not None
                and getattr(dep, "revert_decision_id", None)
                and getattr(dep, "pr_number", None) == m.pr_number
            ):
                reverts.append(RevertInput(pr_number=m.pr_number, receipt_id=f"deploy:{dep.id}"))
    return RetroInputs(
        terminal_receipt_id=str(receipt.id),
        runs=run_inputs,
        merges=merges,
        reverts=reverts,
        preflight=preflight,
        floor_ids=list(stage_ids.get("floor", ())),
        lead_ids=list(stage_ids.get("lead", ())),
        sources=sources,
    )


def make_close_retro(
    *,
    store: RetroStoreLike,
    manifest_for: Callable[[Any], Any],
    runs_for: Callable[[], Sequence[Any]],
    stage_ids_for: Callable[[Any, Any], Mapping[str, Sequence[str]]],
    deployments_for: Callable[[Any], Sequence[Any] | None],
    questions: Sequence[Any],
    current_for: Callable[[RetroScope], Any],
) -> CloseRetro:
    def scope_for(decision: Any, window: Any) -> tuple[RetroScope | None, str]:
        return scope_for_manifest(manifest_for(decision), decision, window)

    def inputs_for(ctx: Any, receipt: Any, scope: RetroScope) -> RetroInputs:
        return inputs_from(
            decision=ctx.decision,
            receipt=receipt,
            runs=runs_for(),
            stage_ids=stage_ids_for(ctx.decision, ctx.window),
            deployments=deployments_for(ctx.decision),
        )

    def drift_for(decision: Any, scope: RetroScope) -> Mapping[str, object]:
        plan = getattr(decision, "structured_plan", None)
        knowledge = getattr(plan, "knowledge", None) if plan is not None else None
        try:
            current = current_for(scope)
        except Exception as e:  # noqa: BLE001 - unreadable current is unknown drift
            current = e
        return drift_for_plan(knowledge, scope, current)

    return CloseRetro(
        store=store,
        scope_for=scope_for,
        inputs_for=inputs_for,
        drift_for=drift_for,
        owner_answer_for=lambda d: owner_answer_from(questions, d),
    )
