# Work orders + plan-time gate — spec delta

## ADDED Requirements

### Requirement: A plan item carries work-order fields

A `PlanItem` SHALL carry the work-order fields `symbols`, `adds_symbols`,
`checks`, `not_paths` and `not_symbols`; its existing `files` field SHALL
be the order's IN (the paths it may change). All fields SHALL be optional,
and plans written before this change SHALL parse with them empty.

#### Scenario: Planner emits a complete order
- **WHEN** the manager synthesis produces an item with `files`, `symbols`
  and `checks` populated
- **THEN** the parsed plan item carries those fields

#### Scenario: Legacy plan without work-order fields
- **WHEN** a stored plan predates this change and has no work-order fields
- **THEN** it parses with empty fields and no error

### Requirement: Checks use a fixed vocabulary

`checks` entries SHALL parse into the fixed vocabulary (`exports`,
`test_passes`, `file_contains`, `base_tests_pass`). An entry that does not
parse SHALL be dropped by validation, never fail the plan.

#### Scenario: Malformed check is dropped, not fatal
- **WHEN** an item's `checks` contains a string outside the fixed vocabulary
- **THEN** that entry is dropped by the field validator and the plan still
  parses

### Requirement: The work order travels to the Task and the proposal

Refinement SHALL stamp a plan item's work-order fields onto the created
Task as `payload["work_order"]`, and the plan's markdown rendering SHALL
show the order under each item.

#### Scenario: Refinement of a work-order item
- **WHEN** refinement creates a Task from an item with work-order fields
- **THEN** the Task's `payload["work_order"]` holds the same values, and
  the rendered proposal shows them under the item

### Requirement: The symbol gate refuses items that rely on symbols the repo does not have

`grounding_violations` SHALL include, for every plan item (including
subtasks), a violation for each name in the item's `symbols` that does not
exist on the project's default branch and is not declared in the plan-wide
`adds_symbols` set. Existence SHALL be resolved through an injected
`SymbolLookup` returning exists / does-not-exist / unknown; unknown SHALL
never produce a violation. Violations SHALL feed the existing
one-corrective-retry-then-drop path in planning.

#### Scenario: The splitEvenly plan
- **WHEN** a plan item declares `symbols: ["splitEvenly", "netBalances"]`
  for a repo whose default branch exports `splitEqually` and `netBalances`,
  and no item in the plan adds `splitEvenly`
- **THEN** the item carries a violation naming `splitEvenly`, the plan gets
  its one corrective retry, and an uncorrected item is dropped before any
  task is created from it

#### Scenario: The plan adds the symbol itself
- **WHEN** an item relies on `splitEvenly` and another item in the same
  plan declares `adds_symbols: ["splitEvenly"]`
- **THEN** no symbol violation is raised for `splitEvenly`

#### Scenario: Symbol existence unknown
- **WHEN** the lookup cannot determine whether a symbol exists (repo
  unreadable, read cap reached)
- **THEN** no violation is raised for that symbol

### Requirement: Forbidden-path and sign-off deliverables are refused at plan time

`grounding_violations` SHALL include a violation for an item whose
deliverable is on a forbidden path — a recorded or named deliverable path
satisfies `engineer.is_forbidden_path` — or is a sign-off: its title or
acceptance criteria ask for a decision record, a sign-off, or an approval
as the deliverable. Refused items SHALL follow the retry-then-drop path
and SHALL never become engineer tasks.

#### Scenario: CI pipeline item
- **WHEN** a plan item's deliverable is a file under `.github/workflows/`
- **THEN** the item is refused at plan time, even though the repo has no CI
  and adding CI would otherwise be legitimate work for a human

#### Scenario: Decision Record item
- **WHEN** an item is titled "Decide and record the format contract
  (Decision Record before implementation)"
- **THEN** the item is refused as a sign-off deliverable

### Requirement: Pure-verification items are refused at plan time

`grounding_violations` SHALL include a violation for an item whose lead
verb is a verification verb (verify / confirm / audit / check / ensure)
and which records no scope: no `files`, no file named in its text, and no
`adds_symbols`.

#### Scenario: Pure verification item
- **WHEN** an item is titled "Confirm tsc passes" and records no files, no
  named file and no added symbols
- **THEN** the item is refused as pure verification

#### Scenario: Audit that changes a named file
- **WHEN** an item leads with "Audit" but names the file it will change
  and records it in `files`
- **THEN** the item is not refused by the pure-verification rule

