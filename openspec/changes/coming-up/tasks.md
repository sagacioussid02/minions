# Tasks: Coming up

One PR per task, each based on `main`.

- [ ] **1. Loader** (`web/lib/upcoming.ts`)
  The `UpcomingItem` shape, every source in design section 2, the enforcer
  rule, overdue detection (jobs, missed founder rituals, stalled PR sweeps),
  recurring collapse, ordering, the horizon count, and the drift test against
  the Python numbers.
  Pure derivations tested in `scripts/upcoming-test.cjs`; the reads are
  tenant-scoped and return null on failure.

- [ ] **2. Coming up on Home**
  The card beside Activity (side by side on wide screens), 8 rows, owner items
  first, "Waiting on you" list, the "Coming soon" calendar control. The
  Meetings "Upcoming" list and the meetings panel's "Next" line move onto the
  loader. Depends on 1.

- [ ] **3. Schedule page** (`/hq/schedule`)
  14 days grouped by day, project filter, week grid toggle, the same "Coming
  soon" control. Reviewed by the owner before it is linked from the sidebar;
  dropped if the card is enough. Depends on 1.

## Later (own change)

- Calendar subscription: a per-workspace `.ics` feed behind a revocable token.
- Enforce proposal timeouts and default-yes for tenants, then show those
  deadlines to them.
