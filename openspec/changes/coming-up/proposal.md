# Coming up: what the crew does next, and what waits on you

Owner decision (Dec 16, 2026). Home shows the past (Activity) and the present
(presence, lanes), but nothing about the future. An owner cannot see when the
next planning or standup runs, what a pending decision is waiting for, or when
the crew will act on its own. Add one "Coming up" view built only from things
the system actually schedules or enforces.

## Why

What already exists is scattered, and some of it is missing entirely. Checked
against `main` on Dec 16, 2026:

| Future fact | Where it lives today | Shown on Home? |
|---|---|---|
| Next planning and scrum (tenants) | pending `jobs` rows, `run_at` (`job-queries.ts`) | Only in the Meetings panel's "Next" line (#396) |
| Next planning and scrum (founder) | org cron schedule (`cron-schedule.ts`, drift-tested) | Same |
| Site checks, PR review passes, initiative runs | pending `jobs` rows | No |
| A question the owner has not answered | `questions.payload.decide_at`, enforced by the question sweep on every worker pass | No |
| The next reminder about a question | `asked_at` + 24 h / 72 h, same sweep | No |
| A default-yes initiative item going ahead | `decisions.proceed_after`, enforced by the founder's daily cron only | No |
| A pending proposal timing out (72 h) | `sweep_timeouts`, the founder's daily cron only | No |
| Autonomy consent running out | `autonomy_expires_at` on the manifest | Only on the autonomy card |
| A tenant job that should have run and has not | pending `jobs` row with `run_at` in the past | No |
| A founder ritual that should have run and has not | `ritual_missed` events the crew heartbeat writes (planning and standup) | No |
| A founder PR sweep that has stopped | no run record, but each sweep refreshes `ci_last_checked_at` on the open PRs it covers | No |

The last three rows matter most. The founder's PR sweeps failed for six days in
December with nothing on Home saying so. The sweeps leave no run record, so Home
reads the one trace they do leave: how old the CI status on open PRs has got.

## What changes

- A **Coming up** card on Home, beside the Activity feed (side by side on wide
  screens, so it costs no scrolling). Next 7 days. Order: things that need the
  owner, then anything overdue, then the crew's schedule, then what waits on the
  owner with no time.
- A **Schedule** page with the same items over 14 days, grouped by day, with a
  week grid toggle. It ships behind the owner's review: if it does not earn its
  place, the card alone stays.
- **Recurring checks collapse to one line** per kind: "Site checks every 10
  minutes, next 21:48".
- **Calendar subscription** appears in the UI as "Coming soon". No feed is
  built in this change.
- One loader feeds the card, the page and the Meetings "Upcoming" list, so they
  cannot disagree.

## Out of scope

- The calendar (`.ics`) feed itself. Its own change: it needs a revocable
  per-workspace token because the link leaves the product.
- Run records for the founder's cron workflows. Home reads what exists
  (`ritual_missed`, stale PR checks); adding a record per workflow run is its
  own change.
- Enforcing proposal timeouts and default-yes for tenants. Found while writing
  this; tracked separately. Until then those deadlines are not shown to tenants.
- Python or schema changes. Everything here is read from existing records.

## Impact

- `web/lib/upcoming.ts` (new loader), `web/components/home/ComingUp.tsx`,
  `web/app/hq/schedule/page.tsx`, Home layout, Meetings "Upcoming" moves onto
  the shared loader.
- Reads `jobs`, `questions`, `decisions`, `tenant_projects`. All filtered by
  tenant.
