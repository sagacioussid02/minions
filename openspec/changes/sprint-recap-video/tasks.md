# Tasks

Nothing here starts until the owner approves the build. Each stage is small
PRs, each reviewed by Dot and merged by the owner.

## Stage 1: recap record and Player (no server renders)
- [ ] 1.1 `videos.enabled` project setting, default false, in `src/minions/settings/` and the generated web schema (D7)
- [ ] 1.2 `SprintRecap` zod schema and `buildSprintRecap()` from stored rows, with tests: full sprint, sprint before the close snapshot, unwritten retro, open sprint, other tenant (D1)
- [ ] 1.3 `GET /api/sprints/[sprint_id]/recap`, tenant-checked, 404 with the setting off (D3)
- [ ] 1.4 Add `remotion` and `@remotion/player`; `SprintRecap` composition (D2)
- [ ] 1.5 Watch recap button and lazy `RecapPlayer`; shared bundles unchanged (D3)

## Stage 2: MP4 export (owner decisions 1 to 3)
- [ ] 2.1 Render store (3-file pattern; migration number from the owner) (D4)
- [ ] 2.2 Vercel Sandbox render with `@remotion/vercel` into private Blob; progress polling; reuse by record hash (D4)
- [ ] 2.3 Tenant-checked file route; retention pass (D4)
- [ ] 2.4 Measure one real render's time and cost and record it in D4

## Stage 3: 3D meeting video
- [ ] 3.1 Spike: `Html` speech cards and `swangle` in a cloud render (D5)
- [ ] 3.2 Split `Meeting3D.tsx` into `MeetingScene` plus drivers; live route unchanged (D5)
- [ ] 3.3 Add `@remotion/three`; `MeetingRecap` composition; Play as video button (D5)
