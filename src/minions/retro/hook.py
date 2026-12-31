"""The retro at the terminal close receipt (company-knowledge K-4).

:class:`CloseRetro` is called by the close pass after the terminal receipt
exists, on the visit that writes it and on every later close-path visit for
that sprint. It never raises, and nothing it does holds, reopens or delays the
close, the release state or the next sprint. Disabled projects (outside the
cohort, or the switch off) get nothing.
"""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any
from uuid import UUID

from minions.db.connection import active_tenant, tenant_scope
from minions.retro.build import (
    OwnerAnswer,
    RetroInputs,
    build_lessons,
    build_lines,
    owner_lines,
)
from minions.retro.model import Addendum, Retro, RetroLine, RetroScope, addendum_id
from minions.retro.store import RetroStoreLike

logger = logging.getLogger(__name__)


ScopeFor = Callable[[Any, Any], tuple[RetroScope | None, str]]
InputsFor = Callable[[Any, Any, RetroScope, Mapping[str, Any]], RetroInputs]
DriftFor = Callable[[Any, RetroScope], Mapping[str, object]]
AnswerFor = Callable[[Any], OwnerAnswer | None]


def _included(answer: OwnerAnswer | None, receipt: Any) -> OwnerAnswer | None:
    """The owner answer the retro itself includes: one answered by close."""
    if answer is None or answer.answered_at is None:
        return None
    cutoff = getattr(receipt, "created_at", None)
    if cutoff is not None and answer.answered_at > cutoff:
        return None
    return answer


def _same_id(a: object, b: object) -> bool:
    try:
        return UUID(str(a)) == UUID(str(b))
    except ValueError:
        return False


