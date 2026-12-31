"""The dedicated sprint close pass (clean-sprint-unblock PR-D, design D-D).

The close no longer rides ``execute_approved``'s tail or the ``pr_review``
ticker. A lightweight ``sprint_close`` job per (tenant, project, sprint)
is due at midpoint+margin, window end and window end+grace, scheduled
from the sprint window **frozen at approval** (D-D1). Each visit runs the
chain audit → floor → replan → steer → learning → lead under ONE scoped
durable claim (D-D2), writing one phase-keyed stage receipt per stage
(D-D3), a visible failure receipt instead of silence when a stage raises
(D-D4), and — at the terminal visit — one immutable at-close floor
receipt that late merges can only append fulfillment records to (D-D4).

Everything here is deterministic bookkeeping: **no LLM call is made
anywhere in this module**, including to write a receipt.

Stores: the claim / receipt / terminal / fulfillment stores have an
in-memory implementation (tests, dev) and a Postgres implementation
(migration 0058) used in production. The Postgres claim is transactional
with a unique key and a fencing token checked at side effects AND at
commit — it is explicitly NOT modelled on ``MergeSlotStore`` (known
#588 last-slot race; load/check/save; unreadable⇒empty).
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol
from uuid import NAMESPACE_URL, uuid5

from pydantic import BaseModel, ConfigDict, Field

from minions.runs.model import Failure
from minions.sprint_audit.rules import SprintPR, judge_pr
from minions.sprints.window import SprintWindow

if TYPE_CHECKING:
    from minions.models.decision import Decision
    from minions.models.question import QuestionRecord
    from minions.models.task import Task

logger = logging.getLogger(__name__)

# ---- vocabulary ---------------------------------------------------------------

Phase = Literal["midpoint", "terminal"]
PHASES: tuple[str, ...] = ("midpoint", "terminal")
STAGES: tuple[str, ...] = ("audit", "floor", "replan", "steer", "learning", "lead")
# D-D3 as amended by A4: failed / unverified join the stage vocabulary.
Outcome = Literal["evaluated", "declined", "added", "missed", "failed", "unverified"]
Visit = Literal["midpoint", "end", "grace"]

#: A stage whose latest receipt carries one of these outcomes satisfies
#: its key and does not re-run. ``failed`` is deliberately absent (A4).
SATISFYING_OUTCOMES: frozenset[str] = frozenset(
    {"evaluated", "declined", "added", "missed", "unverified"}
)

#: Grace after window end before the retry/completion visit (D-D1).
GRACE = timedelta(minutes=30)
#: Bounded grace retries (PR-D3 (d)): after this many close attempts a
#: still-open sprint lands on the explicit ``unverified`` exit instead
#: of being re-offered forever with its original, long-past cutoff.
MAX_CLOSE_ATTEMPTS = 5
#: A stage result that wrote nothing is a legitimate no-op only when
#: its reason names it with this prefix (PR-D3 (a)): ``"no-op: …"``.
#: An empty ``written_ids`` with any other reason is missing records,
#: not a completed stage.
NOOP_REASON_PREFIX = "no-op:"
#: PR-D3b (i): legitimacy comes from a named structured reason CODE,
#: never from free text after the prefix — ``"no-op: missing
#: evidence"`` must not release anything. Producers emit
#: ``"no-op: <code> — <detail>"``; :func:`is_legitimate_noop` accepts
#: only a code from this allowlist.
LEGITIMATE_NOOP_CODES: frozenset[str] = frozenset(
    {
        "audit-terminal-only",
        "no-blocked-orders",
        "steering-no-change",
        "no-tasks",
        "no-tasks-to-learn",
    }
)
#: Stages whose completion requires actual records (or a named
#: no-op): floor/steer/lead all derive from the floor record, and a
#: callback that found no floor record wrote nothing.
RECORD_LINKED_STAGES: frozenset[str] = frozenset({"steer", "lead"})
#: Default claim TTL. TTL applies ONLY to untouched claims (A8): once a
#: holder has marked the claim touched (its chain is producing side
#: effects), expiry no longer frees it — the holder must release, or a
#: reconciler must confirm its external writes before reacquire.
CLAIM_TTL = timedelta(minutes=30)
#: Fair per-visit bound (D-D6): a rate limit, never a coverage limit.
DEFAULT_PER_VISIT = 5

#: Decision payload-extra keys the frozen window is persisted under.
FROZEN_START_KEY = "close_window_start"
FROZEN_END_KEY = "close_window_end"
FROZEN_CADENCE_KEY = "close_window_cadence_hours"

#: Owner question markers (filed_snapshot stamps), so retries dedupe.
RELEASE_QUESTION_MARKER = "sprint_close_release"
LEGACY_QUESTION_MARKER = "sprint_close_legacy_release"
RELEASE_QUESTION_TEXT = "GitHub couldn't be read for Sprint {n}; release planning anyway?"
LEGACY_QUESTION_TEXT = (
    "Sprint {n} closed before close receipts existed and its evidence is "
    "UNKNOWN; release planning anyway?"
)

#: Skip/block codes that name PRODUCT MACHINERY, not the crew (A11 / D-D8).
#: The #697 exports-checker bug surfaces through the guardrail codes; the
#: rest are platform/preflight/source machinery from
#: ``crews/skip_reasons.py``'s vocabulary. A task may also stamp
#: ``blocked_kind="machinery"`` (the ``runs/model.py:Failure`` kind) in its
#: payload, which always classifies as machinery.
MACHINERY_BLOCK_CODES: frozenset[str] = frozenset(
    {
        "platform_incident_elsewhere",
        "source_not_github",
        "target_branch_missing",
        "preflight_failed",
        "guardrail_allowlist",
        "guardrail_claims",
        "guardrail_public_api",
        "dossier_merge_elsewhere",
    }
)


def is_machinery_block(task: Task) -> bool:
    """Whether this task was blocked by product machinery, not the crew."""
    payload = task.payload or {}
    if payload.get("blocked_kind") == "machinery" or payload.get("failure_kind") == "machinery":
        return True
    from minions.learning.sprint_close import blocked_reason_code

    return blocked_reason_code(task) in MACHINERY_BLOCK_CODES


# ---- the frozen window (D-D1) ---------------------------------------------------


def freeze_window(decision: Decision, cadence_hours: int) -> SprintWindow:
    """Freeze the sprint's effective window onto its record at approval.

    Idempotent: the first freeze wins — a later cadence change (or a
    later call) never moves a running sprint's close times. Returns the
    frozen window either way. The caller persists the decision."""
    existing = frozen_window(decision)
    if existing is not None:
        return existing
    from minions.sprints.window import sprint_window

    window = sprint_window(decision, cadence_hours)
    extra = dict(decision.__pydantic_extra__ or {})
    extra[FROZEN_START_KEY] = window.start.isoformat()
    extra[FROZEN_END_KEY] = window.end.isoformat()
    extra[FROZEN_CADENCE_KEY] = cadence_hours
    decision.__pydantic_extra__ = extra
    return window


def frozen_window(decision: Decision) -> SprintWindow | None:
    """The window frozen at approval, or None when none was frozen."""
    extra = decision.__pydantic_extra__ or {}
    start, end = extra.get(FROZEN_START_KEY), extra.get(FROZEN_END_KEY)
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        return SprintWindow(start=datetime.fromisoformat(start), end=datetime.fromisoformat(end))
    except ValueError:
        return None


def window_key(window: SprintWindow) -> str:
    """The window's identity inside receipt/claim keys."""
    return window.start.isoformat()


def midpoint_margin(window: SprintWindow) -> timedelta:
    """The margin after midpoint: lands the visit inside the second half
    even on a 1h sprint (5 minutes, capped at a quarter of the window)."""
    span = window.end - window.start
    return min(timedelta(minutes=5), span / 4)


def due_times(window: SprintWindow) -> dict[str, datetime]:
    """The three close-job due times materialized from a frozen window."""
    midpoint = window.start + (window.end - window.start) / 2
    return {
        "midpoint": midpoint + midpoint_margin(window),
        "end": window.end,
        "grace": window.end + GRACE,
    }


def phase_for(visit: str, window: SprintWindow, now: datetime) -> Phase:
    """Which phase a visit runs: end/grace visits are terminal; a
    midpoint visit is midpoint only while the window is still open."""
    if visit in ("end", "grace"):
        return "terminal"
    return "midpoint" if now < window.end else "terminal"


