# Launch budget and the launch report

## ADDED Requirements

### Requirement: Launch has its own budget
A project in launch SHALL have a `launch_budget_usd`, set by the operator and
separate from the sandbox and monthly caps. The budget state SHALL be the
strictest of the launch, monthly and sandbox fractions.

#### Scenario: Stricter wins
- **WHEN** the launch budget is 80% used and the monthly cap is 20% used
- **THEN** the budget state follows the 80%

### Requirement: Each launch sprint has a share
The launch budget SHALL split 40%, 30%, 30% across sprints 1 to 3. A sprint at
its share SHALL stop starting engineer runs and groomer calls.

#### Scenario: Sprint share reached
- **WHEN** sprint 2 has used its share
- **THEN** no new engineer run starts, the lanes show `budget_hold`, and the owner is asked whether to raise it

### Requirement: The operator has a cohort-wide daily cap
One operator-level daily threshold on LLM spend and on GitHub Actions minutes
SHALL pause launch spend and autonomy for all tenants when reached, and SHALL
NOT pause a tenant's non-launch work.

#### Scenario: Day total
- **WHEN** the cohort's launch spend for the UTC day reaches the cap
- **THEN** launch work pauses everywhere, the operator is told once, and the page shows the day's total

### Requirement: The owner is warned once at 70%
When launch spend reaches 70% of the launch budget the owner SHALL be told,
once.

#### Scenario: Once
- **WHEN** spend stays above 70%
- **THEN** no second warning is sent

### Requirement: Raising the budget is the owner's act
Only the owner or operator SHALL be able to raise a launch budget, and the
change SHALL be recorded with who and when.

#### Scenario: Recorded
- **WHEN** the budget is raised from $15 to $20
- **THEN** the record shows the old and new values, who, and when

### Requirement: A launch report is produced
For each project and for a cohort, the product SHALL report spend by sprint,
lane and role; PRs opened, merged and reverted; cost per PR; retries per PR;
engineer run durations and the operator's GitHub Actions minutes; triage and
groomer calls, cost and items filed or dropped; autonomous actions; the stage
given, the stage chosen and the outcome.

#### Scenario: Source and gaps
- **WHEN** a figure is shown
- **THEN** it names its source and says when rows could not be attributed

#### Scenario: Cohort
- **WHEN** the operator asks for a cohort
- **THEN** the report aggregates the chosen projects and lists each separately

### Requirement: Spend never silently exceeds the cap
No launch spend SHALL start once a cap is reached unless the owner has
raised it.

#### Scenario: Hard cap
- **WHEN** the hard cap is reached
- **THEN** work holds until the owner raises the budget
