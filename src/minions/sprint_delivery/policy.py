"""Default-off and tenant-allowlisted sprint delivery pilot; no runtime writes."""

from __future__ import annotations

import os
from uuid import UUID

FEATURE_FLAG = "MINIONS_RELIABLE_SPRINT_DELIVERY"
TENANT_ALLOWLIST = "MINIONS_RELIABLE_SPRINT_DELIVERY_TENANTS"


def reliable_sprint_delivery_enabled(tenant_id: UUID | str | None) -> bool:
    """Enable only an explicitly listed tenant, with no wildcard or fallback."""
    if os.environ.get(FEATURE_FLAG, "").strip() != "1" or tenant_id is None:
        return False
    try:
        target = UUID(str(tenant_id))
        entries = os.environ.get(TENANT_ALLOWLIST, "").split(",")
        allowed = {UUID(value.strip()) for value in entries if value.strip()}
    except ValueError:
        # A malformed setting must not quietly widen the experiment.
        return False
    return target in allowed
