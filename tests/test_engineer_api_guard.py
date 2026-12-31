"""#427: no partial change sets, PR bodies from the pushed tree, API guard.

The fixture replays minionsy/ts-tally PR #3 (Dec 16, 2026): the engineer
rewrote ``src/index.ts`` as a barrel re-exporting from modules that did
not exist, renamed the public export ``splitEqually`` to ``splitEvenly``,
and the PR body claimed "All tests pass / CI green / Existing APIs
unchanged" for a tree that could not compile.
"""

from __future__ import annotations

import base64
import json as json_lib
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from minions.crews import engineer
from minions.crews.api_surface import diff_public_api, go_exports, is_source_path, ts_exports
from minions.crews.engineer import (
    EngineerOutput,
    FilePatch,
    _run_allowlist_gate,
    _run_api_guard,
    run_engineer_crew,
)
from minions.github.client import GitHubClient
from minions.models.decision import Decision, DecisionStatus, DecisionType
from minions.models.manifest import load_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]

# ---- the ts-tally PR #3 fixture -------------------------------------------

BASE_INDEX_TS = """\
export interface Share {
  name: string;
  paidCents: number;
}

/** Split a total (in cents) equally; returns per-person share in cents. */
export function splitEqually(totalCents: number, people: number): number {
  if (people <= 0) throw new Error("people must be positive");
  return Math.round(totalCents / people);
}

/** Net balance per person: positive means the group owes them. */
export function netBalances(shares: Share[]): Map<string, number> {
  const total = shares.reduce((sum, s) => sum + s.paidCents, 0);
  const each = splitEqually(total, shares.length);
  return new Map(shares.map((s) => [s.name, s.paidCents - each]));
}
"""

BARREL_INDEX_TS = """\
export { splitEvenly } from './splitEvenly';
export { netBalances } from './netBalances';
export { formatMoney } from './formatMoney';
"""

FORMAT_MONEY_TS = """\
export function formatMoney(cents: number): string {
  const sign = cents < 0 ? "-" : "";
  const abs = Math.abs(cents);
  return `${sign}$${Math.floor(abs / 100)}.${String(abs % 100).padStart(2, "0")}`;
}
"""

FORMAT_MONEY_TEST_TS = """\
import { describe, expect, it } from "vitest";
import { formatMoney } from "./formatMoney";

describe("formatMoney", () => {
  it("formats cents", () => {
    expect(formatMoney(123)).toBe("$1.23");
  });
});
"""

TS_TREE = [
    ".github/workflows/ci.yml",
    "README.md",
    "package.json",
    "src/index.test.ts",
    "src/index.ts",
    "tsconfig.json",
]


def _pr3_changed() -> list[tuple[str, str | None, str]]:
    return [
        ("src/index.ts", BASE_INDEX_TS, BARREL_INDEX_TS),
        ("src/formatMoney.ts", None, FORMAT_MONEY_TS),
        ("src/formatMoney.test.ts", None, FORMAT_MONEY_TEST_TS),
    ]


def _tree_with_changes() -> set[str]:
    return set(TS_TREE) | {"src/formatMoney.ts", "src/formatMoney.test.ts"}


# ---- surface extraction -----------------------------------------------------


def test_ts_exports_reads_declarations_lists_and_reexports() -> None:
    exports = ts_exports(
        "export function a(): void {}\n"
        "export const b = 1;\n"
        "export interface C { x: number }\n"
        "export { d };\n"
        "export { e as f } from './e';\n"
        "export default function main(): void {}\n"
    )
    assert set(exports.named) == {"a", "b", "C", "d", "f", "default"}
    assert exports.named["f"] == ("e", "./e")
    assert exports.named["a"] == ("a", None)


def test_go_exports_reads_capitalized_declarations() -> None:
    content = (
        "package tally\n\n"
        "func SplitEqually(total, people int) int { return 0 }\n"
        "func helper() {}\n"
        "type Ledger struct{}\n"
        "func (l Ledger) Total() int { return 0 }\n"
        "const (\n\tMaxShare = 100\n\tminShare = 1\n)\n"
        'var DefaultCurrency = "USD"\n'
    )
    assert go_exports(content) == {
        "SplitEqually",
        "Ledger",
        "Total",
        "MaxShare",
        "DefaultCurrency",
    }


