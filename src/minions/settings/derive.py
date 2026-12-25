"""Settings derived from a project's manifest (design D6).

``derived_settings`` is what the backfill writes. Until a project's row is
saved, the derived values may inform shadow verdicts, so a project never gets
more than its manifest already allows — but derived is not an owner's opt-in:
live actions require a *saved* record (crew-ships-end-to-end D1, task 5).
``load_settings`` therefore reports three distinct sources — ``saved``,
``derived`` and ``unreadable`` (the store was asked and failed) — and
``settings_consent`` returns a :class:`ConsentRead` carrying that source, so
fail-closed is a property of the interface, not of caller discipline:

| Project                                 | merge             | consent              |
|-----------------------------------------|-------------------|----------------------|
| Tenant, consent active                  | crew_low_medium   | copied               |
| Tenant, consent none/expired/paused     | owner_only        | copied               |
| Founder (YAML, no tenant)               | crew_low_medium   | granted at ``now``   |

Sprint plans stay ``owner_approves``; issue rules are copied from the manifest.
For founder projects this is stricter than before settings: high-risk pull
requests no longer merge on their own.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

from minions.settings.model import (
    CADENCE_MAX_HOURS,
    CADENCE_MIN_HOURS,
    CONSENT_DAYS,
    AutoApproveIssue,
    Consent,
    IssuePolicy,
    NeverAutoApproveIssue,
    Permissions,
    ProjectSettings,
    consent_state,
)

if TYPE_CHECKING:
    from minions.models.manifest import Manifest
    from minions.settings.store import SettingsStoreLike

Source = Literal["saved", "derived", "unreadable"]


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def manifest_consent(m: Manifest) -> Consent | None:
    """The manifest's consent fields as a ``Consent`` (None when never given)."""
    if m.autonomy_consented_at is None:
        return None
    given = _aware(m.autonomy_consented_at)
    expires = _aware(m.autonomy_expires_at) if m.autonomy_expires_at else given
    if expires <= given:
        # No (or a broken) expiry reads as expired, as autonomy/consent.py does.
        expires = given + timedelta(microseconds=1)
    return Consent(consented_at=given, expires_at=expires, paused=m.autonomy_paused)


def is_founder(m: Manifest) -> bool:
    return m.tenant_id is None


def derived_settings(m: Manifest, now: datetime | None = None) -> ProjectSettings:
    now = now or datetime.now(tz=UTC)
    issues = IssuePolicy(
        auto_approve=[AutoApproveIssue(cls=r.cls, max_risk=r.max_risk) for r in m.auto_approve],
        never_auto_approve=[NeverAutoApproveIssue(cls=r.cls) for r in m.never_auto_approve],
    )
    if is_founder(m):
        consent: Consent | None = Consent(
            consented_at=now, expires_at=now + timedelta(days=CONSENT_DAYS)
        )
        merge = "crew_low_medium"
    else:
        consent = manifest_consent(m)
        merge = "crew_low_medium" if consent_state(consent, now) == "active" else "owner_only"
    return ProjectSettings(
        permissions=Permissions(
            merge=merge,  # type: ignore[arg-type]
            sprint_plans="owner_approves",
            issues=issues,
            consent=consent,
        ),
        planning_cadence_hours=_manifest_cadence(m),
    )


def _manifest_cadence(m: Manifest) -> int | None:
    """The manifest's cadence as a settings value (delivery-floor D9): the
    manifest's own value when it sits inside the settings bounds, else None
    (the window resolver then falls back to the manifest itself, then 168)."""
    value = getattr(m, "planning_cadence_hours", None)
    if isinstance(value, int) and CADENCE_MIN_HOURS <= value <= CADENCE_MAX_HOURS:
        return value
    return None


def settings_cadence_hours(settings: ProjectSettings | None) -> int | None:
    """The planning cadence a settings record carries (delivery-floor D9):
    the owner's HQ value when one is set, else None. This is the settings
    step of the window resolver's settings → manifest → 168 chain."""
    return settings.planning_cadence_hours if settings is not None else None


