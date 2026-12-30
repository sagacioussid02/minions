"""Recording runs from the code that does the work (openspec run-records D2).

    with run_scope("sprint_task", "Sprint 4 task: Round half-even",
                   tenant_id=tid, project=p, actor="engineer@p") as run:
        with run.step("preflight.test"):
            ...
        run.wait("ci", "CI on PR #12", ref="12")

- Leaving the block normally marks the run ``succeeded`` (unless it is waiting
  or already failed). An exception marks it ``failed``: ``machinery`` unless the
  exception is a :class:`RunFailure` that says otherwise. The exception still
  propagates. Recording never changes what the work does.
- Recording never breaks the work: a store error is logged and the run keeps
  its state in memory. With no tenant (and no founder tenant configured), the
  run is kept in memory only.
- ``current_run()`` is the innermost open run. A new run nests under it unless
  ``parent`` is given. ``cost.py`` reads it to meter every LLM call.
"""

from __future__ import annotations

import contextvars
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from minions.runs.model import (
    TERMINAL,
    EventStatus,
    Failure,
    FailureKind,
    Run,
    RunEvent,
    RunKind,
    WaitingOn,
    WaitKind,
)
from minions.runs.store import RunStoreLike

logger = logging.getLogger(__name__)

_current: contextvars.ContextVar[RunHandle | None] = contextvars.ContextVar(
    "minions_current_run", default=None
)
Clock = Callable[[], datetime]


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


class RunFailure(Exception):  # noqa: N818 — reads as "a run failure", like the model
    """Raise to fail the current run with a typed failure (default ``work``)."""

    kind: FailureKind = "work"

    def __init__(self, summary: str, *, step: str | None = None, evidence: str = "") -> None:
        super().__init__(summary)
        self.summary = summary
        self.step = step
        self.evidence = evidence


class WorkFailure(RunFailure):
    kind: FailureKind = "work"


class PolicyRefusal(RunFailure):
    kind: FailureKind = "policy"


class MachineryFailure(RunFailure):
    kind: FailureKind = "machinery"