# ---- stage receipts (D-D3) -------------------------------------------------------


class StageReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tenant_id: str
    project: str
    decision_id: str
    window_start: datetime
    window_end: datetime
    phase: str
    stage: str
    outcome: str
    reason: str = ""
    written_ids: list[str] = Field(default_factory=list)
    # The runs/model.py:Failure shape, when outcome == "failed".
    failure: dict[str, Any] | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))

    @property
    def key(self) -> tuple[str, str, str, str, str, str]:
        return (
            self.tenant_id,
            self.project,
            self.decision_id,
            self.window_start.isoformat(),
            self.phase,
            self.stage,
        )


def receipt_satisfies(receipt: StageReceipt | None) -> bool:
    """Whether a stage's latest receipt satisfies its idempotence key.

    A ``failed`` latest receipt does NOT satisfy the key (A4): the stage
    re-runs at the grace visit."""
    return receipt is not None and receipt.outcome in SATISFYING_OUTCOMES


def noop_reason_code(reason: str) -> str | None:
    """The structured no-op code a reason carries, or None: the token
    right after ``no-op:``, up to the first separator."""
    text = (reason or "").strip()
    if not text.lower().startswith(NOOP_REASON_PREFIX):
        return None
    rest = text[len(NOOP_REASON_PREFIX) :].strip()
    if not rest:
        return None
    token = rest.replace("—", " ").replace(";", " ").replace(",", " ").split()[0]
    return token.strip(":").lower() or None


def is_legitimate_noop(reason: str) -> bool:
    """Whether a reason names a legitimate no-op (PR-D3 (a), PR-D3b
    (i)): the ``no-op:`` prefix plus a reason code from
    :data:`LEGITIMATE_NOOP_CODES`. Free text after the prefix —
    ``"no-op: missing evidence"`` — is NOT legitimate: an empty
    ``written_ids`` with an uncoded reason is missing records, not a
    completed stage."""
    code = noop_reason_code(reason)
    return code is not None and code in LEGITIMATE_NOOP_CODES


def stage_receipt_satisfies(receipt: StageReceipt | None) -> bool:
    """Whether a receipt counts its stage COMPLETE (PR-D3 (a)).

    For the record-linked stages (steer, lead) a satisfying outcome is
    not enough: the receipt must name the records the stage wrote
    (``written_ids`` — for lead, the lead activity id plus the learning
    ids) or name a legitimate no-op in its reason. A callback that
    returned ``evaluated`` while writing zero records — e.g. steer or
    lead finding NO floor record — does not count complete and the
    stage re-runs on the next visit. Other stages keep the plain
    outcome rule (:func:`receipt_satisfies`)."""
    if not receipt_satisfies(receipt):
        return False
    assert receipt is not None
    if receipt.stage not in RECORD_LINKED_STAGES:
        return True
    return bool(receipt.written_ids) or is_legitimate_noop(receipt.reason)


def lead_receipt_satisfies(receipt: StageReceipt | None) -> bool:
    """The lead stage's completion rule (PR-D3 (a)): see
    :func:`stage_receipt_satisfies`."""
    return stage_receipt_satisfies(receipt)


def lead_snapshot_id(decision_id: object, sequence: int) -> str:
    """The activity run id of a sprint's ``sequence``-th lead snapshot
    (``sprint_audit/lead.py:run_id_for``'s shape)."""
    return f"sprint-lead-{decision_id}-{sequence}"


def lead_snapshot_ids_from_entries(
    entries: Iterable[Any],
    *,
    tenant_id: object,
    project: str,
    decision_id: object,
) -> set[str]:
    """The lead store lookup for PR-D3b (i): run ids of the real lead
    SNAPSHOT entries recorded for exactly this (tenant, project,
    decision) scope. ``entries`` are ``sprint_lead`` activity entries;
    decision-section entries (``sprint-lead-<id>-decision-<n>``) are
    not snapshots and never resolve."""
    out: set[str] = set()
    for e in entries:
        if str(getattr(e, "decision_id", "")) != str(decision_id):
            continue
        if getattr(e, "project", None) != project:
            continue
        entry_tenant = getattr(e, "tenant_id", None)
        if (
            tenant_id is not None
            and entry_tenant is not None
            and str(entry_tenant) != str(tenant_id)
        ):
            continue
        if (getattr(e, "extra", None) or {}).get("section", "snapshot") != "snapshot":
            continue
        run_id = getattr(e, "run_id", None)
        if isinstance(run_id, str) and run_id:
            out.add(run_id)
    return out


def written_ids_link_lead(
    written_ids: Sequence[str],
    decision_id: object,
    *,
    known_lead_ids: Iterable[str] | None = None,
) -> bool:
    """Whether ``written_ids`` names a lead snapshot OF THIS sprint —
    the matched lead snapshot id the planning-release readers require
    (PR-D3 (a)), not merely a non-empty list or a callback success.

    PR-D3b (i): when ``known_lead_ids`` is supplied (the lead store's
    snapshot ids for this exact tenant/project/decision scope, see
    :func:`lead_snapshot_ids_from_entries`), a claimed id must RESOLVE
    to a real snapshot in that set — the ``sprint-lead-<decision>-``
    prefix alone verifies nothing, so a fabricated id releases
    nothing. Without a lookup the prefix shape is all that can be
    checked (legacy/test callers only; production readers always pass
    the lookup, and an empty lookup fails closed)."""
    prefix = f"sprint-lead-{decision_id}-"
    if known_lead_ids is not None:
        known = set(known_lead_ids)
        return any(isinstance(w, str) and w.startswith(prefix) and w in known for w in written_ids)
    return any(isinstance(w, str) and w.startswith(prefix) for w in written_ids)


class ReceiptStore(Protocol):
    def put(self, receipt: StageReceipt) -> StageReceipt: ...

    def latest(
        self,
        *,
        tenant_id: str,
        project: str,
        decision_id: str,
        window_start: datetime,
        phase: str,
        stage: str,
    ) -> StageReceipt | None: ...

    def all_for(self, *, tenant_id: str, project: str, decision_id: str) -> list[StageReceipt]: ...


class InMemoryReceiptStore:
    """Append-only receipt log; the latest receipt per key wins."""

    def __init__(self) -> None:
        self._rows: list[StageReceipt] = []
        self._lock = threading.Lock()

    def put(self, receipt: StageReceipt) -> StageReceipt:
        with self._lock:
            self._rows.append(receipt)
            return receipt

    def latest(
        self,
        *,
        tenant_id: str,
        project: str,
        decision_id: str,
        window_start: datetime,
        phase: str,
        stage: str,
    ) -> StageReceipt | None:
        key = (tenant_id, project, decision_id, window_start.isoformat(), phase, stage)
        with self._lock:
            rows = [r for r in self._rows if r.key == key]
        return rows[-1] if rows else None

    def all_for(self, *, tenant_id: str, project: str, decision_id: str) -> list[StageReceipt]:
        with self._lock:
            return [
                r
                for r in self._rows
                if (r.tenant_id, r.project, r.decision_id) == (tenant_id, project, decision_id)
            ]


# ---- the one durable claim (D-D2 / A8) --------------------------------------------


@dataclass
class Claim:
    tenant_id: str
    project: str
    decision_id: str
    window_start: datetime
    holder: str
    fencing: int
    touched: bool = False
    acquired_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))
    expires_at: datetime = field(default_factory=lambda: datetime.now(tz=UTC))

    @property
    def key(self) -> tuple[str, str, str, str]:
        return (self.tenant_id, self.project, self.decision_id, self.window_start.isoformat())


class ClaimStore(Protocol):
    def acquire(
        self,
        *,
        tenant_id: str,
        project: str,
        decision_id: str,
        window_start: datetime,
        holder: str,
        now: datetime,
        ttl: timedelta = CLAIM_TTL,
    ) -> Claim | None: ...

    def mark_touched(self, claim: Claim) -> bool: ...

    def assert_holder(self, claim: Claim) -> bool: ...

    def release(self, claim: Claim) -> bool: ...


