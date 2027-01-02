"""#534 r9: the Postgres decision store's guarded first-pass writes —
``settle_guarded`` and ``patch_extra`` — against a real Postgres, plus
the marked CAS's exact tenant binding. Needs
``MINIONS_TEST_DATABASE_URL`` (a scratch database); skipped otherwise.
The table is the production decisions shape (see
test_decision_settle_marked_postgres.py, #808 r2)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from uuid import uuid4

import pytest

from minions.db.connection import tenant_scope
from minions.models.decision import Decision, DecisionStatus, DecisionType

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
T = "11111111-1111-1111-1111-111111111111"
FOUNDER = "22042ccc-806e-4a95-97d8-cc3339d23023"
ATTEMPT_KEY = "dossier_merge_attempt"
ATTEMPT = {"effect": "merge_attempt", "pr_number": 7, "head_sha": "abc123"}

DDL = f"""
CREATE TABLE decisions (
    id UUID PRIMARY KEY, project TEXT NOT NULL, status TEXT NOT NULL, type TEXT NOT NULL,
    risk TEXT, created_at TIMESTAMPTZ NOT NULL, resolved_at TIMESTAMPTZ,
    sprint_number INT, structured_plan JSONB, payload JSONB NOT NULL,
    tenant_id UUID DEFAULT COALESCE(
        NULLIF(current_setting('app.tenant_id', true), '')::uuid, '{FOUNDER}'::uuid),
    writer_db TEXT, writer_fleet TEXT, writer_commit TEXT
);
ALTER TABLE decisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE decisions FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON decisions
    USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
                                tenant_id))
    WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid,
                                     tenant_id));
"""


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[object]:
    """A scratch schema of its own, used through the tenant app role
    inside a tenant scope, as HQ and the crons use it."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    assert TEST_DB is not None
    schema = "decisions_" + uuid4().hex
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute(DDL)
            conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
            conn.execute("GRANT SELECT, INSERT, UPDATE ON decisions TO minions_app")
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(TEST_DB, options=f"-c search_path={schema}")
            )
            monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
            from minions.approval.store_postgres import PostgresDecisionStore

            with tenant_scope(T):
                yield PostgresDecisionStore()
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def _decision() -> Decision:
    return Decision(
        id=uuid4(),
        project="demo",
        type=DecisionType.DOSSIER_MERGE,
        summary="Merge the dossier PR",
        rationale="r",
        diff_or_plan="plan",
        proposer_role="manager",
        proposer_agent_id="manager@demo",
        proposer_display_name="m",
        tenant_id=T,
    )


def test_settle_guarded_settles_only_at_the_origin(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _decision()
    s.save(d)  # type: ignore[attr-defined]
    done = s.settle_guarded(  # type: ignore[attr-defined]
        d.id,
        expect_tenant=T,
        origin_status=DecisionStatus.PENDING,
        target_status=DecisionStatus.TIMED_OUT,
        reason="the dossier PR was merged by hand",
    )
    assert done is not None and done.status is DecisionStatus.TIMED_OUT
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.TIMED_OUT
    assert got.resolved_reason == "the dossier PR was merged by hand"
    # A second settle from the same origin no longer applies.
    again = s.settle_guarded(  # type: ignore[attr-defined]
        d.id,
        expect_tenant=T,
        origin_status=DecisionStatus.PENDING,
        target_status=DecisionStatus.TIMED_OUT,
        reason="rewritten",
    )
    assert again is not None and again.resolved_reason == "the dossier PR was merged by hand"


def test_settle_guarded_preserves_a_terminal_owner_answer(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _decision()
    d.__pydantic_extra__ = {ATTEMPT_KEY: dict(ATTEMPT)}
    s.save(d)  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.APPROVED, reason="approved")  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.REJECTED, reason="owner declined")  # type: ignore[attr-defined]
    done = s.settle_guarded(  # type: ignore[attr-defined]
        d.id,
        expect_tenant=T,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged by hand",
        clear_keys=(ATTEMPT_KEY,),
    )
    assert done is not None and done.status is DecisionStatus.REJECTED
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.REJECTED and got.resolved_reason == "owner declined"
    assert (got.model_extra or {}).get(ATTEMPT_KEY) is None


