# Onboarding

## ADDED Requirements

### Requirement: Onboarding is resumable
Onboarding SHALL save each step's answers when the step is submitted. Returning to
onboarding SHALL open the furthest step reached with its saved answers filled in. Opening
an earlier step SHALL NOT move the furthest step back or discard later answers.

#### Scenario: Leave and return
- **WHEN** the owner submits the storage step, closes the tab, and returns
- **THEN** onboarding opens at the next step, and the storage step shows the saved choice when opened

#### Scenario: An onboarded owner adds a repo to the installation
- **WHEN** the GitHub App setup URL returns an owner whose onboarding is complete
- **THEN** the installation is recorded and the owner is sent to HQ, not back into onboarding

### Requirement: Storage is an explicit choice
Onboarding SHALL show where the project's data is stored as a choice, with Minions'
database pre-selected and described only by what is true. Bring-your-own storage SHALL be
shown as not available yet, without a date. The choice SHALL be stored per project and
shown in the project's Settings section.

#### Scenario: Default storage
- **WHEN** the owner continues past the storage step without changing anything
- **THEN** the project's settings record `minions_default` storage and no storage configuration is asked for

### Requirement: Permissions are set during onboarding
Onboarding SHALL ask, per project, who merges pull requests and whether sprint plans need
the owner's approval, using the Settings section's choices and wording. "Never merge
without me" SHALL be pre-selected. The answer SHALL be saved to the project's settings when
the step is submitted.

#### Scenario: Never merge without me
- **WHEN** the owner keeps "Never merge without me" at onboarding
- **THEN** no crew merge happens on that project afterwards without the owner's approval

#### Scenario: Crew merges chosen at onboarding
- **WHEN** the owner chooses "The crew merges low-risk PRs"
- **THEN** the setting is saved with consent active for 30 days, exactly as if chosen in Settings

### Requirement: Completing onboarding starts the analysis
Completing onboarding SHALL queue one onboarding analysis per new project. It SHALL NOT
queue sprint planning directly. A project whose analysis could not be queued SHALL be
picked up by the scheduler.

#### Scenario: Two projects onboarded
- **WHEN** the owner completes onboarding with two new projects
- **THEN** exactly two analysis jobs are queued, one per project, and no planning job is queued by onboarding itself
