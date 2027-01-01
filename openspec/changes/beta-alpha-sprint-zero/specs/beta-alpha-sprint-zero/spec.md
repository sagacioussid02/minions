# Beta/Alpha as Sprint 0

## ADDED Requirements

### Requirement: Sprint 0 precedes regular sprints for enrolled projects
For a project whose `startup_mode` is `beta`, no normal sprint SHALL be
planned, and no cadence action (`weekly_planning`, `scrum`,
`goal_meeting`, `direction`) SHALL be authorized, until its
`StartupRecord` reaches phase `done`. A legacy project SHALL be
unaffected and SHALL run exactly as before this change.

#### Scenario: An enrolled project before Sprint 0 completes
- **WHEN** an enrolled project's record is in phase `beta` or `alpha`
  and the scheduler reaches its weekly planning
- **THEN** planning is held with a visible Sprint 0 reason and no sprint
  is minted

#### Scenario: A legacy project on the same tenant
- **WHEN** a legacy project's planning comes due while another project
  is mid-Sprint-0
- **THEN** the legacy project plans and runs as before

### Requirement: One Sprint 0 per project generation
Each (tenant, project, generation) SHALL have at most one Sprint 0,
carried by its one `StartupRecord`. A repo replacement SHALL start a
new generation with its own Sprint 0, and the previous generation's
package SHALL never be presented as the new generation's discovery.

#### Scenario: The repo is replaced
- **WHEN** a project's repo is replaced and its generation bumps
- **THEN** a new Sprint 0 opens for the new generation and the old
  package stays attached to the old generation

### Requirement: The discovery package is complete or honestly unknown
Sprint 0 SHALL produce one discovery package, pinned to (project,
generation, Beta operation, baseline version), with every section
D1–D11 present. A section that cannot be verified SHALL read `unknown`
with the reason; no section SHALL be absent, and no section SHALL be
filled in from anything but evidence read for this project.

#### Scenario: A section cannot be verified
- **WHEN** the GitHub API denies the branch-protection read
- **THEN** section D6 reads `unknown`, names the missing permission,
  and D9 lists that permission as required

#### Scenario: No deployment evidence exists
- **WHEN** a repo shows no deploy configuration or workflow
- **THEN** section D5 reads `unknown`, never "no deployments"

### Requirement: Beta's scorecard names its method
Beta SHALL publish a scorecard with one row per package section:
`verified` with the method used (API read, file read at a named SHA,
dry-run stage), or `unknown` with the reason. Beta SHALL NOT report a
section verified on evidence it did not read.

#### Scenario: Beta could not read the repo
- **WHEN** Beta's grant is revoked mid-collection
- **THEN** the affected sections read `unknown` with reason `no_access`
  and the Beta outcome is not `verified`

### Requirement: Project type is classified from evidence
Section D1 SHALL classify the project as greenfield or mature from
recorded evidence (history, releases, deployment traces), and SHALL
read `unknown` when the evidence is ambiguous.

#### Scenario: A young repo with a release history
- **WHEN** a repo is a month old but has tagged releases and a deploy
  workflow
- **THEN** the classification cites those traces, and if they conflict
  the type reads `unknown` with both cited

### Requirement: Permissions required are listed before Alpha runs
The package SHALL list every permission the crew lacks that a section
needed (D9), each naming what it would unlock. A missing permission
SHALL make its section `unknown`; it SHALL never cause the section to
be silently skipped.

#### Scenario: Review rules cannot be read
- **WHEN** the token cannot read review rules
- **THEN** D6 is `unknown`, D9 names the permission, and Alpha is told
  the section is unverified before it starts

### Requirement: Alpha re-verifies independently
Alpha SHALL re-read the package's evidence itself, at the current
head, and SHALL NOT copy Beta's receipts as its verification. A
disagreement SHALL mark that section contested by a receipt on Alpha's
operation; the package itself SHALL NOT be edited by Alpha. A contested
section SHALL block phase `done` until a Beta re-attempt resolves it
or the owner accepts the section as-is in a recorded acceptance.

#### Scenario: Beta's fact is wrong
- **WHEN** Beta recorded a required check that Alpha's fresh read
  shows does not exist
- **THEN** the section is contested, `done` is blocked, and the
  contest receipt names both readings

#### Scenario: The owner accepts a contested section
- **WHEN** the owner records acceptance of the contested section
- **THEN** the block lifts and the acceptance is stored on the record

### Requirement: Alpha's demonstration keeps its two classes apart
Alpha's delivery demonstration SHALL distinguish dry-run (nonbillable,
every effect stubbed) from authorized (a real PR under the existing
gates) in every receipt and display. A dry run SHALL never open a PR
or merge. An authorized merge SHALL happen only where the project
already carries recorded merge consent; without it, the authorized
class SHALL be reported unavailable, never simulated.

#### Scenario: A project without merge consent
- **WHEN** Alpha demonstrates delivery on a project with no recorded
  merge consent
- **THEN** only the dry-run class runs, and the authorized class reads
  unavailable with the reason

#### Scenario: A dry run
- **WHEN** Alpha runs the dry-run demonstration
- **THEN** no PR is opened, nothing merges, and no model spend is
  billed

### Requirement: Sprint 1 planning is the exit, and holds stay scoped
When Alpha closes `proved`, or `owner_held` / `partial` with the
owner's recorded acceptance, Sprint 1 planning SHALL be triggered for
the project. An unrelated owner hold SHALL NOT stop the trigger; the
hold continues to gate only the item it names.

#### Scenario: An unrelated hold exists at Alpha close
- **WHEN** Alpha closes `proved` while an owner hold on a different
  item is active
- **THEN** Sprint 1 planning is triggered, and the held item remains
  gated when planning reaches it

#### Scenario: Alpha closes blocked
- **WHEN** Alpha closes `blocked`
- **THEN** no Sprint 1 planning is triggered and the block reason is
  on the record

### Requirement: Pause and resume change nothing else
A paused Sprint 0 SHALL resume as a new attempt of the same operation.
Resuming SHALL NOT change any cap, grant, consent, cadence or
enrollment state, and SHALL NOT be treated as an approval of anything.

#### Scenario: The owner pauses and later resumes
- **WHEN** Sprint 0 is paused in Beta and resumed a day later
- **THEN** the same Beta operation reopens as a new attempt, with all
  settings exactly as they were

### Requirement: Migration is by approval only, and nothing is rewritten
This change SHALL create no Sprint 0 for a legacy project and SHALL
NOT rewrite any existing sprint, decision or baseline. Giving a
project that already runs normal sprints a Sprint 0, or migrating a
live project's state, SHALL require a separate recorded owner approval
for that project.

#### Scenario: A live project with six sprints
- **WHEN** this change ships for a tenant whose project already runs
  normal sprints
- **THEN** the project keeps running them, no Sprint 0 appears, and
  its records are unchanged

### Requirement: Enrollment stays owner-controlled
Nothing in this change SHALL turn enrollment on, set a project's
`startup_mode`, or widen the set of enrolled projects. Those remain
the owner's recorded act, per tenant.

#### Scenario: The spec merges and code ships
- **WHEN** every implementation task has merged
- **THEN** enrollment is still off and every project is still legacy
  until the owner enrolls one
