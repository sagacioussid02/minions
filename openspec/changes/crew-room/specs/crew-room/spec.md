# Crew Room

## ADDED Requirements

### Requirement: The room is a view over recorded work
Every line in the room SHALL be derived at read time from an existing record (an activity event, task, question, decision, meeting, baseline fact, lesson or suggestion), attributed to the seat that recorded it and linked to its source. The room SHALL hold no state of its own.

#### Scenario: A PR opened
- **WHEN** the engineer seat records that it opened a PR for an order
- **THEN** the room shows one line voiced by that seat, linked to the PR, carrying the order's canonical ids

#### Scenario: A job never seen finishing
- **WHEN** a job was seen starting and no finish was ever recorded
- **THEN** the line reads that it was last seen running at that time, never that it is done

#### Scenario: Another tenant
- **WHEN** an owner opens a room for a project name that another tenant also uses
- **THEN** only their own tenant's events are shown

### Requirement: Answers in the room are exact and idempotent
An answer given in the room SHALL use the same answer record as the Decisions page, bound to the exact question, tenant, project and question version, and SHALL be applied exactly once per card.

#### Scenario: Two tabs
- **WHEN** the owner submits the same answer card from two tabs
- **THEN** it is applied once

#### Scenario: A stale card
- **WHEN** the question was answered elsewhere, re-asked or withdrawn after the card was shown
- **THEN** the answer is refused with a plain reason and the current card

### Requirement: A room message is never a formal yes
A message in the room SHALL NOT approve, merge, release a hold, change a budget or cap, change autonomy or perform a destructive action. Those SHALL remain the formal card's own control, shown inline and linked.

#### Scenario: "Merge it" in the room
- **WHEN** the owner writes "merge it" in the room
- **THEN** nothing is merged, and the room shows the PR's formal card with its own control

### Requirement: Crew voice comes only from sourced context
A seat's words in the room SHALL come from a fixed template for recorded events, or, for a reply to the owner, from the existing chat path given only the seat's role, its slice of the pinned baseline with fact ids, its in-scope lessons and its open suggestions.

#### Scenario: A lesson from another project
- **WHEN** a lesson exists with the same text in another project of the same tenant
- **THEN** it is not part of this room's seat context

### Requirement: The room never blocks work
The room SHALL NOT start, stall or re-order any job, and the crew's work SHALL continue when the owner is absent.

#### Scenario: Owner absent
- **WHEN** an owner question in the room is unanswered
- **THEN** unrelated orders continue, as they do today
