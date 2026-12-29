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

import concurrent.futures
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


class Source(Protocol):
    """Authorized, scoped inputs for one project (K-2 step 2)."""

    def head(self) -> str | None:
        """The remote default-branch head, or None when unreadable."""

    def inputs(self, sha: str) -> SourceInputs:
        """The snapshot at ``sha`` and its metadata. Raises NoAccess."""

    def reverify(
        self, sha: str, roster_digest: str | None, direction_revision: str | None
    ) -> Verify:
        """One short bounded re-read just before commit (K-2 step 5)."""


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


def _within(fn: Callable[[], Any], seconds: float) -> tuple[bool, Any]:
    """(finished, result) of ``fn`` within ``seconds``; never raises for time.
    A call that does not finish is abandoned (its thread is not reused)."""
    if seconds <= 0:
        return False, None
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(fn)
        return True, fut.result(timeout=seconds)
    except concurrent.futures.TimeoutError:
        return False, None
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


def refresh(
    ref: ProjectRef | None,
    *,
    reason: str,
    store: RefreshStore,
    source_for: Callable[[ProjectRef], Source],
    recheck: Recheck,
    dry_run: bool = False,
    now: Callable[[], datetime] = _utcnow,
    deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    env: dict[str, str] | None = None,
) -> RefreshResult:
    """Refresh one project's baseline. Never raises."""
    # ---- 1. eligibility, before any clone or API call --------------------------------
    if ref is None:
        return RefreshResult("skipped", "no_identity", "the project has no tenant identity")
    on, why = enabled(ref.tenant_id, ref.project_id, env)
    if not on:
        return RefreshResult("skipped", "disabled", safe_message(why))
    if ref.enrolled and store.first_version(ref.tenant_id, ref.project_id, ref.generation) is None:
        return RefreshResult(
            "skipped", "enrolled_before_beta",
            "the project is enrolled and its first baseline is Beta's to write",
        )  # fmt: skip
    started = now()
    claim: RefreshReceipt | None = None
    if not dry_run:
        claim = store.claim_refresh(
            tenant_id=ref.tenant_id, project_id=ref.project_id, generation=ref.generation,
            reason=reason, lease_seconds=lease_seconds, now=started,
        )  # fmt: skip
        if claim is None:
            return RefreshResult("skipped", "in_flight", "another refresh holds this project")
    receipt_id = claim.id if claim is not None else None
    # The current pointer as this collection starts: a version promoted after
    # it wins at commit (a delayed worker never regresses the current SHA).
    at_start = store.current(ref.tenant_id, ref.project_id, ref.generation)
    expected_current_id = at_start.baseline_id if at_start is not None else None
    extra: dict[str, Any] = {}

    def finish(outcome: Outcome, code: str | None, message: str = "", **kw: Any) -> RefreshResult:
        msg = safe_message(message) if message else ""
        if claim is not None and outcome in ("unchanged", "superseded", "skipped", "failed"):
            try:
                store.finish_refresh(
                    claim, outcome=outcome, reason_code=code, message=msg or None,
                    finished_at=now(), **extra,
                )  # fmt: skip
            except Exception:  # noqa: BLE001 - the result is still reported
                pass
        return RefreshResult(outcome, code, msg, receipt_id=receipt_id, **kw)

    def still_mine() -> bool:
        return claim is None or store.claim_holds(claim, now())

    try:
        # ---- 2. authorized inputs ---------------------------------------------------
        try:
            source = source_for(ref)
        except NoAccess as e:
            return finish("skipped", "no_access", str(e))
        deadline = started + timedelta(seconds=deadline_seconds)

        def left() -> float:
            return (deadline - now()).total_seconds()

        done, observed = _within(source.head, left())
        if not done:
            return finish("failed", "deadline", "the default head could not be read in time")
        if not observed:
            return finish("failed", "unverified", "the default head could not be read")
        extra["observed_sha"] = observed
        if not still_mine():
            return RefreshResult("superseded", "lease_lost", receipt_id=receipt_id)
        try:
            done, inp = _within(lambda: source.inputs(observed), left())
        except NoAccess as e:
            return finish("skipped", "no_access", str(e))
        if not done:
            return finish("failed", "deadline", "the checkout could not be read in time")
        extra["roster_hash"] = inp.roster_digest
        extra["direction_revision"] = inp.direction_revision
        # ---- 3. collect, checking the claim before each collector ---------------------
        at = now()
        reads: list[DomainRead] = []
        for domain, fn in _collectors(inp, at):
            if not still_mine():
                return RefreshResult("superseded", "lease_lost", receipt_id=receipt_id)
            done, read = _within(fn, left())
            reads.append(
                read
                if done
                else DomainRead(
                    domain, False, gap="the refresh deadline passed before this was read"
                )
            )
        gaps = tuple(r.gap for r in reads if not r.read and r.gap)
        # ---- 4. fingerprint -------------------------------------------------------------
        fp = evidence_fingerprint(
            reads, analyzed_sha=observed, direction_revision=inp.direction_revision,
            roster_digest=inp.roster_digest,
        )  # fmt: skip
        extra["fingerprint"] = fp
        current = store.current(ref.tenant_id, ref.project_id, ref.generation)
        if current is not None and current.input_fingerprint == fp:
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
        done, verdict = _within(
            lambda: source.reverify(observed, inp.roster_digest, inp.direction_revision),
            max(left(), 5.0),
        )
        if not done or verdict == "unavailable":
            return finish("failed", "unverified", "the source could not be re-verified")
        if verdict == "no_access":
            return finish("failed", "no_access", "the grant no longer covers the repo")
        if verdict == "moved":
            return finish("superseded", "source_moved", "the source moved during the refresh")
        # ---- 6. commit --------------------------------------------------------------
        assert claim is not None

        def inside(cur: Any) -> str | None:
            ok, _ = enabled(ref.tenant_id, ref.project_id, env)
            return recheck(cur) if ok else "disabled"

        outcome, code, written = store.commit_refresh(
            claim, baseline, facts, scores, expected_current_id=expected_current_id,
            recheck=inside, now=now(),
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
    except IntegrityError as e:
        return finish("failed", "storage", str(e))
    except Exception as e:  # noqa: BLE001 - one project never stops a sweep
        return finish("failed", "error", f"{type(e).__name__}: {e}")


def receipts_of(store: RefreshStoreLike, ref: ProjectRef) -> Sequence[RefreshReceipt]:
    return store.refresh_receipts(ref.tenant_id, ref.project_id, ref.generation)


__all__ = [
    "DEFAULT_DEADLINE_SECONDS",
    "DEFAULT_LEASE_SECONDS",
    "NoAccess",
    "RefreshResult",
    "RefreshStore",
    "Source",
    "SourceInputs",
    "receipts_of",
    "refresh",
    "safe_message",
]
