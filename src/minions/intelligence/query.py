"""The one scoped read of project intelligence (beta-project-intelligence I-4, I-5).

Every role reads project facts through :func:`query`, which names the
baseline it answered from. Scoping comes first: the caller's tenant and
project (from the authenticated context, never from the request) must own
the baseline, the cursor and every fact ID it supplies, or nothing is
returned. A run pins its baseline at start (:func:`pin`) and keeps it, so a
refresh promoted mid-run never changes what a running meeting or chat reads.

Ranking is by role: each role sees its own domains first. Room is reserved
for unresolved risks (the evidence behind :func:`collect.findings`), and
restricted facts are withheld and counted as a gap, never rendered.

Nothing calls this yet; wiring each consumer (crew context, planner profile,
initiative, goal meeting, direction, HQ, web chat) is task 6's second half.
"""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from minions.intelligence.collect import DOMAINS, findings
from minions.intelligence.model import Baseline, Fact
from minions.intelligence.store import IntelligenceStoreLike

#: Which domains each role reads first. A role not listed reads in DOMAINS order.
ROLE_DOMAINS: dict[str, tuple[str, ...]] = {
    "po": ("product", "backlog", "devops"),
    "manager": ("backlog", "product", "devops"),
    "principal": ("architecture", "code", "tests", "security"),
    "engineer": ("code", "tests", "architecture", "devops"),
    "qa": ("tests", "devops", "code"),
    "devops": ("devops", "infrastructure", "tests", "security"),
    "security": ("security", "code", "devops"),
}

DEFAULT_LIMIT = 20
#: Of each page, at most this many places go to unresolved risks first.
RISK_ROOM = 5


@dataclass(frozen=True)
class Item:
    fact_id: str
    domain: str
    subject: str
    value: Any
    kind: str
    classification: str
    citation: str
    stale: bool
    risk: bool = False
    # company-knowledge K-3: when the fact was observed (its freshness).
    observed_at: datetime | None = None


@dataclass(frozen=True)
class QueryResult:
    baseline_id: str
    version: int
    items: tuple[Item, ...]
    gaps: tuple[str, ...]
    freshness: datetime | None
    cursor: str | None
    withheld: int = 0
    labels: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class Pin:
    """The baseline a run reads for its whole life."""

    tenant_id: str
    project_id: str
    generation: int
    baseline_id: str
    version: int


def pin(
    store: IntelligenceStoreLike, *, tenant_id: str, project_id: str, generation: int
) -> Pin | None:
    """The current baseline for a run starting now, or None if there is none."""
    cur = store.current(tenant_id, project_id, generation)
    if cur is None:
        return None
    return Pin(tenant_id, project_id, generation, cur.baseline_id, cur.version)


def drift(store: IntelligenceStoreLike, p: Pin) -> int | None:
    """The newer current version, when one was promoted after the run pinned
    (HQ shows both), else None."""
    cur = store.current(p.tenant_id, p.project_id, p.generation)
    return cur.version if cur is not None and cur.baseline_id != p.baseline_id else None


def _cursor(tenant_id: str, project_id: str, baseline_id: str, offset: int) -> str:
    raw = json.dumps({"t": tenant_id, "p": project_id, "b": baseline_id, "o": offset})
    return base64.urlsafe_b64encode(raw.encode()).decode()


def _offset(cursor: str | None, tenant_id: str, project_id: str, baseline_id: str) -> int | None:
    """The cursor's offset, or None when it is not this scope's cursor."""
    if cursor is None:
        return 0
    try:
        d = json.loads(base64.urlsafe_b64decode(cursor.encode()))
    except (ValueError, binascii.Error):
        return None
    if not isinstance(d, dict) or (d.get("t"), d.get("p"), d.get("b")) != (
        tenant_id,
        project_id,
        baseline_id,
    ):
        return None
    o = d.get("o")
    return o if isinstance(o, int) and o >= 0 else None


def _citation(f: Fact) -> str:
    src = str(f.locator.get("source", f.evidence_type))
    rev = (f.source_revision or "?")[:12]
    path = f.locator.get("path")
    return f"{src}@{rev}" + (f":{path}" if path else "")


def _rank(role: str, domain: str) -> int:
    order = ROLE_DOMAINS.get(role, ())
    if domain in order:
        return order.index(domain)
    return len(order) + (DOMAINS.index(domain) if domain in DOMAINS else len(DOMAINS))


def query(
    store: IntelligenceStoreLike,
    *,
    tenant_id: str,
    project_id: str,
    baseline_id: str,
    role: str,
    topic: str | None = None,
    fact_ids: Sequence[str] | None = None,
    cursor: str | None = None,
    limit: int = DEFAULT_LIMIT,
) -> QueryResult | None:
    """Facts from one baseline for one role, or None when anything supplied
    is outside the caller's tenant and project."""
    got = store.get_version(baseline_id)
    if got is None:
        return None
    baseline, facts, _scores = got
    if (baseline.tenant_id, baseline.project_id) != (tenant_id, project_id):
        return None
    offset = _offset(cursor, tenant_id, project_id, baseline_id)
    if offset is None:
        return None
    if fact_ids is not None:
        wanted = set(fact_ids)
        if not wanted <= {f.id for f in facts}:
            return None  # an ID from another baseline, project or tenant
        facts = [f for f in facts if f.id in wanted]

    shown = [f for f in facts if f.sensitivity != "restricted"]
    withheld = len(facts) - len(shown)
    if topic:
        t = topic.lower()
        shown = [f for f in shown if t in f.domain.lower() or t in f.subject.lower()]

    risk_ids = {i for r in findings(shown) for i in r.evidence}
    risks = sorted(
        (f for f in shown if f.id in risk_ids), key=lambda f: (_rank(role, f.domain), f.subject)
    )[:RISK_ROOM]
    rest = sorted(
        (f for f in shown if f not in risks), key=lambda f: (_rank(role, f.domain), f.subject)
    )
    ordered = risks + rest
    page = ordered[offset : offset + limit]
    nxt = offset + len(page)
    items = tuple(
        Item(
            fact_id=f.id,
            domain=f.domain,
            subject=f.subject,
            value=f.value,
            kind=f.kind,
            classification=f.classification,
            citation=_citation(f),
            stale=f.stale,
            risk=f.id in risk_ids,
            observed_at=f.observed_at,
        )  # fmt: skip
        for f in page
    )
    return QueryResult(
        baseline_id=baseline.id,
        version=baseline.version,
        items=items,
        gaps=_gaps(baseline, withheld),
        freshness=max((f.observed_at for f in facts), default=None),
        cursor=_cursor(tenant_id, project_id, baseline_id, nxt) if nxt < len(ordered) else None,
        withheld=withheld,
    )


def _gaps(baseline: Baseline, withheld: int) -> tuple[str, ...]:
    gaps = list(baseline.disposition_reasons)
    gaps += [f"{d} is stale" for d, s in sorted(baseline.coverage.items()) if s == "stale"]
    if withheld:
        gaps.append(f"{withheld} restricted fact(s) withheld")
    return tuple(dict.fromkeys(gaps))


def live_label(source: str) -> dict[str, str]:
    """The label for a live read made during a pinned run: a fresh
    observation, not part of the run's baseline."""
    return {"observation": "fresh", "source": source, "not_in_baseline": "true"}


__all__ = [
    "DEFAULT_LIMIT",
    "ROLE_DOMAINS",
    "Item",
    "Pin",
    "QueryResult",
    "drift",
    "live_label",
    "pin",
    "query",
]
