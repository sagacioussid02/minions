"""Concern store (team-resilience D3): one row per cause, idempotent
receipts, whole-batch refusal on scope or payload conflicts, and no lost
receipts across JSON store instances."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.resilience.concerns import Concern, ConcernKey
from minions.resilience.detectors import Observation
from minions.resilience.store import (
    ConcernStoreError,
    InMemoryConcernStore,
    JsonConcernStore,
    concern_id,
)
from minions.resilience.store_factory import make_concern_store

T0 = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
Store = InMemoryConcernStore | JsonConcernStore


def _obs(
    detector: str = "same_failure",
    evidence: tuple[str, ...] = ("a1", "a2", "a3"),
    *,
    tenant: str = "t",
    project: str = "p",
    repo: str | None = "org/repo",
    label: str = "crew_failure",
) -> Observation:
    return Observation(
        detector,  # type: ignore[arg-type]
        tenant,
        project,
        repo,
        "k1",
        ("w1",),
        evidence,
        label,
        "same failure 3x",
    )


def _concern(
    *obs: Observation, tenant: str = "t", project: str = "p", repo: str | None = "org/repo"
) -> Concern:
    return Concern(ConcernKey(tenant, project, repo, "k1"), tuple(obs))


@pytest.fixture(params=["memory", "json"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Store:
    if request.param == "memory":
        return InMemoryConcernStore()
    return JsonConcernStore(tmp_path / "c.json")


def test_one_concern_per_cause_and_replay_writes_nothing(store: Store) -> None:
    (r1,) = store.record([_concern(_obs())], T0)
    (r2,) = store.record([_concern(_obs())], T0 + timedelta(hours=1))
    assert r1.concern_id == r2.concern_id == concern_id("t", "p", "org/repo", "k1")
    assert r2.count == 1 and r2.last_seen == T0
    assert len(store.list_for("t", "p")) == 1


def test_new_evidence_adds_a_receipt_not_a_concern(store: Store) -> None:
    store.record([_concern(_obs())], T0)
    (r,) = store.record(
        [_concern(_obs(evidence=("a1", "a2", "a3", "a4")), _obs("correlated_failure"))],
        T0 + timedelta(hours=2),
    )
    assert r.count == 3 and r.detectors == ("correlated_failure", "same_failure")
    assert r.opened_at == T0 and r.last_seen == T0 + timedelta(hours=2)


def test_same_batch_duplicates_and_reordered_evidence_count_once(store: Store) -> None:
    c = _concern(_obs(), _obs(evidence=("a3", "a1", "a2")))
    recs = store.record([c, c], T0)
    assert len(recs) == 1 and recs[0].count == 1


def test_conflicting_payload_refuses_the_whole_batch(store: Store) -> None:
    store.record([_concern(_obs())], T0)
    other = Concern(ConcernKey("t", "p", "org/repo", "k2"), (replace_cause(_obs(), "k2"),))
    bad = _concern(_obs(label="unknown"))
    with pytest.raises(ConcernStoreError):
        store.record([other, bad], T0 + timedelta(hours=1))
    assert [r.cause_key for r in store.list_for("t", "p")] == ["k1"]  # nothing partial


def replace_cause(o: Observation, cause: str) -> Observation:
    return Observation(
        o.detector,
        o.tenant_id,
        o.project_id,
        o.repo_id,
        cause,
        o.items,
        o.evidence,
        o.label,
        o.reason,
    )


@pytest.mark.parametrize("kw", [{"tenant": "foreign"}, {"project": "other"}, {"repo": "org/other"}])
def test_foreign_observation_cannot_enter_a_local_concern(kw: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        _concern(_obs(**kw))


def test_mixed_tenant_batch_is_refused(store: Store) -> None:
    a = _concern(_obs())
    b = _concern(_obs(tenant="u"), tenant="u")
    with pytest.raises(ConcernStoreError):
        store.record([a, b], T0)
    assert store.list_for("t", "p") == [] and store.list_for("u", "p") == []


def test_other_tenant_sees_nothing(store: Store) -> None:
    store.record([_concern(_obs())], T0)
    assert store.list_for("other", "p") == []


def test_ids_do_not_collide_across_delimiters_or_none() -> None:
    assert concern_id("t", "p|r", "s", "k") != concern_id("t", "p", "r|s", "k")
    assert concern_id("t", "p", None, "k") != concern_id("t", "p", "*", "k")


def test_json_store_survives_reload(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    JsonConcernStore(path).record([_concern(_obs())], T0)
    (r,) = JsonConcernStore(path).list_for("t", "p")
    assert r.receipts[0].evidence == ("a1", "a2", "a3") and r.opened_at == T0


def test_two_json_instances_never_lose_a_receipt(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    a, b = JsonConcernStore(path), JsonConcernStore(path)
    barrier = threading.Barrier(8)

    def write(i: int) -> None:
        barrier.wait()
        (a if i % 2 else b).record([_concern(_obs(evidence=(f"e{i}",)))], T0)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    (r,) = JsonConcernStore(path).list_for("t", "p")
    assert r.count == 8


def test_factory_json_when_forced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    assert isinstance(make_concern_store(tmp_path / "x.json"), JsonConcernStore)


def test_postgres_store_refuses_without_matching_tenant_scope() -> None:
    from minions.db.connection import tenant_scope
    from minions.resilience.store_postgres import PostgresConcernStore

    with tenant_scope("u"), pytest.raises(ConcernStoreError):
        PostgresConcernStore().record([_concern(_obs())], T0)
    with pytest.raises(ConcernStoreError):
        PostgresConcernStore().list_for("", "p")


# ---- r3: a concern exists only from scoped evidence, in every store -------------------


@pytest.mark.parametrize(
    "key",
    [
        ConcernKey("t", "p", "org/repo", "k1"),  # no observations
        ConcernKey("", "", None, ""),  # blank key, no observations
        ConcernKey(" t", "p", None, "k1"),
        ConcernKey("t", "p", " ", "k1"),
    ],
)
def test_empty_or_blank_concern_is_refused_and_nothing_written(
    store: Store, key: ConcernKey
) -> None:
    with pytest.raises(ConcernStoreError):
        store.record([_concern(_obs()), Concern(key, ())], T0)
    assert store.list_for("t", "p") == [] and store.list_for("", "") == []


def test_blank_cause_with_evidence_is_refused(store: Store) -> None:
    with pytest.raises((ConcernStoreError, ValueError)):
        store.record([Concern(ConcernKey("t", "p", None, " "), (_obs(repo=None),))], T0)
    assert store.list_for("t", "p") == []
