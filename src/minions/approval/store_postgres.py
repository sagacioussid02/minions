"""Postgres-backed Decision Store. Same interface as ``DecisionStore``."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from uuid import UUID

from psycopg.types.json import Jsonb

from minions.approval.store import (
    IMMUTABLE_PROPOSAL_FIELDS,
    NO_EXPECTATION,
    tenant_matches,
)
from minions.db.connection import connect
from minions.db.tolerant import parse_rows
from minions.models.decision import Decision, DecisionStatus

logger = logging.getLogger(__name__)


# Conflict branch of the decision upsert. Two rules (see
# approval.store.IMMUTABLE_PROPOSAL_FIELDS and issue #199):
#   * The stored proposal's content wins over a re-save. Payload keys in the
#     frozen list (bound as the last parameter) keep their stored value
#     unless it is missing or JSON null, and the sprint_number /
#     structured_plan columns follow the same rule.
#   * resolved_at is never wiped. The web console sets it when the owner
#     approves; the Python model does not carry it, so a later re-save
#     passed NULL and erased the approval time.
_UPSERT_SET = """
    project = EXCLUDED.project,
    status = EXCLUDED.status,
    type = EXCLUDED.type,
    risk = EXCLUDED.risk,
    resolved_at = COALESCE(EXCLUDED.resolved_at, decisions.resolved_at),
    sprint_number = COALESCE(decisions.sprint_number, EXCLUDED.sprint_number),
    structured_plan = COALESCE(decisions.structured_plan, EXCLUDED.structured_plan),
    payload = EXCLUDED.payload || COALESCE(
        (
            SELECT jsonb_object_agg(kept.key, kept.value)
            FROM jsonb_each(decisions.payload) AS kept
            WHERE kept.key = ANY(%s::text[])
              AND kept.value <> 'null'::jsonb
        ),
        '{}'::jsonb
    )
