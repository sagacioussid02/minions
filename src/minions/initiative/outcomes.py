"""What came of each initiative item, and what the crew does about it
(crew-initiative design §7, #337).

``track_project`` moves a project's open items forward from the decision,
the engineer run and the PR:

- PR merged → ``merged``; PR closed, or the decision rejected → the owner
  declined it (``closed_by_owner``): a learning fact for the proposer, and the
  signature cools off for 30 days;
- a decision that timed out, or a run that stopped before a PR → ``dropped``,
  which frees the slot without counting against the crew;
- a merged PR later reverted → ``reverted``, initiative pauses on the project
  and the owner is told.

No LLM calls. With ``dry_run`` it only reports what it would change.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from minions.initiative.models import (
    OPEN_STATES,
    InitiativeItem,
    InitiativePause,
    ItemState,
)
from minions.models.decision import DecisionStatus
from minions.models.learning import AgentLearningRecord

if TYPE_CHECKING:
    from minions.approval.store_factory import DecisionStoreLike
    from minions.initiative.store import InitiativeStoreLike
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

# A skipped run may be retried; after this long the slot is given back.
SKIP_GRACE = timedelta(days=2)
# How long after a merge a revert is still traced to the item.
REVERT_WINDOW = timedelta(days=30)
# Demotion (design §7): the last 10 outcomes below 60% accepted, for 14 days.
DEMOTION_SAMPLE = 10
DEMOTION_RATE = 0.6
DEMOTION_FOR = timedelta(days=14)

_PR_NUMBER = re.compile(r"/pull/(\d+)")


@dataclass
class Change:
    item: InitiativeItem
    state: ItemState
    reason: str
    pr_url: str | None = None

    def line(self) -> str:
        return f"'{self.item.title}' → {self.state.replace('_', ' ')}: {self.reason}"


@dataclass
class OutcomeDeps:
    initiative_store: InitiativeStoreLike
    decision_store: DecisionStoreLike
    runs: list[Any]  # EngineerRunRecord; listed once by the caller
    learn: Callable[[str, AgentLearningRecord], None]  # (tenant_id, record)
    alert: Callable[[str, str], None]  # (subject, body), to the project's owner
    gh: Any = None
    changes: list[Change] = field(default_factory=list)


def _pr_number(url: str | None) -> int | None:
    m = _PR_NUMBER.search(url or "")
    return int(m.group(1)) if m else None


def _latest_run(runs: list[Any], decision_id: str | None) -> Any:
    mine = [r for r in runs if r.decision_id == decision_id and not r.dry_run]
    return max(mine, key=lambda r: r.completed_at) if mine else None


def _pr_state(deps: OutcomeDeps, run: Any, number: int, url: str) -> str | None:
    """ "merged" / "closed" / "open", live from GitHub when we can ask."""
    if deps.gh is not None:
        try:
            pr = deps.gh.get_pull_request(number)
            return "merged" if pr.merged or pr.merged_at else str(pr.state)
        except Exception:  # noqa: BLE001 - fall back to the last sync
            logger.warning("initiative: could not read PR #%s", number)
    # The synced state belongs to the run's own PR, not to a successor's.
    return run.pr_state if run is not None and run.pr_url == url else None


def _owner_comment(gh: Any, number: int) -> str | None:
    """The last thing a person (not a bot, not the crew) said on the PR."""
    if gh is None:
        return None
    try:
        comments = gh.list_issue_comments(number=number)
    except Exception:  # noqa: BLE001
        return None
    for c in reversed(comments):
        body = " ".join(str(c.get("body") or "").split())
        if not body or str(c.get("user") or "").endswith("[bot]"):
            continue
        if body.startswith("🤖") or "Minions-Decision-Id" in body:
            continue
        return body[:200]
    return None


def next_state(item: InitiativeItem, deps: OutcomeDeps, now: datetime) -> Change | None:
    """Where an open item has got to, or None when nothing changed."""
    decision = deps.decision_store.get(item.decision_id) if item.decision_id else None
    run = _latest_run(deps.runs, item.decision_id)
    url = run and (run.superseded_by_pr_url or run.pr_url)
    number = _pr_number(url)

    if url and number is not None:
        state = _pr_state(deps, run, number, url)
        if state == "merged":
            return Change(item, "merged", f"PR #{number} merged", url)
        if state == "closed":
            if run.superseded_at is not None and not run.superseded_by_pr_url:
                return Change(item, "dropped", f"the crew replaced PR #{number}", url)
            said = _owner_comment(deps.gh, number)
            return Change(item, "closed_by_owner", said or f"PR #{number} was closed", url)
        if item.state != "pr_open":
            return Change(item, "pr_open", f"PR #{number} is open", url)
        return None

    if decision is not None and decision.status == DecisionStatus.REJECTED:
        reason = decision.resolved_reason or ""
        if reason.startswith("timeout"):
            return Change(item, "dropped", "no answer before the approval expired")
        return Change(item, "closed_by_owner", reason or "rejected")
    if run is not None and run.skipped and now - run.completed_at > SKIP_GRACE:
        return Change(item, "dropped", f"the run stopped: {run.skip_reason or 'no reason'}"[:300])
    approved = decision is not None and decision.status in (
        DecisionStatus.APPROVED,
        DecisionStatus.EXECUTED,
    )
    if approved and item.state == "proposed":
        return Change(item, "started", "approved")
    return None


def _decline_fact(change: Change) -> AgentLearningRecord:
    item = change.item
    return AgentLearningRecord(
        agent_id=f"{item.proposer_role}@{item.project}",
        role=item.proposer_role,
        project=item.project,
        kind="process",
        fact=f"The owner declined the {item.kind} '{item.title}': {change.reason}"[:500],
        source_type="initiative",
        source_id=str(item.id),
        confidence="high",
    )


def reverts(items: list[InitiativeItem], manifest: Manifest, deps: OutcomeDeps,
            now: datetime) -> list[Change]:  # fmt: skip
    """Merged items whose PR has since been reverted. Both GitHub's Revert
    button and Site Sentry's revert PR use a ``revert-<n>-…`` branch."""
    merged = [
        i
        for i in items
        if i.state == "merged"
        and _pr_number(i.pr_url) is not None
        and i.resolved_at is not None
        and now - i.resolved_at <= REVERT_WINDOW
    ]
    if not merged or deps.gh is None:
        return []
    try:
        recent = deps.gh.list_merged_pull_requests(
            base=manifest.source.default_branch, since=now - REVERT_WINDOW, until=now, limit=100
        )
    except Exception:  # noqa: BLE001 - next run will look again
        logger.warning("initiative: could not list merged PRs for %s", manifest.name)
        return []
    out: list[Change] = []
    for item in merged:
        number = _pr_number(item.pr_url)
        undo = next((p for p in recent if p["head"].startswith(f"revert-{number}-")), None)
        if undo is not None:
            out.append(Change(item, "reverted", f"PR #{number} was reverted by #{undo['number']}"))
    return out


