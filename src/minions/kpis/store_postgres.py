"""Postgres KPI store (migration ``0056_kpis.sql``)."""

from __future__ import annotations

import json
from datetime import date, datetime

from minions.db.connection import connect
from minions.kpis.model import KpiDef, KpiValue

_DEF = "tenant_id, project, key, kind, label, unit, good, target, set_by, source, active"
_VAL = "tenant_id, project, key, day, value, samples, reason, evidence, computed_at"


class PostgresKpiStore:
    def ensure_defs(self, defs: list[KpiDef]) -> None:
        if not defs:
            return
        with connect() as conn, conn.cursor() as cur:
            for d in defs:
                cur.execute(
                    f"INSERT INTO project_kpis ({_DEF}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (tenant_id, project, key) DO NOTHING",
                    (d.tenant_id, d.project, d.key, d.kind, d.label, d.unit, d.good, d.target,
                     d.set_by, d.source, d.active),
                )  # fmt: skip

    def defs(self, tenant_id: str, project: str) -> list[KpiDef]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_DEF} FROM project_kpis WHERE tenant_id = %s AND project = %s "
                "ORDER BY created_at, key",
                (tenant_id, project),
            )
            rows = cur.fetchall()
        return [
            KpiDef(tenant_id=str(r[0]), project=r[1], key=r[2], kind=r[3], label=r[4], unit=r[5],
                   good=r[6], target=r[7], set_by=r[8], source=r[9], active=r[10])
            for r in rows
        ]  # fmt: skip

    def set_active(self, tenant_id: str, project: str, key: str, active: bool) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE project_kpis SET active = %s "
                "WHERE tenant_id = %s AND project = %s AND key = %s",
                (active, tenant_id, project, key),
            )

    def save_values(self, values: list[KpiValue]) -> None:
        if not values:
            return
        with connect() as conn, conn.cursor() as cur:
            for v in values:
                cur.execute(
                    f"INSERT INTO kpi_values ({_VAL}) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s) "
                    "ON CONFLICT (tenant_id, project, key, day) DO UPDATE SET "
                    "value = EXCLUDED.value, samples = EXCLUDED.samples, "
                    "reason = EXCLUDED.reason, evidence = EXCLUDED.evidence, "
                    "computed_at = EXCLUDED.computed_at",
                    (v.tenant_id, v.project, v.key, v.day, v.value, v.samples, v.reason,
                     json.dumps(v.evidence), v.computed_at),
                )  # fmt: skip

    def values_since(self, tenant_id: str, project: str, since: date) -> list[KpiValue]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                f"SELECT {_VAL} FROM kpi_values "
                "WHERE tenant_id = %s AND project = %s AND day >= %s ORDER BY key, day",
                (tenant_id, project, since),
            )
            rows = cur.fetchall()
        return [
            KpiValue(
                tenant_id=str(r[0]),
                project=r[1],
                key=r[2],
                day=r[3],
                value=r[4],
                samples=r[5],
                reason=r[6],
                evidence=r[7] if not isinstance(r[7], str) else json.loads(r[7]),
                computed_at=r[8],
            )
            for r in rows
        ]

    def mark_computed(self, tenant_id: str, project: str, at: datetime) -> None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO kpi_computed (tenant_id, project, computed_at) VALUES (%s, %s, %s) "
                "ON CONFLICT (tenant_id, project) DO UPDATE SET computed_at = EXCLUDED.computed_at",
                (tenant_id, project, at),
            )

    def computed_at(self, tenant_id: str, project: str) -> datetime | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT computed_at FROM kpi_computed WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            r = cur.fetchone()
        return r[0] if r else None
