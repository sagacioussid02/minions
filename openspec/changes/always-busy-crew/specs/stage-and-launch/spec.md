# Stage and launch sprints

## ADDED Requirements

### Requirement: Projects are classified at onboarding
Each project SHALL be classified `fresh`, `poc_ready` or `unknown` by a
deterministic score over seven signals (runnable entrypoint, tests, CI,
deploy, at least 20 commits, README run instructions, at least 500 lines of
source), with no LLM call. 4 or more is `poc_ready`, 2 or fewer is `fresh`,
3 is `unknown`.

#### Scenario: Evidence is shown
- **WHEN** a project is classified
- **THEN** the owner sees each signal and whether it was met

#### Scenario: Unknown asks
- **WHEN** the score is 3
- **THEN** the owner is asked to choose, and the choice is final

### Requirement: The owner can override the stage
The owner SHALL be able to set the stage. The record SHALL say whether it was
classified or chosen by the owner.

#### Scenario: Override after approval
- **WHEN** the owner changes the stage after sprint 1 is approved
- **THEN** the next sprint plans for the new stage and the current one is unchanged

### Requirement: A fresh project has a launch brief
A fresh project SHALL capture the owner's goal and what "POC" means to them.
Plan items for a fresh project SHALL cite the brief.

#### Scenario: Cited item
- **WHEN** a fresh project's plan names "add a sign-in page"
- **THEN** the item cites the brief line it came from

#### Scenario: No brief
- **WHEN** a fresh project has no brief
- **THEN** planning asks for one instead of inventing the goal

### Requirement: The first three sprints are launch sprints
While fewer than three sprint decisions for a project have been approved or
executed, the project SHALL be in launch mode. The sprint number SHALL be
derived from those decisions, never stored separately.

#### Scenario: Derived
- **WHEN** one sprint has been approved
- **THEN** the project is in launch sprint 2 with nothing else to update

#### Scenario: Rejected sprints do not count
- **WHEN** the owner rejects a proposal
- **THEN** launch sprint numbering is unchanged

### Requirement: Launch cadence is computed, not written
During launch the gap before the next planning run SHALL be 24h after sprint 1
and 48h after sprints 2 and 3, and scrum SHALL run daily. The scheduler SHALL
compute this; the project manifest SHALL NOT be rewritten, and the normal
cadence SHALL resume after sprint 3 with no cleanup.

#### Scenario: Back to normal
- **WHEN** the third sprint is approved
- **THEN** the next gap is the project's own planning cadence

### Requirement: Launch plans are larger and ordered
A launch plan SHALL hold at most 12 items for sprint 1 and 10 for sprints 2
and 3. A fresh project's items SHALL be ordered in waves; items in one wave
SHALL run in parallel only if their files do not overlap; wave N+1 SHALL start
when wave N's PRs are merged.

#### Scenario: Overlap serializes
- **WHEN** two items in a wave name the same file
- **THEN** they run one after the other

#### Scenario: Waiting on the owner
- **WHEN** wave 2 is held because a wave 1 PR needs the owner to merge it
- **THEN** the review queue says so

### Requirement: Grounding still applies
Launch plans SHALL drop items that contradict known facts. The small-repo
item cap SHALL NOT apply to a fresh project and SHALL still apply to a mature
project with nothing to do.

#### Scenario: Stack contradiction
- **WHEN** the brief says the project is Python and an item adds an npm build
- **THEN** the item is dropped with the reason

### Requirement: Planning does not wait for every PR in launch
During launch, planning SHALL be allowed once the gap has elapsed and every
item of the previous sprint has a PR, is blocked with a recorded reason, or
was dropped. A pending proposal SHALL still block planning.

#### Scenario: Pending proposal
- **WHEN** a sprint proposal is awaiting the owner
- **THEN** no new plan is made

### Requirement: Sprint close is summarized
When the next planning gap opens, the crew SHALL produce one sprint-close
summary: what shipped, what slipped and why, what comes next, and what the
crew did without the owner. It SHALL appear in the feed.

#### Scenario: Nothing shipped
- **WHEN** nothing merged in the sprint
- **THEN** the summary says so and gives the reason recorded for each item

### Requirement: Existing tenants are left alone
Stage classification SHALL run at onboarding only, and a project with three
or more approved or executed sprints SHALL never be in launch mode.

#### Scenario: A tenant with 22 sprints
- **WHEN** a project already has 22 sprints
- **THEN** it is not in launch mode and is not reclassified

### Requirement: Launch ends by itself
After sprint 3 the project SHALL return to its normal cadence and caps. The
owner SHALL be able to turn launch mode off early or extend it by one sprint.

#### Scenario: Extend
- **WHEN** the owner extends launch after sprint 3
- **THEN** one more sprint uses the sprint 3 settings, then launch ends
