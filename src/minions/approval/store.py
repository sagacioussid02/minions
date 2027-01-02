"""Decision Store — JSON-file backed in v0; swaps for Neon Postgres in Phase 6.

Source of truth for Decision Records across CLI invocations. The CLI's
``decisions approve/reject`` commands update this store; long-running
orchestrator processes (when present) poll for newly-resolved Decisions
to advance their workflows.
"""

from __future__ import annotations

import fcntl
import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from minions.models.decision import Decision, DecisionStatus

# What the owner reads when approving is what was proposed (issue #199).
# Once a Decision is stored, a later save keeps these fields as they were:
# a re-save after approval, execution or sync may change status and add
# bookkeeping, but never the plan itself. A field that is still empty (for
# example a sprint number that `minions sprints backfill` fills in later)
# may be set once.
IMMUTABLE_PROPOSAL_FIELDS: tuple[str, ...] = (
    "summary",
    "diff_or_plan",
    "structured_plan",
    "sprint_number",
    # #328: the Sprint board shows the rationale as the proposal's note
    # (grounding and dropped items), so it is part of what was proposed.
    "rationale",
)


def keep_proposal_content(existing: dict, incoming: dict) -> dict:
    """``incoming`` with the stored proposal's content fields restored."""
    merged = dict(incoming)
    for field in IMMUTABLE_PROPOSAL_FIELDS:
        if existing.get(field) is not None:
            merged[field] = existing[field]
    return merged


#: Sentinel for "the caller placed no expectation on this field"
#: (#534 r11): distinct from None, which is itself an expectation —
#: a legacy record's absent value must match an expected None exactly.
NO_EXPECTATION: Any = object()


def tenant_matches(stored: object, expect: object) -> bool:
    """Exact tenant binding for the guarded writes (#534 r9): a missing
    tenant matches only a missing tenant — an unstamped (founder) record
    is not interchangeable with a stamped one, in either direction."""
    if stored is None or expect is None:
        return stored is None and expect is None
    return str(stored) == str(expect)


