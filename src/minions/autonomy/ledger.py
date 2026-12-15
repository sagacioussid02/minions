"""The ``autonomous_action`` ledger: one event per decision the crew would make or made."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from minions.activity import ActivityEntry
from minions.autonomy.gates import Verdict


def ledger_entry(
    *,
    tenant_id: str,
    project: str,
    decision_id: str,
    pr_number: int | None,
    pr_url: str | None,
    head_sha: str | None,
    verdict: Verdict,
    shadow: bool,
    now: datetime | None = None,
) -> ActivityEntry:
    extra: dict[str, Any] = {
        "action": "merge",
        "outcome": verdict.outcome,
        "shadow": shadow,
        "pr_number": pr_number,
        "pr_url": pr_url,
        "head_sha": head_sha,
        "risk": verdict.effective_risk,
        "gates": [g.to_dict() for g in verdict.gates],
    }
    return ActivityEntry(
        timestamp=now or datetime.now(tz=UTC),
        event="autonomous_action",
        run_id=f"autonomy-{decision_id}-{(head_sha or 'nosha')[:12]}",
        crew="autonomy",
        project=project,
        decision_id=decision_id,
        agents=(),
        tenant_id=tenant_id,
        extra=extra,
    )
