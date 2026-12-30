"""Native PostgreSQL integration for the dark T-2 order claim store.

No production database is resolved: supply MINIONS_TEST_DATABASE_URL
explicitly for a disposable scratch server with rights to create a temporary
schema and role. Migrations 0073 (approvals) and 0075 (claims) run on a fresh
schema, twice each (idempotent).
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from minions.db.connection import tenant_scope
from minions.models.question import QuestionRecord, QuestionStatus
from minions.orders.approval_store import ApprovalRecord, Revocation, TenantScopeError
from minions.orders.approval_store_postgres import PostgresApprovalStore
from minions.orders.claim_store_postgres import PostgresClaimStore
from minions.orders.claims import ClaimError, Episode, ReceiptConflictError, blocks_order_attempt
from tests.test_order_approvals import NOW, OTHER, T, plan, scope

PG = os.getenv("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = [
    next(Path("src/minions/db/migrations").glob("*_order_plan_approvals.sql")),
    next(Path("src/minions/db/migrations").glob("*_order_claims.sql")),
]
pytestmark = pytest.mark.skipif(not PG, reason="requires disposable MINIONS_TEST_DATABASE_URL")
PR = "https://github.com/acme/tally/pull/7"
LEASE = timedelta(minutes=30)
D = scope().decision_id


@pytest.fixture
def pg(monkeypatch):  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "claims_" + uuid4().hex
    assert PG
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
            conn.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO minions_app"
            )
            for m in MIGRATIONS:
                conn.execute(m.read_text())
                conn.execute(m.read_text())  # idempotent
            # The owner's questions a reopening reads (a stand-in for the real table).
            conn.execute(
                "CREATE TABLE questions (tenant_id UUID NOT NULL, id UUID PRIMARY KEY, "
                "payload JSONB NOT NULL)"
            )
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(PG, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            with tenant_scope(T):
                approval, _ = PostgresApprovalStore().record(
                    scope(), plan(), war_room_id=None, approval_event_id=str(uuid4()),
                    approved_at=NOW - timedelta(hours=1), approved_by="owner",
                )  # fmt: skip
            yield conn, PostgresClaimStore(), approval
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def claim(
    st: PostgresClaimStore, a: ApprovalRecord | None, *, at: timedelta = timedelta(0), **kw: Any
):  # type: ignore[no-untyped-def]
    assert a is not None or "ident" in kw
    ident = kw.pop("ident", None) or a.orders[0]  # type: ignore[union-attr]
    # The store reads the current approval itself (#809 r2); ``a`` only names the order.
    return st.claim(
        ident,
        now=NOW + at,
        lease=LEASE,
        purpose=kw.pop("purpose", "initial_open"),
        **kw,
    )


def test_native_concurrent_visits_pay_once(pg) -> None:  # type: ignore[no-untyped-def]
    conn, store, a = pg
    paid: list[str] = []

    def visit(_: int) -> str:
        with tenant_scope(T):
            r = claim(store, a)
            if r.attempt is not None and store.holds(r.attempt, NOW):
                paid.append(r.attempt.attempt_id)
            return r.decision.result

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(visit, range(8)))
    assert results.count("claim") == 1 and results.count("duplicate") == 7 and len(paid) == 1
    assert conn.execute("SELECT count(*) FROM order_attempts").fetchone() == (1,)


def file_answer(conn: Any, att: Any, *, asked: timedelta, answered: timedelta) -> str:
    q = QuestionRecord(
        project="tally", asker_role="engineer", asker_agent_id="engineer@tally",
        target_role="operator", question="Which way?", related_decision_id=att.identity.decision_id,
        blocks=blocks_order_attempt(att.attempt_id), status=QuestionStatus.ANSWERED,
        answer="Yes, retry.", answered_by="operator", answered_at=NOW + answered,
        created_at=NOW + asked,
    )  # fmt: skip
    conn.execute(
        "INSERT INTO questions VALUES (%s, %s, %s)",
        (att.tenant_id, str(q.id), Jsonb(q.model_dump(mode="json"))),
    )
    return str(q.id)


def test_native_lapse_reconcile_retry_budget_and_reopen(pg) -> None:  # type: ignore[no-untyped-def]
    conn, store, a = pg
    late = LEASE + timedelta(minutes=1)
    with tenant_scope(T):
        att = claim(store, a).attempt
        r = claim(store, a, at=late)
        assert (r.decision.result, r.recorded_uncertain) == ("reconcile", (att.attempt_id,))
        assert (
            store.finish(att, "pr_opened", reason="opened", now=NOW + late, evidence={"pr_url": PR})
            == "reconciled"
        )
        assert (
            store.finish(att, "pr_opened", reason="opened", now=NOW + late, evidence={"pr_url": PR})
            == "duplicate"
        )
        with pytest.raises(ReceiptConflictError):
            store.finish(att, "retryable", reason="x", now=NOW + late)
        assert claim(store, a, at=late).decision.reason == "pr_opened"
        # A repair episode follows under the same one-claim rule.
        ep = Episode(pr_url=PR, head_sha="a" * 40, ruling_id="review-1")
        rep = claim(store, a, at=late, purpose="repair", episode=ep).attempt
        assert rep is not None and claim(store, a, at=late).decision.reason == "claimed"
        # Another order of the same plan has its own claim and budget.
        other = a.orders[1]
        t = timedelta(0)
        last = None
        for _ in range(3):
            o = claim(store, a, ident=other, at=t).attempt
            store.finish(o, "retryable", reason="no allowed file changes", now=NOW + t)
            last, t = o, t + timedelta(hours=5)
        assert claim(store, a, ident=other, at=t).decision.reason == "retry_budget"
        with pytest.raises(ClaimError):
            store.reopen(last, question_id=str(uuid4()), reason="owner answered", now=NOW + t)
        qid = file_answer(conn, last, asked=t - timedelta(hours=1), answered=t)
        # #809 r4: an answer's words never reopen it; the budget stays spent.
        with pytest.raises(ClaimError, match="typed retry release"):
            store.reopen(last, question_id=qid, reason="owner answered", now=NOW + t)
        assert claim(store, a, ident=other, at=t).decision.reason == "retry_budget"
    with tenant_scope(OTHER), pytest.raises(TenantScopeError):
        store.history(a.orders[0])


def test_native_revocation_and_reapproval_hold_nothing(pg) -> None:  # type: ignore[no-untyped-def]
    _, store, a = pg
    approvals = PostgresApprovalStore()
    with tenant_scope(T):
        att = claim(store, a).attempt
        assert store.holds(att, NOW)
        approvals.revoke(D, Revocation(tenant_id=T, epoch=a.epoch, revoked_at=NOW - timedelta(minutes=30),
                                       revoked_by="owner", reason="replan"))  # fmt: skip
        # The caller's copy of the old approval is no argument: the store reads none current.
        assert approvals.current(T, D) is None and not store.holds(att, NOW)
        assert claim(store, None, ident=a.orders[1]).decision.result == "refused"
        # A later approval authorizes new claims, never the old attempt.
        b, _ = approvals.record(scope(), plan(), war_room_id=None, approval_event_id=str(uuid4()),
                                approved_at=NOW, approved_by="owner")  # fmt: skip
        assert not store.holds(att, NOW + timedelta(minutes=1))
        assert claim(store, b, ident=b.orders[1], at=timedelta(minutes=1)).attempt is not None


def test_native_schema_backstops_and_rls(pg) -> None:  # type: ignore[no-untyped-def]
    import psycopg
    from psycopg.types.json import Jsonb

    conn, store, a = pg
    with tenant_scope(T):
        att = claim(store, a).attempt
        store.finish(att, "retryable", reason="empty", now=NOW + timedelta(minutes=1))
    rec = att.model_dump(mode="json")

    def as_app(sql: str, params: tuple[Any, ...] = (), tenant: str = T) -> None:
        with conn.transaction():
            conn.execute("SET LOCAL ROLE minions_app")
            conn.execute("SELECT set_config('app.tenant_id', %s, true)", (tenant,))
            conn.execute(sql, params)

    cols = (
        "tenant_id, attempt_id, identity_digest, decision_id, authorization_epoch, project_id, "
        "generation, repo, order_id, order_revision, purpose, episode_digest, claim_epoch, "
        "attempt_number, claimed_at, lease_expires_at, record"
    )
    i = att.identity

    def row(**over: Any) -> tuple[Any, ...]:
        r = dict(rec, **over.pop("record", {}))
        v: dict[str, Any] = {
            "tenant_id": i.tenant_id, "attempt_id": r["attempt_id"], "identity_digest": att.identity_digest,
            "decision_id": i.decision_id, "authorization_epoch": att.authorization_epoch,
            "project_id": i.project_id, "generation": i.generation, "repo": i.repo,
            "order_id": i.order_id, "order_revision": i.order_revision, "purpose": "initial_open",
            "episode_digest": None, "claim_epoch": r["claim_epoch"], "attempt_number": r["attempt_number"],
            "claimed_at": att.claimed_at, "lease_expires_at": att.lease_expires_at,
        }  # fmt: skip
        v.update(over)
        return (*v.values(), Jsonb(r))

    ins = f"INSERT INTO order_attempts ({cols}) VALUES ({', '.join(['%s'] * 17)})"
    new_id = str(uuid4())
    # The same claim epoch twice, a gap in epochs, an unknown authorization.
    for bad in (
        row(attempt_id=new_id, record={"attempt_id": new_id}),
        row(attempt_id=new_id, claim_epoch=3, record={"attempt_id": new_id, "claim_epoch": 3}),
        row(attempt_id=new_id, claim_epoch=2, authorization_epoch=str(uuid4()),
            record={"attempt_id": new_id, "claim_epoch": 2}),
    ):  # fmt: skip
        with pytest.raises(psycopg.Error):
            as_app(ins, bad)
    # Receipts: twice of one kind, reconciling a non-uncertain outcome,
    # reopening a non-hold that is not spent is the store's to refuse but a
    # bare outcome, before its claim, or of the wrong purpose, is the schema's.
    rins = (
        "INSERT INTO order_attempt_receipts (tenant_id, attempt_id, kind, state, reason, at, "
        "evidence) VALUES (%s, %s, %s, %s, %s, %s, %s)"
    )
    for kind, state, at, ev in (
        ("outcome", "machinery", NOW + timedelta(minutes=2), {}),
        ("reconciled", "pr_opened", NOW + timedelta(minutes=2), {"pr_url": PR}),
        ("outcome", "repaired", NOW + timedelta(minutes=2), {}),
        # #809 r2: a reopening dated before its hold (the outcome at +1m).
        ("reopened", "reopened", NOW + timedelta(seconds=30), {"question_id": "q"}),
    ):
        with pytest.raises(psycopg.Error, match="predate|only|fit|duplicate"):
            as_app(rins, (T, att.attempt_id, kind, state, "x", at, Jsonb(ev)))
    # #809 r2: a claim before its approval, or before the order's history; a
    # foreign PR; a repair naming another PR; a lapse before the lease ran out;
    # a reconciliation before its outcome.
    second = str(uuid4())
    for bad in (
        row(attempt_id=second, claim_epoch=2, claimed_at=NOW - timedelta(hours=2),
            lease_expires_at=NOW - timedelta(hours=1, minutes=30),
            record={"attempt_id": second, "claim_epoch": 2, "claimed_at": (NOW - timedelta(hours=2)).isoformat(),
                    "lease_expires_at": (NOW - timedelta(hours=1, minutes=30)).isoformat()}),
        row(attempt_id=second, claim_epoch=2, claimed_at=NOW + timedelta(seconds=30),
            lease_expires_at=NOW + timedelta(minutes=30),
            record={"attempt_id": second, "claim_epoch": 2,
                    "claimed_at": (NOW + timedelta(seconds=30)).isoformat(),
                    "lease_expires_at": (NOW + timedelta(minutes=30)).isoformat()}),
    ):  # fmt: skip
        with pytest.raises(psycopg.Error, match="predate"):
            as_app(ins, bad)
    with tenant_scope(T):
        b = claim(store, a, ident=a.orders[1], at=timedelta(minutes=5)).attempt
        ep = Episode(pr_url=PR, head_sha="a" * 40, ruling_id="r")
    for kind, state, at, ev, att_id, why in (
        ("outcome", "pr_opened", NOW + timedelta(minutes=6),
         {"pr_url": "https://github.com/other/foreign/pull/7"}, b.attempt_id, "own repository"),
        ("outcome", "uncertain", NOW + timedelta(minutes=6), {}, b.attempt_id, "lapsed only after"),
    ):  # fmt: skip
        with pytest.raises(psycopg.Error, match=why):
            as_app(rins, (T, att_id, kind, state, "lease_expired", at, Jsonb(ev)))
    assert ep.digest
    # Append-only for the app role; another tenant sees nothing.
    for sql in (
        "UPDATE order_attempts SET attempt_number = 9",
        "DELETE FROM order_attempt_receipts",
    ):
        with pytest.raises(psycopg.Error):
            as_app(sql)
    with conn.transaction():
        conn.execute("SET LOCAL ROLE minions_app")
        conn.execute("SELECT set_config('app.tenant_id', %s, true)", (OTHER,))
        assert conn.execute("SELECT count(*) FROM order_attempts").fetchone() == (0,)
        conn.execute("SELECT set_config('app.tenant_id', '', true)")
        assert conn.execute("SELECT count(*) FROM order_attempt_receipts").fetchone() == (0,)
