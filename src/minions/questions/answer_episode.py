"""#779 A2a: dark, typed owner-answer episode and acceptance transaction contract.

No consumer, web endpoint, migration or provider call uses this yet. The stored
turn is a *command acceptance*, never a receipt that work was released. The
next storage/entrypoint slices must resolve the binding and authenticate the
actor from the authoritative question/project/session in the same locked
transaction. Do not construct an Authority from client JSON or legacy names.

The in-memory reference store is for isolated tests and contract validation;
it is not a production fallback. Its single lock models the required database
CAS + append transaction. The persistent implementation must additionally
bind the actual question row, project generation and current authority under
RLS, and update the existing question projection in the same transaction.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

MAX_FOLLOWUPS = 2
MAX_CREW_CLARIFICATIONS = 1
MAX_TEXT = 2000
_HEX = re.compile(r"[0-9a-f]{64}")
_HEAD = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[a-z0-9_.-]+/[a-z0-9_.-]+")

Role = Literal["owner", "crew"]
TurnKind = Literal["answer", "context", "clarify", "reply"]
Choice = Literal["release_now", "hold", "answer"]


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _revision(value: object) -> str:
    if not isinstance(value, str) or _HEX.fullmatch(value) is None:
        raise ValueError("revision must be an exact lower-case SHA-256")
    return value


def _integer(value: object, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"expected an integer >= {minimum}")
    return value


class AnswerTarget(Frozen):
    """Identity of the question's permitted topic, not consent to an effect.

    For the first consumer, ``target_id`` is the prior sprint's decision UUID.
    For a work request it is the request UUID. ``target_revision`` is the
    digest of authoritative target facts at filing. PR rulings are not wired
    until the T-2 order/approval epoch exists; require that full shape rather
    than stamp a missing revision. Stable names/repo alone are not authority.
    """

    kind: Literal["planning_release", "work_request", "pr_ruling", "informational"]
    target_id: UUID
    target_revision: str
    order_id: UUID | None = None
    order_revision: str | None = None
    approval_epoch: UUID | None = None
    pr_number: int | None = None
    head_sha: str | None = None

    @field_validator("target_revision", mode="before")
    @classmethod
    def _target_revision(cls, value: object) -> str:
        return _revision(value)

    @field_validator("order_revision", mode="before")
    @classmethod
    def _order_revision(cls, value: object) -> str | None:
        return None if value is None else _revision(value)

    @field_validator("pr_number", mode="before")
    @classmethod
    def _number(cls, value: object) -> int | None:
        return None if value is None else _integer(value, minimum=1)

    @field_validator("head_sha", mode="before")
    @classmethod
    def _head(cls, value: object) -> str | None:
        if value is None:
            return None
        if not isinstance(value, str) or _HEAD.fullmatch(value) is None:
            raise ValueError("PR head must be an exact lower-case Git SHA")
        return value

    @model_validator(mode="after")
    def _shape(self) -> AnswerTarget:
        fields = (
            self.order_id,
            self.order_revision,
            self.approval_epoch,
            self.pr_number,
            self.head_sha,
        )
        if self.kind == "pr_ruling" and any(v is None for v in fields):
            raise ValueError("PR ruling needs exact order, revision, epoch, PR and head")
        if self.kind != "pr_ruling" and any(v is not None for v in fields):
            raise ValueError("PR-only facts on non-PR target")
        return self


class AnswerBinding(Frozen):
    """Immutable canonical scope established at filing by a trusted producer."""

    tenant_id: UUID
    project_id: UUID
    generation: int
    repo: str
    question_id: UUID
    filed_revision: str
    target: AnswerTarget

    @field_validator("generation", mode="before")
    @classmethod
    def _generation(cls, value: object) -> int:
        return _integer(value, minimum=1)

    @field_validator("filed_revision", mode="before")
    @classmethod
    def _filed_revision(cls, value: object) -> str:
        return _revision(value)

    @field_validator("repo", mode="before")
    @classmethod
    def _repo(cls, value: object) -> str:
        if not isinstance(value, str) or _REPO.fullmatch(value) is None:
            raise ValueError("repo must be canonical lower-case owner/name")
        if any(part in (".", "..") for part in value.split("/")):
            raise ValueError("invalid repo")
        return value

    @property
    def initial_revision(self) -> str:
        return _digest({"v": 1, "binding": self.model_dump(mode="json")})


class Authority(Frozen):
    """Server/worker-resolved authority snapshot, not a request envelope.

    The store contract checks it *before* even replay lookup. A production
    store must derive and re-read it under the same transaction; a stale or
    missing grant, changed generation/target, preview session or invalid
    question cannot read or mutate acceptance history. Only the owner can
    provide an answer; a trusted consumer may request one clarification.
    """

    binding: AnswerBinding
    principal_id: str
    role: Role
    grant_current: bool
    question_current: bool
    preview: bool = False
    can_clarify: bool = False

    @field_validator("principal_id", mode="before")
    @classmethod
    def _principal(cls, value: object) -> str:
        if not isinstance(value, str) or not value or value != value.strip() or len(value) > 256:
            raise ValueError("trusted principal id required")
        return value

    @field_validator("grant_current", "question_current", "preview", "can_clarify", mode="before")
    @classmethod
    def _bool(cls, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("trusted boolean required")
        return value


class AnswerCommand(Frozen):
    """A scoped command, not actor, consent grant, or client idempotency key."""

    binding: AnswerBinding
    expected_version: int
    expected_revision: str
    kind: TurnKind
    choice: Choice | None = None
    text: str = ""

    @field_validator("expected_version", mode="before")
    @classmethod
    def _version(cls, value: object) -> int:
        return _integer(value, minimum=0)

    @field_validator("expected_revision", mode="before")
    @classmethod
    def _expected_revision(cls, value: object) -> str:
        return _revision(value)

    @field_validator("text", mode="before")
    @classmethod
    def _text(cls, value: object) -> str:
        if not isinstance(value, str) or len(value) > MAX_TEXT or "\x00" in value:
            raise ValueError("invalid answer text")
        return value.strip()

    @model_validator(mode="after")
    def _shape(self) -> AnswerCommand:
        if self.kind in ("answer", "reply"):
            if self.choice is None:
                raise ValueError("explicit answer choice required")
            if self.choice == "answer" and not self.text:
                raise ValueError("answer text required")
            # Release is a typed, unqualified selection. Free-text context
            # may contain a condition; never label it unconditional.
            if self.choice == "release_now" and (
                self.binding.target.kind != "planning_release" or self.text
            ):
                raise ValueError("release_now is an unqualified planning-release choice")
        elif self.choice is not None or not self.text:
            raise ValueError("context or clarification needs text, not a choice")
        return self


class AcceptedTurn(Frozen):
    """Immutable *acceptance* record. No applied/effect/merge fields."""

    binding: AnswerBinding
    logical_id: str
    previous_version: int
    previous_revision: str
    version: int
    revision: str
    principal_id: str
    role: Role
    kind: TurnKind
    choice: Choice | None
    text: str
    accepted_at: datetime
    followups: int
    crew_clarifications: int


class Episode(Frozen):
    binding: AnswerBinding
    turns: tuple[AcceptedTurn, ...] = ()

    @property
    def version(self) -> int:
        return len(self.turns)

    @property
    def revision(self) -> str:
        return self.turns[-1].revision if self.turns else self.binding.initial_revision

    @property
    def followups(self) -> int:
        return max(0, len(self.turns) - 1)

    @property
    def crew_clarifications(self) -> int:
        return sum(t.kind == "clarify" for t in self.turns)

    @property
    def clarification_pending(self) -> bool:
        return bool(self.turns and self.turns[-1].kind == "clarify")

    @property
    def current_choice(self) -> Choice | None:
        # No permission can be inherited through a later owner context or
        # clarification. Only a new explicit answer/reply is a candidate.
        if not self.turns or self.turns[-1].kind not in ("answer", "reply"):
            return None
        return self.turns[-1].choice

    @property
    def at_cap(self) -> bool:
        return self.followups >= MAX_FOLLOWUPS


class AnswerRefusedError(ValueError):
    """Refusal; no change or prior receipt disclosed."""


def _check_authority(
    authority: Authority, binding: AnswerBinding, kind: TurnKind | None = None
) -> None:
    if (
        authority.binding != binding
        or not authority.grant_current
        or not authority.question_current
        or authority.preview
    ):
        raise AnswerRefusedError("question authority unavailable")
    if kind is not None:
        if kind == "clarify":
            if authority.role != "crew" or not authority.can_clarify:
                raise AnswerRefusedError("clarification not authorized")
        elif authority.role != "owner":
            raise AnswerRefusedError("owner answer required")


def _logical_id(command: AnswerCommand, authority: Authority) -> str:
    # Independent tabs using distinct transport request ids get one logical
    # result for identical action, expected revision, actor, text and choice.
    return _digest(
        {
            "v": 1,
            "command": command.model_dump(mode="json"),
            "principal": authority.principal_id,
            "role": authority.role,
        }
    )


def accept_turn(
    episode: Episode, command: AnswerCommand, authority: Authority, *, now: datetime
) -> tuple[Episode, AcceptedTurn]:
    """Evaluate one command under the store's lock/transaction.

    Exact active authority is required before replay. An identical replay
    returns the original acceptance without decrementing quota or changing
    time. Conflicting concurrent/stale commands do not mutate. No effect
    happens here. Production integration must lock/revalidate actual source
    facts before calling this; do not accept Authority as client input.
    """
    _check_authority(authority, command.binding, command.kind)
    if episode.binding != command.binding:
        raise AnswerRefusedError("question authority unavailable")
    logical_id = _logical_id(command, authority)
    for turn in episode.turns:
        if turn.logical_id == logical_id:
            return episode, turn
    if (command.expected_version, command.expected_revision) != (episode.version, episode.revision):
        raise AnswerRefusedError("stale or competing answer")
    if now.tzinfo is None or now.utcoffset() is None:
        raise AnswerRefusedError("accepted time must be timezone-aware")
    now = now.astimezone(UTC)
    if episode.turns and now < episode.turns[-1].accepted_at:
        raise AnswerRefusedError("accepted time precedes prior turn")
    if episode.version == 0:
        if command.kind != "answer":
            raise AnswerRefusedError("original owner answer required")
    else:
        if episode.at_cap:
            raise AnswerRefusedError("follow-up cap reached")
        if command.kind == "clarify":
            if episode.crew_clarifications >= MAX_CREW_CLARIFICATIONS:
                raise AnswerRefusedError("crew clarification cap reached")
            # A clarification must leave room for the owner's reply. The
            # second follow-up cannot be an unanswered crew question.
            if episode.followups + 1 >= MAX_FOLLOWUPS:
                raise AnswerRefusedError("no follow-up slot for clarification reply")
        elif command.kind == "context" and episode.followups + 1 >= MAX_FOLLOWUPS:
            raise AnswerRefusedError("last follow-up must be an explicit answer or reply")
        elif episode.clarification_pending and command.kind != "reply":
            raise AnswerRefusedError("reply to the clarification instead")
        elif command.kind == "reply" and not episode.clarification_pending:
            raise AnswerRefusedError("no clarification to answer")
    version = episode.version + 1
    receipt = AcceptedTurn(
        binding=episode.binding,
        logical_id=logical_id,
        previous_version=episode.version,
        previous_revision=episode.revision,
        version=version,
        revision=_digest({"v": 1, "prior": episode.revision, "logical": logical_id}),
        principal_id=authority.principal_id,
        role=authority.role,
        kind=command.kind,
        choice=command.choice,
        text=command.text,
        accepted_at=now,
        followups=version - 1,
        crew_clarifications=episode.crew_clarifications + int(command.kind == "clarify"),
    )
    return Episode(binding=episode.binding, turns=(*episode.turns, receipt)), receipt


class AnswerEpisodeStore(Protocol):
    """Reference signature for the future persistent, shared answer command.

    A production implementation must obtain Authority inside the locked
    transaction (not trust one from a browser), CAS the current version,
    append the acceptance record, and project the existing question row
    atomically. No fresh question is filed by this contract; a later scoped
    consumer/lineage transaction must prove the blocker and dedupe it.
    """

    def accept(
        self, command: AnswerCommand, authority: Authority, *, now: datetime
    ) -> AcceptedTurn: ...

    def read(self, binding: AnswerBinding, authority: Authority) -> Episode: ...


class MemoryAnswerEpisodeStore:
    """Contract fixture only: no file/db fallback and no production wiring."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._episodes: dict[tuple[UUID, UUID], Episode] = {}

    @staticmethod
    def _key(binding: AnswerBinding) -> tuple[UUID, UUID]:
        return binding.tenant_id, binding.question_id

    def register(self, binding: AnswerBinding) -> None:
        """Seed from a trusted filing in tests; never rebind a question."""
        with self._lock:
            key = self._key(binding)
            current = self._episodes.get(key)
            if current is not None and current.binding != binding:
                raise AnswerRefusedError("question already bound")
            if current is None:
                self._episodes[key] = Episode(binding=binding)

    def _get(self, binding: AnswerBinding, authority: Authority) -> Episode:
        _check_authority(authority, binding)
        current = self._episodes.get(self._key(binding))
        if current is None or current.binding != binding:
            raise AnswerRefusedError("question authority unavailable")
        return current

    def read(self, binding: AnswerBinding, authority: Authority) -> Episode:
        with self._lock:
            return self._get(binding, authority)

    def accept(
        self, command: AnswerCommand, authority: Authority, *, now: datetime
    ) -> AcceptedTurn:
        with self._lock:
            current = self._get(command.binding, authority)
            updated, receipt = accept_turn(current, command, authority, now=now)
            self._episodes[self._key(command.binding)] = updated
            return receipt
