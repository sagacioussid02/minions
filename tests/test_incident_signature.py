"""Incident signatures and redaction (openspec self-healing-ops D2, chunk 1).

Fixtures are made up, with the same shapes as the errors #269 produced. No
real customer identifier belongs in this public repo.
"""

from __future__ import annotations

import pytest

from minions.incidents.redaction import redact, redact_or_none
from minions.incidents.signature import MAX_TEXT, signature

TENANT = "0d1e5a7c-3b2f-4c8e-9a61-5f2d7b9e4c10"
OTHER_TENANT = "7b3c9e21-55aa-4f0d-8e12-0a9b8c7d6e5f"
PROJECT = "demo-site"
REPO = "acme-labs/demo-site"
SITE = "https://acme-labs.github.io/demo-site/"
EMAIL = "owner+1@example.com"
KNOWN = [TENANT, PROJECT, REPO, SITE, EMAIL, "Demo Site"]

# The three errors of #269, in shape.
PR_SYNC = (
    f"1 of 1 PRs could not be synced: https://github.com/{REPO}/pull/3: "
    f"manifest not found for project '{PROJECT}' under tenant {TENANT} "
    "(founder manifests come from projects/*.yaml, tenant ones from tenant_projects)"
)
SCRUM = f"project '{PROJECT}' not found in tenant manifests"
LOAD = (
    f"tenant manifest for project '{PROJECT}' failed to load: "
    "deploy.production_url_seen_at; Input should be a valid datetime, "
    "input_value='2026-12-09 21:17:23+00'"
)


def _leaks(text: str) -> list[str]:
    low = text.lower()
    parts = [TENANT, PROJECT, "acme-labs", "github.io", EMAIL, "example.com", "demo site"]
    return [p for p in parts if p.lower() in low]


# ---- signatures ----------------------------------------------------------------


def test_269s_three_errors_make_two_signatures() -> None:
    first = signature("pr_sync", PR_SYNC)
    again = signature("pr_sync", PR_SYNC.replace("pull/3", "pull/4"))
    scrum = signature("scrum", SCRUM)
    assert first.hash == again.hash
    assert len({first.hash, again.hash, scrum.hash}) == 2


def test_a_signature_does_not_depend_on_the_tenant_or_project() -> None:
    other = PR_SYNC.replace(TENANT, OTHER_TENANT).replace(PROJECT, "billing-api")
    other = other.replace("acme-labs", "globex")
    assert signature("pr_sync", PR_SYNC).hash == signature("pr_sync", other).hash


def test_the_same_error_in_another_job_kind_is_another_signature() -> None:
    assert signature("pr_sync", SCRUM).hash != signature("scrum", SCRUM).hash


def test_signature_text_is_safe_to_publish() -> None:
    for kind, error in (("pr_sync", PR_SYNC), ("scrum", SCRUM), ("scrum", LOAD)):
        sig = signature(kind, error)
        assert _leaks(sig.text) == []
        assert redact_or_none(sig.text) == sig.text
        assert len(sig.hash) == 12


def test_the_signature_keeps_what_an_engineer_needs() -> None:
    assert signature("pr_sync", PR_SYNC).text == (
        "<n> of <n> PRs could not be synced: <url>: manifest not found for project "
        "<name> under tenant <uuid> (founder manifests come from projects/*.yaml, "
        "tenant ones from tenant_projects)"
    )
    assert "deploy.production_url_seen_at" in signature("scrum", LOAD).text


def test_long_and_empty_errors() -> None:
    assert len(signature("scrum", "boom " * 200).text) == MAX_TEXT
    assert signature("scrum", None).text == "(no error text)"
    assert signature("scrum", "").hash == signature("scrum", None).hash


