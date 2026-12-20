"""Site-incident store backend selector. Same pattern as the other stores."""

from __future__ import annotations

import os
from pathlib import Path

from minions.db.connection import has_database_url
from minions.db.enforcement import guard_store_fallback
from minions.sentry.incident_store import SiteIncidentStore, SiteIncidentStoreLike


def make_site_incident_store(json_path: Path) -> SiteIncidentStoreLike:
    """Pick a site-incident backend per env. ``json_path`` is JSON fallback."""
    backend = (os.environ.get("MINIONS_STORE_BACKEND") or "").lower()
    if backend == "postgres":
        from minions.sentry.incident_store_postgres import PostgresSiteIncidentStore

        return PostgresSiteIncidentStore()
    if backend == "json":
        guard_store_fallback("site_incidents", backend="json", reason="explicit_json")
        return SiteIncidentStore(json_path)
    if has_database_url():
        from minions.sentry.incident_store_postgres import PostgresSiteIncidentStore

        return PostgresSiteIncidentStore()
    guard_store_fallback("site_incidents", backend="json", reason="no_database_url")
    return SiteIncidentStore(json_path)
