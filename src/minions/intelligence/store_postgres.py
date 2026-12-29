"""Postgres intelligence store (migration ``0065_project_intelligence.sql``)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from minions.db.connection import connect
from minions.intelligence.model import (
    FINAL_OUTCOMES,
    Baseline,
    Current,
    Fact,
    RefreshReceipt,
    Score,
)
from minions.intelligence.store import (
    Clock,
    IntegrityError,
    Recheck,
    _source_fields,
    at,
    check_version,
)

_B_COLS = (
    "id, tenant_id, project_id, generation, version, repo_sha, operation_id, "
    "input_fingerprint, snapshot_project, sources, disposition, disposition_reasons, "
    "rubric_version, coverage, created_at"
)
_F_COLS = (
    "id, baseline_id, tenant_id, project_id, generation, domain, subject, value, "
    "classification, kind, evidence_type, locator, digest, source_revision, observed_at, "
    "stale, sensitivity"
)
_S_COLS = (
    "baseline_id, tenant_id, project_id, generation, rubric_version, dimension, state, "
    "score, rationale, coverage"
)


def _j(v: Any) -> Any:
    return json.loads(v) if isinstance(v, str) else v


def _baseline(r: Any) -> Baseline:
    return Baseline(
        id=str(r[0]), tenant_id=str(r[1]), project_id=str(r[2]), generation=r[3], version=r[4],
        repo_sha=r[5], operation_id=str(r[6]) if r[6] else None, input_fingerprint=r[7],
        snapshot_project=r[8], sources=_j(r[9]) or [], disposition=r[10],
        disposition_reasons=_j(r[11]) or [], rubric_version=r[12], coverage=_j(r[13]) or {},
        created_at=r[14],
    )  # fmt: skip


def _fact(r: Any) -> Fact:
    # ``value`` is JSONB and psycopg already decodes it; a fact whose value is
    # a JSON string (a README's first line) must not be decoded a second time
    # (company-knowledge task 1 found this on the first re-read of a version).
    return Fact(
        id=str(r[0]), baseline_id=str(r[1]), tenant_id=str(r[2]), project_id=str(r[3]),
        generation=r[4], domain=r[5], subject=r[6], value=r[7], classification=r[8],
        kind=r[9], evidence_type=r[10], locator=_j(r[11]) or {}, digest=r[12],
        source_revision=r[13], observed_at=r[14], stale=r[15], sensitivity=r[16],
    )  # fmt: skip


class _PostgresIntelligenceCore:
    @contextmanager
    def _tx(self, conn: Any | None) -> Iterator[Any]:
        if conn is not None:
            with conn.cursor() as cur:
                yield cur
            return
        with connect() as own, own.cursor() as cur:
            yield cur

    def insert_version(
        self,
        baseline: Baseline,
        facts: Sequence[Fact] = (),
        scores: Sequence[Score] = (),
        *,
        conn: Any | None = None,
    ) -> None:
        check_version(baseline, facts, scores)
        try:
            self._insert(baseline, facts, scores, conn)
        except Exception as e:
            # The interface's one error for "written once" and scoping.
            if type(e).__name__ in ("UniqueViolation", "ForeignKeyViolation"):
                raise IntegrityError(str(e).splitlines()[0]) from e
            raise

    def _insert(
        self,
        baseline: Baseline,
        facts: Sequence[Fact],
        scores: Sequence[Score],
        conn: Any | None,
    ) -> None:
        b = baseline
        with self._tx(conn) as cur:
            cur.execute(
                f"INSERT INTO project_intelligence_baselines ({_B_COLS}) VALUES "
                "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s::jsonb, %s, %s::jsonb, "
                "COALESCE(%s, NOW()))",
                (
                    b.id, b.tenant_id, b.project_id, b.generation, b.version, b.repo_sha,
                    b.operation_id, b.input_fingerprint, b.snapshot_project,
                    json.dumps(b.sources, default=str), b.disposition,
                    json.dumps(b.disposition_reasons), b.rubric_version,
                    json.dumps(b.coverage, default=str), b.created_at,
                ),
            )  # fmt: skip
            for f in facts:
                cur.execute(
                    f"INSERT INTO project_intelligence_facts ({_F_COLS}) VALUES "
                    "(%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s::jsonb, %s, %s, %s, "
                    "%s, %s)",
                    (
                        f.id, f.baseline_id, f.tenant_id, f.project_id, f.generation, f.domain,
                        f.subject, json.dumps(f.value, default=str), f.classification, f.kind,
                        f.evidence_type, json.dumps(f.locator, default=str), f.digest,
                        f.source_revision, f.observed_at, f.stale, f.sensitivity,
                    ),
                )  # fmt: skip
            for s in scores:
                cur.execute(
                    f"INSERT INTO project_intelligence_scores ({_S_COLS}) VALUES "
                    "(%s, %s, %s, %s, %s, %s, %s, %s, %s, %s::jsonb)",
                    (
                        s.baseline_id, s.tenant_id, s.project_id, s.generation,
                        s.rubric_version, s.dimension, s.state, s.score, s.rationale,
                        json.dumps(s.coverage, default=str),
                    ),
                )  # fmt: skip
                for fid in s.supporting_fact_ids:
                    cur.execute(
                        "INSERT INTO project_intelligence_score_support (baseline_id, "
                        "rubric_version, dimension, tenant_id, project_id, generation, fact_id) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (
                            s.baseline_id, s.rubric_version, s.dimension, s.tenant_id,
                            s.project_id, s.generation, fid,
                        ),
                    )  # fmt: skip

    def promote(
        self,
        baseline: Baseline,
        *,
        expected_baseline_id: str | None,
        conn: Any | None = None,
    ) -> bool:
        if baseline.disposition == "failed":
            return False
        b = baseline
        with self._tx(conn) as cur:
            cur.execute("SELECT 1 FROM project_intelligence_baselines WHERE id = %s", (b.id,))
            if cur.fetchone() is None:
                raise IntegrityError("promote a stored version")
            if expected_baseline_id is None:
                cur.execute(
                    "INSERT INTO project_intelligence_current (tenant_id, project_id, "
                    "generation, baseline_id, version, input_fingerprint) "
                    "VALUES (%s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (tenant_id, project_id, generation) DO NOTHING",
                    (b.tenant_id, b.project_id, b.generation, b.id, b.version,
                     b.input_fingerprint),
                )  # fmt: skip
            else:
                cur.execute(
                    "UPDATE project_intelligence_current SET baseline_id = %s, version = %s, "
                    "input_fingerprint = %s, updated_at = NOW() "
                    "WHERE tenant_id = %s AND project_id = %s AND generation = %s "
                    "AND baseline_id = %s",
                    (b.id, b.version, b.input_fingerprint, b.tenant_id, b.project_id,
                     b.generation, expected_baseline_id),
                )  # fmt: skip
            return bool(cur.rowcount == 1)

    def current(self, tenant_id: str, project_id: str, generation: int) -> Current | None:
        with self._tx(None) as cur:
            cur.execute(
                "SELECT tenant_id, project_id, generation, baseline_id, version, "
                "input_fingerprint, updated_at FROM project_intelligence_current "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (tenant_id, project_id, generation),
            )
            r = cur.fetchone()
        if r is None:
            return None
        return Current(
            tenant_id=str(r[0]), project_id=str(r[1]), generation=r[2], baseline_id=str(r[3]),
            version=r[4], input_fingerprint=r[5], updated_at=r[6],
        )  # fmt: skip

    def get_version(self, baseline_id: str) -> tuple[Baseline, list[Fact], list[Score]] | None:
        with self._tx(None) as cur:
            cur.execute(
                f"SELECT {_B_COLS} FROM project_intelligence_baselines WHERE id = %s",
                (baseline_id,),
            )
            r = cur.fetchone()
            if r is None:
                return None
            cur.execute(
                f"SELECT {_F_COLS} FROM project_intelligence_facts WHERE baseline_id = %s "
                "ORDER BY domain, subject, id",
                (baseline_id,),
            )
            facts = [_fact(x) for x in cur.fetchall()]
            cur.execute(
                f"SELECT {_S_COLS} FROM project_intelligence_scores WHERE baseline_id = %s "
                "ORDER BY rubric_version, dimension",
                (baseline_id,),
            )
            score_rows = cur.fetchall()
            cur.execute(
                "SELECT rubric_version, dimension, fact_id FROM "
                "project_intelligence_score_support WHERE baseline_id = %s",
                (baseline_id,),
            )
            support: dict[tuple[str, str], list[str]] = {}
            for rv, dim, fid in cur.fetchall():
                support.setdefault((rv, dim), []).append(str(fid))
        scores = [
            Score(
                baseline_id=str(s[0]),
                tenant_id=str(s[1]),
                project_id=str(s[2]),
                generation=s[3],
                rubric_version=s[4],
                dimension=s[5],
                state=s[6],
                score=s[7],
                rationale=s[8],
                coverage=_j(s[9]) or {},
                supporting_fact_ids=sorted(support.get((s[4], s[5]), [])),
            )  # fmt: skip
            for s in score_rows
        ]
        return _baseline(r), facts, scores

    def first_version(self, tenant_id: str, project_id: str, generation: int) -> Baseline | None:
        with self._tx(None) as cur:
            cur.execute(
                f"SELECT {_B_COLS} FROM project_intelligence_baselines "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s "
                "ORDER BY version LIMIT 1",
                (tenant_id, project_id, generation),
            )
            r = cur.fetchone()
        return _baseline(r) if r else None


# ---- the refresh write path (K-2, migration 0068) ------------------------------------

_R_COLS = (
    "id, tenant_id, project_id, generation, reason, epoch, outcome, reason_code, message, "
    "requested_sha, observed_sha, fingerprint, roster_hash, direction_revision, baseline_id, "
    "version, started_at, lease_expires_at, finished_at, due_at, overdue"
)
_R_FIELDS = tuple(c.strip() for c in _R_COLS.split(","))


def _receipt(r: Any) -> RefreshReceipt:
    row = dict(zip(_R_FIELDS, r, strict=True))
    for k in ("id", "tenant_id", "project_id", "baseline_id"):
        if row[k] is not None:
            row[k] = str(row[k])
    return RefreshReceipt(**row)


def _scope_key(tenant_id: str, project_id: str, generation: int) -> str:
    return f"intelligence-refresh:{tenant_id}:{project_id}:{generation}"


class PostgresRefreshMixin:
    """Claims, the one-transaction commit and receipts, on Postgres."""

    def _lock_scope(self, cur: Any, tenant_id: str, project_id: str, generation: int) -> None:
        # Held only for this short transaction, never across a network read.
        cur.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (_scope_key(tenant_id, project_id, generation),),
        )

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
        with connect() as conn, conn.cursor() as cur:
            self._lock_scope(cur, probe.tenant_id, probe.project_id, generation)
            cur.execute(
                "SELECT 1 FROM project_intelligence_refresh_receipts "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s "
                "AND outcome = 'in_flight' AND lease_expires_at > %s LIMIT 1",
                (probe.tenant_id, probe.project_id, generation, now),
            )
            if cur.fetchone() is not None:
                return None
            cur.execute(
                "SELECT COALESCE(MAX(epoch), 0) FROM project_intelligence_refresh_receipts "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (probe.tenant_id, probe.project_id, generation),
            )
            row = cur.fetchone()
            claim = probe.model_copy(
                update={
                    "epoch": int(row[0] if row else 0) + 1,
                    "lease_expires_at": now + timedelta(seconds=lease_seconds),
                    "requested_sha": requested_sha,
                    "due_at": due_at,
                    "overdue": overdue,
                }
            )
            cur.execute(
                "INSERT INTO project_intelligence_refresh_receipts (id, tenant_id, project_id, "
                "generation, reason, epoch, outcome, requested_sha, started_at, "
                "lease_expires_at, due_at, overdue) "
                "VALUES (%s, %s, %s, %s, %s, %s, 'in_flight', %s, %s, %s, %s, %s)",
                (claim.id, claim.tenant_id, claim.project_id, generation, reason, claim.epoch,
                 requested_sha, now, claim.lease_expires_at, due_at, overdue),
            )  # fmt: skip
            return claim

    def _holds(self, cur: Any, receipt: RefreshReceipt, now: datetime) -> bool:
        cur.execute(
            "SELECT outcome, lease_expires_at, epoch, (SELECT MAX(epoch) FROM "
            "project_intelligence_refresh_receipts WHERE tenant_id = %s AND project_id = %s "
            "AND generation = %s) FROM project_intelligence_refresh_receipts WHERE id = %s",
            (receipt.tenant_id, receipt.project_id, receipt.generation, receipt.id),
        )
        row = cur.fetchone()
        return bool(row is not None and row[0] == "in_flight" and row[1] > now and row[2] >= row[3])

    def claim_holds(self, receipt: RefreshReceipt, now: datetime) -> bool:
        with connect() as conn, conn.cursor() as cur:
            return self._holds(cur, receipt, now)

    def _close(self, cur: Any, receipt: RefreshReceipt, fields: dict[str, Any]) -> bool:
        cols = [k for k in fields if k in _R_FIELDS and k not in ("id", "tenant_id")]
        sets = ", ".join(f"{k} = %s" for k in cols)
        cur.execute(
            f"UPDATE project_intelligence_refresh_receipts SET {sets} "
            "WHERE id = %s AND outcome = 'in_flight'",
            (*[fields[k] for k in cols], receipt.id),
        )
        return bool(cur.rowcount == 1)

    def finish_refresh(
        self, receipt: RefreshReceipt, *, if_holds_at: datetime | Clock | None = None, **fields: Any
    ) -> str | None:
        """As the JSON backend: a scoped CAS under the scope's lock."""
        if fields.get("outcome") not in FINAL_OUTCOMES:
            raise ValueError("finish a refresh with a final outcome")
        with connect() as conn, conn.cursor() as cur:
            self._lock_scope(cur, receipt.tenant_id, receipt.project_id, receipt.generation)
            if if_holds_at is not None and not self._holds(cur, receipt, at(if_holds_at)):
                fields = {**fields, "outcome": "superseded", "reason_code": "lease_lost"}
            return str(fields["outcome"]) if self._close(cur, receipt, fields) else None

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
        """One transaction: fence (CAS on the claim), re-check in the same
        transaction, refuse a newer current, allocate max + 1, insert,
        promote and receipt. An integrity error rolls all of it back."""
        if baseline.disposition == "failed":
            raise IntegrityError("a failed baseline is never inserted")
        b = baseline
        with connect() as conn, conn.cursor() as cur:
            self._lock_scope(cur, b.tenant_id, b.project_id, b.generation)
            t = at(now)  # the clock is read under the lock (K-2 CAS time)

            def close(outcome: str, code: str | None, **extra: Any) -> None:
                self._close(
                    cur, receipt,
                    {**_source_fields(receipt_fields), "outcome": outcome,
                     "reason_code": code, "finished_at": t, **extra},
                )  # fmt: skip

            if not self._holds(cur, receipt, t):
                close("superseded", "lease_lost")
                return "superseded", "lease_lost", None
            problem = recheck(cur)
            if problem is not None:
                close("failed", problem)
                return "failed", problem, None
            cur.execute(
                "SELECT baseline_id, version, input_fingerprint, updated_at "
                "FROM project_intelligence_current WHERE tenant_id = %s AND project_id = %s "
                "AND generation = %s FOR UPDATE",
                (b.tenant_id, b.project_id, b.generation),
            )
            cur_row = cur.fetchone()
            # Compared by identity, never by clocks (app and database time).
            if (str(cur_row[0]) if cur_row is not None else None) != expected_current_id:
                close("superseded", "newer_version")
                return "superseded", "newer_version", None
            if cur_row is not None and cur_row[2] == b.input_fingerprint:
                close("unchanged", None, baseline_id=str(cur_row[0]), version=cur_row[1])
                return "unchanged", None, None
            cur.execute(
                "SELECT COALESCE(MAX(version), 0) FROM project_intelligence_baselines "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s",
                (b.tenant_id, b.project_id, b.generation),
            )
            vrow = cur.fetchone()
            stamped = b.model_copy(update={"version": int(vrow[0] if vrow else 0) + 1})
            check_version(stamped, facts, scores)
            try:
                self._insert(stamped, facts, scores, conn)  # type: ignore[attr-defined]
                promoted = self.promote(  # type: ignore[attr-defined]
                    stamped,
                    expected_baseline_id=str(cur_row[0]) if cur_row is not None else None,
                    conn=conn,
                )
            except Exception as e:
                if type(e).__name__ in ("UniqueViolation", "ForeignKeyViolation"):
                    raise IntegrityError(str(e).splitlines()[0]) from e
                raise
            if not promoted:
                raise IntegrityError("the current pointer moved inside the commit")
            close("written", None, baseline_id=stamped.id, version=stamped.version)
            return "written", None, stamped

    def refresh_receipts(
        self, tenant_id: str, project_id: str, generation: int
    ) -> list[RefreshReceipt]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_R_COLS} FROM project_intelligence_refresh_receipts "
                "WHERE tenant_id = %s AND project_id = %s AND generation = %s "
                "ORDER BY epoch",
                (str(UUID(tenant_id)), str(UUID(project_id)), generation),
            )
            return [_receipt(r) for r in cur.fetchall()]


class PostgresIntelligenceStore(PostgresRefreshMixin, _PostgresIntelligenceCore):
    """The Postgres intelligence store, with the refresh write path."""