class InMemoryClaimStore:
    """Transactional claim semantics in-process: one lock, one holder,
    fencing token incremented on every takeover, TTL only for untouched
    claims. Mirrors :class:`PostgresClaimStore` exactly."""

    def __init__(self) -> None:
        self._claims: dict[tuple[str, str, str, str], Claim] = {}
        self._lock = threading.Lock()

    def acquire(
        self,
        *,
        tenant_id: str,
        project: str,
        decision_id: str,
        window_start: datetime,
        holder: str,
        now: datetime,
        ttl: timedelta = CLAIM_TTL,
    ) -> Claim | None:
        key = (tenant_id, project, decision_id, window_start.isoformat())
        with self._lock:
            current = self._claims.get(key)
            if current is not None:
                if current.holder == holder:
                    return current
                # TTL frees only an UNTOUCHED claim (A8). A touched claim's
                # external writes must be reconciled before reacquire, so
                # expiry alone never frees it.
                if current.touched or current.expires_at > now:
                    return None
                fencing = current.fencing + 1
            else:
                fencing = 1
            claim = Claim(
                tenant_id=tenant_id,
                project=project,
                decision_id=decision_id,
                window_start=window_start,
                holder=holder,
                fencing=fencing,
                acquired_at=now,
                expires_at=now + ttl,
            )
            self._claims[key] = claim
            return claim

    def _held(self, claim: Claim) -> bool:
        current = self._claims.get(claim.key)
        return (
            current is not None
            and current.holder == claim.holder
            and current.fencing == claim.fencing
        )

    def mark_touched(self, claim: Claim) -> bool:
        with self._lock:
            if not self._held(claim):
                return False
            self._claims[claim.key].touched = True
            return True

    def assert_holder(self, claim: Claim) -> bool:
        with self._lock:
            return self._held(claim)

    def release(self, claim: Claim) -> bool:
        with self._lock:
            if not self._held(claim):
                return False
            del self._claims[claim.key]
            return True


class PostgresClaimStore:
    """The claim against a real database (migration 0058).

    Acquire is a single INSERT … ON CONFLICT statement: a fresh key is
    taken atomically; an expired UNTOUCHED claim is taken over in the
    same statement with the fencing token incremented; anything else
    loses. Unreadable ⇒ acquire fails (never "empty"), the opposite of
    ``MergeSlotStore``."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self) -> Any:
        import psycopg

        return psycopg.connect(self._dsn)

    def acquire(
        self,
        *,
        tenant_id: str,
        project: str,
        decision_id: str,
        window_start: datetime,
        holder: str,
        now: datetime,
        ttl: timedelta = CLAIM_TTL,
    ) -> Claim | None:
        expires = now + ttl
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sprint_close_claims
                    (tenant_id, project, decision_id, window_start,
                     holder, fencing, touched, acquired_at, expires_at)
                VALUES (%s, %s, %s, %s, %s, 1, FALSE, %s, %s)
                ON CONFLICT (tenant_id, project, decision_id, window_start)
                DO UPDATE SET holder = EXCLUDED.holder,
                              fencing = sprint_close_claims.fencing + 1,
                              touched = FALSE,
                              acquired_at = EXCLUDED.acquired_at,
                              expires_at = EXCLUDED.expires_at
                WHERE sprint_close_claims.touched = FALSE
                  AND sprint_close_claims.expires_at <= EXCLUDED.acquired_at
                  AND sprint_close_claims.holder <> EXCLUDED.holder
                RETURNING fencing
                """,
                (tenant_id, project, decision_id, window_start, holder, now, expires),
            )
            row = cur.fetchone()
            if row is None:
                # Either a live claim blocks us, or WE already hold it:
                # re-read to distinguish (same-holder reacquire is a no-op).
                cur.execute(
                    "SELECT holder, fencing, touched, acquired_at, expires_at "
                    "FROM sprint_close_claims WHERE tenant_id=%s AND project=%s "
                    "AND decision_id=%s AND window_start=%s",
                    (tenant_id, project, decision_id, window_start),
                )
                held = cur.fetchone()
                if held is None or held[0] != holder:
                    return None
                return Claim(
                    tenant_id=tenant_id,
                    project=project,
                    decision_id=decision_id,
                    window_start=window_start,
                    holder=holder,
                    fencing=int(held[1]),
                    touched=bool(held[2]),
                    acquired_at=held[3],
                    expires_at=held[4],
                )
        return Claim(
            tenant_id=tenant_id,
            project=project,
            decision_id=decision_id,
            window_start=window_start,
            holder=holder,
            fencing=int(row[0]),
            acquired_at=now,
            expires_at=expires,
        )

    def mark_touched(self, claim: Claim) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "UPDATE sprint_close_claims SET touched = TRUE WHERE tenant_id=%s "
                "AND project=%s AND decision_id=%s AND window_start=%s "
                "AND holder=%s AND fencing=%s",
                (
                    claim.tenant_id,
                    claim.project,
                    claim.decision_id,
                    claim.window_start,
                    claim.holder,
                    claim.fencing,
                ),
            )
            return cur.rowcount == 1

    def assert_holder(self, claim: Claim) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM sprint_close_claims WHERE tenant_id=%s AND project=%s "
                "AND decision_id=%s AND window_start=%s AND holder=%s AND fencing=%s",
                (
                    claim.tenant_id,
                    claim.project,
                    claim.decision_id,
                    claim.window_start,
                    claim.holder,
                    claim.fencing,
                ),
            )
            return cur.fetchone() is not None

    def release(self, claim: Claim) -> bool:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "DELETE FROM sprint_close_claims WHERE tenant_id=%s AND project=%s "
                "AND decision_id=%s AND window_start=%s AND holder=%s AND fencing=%s",
                (
                    claim.tenant_id,
                    claim.project,
                    claim.decision_id,
                    claim.window_start,
                    claim.holder,
                    claim.fencing,
                ),
            )
            return cur.rowcount == 1


class PostgresReceiptStore:
    """Stage receipts against a real database (migration 0058)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self) -> Any:
        import psycopg

        return psycopg.connect(self._dsn)

    def put(self, receipt: StageReceipt) -> StageReceipt:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sprint_close_receipts (tenant_id, project, decision_id, "
                "window_start, window_end, phase, stage, outcome, reason, written_ids, "
                "failure, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    receipt.tenant_id,
                    receipt.project,
                    receipt.decision_id,
                    receipt.window_start,
                    receipt.window_end,
                    receipt.phase,
                    receipt.stage,
                    receipt.outcome,
                    receipt.reason,
                    json.dumps(receipt.written_ids),
                    json.dumps(receipt.failure) if receipt.failure else None,
                    receipt.created_at,
                ),
            )
        return receipt

    def latest(
        self,
        *,
        tenant_id: str,
        project: str,
        decision_id: str,
        window_start: datetime,
        phase: str,
        stage: str,
    ) -> StageReceipt | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, decision_id, window_start, window_end, "
                "phase, stage, outcome, reason, written_ids, failure, created_at "
                "FROM sprint_close_receipts WHERE tenant_id=%s AND project=%s AND "
                "decision_id=%s AND window_start=%s AND phase=%s AND stage=%s "
                "ORDER BY seq DESC LIMIT 1",
                (tenant_id, project, decision_id, window_start, phase, stage),
            )
            row = cur.fetchone()
        return _receipt_from_row(row) if row else None

    def all_for(self, *, tenant_id: str, project: str, decision_id: str) -> list[StageReceipt]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT tenant_id, project, decision_id, window_start, window_end, "
                "phase, stage, outcome, reason, written_ids, failure, created_at "
                "FROM sprint_close_receipts WHERE tenant_id=%s AND project=%s AND "
                "decision_id=%s ORDER BY seq",
                (tenant_id, project, decision_id),
            )
            rows = cur.fetchall()
        return [_receipt_from_row(r) for r in rows]


def _receipt_from_row(row: Sequence[Any]) -> StageReceipt:
    written = row[9] if isinstance(row[9], list) else json.loads(row[9] or "[]")
    failure = row[10] if isinstance(row[10], dict) else (json.loads(row[10]) if row[10] else None)
    return StageReceipt(
        tenant_id=row[0],
        project=row[1],
        decision_id=row[2],
        window_start=row[3],
        window_end=row[4],
        phase=row[5],
        stage=row[6],
        outcome=row[7],
        reason=row[8],
        written_ids=list(written),
        failure=failure,
        created_at=row[11],
    )


# ---- terminal floor receipt + fulfillments (D-D4) ---------------------------------


class TerminalReceipt(BaseModel):
    """One sprint's terminal close record. Frozen: first write wins and
    no later sweep rewrites it. ``kind`` is ``floor`` for the verified
    at-close receipt, ``unverified`` for the audit give-up exit (A3 —
    never a planning release), and ``legacy_backfill`` for pre-machinery
    sprints (evidence UNKNOWN)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    kind: Literal["floor", "unverified", "legacy_backfill"] = "floor"
    tenant_id: str
    project: str
    decision_id: str
    sprint_number: int | None = None
    cutoff: datetime
    verdict: str | None = None
    crew_ready: int = 0
    merged: int = 0
    target: int = 0
    basis: str | None = None
    # Per counted PR: number, reviewed head and merge SHA recorded
    # SEPARATELY (A10), merge time, and per-field as-of evidence state.
    prs: list[dict[str, Any]] = Field(default_factory=list)
    # As-of evidence: field name -> "verified" | "unverified" (A10). A
    # grace-visit read of current state cannot verify an as-of field.
    evidence: dict[str, str] = Field(default_factory=dict)
    consent_asof: str = "unverified"
    per_order: list[dict[str, Any]] = Field(default_factory=list)
    machinery_blocked: list[dict[str, Any]] = Field(default_factory=list)
    owner_touches: dict[str, Any] = Field(default_factory=dict)
    releases_planning: bool = False
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


