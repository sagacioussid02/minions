# Design: sprint recap and meeting videos

## D1. One record, assembled server-side

The composition never queries. `buildSprintRecap(sql, tenant, project,
sprintId)` in `web/lib/sprint-recap.ts` returns a zod-validated
`SprintRecap` record (schema beside the other schemas in `lib/schemas.ts`):

| Field | Source | When absent |
| --- | --- | --- |
| `project`, `sprint_number`, `window` | `sprints` (display_number, window_start, window_end) | Never: no closed sprint, no recap |
| `shipped[]` (number, title, url) | close receipts + `sprint_close_fulfillments` | Scene skipped |
| `kpis[]` (label, value, target, met) | the close KPI snapshot (`sprint-cadence-followups` 4); until built, `project_kpis` + `kpi_values` for the window's last day, marked `source: "daily"` | Scene skipped |
| `carried[]` (title, original sprint) | carry-over references (`sprint-cadence-followups` 3) | Scene skipped |
| `seats[]` (seat, finished, carried) | per-seat view (`sprint-cadence-followups` 4) | Scene skipped |
| `retro` (lines, lessons) | `knowledge_retros` with status `written` | Scene skipped; a `pending` or `unverified` retro is never shown as written |
| `next_goal` | `intent.sprint_goals` for the next sprint number | Scene skipped |

Only closed sprints get a recap. The record carries `as_of` and the source of
each section, and the video's last frame prints `as_of`.

## D2. The composition

`web/remotion/SprintRecap.tsx` with `<Sequence>`s; scene length is fixed
except Shipped (3 s plus 2 s per PR, at most three PRs named, the rest
counted). Colors, fonts and avatars come from the existing HQ theme and
`lib/avatar.ts`, so a seat looks the same as on the roster. No stock music or
third-party assets.

## D3. Playing in HQ

`components/sprint/RecapPlayer.tsx` loads `@remotion/player` and the
composition with `next/dynamic` (`ssr: false`) only when Watch recap is
pressed, so the shared bundles for `/hq`, `/hq/sprint` and `/hq/meetings`
do not grow (checked in the build, as `meeting-room-3d` does for three.js).
The record is fetched from `GET /api/sprints/[sprint_id]/recap`, which
checks the tenant and returns 404 with `videos.enabled` off.

## D4. MP4 export (stage 2)

`POST /api/sprints/[sprint_id]/recap/render` starts a detached
`renderMediaOnVercel()` in a Vercel Sandbox and records a render row
(tenant, project, subject, record hash, state, blob path, created_at) in a
new store following the 3-file pattern. The client polls
`getRenderProgress()` through HQ. The output goes to a private Blob; `GET
.../recap.mp4` checks the tenant and streams it. The same record hash reuses
an existing file instead of rendering again. A daily pass deletes files
past retention (owner decision 3). Cost per 60 s 2D recap is estimated at
about $0.04 on Vercel Pro rates (4 vCPU, 8 GB, about 4 minutes); the first
export PR measures one real render and records it here.

## D5. The 3D meeting video (stage 3)

`Meeting3D.tsx` is split into `MeetingScene` (pure: meeting, revealed turn
index, seconds into the turn, reduced motion) and the two drivers: the
existing live/replay wrapper on `useMeetingFeed`, and
`web/remotion/MeetingRecap.tsx`, which maps `useCurrentFrame()` to a turn
and a time using the room's typewriter speed (95 characters a second, at most
700 characters a turn). Meetings longer than 90 seconds keep the first and
last turns and each seat's longest turn. The scene renders inside
`@remotion/three`'s `ThreeCanvas`; `<Sequence layout="none">` inside it. The
live route must behave exactly as today (same feed, same latency).

Risk tested first: drei's `Html` speech cards and cloud software WebGL
(`swangle`). If either renders badly, speech cards move to a Remotion DOM
layer above the canvas for the video only.

## D6. License guard

While the free license applies (3 people or fewer, contractors included), no
license key is needed. The render route reads an optional
`REMOTION_LICENSE_KEY`; the setting screen notes that a Company License
(Automators) is needed past 3 people. Renders per month are countable from
the render rows, so the owner can see usage against the $100 minimum.

## D7. Stages and flags

1. **Stage 1:** recap record + Player, behind `videos.enabled` (default
   false). No server renders.
2. **Stage 2:** MP4 export and the share route, behind the same setting and
   owner decisions 1 to 3.
3. **Stage 3:** the `MeetingScene` split and the 3D meeting video.

Each stage is its own set of small PRs, each reviewed by Dot, and merged by
the owner.
