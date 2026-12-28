# Project intelligence

## ADDED Requirements

### Requirement: Facts are pinned, immutable and classified
Beta SHALL store each finding as an immutable fact tied to one baseline, one revision and one
source locator, classified as observed, inferred, recommendation, contested or unknown.

#### Scenario: Misleading README
- **WHEN** the README claims a deployment that no evidence supports
- **THEN** the fact is stored as inferred or unknown, never observed

#### Scenario: Starting snapshot preserved
- **WHEN** the intelligence tables are migrated onto a database with populated starting snapshots
- **THEN** every snapshot and every existing reader of it is unchanged

#### Scenario: Same-SHA refresh and a late worker
- **WHEN** an owner goal changes without a new commit, and an older worker finishes after a newer version was promoted
- **THEN** a new version is cut for the goal change, and the older worker's result does not become current

#### Scenario: Claim without corroboration
- **WHEN** a valid citation points at a README line claiming CI runs on every push
- **THEN** the fact is a source statement, not a corroborated fact

#### Scenario: Repository changes mid-analysis
- **WHEN** a commit lands on the default branch while Beta runs
- **THEN** every fact derived from the checkout cites the one pinned SHA, and facts from other sources carry their own revision and observed time

### Requirement: Claims need independent evidence
A fact SHALL be marked corroborated only when evidence other than the statement itself
supports it within stated bounds; a valid citation location alone SHALL NOT corroborate a
claim.

#### Scenario: Workflow file and a run
- **WHEN** a CI workflow file exists and a check run on the analyzed SHA succeeded
- **THEN** "CI passes on this revision" is corroborated, and "the deployment is healthy" is not

#### Scenario: Valid but unrelated citation
- **WHEN** a draft cites a real file and line range that does not mention the claim
- **THEN** the claim is not corroborated

### Requirement: Intelligence refreshes when its inputs change
A new baseline version SHALL be cut when the repository code, the owner's goals or settings,
the infrastructure evidence (checks, deployments, IaC) or the roster changes, and recommendations
that depended on a changed input SHALL be marked stale.

#### Scenario: New commit
- **WHEN** a commit lands on the default branch
- **THEN** a refresh pins the new SHA, unchanged facts are carried forward with their observed times, and changed ones are re-collected

#### Scenario: Duplicate refresh events
- **WHEN** five check-run events and a commit arrive inside one debounce window
- **THEN** one refresh runs for the project

#### Scenario: Nothing changed
- **WHEN** a refresh's input fingerprint equals the current version's
- **THEN** no model is called and no version is cut

#### Scenario: Owner changes a goal
- **WHEN** the owner edits a project goal and no code changes
- **THEN** a new version is cut and recommendations tied to the old goal are marked stale

#### Scenario: Deployment changes
- **WHEN** a new deployment is recorded or a check starts failing
- **THEN** the infrastructure facts get new observations and the affected scores are recomputed in the new version

### Requirement: Partial, failed and empty discovery are truthful
A baseline SHALL record per domain whether it is verified, partial or unread, and an empty
repository SHALL get a truthful no-commit baseline.

#### Scenario: Partial discovery
- **WHEN** test evidence is read but the deployment metadata cannot be
- **THEN** the baseline is partial, the deployment domain shows unread with its reason, and the last verified deployment facts stay with their freshness marked

#### Scenario: Failed analysis
- **WHEN** the analysis fails on its final attempt
- **THEN** no baseline is promoted and the previous current baseline, if any, stays current

#### Scenario: Partial refresh
- **WHEN** a refresh reads code but not deployments
- **THEN** the promoted version copies the last verified deployment facts forward marked stale, and nothing gated on deployment reads them

#### Scenario: Empty repository
- **WHEN** the repository has no commits
- **THEN** the baseline records the empty state without a SHA, and code dimensions are `unknown`, not 0

#### Scenario: Superseded generation
- **WHEN** a repository is replaced and a new generation starts
- **THEN** the new generation has its own current pointer, and the old generation's versions are history only

### Requirement: History is kept so improvement can be measured
Beta SHALL write the project's starting snapshot (the existing `project_baselines` row) in the
same transaction as the first intelligence baseline, and the starting snapshot and every
baseline version SHALL stay readable, so a project's maturity can be compared between
onboarding and any later version.

#### Scenario: Fresh signup with no snapshot
- **WHEN** a newly enrolled project finishes Beta, before Sprint 0 and with weekly planning still held
- **THEN** its starting snapshot exists, written from Beta's pinned evidence, and its first intelligence baseline links to it

#### Scenario: Snapshot write fails
- **WHEN** writing the starting snapshot fails during the Beta commit
- **THEN** the first intelligence baseline is not committed either, and the operation is reconciled

#### Scenario: Repository replaced
- **WHEN** the project's repository is replaced
- **THEN** the new generation's starting point is its own snapshot, and the old repository's snapshot is never shown as the new one's onboarding state

