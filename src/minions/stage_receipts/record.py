"""The one way a producer writes a stage receipt (T-1b, #751).

A receipt is evidence, never a gate: a producer that cannot build or write
its receipt carries on with its own work, and the stage reads ``unknown``.
``record`` therefore never raises. It returns what happened so a caller can
count it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Literal

from pydantic import ValidationError

from minions.stage_receipts.model import StageReceipt
from minions.stage_receipts.store import StageReceiptStoreLike

logger = logging.getLogger(__name__)

Outcome = Literal["written", "duplicate", "conflict", "rejected", "failed"]


def record(
    store_for: Callable[[], StageReceiptStoreLike] | StageReceiptStoreLike,
    **fields: Any,
) -> Outcome:
    """Build and append one receipt. ``rejected`` when the fields do not make
    a valid receipt (a naive time, a missing id, a PR without its repo);
    ``failed`` when the store could not be reached or written."""
    try:
        receipt = StageReceipt(**fields)
    except (ValidationError, TypeError) as exc:
        logger.warning("stage receipt %s rejected: %s", fields.get("kind"), _short(exc))
        return "rejected"
    try:
        store = store_for() if callable(store_for) else store_for
        out = store.put(receipt)
    except Exception as exc:  # noqa: BLE001 - a receipt never blocks the producer
        logger.warning("stage receipt %s not written: %s", receipt.kind, _short(exc))
        return "failed"
    if out == "conflict":
        logger.warning(
            "stage receipt %s for order %s conflicts with the stored one; the first stands",
            receipt.kind,
            receipt.order_id,
        )
    return out


def _short(exc: BaseException) -> str:
    return str(exc).splitlines()[0][:200] if str(exc) else type(exc).__name__
