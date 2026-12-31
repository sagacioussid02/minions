## ADDED Requirements

### Requirement: Design questions go to the Principal Engineer

#### Scenario: A reviewer raises a design question
- **WHEN** a question is filed to the Principal Engineer
- **THEN** it shows in the PE's queue on the project page
- **AND** it is not in the owner's overlay or "needs you" count unless it is escalated

### Requirement: The project page shows technical KPIs

#### Scenario: A measured KPI
- **WHEN** the daily pass has at least 3 samples for a KPI
- **THEN** the project page shows its current value, its change and what it was computed from

#### Scenario: A KPI that can't be measured
- **WHEN** a project has no data for a KPI
- **THEN** it shows "not measured" with the reason, never a zero

#### Scenario: The daily pass stops running
- **WHEN** KPIs were last computed more than 36 hours ago
- **THEN** the panel shows that time and marks the values stale

### Requirement: Architecture suggestions are separate from planning

#### Scenario: A grounded suggestion
- **WHEN** the PE suggests a change and every file it cites exists
- **THEN** the owner sees one suggestion with its reasoning, and nothing is blocked on it

### Requirement: Outcome KPIs come from the owner's targets

#### Scenario: A target the repo can't show
- **WHEN** a target cannot be counted from the repo
- **THEN** the owner can enter its value, and it is labelled "reported by you"

### Requirement: The PO can say how the project is going

#### Scenario: Progress on demand
- **WHEN** the owner asks how the project stands against the ten-sprint plan
- **THEN** the answer and the project page give the same milestone, sprint verdicts, KPIs and
  next rituals, from stored records
