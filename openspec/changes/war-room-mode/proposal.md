# War Room mode: a time-boxed, prioritised push on one outcome

Issue #178. Requested by the owner (Dec 4, 2026) after a same-day war-room
push on Minions itself. Originally gated until after the Dec 15 beta; the
owner lifted the gate on Dec 14 and asked for it to be built with its UI.

## Why

The crew works one serial queue on a weekly clock. That is right for steady
progress and wrong for a push: when the owner needs one outcome by a deadline
("checkout works end to end by Friday"), every other ticket competes with it,
blockers wait for the next scrum, and the owner hears about progress once a
day at best. Today the only way to run a push is for the owner to drive it by
hand.

## What changes

- **The owner declares a war room** on one project: a one-line outcome and a
  time box. Nothing else to configure. It ends when the owner ends it or the
  time box runs out, and switching it off restores the weekly cadence.
- **HQ shows it everywhere**: a banner on every console page with the
  outcome, the time left, and the P0/P1 counts; an owner control to declare
  and end it.
- **Priority labels**: while a war room is live, new work on its project is
  labelled `P0 war-room` (the declared outcome), `P1` (its blockers), or `P2`
  (everything else, paused by default). Labels show in HQ and as GitHub
  labels `minions:p0-war-room`, `minions:p1`, `minions:p2`.
- **Fan-out**: independent P0/P1 workstreams run in parallel instead of one
  serial queue.
- **Tight cadence**: re-plan on every merge and every blocker, not the weekly
  clock; an owner digest at least twice a day, in the form *what shipped /
  what is blocked / what needs you*.
- **Blockers escalate immediately** with the exact owner action needed.
- **Meaningful-work bar**: agents file only what moves the outcome;
  drive-by findings go to a parking-lot list the owner sees after.
- **Guardrails unchanged**: draft PRs only, the owner merges, spend caps
  enforced.

## Out of scope (v1)

- More than one war room per tenant at a time.
- Auto-merge, and anything that weakens the four safety rules.
- Cross-project war rooms.
