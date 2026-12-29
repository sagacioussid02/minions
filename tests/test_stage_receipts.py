"""#751 T-1b: the additive, append-only, typed order stage receipts."""

from __future__ import annotations

import contextlib
import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from minions.db.connection import tenant_scope
from minions.stage_receipts.model import KINDS, RULES, SOURCES, StageReceipt
from minions.stage_receipts.record import record
from minions.stage_receipts.store import StageReceiptStore, TenantScopeError

T, T2 = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
P = "go-tally"
PID = "dddddddd-0000-0000-0000-0000000000aa"
PID2 = "dddddddd-0000-0000-0000-0000000000bb"
D = "aaaaaaaa-0000-0000-0000-00000000000d"
ORD = "bbbbbbbb-0000-0000-0000-00000000000e"
REPO = "acme/go-tally"
HEAD, MERGE = "a" * 40, "b" * 40
AT = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
JOB = "cccccccc-0000-0000-0000-00000000000f"
MIGRATION = Path(__file__).resolve().parents[1] / (
    "src/minions/db/migrations/0070_order_stage_receipts.sql"
)
PG = os.environ.get("MINIONS_TEST_DATABASE_URL")

#: One valid receipt of every kind.
VALID: dict[str, dict[str, Any]] = {
    "approved": {"source": "approval", "status": "approved", "reference": f"decision:{D}"},
    "claimed": {
        "source": "job_table", "status": "claimed", "attempt_id": "a1",
        "reference": f"job:{JOB}",
    },
    "attempt_started": {
        "source": "engineer_run", "status": "started", "attempt_id": "a1",
        "reference": "attempt:a1",
    },
    "attempt_finished": {
        "source": "engineer_run", "status": "retryable", "attempt_id": "a1",
        "reference": "attempt:a1",
    },
    "pr_opened": {
        "source": "github", "status": "opened", "pr_number": 7, "attempt_id": "a1",
        "head_sha": HEAD, "reference": f"{REPO}#7",
    },
    "review_ready": {
        "source": "github", "status": "ready", "pr_number": 7,
        "head_sha": HEAD, "reference": f"{REPO}#7",
    },
    "merged": {
        "source": "github", "status": "merged", "pr_number": 7,
        "head_sha": HEAD, "merge_sha": MERGE, "reference": f"{REPO}#7",
    },
    "deployed": {
        "source": "provider", "status": "success", "merge_sha": MERGE,
        "environment": "production", "reference": "deploy:dpl_123",
    },
}  # fmt: skip


def fields(kind: str = "merged", **kw: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "tenant_id": T, "project_id": PID, "project": P, "generation": 1, "repo": REPO,
        "decision_id": D, "approved_revision": "v1", "order_id": ORD, "order_revision": "r1",
        "kind": kind,
        "source_time": AT, "observed_at": AT + timedelta(hours=1), **VALID[kind],
    }  # fmt: skip
    base.update(kw)
    return base


def receipt(kind: str = "merged", **kw: Any) -> StageReceipt:
    return StageReceipt(**fields(kind, **kw))


def store_at(tmp_path: Path) -> StageReceiptStore:
    return StageReceiptStore(tmp_path / "r.json")


# ---- typed evidence ---------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
def test_every_kind_has_a_valid_shape(kind: str) -> None:
    assert receipt(kind).kind == kind


