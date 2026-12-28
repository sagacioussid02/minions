# Startup lifecycle

## ADDED Requirements

### Requirement: One identity and one source of truth for startup state
New startup tables SHALL store tenant and project identity as `uuid`, build keys through one
function per language with equal output, and read any of their own values that have a column
from that column. This requirement covers the new startup tables only; existing decision rows
keep #725's behaviour.

#### Scenario: Tenant ID across tables
- **WHEN** the scheduler joins startup rows with decisions and close receipts
- **THEN** keys compare equal for the same tenant regardless of the column type each table uses

#### Scenario: Startup fields have one home
- **WHEN** a startup record's status or generation is read
- **THEN** it comes from its column, and no payload copy exists to disagree

### Requirement: Each enrolled project generation has one startup record
A newly enrolled project SHALL have one startup record per generation, created at project
creation, and onboarding completion SHALL queue exactly one Beta for that generation.

#### Scenario: Duplicate completion
- **WHEN** the owner submits onboarding completion twice while the scheduler runs
- **THEN** one Beta job exists for the generation and both requests return the same operation

#### Scenario: Long wizard
- **WHEN** the owner leaves the wizard open past the dossier backstop's grace period
- **THEN** no backstop analysis starts for the project before completion

#### Scenario: Add Project with a running sibling
- **WHEN** the owner adds a project while another project is in Sprint 4
- **THEN** only the new project enters Beta and the sibling's cadence is unchanged

### Requirement: Planning and scrum wait for the startup phases
Scheduler materialization, job handlers, direct planning and scrum calls, and the bootstrap
fallback SHALL all ask the one action-aware authorization, and an enrolled project SHALL run no ordinary planning or
scrum before Alpha completes.

#### Scenario: Scrum before discovery
- **WHEN** an enrolled project's Beta is still running at the scrum cadence
- **THEN** no scrum job is materialized for it and its scrum recurrence does not advance

#### Scenario: Legacy project
- **WHEN** a project onboarded before this change is marked legacy
- **THEN** its planning and scrum run exactly as before

#### Scenario: Missing startup row
- **WHEN** an enrolled project's startup row is missing, or its read fails
- **THEN** the gate waits with a visible reason and does not treat the project as legacy

#### Scenario: Superseded generation
- **WHEN** a project has a superseded generation and a current generation that is done
- **THEN** the gate allows ordinary work

### Requirement: One action-aware authorization holds at scheduling and execution
Every path that creates or executes work SHALL ask one authorization function with the
current project ID, generation, phase, operation and (for Alpha work) order receipt; only the
actions the matrix allows for that phase SHALL run, no job kind SHALL be exempt as a whole,
and safety observation SHALL always run.

#### Scenario: Alpha-owned work
- **WHEN** Alpha dispatches an order, reviews it and merges its PR under its order receipt
- **THEN** each step is allowed through the normal controls, while ordinary weekly planning for the same project stays held

#### Scenario: Wrong or missing generation
- **WHEN** a job for the project carries a superseded generation or none
- **THEN** it is held and has no side effect

#### Scenario: Ordinary approval during Alpha
- **WHEN** a decision approved through the ordinary flow reaches the executor while the project is in Alpha
- **THEN** it is held, not executed

#### Scenario: Fake consumer in real enrollment
- **WHEN** a fake Alpha consumer's close receipt appears for a project in real enrollment
- **THEN** it is rejected and the project stays in Alpha

#### Scenario: Initiative and an approved decision during Beta
- **WHEN** an initiative-enabled project with an already approved decision enters Beta
- **THEN** no initiative job is filed and the decision is not executed, while a sibling project's initiative and execution continue

#### Scenario: Sentry finds a problem during Beta
- **WHEN** the site sentry reports a failure on an enrolled project in Beta
- **THEN** the observation is recorded and shown, and any remediation it would start is held with a visible reason

### Requirement: Beta outcomes follow one transition table and resume durably
An enrolled project's Beta SHALL end in one of the recorded outcomes of the transition
table, a blocked or failed outcome SHALL name its reason and resume condition without
queuing ordinary planning, and resumption SHALL reopen the same operation with a new attempt.

#### Scenario: Empty repository
- **WHEN** the repository has no commits
- **THEN** a no-commit baseline is committed with one Alpha intent for a read-only direction discussion, and no bootstrap write happens

#### Scenario: Grant restored
- **WHEN** a project blocked on a revoked grant has its grant restored
- **THEN** the same startup operation resumes with a new attempt, keeping its receipts and budget state

#### Scenario: Budget raised
- **WHEN** a project blocked on budget gets more headroom
- **THEN** the same operation resumes and spends from the new headroom only

#### Scenario: Duplicate completion after release
- **WHEN** a second completion arrives for an operation that already committed its outcome
- **THEN** nothing is re-run and the existing outcome stands

#### Scenario: Grounding failure
- **WHEN** the verifier rejects the draft on the final attempt
- **THEN** the startup record reads `failed` with the reason, and no weekly planning job is queued

#### Scenario: Revoked grant on a public repository
- **WHEN** the installation no longer includes the repository, and the repository is public
- **THEN** the startup record reads `blocked` (grant), and no public clone is analyzed

### Requirement: One committed Alpha hand-off per generation
The Beta outcome, its baseline reference and the Alpha intent SHALL commit together, replays
SHALL never create a second Alpha, and enrollment SHALL stay disabled until an Alpha consumer
acknowledges the versioned hand-off.

#### Scenario: Concurrent triggers
- **WHEN** onboarding completion and reconciliation run at the same moment on real Postgres
- **THEN** one startup operation and one Beta exist, and a replay after Alpha completes changes nothing

#### Scenario: Acknowledgement is not completion
- **WHEN** the Alpha consumer acknowledges the hand-off and has not closed
- **THEN** the project stays in Alpha and ordinary work stays held

#### Scenario: Alpha closes partial
- **WHEN** Alpha closes with an owner-held or partial disposition
- **THEN** Sprint 0 may be drafted for the owner but nothing is dispatched

#### Scenario: No Alpha consumer
- **WHEN** enrollment is enabled while no Alpha handler is deployed
- **THEN** the hand-off is shown as blocked and no project is enrolled

#### Scenario: Crash after commit
- **WHEN** the worker stops after the outcome commits and before the Alpha job is inserted
- **THEN** the next scheduler pass enqueues the one Alpha from the recorded intent

#### Scenario: Stale result
- **WHEN** a worker whose lease expired delivers a result after a newer attempt claimed the record
- **THEN** the stale result is rejected and nothing is promoted or published

### Requirement: Publication and external effects are fenced
Dossier publication SHALL run only after the live attempt commits its outcome, and SHALL
recheck the exact repository grant and generation immediately before the GitHub write.

#### Scenario: Lease expires before publication
- **WHEN** a worker's lease expires after drafting and before opening the dossier PR
- **THEN** no PR is opened by that worker, and the live attempt's publication runs once

#### Scenario: Ambiguous GitHub response
- **WHEN** the PR-create call times out
- **THEN** the next attempt finds the existing branch or PR before creating another

#### Scenario: Transient token outage
- **WHEN** the installation token cannot be obtained for a short period
- **THEN** the analysis retries within its limits and resumes, and is not marked as a revoked grant

### Requirement: Citations verify against the pinned commit
A dossier citation SHALL verify only against the Git object at its stated commit.

#### Scenario: File only on disk
- **WHEN** a cited path exists in the checkout but not in the commit
- **THEN** the citation fails verification
