# Project direction

## ADDED Requirements

### Requirement: The baseline is a recorded fact
Each project SHALL have one baseline: the repo facts (languages, package
files, tests, README, CI, stage, open issues) at the point minions started.
It SHALL be written from the first repo profile, never by a model, and never
rewritten. A baseline rebuilt from an older proposal SHALL say so.

#### Scenario: New project
- **WHEN** the first planning run builds a profile for a project with no baseline
- **THEN** a baseline is stored with source `onboarding`

#### Scenario: Existing project
- **WHEN** the backfill runs for a project that already has sprint proposals
- **THEN** the baseline comes from the repo's file tree at the last commit before the first proposal, with source `reconstructed`
- **AND** the card says "Reconstructed from the repo before the first sprint proposal"

#### Scenario: Unknown fact
- **WHEN** the old profile has no `has_readme`
- **THEN** the baseline stores it as unknown and the card says nothing about a README

### Requirement: Only merged work counts as a change
The functional and non-functional points SHALL be written only from PRs the
crew opened that are recorded merged. Plans, proposals and transcripts SHALL
NOT be input. Every point SHALL cite at least one PR from the input; a point
that does not SHALL be dropped.

#### Scenario: Proposal not merged
- **WHEN** a sprint is approved but none of its PRs has merged
- **THEN** its work appears under "In progress", not under the changes

#### Scenario: Point cites an unknown PR
- **WHEN** the model returns a point citing a PR number not in its input
- **THEN** the point is dropped

#### Scenario: Nothing merged
- **WHEN** a project has no merged crew PR
- **THEN** the card says nothing has merged yet and what is waiting

### Requirement: Points rest on the diff, not on what a PR says about itself
The summary writer SHALL NOT read PR bodies. Each point SHALL carry an area
(behaviour, tests, CI, docs, dependencies, security, config) that the cited
PRs' changed paths back; a point whose area no cited PR's paths back SHALL be
dropped. A point SHALL NOT claim a status or outcome (passing, green,
faster, coverage figures). A file path a point names SHALL be among the
cited PRs' changed paths.

#### Scenario: Body claims CI is green
- **WHEN** a merged PR's body says "CI green" and it changed no workflow file
- **THEN** the writer never sees the body, and a point saying CI was added or fixed, citing only that PR, is dropped

#### Scenario: Status word
- **WHEN** the model writes "All tests now pass (#12)"
- **THEN** the point is dropped

#### Scenario: Fallback labels from paths
- **WHEN** the fallback writes a point for a PR that changed only test files
- **THEN** the point is labelled as a tests change, whatever its title says

### Requirement: The summary is brief
The card SHALL show at most 3 baseline points, 5 functional points, 5
non-functional points, 2 in-progress points and one numbers line. Each
change point SHALL expand to the PRs behind it.

#### Scenario: Many merges
- **WHEN** a project has 40 merged PRs
- **THEN** the card still shows at most 5 functional and 5 non-functional points

### Requirement: The summary is written after merges, not on view
A summary SHALL be regenerated only after a merge newer than the one it
covers, at most once per project every 6 hours. When the model cannot run,
a deterministic fallback SHALL write the points, labelled by each PR's
changed-path classes and quoting its title. A summary older than the newest merge SHALL be shown as updating.

#### Scenario: Burst of merges
- **WHEN** five PRs merge within an hour
- **THEN** one summary job runs for that project

#### Scenario: Budget exhausted
- **WHEN** the summary job cannot spend
- **THEN** the fallback writes the points and the job succeeds

### Requirement: A question says who is asking
Every question shown to the owner SHALL say who asked. A question whose
`asker_role` is a crew role SHALL show the member's name when the roster has
one, the role, and the team. Any other question SHALL show "Raised by the
system" and the process. A system question SHALL NOT be shown as a person.

#### Scenario: Crew member
- **WHEN** the Product Owner named Maya asks a question
- **THEN** it reads "Maya · Product Owner, Project team asks"

#### Scenario: System process
- **WHEN** the PR review loop raises a question
- **THEN** it reads "Raised by the system · PR review"

#### Scenario: Why and default
- **WHEN** a question carries `why` and `default_answer`
- **THEN** both are shown under it, and the default is what the crew assumes if it is not answered by its deadline

### Requirement: The direction covers 10 sprints, without dates
A direction SHALL hold a vision of at most 3 sentences, 2 to 4 goals each
with a check, 3 milestones covering the next 10 sprints, concrete items for
the first 2 sprints, and the assumptions it rests on. It SHALL name sprints
by number and SHALL NOT carry dates or completion estimates, whatever the
project's sprint length.

#### Scenario: Hourly sprints
- **WHEN** a project's planning cadence is 6 hours
- **THEN** the direction still covers 10 sprints and shows no dates

### Requirement: The crew drafts, asks, revises, and the owner approves
A direction session SHALL draft with the Product Owner, the CTO and the
Engineering Manager, ask the owner at most 5 questions, revise with the
answers, and submit the result as a `roadmap` decision. Each unanswered
question's default SHALL become a stated assumption. The draft's claims about
the repo SHALL pass the same grounding checks as sprint planning.

#### Scenario: Owner answers some questions
- **WHEN** the owner answers 2 of 4 questions and the last deadline passes
- **THEN** the revision uses the 2 answers and lists the 2 defaults as assumptions

#### Scenario: False repo claim
- **WHEN** the draft says the repo has no tests and the profile shows tests
- **THEN** the draft gets one corrective retry, and the claim is dropped if it persists

### Requirement: Nothing waits on the direction
Sprint planning SHALL NOT wait for a direction or its approval. An
unapproved direction SHALL be used and shown as "Draft, not approved". A
project with no direction SHALL plan as before.

#### Scenario: Owner never approves
- **WHEN** a direction stays proposed for weeks
- **THEN** planning uses it, and every place it shows says "Draft, not approved"

#### Scenario: New project
- **WHEN** onboarding completes
- **THEN** the direction session and Sprint 0 are queued in the same pass, neither waiting on the other

### Requirement: Sprint items trace to the direction
Each sprint item SHALL name a milestone of the direction in use, or be
off-roadmap. A milestone name that is not in the direction SHALL be a
grounding violation; after the retry the item becomes off-roadmap, not
dropped. The Sprint board SHALL show the milestone per item and the
off-roadmap count.

#### Scenario: Unknown milestone
- **WHEN** an item names a milestone the direction does not have
- **THEN** the synthesis is retried once, then the item is shown as off-roadmap

### Requirement: The direction is re-planned
A new session SHALL be queued when the planned sprint reaches the end of the
direction's 10 sprints, or when the owner asks. No second session SHALL be
queued while one is pending for the project. An owner edit SHALL save a new
approved version.

#### Scenario: Tenth sprint
- **WHEN** planning reaches `starts_at_sprint + 10`
- **THEN** a re-plan session is queued once

### Requirement: Dry runs spend and file nothing
A dry-run direction session or summary SHALL make no model call, file no
question and submit no decision. It SHALL log what it would have done.

#### Scenario: Dry run
- **WHEN** a direction session runs in dry-run mode
- **THEN** no question or decision is created
