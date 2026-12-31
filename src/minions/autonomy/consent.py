"""Autonomy consent and notifier proof (always-busy-crew task 8).

Autonomy is off for a project until its owner turns on a consent control that
is separate from approving a sprint. Consent lasts 30 days, then asks again.
The owner can pause it per project at any time. Both live on the project's
manifest, so they are read the same way as every other project setting.

Nothing here merges anything: it answers "may the crew act on this project,
and why not", for the gates and for what the owner sees.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

CONSENT_DAYS = 30
SCOPE = "low and medium risk changes in this project"

ConsentState = Literal["none", "active", "expired", "paused"]


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def consent_state(m: Manifest, now: datetime | None = None) -> ConsentState:
    """``none`` (never consented, or withdrawn), ``active``, ``expired`` (30 days
    passed, the owner is asked to renew) or ``paused`` (the owner's one-click pause)."""
    now = now or datetime.now(tz=UTC)
    if m.autonomy_consented_at is None:
        return "none"
    if m.autonomy_paused:
        return "paused"
    if m.autonomy_expires_at is None or _aware(m.autonomy_expires_at) <= now:
        return "expired"
    return "active"


def notifier_proven(m: Manifest) -> bool:
    """A test notification to the owner was delivered (accepted by the mail server)."""
    return m.notifier_verified_at is not None


def grant_patch(now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(tz=UTC)
    return {
        "autonomy_consented_at": now.isoformat(),
        "autonomy_expires_at": (now + timedelta(days=CONSENT_DAYS)).isoformat(),
        "autonomy_paused": False,
    }


def withdraw_patch() -> dict[str, Any]:
    return {"autonomy_consented_at": None, "autonomy_expires_at": None, "autonomy_paused": False}


def describe(state: ConsentState) -> str:
    return {
        "none": "Autonomy is off. The crew reviews and reports, and never merges on its own.",
        "active": f"The crew may merge {SCOPE}, for {CONSENT_DAYS} days. You are told about each one.",
        "expired": "Consent ran out. The crew is back to review-only until you renew it.",
        "paused": "Paused. The crew still reviews and reports, and does not merge.",
    }[state]
