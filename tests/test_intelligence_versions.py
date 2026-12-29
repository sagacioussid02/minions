"""beta-project-intelligence task 2 (pure half): versions, refresh, history.

Each test names the spec scenario it covers
(openspec/changes/beta-project-intelligence/specs/project-intelligence/spec.md).
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from minions.intelligence.model import Fact, Score
from minions.intelligence.store import IntelligenceStore
from minions.intelligence.versioning import (
    Dispute,
    DomainRead,
    FactDraft,
    compare,
    next_version,
)

T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
SHA1, SHA2 = "a" * 40, "b" * 40
T0 = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


def draft(domain: str, subject: str, value: Any, source: str, rev: str, **kw: Any) -> FactDraft:
    base: dict[str, Any] = {
        "domain": domain, "subject": subject, "value": value, "classification": "observed",
        "kind": "corroborated", "evidence_type": "file", "source": source,
        "source_revision": rev, "observed_at": T0,
    }  # fmt: skip
    base.update(kw)
    return FactDraft(**base)


def cut(previous: Any = None, previous_facts: Any = (), **kw: Any) -> Any:
    base: dict[str, Any] = {
        "tenant_id": T, "project_id": P, "generation": 1, "previous": previous,
        "previous_facts": list(previous_facts), "repo_sha": SHA1, "now": T0,
    }  # fmt: skip
    base.update(kw)
    return next_version(**base)


def first() -> tuple[Any, list[Fact]]:
    got = cut(
        reads=[
            DomainRead("code", True, (draft("code", "language", "go", "checkout", SHA1),)),
            DomainRead("devops", True, (draft("devops", "ci", True, "github_checks", "run-1"),)),
            DomainRead(
                "product", True, (draft("product", "goal", "ship v1", "owner_goals", "g1"),)
            ),
        ],
        source_revisions={"checkout": SHA1, "github_checks": "run-1", "owner_goals": "g1"},
        input_fingerprint="fp1",
    )
    assert got is not None
    return got


def by_subject(facts: list[Fact]) -> dict[str, Fact]:
    return {f.subject: f for f in facts}


def test_the_first_version_is_complete_and_verified() -> None:
    b, facts = first()
    assert (b.version, b.disposition) == (1, "verified")
    assert {f.subject for f in facts} == {"language", "ci", "goal"}
    assert all(f.baseline_id == b.id and not f.stale for f in facts)


def test_nothing_changed_cuts_no_version() -> None:
    """Scenario: Nothing changed."""
    b, facts = first()
    assert cut(b, facts, reads=[], source_revisions={}, input_fingerprint="fp1") is None


def test_an_owner_goal_change_cuts_a_version_on_the_same_sha() -> None:
    """Scenario: Owner changes a goal (and Same-SHA refresh)."""
    b, facts = first()
    got = cut(
        b, facts,
        reads=[DomainRead("product", True, (draft("product", "goal", "ship v2", "owner_goals", "g2"),))],
        source_revisions={"checkout": SHA1, "github_checks": "run-1", "owner_goals": "g2"},
        input_fingerprint="fp2",
    )  # fmt: skip
    assert got is not None
    b2, f2 = got
    assert b2.version == 2 and b2.repo_sha == SHA1
    s = by_subject(f2)
    assert s["goal"].value == "ship v2" and not s["goal"].stale
    # Code facts were not re-read and their source did not move: carried, not stale.
    assert s["language"].source_revision == SHA1 and not s["language"].stale
    assert s["language"].observed_at == T0 and s["language"].id != by_subject(facts)["language"].id


def test_a_new_commit_marks_unread_checkout_facts_stale() -> None:
    """Scenario: New commit (facts tied to the old SHA are not presented as current)."""
    b, facts = first()
    got = cut(
        b, facts, reads=[],
        source_revisions={"checkout": SHA2, "github_checks": "run-1", "owner_goals": "g1"},
        input_fingerprint="fp3", repo_sha=SHA2,
    )  # fmt: skip
    assert got is not None
    s = by_subject(got[1])
    assert s["language"].stale and s["language"].source_revision == SHA1
    assert not s["goal"].stale


def test_a_partial_refresh_keeps_the_last_facts_as_stale_with_the_gap() -> None:
    """Scenarios: Partial refresh; Deployment changes."""
    b, facts = first()
    got = cut(
        b, facts,
        reads=[
            DomainRead("code", True, (draft("code", "language", "go", "checkout", SHA2),)),
            DomainRead("devops", False, gap="the checks API returned 403"),
        ],
        source_revisions={"checkout": SHA2, "github_checks": "run-2", "owner_goals": "g1"},
        input_fingerprint="fp4", repo_sha=SHA2,
    )  # fmt: skip
    assert got is not None
    b2, f2 = got
    assert b2.disposition == "partial"
    assert b2.disposition_reasons == ["the checks API returned 403"]
    assert b2.coverage["devops"] == "stale" and b2.coverage["code"] == "read"
    s = by_subject(f2)
    assert s["ci"].stale and s["ci"].source_revision == "run-1"
    assert not s["language"].stale and s["language"].source_revision == SHA2


def test_a_refresh_that_reads_nothing_fails_and_is_never_promoted(tmp_path: Path) -> None:
    """Scenario: Failed analysis."""
    b, facts = first()
    got = cut(
        b, facts, reads=[DomainRead("code", False)], source_revisions={}, input_fingerprint="fp5"
    )
    assert got is not None and got[0].disposition == "failed"
    store = IntelligenceStore(tmp_path / "i.json")
    store.insert_version(b, facts)
    assert store.promote(b, expected_baseline_id=None)
    store.insert_version(*got)
    assert store.promote(got[0], expected_baseline_id=b.id) is False
    cur = store.current(T, P, 1)
    assert cur is not None and cur.baseline_id == b.id


def test_a_dispute_applies_from_the_next_version_only(tmp_path: Path) -> None:
    """Scenario: Historical read (after an owner dispute)."""
    store = IntelligenceStore(tmp_path / "i.json")
    b, facts = first()
    store.insert_version(b, facts)
    ci = by_subject(facts)["ci"]
    got = cut(
        b, facts, reads=[], source_revisions={"checkout": SHA1, "github_checks": "run-1"},
        input_fingerprint="fp1", disputes=[Dispute(ci.id, "CI is disabled on main")],
    )  # fmt: skip
    assert got is not None
    store.insert_version(*got)
    assert by_subject(got[1])["ci"].classification == "contested"
    old = store.get_version(b.id)
    assert old is not None and by_subject(old[1])["ci"].classification == "observed"


def test_checkout_facts_cite_the_pinned_sha_and_others_their_own_revision() -> None:
    """Scenario: Repository changes mid-analysis."""
    _b, facts = first()
    s = by_subject(facts)
    assert s["language"].source_revision == SHA1
    assert s["ci"].source_revision == "run-1"
    assert s["goal"].source_revision == "g1"


def test_a_collector_cannot_write_another_domains_facts() -> None:
    with pytest.raises(ValueError, match="collector"):
        cut(
            reads=[DomainRead("code", True, (draft("devops", "ci", True, "github_checks", "r"),))],
            source_revisions={}, input_fingerprint="x",
        )  # fmt: skip


# ---- improvement over time ----------------------------------------------------------


def score(dim: str, value: int | None, rubric: str = "r1") -> Score:
    state = "scored" if value is not None else "unknown"
    return Score(tenant_id=T, project_id=P, generation=1, baseline_id="b", rubric_version=rubric,
                 dimension=dim, state=state, score=value)  # type: ignore[arg-type]  # fmt: skip


def test_improvement_is_measured_per_dimension_under_one_rubric() -> None:
    """Scenario: Improvement over time."""
    before = [score("code", 1), score("devops", 3), score("security", 2), score("tests", None),
              score("design", 2, "r0")]  # fmt: skip
    after = [score("code", 3), score("devops", 1), score("security", 2), score("tests", 2),
             score("design", 3)]  # fmt: skip
    assert compare(before, after) == {
        "code": "improved",
        "devops": "regressed",
        "security": "unchanged",
        "tests": "unknown",
        "design": "unknown",
    }


def test_versions_follow_one_another() -> None:
    b, facts = first()
    got = cut(b, facts, reads=[], source_revisions={}, input_fingerprint="fp9")
    assert got is not None and got[0].version == 2 and got[0].created_at == T0
    later = cut(got[0], got[1], reads=[], source_revisions={}, input_fingerprint="fp10",
                now=T0 + timedelta(hours=1))  # fmt: skip
    assert later is not None and later[0].version == 3


def test_a_dispute_only_version_keeps_the_previous_disposition() -> None:
    b, facts = first()
    ci = by_subject(facts)["ci"]
    got = cut(
        b, facts, reads=[],
        source_revisions={"checkout": SHA1, "github_checks": "run-1", "owner_goals": "g1"},
        input_fingerprint="fp1", disputes=[Dispute(ci.id, "wrong")],
    )  # fmt: skip
    assert got is not None and got[0].disposition == "verified"


def test_stale_carried_facts_make_the_version_partial() -> None:
    b, facts = first()
    got = cut(
        b, facts, reads=[],
        source_revisions={"checkout": SHA2, "github_checks": "run-1", "owner_goals": "g1"},
        input_fingerprint="fp3",
    )  # fmt: skip
    assert got is not None and got[0].disposition == "partial"
    assert got[0].disposition_reasons == ["code: its source changed since it was last read"]
    assert got[0].coverage["code"] == "stale" and got[0].coverage["devops"] == "carried"