# ---- redaction -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"see {SITE} now", "see <url> now"),
        (f"mail {EMAIL}", "mail <email>"),
        (f"tenant {TENANT}", "tenant <uuid>"),
        ("deploy 1bcfbde9a8c7 failed", "deploy <sha> failed"),
        ("at 2026-12-09T21:17:23Z and 2026-12-09 21:17:23+00", "at <time> and <time>"),
        ("synced: https://github.com/a/b/pull/3: done.", "synced: <url>: done."),
        ("host acme-labs.github.io answered", "host <host> answered"),
        (f"repo {REPO} is gone", "repo <repo> is gone"),
        ("retry 3 of 3", "retry <n> of <n>"),
        ("quoted 'anything' and \"else\"", "quoted <name> and <name>"),
    ],
)
def test_each_identifier_shape_is_replaced(text: str, expected: str) -> None:
    assert redact(text) == expected


def test_a_slash_pair_that_is_not_code_is_redacted() -> None:
    assert redact("bucket acme_prod_backups/ledger was missing") == "bucket <repo> was missing"


def test_code_paths_and_plain_words_survive() -> None:
    text = "failed in src/minions/sync.py and web/lib/jobs.ts reading projects/*.yaml"
    assert redact(text) == text
    assert redact("accepted decade facade") == "accepted decade facade"


def test_known_identifiers_are_caught_even_unquoted() -> None:
    text = f"deploy of {PROJECT} by Demo Site broke {PROJECT}"
    # Shapes alone can't tell an unquoted slug from a word: that's the gap
    # the known identifiers close.
    assert redact(text) == text
    assert redact(text, KNOWN) == "deploy of <name> by <name> broke <name>"


def test_known_identifiers_are_case_insensitive_and_whole_words() -> None:
    assert redact("DEMO-SITE failed; demo-sites is fine", [PROJECT]) == (
        "<name> failed; demo-sites is fine"
    )


def test_redact_or_none_passes_clean_text() -> None:
    assert redact_or_none(PR_SYNC, KNOWN) is not None
    assert redact_or_none("see src/minions/sync.py:192") is not None


@pytest.mark.parametrize(
    "text",
    [
        "contact @someone about it",
        "token ghp_A1b2C3d4E5f6G7h8I9j0K1l2M3n4 leaked",
        "ftp://files.internal/x failed",
    ],
)
def test_redact_or_none_refuses_what_it_cannot_classify(text: str) -> None:
    assert redact_or_none(text) is None


def test_a_diagnosis_quoting_customer_identifiers_never_leaks() -> None:
    # D5: the crew's prose goes through the same gate as the issue body.
    diagnosis = (
        f"The pr_sync for {PROJECT} ({REPO}, tenant {TENANT}) failed because "
        f"{SITE}'s manifest stored seen_at as '2026-12-09 21:17:23+00'. "
        f"Ask {EMAIL}? No: fix the writer in src/minions/sentry/tenant.py."
    )
    out = redact_or_none(diagnosis, KNOWN)
    assert out is None or _leaks(out) == []
    assert _leaks(redact(diagnosis, KNOWN)) == []


def test_redaction_is_deterministic() -> None:
    assert redact(PR_SYNC, KNOWN) == redact(PR_SYNC, KNOWN)


def test_provider_request_ids_neither_split_incidents_nor_hide_the_error() -> None:
    # One credit outage, two calls: Anthropic gives each a request id. Left in,
    # each call became its own incident whose summary was only a pointer.
    def err(rid: str) -> str:
        return (
            "all LLM providers exhausted: anthropic: BadRequestError: 400 Your credit "
            f"balance is too low (request_id: {rid}, path: /v1/messages, "
            "type: invalid_request_error)"
        )

    a, b = err("req_011ChtnHEnQntZ1AMYbYvwF8"), err("req_011ChtsvJ3Uxc1ENdcxtMHdy")
    assert signature("weekly_planning", a).hash == signature("weekly_planning", b).hash
    public = redact_or_none(a)
    assert public is not None and "credit balance is too low" in public
    assert "req_" not in public and "/v1/messages" not in public


@pytest.mark.parametrize(
    "text",
    [
        "GET /repos/acme-labs/demo-site/pulls returned 404",  # not an API-version route
        "token sk_live_A1b2C3d4E5f6G7h8I9j0K1 leaked",  # not a request-id prefix
    ],
)
def test_the_new_shapes_stay_narrow(text: str) -> None:
    assert redact_or_none(text) is None
