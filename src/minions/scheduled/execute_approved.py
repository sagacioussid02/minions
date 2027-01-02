"""Auto-execute-approved sweep — runs the engineer crew on approved Decisions.

Schedule: every 6h (per `.github/workflows/execute_approved.yml`).
Outcome: each approved Decision that has not yet been executed gets an
engineer-crew run, opening a draft PR; Decision is mutated to EXECUTED and
the EngineerRunRecord is persisted.

Design rules mirror the other `scheduled/*.py` modules:
  * No CLI imports inside the entrypoint; CLI helpers (e.g. ``_open_github_client``)
    are injected.
  * Per-decision try/except — one bad project does not abort the sweep.
  * Hard cap on `max_runs` per invocation so cron never blasts the whole queue.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from contextlib import nullcontext, suppress
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from minions.approval.store import DecisionStore
from minions.budget import BudgetBreachError
from minions.crews.engineer import EngineerOutput, EngineerResult, run_engineer_crew
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.crews.flow_control import distinct_open_pr_count
from minions.crews.skip_reasons import (
    DOSSIER_MERGE_ELSEWHERE,
    DRY_RUN_DECISION,
    OPEN_PR_CAP,
    PLATFORM_INCIDENT_ELSEWHERE,
    PR_ALREADY_CLOSED,
    RUN_ALREADY_EXISTS,
    SOURCE_NOT_GITHUB,
    TASKS_NOT_QUEUED,
    WAR_ROOM_PARKED,
    WAVE_GATE_WAITING,
    classify_engineer_skip,
)
from minions.dossiers.refresh import (
    build_dossier_engineer_output,
    draft_id_from_decision,
    is_dossier_refresh_decision,
)
from minions.dossiers.store_factory import DossierStoreLike
from minions.incidents.diagnosis import PLATFORM_PROJECT
from minions.launch.waves import WaveGate, has_waves
from minions.launch.waves import gate as wave_gate_for
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import Manifest, load_active_manifests
from minions.runs.api import RunHandle, activate
from minions.runs.classify import skip_failure_kind
from minions.runs.mirror import task_run_for
from minions.runs.model import Failure
from minions.war_room.fanout import is_labelled, pick_tasks
from minions.war_room.priority import live_room_for

if TYPE_CHECKING:
    from minions.agents.memory_store_factory import AgentMemoryStoreLike
    from minions.github.client import GitHubClient
    from minions.models.task import Task
    from minions.questions.store_factory import QuestionStoreLike
    from minions.tasks.store_factory import TaskStoreLike
    from minions.war_room.store import WarRoomStoreLike

logger = logging.getLogger(__name__)


EngineerRunner = Callable[..., EngineerResult]


class ExecuteOutcome(BaseModel):
    decision_id: str
    project: str
    status: Literal["executed", "skipped", "throttled", "error"]
    pr_url: str | None = None
    reason: str | None = None
    # crew-ships-end-to-end D5: every skip exit names a stable reason
    # code (crews/skip_reasons.py) plus the concrete detail (the task
    # states, the existing run, the blocking question) — a sweep summary
    # can no longer aggregate to a bare "skipped N".
    reason_code: str | None = None
    reason_detail: str | None = None
    # #410: the engineer crew ran and stopped on a guardrail (claim check,
    # preflight, ...): the task is blocked and no PR was opened. Different
    # from a benign skip ("already has a run"), which is not a failure.
    blocked: bool = False
    # #423: the per-project diagnostic for a blocked run (claim id + text,
    # rejected paths, preflight step/command/output, with unavailable
    # fields said so explicitly). ``reason`` stays the short skip reason.
    diagnostic: str | None = None


class ExecuteApprovedReport(BaseModel):
    started_at: str
    finished_at: str
    outcomes: list[ExecuteOutcome] = Field(default_factory=list)
    capped: bool = False  # True when max_runs cut the sweep short

    @property
    def executed(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "executed")

    @property
    def skipped(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "skipped")

    @property
    def throttled(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "throttled")

    @property
    def errored(self) -> int:
        return sum(1 for o in self.outcomes if o.status == "error")

    @property
    def blocked_count(self) -> int:
        return sum(1 for o in self.outcomes if o.blocked)

    def skips_by_reason(self) -> dict[str, int]:
        """Skipped outcomes counted by stable reason code (D5)."""
        counts: dict[str, int] = {}
        for o in self.outcomes:
            if o.status == "skipped":
                code = o.reason_code or "unspecified"
                counts[code] = counts.get(code, 0) + 1
        return counts

    def skip_breakdown(self) -> str:
        """`` [code ×n, …]`` for summary lines, or "" when nothing skipped."""
        counts = self.skips_by_reason()
        if not counts:
            return ""
        return " [" + ", ".join(f"{code} ×{n}" for code, n in sorted(counts.items())) + "]"

    def counts_by_project(self) -> dict[str, dict[str, int]]:
        """Per-project executed/skipped/throttled/error/blocked counts (#423).

        A sweep that covers several projects records its outcomes per
        project here, never as one concatenated total attributed to
        every project at once.
        """
        counts: dict[str, dict[str, int]] = {}
        for o in self.outcomes:
            entry = counts.setdefault(
                o.project,
                {"executed": 0, "skipped": 0, "throttled": 0, "error": 0, "blocked": 0},
            )
            entry[o.status] += 1
            if o.blocked:
                entry["blocked"] += 1
        return counts


def _is_dry_run_decision(d: Decision) -> bool:
    """Decisions seeded by `--dry-run` carry no real plan; never execute them."""
    return "[DRY RUN]" in (d.summary or "")


def _is_dossier_refresh_decision_safe(d: Decision) -> bool:
    # Local import — keeps module-import-time deps shallow.
    try:
        from minions.dossiers.refresh import is_dossier_refresh_decision

        return is_dossier_refresh_decision(d)
    except Exception:  # noqa: BLE001
        return False


def _refine_into_tasks(
    approved: list[Decision],
    task_store: TaskStoreLike | None,
    dry_run: bool,
    outcomes: list[ExecuteOutcome],
) -> list[Decision]:
    """Turn approved plans into tasks before they run (#410).

    ``refine_decision`` was reachable only from a cron the product repo has
    switched off, so a tenant's approved sprint kept its plan and got no
    tasks: the engineer then ran on the whole proposal instead of its items.
    Idempotent (a decision that has tasks is left alone). A decision whose
    refinement fails is reported and not run, rather than run without tasks.
    """
    if task_store is None or dry_run:
        return approved
    from minions.crews.refinement import refine_decision
    from minions.models.decision import DecisionType

    ready: list[Decision] = []
    for decision in approved:
        if decision.type == DecisionType.FEATURE and decision.structured_plan is not None:
            try:
                refine_decision(decision, task_store=task_store)
            except Exception as e:  # noqa: BLE001 — one bad plan must not stop the sweep
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="error",
                        reason=f"could not turn the plan into tasks: {type(e).__name__}: {e}",
                    )
                )
                continue
        ready.append(decision)
    return ready


def format_claims(violations: list[str]) -> str:
    """Claim violations with stable per-run ids (#423): ``[claim-1]``,
    ``[claim-2]``, ... in report order."""
    return "; ".join(f"[claim-{i}] {v}" for i, v in enumerate(violations, start=1))


def blocked_diagnostic(decision: Decision, task: Task | None, result: EngineerResult) -> str:
    """The diagnostic a blocked run's escalation must carry (#423).

    One segment per field, for this run's project only: the claim (id +
    text), the rejected path(s), and the preflight step's command and
    output. A field the run did not record is stated as unavailable
    explicitly — an escalation never refers to "the named claim" (or a
    path, or a step) it does not actually name.
    """
    parts = [
        f"project: {decision.project}",
        f"decision: {decision.id}",
        f"task: {task.title} ({task.id})"
        if task is not None
        else "task: unavailable \u2014 no task was recorded for this run",
        f"reason: {result.skip_reason or 'unavailable \u2014 no reason was recorded'}",
    ]
    claims = getattr(result, "claim_violations", None) or []
    parts.append(
        "claims: " + format_claims(list(claims))
        if claims
        else "claims: unavailable \u2014 no claim violation was recorded for this run"
    )
    rejected = getattr(result, "files_rejected", None) or []
    parts.append(
        "rejected paths: " + ", ".join(rejected)
        if rejected
        else "rejected paths: unavailable \u2014 no rejected path was recorded for this run"
    )
    if getattr(result, "preflight_attempted", False):
        parts.append(
            "preflight step: "
            + (result.preflight_failure_step or "unavailable \u2014 no failing step was recorded")
        )
        parts.append(
            "preflight command: "
            + (
                result.preflight_failure_command
                or "unavailable \u2014 no command was recorded for this step"
            )
        )
        parts.append(
            "preflight output: "
            + (
                result.preflight_failure_tail
                or "unavailable \u2014 no output was captured for this step"
            )
        )
    else:
        parts.append(
            "preflight: unavailable \u2014 preflight did not run for this run "
            "(no step, command, or output recorded)"
        )
    api_violations = getattr(result, "api_violations", None) or []
    if api_violations:
        parts.append("public-API violations: " + "; ".join(api_violations))
    return "; ".join(parts)


MACHINERY_ATTEMPTS = 3
MACHINERY_BLOCKED = "Minions hit a problem on its side; the operator has been told"


def _machinery_failure(
    reason: str,
    *,
    decision: Decision,
    task: Task | None,
    task_run: RunHandle | None,
    task_store: TaskStoreLike | None,
    alert_operator: Callable[[str, str], None] | None,
    decision_store: DecisionStore | None = None,
) -> str:
    """Requeue work our side broke, or alert the operator when retries run out.

    Returns the outcome's reason. Never files a question for the owner.
    """
    attempt = max(
        task_run.run.attempts if task_run is not None else 0,
        _bump_machinery_attempts(decision, task, task_store, decision_store),
    )
    failure = Failure(step="engineer", kind="machinery", summary=reason[:300] or "failed",
                      attempt=max(1, attempt))  # fmt: skip
    if attempt < MACHINERY_ATTEMPTS:
        if task_run is not None:
            task_run.retried(failure)
        if task is not None and task_store is not None:
            with suppress(Exception):
                task_store.update_status(task.id, "queued")
        return f"machinery failure (attempt {attempt} of {MACHINERY_ATTEMPTS}), requeued: {reason}"
    if task_run is not None:
        task_run.fail(failure.step, "machinery", failure.summary)
    if task is not None and task_store is not None:
        with suppress(Exception):
            blocked = task_store.update_status(task.id, "blocked")
            blocked.payload["blocked_reason"] = MACHINERY_BLOCKED
            # #519: the blocker-aging sweep reads this stamp.
            blocked.payload.setdefault("blocked_since", blocked.updated_at.isoformat())
            task_store.save(blocked)
    subject = f"[minions] machinery failure: {decision.project}"
    body = (
        f"The engineer failed {attempt} times on our side for {decision.summary}"
        + (f" ({task.title})" if task is not None else "")
        + f".\n\nproject: {decision.project}\ndecision: {decision.id}\n"
        + (f"run: {task_run.id}\n" if task_run is not None else "")
        + f"\nlast error:\n{reason}\n"
    )
    if alert_operator is None:
        logger.error("%s: %s", subject, reason)
    else:
        try:
            alert_operator(subject, body)
        except Exception:  # noqa: BLE001
            logger.exception("could not alert the operator: %s", subject)
    return f"machinery failure after {attempt} attempts; operator alerted: {reason}"


def _bump_machinery_attempts(
    decision: Decision,
    task: Task | None,
    task_store: TaskStoreLike | None,
    decision_store: DecisionStore | None,
) -> int:
    """Count machinery attempts on the task (or the decision when it has no
    tasks), so retries stop even where no run is recorded. Returns the count
    including this attempt; 1 when nothing can be stored."""
    try:
        if task is not None and task_store is not None:
            current = task_store.get(task.id) or task
            n = int(current.payload.get("machinery_attempts", 0)) + 1
            current.payload["machinery_attempts"] = n
            task_store.save(current)
            return n
        if decision_store is not None:
            persisted = decision_store.get(decision.id)
            if persisted is not None:
                extra = (
                    persisted.__pydantic_extra__ if persisted.__pydantic_extra__ is not None else {}
                )
                n = int(extra.get("machinery_attempts", 0)) + 1
                persisted.__pydantic_extra__ = {**extra, "machinery_attempts": n}
                decision_store.save(persisted)
                return n
    except Exception:  # noqa: BLE001
        logger.warning("could not count machinery attempts for %s", decision.id, exc_info=True)
    return 1


def _guardrail_plan_fingerprint(decision: Decision) -> str:
    """Content key for the plan a guardrail question is asked about.

    Stamped on the question at filing (``filed_snapshot``) and recomputed on
    later blocked passes. One half of the incident key (see
    :func:`_guardrail_incident_key`): it covers exactly the plan's content —
    summary, plan text and the structured plan — so a materially changed
    plan is a different incident, never the same one under a new title.
    """
    import hashlib
    import json

    plan = {
        "summary": decision.summary,
        "diff_or_plan": decision.diff_or_plan,
        "structured_plan": (
            decision.structured_plan.model_dump(mode="json")
            if decision.structured_plan is not None
            else None
        ),
    }
    return hashlib.sha256(json.dumps(plan, sort_keys=True, default=str).encode("utf-8")).hexdigest()


# The diagnostic's field labels (#833 r6). blocked_diagnostic joins its
# fields with "; ", but a field's VALUE can contain "; " too — a claim
# failure's reason embeds the formatted claims, which are themselves
# "; "-joined. Splitting on the bare separator and keeping the first
# "reason:" fragment therefore cut such a reason at its first embedded
# "; ", and two DIFFERENT claim failures whose reasons agree up to that
# point collapsed into one incident (the second block was never asked
# about). Fields are split only where "; " is followed by a known label.
_DIAGNOSTIC_FIELD_LABELS = (
    "rejected paths",
    "preflight step",
    "preflight command",
    "preflight output",
    "public-API violations",
    "project",
    "decision",
    "task",
    "reason",
    "claims",
    "preflight",
)


def _diagnostic_fields(diagnostic: str) -> dict[str, str]:
    """Parse a blocked-run diagnostic into its labelled fields (#833 r6).

    Splits only at ``"; "`` boundaries that start a known field, so a
    value containing ``"; "`` (an embedded claim list, joined API
    violations) stays whole inside its own field.
    """
    import re

    boundary = re.compile(
        r";\s+(?=(?:" + "|".join(re.escape(label) for label in _DIAGNOSTIC_FIELD_LABELS) + r"):)"
    )
    fields: dict[str, str] = {}
    for part in boundary.split(diagnostic):
        for label in _DIAGNOSTIC_FIELD_LABELS:
            prefix = f"{label}:"
            if part.startswith(prefix):
                fields.setdefault(label, part[len(prefix) :].strip())
                break
    return fields


def _stable_cause_text(text: str) -> str:
    """A block cause with its per-run noise removed (#833 r6).

    A preflight skip reason embeds the gate's raw output after a
    ``Gate output:`` marker, and the output carries timings that change
    on every pass (``1 failed, 3 passed in 0.10s``) — keying on the raw
    reason made every pass a brand-new incident, so the follow-up bound
    never bit and the owner was re-asked forever. The raw output is not
    identity: the cause is what failed (the step, the command, the
    verdict line before the marker), so the text is cut at the marker
    and any remaining durations and timestamps are normalized away.
    Distinct failures keep distinct text — a different failing step, a
    different missing claim — and key differently. The output after the
    marker is not discarded wholesale, though: the failing tests it
    names ARE identity, drawn out separately by
    :func:`_failing_test_ids` (#833 r7).
    """
    import re

    text = text.split("Gate output:", 1)[0]
    text = re.sub(
        r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?\b",
        "<time>",
        text,
    )
    text = re.sub(
        r"\b\d+(?:\.\d+)?\s*(?:ms|seconds?|secs?|minutes?|mins?|hours?|hrs?|s)\b",
        "<duration>",
        text,
    )
    return re.sub(r"\s+", " ", text).strip()


def _failing_test_ids(*outputs: str | None) -> list[str]:
    """The failing tests a gate's output names, as stable identities (#833 r7).

    Cutting the cause text at ``Gate output:`` (r6) threw the output
    away entirely, so two blocks from the same step and command whose
    output named DIFFERENT failing tests — ``FAILED
    tests/test_a.py::test_alpha`` vs ``FAILED
    tests/test_b.py::test_beta`` — collapsed into one incident, and an
    answered incident suppressed a materially changed failure. The
    gate's short summary names each failed or errored test as
    ``FAILED <node id> - <one-line summary>`` / ``ERROR <node id> -
    ...``: the verdict and the node id are the identity, the summary
    after them (assertion text, timings) is per-run noise. Sorted and
    de-duplicated, so the order the summary lists the failures in, a
    repeated line, and the run's timings cannot mint a new incident —
    while a different failing test, or a second one joining the first,
    keys differently. Output with no such lines (an unavailable capture,
    a non-test gate) yields nothing, and the caller falls back to the
    step and command.
    """
    import re

    found: set[str] = set()
    for output in outputs:
        if not output:
            continue
        for line in output.splitlines():
            match = re.match(r"(FAILED|ERROR)\s+(.+)", line.strip())
            if match:
                node_id = match.group(2).split(" - ", 1)[0].strip()
                if node_id:
                    found.add(f"{match.group(1)} {node_id}")
    return sorted(found)


def _guardrail_cause_key(reason: str, diagnostic: str | None) -> str:
    """Stable key for WHAT stopped the run — the incident's other half.

    The cause is the run's stated reason plus the rejected paths it was
    stopped on, read from the diagnostic's labelled fields (see
    :func:`_diagnostic_fields`) and normalized by
    :func:`_stable_cause_text`. A different protected path, a different
    failing step, or a different failed claim is a different block and
    keys differently; the same block re-checked an hour later — gate
    timings and all — keys the same (#833 r6: the r5 key split the
    reason at its first embedded ``"; "``, collapsing distinct claim
    failures into one incident, and keyed on raw gate output, so
    timing variance minted a new incident every pass).

    A preflight block also keys on WHAT the gate failed (#833 r7): the
    failing-test identities named in the gate output — carried by the
    diagnostic's ``preflight output`` field and by the reason's own
    ``Gate output:`` section — extracted by :func:`_failing_test_ids`.
    When the output names no failing test (evidence unavailable, or a
    gate with no test summary), the fallback is explicit: the
    diagnostic's preflight step and command stand as their own segment
    (with no diagnostic, the stabilized reason already names them).
    """
    import hashlib
    import re

    fields = _diagnostic_fields(diagnostic) if diagnostic else {}
    effective_reason = fields.get("reason") or reason
    segments = [f"reason: {_stable_cause_text(effective_reason)}"]
    gate_output = effective_reason.split("Gate output:", 1)
    test_ids = _failing_test_ids(
        fields.get("preflight output"),
        gate_output[1] if len(gate_output) > 1 else None,
    )
    if test_ids:
        segments.append("failing tests: " + ", ".join(test_ids))
    else:
        step = fields.get("preflight step")
        command = fields.get("preflight command")
        if step or command:
            segments.append(
                "preflight: "
                + " / ".join(
                    part
                    for part in (
                        re.sub(r"\s+", " ", step).strip() if step else "",
                        re.sub(r"\s+", " ", command).strip() if command else "",
                    )
                    if part
                )
            )
    rejected = fields.get("rejected paths")
    if rejected:
        segments.append(f"rejected paths: {re.sub(r'\s+', ' ', rejected).strip()}")
    joined = "\n".join(segments)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _guardrail_incident_key(
    decision: Decision, fingerprint: str, cause_key: str, task: Task | None = None
) -> str:
    """One guardrail incident = this decision + this plan revision + this
    block cause. Stamped on the question at filing; every later filing
    decision for the decision is made per incident, never per decision
    alone (#833 r2).

    When the blocked work has a task, the task's own durable identity is
    part of the key (#833 r3): two different tasks in one decision stopped
    by the same guardrail for the same stated reason are two incidents —
    keying on the cause alone let task A's answers silently suppress task
    B's first question. The task RECORD id is used, never a run id (runs
    are transient; the task is the order). With no task there is no task
    identity to key on, and the key keeps its legacy aggregate shape, so
    stamps filed before task keying still match.
    """
    import hashlib

    raw = f"{decision.id}|{fingerprint}|{cause_key}"
    if task is not None:
        raw += f"|task:{task.id}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _escalate_blocked_run(
    questions_store: QuestionStoreLike | None,
    decision: Decision,
    task: Task | None,
    reason: str,
    diagnostic: str | None = None,
    *,
    replan_available: bool = False,
) -> None:
    """File one owner question when a guardrail stops a sprint's work (#410).

    A sprint whose task is blocked would otherwise sit at "waiting for review"
    for good. One question per decision, so a second blocked task or the next
    sweep does not pile up copies. Never raises: the run's own record stands.

    Filing is governed per INCIDENT — decision + plan revision + block cause
    + the blocked task's identity when there is one (see
    :func:`_guardrail_incident_key`) — under three rules (#833 r2):

    - While any guardrail question for the decision is live, a blocked pass
      adds its evidence to that question's context and files nothing. The
      dedupe looks at every live status, not just ESCALATED: the question
      sweep promotes a fresh question to ASKED within minutes, and a dedupe
      that only sees ESCALATED goes blind at exactly that point — the
      blocked decision then re-files hourly (the sidspace loop: 18 rows for
      one decision). The context append is the store's atomic
      ``append_context_if_live``: a whole-record save from the listed
      snapshot could revert an owner answer (or a fresh snooze) that landed
      in between, so there is deliberately no save fallback.
    - An ANSWERED question suppresses only its own incident, and only
      bounded: this filer never reads prose answers as a release (applying
      answers is #779's work, not this one's), so after an answer the same
      incident may be asked ONCE more as a follow-up if the block is still
      there, and never again for that incident key. A different incident —
      a materially changed plan, or a different block cause on the same
      plan — is a new incident and is asked; an old answer never silences
      a distinct scope.
    - A question filed before incident stamps existed (legacy) is only a
      one-time dedupe hint: it suppresses a pass whose evidence is exactly
      the evidence already in its context (the production sidspace row).
      A new diagnostic breaks the hint — a matching summary alone proves
      neither an unchanged plan nor an owner resolution.

    The read behind those rules is ONE coherent scoped read of the
    decision's incident records, and the filing itself is conditional
    (#833 r3): the store re-counts the incident atomically at insert and
    files only when nothing was filed since the read, so the bound holds
    even when an owner answer or a competing pass lands mid-flight.

    Delivery-floor D4: while a PO replan is still available for the blocked
    task (``replan_available``), no "Edit the plan so…" question is filed —
    the replan replaces the order instead of making the block the owner's
    homework. Once the replan is spent or has failed, filing resumes.
    """
    if questions_store is None or replan_available:
        return
    from minions.models.question import LIVE_STATUSES, QuestionStatus
    from minions.questions.ask import ask, blocks_decision

    try:
        # ONE coherent scoped read of every incident record for this
        # decision (#833 r3). The old flow read the store once per status;
        # a row that changed status between two reads — the owner answering
        # the follow-up at exactly that moment — appeared in NEITHER list,
        # the incident bound below undercounted, and a third question was
        # minted. One read is one snapshot: every record appears exactly
        # once (deduped by id), in the status it held at the read. Every
        # status is in scope: the bound must see a follow-up that already
        # ran its course (decided/dropped after owner silence), not just
        # live and answered rows, or it would grant another follow-up each
        # time one settles.
        scoped_read = getattr(questions_store, "list_for_decision", None)
        if scoped_read is not None:
            incident_rows = scoped_read(decision.id, "engineer_guardrail")
        else:
            # A store without the scoped read: a single list_all is still
            # one coherent snapshot, unlike the per-status reads.
            incident_rows = [
                q
                for q in questions_store.list_all()
                if q.related_decision_id == decision.id and q.asker_role == "engineer_guardrail"
            ]
        guardrail = list({q.id: q for q in incident_rows}.values())
        note = diagnostic or reason
        live = sorted(
            (q for q in guardrail if q.status in LIVE_STATUSES),
            key=lambda q: q.created_at,
        )
        if live:
            q = live[0]
            # #423: the asked question is frozen once it exists (it is
            # escalated to the owner on creation). A later blocked run may
            # add context, but must not rewrite the question — and the
            # append must be atomic (see the docstring): if the row was
            # answered or settled between the list and here, the append
            # simply does not land and this pass files nothing either; the
            # next pass re-reads and applies the answered rules below.
            append = getattr(questions_store, "append_context_if_live", None)
            if note and append is not None and note not in (q.context or ""):
                append(
                    q.id,
                    note,
                    related_decision_id=decision.id,
                    asker_role="engineer_guardrail",
                )
            return
        fingerprint = _guardrail_plan_fingerprint(decision)
        incident = _guardrail_incident_key(
            decision, fingerprint, _guardrail_cause_key(reason, diagnostic), task
        )

        def _file(*, follow_up: bool) -> None:
            title = f" ({task.title})" if task is not None else ""
            record = ask(
                project=decision.project,
                asker_role="engineer_guardrail",
                asker_agent_id=f"engineer@{decision.project}",
                question=(
                    f"The engineer was stopped on {decision.summary}{title} and opened no PR. "
                    "Edit the plan so the claim holds, or tell the crew to drop it."
                ),
                context=f"Why it stopped: {diagnostic or reason}",
                why=(
                    "A guardrail stopped the engineer before any code changed; "
                    "the sprint's work stays parked until the plan is fixed or dropped."
                ),
                default=(
                    "Nothing in the repository changes and this sprint's blocked work stays "
                    "parked. At the deadline the Product Owner decides how to go on, and "
                    "you're told. Other work goes on."
                ),
                blocks=blocks_decision(decision.id),
                related_decision_id=decision.id,
                escalate="a guardrail blocked the sprint's work",
                authority="owner",
                filed_snapshot={
                    "plan_fingerprint": fingerprint,
                    "incident_key": incident,
                    "task_id": str(task.id) if task is not None else None,
                    "follow_up": follow_up,
                },
            )
            # Conditional filing (#833 r3): the store re-counts the
            # incident's filings atomically at insert time and files only
            # when the count still equals what the coherent read above saw
            # (``same_incident``, resolved at call time — both call sites
            # run after it is computed). A competing filing that landed
            # after the read refuses this one, so the incident's bound
            # (one ask + one follow-up) holds under concurrency, not just
            # in a single-threaded pass. Stores without the conditional
            # write keep the plain save.
            conditional = getattr(questions_store, "file_guardrail_question", None)
            if conditional is not None:
                conditional(record, incident_key=incident, expected_filed=len(same_incident))
            else:
                questions_store.save(record)

        same_incident = [
            q
            for q in guardrail
            if (q.filed_snapshot or {}).get("incident_key") == incident
            # A copy the sweep withdrew as a duplicate of the standing row
            # never asked anything itself; it does not spend the incident's
            # follow-up.
            and not (
                q.status == QuestionStatus.WITHDRAWN
                and "same question as" in (q.withdrawn_reason or "")
            )
        ]
        if same_incident:
            # This incident was already put to the owner. If it was answered
            # and this is its first recurrence, ask once more as a follow-up
            # (the answer's effect is #779's to apply; silence here would
            # claim a resolution this filer cannot prove). If it closed any
            # other way — decided, dropped, withdrawn, or the follow-up
            # already ran — the incident has had its asks; the block itself
            # stays recorded on the run and the task either way.
            if len(same_incident) < 2 and any(
                q.status == QuestionStatus.ANSWERED for q in same_incident
            ):
                _file(follow_up=True)
            return
        for q in guardrail:
            if q.status != QuestionStatus.ANSWERED:
                continue
            stamp = q.filed_snapshot or {}
            if stamp.get("incident_key"):
                continue  # governed by the same-incident rules above
            if stamp.get("plan_fingerprint") not in (None, fingerprint):
                continue  # a stamped plan that has since changed: new incident
            # Legacy row (filed before incident stamps): a one-time dedupe
            # hint only. It covers this pass solely when the evidence is
            # exactly what the owner already saw and answered — the summary
            # still quoted in its text AND this pass's diagnostic already in
            # its context. A different diagnostic is new evidence and asks.
            if (
                decision.summary
                and decision.summary in q.question
                and note
                and note in (q.context or "")
            ):
                return
        _file(follow_up=False)
    except Exception:  # noqa: BLE001 — the block is already recorded on the run
        return


def _settings_cadence_hours(manifest: Manifest | None) -> int | None:
    """The owner's HQ planning cadence for a project (delivery-floor D9),
    read through the saved settings. Any failure — no store, unreadable
    record — returns None, and the window resolver falls back to the
    manifest's cadence, then 168."""
    if manifest is None:
        return None
    try:
        from minions.settings.derive import load_settings, settings_cadence_hours
        from minions.settings.store_factory import make_settings_store

        loaded = load_settings(make_settings_store(), manifest.tenant_id, manifest)
        if loaded.source == "unreadable":
            return None
        return settings_cadence_hours(loaded.settings)
    except Exception:  # noqa: BLE001 - the manifest fallback is the safe read
        return None


def _replan_available_for_blocked(
    *,
    decision: Decision,
    task: Task | None,
    task_store: TaskStoreLike | None,
    decision_store: DecisionStore | None,
    manifest: Manifest | None,
) -> bool:
    """Whether a PO replan can still replace this just-blocked task
    (delivery-floor D4), which suppresses the guardrail owner question.
    Any read failure means not available: the question files as before."""
    if task is None or task_store is None or manifest is None:
        return False
    try:
        from minions.crews.replan import replan_available
        from minions.sprints.window import effective_cadence_hours, sprint_window

        current = task_store.get(task.id) or task
        persisted = decision_store.get(decision.id) if decision_store is not None else None
        sprint = persisted or decision
        window = sprint_window(
            sprint,
            effective_cadence_hours(manifest, settings_override=_settings_cadence_hours(manifest)),
        )
        return replan_available(
            current,
            sprint,
            list(task_store.list_by_decision(decision.id)),
            window_open=window.is_open(),
        )
    except Exception:  # noqa: BLE001 - suppression is best-effort, filing is the fallback
        return False


def _blocking_question_ids(
    questions_store: QuestionStoreLike | None, decision: Decision
) -> list[str]:
    """Ids of still-open questions blocking this decision, if any."""
    if questions_store is None:
        return []
    from minions.models.question import QuestionStatus
    from minions.questions.ask import blocks_decision, blocks_of

    ids: list[str] = []
    try:
        for status in (QuestionStatus.OPEN, QuestionStatus.ASKED, QuestionStatus.ESCALATED):
            for q in questions_store.list_by_status(status):
                if q.related_decision_id == decision.id or blocks_of(q) == blocks_decision(
                    decision.id
                ):
                    ids.append(str(q.id))
    except Exception:  # noqa: BLE001 — the detail is best-effort; the code stands
        return ids
    return ids


def _tasks_skip_detail(
    tasks: list[Task],
    *,
    questions_store: QuestionStoreLike | None,
    decision: Decision,
) -> str:
    """The concrete detail for a task-level skip: each task's state, its
    recorded blocked reason when it has one, and any blocking question."""
    parts: list[str] = []
    for t in tasks:
        segment = f"{t.title}: {t.status}"
        blocked_reason = t.payload.get("blocked_reason") if t.payload else None
        if blocked_reason:
            segment += f" — {blocked_reason}"
        parts.append(segment)
    detail = "; ".join(parts) if parts else "no tasks recorded"
    question_ids = _blocking_question_ids(questions_store, decision)
    if question_ids:
        detail += f"; blocked by question(s): {', '.join(question_ids)}"
    return detail


def _record_dispatch_skip(
    *,
    decision: Decision,
    code: str,
    detail: str,
    tasks: list[Task],
    task_store: TaskStoreLike | None,
    decision_store: DecisionStore | None,
) -> None:
    """Persist a pre-run skip on the record it skipped (D5).

    Some skips fire before any run record exists; kept only on the
    sweep's outcome they would leave HQ with nothing real to show.
    With tasks, the stamp lands on each task record; without, on the
    Decision's extra fields (the machinery-attempts precedent). Never
    raises — the outcome already carries the code.
    """
    from datetime import UTC

    stamp = {"code": code, "reason": detail, "at": datetime.now(tz=UTC).isoformat()}
    try:
        if tasks and task_store is not None:
            for t in tasks:
                current = task_store.get(t.id) or t
                current.payload["last_dispatch_skip"] = stamp
                task_store.save(current)
            return
        if decision_store is not None:
            persisted = decision_store.get(decision.id)
            if persisted is not None:
                extra = (
                    persisted.__pydantic_extra__ if persisted.__pydantic_extra__ is not None else {}
                )
                persisted.__pydantic_extra__ = {**extra, "last_dispatch_skip": stamp}
                decision_store.save(persisted)
    except Exception:  # noqa: BLE001
        logger.warning("could not record dispatch skip for %s", decision.id, exc_info=True)


def _live_pr_terminal_state(github: Any, pr_number: int) -> str | None:
    """``"merged"`` / ``"closed"`` when the PR is finished on GitHub, else None.

    A failed read also returns None: an unreadable PR is not evidence it
    finished, so the caller falls through to the existing execution path
    (whose own machinery-failure handling covers a broken client).
    """
    try:
        pr = github.get_pull_request(pr_number)
    except Exception:  # noqa: BLE001 — a failed read proves nothing
        logger.warning("live PR state check failed for #%s", pr_number, exc_info=True)
        return None
    if getattr(pr, "merged", False):
        return "merged"
    if getattr(pr, "state", None) == "closed":
        return "closed"
    return None


def run_execute_approved(
    *,
    projects_dir: Path,
    store: DecisionStore,
    engineer_runs_store: EngineerRunStore,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    api_key: str | None = None,
    dry_run: bool = True,
    cost_log_path: Path | None = None,
    max_runs: int = 5,
    runner: EngineerRunner | None = None,
    only_expedited: bool = False,
    task_store: TaskStoreLike | None = None,
    memory_store: AgentMemoryStoreLike | None = None,
    dossier_store: DossierStoreLike | None = None,
    projects: list[str] | None = None,
    war_room_store: WarRoomStoreLike | None = None,
    questions_store: QuestionStoreLike | None = None,
    alert_operator: Callable[[str, str], None] | None = None,
    assign_backlog: bool = False,
) -> ExecuteApprovedReport:
    """Iterate approved Decisions and run the engineer crew on each.

    Filters applied (in order):
      1. Skip ``[DRY RUN]`` decisions (no real plan).
      2. Skip decisions that already have an ``EngineerRunRecord`` (already shipped).
      3. Skip non-GitHub-hosted projects (engineer crew is GitHub-only in v0).

    Stops after ``max_runs`` successful executions; remaining decisions stay
    APPROVED and will be picked up on the next sweep.

    ``only_expedited`` restricts the sweep to ``expedited`` Decisions (the
    fast-lane the leadership room uses to jump CTO investigations ahead of
    the 6-hour cron cadence). Off by default; enable via ``--only-expedited``
    on ``cron-execute-approved`` or from an out-of-band ``workflow_dispatch``.

    ``projects`` filters to specific ``load_active_manifests`` dict keys
    (e.g. tenant-scoped ``"<tenant_id>:<project>"`` compound keys) — used by
    the tenant-scoped dispatch so a visitor's approval isn't stuck waiting
    for the founder's own shared cron.

    While a war room is live on a sprint's project (#178 D5) one pass may
    claim several independent P0/P1 tasks of that sprint (see
    ``minions.war_room.fanout``), and its P2 tasks stay parked until it ends.

    ``runner`` defaults to ``run_engineer_crew`` and is injectable for tests.

    Machinery-first (run-records D4): when the engineer crashes or is skipped
    for a machinery reason (an unparsable reply, a provider or GitHub outage),
    the task is requeued and retried, up to ``MACHINERY_ATTEMPTS``. After that
    the platform operator is alerted (``alert_operator``). The project owner
    never gets a question for it.
    """
    from datetime import UTC

    runner = runner or run_engineer_crew
    started = datetime.now(tz=UTC).isoformat()

    manifests = load_active_manifests(projects_dir)
    if projects:
        wanted = {p.lower() for p in projects}
        manifests = {
            name: manifest for name, manifest in manifests.items() if name.lower() in wanted
        }
    # Decision.project stores manifest.name (the plain display name), not
    # this dict's key — which is a compound "tenant_id:project" for tenant
    # manifests (see load_tenant_manifests). Resolve by (tenant_id, name),
    # not name alone — two different tenants can independently pick the same
    # project display name (e.g. both call it "demo"), and a name-only
    # lookup would let one tenant's approved decision execute against the
    # other tenant's manifest/repo.
    manifests_by_key = {(m.tenant_id, m.name): m for m in manifests.values()}
    if assign_backlog and task_store is not None and not dry_run:
        # Beta design rule 5: assignment happens where dispatch happens.
        # Unassigned tasks used to wait for the assign-backlog cron, which
        # does not run on the hosted path, so they never became queued.
        from minions.scheduled.assign_backlog_tasks import run_assign_backlog_tasks

        with suppress(Exception):
            run_assign_backlog_tasks(
                task_store=task_store, projects={m.name for m in manifests.values()}
            )
    approved = store.list_by_status(DecisionStatus.APPROVED)
    if only_expedited:
        approved = [d for d in approved if d.expedited]
    if projects:
        # Scoped dispatch (e.g. tenant-triggered) — only touch decisions
        # whose project resolved into the (already-filtered) manifests above,
        # rather than iterating every other tenant's pending decisions too.
        approved = [d for d in approved if (d.tenant_id, d.project) in manifests_by_key]
    approved.sort(key=_approved_sort_key)

    outcomes: list[ExecuteOutcome] = []
    approved = _refine_into_tasks(approved, task_store, dry_run, outcomes)
    successful = 0
    capped = False

    for decision in approved:
        if successful >= max_runs:
            capped = True
            break

        if _is_dry_run_decision(decision):
            outcomes.append(
                ExecuteOutcome(
                    decision_id=str(decision.id),
                    project=decision.project,
                    status="skipped",
                    reason="dry-run decision (no real plan)",
                    reason_code=DRY_RUN_DECISION,
                )
            )
            continue

        if decision.type == DecisionType.DOSSIER_MERGE:
            # dossier-at-onboarding D5: the PR review sweep merges it.
            detail = "the PR review sweep merges dossier decisions"
            outcomes.append(
                ExecuteOutcome(
                    decision_id=str(decision.id),
                    project=decision.project,
                    status="skipped",
                    reason="dossier merge (the PR review sweep merges it)",
                    reason_code=DOSSIER_MERGE_ELSEWHERE,
                    reason_detail=detail,
                )
            )
            if not dry_run:
                _record_dispatch_skip(
                    decision=decision,
                    code=DOSSIER_MERGE_ELSEWHERE,
                    detail=detail,
                    tasks=[],
                    task_store=task_store,
                    decision_store=store,
                )
            continue

        if decision.project == PLATFORM_PROJECT:
            # Incident fixes for the platform itself run in the worker's
            # incident step (self-healing-ops D6), behind their own test gate.
            detail = "the worker's incident step runs platform incident fixes"
            outcomes.append(
                ExecuteOutcome(
                    decision_id=str(decision.id),
                    project=decision.project,
                    status="skipped",
                    reason="platform incident fix (the worker's incident step runs it)",
                    reason_code=PLATFORM_INCIDENT_ELSEWHERE,
                    reason_detail=detail,
                )
            )
            if not dry_run:
                _record_dispatch_skip(
                    decision=decision,
                    code=PLATFORM_INCIDENT_ELSEWHERE,
                    detail=detail,
                    tasks=[],
                    task_store=task_store,
                    decision_store=store,
                )
            continue

        picks: list[Task | None] = [None]
        has_tasks = False
        if task_store is not None:
            tasks = task_store.list_by_decision(decision.id)
            has_tasks = len(tasks) > 0
            queued = [t for t in tasks if t.status == "queued"]
            wave_gate = (
                _wave_gate(
                    tasks,
                    manifest=manifests_by_key.get((decision.tenant_id, decision.project)),
                    open_github_client=open_github_client,
                    task_store=task_store,
                    dry_run=dry_run,
                )
                if queued and has_waves(tasks)
                else None
            )
            if wave_gate is not None:
                # Launch sprint: one wave at a time, parallel only on disjoint files.
                if not wave_gate.claims:
                    detail = wave_gate.reason or "waiting on the current wave"
                    outcomes.append(
                        ExecuteOutcome(
                            decision_id=str(decision.id),
                            project=decision.project,
                            status="skipped",
                            reason=detail,
                            reason_code=WAVE_GATE_WAITING,
                            reason_detail=detail,
                        )
                    )
                    if not dry_run:
                        _record_dispatch_skip(
                            decision=decision,
                            code=WAVE_GATE_WAITING,
                            detail=detail,
                            tasks=tasks,
                            task_store=task_store,
                            decision_store=store,
                        )
                    continue
                picks = list(wave_gate.claims)
            elif queued:
                # #178 D5: a live war room fans out P0/P1 work and parks P2.
                # Only labelled work looks the war room up.
                room = (
                    live_room_for(decision.project, decision.tenant_id, store=war_room_store)
                    if any(is_labelled(t) for t in queued)
                    else None
                )
                claims, parked = pick_tasks(
                    queued,
                    room,
                    goal=decision.structured_plan.goal if decision.structured_plan else None,
                )
                if not claims:
                    detail = f"{len(parked)} P2 task(s) parked until the war room ends"
                    outcomes.append(
                        ExecuteOutcome(
                            decision_id=str(decision.id),
                            project=decision.project,
                            status="skipped",
                            reason=detail,
                            reason_code=WAR_ROOM_PARKED,
                            reason_detail=detail,
                        )
                    )
                    if not dry_run:
                        _record_dispatch_skip(
                            decision=decision,
                            code=WAR_ROOM_PARKED,
                            detail=detail,
                            tasks=parked,
                            task_store=task_store,
                            decision_store=store,
                        )
                    continue
                picks = list(claims)
            elif has_tasks:
                detail = _tasks_skip_detail(
                    tasks, questions_store=questions_store, decision=decision
                )
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="skipped",
                        reason="refined tasks already claimed or complete",
                        reason_code=TASKS_NOT_QUEUED,
                        reason_detail=detail,
                    )
                )
                if not dry_run:
                    _record_dispatch_skip(
                        decision=decision,
                        code=TASKS_NOT_QUEUED,
                        detail=detail,
                        tasks=tasks,
                        task_store=task_store,
                        decision_store=store,
                    )
                continue

        existing_run = None if has_tasks else engineer_runs_store.get(str(decision.id))
        if existing_run is not None:
            detail = (
                f"existing run for decision {existing_run.decision_id}, "
                f"completed {existing_run.completed_at.isoformat()}"
                + (f", PR {existing_run.pr_url}" if existing_run.pr_url else "")
                + (
                    f", skipped: {existing_run.skip_reason}"
                    if existing_run.skipped and existing_run.skip_reason
                    else ""
                )
            )
            outcomes.append(
                ExecuteOutcome(
                    decision_id=str(decision.id),
                    project=decision.project,
                    status="skipped",
                    reason="engineer run already exists",
                    reason_code=RUN_ALREADY_EXISTS,
                    reason_detail=detail,
                )
            )
            if not dry_run:
                _record_dispatch_skip(
                    decision=decision,
                    code=RUN_ALREADY_EXISTS,
                    detail=detail,
                    tasks=[],
                    task_store=task_store,
                    decision_store=store,
                )
            continue

        manifest = manifests_by_key.get((decision.tenant_id, decision.project))
        if manifest is None:
            outcomes.append(
                ExecuteOutcome(
                    decision_id=str(decision.id),
                    project=decision.project,
                    status="error",
                    reason=f"project {decision.project!r} not found in active manifests",
                )
            )
            continue

        for task in picks:
            if successful >= max_runs:
                capped = True
                break
            # Per-project flow-control: refuse to spend tokens on a fresh
            # engineer run when the project is already at its open-PR cap.
            # Dossier refresh + in-place fix decisions are exempt — they
            # don't open NEW PRs and blocking them would deadlock the queue.
            is_fresh_pr_decision = not (
                (getattr(decision, "model_extra", None) or {}).get("existing_pr_branch")
            )
            if is_fresh_pr_decision and not _is_dossier_refresh_decision_safe(decision):
                open_prs = distinct_open_pr_count(
                    project=decision.project,
                    engineer_runs_store=engineer_runs_store,
                    tenant_id=decision.tenant_id,
                )
                cap = manifests_by_key.get((decision.tenant_id, decision.project))
                if cap is not None:
                    from minions.launch.mode import effective_manifest

                    cap = effective_manifest(cap, store)
                cap_value = cap.flow_control.max_open_prs if cap is not None else 5
                if open_prs >= cap_value:
                    outcomes.append(
                        ExecuteOutcome(
                            decision_id=str(decision.id),
                            project=decision.project,
                            status="throttled",
                            reason=(
                                f"open_pr_cap={cap_value} reached "
                                f"({open_prs} open) — merge or close existing PRs first"
                            ),
                            reason_code=OPEN_PR_CAP,
                            reason_detail=f"{open_prs} open PRs at cap {cap_value}",
                        )
                    )
                    continue

            if manifest.source.kind != "github" or not manifest.source.repo:
                detail = f"project source.kind={manifest.source.kind}" + (
                    "" if manifest.source.repo else ", no repo configured"
                )
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="skipped",
                        reason=f"project source.kind={manifest.source.kind} not supported by engineer crew",
                        reason_code=SOURCE_NOT_GITHUB,
                        reason_detail=detail,
                    )
                )
                if not dry_run:
                    _record_dispatch_skip(
                        decision=decision,
                        code=SOURCE_NOT_GITHUB,
                        detail=detail,
                        tasks=[task] if task is not None else [],
                        task_store=task_store,
                        decision_store=store,
                    )
                continue

            github = open_github_client(manifest)
            if github is None:
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="error",
                        reason="failed to open GitHub client",
                    )
                )
                continue

            # In-place fix mode: pr_followup + pr_review_loop stamp these
            # fields on fix Decisions so the engineer commits onto the
            # original PR's branch instead of opening a new PR. Pydantic
            # extra='allow' preserves them; access via model_extra.
            extra = getattr(decision, "model_extra", None) or {}
            target_branch = extra.get("existing_pr_branch")
            existing_pr_number = extra.get("existing_pr_number")
            retry_attempt = int(extra.get("retry_attempt") or 0)
            is_conflict_resolution = bool(extra.get("conflict_resolution"))
            # First-user test B3: a fix decision answers a review, so the
            # engineer runs in review-response mode (it reads the owner's
            # GitHub review and the crew's verdicts), not CI-retry mode.
            is_review_response = existing_pr_number is not None and (
                decision.proposer_role == "fix_decision"
            )

            # Dossier refreshes ride through the same engineer-crew machinery,
            # but they bypass the LLM entirely — the markdown body was already
            # produced + verified by the discoverer crew. Build the override here.
            output_override: EngineerOutput | None = None
            if is_dossier_refresh_decision(decision):
                if dossier_store is None:
                    outcomes.append(
                        ExecuteOutcome(
                            decision_id=str(decision.id),
                            project=decision.project,
                            status="error",
                            reason="dossier refresh approved but no dossier_store wired in",
                        )
                    )
                    continue
                draft_id = draft_id_from_decision(decision)
                draft = dossier_store.get(draft_id) if draft_id else None
                if draft is None:
                    outcomes.append(
                        ExecuteOutcome(
                            decision_id=str(decision.id),
                            project=decision.project,
                            status="error",
                            reason=f"linked dossier draft {draft_id!r} not found",
                        )
                    )
                    continue
                output_override = build_dossier_engineer_output(draft, manifest)

            task_run = (
                None
                if dry_run
                else task_run_for(
                    engineer_runs_store,
                    tenant_id=manifest.tenant_id,
                    project=manifest.name,
                    decision_id=str(decision.id),
                    task_id=str(task.id) if task is not None else None,
                    title=(f"Sprint task: {task.title}" if task is not None else decision.summary)[
                        :200
                    ],
                )
            )
            dead_pr_state: str | None = None
            result: EngineerResult | None = None
            try:
                if task is not None and not dry_run:
                    task_store.update_status(task.id, "in_progress")  # type: ignore[union-attr]
                with github, activate(task_run) if task_run is not None else nullcontext():
                    if existing_pr_number is not None and not dry_run:
                        # Zombie guard: filing checked only the stored
                        # record's pr_state; the PR may have merged or
                        # closed while this in-place decision queued.
                        # Re-read its live state — a finished PR makes
                        # the repair moot. A failed read returns None
                        # and execution proceeds exactly as before.
                        dead_pr_state = _live_pr_terminal_state(github, existing_pr_number)
                    if dead_pr_state is None:
                        result = runner(
                            decision,
                            manifest,
                            github=github,
                            dry_run=dry_run,
                            api_key=api_key,
                            cost_log_path=cost_log_path,
                            task=task,
                            target_branch=target_branch,
                            existing_pr_number=existing_pr_number,
                            retry_attempt=retry_attempt,
                            is_conflict_resolution=is_conflict_resolution,
                            is_review_response=is_review_response,
                            output_override=output_override,
                        )
            except BudgetBreachError as e:
                if task_run is not None:
                    task_run.wait("external", f"Over budget: {e}"[:200])
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="throttled",
                        reason=str(e),
                    )
                )
                continue
            except Exception as e:  # noqa: BLE001 — surface every failure in the report
                why = f"{type(e).__name__}: {e}"
                if not dry_run:
                    why = _machinery_failure(
                        why, decision=decision, task=task, task_run=task_run,
                        task_store=task_store, alert_operator=alert_operator,
                        decision_store=store,
                    )  # fmt: skip
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="error",
                        reason=why,
                    )
                )
                continue

            if dead_pr_state is not None:
                # The PR finished while this repair queued: skip execution
                # and close the decision/run out terminally with the reason
                # recorded. No engineer run is saved, so this never counts
                # as a repair attempt (followup_attempts untouched).
                reason = (
                    f"PR #{existing_pr_number} is {dead_pr_state} on GitHub; "
                    "the in-place repair is moot and was not run"
                )
                if task_run is not None:
                    task_run.fail("engineer", "work", reason[:300])
                _record_dispatch_skip(
                    decision=decision,
                    code=PR_ALREADY_CLOSED,
                    detail=reason,
                    tasks=[task] if task is not None else [],
                    task_store=task_store,
                    decision_store=store,
                )
                if task is not None and task_store is not None:
                    with suppress(Exception):
                        blocked = task_store.update_status(task.id, "blocked")  # type: ignore[union-attr]
                        blocked.payload["blocked_reason"] = reason
                        blocked.payload.setdefault("blocked_since", blocked.updated_at.isoformat())
                        task_store.save(blocked)  # type: ignore[union-attr]
                persisted = store.get(decision.id)
                if persisted is not None:
                    persisted.status = DecisionStatus.EXECUTED
                    with suppress(Exception):
                        store.save(persisted)
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="skipped",
                        reason=reason,
                        reason_code=PR_ALREADY_CLOSED,
                        reason_detail=reason,
                    )
                )
                continue

            assert result is not None  # a dead PR continued above
            if result.skipped and existing_pr_number is not None and not dry_run:
                # An in-place repair the engineer held back (its checks were
                # red on the PR head, the branch moved, ...): nothing was
                # pushed. Close this attempt so the repair loop can try again
                # under its attempt cap, or escalate at the cap. Left
                # APPROVED, the PR's trigger would read "repair is queued"
                # forever and nothing would move.
                from minions.scheduled.fix_decision import note_repair_held

                with suppress(Exception):
                    held_run = engineer_runs_store.save(
                        result,
                        project=manifest.name,
                        tenant_id=manifest.tenant_id,
                        repo=manifest.source.repo,
                    )
                    note_repair_held(
                        engineer_runs_store, repair=held_run, pr_number=existing_pr_number
                    )
                persisted = store.get(decision.id)
                if persisted is not None:
                    persisted.status = DecisionStatus.EXECUTED
                    with suppress(Exception):
                        store.save(persisted)
                if task_run is not None:
                    task_run.fail(
                        "engineer",
                        "work",
                        (result.skip_reason or "repair held back")[:300],
                    )
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="skipped",
                        reason=result.skip_reason or "repair held back; nothing pushed",
                        reason_code=classify_engineer_skip(result),
                        reason_detail=result.skip_reason,
                    )
                )
                continue

            if result.skipped:
                reason = result.skip_reason or "engineer crew skipped"
                guardrail = bool(result.claim_violations or result.api_violations)
                kind = "policy" if guardrail else skip_failure_kind(reason)
                if kind == "machinery" and not dry_run:
                    # Our side broke, not the plan: retry it, never ask the owner.
                    outcomes.append(
                        ExecuteOutcome(
                            decision_id=str(decision.id),
                            project=decision.project,
                            status="error",
                            reason=_machinery_failure(
                                reason,
                                decision=decision,
                                task=task,
                                task_run=task_run,
                                task_store=task_store,
                                alert_operator=alert_operator,
                                decision_store=store,
                            ),  # fmt: skip
                        )
                    )
                    continue
                if task_run is not None:
                    task_run.fail("engineer", kind, reason[:300])
                if task is not None and not dry_run:
                    with suppress(Exception):
                        blocked = task_store.update_status(task.id, "blocked")  # type: ignore[union-attr]
                        # The sprint-close summary quotes this, so a slipped item
                        # says why instead of going quiet.
                        blocked.payload["blocked_reason"] = (
                            result.skip_reason or "engineer crew skipped"
                        )
                        # #519: the blocker-aging sweep reads this stamp.
                        blocked.payload.setdefault("blocked_since", blocked.updated_at.isoformat())
                        task_store.save(blocked)  # type: ignore[union-attr]
                if (result.claim_violations or result.api_violations) and not dry_run:
                    # #290/#427: guardrail blocks. Keep the run, with its reason, so
                    # the next sweep doesn't pay for the same block again;
                    # the owner re-plans or answers instead.
                    with suppress(Exception):
                        engineer_runs_store.save(
                            result,
                            project=manifest.name,
                            tenant_id=manifest.tenant_id,
                            repo=manifest.source.repo,
                        )
                diagnostic = blocked_diagnostic(decision, task, result)
                if not dry_run:
                    _escalate_blocked_run(
                        questions_store,
                        decision,
                        task,
                        result.skip_reason or "engineer crew skipped",
                        diagnostic=diagnostic,
                        replan_available=_replan_available_for_blocked(
                            decision=decision,
                            task=task,
                            task_store=task_store,
                            decision_store=store,
                            manifest=manifest,
                        ),
                    )
                outcomes.append(
                    ExecuteOutcome(
                        decision_id=str(decision.id),
                        project=decision.project,
                        status="skipped",
                        reason=result.skip_reason or "engineer crew skipped",
                        reason_code=classify_engineer_skip(result),
                        reason_detail=diagnostic,
                        blocked=True,
                        diagnostic=diagnostic,
                    )
                )
                continue

            # Persist the engineer run + mark Decision EXECUTED. Mirror `minions
            # implement` so dashboard + sync paths see the same state. Dry-run
            # diagnostics must stay read-only; otherwise a diagnostic sweep can
            # create an engineer_runs row that prevents the real sweep from
            # picking the Decision up later.
            if not dry_run:
                saved_run = None
                with suppress(Exception):
                    saved_run = engineer_runs_store.save(
                        result,
                        project=manifest.name,
                        tenant_id=manifest.tenant_id,
                        repo=manifest.source.repo,
                    )
                if saved_run is not None and existing_pr_number is not None:
                    # An in-place repair is a commit on the original PR, not
                    # a second PR: tie the rows and re-open the original for
                    # review at its new head (first-user test B3).
                    from minions.scheduled.fix_decision import mark_in_place_repair

                    repaired_original = None
                    with suppress(Exception):
                        repaired_original = mark_in_place_repair(
                            engineer_runs_store, repair=saved_run
                        )
                    if repaired_original is not None and task_run is not None:
                        # The repair succeeded and its row was stripped of
                        # the PR, so nothing downstream will ever move this
                        # run again: close it here, like every other
                        # outcome closes its run. (The mirror also maps a
                        # stripped repair row to succeeded; this covers the
                        # mark being suppressed or failing partway.)
                        with suppress(Exception):
                            task_run.succeed()

                if task is not None:
                    with suppress(Exception):
                        task_store.update_status(  # type: ignore[union-attr]
                            task.id,
                            "review",
                            pr_url=result.pr_url,
                            pr_number=result.pr_number,
                        )
                    if memory_store is not None:
                        with suppress(Exception):
                            _record_task_memory(memory_store, task, decision, result)

                persisted = store.get(decision.id)
                if persisted is not None:
                    persisted.pr_url = result.pr_url
                    if not has_tasks or _all_tasks_claimed(task_store, decision.id):  # type: ignore[arg-type]
                        persisted.status = DecisionStatus.EXECUTED
                    store.save(persisted)

                # Dossier-specific: flip the linked draft to pr_open so
                # ``minions dossier show`` reflects the in-flight PR.
                if is_dossier_refresh_decision(decision) and dossier_store is not None:
                    draft_id = draft_id_from_decision(decision)
                    if draft_id:
                        linked = dossier_store.get(draft_id)
                        if linked is not None:
                            from minions.models.dossier import DossierStatus

                            linked.status = DossierStatus.PR_OPEN
                            linked.pr_url = result.pr_url
                            linked.pr_number = result.pr_number
                            with suppress(Exception):
                                dossier_store.save(linked)

                # Best-effort relay back into the spokesperson thread. Only fires
                # for Decisions whose raw payload has spike_source +
                # thread_id (set by the TS-side createSpikeDecision). Never
                # raises — relay failure must not block the EXECUTED transition.
                with suppress(Exception):
                    from minions.spokesperson.interview_relay import relay_spike_answer

                    relay_spike_answer(
                        decision_id=str(decision.id),
                        project=manifest.name,
                        engineer_result=result,
                    )

            outcomes.append(
                ExecuteOutcome(
                    decision_id=str(decision.id),
                    project=decision.project,
                    status="executed",
                    pr_url=result.pr_url,
                )
            )
            successful += 1

    if not dry_run:
        _watch_launch_budgets(store, manifests_by_key)

    if not dry_run and task_store is not None:
        with suppress(Exception):
            _close_launch_sprints(
                store=store,
                task_store=task_store,
                manifests_by_key=manifests_by_key,
                open_github_client=open_github_client,
            )
        with suppress(Exception):
            _audit_sprints(
                store=store,
                task_store=task_store,
                engineer_runs_store=engineer_runs_store,
                manifests_by_key=manifests_by_key,
                open_github_client=open_github_client,
            )
        with suppress(Exception):
            _compute_kpis(
                engineer_runs_store=engineer_runs_store,
                manifests_by_key=manifests_by_key,
                open_github_client=open_github_client,
            )
        with suppress(Exception):
            _pe_suggestions(
                engineer_runs_store=engineer_runs_store,
                manifests_by_key=manifests_by_key,
                open_github_client=open_github_client,
            )

    return ExecuteApprovedReport(
        started_at=started,
        finished_at=datetime.now(tz=UTC).isoformat(),
        outcomes=outcomes,
        capped=capped,
    )


