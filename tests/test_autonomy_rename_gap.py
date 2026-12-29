"""Dot commercial audit Finding 1: the protected-file rename gap.

The autonomy gates checked only a changed file's destination
(``filename``). Renaming a protected file to an innocent name therefore
passed the risk floor, the protected-paths gate, the work order's NOT
restrictions and scope validation. Every check now applies to BOTH
paths of a rename, and the GitHub client carries ``previous_filename``
through from the API. Deleting a protected file is held at least as
strictly as modifying it.
"""

from __future__ import annotations

from typing import Any

import httpx

from minions.autonomy.gates import GateInputs, evaluate
from minions.autonomy.review import deleted_test_files
from minions.autonomy.risk import (
    changed_paths,
    not_violations,
    protected_hits,
    risk_floor,
    scope_mismatch,
)
from minions.github.client import GitHubClient

PROTECTED = "src/auth/session.py"
PLAIN = "src/plain.py"


def _rename(src: str, dst: str) -> dict[str, Any]:
    return {
        "filename": dst,
        "previous_filename": src,
        "status": "renamed",
        "additions": 0,
        "deletions": 0,
        "patch": "",
    }


def _inputs(files: list[dict[str, Any]], **kw: Any) -> GateInputs:
    base: dict[str, Any] = {
        "mode": "shadow",
        "planner_risk": "low",
        "files": files,
        "head_sha": "abc",
        "reviewed_head_sha": "abc",
        "reviewers_approved": True,
        "ci_conclusion": "success",
        "labels": [],
        "owner_must_merge": False,
        "budget_ok": True,
    }
    base.update(kw)
    return GateInputs(**base)


def test_changed_paths_covers_both_sides_of_a_rename() -> None:
    assert changed_paths(_rename(PROTECTED, PLAIN)) == [PLAIN, PROTECTED]
    plain = {"filename": PLAIN, "status": "modified"}
    assert changed_paths(plain) == [PLAIN]


def test_a_protected_file_renamed_away_is_held() -> None:
    files = [_rename(PROTECTED, PLAIN)]
    assert protected_hits(files) and PROTECTED in protected_hits(files)[0]
    assert risk_floor(files)[0] == "high"
    v = evaluate(_inputs(files))
    assert v.outcome == "left_for_owner" and v.effective_risk == "high"
    assert "protected_paths" in [g.name for g in v.failed]
    # Scope: planning only the innocent destination does not cover the source.
    assert scope_mismatch([PLAIN], files) is True


def test_a_rename_into_a_protected_path_is_protected() -> None:
    files = [_rename(PLAIN, PROTECTED)]
    assert protected_hits(files) and PROTECTED in protected_hits(files)[0]
    assert risk_floor(files)[0] == "high"
    v = evaluate(_inputs(files))
    assert v.outcome == "left_for_owner"
    assert "protected_paths" in [g.name for g in v.failed]


def test_a_not_listed_path_renamed_away_is_a_violation() -> None:
    order = {"not_paths": [PROTECTED], "not_symbols": []}
    violations = not_violations(order, [_rename(PROTECTED, PLAIN)])
    assert violations and PROTECTED in violations[0]
    # And renaming INTO a NOT-listed path is a violation too.
    order = {"not_paths": [PLAIN], "not_symbols": []}
    assert not_violations(order, [_rename(PROTECTED, PLAIN)])


def test_a_protected_file_deleted_is_held() -> None:
    files = [
        {
            "filename": PROTECTED,
            "status": "removed",
            "additions": 0,
            "deletions": 40,
            "patch": "",
        }
    ]
    assert protected_hits(files)
    assert risk_floor(files)[0] == "high"
    v = evaluate(_inputs(files))
    assert v.outcome == "left_for_owner"
    assert "protected_paths" in [g.name for g in v.failed]


def test_an_ordinary_rename_of_an_unprotected_file_is_unaffected() -> None:
    files = [_rename("src/a.py", "src/b.py")]
    assert protected_hits(files) == []
    assert risk_floor(files)[0] == "low"
    assert not_violations({"not_paths": ["docs/internal"]}, files) == []
    assert scope_mismatch(["src/a.py", "src/b.py"], files) is False
    v = evaluate(_inputs(files))
    assert v.outcome == "would_merge" and v.failed == []


def test_a_test_file_renamed_to_a_non_test_path_is_a_deletion() -> None:
    files = [_rename("tests/test_app.py", "src/app.py")]
    assert deleted_test_files(files) == [
        "test file deleted: tests/test_app.py (renamed to src/app.py)"
    ]
    # A test file renamed to another test path is a move, not a deletion.
    assert deleted_test_files([_rename("tests/test_app.py", "tests/test_app2.py")]) == []


def test_the_github_client_carries_previous_filename() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=[
                {
                    "filename": PLAIN,
                    "previous_filename": PROTECTED,
                    "status": "renamed",
                    "additions": 0,
                    "deletions": 0,
                }
            ],
        )

    client = GitHubClient(token="x", repo="o/r", transport=httpx.MockTransport(handler))
    files = client.list_pull_request_files(7, per_page=100)
    assert files[0]["previous_filename"] == PROTECTED
    assert protected_hits(files)
