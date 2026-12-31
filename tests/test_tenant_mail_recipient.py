"""Beta design rule 4: a tenant's mail never goes to the operator.

The approval email used to fall back to the operator's own address whenever
the tenant's address couldn't be looked up, so a customer's proposal landed
in the operator's inbox and the customer was never told.
"""

from __future__ import annotations

from typing import Any

import pytest

from minions.models.decision import Decision, DecisionType
from minions.notify.gmail import GmailNotifier, NoTenantRecipientError

TENANT = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
FOUNDER = "22042ccc-806e-4a95-97d8-cc3339d23023"


def _decision(tenant_id: str | None) -> Decision:
    return Decision(
        project="ts-tally",
        type=DecisionType.FEATURE,
        summary="Add formatMoney",
        rationale="r",
        proposer_role="manager",
        proposer_agent_id="manager@ts-tally",
        tenant_id=tenant_id,
    )


def _notifier() -> GmailNotifier:
    return GmailNotifier(smtp_user="bot@x.test", smtp_password="p", recipient="operator@x.test")


def test_a_tenant_decision_goes_to_the_tenant(monkeypatch: Any) -> None:
    monkeypatch.setattr("minions.notify.clerk_users.get_tenant_email", lambda _t: "o@t.test")
    assert _notifier()._recipient_for(_decision(TENANT)) == "o@t.test"


@pytest.mark.parametrize("lookup", [lambda _t: None, lambda _t: 1 / 0])
def test_no_tenant_address_fails_instead_of_mailing_the_operator(
    monkeypatch: Any, lookup: Any
) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    monkeypatch.setattr("minions.notify.clerk_users.get_tenant_email", lookup)
    with pytest.raises(NoTenantRecipientError):
        _notifier()._recipient_for(_decision(TENANT))


def test_founder_and_untenanted_decisions_keep_the_operator(monkeypatch: Any) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)
    monkeypatch.setattr("minions.notify.clerk_users.get_tenant_email", lambda _t: None)
    assert _notifier()._recipient_for(_decision(FOUNDER)) == "operator@x.test"
    assert _notifier()._recipient_for(_decision(None)) == "operator@x.test"
