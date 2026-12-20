# Control plane — spec delta

## ADDED Requirements

### Requirement: Durable jobs
Every unit of tenant orchestration SHALL be a row in `jobs` before anything
acts on it. No tenant work SHALL depend on a fire-and-forget dispatch.

#### Scenario: Approval survives a dead runner
- **WHEN** a tenant approves a decision and no worker runs for an hour
- **THEN** a pending `execute_approved` job for that decision exists the whole time
- **AND** the first worker run afterwards executes it

#### Scenario: Double-click approve
- **WHEN** the approve request for one decision arrives twice
- **THEN** exactly one active `execute_approved` job exists for that decision

### Requirement: Race-safe claiming
A due job SHALL be claimed by at most one worker. Claiming SHALL increment
`attempts`.

#### Scenario: Two concurrent claimers
- **WHEN** two workers call `claim_due` at the same moment over one due job
- **THEN** exactly one of them receives it

#### Scenario: Nothing waits in `running` behind a long job
- **WHEN** three jobs are due and the first one runs for 20 minutes
- **THEN** the other two stay `pending` until the worker finishes the first
- **AND** none of them is reaped

#### Scenario: Future jobs are not claimed
- **WHEN** a pending job has `run_at` in the future
- **THEN** `claim_due` does not return it

### Requirement: Retries and dead-lettering
A failed job SHALL retry after 5 min, then 30 min (then 2 h when
`max_attempts > 3`). After its last attempt it SHALL become `dead`.

#### Scenario: Broken job goes dead
- **WHEN** a job's handler raises on every attempt with `max_attempts = 3`
- **THEN** the job runs three times, at about +0, +5 and +35 min, and ends `dead`
- **AND** `last_error` holds the redacted error of the last attempt
- **AND** the activity log has two `job_retrying` rows and one `job_dead` row

#### Scenario: Crashed worker
- **WHEN** a running job's heartbeat is older than 15 minutes
- **THEN** `reap_stale` returns it to `pending`, or to `dead` if it is out of attempts

#### Scenario: Busy execute lock
- **WHEN** an `execute_approved` job cannot take its tenant's advisory lock
- **THEN** it is deferred by 2 minutes and its attempt is refunded

### Requirement: Failures are never reported as success
The worker SHALL fail a job when the entry point reports a per-project
`error` outcome, even if it did not raise. Budget throttling and "proposal
pending" skips SHALL count as success, with an `outcome` note.

#### Scenario: Planning error outcome
- **WHEN** `run_weekly_planning` returns an outcome with `status="error"`
- **THEN** the job is failed with that error, not completed

#### Scenario: Budget throttle
- **WHEN** planning returns `status="throttled"`
- **THEN** the job succeeds with `outcome` naming the budget state, and is not retried

### Requirement: One scheduler owns recurrence
`materialize_jobs` SHALL keep exactly one active job per (tenant, project,
recurring kind), timed by that project's cadence, with missed periods
coalesced. The worker SHALL NOT enqueue follow-up occurrences.

#### Scenario: Hourly cadence is stable
- **WHEN** `materialize_jobs` runs 12 times within one hour for a 1-hour-cadence project
- **THEN** exactly one planning job is active, with `run_at` one hour after the last finished one

#### Scenario: Weekly tenant early in its week
- **WHEN** a 168-hour-cadence project finished planning 2 days ago
- **THEN** its active planning job has `run_at` five days out and is not claimable

#### Scenario: Outage coalesces
- **WHEN** no worker has run for 5 hours on a 1-hour cadence
- **THEN** one planning job is due now, not five

#### Scenario: Cadence change
- **WHEN** a project's `planning_cadence_hours` changes from 168 to 1
- **THEN** its pending planning job's `run_at` is moved to match on the next materialize

### Requirement: No planning over a pending proposal
While a project has a pending sprint proposal, no planning job SHALL run for
it. The next planning SHALL be due one cadence interval after that proposal
is resolved.

#### Scenario: Proposal awaiting approval
- **WHEN** Sprint 2 is pending and the hourly cadence elapses
- **THEN** no planning job is materialized, and HQ shows "waiting on your approval of Sprint 2"

