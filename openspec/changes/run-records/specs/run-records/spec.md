# Run records

## ADDED Requirements

### Requirement: Every unit of work has one run record
Each job, analysis, plan, direction meeting, sprint task, PR, review and merge SHALL have
exactly one run record. Runs SHALL nest by parent, so a sprint task can be followed from
assignment to its PR, its reviews and its merge on one chain.

#### Scenario: A sprint task end to end
- **WHEN** an approved sprint task is executed, its PR is reviewed and the PR is merged
- **THEN** one `sprint_task` run has a `pr` child, which has `review` and `merge` children
- **AND** each child's events record when it started, waited and finished

#### Scenario: A job
- **WHEN** the worker claims a job
- **THEN** the job has a `job` run and `jobs.run_id` points to it

### Requirement: States are explicit
A run SHALL be in exactly one of `queued`, `running`, `waiting`, `succeeded`, `failed`,
`cancelled`. A `waiting` run SHALL record what it waits on. A `failed` run SHALL record
its failure. The store SHALL refuse a run that breaks either rule.

#### Scenario: Waiting on a review
- **WHEN** a PR has CI passing and an assigned reviewer who has not reviewed
- **THEN** its run is `waiting` with `waiting_on.kind = review` and the reviewer named

#### Scenario: A stall
- **WHEN** a `running` run has had no heartbeat for 15 minutes
- **THEN** the console shows it as stalled at its last recorded step

### Requirement: Failures name the step, the kind and the evidence
A failure SHALL record the step, a kind (`machinery`, `work` or `policy`), a one-line
summary and evidence (at most 4 KB, redacted). A retry or an adjustment SHALL be recorded as
an event on the same run and SHALL NOT overwrite an earlier failure.

#### Scenario: A retried job
- **WHEN** a job fails on its first attempt and succeeds on its second
- **THEN** the run shows a `retried` event with the first failure, and ends `succeeded`

### Requirement: Machinery failures never become the owner's task
A machinery failure SHALL be retried or requeued by the system. When attempts run out, it
SHALL go to the platform operator. It SHALL NOT be turned into a question, a task or an
approval for the project owner.

#### Scenario: The engineer's output cannot be parsed
- **WHEN** the engineer crew is skipped because its structured output could not be parsed
- **THEN** the work is requeued, the run records a `machinery` failure
- **AND** no question is filed for the owner

#### Scenario: The tests fail on the patch
- **WHEN** preflight fails twice because the patch's tests fail
- **THEN** the run records a `work` failure with the test output as evidence

### Requirement: Spend is metered per run and reconciles
Every LLM call SHALL record the run it belongs to. Per-project spend on every console page
SHALL come from one shared query. The sum over runs, plus the unattributed line, SHALL equal
the project total.

#### Scenario: Two pages, one number
- **WHEN** the project page and Home show the project's spend for the same window
- **THEN** both show the same amount

#### Scenario: A call outside any run
- **WHEN** an LLM call is made with no current run
- **THEN** it is counted under "Unattributed" for its project, not dropped

### Requirement: The console shows what the crew is doing now
Each project page SHALL list the project's running and waiting runs, with what each one
waits on and since when. Each run SHALL have a page showing its parent chain, children,
events, failure and cost. The console SHALL NOT show an estimated completion time.

#### Scenario: Nothing running
- **WHEN** a project has no running or waiting runs
- **THEN** the strip says "Nothing running" and shows when the last run finished
