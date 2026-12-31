"""What reviews tell an engineer seat (engineer-learning D1).

Each crew review of a PR becomes one learning record for the PR's author seat,
with the themes it raised. A theme is a fixed keyword rule, so the same review
always yields the same themes. Only a request for changes, or a comment that
asks for something, raises themes; an approval is kept without any.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import TYPE_CHECKING

from minions.learning.capture import capture_enabled
from minions.models.learning import AgentLearningRecord

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord, PRReviewerAssignment
    from minions.learning.store_factory import AgentLearningStoreLike

logger = logging.getLogger(__name__)

SOURCE_TYPE = "review"
MAX_FACT_CHARS = 420

# theme -> (the line the engineer reads, keyword pattern)
THEMES: dict[str, tuple[str, str]] = {
    "tests": (
        "Add tests for the behaviour you change, including the edge cases.",
        r"\btests?\b|\bcoverage\b|\bedge cases?\b|\bregression\b|\bassert",
    ),
    "error_handling": (
        "Handle the failure paths: errors, empty input and timeouts.",
        r"\berror handling\b|\bexceptions?\b|\bfailure (?:path|case|mode)s?\b|\btimeouts?\b"
        r"|\bnull (?:check|case)s?\b|\bempty (?:input|list|case|string)\b|\bunhandled\b",
    ),
    "scope": (
        "Keep the PR to the planned task; leave unrelated changes out.",
        r"\bscope\b|\bunrelated\b|\bout of scope\b|\bnot in the plan\b|\bsplit (?:this|it|the)\b",
    ),
    "naming": (
        "Name things for what they do; follow the codebase's names.",
        r"\bnam(?:e|es|ing)\b|\brename\b|\bunclear\b|\bconfusing\b|\breadab",
    ),
    "duplication": (
        "Reuse what the codebase already has instead of copying it.",
        r"\bduplicat|\bcopy(?:-| )paste|\breuse\b|\balready (?:exists|has)\b|\bDRY\b",
    ),
    "types": (
        "Type what you add, and keep the type checker clean.",
        r"\btyp(?:e|es|ing|ed)\b|\btype hints?\b|\bmypy\b|\btsc\b|\buntyped\b",
    ),
    "docs": (
        "Update the docs and comments that your change makes wrong.",
        r"\bdocs?\b|\bdocumentation\b|\bdocstring|\breadme\b|\bchangelog\b",
    ),
    "security": (
        "Validate input and keep secrets and permissions tight.",
        r"\bsecurity\b|\bsecrets?\b|\bvalidat|\binjection\b|\bauth(?:entication|orization)?\b"
        r"|\bpermissions?\b|\bsaniti",
    ),
}
_PATTERNS = {k: re.compile(p, re.IGNORECASE) for k, (_line, p) in THEMES.items()}
_ACTIONABLE = re.compile(
    r"\b(?:add|missing|should|needs?|please|consider|rename|remove|handle|split|extract|"
    r"move|fix|avoid|must)\b",
    re.IGNORECASE,
)


def themes_of(text: str) -> list[str]:
    """The themes ``text`` raises, in ``THEMES`` order."""
    return [k for k, p in _PATTERNS.items() if p.search(text or "")]


def counts_toward_themes(verdict: str | None, text: str) -> bool:
    if verdict == "request_changes":
        return True
    return verdict == "comment" and bool(_ACTIONABLE.search(text or ""))


def source_id(record: EngineerRunRecord, reviewer: PRReviewerAssignment) -> str:
    return f"{record.pr_url}#{reviewer.role}#{record.review_round}"


def capture_review(
    store: AgentLearningStoreLike,
    *,
    record: EngineerRunRecord,
    reviewer: PRReviewerAssignment,
    verdict: str | None,
    summary: str,
) -> AgentLearningRecord | None:
    """One learning record for the PR author's seat; once per review."""
    if not capture_enabled() or not record.pr_url:
        return None
    sid = source_id(record, reviewer)
    author = record.owner_agent_id or f"engineer@{record.project}"
    if any(
        r.source_type == SOURCE_TYPE and r.source_id == sid and r.agent_id == author
        for r in store.list_by_agent(author, include_inactive=True)
    ):
        return None
    text = " ".join((summary or "").split())
    fact = f"{reviewer.display_name} on {record.pr_url} ({verdict or 'no verdict'}): {text}"
    learning = AgentLearningRecord(
        agent_id=author,
        role="engineer",
        project=record.project,
        kind="process",
        fact=fact if len(fact) <= MAX_FACT_CHARS else fact[: MAX_FACT_CHARS - 1] + "…",
        source_type=SOURCE_TYPE,
        source_id=sid,
        confidence="medium",
        themes=themes_of(text) if counts_toward_themes(verdict, text) else [],
    )
    return store.save(learning)