def _merged_lookup(
    manifest: Manifest | None,
    open_github_client: Callable[[Manifest], GitHubClient | None],
) -> tuple[Callable[[Task], bool | None], Callable[[], None]]:
    """``(merged, close)``: asks GitHub whether a task's PR merged, opening the
    client only on first use. A failed lookup is None ("unknown"), so nothing
    starts or closes on a guess."""
    client: list[GitHubClient | None] = []

    def merged(task: Task) -> bool | None:
        if manifest is None or task.pr_number is None:
            return None
        try:
            if not client:
                client.append(open_github_client(manifest))
            gh = client[0]
            return None if gh is None else bool(gh.get_pull_request(task.pr_number).merged)
        except Exception:  # noqa: BLE001
            return None

    def close() -> None:
        if client and client[0] is not None:
            with suppress(Exception):
                client[0].close()

    return merged, close


def _wave_gate(
    tasks: list[Task],
    *,
    manifest: Manifest | None,
    open_github_client: Callable[[Manifest], GitHubClient | None],
    task_store: TaskStoreLike,
    dry_run: bool,
) -> WaveGate | None:
    """The wave gate for one sprint. Tasks whose PR merged are recorded as done,
    which is what releases the next wave on later sweeps too."""
    merged, close = _merged_lookup(manifest, open_github_client)
    try:
        gate = wave_gate_for(tasks, merged=merged)
    finally:
        close()
    if gate is not None and not dry_run:
        for t in gate.merged_now:
            with suppress(Exception):
                task_store.update_status(t.id, "done")
    return gate


