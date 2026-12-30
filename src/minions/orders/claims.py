"""The admission claim and the attempt receipts (throughput-value T-2, #751).

Design section "Order identity and the admission claim", "States" and
"Durable before paid". Pure: the rules every claim store applies under its
per-order lock. Dark: nothing calls the stores yet; wiring them into the
paid paths (execute, repair, corrective retry, preflight, failover) is the
next step.

**One active claim per order.** An *attempt* is one claim on one frozen
order identity (``orders.identity``), for one authorized *purpose*:

- ``initial_open``: the first PR for the order;
- ``repair``: one bounded repair episode on the order's exact PR, keyed by
  that PR, its reviewed head and the question or ruling it answers.

Whatever the purpose, an order has at most one attempt in flight. The claim
epoch only grows per order; an attempt *holds* while it has no outcome, its
lease is unexpired, its epoch is the order's highest and it was admitted
under the decision's current authorization epoch (``approval_store``). A
claim is taken only under the current approval, for an order that approval
froze: a revoked or superseded approval, another generation or another
revision holds nothing.

**Receipts are append-only and written once.** Each attempt gets at most one
``outcome``; an ``uncertain`` outcome gets at most one ``reconciled``
resolution; a hold gets at most one ``reopened``. A spent retry budget is
a hold too, derived rather than stored: the owner's answer reopens it on the
order's last ``retryable`` attempt. An attempt whose lease ran
out with no outcome may have charged: the next visit records it
``uncertain`` (``lease_expired``) and must reconcile it before any new paid
attempt. Reconciling never pays again.

**What a visit may do** (``decide``):

- an attempt in flight → ``duplicate`` (no paid call);
- an attempt that may have charged (``uncertain``, or a lapsed lease) →
  ``reconcile``, never a new claim;
- ``initial_open`` after a ``pr_opened`` → ``duplicate``; a repair episode
  that already ended → ``duplicate``;
- ``held_owner`` / ``owner_action_required`` not reopened → ``held``;
- 3 ``retryable`` attempts (``max_attempts``) since the last reopen →
  ``held`` (``retry_budget``), so a fourth never starts;
- within the backoff (1 hour after the first ``retryable``, 4 hours after
  the second and later) → ``backoff`` with the time it may run;
- ``machinery`` never counts against the budget and never needs the owner:
  the next visit may claim again;
- otherwise → ``claim``: a new attempt with the next epoch.

**Causal and bound (#809 r2, Dot).** The authority is never the caller's:
the stores read the decision's current approval under its lock, in the same
transaction as the claim, and a claim never predates that approval. Time only
moves forward per order: a write may not be dated before anything already in
the order's history, a reconciliation follows the outcome it resolves, a
lapse is recorded only after the lease ran out, a reopening follows its hold,
and a later claim follows every receipt of the earlier attempts. A
``pr_opened`` names a PR in the order's own repository, and a ``repaired``
names the episode's own PR and the head it pushed. Only the owner's answer to
the question bound to that very attempt (``blocks`` = ``order_attempt:<id>``,
for the same decision, answered after the hold) reopens it.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from minions.orders.identity import OrderIdentity

Purpose = Literal["initial_open", "repair"]
PURPOSES: frozenset[str] = frozenset(get_args(Purpose))

#: An attempt's first (and only) outcome.
Outcome = Literal[
    "pr_opened",
    "repaired",
    "retryable",
    "held_owner",
    "owner_action_required",
    "machinery",
    "uncertain",
]
OUTCOMES: frozenset[str] = frozenset(get_args(Outcome))
#: What an ``uncertain`` attempt may be reconciled to: anything but itself.
RESOLUTIONS: frozenset[str] = OUTCOMES - {"uncertain"}
#: Waits for the owner until an answer reopens it.
HOLDS: frozenset[str] = frozenset({"held_owner", "owner_action_required"})
#: Success, by purpose. A repair never opens an order and earns no credit.
SUCCESS: dict[str, str] = {"initial_open": "pr_opened", "repair": "repaired"}

ReceiptKind = Literal["outcome", "reconciled", "reopened"]

#: The default retry budget and backoff (design: 3 attempts, 1h then 4h).
MAX_ATTEMPTS = 3
BACKOFF: tuple[timedelta, ...] = (timedelta(hours=1), timedelta(hours=4))
#: The longest lease a claim may take; a paid step checks the claim first.
MAX_LEASE = timedelta(hours=6)

_SHA = re.compile(r"^[0-9a-f]{40}$")
_PR_URL = re.compile(r"https://github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/pull/(\d+)/?")
_REASON_MAX = 500
_EVIDENCE_KEYS = frozenset({"pr_url", "head_sha", "run_id", "question_id", "detail"})


class ClaimError(ValueError):
    """A claim or receipt that the rules refuse."""


class ReceiptConflictError(ClaimError):
    """A receipt was already written with other content."""


def _utc(v: datetime) -> datetime:
    if v.tzinfo is None:
        raise ValueError("times must be timezone-aware")
    return v.astimezone(UTC)


def _uuid(v: object) -> str:
    return str(UUID(str(v).strip()))


def _canonical_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_pr(url: str | None) -> str | None:
    """The canonical spelling of a GitHub PR URL, or None."""
    m = _PR_URL.fullmatch((url or "").strip())
    if m is None:
        return None
    return f"https://github.com/{m.group(1).lower()}/{m.group(2).lower()}/pull/{int(m.group(3))}"


def pr_repo(url: str | None) -> str | None:
    """``owner/name`` of a canonical PR URL, or None."""
    c = canonical_pr(url)
    if c is None:
        return None
    parts = c.split("/")
    return f"{parts[3]}/{parts[4]}"


def blocks_order_attempt(attempt_id: str) -> str:
    """The ``blocks`` scope of the owner's question on one held attempt."""
    return f"order_attempt:{_uuid(attempt_id)}"


