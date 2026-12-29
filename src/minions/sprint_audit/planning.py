"""The last sprint's audit in planning (openspec sprint-audit task 4, design D6).

The planner is told the last verdict and its reasons. After a thin or invalid
sprint the plan must say, in ``addresses_audit``, what it changes because of
it; an empty answer is a grounding problem that gets the planner's one
corrective retry, and a plan that still says nothing is filed with that gap
stated in the plan itself rather than hidden.
"""

from __future__ import annotations

from minions.models.sprint_plan import StructuredSprintPlan
from minions.sprint_audit.store import StoredAudit

NEEDS_ANSWER = frozenset({"thin", "invalid"})


def _reasons(audit: StoredAudit) -> str:
    return " ".join(str(r.get("text", "")) for r in audit.reasons if r.get("text"))


def _which(audit: StoredAudit) -> str:
    return f"sprint {audit.sprint_number}" if audit.sprint_number is not None else "the last sprint"


def audit_note(audit: StoredAudit | None, *, unavailable: bool = False) -> str:
    """The prompt section for the last sprint's audit; empty when there is none."""
    if audit is None:
        return "The last sprint's audit is unavailable." if unavailable else ""
    head = f"The Auditor judged {_which(audit)} {audit.verdict}: {_reasons(audit)}"
    if audit.verdict not in NEEDS_ANSWER:
        return head
    return (
        f"{head}\nThe audit reads only what merged pull requests changed (paths and size), "
        'never their descriptions. Add "addresses_audit" to the plan JSON: one or two '
        "sentences on what this sprint does differently because of these reasons."
    )


def needs_answer(audit: StoredAudit | None) -> bool:
    return audit is not None and audit.verdict in NEEDS_ANSWER


def audit_violations(plan: StructuredSprintPlan, audit: StoredAudit | None) -> list[str]:
    if needs_answer(audit) and not plan.addresses_audit.strip():
        assert audit is not None
        return [
            f'"addresses_audit" is empty: {_which(audit)} was judged {audit.verdict} '
            f"({_reasons(audit)}). Say what this plan changes because of it."
        ]
    return []


def stamp_audit(plan: StructuredSprintPlan, audit: StoredAudit | None) -> StructuredSprintPlan:
    """Record which verdict the plan was made after; state an unanswered one."""
    if audit is None:
        return plan
    update: dict[str, object] = {"audit_verdict": audit.verdict}
    if needs_answer(audit) and not plan.addresses_audit.strip():
        update["addresses_audit"] = (
            f"Not addressed: the plan does not say what it changes after {_which(audit)} "
            f"was judged {audit.verdict}."
        )
    return plan.model_copy(update=update)


def last_audit_for(
    audit_store: object | None, tenant_id: str | None, project: str, gave_up: bool = False
) -> tuple[StoredAudit | None, bool]:
    """``(the project's latest audit, whether the last one is unavailable)``.

    Never raises: planning goes ahead without the audit when it can't be read,
    and says so."""
    if audit_store is None or tenant_id is None:
        return None, False
    try:
        latest = audit_store.latest(tenant_id, project)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return None, True
    if latest is None:
        return None, gave_up
    return latest, False
