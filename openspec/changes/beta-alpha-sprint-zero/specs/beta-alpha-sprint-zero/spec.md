# Beta/Alpha as Sprint 0

## ADDED Requirements

### Requirement: Sprint 0 precedes regular sprints for enrolled projects
For a project whose `startup_mode` is `beta`, no normal sprint SHALL be
planned, and no cadence action (`weekly_planning`, `scrum`,
`goal_meeting`, `direction`) SHALL be authorized, until its
`StartupRecord` reaches phase `done`. Safety actions and merge
observation are not cadence actions and SHALL continue throughout
Sprint 0. A legacy project SHALL be unaffected and SHALL run exactly
as before this change.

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
Sprint 0 SHALL produce the discovery package as published, immutable
package revisions. Each revision SHALL be pinned to (tenant, project,
repo, generation, repo head SHA, package revision number, Beta attempt
id, publish timestamp), and each section SHALL record the source
revisions and digests it rests on as its evidence provenance. Every
section D1–D15 SHALL be present in every revision. A section that
cannot be verified SHALL read `unknown` with the reason; no section
SHALL be absent, and no section SHALL be filled in from anything but
evidence read for this project.

### Requirement: Published revisions are immutable and queryable
Once published, a package revision SHALL NOT change: no later charter
edit, knowledge refresh, dossier update or Beta attempt SHALL alter
it, and a new Beta attempt SHALL publish a new revision instead. An
approval, acceptance or verdict SHALL name the revision it was given
against, and a newer revision SHALL NOT change the basis of a decision
already recorded against an older one. Crew roles (product owner,
product engineer, manager, engineers) SHALL be able to query a pinned
revision with bounded, section-scoped reads that return the section's
value together with its evidence timestamp and `unknown` state. A
query SHALL name one tenant, one project and one revision; it SHALL
NOT return another tenant's or another project's sections, including
a project with the same name, and SHALL NOT be answered by stuffing a
whole repository into a prompt.

#### Scenario: A charter edit lands after publication
- **WHEN** the owner edits the charter after revision 1 is published
- **THEN** revision 1 still reads as published, and the edit appears
  only in a later revision

#### Scenario: Two projects share a name
- **WHEN** two tenants each have a project with the same name and a
  crew role queries one of them by its pin
- **THEN** only that project's sections are returned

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
Section D1 SHALL record two separate fields, each from recorded
evidence: the lifecycle class (greenfield or mature, from history,
releases, deployment traces) and the application type (web, API, MCP
server, mobile, library, CLI, or other, from entry points and
structure). Each field SHALL read `unknown` when its evidence is
ambiguous, and the two fields SHALL NOT be merged into one label.

#### Scenario: A young repo with a release history
- **WHEN** a repo is a month old but has tagged releases and a deploy
  workflow
- **THEN** the classification cites those traces, and if they conflict
  the type reads `unknown` with both cited

### Requirement: Maturity is scored on a defined rubric, separately from evidence confidence
Section D12 SHALL score each of six dimensions — architecture,
design, code, technology, functionality, nonfunctional — from 0 to 4
on the scale defined in design.md (0 absent, 1 ad hoc, 2 partial,
3 established, 4 measured), with the evidence for each score cited.
`unknown` (not assessable, reason named) and `n/a` (not applicable to
this application type, reason named) SHALL be distinct values and
SHALL NOT be recorded as 0. The maturity scores SHALL be presented
separately from the scorecard's verified/unknown evidence-confidence
rows; neither SHALL substitute for the other. The rubric evidence
SHALL come from the #720 and #721 briefs and the #753 facts, not from
a model's prior about similar projects.

#### Scenario: A dimension does not apply
- **WHEN** a library project has no deployment surface for the
  nonfunctional dimension to measure
- **THEN** the dimension reads `n/a` with the reason, not 0

#### Scenario: A dimension cannot be assessed
- **WHEN** the grant cannot read the code the code dimension rests on
- **THEN** the dimension reads `unknown` with the reason, not 0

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
disagreement SHALL record a contest in a contest overlay keyed by
(generation, package revision, section), stored separately from the
package; the package itself SHALL NOT be edited by Alpha, and each
contest entry SHALL carry both the published evidence and Alpha's
evidence. A contested section SHALL block phase `done` until a Beta
re-attempt publishes a revision that resolves it, or the block is
lifted under the acceptance or preauthorization requirements below.

#### Scenario: Beta's fact is wrong
- **WHEN** Beta recorded a required check that Alpha's fresh read
  shows does not exist
- **THEN** the section is contested, `done` is blocked, and the
  contest entry names both readings

#### Scenario: The owner accepts a contested section
- **WHEN** the owner records acceptance of the contested section on
  the charter surface, against the exact package revision