def terminal_receipt_id(tenant_id: str, project: str, decision_id: str) -> str:
    return str(uuid5(NAMESPACE_URL, f"minions:close-terminal:{tenant_id}:{project}:{decision_id}"))


class Fulfillment(BaseModel):
    """An append-only late-merge fulfillment/correction record (D-C4 /
    D-D4). Identity is (decision, PR, head at merge): one merge, one
    record, one credit — a re-observation appends nothing."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    project: str
    decision_id: str
    pr_number: int
    head_at_merge: str = ""
    merge_sha: str = ""
    merged_at: datetime | None = None
    terminal_receipt_id: str = ""
    created_at: datetime = Field(default_factory=lambda: datetime.now(tz=UTC))


class TerminalStore(Protocol):
    def put_terminal(self, receipt: TerminalReceipt) -> TerminalReceipt: ...

    def terminal_for(
        self, *, tenant_id: str, project: str, decision_id: str
    ) -> TerminalReceipt | None: ...

    def put_fulfillment(self, record: Fulfillment) -> Fulfillment | None: ...

    def fulfillments_for(
        self, *, tenant_id: str, project: str, decision_id: str
    ) -> list[Fulfillment]: ...


class InMemoryTerminalStore:
    def __init__(self) -> None:
        self._terminal: dict[tuple[str, str, str], TerminalReceipt] = {}
        self._fulfillments: dict[tuple[str, str, str, int, str], Fulfillment] = {}
        self._lock = threading.Lock()

    def put_terminal(self, receipt: TerminalReceipt) -> TerminalReceipt:
        key = (receipt.tenant_id, receipt.project, receipt.decision_id)
        with self._lock:
            existing = self._terminal.get(key)
            if existing is not None:
                return existing  # immutable: first write wins, byte-identical
            self._terminal[key] = receipt
            return receipt

    def terminal_for(
        self, *, tenant_id: str, project: str, decision_id: str
    ) -> TerminalReceipt | None:
        with self._lock:
            return self._terminal.get((tenant_id, project, decision_id))

    def put_fulfillment(self, record: Fulfillment) -> Fulfillment | None:
        key = (
            record.tenant_id,
            record.project,
            record.decision_id,
            record.pr_number,
            record.head_at_merge,
        )
        with self._lock:
            if key in self._fulfillments:
                return None
            self._fulfillments[key] = record
            return record

    def fulfillments_for(
        self, *, tenant_id: str, project: str, decision_id: str
    ) -> list[Fulfillment]:
        with self._lock:
            return [
                f
                for k, f in self._fulfillments.items()
                if k[:3] == (tenant_id, project, decision_id)
            ]


class PostgresTerminalStore:
    """Terminal receipts + fulfillments against a real DB (migration 0058)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self) -> Any:
        import psycopg

        return psycopg.connect(self._dsn)

    def put_terminal(self, receipt: TerminalReceipt) -> TerminalReceipt:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sprint_close_terminal (tenant_id, project, decision_id, "
                "receipt_id, kind, payload) VALUES (%s,%s,%s,%s,%s,%s) "
                "ON CONFLICT (tenant_id, project, decision_id) DO NOTHING",
                (
                    receipt.tenant_id,
                    receipt.project,
                    receipt.decision_id,
                    receipt.id,
                    receipt.kind,
                    receipt.model_dump_json(),
                ),
            )
        existing = self.terminal_for(
            tenant_id=receipt.tenant_id,
            project=receipt.project,
            decision_id=receipt.decision_id,
        )
        assert existing is not None
        return existing

    def terminal_for(
        self, *, tenant_id: str, project: str, decision_id: str
    ) -> TerminalReceipt | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM sprint_close_terminal WHERE tenant_id=%s "
                "AND project=%s AND decision_id=%s",
                (tenant_id, project, decision_id),
            )
            row = cur.fetchone()
        if row is None:
            return None
        payload = row[0] if isinstance(row[0], dict) else json.loads(row[0])
        return TerminalReceipt.model_validate(payload)

    def put_fulfillment(self, record: Fulfillment) -> Fulfillment | None:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO sprint_close_fulfillments (tenant_id, project, "
                "decision_id, pr_number, head_at_merge, payload) VALUES "
                "(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING pr_number",
                (
                    record.tenant_id,
                    record.project,
                    record.decision_id,
                    record.pr_number,
                    record.head_at_merge,
                    record.model_dump_json(),
                ),
            )
            return record if cur.fetchone() is not None else None

    def fulfillments_for(
        self, *, tenant_id: str, project: str, decision_id: str
    ) -> list[Fulfillment]:
        with self._connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM sprint_close_fulfillments WHERE tenant_id=%s "
                "AND project=%s AND decision_id=%s ORDER BY created_at",
                (tenant_id, project, decision_id),
            )
            rows = cur.fetchall()
        return [
            Fulfillment.model_validate(r[0] if isinstance(r[0], dict) else json.loads(r[0]))
            for r in rows
        ]


# ---- per-order close report (D-D5 / D-D8) ------------------------------------------


