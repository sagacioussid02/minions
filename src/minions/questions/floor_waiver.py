"""The floor_waiver owner ask's explicit choice (delivery-floor D3).

A waiver is a consequential owner decision, so it is never inferred
from free text: an answer that happens to contain "yes" or "ok" (for
example "Yes, have them redo FormatMoney first" — an instruction to
do other work, invited by the old question wording) must not waive
the floor by accident.

Following the ``sprint_review`` idiom, the owner's answer is parsed
ONCE, where the answer is recorded (``questions/service.py:
answer_question``), into the pinned shape::

    approval_revision = {"choice": "waive" | "dont_waive" | None,
                         "reason": "<the text after the choice>"}

The choice is explicit only when the answer STARTS with one of the
two offered options — ``Waive`` or ``Don't waive`` (``Do not waive``
spells the same option) — optionally followed by ``:``, ``—`` or ``-``
and the reason as a separate field. Anything else parses to
``choice: None`` and never waives. Records answered before this
shape existed carry no pinned revision; for those, the same strict
parser is applied to the answer text at read time — free text alone
still never waives.
"""

from __future__ import annotations

import re
from typing import Any

FLOOR_WAIVER = "floor_waiver"

WAIVE = "waive"
DONT_WAIVE = "dont_waive"

_DONT_RE = re.compile(
    r"^(?:don'?t\s+waive|do\s+not\s+waive|not\s+waive)\b\s*[:\-—]?\s*(.*)$",
    re.IGNORECASE | re.DOTALL,
)
_WAIVE_RE = re.compile(r"^waiv(?:e|ed|ing)\b\s*[:\-—]?\s*(.*)$", re.IGNORECASE | re.DOTALL)


def parse_floor_waiver_answer(answer: str | None) -> dict[str, Any]:
    """Parse an owner's floor_waiver answer into the pinned shape.

    Returns ``{"choice": "waive" | "dont_waive" | None, "reason": str}``:
    the choice only when the answer starts with the explicit option,
    and the reason is the text after it (``""`` when none was given).
    Never raises."""
    text = (answer or "").strip()
    parsed: dict[str, Any] = {"choice": None, "reason": ""}
    if not text:
        return parsed
    m = _DONT_RE.match(text)
    if m is not None:
        parsed["choice"] = DONT_WAIVE
        parsed["reason"] = m.group(1).strip()
        return parsed
    m = _WAIVE_RE.match(text)
    if m is not None:
        parsed["choice"] = WAIVE
        parsed["reason"] = m.group(1).strip()
        return parsed
    return parsed


def waiver_choice(record: Any) -> dict[str, Any]:
    """The pinned choice for one floor_waiver record.

    The approval revision captured at answer time wins; a record with
    no pinned revision (answered before the shape existed, or built
    directly) falls back to parsing its answer text with the same
    strict parser."""
    rev = getattr(record, "approval_revision", None)
    if isinstance(rev, dict) and "choice" in rev:
        return {
            "choice": rev.get("choice"),
            "reason": str(rev.get("reason") or ""),
        }
    return parse_floor_waiver_answer(getattr(record, "answer", None))
