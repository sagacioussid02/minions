"""Budget hold store backend selector.

Holds live wherever cost rows are written, because a hold and its cost row
change in one write: Postgres when :mod:`minions.cost` writes to Postgres,
the JSON file otherwise.
"""

from __future__ import annotations

from pathlib import Path

from minions.budget_holds.store import HoldStore, HoldStoreLike

DEFAULT_JSON_PATH = Path(__file__).resolve().parents[3] / "data" / "local" / "budget_holds.json"


def make_hold_store(json_path: Path = DEFAULT_JSON_PATH) -> HoldStoreLike:
    from minions.cost import _use_postgres

    if _use_postgres():
        from minions.budget_holds.store_postgres import PostgresHoldStore

        return PostgresHoldStore()
    return HoldStore(json_path)


__all__ = ["DEFAULT_JSON_PATH", "make_hold_store"]
