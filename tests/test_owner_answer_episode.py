"""#779 A2a: acceptance only, exact binding, CAS/replay and bounded clarification."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import pytest
from pydantic import ValidationError

from minions.questions.answer_episode import (
    AnswerBinding,
    AnswerCommand,
    AnswerRefusedError,
    AnswerTarget,
    Authority,
    MemoryAnswerEpisodeStore,
)

NOW = datetime(2026, 12, 29, 14, tzinfo=UTC)


def binding(**updates) -> AnswerBinding:
    return AnswerBinding.model_validate(
        {
            "tenant_id": str(uuid4()),
            "project_id": str(uuid4()),
            "generation": 1,
            "repo": "owner/repo",
            "question_id": str(uuid4()),
            "filed_revision": "a" * 64,
            "target": {
                "kind": "planning_release",
                "target_id": str(uuid4()),
                "target_revision": "b" * 64,
            },
            **updates,
        }
    )


def authority(b, **updates) -> Authority:
    return Authority.model_validate(
        {
            "binding": b,
            "principal_id": "authenticated-owner",
            "role": "owner",
            "grant_current": True,
            "question_current": True,
            **updates,
        }
    )


def command(store, b, a, **updates) -> AnswerCommand:
    ep = store.read(b, a)
    return AnswerCommand.model_validate(
        {
            "binding": b,
            "expected_version": ep.version,
            "expected_revision": ep.revision,
            "kind": "answer",
            "choice": "answer",
            "text": "only if green",
            **updates,
        }
    )


@pytest.fixture
def setup():
    b = binding()
    a = authority(b)
    store = MemoryAnswerEpisodeStore()
    store.register(b)
    return store, b, a


def test_acceptance_is_not_effect_and_replay_returns_original(setup):
    s, b, a = setup
    c = command(s, b, a, choice="release_now", text="")
    first = s.accept(c, a, now=NOW)
    assert first.followups == 0 and first.version == 1
    assert first.previous_revision == b.initial_revision
    assert s.read(b, a).current_choice == "release_now"
    assert not ({"applied", "effect", "released", "merged", "run_id"} & first.model_dump().keys())
    replay = s.accept(c, a, now=NOW + timedelta(days=1))
    assert replay == first
    assert len(s.read(b, a).turns) == 1


def test_conditional_prose_and_context_never_authorize_release(setup):
    s, b, a = setup
    with pytest.raises(ValidationError):
        command(s, b, a, choice="release_now", text="only if CI green")
    c = command(s, b, a)
    assert s.accept(c, a, now=NOW).choice == "answer"
    assert s.read(b, a).current_choice != "release_now"
    ctx = command(s, b, a, kind="context", choice=None, text="Actually, only on staging")
    s.accept(ctx, a, now=NOW)
    assert s.read(b, a).current_choice is None
    # A new, unqualified typed answer, not inference from earlier context.
    final = command(s, b, a, choice="release_now", text="")
    assert s.accept(final, a, now=NOW).followups == 2
    assert s.read(b, a).current_choice == "release_now"


def test_owner_context_invalidates_candidate_but_preserves_history(setup):
    s, b, a = setup
    root = command(s, b, a, choice="release_now", text="")
    first = s.accept(root, a, now=NOW)
    ctx = command(s, b, a, kind="context", choice=None, text="Wait, only if CI passes")
    second = s.accept(ctx, a, now=NOW)
    ep = s.read(b, a)
    assert ep.current_choice is None
    assert ep.turns == (first, second)
    # Matching historical replay returns acceptance, not an old authorization.
    assert s.accept(root, a, now=NOW) == first
    assert s.read(b, a).current_choice is None


def test_clarify_reply_consumes_two_total_turns_and_does_not_start_work(setup):
    s, b, a = setup
    root = command(s, b, a)
    s.accept(root, a, now=NOW)
    crew = authority(b, role="crew", principal_id="worker-seat", can_clarify=True)
    clarify = command(s, b, crew, kind="clarify", choice=None, text="Do you want to release now?")
    turn = s.accept(clarify, crew, now=NOW)
    assert turn.followups == 1 and turn.crew_clarifications == 1
    assert s.read(b, a).clarification_pending and s.read(b, a).current_choice is None
    assert s.accept(clarify, crew, now=NOW) == turn
    with pytest.raises(AnswerRefusedError):
        s.accept(
            command(s, b, crew, kind="clarify", choice=None, text="Another clarification"),
            crew,
            now=NOW,
        )
    with pytest.raises(AnswerRefusedError):
        s.accept(command(s, b, a, kind="context", choice=None, text="context"), a, now=NOW)
    reply = command(s, b, a, kind="reply", choice="hold", text="Keep blocked")
    result = s.accept(reply, a, now=NOW)
    assert result.followups == 2 and s.read(b, a).at_cap
    assert s.read(b, a).current_choice == "hold"
    assert s.accept(reply, a, now=NOW) == result
    with pytest.raises(AnswerRefusedError):
        s.accept(command(s, b, a, kind="context", choice=None, text="third"), a, now=NOW)
    assert s.read(b, a).version == 3


def test_last_slot_keeps_owner_answer_possible_and_no_stranded_crew_clarification(setup):
    s, b, a = setup
    s.accept(command(s, b, a), a, now=NOW)
    crew = authority(b, role="crew", can_clarify=True, principal_id="worker")
    s.accept(command(s, b, a, kind="context", choice=None, text="1"), a, now=NOW)
    with pytest.raises(AnswerRefusedError, match="no follow-up slot"):
        s.accept(
            command(s, b, crew, kind="clarify", choice=None, text="would strand reply"),
            crew,
            now=NOW,
        )
    with pytest.raises(AnswerRefusedError, match="last follow-up"):
        s.accept(command(s, b, a, kind="context", choice=None, text="2"), a, now=NOW)
    assert s.read(b, a).version == 2
    assert s.read(b, a).current_choice is None
    s.accept(command(s, b, a, choice="release_now", text=""), a, now=NOW)
    assert s.read(b, a).current_choice == "release_now"
    assert s.read(b, a).at_cap
    assert not s.read(b, a).clarification_pending


@pytest.mark.parametrize(
    "updates", [{"grant_current": False}, {"question_current": False}, {"preview": True}]
)
def test_unavailable_authority_before_any_replay_or_read(setup, updates):
    s, b, a = setup
    c = command(s, b, a)
    s.accept(c, a, now=NOW)
    bad = authority(b, **updates)
    with pytest.raises(AnswerRefusedError):
        s.accept(c, bad, now=NOW)
    with pytest.raises(AnswerRefusedError):
        s.read(b, bad)
    assert s.read(b, a).version == 1


@pytest.mark.parametrize(
    "field,value",
    [
        ("tenant_id", uuid4()),
        ("project_id", uuid4()),
        ("generation", 2),
        ("repo", "owner/other"),
        ("question_id", uuid4()),
        ("filed_revision", "c" * 64),
        (
            "target",
            AnswerTarget(kind="planning_release", target_id=uuid4(), target_revision="b" * 64),
        ),
    ],
)
def test_wrong_scope_or_target_not_visible_or_mutable(setup, field, value):
    s, b, a = setup
    c = command(s, b, a)
    s.accept(c, a, now=NOW)
    foreign = b.model_copy(update={field: value})
    bad = authority(foreign)
    with pytest.raises(AnswerRefusedError):
        s.accept(c, bad, now=NOW)
    with pytest.raises(AnswerRefusedError):
        s.read(b, bad)
    with pytest.raises(AnswerRefusedError):
        s.read(foreign, bad)
    stale = c.model_copy(update={"binding": foreign})
    with pytest.raises(AnswerRefusedError):
        s.accept(stale, bad, now=NOW)
    assert s.read(b, a).version == 1


def test_no_legacy_binding_no_rebinding_and_wrong_actor_refused(setup):
    s, b, a = setup
    f = b.model_copy(update={"generation": 2})
    with pytest.raises(AnswerRefusedError):
        s.register(f)
    c = command(s, b, a)
    crew = authority(b, role="crew", can_clarify=True, principal_id="worker")
    with pytest.raises(AnswerRefusedError, match="owner answer required"):
        s.accept(c, crew, now=NOW)
    with pytest.raises(AnswerRefusedError, match="original owner answer"):
        s.accept(command(s, b, crew, kind="clarify", choice=None, text="?"), crew, now=NOW)
    assert s.read(b, a).version == 0
    s.accept(c, a, now=NOW)
    with pytest.raises(AnswerRefusedError):
        s.accept(command(s, b, a, kind="clarify", choice=None, text="fake role"), a, now=NOW)
    with pytest.raises(AnswerRefusedError):
        s.accept(
            command(s, b, a, kind="reply", choice="hold", text="nothing to reply to"), a, now=NOW
        )


def race(store, commands, actors):
    gate = Barrier(len(commands))

    def submit(x):
        c, a = x
        gate.wait(timeout=5)
        try:
            return store.accept(c, a, now=NOW)
        except AnswerRefusedError:
            return None

    with ThreadPoolExecutor(max_workers=len(commands)) as pool:
        return list(pool.map(submit, zip(commands, actors, strict=True)))


def test_competing_tabs_exact_replay_and_conflicting_cas(setup):
    s, b, a = setup
    yes = command(s, b, a, choice="release_now", text="")
    no = command(s, b, a, choice="hold", text="no")
    outcomes = race(s, [yes, no], [a, a])
    assert sum(o is not None for o in outcomes) == 1
    assert s.read(b, a).version == 1
    winner = yes if outcomes[0] else no
    assert race(s, [winner, winner], [a, a]) == [s.read(b, a).turns[0]] * 2
    assert s.read(b, a).version == 1


def test_concurrent_last_slot_and_identical_replays(setup):
    s, b, a = setup
    s.accept(command(s, b, a), a, now=NOW)
    s.accept(command(s, b, a, kind="context", choice=None, text="first"), a, now=NOW)
    c1 = command(s, b, a, choice="answer", text="second A")
    c2 = command(s, b, a, choice="answer", text="second B")
    outcomes = race(s, [c1, c2], [a, a])
    assert sum(o is not None for o in outcomes) == 1
    assert s.read(b, a).followups == 2
    assert s.read(b, a).version == 3


def test_version_and_revision_both_required_no_bool_placeholder_or_newline(setup):
    s, b, a = setup
    c = command(s, b, a)
    with pytest.raises(ValidationError):
        command(s, b, a, expected_version=True)
    with pytest.raises(ValidationError):
        command(s, b, a, expected_revision="a" * 64 + "\n")
    with pytest.raises(ValidationError):
        binding(generation=True)
    with pytest.raises(ValidationError):
        binding(filed_revision="unknown")
    with pytest.raises(ValidationError):
        authority(b, grant_current="true")
    with pytest.raises(AnswerRefusedError, match="stale"):
        s.accept(c.model_copy(update={"expected_revision": "c" * 64}), a, now=NOW)
    assert s.read(b, a).version == 0
    s.accept(c, a, now=NOW)
    with pytest.raises(AnswerRefusedError):
        s.accept(
            command(s, b, a, kind="context", choice=None, text="backdated"),
            a,
            now=NOW - timedelta(seconds=1),
        )


def test_wrong_pr_target_shape_and_no_text_as_permission():
    with pytest.raises(ValidationError):
        AnswerTarget(kind="pr_ruling", target_id=uuid4(), target_revision="a" * 64)
    with pytest.raises(ValidationError):
        AnswerTarget(
            kind="planning_release", target_id=uuid4(), target_revision="a" * 64, pr_number=1
        )
    b = binding(
        target=AnswerTarget(kind="work_request", target_id=uuid4(), target_revision="b" * 64)
    )
    with pytest.raises(ValidationError):
        AnswerCommand(
            binding=b,
            expected_version=0,
            expected_revision=b.initial_revision,
            kind="answer",
            choice="release_now",
        )
