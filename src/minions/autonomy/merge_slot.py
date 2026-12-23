"""Reserved daily merge slots (crew-ships-end-to-end D2, blocker B2).

The daily cap is a reservation, not a count of past merges. Before any
GitHub write, a worker atomically claims one of the day's
``autonomy_daily_cap`` slots for ``(project, date)``; this store's records
decide the cap — the after-the-fact ``_merges_today`` tally of
``autonomous_action`` events no longer does.

Reservation semantics (D2):

* One reservation is held by one worker (``holder_token``) for one PR.
* A completed merge **consumes** the reservation; an abort or a refused
  merge **releases** it.
* A bounded TTL releases a reservation **only while it is untouched** —
  no merge yet attempted — so a crash before the merge write cannot leak
  the day's slots.
* Once a merge has been attempted (the write-ahead attempt record,
  :meth:`MergeSlotStore.mark_attempted`), the slot stays charged until
  GitHub's state proves the outcome: merged → consumed, proven unmerged
  → released. An attempted-but-unproven reservation never expires back
  into the pool, and no second worker can take the slot meanwhile.

The store is a JSON file beside the other crew stores, keyed by
``"<project>|<date>"`` with a list of that day's reservations — same
persistence shape as ``RepairLeaseStore``, so it survives sweep restarts
by construction. A claim is a single load-check-save, so two workers
sharing the store file cannot both win the last slot: the second claim
re-reads the file and sees the first claim's record.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel

DEFAULT_MERGE_SLOT_TTL_SECONDS = 1800

# States that keep the day's slot charged.
CHARGED_STATES = ("reserved", "attempted", "consumed")


class MergeReservation(BaseModel):
    """One (project, date) daily-slot reservation for one PR."""

    reservation_id: str
    project: str
    day: str  # ISO date (UTC) the slot belongs to
    pr_number: int
    holder_token: str
    reviewed_head_sha: str | None = None
    # reserved -> attempted -> consumed | released
    state: str = "reserved"
    acquired_at: datetime
    expires_at: datetime
    merge_attempted_at: datetime | None = None
    settled_at: datetime | None = None
    release_reason: str | None = None


class SlotClaim(BaseModel):
    reservation: MergeReservation | None = None
    acquired: bool = False
    # When ``acquired`` is False, why (the cap, named for the owner).
    reason: str | None = None


class MergeSlotStore:
    """JSON file at ``data/local/merge_slots.json`` keyed by project|date."""

    def __init__(self, path: Path) -> None:
        self.path = path

    # -- persistence -----------------------------------------------------

    def _load_all(self) -> dict[str, list[dict]]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_all(self, data: dict[str, list[dict]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    @staticmethod
    def _key(project: str, day: str) -> str:
        return f"{project}|{day}"

    @staticmethod
    def day_of(now: datetime) -> str:
        return now.astimezone(UTC).date().isoformat()

    # -- reads -------------------------------------------------------------

    def reservations(self, project: str, day: str) -> list[MergeReservation]:
        raw = self._load_all().get(self._key(project, day)) or []
        return [MergeReservation.model_validate(r) for r in raw]

    def get(self, reservation_id: str) -> MergeReservation | None:
        for rows in self._load_all().values():
            for raw in rows:
                if raw.get("reservation_id") == reservation_id:
                    return MergeReservation.model_validate(raw)
        return None

    def for_pr(self, project: str, day: str, pr_number: int) -> MergeReservation | None:
        """The charged reservation held for this PR today, if any."""
        for r in self.reservations(project, day):
            if r.pr_number == pr_number and r.state in CHARGED_STATES:
                return r
        return None

    def charged_count(self, project: str, day: str, *, now: datetime | None = None) -> int:
        """Slots charged for (project, day): consumed, attempted (never
        expires), and reserved-and-unexpired. This count — from the
        reservation records — is what decides the cap."""
        now = now or datetime.now(tz=UTC)
        count = 0
        for r in self.reservations(project, day):
            if (
                r.state == "consumed"
                or r.state == "attempted"
                or r.state == "reserved"
                and r.expires_at > now
            ):
                count += 1
        return count

    # -- writes ------------------------------------------------------------

    def _put(self, reservation: MergeReservation) -> None:
        data = self._load_all()
        key = self._key(reservation.project, reservation.day)
        rows = [
            r for r in data.get(key, []) if r.get("reservation_id") != reservation.reservation_id
        ]
        rows.append(reservation.model_dump(mode="json"))
        data[key] = rows
        self._save_all(data)

    def _expire_untouched(self, project: str, day: str, now: datetime) -> None:
        """TTL expiry: release *untouched* reservations only. An attempted
        reservation is never expired back into the pool (D2)."""
        for r in self.reservations(project, day):
            if r.state == "reserved" and r.expires_at <= now:
                r.state = "released"
                r.settled_at = now
                r.release_reason = "reservation TTL expired before any merge was attempted"
                self._put(r)

    def claim(
        self,
        *,
        project: str,
        pr_number: int,
        holder_token: str,
        daily_cap: int,
        reviewed_head_sha: str | None = None,
        day: str | None = None,
        now: datetime | None = None,
        ttl_seconds: int = DEFAULT_MERGE_SLOT_TTL_SECONDS,
    ) -> SlotClaim:
        """Atomically claim one of the day's slots for one PR.

        Exactly one worker wins the last slot: the claim re-reads the
        store, expires untouched lapsed reservations, counts the charged
        records, and only then writes its own record. Re-claiming with
        the same holder token for the same PR is idempotent (crash
        recovery resumes under the live reservation)."""
        now = now or datetime.now(tz=UTC)
        day = day or self.day_of(now)
        self._expire_untouched(project, day, now)
        existing = self.for_pr(project, day, pr_number)
        if existing is not None and existing.holder_token == holder_token:
            return SlotClaim(reservation=existing, acquired=True)
        if existing is not None and existing.state in ("reserved", "attempted"):
            return SlotClaim(
                acquired=False,
                reason=f"PR #{pr_number} already holds a merge slot reservation",
            )
        if self.charged_count(project, day, now=now) >= daily_cap:
            return SlotClaim(
                acquired=False,
                reason=f"daily merge cap of {daily_cap} reached for {project} on {day}",
            )
        reservation = MergeReservation(
            reservation_id=uuid4().hex,
            project=project,
            day=day,
            pr_number=pr_number,
            holder_token=holder_token,
            reviewed_head_sha=reviewed_head_sha,
            acquired_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        self._put(reservation)
        return SlotClaim(reservation=reservation, acquired=True)

    def mark_attempted(
        self, reservation_id: str, *, now: datetime | None = None
    ) -> MergeReservation | None:
        """The write-ahead attempt record: persisted *before* the merge
        request is sent. From here the slot stays charged until GitHub
        proves the outcome — TTL no longer applies."""
        now = now or datetime.now(tz=UTC)
        r = self.get(reservation_id)
        if r is None or r.state == "consumed":
            return r
        r.state = "attempted"
        r.merge_attempted_at = r.merge_attempted_at or now
        self._put(r)
        return r

    def consume(
        self, reservation_id: str, *, now: datetime | None = None
    ) -> MergeReservation | None:
        now = now or datetime.now(tz=UTC)
        r = self.get(reservation_id)
        if r is None:
            return None
        r.state = "consumed"
        r.settled_at = now
        self._put(r)
        return r

    def release(
        self, reservation_id: str, *, reason: str, now: datetime | None = None
    ) -> MergeReservation | None:
        now = now or datetime.now(tz=UTC)
        r = self.get(reservation_id)
        if r is None or r.state == "consumed":
            return r
        r.state = "released"
        r.settled_at = now
        r.release_reason = reason[:300]
        self._put(r)
        return r


def day_key(when: datetime | date) -> str:
    if isinstance(when, datetime):
        return MergeSlotStore.day_of(when)
    return when.isoformat()


__all__ = [
    "CHARGED_STATES",
    "DEFAULT_MERGE_SLOT_TTL_SECONDS",
    "MergeReservation",
    "MergeSlotStore",
    "SlotClaim",
    "day_key",
]
