# Lanes

## ADDED Requirements

### Requirement: Work belongs to a lane
Every task, initiative item and crew-reviewed PR SHALL belong to exactly one
of nine lanes: feature, bug, review, security, devops, maintainability,
infrastructure, incident, enhancement. The lane SHALL be derived from fields
that already exist, never typed by hand.

#### Scenario: A dependency bump
- **WHEN** a dependabot signal becomes an initiative item
- **THEN** it belongs to the infrastructure lane

#### Scenario: Nothing is unlabelled
- **WHEN** a task has a category that no rule maps to a specific lane
- **THEN** it falls to its category's default lane

### Requirement: A lane reports what is true
`lane_state` SHALL report each lane as `working`, `queued` or `idle`. A lane
is `working` only when a task is `in_progress`, a job of that lane is
`running`, or a PR in that lane is under crew review. An agent SHALL be shown
as working only through this state.

#### Scenario: No record, no working
- **WHEN** no task, job or review in a lane says it is running
- **THEN** the lane is not shown as working, whatever the clock says

#### Scenario: Working names the work
- **WHEN** a lane is working
- **THEN** it names the work and when it started

### Requirement: An idle lane says why
An idle lane SHALL carry one reason: `swept_nothing_found`,
`swept_signals_waiting`, `sweep_failed`, `at_capacity`, `budget_hold`,
`waiting_owner`, `paused`, `no_source` or `never_swept`.
`swept_nothing_found` SHALL show the time of the last sweep.

#### Scenario: Swept and empty
- **WHEN** the security lane was swept 12 minutes ago and found nothing
- **THEN** it shows "swept 12 minutes ago, nothing found"

#### Scenario: A failed sweep
- **WHEN** a lane's collector errored or had no input
- **THEN** the lane shows `sweep_failed` and never "nothing found"

#### Scenario: Held by a cap
- **WHEN** work exists but the open-PR cap holds it
- **THEN** the lane shows `at_capacity`, not `swept_nothing_found`

### Requirement: Sweeps are recorded
Each lane sweep SHALL be recorded with its time, the number of signals found
and its outcome, per tenant and project, through the store factory and scoped
by tenant.

#### Scenario: Tenant isolation
- **WHEN** two tenants have a project with the same name
- **THEN** each sees only its own sweeps

### Requirement: Capacity is per lane
A project SHALL start at most one item per lane at a time, within a project
cap, and SHALL still refuse new work when the budget gate, the open-PR cap,
a live war room, a pause or the kill switch says so. Reading capacity SHALL
make no LLM call.

#### Scenario: Parallel lanes
- **WHEN** the bug and security lanes each have a ready item and the project is under its caps
- **THEN** both start, one per lane

#### Scenario: One per lane
- **WHEN** a lane already has an item in flight
- **THEN** a second ready item in that lane waits

### Requirement: Lane gaps are filled from evidence
When a lane's ready queue is below its floor and the project has capacity,
triage SHALL receive a lane-gap input and MAY propose items for that lane.
Each proposal SHALL cite evidence (a signal, a repo path, or the launch brief)
or be dropped.

#### Scenario: No evidence
- **WHEN** a proposal cites nothing
- **THEN** it is dropped and not filed

#### Scenario: All lanes full
- **WHEN** every lane is at or above its floor
- **THEN** no LLM call is made
