"""Two-day Agile scrum ritual sweep."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from minions.activity import ActivityEntry, append
from minions.agile.pr_refs import pr_state_line
from minions.agile.store_factory import AgileStoreLike
from minions.approval.store_factory import DecisionStoreLike
from minions.crews.engineer_runs_store_factory import EngineerRunStoreLike
from minions.models.agile import AgileRitualRecord
from minions.models.decision import DecisionStatus
from minions.models.manifest import load_active_manifests
from minions.models.question import QuestionRecord
from minions.questions.ask import NOTHING, ask, blocks_pr
from minions.questions.store_factory import QuestionStoreLike


class ScrumOutcome(BaseModel):
    project: str
    status: Literal["recorded", "unchanged", "error"]
    ritual_id: str | None = None
    blockers: list[str] = Field(default_factory=list)
    next_actions: list[str] = Field(default_factory=list)
    error: str | None = None


class ScrumReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[ScrumOutcome] = Field(default_factory=list)

    @property
    def recorded(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "recorded")

    @property
    def unchanged(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "unchanged")

    @property
    def errored(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "error")


def run_scrum(
    *,
    projects_dir: Path,
    store: DecisionStoreLike,
    engineer_runs_store: EngineerRunStoreLike,
    agile_store: AgileStoreLike,
    questions_store: QuestionStoreLike | None = None,
    activity_log_path: Path | None = None,
    now: datetime | None = None,
    dry_run: bool = False,
    projects: list[str] | None = None,
) -> ScrumReport:
    now = now or datetime.now(tz=UTC)
    period_start = now - timedelta(days=2)
    manifests = load_active_manifests(projects_dir)
    if projects:
        wanted = {p.lower() for p in projects}
        manifests = {
            name: manifest for name, manifest in manifests.items() if name.lower() in wanted
        }
    outcomes: list[ScrumOutcome] = []

    for project, manifest in sorted(manifests.items()):
        try:
            # Decision/questions store rows key by manifest.name (the plain
            # display name), not this loop's dict key — which is a compound
            # "tenant_id:project" for tenant manifests (see load_tenant_manifests).
            # Two tenants can independently pick the same display name, so
            # also match tenant_id where the record carries one (Decision,
            # EngineerRunRecord) — QuestionRecord doesn't yet, a known gap.
            lookup_name = manifest.name
            decisions = [
                d
                for d in store.list_all()
                if d.project == lookup_name
                and d.tenant_id == manifest.tenant_id
                and d.created_at >= period_start
            ]
            # Two slices of the same store. `runs` is the ritual's 2-day
            # activity window — decisions and blockers are period-scoped by
            # design. `all_runs` is the unwindowed set: the PR-state line
            # and open_pr_count state *current* PR state, so they must be
            # built from every run for the project, the same basis flow
            # control's distinct_open_pr_count uses (RCA #3 S2 — a windowed
            # slice here made a project with open PRs last touched >2 days
            # ago report "PRs open: none").
            all_runs = [
                r
                for r in engineer_runs_store.list_by_project(lookup_name)
                if r.tenant_id == manifest.tenant_id
            ]
            runs = [r for r in all_runs if r.completed_at >= period_start]
            questions = (
                [q for q in questions_store.list_all() if q.project == lookup_name]
                if questions_store is not None
                else []
            )
            open_questions = [q for q in questions if q.live]
            # #393: two labelled slices, never one bare number. "Live" spans
            # the whole question lifecycle — questions for other roles, and
            # ones the operator already answered that await crew judgment.
            # The operator's slice is only the unanswered ones addressed to
            # them; no surface may present the live total as waiting on them.
            waiting_on_operator = [
                q for q in open_questions if q.target_role == "operator" and q.answer is None
            ]
            history = _scrum_history(agile_store, project)
            prior = _prior_blockers(history)
            items = _blocker_items(
                decisions, runs, open_questions, now=now,
                max_retries=manifest.flow_control.max_retries_per_pr,
            )  # fmt: skip
            if questions_store is not None and not dry_run:
                # question-deadlines D6: a blocker the crew can't clear becomes
                # the PO's question; one stuck three scrums running is judged now.
                _raise_to_po(
                    items, prior, open_questions, questions_store, lookup_name, now,
                    history=history,
                )  # fmt: skip
                _judge_now(items, prior, questions_store, now, history=history)
            blockers = [b.text for b in items]
            next_actions = _next_actions(decisions, items)
            summary = _summary(
                lookup_name, decisions, all_runs, open_questions, blockers, next_actions,
                waiting_on_operator=len(waiting_on_operator),
            )  # fmt: skip
            if _unchanged_since_last(agile_store, project, summary, blockers, next_actions):
                # Beta design rule 5: a scrum that would repeat the last one
                # writes nothing. Escalation still ran above, by elapsed time.
                outcomes.append(
                    ScrumOutcome(
                        project=project,
                        status="unchanged",
                        blockers=blockers,
                        next_actions=next_actions,
                    )
                )
                continue
            record = AgileRitualRecord(
                project=project,
                ritual="scrum",
                period_start=period_start,
                period_end=now,
                summary=summary,
                blockers=blockers,
                next_actions=next_actions,
                related_decision_ids=[str(d.id) for d in decisions],
                related_pr_urls=[r.pr_url for r in runs if r.pr_url],
            )
            if not dry_run:
                agile_store.save_ritual(record)
                # Attach the ritual's actual content so the Stage feed renders
                # "demo_three scrum: 14 blockers — <first blocker>. Next: <first action>"
                # instead of the generic "shared a daily scrum update" line.
                extra_payload = {
                    "summary": summary[:280],
                    "blocker_count": len(blockers),
                    "blockers_preview": [b[:180] for b in blockers[:3]],
                    "next_actions_preview": [a[:180] for a in next_actions[:3]],
                    "decisions_count": len(decisions),
                    # Current state, not period activity: count over the
                    # unwindowed set, like the summary's PR line (RCA #3 S2).
                    "open_pr_count": sum(1 for r in all_runs if (r.pr_state or "open") == "open"),
                    # #393: structured question counts, so no surface has to
                    # parse a number back out of the summary prose.
                    "questions_waiting_count": len(waiting_on_operator),
                    "questions_live_count": len(open_questions),
                }
                append(
                    ActivityEntry(
                        timestamp=now,
                        event="scrum_created",
                        run_id=f"scrum-{project}-{uuid.uuid4().hex}",
                        crew="scrum",
                        project=lookup_name,
                        decision_id=str(record.id),
                        agents=("product_owner", "principal_engineer", "manager"),
                        extra=extra_payload,
                        tenant_id=manifest.tenant_id,
                    ),
                    path=activity_log_path,
                )
            outcomes.append(
                ScrumOutcome(
                    project=project,
                    status="recorded",
                    ritual_id=str(record.id),
                    blockers=blockers,
                    next_actions=next_actions,
                )
            )
        except Exception as e:  # noqa: BLE001
            outcomes.append(ScrumOutcome(project=project, status="error", error=str(e)))

    return ScrumReport(
        started_at=now.isoformat(),
        finished_at=datetime.now(tz=UTC).isoformat(),
        outcomes=outcomes,
    )


@dataclass
class _Blocker:
    text: str  # stable across scrums: compared with the last two
    action: str  # who acts, and when
    run: Any = None
    question: QuestionRecord | None = None


def _day(when: datetime | None) -> str:
    return f"{when:%a %b} {when.day}" if when else "soon"


def _question_action(q: QuestionRecord, now: datetime) -> str:
    if q.judgment_queued_at is not None:
        return "The PO's meeting is deciding it now; you'll be told and can override"
    if q.asked_at is None:
        return "The PO takes it on the next sweep and asks you"
    if q.authority == "owner":
        return f"With you (high risk); dropped on {_day(q.decide_at)} unless you answer"
    if q.decide_at is not None and q.decide_at <= now:
        return "The PO decides it on the next sweep"
    return (
        f"The PO asked you on {_day(q.asked_at)}; decides on {_day(q.decide_at)} unless you answer"
    )


def _blocker_items(
    decisions: list[Any],
    runs: list[Any],
    open_questions: list[QuestionRecord],
    *,
    now: datetime,
    max_retries: int = 2,
) -> list[_Blocker]:
    """Every blocker names who acts and when (question-deadlines D6)."""
    items: list[_Blocker] = []
    for run in runs:
        n = run.pr_number or "?"
        owner = run.owner_agent_id or "The PR's engineer"
        tries = f"retry {min(run.followup_attempts + 1, max_retries)} of {max_retries}"
        if run.ci_conclusion == "failure":
            items.append(_Blocker(f"PR #{n} has failing CI", f"{owner} is on it ({tries})", run))
        if run.review_status == "changes_requested":
            items.append(
                _Blocker(f"PR #{n} has changes requested", f"{owner} is on it ({tries})", run)
            )
        elif run.review_status == "conflict_queued":
            items.append(
                _Blocker(f"PR #{n} has a merge conflict", f"{owner} rebases it ({tries})", run)
            )
        elif run.review_status == "merge_blocked":
            items.append(
                _Blocker(
                    f"PR #{n} is crew-approved but blocked by branch protection",
                    f"You: review and merge PR #{n}; only people merge past branch protection",
                    run,
                )
            )
    for decision in decisions:
        if decision.status is DecisionStatus.PENDING:
            items.append(
                _Blocker(
                    f"Decision {str(decision.id)[:8]} is waiting for your approval",
                    f'You: approve or reject "{str(decision.summary)[:80]}" in HQ',
                )
            )
    for q in open_questions[:5]:
        items.append(
            _Blocker(
                f'Question {str(q.id)[:8]}: "{q.question.strip()[:100]}"',
                _question_action(q, now),
                question=q,
            )
        )
    out: list[_Blocker] = []
    seen: set[str] = set()
    for item in items:
        if item.text not in seen:
            seen.add(item.text)
            out.append(item)
    return out


# Beta design rule 5: escalation follows how long a blocker has held the
# work, not how many scrums happened to run. At an hourly cadence the old
# "two scrums" rule raised a PO question within ~2h of a PR blocker and
# forced a paid judgment meeting within ~3h.
RAISE_TO_PO_AFTER = timedelta(hours=48)
JUDGE_NOW_AFTER = timedelta(hours=72)


def _scrum_history(agile_store: AgileStoreLike, project: str) -> list[tuple[datetime, set[str]]]:
    """``(period_end, blockers)`` of this project's scrums, newest first."""
    try:
        rituals = [r for r in agile_store.list_rituals(project) if r.ritual == "scrum"]
    except Exception:  # noqa: BLE001 - without history nothing is raised
        return []
    rituals.sort(key=lambda r: r.period_end, reverse=True)
    return [(r.period_end, set(r.blockers)) for r in rituals]


