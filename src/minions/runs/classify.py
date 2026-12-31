"""Whose problem a failure is (openspec run-records D4).

``machinery``: our side broke (an unparsable model reply, a provider or
GitHub outage, a timeout). The system retries it; it never becomes the
owner's task. ``policy``: a guardrail or permission refused. ``work``: the
work itself failed (tests fail, the change is wrong).

Engineer skips arrive as free text today, so this reads the reason. Task 5
of run-records routes machinery skips to a requeue instead of a question.
"""

from __future__ import annotations

import re

from minions.runs.model import FailureKind

_POLICY = re.compile(
    r"guardrail|allowlist|not allowed|protected path|claim check|public api|"
    r"budget|over budget|merge freeze|frozen|needs-approval|permission",
    re.IGNORECASE,
)
_MACHINERY = re.compile(
    r"pars(e|ing)|json|invalid structured|could not decode|timed? ?out|timeout|"
    r"rate.?limit|overloaded|\b5\d\d\b|connection|unavailable|provider|"
    r"internal server error|bad gateway|no output|empty (reply|response)|"
    r"could not (install|clone|check ?out)",
    re.IGNORECASE,
)


def skip_failure_kind(reason: str) -> FailureKind:
    """Classify an engineer skip reason. Policy wins over machinery: a
    guardrail that mentions a parse is still a guardrail."""
    if _POLICY.search(reason or ""):
        return "policy"
    if _MACHINERY.search(reason or ""):
        return "machinery"
    return "work"
