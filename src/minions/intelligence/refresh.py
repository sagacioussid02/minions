"""One refresh write path for every trigger (company-knowledge K-2).

:func:`refresh` keeps one enabled project's knowledge baseline current. It is
deterministic and calls no model. In order:

1. eligibility, before any clone or API call: enabled (K-0), identity, the
   enrolled rule (K-1), and a fenced claim (no other unexpired claim);
2. authorized inputs from the caller's :class:`Source` (scoped checkout and
   client; no public or operator-token fallback for a tenant project);
3. the deterministic collectors under a total deadline, with the claim checked
   before each collector and before any further read;
4. the content fingerprint: unchanged content writes nothing;
5. a short re-verification of the source just before commit;
6. the store's one-transaction commit (fence CAS, re-check, newer-current
   refusal, max + 1 allocation, insert, promote, receipt).

Every message that leaves here is redacted and bounded.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from minions.intelligence import collect as c
from minions.intelligence.cohort import enabled
from minions.intelligence.fingerprint import evidence_fingerprint
from minions.intelligence.model import RefreshReceipt
from minions.intelligence.rubric import RUBRIC_VERSION, score_version
from minions.intelligence.store import (
    IntegrityError,
    IntelligenceStoreLike,
    Recheck,
    RefreshStoreLike,
)
from minions.intelligence.versioning import DomainRead, next_version
from minions.startup.identity import ProjectRef

Outcome = Literal["written", "would_write", "unchanged", "superseded", "skipped", "failed"]
Verify = Literal["ok", "no_access", "moved", "unavailable"]

DEFAULT_LEASE_SECONDS = 900
DEFAULT_DEADLINE_SECONDS = 300
MAX_MESSAGE = 500
#: The catch-up tick (K-2 task 2); a refresh that starts more than one tick
#: after it was due is recorded as overdue.
CATCH_UP_TICK = timedelta(hours=6)


class NoAccess(Exception):  # noqa: N818 - a reason, not a bug
    """The tenant's grant does not reach the project's repo."""


class RefreshStore(IntelligenceStoreLike, RefreshStoreLike, Protocol):
    """A backend with both the record and the refresh write paths."""


@dataclass(frozen=True)
class SourceInputs:
    snapshot: c.GitSnapshot
    github: c.GitHubInputs
    owner: c.OwnerInputs
    direction_revision: str | None
    roster_digest: str | None


class Fenced(Exception):  # noqa: N818 - a stop, not a bug
    """Raised by :meth:`Fence.check`: the claim was lost or the deadline passed."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Fence:
    """The claim and the total deadline, checked before every external step
    (company-knowledge K-2). ``timeout()`` clamps each step's own timeout to
    the time left, so no step is left running in the background: work is cut
    by its own bounded timeout, never abandoned in a thread."""

    def __init__(
        self,
        *,
        deadline: datetime,
        now: Callable[[], datetime],
        holds: Callable[[], bool],
    ) -> None:
        self.deadline, self._now, self._holds = deadline, now, holds

    def left(self) -> float:
        return max(0.0, (self.deadline - self._now()).total_seconds())

    def check(self) -> None:
        if self.left() <= 0:
            raise Fenced("deadline")
        if not self._holds():
            raise Fenced("lease_lost")

    def timeout(self, cap: float) -> float:
        """A step's timeout: at most ``cap`` and never past the deadline (no
        minimum: a step with no time left is stopped, not given grace)."""
        self.check()
        return min(cap, self.left())


class Source(Protocol):
    """Authorized, scoped inputs for one project (K-2 step 2). Every method
    calls ``fence.check()`` before each external read."""

    def head(self, fence: Fence) -> str | None:
        """The remote default-branch head, or None when unreadable."""

    def inputs(self, sha: str, fence: Fence) -> SourceInputs:
        """The snapshot at ``sha`` and its metadata. Raises NoAccess."""

    def reverify(
        self, sha: str, roster_digest: str | None, direction_revision: str | None, fence: Fence
    ) -> Verify:
        """A fresh grant and membership proof, the head and the fresh
        configuration, just before commit (K-2 step 5)."""


