# Incident loop — spec delta

## ADDED Requirements

### Requirement: Failures become incidents without a human
The dispatcher SHALL open an incident when a job error repeats, a ritual
stalls, or one error spreads across tenants, within one tick of the
threshold. Detection SHALL make no LLM calls.

#### Scenario: #269 replayed
- **WHEN** tenant A's project pr_sync fails 3 times with `manifest not found for project '<project>' under tenant …`
- **THEN** one `high` incident is open after the next tick
- **AND** the operator gets exactly one email for it

#### Scenario: Linked errors are one incident
- **WHEN** the same tenant's scrum starts failing with `project '<project>' not found in tenant manifests` 25 minutes later
- **THEN** it joins the same incident instead of opening a second one

#### Scenario: Benign skips are not failures
- **WHEN** a weekly_planning job returns `skipped: proposal pending (Sprint 6)` 20 times
- **THEN** no incident opens

#### Scenario: Spreading failure
- **WHEN** one signature fails for two tenants within an hour
- **THEN** the incident is `critical`

#### Scenario: Idempotent sweep
- **WHEN** the sweep runs twice over the same job rows
- **THEN** the incidents, counts and emails are unchanged by the second run

### Requirement: The watcher is watched
The sweep SHALL record each run. A check that does not run in the dispatcher
SHALL email the operator when the sweep or the dispatcher goes quiet.

#### Scenario: Dispatcher stops
- **WHEN** no sweep has run OK for 30 minutes
- **THEN** the next hourly watchdog run emails the operator once
- **AND** `/admin/incidents` shows the last sweep time in red

#### Scenario: Due jobs pile up
- **WHEN** a job has been due and unclaimed for 30 minutes
- **THEN** the watchdog emails the operator once for that outage, and once when it ends

### Requirement: No customer data in public
Anything an incident writes outside the database (issue, comment, commit, PR)
SHALL contain no tenant id, project name, repo name, URL, email or raw error
text.

#### Scenario: Issue body is redacted
- **WHEN** the #269 incident files its issue
- **THEN** the body contains none of the fixture tenant's id, project name, repo, site URL, or the owner's email
- **AND** it contains the incident id, the job kinds and the redacted signature

#### Scenario: Unknown error shape
- **WHEN** redaction cannot classify part of an error
- **THEN** the issue says only "details in incident `<id>`"

### Requirement: Diagnosis names the change
The on-call crew SHALL post one redacted diagnosis per incident, naming the
suspected merge from the window before the first failure, within its budget.

#### Scenario: #269's cause
- **WHEN** the #269 incident is diagnosed
- **THEN** the suspected change is one of the merges in `[first_seen − 24 h, first_seen]` that writes `deploy.production_url_seen_at`

#### Scenario: Diagnosis prose is redacted mechanically
- **WHEN** the crew's diagnosis quotes a tenant id and a site URL
- **THEN** the posted comment contains neither, or is only "Diagnosis ready in incident `<id>`"

#### Scenario: Budget cap
- **WHEN** diagnosis would exceed $2 for the incident
- **THEN** it stops, labels the issue `needs-human` and emails the operator

### Requirement: Fixes are tested drafts the operator merges
A platform fix SHALL be a draft PR with a test that fails on `main` and
passes on the branch. No platform PR SHALL be auto-merged, and changes to the
never-auto-approve paths SHALL always need operator approval.

#### Scenario: Fix without a regression test
- **WHEN** the engineer crew's patch adds no test that fails on `main`
- **THEN** no PR opens and the issue records why

#### Scenario: Safety rules are protected
- **WHEN** a fix touches `src/minions/agents/safety.py`
- **THEN** the PR is labelled `minions:needs-approval` and is never merged by an agent

### Requirement: The org learns from each incident
A fixed incident SHALL leave one `risk` lesson with its cause, fix and guard.
A resolved signature that recurs SHALL reopen its incident as a regression.

#### Scenario: Lesson on resolve
- **WHEN** the #269 fix merges and pr_sync succeeds for 24 h
- **THEN** the incident is `resolved/fixed`
- **AND** a lesson names the fix PR and the guard "values a SQL writer stores into a manifest round-trip through the model in a test"

#### Scenario: Regression
- **WHEN** the same signature fails 3 times after resolution
- **THEN** the same incident reopens with `regression = true` and `critical` severity
- **AND** the email names the earlier fix

#### Scenario: Recurrence with no fix
- **WHEN** an incident that resolved as `stopped_occurring` fires again
- **THEN** it reopens with `regression = true` and `high` severity
- **AND** the email says no fix was ever merged

### Requirement: Affected customers are told plainly
While an incident affects a tenant's project, that tenant's HQ SHALL show
what isn't working and since when. No tenant SHALL see another tenant's
impact or any incident internals.

#### Scenario: The affected tenant sees its note
- **WHEN** the #269 incident is open
- **THEN** tenant A's HQ shows "PR sync for <project> has been failing since 21:36. We're on it."
- **AND** another tenant's HQ shows nothing about it

#### Scenario: Fixed note
- **WHEN** the incident resolves
- **THEN** tenant A's HQ shows it as fixed for 24 hours, then removes it
