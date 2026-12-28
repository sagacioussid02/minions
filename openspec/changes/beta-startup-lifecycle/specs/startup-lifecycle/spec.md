# Startup lifecycle

## ADDED Requirements

### Requirement: One identity and one source of truth for startup state
New startup tables SHALL store tenant and project identity as `uuid`, build keys through one
function per language with equal output, and read any value that has a column from that
column.

#### Scenario: Tenant ID across tables
- **WHEN** the scheduler joins startup rows with decisions and close receipts
- **THEN** keys compare equal for the same tenant regardless of the column type each table uses

#### Scenario: Console approval time
- **WHEN** the owner approves a sprint in the console
- **THEN** the Python store reads the same approval time the console wrote, and the sprint window starts there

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
fallback SHALL all read one gate, and an enrolled project SHALL run no ordinary planning or
scrum before Alpha completes.

#### Scenario: Scrum before discovery
- **WHEN** an enrolled project's Beta is still running at the scrum cadence
- **THEN** no scrum job is materialized for it and its scrum recurrence does not advance

#### Scenario: Legacy project
- **WHEN** a project onboarded before this change has no startup record
- **THEN** its planning and scrum run exactly as before

### Requirement: Beta failure never falls through to planning
An enrolled project's Beta SHALL end in a recorded outcome, and a blocked or failed outcome
SHALL name its reason and resume condition without queuing ordinary planning.

#### Scenario: Grounding failure
- **WHEN** the verifier rejects the draft on the final attempt
- **THEN** the startup record reads `failed` with the reason, and no weekly planning job is queued

#### Scenario: Revoked grant on a public repository
- **WHEN** the installation token cannot be obtained and the repository is public
- **THEN** the startup record reads `blocked` (grant), and no public clone is analyzed

### Requirement: Exactly one Alpha hand-off per generation
The Beta outcome, its baseline reference and the Alpha intent SHALL commit together, and
replays SHALL never create a second Alpha.

#### Scenario: Crash after commit
- **WHEN** the worker stops after the outcome commits and before the Alpha job is inserted
- **THEN** the next scheduler pass enqueues the one Alpha from the recorded intent

#### Scenario: Stale result
- **WHEN** a worker whose lease expired delivers a result after a newer attempt claimed the record
- **THEN** the stale result is rejected and nothing is promoted or published

### Requirement: Citations verify against the pinned commit
A dossier citation SHALL verify only against the Git object at its stated commit.

#### Scenario: File only on disk
- **WHEN** a cited path exists in the checkout but not in the commit
- **THEN** the citation fails verification
