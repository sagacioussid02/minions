# One site health, read the same everywhere (#300)

Raised by the first beta user (Dec 11, 2026). Blocks the beta launch.

## Why

HQ shows the same project's site health two ways at once: **"0 / 0 Not
configured yet"** in the sidebar, **1/1 green** on the Home strip.

| Surface | What it reads | Result |
|---|---|---|
| Home "Needs you" strip | `siteTile(listSiteHealth(), loadSentryTargets())`, server-rendered | Correct: knows the target exists and its checks pass |
| Sidebar `SentryTile` | Client fetch of `/api/site-health` with `initialData: { projects: [] }`; "configured" means "has samples" | Renders "0 / 0 Not configured yet" on every load until the fetch returns, and stays there if the fetch fails. It never sees targets, so a project with a target but no samples yet also reads "not configured". |
| `/hq/sentry` | `SiteHealthPanel` + targets | Correct |

So the contradiction comes from two code paths, and one of them renders
made-up empty data first. The same pattern (a client tile seeded with empty
data instead of the server's snapshot) is a likely source of the "numbers
flicker between loads" reports (#166).

## What changes

1. **One function decides the site state.** `lib/sentry.ts` `siteTile()`
   (or a `siteState()` beneath it) is the only place that turns targets
   plus samples into a state. Every surface calls it.
2. **The sidebar tile is seeded from the server.** `app/hq/page.tsx`
   already loads `siteHealth` and `sentryTargets`. It passes them to
   `Sidebar`, as it already does for cost. No empty `initialData`.
3. **Configured means a target exists, not that samples exist.** The
   states are:
   - not set up (no target);
   - waiting for the first check (target, no samples);
   - up;
   - down;
   - certificate expiring.
4. **A failed refresh says so.** It shows "couldn't refresh, last known
   state: …". It never falls back to "not configured".
5. **Audit the other seeded tiles.** Cost, headline and questions already
   take server snapshots. Check that every client tile on HQ does, and that
   each refetch hits the same query as the server render.

## Out of scope

Site Sentry's checks themselves (#262).
