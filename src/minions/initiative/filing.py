"""File a proposal as work (crew-initiative design §5–§6, this repo's adapter).

A proposal goes through, in order: dedupe and cool-off (skipped quietly),
grounding (dropped with reasons), the weekly and daily caps (deferred), and
the tier decision. What survives becomes an ``InitiativeItem`` plus a
Decision:

* ``auto``: the Decision is saved approved ("started by the crew") and the
  engineer picks it up on the next execute-approved run;
* ``default_yes``: the Decision waits for the owner and goes ahead at
  ``proceed_after`` if they say nothing;
* ``owner``: the Decision waits for the owner like any other.

Merging is untouched: every change is a draft PR behind the existing gate.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from minions.initiative.grounding import GroundingInputs, grounding_reasons
from minions.initiative.models import (
    InitiativeError,
    InitiativeItem,
    ItemState,
    Signal,
    WorkProposal,
    signature_for,
)
from minions.initiative.score import ScoreInputs, decide
from minions.models.decision import Decision, DecisionStatus, DecisionType

if TYPE_CHECKING:
    from minions.approval.store_factory import DecisionStoreLike
    from minions.initiative.store import InitiativeStoreLike
    from minions.models.manifest import Manifest
    from minions.notify.base import Notifier

logger = logging.getLogger(__name__)

AUTO_REASON = "started by the crew: low-risk, checkable work (crew:auto)"
DEFAULT_YES_REASON = (
    "no owner response in {hours}h; low-risk tier, so the crew went ahead (crew:default-yes)"
)

_DECISION_TYPE = {"bug": DecisionType.BUG, "feature": DecisionType.FEATURE}


@dataclass(frozen=True)
class FilingResult:
    outcome: ItemState | None  # None: skipped without a record (already open, cooling off)
    reason: str
    item: InitiativeItem | None = None
    decision: Decision | None = None


def cited_signals(proposal: WorkProposal, signals: list[Signal]) -> list[Signal]:
    """The signals whose evidence the proposal cites, strongest first."""
    ids = set(proposal.evidence_ids)
    hit = [s for s in signals if any(e.id in ids for e in s.evidence)]
    return sorted(hit, key=lambda s: -s.strength)


def _plan(proposal: WorkProposal, item: InitiativeItem, reasons: tuple[str, ...]) -> str:
    lines = [
        f"## {proposal.title}",
        "",
        proposal.why_now.strip() or "(no reason given)",
        "",
        "### Evidence",
        *[
            f"- `{e.id}` {e.kind} {e.ref}" + (f" — {e.quote}" if e.quote else "")
            for e in item.evidence
        ],
        "",
        "### Done when",
        proposal.acceptance.strip(),
    ]
    if proposal.predicted_paths:
        lines += ["", "### Likely files", *[f"- `{p}`" for p in proposal.predicted_paths]]
    lines += [
        "",
        f"_Crew initiative · tier `{item.tier}` · score {item.score:.2f} · "
        f"proposed by {item.proposer_role}, for {item.delegate_role or 'the crew'}_",
    ]
    if reasons:
        lines.append("_Tier capped by: " + "; ".join(reasons) + "_")
    return "\n".join(lines)


def file_proposal(
    proposal: WorkProposal,
    *,
    manifest: Manifest,
    tenant_id: str,
    grounding: GroundingInputs,
    score_inputs: ScoreInputs,
    initiative_store: InitiativeStoreLike,
    decision_store: DecisionStoreLike,
    notifier: Notifier,
    now: datetime | None = None,
    dry_run: bool = True,
) -> FilingResult:
    """Ground, cap, tier and (unless ``dry_run``) file one proposal."""
    now = now or datetime.now(UTC)
    cfg = manifest.initiative
    cited = cited_signals(proposal, grounding.sweep.signals)
    signature = proposal.signature or (
        cited[0].signature if cited else signature_for("proposal", manifest.name, proposal.title)
    )
    source = proposal.source or (cited[0].source if cited else "triage")
    proposal = proposal.model_copy(update={"signature": signature, "source": source})

    if signature in initiative_store.open_signatures(tenant_id, manifest.name):
        return FilingResult(None, "already open")
    if signature in initiative_store.cooled_signatures(tenant_id, manifest.name, now):
        return FilingResult(None, "the owner declined this recently")

    evidence = [e for s in cited for e in s.evidence if e.id in set(proposal.evidence_ids)]
    item = InitiativeItem(
        tenant_id=tenant_id,
        project=manifest.name,
        signature=signature,
        source=source,
        kind=proposal.kind,
        tier="owner",
        title=proposal.title,
        proposer_role=proposal.proposer_role,
        delegate_role=proposal.delegate_to or None,
        evidence=evidence,
        created_at=now,
    )

    def record(state: ItemState, reason: str) -> FilingResult:
        item.state, item.reason = state, reason
        if not dry_run:
            initiative_store.save(item)
        return FilingResult(state, reason, item)

    reasons = grounding_reasons(proposal, grounding)
    if reasons:
        return record("dropped", "ungrounded: " + "; ".join(reasons))

    week = initiative_store.count_filed_since(tenant_id, now - timedelta(days=7), manifest.name)
    if week >= cfg.max_filed_per_week:
        return record("deferred", f"weekly cap: {week} filed this week")
    day = initiative_store.count_filed_since(tenant_id, now - timedelta(days=1))
    if day >= cfg.max_filed_per_tenant_day:
        return record("deferred", f"daily cap: {day} filed today")

    strength = cited[0].strength if cited else score_inputs.signal_strength
    verdict = decide(
        proposal,
        manifest,
        ScoreInputs(
            acceptance_rate=score_inputs.acceptance_rate,
            signal_strength=strength,
            has_preflight=score_inputs.has_preflight,
            has_charter=score_inputs.has_charter,
            risky_paths=score_inputs.risky_paths,
            demoted=score_inputs.demoted,
        ),
    )
    item.score = verdict.score
    if verdict.tier is None:
        return record("dropped", "; ".join(verdict.reasons))
    item.tier = verdict.tier

    decision = Decision(
        project=manifest.name,
        type=_DECISION_TYPE.get(proposal.kind, DecisionType.OTHER),
        summary=f"Crew initiative: {proposal.title}"[:300],
        rationale=proposal.why_now.strip() or proposal.title,
        diff_or_plan=_plan(proposal, item, verdict.reasons),
        risk="low" if verdict.tier != "owner" else "medium",
        proposer_role=proposal.proposer_role,
        proposer_agent_id=f"{proposal.proposer_role}@{manifest.name}",
        tenant_id=manifest.tenant_id,
        initiative_tier=verdict.tier,
        initiative_item_id=str(item.id),
        proceed_after=(
            now + timedelta(hours=cfg.default_yes_hours) if verdict.tier == "default_yes" else None
        ),
        created_at=now,
    )
    item.decision_id = str(decision.id)
    if dry_run:
        item.state = "started" if verdict.tier == "auto" else "proposed"
        return FilingResult(item.state, f"would file as {verdict.tier}", item, decision)

    try:
        initiative_store.save(item)
    except InitiativeError:
        return FilingResult(None, "already open")

    if verdict.tier == "auto":
        decision.status = DecisionStatus.APPROVED
        decision.resolved_at = now
        decision.resolved_reason = AUTO_REASON
        decision_store.save(decision)
        initiative_store.update(item.id, state="started", decision_id=str(decision.id), now=now)
        item.state = "started"
        try:  # the owner hears about it, but it doesn't wait for them
            notifier.notify_decision_resolved(decision)
        except Exception:  # noqa: BLE001
            logger.warning("initiative: could not tell the owner about %s", decision.id)
        return FilingResult("started", "filed as auto", item, decision)

    from minions.approval.service import NotificationError, submit_for_approval

    try:
        submit_for_approval(decision, store=decision_store, notifier=notifier)  # type: ignore[arg-type]
    except NotificationError:
        logger.warning("initiative: %s is waiting, but the owner wasn't told", decision.id)
    return FilingResult("proposed", f"filed as {verdict.tier}", item, decision)


def pr_preamble(decision: Decision) -> str:
    """The first lines of an initiative PR: who started it and how to say no."""
    if decision.initiative_tier is None:
        return ""
    decline = (
        "Close this PR to say no; the crew records why and won't propose it again for 30 days."
    )
    reason = decision.resolved_reason or ""
    if decision.initiative_tier == "auto":
        head = "**Started by the crew on its own** (low-risk, checkable work)."
    elif "crew:default-yes" in reason:
        head = "**Started by the crew without owner approval** (low-risk; no answer before the deadline)."
    else:
        head = "**Proposed by the crew** and approved by the owner."
        decline = ""
    return "\n".join(x for x in (head, decline) if x) + "\n\n"
