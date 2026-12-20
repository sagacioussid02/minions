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
) -> None:
    _attribution.set(
        {
            "project": project,
            "decision_id": str(decision_id or ""),
            "role": role or "",
            "tenant_id": tenant_id or "",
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
    # Explicit path overrides everything → JSONL mode.
    if path is None and _use_postgres():
        _pg_append(entry)
        return
    p = path or get_log_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as f:
        f.write(json.dumps(entry.to_dict()) + "\n")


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
            entry = CostEntry(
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
            )
            if tenant_id is not None and entry.tenant_id != tenant_id:
                continue
            out.append(entry)
        except (ValueError, KeyError):
            continue  # skip malformed lines, never crash the cron
    return out


def _pg_append(entry: CostEntry) -> None:
    from minions.db.connection import connect

    with connect() as conn, conn.cursor() as cur:
        if entry.tenant_id is not None:
            cur.execute(
                """
                INSERT INTO cost_log (
                    ts, project, role, decision_id, model,
                    in_tokens, out_tokens, cost_usd, payload, tenant_id, run_id
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s)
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
                ),
            )
            return
        cur.execute(
            """
            INSERT INTO cost_log (
                ts, project, role, decision_id, model,
                in_tokens, out_tokens, cost_usd, payload, run_id
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s)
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
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# Aggregation.
# ---------------------------------------------------------------------------


def cost_by_project(
    *,
    since: datetime | None = None,
    path: Path | None = None,
    tenant_id: str | None = None,
) -> dict[str, float]:
    """Sum costs per project, optionally filtered to entries on/after ``since``."""
    out: dict[str, float] = {}
    for e in read_log(path, tenant_id=tenant_id):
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
    return sum(e.cost_usd for e in read_log(path, tenant_id=tenant_id) if not e.project)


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


def week_to_date_cost(
    project: str,
    *,
    now: datetime | None = None,
    path: Path | None = None,
    tenant_id: str | None = None,
) -> float:
    """Cost since the most recent Monday 00:00 UTC."""
    from datetime import timedelta

    now = now or datetime.now(tz=UTC)
    week_start = (now - timedelta(days=now.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    return cost_by_project(since=week_start, path=path, tenant_id=tenant_id).get(project, 0.0)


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
