"""Who is asking a question, in words the owner reads (project-direction C).

An asker is a crew member if and only if ``asker_role`` is a crew ``Role``.
Anything else is a system process and is never shown as a person.
"""

from __future__ import annotations

from minions.models.question import QuestionRecord
from minions.models.roles import ROLE_TITLES, TEAM_LABELS, TEAM_OF, crew_role

# Plain names for the processes that raise questions today.
SYSTEM_PROCESS_LABELS: dict[str, str] = {
    "pr_review_loop": "PR review",
    "pr_owner_sweep": "PR follow-up",
    "engineer_guardrail": "Engineer guardrail",
    "scrum": "Scrum follow-up",
}


def asker_line(q: QuestionRecord, display_name: str | None = None) -> str:
    """'Maya · Product Owner, Project team asks' or 'Raised by the system · PR review'."""
    role = crew_role(q.asker_role)
    if role is None:
        label = SYSTEM_PROCESS_LABELS.get(q.asker_role, q.asker_role.replace("_", " "))
        return f"Raised by the system · {label}"
    title = ROLE_TITLES[role]
    team = TEAM_LABELS[TEAM_OF[role]]
    name = (display_name or "").strip()
    who = f"{name} · {title}" if name else title
    return f"{who}, {team} asks"