# ---- guidance (engineer-learning D2) ------------------------------------------------

WINDOW = 5  # the seat's last reviewed PRs
MIN_PRS = 2  # a theme raised on this many of them becomes a line
MAX_LINES = 4


@dataclass(frozen=True)
class Guidance:
    theme: str
    line: str
    prs: int  # of the last ``window`` reviewed PRs, how many raised it
    window: int

    def text(self) -> str:
        return f"{self.line} (raised on {self.prs} of your last {self.window} reviewed PRs)"


def pr_of(learning: AgentLearningRecord) -> str:
    return learning.source_id.split("#", 1)[0]


def reviewed_prs(
    records: list[AgentLearningRecord],
) -> list[tuple[str, list[AgentLearningRecord]]]:
    """The seat's review records grouped by PR, oldest PR first."""
    by_pr: dict[str, list[AgentLearningRecord]] = {}
    for r in records:
        if r.source_type == SOURCE_TYPE:
            by_pr.setdefault(pr_of(r), []).append(r)
    return sorted(by_pr.items(), key=lambda kv: min(r.created_at for r in kv[1]))


def _themes_on(reviews: list[AgentLearningRecord]) -> set[str]:
    return {t for r in reviews for t in r.themes}


def guidance_for(records: list[AgentLearningRecord]) -> list[Guidance]:
    """Over the seat's last ``WINDOW`` reviewed PRs, each theme raised on
    ``MIN_PRS`` or more, most frequent first. Recomputed from the reviews."""
    recent = reviewed_prs(records)[-WINDOW:]
    counts = Counter(t for _pr, reviews in recent for t in _themes_on(reviews))
    order = list(THEMES)
    lines = [
        Guidance(t, THEMES[t][0], n, len(recent))
        for t, n in counts.items()
        if n >= MIN_PRS and t in THEMES
    ]
    lines.sort(key=lambda g: (-g.prs, order.index(g.theme)))
    return lines[:MAX_LINES]


def guidance_block(lines: list[Guidance]) -> str:
    if not lines:
        return ""
    return "## From your reviews\n" + "\n".join(f"- {g.text()}" for g in lines)


def seat_reviews(
    seat: str, store: AgentLearningStoreLike | None = None
) -> list[AgentLearningRecord]:
    """The seat's review records; empty when the store cannot be read."""
    try:
        if store is None:
            from minions.crew_context.build import repo_root
            from minions.learning.store_factory import make_agent_learning_store

            store = make_agent_learning_store(
                repo_root() / "data" / "local" / "agent_learning.json"
            )
        return [r for r in store.list_by_agent(seat) if r.source_type == SOURCE_TYPE]
    except Exception:  # noqa: BLE001 - no guidance rather than no engineer
        logger.warning("could not read the reviews for %s", seat, exc_info=True)
        return []


def guidance_text(seat: str, store: AgentLearningStoreLike | None = None) -> str:
    """The prompt section for ``seat``, or "" when its reviews raise nothing."""
    return guidance_block(guidance_for(seat_reviews(seat, store)))


# ---- measured (engineer-learning D3) ------------------------------------------------


@dataclass(frozen=True)
class Effect:
    """A theme's guidance and what changed after it: of the seat's reviewed
    PRs up to the one that made the theme a line, how many raised it; of the
    PRs since, how many still do."""

    theme: str
    line: str
    before: int
    before_prs: int
    since: int
    since_prs: int


def measured(records: list[AgentLearningRecord]) -> list[Effect]:
    """Per theme that ever became a line, the before/after counts, in the
    order the lines first appeared."""
    prs = reviewed_prs(records)
    raised = [_themes_on(reviews) for _pr, reviews in prs]
    first: dict[str, int] = {}
    for i in range(len(prs)):
        window = raised[max(0, i - WINDOW + 1) : i + 1]
        counts = Counter(t for themes in window for t in themes)
        for t, n in counts.items():
            if n >= MIN_PRS and t in THEMES:
                first.setdefault(t, i)
    out = []
    for t, i in sorted(first.items(), key=lambda kv: (kv[1], list(THEMES).index(kv[0]))):
        out.append(
            Effect(
                theme=t,
                line=THEMES[t][0],
                before=sum(1 for themes in raised[: i + 1] if t in themes),
                before_prs=i + 1,
                since=sum(1 for themes in raised[i + 1 :] if t in themes),
                since_prs=len(prs) - i - 1,
            )
        )
    return out


def document() -> dict[str, object]:
    """What the console reads to compute the same guidance and counts
    (``web/lib/generated/review-themes.json``)."""
    return {
        "window": WINDOW,
        "min_prs": MIN_PRS,
        "max_lines": MAX_LINES,
        "themes": [{"theme": k, "line": line} for k, (line, _p) in THEMES.items()],
    }