def _watch_launch_budgets(
    store: DecisionStore, manifests_by_key: dict[tuple[str | None, str], Manifest]
) -> None:
    """Write the launch budget events that are due. Never raises."""
    from minions.launch.budget_watch import watch
    from minions.launch.mode import eligible, launch_flag_on

    if not launch_flag_on():
        return
    launch = [m for m in manifests_by_key.values() if eligible(m)]
    if not launch:
        return
    try:
        decisions = store.list_all()
    except Exception:  # noqa: BLE001
        return
    for m in launch:
        with suppress(Exception):
            watch(m, decisions=decisions)
    with suppress(Exception):
        from minions.launch.operator_cap import announce, status

        announce(status())


def _ledger_reader(d: Decision) -> Callable[[], list[Any]]:
    def read() -> list[Any]:
        from minions import activity

        return activity.read_events(
            ["autonomous_action", "launch_sprint_closed"],
            project=d.project,
            tenant_id=d.tenant_id,
        )

    return read


def _close_launch_sprints(
    *,
    store: DecisionStore,
    task_store: TaskStoreLike,
    manifests_by_key: dict[tuple[str | None, str], Manifest],
    open_github_client: Callable[[Manifest], GitHubClient | None],
) -> int:
    """Write the sprint-close summary for launch sprints that have ended.

    Only launch-eligible projects, only their launch-window sprints, and only
    while the launch flag is on. Never raises: a failed summary must not fail
    the sweep.
    """
    from minions.launch.close import close_if_done
    from minions.launch.mode import LAUNCH_SPRINTS, launch_flag_on
    from minions.sprints.window import effective_cadence_hours, sprint_window

    if not launch_flag_on():
        return 0
    written = 0

    try:
        candidates = store.list_by_status(DecisionStatus.EXECUTED)
    except Exception:  # noqa: BLE001
        return 0
    for d in candidates:
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        if (
            manifest is None
            or manifest.launch_eligible is not True
            or not isinstance(d.sprint_number, int)
            or d.sprint_number > LAUNCH_SPRINTS + 1
        ):
            continue
        merged, close = _merged_lookup(manifest, open_github_client)
        try:
            tasks = task_store.list_by_decision(d.id)
            window = sprint_window(
                d,
                effective_cadence_hours(
                    manifest, settings_override=_settings_cadence_hours(manifest)
                ),
            )
            payload = close_if_done(
                d,
                tasks,
                merged,
                extended=manifest.launch_extended,
                window_open=window.is_open(),
                read=_ledger_reader(d),
            )
            for t in tasks:
                if payload is not None and t.status == "review" and merged(t) is True:
                    task_store.update_status(t.id, "done")
        except Exception:  # noqa: BLE001
            continue
        finally:
            close()
        if payload is not None:
            written += 1
    return written


