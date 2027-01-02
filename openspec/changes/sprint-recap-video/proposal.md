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
   view (when built), the `knowledge_retros` row, and the next sprint's goal
   from `intent.sprint_goals`. Nothing is invented: a field with no source
   is absent, and its scene is skipped.
2. **A sprint recap video, played in HQ.** A Remotion composition
   (`SprintRecap`, 45 to 60 seconds, 1920x1080 at 30 fps) renders the record
   as seven scenes: title, shipped, scoreboard, carried over, crew, lessons,
   next. HQ plays it in the browser with `@remotion/player` behind a Watch
   recap button on each closed sprint. No server renders, no storage, no
   spend; Player previews are not renders under Remotion's license.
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
   when someone presses Export MP4.
2. **Public share links?** Default: no; a link always goes through HQ's
   tenant check. A public link would be a separate, explicit owner action
   per video.
3. **Retention of exported files.** Default: delete after 90 days, or when
   the project is removed.

## License

Remotion's free license covers individuals and companies of up to 3 people,
including automated renders in the cloud and customers rendering from our
templates. Past 3 people Minions needs a Company License: Remotion for
Automators, $0.01 per render in blocks of 1,000 with a $100 monthly minimum,
which also covers embedding the Player. Headcount includes contractors who
help operate Remotion on the project. See design D6.

## What stays

- No new data, no model calls, no crew behavior change. Every figure in a
  video comes from a stored row that HQ already shows elsewhere.
- Tenant scoping: every new query passes `check:tenant-scoping`.
- The 2D and 3D meeting pages behave exactly as today.
- The four safety rules, the merge gate and consent are untouched.
- Specs only in this change: no runtime code, dependency, migration, cron or
  setting changes until the owner approves the build.
