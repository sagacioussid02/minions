"""work-orders-plan-gate task 2 (D2): the plan-time symbol gate.

An item that relies on a symbol the default branch does not have — and
no item in the plan adds — is flagged by ``grounding_violations`` when a
``SymbolLookup`` is injected; unknown is never a violation, and without
a lookup the gate is inert.
"""

from __future__ import annotations

from minions.crews.plan_grounding import grounding_violations, surface_symbol_lookup
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import DoneRef, IssueRef, ProjectProfile, StackFacts

SPLIT_EVENLY_REASON = (
    "relies on splitEvenly, which does not exist on the default branch "
    "and no item in this plan adds it"
)


def _profile() -> ProjectProfile:
    base: dict[str, object] = {
        "project": "ts-tally",
        "source_kind": "github",
        "source_path": "/tmp/ts-tally",
        "repo": "acme-labs/ts-tally",
        "stack": StackFacts(
            kinds=["node"],
            run_hint="npm test",
            manifests_absent=["requirements.txt"],
        ),
        "has_ci": False,
        "open_issues": [IssueRef(number=9, title="Add a changelog")],
        "recently_closed": [DoneRef(number=1, title="Add a CONTRIBUTING.md", age_days=2)],
        "recently_merged": [DoneRef(number=4, title="Add CONTRIBUTING.md", age_days=2)],
        "github_facts": True,
    }
    return ProjectProfile.model_validate(base)


def _plan(*items: PlanItem, section: str = "features") -> StructuredSprintPlan:
    return StructuredSprintPlan.model_validate(
        {"goal": "g", section: [i.model_dump() for i in items]}
    )


def _exists(*names: str):
    known = set(names)
    return lambda name: name in known


# ---- the gate ---------------------------------------------------------------


def test_split_evenly_is_flagged_and_net_balances_is_not() -> None:
    item = PlanItem(
        title="Use the even split when settling the ledger",
        files=["src/index.ts"],
        symbols=["splitEvenly", "netBalances"],
    )
    violations = grounding_violations(
        _plan(item), _profile(), symbol_lookup=_exists("splitEqually", "netBalances")
    )
    assert [(v.section, v.index, v.title, v.reason) for v in violations] == [
        ("features", 0, item.title, SPLIT_EVENLY_REASON)
    ]


def test_symbol_added_by_another_item_in_the_plan_passes() -> None:
    user = PlanItem(
        title="Settle with the even split", files=["src/index.ts"], symbols=["splitEvenly"]
    )
    adder = PlanItem(
        title="Add the even split helper",
        files=["src/index.ts"],
        adds_symbols=["splitEvenly"],
    )
    violations = grounding_violations(
        _plan(user, adder), _profile(), symbol_lookup=_exists("splitEqually")
    )
    assert violations == []


def test_unknown_symbol_is_never_a_violation() -> None:
    item = PlanItem(
        title="Settle with the even split", files=["src/index.ts"], symbols=["splitEvenly"]
    )
    violations = grounding_violations(_plan(item), _profile(), symbol_lookup=lambda _name: None)
    assert violations == []


def test_subtask_inherits_parent_symbols_and_reports_the_parent_index() -> None:
    parent = PlanItem(
        title="Settle the ledger evenly",
        files=["src/index.ts"],
        symbols=["splitEvenly"],
        subtasks=[PlanItem(title="Add the ghost total", symbols=["ghostTotal"])],
    )
    other = PlanItem(title="Tidy the readme wording")
    violations = grounding_violations(
        _plan(parent, other), _profile(), symbol_lookup=_exists("splitEqually")
    )
    assert [(v.index, v.title) for v in violations] == [(0, parent.title), (0, parent.title)]
    assert [v.reason for v in violations] == [
        SPLIT_EVENLY_REASON,
        "relies on ghostTotal, which does not exist on the default branch "
        "and no item in this plan adds it",
    ]


def test_repeated_symbol_on_one_item_is_one_violation() -> None:
    item = PlanItem(
        title="Settle with the even split",
        files=["src/index.ts"],
        symbols=["splitEvenly", "splitEvenly"],
    )
    violations = grounding_violations(
        _plan(item), _profile(), symbol_lookup=_exists("splitEqually")
    )
    assert [v.reason for v in violations] == [SPLIT_EVENLY_REASON]


def test_no_lookup_means_no_symbol_violations() -> None:
    item = PlanItem(
        title="Settle with the even split", files=["src/index.ts"], symbols=["splitEvenly"]
    )
    assert grounding_violations(_plan(item), _profile()) == []


# ---- the production surface builder ------------------------------------------

_FILES = {
    "src/index.ts": (
        "export function splitEqually(cents: number): number[] { return [cents]; }\n"
        "export function netBalances(): number { return 0; }\n"
    ),
    "tally.go": 'package tally\n\nfunc FormatMoney(cents int) string { return "" }\n',
    "tally.py": "def format_money(cents):\n    return str(cents)\n",
    "README.md": "# demo\n",
}


def test_surface_lookup_resolves_ts_go_and_python_exports() -> None:
    lookup = surface_symbol_lookup(_FILES.get, lambda: list(_FILES))
    assert lookup is not None
    # ts-tally's real tree: splitEqually / netBalances exist, splitEvenly does not.
    assert lookup("splitEqually") is True
    assert lookup("netBalances") is True
    assert lookup("splitEvenly") is False
    assert lookup("FormatMoney") is True
    assert lookup("format_money") is True
    assert lookup("FormatCash") is False


def test_surface_lookup_is_unknown_when_a_read_fails() -> None:
    contents = dict(_FILES)
    lookup = surface_symbol_lookup(
        lambda path: None if path == "tally.go" else contents.get(path),
        lambda: list(contents),
    )
    assert lookup is not None
    assert lookup("splitEqually") is True  # found in a file that did read
    assert lookup("FormatMoney") is None  # its file failed: unknown, not absent
    assert lookup("neverThere") is None


def test_surface_lookup_needs_both_sources() -> None:
    assert surface_symbol_lookup(None, lambda: list(_FILES)) is None
    assert surface_symbol_lookup(_FILES.get, None) is None
