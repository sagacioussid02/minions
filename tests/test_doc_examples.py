"""Doc examples may only import what the project exports (beta R7)."""

from __future__ import annotations

from dataclasses import dataclass

from minions.crews.doc_examples import doc_example_violations

TS_INDEX = """export interface Share {
  name: string;
  paidCents: number;
}

export function splitEqually(totalCents: number, people: number): number {
  return Math.round(totalCents / people);
}

export function netBalances(shares: Share[]): Map<string, number> {
  return new Map();
}
"""

PACKAGE_JSON = '{"name": "ts-tally", "version": "0.1.0", "type": "module"}'

# ts-tally PR #4's README example, as the crew wrote it.
README_PR4 = """# ts-tally

## Example

```typescript
import { splitEvenly, netBalances } from 'ts-tally';

const perPersonCents = splitEvenly(2997, 3);
```
"""


@dataclass
class _F:
    path: str
    content: str


def _repo(files: dict[str, str]):  # noqa: ANN202
    return lambda path: files.get(path)


def test_ts_tally_pr4_example_is_caught() -> None:
    read = _repo({"package.json": PACKAGE_JSON, "src/index.ts": TS_INDEX})
    out = doc_example_violations([_F("README.md", README_PR4)], read)
    assert out == [
        "`README.md`'s example imports `splitEvenly` from `ts-tally`, "
        "but `src/index.ts` does not export it"
    ]


def test_an_example_that_matches_the_exports_passes() -> None:
    read = _repo({"package.json": PACKAGE_JSON, "src/index.ts": TS_INDEX})
    good = README_PR4.replace("splitEvenly", "splitEqually")
    assert doc_example_violations([_F("README.md", good)], read) == []


def test_the_prs_own_version_of_the_entry_point_counts() -> None:
    """With an alias added in the same change set, the example is fine."""
    index_after = TS_INDEX + "\nexport { splitEqually as splitEvenly };\n"
    files = [_F("README.md", README_PR4), _F("src/index.ts", index_after)]
    by_path = {f.path: f.content for f in files}
    base = {"package.json": PACKAGE_JSON, "src/index.ts": TS_INDEX}
    assert doc_example_violations(files, lambda p: by_path.get(p, base.get(p))) == []


def test_re_exports_are_followed() -> None:
    read = _repo(
        {
            "package.json": PACKAGE_JSON,
            "src/index.ts": "export * from './money';\nexport { netBalances } from './split';\n",
            "src/money.ts": "export function formatMoney(c: number): string { return ''; }\n",
        }
    )
    doc = "```ts\nimport { formatMoney, netBalances } from 'ts-tally';\n```\n"
    assert doc_example_violations([_F("docs/guide.md", doc)], read) == []


def test_imports_from_other_packages_are_out_of_scope() -> None:
    read = _repo({"package.json": PACKAGE_JSON, "src/index.ts": TS_INDEX})
    doc = "```ts\nimport { describe } from 'vitest';\n```\n"
    assert doc_example_violations([_F("README.md", doc)], read) == []


def test_python_example_importing_a_missing_name_is_caught() -> None:
    read = _repo(
        {
            "src/tally/__init__.py": "from tally.counter import countWords\n",
            "src/tally/counter.py": "def countWords(text): ...\n",
        }
    )
    doc = "```python\nfrom tally import countWords, top_words\n```\n"
    assert doc_example_violations([_F("README.md", doc)], read) == [
        "`README.md`'s example imports `top_words` from `tally`, "
        "but `src/tally/__init__.py` does not define it"
    ]


def test_python_submodules_and_non_doc_files_pass() -> None:
    read = _repo({"src/tally/__init__.py": "", "src/tally/cli.py": "def main(): ...\n"})
    doc = "```python\nfrom tally import cli\n```\n"
    assert doc_example_violations([_F("README.md", doc)], read) == []
    # A code file's content is not a doc example.
    assert doc_example_violations([_F("src/x.py", doc)], read) == []


def test_the_engineer_claim_gate_reports_it() -> None:
    """Wired into ``claim_violations``: the PR is held before it opens and
    the engineer gets the violation back for its one retry."""
    from types import SimpleNamespace

    from minions.crews.engineer import FilePatch, claim_violations

    repo = {"package.json": PACKAGE_JSON, "src/index.ts": TS_INDEX, "README.md": "# ts-tally\n"}
    gh = SimpleNamespace(
        list_files=lambda branch: list(repo),
        branch_protected=lambda branch: False,
        get_text_file=lambda path, branch: repo.get(path),
    )
    out = claim_violations(
        [FilePatch(path="README.md", content=README_PR4, operation="update")],
        "docs: add a worked example to README",
        gh,  # type: ignore[arg-type]
        "main",
    )
    assert out is not None
    assert any("imports `splitEvenly` from `ts-tally`" in v for v in out)


def test_the_crew_review_check_reads_docs_at_the_pr_head() -> None:
    """The review pass computes the same violations for an open PR, so a
    crew reviewer's approve is downgraded (its claim guard)."""
    from datetime import UTC, datetime
    from types import SimpleNamespace

    from minions.crews.engineer_runs_store import EngineerRunRecord
    from minions.scheduled import pr_review_loop

    record = EngineerRunRecord(
        decision_id="00000000-0000-4000-8000-000000000004",
        project="ts-tally",
        completed_at=datetime(2026, 12, 17, tzinfo=UTC),
        pr_number=4,
        branch_name="minions/eng/add-worked-example",
    )
    at_head = {"README.md": README_PR4, "package.json": PACKAGE_JSON, "src/index.ts": TS_INDEX}
    reads: list[tuple[str, str]] = []

    def get_text_file(*, path: str, branch: str) -> str | None:
        reads.append((path, branch))
        return at_head.get(path)

    pr_review_loop._LLM_CONTEXT[(record.decision_id, "files")] = [
        {"filename": "README.md", "status": "modified"}
    ]
    try:
        out = pr_review_loop._doc_example_check(
            SimpleNamespace(get_text_file=get_text_file), record
        )
    finally:
        pr_review_loop._LLM_CONTEXT.pop((record.decision_id, "files"), None)
    assert len(out) == 1 and "splitEvenly" in out[0]
    assert {b for _p, b in reads} == {"minions/eng/add-worked-example"}


def test_a_reviewer_cannot_approve_past_a_doc_violation() -> None:
    from minions.crews.pr_reviewer import _apply_claim_guard
    from minions.scheduled.pr_review_loop import StructuredReview

    approve = StructuredReview(role="qa_engineer", verdict="approve", summary="ok", body="ok")
    out = _apply_claim_guard(approve, ["`README.md`'s example imports `splitEvenly` ..."])
    assert out.verdict == "request_changes"
