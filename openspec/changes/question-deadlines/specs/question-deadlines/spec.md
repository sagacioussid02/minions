# Question deadlines — spec delta

## ADDED Requirements

### Requirement: The PO asks first, on a fixed cadence
A question in the PO's bucket SHALL be emailed to the owner, nudged at 24 h
and 72 h, and judged at 96 h (defaults). Each nudge SHALL say what happens
if the owner stays silent. An unanswered role question SHALL enter the PO's
bucket after 24 h.

#### Scenario: Ask, nudge, nudge
- **WHEN** the PO takes a question at T and the owner never answers
- **THEN** the owner is emailed at T, T+24 h and T+72 h, and never twice for the same step
- **AND** one `po_judgment` job is queued at T+96 h however many sweeps run

#### Scenario: The owner answers in time
- **WHEN** the owner answers after the first nudge
- **THEN** the question is `answered` and no meeting is queued

### Requirement: Decisions are proposed, challenged, then judged
A PO decision SHALL come from one recorded meeting: the PO proposes, the
devil's advocate challenges it against the project's current state, and an
LLM judge with a fixed rubric scores risk and checks the objections were
answered. The judge SHALL NOT lower the risk the PO or the owner-only rules
assigned.

#### Scenario: A low-risk call
- **WHEN** the meeting on "close a 60-day-old PR stuck in review" ends with risk `low`, objections answered, verdict `decide`
- **THEN** the question is `decided` by the PO
- **AND** the meeting appears in Meetings with all three seats
- **AND** the decision is in the owner's next daily digest

#### Scenario: The devil's advocate is not answered
- **WHEN** the devil's advocate still opposes after the PO's one revision round
- **THEN** the PO does not decide; the question goes to the CTO

### Requirement: High risk goes up, then is dropped if unanswered
A high-risk question SHALL leave the PO's bucket. The CTO SHALL either find
a lower-risk step that the judge scores low or medium, or send the owner a
recommendation with the same nudges. With no answer it SHALL be `dropped`
and the owner told.

#### Scenario: Budget question
- **WHEN** a question asks to raise the monthly budget
- **THEN** its risk is `high` before any model runs
- **AND** no PO or CTO decides it
- **AND** if the owner never answers, it is `dropped` and the owner receives one email saying what is left undone

#### Scenario: The CTO finds a smaller step
- **WHEN** the CTO proposes "ship text-only ingestion behind a flag" for a high-risk scope question and the judge scores it `medium`
- **THEN** the question is `decided`, attributed to the CTO, and the owner is emailed

### Requirement: The owner is told, can override, and the PO learns
Every decision SHALL reach the owner: medium individually, low in a daily
digest. An override SHALL replace the decision and become a correction note
that the next meeting's PO and judge see.

#### Scenario: Override
- **WHEN** the owner overrides a PO decision
- **THEN** the question is `answered` with the owner's answer, follow-ups not yet started are cancelled
- **AND** a `correction` learning note for the PO records it

### Requirement: Moot questions close themselves
The sweep SHALL withdraw a question, with its reason, when its related PR is
merged or closed, its related Decision was rejected or timed out, or an older
live question in the same project asks the same thing. No LLM is used.

#### Scenario: The PR merged months ago
- **WHEN** an escalated PR-loop question points at a merged PR
- **THEN** it is `withdrawn` ("PR merged") and leaves the scrum's blockers

### Requirement: Meetings never act around the gates
Follow-ups SHALL go through the normal approval policy. A meeting SHALL NOT
merge a PR or approve a Decision.

### Requirement: Scrum blockers have owners and dates
Every scrum blocker SHALL name who acts and when. A blocker that is not a
question SHALL become a PO question. A blocker present in three consecutive
scrums SHALL be judged on the next sweep.

### Requirement: Bounded spend and noise
Meetings SHALL be capped at $0.75 each and $3 per tenant per day (defaults);
backlog meetings at 5 per tenant per day. A question SHALL get at most three
emails before a decision. Tenant meetings SHALL NOT use a free LLM tier
unless `MINIONS_CHAT_FREE_FALLBACK=all`.

#### Scenario: Backlog triage
- **WHEN** `minions questions triage --apply` runs over 40 stale questions
- **THEN** moot ones are withdrawn, the owner receives one digest, and no tenant runs more than 5 meetings a day
