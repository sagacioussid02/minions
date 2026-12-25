"""Project settings: what the crew may do on a project without its owner.

One record per project (``project_settings``, migration 0047). Every section
forbids unknown keys, so a typo is refused rather than silently ignored. Later
changes add sections (storage, team, vision) as optional fields, so older
records stay valid.

``intent`` (ten-sprint-plan D1) is the owner's vision, targets and goals for
the next sprints. No field holds a date: sprints are numbers.

``team`` (team-presets D1) is the preset and the seats it resolved to. None
means the owner has not chosen: the project keeps its current crew.

``planning_cadence_hours`` (delivery-floor D9) is the owner's sprint-window
length in hours, 24 to 720. None means the owner has not set one: the
window resolver falls back to the manifest's cadence, then to 168.

A missing record is never read as "allowed": ``may()`` treats it as
``owner_only`` and the page says "Not set up yet".
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from minions.direction.model import has_date
from minions.team.presets import ENGINEERS_MAX, ENGINEERS_MIN, PRESETS, PresetName

MergePermission = Literal["owner_only", "crew_low", "crew_low_medium"]
SprintPlanPermission = Literal["owner_approves", "within_policy"]
DirectionPermission = Literal["owner_approves"]
Risk = Literal["low", "medium", "high"]
ConsentState = Literal["none", "active", "expired", "paused"]

CONSENT_DAYS = 30
# Goals are set for at most this many sprints after the current one (D1).
GOALS_AHEAD = 4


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


def _no_date(text: str) -> str:
    text = text.strip()
    if has_date(text):
        raise ValueError(f"name sprints, not dates: {text[:80]!r}")
    return text


class SprintGoal(_Strict):
    """The owner's goal for one sprint, by its absolute number. A project's
    first sprint is sprint 0 (the sprint counter starts there)."""

    sprint: int = Field(ge=0)
    text: str = Field(min_length=1, max_length=200)

    @field_validator("text")
    @classmethod
    def _text(cls, v: str) -> str:
        v = _no_date(v)
        if not v:
            raise ValueError("a sprint goal needs words")
        return v


class Intent(_Strict):
    """What the owner wants from the project (ten-sprint-plan D1). Empty means
    the crew derives goals from the dossier and states them as assumptions."""

    vision: str = Field(default="", max_length=600)
    targets: list[str] = Field(default_factory=list, max_length=5)
    sprint_goals: list[SprintGoal] = Field(default_factory=list, max_length=GOALS_AHEAD)

    @field_validator("vision")
    @classmethod
    def _vision(cls, v: str) -> str:
        return _no_date(v)

    @field_validator("targets")
    @classmethod
    def _targets(cls, v: list[str]) -> list[str]:
        out = [_no_date(t) for t in v]
        if any(not t or len(t) > 200 for t in out):
            raise ValueError("each target is 1 to 200 characters")
        return out

    @field_validator("sprint_goals")
    @classmethod
    def _goals(cls, v: list[SprintGoal]) -> list[SprintGoal]:
        numbers = [g.sprint for g in v]
        if len(set(numbers)) != len(numbers):
            raise ValueError("one goal per sprint")
        return sorted(v, key=lambda g: g.sprint)

    def goal_for(self, sprint: int) -> SprintGoal | None:
        return next((g for g in self.sprint_goals if g.sprint == sprint), None)

    def without_planned(self, through_sprint: int) -> Intent:
        """The intent with goals for sprints up to ``through_sprint`` dropped
        (they are planned; the history keeps them)."""
        kept = [g for g in self.sprint_goals if g.sprint > through_sprint]
        return self.model_copy(update={"sprint_goals": kept})

    @property
    def is_empty(self) -> bool:
        return not (self.vision or self.targets or self.sprint_goals)


def goals_window(current_sprint: int | None) -> list[int]:
    """The sprint numbers the owner may set goals for: the next 4 after the
    current one. Before the first plan that is sprints 0 to 3: the sprint
    counter numbers a project's first sprint 0."""
    start = 0 if current_sprint is None else current_sprint + 1
    return list(range(start, start + GOALS_AHEAD))


class TeamSettings(_Strict):
    """The project's team (team-presets D1): a preset and its resolved seats.

    Stored resolved, so a later change to a preset's definition never
    reshapes an existing team, and the history reads as the seats that
    changed. The PO, PE, QA and Auditor seats are always on."""

    preset: PresetName
    engineers: int = Field(ge=ENGINEERS_MIN, le=ENGINEERS_MAX)
    manager: bool
    security: bool
    ui_healthchecker: bool

    @classmethod
    def from_preset(cls, preset: PresetName) -> TeamSettings:
        return cls(preset=preset, **PRESETS[preset])


CADENCE_MIN_HOURS = 24
CADENCE_MAX_HOURS = 720


class ProjectSettings(_Strict):
    permissions: Permissions = Field(default_factory=Permissions)
    storage: Storage = Field(default_factory=Storage)
    intent: Intent = Field(default_factory=Intent)
    team: TeamSettings | None = None
    # Delivery-floor D9: the sprint window's length, set by the owner in HQ.
    planning_cadence_hours: int | None = Field(
        default=None, ge=CADENCE_MIN_HOURS, le=CADENCE_MAX_HOURS
    )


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
    "intent.vision",
    "intent.targets",
    "intent.sprint_goals",
    "planning_cadence_hours",
    "team.preset",
    "team.engineers",
    "team.manager",
    "team.security",
    "team.ui_healthchecker",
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
