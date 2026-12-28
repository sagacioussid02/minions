# Company knowledge

## ADDED Requirements

### Requirement: Knowledge runs only for an explicit cohort
Refresh and the planning read path SHALL run only for projects named in `MINIONS_INTELLIGENCE_COHORT` while `MINIONS_INTELLIGENCE_REFRESH` is not `off`. An unset, empty or malformed cohort SHALL enable no project. A disabled project SHALL plan exactly as before this change.

#### Scenario: The setting is unset
- **WHEN** neither setting is set
- **THEN** no refresh runs and no plan shows a knowledge section

#### Scenario: A malformed cohort
- **WHEN** the cohort holds one valid key and one malformed key
- **THEN** no project is enabled and the malformed setting is reported

#### Scenario: Kill switch with a cohort
- **WHEN** a project is in the cohort and the switch is `off`
- **THEN** no refresh runs, no baseline is read for planning, and the plan's knowledge field is cleared

### Requirement: One transactional, fenced write path
A refresh SHALL check eligibility before any clone or API call, collect within a total deadline, and commit in one transaction. The commit SHALL take the scope's lock, re-check enablement, generation and repo, allocate the version from the maximum stored version, insert, compare-and-set the current pointer, and write its receipt. A failed baseline SHALL never be inserted.

#### Scenario: Two refreshes race
- **WHEN** two refreshes of the same scope commit together
- **THEN** exactly one version is promoted and the other records `superseded`

#### Scenario: A delayed worker
- **WHEN** a refresh that collected SHA A commits after a refresh of SHA B was promoted
- **THEN** the A version is discarded as `superseded` and B stays current

#### Scenario: An unpromoted version exists
- **WHEN** a stored version is not current after an interrupted earlier refresh
- **THEN** the next refresh allocates a higher version and succeeds

#### Scenario: The generation changes mid-refresh
- **WHEN** the project's generation is bumped while a refresh collects
- **THEN** the commit fails closed and nothing is promoted

#### Scenario: A storage integrity error
- **WHEN** the insert fails with an integrity or foreign-key error
- **THEN** the receipt says `failed` with a storage reason, never a lost race

#### Scenario: An exception carries a token
- **WHEN** a refresh exception message contains a token or a database URL
- **THEN** no receipt, job outcome, log line or plan stamp stores it

### Requirement: Identity, access and Beta are respected
Refresh SHALL read only through the tenant's grant, from a working tree scoped to tenant, project and generation, whose remote equals the manifest's repo, with a GitHub client for that repo. It SHALL NOT write a first baseline for an enrolled project before Beta's first commit.

#### Scenario: An enrolled project before its first baseline
- **WHEN** an enrolled project has no current baseline
- **THEN** refresh skips it with reason `enrolled_before_beta` and writes nothing

#### Scenario: A client for another repo
- **WHEN** the GitHub client passed in is for a different repo
- **THEN** the refresh refuses before any read

#### Scenario: A revoked grant
- **WHEN** the tenant's grant for a private repo is missing
- **THEN** the checkout is a `no access` gap and no public or operator fallback is tried

#### Scenario: A legacy project
- **WHEN** an enabled legacy project gets its first baseline
- **THEN** its startup mode, enrollment and 0045 snapshot are unchanged

### Requirement: Freshness and catch-up
Each refresh SHALL write a receipt. The per-tenant `proposal_check` tick SHALL refresh due enabled projects within a per-visit budget without changing its own outcome. A project with no merges, a failed refresh, or a same-SHA source change SHALL be refreshed within about 6 hours and at least daily. No trigger SHALL cause a model call.

#### Scenario: A refresh fails after a merge
- **WHEN** a refresh attempt fails
- **THEN** a later tick retries it after the backoff, independent of any other job's watermark

#### Scenario: A project with no merges
- **WHEN** an enabled project has no merge for two days
- **THEN** it has a `written` or `unchanged` receipt from each day

#### Scenario: Same SHA, changed issues
- **WHEN** issue #3 closes and #4 opens at the same SHA
- **THEN** the next refresh writes a new version

#### Scenario: Same SHA, revised direction
- **WHEN** the approved direction moves from version 1 to version 2 with the same goal text
- **THEN** the next refresh writes a new version

#### Scenario: Nothing changed
- **WHEN** a refresh reads the same evidence content a day later
- **THEN** it records `unchanged` and writes no version

