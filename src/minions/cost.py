"""Per-call cost accounting middleware.

Captures one JSONL line per LLM call into ``data/local/cost_log.jsonl``:

  {"timestamp": "...", "project": "demo_five", "decision_id": "...",
   "role": "manager", "model": "claude-sonnet-4-6",
   "input_tokens": 1234, "output_tokens": 567, "cost_usd": 0.012}

Hooked into CrewAI's LLM completion events. Crews
call ``set_attribution(...)`` before kicking off so the callback knows
which project / role / decision the cost belongs to.

Phase 6 swap: replace JSONL with a Neon Postgres table. Aggregation API
stays identical.
"""

from __future__ import annotations

import contextvars
import json
import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_LOG_PATH = Path("data/local/cost_log.jsonl")

# Anthropic public pricing as of 2026-Q2 (USD per 1M tokens). Update when
# prices change. Unknown models cost 0 — we'd rather under-report than block.
PRICING: dict[str, dict[str, float]] = {
    "haiku-4.5": {"input": 1.00, "output": 5.00},
    "sonnet-4.6": {"input": 3.00, "output": 15.00},
    "opus-4.7": {"input": 5.00, "output": 25.00},
    # legacy / earlier tier ids — best-effort match
    "haiku": {"input": 1.00, "output": 5.00},
    "sonnet": {"input": 3.00, "output": 15.00},
    "opus": {"input": 15.00, "output": 75.00},
}


# ---------------------------------------------------------------------------
# Attribution context (set by crews before kickoff, read by the callback).
# ---------------------------------------------------------------------------

_attribution: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "minions_cost_attribution", default=None
)
_log_path: contextvars.ContextVar[Path] = contextvars.ContextVar(
    "minions_cost_log_path", default=DEFAULT_LOG_PATH
)
# True after the first explicit ``set_log_path()`` — forces JSONL mode in
# tests and any code that pins a specific file.
_force_jsonl: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "minions_cost_force_jsonl", default=False
)


def _use_postgres() -> bool:
    """Decide whether to read/write the Postgres ``cost_log`` table.

    Honors:
      * ``set_log_path()`` having been called → False (test mode).
      * ``MINIONS_LOGS_BACKEND={postgres,json,auto}`` env override.
      * Default ``auto``: True iff a database URL resolves.
    """
    if _force_jsonl.get():
        return False
    import os as _os

    backend = (_os.environ.get("MINIONS_LOGS_BACKEND") or "auto").lower()
    if backend == "postgres":
        return True
    if backend == "json":
        from minions.db.enforcement import guard_store_fallback

        guard_store_fallback("cost_log", backend="jsonl", reason="explicit_json")
        return False
    from minions.db.connection import has_database_url

    if has_database_url():
        return True
    from minions.db.enforcement import guard_store_fallback

    guard_store_fallback("cost_log", backend="jsonl", reason="no_database_url")
    return False


def set_attribution(
    *,
    project: str,
    decision_id: str | None = None,
    role: str | None = None,
    tenant_id: str | None = None,
    founder: bool = False,
) -> None:
    """Attribute the calls that follow to a project.

    ``founder`` is the explicit mark of the founder's own legacy work (#166,
    Dot #795): a trusted founder entrypoint passes it, for a founder
    portfolio manifest (no tenant) or the founder's portfolio and platform
    work. A paid fallback runs unguarded only under it. A tenant call can't
    carry it."""
    if founder and tenant_id:
        raise ValueError("a tenant call is not the founder's own work")
    _attribution.set(
        {
            "project": project,
            "decision_id": str(decision_id or ""),
            "role": role or "",
            "tenant_id": tenant_id or "",
            **({"founder": project} if founder else {}),
        }
    )


def clear_attribution() -> None:
    _attribution.set(None)


def get_attribution() -> dict[str, str]:
    return _attribution.get() or {"project": "", "decision_id": "", "role": "", "tenant_id": ""}


def set_log_path(path: Path) -> None:
    _log_path.set(path)
    _force_jsonl.set(True)