@pytest.mark.parametrize(
    ("kind", "bad"),
    [
        # A merge that names nothing, or comes from anywhere but GitHub.
        ("merged", {"source": "approval"}),
        ("merged", {"pr_number": None, "reference": "x"}),
        ("merged", {"merge_sha": None}),
        ("merged", {"head_sha": None}),
        ("merged", {"status": "maybe merged"}),
        ("merged", {"merge_sha": "abc123"}),  # a short or partial SHA
        ("merged", {"merge_sha": "B" * 40}),
        ("merged", {"reference": "acme/go-tally#8"}),  # a reference for another PR
        ("merged", {"reference": "merged it, see https://example.test"}),
        ("merged", {"repo": "not a repo"}),
        ("pr_opened", {"head_sha": None}),
        ("pr_opened", {"attempt_id": None}),  # the attempt that opened it
        ("review_ready", {"status": "approved"}),
        # A release that names no environment or commit.
        ("deployed", {"environment": None}),
        ("deployed", {"merge_sha": None}),
        ("deployed", {"status": "succeeded!"}),
        ("deployed", {"reference": "deploy:"}),
        ("deployed", {"environment": "Prod uction"}),
        # Attempts and claims need their exact attempt.
        ("claimed", {"attempt_id": None}),
        ("claimed", {"reference": "job:not-a-uuid"}),
        ("attempt_started", {"reference": "attempt:a2"}),
        ("attempt_finished", {"status": "delivered"}),
        ("approved", {"reference": "decision:other"}),
        ("approved", {"source": "github"}),
    ],
)
def test_a_receipt_cannot_claim_what_it_cannot_name(kind: str, bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        receipt(kind, **bad)


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "missing",
    ["project_id", "generation", "repo", "approved_revision", "order_revision"],
)
def test_a_receipt_without_its_whole_canonical_scope_is_refused(
    tmp_path: Path, kind: str, missing: str
) -> None:
    """Partial or legacy evidence gets no receipt; nothing is filled in."""
    store = store_at(tmp_path)
    assert record(store, **fields(kind, **{missing: None})) == "rejected"
    assert store.for_decisions(T, PID, [D]) == []


def test_the_display_name_is_a_label_not_the_identity(tmp_path: Path) -> None:
    """A rename keeps the project's canonical id, so it is the same event (and
    differing facts conflict); a re-enrolled project with a new id is its own
    chain."""
    store = store_at(tmp_path)
    assert store.put(receipt()) == "written"
    assert store.put(receipt(project="go-tally-renamed")) == "conflict"
    assert store.put(receipt(project_id=PID2)) == "written"
    assert len(store.for_decisions(T, PID, [D])) == 1


@pytest.mark.parametrize("status", ["failure", "cancelled", "pending"])
def test_a_failed_or_pending_deploy_is_typed_without_inventing_fields(status: str) -> None:
    assert receipt("deployed", status=status).status == status


