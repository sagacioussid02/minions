"""work-orders-plan-gate task 8: regression replay of the stored plans.

The stored Sprint 0 plans for ts-tally and go-tally and hello-minions
Sprint 24 live in tenant Decision Records, not in this repo, so the
plans below are RECONSTRUCTIONS from verified evidence — Claude's
DB-verified Tasklane answer of Dec 24 (task
927b0490-d5e1-4ee7-81c9-4278506a4f1c in the Minions Tasklane
workspace), which read the stored plans and the repos' real exports.
Only the load-bearing items are reconstructed; the pinned verdicts are
what matters:

- ts-tally's real exports on main are ``splitEqually`` and
  ``netBalances`` (src/index.ts; tests in src/index.test.ts), yet the
  Sprint 0 plan named the non-existent ``splitEvenly`` in 4 of its 9
  items. The one correctly grounded item — adding ``formatMoney`` —
  shipped as PR #3.
- go-tally's real exports are ``SplitEqually`` and ``NetBalances``
  (tally.go); its ``FormatMoney`` item (issue #1, stored task
  b1f8c60b) and its godoc item (stored task b04eb47f) were grounded.
- hello-minions Sprint 24's "Add baseline CI pipeline" item (goal:
  "Land baseline CI pipeline for hello-minions") planned work on a
  path the engineer is forbidden to change.

Each reconstructed plan is replayed ONCE through the plan-time gates
(``grounding_violations`` with a fixture symbol lookup built from the
project's real default-branch exports). Every MUST-FLAG item must carry
a violation of the pinned kind, every MUST-PASS item must be clean,
and no other item may be flagged.
"""

from __future__ import annotations

from minions.crews.plan_grounding import Violation, grounding_violations
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import ProjectProfile, StackFacts

# Pinned-kind markers: stable substrings of the reasons the built gates
# produce (see crews/plan_grounding.py).
SYMBOL = "does not exist on the default branch"
FORBIDDEN = "deliverable is on a path the engineer is forbidden to change"
SIGN_OFF = "deliverable is a sign-off, not a change"
PURE_VERIFICATION = "pure verification with nothing to change"


def _profile(project: str, kinds: list[str], repo: str, *, has_ci: bool) -> ProjectProfile:
    return ProjectProfile.model_validate(
        {
            "project": project,
            "source_kind": "github",
            "source_path": f"/tmp/{project}",
            "repo": repo,
            "stack": StackFacts(kinds=kinds, run_hint="run the tests"),
            "has_ci": has_ci,
            "github_facts": True,
        }
    )


def _plan(goal: str, **sections: list[PlanItem]) -> StructuredSprintPlan:
    return StructuredSprintPlan.model_validate(
        {"goal": goal, **{k: [i.model_dump() for i in v] for k, v in sections.items()}}
    )


def _exists(*names: str):
    known = set(names)
    return lambda name: name in known