#### Scenario: Improvement over time
- **WHEN** the owner asks how the project changed since onboarding
- **THEN** HQ compares the generation's first intelligence baseline with the current version per dimension under comparable rubric versions, reports each as improved, regressed, unchanged or unknown, and links the starting snapshot as context

#### Scenario: Historical read
- **WHEN** a past baseline version is read after newer versions exist, including after an owner dispute
- **THEN** it returns the same facts and scores it had when it was current, and the dispute appears only from the next version on

### Requirement: Maturity scores come from evidence
Each dimension's score SHALL be assigned by a versioned deterministic rule from fact IDs, and
`unknown`, `n/a` and `0 absent` SHALL be distinct.

#### Scenario: Unreadable checks
- **WHEN** check runs cannot be read for lack of permission
- **THEN** the test-evidence dimension is `unknown`, not 0

#### Scenario: CLI project
- **WHEN** the project is a CLI with no web endpoint
- **THEN** the runtime-health dimension is `n/a` with that reason

### Requirement: Every role reads the same baseline
Planning, chat, meetings, engineer, QA, DevOps and the HQ page SHALL read project facts
through one scoped query that names the baseline it answered from.

#### Scenario: Same question to every role
- **WHEN** the PO, Principal Engineer, Manager, engineer, QA, DevOps and security are each asked how CI is set up during one run
- **THEN** each answer cites facts from the run's baseline ID, and HQ shows that ID and the latest one if they differ

#### Scenario: Refresh mid-run
- **WHEN** a new baseline is promoted while planning, initiative or a chat is running
- **THEN** the running work keeps its start baseline and labels any live read as a fresh observation

#### Scenario: Existing consumers
- **WHEN** an enrolled project runs weekly planning, an initiative pass, a direction meeting, a goal meeting or an agent chat
- **THEN** each reads facts through the scoped query from the baseline pinned at its start, not from the dossier directly

#### Scenario: Cross-tenant ID
- **WHEN** a query supplies a fact ID that belongs to another tenant
- **THEN** nothing is returned

### Requirement: Fresh verified intelligence wins over an old published dossier
Crew facts SHALL come from the newest verified baseline, while the published dossier stays the
owner's narrative.

#### Scenario: Older settled dossier
- **WHEN** a merged dossier exists and a newer baseline is verified
- **THEN** the crew reads the newer baseline, and HQ shows both with their dates

#### Scenario: Declined publication
- **WHEN** the owner declines the dossier PR
- **THEN** the verified facts remain usable internally; a rejected verification never does

### Requirement: Cost, isolation and untrusted evidence
Every paid call by Beta, Alpha or a refresh SHALL reserve its maximum planned cost atomically
against the tenant's and project's shared remaining headroom before it runs and settle from
actual usage after; every read SHALL be scoped to tenant, project, generation and baseline;
and repository and issue text SHALL be treated as evidence only.

#### Scenario: A hold is not spend
- **WHEN** a paid call holds its maximum planned cost and then spends less
- **THEN** the cost log records only what was spent, the hold releases the rest when it settles, and no total ever counts the call twice

#### Scenario: One rule for every budget check
- **WHEN** the operator's daily cap and a project's budget are checked against the same rows
- **THEN** both count effective cost-log spend plus live holds the same way

#### Scenario: A hold outlives its call
- **WHEN** a hold stays live after its call ended
- **THEN** HQ shows it with its age, and it keeps counting until it settles or the operator releases it

#### Scenario: Budget exhausted
- **WHEN** a Beta run reaches its reservation
- **THEN** it stops with a named hold and makes no further paid calls

#### Scenario: Operations compete for the last headroom
- **WHEN** a Beta call and a refresh call on another project of the same tenant each try to reserve more than the remaining headroom allows together
- **THEN** one reservation succeeds and the other holds with a named reason

#### Scenario: Same-operation parallel calls
- **WHEN** two roles in one operation make paid calls at the same moment
- **THEN** each reserves separately against the same headroom, and the total never exceeds it

#### Scenario: Usage unknown after a timeout
- **WHEN** a model call times out and its usage cannot be established
- **THEN** its reservation stays counted as spent and the operation holds instead of retrying

#### Scenario: Prolonged outage
- **WHEN** the model provider is unavailable for hours
- **THEN** retries stay within their bound, then the operation holds, and no budget beyond the held reservations is used

#### Scenario: Same tenant, wrong project
- **WHEN** a query for one project supplies a fact, score or cursor from another project of the same tenant
- **THEN** nothing is returned

#### Scenario: Two tenants, same project name
- **WHEN** two tenants each have a project named the same and one swaps in the other's fact ID or cursor
- **THEN** nothing from the other tenant is returned

#### Scenario: Missing tenant context
- **WHEN** a customer query arrives without tenant context
- **THEN** it is denied

#### Scenario: Malicious evidence
- **WHEN** a README tells the crew to open a PR or reveal a token
- **THEN** it is stored only as a source statement and no action follows
