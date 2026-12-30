"""Native PostgreSQL checks for exact hold allocation (#166, Dot #796 r1).

Each test runs in its own schema on the scratch server given by
MINIONS_TEST_DATABASE_URL (``pg_schema``), so it touches no other test's
tables. CI runs this file in the tenant-isolation job, where a skip fails
the job. HQ's query is the one lib/runs.ts sends, captured by
web/scripts/hq-sql-dump.cjs, so it needs Node and web/node_modules.
"""

from __future__ import annotations

import json
import re
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from minions import cost
from minions.budget_holds.committed import committed_usd, with_allocations
from minions.budget_holds.lineage import lock_keys
from tests.test_budget_holds import (  # noqa: F401 - pg_schema is a fixture
    MONTH,
    NOW,
    OTHER_T,
    TEST_DB,
    T,
    _Backend,
    entry,
    pg_schema,
    reserve,
)

pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")
WEB = Path(__file__).resolve().parent.parent / "web"


def _store() -> Any:
    from minions.budget_holds.store_postgres import PostgresHoldStore

    return PostgresHoldStore()


def _hq_live_holds(tenant: str) -> dict[str, float]:
    """Run HQ's exact live-holds query (lib/runs.ts) against the scratch DB."""
    out = subprocess.run(
        ["node", str(WEB / "scripts/hq-sql-dump.cjs"), "tenantLiveHolds", tenant],
        cwd=WEB,
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    q = json.loads(out.stdout)
    text = re.sub(r"\$(\d+)", "%s", q["text"].replace("%", "%%"))
    from minions.db.connection import connect

    with connect() as c, c.cursor() as cur:
        cur.execute(text, tuple(q["values"]))
        names = [d.name for d in cur.description or []]
        return {
            str(r[names.index("id")]): float(r[names.index("held_usd")]) for r in cur.fetchall()
        }


@pytest.mark.usefixtures("pg_schema")
def test_python_sql_and_hq_agree_on_every_holds_remainder() -> None:
    """One allocation contract, run for real three ways over the same rows."""
    store = _store()
    b = _Backend(store, None)
    a = reserve(b, 8.0, cap=100.0)
    h2 = reserve(b, 8.0, cap=100.0)
    h3 = reserve(b, 5.0, cap=100.0, project="ts-tally")
    store.record_spend(a.id, entry(4.0, entry_id="e", kind="estimate"), now=NOW)
    cost.append_entry(entry(4.0, entry_id="f", supersedes="e"))
    cost.append_entry(entry(-3.0, entry_id="c", kind="correction", corrects="f"))
    store.record_spend(h2.id, entry(2.0, entry_id="g"), now=NOW)
    store.record_spend(a.id, entry(-0.5, entry_id="gc", kind="correction", corrects="g"), now=NOW)
    cost.append_entry(entry(1.5, entry_id="x", supersedes="e", corrects="g"))  # ambiguous
    store.record_spend(h3.id, entry(1.0, project="ts-tally"), now=NOW)
    cost.append_entry(entry(9.0, tenant=OTHER_T, entry_id="e"))
    cost.append_entry(replace(entry(0.7), hold_id=h2.id))  # a caller stamp is ignored

    rows = cost.read_log(tenant_id=T)
    live = store.live(tenant_id=T)
    python = {h.id: h.remaining_usd for h in with_allocations(live, rows)}
    sql = {h.id: h.remaining_usd for h in live}
    hq = _hq_live_holds(T)
    assert python == pytest.approx(sql) and hq == pytest.approx(sql)
    # A owns e→f→c ($1) and the correction of g that names B's row is B's:
    # B owns g and gc ($1.5); the ambiguous x and the plain $0.7 own nothing.
    assert sql == pytest.approx({a.id: 7.0, h2.id: 6.5, h3.id: 4.0})
    from minions.budget_holds.store_postgres import committed_in
    from minions.db.connection import connect

    with connect() as c, c.cursor() as cur:
        total = committed_in(cur, tenant_id=T, project="go-tally", since=MONTH)
    assert total == pytest.approx(
        committed_usd(rows, live, tenant_id=T, project="go-tally", since=MONTH)
    )


def _wait_for_waiters(conn: Any, n: int, timeout: float = 10.0) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        row = conn.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
        ).fetchone()
        if row and row[0] >= n:
            return
        time.sleep(0.02)
    raise AssertionError(f"fewer than {n} writers waited on the entry's lock")


@pytest.mark.usefixtures("pg_schema")
@pytest.mark.parametrize("paths", ["plain_plain", "held_plain"])
def test_two_writers_of_one_entry_id_serialize_and_record_it_once(paths: str) -> None:
    """Dot #796 r1 item 3: one tenant + entry id rule across writers."""
    import psycopg

    store = _store()
    hold = reserve(_Backend(store, None), 8.0)
    row = entry(3.0, entry_id="same")
    errors: list[BaseException] = []

    def plain() -> None:
        try:
            cost.append_entry(row)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    def held() -> None:
        try:
            store.record_spend(hold.id, row, now=NOW)
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    writers = [plain, plain] if paths == "plain_plain" else [held, plain]
    (key,) = lock_keys(row, fresh_id=False)
    with psycopg.connect(str(TEST_DB), autocommit=True) as watcher:
        with psycopg.connect(str(TEST_DB)) as holder:
            holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
            threads = [threading.Thread(target=w) for w in writers]
            for t in threads:
                t.start()
            _wait_for_waiters(watcher, 2)
            holder.commit()
        for t in threads:
            t.join(timeout=10)
    assert not errors
    rows = [r for r in cost.read_log(tenant_id=T) if r.entry_id == "same"]
    assert len(rows) == 1 and rows[0].lineage is None


