"""Delivery floor accounting (delivery-floor-owner-feedback D2 + D3).

One pure computation over a sprint's tasks, PR facts and questions yields
``crew_ready`` / ``merged`` / ``waiting_on_owner``, the floor target, the
basis the floor is judged on, and a verdict. The floor counts what the crew
controls — work brought to ready — and reports merges separately; only when
the project's saved settings permit the crew to merge does the floor move
to ``merged``.

Signal sources (pinned from the code that already records them):

* meaningfulness — ``sprint_audit/rules.py:judge_pr`` over the PR's files;
* autonomy gates — the ``autonomous_action`` activity ledger: the latest
  entry for the PR at its current head carries the gate outcomes the
  autonomy pass computed (``autonomy/ledger.py``); ``ready_for_owner``
  judges them. No entry for the current head = unread = not ready;
* work-order checks — the engineer run record's ``work_order_check_results``
  (rendered per-check lines from the PR-time evaluation in
  ``crews/engineer.py``, work-orders task 5). A task with no work order
  has nothing to fail; a work order with zero checks has passed nothing
  and never counts as checks-passed; a task with checks but no recorded
  all-pass outcome is not ready. A merged PR counts only when its
  PR-time checks passed, and the post-merge re-check's
  ``work_order_check_failed`` record (work-orders task 7, stamped on
  the run) removes a merged PR from the count again;
* merge ask — a ``merge_pr`` QuestionRecord for the PR that the question
  sweep has delivered (``asked_at`` stamped, or already past OPEN) and not
  withdrawn.

Unknown is never ready: any signal that cannot be read counts against
readiness, never for it.

The sweep half (``evaluate_floors``) runs in the sprint-audit/close sweep:
every sprint that closes and every in-window sprint gets a
``sprint_floor`` activity record whenever its floor state differs from
the sprint's LATEST existing floor record — the comparison tuple is
(verdict, basis, closed, crew_ready, merged, target, waiver_reason), so
a verdict that flips away and back, a basis change, or the sprint
closing each writes a fresh record even when verdict and counts are
identical to an older record, while an unchanged floor writes nothing.
Record ids are a per-sprint sequence: ``sprint-floor-{decision}-{n}``
where ``n`` is the count of prior floor records for that decision
read at sweep time (0-based: the first record is ``-0``). Two
overlapping sweeps can read the same count and write the same id —
activity_log has no unique key, so both rows land; that is harmless
because readers take the newest record by ts. A sprint that
closes below floor files exactly one ``floor_waiver`` owner question
(D3); only the owner's own explicit ``Waive`` choice on it waives the
floor — free text alone never does (``questions/floor_waiver.py``).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Literal, Protocol

from minions.activity import ActivityEntry
from minions.models.decision import DecisionStatus
from minions.models.question import QuestionRecord, QuestionStatus
from minions.questions.ask import ask, blocks_decision
from minions.questions.floor_waiver import parse_floor_waiver_answer, waiver_choice
from minions.questions.merge_ask import ready_for_owner
from minions.questions.sprint_review import already_filed, review_question, shipped_orders
from minions.sprint_audit.close import candidates
from minions.sprint_audit.rules import PrFile, SprintPR, judge_pr

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.task import Task
    from minions.sprints.window import SprintWindow

logger = logging.getLogger(__name__)

EVENT = "sprint_floor"
FLOOR_WAIVER = "floor_waiver"
MERGE_ASK = "merge_pr"
# Who the owner's own answer is recorded as (HQ answers stamp "operator";
# the judgment context reads "operator"/"owner" as the owner). A PO-judged
# answer lands as DECIDED with answered_by = the deciding role, never these.
OWNER_ANSWERED_BY = frozenset({"operator", "owner"})

Basis = Literal["crew_ready", "merged"]
Verdict = Literal["met", "below_floor", "waived"]


def floor_target(is_first_sprint: bool) -> int:
    """The floor for a sprint: 1 for a project's first sprint, else 2.

    The one place the target resolves, so an owner-set override plugs in
    here later."""
    return 1 if is_first_sprint else 2


@dataclass(frozen=True)
class PrSignals:
    """The readiness signals for one PR, as read by the caller.

    ``verdict`` is the autonomy verdict for the PR's current head (anything
    with a ``gates`` list of name/passed objects, as ``ready_for_owner``
    reads), or None when no verdict can be read. ``checks_pass`` is the
    work-order outcome: True only when every recorded check passed, None
    when it cannot be read. ``ask_delivered`` is the merge-ask delivery.
    ``post_merge_failed`` is the post-merge re-check outcome: True when
    a ``work_order_check_failed`` record exists for the PR (the
    post-merge sweep in ``scheduled/post_deploy_verify.py`` files a
    failure Decision and an activity record, and stamps the run) — a
    merged PR it names no longer counts toward the floor."""

    verdict: Any | None
    checks_pass: bool | None
    ask_delivered: bool
    post_merge_failed: bool = False


@dataclass(frozen=True)
class FloorResult:
    crew_ready: int
    merged: int
    waiting_on_owner: int
    target: int
    basis: Basis
    verdict: Verdict
    waiver_reason: str | None = None
    ready_prs: tuple[int, ...] = ()
    merged_prs: tuple[int, ...] = ()

    @property
    def basis_count(self) -> int:
        return self.merged if self.basis == "merged" else self.crew_ready


_HEX64 = re.compile(r"[0-9a-f]{64}")
_CHECK_LINE = re.compile(r": (pass|fail|unknown)(?:\s|—|$)")


_NOT_READ: Any = object()


def work_order_checks_pass(
    task: Task | None, run: Any | None, *, live_head: Any = _NOT_READ
) -> bool | None:
    """The PR-time work-order outcome for ``task`` from its run record.

    The task's checks live in ``payload["work_order"]["checks"]``; their
    PR-time evaluation is recorded on the engineer run as rendered lines
    (``"<check>: pass — …"``). A task with no work order at all → True
    (nothing to fail). A work order carrying ZERO checks → None: an
    order that asks for no checks has passed nothing, so it never
    counts as checks-passed in the floor computation. Checks but no
    run, no recorded lines, fewer lines than checks, or any line not
    a pass → the outcome is not a pass: None when it cannot be read,
    False when a recorded line failed or was unknown."""
    if task is None:
        return None
    order = task.payload.get("work_order")
    raw = order.get("checks") if isinstance(order, dict) else None
    checks = raw if isinstance(raw, list) else []
    if not checks:
        return None if isinstance(order, dict) else True
    if run is None:
        return None
    lines = [str(x) for x in (getattr(run, "work_order_check_results", None) or [])]
    if len(lines) < len(checks):
        return None
    by_check = _receipts_by_check(task, checks, run, live_head=live_head)
    statuses = []
    for i, line in enumerate(lines):
        m = _CHECK_LINE.search(line)
        if m is None:
            return None
        status = m.group(1)
        check = checks[i] if i < len(checks) else None
        if by_check is not None:
            # Repair A round 2 (Dot): with typed receipts present, each
            # expected check is decided by its own receipt, matched by
            # exact (kind, arg, text), never by line position or text.
            receipt = by_check.get(_check_key(check))
            status = _receipt_status(receipt) if receipt is not None else "unknown"
        elif status == "pass" and _is_test_check(check):
            # Repair A round 2: a rendered line is not proof. A test-check
            # pass needs a typed receipt; text alone reads unknown.
            status = "unknown"
        statuses.append(status)
    return all(s == "pass" for s in statuses)


def _is_test_check(check: object) -> bool:
    kind = check.get("kind") if isinstance(check, dict) else getattr(check, "kind", None)
    return bool(kind in ("test_passes", "base_tests_pass"))


def _check_key(check: object) -> tuple[str, str, str]:
    from minions.models.sprint_plan import WorkCheck

    if isinstance(check, dict):
        try:
            check = WorkCheck.model_validate(check)
        except Exception:  # noqa: BLE001 — an unreadable check matches nothing
            return ("", "", "")
    return (
        str(getattr(check, "kind", "") or ""),
        str(getattr(check, "arg", "") or ""),
        str(getattr(check, "text", "") or ""),
    )


def _receipt_status(receipt: Mapping[str, Any]) -> str:
    raw = str(receipt.get("status") or "")
    return raw if raw in ("pass", "fail") else "unknown"


def _receipts_by_check(
    task: Any, checks: list[Any], run: Any, *, live_head: Any = _NOT_READ
) -> dict[tuple[str, str, str], Mapping[str, Any]] | None:
    """The run's typed check receipts for THIS order, one per expected
    check, or None when the run carries none (legacy text-only rows).

    Every receipt must name the run's decision and this task, the run's
    recorded tested SHA, a tree digest, and this order's revision under
    that tree; the receipt set must be exactly the expected checks (no
    duplicate, extra or missing entry). Anything else binds nothing and
    every check reads unknown ({} is returned)."""
    from minions.crews.test_evidence import order_revision

    raw = getattr(run, "work_order_check_receipts", None)
    if not isinstance(raw, list) or not raw:
        return None
    run_sha = getattr(run, "tested_sha", None)
    if not run_sha:
        return {}
    task_id = str(getattr(task, "id", "") or "")
    decision_id = str(getattr(run, "decision_id", "") or "")
    # Repair A round 3 (Dot): receipts are bound to the run-level stamp
    # written by the same re-evaluation, and the task itself must belong
    # to this run's decision and project. Values inside a receipt never
    # vouch for themselves.
    stamp = getattr(run, "work_order_receipts_stamp", None)
    if not isinstance(stamp, Mapping):
        return {}
    stamp_tree = stamp.get("tree_digest")
    if (
        stamp.get("tested_sha") != run_sha
        or not isinstance(stamp_tree, str)
        or not _HEX64.fullmatch(stamp_tree)
        or str(stamp.get("decision_id") or "") != decision_id
        or (task_id and str(stamp.get("task_id") or "") != task_id)
        or str(stamp.get("project") or "") != str(getattr(run, "project", "") or "")
    ):
        return {}
    # Repair A round 4 (Dot): the proof must be for the head that was
    # actually pushed, and that head must be the one reviewed and still
    # current. A later in-place or manual move, or a missing mapping,
    # makes the current checks unknown (the old receipts stay as history).
    pushed = stamp.get("pushed_head_sha")
    reviewed = getattr(run, "reviewed_head_sha", None)
    current = getattr(run, "gh_head_sha", None)
    if not pushed or pushed != reviewed or (current and current != pushed):
        return {}
    if live_head is not _NOT_READ and live_head != pushed:
        # Repair A round 5 (Dot): the PR's head as GitHub reports it in
        # this same pass decides; a cached head cannot outvote it, and a
        # missing live head is unknown.
        return {}
    task_decision = getattr(task, "decision_id", None)
    if task_decision is not None and str(task_decision) != decision_id:
        return {}
    task_project = getattr(task, "project", None)
    if task_project is not None and str(task_project) != str(getattr(run, "project", "") or ""):
        return {}
    expected = [_check_key(c) for c in checks]
    if len(set(expected)) != len(expected):
        return {}
    out: dict[tuple[str, str, str], Mapping[str, Any]] = {}
    for r in raw:
        if not isinstance(r, Mapping):
            return {}
        tree = r.get("tree_digest")
        if (
            r.get("tested_sha") != run_sha
            or tree != stamp_tree
            or str(r.get("decision_id") or "") != decision_id
            or (task_id and str(r.get("task_id") or "") != task_id)
            or r.get("order_revision") != order_revision(checks, str(tree))
        ):
            return {}
        key = (str(r.get("kind") or ""), str(r.get("arg") or ""), str(r.get("text") or ""))
        if key in out or key not in expected:
            return {}
        out[key] = r
    if set(out) != set(expected):
        return {}
    trees = {str(r.get("tree_digest")) for r in out.values()}
    if len(trees) != 1:
        return {}
    return out


def work_order_post_merge_failed(
    run: Any | None, task: Any | None = None, *, live_merge: Any = _NOT_READ
) -> bool:
    """Whether the post-merge re-check failed this run's work order.

    The post-merge sweep (``scheduled/post_deploy_verify.py``,
    work-orders task 7) re-runs a merged PR's checks on main; on a
    failure it files a Decision whose extra ``kind`` is
    ``work_order_check_failed``, appends an activity record with event
    ``work_order_check_failed``, and stamps the engineer run:
    ``work_order_failure_decision_id`` set and
    ``work_order_checked_key`` ending ``":failed"``. Either stamp on
    the run is that record, read here. No run / no stamp → False."""
    if run is None:
        return False
    key = getattr(run, "work_order_checked_key", None)
    if task is not None and isinstance(key, str):
        # Repair A round 3 (Dot): a failure counts only for the CURRENT
        # order revision. A key for another revision, or a failure id with
        # no current key, is history: the current verdict is unknown, not
        # failed (and never passed).
        from minions.crews.test_evidence import order_revision

        order = (getattr(task, "payload", None) or {}).get("work_order")
        raw = order.get("checks") if isinstance(order, dict) else None
        parts = key.split(":")
        if len(parts) == 3 and isinstance(raw, list):
            if live_merge is not _NOT_READ and (not live_merge or parts[0] != live_merge):
                # Repair A round 5 (Dot): a key for another merge, or no
                # merge read now, does not decide this PR's current floor.
                return False
            return parts[2] == "failed" and parts[1] == order_revision(raw, None)
        if len(parts) == 2:
            # A legacy two-part key carries no revision to compare: it
            # stays as it was (a recorded failure is never a pass).
            return parts[1] == "failed"
        return False
    if task is not None:
        # Round 4: a failure id with no key that binds it to this order
        # is history, not this order's current verdict.
        return False
    if getattr(run, "work_order_failure_decision_id", None):
        return True
    return isinstance(key, str) and key.endswith(":failed")


def merge_ask_delivered(
    questions: Iterable[QuestionRecord], pr_number: int, pr_url: str | None
) -> bool:
    """A ``merge_pr`` question for this PR reached the owner.

    Delivered = the question sweep stamped ``asked_at`` (it emails on
    adoption) or the record already moved past OPEN, and it was not
    withdrawn or cancelled — a withdrawn ask reported an approval that no
    longer holds, so it delivers nothing."""
    for q in questions:
        if q.kind != MERGE_ASK:
            continue
        if q.related_pr_number is not None:
            if q.related_pr_number != pr_number:
                continue
        elif pr_url is None or q.related_pr_url != pr_url:
            continue
        if q.status in (QuestionStatus.WITHDRAWN, QuestionStatus.CANCELLED):
            continue
        if q.asked_at is not None or q.status is not QuestionStatus.OPEN:
            return True
    return False


def answer_waives(answer: str | None) -> bool:
    """Whether an owner's answer grants the waiver.

    Only the explicit ``Waive`` choice grants it (see
    ``questions/floor_waiver.py``): the answer must start with that
    option. A "yes" or "ok" anywhere in free text — "Yes, have them
    redo FormatMoney first" — is an instruction to do other work, not
    a waiver, and never waives."""
    return parse_floor_waiver_answer(answer)["choice"] == "waive"


def waiver_reason(questions: Iterable[QuestionRecord], decision_id: object) -> str | None:
    """The owner's waiver reason for this sprint, or None when not waived.

    A waiver exists only as the owner's own answer to the sprint's
    ``floor_waiver`` question: status ANSWERED (a PO judgment lands as
    DECIDED instead) and ``answered_by`` the owner, carrying the
    explicit ``Waive`` choice (the pinned approval revision parsed at
    answer time, or the same strict parse of the answer text). The
    reason carried is the reason field after the choice — falling back
    to the full answer text when the owner gave no separate reason."""
    for q in questions:
        if q.kind != FLOOR_WAIVER:
            continue
        if str(q.related_decision_id) != str(decision_id):
            continue
        if q.status is not QuestionStatus.ANSWERED:
            continue
        if (q.answered_by or "") not in OWNER_ANSWERED_BY:
            continue
        choice = waiver_choice(q)
        if choice["choice"] == "waive":
            return (choice["reason"] or (q.answer or "").strip())[:500]
    return None


def compute_floor(
    *,
    tasks: Sequence[Task],
    prs: Sequence[SprintPR],
    signals: Mapping[int, PrSignals],
    questions: Sequence[QuestionRecord],
    decision_id: object,
    is_first_sprint: bool,
    crew_merging: bool | None,
) -> FloorResult:
    """The floor for one sprint, pure over the facts the caller gathered.

    ``crew_merging`` is the project's saved-settings consent signal as the
    merge path reads it; anything but a clear True keeps the basis on
    ``crew_ready`` (fail closed)."""
    by_id = {str(t.id): t for t in tasks}
    ready: list[int] = []
    merged: list[int] = []
    for pr in prs:
        task = by_id.get(pr.task_id) if pr.task_id else None
        # A task superseded by a replan counts toward neither count (D4).
        if task is not None and task.payload.get("replanned_by"):
            continue
        fact = judge_pr(pr, task.category if task is not None else None)
        if not fact.meaningful:
            continue
        sig = signals.get(pr.number)
        if pr.merged:
            # Merged counts only with its checks passed: the PR-time
            # work-order outcome must be a recorded pass (an unreadable
            # signal never counts), and a post-merge
            # ``work_order_check_failed`` record removes the PR again.
            if sig is None or sig.checks_pass is not True:
                continue
            if sig.post_merge_failed:
                continue
            merged.append(pr.number)
            ready.append(pr.number)  # merged (checks passed) is ready
            continue
        if sig is None or sig.verdict is None:
            continue
        if not ready_for_owner(sig.verdict):
            continue
        if sig.checks_pass is not True:
            continue
        if not sig.ask_delivered:
            continue
        ready.append(pr.number)
    basis: Basis = "merged" if crew_merging is True else "crew_ready"
    target = floor_target(is_first_sprint)
    reason = waiver_reason(questions, decision_id)
    basis_count = len(merged) if basis == "merged" else len(ready)
    verdict: Verdict = (
        "waived" if reason is not None else ("met" if basis_count >= target else "below_floor")
    )
    return FloorResult(
        crew_ready=len(ready),
        merged=len(merged),
        waiting_on_owner=max(0, len(ready) - len(merged)),
        target=target,
        basis=basis,
        verdict=verdict,
        waiver_reason=reason,
        ready_prs=tuple(ready),
        merged_prs=tuple(merged),
    )


# The dedupe comparison tuple, in order: everything about a floor record
# that a reader (HQ's latest-record read, the crew-lead lead record) can
# act on. ``waiting_on_owner`` is derived from crew_ready - merged, so it
# needs no slot of its own.
FloorTuple = tuple[Any, Any, Any, Any, Any, Any, Any]


def floor_tuple(result: FloorResult, *, closed: bool) -> FloorTuple:
    """The comparison tuple for a freshly computed floor."""
    return (
        result.verdict,
        result.basis,
        closed,
        result.crew_ready,
        result.merged,
        result.target,
        result.waiver_reason,
    )


def floor_tuple_of(entry: ActivityEntry) -> FloorTuple:
    """The comparison tuple of a stored floor record, from its ``extra``.

    ``waiver_reason`` is only stamped on the record when one exists, so a
    missing key reads as None — the same value an unwaived result carries."""
    extra = entry.extra or {}
    return (
        extra.get("verdict"),
        extra.get("basis"),
        extra.get("closed"),
        extra.get("crew_ready"),
        extra.get("merged"),
        extra.get("target"),
        extra.get("waiver_reason"),
    )


def run_id_for(decision_id: object, sequence: int) -> str:
    """The id of a sprint's ``sequence``-th floor record (0-based).

    ``sequence`` is the count of prior floor records for the decision
    read at sweep time. Within a single sweep that gives a fresh id
    when a verdict flips away and back (met → below_floor → met on a
    consent toggle, counts identical throughout), instead of colliding
    with the first record and leaving HQ showing the stale
    ``below_floor`` one. But ids CAN repeat: two overlapping sweeps
    (minions-cron and minions-expedited both run execute-approved) can
    read the same prior-record count and write the same id, and
    activity_log has no unique key, so both rows land. That is
    harmless because readers take the newest record by ts."""
    return f"sprint-floor-{decision_id}-{sequence}"


def floor_entry(
    result: FloorResult,
    *,
    tenant_id: str | None,
    project: str,
    decision_id: object,
    sprint_number: int | None,
    closed: bool,
    sequence: int,
    now: datetime | None = None,
) -> ActivityEntry:
    extra: dict[str, Any] = {
        "sprint_number": sprint_number,
        "crew_ready": result.crew_ready,
        "merged": result.merged,
        "waiting_on_owner": result.waiting_on_owner,
        "target": result.target,
        "basis": result.basis,
        "verdict": result.verdict,
        "closed": closed,
        # The PR numbers behind the counts (crew-lead task 1): the lead
        # record reads its owner-touches-per-merged-PR from these, so
        # it never recomputes readiness. Not part of the dedupe tuple.
        "ready_prs": list(result.ready_prs),
        "merged_prs": list(result.merged_prs),
    }
    if result.waiver_reason:
        extra["waiver_reason"] = result.waiver_reason
    return ActivityEntry(
        timestamp=now or datetime.now(tz=UTC),
        event=EVENT,
        run_id=run_id_for(decision_id, sequence),
        crew="sprint_audit",
        project=project,
        decision_id=str(decision_id),
        agents=(),
        tenant_id=tenant_id,
        extra=extra,
    )


def waiver_question(
    result: FloorResult, *, decision: Decision, now: datetime | None = None
) -> QuestionRecord:
    """The one owner question a below-floor close files (D3).

    Modelled on ``merge_ask``: kind ``floor_waiver``, the owner's alone —
    the sweep excludes it from PO judgment and deadline defaults exactly
    where ``merge_pr`` is excluded."""
    basis_count = result.basis_count
    unit = "merged" if result.basis == "merged" else "crew-ready"
    return ask(
        project=decision.project,
        asker_role="crew",
        asker_agent_id=f"crew@{decision.project}",
        question=(
            f"Sprint {decision.sprint_number} closed below its delivery floor: "
            f"{basis_count} {unit} of a target of {result.target} "
            f"({result.crew_ready} ready, {result.merged} merged, "
            f"{result.waiting_on_owner} waiting on you). "
            "Waive the floor for this sprint? Answer with one explicit choice: "
            "'Waive: <reason>' to waive it, or 'Don't waive: <what the crew "
            "should do instead>' to keep it. An answer that does not start "
            "with one of those choices does not waive the floor."
        ),
        why=(
            "Every sprint must deliver at least its floor, so a shortfall is "
            "the owner's call to excuse — the crew cannot waive its own floor."
        ),
        default="The sprint stays recorded below floor; nothing is waived.",
        blocks=blocks_decision(decision.id),
        related_decision_id=decision.id,
        authority="owner",
        created_at=now or datetime.now(tz=UTC),
        kind=FLOOR_WAIVER,
    )


class _PullRequests(Protocol):
    def get_pull_request(self, number: int) -> Any: ...

    def list_pull_request_files(
        self, number: int, *, per_page: int = 30
    ) -> list[dict[str, Any]]: ...


def _gather_prs(
    tasks: Sequence[Task],
    gh: _PullRequests,
    *,
    merges_out: dict[int, str | None] | None = None,
) -> tuple[list[SprintPR], dict[int, str | None]]:
    """Each task's PR with its files — merged or not.

    The audit's ``gather`` reads files only for merged PRs; the floor
    judges unmerged PRs too, so it reads every PR's files. Raises on a
    GitHub error: the caller records nothing for that sprint this sweep."""
    numbers: dict[int, str | None] = {}
    for t in tasks:
        if t.pr_number is not None:
            numbers.setdefault(t.pr_number, str(t.id))
    prs: list[SprintPR] = []
    heads: dict[int, str | None] = {}
    for n, task_id in sorted(numbers.items()):
        pr = gh.get_pull_request(n)
        files = tuple(
            PrFile(
                str(f.get("filename", "")),
                int(f.get("additions", 0) or 0),
                int(f.get("deletions", 0) or 0),
                f.get("patch"),
            )
            for f in gh.list_pull_request_files(n, per_page=100)
        )
        prs.append(SprintPR(n, bool(pr.merged), files, task_id))
        heads[n] = getattr(pr, "head_sha", None)
        if merges_out is not None:
            merges_out[n] = getattr(pr, "merge_commit_sha", None) if pr.merged else None
    return prs, heads


def evaluate_floors(
    *,
    decisions: Iterable[Decision],
    tasks_for: Callable[[Decision], Sequence[Task]],
    github_for: Callable[[Decision], _PullRequests | None],
    questions: Sequence[QuestionRecord],
    save_question: Callable[[QuestionRecord], Any],
    run_for: Callable[[Task], Any | None],
    verdict_for: Callable[[Decision, int, str | None], Any | None],
    crew_merging_for: Callable[[Decision], bool | None],
    is_closed: Callable[[Decision, Sequence[Task]], bool],
    window_for: Callable[[Decision], SprintWindow | None] | None = None,
    floor_history: Callable[[object], Sequence[ActivityEntry]] | None = None,
    record: Callable[[ActivityEntry], Any],
    now: datetime | None = None,
    has_terminal_receipt: Callable[[Decision], bool] | None = None,
    first_sprint_from: Iterable[Decision] | None = None,
) -> list[FloorResult]:
    """Evaluate the floor for every closing and in-window sprint the sweep
    visits (the same candidates as the sprint audit). Never raises: a
    floor failure must not fail the sweep.

    Writes a ``sprint_floor`` record only when the sprint's floor state
    differs from its latest existing record (see ``floor_tuple``);
    ``floor_history`` supplies, per decision id, that sprint's prior
    floor records oldest first (the activity store's ``read_events``
    order), and records written during this sweep join the history so a
    sprint visited twice in one sweep still dedupes. For a sprint
    closing below floor, files the one ``floor_waiver`` question;
    and for every closed sprint, files the one ``sprint_review`` owner
    ask (D5) listing its shipped orders.
    Returns the results evaluated, in candidate order."""
    now = now or datetime.now(tz=UTC)
    histories: dict[str, list[ActivityEntry]] = {}

    def prior_for(decision_id: object) -> list[ActivityEntry]:
        key = str(decision_id)
        if key not in histories:
            histories[key] = list(floor_history(decision_id)) if floor_history is not None else []
        return histories[key]

    results: list[FloorResult] = []
    all_decisions = list(decisions)
    # The project's first sprint is its lowest sprint number with an
    # approved plan (approved or executed), as the audit counts sprints.
    # ``first_sprint_from`` is every decision to count from: the close
    # pass visits ONE sprint, and counting from that one alone made every
    # sprint its project's first, so its floor record said a target of 1
    # while the sweep's waiver question said 2 (go-tally Sprint 4, Dec 28).
    first_numbers: dict[tuple[str | None, str], int] = {}
    for d in list(first_sprint_from) if first_sprint_from is not None else all_decisions:
        if isinstance(d.sprint_number, int) and d.status in (
            DecisionStatus.APPROVED,
            DecisionStatus.EXECUTED,
        ):
            key = (d.tenant_id, d.project)
            if key not in first_numbers or d.sprint_number < first_numbers[key]:
                first_numbers[key] = d.sprint_number
    for c in candidates(all_decisions):
        d = c.decision
        try:
            tasks = tasks_for(d)
            closed = is_closed(d, tasks)
            window = window_for(d) if window_for is not None else None
            if not closed and not (window is not None and window.is_open(now)):
                continue
            gh = github_for(d)
            if gh is None:
                continue
            merges: dict[int, str | None] = {}
            prs, heads = _gather_prs(tasks, gh, merges_out=merges)
            by_id = {str(t.id): t for t in tasks}
            signals: dict[int, PrSignals] = {}
            for pr in prs:
                task = by_id.get(pr.task_id) if pr.task_id else None
                run = run_for(task) if task is not None else None
                signals[pr.number] = PrSignals(
                    verdict=None if pr.merged else verdict_for(d, pr.number, heads.get(pr.number)),
                    # Repair A round 5 (Dot): the live head and merge read in
                    # this pass, from the same PR read, decide.
                    checks_pass=work_order_checks_pass(task, run, live_head=heads.get(pr.number)),
                    ask_delivered=merge_ask_delivered(
                        questions, pr.number, task.pr_url if task is not None else None
                    ),
                    post_merge_failed=work_order_post_merge_failed(
                        run, task, live_merge=merges.get(pr.number)
                    ),
                )
            result = compute_floor(
                tasks=tasks,
                prs=prs,
                signals=signals,
                questions=questions,
                decision_id=d.id,
                is_first_sprint=(first_numbers.get((d.tenant_id, d.project)) == d.sprint_number),
                crew_merging=crew_merging_for(d),
            )
            results.append(result)
            prior = prior_for(d.id)
            # D-D4 immutability: once the terminal close receipt exists,
            # no sweep writes a further sprint_floor record for the
            # sprint — a late merge appends a fulfillment record on the
            # close pass's channel, it never rewrites the receipt.
            if has_terminal_receipt is not None and has_terminal_receipt(d):
                pass  # the result stands; only the record write is barred
            elif not prior or floor_tuple_of(prior[-1]) != floor_tuple(result, closed=closed):
                entry = floor_entry(
                    result,
                    tenant_id=d.tenant_id,
                    project=d.project,
                    decision_id=d.id,
                    sprint_number=d.sprint_number,
                    closed=closed,
                    sequence=len(prior),
                    now=now,
                )
                record(entry)
                prior.append(entry)
            if closed and result.verdict == "below_floor":
                already = any(
                    q.kind == FLOOR_WAIVER and str(q.related_decision_id) == str(d.id)
                    for q in questions
                )
                if not already:
                    save_question(waiver_question(result, decision=d, now=now))
            if closed and not already_filed(questions, d.id):
                save_question(review_question(shipped_orders(result, tasks), decision=d, now=now))
        except Exception:  # noqa: BLE001 - a floor failure never fails the sweep
            logger.warning("floor evaluation failed for sprint %s", d.id, exc_info=True)
            continue
    return results


def verdict_from_ledger(
    entries: Iterable[ActivityEntry], pr_number: int, head_sha: str | None
) -> Any | None:
    """The autonomy verdict for a PR head, from the ``autonomous_action``
    ledger (``autonomy/ledger.py``): the latest entry for this PR whose
    recorded head matches the PR's current head. The ledger's gate dicts
    (``{"gate": name, "passed": bool}``) become the name/passed objects
    ``ready_for_owner`` reads. No matching entry → None (unread)."""
    if not head_sha:
        return None
    best: ActivityEntry | None = None
    for e in entries:
        if e.event != "autonomous_action":
            continue
        extra = e.extra or {}
        if extra.get("pr_number") != pr_number:
            continue
        recorded = str(extra.get("head_sha") or "")
        if not recorded or not (head_sha.startswith(recorded) or recorded.startswith(head_sha)):
            continue
        if best is None or e.timestamp >= best.timestamp:
            best = e
    if best is None:
        return None
    gates = [
        SimpleNamespace(name=str(g.get("gate", "")), passed=bool(g.get("passed")))
        for g in (best.extra or {}).get("gates") or []
        if isinstance(g, dict)
    ]
    return SimpleNamespace(gates=gates)