def _audit_sprints(
    *,
    store: DecisionStore,
    task_store: TaskStoreLike,
    engineer_runs_store: EngineerRunStore,
    manifests_by_key: dict[tuple[str | None, str], Manifest],
    open_github_client: Callable[[Manifest], GitHubClient | None],
) -> int:
    """Audit sprints that have closed (openspec sprint-audit). Never raises."""
    from minions.sprint_audit.close import audit_closed_sprints
    from minions.sprint_audit.store_factory import make_sprint_audit_store
    from minions.sprints.window import SprintWindow, effective_cadence_hours, sprint_window

    clients: dict[tuple[str | None, str], GitHubClient | None] = {}

    def github_for(d: Decision) -> GitHubClient | None:
        key = (d.tenant_id, d.project)
        if key not in clients:
            manifest = manifests_by_key.get(key)
            clients[key] = open_github_client(manifest) if manifest is not None else None
        return clients[key]

    def tasks_for(d: Decision) -> list[Task]:
        return list(task_store.list_by_decision(d.id))

    def decision_pr(d: Decision) -> int | None:
        run = engineer_runs_store.get(str(d.id))
        return run.pr_number if run is not None else None

    def kpi_values_for(d: Decision) -> list[Any]:
        # delivery-floor-owner-feedback D7: the close report records each
        # shipped order's KPI at window start vs latest. All values (from
        # the epoch) so the start lookup can find the last day <= start.
        from datetime import date as _date

        from minions.kpis.store_factory import make_kpi_store
        from minions.runs.api import resolve_tenant

        tenant = resolve_tenant(d.tenant_id)
        if tenant is None:
            return []
        return list(make_kpi_store().values_since(tenant, d.project, _date(1970, 1, 1)))

    def window_for(d: Decision) -> SprintWindow | None:
        from minions.sprint_audit.close_pass import frozen_window

        frozen = frozen_window(d)
        if frozen is not None:
            return frozen
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        if manifest is None:
            return None
        return sprint_window(
            d,
            effective_cadence_hours(manifest, settings_override=_settings_cadence_hours(manifest)),
        )

    # Single writer (clean-sprint-unblock D-D2): the close sections below
    # run only for sprints whose ONE close claim this sweep acquires;
    # a sprint whose claim is held (by the dedicated close pass or
    # another sweep) is skipped VISIBLY, never written concurrently.
    from datetime import UTC as _UTC
    from datetime import datetime as _datetime

    from minions.scheduled.sprint_close import FilteredStore, make_close_stores

    _receipts, _claims, _terminal = make_close_stores()
    _holder = f"execute_approved:{__import__('os').getpid()}"
    _now = _datetime.now(tz=_UTC)
    claimed: list[Decision] = []
    held_claims: list[Any] = []
    for _d in store.list_all():
        if not isinstance(_d.sprint_number, int) or _d.status not in (
            DecisionStatus.APPROVED,
            DecisionStatus.EXECUTED,
        ):
            claimed.append(_d)  # not a close candidate; the stages ignore it
            continue
        _w = window_for(_d)
        _claim = _claims.acquire(
            tenant_id=_d.tenant_id or "",
            project=_d.project,
            decision_id=str(_d.id),
            window_start=_w.start if _w is not None else _d.created_at,
            holder=_holder,
            now=_now,
        )
        if _claim is None:
            logger.warning(
                "close claim held for sprint %s (%s); execute_approved close sections skip it",
                _d.sprint_number,
                _d.id,
            )
            continue
        _claims.mark_touched(_claim)
        held_claims.append(_claim)
        claimed.append(_d)
    close_store = FilteredStore(store, claimed)

    try:
        audit_store = make_sprint_audit_store()
        count = len(
            audit_closed_sprints(
                decisions=claimed,
                tasks_for=tasks_for,
                github_for=github_for,
                audit_store=audit_store,
                decision_store=store,
                decision_pr=decision_pr,
                kpi_values_for=kpi_values_for,
                window_for=window_for,
            )
        )
        with suppress(Exception):
            _evaluate_sprint_floors(
                store=close_store,
                task_store=task_store,
                engineer_runs_store=engineer_runs_store,
                manifests_by_key=manifests_by_key,
                github_for=github_for,
                tasks_for=tasks_for,
                window_for=window_for,
                audit_store=audit_store,
            )
        with suppress(Exception):
            _replan_blocked_orders(
                store=close_store,
                task_store=task_store,
                manifests_by_key=manifests_by_key,
                github_for=github_for,
                tasks_for=tasks_for,
                window_for=window_for,
            )
        with suppress(Exception):
            _steer_in_window_sprints(
                store=close_store,
                task_store=task_store,
                manifests_by_key=manifests_by_key,
                github_for=github_for,
                tasks_for=tasks_for,
                window_for=window_for,
                audit_store=audit_store,
            )
        with suppress(Exception):
            _learn_from_closed_sprints(
                store=close_store,
                task_store=task_store,
                audit_store=audit_store,
                engineer_runs_store=engineer_runs_store,
            )
        with suppress(Exception):
            _evaluate_sprint_leads(
                store=close_store,
                task_store=task_store,
                tasks_for=tasks_for,
                audit_store=audit_store,
                engineer_runs_store=engineer_runs_store,
            )
        return count
    finally:
        for _claim in held_claims:
            with suppress(Exception):
                _claims.release(_claim)
        for c in clients.values():
            if c is not None:
                with suppress(Exception):
                    c.close()


