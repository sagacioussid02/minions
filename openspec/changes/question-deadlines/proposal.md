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

- **The PO owns every blocker.** Escalated questions and scrum blockers both
  go into the PO's bucket. The PO asks the owner first and nudges at 24 h and
  72 h. Each nudge says what happens if the owner stays silent.
- **Then the PO decides, judged.** In one recorded meeting:
  1. the PO proposes;
  2. the **devil's advocate** challenges the proposal against the project's
     current state (charter, sprint, open PRs, incidents, budget);
  3. an **LLM judge** with a fixed rubric scores the risk and checks that
     the objections were answered.

  Low and medium risk are decided automatically. The owner is told: one
  email for medium, a daily digest for low.
- **High risk leaves the PO's bucket.** The CTO looks for a lower-risk step
  that unblocks the work. If there isn't one, it goes to the owner with a
  recommendation and the same nudges. If nobody answers, it's dropped, and
  the owner is told what that leaves undone.
- **Owner-only subjects are always high risk**: money, credentials, legal and
  licensing, security, data deletion, the safety rules, and the charter's
  goals.
- **The PO learns.** Decisions that land, decisions the owner overrides, and
  decisions that cause a revert or incident become learning notes. The
  judge's next risk call takes them into account.
- **A moot question closes itself**, with no LLM. Its PR merged or closed,
  its Decision was resolved, or a newer question asks the same thing.
- **HQ "Needs you" counts questions**, with each one's clock and risk.
- **The backlog is triaged once.** Moot questions close. The rest enter the
  PO's bucket with one digest email, and meetings run at most 5 a day.

## Out of scope

- One-off "Ask the crew" requests (disabled since #183). They need their own
  worker on the job queue.
- Per-tenant deadline settings. v1 uses defaults for everyone; the setting
  comes later.
- Questions between agents that never reach the operator. Their flow is
  unchanged.