def get_log_path() -> Path:
    return _log_path.get()


# ---------------------------------------------------------------------------
# Pricing.
# ---------------------------------------------------------------------------


# Exact per-model prices (USD per million tokens) registered at runtime, e.g.
# by the LLM failover config (#225) for non-Anthropic fallback models. They
# win over the tier table, so a fallback step is never logged as free when it
# isn't, or as Anthropic-priced when it's free.
_MODEL_PRICING: dict[str, dict[str, float]] = {}


def register_model_pricing(model: str, *, input_per_m: float, output_per_m: float) -> None:
    _MODEL_PRICING[_bare_model(model)] = {"input": input_per_m, "output": output_per_m}


def _bare_model(model: str) -> str:
    """'openai/gemini-3.5-flash-lite' and 'gemini-3.5-flash-lite' price the same."""
    return model.lower().rsplit("/", 1)[-1]


def resolve_tier(model: str) -> str | None:
    """Best-effort tier resolution from a LiteLLM-style model id.

    Examples that should resolve:
      * 'anthropic/claude-haiku-4-5'
      * 'claude-sonnet-4-6'
      * 'opus-4.7'
    """
    m = model.lower().replace("_", "-")
    for key in ("haiku", "sonnet", "opus"):
        if key in m:
            return key
    return None


def estimate_cost_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    *,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
) -> float:
    p = _MODEL_PRICING.get(_bare_model(model))
    if p is None:
        tier = resolve_tier(model)
        if tier is None:
            logger.warning("Cannot estimate cost for unknown model %r", model)
            return 0.0
        normalized = model.lower().replace("_", "-").replace(".", "-")
        pricing_key = "opus-4.7" if "opus-4-7" in normalized else tier
        p = PRICING[pricing_key]
    return (
        (input_tokens + cache_read_tokens * 0.1 + cache_creation_tokens * 1.25) * p["input"]
        + output_tokens * p["output"]
    ) / 1_000_000


# ---------------------------------------------------------------------------
# Append-only JSONL log.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CostEntry:
    timestamp: datetime
    project: str
    decision_id: str
    role: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    tenant_id: str | None = None
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    # The run this call belongs to (openspec run-records D2); filled from
    # ``runs.api.current_run()`` when the entry is appended.
    run_id: str | None = None
    # One Source of Truth PR 5 task 5 — the canonical ledger definition.
    # Every entry has a stable identity (``entry_id``, assigned at append
    # when the caller didn't set one) and a kind:
    #   "final"      — the settled cost of a call (the default; legacy
    #                  entries without a kind are finals).
    #   "estimate"   — a provisional figure, REPLACED by the final that
    #                  names it in ``supersedes``; a superseded estimate
    #                  never counts (no double-counting).
    #   "correction" — an adjustment delta naming the entry it corrects
    #                  in ``corrects``. Corrections are new entries,
    #                  never edits: the ledger is append-only.
    # A retry of the same call is a separate entry under the same
    # run/entry lineage (same run_id), counted once per actual call.
    entry_id: str | None = None
    kind: str = "final"
    supersedes: str | None = None
    corrects: str | None = None
    # #166 settlement: the budget hold this row belongs to, and whether its
    # lineage can be trusted. Both are stamps the writer settles when the
    # row is written (budget_holds.lineage); a caller's values are ignored.
    # The ledger is then the one exact record of which spend each hold
    # consumed (budget_holds.committed).
    hold_id: str | None = None
    lineage: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(),
            "project": self.project,
            "decision_id": self.decision_id,
            "role": self.role,
            "model": self.model,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
            **({"tenant_id": self.tenant_id} if self.tenant_id else {}),
            **({"cache_read_tokens": self.cache_read_tokens} if self.cache_read_tokens else {}),
            **(
                {"cache_creation_tokens": self.cache_creation_tokens}
                if self.cache_creation_tokens
                else {}
            ),
            **({"run_id": self.run_id} if self.run_id else {}),
            **({"entry_id": self.entry_id} if self.entry_id else {}),
            **({"kind": self.kind} if self.kind != "final" else {}),
            **({"supersedes": self.supersedes} if self.supersedes else {}),
            **({"corrects": self.corrects} if self.corrects else {}),
            **({"hold_id": self.hold_id} if self.hold_id else {}),
            **({"lineage": self.lineage} if self.lineage else {}),
        }