def track_project(
    manifest: Manifest,
    tenant_id: str,
    deps: OutcomeDeps,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
) -> list[Change]:
    """Move one project's items forward. Never raises for one bad item."""
    now = now or datetime.now(UTC)
    items = deps.initiative_store.list_for_project(tenant_id, manifest.name, limit=200)
    changes: list[Change] = []
    for item in items:
        if item.state not in OPEN_STATES:
            continue
        try:
            change = next_state(item, deps, now)
        except Exception:  # noqa: BLE001
            logger.exception("initiative: could not track item %s", item.id)
            continue
        if change is not None:
            changes.append(change)
    changes += reverts(items, manifest, deps, now)
    if dry_run:
        return changes
    for change in changes:
        deps.initiative_store.update(
            change.item.id,
            state=change.state,
            reason=change.reason,
            pr_url=change.pr_url,
            now=now,
        )
        try:
            _react(change, manifest, tenant_id, deps, now)
        except Exception:  # noqa: BLE001 - the state is recorded either way
            logger.exception("initiative: follow-up for item %s failed", change.item.id)
    deps.changes += changes
    return changes


def _react(
    change: Change, manifest: Manifest, tenant_id: str, deps: OutcomeDeps, now: datetime
) -> None:
    if change.state == "closed_by_owner":
        deps.learn(tenant_id, _decline_fact(change))
    elif change.state == "reverted":
        why = f"'{change.item.title}': {change.reason}"
        deps.initiative_store.pause(
            InitiativePause(tenant_id=tenant_id, project=manifest.name, reason=why, paused_at=now)
        )
        deps.alert(
            f"Crew initiative paused on {manifest.name}",
            f"Work the crew took on by itself was reverted.\n\n{why}\n\n"
            "Nothing new starts on this project until you resume it:\n"
            f"minions initiative resume {manifest.name}",
        )


