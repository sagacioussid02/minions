"""Dark A2b storage for typed acceptance, not an active answer endpoint.

The caller must supply a trusted resolver that reads and locks actual actor,
grant and target state using the SAME connection. No precomputed Authority
or browser input can authorize a transaction. No production resolver, filing
hook or effect consumer exists in this slice. Acceptance and the neutral
question projection now commit together; the actual legacy-writer DB fence
and source authorization still MUST land before enabling a caller. Never
use this as a legacy answer fallback.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from minions.db.connection import active_tenant, connect
from minions.questions.answer_episode import (
    AcceptedTurn,
    AnswerBinding,
    AnswerCommand,
    AnswerRefusedError,
    Authority,
    Episode,
    _check_authority,
    accept_turn,
)
from minions.questions.answer_projection import assert_projection, project_acceptance

# Trusted server-only resolver, called after locking current project/question,
# before inspecting any acceptances. It must resolve current owner/crew identity,
# access and exact target, taking any necessary source locks in this transaction.
ResolveAuthority = Callable[[Connection[Any], AnswerBinding, dict[str, Any]], Authority]


def _load_locked(
    conn: Connection[Any], binding: AnswerBinding, resolve: ResolveAuthority
) -> tuple[Episode, Authority, dict[str, Any]]:
    tenant = binding.tenant_id
    # Project then question: every future writer must use this lock order.
    # FOR SHARE conflicts with project UPDATE/DELETE, including generation/repo.
    project = conn.execute(
        """SELECT project, current_generation, lower(manifest_json->'source'->>'repo')
           FROM tenant_projects WHERE tenant_id = %s AND project_id = %s FOR SHARE""",
        (tenant, binding.project_id),
    ).fetchone()
    if project is None or project[1:] != (binding.generation, binding.repo):
        raise AnswerRefusedError("question authority unavailable")
    row = conn.execute(
        """SELECT project, status, payload FROM questions
           WHERE tenant_id = %s AND id = %s FOR UPDATE""",
        (tenant, str(binding.question_id)),
    ).fetchone()
    if (
        row is None
        or row[0] != project[0]
        or row[1] not in ("open", "asked", "escalated", "answered")
        or not isinstance(row[2], dict)
        or row[2].get("id") != str(binding.question_id)
        or row[2].get("status") != row[1]
        or row[2].get("project") != project[0]
    ):
        raise AnswerRefusedError("question authority unavailable")
    stored = conn.execute(
        """SELECT project_id, generation, repo, initial_revision, binding
           FROM owner_answer_bindings WHERE tenant_id = %s AND question_id = %s""",
        (tenant, binding.question_id),
    ).fetchone()
    if (
        stored is None
        or stored[:4]
        != (binding.project_id, binding.generation, binding.repo, binding.initial_revision)
        or AnswerBinding.model_validate(stored[4]) != binding
    ):
        raise AnswerRefusedError("question authority unavailable")
    authority = resolve(conn, binding, row[2])
    _check_authority(authority, binding)
    return Episode(binding=binding), authority, row[2]


def _history(conn: Connection[Any], initial: Episode) -> Episode:
    """Verify the entire immutable chain (at most three turns), not just head."""
    b = initial.binding
    rows = conn.execute(
        """SELECT version, revision, previous_revision, logical_id, accepted_at, receipt
           FROM owner_answer_acceptances WHERE tenant_id = %s AND question_id = %s
           ORDER BY version""",
        (b.tenant_id, b.question_id),
    ).fetchall()
    episode = initial
    for row in rows:
        t = AcceptedTurn.model_validate(row[5])
        if (t.version, t.revision, t.previous_revision, t.logical_id, t.accepted_at) != row[:5]:
            raise AnswerRefusedError("acceptance history unavailable")
        # Recompute immutable content/chain only. This historical fixture does
        # NOT establish current authority; actual authority was checked first.
        reconstructed = AnswerCommand(
            binding=b,
            expected_version=t.previous_version,
            expected_revision=t.previous_revision,
            kind=t.kind,
            choice=t.choice,
            text=t.text,
        )
        historical = Authority(
            binding=b,
            principal_id=t.principal_id,
            role=t.role,
            grant_current=True,
            question_current=True,
            can_clarify=t.kind == "clarify",
        )
        updated, expected = accept_turn(episode, reconstructed, historical, now=t.accepted_at)
        if expected != t or updated.version != episode.version + 1:
            raise AnswerRefusedError("acceptance history unavailable")
        episode = updated
    return episode


def _require_scope(binding: AnswerBinding) -> None:
    # Never default to the founder or infer tenant scope from a request.
    if active_tenant() != str(binding.tenant_id):
        raise AnswerRefusedError("question authority unavailable")


class PostgresAnswerAcceptanceStore:
    """Unwired ledger and projection transaction. No register or public entrypoint.

    The application must not activate this until A2b2 wires a trusted filing
    binding, current source resolver and legacy-writer database fence. Dark
    integration tests seed real rows in isolated PostgreSQL.
    """

    def __init__(self, resolve: ResolveAuthority) -> None:
        self._resolve = resolve

    def read(self, binding: AnswerBinding) -> Episode:
        _require_scope(binding)
        with connect() as conn:
            initial, _, payload = _load_locked(conn, binding, self._resolve)
            episode = _history(conn, initial)
            assert_projection(payload, episode)
            return episode

    def accept(self, command: AnswerCommand) -> AcceptedTurn:
        b = command.binding
        _require_scope(b)
        with connect() as conn:
            initial, authority, payload = _load_locked(conn, b, self._resolve)
            # Role-specific authorization must precede even the history read.
            _check_authority(authority, b, command.kind)
            episode = _history(conn, initial)
            assert_projection(payload, episode)
            now_row = conn.execute("SELECT clock_timestamp()").fetchone()
            assert now_row is not None
            updated, turn = accept_turn(episode, command, authority, now=now_row[0])
            if updated.version != episode.version:
                projected = project_acceptance(payload, episode, updated)
                conn.execute(
                    """INSERT INTO owner_answer_acceptances
                       (tenant_id, question_id, version, revision, previous_revision,
                        logical_id, accepted_at, receipt)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
                    (
                        b.tenant_id,
                        b.question_id,
                        turn.version,
                        turn.revision,
                        turn.previous_revision,
                        turn.logical_id,
                        turn.accepted_at,
                        Jsonb(turn.model_dump(mode="json")),
                    ),
                )
                # Both writes are in this transaction; any failed projection
                # rolls back the append and cannot return an accepted command.
                result = conn.execute(
                    """UPDATE questions SET status = %s, payload = %s
                       WHERE tenant_id = %s AND id = %s AND status = %s AND payload = %s""",
                    (
                        projected["status"],
                        Jsonb(projected),
                        b.tenant_id,
                        str(b.question_id),
                        payload["status"],
                        Jsonb(payload),
                    ),
                )
                if result.rowcount != 1:
                    raise AnswerRefusedError("question projection changed")
            return turn
