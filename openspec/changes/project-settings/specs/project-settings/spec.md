# Project settings

## ADDED Requirements

### Requirement: Permissions are stored per project
Every project, the founder's included, SHALL have one settings record with a permissions
section. Every change SHALL be versioned with who, what, when and the before and after
values. A project with no settings record SHALL be treated as "Never merge without me".

#### Scenario: An edit is recorded
- **WHEN** the owner changes Merges from "Never merge without me" to "low-risk PRs"
- **THEN** the settings version increases and the change history shows who changed it, when, and both values

#### Scenario: Two edits at once
- **WHEN** two edits are made against the same version
- **THEN** the second is refused and asks the owner to reload

### Requirement: One check decides every crew action
Every crew merge and every sprint plan approval SHALL be decided by the one settings
check. The setting SHALL be the only difference between a crew merge and a handoff to the
owner. High-risk PRs SHALL always go to the owner. A refusal SHALL be recorded on the run,
naming the setting.

#### Scenario: Never merge without me
- **WHEN** a project's Merges setting is "Never merge without me" and a low-risk PR passes every gate
- **THEN** the crew does not merge it, and the owner is told it is ready with the reason

#### Scenario: Permissive setting
- **WHEN** a project's Merges setting is "low- and medium-risk PRs", consent is active, and a low-risk PR passes every gate
- **THEN** the crew merges it without the owner

#### Scenario: The founder's project
- **WHEN** a founder project with Merges "low- and medium-risk PRs" has a crew-approved high-risk PR with green CI
- **THEN** the crew does not merge it, and the owner is told why

#### Scenario: Consent expired
- **WHEN** consent on a project expired
- **THEN** merges go to the owner and the Settings section says "Renew: expired"

### Requirement: The owner sees and edits permissions in their own words
The project page SHALL show every permission in plain words and let the workspace owner
edit it. A change SHALL apply to the next action. When the platform-wide switch is off, the
page SHALL say so.

#### Scenario: The operator switch is off
- **WHEN** `MINIONS_AUTONOMY` is unset and a project allows crew merges
- **THEN** the page says autonomous merges are off across Minions and the crew does not merge

### Requirement: Migration keeps today's behaviour except high risk
The backfill SHALL be a dry run unless asked otherwise. It SHALL set tenant projects from
their autonomy consent. It SHALL set founder projects to "low- and medium-risk PRs", so their
high-risk PRs go to the owner.

#### Scenario: Dry run
- **WHEN** `minions settings backfill` runs without `--no-dry-run`
- **THEN** it prints the setting each project would get and writes nothing
