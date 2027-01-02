"""Concern store interface, in-memory and JSON backends (team-resilience D3).

Append-only in Stage 1: a concern row is written once per cause (one per
tenant, project, repo and cause key, episode 1), and each observation is an
idempotent receipt keyed by its detector and evidence. Counts and last-seen
are derived from the receipts, so a replay or a duplicate worker writes
nothing twice. Nothing here acts on a concern.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from minions.resilience.concerns import Concern
from minions.resilience.detectors import Observation


def _repo_key(repo_id: str | None) -> str:
    return repo_id or "*"


def concern_id(
    tenant_id: str, project_id: str, repo_id: str | None, cause_key: str, episode: int = 1
) -> str:
    blob = f"{tenant_id}|{project_id}|{_repo_key(repo_id)}|{cause_key}|{episode}"
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def receipt_id(concern: str, o: Observation) -> str:
    blob = json.dumps([concern, o.detector, list(o.evidence)], separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


@dataclass(frozen=True)
class ObservationReceipt:
    receipt_id: str
    concern_id: str
    detector: str
    label: str
    reason: str
    items: tuple[str, ...]
    evidence: tuple[str, ...]
    observed_at: datetime


@dataclass(frozen=True)
class ConcernRecord:
    concern_id: str
    tenant_id: str
    project_id: str
    repo_id: str | None
    cause_key: str
    episode: int
    opened_at: datetime
    receipts: tuple[ObservationReceipt, ...]

    @property
    def detectors(self) -> tuple[str, ...]:
        return tuple(sorted({r.detector for r in self.receipts}))

    @property
    def last_seen(self) -> datetime:
        return max((r.observed_at for r in self.receipts), default=self.opened_at)

    @property
    def count(self) -> int:
        return len(self.receipts)


class ConcernStore(Protocol):
    def record(self, concerns: list[Concern], now: datetime) -> list[ConcernRecord]:
        """Write each concern (once) and its new observation receipts; return
        the stored records for those concerns."""
        ...

    def list_for(self, tenant_id: str, project_id: str) -> list[ConcernRecord]: ...


def _plan(
    existing: dict[str, ConcernRecord], concerns: list[Concern], now: datetime
) -> dict[str, ConcernRecord]:
    out = dict(existing)
    for c in concerns:
        k = c.key
        cid = concern_id(k.tenant_id, k.project_id, k.repo_id, k.cause_key)
        prev = out.get(cid)
        have = {r.receipt_id for r in prev.receipts} if prev else set()
        new = [
            ObservationReceipt(
                receipt_id(cid, o), cid, o.detector, o.label, o.reason, o.items, o.evidence, now
            )
            for o in c.observations
            if receipt_id(cid, o) not in have
        ]
        if prev is None:
            out[cid] = ConcernRecord(
                cid, k.tenant_id, k.project_id, k.repo_id, k.cause_key, 1, now, tuple(new)
            )
        elif new:
            out[cid] = ConcernRecord(
                prev.concern_id,
                prev.tenant_id,
                prev.project_id,
                prev.repo_id,
                prev.cause_key,
                prev.episode,
                prev.opened_at,
                prev.receipts + tuple(new),
            )
    return out


class InMemoryConcernStore:
    def __init__(self) -> None:
        self._rows: dict[str, ConcernRecord] = {}
        self._lock = threading.Lock()

    def record(self, concerns: list[Concern], now: datetime) -> list[ConcernRecord]:
        with self._lock:
            self._rows = _plan(self._rows, concerns, now)
            ids = {
                concern_id(c.key.tenant_id, c.key.project_id, c.key.repo_id, c.key.cause_key)
                for c in concerns
            }
            return [self._rows[i] for i in sorted(ids)]

    def list_for(self, tenant_id: str, project_id: str) -> list[ConcernRecord]:
        return sorted(
            (
                r
                for r in self._rows.values()
                if (r.tenant_id, r.project_id) == (tenant_id, project_id)
            ),
            key=lambda r: r.cause_key,
        )


def _to_json(r: ConcernRecord) -> dict[str, object]:
    d = asdict(r)
    d["opened_at"] = r.opened_at.isoformat()
    d["receipts"] = [{**asdict(x), "observed_at": x.observed_at.isoformat()} for x in r.receipts]
    return d


def _from_json(d: dict[str, object]) -> ConcernRecord:
    receipts = tuple(
        ObservationReceipt(
            receipt_id=str(x["receipt_id"]),
            concern_id=str(x["concern_id"]),
            detector=str(x["detector"]),
            label=str(x["label"]),
            reason=str(x["reason"]),
            items=tuple(x["items"]),
            evidence=tuple(x["evidence"]),
            observed_at=datetime.fromisoformat(str(x["observed_at"])),
        )
        for x in d["receipts"]  # type: ignore[attr-defined]
    )
    return ConcernRecord(
        concern_id=str(d["concern_id"]),
        tenant_id=str(d["tenant_id"]),
        project_id=str(d["project_id"]),
        repo_id=None if d["repo_id"] is None else str(d["repo_id"]),
        cause_key=str(d["cause_key"]),
        episode=int(d["episode"]),  # type: ignore[call-overload]
        opened_at=datetime.fromisoformat(str(d["opened_at"])),
        receipts=receipts,
    )


class JsonConcernStore:
    """A JSON file, rewritten atomically under a process lock (dev, tests)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def _load(self) -> dict[str, ConcernRecord]:
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text() or "{}")
        return {k: _from_json(v) for k, v in raw.items()}

    def _save(self, rows: dict[str, ConcernRecord]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".concerns-")
        with os.fdopen(fd, "w") as f:
            json.dump({k: _to_json(v) for k, v in rows.items()}, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    def record(self, concerns: list[Concern], now: datetime) -> list[ConcernRecord]:
        with self._lock:
            rows = _plan(self._load(), concerns, now)
            self._save(rows)
            ids = {
                concern_id(c.key.tenant_id, c.key.project_id, c.key.repo_id, c.key.cause_key)
                for c in concerns
            }
            return [rows[i] for i in sorted(ids)]

    def list_for(self, tenant_id: str, project_id: str) -> list[ConcernRecord]:
        return sorted(
            (
                r
                for r in self._load().values()
                if (r.tenant_id, r.project_id) == (tenant_id, project_id)
            ),
            key=lambda r: r.cause_key,
        )