- **THEN** the block lifts and the acceptance is stored on the record

### Requirement: Acceptance of uncertainty grants nothing by itself
An owner's acceptance of a contested or unknown section SHALL record
acceptance of the uncertainty only. It SHALL NOT mark the section
verified, and SHALL NOT supply a permission, a budget, a cap change
or a consent the project does not already carry.

#### Scenario: Acceptance offered as a permission
- **WHEN** a section is unknown because a grant is missing and the
  owner accepts the section as-is
- **THEN** the block on that section lifts, the section still reads
  `unknown`, and the missing grant is still missing

### Requirement: Preauthorized direction unblocks only the noncritical
An owner who has chosen autonomous direction MAY record a scoped
preauthorization on the charter surface, naming the sections or close
reasons it covers, its reason and its expiry. While a preauthorization
is in force, a noncritical contested or unknown section SHALL NOT
block `done` after a bounded number of retries; Alpha SHALL record
that it continued under the preauthorization. A preauthorization SHALL
NOT lift a block from the critical set — an exact material conflict
between evidence readings, a missing grant or permission the work
requires, or work the project's recorded constraints prohibit — and
SHALL NOT supply a permission, budget or consent. An expired
preauthorization SHALL have no effect.

#### Scenario: A noncritical unknown under a preauthorization
- **WHEN** a section stays unknown after the bounded retries and a
  live preauthorization covers it
- **THEN** `done` is not blocked, and the record shows the
  continuation was under the preauthorization

#### Scenario: A critical conflict under a preauthorization
- **WHEN** Alpha's read contradicts Beta's on a fact the plan would
  merge against, and a live preauthorization exists
- **THEN** the block stands until the evidence resolves or the owner
  acts; the preauthorization is not cited as lifting it

### Requirement: Alpha's demonstration keeps its two classes apart
Alpha's delivery demonstration SHALL distinguish dry-run (nonbillable,
every effect stubbed) from authorized (a real PR under the existing
gates) in every receipt and display. A dry run SHALL never open a PR
or merge, and SHALL be recorded as proving capability only. The
authorized class SHALL check two authorities separately — scope
approval to open a PR, and merge authority to merge it — and SHALL
re-read the exact grant, consent and head in force at the moment of
each effect, not the values Beta observed. A project with scope
approval but no merge authority SHALL receive its PR, held unmerged
for the owner's own merge, recorded as delivered-unmerged; lack of
merge authority SHALL NOT by itself forbid the PR. Only a project
with neither authority SHALL have the authorized class reported
unavailable, and it SHALL never be simulated.

#### Scenario: A project without merge authority
- **WHEN** Alpha demonstrates delivery on a project that has scope
  approval but no recorded merge authority
- **THEN** the PR is opened through the existing gates, no merge is
  attempted, and the demonstration records delivered-unmerged

#### Scenario: A project with neither authority
- **WHEN** Alpha demonstrates delivery on a project with no scope
  approval and no merge authority
- **THEN** only the dry-run class runs, and the authorized class reads
  unavailable with the reason

#### Scenario: Consent changes between Beta and the demonstration
- **WHEN** merge authority recorded at Beta's read is revoked before
  Alpha's merge step
- **THEN** the merge does not happen; the PR is held for the owner
  and the recheck is recorded

#### Scenario: A dry run
- **WHEN** Alpha runs the dry-run demonstration
- **THEN** no PR is opened, nothing merges, and no model spend is
  billed

### Requirement: `proved` requires delivered proof
Alpha SHALL close `proved` only when at least one authorized-class
effect actually landed: a PR opened under scope approval, merged
where merge authority existed. A close whose demonstration was
dry-run only SHALL close `partial` with reason `capability_only`, and
SHALL follow the `partial` exit rule.

#### Scenario: A flawless dry run and nothing else
- **WHEN** Alpha's re-verification is clean and the demonstration ran
  only as a dry run
- **THEN** the disposition is `partial` with reason `capability_only`,
  never `proved`

### Requirement: Sprint 1 planning is the exit, and holds stay scoped
When Alpha closes `proved`, or `owner_held` / `partial` with the
owner's recorded acceptance, or `partial` whose reasons a live
preauthorization covers, Sprint 1 planning SHALL be triggered for the
project. The close and the trigger SHALL be one durable step: writing
phase `done` and queueing the trigger SHALL be atomic, or joined by a
retryable outbox row with a unique (generation, phase) key, so that a
crash between close, enqueue and restart neither strands the trigger
nor triggers Sprint 1 planning twice for one generation. The Sprint 1
plan SHALL be built from the pinned package revision the close was
recorded against. An unrelated owner hold SHALL NOT stop the trigger;
the hold continues to gate only the item it names.