### Requirement: The composition contract is replaced by the work-order contract

Planning SHALL NOT enforce the category composition contract
(`validate_composition`: ≥1 feature, tech-debt, ops and docs item, 1–2
bugs); that method and its call sites SHALL be removed. A plan whose
sections are unevenly filled SHALL be valid when every item passes the
gates. `PLANNER_VERSION` SHALL advance to `grounding-4`.

#### Scenario: A two-item sprint with no docs item
- **WHEN** a plan has two executable, grounded items and empty docs, ops
  and bugs sections
- **THEN** planning accepts the plan without a composition violation

### Requirement: An executable item must record its planned scope

An executable item that records no planned scope — `files` empty and no
file named in its text — SHALL be a grounding violation ("records no
planned scope"), subject to the retry-then-drop path. This applies to all
repos, generalising the small-repo rule (#299 D4).

#### Scenario: Item with no recorded scope
- **WHEN** an item names no file it changes and records no `files`
- **THEN** the item carries the no-planned-scope violation

### Requirement: Checks are evaluated at PR time

The checks evaluator SHALL evaluate each of a work order's `checks`
against a tree snapshot, returning pass / fail / unknown per check. At PR
time (engineer preflight / review claim path) a failing check SHALL be a
claim violation on the PR; an unknown check SHALL be recorded and SHALL
NOT count as a pass.

#### Scenario: Failing exports check on the PR head
- **WHEN** an order's `exports FormatMoney` check is evaluated against a
  PR head that does not export `FormatMoney`
- **THEN** the check fails and is raised as a claim violation on the PR

#### Scenario: No test record for the head
- **WHEN** a `test_passes` check is evaluated for a head with no test-run
  record
- **THEN** the check result is unknown, is recorded as unknown, and is not
  treated as a pass

### Requirement: Checks are re-evaluated on main after the merge

After a work order's PR merges, the post-merge sweep SHALL re-evaluate
the order's `checks` on `main`. A check that fails — or that is still
unknown once the main-branch test record exists — SHALL file an
owner-visible failure naming the order, the check and the PR.

#### Scenario: Check passes on the PR but the merge breaks it
- **WHEN** an order's `exports FormatMoney` check passes on the PR head,
  the PR merges, and `main` no longer exports `FormatMoney`
- **THEN** the post-merge evaluation reports the check as failed and an
  owner-visible failure is filed

### Requirement: The scope gate consumes the order's scope

When a Task carries a work order, the autonomy scope evaluation SHALL use
its recorded `files` as the planned scope (the existing
`risk.scope_mismatch` path), so the scope gate SHALL NOT report
"deferred: no planned scope recorded" for such a PR.

#### Scenario: Order with recorded scope
- **WHEN** a PR's task carries `files` in its work order and the diff
  stays within those paths
- **THEN** the scope gate evaluates to a real pass, not a deferred pass

### Requirement: A diff that crosses the order's NOT is held

A PR diff that touches a path in its order's `not_paths`, or removes or
renames a symbol in its order's `not_symbols`, SHALL be a scope mismatch
and SHALL hold the PR with the `minions:needs-approval` label, with the
gate detail naming the NOT entry that was hit.

#### Scenario: Diff crosses a NOT line
- **WHEN** an order declares `not_symbols: ["NetBalances"]` and its PR's
  diff renames `NetBalances`
- **THEN** the scope gate reports a mismatch naming `NetBalances` and the
  PR is held with `minions:needs-approval`

### Requirement: The stored Sprint 0 plans replay to the evidence's verdicts

A regression test SHALL replay the ts-tally and go-tally Sprint 0 plans
and the hello-minions Sprint 24 plan — reconstructed as fixtures from the
stored plans' item texts — through `grounding_violations`. The replay
SHALL pin the verdicts listed in the scenario.

#### Scenario: Replay of the stored plans
- **WHEN** the reconstructed plans are replayed against fixture profiles
  (ts-tally's default branch exports `splitEqually` and `netBalances`;
  go-tally's exports `SplitEqually` and `NetBalances`)
- **THEN** every item relying on `splitEvenly` is flagged by the symbol
  gate; "Add baseline CI pipeline", "Pin Go 1.22 in CI" and "Audit CI
  pipeline" are flagged by the executability gate; the Decision Record
  item and "Confirm tsc passes" are flagged by the executability gate;
  and the formatMoney item (ts-tally), the FormatMoney item (go-tally)
  and the godoc item (go-tally) pass all gates
