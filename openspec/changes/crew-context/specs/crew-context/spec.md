# Crew context

## ADDED Requirements

### Requirement: One shared context bundle per project
Every crew member SHALL be able to read, before acting, one context bundle for the project
with eight sections: dossier, permissions, PR risk classification, sprint goal, ten-sprint
plan, crew, shared knowledge and escalation chain. The bundle SHALL be built from the stored
records the console shows, never from a per-agent copy, and SHALL name the record each
section came from.

#### Scenario: Asking the crew
- **WHEN** any crew agent is asked "what are this sprint's goals, what may you merge, and who do you escalate design questions to?"
- **THEN** its context states the stored sprint goal, the stored merge permission in the owner's words, and the Principal Engineer, matching the records

#### Scenario: A record cannot be read
- **WHEN** the settings cannot be read while the bundle is built
- **THEN** the permissions section says they are not available, and no default is presented as the project's setting

### Requirement: Risk criteria and escalation are stated as the gates apply them
The bundle's risk criteria and escalation chain SHALL come from the same constants and rules
the gates use, so the words cannot drift from the checks.

#### Scenario: Thresholds change
- **WHEN** the risk floor's file limit changes in code
- **THEN** the bundle and the console state the new limit with no other edit

### Requirement: The owner sees what the crew knows
The project page SHALL show the same bundle the crew reads.

#### Scenario: Owner checks
- **WHEN** the owner opens "What the crew knows" on a project
- **THEN** each section shows the same lines an agent reads, with where it came from