def _with_current_run(entry: CostEntry) -> CostEntry:
    """Meter the call to the run it happens in, so spend reconciles per run."""
    if entry.run_id is not None:
        return entry
    from minions.runs.api import current_run

    run = current_run()
    if run is None or run.run.tenant_id == "unrecorded":
        return entry
    return replace(entry, run_id=str(run.id))


def append_entry(entry: CostEntry, *, path: Path | None = None) -> None:
    entry = _with_current_run(entry)
    # An id the caller supplied is checked for a duplicate; one assigned
    # here is fresh and needs no check (budget_holds.lineage).
    fresh_id = entry.entry_id is None
    if entry.entry_id is None:
        from uuid import uuid4

        entry = replace(entry, entry_id=str(uuid4()))
    # Task 5 (budget holds): a call made under a hold writes its cost row
    # and raises the hold's consumed amount in one write. The row is
    # written exactly as it would be otherwise.
    from minions.budget_holds.active import active_hold_store

    held = active_hold_store()
    if held is not None and path is None:
        hold_id, store = held
        store.record_spend(hold_id, entry, now=datetime.now(tz=UTC), fresh_id=fresh_id)
        return
    # Explicit path overrides everything → JSONL mode.
    if path is None and _use_postgres():
        _pg_append(entry, fresh_id=fresh_id)
        return
    json_write(path or get_log_path(), entry, requested=None, fresh_id=fresh_id)


