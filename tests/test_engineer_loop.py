"""engineer-loop task 2: the self-verification on the live PR, by mode."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from minions.approval.store import DecisionStore
from minions.crews.engineer_runs_store import EngineerRunStore
from minions.engineer.loop import engineer_loop_mode, ts_aliases
from minions.engineer.verify import MARKER
from minions.github.models import PullRequest
from minions.scheduled.pr_review_loop import run_pr_review_loop
from minions.settings.store import SettingsStore
from tests.test_pr_review_loop import PROJECTS_DIR, _decision, _FakeGH, _run_record, _save_record
from tests.test_settings_merge_paths import CREW, FOUNDER

HEAD = "f" * 40
GOOD = {
    "src/app/__init__.py": "",
    "src/app/core.py": "def run():\n    return 1\n",
    "src/app.py": "from app.core import run\n",
    "tests/test_app.py": "def test_x():\n    assert True\n",
}
BROKEN = {**GOOD, "src/app.py": "from app.core import run, stop\n"}


class _VerifyGH(_FakeGH):
    def __init__(self, tree: dict[str, str], checks: list[dict[str, str]], body: str = "") -> None:
        super().__init__({21: ("success", None)})
        self.tree, self.checks, self.body = tree, checks, body

    def get_pull_request(self, number: int) -> PullRequest:
        pr = super().get_pull_request(number)
        return pr.model_copy(update={"head_sha": HEAD, "body": self.body})

    def get_tree_entries(self, sha: str) -> dict[str, tuple[str, str]]:
        return dict.fromkeys(self.tree, ("100644", "x"))

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self.tree.get(path)

    def get_merge_base(self, *, base: str, head: str) -> str:
        return "b" * 40

    def list_commit_check_runs(self, sha: str) -> list[dict[str, str]]:
        return self.checks

    def get_default_branch(self) -> str:
        return "main"

    def list_issue_comments(self, **_: Any) -> list[dict[str, Any]]:
        return []

    def list_files(self, **_: Any) -> list[str]:
        return list(self.tree)


@pytest.fixture(autouse=True)
def _founder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", FOUNDER)


def _sweep(tmp_path: Path, gh: _VerifyGH, times: int = 1) -> Any:
    decisions = DecisionStore(tmp_path / "decisions.json")
    runs = EngineerRunStore(tmp_path / "runs.json")
    d = _decision()
    decisions.save(d)
    _save_record(runs, _run_record(str(d.id), pr_number=21))
    settings = SettingsStore(tmp_path / "settings.json")
    settings.save(FOUNDER, "Demo", CREW, by="owner", expected_version=0)
    for _ in range(times):
        run_pr_review_loop(
            projects_dir=PROJECTS_DIR, store=decisions, engineer_runs_store=runs,
            open_github_client=lambda _m: gh, settings_store=settings,
        )  # fmt: skip
    rec = runs.get(str(d.id))
    assert rec is not None
    return rec


def _posted(gh: _VerifyGH) -> list[str]:
    return [b for _n, b in gh.comments if b.startswith(MARKER)]


GREEN = [{"name": "ci", "conclusion": "success"}]


def test_on_mode_a_contradicted_pr_does_not_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MINIONS_ENGINEER_LOOP", "on")
    gh = _VerifyGH(BROKEN, GREEN)
    rec = _sweep(tmp_path, gh)
    assert gh.merge_calls == []
    assert rec.verification_ok is False and rec.verified_head_sha == HEAD
    assert "imports `stop` from `app.core`" in rec.verification_contradictions[0]
    assert (rec.merge_blocked_reason or "").startswith("self-verification")
    assert len(_posted(gh)) == 1 and "must not merge" in _posted(gh)[0]


def test_on_mode_a_verified_pr_merges(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_ENGINEER_LOOP", "on")
    gh = _VerifyGH(GOOD, GREEN, body="Tests pass.")
    rec = _sweep(tmp_path, gh)
    assert gh.merge_calls == [21]
    assert rec.verification_ok is True


def test_shadow_mode_records_what_it_would_block_and_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MINIONS_ENGINEER_LOOP", raising=False)
    gh = _VerifyGH(BROKEN, GREEN)
    rec = _sweep(tmp_path, gh)
    assert gh.merge_calls == [21]
    assert (rec.shadow_would_block or "").startswith("self-verification: ")
    assert len(_posted(gh)) == 1


def test_off_mode_runs_nothing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_ENGINEER_LOOP", "off")
    gh = _VerifyGH(BROKEN, GREEN)
    rec = _sweep(tmp_path, gh)
    assert _posted(gh) == [] and rec.verified_head_sha is None
    assert gh.merge_calls == [21]


def test_a_head_is_verified_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_ENGINEER_LOOP", "on")
    gh = _VerifyGH(BROKEN, GREEN)
    _sweep(tmp_path, gh, times=2)
    assert len(_posted(gh)) == 1


def test_mode_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw, mode in [("", "shadow"), ("ON", "on"), ("off", "off"), ("maybe", "shadow")]:
        monkeypatch.setenv("MINIONS_ENGINEER_LOOP", raw)
        assert engineer_loop_mode() == mode


def test_ts_aliases_come_from_tsconfig_paths() -> None:
    tree = {
        "web/tsconfig.json": '{\n  // comment\n  "compilerOptions": {"paths": {"@/*": ["./*"]},},\n}',
        "tsconfig.json": '{"compilerOptions": {"baseUrl": "src", "paths": {"~/*": ["lib/*"]}}}',
    }
    assert ts_aliases(set(tree), tree.get) == {"@/": "web/", "~/": "src/lib/"}
