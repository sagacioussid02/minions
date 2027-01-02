## ADDED Requirements

### Requirement: One shared project picture
Every crew role that acts on a project SHALL read the same project picture: the default branch's head and check results, the open PRs with their files and check results, recent failure signatures from every source, the last crew merge, what is waiting on the owner, and open concerns.

#### Scenario: Two PRs see main's failure
- **WHEN** the default head fails a check and a PR fails the same check
- **THEN** the PR's reviewers and its fix loop receive a picture that shows the default head failing that check

#### Scenario: Signatures are stable
- **WHEN** the same failure recurs with different timings, ids or line numbers
- **THEN** it keys the same signature, and two different failing tests key different signatures

### Requirement: Detect by shape, not by category
The system SHALL detect problems with a fixed set of shape detectors (no progress, same failure, correlated failure, said vs did, unconsumed owner input, churn) over the picture, with no LLM, so that a new kind of failure is covered without a new rule.

#### Scenario: No progress
- **WHEN** approved work exists and no crew PR has merged on the project for 72 hours
- **THEN** a `no_progress` concern opens for the project

#### Scenario: A new tenant never ships
- **WHEN** a tenant project has no crew PR 48 hours after onboarding
- **THEN** a `no_progress` concern opens

#### Scenario: Correlated failure points at main
- **WHEN** two open PRs share a failing signature, or a PR fails the same way the default head does
- **THEN** one `correlated_failure` concern opens for the project, not one per PR

#### Scenario: Claim disagrees with the artifact
- **WHEN** a PR body claims a file or workflow the diff does not contain
- **THEN** a `said_vs_did` concern opens

#### Scenario: Owner input not acted on
- **WHEN** an owner answer or approval has no later record acting on it within its window
- **THEN** an `unconsumed_owner_input` concern opens, quoting the answer

#### Scenario: Churn
- **WHEN** the same question is asked and withdrawn three times in 24 hours, or two open crew PRs from one decision touch overlapping files
- **THEN** a `churn` concern opens

#### Scenario: Healthy project stays quiet
- **WHEN** a project merges steadily and a failure passes on its single retry
- **THEN** no concern opens

### Requirement: One concern per cause
The system SHALL keep at most one open concern per project, detector and signature, update it on recurrence, and reopen a cleared concern as a regression when it recurs.

#### Scenario: Recurrence updates
- **WHEN** a concern's signature recurs while it is open
- **THEN** its count and last-seen time update and no second concern opens

### Requirement: The team stops repeating a failure
While a concern is open, the per-item loops it covers (fix rounds, engineer retries, re-asks, replans) SHALL pause and record the concern that paused them, and SHALL resume when the concern clears or is declined.

#### Scenario: Fix loops pause under a main problem
- **WHEN** a `correlated_failure` concern is open for two PRs
- **THEN** neither PR's fix loop dispatches another round until the concern clears

### Requirement: Rules classify authority, not the model
Team triage SHALL propose a cause and a step, and the step's authority (within bounds or needs the owner) SHALL be computed by the existing permission rules, never-classes and risk floor, never by the model.

#### Scenario: A model claims authority
- **WHEN** triage output marks a step within bounds but the permission rules require the owner
- **THEN** the step becomes an offer and is not executed

#### Scenario: Platform cause
- **WHEN** triage finds the cause in the platform rather than the project
- **THEN** the concern hands off to an incident and the crew does not change the platform

### Requirement: One ready offer when the owner must decide
A step that needs the owner SHALL reach him as one offer per concern, with the cause in one line, the step already prepared, typed options, and what a yes sets off. An offer without a cause or a prepared step SHALL NOT be sent. The owner's answer SHALL bind to the exact prepared step and be consumed.

#### Scenario: Offer with the work prepared
- **WHEN** the step is "add CI to a project that has none"
- **THEN** the offer links a prepared draft PR and asks a typed yes or no

#### Scenario: Escalation without a diagnosis
- **WHEN** an escalation would ask the owner to read review comments himself
- **THEN** it is rejected and the concern returns to triage

#### Scenario: A declined offer stays quiet
- **WHEN** the owner declines an offer
- **THEN** the concern records the answer and no new offer is sent until its facts change

### Requirement: Fix on the go through the normal gates
A within-bounds step SHALL run as ordinary crew work (work-queue issue, preflight, review, merge gate) and SHALL NOT merge past any gate. A repair that fails its own gate SHALL re-enter triage once and then become an offer.

#### Scenario: Repair through the gate
- **WHEN** triage files a within-bounds repair for main
- **THEN** it opens as a PR that passes preflight, review and the merge gate like any crew PR

### Requirement: Learn from a cleared concern
When a concern clears, the system SHALL write a lesson with its cause, the fix and the signal that caught it.

#### Scenario: Lesson recorded
- **WHEN** a concern clears after its repair merges
- **THEN** a lesson is written and the next planning and review runs for the project receive it