def _evaluate_sprint_floors(
    *,
    store: DecisionStore,
    task_store: TaskStoreLike,
    engineer_runs_store: EngineerRunStore,
    manifests_by_key: dict[tuple[str | None, str], Manifest],
    github_for: Callable[[Decision], Any],
    tasks_for: Callable[[Decision], list[Task]],
    window_for: Callable[[Decision], Any],
    audit_store: Any,
) -> int:
    """Evaluate the delivery floor for closing and in-window sprints
    (delivery-floor D2/D3). Never raises: a floor failure must not fail
    the sweep. Returns how many sprints were evaluated."""
    from pathlib import Path

    from minions import activity
    from minions.questions import make_question_store
    from minions.runs.api import resolve_tenant
    from minions.settings.derive import load_settings
    from minions.settings.model import consent_state
    from minions.settings.store_factory import make_settings_store
    from minions.sprint_audit.floor import evaluate_floors, verdict_from_ledger

    questions_store = make_question_store(
        Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
    )
    questions = questions_store.list_all()
    settings_store = make_settings_store()
    runs_by_task = {
        r.task_id: r for r in engineer_runs_store.list_all() if getattr(r, "task_id", None)
    }
    ledger = activity.read_events(["autonomous_action"])
    # Prior floor records, oldest first (read_events order): the floor
    # sweep dedupes each sprint against its LATEST record and sequences
    # new record ids by the count of prior ones.
    floor_records = activity.read_events(["sprint_floor"])

    def floor_history(decision_id: object) -> list[Any]:
        return [e for e in floor_records if e.decision_id == str(decision_id)]

    def verdict_for(d: Decision, pr_number: int, head_sha: str | None) -> Any:
        entries = [
            e
            for e in ledger
            if e.project == d.project and (d.tenant_id is None or e.tenant_id == d.tenant_id)
        ]
        return verdict_from_ledger(entries, pr_number, head_sha)

    def crew_merging_for(d: Decision) -> bool | None:
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        if manifest is None:
            return None
        try:
            loaded = load_settings(settings_store, d.tenant_id, manifest)
        except Exception:  # noqa: BLE001 - unreadable settings never permit
            return None
        if loaded.source != "saved":
            return False
        perms = loaded.settings.permissions
        return perms.merge != "owner_only" and consent_state(perms.consent) == "active"

    def is_closed(d: Decision, _tasks: Any) -> bool:
        tenant = resolve_tenant(d.tenant_id)
        return tenant is not None and audit_store.for_decision(tenant, str(d.id)) is not None

    from minions.scheduled.sprint_close import make_close_stores

    _t_terminal = make_close_stores()[2]
    results = evaluate_floors(
        has_terminal_receipt=lambda d: (
            _t_terminal.terminal_for(
                tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
            )
            is not None
        ),
        decisions=store.list_all(),
        # The close pass hands a one-sprint store proxy; the first sprint
        # is still counted across the project's whole history.
        first_sprint_from=getattr(store, "all_decisions", store.list_all)(),
        tasks_for=tasks_for,
        github_for=github_for,
        questions=questions,
        save_question=questions_store.save,
        run_for=lambda t: runs_by_task.get(str(t.id)),
        verdict_for=verdict_for,
        crew_merging_for=crew_merging_for,
        is_closed=is_closed,
        window_for=window_for,
        floor_history=floor_history,
        record=activity.append,
    )
    return len(results)


