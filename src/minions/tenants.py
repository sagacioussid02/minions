"""Tenant rows: Python is READ-ONLY (One Source of Truth PR 4, design §3).

The ``tenants`` table has exactly one provisioner: the web app's
``createTenant`` (``web/lib/tenant.ts``), which runs on first sign-in and
resolves the Clerk user to a tenant row. A second, Python-side
provisioning path is what produced duplicate tenant rows for one Clerk
user — the alternation #513 had to pin against with a deterministic
``ORDER BY`` — so this module makes the boundary structural:

- Reads are fine: :func:`get_tenant`, :func:`get_tenant_by_clerk_id`,
  and :func:`list_tenants` mirror the web row shape for Python callers.
- Provisioning is forbidden: :func:`provision_tenant` raises
  :class:`TenantProvisioningForbiddenError`, unconditionally. There is no
  flag and no override — a Python process that believes it must create
  a tenant is looking at the wrong layer; the row appears when the
  owner signs in through the web, or not at all.

A test pins this module's promise against the whole Python tree: no
Python source writes tenant rows, in any form.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from minions.db.connection import connect, unscoped

_COLUMNS = (
    "tenant_id, clerk_user_id, plan, founder, cost_cap_daily_usd, "
    "project_cap, trial_expires_at, trial_extensions_used"
)


class TenantProvisioningForbiddenError(RuntimeError):
    """Python attempted to provision a tenant row. Web is the only provisioner."""


@dataclass(frozen=True)
class Tenant:
    """One ``tenants`` row, mirroring ``web/lib/tenant.ts``'s shape."""

    tenant_id: str
    clerk_user_id: str
    plan: str
    founder: bool
    cost_cap_daily_usd: float | None
    project_cap: int | None
    trial_expires_at: Any = None
    trial_extensions_used: int = 0


def _row_to_tenant(row: tuple[Any, ...]) -> Tenant:
    return Tenant(
        tenant_id=str(row[0]),
        clerk_user_id=str(row[1]),
        plan=str(row[2]),
        founder=bool(row[3]),
        cost_cap_daily_usd=None if row[4] is None else float(row[4]),
        project_cap=None if row[5] is None else int(row[5]),
        trial_expires_at=row[6],
        trial_extensions_used=int(row[7] or 0),
    )


def get_tenant(tenant_id: str) -> Tenant | None:
    """The tenant row for ``tenant_id``, or None. Read-only."""
    with unscoped(), connect() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM tenants WHERE tenant_id = %s", (tenant_id,))
        row = cur.fetchone()
    return _row_to_tenant(row) if row else None


def get_tenant_by_clerk_id(clerk_user_id: str) -> Tenant | None:
    """The tenant row a Clerk user resolves to, or None. Read-only.

    Mirrors the web's deterministic winner (#513): if duplicate rows
    ever exist, the earliest ``tenant_id`` wins, so Python and HQ can
    never disagree about which tenant a user belongs to.
    """
    with unscoped(), connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT {_COLUMNS} FROM tenants WHERE clerk_user_id = %s "
            "ORDER BY tenant_id ASC LIMIT 1",
            (clerk_user_id,),
        )
        row = cur.fetchone()
    return _row_to_tenant(row) if row else None


def list_tenants() -> list[Tenant]:
    """Every tenant row, earliest first. Read-only."""
    with unscoped(), connect() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT {_COLUMNS} FROM tenants ORDER BY tenant_id ASC")
        rows = cur.fetchall()
    return [_row_to_tenant(row) for row in rows]


def duplicate_tenant_groups(rows: list[Tenant]) -> dict[str, dict[str, Any]]:
    """Duplicate clerk_user_id groups among tenant rows (PR 5 task 9).

    Pure and read-only: returns ``{clerk_user_id: {"winner": tenant_id,
    "losers": [tenant_id, ...]}}`` for every user with more than one
    row. The winner is the earliest tenant_id — the #513 deterministic
    rule both readers already use, and the disposition the gated
    cleanup script (scripts/tenant_uniqueness_gate.sql) applies before
    the UNIQUE constraint lands.
    """
    by_clerk: dict[str, list[str]] = {}
    for row in rows:
        by_clerk.setdefault(row.clerk_user_id, []).append(row.tenant_id)
    out: dict[str, dict[str, Any]] = {}
    for clerk_user_id, tenant_ids in by_clerk.items():
        if len(tenant_ids) > 1:
            ordered = sorted(tenant_ids)
            out[clerk_user_id] = {"winner": ordered[0], "losers": ordered[1:]}
    return out


def find_duplicate_tenants() -> dict[str, dict[str, Any]]:
    """Read-only duplicate report over the live tenants table."""
    return duplicate_tenant_groups(list_tenants())


def provision_tenant(*args: Any, **kwargs: Any) -> Tenant:
    """Forbidden. Python never provisions tenant rows (design §3).

    The only provisioner is the web app's ``createTenant``
    (``web/lib/tenant.ts``), invoked on first sign-in. This function
    exists so the boundary has a name: any Python code reaching for
    provisioning lands here and stops, instead of growing a second
    writer for the table that decides who every other row belongs to.
    """
    raise TenantProvisioningForbiddenError(
        "Python tenant provisioning is forbidden (One Source of Truth, "
        "design §3): web createTenant (web/lib/tenant.ts) is the only "
        "provisioner of tenants rows. A tenant row appears when the "
        "owner signs in through the web — Python reads tenants, it "
        "never creates them."
    )


# Beta design rule 1: one fleet per database. The founder's projects ran
# from the org repo's crons against this database, with older code, and
# broke whenever this repo wrote something new. With this switch on, the
# tenant worker schedules and runs the founder like any other tenant; the
# org repo's schedules must be off first (cutover steps in beta-design.md).
FOUNDER_ON_WORKER_ENV = "MINIONS_FOUNDER_ON_WORKER"


def founder_on_worker() -> bool:
    """True when the tenant worker owns the founder's projects."""
    import os

    return os.environ.get(FOUNDER_ON_WORKER_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def founder_tenant_id() -> str | None:
    """The founder workspace's id, from ``MINIONS_FOUNDER_TENANT_ID``."""
    import os

    value = (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip()
    return value or None