def _unchanged_since_last(
    agile_store: AgileStoreLike,
    project: str,
    summary: str,
    blockers: list[str],
    next_actions: list[str],
) -> bool:
    """True when this scrum would say exactly what the last one said."""
    try:
        rituals = [r for r in agile_store.list_rituals(project) if r.ritual == "scrum"]
    except Exception:  # noqa: BLE001 - unreadable history: write the scrum
        return False
    if not rituals:
        return False
    last = max(rituals, key=lambda r: r.period_end)
    return (
        last.summary == summary
        and list(last.blockers) == blockers
        and list(last.next_actions) == next_actions
    )


def _prior_blockers(history: list[tuple[datetime, set[str]]]) -> list[set[str]]:
    """The blockers of this project's last two scrums, newest first."""
    return [b for _, b in history[:2]]


def _held_since(text: str, history: list[tuple[datetime, set[str]]]) -> datetime | None:
    """When ``text`` was first seen in the unbroken run of scrums ending
    with the newest one; None when the newest scrum didn't have it."""
    since: datetime | None = None
    for period_end, blockers in history:
        if text not in blockers:
            break
        since = period_end
    return since


def _held_for(text: str, history: list[tuple[datetime, set[str]]], now: datetime) -> timedelta:
    since = _held_since(text, history)
    return now - since if since is not None else timedelta(0)


