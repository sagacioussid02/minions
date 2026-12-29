"""beta-project-intelligence task 6 (first half): the one scoped read.

Each test names the spec scenario it covers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from minions.intelligence.collect import (
    GitHubInputs,
    GitSnapshot,
    OwnerInputs,
    collect_all,
    source_revisions,
)
from minions.intelligence.query import drift, live_label, pin, query
from minions.intelligence.store import IntelligenceStore
from minions.intelligence.versioning import next_version
from tests.test_intelligence_collect import repo

AT = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)
T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
T2 = "2b6c42ab-119b-4dd2-96f1-ad379983cb72"
P = "0f3d9b9e-5b1c-4c9e-9b8e-6a1f4c7d2e10"
P2 = "1a2b3c4d-5b1c-4c9e-9b8e-6a1f4c7d2e10"
FILES = {
    "README.md": "# go-tally\n\nSplit a bill.\n",
    "go.mod": "module x\n\ngo 1.22\n",
    "main.go": "package main\n",
    ".github/workflows/ci.yml": "on: push\n",
    ".env": "X=1\n",
}


def cut(store: IntelligenceStore, tmp: Path, tenant: str, project: str,
        previous=None, fingerprint: str = "fp1"):  # type: ignore[no-untyped-def]  # fmt: skip
    tmp.mkdir(parents=True, exist_ok=True)
    root, sha = repo(tmp, FILES)
    snap = GitSnapshot(root, sha)
    gh = GitHubInputs(
        check_runs=[{"name": "ci", "head_sha": sha, "conclusion": "failure"}],
        deployments=[], open_issues=[{"number": 1}], open_prs=[], revision="r",
    )  # fmt: skip
    owner = OwnerInputs(goals=["ship"], roster={"po": "x"}, revision="o")
    got = next_version(
        tenant_id=tenant, project_id=project, generation=1, previous=previous,
        previous_facts=[] if previous is None else store.get_version(previous.id)[1],  # type: ignore[index]
        reads=collect_all(snap, gh, owner, AT), source_revisions=source_revisions(snap, gh, owner),
        input_fingerprint=fingerprint, repo_sha=sha, now=AT,
    )  # fmt: skip
    assert got is not None
    baseline, facts = got
    store.insert_version(baseline, facts)
    assert store.promote(baseline, expected_baseline_id=previous.id if previous else None)
    return baseline, facts


@pytest.fixture
def store(tmp_path: Path) -> IntelligenceStore:
    return IntelligenceStore(tmp_path / "intel.json")


def test_every_role_gets_the_same_baseline_with_its_own_domains_first(
    store: IntelligenceStore, tmp_path: Path
) -> None:
    """Scenario: Same question to every role."""
    b, _ = cut(store, tmp_path / "r", T, P)
    seen = {}
    for role in ("po", "principal", "manager", "engineer", "qa", "devops", "security"):
        r = query(store, tenant_id=T, project_id=P, baseline_id=b.id, role=role, topic="ci")
        assert r is not None and r.baseline_id == b.id
        seen[role] = [i.subject for i in r.items]
    assert all("ci_configured" in s for s in seen.values())
    devops = query(store, tenant_id=T, project_id=P, baseline_id=b.id, role="devops", limit=50)
    po = query(store, tenant_id=T, project_id=P, baseline_id=b.id, role="po", limit=50)
    assert devops is not None and po is not None
    non_risk = lambda r: [i.domain for i in r.items if not i.risk]  # noqa: E731
    assert non_risk(devops)[0] == "devops" and non_risk(po)[0] == "product"


def test_unresolved_risks_come_first_and_cite_their_source(
    store: IntelligenceStore, tmp_path: Path
) -> None:
    b, _ = cut(store, tmp_path / "r", T, P)
    r = query(store, tenant_id=T, project_id=P, baseline_id=b.id, role="po")
    assert r is not None
    risky = [i for i in r.items if i.risk]
    assert risky and r.items[: len(risky)] == tuple(risky)
    assert {i.subject for i in risky} >= {"tracked_secret_like_files", "checks_on_revision"}
    assert all("@" in i.citation for i in r.items)


def test_cross_tenant_and_cross_project_ids_return_nothing(
    store: IntelligenceStore, tmp_path: Path
) -> None:
    """Scenarios: Cross-tenant ID; Same tenant, wrong project; Two tenants, same project name."""
    mine, my_facts = cut(store, tmp_path / "a", T, P)
    sibling, sib_facts = cut(store, tmp_path / "b", T, P2)
    other, other_facts = cut(store, tmp_path / "c", T2, P)
    # Another project's or tenant's baseline:
    assert query(store, tenant_id=T, project_id=P, baseline_id=sibling.id, role="po") is None
    assert query(store, tenant_id=T, project_id=P, baseline_id=other.id, role="po") is None
    # Another project's or tenant's fact id inside my baseline:
    for f in (sib_facts[0], other_facts[0]):
        assert query(store, tenant_id=T, project_id=P, baseline_id=mine.id, role="po",
                     fact_ids=[f.id]) is None  # fmt: skip
    ok = query(store, tenant_id=T, project_id=P, baseline_id=mine.id, role="po",
               fact_ids=[my_facts[0].id])  # fmt: skip
    assert ok is not None and [i.fact_id for i in ok.items] == [my_facts[0].id]


def test_a_cursor_works_only_in_its_own_scope(store: IntelligenceStore, tmp_path: Path) -> None:
    mine, _ = cut(store, tmp_path / "a", T, P)
    sibling, _ = cut(store, tmp_path / "b", T, P2)
    first = query(store, tenant_id=T, project_id=P, baseline_id=mine.id, role="po", limit=3)
    assert first is not None and first.cursor is not None
    nxt = query(store, tenant_id=T, project_id=P, baseline_id=mine.id, role="po", limit=3,
                cursor=first.cursor)  # fmt: skip
    assert nxt is not None and not {i.fact_id for i in nxt.items} & {i.fact_id for i in first.items}
    sib = query(store, tenant_id=T, project_id=P2, baseline_id=sibling.id, role="po", limit=3)
    assert sib is not None and sib.cursor is not None
    assert query(store, tenant_id=T, project_id=P, baseline_id=mine.id, role="po",
                 cursor=sib.cursor) is None  # fmt: skip
    assert query(store, tenant_id=T, project_id=P, baseline_id=mine.id, role="po",
                 cursor="not-a-cursor") is None  # fmt: skip


def test_paging_covers_every_fact_once(store: IntelligenceStore, tmp_path: Path) -> None:
    b, facts = cut(store, tmp_path / "r", T, P)
    seen: list[str] = []
    cursor = None
    while True:
        r = query(store, tenant_id=T, project_id=P, baseline_id=b.id, role="qa", limit=4,
                  cursor=cursor)  # fmt: skip
        assert r is not None
        seen += [i.fact_id for i in r.items]
        if r.cursor is None:
            break
        cursor = r.cursor
    assert sorted(seen) == sorted(f.id for f in facts)


def test_a_refresh_mid_run_does_not_change_the_pinned_baseline(
    store: IntelligenceStore, tmp_path: Path
) -> None:
    """Scenario: Refresh mid-run."""
    first, _ = cut(store, tmp_path / "a", T, P)
    p = pin(store, tenant_id=T, project_id=P, generation=1)
    assert p is not None and p.baseline_id == first.id and drift(store, p) is None
    second, _ = cut(store, tmp_path / "b", T, P, previous=first, fingerprint="fp2")
    r = query(store, tenant_id=T, project_id=P, baseline_id=p.baseline_id, role="engineer")
    assert r is not None and r.baseline_id == first.id
    assert drift(store, p) == second.version  # HQ shows both
    assert live_label("github_checks")["observation"] == "fresh"


def test_restricted_facts_are_withheld_and_counted(
    store: IntelligenceStore, tmp_path: Path
) -> None:
    b, facts = cut(store, tmp_path / "r", T, P)
    restricted = [f.model_copy(update={"sensitivity": "restricted"}) if i == 0 else f
                  for i, f in enumerate(facts)]  # fmt: skip
    b2 = b.model_copy(update={"id": "11111111-1111-4111-8111-111111111111", "version": 2})
    store.insert_version(b2, [f.model_copy(update={"baseline_id": b2.id}) for f in restricted])
    r = query(store, tenant_id=T, project_id=P, baseline_id=b2.id, role="security", limit=100)
    assert r is not None and r.withheld == 1
    assert restricted[0].id not in {i.fact_id for i in r.items}
    assert "1 restricted fact(s) withheld" in r.gaps


def test_no_baseline_means_no_pin(store: IntelligenceStore) -> None:
    assert pin(store, tenant_id=T, project_id=P, generation=1) is None
    assert query(store, tenant_id=T, project_id=P, baseline_id="nope", role="po") is None
