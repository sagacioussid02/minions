"""Settings derived from a project's manifest (design D6).

``derived_settings`` is what the backfill writes. Until a project's row is
saved, the merge paths use the same values, so a project never gets more than
its manifest already allows:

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

Source = Literal["saved", "derived"]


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
        )
    )


@dataclass(frozen=True)
class Loaded:
    settings: ProjectSettings
    source: Source
    version: int  # 0 when derived (nothing saved yet)

    @property
    def note(self) -> str:
        return (
            ""
            if self.source == "saved"
            else " (settings not saved yet; from the project's current setup)"
        )


def load_settings(
    store: SettingsStoreLike | None,
    tenant_id: str | None,
    m: Manifest,
    now: datetime | None = None,
) -> Loaded:
    """The project's saved settings, else the derived ones. A store that
    cannot be read falls back to derived too, never to anything looser."""
    if store is not None and tenant_id:
        try:
            saved = store.get(tenant_id, m.name)
        except Exception:  # noqa: BLE001 - derived settings are never looser
            saved = None
        if saved is not None:
            return Loaded(saved.settings, "saved", saved.version)
    return Loaded(derived_settings(m, now), "derived", 0)


def settings_consent(
    store: SettingsStoreLike | None,
    tenant_id: str | None,
    m: Manifest,
    now: datetime | None = None,
) -> str:
    """The project's consent state as the merge gates read it (design D4): from
    the saved settings, else from the manifest's consent fields."""
    loaded = load_settings(store, tenant_id, m, now)
    return consent_state(loaded.settings.permissions.consent, now)