class DecisionStore:
    """JSON-file backed store. Atomic writes via tempfile + os.replace
    (good enough for single-operator v0; Postgres in Phase 6 handles
    concurrent writes with row-level locking).
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self.path.write_text("{}")

    def _load_all(self) -> dict[str, dict]:
        text = self.path.read_text()
        if not text.strip():
            return {}
        return json.loads(text)

    def _save_all(self, data: dict[str, dict]) -> None:
        # Atomic-ish: write to .tmp then rename.
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, default=str))
        tmp.replace(self.path)

    @contextmanager
    def _locked(self) -> Iterator[None]:
        """An exclusive lock around a read-modify-write of the file, shared by
        every writer in this class, so a state change cannot be lost between
        its read and its write (#808)."""
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        with lock_path.open("a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _save_unlocked(self, decision: Decision) -> None:
        data = self._load_all()
        incoming = decision.model_dump(mode="json")
        existing = data.get(str(decision.id))
        data[str(decision.id)] = (
            keep_proposal_content(existing, incoming) if existing is not None else incoming
        )
        self._save_all(data)

    def save(self, decision: Decision) -> None:
        with self._locked():
            self._save_unlocked(decision)

    def get(self, decision_id: UUID | str) -> Decision | None:
        raw = self._load_all().get(str(decision_id))
        if raw is None:
            return None
        return Decision.model_validate(raw)

    def list_all(self) -> list[Decision]:
        return [Decision.model_validate(raw) for raw in self._load_all().values()]

    def list_by_status(self, status: DecisionStatus) -> list[Decision]:
        return [d for d in self.list_all() if d.status == status]

    def update_status(
        self,
        decision_id: UUID | str,
        status: DecisionStatus,
        reason: str | None = None,
    ) -> Decision:
        with self._locked():
            d = self.get(decision_id)
            if d is None:
                raise KeyError(decision_id)
            d.status = status
            d.resolved_at = datetime.now(UTC)
            d.resolved_reason = reason
            self._save_unlocked(d)
        return d

    def expire_pending(
        self,
        decision_id: UUID | str,
        reason: str,
        marks: dict[str, object] | None = None,
        *,
        expect_plan: dict[str, object] | None = None,
        expect_scope: tuple[str | None, str] | None = None,
        claim: str = "",
    ) -> Decision | None:
        """Close a PENDING decision as timed out, only if it is still pending
        when the write happens (#808). Returns the closed decision, or None
        when it was already resolved (an owner's approval or rejection that
        landed during the system's re-check always wins) or is missing.
        ``marks`` are model extras written with the transition. With
        ``expect_plan`` (#807), only while the stored plan is still that one;
        with ``expect_scope``, only while its (tenant, project) is that one;
        with ``claim``, only while no decision already carries that
        ``duplicate_key`` (once per project and commit, across rows)."""
        with self._locked():
            d = self.get(decision_id)
            if d is None or d.status is not DecisionStatus.PENDING:
                return None
            if claim and any(
                raw.get("duplicate_key") == claim for raw in self._load_all().values()
            ):
                return None
            if expect_scope is not None and (d.tenant_id, d.project) != expect_scope:
                return None
            if expect_plan is not None and (
                d.structured_plan is None
                or d.structured_plan.model_dump(mode="json") != expect_plan
            ):
                return None
            d.status = DecisionStatus.TIMED_OUT
            d.resolved_at = datetime.now(UTC)
            d.resolved_reason = reason
            if marks:
                d.__pydantic_extra__ = {**(d.__pydantic_extra__ or {}), **marks}
            self._save_unlocked(d)
        return d

    def mark_pending(self, decision_id: UUID | str, marks: dict[str, object]) -> Decision | None:
        """Add ``marks`` (model extras only) to a decision that is still
        PENDING when the write happens (#808 r2). Never writes back any other
        field, so a stale copy can't undo an expiry or an owner's decision.
        Returns the updated decision, or None when it is no longer pending."""
        with self._locked():
            d = self.get(decision_id)
            if d is None or d.status is not DecisionStatus.PENDING:
                return None
            d.__pydantic_extra__ = {**(d.__pydantic_extra__ or {}), **marks}
            self._save_unlocked(d)
        return d

    def settle_marked(
        self,
        decision_id: UUID | str,
        *,
        mark_key: str,
        expect_mark: object,
        expect_tenant: str | None = None,
        origin_status: DecisionStatus | None = None,
        target_status: DecisionStatus | None = None,
        reason: str | None = None,
        also_clear: tuple[str, ...] = (),
        expect_extra: dict[str, object] | None = None,
        expect_pr_url: object = NO_EXPECTATION,
    ) -> Decision | None:
        """Finish a marked recovery in one conditional write (#534 r8).

        The write lands only while the stored record still carries
        ``mark_key`` with exactly ``expect_mark`` as its value and the
        caller's tenant binds exactly — a missing tenant matches only a
        missing tenant (#534 r9): a record whose marker was cleared or
        replaced by another writer is not this caller's to finish, and
        None is returned with nothing written. Under that guard, in the
        same locked write: if the record still stands at
        ``origin_status`` (and a ``target_status`` is named) it is
        settled to the target with ``reason``; any other status — a
        settle that already landed, a terminal owner answer — is
        preserved exactly as stored. The marker (and any ``also_clear``
        keys) is then cleared. The record written back is the one just
        read under the lock, never a caller's stale copy, so an owner
        answer that landed mid-recovery is never overwritten by the
        recovery's settle or by its marker clear.

        ``expect_extra`` (#534 r11) adds the caller's exact expectation
        of further extras — the merge attempt the finish would clear
        under ``also_clear`` — checked in the same locked step: a
        companion record replaced by another writer refuses the whole
        finish, so a stale caller never settles over, or clears,
        another writer's claim.

        ``expect_pr_url`` (#534 r12) binds the record's PR URL as a
        field, exactly as in ``patch_extra``: the dossier merge
        finish settles only the approval it merged on, so the pin it
        read — URL included, absent-vs-present exact — is part of
        the same locked check."""
        with self._locked():
            d = self.get(decision_id)
            if d is None:
                return None
            if (d.model_extra or {}).get(mark_key) != expect_mark:
                return None
            if not tenant_matches(d.tenant_id, expect_tenant):
                return None
            if expect_pr_url is not NO_EXPECTATION and d.pr_url != expect_pr_url:
                return None
            if expect_extra is not None and any(
                (d.model_extra or {}).get(key) != value for key, value in expect_extra.items()
            ):
                # A companion record the finish would also clear — the
                # dossier merge attempt (#534 r11) — is no longer the
                # exact one this caller read: it was replaced by
                # another writer, and clearing it would erase that
                # writer's claim. Nothing is written.
                return None
            if (
                target_status is not None
                and origin_status is not None
                and d.status is origin_status
            ):
                d.status = target_status
                d.resolved_at = datetime.now(UTC)
                d.resolved_reason = reason
            extra = dict(d.__pydantic_extra__ or {})
            extra[mark_key] = None
            for key in also_clear:
                extra[key] = None
            d.__pydantic_extra__ = extra
            self._save_unlocked(d)
        return d

    def patch_extra(
        self,
        decision_id: UUID | str,
        changes: dict[str, object],
        *,
        expect_tenant: str | None,
        expect_status: DecisionStatus | None = None,
        expect_project: str | None = None,
        expect_extra: dict[str, object] | None = None,
        expect_absent: tuple[str, ...] = (),
        expect_pr_url: object = NO_EXPECTATION,
    ) -> Decision | None:
        """Merge ``changes`` into a record's extras in one guarded
        write (#534 r9).

        The record is read fresh under the lock and only its extras
        are patched: no other field is written back, so a caller's
        stale copy can never undo a concurrent owner answer or drop
        metadata another writer landed. The caller's tenant must bind
        exactly (a missing tenant matches only a missing tenant).
        Returns the patched record, or None — with nothing written —
        when the record is missing or the tenant does not bind.

        The write can also carry the caller's expectations of the
        record it patches (#534 r10), checked against the record as
        read in the same locked step: its current status
        (``expect_status``), its project (``expect_project``), the
        exact values of named extras (``expect_extra``), and the
        absence of named extras (``expect_absent`` — a key cleared to
        None counts as absent). Any mismatch is a quiet None with
        nothing written. The dossier merge attempt's pre-send claim
        is the caller: the claim lands only while the record still
        stands APPROVED under its exact tenant/project/draft binding
        with no unconsumed attempt standing, so a terminal owner
        answer that lands before the claim — even inside the claim's
        own write window — refuses the claim before any external
        effect. A status read on an earlier snapshot could never
        promise that; the check and the write are one step.

        The claim's expectations grew in #534 r11: the exact persisted
        pin it sends on (PR number, head, target path, and the PR URL
        as a field, via ``expect_pr_url`` — an expected None matching
        only a stored None) is checked in the same step, so a pin
        updated inside the claim's own window refuses it too."""

        with self._locked():
            d = self.get(decision_id)
            if d is None:
                return None
            if not tenant_matches(d.tenant_id, expect_tenant):
                return None
            if expect_status is not None and d.status is not expect_status:
                return None
            if expect_project is not None and d.project != expect_project:
                return None
            if expect_pr_url is not NO_EXPECTATION and d.pr_url != expect_pr_url:
                # The record's PR URL is part of the identity the
                # caller read (#534 r11): an expected None binds a
                # legacy record that carries no URL, exactly — an
                # absent-vs-present mismatch refuses like any other.
                return None
            extra = dict(d.__pydantic_extra__ or {})
            if expect_extra is not None and any(
                extra.get(key) != value for key, value in expect_extra.items()
            ):
                return None
            if any(extra.get(key) is not None for key in expect_absent):
                return None
            extra.update(changes)
            d.__pydantic_extra__ = extra
            self._save_unlocked(d)
        return d

    def settle_guarded(
        self,
        decision_id: UUID | str,
        *,
        expect_tenant: str | None,
        origin_status: DecisionStatus,
        target_status: DecisionStatus,
        reason: str | None = None,
        clear_keys: tuple[str, ...] = (),
        expect_extra: dict[str, object] | None = None,
        expect_pr_url: object = NO_EXPECTATION,
    ) -> Decision | None:
        """Settle a record in one conditional write, guarded by its
        current status (#534 r9).

        The first-pass counterpart of ``settle_marked`` for paths that
        carry no marker: under the lock, with the caller's tenant
        binding exactly (a missing tenant matches only a missing
        tenant), the record is settled to ``target_status`` with
        ``reason`` only while it still stands at ``origin_status``;
        any other status — above all a terminal owner answer that
        landed mid-pass — is preserved exactly as stored. ``clear_keys``
        extras are cleared in the same write. The record written back
        is the one just read under the lock, never a caller's stale
        copy. Returns the record as stored after the write, or None —
        with nothing written — when the record is missing or the
        tenant does not bind.

        ``expect_extra`` (#534 r11) adds the caller's exact expectation
        of further extras — the merge attempt a ``clear_keys`` clear
        would erase — checked in the same locked step, so a settle
        never clears another writer's replacement claim.

        ``expect_pr_url`` (#534 r12) binds the record's PR URL as a
        field, exactly as in ``patch_extra``, so a settle can carry
        the caller's full pin — the approval it acted on — in the
        same locked check."""

        with self._locked():
            d = self.get(decision_id)
            if d is None:
                return None
            if not tenant_matches(d.tenant_id, expect_tenant):
                return None
            if expect_pr_url is not NO_EXPECTATION and d.pr_url != expect_pr_url:
                return None
            if expect_extra is not None and any(
                (d.model_extra or {}).get(key) != value for key, value in expect_extra.items()
            ):
                # A companion record the settle would clear — the
                # dossier merge attempt (#534 r11) — was replaced by
                # another writer: this caller's clear would erase
                # that writer's claim, so nothing is written.
                return None
            if d.status is origin_status:
                d.status = target_status
                d.resolved_at = datetime.now(UTC)
                d.resolved_reason = reason
            if clear_keys:
                extra = dict(d.__pydantic_extra__ or {})
                for key in clear_keys:
                    extra[key] = None
                d.__pydantic_extra__ = extra
            self._save_unlocked(d)
        return d