def _evaluate_sprint_leads(
    *,
    store: DecisionStore,
    task_store: TaskStoreLike,
    tasks_for: Callable[[Decision], list[Task]],
    audit_store: Any,
    engineer_runs_store: Any = None,
) -> int:
    """Write the crew-lead record for the sprints the floor sweep just
    visited (crew-lead-loop task 1, D1). Runs after the floor, replan
    and learning passes so the record assembles from their records:
    status copied from the sprint's latest ``sprint_floor`` record,
    decisions from the tasks/questions (plus any decision entries the
    replan path emitted this sweep), KPI deltas from the close audit,
    learning facts from the sprint-close learning rows. Never raises.
    Returns how many sprints were evaluated."""
    from pathlib import Path

    from minions import activity
    from minions.learning.sprint_close import SOURCE_TYPE as LEARNING_SOURCE
    from minions.learning.store_factory import make_agent_learning_store
    from minions.questions import make_question_store
    from minions.runs.api import resolve_tenant
    from minions.sprint_audit.lead import evaluate_leads, floor_result_from_entry

    questions_store = make_question_store(
        Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
    )
    questions = questions_store.list_all()
    floor_records = activity.read_events(["sprint_floor"])
    lead_records = activity.read_events(["sprint_lead"])
    try:
        learning_rows = make_agent_learning_store(
            Path(__file__).resolve().parents[3] / "data" / "local" / "agent_learning.json"
        ).list_all()
    except Exception:  # noqa: BLE001 - learning rows are a read, never a blocker
        learning_rows = []

    def floor_for(d: Decision) -> Any:
        entries = [e for e in floor_records if e.decision_id == str(d.id)]
        return floor_result_from_entry(entries[-1]) if entries else None

    def lead_history(decision_id: object) -> list[Any]:
        return [e for e in lead_records if e.decision_id == str(decision_id)]

    def is_closed(d: Decision, _tasks: Any) -> bool:
        tenant = resolve_tenant(d.tenant_id)
        return tenant is not None and audit_store.for_decision(tenant, str(d.id)) is not None

    def kpi_deltas_for(d: Decision) -> list[Any]:
        tenant = resolve_tenant(d.tenant_id)
        if tenant is None:
            return []
        audit = audit_store.for_decision(tenant, str(d.id))
        return list(audit.kpi_changes) if audit is not None else []

    def learning_facts_for(_d: Decision, tasks: list[Task]) -> list[str]:
        ids = {str(t.id) for t in tasks}
        return [
            r.fact for r in learning_rows if r.source_type == LEARNING_SOURCE and r.source_id in ids
        ]

    results = evaluate_leads(
        decisions=store.list_all(),
        tasks_for=tasks_for,
        floor_for=floor_for,
        questions=questions,
        is_closed=is_closed,
        lead_history=lead_history,
        kpi_deltas_for=kpi_deltas_for,
        learning_facts_for=learning_facts_for,
        record=activity.append,
        runs=_list_runs(engineer_runs_store),
    )
    return len(results)


