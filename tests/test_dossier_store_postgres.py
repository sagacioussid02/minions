"""Native PostgreSQL checks for the dossier store's lifecycle transition (#534 r6).

Dot's r5 HOLD: the Postgres ``transition_lifecycle`` UPDATE failed on a
real database before any write (42P18 — a parameter with no type
context), while the file store's tests stayed green. These tests run
the actual store class against a scratch database given by
``MINIONS_TEST_DATABASE_URL`` (skipped without it; CI's
tenant-isolation job provides one). The same SQL is additionally
exercised on PGlite by web/scripts/dossier-transition-lifecycle-534-test.cjs.
Each test runs in its own schema (``pg_schema``), dropped afterwards.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from minions.models.dossier import DossierDraft, DossierSection, DossierStatus

TEST_DB = os.environ.get("MINIONS_TEST_DATABASE_URL")
MIGRATIONS = Path(__file__).resolve().parents[1] / "src/minions/db/migrations"
STAMP = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
URL = "https://github.test/pr/7"

pytestmark = pytest.mark.skipif(not TEST_DB, reason="set MINIONS_TEST_DATABASE_URL")


@pytest.fixture
def pg_schema(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    if not TEST_DB:
        pytest.skip("set MINIONS_TEST_DATABASE_URL")
    import psycopg
    from psycopg.conninfo import make_conninfo

    schema = "dossier_" + uuid4().hex
    with psycopg.connect(TEST_DB, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            conn.execute(f"SET search_path TO {schema}")
            conn.execute((MIGRATIONS / "0007_dossier_drafts.sql").read_text())
            monkeypatch.setenv(
                "MINIONS_DATABASE_URL", make_conninfo(TEST_DB, options=f"-csearch_path={schema}")
            )
            yield
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def _store() -> Any:
    from minions.dossiers.store_postgres import PostgresDossierDraftStore

    return PostgresDossierDraftStore()


def _receipted(store: Any, **over: Any) -> DossierDraft:
    """A pr_open draft holding a stamped merged receipt for PR 7."""
    d = DossierDraft(
        project="demo",
        commit_sha="abc1234",
        status=DossierStatus.PR_OPEN,
        markdown="# Purpose\n",
        sections_present=[DossierSection.ARCHITECTURE],
        generated_at=STAMP,
        pr_number=7,
        pr_url=URL,
        gh_pr_state="merged",
        last_synced_at=STAMP,
    )
    for k, v in over.items():
        setattr(d, k, v)
    store.save(d)
    return d


def _transition(store: Any, d: DossierDraft, **over: Any) -> bool:
    kwargs: dict[str, Any] = {
        "project": d.project,
        "pr_number": 7,
        "pr_url": URL,
        "gh_pr_state": "merged",
        "status": DossierStatus.MERGED,
    }
    kwargs.update(over)
    return store.transition_lifecycle(str(d.id), **kwargs)


@pytest.mark.usefixtures("pg_schema")
def test_pg_transition_lands_on_the_verified_record() -> None:
    store = _store()
    d = _receipted(store)
    merged_at = datetime(2026, 12, 8, 12, 5, tzinfo=UTC)
    assert _transition(store, d, merged_at=merged_at) is True
    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.status is DossierStatus.MERGED
    assert fetched.merged_at == merged_at
    assert fetched.gh_pr_state == "merged" and fetched.last_synced_at == STAMP
    # Idempotent: already at the target status, the write still lands.
    assert _transition(store, d) is True


@pytest.mark.usefixtures("pg_schema")
def test_pg_transition_merged_at_is_first_wins() -> None:
    """Regression (#534 r7, Claude point 4): a repeat transition keeps
    the first recorded merge time — in the column and in the payload —
    instead of rewriting it with the retry's own pass time (r6 used
    COALESCE(new, merged_at) and patched the payload the same way)."""
    store = _store()
    d = _receipted(store)
    first = datetime(2026, 12, 8, 12, 5, tzinfo=UTC)
    later = datetime(2026, 12, 8, 13, 5, tzinfo=UTC)
    assert _transition(store, d, merged_at=first) is True
    assert _transition(store, d, merged_at=later) is True
    fetched = store.get(str(d.id))
    assert fetched is not None
    assert fetched.status is DossierStatus.MERGED
    assert fetched.merged_at == first


@pytest.mark.usefixtures("pg_schema")
def test_pg_transition_refuses_wrong_pr_or_url() -> None:
    store = _store()
    d = _receipted(store)
    assert _transition(store, d, pr_number=8) is False
    assert _transition(store, d, pr_url="https://github.test/pr/8") is False
    fetched = store.get(str(d.id))
    assert fetched is not None and fetched.status is DossierStatus.PR_OPEN


@pytest.mark.usefixtures("pg_schema")
def test_pg_transition_refuses_a_stale_lifecycle_and_a_bare_claim() -> None:
    store = _store()
    settled = _receipted(store, status=DossierStatus.KEPT)
    assert _transition(store, settled) is False
    bare = _receipted(store, last_synced_at=None)
    assert _transition(store, bare) is False
    fetched = store.get(str(bare.id))
    assert fetched is not None and fetched.status is DossierStatus.PR_OPEN


@pytest.mark.usefixtures("pg_schema")
def test_pg_transition_binds_a_legacy_null_url_exactly() -> None:
    """The case that died with 42P18 on r5: a record carrying no URL
    transitions only under a NULL binding — never a wildcard over a
    record that does carry one."""
    store = _store()
    legacy = _receipted(store, pr_url=None)
    assert _transition(store, legacy, pr_url=None) is True
    url_bound = _receipted(store)
    assert _transition(store, url_bound, pr_url=None) is False
    fetched = store.get(str(url_bound.id))
    assert fetched is not None and fetched.status is DossierStatus.PR_OPEN
