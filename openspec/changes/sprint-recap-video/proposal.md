# Sprint recap and meeting videos (Remotion)

## Why

> "Sprint recap and 3d meetings could leverage this." (owner, Jan 2)

HQ already stores everything a sprint recap needs (the sprint row, merged
PRs from the close receipts, KPIs, the retro) and already replays crew
meetings in a 3D room (`meeting-room-3d`). Owners read these as pages and
tables today. A short video of a closed sprint, or of a meeting, is easier to
take in and to pass on, and Remotion can build one from the same data, as
React components, with no new data and no model calls.

## What changes

1. **A recap record.** `web/lib/sprint-recap.ts` assembles one typed JSON
   record for a closed sprint from stored rows only: the `sprints` row, the
   close receipts and fulfillments (merged PRs), the KPI snapshot
   `sprint-cadence-followups` writes at close (today's `project_kpis` and
   `kpi_values` until that exists), carry-over references and the per-seat
   view (when built), the written retro, and the next sprint's current
   approved revision. The record is pinned by hash and never mutated, and
   each section is verified, verified empty, or unavailable with a reason,
   so a video never implies success from missing data (design D1).
2. **A sprint recap video, played in HQ.** A Remotion composition
   (`SprintRecap`, 45 to 60 seconds, 1920x1080 at 30 fps) renders the record
   as seven scenes: title, shipped, scoreboard, carried over, crew, lessons,
   next. HQ plays it in the browser with `@remotion/player` behind a Watch
   recap button on each closed sprint. No MP4 and no cloud render; the
   pinned recap record is stored (a new store) and HQ's existing hosting
   serves it. Player previews are not renders under Remotion's license.
3. **MP4 export, on request.** (Later stage.) An Export MP4 button renders
   the file on Vercel Sandbox with `@remotion/vercel` into a private Vercel
   Blob, and HQ serves it through a tenant-checked route. Nothing renders at
   sprint close unless the owner turns that on.
4. **A 3D meeting video.** (Later stage.) The scene inside `Meeting3D.tsx`
   becomes a pure component driven either by `useMeetingFeed` (the live
   route, unchanged) or by Remotion's frame counter through
   `@remotion/three`. The video replays the meeting's stored turns with
   captions only; text-to-speech stays deferred as in `meeting-room-3d`.
5. **Off by default.** A new project setting, `videos.enabled` (default
   `false`), gates every button and route. With it off, HQ is unchanged.

## Owner decisions (all default to deny)

1. **Render automatically at sprint close?** Default: no; renders happen only
   when someone presses Export MP4, and only with cloud-render consent.
2. **Share links?** Default: none. Sharing is a separate owner action per
   pinned record: a preview of exactly what is shared, then a scoped,
   expiring, revocable token (design D2).
3. **Retention of exported files.** Default: delete after 90 days, or when
   the project is removed. Longer needs an explicit opt-in (design D5).
4. **License basis.** The feature stays off until the owner records
   free-license eligibility or adds a Company License key (design D6).

Each stage is approved separately (design D9). This change is optional and
is not a beta or delivery blocker.

## License

Remotion's free license covers individuals and companies of up to 3 people,
including automated renders in the cloud and customers rendering from our
templates. Past 3 people Minions needs a Company License: Remotion for
Automators, $0.01 per render in blocks of 1,000 with a $100 monthly minimum,
which also covers embedding the Player. The feature fails closed until the
owner records the license basis. Headcount includes contractors who
help operate Remotion on the project. See design D6.

## What stays

- No new data, no model calls, no crew behavior change. Every figure in a
  video comes from a stored row that HQ already shows elsewhere.
- Tenant scoping: every new query passes `check:tenant-scoping`.
- The 2D and 3D meeting pages behave exactly as today.
- The four safety rules, the merge gate and consent are untouched.
- Specs only in this change: no runtime code, dependency, migration, cron or
  setting changes until the owner approves the build.
