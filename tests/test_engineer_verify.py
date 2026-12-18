"""engineer-loop task 1: self-verification from the pushed code (R13)."""

from __future__ import annotations

from minions.engineer.verify import ChangedFile, VerifyInputs, render, verify_pr
from tests.test_engineer_api_guard import BARREL_INDEX_TS, BASE_INDEX_TS, FORMAT_MONEY_TS


def _inputs(files: list[ChangedFile], tree: dict[str, str], **kw: object) -> VerifyInputs:
    return VerifyInputs(
        head_sha="abc1234def",
        files=files,
        tree_paths=set(tree),
        read_head=tree.get,
        **kw,  # type: ignore[arg-type]
    )


def test_the_427_failure_is_detected_and_blocks() -> None:
    """R13 acceptance: a body that claims green over a tree that renames a
    public export and re-exports modules that do not exist."""
    tree = {"src/index.ts": BARREL_INDEX_TS, "src/formatMoney.ts": FORMAT_MONEY_TS}
    files = [
        ChangedFile("src/index.ts", "modified", 3, 18, base=BASE_INDEX_TS, head=BARREL_INDEX_TS),
        ChangedFile("src/formatMoney.ts", "added", 5, 0, head=FORMAT_MONEY_TS),
    ]
    v = verify_pr(
        _inputs(files, tree, pr_body="All tests pass, CI green.", checks=[("test", "failure")])
    )
    assert not v.ok
    text = " ".join(c.line() for c in v.contradictions)
    assert "splitEqually" in text  # the renamed public export
    assert "./splitEvenly" in text and "./netBalances" in text  # modules that do not exist
    assert any(c.kind == "gate_claim" for c in v.contradictions)
    assert "must not merge" in render(v)


def test_a_claim_with_no_checks_at_all_is_a_contradiction() -> None:
    v = verify_pr(_inputs([], {}, pr_body="Tests pass locally."))
    assert [c.kind for c in v.contradictions] == ["gate_claim"]
    assert "no check ran" in v.contradictions[0].detail


def test_green_checks_and_no_claims_are_fine() -> None:
    v = verify_pr(_inputs([], {}, pr_body="Adds a flag.", checks=[("ci", "success")]))
    assert v.ok


def test_python_imports_resolve_against_the_pushed_tree() -> None:
    tree = {
        "src/app/__init__.py": "",
        "src/app/core.py": "def run():\n    return 1\n",
        "src/app/cli.py": "from app.core import run, stop\nfrom app.gone import x\nimport requests\n",
        "src/app/sub/__init__.py": "",
        "src/app/sub/mod.py": "from ..core import run\nfrom . import helpers\n",
    }
    files = [
        ChangedFile("src/app/cli.py", "modified", 2, 0, head=tree["src/app/cli.py"]),
        ChangedFile("src/app/sub/mod.py", "added", 2, 0, head=tree["src/app/sub/mod.py"]),
    ]
    details = [c.detail for c in verify_pr(_inputs(files, tree)).contradictions]
    assert "imports `stop` from `app.core`, which does not define it" in details
    assert "imports `app.gone`, which is not in the pushed tree" in details
    assert "imports `helpers` from `.`, which does not define it" in details
    assert not any("requests" in d for d in details)  # a package, not this repo
    assert not any("run" in d and "core" in d and "stop" not in d for d in details)


def test_ts_named_imports_and_aliases() -> None:
    tree = {
        "web/lib/a.ts": "export function one() {}\nexport const two = 2;\n",
        "web/app/page.tsx": (
            "import { one, three } from '@/lib/a';\nimport x from './missing';\n"
            "import React from 'react';\n"
        ),
    }
    files = [ChangedFile("web/app/page.tsx", "modified", 3, 0, head=tree["web/app/page.tsx"])]
    v = verify_pr(_inputs(files, tree, aliases={"@/": "web/"}))
    details = [c.detail for c in v.contradictions]
    assert "imports `three` from `@/lib/a`, which does not export it" in details
    assert "imports `./missing`, which is not in the pushed tree" in details
    assert len(details) == 2


def test_a_removal_the_plan_calls_for_is_excused() -> None:
    base = "export function oldName() {}\nexport function keep() {}\n"
    head = "export function keep() {}\n"
    files = [ChangedFile("src/x.ts", "modified", 0, 1, base=base, head=head)]
    tree = {"src/x.ts": head}
    assert not verify_pr(_inputs(files, tree)).ok
    assert verify_pr(_inputs(files, tree, excused_removals=["oldName"])).ok


def test_every_question_is_answered_from_the_inputs() -> None:
    files = [ChangedFile("src/a/b.py", "modified", 4, 1, head="x = 1\n")]
    v = verify_pr(
        _inputs(
            files,
            {"src/a/b.py": "x = 1\n"},
            why=["Task: add retries", "Sprint goal: reliable sync"],
            risk=("low", "one directory"),
            new_dependencies=["httpx>=0.27 (new)"],
            checks=[("pytest", "success")],
            preflight=[("test", True)],
        )  # fmt: skip
    )
    by = {a.key: a.lines for a in v.answers}
    assert [a.key for a in v.answers] == [
        "why", "what", "where", "risk", "knowledge", "agreements", "dependencies", "tests",
    ]  # fmt: skip
    assert by["why"] == ["Task: add retries", "Sprint goal: reliable sync"]
    assert by["what"][0] == "1 files, +4/-1 lines."
    assert by["where"] == ["src/a (1 file)"]
    assert by["risk"] == ["low: one directory"]
    assert by["dependencies"] == ["httpx>=0.27 (new)"]
    assert by["tests"] == ["pytest: success", "preflight test: passed"]
    assert render(v).startswith("<!-- minions:self-verification -->")


def test_new_and_reversioned_dependencies_are_named() -> None:
    from minions.engineer.verify import added_dependencies

    pkg_base = '{"dependencies": {"react": "^18.0.0"}}'
    pkg_head = '{"dependencies": {"react": "^19.0.0", "left-pad": "1.3.0"}, "devDependencies": {}}'
    req_base = "requests==2.31\n# comment\n"
    req_head = "requests==2.31\nhttpx>=0.27\n"
    py_head = '[project]\ndependencies = ["pydantic>=2", "rich"]\n'
    files = [
        ChangedFile("web/package.json", "modified", base=pkg_base, head=pkg_head),
        ChangedFile("requirements.txt", "modified", base=req_base, head=req_head),
        ChangedFile("pyproject.toml", "added", head=py_head),
        ChangedFile("README.md", "modified", base="a", head="b"),
    ]
    assert added_dependencies(files) == [
        "left-pad 1.3.0 (web/package.json, new)",
        "react ^19.0.0 (web/package.json, was ^18.0.0)",
        "httpx >=0.27 (requirements.txt, new)",
        "pydantic >=2 (pyproject.toml, new)",
        "rich (pyproject.toml, new)",
    ]
