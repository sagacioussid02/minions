"""The risk criteria and the escalation chain as data (crew-context D2, D3).

The risk lines are written from the constants the risk floor uses
(``autonomy/risk.py``) and the never-classes (``initiative/policy.py``), so
the words change when the checks do. The escalation rows say what the code
paths already enforce; ``tests/test_crew_context.py`` pins each row.
"""

from __future__ import annotations

from minions.autonomy.risk import MAX_FILES, MAX_LINES
from minions.initiative.policy import BASELINE_NEVER_CLASSES


def _cls(name: str) -> str:
    return name.replace("_", " ")


def risk_lines() -> list[str]:
    never = ", ".join(_cls(c) for c in BASELINE_NEVER_CLASSES)
    return [
        "Every pull request is low, medium or high risk. The planner's label can only be "
        "raised by the checks below, never lowered.",
        f"High: it touches a protected path ({never}), changes more than {MAX_FILES} files "
        f"or more than {MAX_LINES} lines, or goes outside the planned scope.",
        "Medium: its source changes span more than one directory.",
        "Low: tests, docs, or source in one directory.",
        "High-risk pull requests always go to the owner.",
    ]


# (what is being decided, who decides, how it reaches them)
ESCALATION: list[tuple[str, str, str]] = [
    (
        "Design or technical approach",
        "principal_engineer",
        "Ask the Principal Engineer (a question with target_role principal_engineer).",
    ),
    (
        "Scope, priority or what the product should do",
        "product_owner",
        "Ask the Product Owner (target_role product_owner).",
    ),
    (
        "Merging a pull request",
        "owner_or_crew",
        "The merge gate decides, by the permissions above; anything above them goes to the owner.",
    ),
    (
        "Approving a sprint plan or the project direction",
        "owner",
        "By the permissions above; the owner approves what they keep.",
    ),
    (
        "Protected changes (secrets, CI, migrations) and budget",
        "owner",
        "Always the owner.",
    ),
    (
        "A question for the owner",
        "owner",
        "Asked with a default and a deadline; unrelated work goes on. If the deadline "
        "passes, the PO decides low and medium risk, and the rest goes back to the owner.",
    ),
]


def escalation_lines() -> list[str]:
    return [f"{what}: {how}" for what, _who, how in ESCALATION]


def document() -> dict[str, object]:
    """The fixed text the web reads (``web/lib/generated/crew-context.json``)."""
    from minions.crew_context.lines import CREW_WORDS, GOAL_SOURCE_WORDS, HIGH_RISK, sample
    from minions.crew_context.model import LINE_CAPS, SECTION_ORDER, TITLES

    return {
        "order": list(SECTION_ORDER),
        "titles": dict(TITLES),
        "caps": dict(LINE_CAPS),
        "risk": risk_lines(),
        "escalation": escalation_lines(),
        "goal_source": dict(GOAL_SOURCE_WORDS),
        "words": CREW_WORDS,
        "high_risk": HIGH_RISK,
        "sample": sample(),
    }
