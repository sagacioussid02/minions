"""Database reads for the collectors, each scoped to one tenant and project.

Every reader returns a callable so the collector decides whether to read.
Without a database the readers are None and the collectors that need them
are reported as skipped.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING

from minions.db.connection import has_database_url
from minions.initiative.collect import HealthSample, LearningFact

if TYPE_CHECKING:
    from minions.dossiers.store_factory import DossierStoreLike

HEALTH_LOOKBACK = timedelta(days=30)
LEARNING_LOOKBACK = timedelta(days=60)


def health_samples_reader(tenant_id: str, project: str) -> Callable[[], list[HealthSample]] | None:
    if not has_database_url():
        return None

    def read() -> list[HealthSample]:
        from minions.db.connection import connect

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id::text, check_path, ts, ok, status_code, error "
                "FROM site_health_samples "
                "WHERE tenant_id = %s AND project = %s AND ts > NOW() - %s "
                # PR 5 task 6: quarantined (demo-seed) rows are not observations.
                "AND quarantined_at IS NULL "
                "ORDER BY ts",
                (tenant_id, project, HEALTH_LOOKBACK),
            )
            rows = cur.fetchall()
        return [
            HealthSample(
                sample_id=r[0],
                check_path=r[1],
                ts=r[2],
                ok=bool(r[3]),
                status_code=r[4],
                error=r[5],
            )
            for r in rows
        ]

    return read


def learning_facts_reader(tenant_id: str, project: str) -> Callable[[], list[LearningFact]] | None:
    if not has_database_url():
        return None

    def read() -> list[LearningFact]:
        from minions.db.connection import connect

        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload->>'fact', kind, role, created_at FROM agent_learning "
                "WHERE tenant_id = %s AND project = %s AND superseded_by IS NULL "
                "AND (expires_at IS NULL OR expires_at > NOW()) AND created_at > NOW() - %s "
                # A declined proposal must not come back as a signal to propose.
                "AND source_type <> 'initiative' "
                # K-5: retro lessons reach a prompt only through scoped presentation.
                "AND source_type <> 'retro' "
                "ORDER BY created_at DESC LIMIT 500",
                (tenant_id, project, LEARNING_LOOKBACK),
            )
            rows = cur.fetchall()
        return [
            LearningFact(fact=r[0] or "", kind=r[1] or "", role=r[2] or "", created_at=r[3])
            for r in rows
        ]

    return read


def dossier_reader(
    store: DossierStoreLike, project: str, tenant_id: str
) -> Callable[[], str | None]:
    """The project's latest merged dossier. Read inside the tenant's scope so
    row-level security picks this tenant's row when two share a project name."""

    def read() -> str | None:
        from minions.dossiers.accepted import accepted_dossier

        if has_database_url():
            from minions.db.connection import tenant_scope

            with tenant_scope(tenant_id):
                draft = accepted_dossier(store, project)
        else:
            draft = accepted_dossier(store, project)
        return draft.markdown if draft is not None else None

    return read
