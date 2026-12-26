# Tasks: PR-claims verification

Each task ships as one PR based on `main` and is independently
reviewable. Order is the implementation order: the pure test-diff
detectors first, the deletion check on the real PR, the base-test
evaluator before its production runner, and the counts last (parser and
record fields before the recheck step that consumes them). Autopilot
grant (Sidd, Dec 25, 2026): these PRs are created and merged by Muse;
every merge is reported. Baseline on main at spec time: 3083 tests /
0 failures / 0 errors / 59 skipped.

- [x] **0. Spec.** This change: proposal, design, spec, tasks. (This PR.)
- [x] **1. Test-diff completion: skip markers and removed tests.**
  `crews/assertion_guard.py` gains `added_skip_markers` and
  `removed_tests` (per-stack, multiset/name based, next to
  `removed_assertions`) and a combined findings entry point whose
  strings name their kind; `hold_comment`'s heading generalises to
  "existing tests changed" while the existing functions keep working.
  `crews/engineer.py:_held_assertions` returns the combined findings.
  Tests: a skip marker added per stack (held), a whole test removed
  with sibling assertions intact (held), markers/tests unchanged (no
  findings), the `may_change_tests` exemption still suppressing all
  three kinds, a clean PR passing untouched.
- [x] **2. Deleted test files held on the real PR.** In
  `autonomy/review.py`'s pass, a PR file entry with status `removed`
  and a test path (`api_surface.is_test_path`) holds the PR via
  `autonomy/hold.py:hold_pr` with a comment naming the deleted test
  files; skipped when the label is already present, like the NOT hold.
  Tests: removed test file held; removed non-test file not held;
  already-labelled PR not re-commented.
- [x] **3. Base-test evaluator.** New `crews/base_test_check.py`:
  candidate extraction from changed test files, the injected-runner
  protocol, and the four-state verdict (`pass / fail / unknown /
  exempt`) exactly as designed — assertion failures only, errors are
  not failures, exemptions structural (docs-only change set; work
  order with checks but no `test_passes` / `base_tests_pass`), no test
  changes → unknown/unverified. Tests with a fake runner: decoration
  (all pass on base → fail, tests named), real test (one assertion
  failure → pass), error-only run → unknown, runner unavailable →
  unknown, both exemptions, cap behaviour.
- [x] **4. Base-test production runner and hold.** In
  `crews/engineer.py`, beside `_run_preflight_gate`: resolve the base
  working tree, apply only the test-file patches, run the profile's
  test step scoped to the changed test files (≤10) under preflight's
  posture, parse per-test outcomes per stack (unparseable → unknown).
  The verdict is recorded on the run record as rendered lines beside
  `work_order_check_results`; on `fail`, after the PR exists, the
  `minions:needs-approval` label + a comment naming the tests that
  passed on base, via the `_hold_for_changed_assertions` path.
  In-place (repair) runs recompute for their own change set. Tests:
  wiring with a fake runner (fail holds, pass/unknown/exempt do not),
  recorded lines, repair-path recompute.
- [x] **5. Suite counts in preflight.** A counts parser
  (`SuiteCounts(passed, failed, skipped)`) for pytest / vitest / jest
  summary lines, `None` for anything else. Head counts parsed from the
  preflight test step's output; base counts from one counts-only test
  step run on the unpatched base tree, only when head counts parsed.
  Both recorded on the engineer run record (`suite_counts_base` /
  `suite_counts_head`, either may be unrecorded). Tests: each stack's
  summary line, garbled output → `None`, `go test` output → `None`,
  head-unparseable → no base pass attempted.
- [x] **6. Skipped-count delta in the merge recheck.**
  `__main__._recheck` gains the counts step: both counts present and
  `head.skipped > base.skipped` and not justified by the task/review
  evidence (`may_change_tests` over the record's reachable task/order
  text) → recheck fails naming both counts, and `merge_and_tell`
  hands the PR to the owner. Missing counts → no-op. Tests: increase
  held with counts named; justified increase merges; equal/lower
  skipped merges; missing counts merge exactly as before.

## Completion record (Dec 25, 2026)

All tasks built and merged under Sidd's autopilot grant (Dec 25, 09:09 MST):

- Spec — PR #653 (merged Dec 25, 13:58 MST)
- Task 1 — PR #666 (skip markers + removed tests in the assertion guard)
- Task 2 — PR #668 (deleted test files held on the real PR)
- Task 3 — PR #667 (base-test evaluator, crews/base_test_check.py)
- Task 4 — PR #669 (base-test production runner + hold)
- Task 5 — PR #670 (suite counts in preflight, carried on the run record)
- Task 6 — PR #673 (skipped-count delta in the merge recheck, SHA-guarded)

Claude's red-team (Tasklane task 6e244002, comment af30dbdc): accepted points
built (unknown-reason recording, machine-readable reporters, extra D1 markers,
collected-total recorded, SHA guard, base-count cache seam where clean).
Two points flagged as contradicting the merged spec and NOT built — they need a
follow-up amendment if Sidd wants them: P1 (replace the may_change_tests prose
exemption with a structural order field) and P3 (invert the D3
no-behaviour-change exemption into a hold).
