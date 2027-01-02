"""Concern store interface, in-memory and JSON backends (team-resilience D3).

Append-only in Stage 1: a concern row is written once per cause (one per
tenant, project, repository and cause key, episode 1), and each observation
is one immutable receipt keyed by its canonical receipt key (detector,
scope, cause key, sorted unique evidence). Counts and last-seen derive from
the receipts, so a replay, a reordered replay or a duplicate worker writes
nothing twice.

Writes are refused, whole, when anything in the batch is out of scope: an
observation outside its concern's tenant, project or repository (Concern
refuses it at construction), a batch spanning tenants, or a receipt key
that already holds a different payload, or a concern id whose stored
identity differs. Nothing here acts on a concern.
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

import filelock

from minions.resilience.concerns import Concern, ConcernKey
from minions.resilience.detectors import Observation


class ConcernStoreError(ValueError):
    """A batch was refused: out of scope or conflicting with stored records."""


def _digest(*parts: object) -> str:
    # Canonical, type-tagged serialization: no delimiter or sentinel can
    # make two different identities collide.
    blob = json.dumps(list(parts), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:32]


def concern_id(
    tenant_id: str, project_id: str, repo_id: str | None, cause_key: str, episode: int = 1
) -> str:
    return _digest("concern", tenant_id, project_id, repo_id, cause_key, episode)


def receipt_id(concern: str, o: Observation) -> str:
    return _digest("receipt", concern, *o.receipt_key[:5], list(o.evidence))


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

    def same_payload(self, o: Observation) -> bool:
        return (self.detector, self.label, self.reason, self.items, self.evidence) == (
            o.detector,
            o.label,
            o.reason,
            o.items,
            o.evidence,
        )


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
    def key(self) -> ConcernKey:
        return ConcernKey(self.tenant_id, self.project_id, self.repo_id, self.cause_key)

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
        """Write each concern (once) and its new receipts, all or nothing;
        return the stored records for those concerns, once each."""
        ...

    def list_for(self, tenant_id: str, project_id: str) -> list[ConcernRecord]: ...


def batch_tenant(concerns: list[Concern]) -> str | None:
    """The one tenant a batch belongs to; a mixed batch is refused."""
    tenants = {c.key.tenant_id for c in concerns}
    if len(tenants) > 1:
        raise ConcernStoreError("a batch spans more than one tenant")
    return next(iter(tenants), None)


def _clean(v: str | None) -> bool:
    return v is not None and bool(v.strip()) and v == v.strip()


def validate_batch(concerns: list[Concern]) -> str | None:
    """The batch's one tenant, or a refusal before anything is written.

    A concern exists only from scoped evidence: its key needs a canonical
    non-blank tenant, project and cause (a repo, when given, likewise), and
    it needs at least one observation. Every store calls this first, so
    memory, JSON and Postgres refuse the same inputs."""
    for c in concerns:
        k = c.key
        if not (_clean(k.tenant_id) and _clean(k.project_id) and _clean(k.cause_key)):
            raise ConcernStoreError("a concern needs its tenant, project and cause")
        if k.repo_id is not None and not _clean(k.repo_id):
            raise ConcernStoreError("a concern's repo, when given, must be non-blank")
        if not c.observations:
            raise ConcernStoreError("a concern needs at least one observation")
    return batch_tenant(concerns)


def plan_batch(
    existing: dict[str, ConcernRecord], concerns: list[Concern], now: datetime
) -> tuple[dict[str, ConcernRecord], list[str]]:
    """The records after this batch and the ids it touched, or a refusal.
    Pure: nothing is written unless the whole batch is valid."""
    validate_batch(concerns)
    out = dict(existing)
    touched: list[str] = []
    for c in concerns:
        k = c.key
        cid = concern_id(k.tenant_id, k.project_id, k.repo_id, k.cause_key)
        prev = out.get(cid)
        if prev is not None and prev.key != k:
            raise ConcernStoreError("concern id collides with a different stored identity")
        receipts = list(prev.receipts) if prev else []
        by_id = {r.receipt_id: r for r in receipts}
        for o in c.observations:
            rid = receipt_id(cid, o)
            have = by_id.get(rid)
            if have is not None:
                if not have.same_payload(o):
                    raise ConcernStoreError("receipt key already holds a different payload")
                continue
            r = ObservationReceipt(
                rid, cid, o.detector, o.label, o.reason, o.items, o.evidence, now
            )
            by_id[rid] = r
            receipts.append(r)
        opened = prev.opened_at if prev else now
        out[cid] = ConcernRecord(
            cid, k.tenant_id, k.project_id, k.repo_id, k.cause_key, 1, opened, tuple(receipts)
        )
        if cid not in touched:
            touched.append(cid)
    return out, touched


class InMemoryConcernStore:
    def __init__(self) -> None:
        self._rows: dict[str, ConcernRecord] = {}
        self._lock = threading.Lock()

    def record(self, concerns: list[Concern], now: datetime) -> list[ConcernRecord]:
        with self._lock:
            rows, touched = plan_batch(self._rows, concerns, now)
            self._rows = rows
            return [rows[i] for i in touched]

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
    """A JSON file (dev, tests). Each write holds an OS file lock across
    read, merge and atomic replace, so two instances or processes on one
    path never lose each other's receipts."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def _lock(self) -> filelock.FileLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return filelock.FileLock(str(self.path) + ".lock", timeout=10)

    def _load(self) -> dict[str, ConcernRecord]:
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text() or "{}")
        return {k: _from_json(v) for k, v in raw.items()}

    def _save(self, rows: dict[str, ConcernRecord]) -> None:
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".concerns-")
        with os.fdopen(fd, "w") as f:
            json.dump({k: _to_json(v) for k, v in rows.items()}, f, indent=1, sort_keys=True)
        os.replace(tmp, self.path)

    def record(self, concerns: list[Concern], now: datetime) -> list[ConcernRecord]:
        with self._lock():
            rows, touched = plan_batch(self._load(), concerns, now)
            self._save(rows)
            return [rows[i] for i in touched]

    def list_for(self, tenant_id: str, project_id: str) -> list[ConcernRecord]:
        with self._lock():
            rows = self._load()
        return sorted(
            (r for r in rows.values() if (r.tenant_id, r.project_id) == (tenant_id, project_id)),
            key=lambda r: r.cause_key,
        )
