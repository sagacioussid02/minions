"""Postgres settings store (migration ``0047_project_settings.sql``)."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from minions.db.connection import connect
from minions.settings.model import ProjectSettings, SettingsChange, StoredSettings, diff
from minions.settings.store import StaleSettingsError


def _json(v: Any) -> Any:
    return v if not isinstance(v, str) else json.loads(v)


def _stored(r: Any) -> StoredSettings:
    return StoredSettings(
        tenant_id=str(r[0]), project=r[1], version=r[2],
        settings=ProjectSettings.model_validate(_json(r[3])),
        updated_at=r[4], updated_by=r[5],
    )  # fmt: skip


class PostgresSettingsStore:
    def get(self, tenant_id: str, project: str) -> StoredSettings | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, version, settings, updated_at, updated_by "
                "FROM project_settings WHERE tenant_id = %s AND project = %s",
                (tenant_id, project),
            )
            r = cur.fetchone()
        return _stored(r) if r else None

    def save(
        self,
        tenant_id: str,
        project: str,
        settings: ProjectSettings,
        *,
        by: str,
        expected_version: int,
        now: datetime | None = None,
    ) -> StoredSettings:
        now = now or datetime.now(tz=UTC)
        body = settings.model_dump_json()
        with connect() as conn, conn.cursor() as cur:
            # Lock the row (if any) so the diff and the write see the same version.
            cur.execute(
                "SELECT tenant_id, project, version, settings, updated_at, updated_by "
                "FROM project_settings WHERE tenant_id = %s AND project = %s FOR UPDATE",
                (tenant_id, project),
            )
            r = cur.fetchone()
            current = _stored(r) if r else None
            actual = current.version if current else 0
            if actual != expected_version:
                raise StaleSettingsError(project, expected_version, actual)
            version = actual + 1
            if current is None:
                # ON CONFLICT DO NOTHING: a racing first insert loses cleanly.
                cur.execute(
                    "INSERT INTO project_settings "
                    "(tenant_id, project, version, settings, updated_at, updated_by) "
                    "VALUES (%s, %s, %s, %s::jsonb, %s, %s) ON CONFLICT DO NOTHING",
                    (tenant_id, project, version, body, now, by),
                )
            else:
                cur.execute(
                    "UPDATE project_settings SET version = %s, settings = %s::jsonb, "
                    "updated_at = %s, updated_by = %s "
                    "WHERE tenant_id = %s AND project = %s AND version = %s",
                    (version, body, now, by, tenant_id, project, actual),
                )
            if cur.rowcount != 1:
                raise StaleSettingsError(project, expected_version, actual + 1)
            for path, before, after in diff(current.settings if current else None, settings):
                cur.execute(
                    "INSERT INTO project_settings_changes "
                    "(tenant_id, project, version, at, by, path, before, after) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb)",
                    (
                        tenant_id, project, version, now, by, path,
                        json.dumps(before), json.dumps(after),
                    ),
                )  # fmt: skip
        return StoredSettings(
            tenant_id=tenant_id, project=project, version=version,
            settings=settings, updated_at=now, updated_by=by,
        )  # fmt: skip

    def history(self, tenant_id: str, project: str, limit: int = 10) -> list[SettingsChange]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, version, at, by, path, before, after "
                "FROM project_settings_changes WHERE tenant_id = %s AND project = %s "
                "ORDER BY at DESC, id DESC LIMIT %s",
                (tenant_id, project, limit),
            )
            rows = cur.fetchall()
        return [
            SettingsChange(
                tenant_id=str(r[0]),
                project=r[1],
                version=r[2],
                at=r[3],
                by=r[4],
                path=r[5],
                # psycopg decodes jsonb; a string value is already the value.
                before=r[6],
                after=r[7],
            )  # fmt: skip
            for r in rows
        ]
