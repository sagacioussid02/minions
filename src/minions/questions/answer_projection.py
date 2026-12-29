"""#779 dark legacy-row projection, not authorization or a consumed effect.

The authoritative accepted text, actor and revision are in the append-only
ledger. A question-row projection must never expose a typed choice as a legacy
free-text release. The first supported target is planning_release only.
No active filing/route is introduced here; actual producer, authority resolver,
legacy writers' fence and exact consumer must land before activation.
"""

from __future__ import annotations

from typing import Any

from minions.questions.answer_episode import (
    AnswerBinding,
    AnswerRefusedError,
    Episode,
)


def marker(episode: Episode) -> dict[str, Any]:
    """A cursor into the ledger, never an effect receipt or consent."""
    return {
        "binding_revision": episode.binding.initial_revision,
        "version": episode.version,
        "revision": episode.revision,
    }


def initial_marker(binding: AnswerBinding) -> dict[str, Any]:
    """For a future trusted NEW filing, never a backfill from legacy prose."""
    return marker(Episode(binding=binding))


def _guard_target(episode: Episode) -> None:
    if episode.binding.target.kind != "planning_release":
        raise AnswerRefusedError("answer target not supported by projection")


def _projected_fields(episode: Episode) -> dict[str, Any]:
    _guard_target(episode)
    if not episode.turns:
        raise AnswerRefusedError("original answer not accepted")
    turn = episode.turns[-1]
    return {
        "owner_answer_episode": marker(episode),
        # A typed row has settled the legacy surface; neither an unanswered
        # clarification nor typed release text can drive a legacy consumer.
        # The typed timeline/command will read the current kind/choice from
        # the ledger, including context/clarification and waiting state.
        "status": "answered",
        "answer": None,
        "answered_by": None,
        "answered_at": turn.model_dump(mode="json")["accepted_at"],
        "approval_revision": None,
        "approval_stale_reason": (
            None
            if turn.kind in ("answer", "reply")
            else "typed answer needs a new explicit owner choice"
        ),
    }


def assert_projection(payload: dict[str, Any], episode: Episode) -> None:
    """Refuse absence, stale revision or legacy overwrite; never repair on read."""
    _guard_target(episode)
    cursor = payload.get("owner_answer_episode")
    if (
        not isinstance(cursor, dict)
        or type(cursor.get("version")) is not int
        or cursor != marker(episode)
    ):
        raise AnswerRefusedError("question projection is missing or stale")
    if not episode.turns:
        if (
            payload.get("status") not in ("open", "asked", "escalated")
            or payload.get("answer") is not None
            or payload.get("answered_by") is not None
            or payload.get("answered_at") is not None
            or payload.get("approval_revision") is not None
        ):
            raise AnswerRefusedError("legacy answer cannot be bound retroactively")
        return
    if any(payload.get(k) != v for k, v in _projected_fields(episode).items()):
        raise AnswerRefusedError("question projection has been overwritten")


def project_acceptance(payload: dict[str, Any], old: Episode, new: Episode) -> dict[str, Any]:
    """Return the one next scoped projection; preserve all unrelated question facts."""
    assert_projection(payload, old)
    if new.binding != old.binding or new.version != old.version + 1 or new.turns[:-1] != old.turns:
        raise AnswerRefusedError("question projection is not a next acceptance")
    return {**payload, **_projected_fields(new)}
