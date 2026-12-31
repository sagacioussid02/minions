"""The Postgres engineer-run store keeps who did the work (#335)."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest

from minions.crews.engineer import EngineerResult
from minions.crews.engineer_runs_store_postgres import PostgresEngineerRunStore


@pytest.mark.parametrize(
    ("reported", "expected"),
    [("engineer@demo-app#2", "engineer@demo-app#2"), (None, "engineer@demo-app")],
)
def test_postgres_save_records_the_owner(
    monkeypatch: pytest.MonkeyPatch, reported: str | None, expected: str
) -> None:
    monkeypatch.setattr(PostgresEngineerRunStore, "_upsert", lambda self, record: record)
    store = PostgresEngineerRunStore.__new__(PostgresEngineerRunStore)
    result: Any = EngineerResult.model_validate(
        {"decision_id": str(uuid4()), "dry_run": False, "owner_agent_id": reported}
    )
    assert store.save(result, project="demo-app").owner_agent_id == expected
