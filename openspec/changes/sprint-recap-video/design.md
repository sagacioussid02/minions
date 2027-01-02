# Design: sprint recap and meeting videos

r2 (Dot's r1 red team, Jan 2): evidence-bound record with explicit
unavailable states and one pinned version (D1), access and privacy enforced
in the query and on every read (D2), durable render admission, budget and
aftermath (D4), retention lifecycle and owner opt-ins (D5), license and cost
as a fail-closed guard (D6), deterministic meeting pacing with visible
omissions (D7). Approval is per stage (D9). r3 (Dot's r2): audience scope
bound into record, render and share identity, tokens for authenticated
authorized viewers only (D1, D2); the pin is a durable row created only on an
authorized POST, with its own retention (D1, D5); authority, license and
consent re-checked at claim and at each external effect, license checked at
use, and the Stage 3 spike gated like Stage 2 (D4, D6, D7). This change stays optional and is
not a beta or delivery blocker; #846, #847 and factual HQ come first.

## D1. One pinned, evidence-bound record

The composition never queries. `buildSprintRecap()` in
`web/lib/sprint-recap.ts` returns a zod-validated `SprintRecap` record, then
the record is **pinned**: stored once with a content hash, a schema version
and `as_of`, and never mutated. The Player and any later export read the
same pinned record by hash; a newer build of the same sprint is a new
record, not an edit.

**Creation and storage.** A pin is a durable row in a new store (3-file
pattern, migration number from the owner, approved with Stage 1). It is
created only by an authorized `POST /api/sprints/[sprint_id]/recap` when an
authorized viewer presses Watch recap; a `GET` never creates or changes a
pin, and nothing schedules pin creation. Creation is atomic on the record
identity, so two presses share one pin. Pins follow the retention rules in
D5.

**Audience scope.** Viewers of one project can hold different item grants.
The record's identity includes an **audience scope digest**: the sorted ids
of every included item with its visibility class, plus the redaction
version. Every read of a pin (record, Player, export file, share) re-checks
that the subject is authorized on every included item now. If not, the
read is refused and the subject can press Watch recap again to build a pin
scoped to their own grants; an owner's pin is never served to a viewer
missing a grant. Revoking a grant later makes that viewer's reads of any pin
containing the item fail.

**Identity.** A record is keyed by the audience scope digest and the canonical tenant id, project id and
repo id, the immutable closed sprint id, the sprint's close cutoff, and the
ids and revisions of every receipt it cites (close terminal receipt, KPI
snapshot, carry-over references, retro). Display numbers and slugs are
labels only; two repos or projects with the same name never share a record.

**Section states.** Every section carries one of: `verified` (with its
evidence ids), `verified_empty` (the source was read completely and holds
nothing, e.g. no work shipped), or `unavailable` with a reason (`absent`,
`unreadable`, `partial`, `stale`, `unverified`, `not_built`). A scene shows
`verified_empty` as a plain fact ("No work shipped this sprint") and
`unavailable` as "Not available: <reason>". It never skips a section
silently in a way that implies success, and never shows unknown as zero.

| Section | Source | Rules |
| --- | --- | --- |
| Identity | `sprints` row (sprint id, display number, window, close cutoff) | Only `closed` sprints; otherwise no record |
| Shipped | close terminal receipt + fulfillments | A PR counts as shipped only if merged by the cutoff. Later fulfillments are listed separately as late, with their dates. The original floor verdict and its basis are shown; a later correction or waiver is shown beside it, never replacing it |
| Scoreboard | close KPI snapshot (`sprint-cadence-followups` 4) | Until that exists: `project_kpis` + `kpi_values` labeled **Project health (rolling)**, with the actual interval, sample count and target or "no target". Never labeled as the sprint's KPIs or as an achievement |
| Carried over | carry-over references (`sprint-cadence-followups` 3) | `not_built` until they exist |
| Crew | per-seat view (`sprint-cadence-followups` 4) | Counts only (finished, carried). No score, rank or cause inferred from counts |
| Retro | `knowledge_retros` with status `written` | Shows the retro's scope and version; stale if a newer written retro exists. A bounded digest (at most 4 lines) with "N more lines not shown". `pending` and `unverified` are `unavailable` |
| Next | the next sprint's current approved revision | Names that revision's goal. With no approved revision, the scene says "Next plan not approved yet" (provisional goal shown only if labeled provisional). Never matched by display number alone |

The video's closing frame shows `as_of` and the source revisions it cites.

Acceptance fixtures: an open sprint (no pin), an unwritten or stale retro,
owner A pins and viewer B in the same project lacks a private item in it,
a grant revoked after pinning, zero shipped vs unreadable receipts, a late merge after
the cutoff, a superseded goal revision, rolling vs window metrics, two repos
with the same name, and a retro superseded after pinning.

## D2. Access and privacy

- **Authority in the query.** Every read (record build, Player fetch,
  status, poll, file range request, download, delete, share) runs one
  authorization: the signed-in subject is authorized on the exact tenant,
  project, repo and sprint or meeting, and on each item's own visibility.
  It is enforced in the SQL (scoped joins), not after the rows are read.
  With `videos.enabled` off, the route returns 404 before any data read.
- **Safe content.** The record holds only an allowlist of fields, passed
  through HQ's existing redaction. It never holds secrets, owner-private
  notes, security findings, private repo URLs, or seat or person details
  beyond what the same viewer already sees in HQ. Text is plain text; no
  stored string becomes a URL to fetch, an asset path or code. Assets come
  only from a fixed in-repo list (theme, fonts, avatar generator).
- **Render isolation (stage 2).** The render sandbox receives only the
  pinned, sanitized record and the composition bundle: no database URL, no
  GitHub or other tokens, and outbound network limited to what the upload
  needs.
- **Sharing.** The default path has no public links. Sharing is a separate
  owner action: HQ shows a preview of exactly what will be shared, then
  issues a scoped, expiring, revocable token for that one pinned record and
  audience scope. A token works only for an **authenticated** subject who is
  authorized on every included item at the time of the read; it adds no
  access of its own. The preview copy states this. Sharing with anyone
  outside HQ's existing grants (a public audience) is out of scope and
  needs its own spec and owner confirmation of the exact sanitized public
  content.
  No raw Blob URL is ever exposed; responses are `Cache-Control: private,
  no-store` and `X-Robots-Tag: noindex`; every share and view is audited.
- **Revocation.** Turning the setting off, revoking a grant or deleting the
  project ends all access, range requests included, and cancels queued
  exports. Revocation cannot recall bytes already downloaded, and the share
  preview says so.

Tests: forged ids, an unauthorized project in the same tenant, revoked owner
or project, a record rebuilt while a share is live, secret-bearing text, and
unsafe URLs in stored strings.

## D3. The composition and Player

`web/remotion/SprintRecap.tsx` with `<Sequence>`s; Shipped lasts 3 s plus 2 s
per PR, naming at most three and counting the rest. Colors, fonts and avatars
come from the HQ theme and `lib/avatar.ts`. No music, voice, stock or
licensed assets; captions only. `components/sprint/RecapPlayer.tsx` loads
`@remotion/player` with `next/dynamic` (`ssr: false`) only on Watch recap.
The build compares shared bundle sizes and the existing pages' load metrics
against a recorded baseline. Stage 1 runs no render servers but still uses
HQ's existing hosting and database reads, so it is not described as zero
cost.

## D4. Render admission, idempotency and aftermath (stage 2)

- **Identity.** A render is unique on (tenant, project, subject, record
  hash, composition version, resolution, locale, asset revision).
- **Admission before any paid launch.** One transaction takes an atomic,
  durable claim on that identity and writes an outbox row; only the outbox
  worker creates a sandbox. Admission checks the B2 budget path (non-LLM
  Vercel spend included) with a hard ceiling per render on time, vCPUs,
  memory and estimated cost, a maximum of concurrent renders, and a
  per-project and per-operator cap. A budget hold refuses the render with a
  visible reason.
- **Consent.** Cloud processing needs the owner's explicit consent per
  project; automatic renders at sprint close need a second, separate consent
  (owner decision 1). No render is ever automatic by default.
- **Unknown outcomes.** A launch whose result is unknown (crash after
  sandbox creation, timeout) is reconciled against the sandbox and Blob
  state before any retry. Retries happen only after a verified failure, and
  are bounded. Output is accepted only with a verified digest and a playable
  file. The sandbox is always stopped; the claim is released only when it is
  proven unused; the actual cost is recorded even for aborted renders.
- **Re-checks.** Authority, license basis, consent, composition version and
  caps are checked again when the outbox worker claims the job and again
  before each external effect (sandbox creation, upload, publishing the
  file). Revocation, the setting turned off or consent withdrawn mid-job
  cancels every effect not yet made; effects possibly already sent are
  reconciled; the actual cost is recorded even on abort.
- **Reuse.** A finished file for the same identity is served only if the
  subject's permissions are current and the file's digest still matches.
- **Triggers.** A render starts only from an authorized request by a
  subject authorized on every included item, or from sprint close when the
  owner gave the separate auto-render consent. Nothing else starts one.
- **Isolation from delivery.** A render never dispatches GitHub or crew
  work, never holds a sprint clock, and sprint close never waits on a
  render.
- **Spike.** The first real paid render (to measure time and cost) needs the
  owner's separate permission.

Acceptance: two simultaneous clicks, a crash after sandbox creation, a budget
hold, the setting turned off mid-job, a deleted object and reuse, a render
with no or bad output, and cleanup of each.

Estimate, not a cap: on Vercel's published iad1 rates, 4 vCPUs fully active
plus 8 GB for 4 minutes is about $0.045 of compute and memory, before sandbox
creation, Blob, transfer, tax and any license. Rates vary by region.
Admission reserves against the current price and implies no spend authority.

## D5. Retention and lifecycle (stage 2)

- Default: exported files and their scratch are deleted after 90 days.
  Longer retention or sharing needs an explicit owner opt-in (owner decision
  3); with no decision recorded, the default applies. Nothing is kept
  indefinitely by default.
- The lifecycle pass covers finished, partial and failed files, scratch,
  orphan Blob objects, pending jobs, and project or account deletion. Each
  delete writes an idempotent receipt; a failed or unknown delete stays
  visible and is reconciled on a bounded schedule. A file is made
  inaccessible before it is deleted.
- Pinned recap records (Stage 1) follow the same default: deleted 90 days
  after their last view, or at once when the project or account is deleted,
  with the same receipts. Share tokens expire with or before the file or
  pin they point to.
- Render rows keep only the metadata needed (identity, state, digest, cost,
  timestamps), not the record's text.
- Reads of an older pinned record still check current permissions.

## D6. License and cost guard

- Remotion's free license covers companies of up to 3 people (contractors
  who operate Remotion included) and allows automated cloud renders; past
  that, automation **and** Player embedding need the Automators license.
- The feature **fails closed**: `videos.enabled` cannot be turned on until
  the owner records the license basis (free-license eligibility confirmed,
  or a Company License key added). The basis is checked **at each use**
  (playback, export, share), not only when the setting is turned on: an
  expired or withdrawn basis stops playback and export. HQ never buys a
  license; a key is stored only as a server-side secret reference and never
  reaches the browser or the record.
- Remotion sends license telemetry for each render (IP address, domain,
  production or development, video or still), per its compliance page.
  The setting screen discloses this before consent; the offline reporting
  alternative is noted for the owner to choose.
- Render counts per month come from render rows, so usage against the
  Automators minimum is visible.

## D7. Meeting video fidelity and pacing (stage 3)

- **Source.** Only completed meetings, from their stored turns, or an
  explicitly versioned snapshot. No live meeting is rendered.
- **Budget.** A deterministic global budget: at most 90 seconds and a fixed
  character budget, allocated to turns in chronological order by a stated
  rule (first turn, last turn, then each seat's longest turn, trimmed
  evenly until within budget). Speakers stay in order; excerpts are exact
  text, trimmed only at word boundaries with a visible ellipsis.
- **Honest omissions.** The video shows "N turns omitted" at each gap and a
  closing card linking the full transcript, where the viewer may see it. It
  never implies an omitted decision did not happen.
- **Scene split.** `Meeting3D.tsx` becomes `MeetingScene` (pure) plus two
  drivers: the existing `useMeetingFeed` wrapper and
  `web/remotion/MeetingRecap.tsx` on `useCurrentFrame()` through
  `@remotion/three` (`<Sequence layout="none">` inside the canvas). The live
  and replay routes keep the same visible behavior and metrics, checked
  against a baseline.
- **Accessibility.** Captions with safe handling of special characters,
  reduced motion, and a 2D fallback when WebGL fails.
- **Spike first.** drei `Html` speech cards and cloud software WebGL; if
  either renders badly, cards move to a DOM layer above the canvas for the
  video only. A cloud spike needs the same one-off owner approval, budget
  admission and teardown as a Stage 2 render; a local render needs none.

Fixtures: a 20+ seat meeting, one very long turn, missing avatar assets,
WebGL failure, captions with special characters, and live SSE ordering and
reconnect on the existing route.

## D8. Settings

`videos.enabled` (default false), `videos.license_basis` (none, free, key),
`videos.cloud_render_consent`, `videos.auto_render_at_close`,
`videos.retention_days` and `videos.sharing` live in
`src/minions/settings/` and the generated web schema, each changed through
the existing compare-and-set path with a history line.

## D9. Stages and approval

Each stage is approved, reviewed and built separately:

1. **Stage 1:** pinned recap record (a durable store) and Player. Starts
   only after the facts and contracts it reads are available (#847's
   snapshot and carry-over are shown as `not_built` until then). No MP4
   and no cloud rendering; it still uses HQ's existing hosting and database.
2. **Stage 2:** export, admission, sharing and retention. Needs owner
   decisions 1 to 3, cloud-render consent and a separate yes for the first
   paid spike.
3. **Stage 3:** the meeting video, after its spike.

No stage approval authorizes another stage, a purchase, a setting change or
any spend.