SCRUM_BLOCKER = "scrum-blocker:"


def _raise_to_po(
    items: list[_Blocker],
    prior: list[set[str]],
    open_questions: list[QuestionRecord],
    questions_store: QuestionStoreLike,
    project: str,
    now: datetime,
    *,
    history: list[tuple[datetime, set[str]]] | None = None,
) -> None:
    """A PR blocker seen in the last scrum too, and holding the work for at
    least ``RAISE_TO_PO_AFTER``, becomes the PO's question, so the deadline
    clock applies to it. Once per blocker while it's live."""
    if not prior:
        return
    live_keys = {q.context for q in open_questions if q.context}
    for item in items:
        if item.run is None or item.question is not None or item.text not in prior[0]:
            continue
        if history is not None and _held_for(item.text, history, now) < RAISE_TO_PO_AFTER:
            continue
        if "branch protection" in item.text:
            continue  # already the owner's own action
        key = f"{SCRUM_BLOCKER}{item.text}"
        if key in live_keys:
            continue
        url = item.run.pr_url
        q = ask(
            project=project,
            asker_role="scrum",
            target_role="product_owner",
            question=(
                f"{item.text} and the crew hasn't cleared it in two scrums. "
                "Give it another round, narrow it, or close it?"
            ),
            why="The same blocker has held this work through two scrums.",
            default=(
                "The Product Owner decides between another round, narrowing it and closing "
                "it, and you're told. Other work goes on."
            ),
            blocks=blocks_pr(url) if url else NOTHING,
            context=key,
            related_pr_url=url,
            created_at=now,
        )
        questions_store.save(q)
        item.action = f"{item.action}; raised to the PO as question {str(q.id)[:8]}"


