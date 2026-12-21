"""Project manifest — declares a managed project's identity, budget, team, and policies."""

from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from minions.settings.model import TeamSettings

logger = logging.getLogger(__name__)


class RenewalItem(BaseModel):
    """A dated obligation Site Sentry watches — a license/subscription
    renewal or a scheduled credential rotation.

    Only the *date* is tracked, never the secret itself: this stays inside
    the "agents never read secrets" guarantee. Site Sentry flags each item
    as its ``due`` date approaches (amber ≤30d, red ≤7d / overdue) on the
    Sentry page and rolls upcoming ones into the Friday digest.
    """

    name: str  # human label, e.g. "Vercel Pro" or "ANTHROPIC_API_KEY"
    due: date  # YYYY-MM-DD the license renews / the secret must be rotated by
    url: str | None = None  # optional link to the renewal/rotation console
    note: str | None = None  # optional free text ("annual", "PCI requirement")


class ManifestSource(BaseModel):
    """Where the project lives. Either ``path`` (local working tree) or
    ``repo`` (``owner/name``) must be set; if both are provided, ``path``
    is preferred when it exists. Resolution happens in
    :func:`minions.working_tree.resolve_working_tree`.
    """

    kind: Literal["github", "local"]
    path: str | None = None
    repo: str | None = None
    default_branch: str = "main"


class TeamOverrides(BaseModel):
    model_config = ConfigDict(extra="allow")

    intern: bool = True
    engineers: int = 3
    enable_security_champion: bool = True


class TierOverrides(BaseModel):
    model_config = ConfigDict(extra="allow")

    default: str | None = None


class AutoApproveRule(BaseModel):
    cls: str = Field(alias="class")
    max_risk: Literal["low", "medium", "high"] = "low"

    model_config = ConfigDict(populate_by_name=True)


class NeverAutoApproveRule(BaseModel):
    cls: str = Field(alias="class")

    model_config = ConfigDict(populate_by_name=True)


class ApprovalChannels(BaseModel):
    email: bool = True
    github_pr: bool = True
    local_branch_prefix: str | None = None


class DeliveryTargets(BaseModel):
    scope: Literal["portfolio", "project"] = "portfolio"
    share_weight: float = 1.0
    features_per_week: float | None = None
    bugs_per_week: float | None = None
    tech_debt_per_week: float | None = None


class DossierFreshnessOverrides(BaseModel):
    """Per-project freshness thresholds for ``PROJECT_DOSSIER.md``.

    Planning reads the latest merged dossier and labels it ``ok``/``stale``/
    ``very_stale`` based on these. Defaults match the spec.
    """

    ok_max_age_days: int = 14
    ok_max_commit_drift: int = 200
    stale_max_age_days: int = 30
    stale_max_commit_drift: int = 500


class DossierConfig(BaseModel):
    """Per-project knobs for the agent-authored dossier.

    The dossier itself is generated and maintained by the discoverer crew; this
    block only configures publication target and the rate-limit on agent-
    proposed GitHub issues. See ``openspec/changes/project-dossier-and-
    grounded-planning/``.
    """

    publish: bool = True
    max_new_issues_per_cycle: int = 5
    freshness_overrides: DossierFreshnessOverrides = Field(
        default_factory=DossierFreshnessOverrides
    )

    @field_validator("max_new_issues_per_cycle")
    @classmethod
    def _cap_must_be_positive(cls, v: int) -> int:
        if v < 0:
            raise ValueError("max_new_issues_per_cycle must be >= 0")
        return v


class HeadcountLimits(BaseModel):
    engineers: int = 8
    senior_engineers: int = 4
    qa: int = 3
    architects: int = 2
    total_team_size: int = 20


class HealthCheck(BaseModel):
    """One probe against the deployed site after a merge."""

    path: str  # "/" or "/api/health"
    # Display label for HQ ("Guest auth"); falls back to the path.
    name: str | None = None
    # One acceptable status, or the set of them — an auth endpoint that
    # must reject anonymous calls is expect_status=[401, 403], not 200.
    expect_status: int | list[int] = 200
    expect_body_contains: str | None = None
    timeout_seconds: float = 10.0

    def expected_statuses(self) -> list[int]:
        if isinstance(self.expect_status, int):
            return [self.expect_status]
        return list(self.expect_status)


