"""Project settings: model, JSON store, compare-and-set, history, generated
web files (openspec project-settings, task 1)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError

from minions.generated_stamp import unstamped
from minions.settings.model import (
    TRACKED_PATHS,
    Consent,
    IssuePolicy,
    Permissions,
    ProjectSettings,
    consent_state,
    diff,
    json_schema,
)
from minions.settings.store import SettingsStore, StaleSettingsError
from minions.settings.wording import MERGE, wording_document

TID = "11111111-1111-1111-1111-111111111111"
NOW = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
GENERATED = Path(__file__).resolve().parents[1] / "web/lib/generated"


def test_defaults_are_the_strictest() -> None:
    p = ProjectSettings().permissions
    assert (p.merge, p.sprint_plans, p.direction, p.consent) == (
        "owner_only", "owner_approves", "owner_approves", None,
    )  # fmt: skip


def test_unknown_keys_and_values_are_refused() -> None:
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"permissions": {"merge": "crew_all"}})
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"permissions": {"merges": "crew_low"}})
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"permissions": {"direction": "crew"}})
    with pytest.raises(ValidationError):
        ProjectSettings.model_validate({"surprise": {}})


def test_an_older_record_without_newer_sections_stays_valid() -> None:
    assert ProjectSettings.model_validate({}).permissions.merge == "owner_only"


def test_consent_lasts_30_days_and_pause_wins() -> None:
    c = Consent.granted(NOW)
    assert c.expires_at - c.consented_at == timedelta(days=30)
    assert c.state(NOW + timedelta(days=29)) == "active"
    assert c.state(NOW + timedelta(days=30)) == "expired"
    assert c.model_copy(update={"paused": True}).state(NOW) == "paused"
    assert consent_state(None, NOW) == "none"
    with pytest.raises(ValidationError):
        Consent(consented_at=NOW, expires_at=NOW)


def _crew(merge: str = "crew_low") -> ProjectSettings:
    return ProjectSettings(
        permissions=Permissions(merge=merge, consent=Consent.granted(NOW))  # type: ignore[arg-type]
    )


def test_diff_names_each_changed_path() -> None:
    before = ProjectSettings()
    after = _crew()
    assert [p for p, _, _ in diff(before, after)] == ["permissions.merge", "permissions.consent"]
    (merge,) = [d for d in diff(before, after) if d[0] == "permissions.merge"]
    assert merge[1:] == ("owner_only", "crew_low")
    assert diff(after, after) == []


def test_first_save_records_every_tracked_path(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    saved = store.save(TID, "demo", ProjectSettings(), by="migration", expected_version=0, now=NOW)
    assert saved.version == 1
    assert len(store.history(TID, "demo", limit=50)) == len(TRACKED_PATHS)


def test_compare_and_set_refuses_a_stale_edit(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    store.save(TID, "demo", ProjectSettings(), by="u1", expected_version=0, now=NOW)
    store.save(TID, "demo", _crew(), by="u1", expected_version=1, now=NOW)
    with pytest.raises(StaleSettingsError, match="changed by someone else"):
        store.save(TID, "demo", ProjectSettings(), by="u2", expected_version=1, now=NOW)
    with pytest.raises(StaleSettingsError):
        store.save(TID, "fresh", ProjectSettings(), by="u2", expected_version=3, now=NOW)
    got = store.get(TID, "demo")
    assert got is not None and got.version == 2 and got.settings.permissions.merge == "crew_low"


def test_history_is_newest_first_and_per_project(tmp_path: Path) -> None:
    store = SettingsStore(tmp_path / "s.json")
    store.save(TID, "demo", ProjectSettings(), by="migration", expected_version=0, now=NOW)
    store.save(TID, "other", ProjectSettings(), by="migration", expected_version=0, now=NOW)
    store.save(TID, "demo", _crew(), by="owner", expected_version=1, now=NOW + timedelta(minutes=5))
    lines = store.history(TID, "demo", limit=2)
    assert [(c.by, c.version) for c in lines] == [("owner", 2), ("owner", 2)]
    assert all(c.project == "demo" for c in store.history(TID, "demo", limit=50))


def test_a_missing_record_reads_as_none(tmp_path: Path) -> None:
    assert SettingsStore(tmp_path / "s.json").get(TID, "demo") is None


def test_issue_policy_keeps_todays_rules() -> None:
    p = IssuePolicy.model_validate(
        {
            "auto_approve": [{"cls": "bug", "max_risk": "medium"}],
            "never_auto_approve": [{"cls": "auth"}],
        }
    )
    assert p.auto_approve[0].max_risk == "medium" and p.never_auto_approve[0].cls == "auth"


def test_every_merge_choice_has_words() -> None:
    assert set(MERGE) == {"owner_only", "crew_low", "crew_low_medium"}


# Regenerate both with:
#   PYTHONPATH=src python -c "import json; from minions.settings.model import json_schema;
#   from minions.settings.wording import wording_document as w;
#   open('web/lib/generated/project-settings.schema.json','w').write(json.dumps(json_schema(), indent=2, sort_keys=True)+'\n');
#   open('web/lib/generated/project-settings-wording.json','w').write(json.dumps(w(), indent=2)+'\n')"
def test_generated_schema_matches_the_model() -> None:
    data = json.loads((GENERATED / "project-settings.schema.json").read_text())
    assert data["_generated"]["generator"] == "minions.settings.model.json_schema"
    assert unstamped(data) == json_schema()


def test_generated_wording_matches() -> None:
    data = json.loads((GENERATED / "project-settings-wording.json").read_text())
    assert data["_generated"]["generator"] == "minions.settings.wording.wording_document"
    assert unstamped(data) == wording_document()
