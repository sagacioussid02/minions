"""One active repair lease per PR (crew-ships-end-to-end D3, blocker B3).

Two dispatchers can try to repair the same crew PR: the tenant path's
fix decision (``scheduled/fix_decision.py``) and the PR owner sweep's
in-place repair (``scheduled/pr_owner_sweep.py``). This lease is the
contract that keeps them from colliding:

* One lease per ``(repo, PR number)`` — *not* per head. A head change
  while a lease is active never frees the PR for a second repair.
* The lease is bound to the triggering review and the head it was
  granted for (the head the holder read when it took the lease).
* The lease carries a TTL the holder heartbeats while it works. A lease
  with a live heartbeat is never taken over.
* A dead holder's lease (heartbeat stale, TTL lapsed) may be taken over
  only after the taker re-reads the PR's current head; the new lease
  binds to the head actually read and the takeover is recorded on the
  lease itself (``took_over_from``).
* Before pushing, the holder revalidates: it must still hold the lease
  and the PR's current head must still be the head the repair is based
  on. A moved head stops the repair for re-evaluation.

The store is a JSON file beside the other crew stores, keyed by
``"<repo>#<pr_number>"`` — same persistence shape as
``EngineerRunStore``, so it survives sweep restarts by construction.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from pydantic import BaseModel

DEFAULT_REPAIR_LEASE_TTL_SECONDS = 1800


class RepairLease(BaseModel):
    """One PR's active repair lease."""

    lease_id: str
    repo: str
    pr_number: int
    # Which dispatcher holds it: "fix_decision" or "pr_owner_sweep".
    holder: str
    # Unique per acquisition, so a holder can prove the lease is *its*
    # lease (heartbeat / release / revalidate) and a later acquisition
    # by the same dispatcher path is a different holder.
    holder_token: str
    triggering_review_id: str | None = None
    reviewed_head_sha: str | None = None
    # The head this lease is bound to: the reviewed head for a fresh
    # lease, or the head the taker re-read for a takeover.
    bound_head_sha: str | None = None
    acquired_at: datetime
    heartbeat_at: datetime
    expires_at: datetime
    # Set on a takeover: the previous holder whose lease lapsed.
    took_over_from: str | None = None
    took_over_at: datetime | None = None


class LeaseAcquisition(BaseModel):
    lease: RepairLease | None = None
    acquired: bool = False
    took_over: bool = False
    # When ``acquired`` is False, the current holder (for stand-down records).
    held_by: str | None = None