class DeployConfig(BaseModel):
    """Per-project post-deploy verification config.

    ``target=none`` skips verification entirely (used for projects that
    do not deploy on every merge — pure libraries, docs-only repos, etc.).
    For ``target=vercel``, the orchestrator polls the Vercel API for the
    deployment matching the merge sha, then probes ``production_url``
    via each ``health_checks`` entry. On any failed check, files a
    ``risk=high`` Decision proposing rollback.
    """

    target: str = "none"  # "vercel" | "generic" | "none"
    production_url: str | None = None
    health_checks: list[HealthCheck] = Field(default_factory=list)
    # When True the verifier also fetches the first N <img src="…"> URLs
    # off the production_url home page and checks each returns 2xx.
    # Catches the next/image-optimizer outage class without a headless
    # browser.
    check_image_assets: bool = True
    max_image_assets: int = 5
    max_wait_minutes: int = 15
    # Tenant Site Sentry (openspec tenant-site-sentry D2). "deployment" means
    # the URL came from a successful production deployment_status of the
    # project's own repo; only those URLs are probed for tenants. "manual"
    # (or None) is the founder's YAML. ``production_url_seen_at`` is the time
    # of the deployment status that set it, so a late, older event can't
    # overwrite a newer URL.
    production_url_source: Literal["manual", "deployment"] | None = None
    production_url_seen_at: datetime | None = None

    @field_validator("production_url_seen_at", mode="before")
    @classmethod
    def _postgres_timestamp_text(cls, v: object) -> object:
        # Rows written before #269 hold Postgres's text form of a timestamptz
        # ("2026-12-09 21:17:23+00"), which pydantic rejects; that one field
        # made the whole tenant manifest unloadable. fromisoformat reads both.
        if isinstance(v, str):
            try:
                return datetime.fromisoformat(v)
            except ValueError:
                return v
        return v


class FlowControl(BaseModel):
    """Per-project flow-control knobs that guard token spend + GitHub noise.

    `max_open_prs` caps the number of distinct open minions-authored PRs the
    sweep is allowed to leave outstanding for one project at once. Default
    is 5; the operator can lift it per project in the manifest. When the
    cap is hit, the next ``execute-approved`` and ``pr-followup`` sweeps
    refuse to queue new work for that project until existing PRs are
    merged or closed.
    """

    max_open_prs: int = 5

    # Max in-place retries the owner sweep is allowed against ONE PR before
    # escalating to the operator. After the cap, no more engineer-crew
    # dispatches fire for that PR until the operator answers the escalation
    # Question Record. Keeps a stuck PR from burning the project's monthly
    # budget on infinite retries.
    max_retries_per_pr: int = 3

    # crew-ships-end-to-end D4: the same cap, applied to SKIPS counted by
    # stable reason code. Consecutive identical-code skips escalate at
    # max_retries_per_pr; these two ceilings bound the whole repair
    # episode even when the reasons alternate, so alternation is not an
    # escape hatch. Defaults: 3x the retry cap for the episode total, one
    # week for the episode age.
    max_skip_attempts_per_episode: int = 9
    max_skip_episode_hours: int = 168


class InitiativeConfig(BaseModel):
    """Crew initiative knobs (openspec crew-initiative, design §1 and §8).

    The crew finds low-risk work on its own when it has capacity. These cap
    how much it takes on. ``MINIONS_INITIATIVE=off`` turns initiative off
    everywhere, whatever a manifest says.
    """

    enabled: bool = True
    # Capacity: in-flight initiative items, and ready work not yet claimed.
    max_in_flight: int = Field(default=1, ge=0, le=5)
    ready_floor: int = Field(default=2, ge=0, le=20)
    # Noise: proposals filed per project per week, and per tenant per day.
    max_filed_per_week: int = Field(default=3, ge=0, le=20)
    max_filed_per_tenant_day: int = Field(default=10, ge=0, le=50)
    # Spend: one project's triage stops here.
    max_usd_per_run: float = Field(default=0.25, ge=0.0, le=5.0)
    # Proceed on silence: hours before a default-yes item goes ahead.
    default_yes_hours: int = Field(default=72, ge=24, le=24 * 14)
    # Lanes (always-busy-crew): at most this many items in flight per lane, and
    # the ready items a lane should hold before the groomer looks at it.
    max_in_flight_per_lane: int = Field(default=1, ge=1, le=3)
    lane_floor: int = Field(default=1, ge=0, le=5)
    # Silence is not approval. False sends every default_yes item to the owner
    # (set for projects onboarded into launch).
    default_yes_enabled: bool = True


class LaunchBrief(BaseModel):
    """What a fresh project is for, in the owner's words (always-busy-crew).

    The repo cannot say this for a project with nothing built yet, so it is the
    grounding source for the launch plan, and plan items cite it by line.
    """

    goal: str = Field(default="", max_length=600)  # what the project should do
    poc_means: str = Field(default="", max_length=600)  # what they would show someone

    @property
    def lines(self) -> list[tuple[str, str]]:
        return [
            (k, v.strip()) for k, v in (("goal", self.goal), ("poc", self.poc_means)) if v.strip()
        ]


class StageEvidenceItem(BaseModel):
    signal: str
    met: bool
    detail: str = ""


