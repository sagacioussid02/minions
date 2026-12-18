"""Project settings: what the crew may do on a project without its owner.

One record per project (``project_settings``, migration 0047). Every section
forbids unknown keys, so a typo is refused rather than silently ignored. Later
changes add sections (storage, team, vision) as optional fields, so older
records stay valid.

A missing record is never read as "allowed": ``may()`` treats it as
``owner_only`` and the page says "Not set up yet".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MergePermission = Literal["owner_only", "crew_low", "crew_low_medium"]
SprintPlanPermission = Literal["owner_approves", "within_policy"]
DirectionPermission = Literal["owner_approves"]
Risk = Literal["low", "medium", "high"]
ConsentState = Literal["none", "active", "expired", "paused"]

CONSENT_DAYS = 30


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AutoApproveIssue(_Strict):
    """Issues of this class the crew may file as ready, up to this risk."""

    cls: str = Field(min_length=1, max_length=40)
    max_risk: Risk = "low"


class NeverAutoApproveIssue(_Strict):
    """Issues of this class always wait for the owner; this wins over auto-approve."""

    cls: str = Field(min_length=1, max_length=40)


class IssuePolicy(_Strict):
    auto_approve: list[AutoApproveIssue] = Field(default_factory=list)
    never_auto_approve: list[NeverAutoApproveIssue] = Field(default_factory=list)


class Consent(_Strict):
    """The owner's opt-in for crew merges. Choosing a crew merge option is the
    consent: it lasts 30 days, then asks again. Pause is a one-click stop."""

    consented_at: datetime
    expires_at: datetime
    paused: bool = False

    @model_validator(mode="after")
    def _expires_after_consent(self) -> Consent:
        if _aware(self.expires_at) <= _aware(self.consented_at):
            raise ValueError("consent must expire after it was given")
        return self

    @classmethod
    def granted(cls, now: datetime | None = None) -> Consent:
        now = now or datetime.now(tz=UTC)
        return cls(consented_at=now, expires_at=now + timedelta(days=CONSENT_DAYS))

    def state(self, now: datetime | None = None) -> ConsentState:
        now = now or datetime.now(tz=UTC)
        if self.paused:
            return "paused"
        if _aware(self.expires_at) <= now:
            return "expired"
        return "active"


def consent_state(consent: Consent | None, now: datetime | None = None) -> ConsentState:
    return "none" if consent is None else consent.state(now)


class Permissions(_Strict):
    merge: MergePermission = "owner_only"
    sprint_plans: SprintPlanPermission = "owner_approves"
    # Fixed in v1: shown on the page, not editable.
    direction: DirectionPermission = "owner_approves"
    issues: IssuePolicy = Field(default_factory=IssuePolicy)
    consent: Consent | None = None


StorageMode = Literal["minions_default"]


class Storage(_Strict):
    """Where the crew keeps what it writes about the project (onboarding-v2 D4).

    One choice today; ``byo-storage`` adds the owner's own S3 location. Every
    project uses Minions' database now, so the default is the truth for all."""

    mode: StorageMode = "minions_default"


class ProjectSettings(_Strict):
    permissions: Permissions = Field(default_factory=Permissions)
    storage: Storage = Field(default_factory=Storage)


class StoredSettings(BaseModel):
    """A project's settings as stored: the version is the compare-and-set token."""

    tenant_id: str
    project: str
    version: int = Field(ge=1)
    settings: ProjectSettings
    updated_at: datetime
    updated_by: str = Field(min_length=1)


class SettingsChange(BaseModel):
    """One changed path ("permissions.merge"): who, when, before and after."""

    tenant_id: str
    project: str
    version: int = Field(ge=1)
    at: datetime
    by: str = Field(min_length=1)
    path: str = Field(min_length=1)
    before: object | None = None
    after: object | None = None


# Paths compared one by one for the change history. Lists and consent are
# compared whole: a change to them reads as one line.
TRACKED_PATHS = (
    "permissions.merge",
    "permissions.sprint_plans",
    "permissions.direction",
    "permissions.issues.auto_approve",
    "permissions.issues.never_auto_approve",
    "permissions.consent",
    "storage.mode",
)


def _at(doc: dict[str, object], path: str) -> object | None:
    cur: object | None = doc
    for part in path.split("."):
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


def diff(
    before: ProjectSettings | None, after: ProjectSettings
) -> list[tuple[str, object | None, object | None]]:
    """The tracked paths whose value changed, as (path, before, after) in JSON form."""
    a = after.model_dump(mode="json")
    b = before.model_dump(mode="json") if before is not None else None
    out: list[tuple[str, object | None, object | None]] = []
    for path in TRACKED_PATHS:
        old = _at(b, path) if b is not None else None
        new = _at(a, path)
        if b is None or old != new:
            out.append((path, old, new))
    return out


def json_schema() -> dict[str, object]:
    """The schema the web validates server actions against (generated to
    ``web/lib/generated/project-settings.schema.json``)."""
    return ProjectSettings.model_json_schema()
