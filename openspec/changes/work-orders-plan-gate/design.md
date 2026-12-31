# Design: work orders + plan-time gate

## Why gates at plan time, not more review at PR time

The Dec 24 evidence pass found 4 of the soul problem's 7 break points start
in the plan, before any code exists. Everything downstream of planning —
repairs, claim checks, merge asks — already works better since the
crew-ships-end-to-end change (#609–#625). The engineer is being handed
orders it cannot fulfil. So this change adds no new review machinery: it
extends the plan item with machine-checkable fields and adds two
deterministic rules to the grounding pass that already runs on every plan,
inheriting its contract — **one corrective retry, then the item is dropped**
(`crews/planning.py`, `crews/plan_grounding.py:drop_ungrounded`). No new
store, no LLM call in either gate.

| Needed | Already exists as |
|---|---|
| IN (touches) | `PlanItem.files` (#178 D5), carried to `Task.payload["files"]` by refinement, read by the scope gate via `__main__._planned` |
| Forbidden-path test | `crews/engineer.py:is_forbidden_path` — the same function the engineer enforces |
| Symbol extraction | `crews/api_surface.py`: `ts_exports`, `go_exports`, `py_exports` |
| Injected lookups in grounding | `RefLookup`, `PlanFacts.read_file` — bounded, cached, "unknown is never a violation" |
| Retry-then-drop for bad items | `grounding_violations` → manager-synthesis retry → `drop_ungrounded` |
| PR-time claim checks | `crews/change_claims.py`, engineer preflight on the PR head (#609) |
| Held-PR label | `minions:needs-approval`, applied by the assertion guard (#620) |
| Post-merge sweep | `scheduled/post_deploy_verify.py:run_post_deploy_verify` (deployment receipts, #586) |

## D1. The work order is the plan item, extended

`PlanItem` (models/sprint_plan.py) gains four fields. All are optional and
backward-compatible — plans written before this change parse with empty
fields, and the model's existing convention holds: a malformed value is
dropped by a validator, never a failed plan.

- `symbols: list[str]` — identifiers the item relies on existing (function,
  export, type names as they appear in the repo's public surface).
- `adds_symbols: list[str]` — identifiers the item creates. A symbol in
  `symbols` that is also in the plan's combined `adds_symbols` set is
  satisfied by the plan itself.
- `checks: list[WorkCheck]` — DONE WHEN, from a **fixed vocabulary, never
  free prose**. `WorkCheck` is a small structured model:
  `kind` ∈ {`exports`, `test_passes`, `file_contains`, `base_tests_pass`},
  with `arg` (symbol name / test name / `path` + `text` for file_contains;
  `base_tests_pass` takes no arg and means the base branch's test suite
  passes at the PR head — the "base tests pass at head" check).
  A check string the planner emits that does not parse into the vocabulary
  is dropped by the validator, like other malformed plan fields.
- `not_paths: list[str]`, `not_symbols: list[str]` — the NOT field: paths
  the diff must not touch, symbols the diff must not remove or rename.

IN stays `PlanItem.files`: it already means "the repo paths the item
expects to change", refinement already copies it to the Task, and the
scope gate already reads it. Inventing a parallel `touches` field would
create two scope records that can disagree. What changes is the contract:
the manager-synthesis prompt asks for the work-order fields on every
executable item, refinement stamps them onto the Task as
`payload["work_order"]` (a dict of the five field groups, `files`
included for one read), and `render_markdown` prints the order under each
item so the owner reads the same command the engineer gets.

## D2. Symbol gate

A new rule in `crews/plan_grounding.py`, evaluated inside
`grounding_violations` alongside `item_violations`, following the file's
established pattern of injected, bounded lookups:

- The gate receives a `SymbolLookup`: given a symbol name, it returns
  `True` (exists on the default branch), `False` (does not exist), or
  `None` (unknown). **Unknown is never a violation** — the same rule every
  other grounding check follows.
- For each item, each name in `symbols` that is not in the plan-wide
  `adds_symbols` set and does not resolve `True` is a violation:
  `relies on <name>, which does not exist on the default branch and no
  item in this plan adds it`.
- The production lookup extracts the default branch's public surface with
  the `api_surface` extractors over the project's source files, bounded
  like `PlanFacts` (a read cap per plan; beyond the cap, unknown). It is
  built where `PlanFacts` is built and passed in the same way, so tests
  inject a dict.
- Subtasks are checked like their parent (the existing `_texts` recursion
  pattern): a subtask's symbols are its own plus its parent's.

This kills the `splitEvenly` class at the source: the plan itself is
corrected or the item dropped before the engineer can rename an API to
match it.

## D3. Executability gate

A second deterministic rule in the same pass. An item is refused — a
grounding violation like any other, so it gets the one corrective retry
and is then dropped — when any of these holds:

1. **Forbidden path.** Any path in the item's `files`, or any path the
   item's text names as its deliverable, satisfies
   `engineer.is_forbidden_path`. The planner may still *mention* CI; an
   item whose deliverable is a CI file is refused, because the engineer
   will drop that path and the run will block. (This reverses the current
   grounding stance that "adding CI is fine": it is fine for a human, and
   a dead end for this engineer.)
2. **Sign-off deliverable.** The title or acceptance criteria ask for a
   decision record, a sign-off, or an approval as the deliverable
   (patterns: "decision record", "sign-off"/"sign off", "operator
   approval", "approval before implementation"). Approvals belong to the
   Decision Record the plan itself travels in, not to an engineer's task.
3. **Pure verification.** The item's lead verb is a verification verb
   (verify / confirm / audit / check / ensure) **and** it records no
   scope: `files` empty, no file named in its text (the `_NAMES_FILE`
   test `small_repo_violations` already uses), and `adds_symbols` empty.
   An audit that names the file it will change is executable and passes;
   "Confirm tsc passes" names nothing and changes nothing, and is
   refused.

Refused items follow the existing drop path: they are named in the
planning log and the proposal's dropped-items note, exactly like
ungrounded items today. They are never converted into engineer tasks.

## D4. Composition contract replaced by the work-order contract

`StructuredSprintPlan.validate_composition` and its two call sites in
`crews/planning.py` are removed. (Planning already skips it for small
repos — #299 D4 — and for owner/confirmed-goal sprints — first-user test
M2 — because the floor kept forcing invented items back in; the remaining
path is crew-goal sprints on non-small repos.) In its place, one
completeness rule in the grounding pass, generalising #299 D4 from small
repos to all repos:

- An executable item that records no scope — `files` empty **and** no
  file named in its text — is a violation: `records no planned scope
  (files) and names no file it changes`.

Sections may now be empty. A sprint of two real items is a valid plan; a
sprint padded to five categories is not the goal. The planner prompt's
composition language is replaced with the work-order contract.

`PLANNER_VERSION` in `plan_grounding.py` bumps `grounding-3` →
`grounding-4`: the deterministic rules changed materially, and pending
proposals minted by an older build should say so (#389).

## D5. Checks run twice

A new evaluator, `crews/work_order_checks.py`, evaluates a work order's
`checks` against a tree snapshot (a path → content provider, so the same
code runs against a PR head, a local checkout, or `main`):

- `exports <sym>` — `<sym>` is in the snapshot's extracted public surface
  (the `api_surface` extractors).
- `test_passes <name>` — the named test appears as passed in the test-run
  record for that head (the engineer preflight's run, at PR time; the
  main-branch CI/test record, post-merge). No record for the head →
  `unknown`.
- `file_contains <path> <text>` — the snapshot's text for `<path>`
  contains `<text>`.
- `base_tests_pass` — the base branch's suite passes at this head,
  from the same test-run record; no record → `unknown`.

Every check returns **pass / fail / unknown**. Unknown is never silently
a pass:

- **At PR time** the checks run against the PR head in the engineer
  preflight / review claim path, next to `change_claim_violations`. A
  **fail** is a claim violation on the PR, handled exactly like a failed
  claim today. An unknown is recorded on the run, not treated as a pass.
- **After merge** the checks run again on `main`, inside the post-merge
  sweep (`run_post_deploy_verify`), which already visits merged crew PRs
  for deployment receipts. For library projects with no deployment, the
  sweep's per-PR visit is still the hook: post-merge CI on `main` plus
  the checks is the verification (per the Dec 24 discussion,
  deploy-verified does not apply to libraries). A check that is **fail**,
  or still **unknown** once the main-branch test record exists, files an
  owner-visible failure through the sweep's existing failure surfacing
  and an activity record naming the order, the check, and the PR.

## D6. The scope gate consumes the order; NOT is enforced

The scope gate's data path already exists end to end —
`Task.payload["files"]` → `__main__._planned` → `risk.scope_mismatch` →
`GateInputs.scope_mismatch` — and goes deferred only when `files` is
empty. D4's completeness rule is what makes `files` reliably present, so
the gate fires. This change extends the same path with the NOT field:

- `_planned` also exposes the order's `not_paths` / `not_symbols`
  (from `payload["work_order"]`).
- In `autonomy/review.py` and `autonomy/conflicts.py`, where
  `scope_mismatch` is computed today, a diff that touches a `not_paths`
  path, or that removes/renames a `not_symbols` symbol (per the
  `api_surface` diff already computed there), is a scope mismatch **and**
  the PR is held with `minions:needs-approval`, through the same hold
  path the assertion guard (#620) uses. The gate detail names the NOT
  entry that was hit, so the owner sees which line of the order was
  crossed.

## D7. Regression replay

`tests/test_work_order_replay.py` replays the Sprint 0 plans of ts-tally
and go-tally and hello-minions Sprint 24 — reconstructed as fixtures from
the stored plans' item texts quoted in the Dec 24 evidence (the stored
plans live in tenant Decision Records, not in this repo) — through
`grounding_violations` with fixture profiles and fixture symbol lookups.
The fixtures are named as reconstructions in the test. The pinned
verdicts are in the spec delta; the load-bearing ones: the `splitEvenly`
items are flagged, the CI items are flagged, the Decision Record and
"Confirm tsc passes" items are flagged, and the formatMoney, FormatMoney
and godoc items pass.
