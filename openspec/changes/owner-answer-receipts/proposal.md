# Owner answer receipts (#779)

## Why

An answer acknowledged by Decisions is not evidence that the crew used it. An
owner cannot see whether their instruction changed work, is waiting, or could
not be applied. In particular, `owner_answer_releases` recognizes an affirmative
prefix even when the owner added a condition, e.g. “release only if tests pass”.

## What changes

- Tighten the existing sprint-close release resolver first: explicit, unqualified
  yes only; no conditions inferred or evaluated from prose.
- Share the scoped, revisioned answer command with Crew Room R-2 (#752), preserving
  existing formal consent/approval/security boundaries. Record an immutable
  answer revision and bounded clarification episode.
- Persist typed **consumer effects**, not model-written claims; distinguish
  unanswered, answered/waiting, applied and could-not-apply. A command-acceptance
  receipt is not an effect receipt. Record the exact work/decision/run released.
- Permit two follow-ups total per episode, at most one crew clarification. A
  still-blocked item after the cap can file one linked fresh question.
- Decisions and the future Crew Room are projections of those same records.

## Not in scope

No beta-bar change, extra worker/scheduler, change to autonomy/caps/cadence,
blanket authorization, model calls per answer event, or UI-first simulated
receipt. Owner-only gates stay owner-only. No T-2 step 2 dependency inversion;
consumers needing frozen order proof remain dark until it exists. Dot builds;
Claude or Muse reviews, Muse controls the gate. No self-review/merge.
