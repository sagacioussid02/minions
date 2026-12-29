"""The hold a paid call runs under, and the one way to make one.

``reserved()`` is the one writer path for Beta's paid calls::

    with reserved(tenant_id=t, project=p, operation="beta.discovery",
                  amount_usd=0.40, cap_usd=cap, since=month_start) as hold:
        ...  # every cost row written here consumes the hold

On a normal exit the hold settles and the rest is released. On an error
the call's usage can't be known from here, so the hold becomes ``unknown``
and keeps counting in full until its usage is known or the operator
releases it (``minions budget release``). It never expires on its own.
"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from minions.budget_holds.model import Hold

if TYPE_CHECKING:
    from minions.budget_holds.store import HoldStoreLike

_active: contextvars.ContextVar[tuple[str, HoldStoreLike] | None] = contextvars.ContextVar(
    "minions_budget_hold", default=None
)


def active_hold_store() -> tuple[str, HoldStoreLike] | None:
    """``(hold_id, store)`` for the hold the current call runs under, or None."""
    return _active.get()


@contextmanager
def reserved(
    *,
    tenant_id: str,
    project: str,
    operation: str,
    amount_usd: float,
    cap_usd: float,
    since: datetime,
    run_id: str | None = None,
    store: HoldStoreLike | None = None,
    now: datetime | None = None,
) -> Iterator[Hold]:
    """Reserve, run the body under the hold, then settle or mark it unknown.

    Raises :class:`~minions.budget_holds.model.BudgetExhaustedError` before the
    body runs when the headroom can't cover ``amount_usd``, and
    :class:`~minions.budget_holds.model.HoldRefusedError` for a hold with no
    tenant or project."""
    if store is None:
        from minions.budget_holds.store_factory import make_hold_store

        store = make_hold_store()
    hold = store.reserve(
        tenant_id=tenant_id,
        project=project,
        operation=operation,
        amount_usd=amount_usd,
        cap_usd=cap_usd,
        since=since,
        now=now or datetime.now(tz=UTC),
        run_id=run_id,
    )
    token = _active.set((hold.id, store))
    try:
        yield hold
    except BaseException as e:
        _active.reset(token)
        store.mark_unknown(
            hold.id,
            f"the call ended with {type(e).__name__}; its usage could not be established",
            now=datetime.now(tz=UTC),
        )
        raise
    _active.reset(token)
    store.settle(hold.id, now=datetime.now(tz=UTC))


__all__ = ["active_hold_store", "reserved"]
