"""Clone-failure state for planning — JSON backend + the shared rules.

#518: when a project's repo cannot be read (the clone inside
``build_profile`` fails — repo not found, dead token, network), the weekly
planning sweep used to retry on the normal cadence forever and record the
identical "repo could not be read" failure in Activity every cycle. This
store is the per-(tenant, project) memory that stops the loop:

* a failure is *recorded* once per distinct error signature — identical
  repeats only advance the counter and the cooldown;
* while a project is in cooldown, planning does not attempt the clone at
  all — the project just stays in its repo-unreadable blocked state;
* the cooldown doubles per consecutive failure (1h → 2h → 4h … capped at
  24h), and a successful read clears the state outright.

The lifecycle rules live here as pure functions so both backends share
them (same split as ``minions.jobs.models`` / the sprint counter).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

# Cooldown after the 1st, 2nd, 3rd… consecutive clone failure: one hour,
# doubling, capped at a day. A repo that is genuinely gone is retried at
# most once a day; one that flickers recovers within an hour or two.
_MAX_COOLDOWN = timedelta(hours=24)


def cooldown_for(failures: int) -> timedelta:
    """Delay before the next clone attempt, after ``failures`` (≥ 1)
    consecutive failures."""
    hours = 2 ** (max(failures, 1) - 1)
    return min(timedelta(hours=hours), _MAX_COOLDOWN)


def error_signature(error: str | None) -> str:
    """The dedup key for a clone failure: the recorded error text itself.

    The planning sweep records ``f"{type(e).__name__}: {e}"`` for a failed
    profile build; for one root cause that string is identical across
    cycles (same git command, same stderr — tokens are redacted before the
    error is built), so identical repeats share a signature and a changed
    failure mode does not.
    """
    return " ".join((error or "unknown error").split())


class CloneFailureState(BaseModel):
    """One project's unreadable-repo state."""

    tenant_id: str = ""  # "" is the founder tenant
    project: str
    failures: int  # consecutive failures, across signature changes
    error_signature: str
    last_error: str
    first_failed_at: datetime
    last_failed_at: datetime
    next_attempt_at: datetime


def in_cooldown(state: CloneFailureState | None, now: datetime) -> bool:
    """Whether planning should leave this project's repo alone for now."""
    return state is not None and now < state.next_attempt_at


def apply_failure(
    state: CloneFailureState | None,
    *,
    tenant_id: str,
    project: str,
    error: str | None,
    now: datetime,
) -> tuple[CloneFailureState, bool]:
    """Fold one failed clone attempt into the state.

    Returns the new state and whether the failure should be *recorded*
    (an Activity entry): True only for the first failure and for a failure
    whose signature differs from the previous one. Identical repeats
    advance the count and the cooldown but record nothing new. A changed
    error updates the signature; the consecutive count keeps growing.
    """
    signature = error_signature(error)
    record = state is None or state.error_signature != signature
    failures = (state.failures if state is not None else 0) + 1
    new_state = CloneFailureState(
        tenant_id=tenant_id,
        project=project,
        failures=failures,
        error_signature=signature,
        last_error=error or "unknown error",
        first_failed_at=state.first_failed_at if state is not None else now,
        last_failed_at=now,
        next_attempt_at=now + cooldown_for(failures),
    )
    return new_state, record


class CloneHealthStoreLike(Protocol):
    def get(self, tenant_id: str, project: str) -> CloneFailureState | None: ...

    def record_failure(
        self, tenant_id: str, project: str, error: str | None, *, now: datetime
    ) -> tuple[CloneFailureState, bool]:
        """Apply one failed attempt; returns (state, should_record)."""
        ...

    def clear(self, tenant_id: str, project: str) -> None:
        """Forget the state (the repo read fine again)."""
        ...

    def list_all(self) -> list[CloneFailureState]: ...


def _key(tenant_id: str, project: str) -> str:
    return f"{tenant_id}|{project}"


class CloneHealthStore:
    """JSON file backing for clone-failure state. Atomic via file lock.

    File shape: ``{ "<tenant_id>|<project>": {…state…} }``.
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            return json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    def _locked(self) -> Any:
        import filelock

        lock_path = str(self.path) + ".lock"
        Path(lock_path).parent.mkdir(parents=True, exist_ok=True)
        return filelock.FileLock(lock_path, timeout=10)

    def get(self, tenant_id: str, project: str) -> CloneFailureState | None:
        record = self._load().get(_key(tenant_id, project))
        if not record:
            return None
        return CloneFailureState.model_validate(record)

    def record_failure(
        self, tenant_id: str, project: str, error: str | None, *, now: datetime
    ) -> tuple[CloneFailureState, bool]:
        with self._locked():
            data = self._load()
            raw = data.get(_key(tenant_id, project))
            state = CloneFailureState.model_validate(raw) if raw else None
            new_state, record = apply_failure(
                state, tenant_id=tenant_id, project=project, error=error, now=now
            )
            data[_key(tenant_id, project)] = new_state.model_dump(mode="json")
            self._save(data)
            return new_state, record

    def clear(self, tenant_id: str, project: str) -> None:
        with self._locked():
            data = self._load()
            if data.pop(_key(tenant_id, project), None) is not None:
                self._save(data)

    def list_all(self) -> list[CloneFailureState]:
        return [
            CloneFailureState.model_validate(record) for record in self._load().values() if record
        ]