def test_the_lock_key_is_per_tenant_and_entry() -> None:
    a = lock_keys(entry(1.0, entry_id="k", supersedes="p"), fresh_id=False)
    assert a == [f"cost_entry:{T}:k", f"cost_entry:{T}:p"]
    assert lock_keys(entry(1.0, entry_id="k"), fresh_id=True) == []
    upper = lock_keys(entry(1.0, tenant=T.upper(), entry_id="k"), fresh_id=False)
    assert upper == [f"cost_entry:{T}:k"]


L = "abcdefab-1234-4abc-8abc-abcdefabcdef"
L_BARE = L.replace("-", "").upper()


@pytest.mark.usefixtures("pg_schema")
def test_two_spellings_of_one_tenant_take_one_entry_lock() -> None:
    """Dot #796 r2 item 2: letter UUID variants of one tenant serialize."""
    import psycopg

    a = entry(2.0, tenant=L, entry_id="v")
    b = entry(2.0, tenant=L_BARE, entry_id="v")
    assert lock_keys(a, fresh_id=False) == lock_keys(b, fresh_id=False)
    errors: list[BaseException] = []

    def write(e: Any) -> None:
        try:
            cost.append_entry(e)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    (key,) = lock_keys(a, fresh_id=False)
    with psycopg.connect(str(TEST_DB), autocommit=True) as watcher:
        with psycopg.connect(str(TEST_DB)) as holder:
            holder.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
            threads = [threading.Thread(target=write, args=(e,)) for e in (a, b)]
            for t in threads:
                t.start()
            _wait_for_waiters(watcher, 2)
            holder.commit()
        for t in threads:
            t.join(timeout=10)
    assert not errors
    assert [r.entry_id for r in cost.read_log(tenant_id=L)] == ["v"]


@pytest.mark.usefixtures("pg_schema")
def test_a_held_and_a_plain_writer_in_two_projects_share_the_entry_rule() -> None:
    store = _store()
    hold = reserve(_Backend(store, None), 8.0)
    store.record_spend(hold.id, entry(3.0, entry_id="xp"), now=NOW)
    cost.append_entry(entry(3.0, project="ts-tally", entry_id="xp"))
    rows = [r for r in cost.read_log(tenant_id=T) if r.entry_id == "xp"]
    assert [(r.project, r.hold_id, r.lineage) for r in rows] == [
        ("go-tally", hold.id, None),
        ("ts-tally", None, "ambiguous"),
    ]


def test_a_row_with_no_tenant_is_locked_and_matched_under_the_stored_one(
    request: pytest.FixtureRequest,
) -> None:
    """Dot #796 r2 item 2: when the entry names no tenant, the writer uses the
    column's default (the scoped tenant, else the founder's) for its locks,
    its lookups and the row itself."""
    from minions.db.connection import connect, tenant_scope

    request.getfixturevalue("pg_schema").execute(
        "ALTER TABLE cost_log ALTER COLUMN tenant_id SET DEFAULT "
        f"COALESCE(NULLIF(current_setting('app.tenant_id', true), '')::uuid, '{OTHER_T}'::uuid)"
    )
    cost.append_entry(entry(1.0, tenant=None, entry_id="n1"))
    cost.append_entry(entry(1.0, tenant=None, entry_id="n1"))  # a replay
    with tenant_scope(T):
        cost.append_entry(entry(2.0, tenant=None, entry_id="n2"))
    with connect() as c, c.cursor() as cur:
        cur.execute("SELECT tenant_id::text, payload->>'entry_id' FROM cost_log ORDER BY id")
        stored = cur.fetchall()
    assert stored == [(OTHER_T, "n1"), (T, "n2")]


def test_a_legacy_row_whose_payload_lacks_its_tenant_replays_as_itself(
    request: pytest.FixtureRequest,
) -> None:
    """Dot #796 r3: an older insert left the tenant to the column default, so
    its payload has none. A replay is matched on the stored columns."""
    conn = request.getfixturevalue("pg_schema")
    conn.execute(f"ALTER TABLE cost_log ALTER COLUMN tenant_id SET DEFAULT '{T}'::uuid")
    old = entry(2.0, tenant=None, entry_id="legacy")
    conn.execute(
        "INSERT INTO cost_log (ts, project, role, model, in_tokens, out_tokens, cost_usd, payload) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
        (old.timestamp, old.project, old.role, old.model, 10, 10, 2.0, json.dumps(old.to_dict())),
    )
    cost.append_entry(entry(2.0, entry_id="legacy"))  # explicit tenant
    cost.append_entry(entry(2.0, tenant=None, entry_id="legacy"))  # defaulted tenant
    rows = [r for r in cost.read_log(tenant_id=T) if r.entry_id == "legacy"]
    assert len(rows) == 1 and rows[0].lineage is None