def _list_runs(engineer_runs_store: Any) -> list[Any]:
    """The run records a lead's ruling entries complete from; none when
    the store is absent or unreadable (the entries then say nothing of
    the apply outcome, as before)."""
    if engineer_runs_store is None:
        return []
    try:
        return list(engineer_runs_store.list_all())
    except Exception:  # noqa: BLE001 - a read, never a blocker
        logger.warning("could not read engineer runs for the lead record", exc_info=True)
        return []


def _replan_blocked_orders(
    *,
    store: DecisionStore,
    task_store: TaskStoreLike,
    manifests_by_key: dict[tuple[str | None, str], Manifest],
    github_for: Callable[[Decision], Any],
    tasks_for: Callable[[Decision], list[Task]],
    window_for: Callable[[Decision], Any],
) -> int:
    """Replan blocked orders in in-window sprints (delivery-floor D4).

    The sweep-side pass that sees blocked transitions: the engineer runs
    above (and the machinery path) set tasks to ``blocked``; this pass,
    in the same post-sweep position as the floor evaluation, replaces
    each blocked order the PO can still replan. The gate facts are the
    planning crew's own: the project profile built from the repo, the
    default branch's symbol surface, ``#N`` states and file contents —
    the same lookups ``weekly_planning`` hands ``grounding_violations``.
    Never raises: a replan failure must not fail the sweep. Returns how
    many blocked tasks were considered."""
    from minions import activity
    from minions.crews.plan_grounding import PlanFacts
    from minions.crews.refinement import create_task_for_item
    from minions.crews.replan import evaluate_replans
    from minions.onboarding import build_profile
    from minions.scheduled.weekly_planning import _file_lookup, _ref_lookup, _symbol_lookup
    from minions.sprint_audit.lead import append_decision_entry

    # The replan path emits its decisions onto the sprint's lead record
    # (crew-lead-loop D18); the history is read once and kept current
    # in-memory so a second replan in the same sweep dedupes.
    lead_records = activity.read_events(["sprint_lead"])

    def record_decision_for(d: Decision) -> Any:
        def record(decision_event: Any) -> Any:
            entry = append_decision_entry(
                record=activity.append,
                history=[e for e in lead_records if e.decision_id == str(d.id)],
                tenant_id=d.tenant_id,
                project=d.project,
                decision_id=d.id,
                sprint_number=d.sprint_number,
                decision_event=decision_event,
            )
            if entry is not None:
                lead_records.append(entry)
            return entry

        return record

    def profile_for(d: Decision) -> Any:
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        if manifest is None:
            return None
        return build_profile(manifest, github_client=github_for(d))

    def branch_for(d: Decision) -> str:
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        return manifest.source.default_branch if manifest is not None else "main"

    outcomes = evaluate_replans(
        decisions=store.list_all(),
        tasks_for=tasks_for,
        window_for=window_for,
        profile_for=profile_for,
        symbol_lookup_for=lambda d: _symbol_lookup(github_for(d), branch_for(d)),
        ref_lookup_for=lambda d: _ref_lookup(github_for(d)),
        facts_for=lambda d: PlanFacts(read_file=_file_lookup(github_for(d), branch_for(d))),
        create_task=lambda d, item, category: create_task_for_item(
            d, item=item, category=category, task_store=task_store
        ),
        save_task=task_store.save,
        save_decision=store.save,
        record_decision_for=record_decision_for,
    )
    return len(outcomes)


def _steer_in_window_sprints(
    *,
    store: DecisionStore,
    task_store: TaskStoreLike,
    manifests_by_key: dict[tuple[str | None, str], Manifest],
    github_for: Callable[[Decision], Any],
    tasks_for: Callable[[Decision], list[Task]],
    window_for: Callable[[Decision], Any],
    audit_store: Any,
) -> int:
    """Steer in-window sprints trending below floor (crew-lead-loop
    task 3, D3). Runs after the floor and replan passes: the floor
    result is read from the sprint's latest ``sprint_floor`` record,
    blocked orders have had their replan chance, and the lead pass
    after this one absorbs the steering decisions into the sprint's
    lead record. Candidates are drawn deterministically from the
    project's owner goals (the saved settings' intent: standing
    targets and later-sprint goals) and its backlog (the profile's
    open issues — the same sources the planner draws from); the gate
    facts are the planning crew's own lookups, as in the replan pass.
    Never raises: a steering failure must not fail the sweep. Returns
    how many sprints the trigger fired on."""
    import re

    from minions import activity
    from minions.crews.plan_grounding import PlanFacts
    from minions.crews.refinement import create_task_for_item
    from minions.models.sprint_plan import PlanItem
    from minions.onboarding import build_profile
    from minions.runs.api import resolve_tenant
    from minions.scheduled.weekly_planning import _file_lookup, _ref_lookup, _symbol_lookup
    from minions.settings.derive import load_settings
    from minions.settings.store_factory import make_settings_store
    from minions.sprint_audit.lead import append_decision_entry, floor_result_from_entry
    from minions.sprint_audit.steering import SteeringCandidate, evaluate_steering

    floor_records = activity.read_events(["sprint_floor"])
    lead_records = activity.read_events(["sprint_lead"])
    settings_store = make_settings_store()
    profiles: dict[tuple[str | None, str], Any] = {}

    def profile_for(d: Decision) -> Any:
        key = (d.tenant_id, d.project)
        if key not in profiles:
            manifest = manifests_by_key.get(key)
            profiles[key] = (
                build_profile(manifest, github_client=github_for(d))
                if manifest is not None
                else None
            )
        return profiles[key]

    def floor_for(d: Decision) -> Any:
        entries = [e for e in floor_records if e.decision_id == str(d.id)]
        return floor_result_from_entry(entries[-1]) if entries else None

    def record_decision_for(d: Decision) -> Any:
        def record(decision_event: Any) -> Any:
            entry = append_decision_entry(
                record=activity.append,
                history=[e for e in lead_records if e.decision_id == str(d.id)],
                tenant_id=d.tenant_id,
                project=d.project,
                decision_id=d.id,
                sprint_number=d.sprint_number,
                decision_event=decision_event,
            )
            if entry is not None:
                lead_records.append(entry)
            return entry

        return record

    _file_token = re.compile(r"(?<![\w@])(?:[\w.-]+/)*[\w-]+\.[a-z]{1,5}\b")

    def candidates_for(d: Decision) -> list[SteeringCandidate]:
        out: list[SteeringCandidate] = []
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        if manifest is not None:
            try:
                loaded = load_settings(settings_store, d.tenant_id, manifest)
                intent = loaded.settings.intent
                goals = list(intent.targets) + [
                    g.text
                    for g in intent.sprint_goals
                    if d.sprint_number is None or g.sprint > d.sprint_number
                ]
            except Exception:  # noqa: BLE001 - unread goals draw nothing
                goals = []
            for text in goals:
                out.append(
                    SteeringCandidate(
                        item=PlanItem(
                            title=text,
                            rationale="Owner goal drawn for in-window steering",
                            acceptance_criteria=text,
                            estimated_effort="s",
                            files=_file_token.findall(text),
                        ),
                        source="owner_goal",
                        source_ref=text,
                    )
                )
        profile = profile_for(d)
        if profile is not None:
            for issue in profile.open_issues:
                out.append(
                    SteeringCandidate(
                        item=PlanItem(
                            title=issue.title,
                            rationale=f"Backlog: open issue #{issue.number}",
                            acceptance_criteria=issue.title,
                            estimated_effort="s",
                            files=_file_token.findall(issue.title),
                        ),
                        source="backlog",
                        source_ref=f"#{issue.number}",
                    )
                )
        return out

    def branch_for(d: Decision) -> str:
        manifest = manifests_by_key.get((d.tenant_id, d.project))
        return manifest.source.default_branch if manifest is not None else "main"

    def is_closed(d: Decision, _tasks: Any) -> bool:
        tenant = resolve_tenant(d.tenant_id)
        return tenant is not None and audit_store.for_decision(tenant, str(d.id)) is not None

    outcomes = evaluate_steering(
        decisions=store.list_all(),
        tasks_for=tasks_for,
        window_for=window_for,
        floor_for=floor_for,
        candidates_for=candidates_for,
        profile_for=profile_for,
        symbol_lookup_for=lambda d: _symbol_lookup(github_for(d), branch_for(d)),
        ref_lookup_for=lambda d: _ref_lookup(github_for(d)),
        facts_for=lambda d: PlanFacts(read_file=_file_lookup(github_for(d), branch_for(d))),
        is_closed=is_closed,
        create_task=lambda d, item, category: create_task_for_item(
            d, item=item, category=category, task_store=task_store
        ),
        save_task=task_store.save,
        save_decision=store.save,
        record_decision_for=record_decision_for,
    )
    return len(outcomes)


