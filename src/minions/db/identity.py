"""Writer identity & observability (One Source of Truth, PR 1).

OBSERVE MODE ONLY. Nothing in this module raises, refuses, or changes which
backend a store uses. It makes the write side *visible*:

- :func:`probe_database_identity` verifies which database this process is
  actually connected to — the endpoint (for Neon, the endpoint id identifies
  the branch; a database name alone does not) plus the server-reported
  database name — and which step of the resolution chain supplied the URL.
  The identifier is safe to log and stamp: host-derived endpoint + database
  name only, never the connection string or any credential.
- Identity is **deployment-expected vs runtime-verified**: a deployment
  carries the canonical identity in ``MINIONS_EXPECTED_DB_IDENTITY``
  (``endpoint/database``, a non-secret identifier set from the Phase 0
  inventory), and the probe compares its runtime fingerprint against it.
  The fingerprint is *connection-derived* — the endpoint id comes from the
  connection host and the database name from the server itself — never
  read from data stored in the database, so a cloned Neon branch (which
  receives a new endpoint) cannot inherit it. Its limits, plainly: the
  expectation is only as trustworthy as the inventory that provisioned
  it; on non-Neon hosts the endpoint component degrades to a hostname;
  and the comparison proves which endpoint+database a process connected
  to, not that endpoint's branch lineage — lineage is what Phase 0
  establishes.
- :func:`writer_stamp` bundles fleet + deployment commit + database
  identity; run stores stamp it onto every run record (migration 0051).
- :func:`log_store_fallback` is the one shared helper every store factory
  calls when it falls back to a non-Postgres backend, so a fallback is a
  countable log line instead of a silent data sink (data-source map §2).
- :func:`observe_startup_identity` is the startup assertion in observe
  mode: entry points call it, it logs the verified identity, and it never
  raises. (Enforcement — refusing to run — is a later PR, gated on the
  observe data this one collects.)
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

SOURCE_ENV_MINIONS = "env:MINIONS_DATABASE_URL"
SOURCE_ENV_DATABASE = "env:DATABASE_URL"
SOURCE_SECRETS = "secrets:database-url"
SOURCE_NONE = "none"

_COMMIT_ENV_VARS = ("MINIONS_COMMIT", "GITHUB_SHA", "VERCEL_GIT_COMMIT_SHA")


@dataclass(frozen=True)
class DatabaseIdentity:
    """A safe, loggable identity for the database a process resolved.

    ``endpoint`` is derived from the connection host: for Neon the first
    DNS label is the endpoint id, which identifies the branch (the pooler
    host spells it ``<endpoint>-pooler`` and is normalized back). For any
    other host it is the hostname itself. ``database`` is the server's own
    ``current_database()`` when ``verified``, else the name in the URL.
    """

    endpoint: str | None
    database: str | None
    source: str
    verified: bool
    detail: str = ""
    # The comparison against the deployment's expected identity
    # (MINIONS_EXPECTED_DB_IDENTITY): "verified" (expected, matched, and
    # confirmed by a live connection), "match-unverified" (expected and
    # matched on URL-derived values only), "mismatch" (expected something
    # else — including expecting a database this process doesn't have),
    # or "no-expectation" (the deployment configured none).
    expectation: str = "no-expectation"
    expected: str | None = None

    @property
    def label(self) -> str:
        if self.endpoint is None or self.database is None:
            return "unresolved"
        base = f"{self.endpoint}/{self.database}"
        return base if self.verified else f"{base} (unverified)"

    @property
    def stamp_label(self) -> str:
        """The run-record form: runtime fingerprint + comparison result."""
        return f"{self.label}|{self.expectation}"


def _endpoint_of(host: str) -> str:
    first = host.split(".")[0]
    if first.endswith("-pooler"):
        first = first[: -len("-pooler")]
    return first


def _parse_url(url: str) -> tuple[str | None, str | None]:
    """(endpoint, database) from a connection URL/DSN. Never returns secrets."""
    if "://" in url:
        parts = urlsplit(url)
        host = parts.hostname or ""
        database = parts.path.lstrip("/").split("/")[0] or None
        return (_endpoint_of(host) if host else None), database
    kv: dict[str, str] = {}
    for key, quoted, bare in re.findall(r"(\w+)=(?:'([^']*)'|(\S+))", url):
        kv[key] = quoted or bare
    host = kv.get("host", "")
    return (_endpoint_of(host) if host else None), (kv.get("dbname") or None)


def _resolve() -> tuple[str | None, str]:
    """Mirror ``connection.get_database_url``'s chain, naming the winning step."""
    if os.environ.get("MINIONS_DATABASE_URL"):
        return os.environ["MINIONS_DATABASE_URL"], SOURCE_ENV_MINIONS
    if os.environ.get("DATABASE_URL"):
        return os.environ["DATABASE_URL"], SOURCE_ENV_DATABASE
    from minions.secrets import SecretNotFound, get_secret

    try:
        return get_secret("database-url"), SOURCE_SECRETS
    except SecretNotFound:
        return None, SOURCE_NONE


