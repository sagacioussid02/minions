## ADDED Requirements

### Requirement: The engineer verifies the pushed code before merge

Before a PR may merge, a verification SHALL be written on the PR from the pushed tree and
real gate output, answering why, what, where, risk, dossier, working agreements, new
dependencies and tests. A claim contradicted by the tree SHALL block the merge.

#### Scenario: The ts-tally failure
- **WHEN** a PR's body claims green while its tree renames a public export still imported
  elsewhere and imports a module that does not exist
- **THEN** the verification names both and the PR does not merge

### Requirement: Peers review, and design questions go to the PE

#### Scenario: A reviewer raises a design question
- **WHEN** a review on a PR raises a design question
- **THEN** the question goes to the Principal Engineer and the PR waits for the answer

### Requirement: A merge needs peer, QA, verification and permission

#### Scenario: QA requests changes
- **WHEN** QA requests changes on a PR
- **THEN** the PR does not merge, and QA's verdict is on the PR's run record

#### Scenario: Same PR, two permission sets
- **WHEN** an approved, verified low-risk PR is under a permissive and a restrictive setting
- **THEN** it merges under the first and is left for the owner under the second

### Requirement: A task can be followed end to end

#### Scenario: Assignment to merge
- **WHEN** a sprint task is implemented, reviewed, revised and merged
- **THEN** each step is an event on the task's run record

### Requirement: New gates land in shadow first

#### Scenario: Shadow mode
- **WHEN** the engineer loop is in shadow mode
- **THEN** verification and peer review run and are recorded, and what they would block is
  recorded without blocking
