"""Name the PRs a crew note counts, never only how many (#258).

"1 open PR(s), 1 merged PR(s)" next to a deliberately held PR read as a claim
that the held PR merged (#255). Notes say which PRs instead: "PRs open: #3;
merged: #2".
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol

_PR_NUMBER_RE = re.compile(r"/pull/(\d+)")
_MAX_NAMED = 6


class _Run(Protocol):
    pr_url: str | None
    pr_number: int | None
    pr_state: str | None


def pr_ref(run: _Run) -> str:
    """``#N`` for a run's PR, from its number or its URL; ``a PR`` if neither."""
    number = run.pr_number
    if number is None and run.pr_url:
        m = _PR_NUMBER_RE.search(run.pr_url)
        number = int(m.group(1)) if m else None
    return f"#{number}" if number is not None else "a PR"


def pr_refs(runs: Iterable[_Run]) -> str:
    """The runs' PRs, deduplicated in order: ``#3, #4`` or ``none``."""
    refs: list[str] = []
    for run in runs:
        ref = pr_ref(run)
        if ref not in refs or ref == "a PR":
            refs.append(ref)
    if not refs:
        return "none"
    extra = len(refs) - _MAX_NAMED
    named = ", ".join(refs[:_MAX_NAMED])
    return f"{named} and {extra} more" if extra > 0 else named


def is_open(run: _Run) -> bool:
    # A run not yet synced has no state; it was opened and is counted open.
    return run.pr_url is not None and run.pr_state in {None, "open"}


def is_merged(run: _Run) -> bool:
    return run.pr_state == "merged"


def pr_state_line(runs: Iterable[_Run], *, merged_label: str = "merged") -> str:
    """``PRs open: #3; merged: #2`` for the runs that have a PR."""
    with_pr = [r for r in runs if r.pr_url is not None or r.pr_number is not None]
    open_refs = pr_refs(r for r in with_pr if is_open(r))
    merged_refs = pr_refs(r for r in with_pr if is_merged(r))
    return f"PRs open: {open_refs}; {merged_label}: {merged_refs}"
