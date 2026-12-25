# PR-claims verification

## Why

The crew's PRs claim verification they may not have done. The owner's rule
(Dec 16, 2026): a claim is not evidence. Minions already checks a PR's
*claims about state* — work-order DONE WHEN checks at PR time (#631) and
again on main (#634), doc-example imports against real exports (#613),
the API-surface guard (#427), and the assertion guard (#620), which holds
a PR that drops existing test assertions nobody asked it to change. What
nothing checks is the *tests themselves* — whether the PR's verification
is real:

1. **A PR can go green by silencing tests, and only one silencing move is
   guarded.** #620 catches a dropped assertion line. It does not catch a
   skip marker added to an existing test (`.skip`, `xit`, `pytest.mark
   .xfail`, `t.Skip`), a whole test case deleted while its neighbours'
   assertions survive, or a test file deleted outright. Each leaves CI
   green and the assertion count nearly unchanged.
2. **Nothing proves a new test tests anything.** A test that also passes
   on the base code is decoration: it cannot fail for the change it
   claims to verify. Today a crew PR's new tests are taken at face value
   — the same trust-the-claim posture the work-order checks were built
   to end. (Source: the claims-verification method in Entelligence AI's
   "check the PR's claims, not the diff" — of its six checks, the
   owner's verdict on Dec 25, 2026 kept the three that are deterministic
   and add signal beyond the existing gates; this change is those three.)
3. **Skipped-test growth is invisible at merge time.** CI conclusions —
   the only thing the merge protocol's recheck reads — say "success"
   whether the suite skipped 0 tests or 40. A PR (or a repair on it) can
   raise the skipped count between review and merge and nothing records
   the change, let alone holds the merge for it.

The verdict's shape matters: all three checks are **mechanical and
comparative** — head against base, never the crew's word — and none of
them adds an LLM call. They sit inside gates that already exist (the
#620 hold, the PR-time claim-gate family, the two-write merge protocol's
recheck), because auto-merge without independent verification is exactly
the failure the crew-ships pilot (task 10) must not ship with.

## What changes

- **Test-diff completion.** `crews/assertion_guard.py` grows two
  detectors next to `removed_assertions`: skip markers added to existing
  test files, and whole test cases removed from them. The engineer
  wiring that already holds a PR for dropped assertions holds it for
  these too, under the same `may_change_tests` exemption (the task or
  the review asked for test changes) and the same
  `minions:needs-approval` hold. A deleted test *file* cannot appear in
  the engineer's patch set (`FilePatch` operations are create/update
  only), so deletions are caught where the real PR's file list is read:
  the autonomy review pass holds a PR whose file list removes a test
  file. Loosened expectations are **not** separately detected — a changed
  expectation line already disappears from the base multiset and is held
  by #620; no looser mechanical definition is honest, so none is claimed.
- **New tests fail on base.** A new pure evaluator,
  `crews/base_test_check.py`, in the claim-gate family: for a crew PR's
  new/changed test files, the PR's new tests are run against the base
  (merge-base) tree. At least one must fail **by assertion** for the
  PR's tests to count as verification. If every runnable new test also
  passes on base, the PR is held (`minions:needs-approval` + a comment
  naming the tests that passed on base). Collection/import errors are
  not assertion failures: a run where no candidate test could execute
  is *unknown*, never a pass and never a hold. Exemptions are
  structural, never prose: a docs-only change set, or a work order whose
  checks declare no behaviour change (no `test_passes` /
  `base_tests_pass` check). A PR with no test changes records the check
  as unverified — not a free pass.
- **Skipped-count delta at merge.** Suite counts (passed / failed /
  skipped) are computed where the fleet actually runs tests — preflight
  — by parsing the test step's summary, for the head tree and for the
  base tree, and recorded on the engineer run record. The two-write
  merge protocol's recheck gains one step: a skipped-count **increase**
  from base to head that the work order / task did not ask for fails the
  recheck, so the merge is handed to the owner with the counts named.
  **Adaptation, named:** GitHub check runs carry conclusions only — no
  count source exists in the merge path — so the counts travel on the
  run record from preflight to the recheck instead of being read at
  merge time. Where counts cannot be parsed (a stack whose runner
  prints no summary, preflight disabled), the check is inert and the
  record says so; missing counts never block and never count as
  verified.

Out of scope (deferred in the verdict): changed-line mutation testing;
reviewer-authored tests written from the ticket (phase 2, after the
pilot); a Python call-site gate; any change to what CI runs.
