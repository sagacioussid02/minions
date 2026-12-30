"""Order claim store: attempts and their receipts (T-2, #751).

Always go through ``claim_store_factory.make_claim_store``. Every backend
applies the rules in ``orders.claims`` under one per-order lock, reading the
order's whole history in one snapshot and verifying it before it answers:

- ``claim`` takes the order's one active claim, or says why not
  (``duplicate``, ``reconcile``, ``held``, ``backoff``, ``refused``). It is
  taken only under the decision's current approval, for an order that
  approval froze. An attempt whose lease lapsed with no outcome is recorded
  ``uncertain`` (``lease_expired``) in the same lock, and the visit is told to
  reconcile: no new paid attempt.
- ``holds`` is the fence before each paid step.
- ``finish`` writes an attempt's one outcome. If a later visit already
  recorded it ``uncertain`` (its lease lapsed), the real result lands as the
  reconciliation; the same outcome twice is ``duplicate``; another is a
  conflict.
- ``reconcile`` resolves an ``uncertain`` attempt from exact evidence, once.
  It never starts or pays for anything.
- ``reopen`` records the owner's answer on a hold, once: an attempt held
  for the owner, or the last attempt of an order whose retry budget is spent.

Append-only. Inside ``tenant_scope`` only that tenant is reachable.

Dark: nothing calls these yet.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

from minions.orders.approval_store import ApprovalRecord, check_scope
from minions.orders.claims import (
    MAX_ATTEMPTS,
    Attempt,
    AttemptView,
    ClaimError,
    Decision,
    Episode,
    FinishResult,
    Purpose,
    Receipt,
    ReceiptConflictError,
    authorized,
    check_finish,
    decide,
    holds,
    new_attempt,
    outcome_receipt,
    views,
)
from minions.orders.identity import OrderIdentity


@dataclass(frozen=True)
class ClaimResult:
    """What a visit got: the decision, the attempt when it claimed, and the
    attempts it recorded ``uncertain`` because their lease lapsed."""

    decision: Decision
    attempt: Attempt | None = None
    recorded_uncertain: tuple[str, ...] = ()


class ClaimStoreLike(Protocol):
    def claim(
        self,
        identity: OrderIdentity,
        *,
        purpose: Purpose,
        approval: ApprovalRecord | None,
        now: datetime,
        lease: timedelta,
        episode: Episode | None = None,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> ClaimResult: ...

    def holds(self, attempt: Attempt, approval: ApprovalRecord | None, now: datetime) -> bool: ...

    def finish(
        self,
        attempt: Attempt,
        state: str,
        *,
        reason: str,
        now: datetime,
        evidence: Mapping[str, str] | None = None,
    ) -> FinishResult: ...

    def reconcile(
        self,
        attempt: Attempt,
        state: str,
        *,
        reason: str,
        now: datetime,
        evidence: Mapping[str, str] | None = None,
    ) -> FinishResult: ...

    def reopen(
        self, attempt: Attempt, *, question_id: str, reason: str, now: datetime
    ) -> FinishResult: ...

    def history(self, identity: OrderIdentity) -> list[AttemptView]: ...


def current_epoch(identity: OrderIdentity, approval: ApprovalRecord | None) -> str | None:
    """The authorization epoch ``identity`` may be worked under now, or None."""
    try:
        return authorized(identity, approval)
    except ClaimError:
        return None


def plan_claim(
    history: list[AttemptView],
    identity: OrderIdentity,
    *,
    purpose: Purpose,
    approval: ApprovalRecord | None,
    now: datetime,
    lease: timedelta,
    episode: Episode | None,
    max_attempts: int,
) -> tuple[ClaimResult, list[Receipt], Attempt | None]:
    """The claim rule for a loaded history: the result, the ``uncertain``
    receipts to write for lapsed attempts, and the attempt to insert."""
    try:
        epoch = authorized(identity, approval)
    except ClaimError as e:
        return ClaimResult(Decision("refused", str(e))), [], None
    d = decide(history, purpose=purpose, episode=episode, now=now, max_attempts=max_attempts)
    if d.lapsed:
        by_id = {v.attempt.attempt_id: v.attempt for v in history}
        lapsed = [
            outcome_receipt(by_id[a], "uncertain", reason="lease_expired", now=now)
            for a in d.lapsed
        ]
        return ClaimResult(d, recorded_uncertain=d.lapsed), lapsed, None
    if d.result != "claim":
        return ClaimResult(d), [], None
    att = new_attempt(
        identity,
        authorization_epoch=epoch,
        purpose=purpose,
        episode=episode,
        decision=d,
        now=now,
        lease=lease,
    )
    return ClaimResult(d, attempt=att), [], att


def plan_finish(
    history: list[AttemptView],
    attempt: Attempt,
    state: str,
    *,
    reason: str,
    now: datetime,
    evidence: Mapping[str, str] | None,
) -> tuple[FinishResult, Receipt | None]:
    view = _view(history, attempt)
    rec = outcome_receipt(attempt, state, reason=reason, now=now, evidence=evidence)
    landed = check_finish(view, rec)
    if landed is None:
        return "written", rec
    if landed == "reconciled":
        return "reconciled", rec.model_copy(update={"kind": "reconciled"})
    return landed, None


def plan_reconcile(
    history: list[AttemptView],
    attempt: Attempt,
    state: str,
    *,
    reason: str,
    now: datetime,
    evidence: Mapping[str, str] | None,
) -> tuple[FinishResult, Receipt | None]:
    view = _view(history, attempt)
    if view.outcome is None or view.outcome.state != "uncertain":
        raise ClaimError("only an uncertain attempt is reconciled")
    rec = outcome_receipt(
        attempt, state, reason=reason, now=now, evidence=evidence, kind="reconciled"
    )
    if view.reconciled is not None:
        if view.reconciled.same_as(rec):
            return "duplicate", None
        raise ReceiptConflictError("this attempt was already reconciled otherwise")
    return "reconciled", rec


def plan_reopen(
    history: list[AttemptView], attempt: Attempt, *, question_id: str, reason: str, now: datetime
) -> tuple[FinishResult, Receipt | None]:
    view = _view(history, attempt)
    state = view.state(now)
    spent = (
        state == "retryable"
        and history[-1].attempt.attempt_id == attempt.attempt_id
        and decide(history, purpose=attempt.purpose, episode=attempt.episode, now=now).reason
        == "retry_budget"
    )
    if state not in ("held_owner", "owner_action_required") and not spent:
        raise ClaimError("only a hold is reopened")
    rec = outcome_receipt(
        attempt,
        "reopened",
        reason=reason,
        now=now,
        evidence={"question_id": question_id},
        kind="reopened",
    )
    if view.reopened is not None:
        if view.reopened.same_as(rec):
            return "duplicate", None
        raise ReceiptConflictError("this hold was already reopened otherwise")
    return "written", rec


def _view(history: list[AttemptView], attempt: Attempt) -> AttemptView:
    view = next((v for v in history if v.attempt.attempt_id == attempt.attempt_id), None)
    if view is None or view.attempt != attempt:
        raise ClaimError("no such attempt for this order")
    return view


class ClaimStore:
    """JSON backend, for local runs without a database. Every operation,
    reads included, holds one exclusive lock for its whole read."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock_path = path.with_name(path.name + ".lock")

    @contextlib.contextmanager
    def _exclusive(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"attempts": [], "receipts": []}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        data.setdefault("attempts", [])
        data.setdefault("receipts", [])
        return data

    def _replace(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.{uuid4().hex}.tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.replace(self.path)

    @staticmethod
    def _order(data: dict[str, Any], identity: OrderIdentity) -> list[AttemptView]:
        attempts = [
            Attempt.model_validate(a)
            for a in data["attempts"]
            if a["identity"]["tenant_id"] == identity.tenant_id
            and a["identity_digest"] == identity.digest
        ]
        ids = {a.attempt_id for a in attempts}
        receipts = [
            Receipt.model_validate(r)
            for r in data["receipts"]
            if r["tenant_id"] == identity.tenant_id and r["attempt_id"] in ids
        ]
        return views(attempts, receipts)

    def claim(
        self,
        identity: OrderIdentity,
        *,
        purpose: Purpose,
        approval: ApprovalRecord | None,
        now: datetime,
        lease: timedelta,
        episode: Episode | None = None,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> ClaimResult:
        check_scope(identity.tenant_id)
        with self._exclusive():
            data = self._load()
            result, receipts, att = plan_claim(
                self._order(data, identity),
                identity,
                purpose=purpose,
                approval=approval,
                now=now,
                lease=lease,
                episode=episode,
                max_attempts=max_attempts,
            )
            if receipts or att is not None:
                data["receipts"].extend(r.model_dump(mode="json") for r in receipts)
                if att is not None:
                    data["attempts"].append(att.model_dump(mode="json"))
                self._replace(data)
            return result

    def holds(self, attempt: Attempt, approval: ApprovalRecord | None, now: datetime) -> bool:
        check_scope(attempt.tenant_id)
        with self._exclusive():
            history = self._order(self._load(), attempt.identity)
            return holds(history, attempt, current_epoch(attempt.identity, approval), now)

    def _write(self, attempt: Attempt, plan: Any) -> FinishResult:
        check_scope(attempt.tenant_id)
        with self._exclusive():
            data = self._load()
            result, rec = plan(self._order(data, attempt.identity))
            if rec is not None:
                data["receipts"].append(rec.model_dump(mode="json"))
                self._replace(data)
            return result  # type: ignore[no-any-return]

    def finish(
        self,
        attempt: Attempt,
        state: str,
        *,
        reason: str,
        now: datetime,
        evidence: Mapping[str, str] | None = None,
    ) -> FinishResult:
        return self._write(
            attempt,
            lambda h: plan_finish(h, attempt, state, reason=reason, now=now, evidence=evidence),
        )

    def reconcile(
        self,
        attempt: Attempt,
        state: str,
        *,
        reason: str,
        now: datetime,
        evidence: Mapping[str, str] | None = None,
    ) -> FinishResult:
        return self._write(
            attempt,
            lambda h: plan_reconcile(h, attempt, state, reason=reason, now=now, evidence=evidence),
        )

    def reopen(
        self, attempt: Attempt, *, question_id: str, reason: str, now: datetime
    ) -> FinishResult:
        return self._write(
            attempt,
            lambda h: plan_reopen(h, attempt, question_id=question_id, reason=reason, now=now),
        )

    def history(self, identity: OrderIdentity) -> list[AttemptView]:
        check_scope(identity.tenant_id)
        with self._exclusive():
            return self._order(self._load(), identity)


__all__ = [
    "ClaimResult",
    "ClaimStore",
    "ClaimStoreLike",
    "current_epoch",
    "plan_claim",
    "plan_finish",
    "plan_reconcile",
    "plan_reopen",
]