class Manifest(BaseModel):
    """Per-project manifest, loaded from minions/projects/<name>.yaml."""

    name: str
    description: str
    source: ManifestSource

    weekly_budget_usd: float
    monthly_budget_usd: float
    planning_guidance: str = Field(default="", max_length=4000)

    cadence_profile: Literal["v0_frugal", "v1_balanced", "v2_full"] = "v0_frugal"

    # Optional per-project planning day. When set, ``run_weekly_planning``
    # only files a proposal for this project when today's UTC weekday matches.
    # Lets the operator stagger sprint proposals across the week instead of
    # receiving all 5 on Monday morning. None = legacy behavior (run on the
    # cron's day regardless).
    planning_day: (
        Literal[
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
            "saturday",
            "sunday",
        ]
        | None
    ) = None

    delivery_targets: DeliveryTargets = Field(default_factory=DeliveryTargets)

    team: TeamOverrides = Field(default_factory=TeamOverrides)

    # team-presets D4: the owner's chosen team, read from project_settings
    # when the manifest is loaded (never written to YAML or manifest_json).
    # None: the owner has not chosen, and ``team`` above shapes the crew.
    crew_team: TeamSettings | None = None
    headcount_limits: HeadcountLimits | None = None
    tier_overrides: TierOverrides = Field(default_factory=TierOverrides)

    auto_approve: list[AutoApproveRule] = Field(default_factory=list)
    never_auto_approve: list[NeverAutoApproveRule] = Field(default_factory=list)

    approval_channels: ApprovalChannels = Field(default_factory=ApprovalChannels)

    # Optional display-name registry: maps role.value → name (single-seat) or list of names (multi-seat).
    # Used in CLI, approval notifications, PR comments, CrewAI Agent role strings.
    # Excess seats beyond the named list fall back to <role>@<project>#<idx>.
    agents: dict[str, str | list[str]] = Field(default_factory=dict)

    owner: str

    # Set only for projects loaded from tenant_projects (Postgres), never for
    # projects/*.yaml on disk. None means "the founder's own portfolio" and
    # preserves every existing single-tenant code path unchanged.
    tenant_id: str | None = None

    # Lifetime (never resetting) spend cap for the free sandbox tier — set
    # only for sandbox-tenant projects. None means no lifetime cap (the
    # existing monthly_budget_usd cap still applies). See budget.evaluate().
    sandbox_budget_usd: float | None = None

    # Per-project ritual cadence for tenants (control plane, epic #212, C3).
    # Interval-based: the next run is the previous one plus this many hours.
    # Only the job scheduler (scheduled/scheduler.py) reads them; founder
    # projects keep their workflow crons. v1 sets them by SQL for test tenants.
    planning_cadence_hours: int = Field(default=168, ge=1, le=24 * 30)
    scrum_cadence_hours: int = Field(default=168, ge=1, le=24 * 30)

    # Stage and launch (always-busy-crew task 4). Written at onboarding and
    # never recomputed for an existing project. ``launch_eligible`` is set only
    # by the onboarding path that ships with launch mode, so no existing tenant
    # is ever put into launch mode.
    stage: Literal["fresh", "poc_ready", "unknown"] | None = None
    stage_source: Literal["classified", "owner"] | None = None
    stage_evidence: list[StageEvidenceItem] = Field(default_factory=list)
    launch_brief: LaunchBrief | None = None
    launch_eligible: bool = False
    # The owner can switch launch mode off early, or extend it by one sprint.
    launch_mode: Literal["auto", "off"] = "auto"
    launch_extended: bool = False
    # Launch spend limit in USD (always-busy-crew task 7), separate from the
    # monthly and sandbox caps. None means the launch default. Only the owner
    # raises it, and each change is recorded.
    launch_budget_usd: float | None = Field(default=None, gt=0)

    # Autonomy consent (always-busy-crew task 8). Its own opt-in, separate from
    # approving a sprint: off until the owner grants it, 30 days, then asks
    # again. ``autonomy_paused`` is the owner's one-click pause. The notifier
    # fields record the owner's test notification (autonomy needs one delivered).
    autonomy_consented_at: datetime | None = None
    autonomy_expires_at: datetime | None = None
    autonomy_paused: bool = False
    notifier_test_requested_at: datetime | None = None
    notifier_test_attempted_at: datetime | None = None
    notifier_verified_at: datetime | None = None
    # Merges per project per UTC day (always-busy-crew gate 8).
    autonomy_daily_cap: int = Field(default=10, ge=1, le=50)
    # Set when a bad merge froze autonomy; only the owner lifts it (task 8c).
    autonomy_frozen_at: datetime | None = None
    autonomy_frozen_reason: str | None = None
    # Set when the notification for an autonomous step failed; merges for the
    # project pause until a notification is delivered.
    autonomy_notify_failed_at: datetime | None = None

    risk_thresholds: dict[str, Any] | None = None

    dossier: DossierConfig = Field(default_factory=DossierConfig)
    flow_control: FlowControl = Field(default_factory=FlowControl)
    initiative: InitiativeConfig = Field(default_factory=InitiativeConfig)
    preflight: PreflightConfig = Field(default_factory=lambda: _default_preflight())
    deploy: DeployConfig = Field(default_factory=DeployConfig)

    # Site Sentry "renewal radar": dated obligations to watch. Dates only —
    # never the secret values (see RenewalItem). ``renewals`` = licenses /
    # subscriptions; ``secret_rotations`` = credentials due for rotation.
    renewals: list[RenewalItem] = Field(default_factory=list)
    secret_rotations: list[RenewalItem] = Field(default_factory=list)

    @field_validator("agents", mode="before")
    @classmethod
    def _coerce_agents(cls, v: Any) -> Any:
        # YAML parses an empty mapping with only commented children as None.
        return {} if v is None else v