#### Scenario: Approved, then next interval
- **WHEN** the owner approves Sprint 2 at 10:00 on a 1-hour cadence
- **THEN** the next planning job has `run_at` 11:00

### Requirement: Onboarding through the queue
Completing onboarding SHALL enqueue planning and scrum jobs due immediately
for each project. The scheduler SHALL NOT add another occurrence while they
are active.

#### Scenario: New tenant
- **WHEN** a tenant completes onboarding with one project
- **THEN** one planning and one scrum job are due now, and none other exists for that project

### Requirement: Safety-net sweeps
The scheduler SHALL keep an hourly `execute_approved` sweep for tenants with
approved, unexecuted decisions, and an hourly `pr_sync` for tenants with
unmerged engineer runs.

#### Scenario: Insert failed at approval
- **WHEN** an approval's job insert failed but the decision is approved
- **THEN** a sweep job executes it within about an hour, without operator action

### Requirement: Tenant isolation
Every job SHALL carry an explicit `tenant_id`. Handlers SHALL run inside
`tenant_scope(job.tenant_id)`. HQ SHALL show a tenant only its own jobs.

#### Scenario: Scoped read
- **WHEN** a session sets `app.tenant_id` to tenant A
- **THEN** it can read no job belonging to tenant B

### Requirement: Serialized execution per tenant
At most one `execute_approved` pass SHALL run per tenant at a time.

#### Scenario: Two approvals, two workers
- **WHEN** two execute jobs for one tenant are claimed by two workers
- **THEN** one runs and the other is deferred, and no decision gets two PRs

### Requirement: Idempotent planning
A retried planning job SHALL NOT create a second proposal for the same job.

#### Scenario: Retry after the proposal was saved
- **WHEN** a planning job saved its proposal and then failed
- **THEN** the retry finds the decision with that `source_job_id` and completes without planning

### Requirement: Every outcome is visible
Every job outcome SHALL write an activity row. Dead jobs SHALL also notify
the operator. HQ SHALL show tenant next-run times and recent jobs from the
queue only, with the error of any retrying or dead job.

#### Scenario: Next planning from the queue
- **WHEN** acme-labs has a pending planning job at 14:00
- **THEN** the Crew page shows that time, never a cron-JSON time and never "not scheduled"

#### Scenario: Dead job without SQL
- **WHEN** a job is dead
- **THEN** the Crew page's Jobs panel shows it, pinned at the top, with its redacted error

### Requirement: Errors are redacted
Stored job errors SHALL have tokens, API keys, bearer credentials and
database passwords masked, and SHALL be truncated to 2000 characters.

#### Scenario: Token in an exception
- **WHEN** a handler raises an error containing `ghs_abc123…`
- **THEN** `last_error` contains `ghs_***`, and HQ never shows the token

### Requirement: Runner
A scheduled `dispatcher.yml` SHALL run `minions worker --once` every 5
minutes, regardless of `MINIONS_DISABLE_CRON`, and on demand from a wake
dispatch. Worker runs SHALL apply pending migrations first.

#### Scenario: Wake on approve
- **WHEN** an approval's job insert succeeds
- **THEN** a `dispatcher.yml` run is requested at once, and a failed request is only logged

## MODIFIED Requirements

### Requirement: Tenant execute schedule
The hourly `schedule` on `tenant_execute_approved.yml` (added by #205) SHALL
be removed at cutover; the workflow stays manual-only. Its responsibilities
move to the scheduler's safety-net sweeps.

### Requirement: Approve response
The approve route SHALL report a failed job insert in its response (with
`job: "failed"` and a warning), never a bare `{ ok: true }`. With
`MINIONS_DISPATCH_VIA_ACTIONS=1` it SHALL also dispatch the pre-queue
workflow instead of the wake.

## UNCHANGED (explicitly)

- **Founder.** Founder workflows, the org repo's crons, and HQ's founder
  schedule display (the drift-tested JSON from #205).
- **Crew entry points.** The signatures of `run_weekly_planning`,
  `run_scrum`, `run_execute_approved` and `sync_pr_status`.