def json_write(
    p: Path, entry: CostEntry, *, requested: Any, fresh_id: bool = False
) -> CostEntry | None:
    """Write one cost row to the JSON ledger at ``p``, its hold and lineage
    settled by the one rule (``budget_holds.lineage``). Returns the row
    written, or None for an identical replay. ``requested`` is the live hold
    the row is written under, from the hold store only."""
    from minions.budget_holds import lineage

    with lineage.JSON_LOCK:
        ref = lineage.parent_ref(entry)
        rows = read_log(p) if (not fresh_id or entry.supersedes or entry.corrects) else []
        tenant = canonical_tenant(entry.tenant_id)

        def mine(e: CostEntry, eid: str | None) -> bool:
            return bool(eid) and e.entry_id == eid and canonical_tenant(e.tenant_id) == tenant

        out = lineage.resolve(
            entry,
            requested=requested,
            same_id=[] if fresh_id else [e for e in rows if mine(e, entry.entry_id)],
            parents=[e for e in rows if mine(e, ref)],
        )
        if out.row is None:
            return None
        if out.collision:
            logger.warning("cost entry %s collides; recorded as ambiguous", entry.entry_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a") as f:
            f.write(json.dumps(out.row.to_dict()) + "\n")
        return out.row


def canonical_tenant(tenant_id: object) -> str:
    """One spelling of a tenant id (#796): a UUID in any form Postgres
    accepts (upper case, no hyphens, braces) becomes its canonical string;
    anything else is stripped and lower-cased; none is ""."""
    if tenant_id is None:
        return ""
    raw = str(tenant_id).strip()
    if not raw:
        return ""
    from uuid import UUID

    try:
        return str(UUID(raw))
    except ValueError:
        return raw.lower()


def entry_from_dict(d: dict[str, Any]) -> CostEntry:
    """A cost row from its JSON form (a ledger line or a Postgres payload)."""
    return CostEntry(
        timestamp=datetime.fromisoformat(d["timestamp"]),
        project=d.get("project", ""),
        decision_id=d.get("decision_id", ""),
        role=d.get("role", ""),
        model=d.get("model", ""),
        input_tokens=int(d.get("input_tokens", 0)),
        output_tokens=int(d.get("output_tokens", 0)),
        cost_usd=float(d.get("cost_usd", 0.0)),
        tenant_id=d.get("tenant_id") or None,
        cache_read_tokens=int(d.get("cache_read_tokens", 0)),
        cache_creation_tokens=int(d.get("cache_creation_tokens", 0)),
        run_id=d.get("run_id") or None,
        entry_id=d.get("entry_id") or None,
        kind=str(d.get("kind") or "final"),
        supersedes=d.get("supersedes") or None,
        corrects=d.get("corrects") or None,
        hold_id=d.get("hold_id") or None,
        lineage=d.get("lineage") or None,
    )


def read_log(path: Path | None = None, *, tenant_id: str | None = None) -> list[CostEntry]:
    if path is None and _use_postgres():
        return _pg_read_log(tenant_id=tenant_id)
    p = path or get_log_path()
    if not p.exists():
        return []
    out: list[CostEntry] = []
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            d = json.loads(line)
            entry = entry_from_dict(d)
            if tenant_id is not None and canonical_tenant(entry.tenant_id) != canonical_tenant(
                tenant_id
            ):
                continue
            out.append(entry)
        except (ValueError, KeyError):
            continue  # skip malformed lines, never crash the cron
    return out


def _pg_append(entry: CostEntry, *, fresh_id: bool = False) -> None:
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        pg_insert(cur, entry, fresh_id=fresh_id)


def pg_insert(
    cur: Any, entry: CostEntry, *, requested: Any = None, fresh_id: bool = False
) -> CostEntry | None:
    """Write one cost-log row through ``cur``, in the caller's transaction.

    The one place a cost row is written to Postgres; a budget hold's
    settlement (:mod:`minions.budget_holds`) calls it inside the same
    transaction that raises the hold's consumed amount, with ``requested``
    the live hold. The row's hold and lineage are settled by the one rule
    (``budget_holds.lineage``) under transaction advisory locks on the
    tenant's entry ids, so two writers of one id serialize. Returns the row
    written, or None for an identical replay."""
    from minions.budget_holds import lineage

    # Lock and look up under the tenant the row will be stored with: the
    # column's own default (the scoped tenant, else the founder's) when the
    # entry names none, in its canonical spelling (#796).
    entry = replace(entry, tenant_id=_stored_tenant(cur, entry.tenant_id))
    for key in lineage.lock_keys(entry, fresh_id=fresh_id):
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (key,))
    ref = lineage.parent_ref(entry)

    def recorded(eid: str | None) -> list[CostEntry]:
        """The rows stored under ``eid`` in the tenant, read from the
        authoritative columns, with the payload for what only it holds
        (kind, references, stamps): a legacy row's payload can lack the
        tenant the column defaulted to (Dot, #796 r3)."""
        if not eid:
            return []
        cur.execute(
            "SELECT payload, tenant_id::text, project, ts, cost_usd, model, role, "
            "decision_id, in_tokens, out_tokens, run_id::text FROM cost_log "
            "WHERE tenant_id IS NOT DISTINCT FROM %s::uuid "
            "AND payload->>'entry_id' = %s ORDER BY id",
            (entry.tenant_id, eid),
        )
        out: list[CostEntry] = []
        for r in cur.fetchall():
            if not isinstance(r[0], dict):
                continue
            base = entry_from_dict({"timestamp": r[3].isoformat(), **r[0]})
            out.append(
                replace(
                    base,
                    tenant_id=canonical_tenant(r[1]) or None,
                    project=r[2] or "",
                    timestamp=r[3],
                    cost_usd=float(r[4]),
                    model=r[5] or "",
                    role=r[6] or "",
                    decision_id=r[7] or "",
                    input_tokens=int(r[8] or 0),
                    output_tokens=int(r[9] or 0),
                    run_id=r[10] or None,
                )
            )
        return out

    out = lineage.resolve(
        entry,
        requested=requested,
        same_id=[] if fresh_id else recorded(entry.entry_id),
        parents=recorded(ref),
    )
    if out.row is None:
        return None
    if out.collision:
        logger.warning("cost entry %s collides; recorded as ambiguous", entry.entry_id)
    _pg_insert_row(cur, out.row)
    return out.row


