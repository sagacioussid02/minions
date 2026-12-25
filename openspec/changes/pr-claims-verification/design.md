# Design: PR-claims verification

## Why these three checks, in these homes

The claims-verification method (Entelligence AI, "check the PR's claims,
not the diff") lists six checks. The owner's verdict (Dec 25, 2026)
kept three and rejected three, and this design follows the verdict
exactly:

- **Kept:** test-diff analysis (Minions has half of it — #620), new
  tests run against base (nothing has it), and a rerun with counts
  compared (CI reruns, but nobody compares counts).
- **Rejected as redundant:** the plain rerun (CI at the head SHA plus
  the merge protocol's recheck already do it) and call-site analysis
  (the API-surface guard plus the compilers/typecheckers in CI cover
  the typed stacks; a Python call-site gate is deferred).
- **Rejected as not worth it yet:** changed-line mutation (expensive,
  noisy on the crew's small diffs) and reviewer-authored tests from the
  ticket (new LLM machinery; the work order's pre-registered `checks`
  are its embryo — phase 2, after the pilot).

Every kept check is deterministic, comparative (head vs base), and
LLM-free. Each lands in a home that already exists: the assertion
guard's hold (D1, D2), the claim-gate family next to
`crews/work_order_checks.py` (D3, D4), and preflight plus the merge
recheck (D5, D6).

## D1. The test diff is completed inside the assertion guard

`crews/assertion_guard.py` is a pure module: base text in, findings out,
and `crews/engineer.py:_held_assertions` wires it to the
`minions:needs-approval` hold with the `may_change_tests` exemption.
The two new detectors follow the same shape:

- **Skip markers added.** Per-stack line patterns, counted like
  assertions (a multiset of stripped lines; a marker line present in the
  new text beyond its count in the base is an addition):
  - TS/JS: `.skip(`, `xit(`, `xdescribe(`, `xtest(`
  - Python: `pytest.mark.skip`, `pytest.mark.skipif`,
    `pytest.mark.xfail`, `pytest.skip(`, `unittest.skip`, `.skipTest(`
  - Go: `t.Skip(`, `t.Skipf(`, `t.SkipNow(`
- **Test cases removed.** Test-case *definitions* extracted per stack —
  Python `def test_*` / `async def test_*`; TS/JS `it('…')` /
  `test('…')` / `describe('…')` by name; Go `func Test*(t *testing.T)` —
  and the names in the base but not the head are findings. This catches
  the deletion of a whole test whose file's other assertions survive,
  which `removed_assertions` sees only partially.

Findings from all three detectors are strings naming their kind
(`assertion removed`, `skip marker added`, `test removed`), so the hold
comment lists exactly what changed. The existing functions
(`removed_assertions`, `assertion_changes`, `may_change_tests`,
`hold_comment`) keep working; a combined entry point returns the full
finding set and the hold comment's heading generalises from "existing
test assertions changed" to "existing tests changed".

**Loosened expectations are excluded, deliberately.** Weakening an
expectation in place (`toBe(3)` → `toBe(4)`, `assertEqual` →
`assertTrue`) has no honest mechanical definition short of a semantic
diff. What *is* mechanical is already covered: the changed line leaves
the base multiset, so #620 holds the PR. This change claims nothing
more, and the spec says so.

## D2. Deleted test files are caught on the real PR

The engineer's change set cannot delete a file: `FilePatch.operation`
is `create | update` only, and the claim gate sees the patch set, not
the PR. A deletion is only observable where a PR's file list carries
statuses — `autonomy/review.py`'s pass already lists the PR's files
(`gh.list_pull_request_files`), already reads base/head contents for
the NOT gate, and already applies the #620-style hold via
`autonomy/hold.py:hold_pr`. So: a file entry with status `removed`
whose path satisfies `api_surface.is_test_path` is a finding of the
same kind, held the same way, with a comment naming the deleted files.
One home, one hold, no new sweep.

## D3. New tests fail on base: a pure evaluator with an injected runner

`crews/base_test_check.py` mirrors `crews/work_order_checks.py`: a pure
function of its inputs, no GitHub, no IO. The caller injects a runner;
the evaluator decides.

**Candidates.** From each changed test file (head content vs base
content, base `None` for a new file): the test-case names defined in
the head that are not defined in the base. An existing test whose body
changed is *not* a candidate — changed existing tests are D1's
territory. A PR whose change set touches no test file has no candidates
by construction.

**Runner protocol.** `run_on_base(files) -> BaseRun | None`, where
`BaseRun` sorts candidate names into `failed_assertion`, `errored`,
and `passed`. `None` means the run could not be made (no test step,
unparseable output, checkout failure).

**Verdict** — a `BaseTestResult` with status `pass | fail | unknown |
exempt`:

- `exempt` — the change set is docs-only (every changed file is a doc
  file, per the claim gate's existing `_is_doc_file`), or the task's
  work order carries checks and none of them is `test_passes` /
  `base_tests_pass` (the order itself declares no behaviour change).
  Exemption is read off structure — file kinds and the order's check
  kinds — never off prose.
- `unknown` — no candidates (no test changes: recorded as *unverified*,
  not a pass), the runner returned `None`, or no candidate could
  execute (every candidate errored: collection/import errors are not
  assertion failures, and a feature test that imports a not-yet-existing
  symbol errors on base by construction — that proves nothing either
  way, so the check refuses to guess).
- `pass` — at least one candidate failed by assertion on base.
- `fail` — at least one candidate executed on base and none failed by
  assertion: every runnable new test passes without the change. The
  result names the tests that passed on base.

Unknown never counts as a pass anywhere the result is consumed, and
only `fail` holds.

## D4. The production runner runs in the engineer run, beside preflight

The fleet already executes a project's test step against a checkout
with patches applied (`crews/engineer.py:_run_preflight_gate`,
`minions/preflight`). The base-test runner is a sibling use of the same
machinery:

1. Resolve the working tree at the **base** ref (the merge-base the run
   branched from).
2. Apply **only the test-file patches** from the run's change set.
3. Run the profile's test step, scoped to the changed test files where
   the stack supports scoping (pytest: file arguments; vitest: file
   arguments; go test: the files' package), under preflight's timeout
   and network posture.
4. Parse per-test outcomes from the runner's output (pytest `-rf`
   FAILED/ERROR lines; vitest's failed-test listing; `go test -v`
   `--- FAIL/PASS` lines). Output that does not parse → `None` →
   unknown.

Bounds: at most 10 changed test files are run; beyond that the check
is unknown with the cap named. The verdict is computed during the run
and recorded on the run record as rendered lines, the way
`work_order_check_results` are. On `fail`, the hold is applied after
the PR exists, through the same ensure-label + comment path as
`_hold_for_changed_assertions`, with a comment naming the tests that
passed on base. Repairs (in-place runs) recompute the verdict for
their own change set; the label is the integration — the autonomy
gates and the delivery floor already treat a held PR as the owner's.

## D5. Suite counts are computed in preflight, because nowhere else has them

**The adaptation, stated plainly:** the verdict asked for counts at
the merge recheck, but the merge path has no counts to read. GitHub
check runs — all the recheck can see — carry a conclusion per check
and nothing else; preflight records per-step ok/fail and output tails.
Inventing a count source at merge time is not an option, so the counts
are computed where the fleet runs tests and carried to the recheck on
the run record:

- A parser extracts `SuiteCounts(passed, failed, skipped)` from a test
  step's output where the runner prints a summary: pytest's
  `=== N passed, M failed, K skipped ===` line, vitest's
  `Tests  N passed | M skipped` line, jest's `Tests: N passed,
  M skipped, T total` line. Anything else (notably `go test` without
  `-v`) parses to `None`.
- **Head counts** come from the preflight run the engineer already
  makes — the patched tree, the exact head that gets pushed
  (`tested_sha`).
- **Base counts** come from one additional counts-only pass: the
  profile's test step run on the unpatched base tree. It runs only
  when the head counts parsed; if either side is `None`, both are
  recorded as unrecorded.
- Both are stored on the engineer run record next to the existing
  preflight fields.

## D6. The delta is enforced in the merge recheck, from the record

`__main__._recheck` — the closure the live caller passes to
`merge_and_tell`, which already re-reads the PR, CI conclusion and
approval state at the reviewed SHA, and already receives the run
record — gains one step, after the existing ones:

- If the record carries both counts and `head.skipped > base.skipped`,
  and the increase is not justified, the recheck fails with the counts
  named ("suite skipped count rose from 3 (base) to 5 (head); the work
  order did not ask for tests to be skipped"). `merge_and_tell` then
  hands the PR to the owner through its existing path — the merge is
  held and the owner sees the reason.
- Justified means the same evidence `may_change_tests` already accepts:
  the task or the review asked for test changes (skips included). The
  recheck reads that evidence from the record's task/order text; if
  none is reachable, an increase is unjustified.
- Missing counts on either side: the step is a no-op. The record shows
  the counts as unrecorded — unknown, never a verified pass, and never
  a block on a guess.

`autonomy/act.py` itself is untouched: the recheck callable was the
seam the two-write protocol left for exactly this.
