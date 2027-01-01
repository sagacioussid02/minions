"""Postgres-backed DossierDraftStore. Drop-in for ``DossierDraftStore``."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb

from minions.db.connection import connect
from minions.models.dossier import DossierDraft, DossierStatus


class PostgresDossierDraftStore:
    """Backed by the ``dossier_drafts`` table (migration 0007)."""

    def save(self, draft: DossierDraft) -> DossierDraft:
        payload = json.loads(draft.model_dump_json())
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO dossier_drafts (
                    id, project, commit_sha, status, generated_at,
                    pr_url, pr_number, merged_at, payload
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    project = EXCLUDED.project,
                    commit_sha = EXCLUDED.commit_sha,
                    status = EXCLUDED.status,
                    pr_url = EXCLUDED.pr_url,
                    pr_number = EXCLUDED.pr_number,
                    merged_at = EXCLUDED.merged_at,
                    payload = EXCLUDED.payload
                """,
                (
                    str(draft.id),
                    draft.project,
                    draft.commit_sha,
                    draft.status.value,
                    draft.generated_at,
                    draft.pr_url,
                    draft.pr_number,
                    draft.merged_at,
                    Jsonb(payload),
                ),
            )
        return draft

    def record_open_observation(self, draft: DossierDraft) -> bool:
        """CAS the observed PR/status and update only read-model metadata.

        Unlike a full stale draft save, this cannot reopen a draft the owner
        declined or change a different PR while the GitHub call was in flight.
        Tenant RLS remains the store's existing scope boundary. Terminal
        evidence is never silently re-opened (#534 r3): "merged"/"nonexistent"
        refuse at any stamp, and a "closed" receipt yields only to a strictly
        newer open observation — on an equal stamp the terminal state wins.
        """
        if draft.last_synced_at is None:
            return False
        evidence = {
            "gh_pr_state": "open",
            "last_synced_at": draft.last_synced_at.isoformat(),
            "pr_title": draft.pr_title,
        }
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE dossier_drafts SET payload = payload || %s
                WHERE id = %s AND project = %s AND status = 'pr_open'
                  AND pr_url = %s AND pr_number IS NOT DISTINCT FROM %s
                  AND (payload->>'last_synced_at' IS NULL
                    OR (payload->>'last_synced_at')::timestamptz <= %s)
                  AND COALESCE(payload->>'gh_pr_state', '') NOT IN ('merged', 'nonexistent')
                  AND (COALESCE(payload->>'gh_pr_state', '') <> 'closed'
                    OR (payload->>'last_synced_at')::timestamptz < %s)
                """,
                (
                    Jsonb(evidence),
                    str(draft.id),
                    draft.project,
                    draft.pr_url,
                    draft.pr_number,
                    draft.last_synced_at,
                    draft.last_synced_at,
                ),
            )
            return cur.rowcount == 1

    def record_terminal_observation(self, draft: DossierDraft) -> bool:
        """CAS a verified terminal (merged/closed) observation, metadata only.

        The terminal counterpart of ``record_open_observation`` (#534 r2),
        with the same identity and monotonic-stamp guards, plus: "merged"
        is final (never downgraded to "closed"), a "nonexistent" record is
        never overwritten, and the local status must be live (``pr_open``)
        or already agree with the observed terminal state.
        """
        if draft.gh_pr_state not in ("merged", "closed") or draft.last_synced_at is None:
            return False
        evidence = {
            "gh_pr_state": draft.gh_pr_state,
            "last_synced_at": draft.last_synced_at.isoformat(),
            "pr_title": draft.pr_title,
        }
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE dossier_drafts SET payload = payload || %s
                WHERE id = %s AND project = %s
                  AND pr_url = %s AND pr_number IS NOT DISTINCT FROM %s
                  AND (payload->>'last_synced_at' IS NULL
                    OR (payload->>'last_synced_at')::timestamptz <= %s)
                  AND COALESCE(payload->>'gh_pr_state', '') <> 'nonexistent'
                  AND (COALESCE(payload->>'gh_pr_state', '') <> 'merged' OR %s = 'merged')
                  AND (status = 'pr_open'
                    OR (%s = 'merged' AND status = 'merged')
                    OR (%s = 'closed' AND status IN ('kept', 'rejected')))
                """,
                (
                    Jsonb(evidence),
                    str(draft.id),
                    draft.project,
                    draft.pr_url,
                    draft.pr_number,
                    draft.last_synced_at,
                    draft.gh_pr_state,
                    draft.gh_pr_state,
                    draft.gh_pr_state,
                ),
            )
            return cur.rowcount == 1

    def transition_lifecycle(
        self,
        draft_id: str,
        *,
        project: str,
        pr_number: int | None,
        pr_url: str | None,
        gh_pr_state: str,
        status: DossierStatus,
        merged_at: datetime | None = None,
    ) -> bool:
        """One conditional UPDATE moving the local lifecycle (#534 r5).

        The lifecycle counterpart of ``record_terminal_observation``:
        the status (column and payload) — and ``merged_at`` when given —
        change only when the row still IS the verified record: same
        project, PR number and PR URL, still holding the durable
        terminal receipt (``gh_pr_state`` with its observation stamp),
        and still live (``pr_open``) or already at the target status. A
        refused transition writes nothing, so a reassignment or a newer
        receipt landing between the evidence CAS and this write is never
        overwritten.

        The URL binds exactly, NULL matching only a stored NULL: the
        parameter takes its type from the ``pr_url`` column it is
        compared against. The r5 shape — ``(%s IS NULL OR pr_url =
        %s)`` — left the first parameter with no type context at all,
        and a real database refuses the statement before any write
        (42P18, #534 r6); the caller is expected to bind the verified
        draft's own URL, so a legacy ask that carries no URL of its own
        still binds an exact, nonnull identity.

        ``merged_at`` is first-wins (#534 r7), in the column and in the
        payload alike: a repeat transition — the idempotent retry after
        a lost settle — keeps the merge time the first transition
        recorded instead of rewriting it with its own pass time. The
        two parameters of the payload CASE carry explicit ``::text``
        casts: compared only with ``IS NOT NULL`` and passed to
        ``jsonb_build_object``, they would otherwise have no type
        context — the 42P18 trap again.
        """
        if gh_pr_state not in ("merged", "closed"):
            return False
        patch: dict[str, Any] = {"status": status.value}
        merged_at_iso = merged_at.isoformat() if merged_at is not None else None
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                UPDATE dossier_drafts
                SET status = %s,
                    merged_at = COALESCE(merged_at, %s),
                    payload = payload || %s
                        || CASE WHEN payload->>'merged_at' IS NULL AND %s::text IS NOT NULL
                                THEN jsonb_build_object('merged_at', %s::text)
                                ELSE '{}'::jsonb END
                WHERE id = %s AND project = %s
                  AND pr_number IS NOT DISTINCT FROM %s
                  AND pr_url IS NOT DISTINCT FROM %s
                  AND payload->>'gh_pr_state' = %s
                  AND payload->>'last_synced_at' IS NOT NULL
                  AND status IN ('pr_open', %s)
                """,
                (
                    status.value,
                    merged_at,
                    Jsonb(patch),
                    merged_at_iso,
                    merged_at_iso,
                    str(draft_id),
                    project,
                    pr_number,
                    pr_url,
                    gh_pr_state,
                    status.value,
                ),
            )
            return cur.rowcount == 1

    def get(self, draft_id: str) -> DossierDraft | None:
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT payload FROM dossier_drafts WHERE id = %s",
                (str(draft_id),),
            )
            row = cur.fetchone()
        if row is None:
            return None
        return DossierDraft.model_validate(
            row[0] if isinstance(row[0], dict) else json.loads(row[0])
        )

    def list_all(self) -> list[DossierDraft]:
        with connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT payload FROM dossier_drafts ORDER BY generated_at DESC")
            rows = cur.fetchall()
        return [
            DossierDraft.model_validate(r[0] if isinstance(r[0], dict) else json.loads(r[0]))
            for r in rows
        ]

    def list_for_project(
        self, project: str, status: DossierStatus | None = None, limit: int = 100
    ) -> list[DossierDraft]:
        with connect() as conn, conn.cursor() as cur:
            if status is None:
                cur.execute(
                    "SELECT payload FROM dossier_drafts WHERE project = %s "
                    "ORDER BY generated_at DESC LIMIT %s",
                    (project, limit),
                )
            else:
                cur.execute(
                    "SELECT payload FROM dossier_drafts WHERE project = %s AND status = %s "
                    "ORDER BY generated_at DESC LIMIT %s",
                    (project, status.value, limit),
                )
            rows = cur.fetchall()
        return [
            DossierDraft.model_validate(r[0] if isinstance(r[0], dict) else json.loads(r[0]))
            for r in rows
        ]

    def latest_merged(self, project: str) -> DossierDraft | None:
        merged = self.list_for_project(project, status=DossierStatus.MERGED, limit=1)
        return merged[0] if merged else None
