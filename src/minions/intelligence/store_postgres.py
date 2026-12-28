"""Postgres intelligence store (migration ``0065_project_intelligence.sql``)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from minions.db.connection import connect
from minions.intelligence.model import Baseline, Current, Fact, Score
from minions.intelligence.store import IntegrityError, check_version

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
    """A jsonb column that holds an object or array. psycopg already decodes
    jsonb; text is decoded here for drivers that don't. Never use this on a
    column whose value may itself be a JSON string (a fact's ``value``): a
    decoded string would be parsed a second time."""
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
    return Fact(
        id=str(r[0]), baseline_id=str(r[1]), tenant_id=str(r[2]), project_id=str(r[3]),
        generation=r[4], domain=r[5], subject=r[6], value=r[7], classification=r[8],
        kind=r[9], evidence_type=r[10], locator=_j(r[11]) or {}, digest=r[12],
        source_revision=r[13], observed_at=r[14], stale=r[15], sensitivity=r[16],
    )  # fmt: skip


class PostgresIntelligenceStore:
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
