"""The one tenant stamp for site health (PR 5 task 6).

Both probe paths — the founder sweep and the tenant Sentry — stamp
their samples through here, so a sample's tenant identity comes from
exactly one helper: the founder tenant id is the
``MINIONS_FOUNDER_TENANT_ID`` env value or the built-in founder
default, and any tenant id is normalized to its canonical string form
(UUIDs lowercased, whitespace stripped). Before this helper, each path
resolved the founder id on its own and a drift between them would have
written the same probes under two different tenants.
"""

from __future__ import annotations

import os
from uuid import UUID

#: The founder tenant's built-in stamp, used when the env does not name
#: one. This preserves the long-standing site_sentry default verbatim —
#: unifying the helper must not silently move where samples land.
DEFAULT_FOUNDER_TENANT_ID = "founder"


def founder_tenant_id() -> str:
    """The founder tenant's id, from the environment or the default."""
    return normalize_tenant_id(
        os.environ.get("MINIONS_FOUNDER_TENANT_ID") or DEFAULT_FOUNDER_TENANT_ID
    )


def normalize_tenant_id(tenant_id: str | UUID) -> str:
    """Canonical string form of a tenant id (one stamp, one spelling)."""
    if isinstance(tenant_id, UUID):
        return str(tenant_id)
    text = str(tenant_id).strip()
    try:
        return str(UUID(text))
    except (ValueError, AttributeError):
        return text


__all__ = ["DEFAULT_FOUNDER_TENANT_ID", "founder_tenant_id", "normalize_tenant_id"]
