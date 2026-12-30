"""Postgres order claim store (migration ``0075_order_claims.sql``).

Append-only, under the tenant's RLS. Every write runs in one transaction that
first takes a transaction-scoped advisory lock on the (tenant, order), loads
the order's attempts and receipts, verifies the history
(``claims.views``), applies the rule (``claim_store.plan_*``) and writes
whole or not at all. The schema backs the rules: one attempt per (order,
claim epoch), contiguous epochs, a claim only under an approval of the same
decision, one receipt per attempt and kind, a reconciliation only of an
uncertain outcome and a reopening only of a hold. Reads load the history in
one snapshot.

#809 r2 (Dot): a claim and the fence read the decision's current approval
themselves, in the same transaction, after taking the approval's advisory
lock and then the order's (revoke and supersede take the approval lock, so
they wait, and the lock order is always approval then order). A reopening
reads the owner's answer from ``questions`` in the same transaction. When no ``tenant_scope`` is active the store enters one for
the order's tenant; an active scope for another tenant is refused.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Iterator, Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.types.json import Jsonb

from minions.db.connection import connect, tenant_scope
from minions.models.question import QuestionRecord
from minions.orders import approval_store_postgres as approvals_pg
from minions.orders.approval_store import ApprovalRecord, check_scope, current_of, scoped_tenant
from minions.orders.claim_store import (
    ClaimResult,
    plan_claim,
    plan_finish,
    plan_reconcile,
    plan_reopen,
)
from minions.orders.claims import (
    MAX_ATTEMPTS,
    Attempt,
    AttemptView,
    ClaimError,
    Episode,
    FinishResult,
    Purpose,
    Receipt,
    holds,
    views,
)
from minions.orders.identity import OrderIdentity

_ATTEMPT_COLS = (
    "tenant_id, attempt_id, identity_digest, decision_id, authorization_epoch, project_id, "
    "generation, repo, order_id, order_revision, purpose, episode_digest, claim_epoch, "
    "attempt_number, claimed_at, lease_expires_at, record"
)


@contextlib.contextmanager
def _as_tenant(tenant_id: str) -> Iterator[None]:
    check_scope(tenant_id)
    if scoped_tenant() is None:
        with tenant_scope(tenant_id):
            yield
    else:
        yield


def _lock(cur: Any, identity: OrderIdentity) -> None:
    cur.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
        (f"order_attempts:{identity.tenant_id}:{identity.digest}",),
    )


def _current_approval(cur: Any, identity: OrderIdentity) -> ApprovalRecord | None:
    """The decision's current approval, read under its lock in this transaction.
    Takes the approval lock and then the order lock, always in that order."""
    approvals_pg._lock(cur, identity.tenant_id, identity.decision_id)
    _lock(cur, identity)
    chain, revs = approvals_pg._load(cur, identity.tenant_id, identity.decision_id)
    return current_of(chain, {v.epoch for v in revs})


def _question(cur: Any, tenant_id: str, question_id: str) -> QuestionRecord | None:
    try:
        qid = str(UUID(str(question_id).strip()))
    except ValueError:
        return None
    cur.execute("SELECT payload FROM questions WHERE tenant_id = %s AND id = %s", (tenant_id, qid))
    row = cur.fetchone()
    if row is None:
        return None
    q = QuestionRecord.model_validate(row[0])
    return q if str(q.id) == qid else None


def _columns_of(a: Attempt) -> tuple[Any, ...]:
    i = a.identity
    return (
        i.tenant_id, a.attempt_id, a.identity_digest, i.decision_id, a.authorization_epoch,
        i.project_id, i.generation, i.repo, i.order_id, i.order_revision, a.purpose,
        a.episode_digest, a.claim_epoch, a.attempt_number, a.claimed_at, a.lease_expires_at,
    )  # fmt: skip


def _norm(row: tuple[Any, ...]) -> tuple[Any, ...]:
    return tuple(str(v) if hasattr(v, "hex") else v for v in row)


def _load(cur: Any, identity: OrderIdentity) -> list[AttemptView]:
    cur.execute(
        f"SELECT {_ATTEMPT_COLS} FROM order_attempts "
        "WHERE tenant_id = %s AND identity_digest = %s ORDER BY claim_epoch",
        (identity.tenant_id, identity.digest),
    )
    attempts: list[Attempt] = []
    for row in cur.fetchall():
        a = Attempt.model_validate(row[-1])
        if _norm(row[:-1]) != _norm(_columns_of(a)) or a.identity != identity:
            raise ClaimError("a stored attempt's columns differ from its record")
        attempts.append(a)
    cur.execute(
        "SELECT r.tenant_id, r.attempt_id, r.kind, r.state, r.reason, r.at, r.evidence "
        "FROM order_attempt_receipts r JOIN order_attempts a "
        "ON a.tenant_id = r.tenant_id AND a.attempt_id = r.attempt_id "
        "WHERE a.tenant_id = %s AND a.identity_digest = %s",
        (identity.tenant_id, identity.digest),
    )
    receipts = [
        Receipt(
            tenant_id=r[0],
            attempt_id=r[1],
            kind=r[2],
            state=r[3],
            reason=r[4],
            at=r[5],
            evidence=r[6],
        )
        for r in cur.fetchall()
    ]
    return views(attempts, receipts)


def _insert_receipt(cur: Any, rec: Receipt) -> None:
    cur.execute(
        "INSERT INTO order_attempt_receipts (tenant_id, attempt_id, kind, state, reason, at, "
        "evidence) VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            rec.tenant_id,
            rec.attempt_id,
            rec.kind,
            rec.state,
            rec.reason,
            rec.at,
            Jsonb(rec.evidence),
        ),
    )


class PostgresClaimStore:
    def claim(
        self,
        identity: OrderIdentity,
        *,
        purpose: Purpose,
        now: datetime,
        lease: timedelta,
        episode: Episode | None = None,
        max_attempts: int = MAX_ATTEMPTS,
    ) -> ClaimResult:
        with _as_tenant(identity.tenant_id), connect() as conn, conn.cursor() as cur:
            approval = _current_approval(cur, identity)
            result, receipts, att = plan_claim(
                _load(cur, identity),
                identity,
                purpose=purpose,
                approval=approval,
                now=now,
                lease=lease,
                episode=episode,
                max_attempts=max_attempts,
            )
            for rec in receipts:
                _insert_receipt(cur, rec)
            if att is not None:
                cur.execute(
                    f"INSERT INTO order_attempts ({_ATTEMPT_COLS}) VALUES "
                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                    (*_columns_of(att), Jsonb(att.model_dump(mode="json"))),
                )
            conn.commit()
            return result

    def holds(self, attempt: Attempt, now: datetime) -> bool:
        with _as_tenant(attempt.tenant_id), connect() as conn, conn.cursor() as cur:
            approval = _current_approval(cur, attempt.identity)
            return holds(_load(cur, attempt.identity), attempt, approval, now)

    def _write(
        self,
        attempt: Attempt,
        plan: Callable[[list[AttemptView]], tuple[FinishResult, Receipt | None]],
    ) -> FinishResult:
        with _as_tenant(attempt.tenant_id), connect() as conn, conn.cursor() as cur:
            _lock(cur, attempt.identity)
            result, rec = plan(_load(cur, attempt.identity))
            if rec is not None:
                _insert_receipt(cur, rec)
                conn.commit()
            return result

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
        with _as_tenant(attempt.tenant_id), connect() as conn, conn.cursor() as cur:
            _lock(cur, attempt.identity)
            result, rec = plan_reopen(
                _load(cur, attempt.identity),
                attempt,
                question=_question(cur, attempt.tenant_id, question_id),
                reason=reason,
                now=now,
            )
            if rec is not None:
                _insert_receipt(cur, rec)
                conn.commit()
            return result

    def history(self, identity: OrderIdentity) -> list[AttemptView]:
        with _as_tenant(identity.tenant_id), connect(snapshot=True) as conn, conn.cursor() as cur:
            return _load(cur, identity)