### Requirement: Check evidence is exact
Check-run facts SHALL count only runs whose recorded head SHA equals the analyzed SHA, SHALL treat a missing SHA as unknown, and SHALL NOT count skipped or neutral runs as passes.

#### Scenario: Only a skipped check
- **WHEN** the only check run on the SHA completed as skipped
- **THEN** the fact is `skipped_only`, not `passed`

#### Scenario: A run without a SHA
- **WHEN** a check run has no head SHA
- **THEN** it is not counted as on the analyzed revision

### Requirement: Planning reads one pinned, scoped baseline in shadow
For an enabled project, planning SHALL pin the current baseline of the current generation, show at most 20 labelled facts, record the presented ids, and keep only presented ids as citations, in every order including subtasks. The server SHALL stamp the plan's knowledge field on every plan and SHALL drop any model-supplied value. An uncited order SHALL still be planned.

#### Scenario: A citation that was not presented
- **WHEN** an order cites a valid fact id of the pinned baseline that was not shown
- **THEN** the citation is rejected and recorded

#### Scenario: A citation in a subtask
- **WHEN** a subtask cites an id from another project
- **THEN** it is rejected and recorded, and the parent and subtask each count once

#### Scenario: A context for another project
- **WHEN** a knowledge context for one project is passed to planning for another
- **THEN** it is refused and the mismatch recorded

#### Scenario: A forged stamp
- **WHEN** the model's output carries a knowledge field and the project is disabled
- **THEN** the stored plan's knowledge field reads disabled and no evidence ids remain

#### Scenario: A stale or contested fact is cited
- **WHEN** an order cites only stale or contested facts
- **THEN** it is counted as citing unusable evidence, not as grounded

#### Scenario: A refresh lands mid-plan
- **WHEN** a newer baseline is promoted while a plan runs
- **THEN** the plan keeps its pinned version and the drift is recorded at the terminal close

#### Scenario: A generation from before a repo replacement
- **WHEN** a baseline of an older generation is passed as current
- **THEN** it is refused for planning

### Requirement: A frozen retro and scoped lessons
The terminal close receipt SHALL write one retro per sprint window, idempotently, whose every line cites a receipt, and at most five lessons per seat with sources. Late feedback SHALL be appended as an addendum. Lessons SHALL be scoped to tenant, project, generation and seat, and SHALL distinguish presented, cited, applied and verified.

#### Scenario: The terminal visit runs twice
- **WHEN** the terminal close visit is retried
- **THEN** one retro exists for the window

#### Scenario: The owner answers after close
- **WHEN** the sprint review answer arrives after the terminal receipt
- **THEN** an addendum links it and the frozen retro is unchanged

#### Scenario: A presented lesson
- **WHEN** a lesson is shown in a prompt and no order cites it
- **THEN** it is presented, not applied

#### Scenario: Same project name in two tenants
- **WHEN** two tenants each have a project named go-tally
- **THEN** neither's lessons appear in the other's prompt

### Requirement: The sprint contract is recorded honestly in shadow
At approval, the decision SHALL record the minimum meaningful units set from capacity and goal, never zero, frozen, and the category answers with evidence-backed N/A. Gaps SHALL be reported and SHALL NOT block approval or change the live floor.

#### Scenario: Two PRs for one outcome
- **WHEN** two merged PRs share one acceptance criterion
- **THEN** they count as one unit

#### Scenario: N/A on a stale fact
- **WHEN** security is marked N/A citing only a stale fact
- **THEN** the decision shows a security contract gap
- **AND** approval works as it does today

#### Scenario: A flagged feature merges
- **WHEN** a feature behind a default-off flag merges with no flag-state receipt
- **THEN** it shows as merged and off, not released

### Requirement: Outcome contracts pass only on deterministic receipts
Behavior, assurance, rollout and finops checks SHALL pass only on deterministic receipts bound to the tested base and candidate. Missing receipts SHALL read unknown or unmeasured, never pass. No model-generated command SHALL run as a check.

#### Scenario: The base fails on an import error
- **WHEN** the named test errors on the base with an import error
- **THEN** the behavior check does not pass

#### Scenario: Test-only assurance
- **WHEN** a new test of a named behavior passes on base and candidate with an assurance contract
- **THEN** the unit counts, and no behavior check is required

#### Scenario: A finops check with one receipt
- **WHEN** only the candidate's CI duration is measured
- **THEN** the finops check reads unmeasured
