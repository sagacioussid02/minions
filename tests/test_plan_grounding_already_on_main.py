"""#807: an order whose deliverable is already on the default branch.

Every other grounding check flags what does NOT exist, so ts-tally Sprint 3
(src/formatMoney.ts, already on main, done when "exports formatMoney")
passed every check at mint and at every lifecycle re-check. An order is
already done when every file it names exists on the default branch and
every DONE WHEN check that can be read off the branch already holds there.
Unknown is never a violation.
"""

from __future__ import annotations

from collections.abc import Callable

from minions.crews.plan_grounding import (
    PlanFacts,
    drop_ungrounded,
    grounding_violations,
)
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from tests.test_plan_grounding_symbols import _exists, _plan, _profile

ON_MAIN = {
    "src/formatMoney.ts": "export function formatMoney(cents: number): string { return '' }\n",
    "README.md": "# ts-tally\nRun npm test.\n",
}


def _facts(files: dict[str, str] | None = None) -> PlanFacts:
    known = dict(ON_MAIN if files is None else files)
    return PlanFacts(read_file=lambda path: known.get(path))


def _format_money(**over: object) -> PlanItem:
    base: dict[str, object] = {
        "title": "Add formatMoney for currency display",
        "files": ["src/formatMoney.ts"],
        "adds_symbols": ["formatMoney"],
        "checks": ["exports formatMoney", "base tests pass"],
    }
    base.update(over)
    return PlanItem.model_validate(base)


FORMAT_MONEY_ON_MAIN = _exists("formatMoney")


def _reasons(
    item: PlanItem,
    facts: PlanFacts | None,
    lookup: Callable[[str], bool | None] | None = FORMAT_MONEY_ON_MAIN,
) -> list[str]:
    return [v.reason for v in grounding_violations(_plan(item), _profile(), None, facts, lookup)]


ALREADY = "its deliverable is already on the default branch"


def test_ts_tally_sprint_3_format_money_is_already_on_main() -> None:
    reasons = _reasons(_format_money(), _facts())
    hits = [r for r in reasons if r.startswith(ALREADY)]
    assert hits == [
        f"{ALREADY}: src/formatMoney.ts exist and exports formatMoney already hold there"
    ]


def test_at_mint_drop_ungrounded_drops_it() -> None:
    plan = _plan(_format_money(), PlanItem(title="Add a changelog", files=["CHANGELOG.md"]))
    violations = grounding_violations(plan, _profile(), None, _facts(), _exists("formatMoney"))
    kept, dropped = drop_ungrounded(plan, [v for v in violations if v.reason.startswith(ALREADY)])
    assert [i.title for i in kept.features] == ["Add a changelog"]
    assert len(dropped) == 1 and ALREADY in dropped[0]


def test_file_contains_check_that_already_holds_counts() -> None:
    item = _format_money(
        files=["README.md"], adds_symbols=[], checks=["file contains README.md Run npm test."]
    )
    assert any(r.startswith(ALREADY) for r in _reasons(item, _facts()))


def test_a_new_file_is_not_already_done() -> None:
    item = _format_money(files=["src/formatMoney.ts", "src/formatMoney.test.ts"])
    assert not any(r.startswith(ALREADY) for r in _reasons(item, _facts()))


def test_a_check_that_does_not_hold_yet_is_not_already_done() -> None:
    item = _format_money(checks=["exports formatMoney", "exports parseMoney"])
    assert not any(r.startswith(ALREADY) for r in _reasons(item, _facts()))
    item = _format_money(adds_symbols=["formatMoney", "parseMoney"])
    assert not any(r.startswith(ALREADY) for r in _reasons(item, _facts()))
    item = _format_money(
        files=["README.md"], adds_symbols=[], checks=["file contains README.md npm run lint"]
    )
    assert not any(r.startswith(ALREADY) for r in _reasons(item, _facts()))


def test_unknown_is_never_a_violation() -> None:
    # A test that would have to run, no readable check, no files, no facts,
    # no symbol lookup, an unreadable file or a lookup that errors.
    cases = [
        (_format_money(checks=["exports formatMoney", "test passes formatMoney rounds"]), _facts()),
        (_format_money(checks=["base tests pass"]), _facts()),
        (_format_money(files=[]), _facts()),
        (_format_money(), None),
        (_format_money(), PlanFacts(read_file=None)),
    ]
    for item, facts in cases:
        assert not any(r.startswith(ALREADY) for r in _reasons(item, facts)), item
    assert not any(r.startswith(ALREADY) for r in _reasons(_format_money(), _facts(), None))

    def broken(_name: str) -> bool | None:
        raise RuntimeError("surface unreadable")

    assert not any(r.startswith(ALREADY) for r in _reasons(_format_money(), _facts(), broken))


def test_an_order_with_subtasks_is_left_to_its_subtasks() -> None:
    item = _format_money(subtasks=[{"title": "Round half up", "files": ["src/formatMoney.ts"]}])
    assert not any(r.startswith(ALREADY) for r in _reasons(item, _facts()))


def test_existence_reads_do_not_starve_file_claims() -> None:
    facts = _facts()
    _reasons(_format_money(), facts)
    assert facts._reads == 0  # the file-claim budget is untouched


def test_plan_has_no_already_on_main_violation_without_one() -> None:
    plan = StructuredSprintPlan(goal="g", features=[PlanItem(title="x", files=["new.ts"])])
    violations = grounding_violations(plan, _profile(), None, _facts(), _exists())
    assert not any(v.reason.startswith(ALREADY) for v in violations)