def expected_identity() -> tuple[str, str] | None:
    """The deployment-expected identity, ``MINIONS_EXPECTED_DB_IDENTITY``.

    Format ``endpoint/database`` — the same non-secret form the runtime
    fingerprint takes, provisioned from the Phase 0 inventory of the one
    canonical production database + branch. None when unconfigured.
    """
    raw = (os.environ.get("MINIONS_EXPECTED_DB_IDENTITY") or "").strip()
    if not raw:
        return None
    endpoint, _, database = raw.partition("/")
    return endpoint, database


def _compared(
    endpoint: str | None,
    database: str | None,
    source: str,
    verified: bool,
    detail: str = "",
) -> DatabaseIdentity:
    """Attach the expected-vs-runtime comparison to a probed identity."""
    expected = expected_identity()
    if expected is None:
        return DatabaseIdentity(endpoint, database, source, verified, detail)
    expectation = "mismatch"
    if (endpoint, database) == expected:
        expectation = "verified" if verified else "match-unverified"
    return DatabaseIdentity(
        endpoint,
        database,
        source,
        verified,
        detail,
        expectation=expectation,
        expected=f"{expected[0]}/{expected[1]}",
    )


def probe_database_identity(*, verify: bool = True) -> DatabaseIdentity:
    """Identify the database this process would write to. Never raises.

    With ``verify`` (the default) a live connection confirms the server's
    own ``current_database()``; a mismatch with the URL's database name is
    reported as unverified, with the server's name winning. The result is
    then compared against the deployment-expected identity (see
    :func:`expected_identity`). Failure details carry only the exception
    class name — driver messages can embed the connection string, which
    must never reach a log or a run record.
    """
    try:
        url, source = _resolve()
    except Exception as e:  # noqa: BLE001 — a probe must never break the probed process
        return _compared(None, None, SOURCE_NONE, False, f"resolution failed: {type(e).__name__}")
    if url is None:
        return _compared(None, None, SOURCE_NONE, False, "no database URL resolved")
    endpoint, url_db = _parse_url(url)
    if not verify:
        return _compared(endpoint, url_db, source, False, "URL-derived; not verified")
    try:
        import psycopg

        with psycopg.connect(url, connect_timeout=5) as conn, conn.cursor() as cur:
            cur.execute("SELECT current_database()")
            row = cur.fetchone()
        server_db = row[0] if row else None
    except Exception as e:  # noqa: BLE001
        return _compared(
            endpoint, url_db, source, False, f"verification failed: {type(e).__name__}"
        )
    if server_db and url_db and server_db != url_db:
        return _compared(
            endpoint,
            server_db,
            source,
            False,
            "server database differs from the URL's database name",
        )
    return _compared(endpoint, server_db or url_db, source, True, "")


def fleet_identity() -> str:
    """Which writer fleet this process belongs to (data-source map §1.3).

    ``MINIONS_FLEET`` wins — each deployment names itself (``worker``,
    ``actions:minions-org``, …). Otherwise GitHub Actions is detected from
    its own env; anything else is a local/operator process.
    """
    explicit = (os.environ.get("MINIONS_FLEET") or "").strip()
    if explicit:
        return explicit
    if os.environ.get("GITHUB_ACTIONS") == "true":
        repo = (os.environ.get("GITHUB_REPOSITORY") or "").strip()
        return f"github-actions:{repo}" if repo else "github-actions"
    return "local"


_commit_cache: str | None = None


def deployment_commit() -> str:
    """The deployment commit: env-provided SHA, else ``git rev-parse``, else "unknown"."""
    global _commit_cache
    if _commit_cache is not None:
        return _commit_cache
    value = "unknown"
    for var in _COMMIT_ENV_VARS:
        candidate = (os.environ.get(var) or "").strip()
        if candidate:
            value = candidate
            break
    else:
        try:
            out = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=Path(__file__).resolve().parents[3],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            sha = out.stdout.strip()
            if out.returncode == 0 and re.fullmatch(r"[0-9a-fA-F]{7,64}", sha):
                value = sha
        except Exception:  # noqa: BLE001 — git is a fallback, never a requirement
            pass
    _commit_cache = value
    return value