"""


def _decision_from_row(
    payload_raw: object, tenant_id_column: object, resolved_at_column: object = None
) -> Decision:
    """Rebuild a Decision from a (payload, tenant_id) row.

    The payload is the model's own dump, but its ``tenant_id`` is not the
    whole truth: ``save`` deliberately omits the column for an unstamped
    decision so the column DEFAULT attributes the row (founder decisions
    are filed with ``tenant_id=None`` — "None means the founder" — and land
    under the founder tenant). Reads used to reconstruct from the payload
    alone, so a founder decision came back with ``tenant_id=None`` forever
    and never matched the founder tenant's manifests in the tenant execute
    sweep (issue #589). The column is the attribution of record: when the
    payload carries no tenant, the column value fills in. A payload that
    DOES carry a tenant wins — it is what the writer last stamped, and a
    re-stamp must not be overridden by the older column value.
    """
    payload = payload_raw if isinstance(payload_raw, dict) else json.loads(str(payload_raw))
    decision = Decision.model_validate(payload)
    if decision.tenant_id is None and tenant_id_column is not None:
        decision.tenant_id = str(tenant_id_column)
    # The ``resolved_at`` COLUMN is the approval time of record. The web
    # console approves by writing the column and the payload's status, not
    # the payload's ``resolved_at``; Python writes both to the same value
    # (``save`` never wipes the column). Read from the payload alone, a
    # console-approved sprint had no approval time, so its window started
    # at creation: quantumanic Sprint 13 was judged "window ended" 36
    # minutes after approval (Dec 27, #725). Where the two disagree, the
    # column wins, so a console approval is never shadowed by an older
    # payload time.
    if isinstance(resolved_at_column, datetime) and decision.status is not DecisionStatus.PENDING:
        decision.resolved_at = resolved_at_column
    return decision


class PostgresDecisionStore:
    """Backed by the ``decisions`` table. Drop-in for ``DecisionStore``."""

    def save(self, decision: Decision) -> None:
        payload = decision.model_dump(mode="json")
        structured_plan_jsonb = (
            Jsonb(decision.structured_plan.model_dump(mode="json"))
            if decision.structured_plan is not None
            else None
        )
        with connect() as conn, conn.cursor() as cur:
            if decision.tenant_id is not None:
                cur.execute(
                    """
                    INSERT INTO decisions (
                        id, project, status, type, risk, created_at, resolved_at,
                        sprint_number, structured_plan, payload, tenant_id
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (id) DO UPDATE SET
                    """
                    + _UPSERT_SET
                    + """
                    """,
                    (
                        str(decision.id),
                        decision.project,
                        decision.status.value,
                        decision.type.value,
                        decision.risk,
                        decision.created_at,
                        decision.resolved_at,
                        decision.sprint_number,
                        structured_plan_jsonb,
                        Jsonb(payload),
                        decision.tenant_id,
                        list(IMMUTABLE_PROPOSAL_FIELDS),
                    ),
                )
                return
            # tenant_id=None means the row lands under the founder tenant via
            # the column DEFAULT. That is correct for founder projects, but a
            # tenant-project decision saved unstamped is silently misfiled
            # (see issue #167) — make it loud so the missing stamp is found.
            logger.warning(
                "saving decision %s for project %r without tenant_id; "
                "it will be attributed to the founder tenant",
                decision.id,
                decision.project,
            )
            cur.execute(
                """
                INSERT INTO decisions (
                    id, project, status, type, risk, created_at, resolved_at,
                    sprint_number, structured_plan, payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                """
                + _UPSERT_SET
                + """
                """,
                (
                    str(decision.id),
                    decision.project,
                    decision.status.value,
                    decision.type.value,
                    decision.risk,
                    decision.created_at,
                    decision.resolved_at,
                    decision.sprint_number,
                    structured_plan_jsonb,
                    Jsonb(payload),
                    list(IMMUTABLE_PROPOSAL_FIELDS),
                ),
            )

    def get(self, decision_id: UUID | str) -> Decision | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload, tenant_id, resolved_at FROM decisions WHERE id = %s",
                (str(decision_id),),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return _decision_from_row(*row)

    def list_all(self) -> list[Decision]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload, tenant_id, resolved_at FROM decisions ORDER BY created_at DESC"
            )
            rows = cur.fetchall()
        return parse_rows("decisions", rows, lambda r: _decision_from_row(*r))

    def list_by_status(self, status: DecisionStatus) -> list[Decision]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload, tenant_id, resolved_at FROM decisions "
                "WHERE status = %s ORDER BY created_at DESC",
                (status.value,),
            )
            rows = cur.fetchall()
        return parse_rows("decisions", rows, lambda r: _decision_from_row(*r))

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
        """Close a PENDING decision as timed out in one conditional UPDATE
        (#808): the row changes only while its status is still 'pending', so
        an owner's approval or rejection that landed during the system's
        re-check always wins. Returns the closed decision, or None. With
        ``expect_plan`` (#807), the row is locked and changes only while its
        stored plan still reads as that one, and with ``expect_scope`` only
        while its (tenant, project) is that one. With ``claim``, a transaction
        advisory lock on the key serializes claimants, and the row changes
        only while no decision already carries that ``duplicate_key``."""
        now = datetime.now(UTC)
        patch: dict[str, object] = {
            **(marks or {}),
            "status": DecisionStatus.TIMED_OUT.value,
            "resolved_at": now.isoformat(),
            "resolved_reason": reason,
        }
        with connect() as conn, conn.cursor() as cur:
            if claim:
                cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 807))", (claim,))
                cur.execute(
                    "SELECT 1 FROM decisions WHERE payload->>'duplicate_key' = %s LIMIT 1",
                    (claim,),
                )
                if cur.fetchone() is not None:
                    return None
            if expect_plan is not None or expect_scope is not None:
                cur.execute(
                    """
                    SELECT payload, tenant_id, resolved_at FROM decisions
                    WHERE id = %s AND status = %s FOR UPDATE
                    """,
                    (str(decision_id), DecisionStatus.PENDING.value),
                )
                held = cur.fetchone()
                if held is None:
                    return None
                current = _decision_from_row(*held)
                if expect_scope is not None and (
                    (current.tenant_id, current.project) != expect_scope
                ):
                    return None
                if expect_plan is not None and (
                    current.structured_plan is None
                    or current.structured_plan.model_dump(mode="json") != expect_plan
                ):
                    return None
            cur.execute(
                """
                UPDATE decisions
                SET status = %s, resolved_at = %s, payload = payload || %s
                WHERE id = %s AND status = %s
                RETURNING payload, tenant_id, resolved_at
                """,
                (
                    DecisionStatus.TIMED_OUT.value,
                    now,
                    Jsonb(patch),
                    str(decision_id),
                    DecisionStatus.PENDING.value,
                ),
            )
            row = cur.fetchone()
        return _decision_from_row(*row) if row is not None else None

    def mark_pending(self, decision_id: UUID | str, marks: dict[str, object]) -> Decision | None:
        """Merge ``marks`` into the payload in one conditional UPDATE, only
        while the row is still 'pending' (#808 r2). No other column or field
        is written, so a stale copy can't undo an expiry or an owner's
        decision. Returns the updated decision, or None."""
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE decisions SET payload = payload || %s
                WHERE id = %s AND status = %s
                RETURNING payload, tenant_id, resolved_at
                """,
                (Jsonb(dict(marks)), str(decision_id), DecisionStatus.PENDING.value),
            )
            row = cur.fetchone()
        return _decision_from_row(*row) if row is not None else None

    def update_status(
        self,
        decision_id: UUID | str,
        status: DecisionStatus,
        reason: str | None = None,
    ) -> Decision:
        d = self.get(decision_id)
        if d is None:
            raise KeyError(decision_id)
        d.status = status
        d.resolved_at = datetime.now(UTC)
        d.resolved_reason = reason
        self.save(d)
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

        Same contract as the file store's ``settle_marked``: the row is
        read ``FOR UPDATE`` inside the transaction, so the marker and
        status checks and the write are one step against any other
        writer. The write lands only while the stored record still
        carries ``mark_key`` with exactly ``expect_mark`` as its value
        and the caller's tenant binds exactly — a missing tenant
        matches only a missing tenant (#534 r9); under that guard the
        record is settled to ``target_status`` with ``reason`` only if
        it still stands at ``origin_status``, any other status — a
        settle that already landed, a terminal owner answer — is
        preserved exactly as stored, and the marker (and any
        ``also_clear`` keys) is cleared in the same UPDATE (a payload
        patch, never a whole-row write of a caller's stale copy).
        Returns the finished record, or None — with nothing written —
        when the guard does not hold.
        """
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload, tenant_id, resolved_at FROM decisions WHERE id = %s FOR UPDATE",
                (str(decision_id),),
            )
            row = cur.fetchone()
            if row is None:
                return None
            d = _decision_from_row(*row)
            if (d.model_extra or {}).get(mark_key) != expect_mark:
                return None
            if not tenant_matches(d.tenant_id, expect_tenant):
                return None
            if expect_pr_url is not NO_EXPECTATION and d.pr_url != expect_pr_url:
                # The record's PR URL binds exactly (#534 r12),
                # absent-vs-present included, in the same locked step.
                return None
            if expect_extra is not None and any(
                (d.model_extra or {}).get(key) != value for key, value in expect_extra.items()
            ):
                # The companion merge attempt this finish would clear
                # was replaced by another writer (#534 r11): nothing
                # is written, so the replacement claim stands.
                return None
            patch: dict[str, object] = {mark_key: None}
            for key in also_clear:
                patch[key] = None
            if (
                target_status is not None
                and origin_status is not None
                and d.status is origin_status
            ):
                d.status = target_status
                d.resolved_at = datetime.now(UTC)
                d.resolved_reason = reason
                patch["status"] = target_status.value
                patch["resolved_at"] = d.resolved_at.isoformat()
                patch["resolved_reason"] = reason
            cur.execute(
                """
                UPDATE decisions
                SET status = %s, resolved_at = %s, payload = payload || %s
                WHERE id = %s
                RETURNING payload, tenant_id, resolved_at
                """,
                (d.status.value, d.resolved_at, Jsonb(patch), str(decision_id)),
            )
            updated = cur.fetchone()
        return _decision_from_row(*updated) if updated is not None else None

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

        Same contract as the file store's ``patch_extra``: the row is
        read ``FOR UPDATE`` inside the transaction, the caller's
        tenant must bind exactly (a missing tenant matches only a
        missing tenant), and the write itself is a payload patch of
        the extras alone — no other field is written back, so a
        caller's stale copy can never undo a concurrent owner answer
        or drop metadata another writer landed. Returns the patched
        record, or None — with nothing written — when the record is
        missing or the tenant does not bind.

        The caller's expectations (#534 r10) — current status,
        project, exact values of named extras, absence of named
        extras — are checked against the row as read under the same
        ``FOR UPDATE`` lock, so the check and the write are one step
        against any other writer: the dossier merge attempt's
        pre-send claim refuses, inside its own write, a record an
        owner answer has already taken terminal."""
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload, tenant_id, resolved_at FROM decisions WHERE id = %s FOR UPDATE",
                (str(decision_id),),
            )
            row = cur.fetchone()
            if row is None:
                return None
            d = _decision_from_row(*row)
            if not tenant_matches(d.tenant_id, expect_tenant):
                return None
            if expect_status is not None and d.status is not expect_status:
                return None
            if expect_project is not None and d.project != expect_project:
                return None
            if expect_pr_url is not NO_EXPECTATION and d.pr_url != expect_pr_url:
                # The record's PR URL binds exactly (#534 r11),
                # absent-vs-present included, in the same locked step.
                return None
            extra = dict(d.model_extra or {})
            if expect_extra is not None and any(
                extra.get(key) != value for key, value in expect_extra.items()
            ):
                return None
            if any(extra.get(key) is not None for key in expect_absent):
                return None
            cur.execute(
                """
                UPDATE decisions
                SET payload = payload || %s
                WHERE id = %s
                RETURNING payload, tenant_id, resolved_at
                """,
                (Jsonb(dict(changes)), str(decision_id)),
            )
            updated = cur.fetchone()
        return _decision_from_row(*updated) if updated is not None else None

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

        Same contract as the file store's ``settle_guarded``: the row
        is read ``FOR UPDATE`` inside the transaction, so the tenant
        and status checks and the write are one step against any other
        writer. With the caller's tenant binding exactly (a missing
        tenant matches only a missing tenant), the record is settled
        to ``target_status`` with ``reason`` only while it still
        stands at ``origin_status``; any other status — above all a
        terminal owner answer that landed mid-pass — is preserved
        exactly as stored, and ``clear_keys`` extras are cleared in
        the same UPDATE (a payload patch, never a whole-row write of
        a caller's stale copy). Returns the record as stored after
        the write, or None — with nothing written — when the record
        is missing or the tenant does not bind."""
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload, tenant_id, resolved_at FROM decisions WHERE id = %s FOR UPDATE",
                (str(decision_id),),
            )
            row = cur.fetchone()
            if row is None:
                return None
            d = _decision_from_row(*row)
            if not tenant_matches(d.tenant_id, expect_tenant):
                return None
            if expect_pr_url is not NO_EXPECTATION and d.pr_url != expect_pr_url:
                # The record's PR URL binds exactly (#534 r12),
                # absent-vs-present included, in the same locked step.
                return None
            if expect_extra is not None and any(
                (d.model_extra or {}).get(key) != value for key, value in expect_extra.items()
            ):
                # The companion merge attempt this settle would clear
                # was replaced by another writer (#534 r11): nothing
                # is written, so the replacement claim stands.
                return None
            patch: dict[str, object] = dict.fromkeys(clear_keys)
            if d.status is origin_status:
                d.status = target_status
                d.resolved_at = datetime.now(UTC)
                d.resolved_reason = reason
                patch["status"] = target_status.value
                patch["resolved_at"] = d.resolved_at.isoformat()
                patch["resolved_reason"] = reason
            cur.execute(
                """
                UPDATE decisions
                SET status = %s, resolved_at = %s, payload = payload || %s
                WHERE id = %s
                RETURNING payload, tenant_id, resolved_at
                """,
                (d.status.value, d.resolved_at, Jsonb(patch), str(decision_id)),
            )
            updated = cur.fetchone()
        return _decision_from_row(*updated) if updated is not None else None
