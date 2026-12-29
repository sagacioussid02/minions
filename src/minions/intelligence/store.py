"""Intelligence store: the shared interface and the JSON backend.

Always go through ``store_factory.make_intelligence_store``. Rules every
backend keeps:

- a version (baseline, its facts and its scores) is written once and never
  changed; the same version number cannot be written twice;
- every fact and score belongs to its baseline's tenant, project and
  generation, and a score's supporting facts belong to the same baseline;
- ``project_intelligence_current`` is the one mutable row, moved by a
  conditional write that names the baseline it replaces, so a late worker's
  older result never becomes current;
- a ``failed`` version is never promoted.
"""

from __future__ import annotations

import contextlib
import json
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from minions.intelligence.model import (
    FINAL_OUTCOMES,
    Baseline,
    Current,
    Fact,
    RefreshReceipt,
    Score,
)


class IntegrityError(ValueError):
    """A write that would break the scoping or immutability rules."""


def check_version(baseline: Baseline, facts: Sequence[Fact], scores: Sequence[Score]) -> None:
    """Raise :class:`IntegrityError` unless every row belongs to ``baseline``."""
    scope = (baseline.tenant_id, baseline.project_id, baseline.generation)
    ids = {f.id for f in facts}
    for f in facts:
        if (f.tenant_id, f.project_id, f.generation) != scope or f.baseline_id != baseline.id:
            raise IntegrityError(f"fact {f.id} is not in this baseline's scope")
    for s in scores:
        if (s.tenant_id, s.project_id, s.generation) != scope or s.baseline_id != baseline.id:
            raise IntegrityError(f"score {s.dimension} is not in this baseline's scope")
        missing = [fid for fid in s.supporting_fact_ids if fid not in ids]
        if missing:
            raise IntegrityError(f"score {s.dimension} cites facts outside this version")


class IntelligenceStoreLike(Protocol):
    def insert_version(
        self,
        baseline: Baseline,
        facts: Sequence[Fact] = (),
        scores: Sequence[Score] = (),
        *,
        conn: Any | None = None,
    ) -> None: ...

    def promote(
        self,
        baseline: Baseline,
        *,
        expected_baseline_id: str | None,
        conn: Any | None = None,
    ) -> bool: ...

    def current(self, tenant_id: str, project_id: str, generation: int) -> Current | None: ...

    def get_version(self, baseline_id: str) -> tuple[Baseline, list[Fact], list[Score]] | None: ...

    def first_version(
        self, tenant_id: str, project_id: str, generation: int
    ) -> Baseline | None: ...


# A commit's re-check, run inside the commit's lock or transaction: the reason
# code that stops the commit, or None. Postgres passes it the transaction's
# cursor, so it reads the project row in the same transaction.
Recheck = Callable[[Any], str | None]
Clock = Callable[[], datetime]


def at(when: datetime | Clock) -> datetime:
    """A time, or a clock read now: stores read a clock under their lock so
    a fence's CAS compares against the time it actually runs (K-2)."""
    return when if isinstance(when, datetime) else when()


class RefreshStoreLike(Protocol):
    """The refresh write path (company-knowledge K-2): fenced claims, one
    commit that allocates, inserts, promotes and receipts together."""

    def claim_refresh(
        self,
        *,
        tenant_id: str,
        project_id: str,
        generation: int,
        reason: str,
        lease_seconds: int,
        now: datetime,
        requested_sha: str | None = None,
        due_at: datetime | None = None,
        overdue: bool = False,
    ) -> RefreshReceipt | None: ...

    def claim_holds(self, receipt: RefreshReceipt, now: datetime) -> bool: ...

    def finish_refresh(
        self, receipt: RefreshReceipt, *, if_holds_at: datetime | Clock | None = None, **fields: Any
    ) -> str | None: ...

    def commit_refresh(
        self,
        receipt: RefreshReceipt,
        baseline: Baseline,
        facts: Sequence[Fact],
        scores: Sequence[Score],
        *,
        expected_current_id: str | None,
        recheck: Recheck,
        now: datetime | Clock,
        receipt_fields: Mapping[str, Any] | None = None,
    ) -> tuple[str, str | None, Baseline | None]: ...

    def refresh_receipts(
        self, tenant_id: str, project_id: str, generation: int
    ) -> list[RefreshReceipt]: ...


