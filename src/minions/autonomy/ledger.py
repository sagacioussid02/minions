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
    undo: str | None = None,
    run_suffix: str = "",
    error: str | None = None,
    outcome: str | None = None,
    action: str = "merge",
    evidence: dict[str, Any] | None = None,
) -> ActivityEntry:
    extra: dict[str, Any] = {
        "action": action,
        "outcome": outcome or verdict.outcome,
        "shadow": shadow,
        "pr_number": pr_number,
        "pr_url": pr_url,
        "head_sha": head_sha,
        "risk": verdict.effective_risk,
        "gates": [g.to_dict() for g in verdict.gates],
    }
    if evidence:
        # Verification evidence (ledger-truth): how the recorded outcome
        # was checked against GitHub — merge commit sha, the mergeable
        # state observed, the attempt a conflict row belongs to. Additive
        # payload keys only; HQ's LedgerRow reads the fields above.
        extra.update(evidence)
    if undo:
        extra["undo"] = undo
    return ActivityEntry(
        timestamp=now or datetime.now(tz=UTC),
        event="autonomous_action",
        run_id=f"autonomy-{decision_id}-{(head_sha or 'nosha')[:12]}{run_suffix}",
        crew="autonomy",
        project=project,
        decision_id=decision_id,
        agents=(),
        error=error,
        tenant_id=tenant_id,
        extra=extra,
    )
