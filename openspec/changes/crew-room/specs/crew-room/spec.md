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
An answer given in the room SHALL use the same answer record as the Decisions page, bound to the exact question, tenant, project and question version, and SHALL be applied once per logical question revision and action.

#### Scenario: Two tabs
- **WHEN** the owner submits the same answer card from two tabs
- **THEN** it is applied once, and the identical replay returns the first receipt

#### Scenario: Two different answers race
- **WHEN** two tabs submit different answers to the same question revision
- **THEN** the first is applied, and the second is refused with no write and no side effect

#### Scenario: A stale card
- **WHEN** the question was answered elsewhere, re-asked or withdrawn after the card was shown
- **THEN** the answer is refused with a plain reason, and the current card is shown only if the caller is authorized to see it

### Requirement: A room message is never a formal yes
A message in the room SHALL NOT approve, merge, release a hold, change a budget or cap, change autonomy or perform a destructive action. Those SHALL remain the formal card's own control, shown inline and linked.

#### Scenario: "Merge it" in the room
- **WHEN** the owner writes "merge it" in the room
- **THEN** nothing is merged, and the room shows the PR's formal card with its own control

### Requirement: Crew voice comes only from sourced context
A seat's words in the room SHALL come from a fixed template for recorded events, or, for a reply to the owner, from a server-bound room reply path (reusing chat provider and storage plumbing, not the persona prompt) given only the seat's role, its slice of the pinned baseline with fact ids, its in-scope lessons and its open suggestions.

#### Scenario: A lesson from another project
- **WHEN** a lesson exists with the same text in another project of the same tenant
- **THEN** it is not part of this room's seat context

### Requirement: The room never blocks work
Free chat in the room SHALL NOT start, stall or re-order any job, and the crew's work SHALL continue when the owner is absent. A typed, authorized answer SHALL resume only its own scoped work, through the existing receipt and outbox; unrelated work is unaffected.

#### Scenario: Owner absent
- **WHEN** an owner question in the room is unanswered
- **THEN** unrelated orders continue, as they do today

### Requirement: Only provably scoped events reach a room
An event SHALL appear in a room only when its tenant and canonical project and generation are proven. An event whose project or tenant cannot be proven SHALL NOT appear in any room, and no identity SHALL be inferred from a project name.

#### Scenario: Two same-named projects
- **WHEN** one tenant has two projects with the same name, or re-enrolled a project
- **THEN** each room shows only events proven to its own canonical project and generation

#### Scenario: A legacy name-only event
- **WHEN** an older event carries only a project name
- **THEN** it is not shown in the room

### Requirement: Decisions and the room share one exact answer command
An answer from Decisions or the room SHALL go through one transactional command that checks the current owner session, the exact scope, question version, state and permission, and writes the answer with its action receipt atomically. The same answer replayed SHALL return the earlier receipt; a different or stale answer SHALL write nothing.

#### Scenario: Two tabs, two different answers
- **WHEN** two tabs submit different answers to the same question at once
- **THEN** exactly one applies and its work resumes once; the other writes nothing

### Requirement: A paid crew reply is admitted and claimed once
A crew reply that calls a model SHALL happen only on an explicit owner turn, after a durable, idempotent message claim and cost admission that includes any fallback provider. Events, polling, retries and reconnects SHALL make no model call.

#### Scenario: Many events
- **WHEN** 100 events update the room
- **THEN** no model is called

#### Scenario: A failed response
- **WHEN** a reply fails after the provider was called
- **THEN** the turn is reconciled under its claim and is not billed twice