_SOURCE_FIELDS = ("observed_sha", "fingerprint", "roster_hash", "direction_revision")


def _source_fields(fields: Mapping[str, Any] | None) -> dict[str, Any]:
    """The collected source fields a receipt keeps in the commit (K-2), so
    the due rule can read what a success was made from."""
    return {k: v for k, v in (fields or {}).items() if k in _SOURCE_FIELDS}


def holds(receipt: RefreshReceipt, scope_receipts: Sequence[RefreshReceipt], now: datetime) -> bool:
    """Whether ``receipt`` still holds its scope's claim: it is in flight,
    unexpired, and its epoch is the scope's highest."""
    mine = next((r for r in scope_receipts if r.id == receipt.id), None)
    if mine is None or mine.outcome != "in_flight" or mine.lease_expires_at <= now:
        return False
    return all(r.epoch <= mine.epoch for r in scope_receipts)


class IntelligenceStore:
    """JSON file backend for dev and tests."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"baselines": {}, "facts": {}, "scores": {}, "current": {}, "receipts": {}}
        data: dict[str, Any] = json.loads(self.path.read_text() or "{}")
        for k in ("baselines", "facts", "scores", "current", "receipts"):
            data.setdefault(k, {})
        return data

    @contextlib.contextmanager
    def _locked(self) -> Iterator[dict[str, Any]]:
        """One lock (thread and file) over a load-change-save cycle: the JSON
        backend's single-transaction path (K-2)."""
        import fcntl

        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, open(self.path.with_suffix(".lock"), "w") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield self._load()
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _scope_receipts(self, data: dict[str, Any], scope: str) -> list[RefreshReceipt]:
        return [RefreshReceipt.model_validate(r) for r in data["receipts"].get(scope, [])]

    # ---- the refresh write path (K-2) ----------------------------------------------

    def claim_refresh(
        self,
        *,
        tenant_id: str,
        project_id: str,
        generation: int,
        reason: str,
        lease_seconds: int,
        now: datetime,
        requested_sha: str | None = None,
        due_at: datetime | None = None,
        overdue: bool = False,
    ) -> RefreshReceipt | None:
        probe = RefreshReceipt(
            tenant_id=tenant_id, project_id=project_id, generation=generation, reason=reason,
            epoch=1, started_at=now, lease_expires_at=now,
        )  # fmt: skip
        scope = self._scope(probe.tenant_id, probe.project_id, generation)
        with self._locked() as data:
            rows = self._scope_receipts(data, scope)
            if any(r.outcome == "in_flight" and r.lease_expires_at > now for r in rows):
                return None
            claim = probe.model_copy(
                update={
                    "epoch": max((r.epoch for r in rows), default=0) + 1,
                    "lease_expires_at": now + timedelta(seconds=lease_seconds),
                    "requested_sha": requested_sha,
                    "due_at": due_at,
                    "overdue": overdue,
                }
            )
            data["receipts"].setdefault(scope, []).append(claim.model_dump(mode="json"))
            self._save(data)
            return claim

    def claim_holds(self, receipt: RefreshReceipt, now: datetime) -> bool:
        scope = self._scope(receipt.tenant_id, receipt.project_id, receipt.generation)
        return holds(receipt, self._scope_receipts(self._load(), scope), now)

    def finish_refresh(
        self, receipt: RefreshReceipt, *, if_holds_at: datetime | Clock | None = None, **fields: Any
    ) -> str | None:
        """Close this attempt's own receipt once (only while it is in flight)
        and return the outcome recorded, or None when nothing was closed.
        With ``if_holds_at`` the outcome is recorded only if the claim still
        holds then; otherwise it is closed ``superseded/lease_lost``."""
        if fields.get("outcome") not in FINAL_OUTCOMES:
            raise ValueError("finish a refresh with a final outcome")
        scope = self._scope(receipt.tenant_id, receipt.project_id, receipt.generation)
        with self._locked() as data:
            if if_holds_at is not None and not holds(
                receipt, self._scope_receipts(data, scope), at(if_holds_at)
            ):
                fields = {**fields, "outcome": "superseded", "reason_code": "lease_lost"}
            rows = data["receipts"].get(scope, [])
            for i, raw in enumerate(rows):
                if raw.get("id") == receipt.id and raw.get("outcome") == "in_flight":
                    done = RefreshReceipt.model_validate(raw).model_copy(update=fields)
                    rows[i] = done.model_dump(mode="json")
                    self._save(data)
                    return str(fields["outcome"])
            return None

    def commit_refresh(
        self,
        receipt: RefreshReceipt,
        baseline: Baseline,
        facts: Sequence[Fact],
        scores: Sequence[Score],
        *,
        expected_current_id: str | None,
        recheck: Recheck,
        now: datetime | Clock,
        receipt_fields: Mapping[str, Any] | None = None,
    ) -> tuple[str, str | None, Baseline | None]:
        """Fence, re-check, allocate (max + 1), insert, promote and receipt,
        all under one lock and one save, so no orphan is ever left."""
        if baseline.disposition == "failed":
            raise IntegrityError("a failed baseline is never inserted")
        scope = self._scope(baseline.tenant_id, baseline.project_id, baseline.generation)
        with self._locked() as data:
            t = at(now)  # the clock is read under the lock (K-2 CAS time)
            rows = self._scope_receipts(data, scope)

            def close(outcome: str, code: str | None, **extra: Any) -> None:
                raws = data["receipts"].get(scope, [])
                for i, raw in enumerate(raws):
                    if raw.get("id") == receipt.id and raw.get("outcome") == "in_flight":
                        done = RefreshReceipt.model_validate(raw).model_copy(
                            update={**_source_fields(receipt_fields), "outcome": outcome,
                                    "reason_code": code, "finished_at": t, **extra}
                        )  # fmt: skip
                        raws[i] = done.model_dump(mode="json")

            if not holds(receipt, rows, t):
                close("superseded", "lease_lost")
                self._save(data)
                return "superseded", "lease_lost", None
            problem = recheck(None)
            if problem is not None:
                close("failed", problem)
                self._save(data)
                return "failed", problem, None
            cur_raw = data["current"].get(scope)
            current = Current.model_validate(cur_raw) if cur_raw else None
            # A version promoted after this collection started (the current
            # pointer is not the one seen at the start) wins: a delayed worker
            # never regresses it. Compared by identity, never by clocks.
            if (current.baseline_id if current else None) != expected_current_id:
                close("superseded", "newer_version")
                self._save(data)
                return "superseded", "newer_version", None
            if current is not None and current.input_fingerprint == baseline.input_fingerprint:
                close("unchanged", None, baseline_id=current.baseline_id, version=current.version)
                self._save(data)
                return "unchanged", None, None
            versions = [
                int(b["version"])
                for b in data["baselines"].values()
                if self._scope(b["tenant_id"], b["project_id"], int(b["generation"])) == scope
            ]
            stamped = baseline.model_copy(
                update={"version": max(versions, default=0) + 1, "created_at": t}
            )
            check_version(stamped, facts, scores)
            data["baselines"][stamped.id] = stamped.model_dump(mode="json")
            data["facts"][stamped.id] = [f.model_dump(mode="json") for f in facts]
            data["scores"][stamped.id] = [x.model_dump(mode="json") for x in scores]
            data["current"][scope] = Current(
                tenant_id=stamped.tenant_id, project_id=stamped.project_id,
                generation=stamped.generation, baseline_id=stamped.id, version=stamped.version,
                input_fingerprint=stamped.input_fingerprint, updated_at=t,
            ).model_dump(mode="json")  # fmt: skip
            close("written", None, baseline_id=stamped.id, version=stamped.version)
            self._save(data)
            return "written", None, stamped

    def refresh_receipts(
        self, tenant_id: str, project_id: str, generation: int
    ) -> list[RefreshReceipt]:
        probe = RefreshReceipt(
            tenant_id=tenant_id, project_id=project_id, generation=generation, reason="read",
            epoch=1, started_at=datetime.now(tz=UTC), lease_expires_at=datetime.now(tz=UTC),
        )  # fmt: skip
        scope = self._scope(probe.tenant_id, probe.project_id, generation)
        return self._scope_receipts(self._load(), scope)

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2, default=str))

    @staticmethod
    def _scope(tenant_id: str, project_id: str, generation: int) -> str:
        return f"{tenant_id}:{project_id}:{generation}"

    def insert_version(
        self,
        baseline: Baseline,
        facts: Sequence[Fact] = (),
        scores: Sequence[Score] = (),
        *,
        conn: Any | None = None,
    ) -> None:
        _ = conn
        check_version(baseline, facts, scores)
        with self._lock:
            data = self._load()
            if baseline.id in data["baselines"]:
                raise IntegrityError("a baseline version is written once")
            scope = self._scope(baseline.tenant_id, baseline.project_id, baseline.generation)
            for raw in data["baselines"].values():
                b = Baseline.model_validate(raw)
                if (
                    self._scope(b.tenant_id, b.project_id, b.generation) == scope
                    and b.version == baseline.version
                ):
                    raise IntegrityError(f"version {baseline.version} already exists")
            stamped = baseline.model_copy(
                update={"created_at": baseline.created_at or datetime.now(tz=UTC)}
            )
            data["baselines"][baseline.id] = stamped.model_dump(mode="json")
            data["facts"][baseline.id] = [f.model_dump(mode="json") for f in facts]
            data["scores"][baseline.id] = [s.model_dump(mode="json") for s in scores]
            self._save(data)

    def promote(
        self,
        baseline: Baseline,
        *,
        expected_baseline_id: str | None,
        conn: Any | None = None,
    ) -> bool:
        _ = conn
        if baseline.disposition == "failed":
            return False
        with self._lock:
            data = self._load()
            if baseline.id not in data["baselines"]:
                raise IntegrityError("promote a stored version")
            scope = self._scope(baseline.tenant_id, baseline.project_id, baseline.generation)
            now = data["current"].get(scope)
            if (now["baseline_id"] if now else None) != expected_baseline_id:
                return False
            data["current"][scope] = Current(
                tenant_id=baseline.tenant_id,
                project_id=baseline.project_id,
                generation=baseline.generation,
                baseline_id=baseline.id,
                version=baseline.version,
                input_fingerprint=baseline.input_fingerprint,
                updated_at=datetime.now(tz=UTC),
            ).model_dump(mode="json")
            self._save(data)
            return True

    def current(self, tenant_id: str, project_id: str, generation: int) -> Current | None:
        raw = self._load()["current"].get(self._scope(tenant_id, project_id, generation))
        return Current.model_validate(raw) if raw else None

    def get_version(self, baseline_id: str) -> tuple[Baseline, list[Fact], list[Score]] | None:
        data = self._load()
        raw = data["baselines"].get(baseline_id)
        if raw is None:
            return None
        return (
            Baseline.model_validate(raw),
            [Fact.model_validate(f) for f in data["facts"].get(baseline_id, [])],
            [Score.model_validate(s) for s in data["scores"].get(baseline_id, [])],
        )

    def first_version(self, tenant_id: str, project_id: str, generation: int) -> Baseline | None:
        found = [
            Baseline.model_validate(r)
            for r in self._load()["baselines"].values()
            if (r["tenant_id"], r["project_id"], r["generation"])
            == (tenant_id, project_id, generation)
        ]
        return min(found, key=lambda b: b.version, default=None)
