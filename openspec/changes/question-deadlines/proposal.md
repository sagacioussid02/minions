# Question deadlines: every question ends in an answer

Raised by the owner's console review (Dec 10, 2026), items 3 and 6.

## Why

A Question Record is how an agent says "I can't go on without this". Today a
question that reaches the operator has no deadline and no fallback, so it
waits forever and the work behind it waits too:

| Symptom (production, Dec 10) | Root cause |
|---|---|
| 38 questions `escalated` since May–July, 2 `open` since October | Escalation sends one email and nothing else ever happens |
| "Waiting on approval: 0" while 40 questions wait | HQ counts Decisions only; questions have no "needs you" weight |
| One project's weekly scrum lists the same 3 question blockers every week, no PR in flight | The scrum's only next action is "PO or PM should answer open questions"; nothing owns it |
| Many escalations point at PRs that merged or closed months ago | Nobody checks whether a question is still relevant |

The owner's direction: ask by email once or twice, at intervals. If the owner
doesn't answer, the crew holds a meeting, decides the best way forward, and
the work moves. The PO's job is to remove blockers: by asking, or by deciding.

## What changes

- **Every escalated question gets a deadline.** It is emailed when it
  escalates and reminded once at day 3, which names the deadline. On day 7
  the crew decides it. The intervals can be configured.
- **A moot question closes itself** first, with no LLM. Its PR merged or
  closed, its Decision was resolved, or a newer question asks the same thing.
- **The crew decides at the deadline.** The PO chairs a short huddle with the
  role that asked and the role it was meant for. Technical questions add the
  Principal. The huddle records a decision with its reasons and confidence.
  It shows in Meetings like any ritual, and the work resumes.
- **The owner can always override.** The decision email says what was decided
  and why. Replying `OVERRIDE <answer>` (or using HQ) replaces it, and the
  affected work is re-planned.
- **Some questions only the owner can answer**: money, credentials, legal and
  licensing, and the safety rules. The crew never decides these. The work
  behind them is parked, so it stops blocking scrums, and HQ lists them
  under "Only you".
- **Scrum blockers get owners.** A question blocker becomes a scheduled
  huddle with a date. A blocker that shows up in three scrums in a row
  triggers its huddle right away.
- **HQ "Needs you" counts questions.** It shows how many there are and when
  the crew will decide the next one.
- **The backlog is triaged once.** Moot questions close. The rest go through
  huddles a few a day. The owner gets one digest email, not 40.

## Out of scope

- One-off "Ask the crew" requests (disabled since #183). They need their own
  worker on the job queue.
- Per-tenant deadline settings. v1 uses defaults for everyone; the setting
  comes later.
- Questions between agents that never reach the operator. Their flow is
  unchanged.
