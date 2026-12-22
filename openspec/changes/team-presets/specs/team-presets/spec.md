# Team presets

## ADDED Requirements

### Requirement: Each project's team is stored as a preset with adjustments
Each project SHALL store its team in project settings. The team SHALL be a preset (Lean
or Full) plus its resolved seats: engineers from 1 to 5, and the Manager, Security and UI
Healthchecker seats each on or off. Changes SHALL be versioned with history. The Product
Owner, Principal Engineer, QA and Auditor seats SHALL always be on.

#### Scenario: Owner picks Lean
- **WHEN** the owner picks Lean for a project
- **THEN** the project has 2 Engineers, a Principal Engineer and a Product Owner, plus shared QA, Auditor and Security

#### Scenario: Owner picks Full
- **WHEN** the owner picks Full for a project
- **THEN** the project has 3 Engineers, a Principal Engineer, a Product Owner and a Manager, plus shared QA, Auditor and UI Healthchecker

#### Scenario: Owner adjusts a seat
- **WHEN** the owner picks Lean and raises engineers to 3
- **THEN** the team is stored as Lean, adjusted, with 3 Engineers, and the history shows the change

### Requirement: One roster source
The runtime crew and the console roster SHALL come from the same seat model. A preset
SHALL create exactly its seats. Shared seats SHALL appear once per workspace.

#### Scenario: Two Lean projects
- **WHEN** a workspace has two projects on Lean
- **THEN** the roster shows each project's Engineers, Principal Engineer and Product Owner, and one QA, one Auditor and one Security seat

#### Scenario: Runtime matches the console
- **WHEN** planning runs for a Lean project
- **THEN** it builds only seats the console shows, and the Manager's step runs as the Principal Engineer, labelled as standing in

### Requirement: Safety does not depend on the team
No team choice SHALL switch off a safety rule, preflight, the dependency guard, the merge
gate or the merge freeze.

#### Scenario: Full has no Security seat
- **WHEN** a Full project's PR is reviewed
- **THEN** every merge check runs as with Lean, and the security pass is done by the Principal Engineer

### Requirement: Changing the team keeps history
Changing the team SHALL reshape the crew without deleting any member's profile, activity
or transcripts. Members who leave SHALL be listed as former crew. Members who return SHALL
keep their history.

#### Scenario: Engineers lowered
- **WHEN** the owner lowers engineers from 3 to 2
- **THEN** the third engineer is listed as former crew with their history, is assigned no new work, and their claimed issues return to ready

### Requirement: New members say hello
Each member who joins a project SHALL post one intro on the project's feed, composed from
stored fields without a model call. Meet your crew SHALL list members who joined since it
was last dismissed.

#### Scenario: Manager added
- **WHEN** the owner turns on the Manager seat
- **THEN** the Manager posts one intro on the project, and Meet your crew opens listing only the Manager

### Requirement: Projects without a team keep today's crew
A project whose owner has not chosen a team SHALL keep its current crew, and its Team
panel SHALL ask the owner to choose. No preset SHALL be assumed.

#### Scenario: Existing project
- **WHEN** a project onboarded before this change is opened
- **THEN** its crew is unchanged and the Team panel shows "Choose a team"

### Requirement: Onboarding asks for the team
The onboarding wizard SHALL show the team step between storage and permissions, with
Lean preselected for each project. The choice SHALL be stored in the project's settings
when onboarding completes.

#### Scenario: Owner keeps the default
- **WHEN** the owner continues past the team step without changes
- **THEN** each project is stored on Lean and its crew says hello