def _stored_tenant(cur: Any, tenant_id: str | None) -> str | None:
    """The tenant a cost row is stored under: the entry's own, else what the
    column's default gives in this session (the scoped tenant, else the
    founder's), in canonical spelling; None only if the column has none."""
    if tenant_id:
        return canonical_tenant(tenant_id) or None
    cur.execute(
        "SELECT pg_get_expr(d.adbin, d.adrelid) FROM pg_attrdef d "
        "JOIN pg_attribute a ON a.attrelid = d.adrelid AND a.attnum = d.adnum "
        "WHERE d.adrelid = 'cost_log'::regclass AND a.attname = 'tenant_id'"
    )
    row = cur.fetchone()
    if not row or not row[0]:
        return None
    # The expression is the table's own column default, read from the catalog.
    cur.execute(f"SELECT ({row[0]})::text")
    got = cur.fetchone()
    return canonical_tenant(got[0]) or None if got and got[0] else None


def _pg_insert_row(cur: Any, entry: CostEntry) -> None:
    """The INSERT itself, for a row already stamped by ``pg_insert``."""
    from minions.db.identity import writer_payload

    # PR 5 task 10: billing writes carry the writer stamp (migration 0055).
    stamp = writer_payload(backend="postgres")
    if entry.tenant_id is not None:
        cur.execute(
            """
            INSERT INTO cost_log (
                ts, project, role, decision_id, model,
                in_tokens, out_tokens, cost_usd, payload, tenant_id, run_id,
                writer_fleet, writer_commit, writer_db
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s, %s)
            """,
            (
                entry.timestamp,
                entry.project or None,
                entry.role or None,
                entry.decision_id or None,
                entry.model,
                entry.input_tokens,
                entry.output_tokens,
                round(entry.cost_usd, 6),
                json.dumps(entry.to_dict()),
                entry.tenant_id,
                entry.run_id,
                stamp["fleet"],
                stamp["commit"],
                stamp["db"],
            ),
        )
        return
    cur.execute(
        """
        INSERT INTO cost_log (
            ts, project, role, decision_id, model,
            in_tokens, out_tokens, cost_usd, payload, run_id,
            writer_fleet, writer_commit, writer_db
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
        """,
        (
            entry.timestamp,
            entry.project or None,
            entry.role or None,
            entry.decision_id or None,
            entry.model,
            entry.input_tokens,
            entry.output_tokens,
            round(entry.cost_usd, 6),
            json.dumps(entry.to_dict()),
            entry.run_id,
            stamp["fleet"],
            stamp["commit"],
            stamp["db"],
        ),
    )


