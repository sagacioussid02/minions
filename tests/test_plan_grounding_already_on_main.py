"""#807: an order whose deliverable is already on the default branch.

Every other grounding check flags what does NOT exist, so ts-tally Sprint 3
(src/formatMoney.ts, adds formatMoney, already on main in that file) passed
every check. An order is already done only when it says it creates
symbols and its own files already export every one of them, every file it
names exists, and every readable DONE WHEN check already holds. A fix is
never flagged, another module's export is no proof, and unknown is never a
violation (Dot r1).
"""

from __future__ import annotations

from minions.crews.plan_grounding import PlanFacts, drop_ungrounded, grounding_violations
from minions.models.sprint_plan import PlanItem
from tests.test_plan_grounding_symbols import _plan, _profile

FORMAT_MONEY_TS = "export function formatMoney(cents: number): string {\n  return ''\n}\n"
ON_MAIN = {
    "src/formatMoney.ts": FORMAT_MONEY_TS,
    "src/money/index.ts": "export function formatMoney() {}\n",
    "src/ledger.ts": "export function netBalances() {}\n",
    "README.md": "# ts-tally\nRun npm test.\n",
}
ALREADY = "its deliverable is already on the default branch"


def _facts(files: dict[str, str] | None = None) -> PlanFacts:
    known = dict(ON_MAIN if files is None else files)
    return PlanFacts(read_file=lambda path: known.get(path))


def _item(**over: object) -> PlanItem:
    base: dict[str, object] = {
        "title": "Add formatMoney for currency display",
        "files": ["src/formatMoney.ts"],
        "adds_symbols": ["formatMoney"],
        "checks": ["exports formatMoney", "base tests pass"],
    }
    base.update(over)
    return PlanItem.model_validate(base)


def _already(item: PlanItem, facts: PlanFacts | None) -> list[str]:
    return [
        v.reason
        for v in grounding_violations(_plan(item), _profile(), None, facts)
        if v.reason.startswith(ALREADY)
    ]


def test_ts_tally_sprint_3_format_money_is_already_on_main() -> None:
    assert _already(_item(), _facts()) == [
        f"{ALREADY}: src/formatMoney.ts already exports formatMoney"
    ]


def test_at_mint_drop_ungrounded_drops_it() -> None:
    plan = _plan(_item(), PlanItem(title="Add a changelog", files=["CHANGELOG.md"]))
    violations = [
        v
        for v in grounding_violations(plan, _profile(), None, _facts())
        if v.reason.startswith(ALREADY)
    ]
    kept, dropped = drop_ungrounded(plan, violations)
    assert [i.title for i in kept.features] == ["Add a changelog"]
    assert len(dropped) == 1 and ALREADY in dropped[0]


def test_dot_r1_a_fix_to_an_existing_function_is_never_dropped() -> None:
    # The function exists but returns ''; the order fixes it. It relies on
    # formatMoney, it does not add it, so existence proves nothing.
    fix = _item(
        title="Fix formatMoney rounding and negatives",
        acceptance_criteria="formatMoney(-125) returns -$1.25",
        adds_symbols=[],
        symbols=["formatMoney"],
    )
    assert _already(fix, _facts()) == []


def test_dot_r1_another_modules_export_is_no_proof() -> None:
    # src/money/index.ts exports formatMoney; the order's own file does not.
    item = _item(files=["src/ledger.ts"])
    assert _already(item, _facts()) == []


def test_every_added_symbol_and_check_must_already_hold() -> None:
    assert _already(_item(adds_symbols=["formatMoney", "parseMoney"]), _facts()) == []
    assert _already(_item(checks=["exports formatMoney", "exports parseMoney"]), _facts()) == []
    item = _item(checks=["exports formatMoney", "file contains README.md npm run lint"])
    assert _already(item, _facts()) == []
    item = _item(checks=["exports formatMoney", "file contains README.md Run npm test."])
    assert _already(item, _facts()) != []


def test_unknown_is_never_a_violation() -> None:
    cases = [
        (_item(checks=["exports formatMoney", "test passes formatMoney rounds"]), _facts()),
        (_item(files=["src/formatMoney.ts", "src/formatMoney.test.ts"]), _facts()),  # new file
        (_item(files=[]), _facts()),
        (_item(), None),
        (_item(), PlanFacts(read_file=None)),
        (_item(files=["README.md"], adds_symbols=["formatMoney"]), _facts()),  # unreadable kind
        (_item(subtasks=[{"title": "Round half up", "files": ["src/formatMoney.ts"]}]), _facts()),
    ]
    for item, facts in cases:
        assert _already(item, facts) == [], item


def test_a_python_module_already_exporting_the_symbol() -> None:
    files = {"tally/money.py": "def format_money(cents: int) -> str:\n    return ''\n"}
    item = _item(files=["tally/money.py"], adds_symbols=["format_money"], checks=[])
    assert _already(item, _facts(files)) != []


def test_existence_reads_do_not_starve_file_claims() -> None:
    facts = _facts()
    _already(_item(), facts)
    assert facts._reads == 0  # the file-claim budget is untouched
