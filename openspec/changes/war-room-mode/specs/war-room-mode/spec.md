# War Room mode

## ADDED Requirements

### Requirement: Declaring a war room
The owner SHALL be able to declare a war room on one of their projects with a
one-line outcome and a time box, and SHALL be able to end it at any time.

#### Scenario: Declare
- **WHEN** the owner declares a war room on a project with an outcome and a 48 h time box
- **THEN** a war room is live on that project until it is ended or 48 h pass

#### Scenario: One at a time
- **WHEN** a war room is live for the tenant
- **THEN** declaring another is refused until the first ends

#### Scenario: The time box runs out
- **WHEN** a live war room's time box passes
- **THEN** every reader treats it as ended, with no sweep needed

### Requirement: HQ shows the war room
While a war room is live, every console page SHALL show its outcome, project
and time left, and the owner SHALL be able to end it from there.

#### Scenario: Banner
- **WHEN** a war room is live
- **THEN** the console banner shows the outcome, the project and the time left

### Requirement: Work is labelled by its relation to the outcome
While a war room is live, new work on its project SHALL carry a war-room
priority: P0 for the outcome, P1 for its blockers, P2 for everything else.
Work created outside a war room SHALL carry none.

#### Scenario: Labels in HQ and GitHub
- **WHEN** the crew files work during a war room
- **THEN** each item shows its P0/P1/P2 label in HQ and as a `minions:` GitHub label

### Requirement: Ending restores the normal cadence
Ending a war room SHALL return the project to its weekly cadence with no
manual cleanup.