@dataclass(frozen=True)
class Loaded:
    settings: ProjectSettings
    source: Source
    version: int  # 0 when derived (nothing saved yet)
    # Why the store read failed, when source == "unreadable". The settings
    # carried alongside are the derived fallback, for shadow use only.
    read_error: str | None = None

    @property
    def note(self) -> str:
        if self.source == "saved":
            return ""
        if self.source == "unreadable":
            return " (settings could not be read; showing the project's current setup)"
        return " (settings not saved yet; from the project's current setup)"


def load_settings(
    store: SettingsStoreLike | None,
    tenant_id: str | None,
    m: Manifest,
    now: datetime | None = None,
) -> Loaded:
    """The project's saved settings, else the derived ones.

    A store that cannot be read is a third outcome, ``unreadable`` — not a
    silent fold into ``derived``: the derived settings ride along for shadow
    verdicts, but the source says the owner's saved record was never seen,
    and no live action may treat it as consent (D1 fail-closed)."""
    if store is not None and tenant_id:
        try:
            saved = store.get(tenant_id, m.name)
        except Exception as e:  # noqa: BLE001 - reported as unreadable, never hidden
            return Loaded(
                derived_settings(m, now),
                "unreadable",
                0,
                read_error=f"{type(e).__name__}: {e}"[:300],
            )
        if saved is not None:
            return Loaded(saved.settings, "saved", saved.version)
    return Loaded(derived_settings(m, now), "derived", 0)


@dataclass(frozen=True)
class ConsentRead:
    """One consent read: the state *and* where it came from (task 5, D1).

    ``state`` is the consent state of the record that was actually read:
    for ``saved`` the saved record's state; for ``derived`` the manifest-
    derived state; for ``unreadable`` the literal ``"unreadable"`` — the
    derived fallback's state is never reported as the read state, because
    for founder manifests that fallback derives *active* consent
    unconditionally (``derived_settings``) and would masquerade as an
    owner's opt-in.
    """

    state: str  # "none" | "active" | "expired" | "paused" | "unreadable"
    source: Source
    read_error: str | None = None

    @property
    def live(self) -> bool:
        """True only for a saved, consented, unexpired, unpaused record."""
        return self.source == "saved" and self.state == "active"

    @property
    def gate_state(self) -> str:
        """The consent value the merge/conflict gates may act on.

        Saved reads pass their state through. A derived *active* collapses
        to ``"derived"`` (shadow may still record would-merge; a live gate
        comparing against ``"active"`` fails closed), and an unreadable
        store is ``"unreadable"`` whatever the fallback derived."""
        if self.source == "unreadable":
            return "unreadable"
        if self.source == "derived" and self.state == "active":
            return "derived"
        return self.state

    @property
    def record_state(self) -> str:
        """The read state as recorded on a run record, e.g. ``saved:active``."""
        return f"{self.source}:{self.state}"

    def __str__(self) -> str:
        return self.gate_state


def consent_read_of(loaded: Loaded, now: datetime | None = None) -> ConsentRead:
    """The :class:`ConsentRead` for an already-loaded settings record."""
    if loaded.source == "unreadable":
        return ConsentRead("unreadable", "unreadable", loaded.read_error)
    return ConsentRead(
        consent_state(loaded.settings.permissions.consent, now), loaded.source, loaded.read_error
    )


def settings_consent(
    store: SettingsStoreLike | None,
    tenant_id: str | None,
    m: Manifest,
    now: datetime | None = None,
) -> ConsentRead:
    """The project's consent, read through the saved settings (D1): a
    :class:`ConsentRead`, never a bare state string — callers must be able
    to tell saved from derived from unreadable."""
    return consent_read_of(load_settings(store, tenant_id, m, now), now)


def effective_posture(
    *, mode: str, read: ConsentRead, frozen: bool | None
) -> Literal["live", "shadow"]:
    """A project's effective posture under D1 (task 5; the pilot allowlist
    is task 10 and only narrows this further).

    Live requires the fleet switch ``on``, a *saved* live consent read, and
    no freeze. Everything else — derived-only, unreadable, missing, expired,
    paused, revoked, frozen, unreadable freeze — is shadow."""
    if mode != "on" or frozen is not False:
        return "shadow"
    return "live" if read.live else "shadow"