@dataclass(frozen=True)
class RefreshResult:
    outcome: Outcome
    reason_code: str | None = None
    message: str = ""
    receipt_id: str | None = None
    observed_sha: str | None = None
    baseline_id: str | None = None
    version: int | None = None
    facts: int = 0
    gaps: tuple[str, ...] = field(default_factory=tuple)

    def summary(self) -> str:
        head = {
            "written": f"wrote v{self.version}",
            "would_write": "would write a new version",
            "unchanged": "unchanged",
            "superseded": "superseded",
            "skipped": "skipped",
            "failed": "nothing written",
        }[self.outcome]
        bits = [head]
        if self.reason_code:
            bits.append(self.reason_code)
        if self.message:
            bits.append(self.message)
        if self.gaps:
            bits.append("gaps: " + "; ".join(self.gaps))
        return ", ".join(bits)


def safe_message(text: object) -> str:
    """Redacted and bounded: no token or database URL is ever stored."""
    from minions.jobs.redact import redact

    return redact(str(text))[:MAX_MESSAGE]


def _utcnow() -> datetime:
    return datetime.now(tz=UTC)


def _collectors(inp: SourceInputs, at: datetime) -> list[tuple[str, Callable[[], DomainRead]]]:
    snap, gh, owner = inp.snapshot, inp.github, inp.owner
    return [
        ("product", lambda: c.collect_product(snap, owner, at)),
        ("architecture", lambda: c.collect_architecture(snap, at)),
        ("code", lambda: c.collect_code(snap, at)),
        ("tests", lambda: c.collect_tests(snap, at)),
        ("security", lambda: c.collect_security(snap, at)),
        ("devops", lambda: c.collect_devops(snap, gh, at)),
        ("infrastructure", lambda: c.collect_infrastructure(snap, gh, at)),
        ("backlog", lambda: c.collect_backlog(gh, owner, snap.sha, at)),
    ]


def beta_baseline_committed(store: IntelligenceStoreLike, ref: ProjectRef) -> bool:
    """Whether Beta's first baseline for this generation is committed: a
    current pointer exists and version 1 carries its linked starting snapshot
    (``commit_first_baseline`` writes both atomically). A stored but
    unpromoted or unlinked version is not that evidence (K-1)."""
    if store.current(ref.tenant_id, ref.project_id, ref.generation) is None:
        return False
    first = store.first_version(ref.tenant_id, ref.project_id, ref.generation)
    return first is not None and first.version == 1 and bool(first.snapshot_project)