def test_patch_extra_merges_onto_the_fresh_record(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _decision()
    s.save(d)  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.APPROVED, reason="approved")  # type: ignore[attr-defined]
    fresh = s.get(d.id)  # type: ignore[attr-defined]
    fresh.__pydantic_extra__ = {"later_receipt": {"via": "independent writer"}}
    s.save(fresh)  # type: ignore[attr-defined]
    patched = s.patch_extra(d.id, {ATTEMPT_KEY: dict(ATTEMPT)}, expect_tenant=T)  # type: ignore[attr-defined]
    assert patched is not None and patched.status is DecisionStatus.APPROVED
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert (got.model_extra or {}).get("later_receipt") == {"via": "independent writer"}
    assert (got.model_extra or {}).get(ATTEMPT_KEY) == ATTEMPT


def test_the_guarded_writes_bind_the_tenant_exactly(store: object) -> None:
    s = store  # type: ignore[assignment]
    d = _decision()
    s.save(d)  # type: ignore[attr-defined]
    # A caller naming no tenant does not bind a stamped record, and a
    # caller naming another tenant does not bind either.
    assert (
        s.patch_extra(d.id, {"x": 1}, expect_tenant=None)  # type: ignore[attr-defined]
        is None
    )
    assert (
        s.settle_guarded(  # type: ignore[attr-defined]
            d.id,
            expect_tenant=None,
            origin_status=DecisionStatus.PENDING,
            target_status=DecisionStatus.TIMED_OUT,
        )
        is None
    )
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.PENDING
    assert (got.model_extra or {}).get("x") is None


def test_patch_extra_expectations_make_a_conditional_claim(store: object) -> None:
    """#534 r10: the pre-send claim as a CAS on real Postgres — the
    expectations are checked against the row read FOR UPDATE in the
    same transaction as the patch, so a claim that loses its race
    to a terminal owner answer refuses with nothing written."""
    s = store  # type: ignore[assignment]
    d = _decision()
    d.__pydantic_extra__ = {"bound_key": "draft-1"}
    s.save(d)  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.APPROVED, reason="approved")  # type: ignore[attr-defined]
    claim = {ATTEMPT_KEY: {"effect": "merge_attempt", "pr_number": 7, "state": "intent"}}
    got = s.patch_extra(  # type: ignore[attr-defined]
        d.id,
        claim,
        expect_tenant=T,
        expect_status=DecisionStatus.APPROVED,
        expect_project="demo",
        expect_extra={"bound_key": "draft-1"},
        expect_absent=(ATTEMPT_KEY,),
    )
    assert got is not None and got.status is DecisionStatus.APPROVED
    # A second claim while the attempt stands refuses.
    assert (
        s.patch_extra(  # type: ignore[attr-defined]
            d.id,
            {ATTEMPT_KEY: {"pr_number": 8}},
            expect_tenant=T,
            expect_status=DecisionStatus.APPROVED,
            expect_absent=(ATTEMPT_KEY,),
        )
        is None
    )
    # A terminal owner answer refuses the claim and is preserved.
    s.update_status(d.id, DecisionStatus.REJECTED, reason="owner withdrew")  # type: ignore[attr-defined]
    assert (
        s.patch_extra(  # type: ignore[attr-defined]
            d.id,
            {"other": 1},
            expect_tenant=T,
            expect_status=DecisionStatus.APPROVED,
        )
        is None
    )
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.REJECTED
    assert got.resolved_reason == "owner withdrew"
    assert (got.model_extra or {}).get("other") is None
    assert (got.model_extra or {}).get(ATTEMPT_KEY) == claim[ATTEMPT_KEY]


