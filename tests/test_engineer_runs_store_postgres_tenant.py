"""#254: a run row whose payload lost its tenant still reads as that tenant's."""

from __future__ import annotations

from minions.crews.engineer_runs_store_postgres import _record
from minions.db.connection import tenant_scope

TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"
PAYLOAD = {
    "decision_id": "dec-4",
    "project": "demo-site",
    "tenant_id": None,
    "completed_at": "2026-12-09T12:31:58Z",
    "pr_url": "https://github.com/acme-labs/demo-site/pull/4",
}


def test_tenantless_payload_takes_the_scoped_tenant() -> None:
    # RLS returns only the scoped tenant's rows, so the row is that tenant's.
    with tenant_scope(TENANT):
        assert _record(PAYLOAD).tenant_id == TENANT
        assert _record({k: v for k, v in PAYLOAD.items() if k != "tenant_id"}).tenant_id == TENANT


def test_unscoped_read_leaves_a_tenantless_payload_as_founder() -> None:
    assert _record(PAYLOAD).tenant_id is None


def test_a_stamped_payload_is_never_overwritten() -> None:
    with tenant_scope("someone-else"):
        assert _record({**PAYLOAD, "tenant_id": TENANT}).tenant_id == TENANT


def test_json_text_payload_is_accepted() -> None:
    import json

    with tenant_scope(TENANT):
        assert _record(json.dumps(PAYLOAD)).tenant_id == TENANT
