from uuid import UUID

import pytest

from minions.sprint_delivery.policy import (
    FEATURE_FLAG,
    TENANT_ALLOWLIST,
    reliable_sprint_delivery_enabled,
)

TENANT = UUID("5db67779-3708-4c0d-bf5b-8dfe0f8b3f37")
OTHER = UUID("fb762461-8e30-4c47-9130-f4c035894f95")


@pytest.mark.parametrize("flag", [None, "", "0", "false", "true", "on"])
def test_default_off_even_for_listed_tenant(monkeypatch, flag):
    monkeypatch.setenv(TENANT_ALLOWLIST, str(TENANT))
    if flag is None:
        monkeypatch.delenv(FEATURE_FLAG, raising=False)
    else:
        monkeypatch.setenv(FEATURE_FLAG, flag)
    assert not reliable_sprint_delivery_enabled(TENANT)


@pytest.mark.parametrize("allowlist", ["", "*", f"{TENANT},*", "not-a-tenant"])
def test_no_implicit_or_malformed_allowlist(monkeypatch, allowlist):
    monkeypatch.setenv(FEATURE_FLAG, "1")
    monkeypatch.setenv(TENANT_ALLOWLIST, allowlist)
    assert not reliable_sprint_delivery_enabled(TENANT)


def test_flag_is_specific_to_tenant_and_keeps_missing_scope_off(monkeypatch):
    monkeypatch.setenv(FEATURE_FLAG, "1")
    monkeypatch.setenv(TENANT_ALLOWLIST, f" {TENANT!s} ,")
    assert reliable_sprint_delivery_enabled(TENANT)
    assert reliable_sprint_delivery_enabled(str(TENANT))
    assert not reliable_sprint_delivery_enabled(OTHER)
    assert not reliable_sprint_delivery_enabled(None)
    assert not reliable_sprint_delivery_enabled("founder")