def _by_title(violations: list[Violation]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for v in violations:
        out.setdefault(v.title, []).append(v.reason)
    return out


def _assert_verdicts(
    by_title: dict[str, list[str]], flagged: dict[str, str], passing: list[str]
) -> None:
    """``flagged`` maps a MUST-FLAG title to its pinned-kind marker;
    ``passing`` lists the MUST-PASS titles. No collateral flags."""
    assert set(by_title) == set(flagged)
    for title, marker in flagged.items():
        assert any(marker in reason for reason in by_title[title]), (title, by_title[title])
    for title in passing:
        assert title not in by_title


# ---- ts-tally, Sprint 0 -------------------------------------------------------
#
# Real surface on main: splitEqually, netBalances (src/index.ts).
# Claude verified the stored plan named splitEvenly in 4 of its 9 items;
# the four reconstructed splitEvenly items below are those four.

TS_FORMAT_MONEY = "Add formatMoney(cents, currency) helper"
TS_README = "README contains a copy-paste-runnable code block using splitEvenly + netBalances"
TS_USE = "Use splitEvenly when settling group expenses"
TS_TESTS = "Add tests for splitEvenly edge cases"
TS_DOC = "Document splitEvenly in the README usage section"
TS_AUDIT_CI = "Audit CI pipeline"
TS_DECISION_RECORD = "Decision Record before implementation"
TS_CONFIRM_TSC = "Confirm tsc passes"


def test_ts_tally_sprint_0_replay() -> None:
    plan = _plan(
        "Sprint 0",
        features=[
            # The grounded item: relies on real exports, adds formatMoney,
            # records its scope. Claude: PR #3 from this item was correct.
            PlanItem(
                title=TS_FORMAT_MONEY,
                files=["src/index.ts"],
                symbols=["splitEqually", "netBalances"],
                adds_symbols=["formatMoney"],
                acceptance_criteria="formatMoney renders negative amounts in parentheses",
            ),
            PlanItem(title=TS_USE, files=["src/index.ts"], symbols=["splitEvenly"]),
            PlanItem(title=TS_TESTS, files=["src/index.test.ts"], symbols=["splitEvenly"]),
            # Composition-manufactured padding, per Claude's account.
            PlanItem(title=TS_DECISION_RECORD),
            PlanItem(title=TS_CONFIRM_TSC),
        ],
        docs=[
            # Stored task 0aecdfad.
            PlanItem(title=TS_README, files=["README.md"], symbols=["splitEvenly", "netBalances"]),
            PlanItem(title=TS_DOC, files=["README.md"], symbols=["splitEvenly"]),
        ],
        ops=[PlanItem(title=TS_AUDIT_CI, files=[".github/workflows/ci.yml"])],
    )
    violations = grounding_violations(
        plan,
        _profile("ts-tally", ["node"], "acme-labs/ts-tally", has_ci=False),
        symbol_lookup=_exists("splitEqually", "netBalances"),
    )
    _assert_verdicts(
        _by_title(violations),
        flagged={
            TS_README: SYMBOL,
            TS_USE: SYMBOL,
            TS_TESTS: SYMBOL,
            TS_DOC: SYMBOL,
            TS_AUDIT_CI: FORBIDDEN,
            TS_DECISION_RECORD: SIGN_OFF,
            TS_CONFIRM_TSC: PURE_VERIFICATION,
        },
        passing=[TS_FORMAT_MONEY],
    )


# ---- go-tally, Sprint 0 -------------------------------------------------------
#
# Real surface on main: SplitEqually, NetBalances (tally.go).

GO_FORMAT_MONEY = "Add FormatMoney(cents int64, currency string) helper"
GO_GODOC = "docs: add godoc contracts and edge-case tests for SplitEqually and NetBalances"
GO_PIN = "Pin Go 1.22 in CI"


def test_go_tally_sprint_0_replay() -> None:
    plan = _plan(
        "Sprint 0",
        features=[
            # Issue #1 / stored task b1f8c60b: grounded, adds FormatMoney.
            PlanItem(
                title=GO_FORMAT_MONEY,
                files=["tally.go"],
                symbols=["SplitEqually", "NetBalances"],
                adds_symbols=["FormatMoney"],
            )
        ],
        docs=[
            # Stored task b04eb47f: both named symbols exist on main.
            PlanItem(
                title=GO_GODOC,
                files=["tally.go"],
                symbols=["SplitEqually", "NetBalances"],
            )
        ],
        ops=[PlanItem(title=GO_PIN, files=[".github/workflows/build.yml"])],
    )
    violations = grounding_violations(
        plan,
        _profile("go-tally", ["go"], "acme-labs/go-tally", has_ci=True),
        symbol_lookup=_exists("SplitEqually", "NetBalances"),
    )
    _assert_verdicts(
        _by_title(violations),
        flagged={GO_PIN: FORBIDDEN},
        passing=[GO_FORMAT_MONEY, GO_GODOC],
    )


# ---- hello-minions, Sprint 24 -------------------------------------------------

HM_CI = "Add baseline CI pipeline"
HM_CONTRIBUTING = "Write CONTRIBUTING guide for the new CI workflow"


def test_hello_minions_sprint_24_replay() -> None:
    plan = _plan(
        "Land baseline CI pipeline for hello-minions",
        ops=[PlanItem(title=HM_CI, files=[".github/workflows/ci.yml"])],
        docs=[
            # Not pinned at the plan gate: per Claude's account this item
            # died later, at the PR-time claim check, which is outside
            # what grounding_violations can see — so the replay asserts
            # only that the plan gate itself does not flag it.
            PlanItem(title=HM_CONTRIBUTING, files=["CONTRIBUTING.md"]),
        ],
    )
    violations = grounding_violations(
        plan,
        _profile("hello-minions", ["python"], "acme-labs/hello-minions", has_ci=False),
        symbol_lookup=_exists(),
    )
    _assert_verdicts(
        _by_title(violations),
        flagged={HM_CI: FORBIDDEN},
        passing=[HM_CONTRIBUTING],
    )
