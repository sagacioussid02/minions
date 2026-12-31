"""Foundational #548 invariant: a draft and its first receipt commit together."""

from contextlib import nullcontext
from uuid import UUID

import pytest

from minions.sprints import store_lifecycle_postgres as pg
from minions.sprints.lifecycle import SprintLifecycle


@pytest.mark.parametrize("receipt_fails", [False, True])
def test_draft_and_receipt_share_one_transaction(monkeypatch, receipt_fails: bool) -> None:
    writes: list[str] = []
    committed: list[str] = []
    connections: list[object] = []

    class Cursor:
        row: tuple[int] | None = None

        def execute(self, statement, params):
            if statement.lstrip().startswith("SELECT"):
                self.row = (1,) if "FOR UPDATE" in statement else None
            elif "INSERT INTO sprint_transitions" in statement:
                assert writes == ["sequence", "sprint", "revision", "allocation"]
                if receipt_fails:
                    raise RuntimeError("receipt write rejected")
                assert UUID(params[1]).int != 0
                writes.append("receipt")
            elif "INSERT INTO sprint_sequences" in statement:
                writes.append("sequence")
            elif "INSERT INTO sprints" in statement:
                writes.append("sprint")
            elif "INSERT INTO sprint_revisions" in statement:
                writes.append("revision")
            elif "UPDATE sprint_sequences" in statement:
                writes.append("allocation")
            else:
                pytest.fail(f"unexpected SQL: {statement}")

        def fetchone(self):
            return self.row

    class Connection:
        def cursor(self):
            return nullcontext(Cursor())

        def commit(self):
            committed.extend(writes)

    def connect():
        connection = Connection()
        connections.append(connection)
        return nullcontext(connection)

    store = pg.PostgresSprintStore()
    monkeypatch.setattr(pg, "connect", connect)
    monkeypatch.setattr(
        pg,
        "writer_payload",
        lambda **_: dict.fromkeys(("writer_fleet", "writer_commit", "writer_db")),
    )
    monkeypatch.setattr(store, "get_by_idempotency_key", lambda _: None)
    lifecycle = SprintLifecycle(store)
    inputs = {"tenant_id": "t1", "project_key": "p", "idempotency_key": "draft-1", "plan": {}}

    if receipt_fails:
        with pytest.raises(RuntimeError, match="receipt write rejected"):
            lifecycle.create_draft(**inputs)
        assert committed == []
    else:
        draft, created = lifecycle.create_draft(**inputs)
        assert created and draft.display_number == 1
        assert committed == ["sequence", "sprint", "revision", "allocation", "receipt"]
    assert len(connections) == 1
