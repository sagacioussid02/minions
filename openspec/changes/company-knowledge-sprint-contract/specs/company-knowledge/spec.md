# Company knowledge

## ADDED Requirements

### Requirement: Every project keeps a current knowledge baseline
The system SHALL keep a versioned intelligence baseline for every tenant project with a project uuid, enrolled or not, refreshed after a verified default-branch merge, daily, and before planning when stale. Refresh SHALL be deterministic, make no model calls, and write only intelligence records.

#### Scenario: A merge lands on the default branch
- **WHEN** a PR merges to a project's default branch
- **THEN** the next progress summary for that project refreshes its baseline from the merged head
- **AND** a refresh of the same unchanged head writes nothing

#### Scenario: Nothing changed since the last version
- **WHEN** a refresh reads the same inputs as the current baseline
- **THEN** no version is written and the current pointer is unchanged

#### Scenario: A source cannot be read
- **WHEN** GitHub check runs cannot be read during a refresh
- **THEN** the baseline records the devops gap with partial disposition
- **AND** no fact claims checks are absent

#### Scenario: Two refreshes race
- **WHEN** two refreshes for one project finish together
- **THEN** exactly one promotion wins and the loser is recorded as a no-op

#### Scenario: Refresh is switched off
- **WHEN** `MINIONS_INTELLIGENCE_REFRESH` is `off`
- **THEN** no trigger queues or runs a refresh and planning behaves as before this change

#### Scenario: A legacy project
- **WHEN** a legacy project gets its first baseline
- **THEN** its startup mode, enrollment and 0045 snapshot are unchanged

### Requirement: Planning reads one pinned baseline and cites it
Weekly planning SHALL pin the current baseline at run start, read project facts only through the scoped query, record the pinned version on the decision, and validate every cited fact id against the pinned baseline.

#### Scenario: A refresh lands mid-plan
- **WHEN** a newer baseline is promoted while a plan runs
- **THEN** the plan keeps reading its pinned version
- **AND** the decision records the drift at close

#### Scenario: A citation from another project
- **WHEN** a plan item cites a fact id from another project, tenant or version
- **THEN** that citation is rejected and recorded on the decision
- **AND** the item keeps no borrowed fact

#### Scenario: No baseline yet
- **WHEN** a project has no current baseline and the inline refresh fails
- **THEN** planning proceeds with its existing inputs and records the knowledge gap

#### Scenario: Restricted facts
- **WHEN** a baseline holds restricted facts
- **THEN** no prompt renders them and the withheld count is recorded

### Requirement: A retro turns receipts into used lessons
Terminal sprint close SHALL write a retro record whose every line cites a receipt, and at most five lessons per role, each citing its sources. Lessons SHALL supersede the event rows they summarize without deleting them, be stamped when read, count as applied when a later plan item cites them, and decay after three closed sprints unread.

#### Scenario: A sprint closes with blocked work and owner feedback
- **WHEN** a sprint closes with two orders blocked at the same preflight step and an owner look-into
- **THEN** the retro lists both blocks and the feedback with their receipt ids
- **AND** a lesson cites those receipts

#### Scenario: A lesson without sources
- **WHEN** a lesson candidate has no receipt id
- **THEN** it is not written

#### Scenario: The planner reads a lesson
- **WHEN** a plan reads a lesson
- **THEN** its last-used time is stamped

### Requirement: The sprint contract is reported honestly
A plan SHALL answer feature, fix, devops, infra/cost, docs and security with an item or a cited N/A. Gaps SHALL be reported on the decision and sprint review and SHALL NOT block approval in this change. Cost items SHALL cite measured evidence only, and merged flagged work SHALL show as not released until a release receipt.

#### Scenario: N/A without a reason
- **WHEN** a plan marks security N/A with no cited fact or owner direction
- **THEN** the decision shows a security contract gap
- **AND** approval works as it does today

#### Scenario: A cost item without measurement
- **WHEN** an infra/cost item claims savings with no base and head receipts
- **THEN** its savings are shown as unknown

#### Scenario: A flagged feature merges
- **WHEN** a feature behind a default-off flag merges
- **THEN** it shows as merged and off, not released

### Requirement: Outcome contracts pass only on deterministic receipts
The additive behavior, rollout and finops check kinds SHALL pass only on deterministic receipts bound to the tested base and head. Missing receipts SHALL be unknown, never pass. No model-generated command SHALL run as a check.

#### Scenario: A behavior check with no base failure
- **WHEN** the named test passes on both base and head
- **THEN** the behavior check does not pass

#### Scenario: A finops check with one receipt
- **WHEN** only the head CI duration is known
- **THEN** the finops check is unknown