def test_test_files_carry_no_public_surface() -> None:
    assert not is_source_path("src/index.test.ts")
    assert not is_source_path("tally_test.go")
    assert is_source_path("src/index.ts")
    assert is_source_path("tally.go")


# ---- the PR #3 diff -----------------------------------------------------------


def test_pr3_barrel_trips_removed_and_dangling() -> None:
    diff = diff_public_api(
        changed=_pr3_changed(),
        tree_paths=_tree_with_changes(),
        read_tree_file=lambda _p: None,
    )
    assert diff.checked is True
    # splitEqually is gone (renamed); netBalances is "re-exported" from a
    # module that does not exist, so it is gone too.
    assert "src/index.ts: splitEqually" in diff.removed
    assert "src/index.ts: netBalances" in diff.removed
    joined_dangling = " ".join(diff.dangling)
    assert "./splitEvenly" in joined_dangling
    assert "./netBalances" in joined_dangling
    # formatMoney resolves: its module is in the change set and exports it.
    assert not any("formatMoney" in d for d in diff.dangling)
    assert "src/index.ts: formatMoney" in diff.added


def test_a_correct_restructure_keeps_the_surface() -> None:
    split_module = (
        "export function splitEqually(totalCents: number, people: number): number {\n"
        "  return Math.round(totalCents / people);\n}\n"
    )
    balances_module = (
        "export interface Share { name: string; paidCents: number }\n"
        "export function netBalances(shares: Share[]): Map<string, number> {\n"
        "  return new Map();\n}\n"
    )
    barrel = (
        "export { splitEqually } from './splitEqually';\n"
        "export { netBalances } from './netBalances';\n"
        "export type { Share } from './netBalances';\n"
        "export { formatMoney } from './formatMoney';\n"
    )
    changed = [
        ("src/index.ts", BASE_INDEX_TS, barrel),
        ("src/splitEqually.ts", None, split_module),
        ("src/netBalances.ts", None, balances_module),
        ("src/formatMoney.ts", None, FORMAT_MONEY_TS),
    ]
    tree = _tree_with_changes() | {"src/splitEqually.ts", "src/netBalances.ts"}
    diff = diff_public_api(changed=changed, tree_paths=tree, read_tree_file=lambda _p: None)
    assert diff.removed == []
    assert diff.dangling == []
    assert "src/index.ts: splitEqually" in diff.verified
    assert "src/index.ts: netBalances" in diff.verified


def test_go_export_removed_in_changed_file_is_caught() -> None:
    base = "package tally\n\nfunc SplitEqually(a, b int) int { return 0 }\nfunc NetBalances() {}\n"
    new = "package tally\n\nfunc NetBalances() {}\n"
    diff = diff_public_api(
        changed=[("tally.go", base, new)],
        tree_paths={"tally.go"},
        read_tree_file=lambda _p: None,
    )
    assert diff.removed == [".: SplitEqually"]
    assert diff.verified == [".: NetBalances"]


def test_go_export_moved_between_changed_files_survives() -> None:
    base_a = "package tally\n\nfunc SplitEqually(a, b int) int { return 0 }\n"
    new_b = "package tally\n\nfunc SplitEqually(a, b int) int { return 0 }\n"
    diff = diff_public_api(
        changed=[("a.go", base_a, "package tally\n"), ("b.go", None, new_b)],
        tree_paths={"a.go", "b.go"},
        read_tree_file=lambda _p: None,
    )
    assert diff.removed == []


# ---- the API guard ------------------------------------------------------------


class _StubGitHub:
    def __init__(self, files: dict[str, str], tree: list[str] | None = None) -> None:
        self.files = files
        self.tree = tree if tree is not None else list(files)

    def list_files(self, *, branch: str) -> list[str]:
        return self.tree

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        return self.files.get(path)