def demoted(outcomes: list[InitiativeItem], now: datetime | None = None) -> bool:
    """``outcomes`` newest first. True when ``auto`` should be ``default_yes``."""
    now = now or datetime.now(UTC)
    last = outcomes[:DEMOTION_SAMPLE]
    if len(last) < DEMOTION_SAMPLE:
        return False
    rate = sum(1 for i in last if i.state == "merged") / len(last)
    newest = last[0].resolved_at
    return rate < DEMOTION_RATE and newest is not None and now - newest <= DEMOTION_FOR


@dataclass(frozen=True)
class Scorecard:
    project: str
    proposed: int = 0
    started: int = 0
    merged: int = 0
    declined: int = 0
    reverted: int = 0
    spend_usd: float = 0.0
    paused: str | None = None
    demoted: bool = False

    @property
    def empty(self) -> bool:
        return (
            not (self.proposed or self.merged or self.declined or self.reverted or self.spend_usd)
            and self.paused is None
        )

    def line(self) -> str:
        text = (
            f"- **{self.project}**: {self.proposed} proposed · {self.started} started · "
            f"{self.merged} merged · {self.declined} declined · {self.reverted} reverted · "
            f"${self.spend_usd:.2f}"
        )
        if self.demoted:
            text += " · asking before it starts (low acceptance)"
        if self.paused:
            text += f" · **paused**: {self.paused}"
        return text


def scorecard(
    project: str,
    tenant_id: str,
    initiative_store: InitiativeStoreLike,
    costs: list[Any],  # CostEntry
    *,
    now: datetime | None = None,
    days: int = 7,
) -> Scorecard:
    """``proposed``/``started`` count items filed in the window; ``merged``,
    ``declined`` and ``reverted`` count items that ended that way in it."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    items = initiative_store.list_for_project(tenant_id, project, limit=200)
    filed = [i for i in items if i.created_at >= since and i.state not in ("dropped", "deferred")]
    # An item dropped after it was filed (timed out, run stopped) was proposed.
    filed += [i for i in items if i.created_at >= since and i.state == "dropped" and i.decision_id]

    def ended(state: ItemState) -> int:
        return sum(
            1
            for i in items
            if i.state == state and i.resolved_at is not None and i.resolved_at >= since
        )

    decisions = {i.decision_id for i in items if i.decision_id}
    spend = sum(
        c.cost_usd
        for c in costs
        if c.project == project
        and _at(c.timestamp) >= since
        and (str(c.role or "").startswith("initiative:") or c.decision_id in decisions)
    )
    pause = initiative_store.paused(tenant_id, project)
    return Scorecard(
        project=project,
        proposed=len(filed),
        started=sum(1 for i in filed if i.state != "proposed" and i.state != "dropped"),
        merged=ended("merged"),
        declined=ended("closed_by_owner"),
        reverted=ended("reverted"),
        spend_usd=spend,
        paused=pause.reason if pause else None,
        demoted=demoted(initiative_store.recent_outcomes(tenant_id, project, limit=10), now),
    )


def _at(ts: Any) -> datetime:
    value = ts if isinstance(ts, datetime) else datetime.fromisoformat(str(ts))
    return value if value.tzinfo else value.replace(tzinfo=UTC)
