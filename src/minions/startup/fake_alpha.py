"""A fake Alpha consumer for tests, until #721's real Alpha exists (task 6).

It acknowledges a hand-off and closes it with a disposition, as the real
consumer will. Its receipts say ``consumer = 'fake'`` and every store refuses
them outside test enrollment, so it can never move a real project forward.
"""

from __future__ import annotations

from datetime import datetime

from minions.startup.authorize import AlphaDisposition
from minions.startup.handoff import Handoff, HandoffRefused
from minions.startup.handoff_store import HandoffStoreLike


def run_fake_alpha(
    store: HandoffStoreLike,
    handoff: Handoff,
    *,
    current_generation: int | None,
    test_enrollment: bool,
    now: datetime,
    disposition: AlphaDisposition = "proved",
    reason: str = "",
) -> Handoff:
    """Acknowledge, then close. Refused outside test enrollment."""
    if not test_enrollment:
        raise HandoffRefused("the fake Alpha consumer runs only in test enrollment")
    store.acknowledge(
        handoff.id,
        "fake",
        {"correlation_id": handoff.correlation_id, "consumer": "fake"},
        test_enrollment=True,
        now=now,
    )
    receipt: dict[str, object] = {"correlation_id": handoff.correlation_id, "consumer": "fake"}
    if reason:
        receipt["reason"] = reason
    return store.close(
        handoff.id,
        "fake",
        disposition,
        receipt,
        current_generation=current_generation,
        test_enrollment=True,
        now=now,
    )


__all__ = ["run_fake_alpha"]