def _decision(plan: str = "Add a formatMoney helper with tests.") -> Decision:
    return Decision(
        project="Demo",
        type=DecisionType.FEATURE,
        summary="Add formatMoney helper",
        rationale="y",
        diff_or_plan=plan,
        proposer_role="manager",
        proposer_agent_id="manager@Demo",
        status=DecisionStatus.APPROVED,
    )


def _guard(files: list[FilePatch], gh: _StubGitHub, plan: str = "Add a formatMoney helper."):
    return _run_api_guard(
        decision=_decision(plan),
        github=gh,  # type: ignore[arg-type]
        allowed_files=files,
        base_branch="main",
        task=None,
    )


def test_api_guard_blocks_the_pr3_change_set() -> None:
    gh = _StubGitHub({"src/index.ts": BASE_INDEX_TS}, tree=TS_TREE)
    files = [
        FilePatch(path="src/index.ts", content=BARREL_INDEX_TS, operation="update"),
        FilePatch(path="src/formatMoney.ts", content=FORMAT_MONEY_TS, operation="create"),
        FilePatch(path="src/formatMoney.test.ts", content=FORMAT_MONEY_TEST_TS, operation="create"),
    ]
    diff, violations, skip = _guard(files, gh)
    assert skip is not None and "public-API guard" in skip
    assert "splitEqually" in skip
    assert diff is not None and diff.removed
    assert any("splitEqually" in v for v in violations)


def test_api_guard_excuses_a_removal_the_plan_calls_for() -> None:
    base = "export function helperA(): number { return 1; }\nexport function helperB(): number { return 2; }\n"
    new = "export function helperB(): number { return 2; }\n"
    gh = _StubGitHub({"src/util.ts": base}, tree=["src/util.ts"])
    files = [FilePatch(path="src/util.ts", content=new, operation="update")]
    diff, violations, skip = _guard(files, gh, plan="Remove helperA; it is unused.")
    assert skip is None and violations == []
    assert diff is not None and diff.excused_removals == ["src/util.ts: helperA"]
    # The same change without the plan calling for it blocks.
    _diff2, violations2, skip2 = _guard(files, gh, plan="Tidy the utils module.")
    assert skip2 is not None and any("helperA" in v for v in violations2)


def test_api_guard_unreadable_tree_is_unchecked_not_clean() -> None:
    class _Boom:
        def list_files(self, *, branch: str) -> list[str]:
            raise RuntimeError("nope")

    diff, violations, skip = _run_api_guard(
        decision=_decision(),
        github=_Boom(),  # type: ignore[arg-type]
        allowed_files=[FilePatch(path="src/x.ts", content="export const x = 1;")],
        base_branch="main",
        task=None,
    )
    assert diff is None and violations == [] and skip is None


# ---- the allowlist gate -------------------------------------------------------


def _gate_llm(monkeypatch: pytest.MonkeyPatch, outputs: list[EngineerOutput]):
    calls: list[dict[str, Any]] = []
    queue = list(outputs)

    def llm(*_a: object, **kw: Any) -> EngineerOutput:
        calls.append(kw)
        return queue.pop(0)

    monkeypatch.setattr(engineer, "_run_engineer_llm", llm)
    return calls


def _allowlist_gate(
    monkeypatch: pytest.MonkeyPatch,
    first: EngineerOutput,
    regenerations: list[EngineerOutput],
    api_key: str | None = "k",
):
    calls = _gate_llm(monkeypatch, regenerations)
    result = _run_allowlist_gate(
        decision=_decision(),
        manifest=load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=SimpleNamespace(),  # type: ignore[arg-type]
        api_key=api_key,
        eng_min=SimpleNamespace(),  # type: ignore[arg-type]
        output=first,
        base_branch="main",
        task=None,
        retry_attempt=0,
        existing_pr_number=None,
    )
    return result, calls


