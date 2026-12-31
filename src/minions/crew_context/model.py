"""The bundle and its one rendering (crew-context D1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

SectionKey = Literal[
    "dossier", "permissions", "risk", "goal", "plan", "crew", "knowledge", "escalation"
]

# Always all eight, in this order (D1).
SECTION_ORDER: tuple[SectionKey, ...] = (
    "dossier",
    "permissions",
    "risk",
    "goal",
    "plan",
    "crew",
    "knowledge",
    "escalation",
)

TITLES: dict[SectionKey, str] = {
    "dossier": "Dossier",
    "permissions": "What you may do without the owner",
    "risk": "How pull requests are classified by risk",
    "goal": "This sprint's goal",
    "plan": "The ten-sprint plan",
    "crew": "Your crew",
    "knowledge": "What the crew has learned about this project",
    "escalation": "Who decides what",
}

# Per-section caps on lines (D2): the bundle stays near 1,500 tokens.
LINE_CAPS: dict[SectionKey, int] = {
    "dossier": 13,
    "permissions": 8,
    "risk": 8,
    "goal": 3,
    "plan": 6,
    "crew": 16,
    "knowledge": 10,
    "escalation": 8,
}
MAX_LINE_CHARS = 240


@dataclass(frozen=True)
class Section:
    key: SectionKey
    lines: list[str] = field(default_factory=list)
    # The record it came from: "project_settings v7", "dossier abc123", ...
    source: str | None = None
    # Set when the record could not be read; lines are then empty (never guessed).
    missing: str | None = None

    @property
    def title(self) -> str:
        return TITLES[self.key]


@dataclass(frozen=True)
class CrewContext:
    project: str
    sections: list[Section]

    def section(self, key: SectionKey) -> Section:
        return next(s for s in self.sections if s.key == key)


def capped(key: SectionKey, lines: list[str]) -> list[str]:
    out = [ln.strip()[:MAX_LINE_CHARS] for ln in lines if ln and ln.strip()]
    return out[: LINE_CAPS[key]]


def render(ctx: CrewContext) -> str:
    """The markdown every crew agent reads, and the console shows (D4, D5)."""
    parts = [
        f"# Project context: {ctx.project}",
        "This is the project's shared context, built from its stored records. "
        "It is the same for every member of the crew and what the owner sees.",
    ]
    for s in ctx.sections:
        head = f"## {s.title}" + (f" (from {s.source})" if s.source else "")
        if s.missing:
            parts.append(f"{head}\n{s.missing}")
        elif not s.lines:
            parts.append(f"{head}\nNothing recorded yet.")
        else:
            parts.append(head + "\n" + "\n".join(f"- {ln}" for ln in s.lines))
    return "\n\n".join(parts)