def _close_pr_outcomes(
    d: Decision,
    terminal: Any,
    runs: Sequence[Any],
    tasks: Sequence[Any] = (),
) -> dict[str, str]:
    """What the frozen close record knows of each order's PR, keyed by task
    id (#826 r3-r4, Dot). Only a verified (``kind="floor"``) receipt says
    anything, "merged" needs the receipt's own frozen PR URL for that order to
    be the task's, and "closed" needs a run bound to this very task. ``terminal`` is the sprint's immutable terminal
    receipt (exact tenant, project, decision and cutoff); with none, nothing
    is known. "merged" only for an order the receipt itself ties to its PR
    (``per_order`` task id and number) and counted merged by the cutoff, and
    only when no other order of the sprint has the same PR number (two repos,
    one number: unknown). "closed" only from that order's own run (this
    decision, this task, the same canonical PR URL) observed closed by the
    receipt's cutoff. Later evidence is the fulfillment channel's, never this
    record's; an order with no PR gets no outcome."""
    from minions.sprint_audit.lead import _pr_ref_of

    if terminal is None or str(getattr(terminal, "decision_id", "")) != str(d.id):
        return {}
    if getattr(terminal, "project", None) != d.project or str(
        getattr(terminal, "tenant_id", "") or ""
    ) != str(d.tenant_id or ""):
        return {}
    cutoff = terminal.cutoff
    verified = getattr(terminal, "kind", "floor") == "floor"
    counted = {int(p["pr_number"]) for p in terminal.prs if isinstance(p.get("pr_number"), int)}
    # #826 r4 (Dot): the receipt's own frozen PR identity per order; a
    # receipt written without it proves nothing about which repo.
    receipt_orders = {
        (str(o.get("task_id")), o.get("pr_number"), _pr_ref_of(o.get("pr_url")))
        for o in terminal.per_order
        if o.get("task_id") is not None and _pr_ref_of(o.get("pr_url")) is not None
    }
    mine = [
        t
        for t in tasks
        if str(getattr(t, "decision_id", "")) == str(d.id) and t.pr_number is not None
    ]
    numbers = [t.pr_number for t in mine]
    out: dict[str, str] = {}
    for t in mine:
        ref = _pr_ref_of(t.pr_url)
        if ref is None or ref[1] != t.pr_number:
            continue
        if numbers.count(t.pr_number) > 1:
            continue  # the same number in two repos: the receipt can't tell them apart
        if not verified:
            continue  # an unverified or legacy receipt: honest unknown
        if t.pr_number in counted and (str(t.id), t.pr_number, ref) in receipt_orders:
            out[str(t.id)] = "merged"
            continue
        # #826 r5 (Dot): the latest trustworthy observation of this order's
        # own PR at or before the cutoff decides; a closed PR that was
        # reopened before the close is not "closed", and two observations at
        # the same time that disagree are unknown.
        seen: list[tuple[Any, str]] = []
        for run in runs:
            if (
                str(getattr(run, "tenant_id", None) or "") == str(d.tenant_id or "")
                and getattr(run, "project", None) == d.project
                and str(getattr(run, "decision_id", "")) == str(d.id)
                and str(getattr(run, "task_id", None) or "") == str(t.id)
                and _pr_ref_of(getattr(run, "pr_url", None)) == ref
            ):
                at = getattr(run, "last_synced_at", None)
                state = getattr(run, "pr_state", None)
                if at is not None and at <= cutoff and state in ("open", "closed", "merged"):
                    seen.append((at, str(state)))
        if seen:
            latest = max(at for at, _ in seen)
            states = {st for at, st in seen if at == latest}
            if states == {"closed"}:
                out[str(t.id)] = "closed"
    return out


def _learn_from_closed_sprints(
    *,
    store: DecisionStore,
    task_store: TaskStoreLike,
    audit_store: Any,
    engineer_runs_store: Any = None,
) -> int:
    """Write sprint-close learning rows for closed sprints (delivery-floor
    D8). A sprint counts as closed when its sprint audit is written — the
    same signal the floor sweep uses. One row per task, idempotent via
    the learning store's save-unique dedupe; answered ``sprint_review``
    questions supersede the affected rows with the owner's thumbs.
    Never raises: a learning failure must not fail the sweep. Returns
    how many sprints were written for."""
    from pathlib import Path

    from minions.learning.sprint_close import (
        apply_sprint_review_thumbs,
        write_sprint_close_learnings,
    )
    from minions.learning.store_factory import make_agent_learning_store
    from minions.questions import make_question_store
    from minions.runs.api import resolve_tenant
    from minions.sprint_audit.close import candidates

    learning_store = make_agent_learning_store(
        Path(__file__).resolve().parents[3] / "data" / "local" / "agent_learning.json"
    )
    questions_store = make_question_store(
        Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
    )
    questions = questions_store.list_all()
    from minions.scheduled.sprint_close import make_close_stores

    _r, _c, terminal = make_close_stores()
    runs = _list_runs(engineer_runs_store)
    written = 0
    for c in candidates(store.list_all()):
        d = c.decision
        tenant = resolve_tenant(d.tenant_id)
        if tenant is None or audit_store.for_decision(tenant, str(d.id)) is None:
            continue
        tasks = list(task_store.list_by_decision(d.id))
        if not tasks:
            continue
        # A11 / D-D8: machinery-blocked orders are recorded apart (on the
        # close report), never learned as crew failures.
        from minions.sprint_audit.close_pass import is_machinery_block

        learnable = [t for t in tasks if not (t.status == "blocked" and is_machinery_block(t))]
        with suppress(Exception):
            write_sprint_close_learnings(
                project=d.project,
                tasks=learnable,
                store=learning_store,
                pr_outcomes=_close_pr_outcomes(
                    d,
                    terminal.terminal_for(
                        tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
                    ),
                    runs,
                    tasks,
                ),
            )
            apply_sprint_review_thumbs(
                project=d.project,
                questions=[q for q in questions if q.project == d.project],
                tasks=tasks,
                store=learning_store,
            )
            written += 1
    return written


def _compute_kpis(
    *,
    engineer_runs_store: EngineerRunStore,
    manifests_by_key: dict[tuple[str | None, str], Manifest],
    open_github_client: Callable[[Manifest], GitHubClient | None],
) -> int:
    """Compute each project's technical KPIs when due (leadership-kpis D2). Never raises."""
    from datetime import UTC

    from minions.kpis.run import compute_due
    from minions.kpis.store_factory import make_kpi_store

    clients: dict[tuple[str, str], GitHubClient | None] = {}
    targets = {
        (m.tenant_id, m.name): m
        for m in manifests_by_key.values()
        if m.tenant_id and m.source.kind == "github" and m.source.repo
    }

    def ci_runs_for(tenant_id: str, project: str) -> Callable[[], list[dict[str, Any]]]:
        def read() -> list[dict[str, Any]]:
            m = targets[(tenant_id, project)]
            if (tenant_id, project) not in clients:
                clients[(tenant_id, project)] = open_github_client(m)
            gh = clients[(tenant_id, project)]
            if gh is None:
                raise RuntimeError("no GitHub client")
            return gh.list_workflow_runs(branch=m.source.default_branch, per_page=100)

        return read

    def sync_outcomes(store: Any) -> None:
        from minions.kpis.outcomes import sync_outcome_defs
        from minions.settings.store_factory import make_settings_store

        settings = make_settings_store()
        for tenant_id, project in sorted(targets):
            with suppress(Exception):
                stored = settings.get(tenant_id, project)
                if stored is not None:
                    sync_outcome_defs(store, tenant_id, project, stored.settings.intent.targets)

    try:
        kpi_store = make_kpi_store()
        sync_outcomes(kpi_store)
        return len(
            compute_due(
                sorted(targets),
                store=kpi_store,
                ci_runs_for=ci_runs_for,
                runs_for=lambda t, p: [
                    r for r in engineer_runs_store.list_by_project(p) if r.tenant_id == t
                ],
                now=datetime.now(tz=UTC),
            )
        )
    finally:
        for c in clients.values():
            if c is not None:
                with suppress(Exception):
                    c.close()


def _pe_suggestions(
    *,
    engineer_runs_store: EngineerRunStore,
    manifests_by_key: dict[tuple[str | None, str], Manifest],
    open_github_client: Callable[[Manifest], GitHubClient | None],
) -> int:
    """The Principal Engineer's weekly architecture pass (leadership-kpis D4).
    A dry run (nothing called, nothing written) unless MINIONS_PE_SUGGESTIONS=on.
    Never raises."""
    from datetime import UTC, timedelta
    from pathlib import Path

    from minions.kpis.store_factory import make_kpi_store
    from minions.questions import make_question_store
    from minions.suggestions.llm import pe_call
    from minions.suggestions.run import mode_on, run_pass
    from minions.suggestions.store_factory import make_pass_store

    targets = [
        m for m in manifests_by_key.values()
        if m.tenant_id and m.source.kind == "github" and m.source.repo
    ]  # fmt: skip
    if not targets:
        return 0
    if not mode_on():
        logger.info(
            "PE suggestions: dry run (%d projects); set MINIONS_PE_SUGGESTIONS=on", len(targets)
        )
        return 0
    now = datetime.now(tz=UTC)
    passes = make_pass_store()
    kpis = make_kpi_store()
    questions = make_question_store(
        Path(__file__).resolve().parents[3] / "data" / "local" / "questions.json"
    )
    done = 0
    for m in sorted(targets, key=lambda x: (x.tenant_id or "", x.name)):
        tenant_id = m.tenant_id or ""
        try:
            last = passes.last(tenant_id, m.name)
            if last is not None and now - last.ran_at < timedelta(days=7):
                continue  # not due: skip before any GitHub call
            gh = open_github_client(m)
            if gh is None:
                continue
            try:
                head = gh.get_branch_ref(m.source.default_branch).sha
                repo_paths = set(gh.get_tree_entries(head))
            finally:
                with suppress(Exception):
                    gh.close()
            since = now - timedelta(days=14)
            recent = sorted({
                p for r in engineer_runs_store.list_by_project(m.name)
                if r.tenant_id == tenant_id and r.pr_state == "merged"
                and r.merged_at is not None and r.merged_at >= since
                for p in r.files_changed
            })  # fmt: skip
            labels = {d.key: d for d in kpis.defs(tenant_id, m.name) if d.active}
            latest = {}
            for v in kpis.values_since(tenant_id, m.name, since.date()):
                latest[v.key] = v
            kpi_lines = [
                f"{labels[k].label}: {v.value:g} {labels[k].unit}"
                for k, v in latest.items() if k in labels and v.value is not None
            ]  # fmt: skip
            run_pass(
                tenant_id=tenant_id, project=m.name,
                call=pe_call(tenant_id=tenant_id, project=m.name),
                repo_paths=repo_paths, kpi_lines=kpi_lines, recent_paths=recent,
                passes=passes, questions=questions, now=now,
            )  # fmt: skip
            done += 1
        except Exception:  # noqa: BLE001 - one project must not stop the rest
            logger.warning("PE suggestion pass for %s failed", m.name, exc_info=True)
    return done


def _approved_sort_key(decision: Decision) -> tuple[int, int, object]:
    priority_rank = {"p1": 0, "p2": 1, "p3": 2}
    return (
        priority_rank.get(decision.priority, priority_rank["p3"]),
        0 if decision.expedited else 1,
        decision.created_at,
    )


def _all_tasks_claimed(task_store: TaskStoreLike, decision_id: object) -> bool:
    return all(t.status != "queued" for t in task_store.list_by_decision(decision_id))


def _record_task_memory(
    memory_store: AgentMemoryStoreLike,
    task: Task,
    decision: Decision,
    result: EngineerResult,
) -> None:
    memory_store.record(
        agent_id=task.owner_agent_id,
        sprint_number=task.sprint_number,
        decision_id=decision.id,
        task_id=task.id,
        pr_url=result.pr_url,
        event="pr_opened",
        summary=f"Opened PR for task '{task.title}' in {task.project}.",
        details=task.acceptance_criteria or task.description,
    )
    memory_store.record(
        agent_id=task.owner_agent_id,
        sprint_number=task.sprint_number,
        decision_id=decision.id,
        task_id=task.id,
        pr_url=result.pr_url,
        event="task_done",
        summary=f"Completed implementation pass for '{task.title}'.",
        details=", ".join(result.files_changed) if result.files_changed else None,
    )