def _default_preflight() -> PreflightConfig:
    # Local import to avoid a cycle: preflight.models imports nothing from
    # manifest, and manifest only needs the type at field-construction time.
    from minions.preflight.models import PreflightConfig

    return PreflightConfig()


# Resolve the forward reference so Pydantic can construct Manifest instances
# without callers having to call model_rebuild() themselves. Mirrors the
# pattern used for DossierDigest at the bottom of onboarding/profile.py.
from minions.preflight.models import PreflightConfig  # noqa: E402, F401

Manifest.model_rebuild()


def load_manifest(path: Path) -> Manifest:
    """Load and validate a project manifest from YAML."""
    raw = yaml.safe_load(path.read_text())
    try:
        return Manifest.model_validate(raw)
    except ValidationError as e:
        raise ValueError(f"manifest at {path} failed validation:\n{e}") from e


def load_active_manifests(projects_dir: Path) -> dict[str, Manifest]:
    """Load every active manifest: the founder's projects/*.yaml plus every
    tenant's manifest from Postgres (tenant_projects).

    Skips filesystem entries whose parent directory begins with `_` (e.g.,
    `_deferred/`). Sorted by file name for deterministic ordering. Tenant
    manifests are merged in on a best-effort basis — a DB error (e.g. no
    MINIONS_DATABASE_URL in local/CI dev) never blocks the founder's own
    portfolio from loading — *unless* enforcement is on
    (``MINIONS_ENFORCE_SOURCE_OF_TRUTH=1``): then a tenant-load failure
    re-raises instead of silently dropping every tenant manifest, which
    downstream sweeps would otherwise misreport as "manifest not found"
    for every tenant project (RCA-2 R3).
    """
    manifests: dict[str, Manifest] = {}
    for yaml_path in sorted(projects_dir.glob("*.yaml")):
        if yaml_path.parent.name.startswith("_"):
            continue
        m = load_manifest(yaml_path)
        manifests[m.name] = m

    # Local import: avoids a cycle (portfolio_per_tenant imports Manifest).
    from minions.config.portfolio_per_tenant import load_tenant_manifests

    try:
        manifests.update(load_tenant_manifests())
    except Exception as e:  # noqa: BLE001 — tenant sweep never blocks the founder
        # Enforcement (PR 4) turns this swallow into a silent-divergence
        # channel: the tenant manifests vanish and every tenant record is
        # later reported "manifest not found" instead of failing loud at
        # the real cause. Fail loud when enforcement is on; observe mode
        # keeps the best-effort load (dark-safe).
        from minions.db.enforcement import enforcement_enabled

        if enforcement_enabled():
            raise
        logger.warning("load_tenant_manifests failed, continuing without it: %s", e)

    # PR 5 task 7: once the founder's projects are backfilled into
    # tenant_projects, the DB rows are the same projects' truth and win
    # over the YAML copies. No-op until the backfill runs; the YAML
    # fallback itself is removed at a separately gated step.
    import os

    from minions.founder_projects import prefer_founder_db_rows

    manifests = prefer_founder_db_rows(
        manifests,
        founder_tenant_id=(os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip() or None,
    )

    attach_founder_teams(manifests)
    return manifests


def attach_founder_teams(manifests: dict[str, Manifest]) -> None:
    """Give the founder's YAML projects the team saved in their settings
    (team-presets D4). Best effort: with no database the crew is unchanged."""
    founder = [m for m in manifests.values() if m.tenant_id is None and m.crew_team is None]
    if not founder:
        return
    from minions.config.portfolio_per_tenant import load_founder_teams

    try:
        teams = load_founder_teams([m.name for m in founder])
    except Exception as e:  # noqa: BLE001 — a missing team never blocks a crew
        logger.warning("load_founder_teams failed, crews keep their manifest team: %s", e)
        return
    for m in founder:
        if m.name in teams:
            m.crew_team = teams[m.name]