@pytest.mark.parametrize(
    "bad",
    [
        {"source_time": datetime(2026, 12, 28, 12, 0)},  # naive: never guessed
        {"observed_at": datetime(2026, 12, 28, 13, 0)},
        {"source_time": None},
        {"source_time": AT + timedelta(hours=2)},  # happened after it was seen
        {"source": "observed"},
        {"kind": "opened_maybe"},
        {"order_id": ""},
        {"order_id": "two words"},
        {"tenant_id": "not-a-uuid"},
        {"project": " go-tally"},
        {"pr_number": 0},
        {"generation": 0},
        {"project_id": "go-tally"},
        {"extra_field": 1},
    ],
)
def test_an_invalid_receipt_is_refused(bad: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        StageReceipt(**{**fields(), **bad})


def test_a_small_clock_skew_is_allowed() -> None:
    assert receipt(source_time=AT + timedelta(hours=1, minutes=4)).kind == "merged"


def test_the_kinds_sources_and_statuses_match_the_migration() -> None:
    sql = MIGRATION.read_text()
    for k in KINDS:
        assert f"'{k}'" in sql
    for s in SOURCES:
        assert f"'{s}'" in sql
    for rule in RULES.values():
        for status in rule.statuses:
            assert f"'{status}'" in sql
    assert "'observed'" not in sql


# ---- identity -----------------------------------------------------------------------


def test_observing_the_same_event_again_is_the_same_receipt() -> None:
    a = receipt()
    assert a.id == receipt(observed_at=AT + timedelta(days=2)).id


def test_ids_are_one_spelling() -> None:
    a = receipt()
    b = receipt(tenant_id=T.upper(), decision_id=D.upper(), order_id="{" + ORD + "}")
    assert (b.tenant_id, b.decision_id, b.order_id) == (T, D, ORD)
    assert a.id == b.id
    same_instant = AT.astimezone(timezone(timedelta(hours=-7)))
    assert receipt(source_time=same_instant).id == a.id


@pytest.mark.parametrize(
    "change",
    [
        {"status": "failure"},
        {"source_time": AT + timedelta(minutes=1)},
        {"attempt_id": "a2", "reference": "attempt:a2"},  # a second attempt, same time
        {"generation": 2},
        {"approved_revision": "v2"},
        {"order_revision": "r2"},
        {"order_id": "o2"},  # one PR shared by two orders: each gets its own
        {"decision_id": "d2", "reference": "decision:d2"},
        {"project_id": PID2},
        {"repo": "acme/next", "reference": "acme/next#7"},
        {"tenant_id": T2},
    ],
)
def test_a_new_scope_attempt_status_or_retry_is_kept_as_its_own_receipt(
    tmp_path: Path, change: dict[str, Any]
) -> None:
    kind = "approved" if "decision_id" in change else (
        "attempt_finished" if "attempt_id" in change else (
            "deployed" if "status" in change else "merged"))  # fmt: skip
    store = store_at(tmp_path)
    a, b = receipt(kind), receipt(kind, **change)
    assert store.put(a) == "written" and store.put(b) == "written"
    stored = [
        r
        for t, p, d in {
            (a.tenant_id, a.project_id, a.decision_id),
            (b.tenant_id, b.project_id, b.decision_id),
        }
        for r in store.for_decisions(t, p, [d])
    ]
    assert {r.id for r in stored} == {a.id, b.id}


def test_the_same_identity_with_other_facts_is_a_conflict_and_the_first_stands(
    tmp_path: Path,
) -> None:
    store = store_at(tmp_path)
    first = receipt()
    assert store.put(first) == "written"
    assert store.put(receipt(observed_at=AT + timedelta(days=3))) == "duplicate"
    assert store.put(receipt(merge_sha="c" * 40)) == "conflict"
    assert store.put(receipt(head_sha="d" * 40)) == "conflict"
    assert store.for_decisions(T, PID, [D]) == [first]


# ---- the JSON store -----------------------------------------------------------------


def test_reads_are_scoped_and_in_source_time_order(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    store.put(receipt())
    store.put(receipt("pr_opened", source_time=AT - timedelta(hours=2)))
    store.put(receipt(tenant_id=T2))
    store.put(receipt(project_id=PID2))
    got = store.for_decisions(T.upper(), PID.upper(), [D.upper()])
    assert [r.kind for r in got] == ["pr_opened", "merged"]
    assert store.for_decisions(T, PID, []) == []


def test_a_tenant_scope_reads_and_writes_only_its_own_tenant(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    store.put(receipt(tenant_id=T2))
    with tenant_scope(T):
        assert store.for_decisions(T2, PID, [D]) == []
        with pytest.raises(TenantScopeError):
            store.put(receipt(tenant_id=T2, status="merged", merge_sha="c" * 40))
        assert record(store, **fields(tenant_id=T2, source_time=AT - timedelta(1))) == "failed"
        assert store.put(receipt()) == "written"
    assert len(store.for_decisions(T2, PID, [D])) == 1


def test_a_scope_in_another_spelling_is_the_same_tenant(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    with tenant_scope(T.upper()):
        assert store.put(receipt()) == "written"
        assert len(store.for_decisions(T, PID, [D])) == 1


def test_two_store_instances_never_lose_each_others_appends(tmp_path: Path) -> None:
    """The factory hands out a new instance each time: appends from two of
    them, interleaved across threads, all survive."""
    a, b = store_at(tmp_path), store_at(tmp_path)
    start = threading.Barrier(2)
    results: list[str] = []

    def write(store: StageReceiptStore, prefix: str) -> None:
        start.wait()
        for i in range(25):
            results.append(store.put(receipt(order_id=f"{prefix}{i}")))

    threads = [threading.Thread(target=write, args=(s, p)) for s, p in ((a, "a"), (b, "b"))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("written") == 50
    assert len(store_at(tmp_path).for_decisions(T, PID, [D])) == 50
    assert a.put(receipt(order_id="a0")) == "duplicate"


# ---- the producer's one entry point --------------------------------------------------


def test_record_never_raises_and_says_what_happened(tmp_path: Path) -> None:
    store = store_at(tmp_path)
    assert record(store, **fields()) == "written"
    assert record(store, **fields()) == "duplicate"
    assert record(store, **fields(merge_sha="c" * 40)) == "conflict"
    assert record(store, **fields(source="approval")) == "rejected"
    assert record(store, **fields(unknown=1)) == "rejected"

    class Down:
        def put(self, r: StageReceipt) -> str:
            raise ConnectionError("database unreachable")

        def for_decisions(self, *a: Any) -> list[StageReceipt]:
            return []

    assert record(Down(), **fields()) == "failed"  # type: ignore[arg-type]

    def broken_factory() -> Any:
        raise RuntimeError("no database URL")

    assert record(broken_factory, **fields()) == "failed"


def test_the_factory_uses_json_when_asked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from minions.stage_receipts.store_factory import make_stage_receipt_store

    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    assert isinstance(make_stage_receipt_store(tmp_path / "x.json"), StageReceiptStore)


# ---- Postgres ----------------------------------------------------------------------------

_PRIVS = (
    "SELECT privilege_type FROM information_schema.role_table_grants "
    "WHERE grantee = 'minions_app' AND table_schema = %s "
    "AND table_name = 'order_stage_receipts' ORDER BY 1"
)


@pytest.mark.skipif(not PG, reason="needs MINIONS_TEST_DATABASE_URL")
def test_postgres_keeps_the_same_rules_under_rls_and_the_real_default_grants(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The schema first gets 0028's default privileges (UPDATE and DELETE on
    every new table for minions_app), then the real migration runs twice.
    The app role can then append and read its own tenant only, and can never
    update, delete or truncate a receipt; the typed checks hold in SQL too."""
    import psycopg

    from minions.db.connection import connect
    from minions.stage_receipts.store_postgres import PostgresStageReceiptStore

    assert PG is not None
    schema = f"osr_{uuid4().hex[:8]}"
    with psycopg.connect(PG, autocommit=True) as conn:
        conn.execute(
            "DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'minions_app') "
            "THEN CREATE ROLE minions_app NOLOGIN NOBYPASSRLS; END IF; END $$"
        )
        conn.execute(f"CREATE SCHEMA {schema}")
        conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO minions_app")
        # 0028's default privileges, for this schema.
        conn.execute(
            f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO minions_app"
        )
        conn.execute(f"SET search_path TO {schema}")
        conn.execute(MIGRATION.read_text())
        after_first = [r[0] for r in conn.execute(_PRIVS, (schema,)).fetchall()]
        conn.execute(MIGRATION.read_text())  # idempotent
        after_second = [r[0] for r in conn.execute(_PRIVS, (schema,)).fetchall()]
        # The SQL checks refuse an untyped merge even from the owner role, and
        # a receipt without its canonical scope.
        full = (
            "INSERT INTO order_stage_receipts (id, tenant_id, project_id, project, "
            "generation, decision_id, approved_revision, order_id, order_revision, repo, "
            "kind, status, source_time, observed_at, source, reference, idempotency_key) "
            "VALUES (gen_random_uuid(), %s, %s, 'p', %s, 'd', 'v1', 'o', 'r1', %s, 'merged', "
            "'merged', now(), now(), 'approval', 'x', 'k')"
        )
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(full, (T, PID, 1, REPO))
        with pytest.raises(psycopg.errors.NotNullViolation):
            conn.execute(full, (T, PID, None, REPO))
    assert after_first == after_second == ["INSERT", "SELECT"]

    url = PG + ("&" if "?" in PG else "?") + f"options=-csearch_path%3D{schema}"
    monkeypatch.setenv("MINIONS_DATABASE_URL", url)
    monkeypatch.delenv("MINIONS_DB_APP_ROLE", raising=False)
    import minions.stage_receipts.store_postgres as sp

    seen: list[tuple[str, str | None]] = []
    real_connect = sp.connect

    @contextlib.contextmanager
    def watching_connect() -> Iterator[Any]:
        with real_connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_user, current_setting('app.tenant_id', true)")
                seen.append(cur.fetchone())
            yield conn

    monkeypatch.setattr(sp, "connect", watching_connect)
    store = PostgresStageReceiptStore()
    try:
        first = receipt()
        assert store.put(first) == "written"
        assert store.put(receipt(observed_at=AT + timedelta(days=1))) == "duplicate"
        assert store.put(receipt(merge_sha="c" * 40)) == "conflict"
        assert store.put(receipt(tenant_id=T2)) == "written"
        assert store.put(receipt(generation=2)) == "written"
        got = store.for_decisions(T.upper(), PID.upper(), [D.upper()])
        assert {r.generation for r in got} == {1, 2}
        assert next(r for r in got if r.generation == 1) == first
        # With no ambient scope, every call still ran as the app role with
        # its own tenant set (never the BYPASSRLS login role).
        assert seen and all(role == "minions_app" for role, _ in seen)
        assert {g for _, g in seen} == {T, T2}

        with tenant_scope(T.upper()):  # the same tenant, another spelling
            assert store.put(receipt(order_id="o10")) == "written"
            assert any(r.order_id == "o10" for r in store.for_decisions(T, PID, [D]))
        with tenant_scope(T):
            assert store.for_decisions(T2, PID, [D]) == []
            assert store.put(receipt(status="merged", order_id="o9")) == "written"
            with pytest.raises(TenantScopeError):
                store.put(receipt(tenant_id=T2, order_id="o8"))
            for sql in (
                "UPDATE order_stage_receipts SET status = 'merged'",
                "DELETE FROM order_stage_receipts",
                "TRUNCATE order_stage_receipts",
            ):
                with (
                    pytest.raises(psycopg.errors.InsufficientPrivilege),
                    connect() as conn,
                    conn.cursor() as cur,
                ):
                    cur.execute(sql)
            # RLS refuses another tenant's row even past the store's own check.
            other = receipt(tenant_id=T2, order_id="o7")
            with (
                pytest.raises(psycopg.errors.InsufficientPrivilege),
                connect() as conn,
                conn.cursor() as cur,
            ):
                cur.execute(
                    "INSERT INTO order_stage_receipts (id, tenant_id, project_id, project, "
                    "generation, decision_id, approved_revision, order_id, order_revision, "
                    "repo, pr_number, head_sha, merge_sha, kind, status, source_time, "
                    "observed_at, source, reference, idempotency_key) VALUES (%s, %s, %s, "
                    "%s, 1, %s, 'v1', %s, 'r1', %s, %s, %s, %s, 'merged', 'merged', %s, %s, "
                    "'github', %s, %s)",
                    (
                        other.id, other.tenant_id, PID, P, D, other.order_id, REPO, 7, HEAD,
                        MERGE, AT, AT, f"{REPO}#7", other.idempotency_key,
                    ),
                )  # fmt: skip
        assert len(store.for_decisions(T, PID, [D])) == 4  # first, generation 2, o10, o9
    finally:
        with psycopg.connect(PG, autocommit=True) as conn:
            conn.execute(
                f"ALTER DEFAULT PRIVILEGES IN SCHEMA {schema} "
                "REVOKE SELECT, INSERT, UPDATE, DELETE ON TABLES FROM minions_app"
            )
            conn.execute(f"DROP SCHEMA {schema} CASCADE")