#### Scenario: An unrelated hold exists at Alpha close
- **WHEN** Alpha closes `proved` while an owner hold on a different
  item is active
- **THEN** Sprint 1 planning is triggered, and the held item remains
  gated when planning reaches it

#### Scenario: Alpha closes blocked
- **WHEN** Alpha closes `blocked`
- **THEN** no Sprint 1 planning is triggered and the block reason is
  on the record

#### Scenario: A crash lands between close and trigger
- **WHEN** the process dies after the close commits and before the
  planning trigger is acknowledged, then restarts
- **THEN** exactly one Sprint 1 planning is triggered for the
  generation — not zero, not two

### Requirement: Pause and resume change nothing else
Pausing a Sprint 0 operation SHALL drive it to the stopped state the
existing `reopen()` accepts; an operation that is merely not running
SHALL NOT be presented as paused. A paused Sprint 0 SHALL resume as a
new attempt of the same operation. Resuming SHALL NOT change any cap,
grant, consent, cadence or enrollment state, and SHALL NOT be treated
as an approval of anything.

#### Scenario: The owner pauses and later resumes
- **WHEN** Sprint 0 is paused in Beta and resumed a day later
- **THEN** the same Beta operation reopens as a new attempt, with all
  settings exactly as they were

### Requirement: Committed outcomes are never rewritten
A committed Beta outcome (`verified` / `partial`) SHALL NOT be
rewritten or reopened. Correcting a Beta fact found wrong after commit
SHALL happen by a fresh Beta verification attempt that publishes a new
package revision for the same generation, carrying a typed
`supersedes` link to the revision it corrects; the superseded revision
and the committed outcome SHALL remain as published, and gating SHALL
read the latest revision. A closed Alpha handoff SHALL NOT be closed
again with a different disposition; resuming or accepting an
`owner_held` / `partial` / `blocked` Alpha SHALL happen by a separate
typed transition on the `StartupRecord` that references the close
receipt it follows, leaving the close receipt immutable. The
`sprint_zero_draft` step SHALL NOT be authorized under this model; a
draft created before this change SHALL be left as it stands and SHALL
migrate only under a separate approval.

#### Scenario: A committed Beta fact turns out wrong
- **WHEN** a required check Beta committed as existing is later shown
  not to exist
- **THEN** a new Beta attempt publishes a new revision superseding
  the old one; the old revision and outcome still read as published

#### Scenario: An owner-held Alpha is later accepted
- **WHEN** the owner accepts a package whose Alpha closed
  `owner_held`
- **THEN** a typed acceptance transition is appended referencing the
  close receipt; the receipt still shows `owner_held`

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
the owner's recorded act, per tenant. When the owner does enroll a
project, the enrollment act SHALL write the mode, open the
`StartupRecord` and enqueue the Beta operation in one idempotent act:
a retry SHALL return the existing record and SHALL NOT enqueue Beta
twice.

#### Scenario: The spec merges and code ships
- **WHEN** every implementation task has merged
- **THEN** enrollment is still off and every project is still legacy
  until the owner enrolls one

#### Scenario: An enrollment act is retried after a crash
- **WHEN** the enrollment write commits and the process dies before
  acknowledging, and the act is retried
- **THEN** the same record is returned and exactly one Beta operation
  is enqueued

### Requirement: Enrollment off is not a rollback
Turning enrollment off SHALL stop new enrollments only. A project
already enrolled SHALL remain enrolled — held and resumable — and no
outstanding order or approval SHALL be bypassed because the flag is
off. Removing a project from Sprint 0 (unenrollment) SHALL be a
separate recorded owner act, fenced to the current generation and
drained (no operation in flight, no hold silently dropped); it SHALL
NOT replay past effects and SHALL NOT dispatch the project as legacy
implicitly before the act completes.

#### Scenario: Enrollment is switched off mid-Sprint-0
- **WHEN** enrollment is turned off while a project is mid-Beta
- **THEN** no new project can enroll, the mid-Beta project stays
  enrolled and resumable, and its outstanding holds still gate it

### Requirement: Failures land on the existing typed outcomes
An empty repo, a collection failure, a revoked grant or a budget
refusal SHALL resolve to the typed outcomes and reopen triggers the
startup machinery already defines; a record SHALL reopen only where
`may_reopen()` allows it (a `blocked` / `failed` outcome with its
appropriate trigger). No failure SHALL be upgraded to a success
outcome, and no new failure state SHALL be invented for Sprint 0.

#### Scenario: The repo is empty
- **WHEN** Beta runs against an enrolled project whose repo has no
  readable content
- **THEN** Beta closes `blocked` with the reason on the record, and
  reopens only on a `may_reopen()` trigger such as new evidence or an
  owner retry