def _judge_now(
    items: list[_Blocker],
    prior: list[set[str]],
    questions_store: QuestionStoreLike,
    now: datetime,
    *,
    history: list[tuple[datetime, set[str]]] | None = None,
) -> None:
    """A question blocking three scrums running, for at least
    ``JUDGE_NOW_AFTER``, skips its remaining reminders: the PO judges it on
    the next sweep (D6)."""
    if not prior or (history is None and len(prior) < 2):
        return
    for item in items:
        q = item.question
        if q is None or item.text not in prior[0]:
            continue
        if history is None:
            if not all(item.text in p for p in prior):
                continue
        # Elapsed time decides, not the number of scrums: an unchanged scrum
        # writes nothing (rule 5), so the count no longer means anything.
        elif _held_for(item.text, history, now) < JUDGE_NOW_AFTER:
            continue
        if q.authority != "po" or q.asked_at is None or q.judgment_queued_at is not None:
            continue
        if q.decide_at is not None and q.decide_at <= now:
            continue
        q.decide_at = now
        questions_store.save(q)
        item.action = "Blocked three scrums running: the PO decides it on the next sweep"


def _next_actions(decisions: list[Any], items: list[_Blocker]) -> list[str]:
    actions = [f"{b.text}: {b.action}" for b in items]
    if any(d.status is DecisionStatus.APPROVED for d in decisions):
        actions.append("Engineer crew picks up approved Decisions on the next execute sweep")
    if not actions:
        actions.append("Product Owner should identify the next valuable sprint-sized improvement")
    return actions


def _summary(
    project, decisions, pr_runs, open_questions, blockers, next_actions, *, waiting_on_operator: int
) -> str:
    # Name the PRs (#258): a bare "1 merged PR(s)" next to a held PR read as
    # that PR having merged (#255).
    # Label the question slices (#393): the PO persona once cited the bare
    # live total ("18 open questions") to an operator whose inbox was empty.
    # pr_runs is the project's UNWINDOWED run set: the PR line states current
    # PR state, so it must not be the scrum's 2-day activity slice (RCA #3 S2).
    return (
        f"{project} scrum: {len(decisions)} recent Decision(s), {pr_state_line(pr_runs)}, "
        f"{waiting_on_operator} question(s) waiting on the operator; "
        f"{len(open_questions)} live across the crew. "
        f"Blockers: {len(blockers)}. Next: {next_actions[0]}"
    )
