"""Read-only picture loader: every read recorded, nothing read as empty."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

from minions.resilience import (
    ProgressState,
    ReadOutcome,
    Scope,
    classify_progress,
    detect_all,
    render_picture,
)
from minions.resilience.loader import load_picture

NOW = datetime(2027, 1, 2, 9, 0, tzinfo=UTC)
HEAD = "a" * 40


class Boom(Exception):
    def __init__(self, code: int) -> None:
        super().__init__(code)
        self.status_code = code


class FakeReader:
    repo = "org/repo"

    def __init__(self, **fail: int) -> None:
        self.fail = fail
        self.calls: list[str] = []

    def _maybe(self, name: str) -> None:
        self.calls.append(name)
        if name in self.fail:
            raise Boom(self.fail[name])

    def get_default_branch(self) -> str:
        self._maybe("branch")
        return "main"

    def get_branch_ref(self, branch: str) -> Any:
        self._maybe("ref")
        return SimpleNamespace(sha=HEAD)

    def get_branch_protection(self, branch: str) -> dict[str, Any] | None:
        self._maybe("protection")
        return {"required_status_checks": {"contexts": ["tests + lint + types"]}}

    def list_open_pull_requests(self, *, per_page: int = 50) -> list[dict[str, Any]]:
        self._maybe("prs")
        return [{"number": 7, "head_sha": "b" * 40}]

    def list_commit_check_runs(self, sha: str) -> list[dict[str, Any]]:
        self._maybe(f"checks:{sha[:1]}")
        return [
            {
                "name": "tests + lint + types",
                "status": "completed",
                "conclusion": "success",
                "head_sha": sha,
                "id": 11,
            }
        ]


def test_complete_read_renders_passing_and_delivery_unknown() -> None:
    p = load_picture(FakeReader(), Scope("t", "p", "org/repo"), NOW)
    assert p.head_checks_read is ReadOutcome.COMPLETE and p.prs_read is ReadOutcome.COMPLETE
    assert p.required_checks == (("checks", "tests + lint + types"),)
    text = render_picture(p)
    assert "required checks passing" in text and "org/repo#7" in text
    assert classify_progress(p, NOW)[0] is ProgressState.UNKNOWN
    assert [o.label for o in detect_all(p, NOW)] == ["unknown"]


def test_failed_reads_are_recorded_never_empty() -> None:
    p = load_picture(FakeReader(prs=403, ref=500), Scope("t", "p", "org/repo"), NOW)
    assert p.prs_read is ReadOutcome.NO_ACCESS and p.head_checks_read is ReadOutcome.UNREADABLE
    text = render_picture(p)
    assert "not a count of zero" in text and "not known to pass" in text


def test_partial_pr_checks_mark_prs_partial() -> None:
    p = load_picture(FakeReader(**{"checks:b": 502}), Scope("t", "p", "org/repo"), NOW)
    assert p.prs_read is ReadOutcome.PARTIAL


def test_loader_only_reads() -> None:
    r = FakeReader()
    load_picture(r, Scope("t", "p", "org/repo"), NOW)
    assert set(r.calls) == {"branch", "ref", "protection", "prs", "checks:a", "checks:b"}
