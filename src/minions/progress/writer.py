"""Write a project's "what changed" points from merged PRs (project-direction A2).

Input is each merged crew PR's number, title and changed paths. PR bodies are
never read: a body is written by the crew being summarized, and one has
claimed "CI green" when it was not. Every model point is checked in code
against the cited PRs' changed paths; what fails is dropped, and an empty
list falls back to one point per PR labelled from its diff.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import ValidationError

from minions.progress.model import Area, SummaryPoint, Writer
from minions.progress.paths import PathClass, classify_change_paths

MAX_POINTS = 5
MAX_CHARS = 140
MAX_PRS = 40

Call = Callable[[list[dict[str, str]]], str]

# An area is backed only by a cited PR that changed files of these classes.
AREA_NEEDS: dict[str, set[PathClass]] = {
    "behaviour": {"code"},
    "tests": {"tests"},
    "ci": {"ci"},
    "docs": {"docs"},
    "deps": {"deps"},
    "config": {"config"},
    "security": {"code", "deps", "config"},
}

# Status and outcome claims: nothing in the input can back them.
_OUTCOME = re.compile(
    r"\b(green|passing|passes|passed|all tests|fixed all|no more|faster|slower|"
    r"coverage|percent|zero bugs|bug-free|fully)\b|\d+(?:\.\d+)?\s?%",
    re.IGNORECASE,
)
_PATHLIKE = re.compile(r"[\w.-]+(?:/[\w.-]+)+")


@dataclass
class ChangedFile:
    path: str
    additions: int = 0
    deletions: int = 0


@dataclass
class MergedPR:
    number: int
    title: str
    merged_at: datetime
    files: list[ChangedFile] = field(default_factory=list)

    @property
    def classes(self) -> set[PathClass]:
        return classify_change_paths(f.path for f in self.files)


def point_reasons(point: SummaryPoint, prs: dict[int, MergedPR]) -> list[str]:
    """Why a model point cannot stand. Empty when it is backed by the diff."""
    out: list[str] = []
    cited = [prs[n] for n in point.prs if n in prs]
    if not point.prs or len(cited) != len(point.prs):
        out.append("cites no PR, or a PR that is not a merged crew PR")
    if len(point.text) > MAX_CHARS:
        out.append("too long")
    if _OUTCOME.search(point.text):
        out.append("claims a status or outcome")
    classes: set[PathClass] = set()
    for pr in cited:
        classes |= pr.classes
    if cited and not (AREA_NEEDS[point.area] & classes):
        out.append(f"says {point.area}, but the cited PRs changed no such files")
    paths = {f.path for pr in cited for f in pr.files}
    for token in _PATHLIKE.findall(point.text):
        if token not in paths and not any(p.startswith(token.rstrip("/") + "/") for p in paths):
            out.append(f"names {token}, which the cited PRs did not change")
    return out


def check_points(points: list[SummaryPoint], prs: dict[int, MergedPR]) -> list[SummaryPoint]:
    return [p for p in points if not point_reasons(p, prs)][:MAX_POINTS]


_LABEL: dict[PathClass, str] = {
    "code": "code", "tests": "tests", "ci": "CI", "docs": "docs",
    "deps": "dependencies", "config": "config",
}  # fmt: skip
_ORDER: tuple[PathClass, ...] = ("code", "tests", "ci", "docs", "deps", "config")


def _label(classes: set[PathClass]) -> str:
    names = [_LABEL[c] for c in _ORDER if c in classes]
    if not names:
        return "Changed"
    joined = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return f"{joined[0].upper()}{joined[1:]} changed"


def _area_for(classes: set[PathClass]) -> Area:
    for c, area in (("tests", "tests"), ("ci", "ci"), ("docs", "docs"), ("deps", "deps")):
        if c in classes:
            return area  # type: ignore[return-value]
    return "config"


def fallback_points(prs: list[MergedPR]) -> tuple[list[SummaryPoint], list[SummaryPoint]]:
    """One point per PR, newest first, labelled by what its diff touched. The
    title is quoted as the PR's own name, not asserted as an outcome."""
    functional: list[SummaryPoint] = []
    non_functional: list[SummaryPoint] = []
    for pr in sorted(prs, key=lambda p: p.merged_at, reverse=True):
        classes = pr.classes
        title = pr.title.strip() or f"PR #{pr.number}"
        text = f"{_label(classes)}: {title}"[: MAX_CHARS - 8] + f" (#{pr.number})"
        if "code" in classes:
            functional.append(SummaryPoint(text=text, prs=[pr.number], area="behaviour"))
        else:
            non_functional.append(SummaryPoint(text=text, prs=[pr.number], area=_area_for(classes)))
    return functional[:MAX_POINTS], non_functional[:MAX_POINTS]


SYSTEM = (
    "You summarise what changed in a software project, for its owner, from merged pull "
    "requests. You see each PR's number, title and changed files with line counts, nothing "
    "else. Write what was changed, in plain language about the software, not claimed "
    "outcomes: never say tests pass, CI is green, something is faster, or give percentages. "
    "Each point cites the PR numbers it rests on and names one area: behaviour (what the "
    "software does), tests, ci, docs, deps, security or config. Only use an area the cited "
    "PRs' files show. At most 5 functional points (area behaviour) and 5 non-functional "
    "points (every other area), each under 140 characters, most important first. Reply with "
    'JSON only: {"functional": [{"text": "...", "prs": [12], "area": "behaviour"}], '
    '"non_functional": [...]}'
)


def prompt(prs: list[MergedPR]) -> str:
    lines = []
    for pr in sorted(prs, key=lambda p: p.merged_at, reverse=True):
        files = "; ".join(f"{f.path} (+{f.additions}/-{f.deletions})" for f in pr.files[:40])
        more = f"; and {len(pr.files) - 40} more files" if len(pr.files) > 40 else ""
        lines.append(f"#{pr.number} | title: {pr.title} | files: {files}{more}")
    return "Merged pull requests, newest first:\n" + "\n".join(lines)


def _parse(raw: str) -> tuple[list[SummaryPoint], list[SummaryPoint]]:
    start, end = raw.find("{"), raw.rfind("}")
    data = json.loads(raw[start : end + 1]) if start >= 0 and end > start else {}

    def points(key: str) -> list[SummaryPoint]:
        out: list[SummaryPoint] = []
        for item in data.get(key) or []:
            try:
                out.append(SummaryPoint.model_validate(item))
            except ValidationError:
                continue
        return out

    return points("functional"), points("non_functional")


def write_points(
    prs: list[MergedPR], call: Call | None
) -> tuple[list[SummaryPoint], list[SummaryPoint], Writer]:
    """The two lists and who wrote them. ``call`` None means no model (dry run,
    no budget): the fallback writes both."""
    fb_functional, fb_non = fallback_points(prs)
    if call is None or not prs:
        return fb_functional, fb_non, "fallback"
    try:
        raw = call(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt(prs)}]
        )
        model_functional, model_non = _parse(raw)
    except Exception:  # noqa: BLE001 - a failed call falls back, it never fails the job
        return fb_functional, fb_non, "fallback"
    by_number = {p.number: p for p in prs}
    functional = check_points([p for p in model_functional if p.area == "behaviour"], by_number)
    non = check_points([p for p in model_non if p.area != "behaviour"], by_number)
    # "model" only when at least one of its points survived the checks.
    used_model = bool(functional or non)
    # An empty list while there are PRs for it is filled by the fallback.
    if not functional:
        functional = fb_functional
    if not non:
        non = fb_non
    return functional, non, "model" if used_model else "fallback"
