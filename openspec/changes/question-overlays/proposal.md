# Question overlays (R10)

## Why

R10 asks that when the crew needs an important answer, the owner gets a non-blocking prompt
with the question, why it matters, the default the crew will go ahead with, and a deadline,
and that work not depending on the answer goes on.

Most of the machinery is there (`question-deadlines`): questions carry `why` and
`default_answer`; the sweep asks the owner, sets `decide_at`, nudges, and at the deadline the
PO decides (or, for owner-only topics, the question is dropped). Three gaps remain:

1. **Not every owner question has a why and a default.** The engineer guardrail stop, the
   review-round cap and the PR owner sweep file questions with neither.
2. **What a question blocks is implicit.** It is spread over `related_decision_id`,
   `related_pr_url`, `direction_id` and `goal_sprint`, and nothing proves unrelated work goes
   on while it waits.
3. **There is no overlay.** Questions are listed on the Operator page (founder) or the
   Decisions page (tenants). An owner on any other page does not see them.

## What changes

- One way to file an owner question, `questions/ask.py: owner_question(...)`, which requires
  the question, why, default and what it blocks. Every filer uses it; a test finds any
  `QuestionRecord(` built for the owner elsewhere.
- `QuestionRecord.blocks`: one stored scope (`pr:<url>`, `decision:<id>`,
  `sprint_goal:<n>`, `direction:<id>`, or `nothing`), shown to the owner and checked by the
  work loops: only the named work waits.
- A non-modal overlay on every HQ page: the owner's waiting questions, one at a time, with
  the question, why, "if you don't answer", the deadline, and what waits. Answer, go with the
  default, or put it away for now. The page stays usable underneath.

## Out of scope

- Changing the clocks, the PO judgment or the owner-only rules (`question-deadlines`).
- The permission step at onboarding ("never merge without me"): shipped in
  `project-settings` and `onboarding-v2`; this change adds an acceptance test for it.