_FORBIDDEN_SET = EngineerOutput(
    pr_title="feat: money + ci",
    pr_body="x",
    files=[
        FilePatch(path="src/formatMoney.ts", content=FORMAT_MONEY_TS, operation="create"),
        FilePatch(path=".github/workflows/ci.yml", content="name: ci", operation="create"),
    ],
)
_CLEAN_SET = EngineerOutput(
    pr_title="feat: money",
    pr_body="x",
    files=[FilePatch(path="src/formatMoney.ts", content=FORMAT_MONEY_TS, operation="create")],
)


def test_allowlist_gate_regenerates_within_the_allowed_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (out, allowed, rejected, skip), calls = _allowlist_gate(
        monkeypatch, _FORBIDDEN_SET, [_CLEAN_SET]
    )
    assert skip is None and rejected == []
    assert [f.path for f in allowed] == ["src/formatMoney.ts"]
    assert calls and calls[0]["allowlist_failure"] == [".github/workflows/ci.yml"]


def test_allowlist_gate_fails_loudly_when_the_engineer_cannot_route_around(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stubborn = [_FORBIDDEN_SET, _FORBIDDEN_SET]
    (out, allowed, rejected, skip), calls = _allowlist_gate(monkeypatch, _FORBIDDEN_SET, stubborn)
    assert skip is not None
    assert ".github/workflows/ci.yml" in skip
    assert "no PR opened" in skip
    assert rejected == [".github/workflows/ci.yml"]
    assert len(calls) == engineer.MAX_ALLOWLIST_REGENERATIONS


def test_allowlist_gate_partial_set_without_api_key_fails_loudly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The PR #3 shape at the allowlist layer: some files allowed, one
    # rejected. The old flow shipped the allowed subset; now it stops.
    (out, allowed, rejected, skip), calls = _allowlist_gate(
        monkeypatch, _FORBIDDEN_SET, [], api_key=None
    )
    assert skip is not None and ".github/workflows/ci.yml" in skip
    assert calls == []


# ---- crew-level: the PR #3 replay --------------------------------------------


def _b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


def _ts_tally_handler(captured: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        captured.setdefault("routes", []).append((req.method, path))
        if req.method == "GET" and path == "/repos/org/repo":
            return httpx.Response(
                200,
                json={
                    "full_name": "org/repo",
                    "default_branch": "main",
                    "private": False,
                    "html_url": "u",
                },
            )
        if req.method == "GET" and path == "/repos/org/repo/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"sha": "basesha"}})
        if req.method == "GET" and path.startswith("/repos/org/repo/git/ref/heads/minions/"):
            return httpx.Response(404, json={"message": "Not Found"})
        if req.method == "GET" and path == "/repos/org/repo/git/trees/main":
            return httpx.Response(
                200,
                json={"tree": [{"path": p, "type": "blob"} for p in TS_TREE]},
            )
        if req.method == "GET" and path == "/repos/org/repo/branches/main":
            return httpx.Response(200, json={"protected": False})
        if req.method == "GET" and path == "/repos/org/repo/contents/src/index.ts":
            return httpx.Response(200, json={"encoding": "base64", "content": _b64(BASE_INDEX_TS)})
        if req.method == "GET" and path.startswith("/repos/org/repo/contents/"):
            return httpx.Response(404, json={"message": "Not Found"})
        if req.method == "GET" and path == "/repos/org/repo/pulls":
            # D4 reconciliation lookup (One Source of Truth PR 4): no PR
            # exists for the branch yet.
            return httpx.Response(200, json=[])
        if req.method == "POST" and path == "/repos/org/repo/pulls":
            body = json_lib.loads(req.content)
            captured["pr_body"] = body["body"]
            captured["pr_title"] = body["title"]
            return httpx.Response(
                201,
                json={
                    "number": 7,
                    "title": body["title"],
                    "body": body["body"],
                    "state": "open",
                    "head": {"ref": body["head"]},
                    "base": {"ref": "main"},
                    "draft": True,
                    "html_url": "https://github.com/org/repo/pull/7",
                },
            )
        if req.method == "POST" and path == "/repos/org/repo/git/refs":
            return httpx.Response(201, json={"object": {"sha": "basesha"}})
        if req.method == "GET" and path.startswith("/repos/org/repo/contents/"):
            return httpx.Response(404, json={"message": "Not Found"})
        if req.method == "PUT" and path.startswith("/repos/org/repo/contents/"):
            return httpx.Response(201, json={"commit": {"sha": "newcommit"}})
        if req.method == "POST" and path.endswith("/comments"):
            return httpx.Response(201, json={"id": 1})
        return httpx.Response(500, json={"message": f"unexpected: {req.method} {path}"})

    return handler


def _client(handler: Callable[[httpx.Request], httpx.Response]) -> GitHubClient:
    return GitHubClient(token="x", repo="org/repo", transport=httpx.MockTransport(handler))


def _no_working_tree(monkeypatch: pytest.MonkeyPatch) -> None:
    def _raise(_m: object, cache_dir: object = None) -> Path:
        raise RuntimeError("no clone in tests")

    monkeypatch.setattr("minions.working_tree.resolve_working_tree", _raise, raising=False)


def test_pr3_replay_is_blocked_by_the_api_guard_and_opens_no_pr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_working_tree(monkeypatch)
    captured: dict[str, Any] = {}
    override = EngineerOutput(
        pr_title="feat: add formatMoney helper with comprehensive tests",
        pr_body=(
            "All tests pass. Type checking passes. CI green. "
            "Existing `splitEvenly` and `netBalances` APIs unchanged."
        ),
        files=[
            FilePatch(path="src/index.ts", content=BARREL_INDEX_TS, operation="update"),
            FilePatch(path="src/formatMoney.ts", content=FORMAT_MONEY_TS, operation="create"),
            FilePatch(
                path="src/formatMoney.test.ts",
                content=FORMAT_MONEY_TEST_TS,
                operation="create",
            ),
        ],
    )
    result = run_engineer_crew(
        _decision(),
        load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=_client(_ts_tally_handler(captured)),
        dry_run=False,
        api_key=None,
        output_override=override,
    )
    assert result.skipped is True
    assert result.skip_reason is not None and "public-API guard" in result.skip_reason
    assert "splitEqually" in result.skip_reason
    assert any("splitEqually" in v for v in result.api_violations)
    writes = [(m, p) for m, p in captured["routes"] if m in {"POST", "PUT"}]
    assert writes == []  # no branch, no commits, no PR


def test_clean_change_set_opens_a_pr_whose_body_cites_real_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _no_working_tree(monkeypatch)
    captured: dict[str, Any] = {}
    additive_index = BASE_INDEX_TS + (
        "\n/** Format integer cents as a USD string. */\n"
        "export function formatMoney(cents: number): string {\n"
        "  return `$${(cents / 100).toFixed(2)}`;\n}\n"
    )
    override = EngineerOutput(
        pr_title="feat: add formatMoney helper",
        pr_body="Adds the formatMoney helper to the public API.",
        files=[FilePatch(path="src/index.ts", content=additive_index, operation="update")],
    )
    result = run_engineer_crew(
        _decision(),
        load_manifest(REPO_ROOT / "projects" / "demo.yaml"),
        github=_client(_ts_tally_handler(captured)),
        dry_run=False,
        api_key=None,
        output_override=override,
    )
    assert result.skipped is False
    assert result.pr_number == 7
    body = captured["pr_body"]
    # The orchestrator's section, generated from the pushed tree:
    assert "## Verification" in body
    assert "File allowlist:** all 1 file(s)" in body
    assert "Public API:** unchanged" in body
    assert "3 export(s)" in body  # Share + splitEqually + netBalances verified
    assert "src/index.ts: formatMoney" in body  # listed as a new export
    # Preflight was not run in this harness — the body must say so, and
    # must not claim a gate result that does not exist.
    assert "Preflight gates:** not run" in body
    assert "Preflight gates:** passed" not in body
    assert "Claim check (#290):**" in body
