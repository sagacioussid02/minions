"""Every statement the close pass's Postgres stores run has one
placeholder per parameter (Dec 27: the fulfillment insert had five
placeholders for six values, so no late merge was ever recorded)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from minions.sprint_audit import close_pass as cp

NOW = datetime(2026, 12, 27, 5, 0, tzinfo=UTC)


class _Cur:
    def __init__(self, seen: list[tuple[str, Any]]) -> None:
        self.seen = seen

    def __enter__(self) -> _Cur:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self.seen.append((sql, params))

    def fetchone(self) -> Any:
        return (1,)

    def fetchall(self) -> list[Any]:
        return []


class _Conn:
    def __init__(self, seen: list[tuple[str, Any]]) -> None:
        self.seen = seen

    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def cursor(self) -> _Cur:
        return _Cur(self.seen)


def _check(seen: list[tuple[str, Any]]) -> None:
    assert seen
    for sql, params in seen:
        assert sql.count("%s") == len(params or ()), sql


def test_the_fulfillment_insert_binds_every_value(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[str, Any]] = []
    store = cp.PostgresTerminalStore("postgresql://unused")
    monkeypatch.setattr(store, "_connect", lambda: _Conn(seen))
    record = cp.Fulfillment(
        tenant_id="t1", project="go-tally", decision_id="d1", pr_number=7,
        head_at_merge="abc", merge_sha="def", merged_at=NOW, terminal_receipt_id="r1",
    )  # fmt: skip
    assert store.put_fulfillment(record) == record
    _check(seen)
