# Question deadlines — spec delta

## ADDED Requirements

### Requirement: Every escalated question has a deadline
A question SHALL get `deadline_at` when it escalates to the operator. A
question aimed at a role that stays unanswered for 48 h SHALL escalate.

#### Scenario: Escalation sets the clock
- **WHEN** a question escalates at T
- **THEN** the operator is emailed at T
- **AND** `deadline_at` is T + 7 days (default)

#### Scenario: A role question nobody answers
- **WHEN** a PO question aimed at the operator's proxy role stays `open` for 48 h
- **THEN** the next question sweep escalates it and emails the operator

### Requirement: One reminder, then the crew decides
An escalated question SHALL be reminded at most once before its deadline,
and the reminder SHALL name the deadline. At the deadline exactly one
`question_huddle` job SHALL be queued for it.

#### Scenario: Reminder at day 3
- **WHEN** a question escalated 72 h ago has no answer
- **THEN** one reminder email goes out saying when the crew decides
- **AND** a second sweep in the same hour sends nothing

#### Scenario: Deadline reached
- **WHEN** `deadline_at` passes with no answer
- **THEN** one `question_huddle` job exists for the question, however many sweeps run

#### Scenario: The owner answers in time
- **WHEN** the operator answers before the deadline
- **THEN** the question is `answered` and no huddle is queued

### Requirement: Moot questions close themselves
The sweep SHALL withdraw a question, with its reason, when its related PR is
merged or closed, its related Decision is no longer pending, or an older
live question in the same project asks the same thing. No LLM is used.

#### Scenario: The PR merged months ago
- **WHEN** an escalated PR-loop question points at a PR that has merged
- **THEN** the question is `withdrawn` with reason "PR merged"
- **AND** it no longer appears as a scrum blocker

### Requirement: The crew decides, the owner can override
A huddle SHALL record a decision with rationale and confidence and mark the
question `decided`, unless the confidence is low or the decision is not
reversible, in which case it SHALL park the question. The operator SHALL be
able to override a decided question at any time from HQ.

#### Scenario: A product question past its deadline
- **WHEN** the huddle for "what is the primary target user segment?" decides with medium confidence
- **THEN** the question is `decided`, answered by "crew (huddle <run id>)"
- **AND** a huddle meeting appears in Meetings with the transcript
- **AND** the operator receives one email with the decision, reasons and an override path

#### Scenario: Override
- **WHEN** the operator overrides a decided question
- **THEN** it becomes `answered` with the operator's answer
- **AND** follow-ups not yet started are cancelled
- **AND** a learning note records the owner's preference for the attendees

#### Scenario: Low confidence
- **WHEN** a huddle returns confidence `low`
- **THEN** the question is `parked`, not decided

### Requirement: Some questions are the owner's alone
Questions about money, credentials, legal or licensing, or protected paths
SHALL never be decided by the crew. At their deadline they SHALL be parked,
leave the scrum's blockers, and be listed under "Only you" in HQ.

#### Scenario: A budget question
- **WHEN** a question asking to raise the monthly budget reaches its deadline
- **THEN** no huddle decides it; it is `parked`
- **AND** it appears in the weekly "only you" digest

### Requirement: Huddles never act around the gates
A huddle's follow-ups SHALL go through the normal approval policy. A huddle
SHALL NOT merge a PR or approve a Decision.

#### Scenario: Close a stale PR
- **WHEN** a huddle on a 60-day-old PR-loop question decides "close it"
- **THEN** the PR is closed with a note linking the meeting
- **AND** nothing is merged

### Requirement: Scrum blockers have owners and dates
Every scrum blocker SHALL name who acts and when. A blocker present in three
consecutive scrums SHALL have its huddle queued on the next sweep.

#### Scenario: The same question blocks three scrums
- **WHEN** one question appears as a blocker in three scrums in a row
- **THEN** the next sweep queues its huddle regardless of `deadline_at`

### Requirement: Bounded spend and noise
Huddles SHALL be capped at $0.50 each and $3 per tenant per day (defaults).
At most 5 backlog huddles SHALL run per tenant per day. A question SHALL
receive at most two emails before its decision. Tenant huddles SHALL NOT use
a free LLM tier unless `MINIONS_CHAT_FREE_FALLBACK=all`.

#### Scenario: Backlog triage
- **WHEN** `minions questions triage --apply` runs over 40 stale questions
- **THEN** moot ones are withdrawn
- **AND** the operator receives one digest email, not one per question
- **AND** no tenant runs more than 5 huddles in a day