#: Who may answer for the owner (``questions.judgment``).
OWNER_ANSWERERS: frozenset[str] = frozenset({"operator", "owner"})


def identity_digest(identity: OrderIdentity) -> str:
    """The order's key: the SHA-256 of its frozen identity."""
    return identity.digest


class Episode(BaseModel):
    """What one repair episode answers: the order's PR at a reviewed head,
    and the question or ruling being answered."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    pr_url: str
    head_sha: str
    ruling_id: str

    @field_validator("pr_url")
    @classmethod
    def _pr(cls, v: str) -> str:
        out = canonical_pr(v)
        if out is None:
            raise ValueError("a repair is keyed to a canonical GitHub PR URL")
        return out

    @field_validator("head_sha")
    @classmethod
    def _sha(cls, v: str) -> str:
        v = v.strip().lower()
        if not _SHA.fullmatch(v):
            raise ValueError("a repair is keyed to a full commit SHA")
        return v

    @field_validator("ruling_id")
    @classmethod
    def _ruling(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > 200:
            raise ValueError("a repair names the question or ruling it answers")
        return v

    @property
    def digest(self) -> str:
        return hashlib.sha256(_canonical_json({"v": 1, **self.model_dump()}).encode()).hexdigest()


class Attempt(BaseModel):
    """One claim on one order: written once, never changed."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: str
    identity: OrderIdentity
    identity_digest: str
    authorization_epoch: str
    purpose: Purpose
    episode: Episode | None
    claim_epoch: int
    attempt_number: int
    claimed_at: datetime
    lease_expires_at: datetime

    @field_validator("attempt_id", "authorization_epoch", mode="before")
    @classmethod
    def _ids(cls, v: object) -> str:
        return _uuid(v)

    @field_validator("claim_epoch", "attempt_number", mode="before")
    @classmethod
    def _positive(cls, v: object) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or v < 1:
            raise ValueError("a positive integer")
        return v

    @field_validator("claimed_at", "lease_expires_at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return _utc(v)

    @model_validator(mode="after")
    def _consistent(self) -> Attempt:
        if self.identity_digest != self.identity.digest:
            raise ValueError("the attempt's key is not its identity's digest")
        if (self.purpose == "repair") != (self.episode is not None):
            raise ValueError("a repair, and only a repair, names its episode")
        if not self.claimed_at < self.lease_expires_at <= self.claimed_at + MAX_LEASE:
            raise ValueError("a lease is positive and bounded")
        return self

    @property
    def tenant_id(self) -> str:
        return self.identity.tenant_id

    @property
    def episode_digest(self) -> str | None:
        return None if self.episode is None else self.episode.digest


class Receipt(BaseModel):
    """One append-only receipt on one attempt."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str
    attempt_id: str
    kind: ReceiptKind
    state: str
    reason: str
    at: datetime
    evidence: dict[str, str]

    @field_validator("tenant_id", "attempt_id", mode="before")
    @classmethod
    def _ids(cls, v: object) -> str:
        return _uuid(v)

    @field_validator("at")
    @classmethod
    def _aware(cls, v: datetime) -> datetime:
        return _utc(v)

    @field_validator("reason")
    @classmethod
    def _reason(cls, v: str) -> str:
        v = v.strip()
        if not v or len(v) > _REASON_MAX:
            raise ValueError("a receipt states a bounded reason")
        return v

    @field_validator("evidence", mode="before")
    @classmethod
    def _evidence(cls, v: object) -> dict[str, str]:
        if not isinstance(v, Mapping):
            raise ValueError("evidence is a mapping")
        out: dict[str, str] = {}
        for k, x in v.items():
            if k not in _EVIDENCE_KEYS or not isinstance(x, str) or not x or len(x) > _REASON_MAX:
                raise ValueError(f"evidence {k!r} is not a bounded known field")
            if k == "pr_url":
                # One spelling, so the schema can compare it (#809 r2).
                c = canonical_pr(x)
                if c is None:
                    raise ValueError("evidence pr_url is a GitHub PR URL")
                x = c
            if k == "head_sha":
                x = x.strip().lower()
                if not _SHA.fullmatch(x):
                    raise ValueError("evidence head_sha is a full commit SHA")
            out[k] = x
        return out

    @model_validator(mode="after")
    def _consistent(self) -> Receipt:
        allowed = {"outcome": OUTCOMES, "reconciled": RESOLUTIONS, "reopened": {"reopened"}}
        if self.state not in allowed[self.kind]:
            raise ValueError(f"{self.state!r} is not a {self.kind} state")
        if self.state == "pr_opened" and canonical_pr(self.evidence.get("pr_url")) is None:
            raise ValueError("pr_opened names the PR it opened")
        if self.kind == "reopened" and not self.evidence.get("question_id"):
            raise ValueError("only the owner's answer reopens a hold")
        return self

    def same_as(self, other: Receipt) -> bool:
        return self.model_dump(exclude={"at"}) == other.model_dump(exclude={"at"})


@dataclass(frozen=True)
class AttemptView:
    """An attempt with its receipts, as of a time."""

    attempt: Attempt
    outcome: Receipt | None
    reconciled: Receipt | None
    reopened: Receipt | None

    def state(self, now: datetime) -> str:
        """What the attempt is now: its resolution, its outcome, ``attempting``
        while its lease runs, or ``lapsed`` (it may have charged)."""
        if self.reconciled is not None:
            return self.reconciled.state
        if self.outcome is not None:
            return self.outcome.state
        return "attempting" if now < self.attempt.lease_expires_at else "lapsed"

    def ended_at(self) -> datetime | None:
        r = self.reconciled or self.outcome
        return None if r is None else r.at


def views(attempts: Sequence[Attempt], receipts: Sequence[Receipt]) -> list[AttemptView]:
    """Each attempt with its receipts, oldest claim first. Refuses a history
    that does not verify: one tenant and order, contiguous epochs, at most one
    receipt of each kind per attempt, a resolution only of an ``uncertain``
    outcome and a reopening only of a hold."""
    if not attempts:
        if receipts:
            raise ClaimError("receipts with no attempt")
        return []
    first = attempts[0]
    by_id: dict[str, dict[str, Receipt]] = {}
    for a in attempts:
        if a.identity_digest != first.identity_digest or a.tenant_id != first.tenant_id:
            raise ClaimError("one history is one order")
        if a.attempt_id in by_id:
            raise ClaimError("an attempt is written once")
        by_id[a.attempt_id] = {}
    ordered = sorted(attempts, key=lambda a: a.claim_epoch)
    if [a.claim_epoch for a in ordered] != list(range(1, len(ordered) + 1)):
        raise ClaimError("claim epochs are contiguous from 1")
    for r in receipts:
        if r.attempt_id not in by_id or r.tenant_id != first.tenant_id:
            raise ClaimError("a receipt belongs to an attempt of this order")
        if r.kind in by_id[r.attempt_id]:
            raise ClaimError("one receipt of each kind per attempt")
        by_id[r.attempt_id][r.kind] = r
    out: list[AttemptView] = []
    before: datetime | None = None  # the latest time of every earlier attempt
    for a in ordered:
        rs = by_id[a.attempt_id]
        o, rc, ro = rs.get("outcome"), rs.get("reconciled"), rs.get("reopened")
        if before is not None and a.claimed_at < before:
            raise ClaimError("a claim cannot predate the attempts before it")
        if rc is not None and (o is None or o.state != "uncertain"):
            raise ClaimError("only an uncertain outcome is reconciled")
        last = rc or o
        if ro is not None and (last is None or last.state not in HOLDS | {"retryable"}):
            raise ClaimError("only a hold is reopened")
        for got in (o, rc, ro):
            if got is not None and got.at < a.claimed_at:
                raise ClaimError("a receipt cannot predate its claim")
        if (
            o is not None
            and o.state == "uncertain"
            and o.reason == "lease_expired"
            and o.at < a.lease_expires_at
        ):
            raise ClaimError("a lease is recorded lapsed only after it ran out")
        if rc is not None and o is not None and rc.at < o.at:
            raise ClaimError("a reconciliation cannot predate the outcome it resolves")
        if ro is not None and last is not None and ro.at < last.at:
            raise ClaimError("a reopening cannot predate its hold")
        for got in (o, rc):
            if got is not None:
                check_lineage(a, got)
        before = max([a.claimed_at, *(x.at for x in (o, rc, ro) if x is not None)])
        ends = {x.state for x in (o, rc) if x is not None}
        if a.purpose == "repair" and "pr_opened" in ends:
            raise ClaimError("a repair never opens an order")
        if a.purpose == "initial_open" and "repaired" in ends:
            raise ClaimError("an initial open is not a repair")
        out.append(AttemptView(a, o, rc, ro))
    return out


def check_lineage(attempt: Attempt, rec: Receipt) -> None:
    """An outcome's evidence names this order's own work: a ``pr_opened`` a
    PR in the order's repository; a ``repaired`` the episode's PR and the
    head it pushed."""
    if rec.state == "pr_opened" and pr_repo(rec.evidence.get("pr_url")) != attempt.identity.repo:
        raise ClaimError("pr_opened names a PR in the order's own repository")
    if rec.state == "repaired":
        head = rec.evidence.get("head_sha")
        if not head or not _SHA.fullmatch(head):
            raise ClaimError("a repair names the head it pushed")
        if (
            attempt.episode is None
            or canonical_pr(rec.evidence.get("pr_url")) != attempt.episode.pr_url
        ):
            raise ClaimError("a repair names its episode's own PR")


def latest(history: Sequence[AttemptView]) -> datetime | None:
    """The latest time already in an order's history: no write may predate it."""
    times = [
        t
        for v in history
        for t in (
            v.attempt.claimed_at,
            *(r.at for r in (v.outcome, v.reconciled, v.reopened) if r is not None),
        )
    ]
    return max(times) if times else None


def check_now(history: Sequence[AttemptView], now: datetime) -> None:
    """Refuse a write dated before what the order's history already holds."""
    last = latest(history)
    if last is not None and _utc(now) < last:
        raise ClaimError("a write cannot predate the order's history")


def holds(history: Sequence[AttemptView], attempt: Attempt, approval: Any, now: datetime) -> bool:
    """Whether ``attempt`` still holds its order's claim (the fence before
    each paid step). ``approval`` is the decision's current approval, read by
    the store under its lock, never one a caller supplies."""
    now = _utc(now)
    mine = next((v for v in history if v.attempt.attempt_id == attempt.attempt_id), None)
    if mine is None or mine.attempt != attempt or mine.state(now) != "attempting":
        return False
    if now < attempt.claimed_at:
        return False
    try:
        epoch = authorized(attempt.identity, approval, now=attempt.claimed_at)
    except ClaimError:
        return False
    if epoch != attempt.authorization_epoch:
        return False
    return all(v.attempt.claim_epoch <= attempt.claim_epoch for v in history)


VisitResult = Literal["claim", "duplicate", "reconcile", "held", "backoff", "refused"]


@dataclass(frozen=True)
class Decision:
    """What a visit may do, and why. ``lapsed`` names attempts to record
    ``uncertain`` first (their lease ran out with no outcome)."""

    result: VisitResult
    reason: str
    not_before: datetime | None = None
    lapsed: tuple[str, ...] = ()
    attempt_number: int = 0
    claim_epoch: int = 0


def _pr_of(history: Sequence[AttemptView], now: datetime) -> str | None:
    for v in history:
        if v.attempt.purpose == "initial_open" and v.state(now) == "pr_opened":
            r = v.reconciled or v.outcome
            assert r is not None
            return canonical_pr(r.evidence.get("pr_url"))
    return None


def decide(
    history: Sequence[AttemptView],
    *,
    purpose: Purpose,
    episode: Episode | None,
    now: datetime,
    max_attempts: int = MAX_ATTEMPTS,
    backoff: Sequence[timedelta] = BACKOFF,
) -> Decision:
    """The one rule for a visit (see the module docstring)."""
    now = _utc(now)
    if (purpose == "repair") != (episode is not None):
        return Decision("refused", "a repair, and only a repair, names its episode")
    if max_attempts < 1:
        raise ClaimError("the retry budget is at least 1")
    if max_attempts > MAX_ATTEMPTS:
        # #809 r3 (Dot): T-2's "at most 3" is a ceiling; a caller may only be
        # stricter. A fresh budget comes from the owner's recorded reopen.
        raise ClaimError(f"the retry budget is at most {MAX_ATTEMPTS}")
    states = [(i, v, v.state(now)) for i, v in enumerate(history)]
    if any(s == "attempting" for _, _, s in states):
        return Decision("duplicate", "claimed")
    lapsed = tuple(v.attempt.attempt_id for _, v, s in states if s == "lapsed")
    if lapsed:
        return Decision("reconcile", "lease_expired", lapsed=lapsed)
    if any(s == "uncertain" for _, _, s in states):
        return Decision("reconcile", "uncertain")
    if purpose == "initial_open":
        if any(s == "pr_opened" for _, _, s in states):
            return Decision("duplicate", "pr_opened")
        mine = [(i, v, s) for i, v, s in states if v.attempt.purpose == "initial_open"]
    else:
        assert episode is not None
        pr = _pr_of(history, now)
        if pr is None:
            return Decision("refused", "no_pr")
        if pr != episode.pr_url:
            return Decision("refused", "not_the_orders_pr")
        mine = [(i, v, s) for i, v, s in states if v.attempt.episode == episode]
        if any(s == "repaired" for _, _, s in mine):
            return Decision("duplicate", "repaired")
    # A hold, of any purpose, waits for the owner's answer.
    for _, v, s in states:
        if s in HOLDS and v.reopened is None:
            return Decision("held", s)
    # The owner's answer starts a fresh budget for what comes after it.
    since = max((i for i, v, _ in states if v.reopened is not None), default=-1)
    counted = [(v, s) for i, v, s in mine if i > since]
    retries = [v for v, s in counted if s == "retryable"]
    if len(retries) >= max_attempts:
        return Decision("held", "retry_budget")
    if retries:
        last = retries[-1].ended_at()
        assert last is not None
        wait = backoff[min(len(retries), len(backoff)) - 1] if backoff else timedelta(0)
        if now < last + wait:
            return Decision("backoff", "retry_backoff", not_before=last + wait)
    return Decision(
        "claim",
        "admitted",
        attempt_number=len(counted) + 1,
        claim_epoch=len(history) + 1,
    )


def new_attempt(
    identity: OrderIdentity,
    *,
    authorization_epoch: str,
    purpose: Purpose,
    episode: Episode | None,
    decision: Decision,
    now: datetime,
    lease: timedelta,
) -> Attempt:
    if decision.result != "claim":
        raise ClaimError("only a claim decision makes an attempt")
    now = _utc(now)
    return Attempt(
        attempt_id=str(uuid4()),
        identity=identity,
        identity_digest=identity.digest,
        authorization_epoch=authorization_epoch,
        purpose=purpose,
        episode=episode,
        claim_epoch=decision.claim_epoch,
        attempt_number=decision.attempt_number,
        claimed_at=now,
        lease_expires_at=now + lease,
    )


def authorized(identity: OrderIdentity, approval: Any, *, now: datetime) -> str:
    """The authorization epoch a claim for ``identity`` is taken under at
    ``now``: the decision's current approval, which must have frozen exactly
    this order and been given by then. ``approval`` is an ``ApprovalRecord``
    or None (no current approval)."""
    if approval is None:
        raise ClaimError("the decision has no current approval")
    if _utc(now) < approval.approved_at:
        raise ClaimError("a claim cannot predate its approval")
    s = approval.scope
    if (s.tenant_id, s.project_id, s.generation, s.repo, s.decision_id) != (
        identity.tenant_id,
        identity.project_id,
        identity.generation,
        identity.repo,
        identity.decision_id,
    ):
        raise ClaimError("the approval is for another scope")
    if identity not in approval.orders or identity.approved_revision != approval.approved_revision:
        raise ClaimError("the current approval did not freeze this order")
    return str(approval.epoch)


def outcome_receipt(
    attempt: Attempt,
    state: str,
    *,
    reason: str,
    now: datetime,
    evidence: Mapping[str, str] | None = None,
    kind: ReceiptKind = "outcome",
) -> Receipt:
    rec = Receipt(
        tenant_id=attempt.tenant_id,
        attempt_id=attempt.attempt_id,
        kind=kind,
        state=state,
        reason=reason,
        at=now,
        evidence=dict(evidence or {}),
    )
    if (
        rec.kind != "reopened"
        and rec.state in SUCCESS.values()
        and rec.state != SUCCESS[attempt.purpose]
    ):
        raise ClaimError(f"{attempt.purpose} cannot end {rec.state}")
    if attempt.purpose == "repair" and rec.state == "repaired":
        head = rec.evidence.get("head_sha")
        if not head or not _SHA.fullmatch(head):
            raise ClaimError("a repair names the head it pushed")
    if rec.state == "pr_opened" and canonical_pr(rec.evidence.get("pr_url")) is None:
        raise ClaimError("pr_opened names the PR")
    if rec.kind != "reopened":
        check_lineage(attempt, rec)
    if rec.at < attempt.claimed_at:
        raise ClaimError("a receipt cannot predate its claim")
    return rec


def owner_answer(question: Any, attempt: Attempt, hold_at: datetime, now: datetime) -> str:
    """The question id of the owner's answer that may reopen ``attempt``'s
    hold, or a ClaimError. ``question`` is the stored ``QuestionRecord`` the
    store read under its lock: answered by the owner, bound to this very
    attempt and decision, asked and answered after the hold, by ``now``."""
    if question is None:
        raise ClaimError("no such question")
    status = str(getattr(question.status, "value", question.status))
    if status != "answered" or not question.answer:
        raise ClaimError("the question is not answered")
    if (question.answered_by or "") not in OWNER_ANSWERERS:
        raise ClaimError("only the owner's answer reopens a hold")
    if question.blocks != blocks_order_attempt(attempt.attempt_id):
        raise ClaimError("the question is not the one on this attempt")
    if str(question.related_decision_id or "") != attempt.identity.decision_id:
        raise ClaimError("the question is for another decision")
    answered = question.answered_at
    if answered is None:
        raise ClaimError("the question is not answered")
    answered = _utc(answered)
    asked = _utc(question.created_at)
    if asked < hold_at or answered < hold_at or answered > _utc(now):
        raise ClaimError("the answer must follow the hold")
    # #809 r3 (Dot): asked, then answered, then now; never answered first.
    asked_at = getattr(question, "asked_at", None)
    if answered < asked or (asked_at is not None and answered < _utc(asked_at)):
        raise ClaimError("the answer must follow the question")
    # #809 r3 (Dot): an answer is not a release. Only an explicit,
    # unconditional, current retry reopens; a "no, keep it held", a
    # condition we can't evaluate, a stale answer or a typed answer (which
    # must go through its own ledger, #779) leaves the hold in place.
    if getattr(question, "owner_answer_episode", None) is not None:
        raise ClaimError("a typed answer reopens only through its own ledger")
    if getattr(question, "approval_stale_reason", None):
        raise ClaimError("the answer is stale")
    if not _RETRY_ANSWER.fullmatch(" ".join(str(question.answer).split())):
        raise ClaimError("only an explicit, unconditional retry reopens a hold")
    return str(question.id)


# The small, documented grammar of an owner's retry (the gate-release rule's
# shape, sprint_audit/gate_release.py): a yes and/or a retry phrase, nothing
# after it. A suffix, a condition or a "no" never becomes permission.
_RETRY_PHRASE = r"(?:retry(?: it)?|try (?:it )?again|go ahead|proceed|reopen(?: it)?)"
_RETRY_ANSWER = re.compile(
    rf"(?:(?:yes|y|ok|okay)(?:(?:, ?| [-–—] | )(?:please|(?:please )?{_RETRY_PHRASE}(?: please)?))?|"
    rf"(?:please )?{_RETRY_PHRASE}(?: please)?)[.!]?",
    re.IGNORECASE,
)


FinishResult = Literal["written", "duplicate", "reconciled"]


def check_finish(view: AttemptView, rec: Receipt) -> FinishResult | None:
    """How an outcome lands: ``duplicate`` when the same outcome is already
    written; ``reconciled`` when the attempt was recorded ``uncertain`` (its
    lease lapsed) and this is its real result; None to write it. Any other
    existing outcome is a conflict."""
    existing = view.outcome
    if existing is None:
        return None
    if existing.same_as(rec) or existing.state == rec.state == "uncertain":
        return "duplicate"
    if existing.state == "uncertain":
        if view.reconciled is not None:
            if view.reconciled.state == rec.state and view.reconciled.evidence == rec.evidence:
                return "duplicate"
            raise ReceiptConflictError("this attempt was already reconciled otherwise")
        return "reconciled"
    raise ReceiptConflictError("this attempt already has another outcome")


__all__ = [
    "BACKOFF",
    "HOLDS",
    "MAX_ATTEMPTS",
    "MAX_LEASE",
    "OUTCOMES",
    "PURPOSES",
    "RESOLUTIONS",
    "SUCCESS",
    "Attempt",
    "AttemptView",
    "ClaimError",
    "Decision",
    "Episode",
    "FinishResult",
    "Outcome",
    "Purpose",
    "Receipt",
    "ReceiptConflictError",
    "ReceiptKind",
    "VisitResult",
    "OWNER_ANSWERERS",
    "authorized",
    "blocks_order_attempt",
    "canonical_pr",
    "check_finish",
    "check_lineage",
    "check_now",
    "latest",
    "owner_answer",
    "pr_repo",
    "decide",
    "holds",
    "identity_digest",
    "new_attempt",
    "outcome_receipt",
    "views",
]
