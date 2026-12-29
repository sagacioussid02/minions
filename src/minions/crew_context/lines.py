"""Each section's lines from plain data (crew-context D2, D5).

Pure functions over the stored values, so the console's port
(``web/lib/crew-context.ts``) can be checked line for line against them:
``sample()`` runs them on fixed inputs and the generated JSON carries both.
"""

from __future__ import annotations

from typing import Any

from minions.crew_context.model import SectionKey, capped

GOAL_SOURCE_WORDS = {
    "owner": "set by the owner",
    "confirmed": "confirmed by the owner",
    "unconfirmed": "not confirmed: chosen by the CTO, PO and PE",
}
PUBLISHED_AT = "PROJECT_DOSSIER.md"

# The settings page speaks as the owner ("I merge the rest"); the crew reads
# the same choices addressed to it. Keys are the stored values (a test pins them).
CREW_WORDS: dict[str, dict[str, str]] = {
    "merge": {
        "owner_only": "You merge nothing; the owner merges every pull request.",
        "crew_low": "The crew may merge low-risk pull requests; the owner merges the rest.",
        "crew_low_medium": (
            "The crew may merge low- and medium-risk pull requests; the owner merges the rest."
        ),
    },
    "consent": {
        "none": "Consent to merge has not been given: review and report, never merge.",
        "active": "Consent to merge is active; the owner is told about every merge.",
        "expired": "Consent to merge has run out: review and report, never merge.",
        "paused": "Consent to merge is paused: review and report, never merge.",
    },
    "sprint_plans": {
        "owner_approves": "The owner approves every sprint plan.",
        "within_policy": "Plans within policy go ahead; the owner approves features.",
    },
    "direction": {"owner_approves": "The owner approves the project direction."},
}
HIGH_RISK = "High-risk pull requests always go to the owner."


def dossier_lines(*, published: bool, summary: list[str]) -> list[str]:
    where = (
        f"Kept in the repository at {PUBLISHED_AT}."
        if published
        else "Kept by minions, not in the repository."
    )
    return capped("dossier", [where, *summary])


def permissions_lines(permissions: dict[str, Any], consent: str) -> list[str]:
    """``permissions`` as stored (``ProjectSettings.permissions`` JSON);
    ``consent`` is its consent state now."""
    w = CREW_WORDS
    p = permissions
    lines = [
        f"{w['merge'][p['merge']]} {HIGH_RISK}",
        w["consent"][consent],
        w["sprint_plans"][p["sprint_plans"]],
        w["direction"][p["direction"]],
    ]
    issues = p.get("issues") or {}
    ready = issues.get("auto_approve") or []
    if ready:
        text = ", ".join(f"{r['cls']} up to {r['max_risk']} risk" for r in ready)
        lines.append(f"Issues filed ready without the owner: {text}.")
    never = issues.get("never_auto_approve") or []
    if never:
        lines.append(
            "Issues that always go to the owner: " + ", ".join(r["cls"] for r in never) + "."
        )
    return capped("permissions", lines)


def permissions_source(source: str, version: int) -> str:
    if source == "saved":
        return f"project settings v{version}"
    if source == "unreadable":
        return "the project's setup (saved settings could not be read)"
    return "the project's setup (settings not saved yet)"


def goal_lines(
    *, sprint: int, goal: str, goal_source: str | None, milestone: str | None
) -> list[str]:
    lines = [f"Sprint {sprint}: {goal}"]
    if goal_source in GOAL_SOURCE_WORDS:
        lines.append(f"The goal was {GOAL_SOURCE_WORDS[goal_source]}.")
    if milestone:
        lines.append(f"It serves the milestone '{milestone}'.")
    return capped("goal", lines)


def goal_source_label(decision_id: str, status: str) -> str:
    return f"sprint plan {decision_id[:8]} ({status})"


def plan_lines(body: dict[str, Any]) -> list[str]:
    """``body`` is a stored ``ProjectDirection``."""
    start = int(body.get("starts_at_sprint") or 1)
    lines = [f"Vision: {body.get('vision', '')}"]
    for ms in body.get("milestones") or []:
        lo, hi = start + int(ms["sprints"][0]) - 1, start + int(ms["sprints"][1]) - 1
        lines.append(f"{ms['name']} (sprints {lo} to {hi}): {ms['theme']}")
    return capped("plan", lines)