def refresh(
    ref: ProjectRef | None,
    *,
    reason: str,
    store: RefreshStore,
    source_for: Callable[[ProjectRef, Fence], Source],
    recheck: Recheck,
    dry_run: bool = False,
    now: Callable[[], datetime] = _utcnow,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    env: dict[str, str] | None = None,
    due_at: datetime | None = None,
) -> RefreshResult:
    """Refresh one project's baseline. Never raises.

    ``due_at`` (the catch-up tick, K-2 task 2) is recorded on the receipt, and
    the receipt is marked overdue when it starts more than one tick late."""
    # ---- 1. eligibility, before any clone or API call --------------------------------
    if ref is None:
        return RefreshResult("skipped", "no_identity", "the project has no tenant identity")
    on, why = enabled(ref.tenant_id, ref.project_id, env)
    if not on:
        return RefreshResult("skipped", "disabled", safe_message(why))
    started = now()
    try:
        if ref.enrolled and not beta_baseline_committed(store, ref):
            return RefreshResult(
                "skipped", "enrolled_before_beta",
                "the project is enrolled and Beta's first baseline is not committed",
            )  # fmt: skip
        claim: RefreshReceipt | None = None
        if not dry_run:
            claim = store.claim_refresh(
                tenant_id=ref.tenant_id, project_id=ref.project_id, generation=ref.generation,
                reason=reason, lease_seconds=lease_seconds, now=started,
                due_at=due_at, overdue=due_at is not None and started - due_at > CATCH_UP_TICK,
            )  # fmt: skip
            if claim is None:
                return RefreshResult("skipped", "in_flight", "another refresh holds this project")
    except Exception as e:  # noqa: BLE001 - a store that cannot be read is a result
        return RefreshResult("failed", "storage", safe_message(f"{type(e).__name__}: {e}"))
    try:
        at_start = store.current(ref.tenant_id, ref.project_id, ref.generation)
    except Exception as e:  # noqa: BLE001 - close the claim we hold, never leave it in flight
        msg = safe_message(f"{type(e).__name__}: {e}")
        closed = False
        if claim is not None:
            try:
                closed = bool(
                    store.finish_refresh(
                        claim,
                        outcome="failed",
                        reason_code="storage",
                        message=msg,
                        finished_at=now(),
                    )  # fmt: skip
                )
            except Exception:  # noqa: BLE001 - reported below
                closed = False
        return RefreshResult(
            "failed", "storage",
            msg if closed or claim is None else msg + " (its receipt may still read in flight)",
            receipt_id=claim.id if claim is not None else None,
        )  # fmt: skip
    # The current pointer as this collection starts: a version promoted after
    # it wins at commit (a delayed worker never regresses the current SHA).
    expected_current_id = at_start.baseline_id if at_start is not None else None
    receipt_id = claim.id if claim is not None else None
    fields: dict[str, Any] = {}

    def finish(outcome: Outcome, code: str | None, message: str = "", **kw: Any) -> RefreshResult:
        """Close this attempt's own receipt once (a newer one is never touched).

        ``unchanged`` claims freshness, so it is recorded only while this
        attempt still holds the claim (a scoped CAS at finalization); an
        attempt that lost it is closed ``superseded/lease_lost`` instead."""
        msg = safe_message(message) if message else ""
        if claim is not None and outcome in ("unchanged", "superseded", "skipped", "failed"):
            try:
                recorded = store.finish_refresh(
                    claim, outcome=outcome, reason_code=code, message=msg or None,
                    finished_at=now(), if_holds_at=now if outcome == "unchanged" else None,
                    **fields,
                )  # fmt: skip
            except Exception:  # noqa: BLE001 - the result is still reported
                recorded = None
            if outcome == "unchanged" and recorded == "superseded":
                return RefreshResult(
                    "superseded", "lease_lost", "another refresh took this project over",
                    receipt_id=receipt_id,
                )  # fmt: skip
            if outcome == "unchanged" and recorded != "unchanged":
                # Freshness is claimed only once it is stored.
                return RefreshResult(
                    "failed", "storage",
                    "the unchanged receipt was not stored; it may still read in flight",
                    receipt_id=receipt_id,
                )  # fmt: skip
        return RefreshResult(outcome, code, msg, receipt_id=receipt_id, **kw)

    fence = Fence(
        deadline=started + timedelta(seconds=deadline_seconds),
        now=now,
        holds=(lambda: True) if claim is None else (lambda: store.claim_holds(claim, now())),
    )
    try:
        # ---- 2. authorized inputs (the source checks the fence before each read) -----
        try:
            fence.check()
            source = source_for(ref, fence)
            observed = source.head(fence)
        except NoAccess as e:
            return finish("skipped", "no_access", str(e))
        if not observed:
            return finish("failed", "unverified", "the default head could not be read")
        fields["observed_sha"] = observed
        try:
            inp = source.inputs(observed, fence)
        except NoAccess as e:
            return finish("skipped", "no_access", str(e))
        fields["roster_hash"] = inp.roster_digest
        fields["direction_revision"] = inp.direction_revision
        # ---- 3. collect, checking the fence before each collector --------------------
        at = now()
        reads: list[DomainRead] = []
        for _domain, fn in _collectors(inp, at):
            fence.check()
            reads.append(fn())
        fence.check()  # after the last collector, before any final decision
        gaps = tuple(r.gap for r in reads if not r.read and r.gap)
        # ---- 4. fingerprint -------------------------------------------------------------
        fp = evidence_fingerprint(
            reads, analyzed_sha=observed, direction_revision=inp.direction_revision,
            roster_digest=inp.roster_digest,
        )  # fmt: skip
        fields["fingerprint"] = fp
        current = store.current(ref.tenant_id, ref.project_id, ref.generation)
        if current is not None and current.input_fingerprint == fp:
            fields.update(baseline_id=current.baseline_id, version=current.version)
            return finish(
                "unchanged", None, observed_sha=observed, baseline_id=current.baseline_id,
                version=current.version, gaps=gaps,
            )  # fmt: skip
        previous = store.get_version(current.baseline_id) if current is not None else None
        built = next_version(
            tenant_id=ref.tenant_id, project_id=ref.project_id, generation=ref.generation,
            previous=previous[0] if previous else None,
            previous_facts=previous[1] if previous else [],
            reads=reads, source_revisions=c.source_revisions(inp.snapshot, inp.github, inp.owner),
            input_fingerprint=fp, repo_sha=observed, rubric_version=RUBRIC_VERSION, now=at,
        )  # fmt: skip
        if built is None:
            return finish("unchanged", None, observed_sha=observed, gaps=gaps)
        baseline, facts = built
        if baseline.disposition == "failed":
            return finish(
                "failed", "collector", "; ".join(baseline.disposition_reasons) or "no evidence",
                observed_sha=observed, gaps=gaps,
            )  # fmt: skip
        scores = score_version(
            tenant_id=ref.tenant_id, project_id=ref.project_id, generation=ref.generation,
            baseline_id=baseline.id, facts=facts,
        )  # fmt: skip
        if dry_run:
            return RefreshResult(
                "would_write", None, observed_sha=observed, facts=len(facts), gaps=gaps
            )
        # ---- 5. re-verify the source --------------------------------------------------
        verdict = source.reverify(observed, inp.roster_digest, inp.direction_revision, fence)
        if verdict == "unavailable":
            return finish("failed", "unverified", "the source could not be re-verified")
        if verdict == "no_access":
            return finish("failed", "no_access", "the grant no longer covers the repo")
        if verdict == "moved":
            return finish("superseded", "source_moved", "the source moved during the refresh")
        fence.check()
        # ---- 6. commit --------------------------------------------------------------
        assert claim is not None

        def inside(cur: Any) -> str | None:
            ok, _ = enabled(ref.tenant_id, ref.project_id, env)
            return recheck(cur) if ok else "disabled"

        outcome, code, written = store.commit_refresh(
            claim, baseline, facts, scores, expected_current_id=expected_current_id,
            recheck=inside, receipt_fields=fields, now=now,
        )  # fmt: skip
        return RefreshResult(
            outcome,  # type: ignore[arg-type]
            code,
            receipt_id=receipt_id,
            observed_sha=observed,
            baseline_id=written.id if written else None,
            version=written.version if written else None,
            facts=len(facts),
            gaps=gaps,
        )
    except Fenced as f:
        if f.code == "lease_lost":
            return finish("superseded", "lease_lost", "another refresh took this project over")
        return finish("failed", "deadline", "the refresh deadline passed")
    except IntegrityError as e:
        return finish("failed", "storage", str(e))
    except Exception as e:  # noqa: BLE001 - one project never stops a sweep
        return finish("failed", "error", f"{type(e).__name__}: {e}")


def receipts_of(store: RefreshStoreLike, ref: ProjectRef) -> Sequence[RefreshReceipt]:
    return store.refresh_receipts(ref.tenant_id, ref.project_id, ref.generation)


__all__ = [
    "DEFAULT_DEADLINE_SECONDS",
    "DEFAULT_LEASE_SECONDS",
    "Fence",
    "Fenced",
    "NoAccess",
    "RefreshResult",
    "RefreshStore",
    "Source",
    "SourceInputs",
    "beta_baseline_committed",
    "receipts_of",
    "refresh",
    "safe_message",
]