@dataclass(frozen=True)
class WriterStamp:
    fleet: str
    commit: str
    database: DatabaseIdentity

    @property
    def db_label(self) -> str:
        return self.database.stamp_label


_stamp_cache: WriterStamp | None = None


def writer_stamp() -> WriterStamp:
    """This process's writer stamp, probed once and cached."""
    global _stamp_cache
    if _stamp_cache is None:
        _stamp_cache = WriterStamp(
            fleet=fleet_identity(),
            commit=deployment_commit(),
            database=probe_database_identity(),
        )
    return _stamp_cache


def writer_payload(*, backend: str) -> dict[str, str]:
    """The writer stamp as a plain dict, for records that carry their
    provenance inside a JSON payload (the job queue's ``payload``)."""
    stamp = writer_stamp()
    return {
        "fleet": stamp.fleet,
        "commit": stamp.commit,
        "db": stamp.db_label if backend == "postgres" else backend,
    }


def stamp_run(run: Any, *, backend: str) -> None:
    """Fill a run record's writer stamps. First writer wins; never overwrites.

    ``backend`` is the store actually writing the record: for ``postgres``
    the database stamp is the runtime fingerprint plus the expected-vs-
    runtime comparison result; for anything else the honest stamp is the
    backend's own name (the run wrote no database).
    """
    values = writer_payload(backend=backend)
    if getattr(run, "writer_fleet", None) is None:
        run.writer_fleet = values["fleet"]
    if getattr(run, "writer_commit", None) is None:
        run.writer_commit = values["commit"]
    if getattr(run, "writer_db", None) is None:
        run.writer_db = values["db"]


def fallback_reason(backend: str) -> str:
    """Why a factory landed on its non-Postgres backend: the operator asked
    for it (``MINIONS_STORE_BACKEND=json``) or no database URL resolved."""
    return "explicit_json" if backend == "json" else "no_database_url"


_logged_fallbacks: set[tuple[str, str, str]] = set()


def log_store_fallback(store: str, *, backend: str, reason: str) -> None:
    """Log a store factory's non-Postgres fallback — once per process per
    (store, backend, reason), so the line stays countable in log volume no
    matter how often the factory runs. Structured key=value, WARNING level:
    a fallback is exactly the event an operator greps for."""
    key = (store, backend, reason)
    if key in _logged_fallbacks:
        return
    _logged_fallbacks.add(key)
    process = Path(sys.argv[0]).name if sys.argv and sys.argv[0] else "python"
    logger.warning(
        "store_backend_fallback store=%s backend=%s reason=%s fleet=%s process=%s pid=%s",
        store,
        backend,
        reason,
        fleet_identity(),
        process,
        os.getpid(),
    )


def observe_startup_identity(entry_point: str) -> DatabaseIdentity | None:
    """Startup assertion, OBSERVE MODE: verify identity, log it, never raise.

    A verified identity logs at INFO; anything else (no URL resolved, an
    unverifiable endpoint, a name mismatch) logs at WARNING with the safe
    detail. Returns the identity, or None if even the probe failed.
    """
    try:
        stamp = writer_stamp()
        ident = stamp.database
        if ident.expectation == "verified":
            logger.info(
                "writer_identity entry=%s fleet=%s commit=%s db=%s source=%s expectation=verified",
                entry_point,
                stamp.fleet,
                stamp.commit[:12],
                ident.label,
                ident.source,
            )
        else:
            logger.warning(
                "writer_identity entry=%s fleet=%s commit=%s db=%s source=%s "
                "expectation=%s expected=%s detail=%s",
                entry_point,
                stamp.fleet,
                stamp.commit[:12],
                ident.label,
                ident.source,
                ident.expectation,
                ident.expected or "-",
                ident.detail or "-",
            )
        return ident
    except Exception:  # noqa: BLE001 — observe mode must never break startup
        logger.warning(
            "writer_identity entry=%s could not be determined", entry_point, exc_info=True
        )
        return None


def reset_writer_identity() -> None:
    """Forget cached identity (tests)."""
    global _stamp_cache, _commit_cache
    _stamp_cache = None
    _commit_cache = None
    _logged_fallbacks.clear()
