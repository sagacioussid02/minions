## ADDED Requirements

### Requirement: Every owner question states why, a default and what it blocks

A question for the owner SHALL carry the question, why it matters, the default the crew goes
ahead with if it is not answered, and the work it blocks. Its deadline SHALL be set when the
owner is asked.

#### Scenario: A guardrail stops the engineer
- **WHEN** the engineer is stopped and files a question for the owner
- **THEN** the question says why it matters and what happens if it is not answered
- **AND** it names the sprint plan it blocks

### Requirement: Only the blocked work waits

While a question is unanswered, the crew SHALL hold only the work the question names, and
SHALL go on with all other work.

#### Scenario: Two decisions, one question
- **WHEN** a live owner question blocks decision A
- **THEN** decision B in the same project is executed on schedule

### Requirement: The owner sees questions as a non-blocking overlay

On every console page the owner SHALL see waiting questions in an overlay that does not
block the page, with the question, why, default, deadline and what waits, and SHALL be able
to answer, go with the default, or put it away.

#### Scenario: Owner is on the Sprint board
- **WHEN** a question is waiting and the owner opens the Sprint board
- **THEN** the overlay shows it, and the board stays usable
- **AND** choosing "Not now" hides it without answering it

### Requirement: A merge restriction set once is honoured

#### Scenario: Never merge without me
- **WHEN** the owner chose "I merge every pull request myself" at onboarding
- **THEN** no crew merge happens without the owner's approval
