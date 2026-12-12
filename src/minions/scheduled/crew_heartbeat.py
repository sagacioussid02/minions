"""Crew heartbeat sweep — records lightweight availability check-ins.

This entrypoint does not run LLMs, does not open PRs, and does not call GitHub.
It simply emits activity events for the configured roster so the operator
console can distinguish "available and waiting" from "never seen".
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from minions.activity import ActivityEntry, append, read_log
from minions.agents.roster import (
    AUDIT,
    SHARED_EXECUTIVE,
    SHARED_SPECIALIST,
    project_role_slots,
)
from minions.models.manifest import Manifest, load_active_manifests


class HeartbeatOutcome(BaseModel):
    scope: str
    project: str | None = None
    status: Literal["checked_in", "error"]
    roles: list[str] = Field(default_factory=list)
    error: str | None = None


class MissedRitual(BaseModel):
    project: str
    ritual: str
    expected_at: str
    run_id: str


class CrewHeartbeatReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[HeartbeatOutcome] = Field(default_factory=list)
    missed_rituals: list[MissedRitual] = Field(default_factory=list)

    @property
    def checked_in(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "checked_in")

    @property
    def errored(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "error")

    @property
    def missed(self) -> int:
        return len(self.missed_rituals)


class RitualExpectation(BaseModel):
    workflow: str
    cron: str
    event: Literal["scrum_created", "sprint_planned"]
    grace_minutes: int = Field(gt=0)
    label: str


class RitualSchedules(BaseModel):
    scrum: RitualExpectation
    weekly_planning: RitualExpectation


_SCHEDULES_PATH = Path(__file__).with_name("ritual_schedules.json")


def run_crew_heartbeat(
    *,
    projects_dir: Path,
    activity_log_path: Path | None = None,
    now: datetime | None = None,
    schedules_path: Path | None = None,
) -> CrewHeartbeatReport:
    """Record one availability check-in per project crew plus shared layers."""
    if now is not None and now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    started_dt = (now or datetime.now(tz=UTC)).astimezone(UTC)
    outcomes: list[HeartbeatOutcome] = []
    manifests = load_active_manifests(projects_dir)

    for name, manifest in sorted(manifests.items()):
        roles = _unique(role.value for role in project_role_slots(manifest))
        try:
            _append_checkin(
                project=name,
                scope=f"project:{name}",
                roles=roles,
                timestamp=started_dt,
                activity_log_path=activity_log_path,
            )
            outcomes.append(
                HeartbeatOutcome(
                    scope=f"project:{name}",
                    project=name,
                    status="checked_in",
                    roles=roles,
                )
            )
        except Exception as e:  # noqa: BLE001 — isolate one bad project
            outcomes.append(
                HeartbeatOutcome(
                    scope=f"project:{name}",
                    project=name,
                    status="error",
                    roles=roles,
                    error=str(e),
                )
            )

    shared_roles = _unique(role.value for role in [*SHARED_EXECUTIVE, *SHARED_SPECIALIST, *AUDIT])
    try:
        _append_checkin(
            project="",
            scope="shared",
            roles=shared_roles,
            timestamp=started_dt,
            activity_log_path=activity_log_path,
        )
        outcomes.append(
            HeartbeatOutcome(
                scope="shared",
                project=None,
                status="checked_in",
                roles=shared_roles,
            )
        )
    except Exception as e:  # noqa: BLE001
        outcomes.append(
            HeartbeatOutcome(
                scope="shared",
                project=None,
                status="error",
                roles=shared_roles,
                error=str(e),
            )
        )

    missed_rituals = _record_missed_rituals(
        manifests=manifests,
        now=started_dt,
        activity_log_path=activity_log_path,
        schedules_path=schedules_path or _SCHEDULES_PATH,
    )
    finished_dt = datetime.now(tz=UTC) if now is None else started_dt
    return CrewHeartbeatReport(
        started_at=started_dt.isoformat(),
        finished_at=finished_dt.isoformat(),
        outcomes=outcomes,
        missed_rituals=missed_rituals,
    )


def _append_checkin(
    *,
    project: str,
    scope: str,
    roles: list[str],
    timestamp: datetime,
    activity_log_path: Path | None,
) -> None:
    append(
        ActivityEntry(
            timestamp=timestamp,
            event="crew_checkin",
            run_id=f"heartbeat-{scope}-{uuid.uuid4().hex}",
            crew="crew_heartbeat",
            project=project,
            decision_id="",
            agents=tuple(roles),
        ),
        path=activity_log_path,
    )


def _record_missed_rituals(
    *,
    manifests: dict[str, Manifest],
    now: datetime,
    activity_log_path: Path | None,
    schedules_path: Path,
) -> list[MissedRitual]:
    schedules = RitualSchedules.model_validate(json.loads(schedules_path.read_text()))
    entries = read_log(activity_log_path)
    known_misses = {
        entry.run_id for entry in entries if entry.event == "ritual_missed" and entry.run_id
    }
    missed: list[MissedRitual] = []
    rituals = (
        ("scrum", schedules.scrum),
        ("weekly_planning", schedules.weekly_planning),
    )
    for ritual_name, expectation in rituals:
        grace = timedelta(minutes=expectation.grace_minutes)
        for scheduled_at in _due_weekly_runs(expectation.cron, now, grace):
            window_end = scheduled_at + grace
            for manifest in _scheduled_projects(ritual_name, manifests, scheduled_at):
                if any(
                    entry.event == expectation.event
                    and entry.project == manifest.name
                    and _entry_matches_manifest(entry, manifest)
                    and scheduled_at <= _as_utc(entry.timestamp) <= window_end
                    for entry in entries
                ):
                    continue
                run_id = _missed_run_id(ritual_name, manifest, scheduled_at)
                if run_id in known_misses:
                    continue
                append(
                    ActivityEntry(
                        timestamp=now,
                        event="ritual_missed",
                        run_id=run_id,
                        crew="cadence_watch",
                        project=manifest.name,
                        decision_id="",
                        agents=(),
                        tenant_id=manifest.tenant_id,
                        extra={
                            "ritual": ritual_name,
                            "label": expectation.label,
                            "expected_at": scheduled_at.isoformat(),
                            "window_ends_at": window_end.isoformat(),
                            "workflow": expectation.workflow,
                            "schedule": expectation.cron,
                        },
                    ),
                    path=activity_log_path,
                )
                known_misses.add(run_id)
                missed.append(
                    MissedRitual(
                        project=manifest.name,
                        ritual=ritual_name,
                        expected_at=scheduled_at.isoformat(),
                        run_id=run_id,
                    )
                )
    return missed


def _scheduled_projects(
    ritual_name: str,
    manifests: dict[str, Manifest],
    scheduled_at: datetime,
) -> list[Manifest]:
    ordered = sorted(manifests)
    if not ordered:
        return []
    if ritual_name == "weekly_planning":
        index = scheduled_at.isocalendar().week % len(ordered)
        ordered = [ordered[index]]
    return [manifests[name] for name in ordered]


def _due_weekly_runs(cron: str, now: datetime, grace: timedelta) -> list[datetime]:
    fields = cron.split()
    if len(fields) != 5 or fields[2:4] != ["*", "*"]:
        raise ValueError(f"unsupported ritual workflow cron: {cron}")
    try:
        minute, hour, cron_weekday = int(fields[0]), int(fields[1]), int(fields[4])
    except ValueError as exc:
        raise ValueError(f"unsupported ritual workflow cron: {cron}") from exc
    if not 0 <= minute <= 59 or not 0 <= hour <= 23 or not 0 <= cron_weekday <= 7:
        raise ValueError(f"unsupported ritual workflow cron: {cron}")
    weekday = 6 if cron_weekday in (0, 7) else cron_weekday - 1
    current = _as_utc(now)
    scheduled = current.replace(hour=hour, minute=minute, second=0, microsecond=0)
    while scheduled > current or scheduled.weekday() != weekday:
        scheduled -= timedelta(days=1)
    return [scheduled] if scheduled + grace <= current else []


def _entry_matches_manifest(entry: ActivityEntry, manifest: Manifest) -> bool:
    return manifest.tenant_id is None or entry.tenant_id == manifest.tenant_id


def _missed_run_id(ritual_name: str, manifest: Manifest, scheduled_at: datetime) -> str:
    tenant_id = manifest.tenant_id or "founder"
    key = f"{tenant_id}|{manifest.name}|{ritual_name}|{scheduled_at.isoformat()}"
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return f"ritual-missed-{ritual_name}-{digest}"


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _unique(values: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out
