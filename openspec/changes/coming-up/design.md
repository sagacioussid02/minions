# Design: Coming up

## 1. One item shape

```ts
type UpcomingItem = {
  id: string;                 // stable, for React keys and dedupe
  kind: "ritual" | "check" | "deadline" | "overdue";
  title: string;              // "Sprint planning", "Answer: which auth provider?"
  project: string | null;     // null = every project (founder schedule)
  at: string | null;          // ISO; null only for "waiting" items
  timing: "scheduled" | "deadline" | "recurring" | "overdue";
  who: "owner" | "crew";      // who acts at that time
  next: string | null;        // what follows: "a sprint proposal for you to approve"
  source: string;             // where the time comes from, shown on hover
  href: string | null;        // where to act or read more
  every?: string;             // recurring only: "every 10 minutes"
};
```

`next` is a fixed sentence per kind, never a model output and never an ETA for
work ("PR #120 fixed by Thursday" has no record behind it, so it is not an
item).

## 2. Sources

| Item | Tenant source | Founder source |
|---|---|---|
| Sprint planning, scrum | pending `jobs` (`tenantRitualStates`) | `CRON_SCHEDULES.weekly`, `.scrum` |
| Site checks, PR review, initiative | pending `jobs`, collapsed per kind | cron schedules where they exist |
| Question decided without you | `questions.payload.decide_at`, live statuses | same |
| Question reminder | `asked_at` + 24 h / 72 h, minus `nudges_sent` | same |
| Default-yes goes ahead | not shown (no enforcer for tenants) | `decisions.proceed_after`, "at the next daily check after" |
| Proposal times out | not shown (no enforcer for tenants) | `created_at` + 72 h, "at the next daily check after" |
| Autonomy consent ends | `autonomy_expires_at` when consent is active | same |
| Overdue (a job) | pending `jobs` with `run_at` older than 15 minutes, recurring kinds included | same, for any job the founder's queue holds |
| Overdue (a founder ritual) | not applicable | `ritual_missed` events from the crew heartbeat, until a later run of that ritual is recorded |
| Overdue (a PR sweep) | open PRs whose `ci_last_checked_at` is older than 6 h (hourly sync) | older than 4.5 days (twice-weekly sweeps); PRs the crew has stopped on (handed off, round cap) are left out |

**Rule: a deadline is shown only when something enforces it for that
workspace.** A time the system will not act on is not a deadline. Pending
items with no enforced time are listed under "Waiting on you since …".

## 3. Order and grouping (owner, then overdue, then crew, then waiting)

1. Owner items with a time, soonest first.
2. Overdue items, most overdue first.
3. Crew items, soonest first. Recurring checks are one row each, sorted by
   their next run.
4. "Waiting on you" items with no time, oldest first.

Grouped by day in the owner's local time on the page, labelled UTC like every
other HQ time on the card (HQ times are UTC today; keep it consistent).

Horizon: 7 days on the card, 14 on the page. Items past the horizon are
counted ("3 more later"), not hidden silently.

## 4. Home layout

The card sits beside Activity: a two-column row on `xl` screens
(Activity wider, Coming up about 360 px), stacked on smaller screens with
Coming up first, because it is shorter. At most 8 rows on the card, then
"See the schedule".

## 5. Calendar subscription

A disabled "Add to your calendar" control with a "Coming soon" label on the
card footer and on the page. It explains in one line what it will do ("Your
crew's schedule and your deadlines in Google or Apple Calendar"). No link, no
token, nothing that looks like it works.

## 5b. Numbers that must match the Python

The question reminders (24 h and 72 h after the ask) and the 72 h proposal
timeout are enforced in Python (`questions/sweep.py`, `approval/service.py`).
The web loader repeats the defaults, and `scripts/upcoming-test.cjs` reads both
Python files and fails if they differ. An operator override of the reminder
hours (`MINIONS_QUESTION_NUDGE_HOURS`) is not read by the web, so a changed
override would show reminders at the default times; the hover text names its
source so this is visible.

## 6. Honesty

- Times read "scheduled", not "will happen". A job can be retried or moved.
- A time that depends on a sweep says so ("at the next daily check after Fri
  07:00").
- A failed read shows "Could not load what's coming up" with the reason, not an
  empty list.
- An empty schedule says "Nothing scheduled in the next 7 days" and why if it
  can tell (no projects, launch off).