def test_patch_extra_binds_the_pr_url_and_attempt_cas_on_postgres(store: object) -> None:
    """#534 r11, on real Postgres: the claim binds the record's PR
    URL exactly (absent-vs-present included), and the guarded
    settles refuse outright when the companion attempt they would
    clear has been replaced — the checks ride the same FOR UPDATE
    read as the write, so no race fits between them."""
    s = store  # type: ignore[assignment]
    d = _decision()
    d.pr_url = "https://github.test/pr/7"
    s.save(d)  # type: ignore[attr-defined]
    assert (
        s.patch_extra(d.id, {"x": 1}, expect_tenant=T, expect_pr_url=None)  # type: ignore[attr-defined]
        is None
    )
    assert (
        s.patch_extra(d.id, {"x": 1}, expect_tenant=T, expect_pr_url="https://github.test/pr/7")  # type: ignore[attr-defined]
        is not None
    )
    legacy = _decision()
    s.save(legacy)  # type: ignore[attr-defined]
    assert (
        s.patch_extra(legacy.id, {"x": 1}, expect_tenant=T, expect_pr_url=None)  # type: ignore[attr-defined]
        is not None
    )
    mine = {"attempt_id": "mine", "state": "confirmed"}
    replacement = {"attempt_id": "replacement", "state": "intent"}
    d2 = _decision()
    d2.__pydantic_extra__ = {ATTEMPT_KEY: dict(replacement)}
    s.save(d2)  # type: ignore[attr-defined]
    s.update_status(d2.id, DecisionStatus.APPROVED, reason="approved")  # type: ignore[attr-defined]
    assert (
        s.settle_guarded(  # type: ignore[attr-defined]
            d2.id,
            expect_tenant=T,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            clear_keys=(ATTEMPT_KEY,),
            expect_extra={ATTEMPT_KEY: mine},
        )
        is None
    )
    got = s.get(d2.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.APPROVED
    assert (got.model_extra or {}).get(ATTEMPT_KEY) == replacement
    done = s.settle_guarded(  # type: ignore[attr-defined]
        d2.id,
        expect_tenant=T,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
        clear_keys=(ATTEMPT_KEY,),
        expect_extra={ATTEMPT_KEY: replacement},
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
    got = s.get(d2.id)  # type: ignore[attr-defined]
    assert (got.model_extra or {}).get(ATTEMPT_KEY) is None


def test_settle_guarded_binds_the_pr_url_exactly_on_postgres(store: object) -> None:
    """#534 r12: the Postgres settle_guarded binds the record's PR
    URL as a field, exactly as the file store — a mismatch (a wrong
    URL, or None against a present one) refuses the whole write in
    the same FOR UPDATE step; the exact URL settles."""
    s = store  # type: ignore[assignment]
    d = _decision()
    d.pr_url = "https://github.test/pr/7"
    s.save(d)  # type: ignore[attr-defined]
    s.update_status(d.id, DecisionStatus.APPROVED, reason="approved")  # type: ignore[attr-defined]
    assert (
        s.settle_guarded(  # type: ignore[attr-defined]
            d.id,
            expect_tenant=T,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            expect_pr_url="https://github.test/pr/8",
        )
        is None
    )
    assert (
        s.settle_guarded(  # type: ignore[attr-defined]
            d.id,
            expect_tenant=T,
            origin_status=DecisionStatus.APPROVED,
            target_status=DecisionStatus.EXECUTED,
            reason="merged",
            expect_pr_url=None,
        )
        is None
    )
    got = s.get(d.id)  # type: ignore[attr-defined]
    assert got.status is DecisionStatus.APPROVED
    done = s.settle_guarded(  # type: ignore[attr-defined]
        d.id,
        expect_tenant=T,
        origin_status=DecisionStatus.APPROVED,
        target_status=DecisionStatus.EXECUTED,
        reason="merged",
        expect_pr_url="https://github.test/pr/7",
    )
    assert done is not None and done.status is DecisionStatus.EXECUTED
