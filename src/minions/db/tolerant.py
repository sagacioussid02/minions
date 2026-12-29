"""Tolerant list reads (beta design rule 1).

Two code versions shared one database. When the product repo started
writing decision type ``dossier_merge``, the older fleet's
``Decision.model_validate`` raised on that one row and every founder sweep
that listed decisions failed. The same can happen in reverse after any
rollback.

A list read skips a row it can't parse, logs it once with the store and the
row id, and counts it, so one row from a newer (or older) writer never takes
a whole sweep down. Single-row ``get`` and every write stay strict: a caller
that asked for that row needs to know it couldn't be read.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable

from pydantic import ValidationError

logger = logging.getLogger(__name__)

# Rows skipped since the process started, by store (for ops and tests).
SKIPPED: dict[str, int] = {}


def parse_rows[R, T](store: str, rows: Iterable[R], parse: Callable[[R], T]) -> list[T]:
    """``parse`` each row; a row that fails validation is skipped and logged."""
    out: list[T] = []
    for row in rows:
        try:
            out.append(parse(row))
        except (ValidationError, ValueError, TypeError, KeyError) as e:
            SKIPPED[store] = SKIPPED.get(store, 0) + 1
            logger.warning(
                "row_unreadable store=%s id=%s: %s",
                store,
                _row_id(row),
                str(e).splitlines()[0][:300],
            )
    return out


def _row_id(row: object) -> str:
    payload = row[0] if isinstance(row, tuple) and row else row
    if isinstance(payload, dict):
        return str(payload.get("id") or "?")
    return "?"