def per_order_report(
    *,
    decision: Decision,
    tasks: Sequence[Task],
    prs: Sequence[SprintPR],
    pr_facts: Mapping[int, Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Each merged PR against its work order (D-D5): the order it traces
    to, what the order asked for, and what the diff actually was under
    ``judge_pr`` — a doc-only PR under a code title reads as doc-only,
    not as its title."""
    by_id = {str(t.id): t for t in tasks}
    out: list[dict[str, Any]] = []
    for pr in prs:
        if not pr.merged:
            continue
        task = by_id.get(pr.task_id) if pr.task_id else None
        fact = judge_pr(pr, task.category if task is not None else None)
        entry: dict[str, Any] = {
            "pr_number": pr.number,
            "task_id": pr.task_id,
            # #826 r4 (Dot): the order's PR identity frozen at close, so a
            # later correction of the task's projection never rewrites it.
            "pr_url": task.pr_url if task is not None else None,
            "order_title": task.title if task is not None else None,
            "order_category": task.category if task is not None else None,
            "classes": list(fact.classes),
            "lines": fact.lines,
            "meaningful": fact.meaningful,
            "classification": fact.why,
        }
        if pr_facts and pr.number in pr_facts:
            entry.update(dict(pr_facts[pr.number]))
        out.append(entry)
    return out


def learnable_tasks(tasks: Sequence[Task]) -> list[Task]:
    """Tasks the learning stage may learn from: machinery-blocked
    orders are excluded (A11) — they are recorded apart on the close
    report, never as crew-failure learning rows."""
    return [t for t in tasks if not (t.status == "blocked" and is_machinery_block(t))]


def machinery_blocked_orders(tasks: Sequence[Task]) -> list[dict[str, Any]]:
    """Orders blocked by product machinery, recorded APART from crew
    errors (A11): they are not crew failures and must not be learned as
    crew-failure rows by the floor/lead learning stage."""
    from minions.learning.sprint_close import blocked_reason_code

    return [
        {
            "task_id": str(t.id),
            "title": t.title,
            "reason_code": blocked_reason_code(t),
            "blocked_by": "machinery",
        }
        for t in tasks
        if t.status == "blocked" and is_machinery_block(t)
    ]


def owner_touches_for_sprint(
    *, decision: Decision, tasks: Sequence[Task], questions: Sequence[QuestionRecord]
) -> dict[str, Any]:
    """Owner touches recorded on the sprint they BELONG to (D-D5), bound by
    the lead record's exact identity chain (#826 r2): this project, and
    either a stamp of THIS decision or an exact PR identity (repo, number
    and URL) of one of this sprint's own tasks. A bare PR number, or a
    question stamped with another decision, never binds. Delivered asks
    and the owner's answers are counted apart from withdrawn asks, the
    sprint review, unsent asks and the crew's own questions."""
    from minions.sprint_audit.lead import _question_scoped_to_sprint
    from minions.sprint_audit.touches import classify, is_owner_touch, touch_counts

    mine = [q for q in questions if _question_scoped_to_sprint(q, decision=decision, tasks=tasks)]
    touches = [q for q in mine if is_owner_touch(q)]
    counts = touch_counts(mine)
    return {
        "total": len(touches),
        "answered": sum(1 for q in touches if classify(q) == "owner_answered"),
        "asked": counts["owner_asked"],
        "question_ids": [str(q.id) for q in touches],
        "unsent_owner_asks": counts["owner_undelivered"],
        "withdrawn": counts["withdrawn"],
        "sprint_review": counts["sprint_review"],
        "crew_questions": counts["crew"],
        "counted": "sprint_bound_owner_questions",
    }


def build_terminal_receipt(
    *,
    decision: Decision,
    window: SprintWindow,
    floor: Any,
    tasks: Sequence[Task],
    prs: Sequence[SprintPR],
    questions: Sequence[QuestionRecord] = (),
    pr_facts: Mapping[int, Mapping[str, Any]] | None = None,
    evidence: Mapping[str, str] | None = None,
    consent_asof: str = "unverified",
    now: datetime | None = None,
) -> TerminalReceipt:
    """Freeze the at-close floor receipt as of the window-end cutoff.

    Only PRs whose GitHub merge time is ≤ cutoff are counted; a PR with
    no timestamped merge time cannot be placed at-or-before the cutoff
    and is excluded (never back-dated). Per-PR as-of fields come only
    from the pinned ``pr_facts`` snapshot the caller gathered; anything
    absent is recorded ``unverified`` (A10). Merge SHA and the original
    reviewed head are recorded SEPARATELY."""
    cutoff = window.end
    facts = pr_facts or {}
    counted: list[dict[str, Any]] = []
    merged_numbers: set[int] = set()
    for pr in prs:
        if not pr.merged:
            continue
        f = facts.get(pr.number, {})
        merged_at = f.get("merged_at")
        if isinstance(merged_at, datetime) and merged_at > cutoff:
            continue  # a late merge: fulfillment channel, never this receipt
        if merged_at is None and f.get("merged_at_evidence") != "verified":
            continue  # no timestamped evidence it merged by the cutoff
        merged_numbers.add(pr.number)
        counted.append(
            {
                "pr_number": pr.number,
                "reviewed_head": f.get("reviewed_head"),
                "merge_sha": f.get("merge_sha"),
                "merged_at": merged_at.isoformat() if isinstance(merged_at, datetime) else None,
                "checks_pass": f.get("checks_pass"),
                "approval": f.get("approval"),
                "evidence": f.get("evidence", "unverified"),
            }
        )
    crew_ready = getattr(floor, "crew_ready", 0) if floor is not None else 0
    merged_count = len(merged_numbers) if floor is None else getattr(floor, "merged", 0)
    return TerminalReceipt(
        id=terminal_receipt_id(decision.tenant_id or "", decision.project, str(decision.id)),
        kind="floor",
        tenant_id=decision.tenant_id or "",
        project=decision.project,
        decision_id=str(decision.id),
        sprint_number=decision.sprint_number,
        cutoff=cutoff,
        verdict=getattr(floor, "verdict", None) if floor is not None else None,
        crew_ready=crew_ready,
        merged=merged_count,
        target=getattr(floor, "target", 0) if floor is not None else 0,
        basis=getattr(floor, "basis", None) if floor is not None else None,
        prs=counted,
        evidence=dict(evidence or {}),
        consent_asof=consent_asof,
        per_order=per_order_report(decision=decision, tasks=tasks, prs=prs, pr_facts=facts),
        machinery_blocked=machinery_blocked_orders(tasks),
        owner_touches=owner_touches_for_sprint(decision=decision, tasks=tasks, questions=questions),
        releases_planning=True,
        created_at=now or datetime.now(tz=UTC),
    )


# ---- coverage (D-D6) -----------------------------------------------------------------


def eligible_candidates(
    decisions: Iterable[Decision],
    *,
    has_terminal: Callable[[Decision], bool],
    per_visit: int = DEFAULT_PER_VISIT,
) -> list[Decision]:
    """ALL unclosed eligible decisions for one (tenant, project) pass,
    oldest first, bounded per visit. The bound is a fair rate limit: a
    backlog drains over successive visits, it does not stampede and no
    extra jobs fire to drain it."""
    from minions.models.decision import DecisionStatus

    eligible = [
        d
        for d in decisions
        if isinstance(d.sprint_number, int)
        and d.status in (DecisionStatus.APPROVED, DecisionStatus.EXECUTED)
        and not has_terminal(d)
    ]
    eligible.sort(key=lambda d: (d.sprint_number or 0, d.created_at))
    return eligible[:per_visit]


# ---- the pass itself -------------------------------------------------------------------


class RetroHook(Protocol):
    """The K-4 retro, called after the terminal floor receipt exists."""

    def at_close(
        self,
        ctx: CloseContext,
        receipt: TerminalReceipt,
        fulfillments: Sequence[Fulfillment],
        stages: Mapping[str, StageReceipt],
        holds: Callable[[], bool],
    ) -> str: ...


@dataclass(frozen=True)
class StageResult:
    outcome: str = "evaluated"
    reason: str = ""
    written_ids: tuple[str, ...] = ()


#: A stage function: deterministic, no LLM. Raises on failure — the pass
#: writes the failure receipt before anything is suppressed.
StageFn = Callable[["CloseContext"], StageResult]


@dataclass
class CloseContext:
    decision: Decision
    window: SprintWindow
    phase: str
    visit: str
    now: datetime
    claim: Claim


@dataclass
class CloseDeps:
    """Everything the pass needs, injected. Stage functions default to
    no-op ``evaluated`` so wiring (and tests) supply only what exists;
    production wiring lives in ``scheduled/sprint_close.py``. There is
    deliberately NO engineer-run dependency: the pass is independent of
    engineer-run success by construction (A5)."""

    receipts: ReceiptStore
    claims: ClaimStore
    terminal: TerminalStore
    stages: Mapping[str, StageFn] = field(default_factory=dict)
    tasks_for: Callable[[Decision], Sequence[Task]] = lambda _d: ()
    questions: Sequence[QuestionRecord] = ()
    save_question: Callable[[QuestionRecord], Any] | None = None
    # (has_audit_row, attempts) for the audit give-up exit (A3).
    audit_state_for: Callable[[Decision], tuple[bool, int]] = lambda _d: (False, 0)
    # Terminal floor receipt builder for the floor stage; None leaves
    # the receipt to the caller's own floor wiring.
    terminal_receipt_for: Callable[[CloseContext], TerminalReceipt | None] | None = None
    # PRs merged after the terminal receipt's cutoff, for fulfillments.
    late_merges_for: Callable[[Decision, TerminalReceipt], Sequence[Fulfillment]] = lambda _d, _r: ()
    # How many close attempts this sprint has already had (PR-D3 (d)):
    # at MAX_CLOSE_ATTEMPTS a grace visit lands the unverified exit.
    close_attempts_for: Callable[[Decision], int] = lambda _d: 0
    # Correct the learning facts a late merge falsified (PR-D3 (b)):
    # given the decision + the fulfillment just appended, supersede the
    # affected learning rows and return the new row ids. The terminal
    # receipt itself is NEVER rewritten — corrections append.
    learning_correction_for: Callable[[Decision, Fulfillment], Sequence[str]] | None = None
    # company-knowledge K-4: the retro, written after the terminal floor
    # receipt exists. It never raises into the pass and never holds,
    # reopens or delays the close; None leaves the close as it was.
    retro: RetroHook | None = None
    per_visit: int = DEFAULT_PER_VISIT
    holder: str = "sprint_close"


@dataclass
class VisitReport:
    visited: list[str] = field(default_factory=list)
    skipped_claim: list[str] = field(default_factory=list)
    receipts_written: list[StageReceipt] = field(default_factory=list)
    terminal_written: list[str] = field(default_factory=list)
    fulfillments_written: list[str] = field(default_factory=list)
    learning_corrections: list[str] = field(default_factory=list)
    questions_filed: list[str] = field(default_factory=list)
    retros: list[str] = field(default_factory=list)


def _failure_receipt(
    deps: CloseDeps, ctx: CloseContext, stage: str, exc: BaseException, step: str
) -> StageReceipt:
    """A stage failure becomes a VISIBLE failure receipt (D-D4) —
    (stage, error kind, step) in the ``runs/model.py:Failure`` shape —
    written before any suppression. Kind is machinery: a close-stage
    raise is our side breaking, never the crew's work failing."""
    failure = Failure(
        step=step or stage, kind="machinery", summary=f"{type(exc).__name__}: {exc}"[:300]
    )
    receipt = StageReceipt(
        tenant_id=ctx.decision.tenant_id or "",
        project=ctx.decision.project,
        decision_id=str(ctx.decision.id),
        window_start=ctx.window.start,
        window_end=ctx.window.end,
        phase=ctx.phase,
        stage=stage,
        outcome="failed",
        reason=failure.summary,
        failure=failure.model_dump(mode="json"),
        created_at=ctx.now,
    )
    return deps.receipts.put(receipt)


def _receipt(deps: CloseDeps, ctx: CloseContext, stage: str, result: StageResult) -> StageReceipt:
    return deps.receipts.put(
        StageReceipt(
            tenant_id=ctx.decision.tenant_id or "",
            project=ctx.decision.project,
            decision_id=str(ctx.decision.id),
            window_start=ctx.window.start,
            window_end=ctx.window.end,
            phase=ctx.phase,
            stage=stage,
            outcome=result.outcome,
            reason=result.reason,
            written_ids=list(result.written_ids),
            created_at=ctx.now,
        )
    )


def _already_filed(questions: Sequence[QuestionRecord], decision: Decision, marker: str) -> bool:
    for q in questions:
        if str(q.related_decision_id) != str(decision.id):
            continue
        snap = q.filed_snapshot or {}
        if isinstance(snap, dict) and snap.get(marker):
            return True
    return False


def _file_owner_question(
    deps: CloseDeps,
    report: VisitReport,
    *,
    decision: Decision,
    marker: str,
    text: str,
    why: str,
    now: datetime,
) -> None:
    """File exactly ONE owner question for this sprint + marker: the
    already-filed check (questions on record + this visit's filings)
    makes retries and grace visits duplicate nothing."""
    if deps.save_question is None:
        return
    if _already_filed(deps.questions, decision, marker):
        return
    if any(qid.startswith(f"{marker}:") for qid in report.questions_filed):
        return
    from minions.questions.ask import ask, blocks_decision

    q = ask(
        project=decision.project,
        asker_role="crew",
        asker_agent_id=f"crew@{decision.project}",
        question=text.format(n=decision.sprint_number),
        why=why,
        default="Planning stays blocked for this project until you answer.",
        blocks=blocks_decision(decision.id),
        related_decision_id=decision.id,
        authority="owner",
        created_at=now,
        filed_snapshot={marker: True, "decision_id": str(decision.id)},
    )
    deps.save_question(q)
    report.questions_filed.append(f"{marker}:{decision.id}")


def _run_chain(deps: CloseDeps, ctx: CloseContext, report: VisitReport) -> None:
    """Run the chain for one sprint under its claim. Partial completion
    is the normal retry shape: stop at the failed stage, keep the
    receipts already written, resume at the first unreceipted stage on
    the next visit."""
    d = ctx.decision
    for stage in STAGES:
        latest = deps.receipts.latest(
            tenant_id=d.tenant_id or "",
            project=d.project,
            decision_id=str(d.id),
            window_start=ctx.window.start,
            phase=ctx.phase,
            stage=stage,
        )
        if stage_receipt_satisfies(latest):
            continue
        fn = deps.stages.get(stage)
        try:
            result = fn(ctx) if fn is not None else StageResult()
            if stage == "floor" and ctx.phase == "terminal" and deps.terminal_receipt_for:
                receipt = deps.terminal_receipt_for(ctx)
                if receipt is not None:
                    stored = deps.terminal.put_terminal(receipt)
                    if stored.id == receipt.id and stored.created_at == receipt.created_at:
                        report.terminal_written.append(stored.id)
                    result = StageResult(
                        outcome=result.outcome,
                        reason=result.reason,
                        written_ids=(*result.written_ids, stored.id),
                    )
            # Fencing check at commit (A8): if we lost the claim
            # mid-stage, the stage's receipt is NOT committed.
            if not deps.claims.assert_holder(ctx.claim):
                report.skipped_claim.append(str(d.id))
                return
        except Exception as exc:  # noqa: BLE001 - receipt first, then continue
            report.receipts_written.append(_failure_receipt(deps, ctx, stage, exc, stage))
            return  # resume at this stage on the grace visit
        report.receipts_written.append(_receipt(deps, ctx, stage, result))


def _write_unverified_exit(
    deps: CloseDeps, ctx: CloseContext, report: VisitReport, *, why: str
) -> bool:
    """Write the terminal UNVERIFIED close receipt (never a planning
    release) + exactly one owner release question. Returns False when a
    terminal receipt already exists (the exit never rewrites one)."""
    d = ctx.decision
    if deps.terminal.terminal_for(
        tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
    ):
        return False
    receipt = TerminalReceipt(
        id=terminal_receipt_id(d.tenant_id or "", d.project, str(d.id)),
        kind="unverified",
        tenant_id=d.tenant_id or "",
        project=d.project,
        decision_id=str(d.id),
        sprint_number=d.sprint_number,
        cutoff=ctx.window.end,
        verdict="unverified",
        evidence={"github": "unverified"},
        releases_planning=False,
        created_at=ctx.now,
    )
    deps.terminal.put_terminal(receipt)
    report.terminal_written.append(receipt.id)
    _file_owner_question(
        deps,
        report,
        decision=d,
        marker=RELEASE_QUESTION_MARKER,
        text=RELEASE_QUESTION_TEXT,
        why=why,
        now=ctx.now,
    )
    return True


def _audit_give_up_exit(deps: CloseDeps, ctx: CloseContext, report: VisitReport) -> bool:
    """A3: after audit give-up (MAX_ATTEMPTS exhausted, no audit row),
    write the terminal UNVERIFIED close receipt — which never releases
    anything — and file exactly one owner release question. Returns
    True when this exit handled the sprint. While retries remain the
    per-stage FAILURE receipt is the record; the two kinds never
    coexist for the same sprint state."""
    from minions.sprint_audit.close import MAX_ATTEMPTS

    d = ctx.decision
    has_row, attempts = deps.audit_state_for(d)
    if has_row or attempts < MAX_ATTEMPTS:
        return False
    if deps.terminal.terminal_for(
        tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
    ):
        return True
    _write_unverified_exit(
        deps,
        ctx,
        report,
        why=(
            "The close pass could not read GitHub for this sprint after "
            "repeated attempts, so its close is unverified and planning "
            "stays blocked until you release it."
        ),
    )
    return True


def _sprint_counts_closed(deps: CloseDeps, ctx: CloseContext) -> bool:
    """Whether this sprint's close counts CLOSED (PR-D3b (ii)): a
    terminal receipt exists, and for a floor receipt the terminal lead
    stage is satisfied too — the same rule ``run_close_visit``'s
    ``has_terminal`` applies. A lone floor receipt with an unfinished
    lead is a half-finished close, not a closed sprint."""
    d = ctx.decision
    receipt = deps.terminal.terminal_for(
        tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
    )
    if receipt is None:
        return False
    if receipt.kind != "floor":
        return True
    return lead_receipt_satisfies(
        deps.receipts.latest(
            tenant_id=d.tenant_id or "",
            project=d.project,
            decision_id=str(d.id),
            window_start=ctx.window.start,
            phase="terminal",
            stage="lead",
        )
    )


def _grace_attempts_exhausted_exit(deps: CloseDeps, ctx: CloseContext, report: VisitReport) -> bool:
    """PR-D3 (d): the grace retry is BOUNDED. Once a sprint's close
    attempts reach ``MAX_CLOSE_ATTEMPTS`` and it still has no terminal
    receipt, this visit lands the explicit unverified exit (scoped to
    THIS sprint: its machinery recovery is the owner's answer to the
    release question) instead of re-running the chain against the
    original, long-past cutoff forever. Fresh work elsewhere in the
    pass is untouched. Returns True when the exit handled the sprint.

    PR-D3b (ii): ANY terminal receipt no longer counts as handled —
    only a sprint ``closed_close_sprints`` would count closed (see
    :func:`_sprint_counts_closed`) ends the retries silently. A
    half-finished close (floor receipt, unfinished lead) lands the
    explicit exit instead: the existing terminal receipt is NEVER
    rewritten, so the exit is the one owner release question, filed
    here, and planning stays unreleased."""
    d = ctx.decision
    if deps.close_attempts_for(d) < MAX_CLOSE_ATTEMPTS:
        return False
    if _sprint_counts_closed(deps, ctx):
        return True
    why = (
        "The close pass retried this sprint's grace close "
        f"{MAX_CLOSE_ATTEMPTS} times without landing a verified "
        "close, so its close is recorded unverified and planning "
        "stays blocked until you release it."
    )
    if deps.terminal.terminal_for(
        tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
    ):
        # A terminal receipt exists but the close is not finished:
        # the receipt stays byte-identical; the unverified exit for
        # this sprint is the owner release question alone.
        _file_owner_question(
            deps,
            report,
            decision=d,
            marker=RELEASE_QUESTION_MARKER,
            text=RELEASE_QUESTION_TEXT,
            why=why,
            now=ctx.now,
        )
        return True
    _write_unverified_exit(deps, ctx, report, why=why)
    return True


def _late_merge_fulfillments(deps: CloseDeps, ctx: CloseContext, report: VisitReport) -> None:
    """Late merges append fulfillment records only: they never rewrite
    the terminal receipt, never double-count, never green the prior
    sprint (D-D4)."""
    d = ctx.decision
    receipt = deps.terminal.terminal_for(
        tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
    )
    if receipt is None or receipt.kind != "floor":
        return
    for record in deps.late_merges_for(d, receipt):
        if not record.head_at_merge or not record.merge_sha:
            # PR-D3b (iii): a late merge with no merge SHA or no head
            # read back from GitHub is an unverified candidate — it is
            # never appended as a fulfillment and never credited.
            logger.warning(
                "late-merge candidate for PR %s on sprint %s lacks a merge "
                "SHA or head; left unverified, not credited",
                record.pr_number,
                d.id,
            )
            continue
        if deps.terminal.put_fulfillment(record) is not None:
            report.fulfillments_written.append(f"{record.pr_number}:{record.head_at_merge}")
            # PR-D3 (b): the fulfillment credits the ORIGINAL decision;
            # the learning facts it falsified (e.g. an order recorded
            # as "ended as review" whose PR later merged) are corrected
            # by appending/superseding learning rows — the terminal
            # receipt above stays byte-identical.
            if deps.learning_correction_for is not None:
                try:
                    report.learning_corrections.extend(deps.learning_correction_for(d, record))
                except Exception:  # noqa: BLE001 - a correction failure never undoes the credit
                    logger.warning(
                        "learning correction failed for PR %s on sprint %s",
                        record.pr_number,
                        d.id,
                        exc_info=True,
                    )


def _retro(deps: CloseDeps, ctx: CloseContext, report: VisitReport) -> None:
    """K-4: the retro, after the terminal floor receipt exists. Never raises:
    its failure is the retro's own record, never the close's."""
    if deps.retro is None:
        return
    d = ctx.decision
    try:
        receipt = deps.terminal.terminal_for(
            tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
        )
        if receipt is None or receipt.kind != "floor":
            return
        stages: dict[str, StageReceipt] = {}
        for stage in ("floor", "lead"):
            latest = deps.receipts.latest(
                tenant_id=d.tenant_id or "",
                project=d.project,
                decision_id=str(d.id),
                window_start=ctx.window.start,
                phase="terminal",
                stage=stage,
            )
            if latest is not None:
                stages[stage] = latest
        # The retro is frozen once written, so it waits for the exact
        # terminal chain: a satisfied lead receipt for this window. Until
        # then it writes nothing; the close goes on as it would anyway.
        if not lead_receipt_satisfies(stages.get("lead")):
            report.retros.append(f"{d.id}:waiting_for_lead")
            return
        claim = ctx.claim

        def holds() -> bool:
            """The sprint's close claim is still this visit's. Checked at
            admission and again right before every frozen write."""
            try:
                return claim is not None and bool(deps.claims.assert_holder(claim))
            except Exception:  # noqa: BLE001 - an unreadable claim is not held
                return False

        if not holds():
            report.retros.append(f"{d.id}:claim_lost")
            return
        fulfillments = deps.terminal.fulfillments_for(
            tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
        )
        outcome = deps.retro.at_close(ctx, receipt, fulfillments, stages, holds)
    except Exception:  # noqa: BLE001 - the retro never takes down the close
        logger.warning("retro failed for sprint %s", d.id, exc_info=True)
        outcome = "error"
    report.retros.append(f"{d.id}:{outcome}")


def run_close_visit(
    *,
    deps: CloseDeps,
    decisions: Iterable[Decision],
    visit: str,
    now: datetime,
    window_for: Callable[[Decision], SprintWindow | None],
) -> VisitReport:
    """One close-pass visit for one (tenant, project) candidate set.

    The caller supplies the project's decisions; coverage is ALL
    unclosed eligible decisions, oldest first, bounded per visit
    (D-D6). A sprint whose claim is held is skipped VISIBLY (recorded
    in the report), never run concurrently. One sprint's failure never
    stops the visit's other sprints."""
    report = VisitReport()
    phase_hint: Phase = "midpoint" if visit == "midpoint" else "terminal"

    def has_terminal(d: Decision) -> bool:
        """Closed: a terminal receipt, and for a floor receipt a satisfied
        terminal lead stage. The floor stage writes the terminal receipt,
        so a later stage that failed is resumed on the next visit instead
        of being dropped with the sprint (planning release waits on the
        lead stage)."""
        receipt = deps.terminal.terminal_for(
            tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
        )
        if receipt is None:
            return False
        if receipt.kind != "floor":
            return True
        window = window_for(d)
        if window is None:
            return True
        return lead_receipt_satisfies(
            deps.receipts.latest(
                tenant_id=d.tenant_id or "",
                project=d.project,
                decision_id=str(d.id),
                window_start=window.start,
                phase="terminal",
                stage="lead",
            )
        )

    decisions = list(decisions)
    # PR-D3 (b): fulfillment sync for sprints ALREADY terminally closed.
    # eligible_candidates excludes them, so without this pass a merge
    # landing after the close visit that wrote the terminal receipt
    # would never be synced: the sync runs on every visit for closed
    # floor sprints (bounded per visit, under the sprint's claim),
    # appends fulfillments only, and never rewrites the receipt.
    sync_candidates = [d for d in decisions if has_terminal(d)]
    for d in sync_candidates[: deps.per_visit]:
        receipt = deps.terminal.terminal_for(
            tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
        )
        if receipt is None or receipt.kind != "floor":
            continue
        window = window_for(d)
        if window is None:
            continue
        try:
            claim = deps.claims.acquire(
                tenant_id=d.tenant_id or "",
                project=d.project,
                decision_id=str(d.id),
                window_start=window.start,
                holder=deps.holder,
                now=now,
            )
        except Exception:  # noqa: BLE001 - sync failure is narrow: this sprint only
            logger.warning("fulfillment sync claim failed for sprint %s", d.id, exc_info=True)
            report.skipped_claim.append(str(d.id))
            continue
        if claim is None:
            report.skipped_claim.append(str(d.id))
            continue
        ctx = CloseContext(
            decision=d, window=window, phase="terminal", visit=visit, now=now, claim=claim
        )
        try:
            _late_merge_fulfillments(deps, ctx, report)
        except Exception:  # noqa: BLE001 - one sprint never takes down the pass
            logger.warning("fulfillment sync failed for sprint %s", d.id, exc_info=True)
        finally:
            _retro(deps, ctx, report)
            try:
                deps.claims.release(claim)
            except Exception:  # noqa: BLE001
                logger.warning("close claim release failed for sprint %s", d.id, exc_info=True)

    candidates = eligible_candidates(decisions, has_terminal=has_terminal, per_visit=deps.per_visit)
    # Midpoint visits also consider sprints that already have a terminal
    # receipt? No: a terminal receipt ends the sprint's close. But a
    # midpoint visit for an in-window sprint (no terminal yet) is the
    # common case and is included above (has_terminal False).
    _ = phase_hint
    for d in candidates:
        window = window_for(d)
        if window is None:
            continue
        tenant = d.tenant_id or ""
        if visit == "midpoint" and now >= window.end:
            # A midpoint visit arriving after window end records
            # `missed` for the midpoint phase and adds no work (A6).
            ctx = CloseContext(
                decision=d,
                window=window,
                phase="midpoint",
                visit=visit,
                now=now,
                claim=None,  # type: ignore[arg-type]
            )
            for stage in STAGES:
                latest = deps.receipts.latest(
                    tenant_id=tenant,
                    project=d.project,
                    decision_id=str(d.id),
                    window_start=window.start,
                    phase="midpoint",
                    stage=stage,
                )
                if not receipt_satisfies(latest):
                    report.receipts_written.append(
                        _receipt(
                            deps,
                            ctx,
                            stage,
                            StageResult(
                                outcome="missed", reason="midpoint visit arrived after window end"
                            ),
                        )
                    )
            continue
        phase: Phase = "midpoint" if visit == "midpoint" else "terminal"
        # Steering (Dec 26): a claim failure — contention or a store
        # error — is VISIBLE and NARROW: a failure receipt for THIS
        # sprint, skipped this visit; every other sprint/tenant in the
        # pass proceeds. The pass never aborts fleet-wide on one claim.
        try:
            claim = deps.claims.acquire(
                tenant_id=tenant,
                project=d.project,
                decision_id=str(d.id),
                window_start=window.start,
                holder=deps.holder,
                now=now,
            )
        except Exception as exc:  # noqa: BLE001 - receipt first, then skip this sprint
            ctx0 = CloseContext(
                decision=d,
                window=window,
                phase=phase,
                visit=visit,
                now=now,
                claim=None,  # type: ignore[arg-type]
            )
            try:
                report.receipts_written.append(
                    _failure_receipt(deps, ctx0, "audit", exc, "claim_acquire")
                )
            except Exception:  # noqa: BLE001 - even the receipt store is down: log + skip
                logger.warning("close claim + receipt failed for sprint %s", d.id, exc_info=True)
            report.skipped_claim.append(str(d.id))
            continue
        if claim is None:
            report.skipped_claim.append(str(d.id))
            continue
        ctx = CloseContext(
            decision=d, window=window, phase=phase, visit=visit, now=now, claim=claim
        )
        try:
            deps.claims.mark_touched(claim)
            report.visited.append(str(d.id))
            if phase == "terminal" and _audit_give_up_exit(deps, ctx, report):
                continue
            if (
                phase == "terminal"
                and visit == "grace"
                and _grace_attempts_exhausted_exit(deps, ctx, report)
            ):
                continue
            _run_chain(deps, ctx, report)
            if phase == "terminal":
                _late_merge_fulfillments(deps, ctx, report)
        except Exception:  # noqa: BLE001 - one sprint never takes down the pass
            logger.warning("close visit failed for sprint %s", d.id, exc_info=True)
        finally:
            if phase == "terminal":
                _retro(deps, ctx, report)
            try:
                deps.claims.release(claim)
            except Exception:  # noqa: BLE001 - release failure is the TTL/reconcile path's job
                logger.warning("close claim release failed for sprint %s", d.id, exc_info=True)
    return report


def backfill_legacy_sprints(
    *,
    deps: CloseDeps,
    decisions: Iterable[Decision],
    has_audit_row: Callable[[Decision], bool],
    window_for: Callable[[Decision], SprintWindow | None],
    now: datetime,
    per_visit: int = DEFAULT_PER_VISIT,
) -> VisitReport:
    """Legacy backfill marks (item 10 / A7): sprints closed before this
    machinery — audit row exists, no floor/lead receipts, no terminal
    receipt — get a backfill close record whose evidence is UNKNOWN.
    Current settings/state are NEVER reconstructed as historical
    evidence and no receipts are fabricated. The bounded owner-reviewed
    release is filed as exactly one owner question per sprint (the
    same bounded shape as the A3 give-up question); PR-C's predicate
    consumes the mark + the owner's answer."""
    report = VisitReport()
    legacy = [
        d
        for d in decisions
        if isinstance(d.sprint_number, int)
        and has_audit_row(d)
        and deps.terminal.terminal_for(
            tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
        )
        is None
        and not deps.receipts.all_for(
            tenant_id=d.tenant_id or "", project=d.project, decision_id=str(d.id)
        )
    ]
    legacy.sort(key=lambda d: (d.sprint_number or 0, d.created_at))
    for d in legacy[:per_visit]:
        window = window_for(d)
        receipt = TerminalReceipt(
            id=terminal_receipt_id(d.tenant_id or "", d.project, str(d.id)),
            kind="legacy_backfill",
            tenant_id=d.tenant_id or "",
            project=d.project,
            decision_id=str(d.id),
            sprint_number=d.sprint_number,
            cutoff=window.end if window is not None else d.created_at,
            verdict=None,
            evidence={"floor": "UNKNOWN", "lead": "UNKNOWN", "consent": "UNKNOWN"},
            consent_asof="UNKNOWN",
            releases_planning=False,
            created_at=now,
        )
        deps.terminal.put_terminal(receipt)
        report.terminal_written.append(receipt.id)
        report.visited.append(str(d.id))
        _file_owner_question(
            deps,
            report,
            decision=d,
            marker=LEGACY_QUESTION_MARKER,
            text=LEGACY_QUESTION_TEXT,
            why=(
                "This sprint closed before close receipts existed, so its "
                "close evidence is marked UNKNOWN rather than reconstructed "
                "from current settings. Planning stays blocked until you "
                "release it."
            ),
            now=now,
        )
    return report


def close_report_lines(receipt: TerminalReceipt) -> list[str]:
    """The close report's headline lines: ``crew_ready`` and ``merged``
    as two LABELLED figures (owner-ready ≠ shipped), owner touches,
    and unverified evidence named (D-D4)."""
    lines = [
        f"{receipt.crew_ready} ready · {receipt.merged} merged",
        f"owner touches: {receipt.owner_touches.get('total', 0)}",
    ]
    unverified = [k for k, v in receipt.evidence.items() if v != "verified"]
    if receipt.consent_asof != "verified":
        unverified.append("consent_asof")
    if unverified:
        lines.append(f"unverified evidence: {', '.join(sorted(set(unverified)))}")
    if receipt.machinery_blocked:
        lines.append(
            f"machinery-blocked orders (not crew failures): {len(receipt.machinery_blocked)}"
        )
    return lines


__all__ = [
    "CLAIM_TTL",
    "GRACE",
    "LEGITIMATE_NOOP_CODES",
    "MAX_CLOSE_ATTEMPTS",
    "NOOP_REASON_PREFIX",
    "RECORD_LINKED_STAGES",
    "MACHINERY_BLOCK_CODES",
    "STAGES",
    "Claim",
    "ClaimStore",
    "CloseContext",
    "CloseDeps",
    "Fulfillment",
    "InMemoryClaimStore",
    "InMemoryReceiptStore",
    "InMemoryTerminalStore",
    "PostgresClaimStore",
    "PostgresReceiptStore",
    "PostgresTerminalStore",
    "ReceiptStore",
    "StageReceipt",
    "StageResult",
    "TerminalReceipt",
    "TerminalStore",
    "VisitReport",
    "backfill_legacy_sprints",
    "build_terminal_receipt",
    "close_report_lines",
    "due_times",
    "eligible_candidates",
    "freeze_window",
    "frozen_window",
    "is_legitimate_noop",
    "is_machinery_block",
    "lead_receipt_satisfies",
    "lead_snapshot_id",
    "lead_snapshot_ids_from_entries",
    "learnable_tasks",
    "machinery_blocked_orders",
    "noop_reason_code",
    "owner_touches_for_sprint",
    "per_order_report",
    "phase_for",
    "receipt_satisfies",
    "run_close_visit",
    "stage_receipt_satisfies",
    "terminal_receipt_id",
    "written_ids_link_lead",
]
