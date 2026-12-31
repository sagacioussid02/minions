"""Enforcement machinery (One Source of Truth, PR 4 — design D2/D4).

PR 1 shipped the observe half: writer identity stamps, fallback logging,
a startup assertion that never raises. This module is the enforce half —
built, tested, and **dark by default**. Nothing in production changes
until a deployment sets ``MINIONS_ENFORCE_SOURCE_OF_TRUTH=1``, and the
spec's cutover gate (fence → account for in-flight work → final
reconciliation → the founder's signed cutoff receipt) is what authorizes
that flip. The flip itself is an operations step, not part of this code.

What lives here:

- :func:`enforcement_enabled` — the one switch, resolved once per
  process. When off, every function in this module is a no-op pass-through
  and behavior is byte-identical to PR 1's observe mode.
- :func:`guard_store_fallback` — the store factories' fallback call.
  Always logs via PR 1's shared helper; when enforcement is on, a
  fallback whose reason is ``no_database_url`` raises
  :class:`StoreUnavailableError` instead of silently landing on a
  per-process JSON/memory store (D2: fail loud, never fall back). An
  explicit ``MINIONS_STORE_BACKEND=json`` (dev/test) never raises — it
  was never silent.
- :func:`enforce_startup_identity` — the startup assertion in enforce
  mode: the deployment's expected identity must come back *verified*
  (PR 1's expected-vs-runtime comparison), or the process refuses to
  run. A missing database is a refusal too: visible unavailability,
  never a quiet JSON write.
- :func:`execution_role` / :func:`execution_allowed` — the D4 handoff
  split. ``MINIONS_EXECUTION_ROLE=enqueue-only`` makes a process a pure
  producer: it may insert jobs into the canonical queue but must never
  claim or execute them. The default (``executor``) is today's behavior;
  the fence is applied per deployment at the cutover gate.
- :func:`emit_enforcement_alert` — the refusal alert channel (spec B3):
  a structured line on **stderr** plus an optional webhook POST
  (``MINIONS_ALERT_WEBHOOK_URL``). It deliberately never touches
  Postgres — a database that rejected the connection cannot record its
  own rejection — and it never raises.

Identity values handled here are the safe, non-secret form from
:mod:`minions.db.identity` (endpoint + database name). Connection
strings and credentials are never logged, stamped, or alerted.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import urllib.request
from typing import Any

from minions.db import identity
from minions.db.identity import DatabaseIdentity, log_store_fallback

logger = logging.getLogger(__name__)

ENFORCE_ENV = "MINIONS_ENFORCE_SOURCE_OF_TRUTH"
ROLE_ENV = "MINIONS_EXECUTION_ROLE"
ALERT_WEBHOOK_ENV = "MINIONS_ALERT_WEBHOOK_URL"

ROLE_EXECUTOR = "executor"
ROLE_ENQUEUE_ONLY = "enqueue-only"

_TRUTHY = {"1", "true", "yes", "on"}


class StoreUnavailableError(RuntimeError):
    """Enforcement refused a non-Postgres store fallback (D2).

    Raised only when enforcement is enabled and a factory would otherwise
    have silently landed on a JSON/memory backend because no database URL
    resolved. The process fails loudly instead of writing to a store no
    other process can see.
    """


class StartupRefusedError(RuntimeError):
    """Enforcement refused process startup: writer identity not verified."""


_enforcement_cache: bool | None = None
_role_cache: str | None = None


def enforcement_enabled() -> bool:
    """The one enforcement switch, resolved once per process.

    ``MINIONS_ENFORCE_SOURCE_OF_TRUTH`` is read on first use and cached:
    a process's mode never flips mid-run. Default off — PR 4 lands dark.
    """
    global _enforcement_cache
    if _enforcement_cache is None:
        _enforcement_cache = (os.environ.get(ENFORCE_ENV) or "").strip().lower() in _TRUTHY
    return _enforcement_cache


def execution_role() -> str:
    """This process's D4 execution role, resolved once per process.

    ``executor`` (the default) claims and executes jobs as today.
    ``enqueue-only`` fences the process to producing queue rows. An
    unrecognized value is a configuration error: log it loudly and fall
    back to ``executor`` rather than silently fencing (or silently
    executing under a misspelled fence).
    """
    global _role_cache
    if _role_cache is None:
        raw = (os.environ.get(ROLE_ENV) or "").strip().lower()
        if raw in ("", ROLE_EXECUTOR):
            _role_cache = ROLE_EXECUTOR
        elif raw == ROLE_ENQUEUE_ONLY:
            _role_cache = ROLE_ENQUEUE_ONLY
        else:
            logger.warning(
                "execution_role invalid value=%s env=%s; treating as %s",
                raw,
                ROLE_ENV,
                ROLE_EXECUTOR,
            )
            _role_cache = ROLE_EXECUTOR
    return _role_cache


def execution_allowed() -> bool:
    """True when this process may claim and execute jobs (D4)."""
    return execution_role() == ROLE_EXECUTOR


def emit_enforcement_alert(event: str, **fields: Any) -> None:
    """Fire a refusal alert on a channel that never depends on Postgres.

    Two sinks, both fire-and-forget: a structured line written directly
    to stderr (visible in every fleet's logs, including a process whose
    database connection was just refused), and — when
    ``MINIONS_ALERT_WEBHOOK_URL`` is configured — a JSON POST with a
    short timeout. Never raises: an alerting failure must not mask the
    refusal it reports.
    """
    payload = {"event": event, **fields}
    try:
        sys.stderr.write(f"minions_enforcement_alert {json.dumps(payload, default=str)}\n")
        sys.stderr.flush()
    except Exception:  # noqa: BLE001 — alerting must never mask the refusal
        pass
    url = (os.environ.get(ALERT_WEBHOOK_ENV) or "").strip()
    if not url:
        return
    try:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload, default=str).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=3):  # noqa: S310 — operator-configured URL
            pass
    except Exception:  # noqa: BLE001
        logger.warning("enforcement alert webhook failed event=%s", event, exc_info=True)


def guard_store_fallback(store: str, *, backend: str, reason: str) -> None:
    """A store factory's fallback, guarded (D2).

    Always performs PR 1's shared fallback logging, so observe-mode
    evidence is unchanged. When enforcement is enabled and the fallback
    happened because no database URL resolved, the factory must not
    hand back a store only this process can see: alert and raise
    :class:`StoreUnavailableError`. Explicit-JSON fallbacks
    (``MINIONS_STORE_BACKEND=json``, dev/test) are the operator's stated
    choice and never raise.
    """
    log_store_fallback(store, backend=backend, reason=reason)
    if reason != "no_database_url" or not enforcement_enabled():
        return
    emit_enforcement_alert(
        "store_fallback_refused",
        store=store,
        backend=backend,
        reason=reason,
        fleet=identity.fleet_identity(),
        pid=os.getpid(),
    )
    raise StoreUnavailableError(
        f"store {store!r} resolved no database URL and enforcement is on "
        f"({ENFORCE_ENV}=1): refusing the silent {backend!r} fallback. "
        "Fix the deployment's database configuration, or set "
        "MINIONS_STORE_BACKEND=json explicitly for local dev/test."
    )


def enforce_startup_identity(entry_point: str) -> DatabaseIdentity | None:
    """Startup assertion, ENFORCE MODE (PR 4 task 2). No-op when dark.

    With enforcement on, the process runs only when PR 1's probe reports
    the deployment-expected identity as *verified* — expected configured,
    runtime-matched, and confirmed against the server itself. Anything
    else (no expectation configured, a mismatch, an unverifiable or
    missing database) is a refusal: an alert on the non-Postgres channel
    and :class:`StartupRefusedError`, so the deployment is visibly
    unavailable instead of quietly writing somewhere unverified.
    Returns the verified identity, or None when enforcement is off.
    """
    if not enforcement_enabled():
        return None
    stamp = identity.writer_stamp()
    ident = stamp.database
    if ident.expectation == "verified" and ident.endpoint is not None:
        logger.info(
            "writer_identity_enforced entry=%s fleet=%s commit=%s db=%s source=%s",
            entry_point,
            stamp.fleet,
            stamp.commit[:12],
            ident.label,
            ident.source,
        )
        return ident
    emit_enforcement_alert(
        "startup_identity_refused",
        entry=entry_point,
        fleet=stamp.fleet,
        commit=stamp.commit[:12],
        db=ident.label,
        source=ident.source,
        expectation=ident.expectation,
        expected=ident.expected or "-",
        detail=ident.detail or "-",
    )
    raise StartupRefusedError(
        f"writer identity not verified for {entry_point}: db={ident.label} "
        f"source={ident.source} expectation={ident.expectation} "
        f"expected={ident.expected or '-'} detail={ident.detail or '-'}. "
        f"Enforcement ({ENFORCE_ENV}=1) requires the deployment's "
        "MINIONS_EXPECTED_DB_IDENTITY to match the connected database, "
        "verified live. Refusing to run unverified."
    )


def reset_enforcement() -> None:
    """Forget cached mode/role decisions (tests)."""
    global _enforcement_cache, _role_cache
    _enforcement_cache = None
    _role_cache = None