class RepairLeaseStore:
    """JSON file at ``data/local/repair_leases.json`` keyed by repo#PR."""

    def __init__(self, path: Path) -> None:
        self.path = path

    # -- persistence -----------------------------------------------------

    def _load_all(self) -> dict[str, dict]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
        return data if isinstance(data, dict) else {}

    def _save_all(self, data: dict[str, dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    @staticmethod
    def _key(repo: str, pr_number: int) -> str:
        return f"{repo}#{pr_number}"

    # -- reads ------------------------------------------------------------

    def get(self, repo: str, pr_number: int) -> RepairLease | None:
        raw = self._load_all().get(self._key(repo, pr_number))
        if raw is None:
            return None
        return RepairLease.model_validate(raw)

    def active(
        self, repo: str, pr_number: int, *, now: datetime | None = None
    ) -> RepairLease | None:
        """The lease for this PR iff one exists and its TTL has not lapsed."""
        lease = self.get(repo, pr_number)
        if lease is None:
            return None
        now = now or datetime.now(tz=UTC)
        return lease if lease.expires_at > now else None

    # -- writes -----------------------------------------------------------

    def acquire(
        self,
        *,
        repo: str,
        pr_number: int,
        holder: str,
        holder_token: str,
        triggering_review_id: str | None = None,
        reviewed_head_sha: str | None = None,
        current_head_sha: str | None = None,
        now: datetime | None = None,
        ttl_seconds: int = DEFAULT_REPAIR_LEASE_TTL_SECONDS,
    ) -> LeaseAcquisition:
        """Take the lease for ``(repo, pr_number)`` or stand down.

        A live lease (TTL not lapsed) is never taken over — the caller
        gets ``acquired=False`` and the current holder's name. A lapsed
        lease may be taken over, but only when the taker supplies
        ``current_head_sha`` (the head it just re-read from GitHub);
        the new lease binds to that head and records the takeover.
        Re-acquiring with the same ``holder_token`` is idempotent.
        """
        now = now or datetime.now(tz=UTC)
        existing = self.get(repo, pr_number)
        if existing is not None:
            if existing.holder_token == holder_token:
                return LeaseAcquisition(lease=existing, acquired=True)
            if existing.expires_at > now:
                return LeaseAcquisition(lease=existing, acquired=False, held_by=existing.holder)
            # Lapsed lease: takeover requires a fresh head read.
            if current_head_sha is None:
                raise ValueError(
                    "taking over a lapsed repair lease requires re-reading "
                    "the PR's current head (current_head_sha)"
                )
            lease = RepairLease(
                lease_id=uuid4().hex,
                repo=repo,
                pr_number=pr_number,
                holder=holder,
                holder_token=holder_token,
                triggering_review_id=triggering_review_id,
                reviewed_head_sha=reviewed_head_sha,
                bound_head_sha=current_head_sha,
                acquired_at=now,
                heartbeat_at=now,
                expires_at=now + timedelta(seconds=ttl_seconds),
                took_over_from=existing.holder,
                took_over_at=now,
            )
            self._put(lease)
            return LeaseAcquisition(lease=lease, acquired=True, took_over=True)
        lease = RepairLease(
            lease_id=uuid4().hex,
            repo=repo,
            pr_number=pr_number,
            holder=holder,
            holder_token=holder_token,
            triggering_review_id=triggering_review_id,
            reviewed_head_sha=reviewed_head_sha,
            bound_head_sha=current_head_sha or reviewed_head_sha,
            acquired_at=now,
            heartbeat_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        self._put(lease)
        return LeaseAcquisition(lease=lease, acquired=True)

    def heartbeat(
        self,
        repo: str,
        pr_number: int,
        *,
        holder_token: str,
        now: datetime | None = None,
        ttl_seconds: int = DEFAULT_REPAIR_LEASE_TTL_SECONDS,
    ) -> RepairLease | None:
        """Extend the lease iff ``holder_token`` still holds it and it lives."""
        now = now or datetime.now(tz=UTC)
        lease = self.active(repo, pr_number, now=now)
        if lease is None or lease.holder_token != holder_token:
            return None
        lease.heartbeat_at = now
        lease.expires_at = now + timedelta(seconds=ttl_seconds)
        self._put(lease)
        return lease

    def release(self, repo: str, pr_number: int, *, holder_token: str) -> bool:
        """Release the lease iff ``holder_token`` holds it."""
        lease = self.get(repo, pr_number)
        if lease is None or lease.holder_token != holder_token:
            return False
        data = self._load_all()
        data.pop(self._key(repo, pr_number), None)
        self._save_all(data)
        return True

    def _put(self, lease: RepairLease) -> None:
        data = self._load_all()
        data[self._key(lease.repo, lease.pr_number)] = lease.model_dump(mode="json")
        self._save_all(data)


def revalidate_before_push(
    store: RepairLeaseStore,
    *,
    repo: str,
    pr_number: int,
    holder_token: str,
    current_head_sha: str | None,
    now: datetime | None = None,
) -> tuple[bool, str | None]:
    """The holder's pre-push check (D3).

    Returns ``(True, None)`` only when the caller still holds a live
    lease for the PR *and* the PR's current head is still the head the
    lease (and therefore the repair) is bound to. A moved head stops
    the repair for re-evaluation instead of pushing onto a stale base.
    """
    lease = store.active(repo, pr_number, now=now)
    if lease is None:
        return False, "repair lease lost (expired or taken over)"
    if lease.holder_token != holder_token:
        return False, f"repair lease is held by {lease.holder}, not this repair"
    if lease.bound_head_sha is not None and current_head_sha != lease.bound_head_sha:
        return False, (
            f"PR head moved under the repair: lease is bound to "
            f"{lease.bound_head_sha}, current head is {current_head_sha}"
        )
    return True, None


__all__ = [
    "DEFAULT_REPAIR_LEASE_TTL_SECONDS",
    "LeaseAcquisition",
    "RepairLease",
    "RepairLeaseStore",
    "revalidate_before_push",
]
