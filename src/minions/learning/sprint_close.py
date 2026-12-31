"""Sprint-close learning rows + planner reads (delivery-floor D8).

At sprint close — a sprint counts as closed when its sprint audit is
written, the same signal ``sprint_audit/floor.py`` uses — the close
sweep writes exactly one :class:`AgentLearningRecord` per task in the
sprint through the existing learning store:

* ``source_type="sprint_close"``, ``source_id=str(task.id)``, so the
  store's save-unique dedupe (capture's ``_save_unique`` key) makes a
  re-run of the close sweep write nothing twice;
* role = the task's recorded agent role (payload ``agent_role`` /
  ``role``, else the task's ``owner_role``), else ``engineer``;
* kind = the task's category, mapped onto the learning kind vocabulary
  (``AgentLearningRecord.kind`` cannot carry the raw task categories):
  feature→product, bug→risk, tech_debt→technical, ops→ops,
  docs→process;
* fact = one compact line: ``"<project> order '<title>' merged
  (PR #n)"`` for a done (merged) task, ``"<project> order '<title>'
  blocked: <reason code>"`` for a blocked one — the code from the task
  payload's blocked/skip reason when it is a code in
  ``crews/skip_reasons.py``'s vocabulary, else a plain ``blocked`` —
  and ``"<project> order '<title>' ended as <status>"`` otherwise. The
  close record's own PR outcome wins over a stale task status: a PR the
  floor counted as merged by the close is "merged", and one the PR sync
  recorded closed without merging is "closed without merging".

Owner thumbs arrive after close. When a ``sprint_review`` question
(task 4) is answered, :func:`apply_sprint_review_thumbs` supersedes
the affected orders' sprint_close rows with rows carrying the owner's
thumbs, through the store's existing ``supersede``.

Thumbs shape read (pinned here for task 4's builder to match): on the
answered QuestionRecord, a dict in ``approval_revision`` (preferred)
or ``filed_snapshot`` — or a parsed-answer dict in the record's model
extra — carrying ``"thumbs"``: a mapping of ``str(task_id)`` to
``"up"`` / ``"down"`` (also accepted: ``"thumbs_up"`` / ``"thumbs_down"``,
booleans, and a list under ``"orders"`` of ``{"task_id": ..., "thumbs":
...}`` entries). The function is a no-op when no such shape is present.
QuestionRecord's ``kind`` Literal does not include ``sprint_review``
until task 4 lands, so records are read defensively via attributes.

Planner reads (:func:`learning_context_block` /
:func:`learning_note_for`): the project's top rows via the store's
``list_relevant``, sprint_close rows first. Split-key matching: a row
belongs to the project when its project key is the bare project name
OR ``<tenant>:<project>`` for the sprint's tenant. Writes always use
the bare project key; historical rows are not migrated.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, get_args

from minions.crews.skip_reasons import SkipReasonCode
from minions.learning.capture import _compact, _save_unique
from minions.learning.store_factory import AgentLearningStoreLike
from minions.models.learning import AgentLearningRecord, LearningKind
from minions.models.task import Task, TaskCategory

logger = logging.getLogger(__name__)

SOURCE_TYPE = "sprint_close"
SPRINT_REVIEW = "sprint_review"

_CATEGORY_KIND: dict[TaskCategory, LearningKind] = {
    "feature": "product",
    "bug": "risk",
    "tech_debt": "technical",
    "ops": "ops",
    "docs": "process",
}
_KNOWN_CODES = frozenset(get_args(SkipReasonCode))


def task_role(task: Task) -> str:
    """The role that owned the order: the task's recorded agent role if
    any, else its owner role, else ``engineer``."""
    for key in ("agent_role", "role"):
        value = task.payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return (task.owner_role or "").strip() or "engineer"


def blocked_reason_code(task: Task) -> str:
    """The blocked/skip reason code recorded on the task, else ``blocked``.

    Candidates, in order: an explicit code field on the payload, the
    dispatch-skip stamp's code, then the blocked/skip reason itself when
    it *is* a code from ``crews/skip_reasons.py``'s vocabulary (a prose
    reason is not a code and falls back)."""
    candidates: list[Any] = [
        task.payload.get("blocked_reason_code"),
        task.payload.get("skip_reason_code"),
        task.payload.get("reason_code"),
    ]
    stamp = task.payload.get("last_dispatch_skip")
    if isinstance(stamp, Mapping):
        candidates.append(stamp.get("code"))
    candidates += [task.payload.get("blocked_reason"), task.payload.get("skip_reason")]
    for value in candidates:
        if isinstance(value, str) and value.strip() in _KNOWN_CODES:
            return value.strip()
    return "blocked"


def sprint_close_fact(project: str, task: Task, pr_outcome: str | None = None) -> str:
    """``pr_outcome`` is what the close record knows of the order's PR, and
    it wins over a task status the PR sync never caught up with (wordtally
    Sprint 0: "ended as review" for a PR merged days before close, and for
    one the Product Owner ruled closed): ``"merged"`` when the floor counted
    the PR as merged by the close, ``"closed"`` when the PR sync recorded it
    closed without merging. None leaves the task status as the record."""
    pr = f" (PR #{task.pr_number})" if task.pr_number is not None else ""
    if pr_outcome == "merged":
        return _compact(f"{project} order '{task.title}' merged{pr}")
    if task.status == "done":
        # #826 r2 (Dot): done is not a merge; the close record holds none.
        return _compact(f"{project} order '{task.title}' done, merge not recorded{pr}")
    if pr_outcome == "closed" and task.status != "blocked":
        return _compact(f"{project} order '{task.title}' closed without merging{pr}")
    if task.status == "blocked":
        return _compact(f"{project} order '{task.title}' blocked: {blocked_reason_code(task)}")
    return _compact(f"{project} order '{task.title}' ended as {task.status}")


def sprint_close_record(
    project: str, task: Task, pr_outcome: str | None = None
) -> AgentLearningRecord:
    role = task_role(task)
    merged = pr_outcome == "merged"
    return AgentLearningRecord(
        agent_id=f"{role}@{project}",
        role=role,
        project=project,
        kind=_CATEGORY_KIND.get(task.category, "process"),
        fact=sprint_close_fact(project, task, pr_outcome),
        source_type=SOURCE_TYPE,
        source_id=str(task.id),
        confidence="high" if merged else "medium",
    )


def write_sprint_close_learnings(
    *,
    project: str,
    tasks: Sequence[Task],
    store: AgentLearningStoreLike,
    pr_outcomes: Mapping[Any, str] | None = None,
) -> list[AgentLearningRecord]:
    """One sprint_close row per task; idempotent via save-unique dedupe.
    ``pr_outcomes`` maps a task id (or, for older callers, a PR number) to
    ``"merged"`` / ``"closed"`` (see :func:`sprint_close_fact`)."""
    outcomes = pr_outcomes or {}
    return _save_unique(
        store,
        [sprint_close_record(project, t, _outcome_for(t, outcomes)) for t in tasks],
    )


def _outcome_for(task: Task, outcomes: Mapping[Any, str]) -> str | None:
    """The close record's outcome for this task's PR: keyed by the task id
    (#826 r2), or by the PR number for older callers."""
    if str(task.id) in outcomes:
        return outcomes[str(task.id)]
    return outcomes.get(task.pr_number) if task.pr_number is not None else None


# --- owner thumbs (sprint_review answers) -----------------------------------

_UP = {"up", "thumbs_up", "thumbs up", "thumb_up", "+1", "👍", "yes"}
_DOWN = {"down", "thumbs_down", "thumbs down", "thumb_down", "-1", "👎", "no"}


def _thumb_value(value: Any) -> str | None:
    if value is True:
        return "up"
    if value is False:
        return "down"
    if isinstance(value, str):
        v = value.strip().lower()
        if v in _UP:
            return "up"
        if v in _DOWN:
            return "down"
    return None


def _thumbs_from_dict(data: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for key in ("thumbs", "per_order_thumbs", "thumbs_by_task"):
        raw = data.get(key)
        if isinstance(raw, Mapping):
            for task_id, value in raw.items():
                thumb = _thumb_value(value)
                if thumb is not None:
                    out[str(task_id)] = thumb
    for key in ("orders", "items", "per_order"):
        raw = data.get(key)
        if isinstance(raw, list):
            for entry in raw:
                if not isinstance(entry, Mapping):
                    continue
                task_id = entry.get("task_id") or entry.get("id")
                thumb = _thumb_value(entry.get("thumbs", entry.get("thumb", entry.get("rating"))))
                if task_id is not None and thumb is not None:
                    out[str(task_id)] = thumb
    parsed = data.get("parsed")
    if isinstance(parsed, Mapping):
        out.update(_thumbs_from_dict(parsed))
    return out


def extract_thumbs(question: Any) -> dict[str, str]:
    """Per-task thumbs from an answered ``sprint_review`` record.

    Reads (in order) a parsed-answer dict in the record's model extra,
    ``approval_revision``, then ``filed_snapshot`` — see the module
    docstring for the pinned shape. ``{}`` when the shape is absent."""
    if getattr(question, "kind", None) != SPRINT_REVIEW:
        return {}
    if str(getattr(question, "status", "")) != "answered":
        return {}
    extra = getattr(question, "model_extra", None) or {}
    for source in (
        extra.get("parsed_answer"),
        extra.get("parsed"),
        getattr(question, "approval_revision", None),
        getattr(question, "filed_snapshot", None),
    ):
        if isinstance(source, Mapping):
            thumbs = _thumbs_from_dict(source)
            if thumbs:
                return thumbs
    return {}


def apply_sprint_review_thumbs(
    *,
    project: str,
    questions: Iterable[Any],
    tasks: Sequence[Task],
    store: AgentLearningStoreLike,
) -> list[AgentLearningRecord]:
    """Supersede sprint_close rows with the owner's thumbs, when answered.

    For each answered ``sprint_review`` question carrying the pinned
    thumbs shape, each thumbed order's active sprint_close row is
    superseded by a row whose fact carries the thumbs outcome. A no-op
    when no answered question carries the shape, and idempotent: a row
    already carrying that thumbs fact is left alone."""
    by_id = {str(t.id): t for t in tasks}
    saved: list[AgentLearningRecord] = []
    for question in questions:
        thumbs = extract_thumbs(question)
        if not thumbs:
            continue
        for task_id, thumb in thumbs.items():
            task = by_id.get(task_id)
            if task is None:
                continue
            fact = _compact(
                f"{project} order '{task.title}' — owner gave '{task.title}' a thumbs {thumb}"
            )
            active = [
                r
                for r in store.list_all(include_inactive=True)
                if r.source_type == SOURCE_TYPE
                and r.source_id == task_id
                and r.superseded_by is None
            ]
            if any(r.fact == fact for r in active):
                continue
            if not active:
                continue
            old = active[0]
            new = AgentLearningRecord(
                agent_id=old.agent_id,
                role=old.role,
                project=project,
                kind=old.kind,
                fact=fact,
                source_type=SOURCE_TYPE,
                source_id=task_id,
                confidence="high",
            )
            store.save(new)
            store.supersede(old.id, new.id)
            saved.append(new)
    return saved


# --- planner reads ------------------------------------------------------------


#: ``lessons.provenance.RETRO_SOURCE``, spelled here so this module does not
#: import the lesson stack (a test pins the two equal).
RETRO_LESSON_SOURCE = "retro"


def project_keys(project: str, tenant_id: str | None = None) -> list[str]:
    """The store keys a project's rows may live under: the bare name,
    plus ``<tenant>:<project>`` for the sprint's tenant."""
    keys = [project]
    if tenant_id:
        keys.append(f"{tenant_id}:{project}")
    return keys


def learning_rows_for_project(
    store: AgentLearningStoreLike,
    *,
    project: str,
    tenant_id: str | None = None,
    limit: int = 10,
) -> list[AgentLearningRecord]:
    """The project's top learning rows via ``list_relevant``, matching
    both project keys, sprint_close rows first."""
    rows: list[AgentLearningRecord] = []
    seen: set[str] = set()
    for key in project_keys(project, tenant_id):
        for row in store.list_relevant(project=key, limit=limit, include_global=False):
            # K-5: a retro lesson reaches a prompt only through the scoped
            # presentation step (by canonical project id, generation and
            # seat, with a presented event), never by project name here.
            if row.source_type == RETRO_LESSON_SOURCE:
                continue
            if str(row.id) not in seen:
                seen.add(str(row.id))
                rows.append(row)
    rows.sort(key=lambda r: 0 if r.source_type == SOURCE_TYPE else 1)
    return rows[:limit]


def learning_context_block(rows: Sequence[AgentLearningRecord]) -> str:
    """The planning-context learning section; empty when no rows."""
    if not rows:
        return ""
    lines = [
        "What the crew has learned on this project (most relevant first; "
        "sprint outcomes first). Build on shipped work; do not repeat "
        "blocked or owner-disliked work without addressing why."
    ]
    lines += [f"- {r.fact}" for r in rows]
    return "\n".join(lines)


def learning_note_for(
    store: AgentLearningStoreLike | None,
    tenant_id: str | None,
    project: str,
) -> str:
    """The learning context block from a store. Never raises: planning
    goes ahead without it when the store can't be read."""
    if store is None:
        return ""
    try:
        return learning_context_block(
            learning_rows_for_project(store, project=project, tenant_id=tenant_id)
        )
    except Exception:  # noqa: BLE001
        logger.warning("could not read learning rows for %s", project, exc_info=True)
        return ""
