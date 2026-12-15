## ADDED Requirements

### Requirement: Initiative runs only where the crew has capacity
The initiative sweep SHALL skip a project, before any LLM call, when:
- in-flight runs are at or above `initiative.max_in_flight`;
- unclaimed ready work is at or above `initiative.ready_floor`;
- the budget state is `warn` or `breach`;
- or the project is paused, merge-frozen, or in a live war room.

#### Scenario: Busy project costs nothing
- **WHEN** a project has an engineer run in flight and `max_in_flight` is 1
- **THEN** the sweep records `skipped: no capacity` for it and makes no LLM call

#### Scenario: War room owns capacity
- **WHEN** a war room is live on the project
- **THEN** the sweep skips the project

### Requirement: Signals are evidence, collected without an LLM
Each collector SHALL return signals with a stable `signature` and checkable
`evidence` references: a path and line, a sample id, a run id, or a PR or
issue number. A collector that fails or times out SHALL be reported and
skipped without failing the sweep.

#### Scenario: Stuck health check becomes a signal
- **WHEN** a configured health check has never passed for 3 days
- **THEN** the `health` collector emits a signal citing the check path, the
  expected and actual status, and the latest sample id

#### Scenario: A collector fails
- **WHEN** the `ci` collector raises an error
- **THEN** the other collectors' signals are still triaged
- **AND** the run report names the failed collector

### Requirement: Role-based triage proposes grounded work
The Manager SHALL triage functional and ops signals, and the Principal
Engineer SHALL triage code signals.

Each proposal SHALL carry:
- `kind`, `size`, `title`, `why_now`;
- `evidence` ids drawn from the project's signals;
- one checkable `acceptance` sentence;
- a `delegate_to` role from the project roster;
- `predicted_paths`;
- a `confidence`.

#### Scenario: Doing nothing is allowed
- **WHEN** the signals contain nothing worth doing
- **THEN** triage returns no proposals and nothing is filed

#### Scenario: Manager delegates
- **WHEN** the Manager proposes a docs fix
- **THEN** `delegate_to` names a role in the project roster
- **AND** the filed item carries `crew:<role>`

### Requirement: Ungrounded proposals are dropped
A proposal SHALL be dropped, with the reason recorded, when:
- an evidence id isn't among the project's signals;
- a cited path or quoted line doesn't exist at HEAD;
- a cited issue or PR doesn't exist or is closed;
- or its premise contradicts the plan facts.

#### Scenario: Invented file
- **WHEN** a proposal cites `src/lib/missing.ts`, which doesn't exist at HEAD
- **THEN** the proposal is dropped as `cited path not in repo`

### Requirement: Deliverability sets the autonomy tier
The tier SHALL be the lower of two values:
- the deterministic ceiling: policy, predicted paths, size, a checkable
  acceptance, preflight available, kind;
- the score tier: `auto` at 0.75 or more, `default-yes` at 0.5 or more,
  otherwise `owner`.

`never_auto_approve` and charter risky paths SHALL always force `owner`.

#### Scenario: Small grounded bug with a test
- **WHEN** a size-`s` bug touches no protected path, has a test as its
  acceptance, and scores 0.8
- **THEN** it is filed `autonomy:auto` and goes straight to the ready queue

#### Scenario: Protected path
- **WHEN** a proposal predicts a change under `.github/workflows/`
- **THEN** it is filed `autonomy:owner`, whatever its score

#### Scenario: Charterless project
- **WHEN** the project has no active charter and a proposal changes product
  code
- **THEN** the proposal is dropped
- **AND** the Manager may file one `owner` proposal to run the kickoff

### Requirement: Low-risk work proceeds on owner silence
A `default-yes` decision or issue that gets no owner response within the
window (default 72 hours) SHALL proceed to work instead of being escalated:
- it is recorded as approved by `crew:default-yes`;
- its PR states that it started without owner approval and how to decline.

`owner`-tier items SHALL keep today's timeout behaviour.

#### Scenario: Silence on a docs fix
- **WHEN** a `default-yes` docs proposal is unanswered for 72 hours
- **THEN** it moves to the ready queue with an explanatory comment
- **AND** the engineer opens a draft PR

#### Scenario: Kill switch
- **WHEN** `MINIONS_INITIATIVE=off` is set, or the manifest has
  `initiative.enabled: false`
- **THEN** `default-yes` items time out exactly as other decisions do

### Requirement: Merging is unchanged
Initiative work SHALL merge only through the existing auto-merge gate or by
the owner. This change SHALL NOT alter the four safety rules, the
protected-branch refusal, `never_auto_approve`, or the dependency rail.

#### Scenario: Dependabot PR
- **WHEN** a Dependabot patch-bump PR is open with green CI
- **THEN** the crew posts a review summary and labels the PR
- **AND** it does not merge the PR unless the project opted into
  `dependabot_patch`

### Requirement: The crew is accountable for what it starts
Every initiative item SHALL be tracked from proposal to outcome.

When the owner declines an item, the crew SHALL:
- write a learning fact for the proposer;
- cool the signature off for 30 days.

When the acceptance rate over the last 10 outcomes falls below 60%, `auto`
SHALL be demoted to `default-yes` for 14 days.

When a revert or merge-freeze trigger traces to an initiative PR, the crew
SHALL pause initiative on that project until the owner resumes it.

#### Scenario: Owner closes an initiative PR
- **WHEN** the owner closes an initiative PR without merging it
- **THEN** the item becomes `closed_by_owner`
- **AND** a learning fact is written
- **AND** the same signature is not proposed again for 30 days

#### Scenario: Autonomous change reverted
- **WHEN** an initiative PR's merge commit is reverted
- **THEN** initiative pauses on the project
- **AND** the owner is notified

### Requirement: Noise and spend are capped
The sweep SHALL file at most 3 proposals per project per week, keep at most 1
initiative item in flight per project, file at most 10 proposals per tenant
per day, and stop a project's triage at `max_usd_per_run`.

#### Scenario: Weekly cap reached
- **WHEN** 3 proposals were filed for a project this week
- **THEN** further proposals are recorded as `deferred: weekly cap` and not
  filed

### Requirement: Initiative work is visible
Initiative items SHALL carry the `minions:initiative` label, or the
equivalent field in the payload. HQ SHALL show:
- a "Taken on by the crew" feed;
- a per-project scorecard: proposed / started / merged / declined / reverted,
  and spend.

The activity profile SHALL describe `initiative_*` events.

#### Scenario: Owner checks what the crew did
- **WHEN** the owner opens HQ after a quiet week
- **THEN** they see each initiative item with its tier, its evidence, who
  proposed it, who took it, and its outcome
