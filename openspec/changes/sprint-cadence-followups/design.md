# Design: sprints on time, answers followed up

## D1. One window

A sprint's window is computed once, at the start transition, from the
approval (or start) time and the project's effective
`planning_cadence_hours`, and stored on the `sprints` row. The decision
payload's `close_window_*`, the close jobs, the floor, the KPI judgment and
HQ all read that one value. A disagreement between the stored window and
any scheduled job is a `said_vs_did` fact (team-resilience) and is repaired
by rescheduling the job, never by re-judging a closed sprint silently
(sprint-window-correction keeps its own versioned corrections).

## D2. Close at window end

Unchanged in mechanism: the close pass's end visit writes the terminal
receipt at window end. New: it runs whether or not any task finished, and
the terminal receipt alone releases planning (no "in flight" block past the
window). Inside the window, the existing in-flight rule stands, so a sprint
is not cut short.

## D3. Plan ahead

The planning opportunity opens at `window_end - lead`, with `lead` a
project setting (default 24 h for a weekly cadence, one quarter of the
window for shorter ones). The proposal is drafted then and asked of the
owner. `planning_blocker`'s in-flight branch does not apply to this early
draft; its pending-proposal branch still prevents a second concurrent draft.

At the boundary:
- **approved:** the new sprint starts at the boundary;
- **not approved (owner decision 1 = yes):** the sprint starts with the
  items the existing policy (`approval/policy.py`) auto-approves; the
  remaining items stay pending inside it with their own approval, and start
  when approved. HQ shows "started on time, N items waiting on you";
- **not approved (owner decision 1 = no):** the boundary waits, recorded as
  *waiting on owner* (not crew failure), and the proposal does not time out
  into a gap: it stays pending and is re-sent once at the boundary.

## D4. Carry-over

At the terminal visit, every item of the closing sprint that is not merged
or legitimately ended is carried to the next sprint through
`SprintLifecycle.record_carryover` (T11), after its old claim is
relinquished. The item keeps `original_sprint_id`; the closing sprint's
floor and KPIs count it as missed; the next plan lists it under "carried
over" and must decide to keep, reshape or drop it, with a reason. An item
carried twice is raised to the team (team-resilience `churn`).

## D5. Retro into the next plan

The terminal visit writes the sprint's KPI judgment and a retro for every
project in scope (cohort or all, owner decision 2), through the K-4 retro
store. The next plan's prompt includes that retro and the carried items,
and the plan records, per lesson presented, whether it was applied (K-5
states). A plan that ignores a presented lesson says why.

## D6. Answer follow-up

Every answered question is bound through the owner-answer-receipts episode
(#779 A2a), made live:

| Answer | Consumer effect | Reply to the owner |
|---|---|---|
| matches a typed option with a consumer | carried out once, receipt | "Done: <what>, <link>" |
| matches an option whose effect is the next plan | queued on that plan | "Queued for Sprint N's plan on <date>" |
| free text | none yet | clarifying offer with typed options, quoting it |
| no consumer exists for what it asks | none | "Can't: <why>; you can <step>" |

The reply is posted on the question itself (HQ and the approval email
thread) within one scheduler tick. A queued answer gets a second reply when
its plan consumes it. Effects are at most once per answer revision; a
possibly-sent effect is reconciled before retry.

## D7. Merge answers

An explicit merge answer ("merge", "merge it", "yes, merge") on a question
bound to one PR and head becomes the typed merge ruling (clean-sprint-unblock
D-A) and goes through the normal merge path when `settings/permit.py:may`
permits `merge_pr` for the project at the PR's risk. If the PR is a draft
and the ruling is permitted, the PR is marked ready as part of the same
path. If consent does not permit a crew merge, the reply says so and links
the PR; nothing merges. An answer about an older head is withdrawn and
re-asked, as today.

## D8. Acceptance

- A sprint with unfinished work at window end closes on time; the next
  sprint starts at the boundary with the items carried and the KPI miss
  recorded on the old sprint.
- A stored window and its close jobs always agree; a one-hour frozen window
  under a weekly cadence is detected and the jobs follow the stored window.
- An unapproved plan at the boundary follows the owner's decision 1 exactly;
  a proposal never times out into a sprint-less gap.
- Every answer in the Jan 2 sample (six answers) would have produced one of
  the four replies, and "Can you merge this one?" would have produced either
  a merge through the gate or a reply explaining why not.
- The next plan cites the last retro's lessons and the carried items.
