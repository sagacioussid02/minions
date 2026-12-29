"""Planning reads one pinned knowledge baseline (company-knowledge K-3).

Weekly planning pins the project's current baseline at run start and reads it
only through :func:`minions.intelligence.query.query`. The crew sees a short,
role-ranked "what we know" section with each fact's id; an order may cite
those ids in ``evidence_facts``. After planning, :func:`stamp_knowledge`
checks every cited id against the pinned baseline: an id from another
project, tenant or version is dropped from the order and recorded on the
plan. Never borrowed from another baseline.

Shadow only: an uncited order is still planned, and nothing here changes
approval. The plan records the pinned version and citation coverage, so the
owner and HQ can see what the plan was made from.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from minions.intelligence.query import QueryResult, pin, query
from minions.intelligence.store import IntelligenceStoreLike
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.startup.identity import ProjectRef

#: The planning prompt shows at most this many facts (risks first).
PROMPT_FACTS = 20
#: Every fact the plan may cite is read through query, a page at a time.
_PAGE = 200
_MAX_VALUE = 160


@dataclass(frozen=True)
class KnowledgeContext:
    """What one planning run read, pinned at its start."""

    project: str
    baseline_id: str | None = None
    version: int | None = None
    repo_sha: str | None = None
    note: str = ""
    citable: frozenset[str] = field(default_factory=frozenset)
    gaps: tuple[str, ...] = ()
    withheld: int = 0
    # Why there is no baseline (empty when there is one).
    missing: str = ""

    @property
    def pinned(self) -> bool:
        return self.baseline_id is not None


def _value(v: Any) -> str:
    text = v if isinstance(v, str) else repr(v)
    return text if len(text) <= _MAX_VALUE else text[: _MAX_VALUE - 1] + "…"


def _note(project: str, version: int, shown: QueryResult) -> str:
    lines = [
        f"From the crew's knowledge baseline of {project}, version {version}. Each line "
        "is one fact with its id in brackets. When an order rests on one of these facts, "
        'list its id in that order\'s "evidence_facts". Cite only ids shown here; never '
        "invent one. A fact marked (stale) may be out of date; a fact marked (risk) is an "
        "unresolved risk.",
    ]
    for it in shown.items:
        marks = "".join(x for x, on in ((" (risk)", it.risk), (" (stale)", it.stale)) if on)
        lines.append(f"- [{it.fact_id}] {it.domain}/{it.subject}: {_value(it.value)}{marks}")
    for gap in shown.gaps:
        lines.append(f"- Not known: {gap}")
    return "\n\n## What we know about this project\n" + "\n".join(lines)


def _all_ids(
    store: IntelligenceStoreLike, ref: ProjectRef, baseline_id: str, role: str
) -> frozenset[str] | None:
    ids: set[str] = set()
    cursor: str | None = None
    while True:
        page = query(
            store,
            tenant_id=ref.tenant_id,
            project_id=ref.project_id,
            baseline_id=baseline_id,
            role=role,
            cursor=cursor,
            limit=_PAGE,
        )
        if page is None:
            return None
        ids.update(it.fact_id for it in page.items)
        if page.cursor is None:
            return frozenset(ids)
        cursor = page.cursor


def knowledge_context(
    store: IntelligenceStoreLike, ref: ProjectRef, *, role: str = "manager"
) -> KnowledgeContext:
    """Pin the current baseline and read it for the planning prompt."""
    p = pin(store, tenant_id=ref.tenant_id, project_id=ref.project_id, generation=ref.generation)
    if p is None:
        return KnowledgeContext(ref.name, missing="no knowledge baseline yet")
    shown = query(
        store,
        tenant_id=ref.tenant_id,
        project_id=ref.project_id,
        baseline_id=p.baseline_id,
        role=role,
        limit=PROMPT_FACTS,
    )
    citable = _all_ids(store, ref, p.baseline_id, role)
    if shown is None or citable is None:
        return KnowledgeContext(ref.name, missing="the pinned baseline could not be read")
    got = store.get_version(p.baseline_id)
    repo_sha = got[0].repo_sha if got is not None else None
    return KnowledgeContext(
        project=ref.name,
        baseline_id=p.baseline_id,
        version=p.version,
        repo_sha=repo_sha,
        note=_note(ref.name, p.version, shown),
        citable=citable,
        gaps=shown.gaps,
        withheld=shown.withheld,
    )


def _items(plan: StructuredSprintPlan) -> Iterator[PlanItem]:
    for section in ("features", "bugs", "tech_debt", "ops", "docs"):
        yield from getattr(plan, section)


def stamp_knowledge(
    plan: StructuredSprintPlan, ctx: KnowledgeContext | None
) -> StructuredSprintPlan:
    """Check every order's cited facts against the pinned baseline and stamp
    what the plan was made from. Never blocks: a foreign id is dropped from
    its order and recorded."""
    if ctx is None:
        return plan
    rejected: list[str] = []
    cited = 0
    sections: dict[str, list[PlanItem]] = {}
    for section in ("features", "bugs", "tech_debt", "ops", "docs"):
        kept: list[PlanItem] = []
        for item in getattr(plan, section):
            good = [f for f in item.evidence_facts if f in ctx.citable]
            rejected.extend(f for f in item.evidence_facts if f not in ctx.citable)
            if good:
                cited += 1
            kept.append(
                item
                if good == item.evidence_facts
                else item.model_copy(update={"evidence_facts": good})
            )
        sections[section] = kept
    total = sum(len(v) for v in sections.values())
    stamp: dict[str, Any]
    if not ctx.pinned:
        stamp = {"missing": ctx.missing or "no knowledge baseline"}
        if rejected:
            stamp["rejected"] = sorted(set(rejected))
    else:
        stamp = {
            "baseline_id": ctx.baseline_id,
            "version": ctx.version,
            "repo_sha": ctx.repo_sha,
            "items": total,
            "cited_items": cited,
            "rejected": sorted(set(rejected)),
            "gaps": list(ctx.gaps),
            "withheld": ctx.withheld,
        }
    return plan.model_copy(update={**sections, "knowledge": stamp})


def planning_knowledge(
    manifest: Any, *, dry_run: bool, github_client: Any | None = None
) -> KnowledgeContext | None:
    """Refresh (unless a dry run), then pin, for one planning run. Never
    raises: knowledge is an input to planning, never a reason to skip it.
    None when the project has no identity here (local JSON mode)."""
    try:
        from minions.db.connection import tenant_scope
        from minions.intelligence.live import refresh_quietly, resolve_ref
        from minions.intelligence.store_factory import make_intelligence_store

        ref, _why = resolve_ref(manifest)
        if ref is None:
            return None
        if not dry_run:
            # The same GitHub client planning uses: without it every GitHub
            # source would be a gap and churn a version against the
            # after-merge refresh, which reads them.
            refresh_quietly(manifest, reason="planning", github_client=github_client)
        with tenant_scope(ref.tenant_id):
            return knowledge_context(make_intelligence_store(), ref)
    except Exception as e:  # noqa: BLE001 - plan without it, and say so
        return KnowledgeContext(getattr(manifest, "name", "?"), missing=f"unreadable: {e}"[:200])


__all__ = [
    "PROMPT_FACTS",
    "KnowledgeContext",
    "knowledge_context",
    "planning_knowledge",
    "stamp_knowledge",
]