@dataclass
class CloseRetro:
    """``store_for`` is called inside the hook's own error boundary, so an
    unavailable store never fails the close that calls it."""

    store_for: Callable[[], RetroStoreLike]
    scope_for: ScopeFor
    inputs_for: InputsFor
    drift_for: DriftFor
    owner_answer_for: AnswerFor
    #: K-5's first producer: records and binds the written retro's lessons.
    #: Called on every visit that finds the retro written (idempotent); its
    #: outcome code joins the visit's, and a failure never touches the close.
    lessons_for: Callable[[Retro], str] | None = None

    def at_close(
        self,
        ctx: Any,
        receipt: Any,
        fulfillments: Sequence[Any] = (),
        stages: Mapping[str, Any] | None = None,
        holds: Callable[[], bool] = lambda: True,
    ) -> str:
        """Write the retro once, or record why it could not be written, then
        append addenda for late feedback and fulfillments. Returns an outcome
        code for the visit report."""
        try:
            scope, why = self.scope_for(ctx.decision, ctx.window)
        except Exception:  # noqa: BLE001 - an unreadable scope writes nothing
            logger.warning("retro scope unreadable for sprint %s", ctx.decision.id, exc_info=True)
            return "scope_unknown"
        if scope is None:
            return f"disabled:{why}"[:80]
        try:
            store = self.store_for()
            existing = store.get(scope.retro_id)
        except Exception:  # noqa: BLE001 - store down: retried on the next visit
            logger.warning("retro store unreadable for sprint %s", scope.decision_id, exc_info=True)
            return "store_unavailable"
        try:
            answer = self.owner_answer_for(ctx.decision)
        except Exception:  # noqa: BLE001 - an unreadable answer is not part of the retro
            answer = None
        if existing is None or existing.status == "pending":
            if not holds():
                return "claim_lost"
            written = self._write(store, ctx, receipt, scope, answer, stages or {}, holds)
            if isinstance(written, str):
                return written
            existing = written
        if existing.status != "written":
            return existing.status
        added, failed = self._addenda(store, existing, fulfillments, answer, holds)
        out = f"written+{added}" if added else "written"
        out = f"{out}+addendum_failed" if failed else out
        if self.lessons_for is not None:
            if not holds():
                # #815 r2 (Dot): the claim may have moved on during the addenda.
                return f"{out}+lessons_claim_lost"
            if not _same_id(existing.id, scope.retro_id) or not _same_id(
                existing.tenant_id, scope.tenant_id
            ):
                return f"{out}+lessons_scope_mismatch"
            try:
                # The trusted scope is the close's own (its decision's tenant),
                # never the retro object's (#815 r2, Dot).
                active = active_tenant()
                if active is not None and not _same_id(active, scope.tenant_id):
                    return f"{out}+lessons_scope_mismatch"
                with contextlib.ExitStack() as stack:
                    if active is None:
                        stack.enter_context(tenant_scope(scope.tenant_id))
                    out = f"{out}+{self.lessons_for(existing)}"
            except Exception:  # noqa: BLE001 - lessons are never part of the close
                logger.warning("lessons not produced for retro %s", existing.id, exc_info=True)
                out = f"{out}+lessons_failed"
        return out

    def _write(
        self,
        store: RetroStoreLike,
        ctx: Any,
        receipt: Any,
        scope: RetroScope,
        answer: OwnerAnswer | None,
        stages: Mapping[str, Any],
        holds: Callable[[], bool],
    ) -> Retro | str:
        """The stored retro, or why nothing was stored: ``claim_lost`` (the
        close claim moved on, so nothing is written) or ``store_unavailable``."""
        try:
            inputs = self.inputs_for(ctx, receipt, scope, stages)
            at_close = _included(answer, receipt)
            if at_close is not None:
                inputs = replace(inputs, owner_answer=at_close)
            retro = Retro(
                id=scope.retro_id,
                tenant_id=scope.tenant_id,
                project_id=scope.project_id,
                project=scope.project,
                generation=scope.generation,
                decision_id=scope.decision_id,
                window_start=scope.window_start,
                terminal_receipt_id=str(receipt.id),
                status="written",
                lines=build_lines(inputs),
                lessons=build_lessons(inputs),
                drift=dict(self.drift_for(ctx.decision, scope)),
                inputs=dict(inputs.sources),
                owner_answer_revision=at_close.revision if at_close is not None else None,
                created_at=ctx.now,
                written_at=ctx.now,
            )
            if not holds():
                return "claim_lost"
            return store.write(retro)
        except Exception as exc:  # noqa: BLE001 - recorded, never raised into the close
            logger.warning("retro write failed for sprint %s", scope.decision_id, exc_info=True)
            if not holds():
                return "claim_lost"
            try:
                return store.fail(scope, str(receipt.id), type(exc).__name__, ctx.now)
            except Exception:  # noqa: BLE001 - even the failure record failed: next visit
                logger.warning("retro failure record failed for %s", scope.decision_id)
                return "store_unavailable"

    def _addenda(
        self,
        store: RetroStoreLike,
        retro: Retro,
        fulfillments: Sequence[Any],
        answer: OwnerAnswer | None,
        holds: Callable[[], bool],
    ) -> tuple[int, int]:
        added = failed = 0
        candidates: list[Addendum] = []
        for f in fulfillments:
            head = getattr(f, "head_at_merge", "") or ""
            sha = getattr(f, "merge_sha", "") or ""
            if not head or not sha:
                continue
            ref = f"pr:{f.pr_number}"
            revision = f"{head}:{sha}"
            candidates.append(
                Addendum(
                    id=addendum_id(retro.id, "fulfillment", ref, revision),
                    retro_id=retro.id,
                    tenant_id=retro.tenant_id,
                    project_id=retro.project_id,
                    source_kind="fulfillment",
                    source_ref=ref,
                    source_revision=revision,
                    lines=[
                        RetroLine(
                            text=f"PR #{f.pr_number} merged after close and is credited "
                            "to this sprint.",
                            receipt_ids=[f"fulfillment:{retro.decision_id}:{f.pr_number}:{head}"],
                        )
                    ],
                )
            )
        if answer is not None and answer.revision != retro.owner_answer_revision:
            # Stored even with no line (no thumbs for this sprint's orders),
            # so the exact answer revision reads as applied.
            lines = owner_lines(answer)
            candidates.append(
                Addendum(
                    id=addendum_id(retro.id, "owner_answer", answer.receipt_id, answer.revision),
                    retro_id=retro.id,
                    tenant_id=retro.tenant_id,
                    project_id=retro.project_id,
                    source_kind="owner_answer",
                    source_ref=answer.receipt_id,
                    source_revision=answer.revision,
                    lines=lines,
                )
            )
        for a in candidates:
            if not holds():
                failed += 1
                continue
            try:
                if store.put_addendum(a) is not None:
                    added += 1
            except Exception:  # noqa: BLE001 - one addendum never stops the others
                failed += 1
                logger.warning("retro addendum failed for %s", retro.id, exc_info=True)
        return added, failed
