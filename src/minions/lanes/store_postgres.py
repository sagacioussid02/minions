"""Postgres lane sweep store (migration ``0042_lane_sweeps.sql``)."""

from __future__ import annotations

from minions.db.connection import connect
from minions.lanes.model import LaneSweep
from minions.lanes.store import RETENTION_DAYS


class PostgresLaneSweepStore:
    def record(self, sweeps: list[LaneSweep]) -> None:
        if not sweeps:
            return
        with connect() as conn, conn.cursor() as cur:
            for s in sweeps:
                cur.execute(
                    "INSERT INTO lane_sweeps "
                    "(tenant_id, project, lane, swept_at, signals_found, outcome, detail) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s)",
                    (
                        s.tenant_id, s.project, s.lane, s.swept_at, s.signals_found,
                        s.outcome, s.detail,
                    ),
                )  # fmt: skip
            first = sweeps[0]
            cur.execute(
                "DELETE FROM lane_sweeps WHERE tenant_id = %s AND project = %s "
                "AND swept_at < NOW() - make_interval(days => %s)",
                (first.tenant_id, first.project, RETENTION_DAYS),
            )

    def latest(self, tenant_id: str, project: str) -> list[LaneSweep]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT ON (lane) tenant_id, project, lane, swept_at, "
                "signals_found, outcome, detail FROM lane_sweeps "
                "WHERE tenant_id = %s AND project = %s ORDER BY lane, swept_at DESC",
                (tenant_id, project),
            )
            return [
                LaneSweep(
                    tenant_id=str(r[0]),
                    project=r[1],
                    lane=r[2],
                    swept_at=r[3],
                    signals_found=r[4],
                    outcome=r[5],
                    detail=r[6],
                )  # fmt: skip
                for r in cur.fetchall()
            ]