def _pg_read_log(*, tenant_id: str | None = None) -> list[CostEntry]:
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        query = (
            "SELECT ts, project, role, decision_id, model, "
            "in_tokens, out_tokens, cost_usd, tenant_id, payload FROM cost_log"
        )
        params: tuple[str, ...] = ()
        if tenant_id is not None:
            query += " WHERE tenant_id = %s"
            params = (tenant_id,)
        cur.execute(query + " ORDER BY ts ASC", params)
        rows = cur.fetchall()
    return [
        CostEntry(
            timestamp=row[0],
            project=row[1] or "",
            role=row[2] or "",
            decision_id=row[3] or "",
            model=row[4],
            input_tokens=int(row[5] or 0),
            output_tokens=int(row[6] or 0),
            cost_usd=float(row[7] or 0.0),
            tenant_id=row[8],
            cache_read_tokens=int((row[9] or {}).get("cache_read_tokens", 0)),
            cache_creation_tokens=int((row[9] or {}).get("cache_creation_tokens", 0)),
            run_id=(row[9] or {}).get("run_id") or None,
            entry_id=(row[9] or {}).get("entry_id") or None,
            kind=str((row[9] or {}).get("kind") or "final"),
            supersedes=(row[9] or {}).get("supersedes") or None,
            corrects=(row[9] or {}).get("corrects") or None,
            hold_id=(row[9] or {}).get("hold_id") or None,
            lineage=(row[9] or {}).get("lineage") or None,
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Aggregation — THE canonical ledger definition (PR 5 task 5).
#
# One definition, named once, used by every total in Python and mirrored
# in web/lib/runs.ts (tenantSpendSnapshot):
#   * Reporting timezone: UTC. Day = UTC calendar day; week = Monday
#     00:00 UTC to the next Monday 00:00 UTC.
#   * Totals sum EFFECTIVE entries only: an estimate superseded by a
#     final is excluded (the final replaces it — never both); finals
#     and corrections count at face value; corrections are deltas, so
#     the corrected total is original + correction.
#   * Totals reconcile PRE-rounding: entries are summed at full
#     precision and rounded only where a total is displayed. (The
#     per-entry cost_usd is stored at 6dp — the storage precision, not
#     a display rounding.)
# Before this definition, surfaces summed the raw log with different
# windows and fallbacks, which is how one tenant's lifetimes could read
# as three different value sets in a single day with no work underneath.
# ---------------------------------------------------------------------------

REPORTING_TIMEZONE = "UTC"
WEEK_BOUNDARY = "Monday 00:00 UTC"


def effective_entries(entries: list[CostEntry]) -> list[CostEntry]:
    """The entries that count toward any total (see the definition above).

    Supersession is within a tenant, as in the SQL twin
    (``budget_holds.committed.effective_cost_sql``): another tenant's final
    naming the same entry id never drops this tenant's estimate (#796)."""

    def tenant(e: CostEntry) -> str:
        return canonical_tenant(e.tenant_id)

    superseded = {(tenant(e), e.supersedes) for e in entries if e.kind == "final" and e.supersedes}
    return [
        e
        for e in entries
        if not (
            e.kind == "estimate"
            and e.entry_id is not None
            and (tenant(e), e.entry_id) in superseded
        )
    ]


def canonical_total(entries: list[CostEntry]) -> float:
    """Sum of effective entries at full precision (round at display only)."""
    return sum(e.cost_usd for e in effective_entries(entries))


def append_correction(
    original: CostEntry, delta_usd: float, *, path: Path | None = None
) -> CostEntry:
    """Append a correction for ``original`` as a NEW entry (never an edit).

    ``delta_usd`` is signed: the corrected total is the original plus
    every correction naming it. The correction inherits the original's
    attribution (project/tenant/run) so per-run totals reconcile.
    """
    correction = replace(
        original,
        timestamp=datetime.now(tz=UTC),
        cost_usd=delta_usd,
        entry_id=None,
        kind="correction",
        supersedes=None,
        corrects=original.entry_id,
    )
    append_entry(correction, path=path)
    return correction


def cost_by_project(
    *,
    since: datetime | None = None,
    path: Path | None = None,
    tenant_id: str | None = None,
) -> dict[str, float]:
    """Sum effective costs per project, optionally filtered to entries on/after ``since``."""
    out: dict[str, float] = {}
    for e in effective_entries(read_log(path, tenant_id=tenant_id)):
        if since is not None and e.timestamp < since:
            continue
        if not e.project:
            continue
        out[e.project] = out.get(e.project, 0.0) + e.cost_usd
    return out


def untagged_cost(*, path: Path | None = None, tenant_id: str | None = None) -> float:
    """Spend logged with no project, e.g. a crew that ran without attribution.

    Sandbox limits count it against the tenant's projects so it can't slip
    past the cap (#166).
    """
    return sum(
        e.cost_usd for e in effective_entries(read_log(path, tenant_id=tenant_id)) if not e.project
    )


def month_to_date_cost(
    project: str,
    *,
    now: datetime | None = None,
    path: Path | None = None,
    tenant_id: str | None = None,
) -> float:
    now = now or datetime.now(tz=UTC)
    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return cost_by_project(since=month_start, path=path, tenant_id=tenant_id).get(project, 0.0)


def week_start_utc(now: datetime) -> datetime:
    """The canonical week boundary: Monday 00:00 UTC of ``now``'s week."""
    from datetime import timedelta

    return (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def week_to_date_cost(
    project: str,
    *,
    now: datetime | None = None,
    path: Path | None = None,
    tenant_id: str | None = None,
) -> float:
    """Cost since the canonical week boundary (Monday 00:00 UTC)."""
    now = now or datetime.now(tz=UTC)
    return cost_by_project(since=week_start_utc(now), path=path, tenant_id=tenant_id).get(
        project, 0.0
    )


# ---------------------------------------------------------------------------
# LiteLLM callback registration.
# ---------------------------------------------------------------------------


def _litellm_cost_callback(
    kwargs: dict[str, Any],
    completion_response: Any,
    start_time: Any,
    end_time: Any,
) -> None:
    """LiteLLM ``success_callback`` — records one CostEntry per LLM call."""
    try:
        model = (kwargs.get("model") or "") if isinstance(kwargs, dict) else ""
        usage = getattr(completion_response, "usage", None)
        if usage is None:
            return
        input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        cost = estimate_cost_usd(model, input_tokens, output_tokens)
        attr = get_attribution()
        entry = CostEntry(
            timestamp=datetime.now(tz=UTC),
            project=attr["project"],
            decision_id=attr["decision_id"],
            role=attr["role"],
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=cost,
            tenant_id=attr.get("tenant_id") or None,
        )
        append_entry(entry)
    except Exception as e:  # noqa: BLE001 — observability must never crash work
        logger.debug("cost callback failed: %s", e)


def _crewai_cost_callback(_source: Any, event: Any) -> None:
    """Record a native CrewAI completion, including its tenant attribution."""
    from crewai.events.event_bus import is_replaying

    if is_replaying():
        return
    usage = event.usage
    if not usage:
        logger.warning("CrewAI completion for model %r has no usage data", event.model)
        return
    if not ({"input_tokens", "prompt_tokens"} & usage.keys()) or not (
        {"output_tokens", "completion_tokens"} & usage.keys()
    ):
        logger.warning("CrewAI completion for model %r has incomplete usage data", event.model)
        return
    model = event.model or ""
    input_tokens = int(usage.get("input_tokens", usage.get("prompt_tokens", 0)) or 0)
    output_tokens = int(usage.get("output_tokens", usage.get("completion_tokens", 0)) or 0)
    cache_read_tokens = int(usage.get("cached_prompt_tokens", 0) or 0)
    cache_creation_tokens = int(usage.get("cache_creation_tokens", 0) or 0)
    uncached_input_tokens = input_tokens - cache_read_tokens - cache_creation_tokens
    if uncached_input_tokens < 0:
        raise ValueError(f"CrewAI completion for model {model!r} has invalid cache token counts")
    if cache_creation_tokens:
        logger.warning(
            "Cache creation costs assume the 5-minute rate; CrewAI does not provide cache TTL"
        )
    attr = get_attribution()
    append_entry(
        CostEntry(
            timestamp=datetime.now(tz=UTC),
            project=attr["project"],
            decision_id=attr["decision_id"],
            role=attr["role"],
            tenant_id=attr.get("tenant_id") or None,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
            cost_usd=estimate_cost_usd(
                model,
                uncached_input_tokens,
                output_tokens,
                cache_read_tokens=cache_read_tokens,
                cache_creation_tokens=cache_creation_tokens,
            ),
        )
    )


def init_cost_tracking(*, log_path: Path | None = None, verbose: bool = False) -> bool:
    """Register the CrewAI cost callback. Idempotent.

    Returns True if registered, False if CrewAI's event API is unavailable.
    """
    if log_path is not None:
        set_log_path(log_path)
    try:
        from crewai.events.event_bus import crewai_event_bus
        from crewai.events.types.llm_events import LLMCallCompletedEvent
    except ImportError:
        logger.warning("CrewAI completion events unavailable; cost tracking disabled")
        return False
    crewai_event_bus.on(LLMCallCompletedEvent)(_crewai_cost_callback)
    if verbose:
        logger.info("cost tracking enabled (log: %s)", get_log_path())
    return True
