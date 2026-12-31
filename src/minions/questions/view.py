"""Question views: references resolved at read (PR 5 task 4).

A question's payload stores references (repo + PR number, or a decision
id) — not copies of the referenced facts. This module is the one place
that resolves them, producing the three distinct records the #550
revision model requires:

* ``as_filed`` — the snapshot frozen at submit time.
* ``approval_revision`` — the snapshot captured when the question was
  settled; immutable thereafter; execution binds to it.
* ``current`` — the live view, resolved NOW from the owning records
  (engineer runs for PRs, the decision store for decisions). When the
  reference cannot be resolved — the run/decision is gone, or the URL
  never parsed — the current view says so explicitly
  (``available: False`` with a reason) instead of falling back to a
  copied fact.

:func:`approval_currency_reason` is the execution guard: when a fact
the approval was based on (the related PR's lifecycle state) has
changed since the approval revision, it returns the reason execution
must block and the question be re-asked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from minions.models.question import QuestionRecord

if TYPE_CHECKING:
    from minions.approval.store import DecisionStore
    from minions.crews.engineer_runs_store import EngineerRunStore

_PR_URL_RE = re.compile(r"github\.com/([^/]+/[^/]+)/pull/(\d+)")


def parse_pr_reference(url: str | None) -> tuple[str, int] | None:
    """(repo, number) from a GitHub PR URL, or None when it doesn't parse."""
    if not url:
        return None
    m = _PR_URL_RE.search(url)
    if m is None:
        return None
    return m.group(1), int(m.group(2))


def snapshot_facts(
    record: QuestionRecord,
    *,
    pr_state: str | None = None,
    pr_title: str | None = None,
) -> dict[str, Any]:
    """The fact set a snapshot/revision freezes for a question."""
    return {
        "question": record.question,
        "risk": record.risk,
        "related_pr_repo": record.related_pr_repo,
        "related_pr_number": record.related_pr_number,
        "related_pr_url": record.related_pr_url,
        "related_decision_id": str(record.related_decision_id)
        if record.related_decision_id
        else None,
        "pr_state": pr_state,
        "pr_title": pr_title,
        "captured_at": datetime.now(tz=UTC).isoformat(),
    }


def capture_filed_snapshot(record: QuestionRecord) -> QuestionRecord:
    """Freeze the as-filed record (submit time). Also backfills the PR
    reference fields from the URL for records filed before task 4."""
    ref = parse_pr_reference(record.related_pr_url)
    if ref is not None:
        record.related_pr_repo, record.related_pr_number = ref
    record.filed_snapshot = snapshot_facts(record)
    return record


def capture_approval_revision(
    record: QuestionRecord,
    *,
    runs: EngineerRunStore | None = None,
) -> QuestionRecord:
    """Freeze the approval-time revision at settle. Called exactly once
    per settle; later syncs/displays never mutate it."""
    pr_state = pr_title = None
    if runs is not None and record.related_pr_url:
        run = _run_for_reference(record, runs)
        if run is not None:
            pr_state, pr_title = run.pr_state, run.pr_title
    record.approval_revision = snapshot_facts(record, pr_state=pr_state, pr_title=pr_title)
    return record


def _run_for_reference(record: QuestionRecord, runs: EngineerRunStore):  # type: ignore[no-untyped-def]
    """The engineer run that owns the referenced PR, if one is recorded."""
    if record.related_pr_url:
        for run in runs.list_all():
            if run.pr_url == record.related_pr_url and (
                record.related_pr_number is None or run.pr_number == record.related_pr_number
            ):
                return run
    return None


@dataclass
class QuestionView:
    as_filed: dict[str, Any] | None
    approval_revision: dict[str, Any] | None
    current: dict[str, Any] = field(default_factory=dict)


def resolve_question_view(
    record: QuestionRecord,
    *,
    runs: EngineerRunStore | None = None,
    decisions: DecisionStore | None = None,
) -> QuestionView:
    """Resolve the current live view of a question's references."""
    current: dict[str, Any] = {"available": True}
    if record.related_pr_url:
        run = _run_for_reference(record, runs) if runs is not None else None
        if run is not None:
            current["pr"] = {
                "repo": record.related_pr_repo,
                "number": record.related_pr_number,
                "url": record.related_pr_url,
                "state": run.pr_state,
                "title": run.pr_title,
                "sync_error": run.sync_error,
            }
        else:
            current["available"] = False
            current["unavailable_reason"] = (
                "the referenced PR has no engineer-run record (removed or never recorded)"
            )
            current["pr"] = {
                "repo": record.related_pr_repo,
                "number": record.related_pr_number,
                "url": record.related_pr_url,
                "state": None,
                "title": None,
            }
    if record.related_decision_id is not None:
        decision = decisions.get(record.related_decision_id) if decisions is not None else None
        if decision is not None:
            current["decision"] = {
                "id": str(record.related_decision_id),
                "status": decision.status.value
                if hasattr(decision.status, "value")
                else str(decision.status),
            }
        else:
            current["available"] = False
            current["unavailable_reason"] = "the referenced decision no longer exists"
            current["decision"] = {"id": str(record.related_decision_id), "status": None}
    return QuestionView(
        as_filed=record.filed_snapshot,
        approval_revision=record.approval_revision,
        current=current,
    )


def approval_currency_reason(
    record: QuestionRecord,
    *,
    runs: EngineerRunStore | None = None,
    decisions: DecisionStore | None = None,
) -> str | None:
    """Why executing on this question's approval would be wrong, or None.

    Compares the approval revision against the current live view: if the
    related PR's lifecycle state changed after approval (merged, closed,
    or found nonexistent), the approval was granted against a fact that
    no longer holds — execution blocks and the question is re-asked.
    Questions without an approval revision (settled before task 4) are
    not retroactively blocked.
    """
    revision = record.approval_revision
    if not revision:
        return None
    approved_state = revision.get("pr_state")
    if record.related_pr_url and approved_state is not None:
        view = resolve_question_view(record, runs=runs, decisions=decisions)
        pr = view.current.get("pr") or {}
        current_state = pr.get("state")
        if not view.current.get("available", True):
            return (
                "the PR this question was approved against can no longer be "
                "resolved — re-asking before anything executes on the approval"
            )
        if current_state != approved_state:
            return (
                f"the related PR was {approved_state} when this question was "
                f"settled and is now {current_state} — re-asking before "
                "anything executes on the approval"
            )
    return None


__all__ = [
    "QuestionView",
    "approval_currency_reason",
    "capture_approval_revision",
    "capture_filed_snapshot",
    "parse_pr_reference",
    "resolve_question_view",
    "snapshot_facts",
]
