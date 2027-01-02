"""Concern store (team-resilience D3): one row per cause, idempotent receipts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from minions.resilience.concerns import Concern, ConcernKey
from minions.resilience.detectors import Observation
from minions.resilience.store import InMemoryConcernStore, JsonConcernStore, concern_id
from minions.resilience.store_factory import make_concern_store

T0 = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)


def _obs(
    detector: str = "same_failure", evidence: tuple[str, ...] = ("a1", "a2", "a3")
) -> Observation:
    return Observation(
        detector,  # type: ignore[arg-type]
        "t",
        "p",
        "org/repo",
        "k1",
        ("w1",),
        evidence,
        "crew_failure",
        "same failure 3x",
    )


def _concern(*obs: Observation) -> Concern:
    return Concern(ConcernKey("t", "p", "org/repo", "k1"), tuple(obs))


@pytest.fixture(params=["memory", "json"])
def store(
    request: pytest.FixtureRequest, tmp_path: Path
) -> InMemoryConcernStore | JsonConcernStore:
    if request.param == "memory":
        return InMemoryConcernStore()
    return JsonConcernStore(tmp_path / "c.json")


def test_one_concern_per_cause_and_replay_writes_nothing(
    store: InMemoryConcernStore | JsonConcernStore,
) -> None:
    (r1,) = store.record([_concern(_obs())], T0)
    (r2,) = store.record([_concern(_obs())], T0 + timedelta(hours=1))
    assert r1.concern_id == r2.concern_id == concern_id("t", "p", "org/repo", "k1")
    assert r2.count == 1 and r2.last_seen == T0
    assert len(store.list_for("t", "p")) == 1


def test_new_evidence_adds_a_receipt_not_a_concern(
    store: InMemoryConcernStore | JsonConcernStore,
) -> None:
    store.record([_concern(_obs())], T0)
    (r,) = store.record(
        [_concern(_obs(evidence=("a1", "a2", "a3", "a4")), _obs("correlated_failure"))],
        T0 + timedelta(hours=2),
    )
    assert r.count == 3
    assert r.detectors == ("correlated_failure", "same_failure")
    assert r.opened_at == T0 and r.last_seen == T0 + timedelta(hours=2)
    assert len(store.list_for("t", "p")) == 1


def test_other_tenant_sees_nothing(store: InMemoryConcernStore | JsonConcernStore) -> None:
    store.record([_concern(_obs())], T0)
    assert store.list_for("other", "p") == []


def test_repo_none_is_its_own_key() -> None:
    assert concern_id("t", "p", None, "k") != concern_id("t", "p", "org/repo", "k")


def test_json_store_survives_reload(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    JsonConcernStore(path).record([_concern(_obs())], T0)
    (r,) = JsonConcernStore(path).list_for("t", "p")
    assert r.receipts[0].evidence == ("a1", "a2", "a3") and r.opened_at == T0


def test_factory_json_when_forced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MINIONS_STORE_BACKEND", "json")
    assert isinstance(make_concern_store(tmp_path / "x.json"), JsonConcernStore)
