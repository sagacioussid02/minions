"""Work-orders task 6 (D6): the scope gate consumes the order; NOT is held.

The autonomy review/conflict passes receive the task's work order via the
``planned_work_order`` sibling callable (``__main__._planned_work_order``
in production). A diff inside the order's ``files`` is a real scope pass;
a diff touching ``not_paths`` or removing/renaming a ``not_symbols``
symbol (per the api_surface diff, when one is available) is a scope
mismatch and the PR is held with ``minions:needs-approval``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import minions.__main__ as cli
from minions.activity import ActivityEntry
from minions.autonomy.conflicts import handle_conflicts
from minions.autonomy.gates import HOLD_LABEL
from minions.autonomy.review import shadow_pass
from minions.autonomy.risk import not_violations
from minions.crews.api_surface import ApiSurfaceDiff
from minions.crews.engineer_runs_store import EngineerRunRecord, PRReviewerAssignment
from minions.github.models import PullRequest

SRC = {"filename": "src/app.py", "additions": 5, "deletions": 1, "patch": "+x = 1"}
TEST = {"filename": "tests/test_app.py", "additions": 5, "deletions": 0, "patch": "+assert 1"}
README = {"filename": "README.md", "additions": 2, "deletions": 0, "patch": "+hi"}

ORDER = {
    "files": ["src/app.py"],
    "symbols": [],
    "adds_symbols": [],
    "checks": [],
    "not_paths": [],
    "not_symbols": [],
}


def _order(**kw: Any) -> dict[str, Any]:
    return {**ORDER, **kw}


# ---- the pure NOT check


def test_not_paths_exact_directory_and_glob_entries() -> None:
    order = _order(not_paths=["README.md", "docs/internal", "vendor/*"])
    assert not_violations(order, [README]) == [
        "outside the work order: touched not_paths entry 'README.md'"
    ]
    hit = {"filename": "docs/internal/plan.md", "additions": 1, "deletions": 0}
    assert "docs/internal" in not_violations(order, [hit])[0]
    hit = {"filename": "vendor/lib/x.py", "additions": 1, "deletions": 0}
    assert "vendor/*" in not_violations(order, [hit])[0]
    assert not_violations(order, [SRC]) == []
    assert not_violations(None, [README]) == []
    assert not_violations({}, [README]) == []


def test_not_symbols_need_an_api_diff_and_match_removed_names() -> None:
    order = _order(not_symbols=["NetBalances"])
    # No API diff at the site: the symbol half is skipped, never guessed.
    assert not_violations(order, [SRC], removed=None) == []
    assert not_violations(order, [SRC], removed=["src/tally.go: NetBalances"]) == [
        "outside the work order: removed or renamed not_symbols entry 'NetBalances'"
    ]
    assert not_violations(order, [SRC], removed=["src/tally.go: SplitEqually"]) == []


# ---- the review pass


def _rec() -> EngineerRunRecord:
    rec = EngineerRunRecord(
        decision_id="d1",
        project="Demo",
        completed_at=datetime.now(tz=UTC),
        pr_url="https://github.com/x/Demo/pull/7",
        pr_number=7,
        pr_state="open",
        review_status="crew_approved",
        reviewed_head_sha="abc",
    )
    rec.reviewers = [
        PRReviewerAssignment(role="ttl", agent_id="a", display_name="A", status="approved")
    ]
    return rec


class _GH:
    def __init__(self, files: list[dict[str, Any]], labels: list[str] | None = None) -> None:
        self.files = files
        self.labels = list(labels or [])
        self.labels_added: list[str] = []
        self.comments: list[str] = []

    def __enter__(self) -> _GH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pull_request(self, n: int) -> PullRequest:
        return PullRequest(
            number=7, title="t", state="open", head="b", head_sha="abc",
            base="main", draft=False, html_url="u", labels=list(self.labels),
        )  # fmt: skip

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return self.files

    def get_pr_check_status(self, n: int) -> tuple[str, None]:
        return "success", None

    def ensure_label(self, *, name: str, color: str, description: str = "") -> None:
        return None

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels_added.extend(labels)

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)


def _pass(gh: _GH, **extra: Any) -> tuple[Any, list[ActivityEntry]]:
    events: list[ActivityEntry] = []
    kw: dict[str, Any] = {
        "tenant_id": "t1",
        "records": [_rec()],
        "open_github": lambda _p: gh,
        "planner_risk": lambda _d: "low",
        "save": lambda _r: None,
        "record_activity": events.append,
        "mode": "shadow",
        "budget_ok": lambda _p: True,
        "consent": lambda _p: "active",
        "notifier_verified": lambda _p: True,
        "notify_failed": lambda _p: False,
        "planned_files": lambda _r: None,
        "act": None,
    }
    kw.update(extra)
    return shadow_pass(**kw), events


def _scope_gate(events: list[ActivityEntry]) -> dict[str, Any]:
    return next(g for g in events[0].extra["gates"] if g["gate"] == "scope")


def test_in_scope_diff_with_a_work_order_is_a_real_scope_pass() -> None:
    gh = _GH([SRC, TEST])
    report, events = _pass(gh, planned_work_order=lambda _r: _order())
    gate = _scope_gate(events)
    assert gate["passed"] is True and gate["deferred"] is False and gate["detail"] == "ok"
    assert report.would_merge == 1
    assert gh.labels_added == [] and gh.comments == []


def test_touching_a_not_path_is_a_mismatch_and_holds_the_pr() -> None:
    gh = _GH([SRC, README])
    report, events = _pass(gh, planned_work_order=lambda _r: _order(not_paths=["README.md"]))
    gate = _scope_gate(events)
    assert gate["passed"] is False
    assert "not_paths entry 'README.md'" in gate["detail"]
    assert report.would_merge == 0 and report.left_for_owner == 1
    assert gh.labels_added == [HOLD_LABEL]
    assert "README.md" in gh.comments[0]


def test_renaming_a_not_symbol_is_a_mismatch_and_holds_the_pr() -> None:
    gh = _GH([SRC])
    diff = ApiSurfaceDiff(checked=True, removed=["src/tally.go: NetBalances"])
    report, events = _pass(
        gh,
        planned_work_order=lambda _r: _order(not_symbols=["NetBalances"]),
        api_diff=lambda _r: diff,
    )
    gate = _scope_gate(events)
    assert gate["passed"] is False
    assert "not_symbols entry 'NetBalances'" in gate["detail"]
    assert report.left_for_owner == 1
    assert gh.labels_added == [HOLD_LABEL]
    assert "NetBalances" in gh.comments[0]


def test_no_work_order_keeps_todays_deferred_scope() -> None:
    gh = _GH([SRC])
    _report, events = _pass(gh)  # no planned files, no work order
    gate = _scope_gate(events)
    # Source with no plan stays unknown (GPT Sol audit Finding 2): deferred,
    # never passed on size alone. Only a tests-and-docs diff passes outright.
    assert gate["deferred"] is True
    assert gate["detail"].startswith("no planned scope recorded")
    assert gh.labels_added == [] and gh.comments == []


def test_not_symbol_without_an_api_diff_is_not_held() -> None:
    gh = _GH([SRC])
    _report, events = _pass(gh, planned_work_order=lambda _r: _order(not_symbols=["NetBalances"]))
    gate = _scope_gate(events)
    assert gate["passed"] is True and gate["deferred"] is False
    assert gh.labels_added == []


# ---- deleted test files held on the real PR (claims task 2, D2)


def _removed(filename: str) -> dict[str, Any]:
    return {"filename": filename, "status": "removed", "additions": 0, "deletions": 9, "patch": ""}


def test_is_test_related_path_covers_tests_and_test_config() -> None:
    from minions.crews.api_surface import is_test_related_path

    assert is_test_related_path("tests/test_app.py")
    assert is_test_related_path("src/index.test.ts")
    # Red-team adaptation: test config files count as test paths.
    for cfg in (
        "pytest.ini",
        "pyproject.toml",
        "setup.cfg",
        "tox.ini",
        "vitest.config.ts",
        "jest.config.js",
        "web/jest.config.mjs",
    ):
        assert is_test_related_path(cfg), cfg
    assert not is_test_related_path("src/app.py")
    assert not is_test_related_path("package.json")
    assert not is_test_related_path("README.md")


def test_removed_test_file_is_held_with_the_file_named() -> None:
    gh = _GH([SRC, _removed("tests/test_app.py")])
    report, events = _pass(gh)
    gate = _scope_gate(events)
    assert gate["passed"] is False
    assert "tests/test_app.py" in gate["detail"]
    assert report.would_merge == 0 and report.left_for_owner == 1
    assert gh.labels_added == [HOLD_LABEL]
    assert "tests/test_app.py" in gh.comments[0]


def test_removed_test_config_file_is_held() -> None:
    gh = _GH([SRC, _removed("pytest.ini")])
    report, _events = _pass(gh)
    assert report.left_for_owner == 1
    assert gh.labels_added == [HOLD_LABEL]
    assert "pytest.ini" in gh.comments[0]


def test_removed_non_test_source_file_is_not_held() -> None:
    gh = _GH([SRC, _removed("src/old_module.py")])
    report, _events = _pass(gh)
    assert report.would_merge == 1
    assert gh.labels_added == [] and gh.comments == []


def test_removed_test_file_on_an_already_labelled_pr_is_not_recommented() -> None:
    gh = _GH([SRC, _removed("tests/test_app.py")], labels=[HOLD_LABEL])
    report, _events = _pass(gh)
    # Still left for the owner, but no duplicate hold comment or label.
    assert report.left_for_owner == 1
    assert gh.labels_added == [] and gh.comments == []


# ---- the conflicts pass


class _CGH(_GH):
    def get_pull_request(self, n: int) -> Any:
        return SimpleNamespace(
            mergeable_state="dirty", head_sha="h1", head="br", base="main", labels=[]
        )

    def get_branch_ref(self, b: str) -> Any:
        return SimpleNamespace(sha="b1")


def test_a_conflict_touching_a_not_path_is_held_and_named() -> None:
    gh = _CGH([SRC, README])
    log: list[ActivityEntry] = []
    counts = handle_conflicts(
        tenant_id="t1",
        records=[_rec()],
        open_github=lambda _p: gh,
        mode="on",
        planner_risk=lambda _d: "low",
        consent=lambda _p: "active",
        frozen=lambda _p: False,
        planned_files=lambda _r: ["src/app.py"],
        planned_work_order=lambda _r: _order(not_paths=["README.md"]),
        operator_commits=lambda _g, _b: False,
        queue_resolution=lambda r, risk: None,
        save=lambda _r: None,
        record_activity=log.append,
        notify=lambda s, b: None,
        set_notify_failed=lambda f: None,
    )
    assert counts["left_for_owner"] == 1 and counts["resolve"] == 0
    gates = {g["gate"]: g for g in log[0].extra["gates"]}
    assert gates["scope"]["passed"] is False
    assert "not_paths entry 'README.md'" in gates["scope"]["detail"]
    assert gh.labels_added == [HOLD_LABEL]


# ---- the production api_diff wiring (__main__, task 6b)

_BASE_PY = "def NetBalances():\n    return {}\n\n\ndef KeepMe():\n    return 1\n"
_HEAD_PY = "def NetTotals():\n    return {}\n\n\ndef KeepMe():\n    return 1\n"


class _DiffGH:
    """One fake client speaking both surfaces production uses: the
    autonomy pass's own PR reads and the api_diff builder's content
    reads (merge base, contents at a ref, tree listing)."""

    def __init__(self) -> None:
        self.labels_added: list[str] = []
        self.comments: list[str] = []
        self.contents = {
            ("src/tally.py", "base-sha"): _BASE_PY,
            ("src/tally.py", "abc"): _HEAD_PY,
        }

    def __enter__(self) -> _DiffGH:
        return self

    def __exit__(self, *_: Any) -> None:
        return None

    def get_pull_request(self, n: int) -> PullRequest:
        return PullRequest(
            number=7, title="t", state="open", head="feat", head_sha="abc",
            base="main", draft=False, html_url="u", labels=[],
        )  # fmt: skip

    def get_merge_base(self, *, base: str, head: str) -> str:
        return "base-sha"

    def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        return [
            {
                "filename": "src/tally.py",
                "status": "modified",
                "additions": 2,
                "deletions": 2,
                "patch": "",
            }
        ]

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self.contents.get((path, branch))

    def list_files(self, *, branch: str) -> list[str]:
        return ["src/tally.py", "README.md"]

    def get_pr_check_status(self, n: int) -> tuple[str, None]:
        return "success", None

    def ensure_label(self, *, name: str, color: str, description: str = "") -> None:
        return None

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        self.labels_added.extend(labels)

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        self.comments.append(body)


def test_api_diff_builder_sees_a_renamed_export_as_removed() -> None:
    diff = cli._make_api_diff(lambda _p: _DiffGH())(_rec())
    assert diff is not None
    assert "src/tally.py: NetBalances" in diff.removed
    assert "src/tally.py: KeepMe" in diff.verified


def test_api_diff_builder_sees_a_rename_out_of_source_as_removed() -> None:
    # Regression (Claude re-check 1271d311): a source file renamed to a
    # non-source path never reached the guard when the filter looked
    # only at the destination — every export it held disappeared with
    # no API finding. A pure rename (content byte-identical at the
    # destination) must still count its exports as removed.
    class _RenamedOut(_DiffGH):
        def __init__(self) -> None:
            super().__init__()
            self.contents[("docs/tally.py.txt", "abc")] = _BASE_PY

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [
                {
                    "filename": "docs/tally.py.txt",
                    "previous_filename": "src/tally.py",
                    "status": "renamed",
                    "additions": 0,
                    "deletions": 0,
                    "patch": "",
                }
            ]

        def list_files(self, *, branch: str) -> list[str]:
            return ["docs/tally.py.txt", "README.md"]

    diff = cli._make_api_diff(lambda _p: _RenamedOut())(_rec())
    assert diff is not None
    assert "src/tally.py: NetBalances" in diff.removed
    assert "src/tally.py: KeepMe" in diff.removed


def test_api_diff_builder_rename_between_source_paths_still_works() -> None:
    # Control: a rename from one source path to another keeps the
    # normal path — base read at the old path, head at the new one.
    class _RenamedWithin(_DiffGH):
        def __init__(self) -> None:
            super().__init__()
            self.contents[("src/totals.py", "abc")] = _HEAD_PY

        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [
                {
                    "filename": "src/totals.py",
                    "previous_filename": "src/tally.py",
                    "status": "renamed",
                    "additions": 2,
                    "deletions": 2,
                    "patch": "",
                }
            ]

        def list_files(self, *, branch: str) -> list[str]:
            return ["src/totals.py", "README.md"]

    diff = cli._make_api_diff(lambda _p: _RenamedWithin())(_rec())
    assert diff is not None
    assert "src/totals.py: NetBalances" in diff.removed
    assert "src/totals.py: KeepMe" in diff.verified


def test_api_diff_builder_non_source_rename_produces_no_finding() -> None:
    # Control: a rename touching no source path on either side is not
    # a source change at all.
    class _RenamedDocs(_DiffGH):
        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [
                {
                    "filename": "docs/guide.md",
                    "previous_filename": "docs/old-guide.md",
                    "status": "renamed",
                    "additions": 0,
                    "deletions": 0,
                    "patch": "",
                }
            ]

        def list_files(self, *, branch: str) -> list[str]:
            return ["docs/guide.md", "README.md"]

    diff = cli._make_api_diff(lambda _p: _RenamedDocs())(_rec())
    assert diff is not None
    assert diff.removed == []
    assert diff.checked is False


def test_api_diff_builder_without_a_pr_number_is_none() -> None:
    rec = _rec()
    rec.pr_number = None
    assert cli._make_api_diff(lambda _p: _DiffGH())(rec) is None


def test_api_diff_builder_swallows_client_errors() -> None:
    class _Boom(_DiffGH):
        def get_pull_request(self, n: int) -> PullRequest:
            raise RuntimeError("boom")

    assert cli._make_api_diff(lambda _p: _Boom())(_rec()) is None

    def _no_client(_p: str) -> None:
        raise RuntimeError("no token")

    assert cli._make_api_diff(_no_client)(_rec()) is None
    assert cli._make_api_diff(lambda _p: None)(_rec()) is None


def test_api_diff_builder_gives_up_on_huge_prs() -> None:
    class _Many(_DiffGH):
        def list_pull_request_files(self, n: int, *, per_page: int = 30) -> list[dict[str, Any]]:
            return [
                {"filename": f"src/m{i}.py", "status": "modified", "additions": 1, "deletions": 0}
                for i in range(51)
            ]

    assert cli._make_api_diff(lambda _p: _Many())(_rec()) is None


def test_api_diff_end_to_end_holds_a_pr_removing_a_not_symbol() -> None:
    gh = _DiffGH()
    report, events = _pass(
        gh,
        planned_work_order=lambda _r: _order(files=["src/tally.py"], not_symbols=["NetBalances"]),
        api_diff=cli._make_api_diff(lambda _p: gh),
    )
    gate = _scope_gate(events)
    assert gate["passed"] is False
    assert "not_symbols entry 'NetBalances'" in gate["detail"]
    assert report.left_for_owner == 1
    assert gh.labels_added == [HOLD_LABEL]
    assert "NetBalances" in gh.comments[0]