def resolve_tenant(tenant_id: str | None) -> str | None:
    """The tenant to record under: the given one, else the founder's."""
    return (tenant_id or os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip() or None


def current_run() -> RunHandle | None:
    return _current.get()


class RunHandle:
    """One run and the calls that move it through its states."""

    def __init__(
        self,
        run: Run,
        store: RunStoreLike | None,
        *,
        clock: Clock = _utcnow,
        founder_legacy: bool = False,
    ) -> None:
        self._run = run
        self._store = store
        self._clock = clock
        self._last_step = "run"
        #: Opened with no tenant, so recorded under the founder: the founder's
        #: own legacy work, not an explicit tenant job that names the founder's
        #: tenant (#166, Dot #795). Not persisted; a run picked up by id with
        #: an explicit tenant is never legacy.
        self.founder_legacy = founder_legacy

    @property
    def run(self) -> Run:
        return self._run

    @property
    def id(self) -> UUID:
        return self._run.id

    # --- persistence (never raises) -------------------------------------

    def _safe(self, what: str, fn: Callable[[], Any]) -> None:
        if self._store is None:
            return
        try:
            fn()
        except Exception:  # noqa: BLE001 — recording must not break the work
            logger.warning("run %s: could not %s", self._run.id, what, exc_info=True)

    def _set(self, **changes: Any) -> None:
        changes["updated_at"] = self._clock()
        data = self._run.model_dump()
        data.update(changes)
        self._run = Run.model_validate(data)
        self._safe("save", lambda: self._store.save(self._run))  # type: ignore[union-attr]

    def _event(self, step: str, status: EventStatus, **detail: Any) -> None:
        ev = RunEvent(
            run_id=self._run.id, tenant_id=self._run.tenant_id, at=self._clock(),
            step=step, status=status, detail=detail,
        )  # fmt: skip
        self._safe("add an event", lambda: self._store.add_event(ev))  # type: ignore[union-attr]

    # --- transitions -----------------------------------------------------

    def start(self) -> RunHandle:
        now = self._clock()
        self._set(
            state="running", waiting_on=None, started_at=self._run.started_at or now,
            attempts=self._run.attempts + 1, heartbeat_at=now,
        )  # fmt: skip
        self._event("run", "started", attempt=self._run.attempts)
        return self

    @contextmanager
    def step(self, name: str, **detail: Any) -> Iterator[None]:
        """A named step: ``started`` then ``done``; on an exception, ``failed``."""
        self._last_step = name
        self._event(name, "started", **detail)
        try:
            yield
        except BaseException as e:
            self._event(name, "failed", error=f"{type(e).__name__}: {e}"[:300])
            raise
        self._event(name, "done")

    def wait(self, kind: WaitKind, summary: str, *, ref: str | None = None) -> None:
        on = WaitingOn(kind=kind, summary=summary, ref=ref, since=self._clock())
        self._set(state="waiting", waiting_on=on)
        self._event("wait", "waiting", kind=kind, summary=summary, ref=ref)

    def resume(self, step: str = "resume") -> None:
        self._set(state="running", waiting_on=None, heartbeat_at=self._clock())
        self._event(step, "resumed")

    def adjust(self, note: str, **detail: Any) -> None:
        """A change of course: a retry with new input, a narrowed scope."""
        self._event(self._last_step, "adjusted", note=note, **detail)

    def note(self, text: str, **detail: Any) -> None:
        self._event(self._last_step, "note", text=text, **detail)

    def mark(self, step: str, text: str, **detail: Any) -> None:
        """A note on a named step, without starting or finishing it."""
        self._event(step, "note", text=text, **detail)

    def retried(self, failure: Failure) -> None:
        """An attempt failed and will be tried again: recorded, not overwritten."""
        self._event(failure.step, "retried", failure=failure.model_dump(mode="json"))
        self._set(state="queued", waiting_on=None, failure=None, finished_at=None)

    def heartbeat(self) -> None:
        self._set(heartbeat_at=self._clock())

    def fail(self, step: str, kind: FailureKind, summary: str, evidence: str = "") -> None:
        failure = Failure(
            step=step, kind=kind, summary=summary[:300] or "failed", evidence=evidence,
            at=self._clock(), attempt=max(1, self._run.attempts),
        )  # fmt: skip
        self._set(state="failed", failure=failure, waiting_on=None, finished_at=self._clock())
        self._event(step, "failed", kind=kind, summary=failure.summary)

    def succeed(self) -> None:
        self._set(state="succeeded", waiting_on=None, finished_at=self._clock())
        self._event("run", "done")

    def cancel(self, reason: str) -> None:
        self._set(state="cancelled", waiting_on=None, finished_at=self._clock())
        self._event("run", "note", text=f"cancelled: {reason}")

    @property
    def finished(self) -> bool:
        return self._run.state in TERMINAL


def _parent_id(parent: UUID | RunHandle | None, inherit: bool) -> UUID | None:
    if isinstance(parent, RunHandle):
        return parent.id
    if parent is not None:
        return parent
    cur = current_run() if inherit else None
    return cur.id if cur is not None else None


def _default_store() -> RunStoreLike | None:
    try:
        from minions.runs.store_factory import make_run_store

        return make_run_store()
    except Exception:  # noqa: BLE001
        logger.warning("run store unavailable; runs kept in memory", exc_info=True)
        return None


def start_run(
    kind: RunKind,
    title: str,
    *,
    tenant_id: str | None = None,
    project: str | None = None,
    parent: UUID | RunHandle | None = None,
    inherit_parent: bool = True,
    subject: dict[str, Any] | None = None,
    actor: str | None = None,
    store: RunStoreLike | None = None,
    clock: Clock = _utcnow,
    run_id: UUID | None = None,
) -> RunHandle:
    """Open a run that outlives one block of code (a PR waits for days).

    ``run_id`` reuses a known id: a job's run has the job's id, so a retry of
    the job lands on the same run."""
    tenant = resolve_tenant(tenant_id)
    run = Run(
        id=run_id or uuid4(),
        tenant_id=tenant or "unrecorded", project=project, kind=kind,
        parent_id=_parent_id(parent, inherit_parent), subject=subject or {},
        title=title[:200] or kind, actor=actor, created_at=clock(), updated_at=clock(),
    )  # fmt: skip
    handle = RunHandle(
        run,
        (store or _default_store()) if tenant else None,
        clock=clock,
        founder_legacy=not tenant_id and tenant is not None,
    )
    handle._safe("create", lambda: handle._store.save(run))  # type: ignore[union-attr]
    return handle.start()


def load_run(
    tenant_id: str | None, run_id: UUID, *, store: RunStoreLike | None = None
) -> RunHandle | None:
    """Pick up a run recorded earlier (a review touching its PR's run).

    A picked-up run is never the founder's legacy work (#166, Dot #795):
    that mark is not persisted and belongs only to a run this process opened
    with no tenant (``start_run``). So a run loaded by id, with or without a
    tenant, takes the tenant budget path; a fallback for it is checked
    against the budget, never waved through as legacy."""
    tenant = resolve_tenant(tenant_id)
    st = store or _default_store()
    if tenant is None or st is None:
        return None
    try:
        run = st.get(tenant, run_id)
    except Exception:  # noqa: BLE001
        logger.warning("could not load run %s", run_id, exc_info=True)
        return None
    return RunHandle(run, st) if run is not None else None


@contextmanager
def activate(handle: RunHandle) -> Iterator[RunHandle]:
    """Make ``handle`` the current run inside the block (for cost metering)."""
    token = _current.set(handle)
    try:
        yield handle
    finally:
        _current.reset(token)


@contextmanager
def run_scope(
    kind: RunKind,
    title: str,
    *,
    tenant_id: str | None = None,
    project: str | None = None,
    parent: UUID | RunHandle | None = None,
    subject: dict[str, Any] | None = None,
    actor: str | None = None,
    store: RunStoreLike | None = None,
    clock: Clock = _utcnow,
) -> Iterator[RunHandle]:
    """A run for one block of code. See the module docstring."""
    handle = start_run(
        kind, title, tenant_id=tenant_id, project=project, parent=parent,
        subject=subject, actor=actor, store=store, clock=clock,
    )  # fmt: skip
    with activate(handle):
        try:
            yield handle
        except BaseException as e:
            if not handle.finished:
                if isinstance(e, RunFailure):
                    handle.fail(e.step or handle._last_step, e.kind, e.summary, e.evidence)
                else:
                    handle.fail(handle._last_step, "machinery", f"{type(e).__name__}: {e}"[:300])
            raise
        if handle.run.state == "running":
            handle.succeed()
