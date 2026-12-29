# Tasks: work orders + plan-time gate

Each task ships as one PR based on `main` and is independently reviewable.
Order is the implementation order: the fields land first (nothing reads
them yet), then the two plan-time gates, then the composition swap, then
the checks/scope consumers, and the replay test last, when it can pin the
whole gate set. Autopilot grant (Sidd, Dec 24, 2026): these PRs are
created and merged by Muse; every merge is reported.

- [x] **0. Spec.** This change: proposal, design, spec, tasks. (This PR.)
- [x] **1. Work-order fields on the plan item, carried to the Task.**
  `PlanItem` gains `symbols`, `adds_symbols`, `checks` (a `WorkCheck`
  model over the fixed vocabulary: `exports`, `test_passes`,
  `file_contains`, `base_tests_pass`; unparseable entries dropped by the
  validator), `not_paths`, `not_symbols` — all optional, all following the
  model's drop-don't-fail validator convention. `render_markdown` prints
  the order under each item. Refinement stamps the fields onto the Task
  as `payload["work_order"]`. The manager-synthesis prompt in
  `crews/planning.py` asks for the fields on every executable item, in
  place of the composition language it removes in task 4 (the prompt's
  category wording changes here only where it describes item fields).
  Tests: field parsing/validation incl. malformed checks dropped, legacy
  plans parse empty, render output, refinement carry-through.
- [x] **2. Symbol gate.** `crews/plan_grounding.py`: a `SymbolLookup`
  protocol (exists / does-not-exist / unknown; unknown is never a
  violation) and a symbol rule inside `grounding_violations` covering
  items and subtasks, satisfied by the plan-wide `adds_symbols` set. The
  production lookup extracts the default branch's public surface with the
  `crews/api_surface.py` extractors, bounded and cached like `PlanFacts`,
  wired where `PlanFacts` is built. Tests: the splitEvenly fixture
  (flagged), added-by-plan symbol (passes), unknown (no violation),
  subtask inheritance.
- [x] **3. Executability gate.** Same file: an item is refused when a
  recorded or named deliverable path satisfies
  `engineer.is_forbidden_path`; when its title/acceptance criteria ask
  for a decision record, sign-off or approval as the deliverable; or when
  it leads with a verification verb and records no scope (no `files`, no
  named file, no `adds_symbols`). Tests: CI item, Decision Record item,
  "Confirm tsc passes" (all refused); an audit item naming its file
  (passes); a feature item mentioning CI in passing (passes).
- [x] **4. Composition contract replaced.** Remove
  `StructuredSprintPlan.validate_composition` and its two call sites in
  `crews/planning.py`; add the completeness rule to the grounding pass
  (executable item with no `files` and no named file → "records no
  planned scope" violation), applying to all repos (generalising #299
  D4); bump `PLANNER_VERSION` to `grounding-4`; replace the planner
  prompt's composition rules with the work-order contract. Tests updated
  where they pinned composition; new tests: uneven plan accepted,
  no-scope item flagged then dropped after retry.
- [x] **5. Checks evaluated at PR time.** New
  `crews/work_order_checks.py`: evaluate a work order's `checks` against
  a tree snapshot (path → content provider) plus the head's test-run
  record; per-check pass / fail / unknown. Wired into the engineer
  preflight / review claim path next to `change_claim_violations`: a
  fail is a claim violation on the PR; an unknown is recorded on the run
  and never counts as a pass. Tests: each vocabulary kind, the
  three-state outcomes, a failing `exports` check surfacing as a claim
  violation.
- [x] **6. Scope gate consumes the order; NOT enforced.** Extend
  `__main__._planned` (and the review/conflict call sites) to also expose
  the order's `not_paths` / `not_symbols` from `payload["work_order"]`.
  A diff touching a `not_paths` path or removing/renaming a
  `not_symbols` symbol (per the `api_surface` diff) is a scope mismatch
  and holds the PR with `minions:needs-approval` via the assertion
  guard's hold path; the gate detail names the NOT entry hit. Tests:
  in-scope diff passes for real (not deferred), NOT-path touch held,
  NOT-symbol rename held.
- [x] **7. Checks re-run after merge.** In
  `scheduled/post_deploy_verify.py`'s sweep, merged crew PRs whose task
  carries a work order get their `checks` re-evaluated on `main`; a
  fail — or an unknown once the main-branch test record exists — files
  an owner-visible failure through the sweep's existing failure
  surfacing, plus an activity record naming the order, check and PR.
  Tests: post-merge break filed; still-passing checks file nothing;
  PRs without work orders are untouched.
- [x] **8. Regression replay.** `tests/test_work_order_replay.py`:
  fixtures reconstructing the ts-tally and go-tally Sprint 0 plans and
  hello-minions Sprint 24 from the stored plans' item texts (fixtures
  named as reconstructions), replayed through `grounding_violations`
  with fixture profiles and symbol lookups. Pins: splitEvenly items
  flagged; CI items flagged; Decision Record and "Confirm tsc passes"
  flagged; formatMoney, FormatMoney and godoc items pass.

## Completion record (Dec 24–25, 2026, autopilot under Sidd's grant)

- Spec: PR #626. Builds: task 1 #627, task 2 #628, task 3 #629, task 4 #630,
  task 5 #631, task 6 #632, task 6b (production api_diff wiring) #633,
  task 7 #634, task 8 #635 — all merged.
- Suite: 2898 tests before task 1 → 2976 after task 8, 0 failures throughout.
- Replay verdict (task 8): the gates flag every splitEvenly item, the CI
  items, the Decision Record item and "Confirm tsc passes"; formatMoney,
  FormatMoney and the godoc item pass.
