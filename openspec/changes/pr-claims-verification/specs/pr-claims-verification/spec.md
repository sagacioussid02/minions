# PR-claims verification — spec delta

## ADDED Requirements

### Requirement: Skip markers added to existing tests are held

When a change set edits an existing test file and the new text carries
a skip marker (per-stack: `.skip(`, `xit(`, `xdescribe(`, `xtest(`;
`pytest.mark.skip` / `skipif` / `xfail`, `pytest.skip(`,
`unittest.skip`, `.skipTest(`; `t.Skip(`, `t.Skipf(`, `t.SkipNow(`)
beyond the count the base text carries, the PR SHALL be held with
`minions:needs-approval` and a comment naming each added marker, unless
the task or the review asked for test changes.

#### Scenario: A test is silenced with a skip marker

- **WHEN** a PR adds `it.skip(` to an existing test file and neither
  the task nor the review asked for test changes
- **THEN** the PR is labelled `minions:needs-approval` and the hold
  comment names the added skip marker

#### Scenario: Skip markers unchanged

- **WHEN** a PR edits a test file without changing its skip markers
- **THEN** no skip finding is recorded

### Requirement: Whole test cases removed from existing tests are held

When a change set edits an existing test file and a test-case
definition present in the base text (Python `def test_*`; TS/JS
`it` / `test` / `describe` by name; Go `func Test*`) is absent from the
new text, the PR SHALL be held with `minions:needs-approval` and a
comment naming each removed test, under the same exemption as the
assertion guard.

#### Scenario: A test is deleted, its neighbours untouched

- **WHEN** a PR removes one test case from a test file and leaves the
  file's other assertions intact
- **THEN** the PR is held and the comment names the removed test

### Requirement: Deleted test files are held on the real PR

When a crew PR's file list contains a test file with status `removed`,
the autonomy review pass SHALL hold the PR with
`minions:needs-approval` and a comment naming the deleted test files.
Removed non-test files SHALL NOT trigger this hold.

#### Scenario: A test file is deleted

- **WHEN** a crew-approved PR's file list removes `tests/test_api.py`
- **THEN** the PR is labelled `minions:needs-approval` and the comment
  names the deleted file

#### Scenario: A source file is deleted

- **WHEN** a crew-approved PR's file list removes a non-test source
  file
- **THEN** this check records no hold

### Requirement: Loosened expectations are not separately detected

The test-diff checks SHALL NOT claim to detect an expectation loosened
in place beyond the changed-line detection the assertion guard already
provides: an expectation line that differs from the base is a removed
assertion line and is held by that guard.

#### Scenario: An expectation is rewritten in place

- **WHEN** a PR changes `expect(result).toBe(3)` to
  `expect(result).toBe(4)` in an existing test
- **THEN** the base line is a removed assertion line and the PR is
  held by the assertion guard; no separate loosening verdict is
  recorded

### Requirement: New tests are run against the base

For a crew PR with new tests (test-case names defined in the head of a
changed test file that the base does not define), the new tests SHALL
be run against the base tree with only the test-file changes applied,
and the outcome SHALL be recorded on the run record as one of
`pass`, `fail`, `unknown`, or `exempt`. Only an assertion failure
counts as failing on base; collection and import errors do not.

#### Scenario: A new test passes on base

- **WHEN** every runnable new test in a PR also passes against the
  base tree
- **THEN** the outcome is `fail`, the PR is labelled
  `minions:needs-approval`, and the hold comment names the tests that
  passed on base

#### Scenario: A new test fails on base by assertion

- **WHEN** at least one new test runs against the base tree and fails
  an assertion there
- **THEN** the outcome is `pass` and no hold is applied

#### Scenario: New tests cannot execute on base

- **WHEN** every new test errors on base (for example it imports a
  symbol the change adds) and none runs to an assertion
- **THEN** the outcome is `unknown` — never a pass, never a hold

### Requirement: Base-test exemptions are structural

The base-test check SHALL be `exempt` only when the change set is
docs-only, or the task's work order carries checks and none of them is
`test_passes` or `base_tests_pass`. Prose in the PR body or the task
SHALL NOT create an exemption. A PR with no test changes SHALL record
the outcome as `unknown` (unverified), never as a pass.

#### Scenario: Docs-only PR

- **WHEN** a PR changes only documentation files
- **THEN** the base-test outcome is `exempt` and no base run is made

#### Scenario: PR with no test changes

- **WHEN** a PR changes source files and no test files
- **THEN** the base-test outcome is recorded as `unknown` with the
  detail that nothing was verified by this check

### Requirement: Suite counts are recorded from preflight

When preflight runs a project's test step, the suite counts
(passed / failed / skipped) SHALL be parsed from the test step's
summary where the runner prints one (pytest, vitest, jest) and
recorded on the engineer run record for the head tree; the same step
SHALL be run once on the unpatched base tree and its counts recorded,
when the head counts parsed. Where no summary can be parsed, the
counts SHALL be recorded as unrecorded.

#### Scenario: A pytest project's counts

- **WHEN** preflight's test step prints
  `===== 41 passed, 2 failed, 3 skipped =====` for the head tree and
  `===== 40 passed, 1 failed, 3 skipped =====` for the base tree
- **THEN** the run record carries head counts (41, 2, 3) and base
  counts (40, 1, 3)

#### Scenario: A stack with no summary line

- **WHEN** the test step's output carries no parseable summary
- **THEN** both counts are unrecorded and no base counts pass is
  attempted

### Requirement: A skipped-count increase holds the merge

At the merge protocol's recheck, when the run record carries both
counts and the head's skipped count exceeds the base's, and neither
the task nor the review asked for test changes, the recheck SHALL
fail naming both counts, and the PR SHALL be handed to the owner
instead of merged. When either count is unrecorded, the recheck SHALL
behave exactly as it did before this check.

#### Scenario: Skips added between base and head

- **WHEN** base counts record 3 skipped, head counts record 5
  skipped, and nothing asked for tests to be skipped
- **THEN** the recheck fails naming the counts and the PR is handed
  to the owner

#### Scenario: A justified increase

- **WHEN** head skipped exceeds base skipped and the task asked for
  the affected tests to be skipped or removed
- **THEN** the recheck passes this step

#### Scenario: Counts unrecorded

- **WHEN** the run record carries no suite counts
- **THEN** the recheck's outcome is unchanged by this requirement
