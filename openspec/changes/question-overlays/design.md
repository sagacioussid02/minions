# Design: question overlays

## D1. One way to ask the owner

`questions/ask.py`:

```python
def owner_question(*, project, asker_role, asker_agent_id, question, why, default,
                   blocks: Blocks, context=None, related_decision_id=None,
                   related_pr_url=None, escalate: str | None = None) -> QuestionRecord
```

- `why` and `default` are required and non-empty. The default says what actually happens if
  the owner does not answer, as the code does it (for an escalated PR: "the PR stays open as
  a draft and is not merged; the next sprint's planning sees it"), never a wish.
- `escalate="reason"` files it escalated, as the three PR filers do today.
- The three filers that lack a why and a default (`execute_approved` guardrail,
  `pr_review_loop` round cap, `pr_owner_sweep`) move to it. The goal, direction and scrum
  filers already set both; they move too, so there is one path.
- A test walks `src/` for `QuestionRecord(` with `target_role="operator"` outside
  `questions/ask.py` and fails on any.

## D2. What a question blocks

`Blocks = str`, one of `pr:<url>`, `decision:<uuid>`, `sprint_goal:<n>`,
`direction:<uuid>`, `nothing`. Stored on the record (payload JSON, no migration).
`blocks_of(q)` derives it for older records from the related fields, so every live question
has one.

What holds, and only that:

- **A PR's merge.** The review loop does not merge a PR while a live question blocks
  `pr:<its url>` or `decision:<its plan>`; once the question is settled the next sweep may
  merge it. Every other PR in the project is reviewed and merged as its permissions allow.
  An unreadable question store holds nothing.
- **A plan's blocked task.** A guardrail stop already parks that task (its own state), not
  the plan's other tasks and not other plans. The execute loop does not read questions.
- **Planning.** A `sprint_goal:<n>` question never holds planning (ten-sprint-plan D5); a
  `direction:` one never holds a sprint (project-direction B3).

Acceptance tests: with a live question on plan A, plan B in the same project runs; with a
live question on PR 21, PR 22 merges and PR 21 does not.

## D3. The overlay

`web/components/hq/QuestionOverlay.tsx`, mounted in the HQ layout for every page except
the inbox pages themselves.

- Non-modal: a card fixed to a corner, no backdrop, no focus trap. The page underneath stays
  usable.
- Shows the owner's waiting questions (live, asked or escalated, not answered), nearest
  deadline first, one at a time with "1 of N".
- Each shows the question, "Why it matters", "If you don't answer: <default>", the deadline
  as `questionClock` words it, and "What waits: <blocks in words>".
- Actions: **Answer** (a text box, POST `/api/questions/answer`), **Go with the default**
  (answers with the default text, marked as such), **Not now** (hides that question for the
  session; it stays in the inbox and on the Home page).
- Data: `GET /api/questions/waiting`, tenant scoped, owner-visible questions only.

## D4. Acceptance

- Never merge without me: with `merge: owner_only` set at onboarding, the merge gate refuses
  every crew merge (a test over the stored setting, not a code path).
- An unanswered overlay never stalls unrelated work: D2's execute-loop test, plus one for the
  PR loop.
