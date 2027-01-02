## ADDED Requirements

### Requirement: One authoritative sprint window
Each sprint SHALL have one window computed at its start from the start time and the project's effective planning cadence, stored on the sprint record, and read by the close jobs, the floor, the KPI judgment and HQ. A scheduled job that disagrees with the stored window SHALL be rescheduled to it.

#### Scenario: Frozen window disagrees with the close jobs
- **WHEN** a sprint's stored window is one hour but its close jobs follow a weekly cadence
- **THEN** the disagreement is recorded and the jobs follow the stored window

### Requirement: Sprints close on time
A sprint SHALL close at its window end whether or not its items finished, and its terminal close receipt SHALL release planning. Inside the window the existing in-flight rule SHALL stand.

#### Scenario: Unfinished work at window end
- **WHEN** a sprint reaches window end with two items unfinished
- **THEN** it closes on time, its KPIs record the two items as missed, and planning is released

### Requirement: Plan ahead of the boundary
The next plan SHALL be drafted at a lead time before the current window ends and asked of the owner then. At the boundary, an approved plan SHALL start the next sprint. An unapproved plan SHALL follow the owner's recorded decision: either the sprint starts with only policy-auto-approved items and the rest wait inside it, or the boundary waits, labelled as waiting on the owner. A proposal SHALL NOT time out into a period with no sprint.

#### Scenario: Approved before the boundary
- **WHEN** the owner approves the early draft before the window ends
- **THEN** the next sprint starts at the boundary

#### Scenario: Not approved, partial start allowed
- **WHEN** the plan is unapproved at the boundary and the owner has allowed partial starts
- **THEN** the sprint starts with the policy-auto-approved items, and the other items wait inside it for their own approval

#### Scenario: Not approved, partial start not allowed
- **WHEN** the plan is unapproved at the boundary and the owner has not allowed partial starts
- **THEN** the boundary waits, labelled waiting on the owner, and the proposal stays pending instead of timing out

### Requirement: Unfinished work carries over
At close, each unfinished item SHALL be carried to the next sprint through the lifecycle's carry-over transition, keeping its original sprint id. The closing sprint SHALL count it as missed, and the next plan SHALL list it as carried over and keep, reshape or drop it with a reason.

#### Scenario: Carried item in the next plan
- **WHEN** an item is carried from Sprint 6 to Sprint 7
- **THEN** Sprint 6's KPIs count it as missed, and Sprint 7's plan lists it as carried from Sprint 6 with a decision and reason

#### Scenario: Carried twice
- **WHEN** the same item is carried a second time
- **THEN** it is raised to the team as a repeat

### Requirement: The next plan learns from the last sprint
The close SHALL write the sprint's KPI judgment and a retro for every project in scope, through the knowledge layer's retro and lesson path, and the next plan SHALL read them and record, per presented lesson, whether it was applied or why not.

#### Scenario: Lesson applied
- **WHEN** the last retro says reviews were slow because CI was missing
- **THEN** the next plan either includes adding CI or records why not

### Requirement: Every owner answer is followed up
Each owner answer SHALL bind to a typed consumer effect and SHALL receive a reply on the same question within one scheduler tick saying done (with what and a link), queued (which plan or step and when), needs a choice (a clarifying offer with typed options quoting the answer), or can't (why and what the owner can do). A queued answer SHALL receive a second reply when it is consumed. Effects SHALL happen at most once per answer revision.

#### Scenario: Free-text instruction
- **WHEN** the owner answers "Commit the example file" and no typed option matches
- **THEN** the owner receives a clarifying offer quoting the answer with typed options, and nothing is executed from the free text

#### Scenario: Answer queued for the next plan
- **WHEN** the owner's answer is consumed only by the next sprint plan
- **THEN** the reply names that plan and its date, and a second reply follows when the plan uses it

#### Scenario: Nothing can carry it out
- **WHEN** the answer asks for something no consumer supports
- **THEN** the reply says it can't be done automatically, why, and what the owner can do

### Requirement: Merge answers are carried out where allowed
An explicit merge answer on a question bound to one PR and head SHALL become the typed merge ruling and go through the normal merge path when the project's consent permits a crew merge at the PR's risk, marking a draft PR ready within that path. When consent does not permit it, the reply SHALL say so and link the PR, and nothing SHALL merge.

#### Scenario: Merge permitted
- **WHEN** the owner answers "merge it" on a crew-approved draft PR at its current head and consent permits a crew merge
- **THEN** the PR is marked ready and merged through the gate, and the reply says it merged with a link

#### Scenario: Merge not permitted
- **WHEN** the owner answers "merge it" and consent does not permit a crew merge
- **THEN** nothing merges and the reply explains why and links the PR

#### Scenario: Older head
- **WHEN** the merge answer refers to a head that is no longer current
- **THEN** the ask is withdrawn and asked again for the current head
