"""ten-sprint-plan task 1: the owner's intent in project settings."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from minions.settings.intent import PLANNER, drop_planned_goals
from minions.settings.model import (
    TRACKED_PATHS,
    Intent,
    ProjectSettings,
    SprintGoal,
    diff,
    goals_window,
)
from minions.settings.store import SettingsStore

TENANT = "00000000-0000-0000-0000-000000000001"


def _intent(**kw: object) -> Intent:
    return Intent.model_validate(kw)


def test_empty_by_default_and_older_records_stay_valid() -> None:
    s = ProjectSettings.model_validate({"permissions": {"merge": "owner_only"}})
    assert s.intent.is_empty
    assert s.intent.sprint_goals == []


def test_goals_sorted_one_per_sprint_at_most_four() -> None:
    i = _intent(sprint_goals=[{"sprint": 4, "text": "b"}, {"sprint": 3, "text": "a"}])
    assert [g.sprint for g in i.sprint_goals] == [3, 4]
    with pytest.raises(ValidationError, match="one goal per sprint"):
        _intent(sprint_goals=[{"sprint": 3, "text": "a"}, {"sprint": 3, "text": "b"}])
    with pytest.raises(ValidationError):
        _intent(sprint_goals=[{"sprint": n, "text": "x"} for n in range(1, 6)])
    with pytest.raises(ValidationError):
        SprintGoal(sprint=-1, text="x")
    assert SprintGoal(sprint=0, text="the first sprint").sprint == 0
    with pytest.raises(ValidationError):
        SprintGoal(sprint=1, text="   ")


@pytest.mark.parametrize(
    "field",
    [
        {"vision": "Launch by March"},
        {"targets": ["100 users in 3 weeks"]},
        {"sprint_goals": [{"sprint": 2, "text": "Ship billing 2027-01-05"}]},
    ],
)
def test_no_field_holds_a_date(field: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="not dates"):
        Intent.model_validate(field)


def test_limits() -> None:
    with pytest.raises(ValidationError):
        _intent(vision="x" * 601)
    with pytest.raises(ValidationError):
        _intent(targets=["a"] * 6)
    with pytest.raises(ValidationError):
        _intent(targets=["x" * 201])
    with pytest.raises(ValidationError):
        Intent.model_validate({"vision": "v", "mood": "x"})


def test_window_is_the_next_four_sprints() -> None:
    # The sprint counter numbers a project's first sprint 0.
    assert goals_window(None) == [0, 1, 2, 3]
    assert goals_window(0) == [1, 2, 3, 4]
    assert goals_window(6) == [7, 8, 9, 10]


def test_history_tracks_the_three_intent_paths() -> None:
    assert {"intent.vision", "intent.targets", "intent.sprint_goals"} <= set(TRACKED_PATHS)
    before = ProjectSettings()
    after = ProjectSettings(intent=_intent(vision="A calm inbox", targets=["Ten teams"]))
    assert [p for p, _, _ in diff(before, after)] == ["intent.vision", "intent.targets"]


def test_planned_goals_leave_the_intent_and_the_history_keeps_them(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = SettingsStore(tmp_path / "s.json")
    goals = [{"sprint": n, "text": f"goal {n}"} for n in (3, 4, 5)]
    store.save(
        TENANT,
        "p",
        ProjectSettings(intent=_intent(sprint_goals=goals)),
        by="owner",
        expected_version=0,
    )
    assert drop_planned_goals(store, TENANT, "p", 4) is True
    stored = store.get(TENANT, "p")
    assert stored is not None
    assert [g.sprint for g in stored.settings.intent.sprint_goals] == [5]
    line = store.history(TENANT, "p")[0]
    assert line.by == PLANNER and line.path == "intent.sprint_goals"
    assert line.before is not None and len(line.before) == 3  # type: ignore[arg-type]
    # Nothing left to drop, nothing saved.
    assert drop_planned_goals(store, TENANT, "p", 4) is False
    assert drop_planned_goals(store, TENANT, "unsaved", 4) is False


def test_a_concurrent_owner_save_is_not_overwritten(tmp_path) -> None:  # type: ignore[no-untyped-def]
    store = SettingsStore(tmp_path / "s.json")
    store.save(
        TENANT,
        "p",
        ProjectSettings(intent=_intent(sprint_goals=[{"sprint": 2, "text": "a"}])),
        by="owner",
        expected_version=0,
    )
    real_get = store.get
    calls = {"n": 0}

    def racing_get(tenant_id: str, project: str):  # type: ignore[no-untyped-def]
        got = real_get(tenant_id, project)
        if calls["n"] == 0 and got is not None:
            calls["n"] += 1
            # The owner saves a new vision between our read and our write.
            store.save(
                tenant_id,
                project,
                got.settings.model_copy(
                    update={"intent": got.settings.intent.model_copy(update={"vision": "new"})}
                ),
                by="owner",
                expected_version=got.version,
            )
        return got

    store.get = racing_get  # type: ignore[method-assign]
    assert drop_planned_goals(store, TENANT, "p", 2) is True
    final = real_get(TENANT, "p")
    assert final is not None
    assert final.settings.intent.vision == "new"
    assert final.settings.intent.sprint_goals == []
