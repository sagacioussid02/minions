"""Which budget hold a cost row belongs to, settled once when it is written (#166).

Every cost-row writer, the hold store's ``record_spend`` and the plain
ledger writer alike, goes through :func:`resolve`, under one lock per
tenant and entry id (a thread lock for the JSON ledger, transaction
advisory locks in Postgres). The row it writes carries its owner in
``hold_id`` and, when its lineage can't be trusted, ``lineage:
"ambiguous"``. Reads then sum flat columns (``budget_holds.committed``),
the same way in Python, SQL and HQ.

The owner rule:

- A row with no parent (no ``supersedes``, no ``corrects``) belongs to the
  hold it was written under, if that hold is live and matches its tenant and
  project. No other hold, and never one the caller named: ``hold_id`` on the
  entry a caller passes is ignored.
- A row with a parent belongs to whatever its parent belongs to, whichever
  hold is active when it is written. A correction of a final that superseded
  an estimate is owned by the estimate's hold: the lineage is followed
  transitively, because each parent's owner was settled when it was written,
  and a parent always exists before its child (no cycles).
- A row whose parent was found exactly once is marked ``lineage:
  "verified"``. Only a verified final takes its estimate out of a budget
  check, and only a verified row's negative cost gives headroom back
  (``budget_holds.committed``); reported totals keep the ledger's own
  definition.
- The lineage is **ambiguous**, and the row has no owner, when a row names
  both a superseded and a corrected entry, ``supersedes`` on a row that is
  not a final, on a negative final (only a correction is signed), or on a
  parent that is not an estimate, ``corrects`` on a row
  that is not a correction, a correction that names nothing, itself as parent, a parent that is missing,
  duplicated, in another project, or itself ambiguous, or an entry id that
  is already recorded with other content (a collision). An ambiguous row's
  positive cost still counts as spend and reduces no hold. Its negative
  cost gives no headroom back (``committed``), so ambiguity can only
  overstate what is committed, never understate it.

Replays: the same entry recorded again with the same content writes
nothing, whatever the hold's state now. A row with no parent replayed under
another hold than the one it was recorded under is refused, and so is the
same id with other content on the hold path. The plain writer records a
colliding row as ambiguous instead, so a real charge is never dropped.

Entry ids that a writer assigns itself are fresh (uuid4), so they need no
duplicate check; ids a caller supplies are always checked.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC
from typing import Any

from minions.budget_holds import model
from minions.budget_holds.model import Hold, HoldRefusedError
from minions.cost import CostEntry, canonical_tenant

AMBIGUOUS = "ambiguous"
#: A row whose parent the writer found, once, in its tenant and project.
VERIFIED = "verified"
#: Stamps the writer sets; everything else in a row is its content.
_STAMPS = ("hold_id", "lineage")

#: One lock for the JSON ledger's writers (plain and held), so a duplicate
#: check and its write can't interleave with another writer's.
JSON_LOCK = threading.RLock()


@dataclass(frozen=True)
class Outcome:
    #: The row to write, stamped; None for an identical replay.
    row: CostEntry | None
    #: True when the entry id was already recorded with other content.
    collision: bool = False


def content(entry: CostEntry) -> dict[str, Any]:
    """The row's content, without the writer's stamps, its tenant in one
    spelling."""
    d = replace(
        entry,
        tenant_id=canonical_tenant(entry.tenant_id) or None,
        timestamp=entry.timestamp.astimezone(UTC),
    ).to_dict()
    for k in _STAMPS:
        d.pop(k, None)
    return d


def parent_ref(entry: CostEntry) -> str | None:
    """The entry id this row names as its parent, if it names exactly one."""
    if entry.supersedes and entry.corrects:
        return None
    return entry.supersedes or entry.corrects or None


def lock_keys(entry: CostEntry, *, fresh_id: bool) -> list[str]:
    """The per-tenant entry ids a writer locks, in a fixed order."""
    tenant = canonical_tenant(entry.tenant_id)
    ids = set() if fresh_id or not entry.entry_id else {entry.entry_id}
    for ref in (entry.supersedes, entry.corrects):
        if ref:
            ids.add(ref)
    return [f"cost_entry:{tenant}:{i}" for i in sorted(ids)]


def _owner(entry: CostEntry, requested: Hold | None, parents: Sequence[CostEntry]) -> str | None:
    """The owner, or raise ``_AmbiguousError``."""
    if entry.supersedes and entry.corrects:
        raise _AmbiguousError
    if entry.supersedes:
        if entry.kind != "final" or entry.cost_usd < 0:
            # A negative final is not a signed correction (Dot, #796 r3).
            raise _AmbiguousError
        ref, parent_kind = entry.supersedes, "estimate"
    elif entry.corrects:
        if entry.kind != "correction":
            raise _AmbiguousError
        ref, parent_kind = entry.corrects, None
    elif entry.kind == "correction":
        raise _AmbiguousError  # a correction names what it corrects
    else:
        if (
            requested is not None
            and requested.live
            and model.matches(requested, entry.tenant_id, entry.project)
        ):
            return requested.id
        return None
    if ref == entry.entry_id or len(parents) != 1:
        raise _AmbiguousError
    p = parents[0]
    if p.project != entry.project or p.lineage == AMBIGUOUS:
        raise _AmbiguousError
    if parent_kind is not None and p.kind != parent_kind:
        raise _AmbiguousError
    return p.hold_id


class _AmbiguousError(Exception):
    pass


def resolve(
    entry: CostEntry,
    *,
    requested: Hold | None,
    same_id: Sequence[CostEntry],
    parents: Sequence[CostEntry],
) -> Outcome:
    """The stamped row to write for ``entry`` (see the module docstring).

    ``same_id`` are the rows already recorded in the entry's tenant under its
    entry id (empty for a fresh id); ``parents`` those under the id it names
    as its parent. Raises ``HoldRefusedError`` on the hold path
    (``requested`` given) for a replay under another hold or a collision."""
    clean = replace(
        entry, tenant_id=canonical_tenant(entry.tenant_id) or None, hold_id=None, lineage=None
    )
    key = content(clean)
    for old in same_id:
        if content(old) != key:
            continue
        rooted = not (clean.supersedes or clean.corrects)
        if rooted and requested is not None and old.hold_id not in (None, requested.id):
            raise HoldRefusedError(
                f"cost entry {clean.entry_id} is already recorded under another hold"
            )
        return Outcome(row=None)
    if same_id:
        if requested is not None:
            raise HoldRefusedError(
                f"cost entry {clean.entry_id} is already recorded with other content"
            )
        return Outcome(row=replace(clean, lineage=AMBIGUOUS), collision=True)
    try:
        owner = _owner(clean, requested, parents)
    except _AmbiguousError:
        return Outcome(row=replace(clean, lineage=AMBIGUOUS))
    verified = VERIFIED if (clean.supersedes or clean.corrects) else None
    return Outcome(row=replace(clean, hold_id=owner, lineage=verified))


__all__ = [
    "AMBIGUOUS",
    "VERIFIED",
    "JSON_LOCK",
    "Outcome",
    "content",
    "lock_keys",
    "parent_ref",
    "resolve",
]