def plan_source(version: int, status: str) -> str:
    label = "approved" if status == "approved" else "draft, not approved yet"
    return f"direction v{version}, {label}"


def team_lines(team: dict[str, Any], project: str, names: dict[str, str]) -> list[str]:
    """The chosen team's seats, by name where one is known (``names`` by seat id)."""
    from minions.settings.model import TeamSettings
    from minions.team.presets import SEATS, STAND_IN
    from minions.team.seats import seat_on, seats

    t = TeamSettings.model_validate(team)
    lines = []
    for s in seats(t, project):
        name = names.get(s.id)
        where = " (shared across the owner's projects)" if s.scope == "shared" else ""
        lines.append(f"{name + ', ' if name else ''}{s.title}{where}")
    for kind, stand_in in STAND_IN.items():
        if not seat_on(t, kind) and stand_in is not None:
            lines.append(
                f"No {SEATS[kind]['title']} on this team: the {SEATS[stand_in]['title']} "
                "does that work."
            )
    return capped("crew", lines)


def team_source(preset: str) -> str:
    return f"team: {preset}"


def knowledge_lines(records: list[dict[str, Any]]) -> list[str]:
    """``records``: the project's learning, each with fact, role, confidence and
    created_at (ISO). High and medium confidence, newest first."""
    kept = [r for r in records if r.get("confidence") in ("high", "medium")]
    kept.sort(key=lambda r: str(r.get("created_at") or ""), reverse=True)
    return capped("knowledge", [f"{r['fact']} ({r['role']})" for r in kept])


SAMPLE_DOSSIER = "\n".join(
    [
        "# Purpose",
        "",
        "- A small library that rounds money correctly.",
        "# Functional requirements",
        "- Round half-even by default.",
        "# Non-functional requirements",
        "* No dependencies.",
    ]
)


def sample() -> dict[str, Any]:
    """Fixed inputs and the lines they give, for the console's drift test."""
    from minions.dossiers.accepted import summary_lines
    from minions.settings.model import Permissions, TeamSettings

    permissions = Permissions.model_validate(
        {
            "merge": "crew_low",
            "issues": {
                "auto_approve": [{"cls": "bug", "max_risk": "low"}],
                "never_auto_approve": [{"cls": "db_migration"}],
            },
        }
    ).model_dump(mode="json")
    team = TeamSettings.from_preset("lean").model_dump(mode="json")
    body = {
        "vision": "Money that adds up.",
        "starts_at_sprint": 4,
        "milestones": [
            {"name": "Solid core", "theme": "Correct rounding", "sprints": [1, 3]},
            {"name": "Adoption", "theme": "Docs and examples", "sprints": [4, 7]},
        ],
    }
    learning = [
        {"fact": "Tests run with pytest -q.", "role": "engineer", "confidence": "high",
         "created_at": "2026-12-01T00:00:00+00:00"},
        {"fact": "CI is slow on Mondays.", "role": "qa_engineer", "confidence": "low",
         "created_at": "2026-12-09T00:00:00+00:00"},
        {"fact": "The PO prefers small PRs.", "role": "product_owner", "confidence": "medium",
         "created_at": "2026-12-05T00:00:00+00:00"},
    ]  # fmt: skip
    names = {"engineer@demo": "Ada", "product_owner@demo": "Lin"}
    inputs: dict[str, Any] = {
        "project": "demo",
        "dossier": {"published": True, "markdown": SAMPLE_DOSSIER},
        "permissions": permissions,
        "consent": "none",
        "goal": {
            "sprint": 5,
            "goal": "Ship rounding modes",
            "goal_source": "confirmed",
            "milestone": "Solid core",
        },  # fmt: skip
        "plan": body,
        "team": team,
        "names": names,
        "learning": learning,
    }
    lines: dict[SectionKey, list[str]] = {
        "dossier": dossier_lines(published=True, summary=summary_lines(SAMPLE_DOSSIER)),
        "permissions": permissions_lines(permissions, "none"),
        "goal": goal_lines(**inputs["goal"]),
        "plan": plan_lines(body),
        "crew": team_lines(team, "demo", names),
        "knowledge": knowledge_lines(learning),
    }
    return {"inputs": inputs, "lines": lines}
