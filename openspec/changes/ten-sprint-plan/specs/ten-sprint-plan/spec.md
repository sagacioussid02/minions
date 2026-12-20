# Ten-sprint plan

## ADDED Requirements

### Requirement: The owner's intent is stored per project
Each project SHALL store the owner's vision, targets and a goal for each of the next 4
sprints as structured, versioned data, editable from an overlay on the project card. No
field SHALL hold a date.

#### Scenario: Owner sets goals
- **WHEN** the owner opens the overlay, enters a vision and goals for the next 4 sprints, and saves
- **THEN** the project's intent is stored with a new version, and the history shows the change

### Requirement: Every project gets a ten-sprint plan
After the onboarding analysis, the crew SHALL draft the project's direction: a vision, 2
to 4 goals, 3 milestones across 10 sprints, and the next 2 sprints at task level. It SHALL
be built from the owner's intent when there is one. Otherwise its goals SHALL be derived
from the dossier and stated as assumptions. It SHALL be approved by the owner, and there
SHALL never be two pending directions.

#### Scenario: No owner input
- **WHEN** a project finishes onboarding with no vision, targets or goals
- **THEN** the direction's goals come from the dossier, and each judgement about monetization or personal use is listed as an assumption with its source

#### Scenario: Questions unanswered
- **WHEN** the session's questions pass their deadlines unanswered
- **THEN** their defaults become assumptions and the direction is proposed to the owner

### Requirement: Planning follows the direction
Every sprint plan SHALL name the milestone it serves. Planning SHALL use the approved
direction, else the proposed one, shown as not approved yet.

#### Scenario: Sprint 1
- **WHEN** sprint 1 is planned for a newly onboarded project
- **THEN** its plan names milestone 1 of the direction in use

### Requirement: The owner's sprint goal is pinned
A sprint goal the owner set SHALL be used word for word and labelled "Set by you". The
crew SHALL never overwrite it.

#### Scenario: Sprint 1 goal set at onboarding
- **WHEN** the owner set a sprint 1 goal and sprint 1 is planned
- **THEN** the plan's goal is exactly the owner's text, labelled "Set by you"

### Requirement: Goals the owner did not set are confirmed, or chosen safely
When the owner set no goal for the next sprint, the crew SHALL draft one that cites the
dossier, the milestone and recent work, and ask the owner to confirm it with a default
and a deadline. The question SHALL NOT block planning. Without an answer by the deadline,
the CTO, PO and PE SHALL settle on a goal, the sprint SHALL hold no high-risk items, and the
plan SHALL say the goal was not confirmed.

#### Scenario: Owner confirms
- **WHEN** the owner confirms the drafted goal before the deadline
- **THEN** the sprint is planned on it, labelled "Confirmed by you"

#### Scenario: No answer
- **WHEN** the deadline passes with no answer
- **THEN** the sprint is planned on the goal the CTO, PO and PE chose, with no high-risk items, labelled "Not confirmed"
