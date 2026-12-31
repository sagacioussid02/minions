# Dossier

## ADDED Requirements

### Requirement: The dossier is written at onboarding
Every onboarded project SHALL get an onboarding analysis that reads the repo and writes a
dossier covering purpose and context, functional areas, non-functional posture, build,
deploy and infrastructure, and branching and working agreements. The analysis SHALL be
recorded as a run. A failed analysis SHALL NOT stop the project's planning.

#### Scenario: Analysis succeeds
- **WHEN** a project completes onboarding
- **THEN** its dossier is stored with every required section, and the direction session and first planning are queued

#### Scenario: Analysis keeps failing
- **WHEN** the analysis fails for machinery reasons three times
- **THEN** the run is failed with the step and evidence, and planning is still queued

### Requirement: Every claim cites its evidence
Every claim in the dossier SHALL cite a file and lines, a branch protection rule, a commit
pattern, or the owner's onboarding answers. Claims drawn from a pattern SHALL be labelled
inferred. A claim whose citation does not check out SHALL fail verification.

#### Scenario: A branching claim with nothing behind it
- **WHEN** the draft says production deploys from `release` and no workflow, config or merge pattern shows it
- **THEN** verification fails and the claim is not published

### Requirement: Working agreements are recorded
The dossier SHALL list the project's working agreements, each stated or inferred, each
with its evidence.

#### Scenario: Deploys from a feature branch
- **WHEN** the deploy workflow runs on pushes to `release` and recent merges go from `main` into `release`
- **THEN** the dossier states that production deploys from `release` (citing the workflow) and infers that changes reach it by merging `main` (citing the merges)

### Requirement: The dossier PR merges only with the owner's approval
A verified dossier SHALL open one pull request at once. The crew SHALL ask the owner before
merging it and SHALL merge it only after approval, only if its head is the approved one and
it changes only the dossier file. A declined dossier SHALL be kept in Minions and used by
the crew.

#### Scenario: Owner approves
- **WHEN** the owner approves the dossier merge and the PR is unchanged
- **THEN** the PR merges and the dossier is marked merged

#### Scenario: Owner declines
- **WHEN** the owner declines
- **THEN** the PR is closed, the dossier is marked kept, and the next planning reads it

#### Scenario: Someone pushed to the PR
- **WHEN** the PR's head changed after the owner was asked
- **THEN** nothing merges, and the owner is asked again about the new head

#### Scenario: Only one dossier PR
- **WHEN** a refresh runs while a dossier PR is open
- **THEN** the same PR is updated and no second dossier PR is opened
