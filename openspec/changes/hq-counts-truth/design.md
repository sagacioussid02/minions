# Design: HQ counts — one source of truth

## Context

This design rests on code read at `sagacioussid02/minions` main
`777e91f3`, the Dec 30 on-surface RCA (`hq-on-surface-rca-2026-12-30.md`,
code-verified at `2f84e335`), and the Dec 29 inconsistency inventory.
Where the RCA and current main differ, current main governs and the
difference is noted.

The count surfaces, as they stand:

- **PR counts.** `headlineCounters()` (`web/lib/queries.ts`) sets the
  sidebar's "Open PRs" to `openPrSummary(prs).confirmedOpen` — only PRs
  passing the sync-confirmation predicate — while `listOpenPrs()` (the
  PRs page) returns every listed row, confirmed or not. Two predicates,
  one label (RCA item 2). The same function derives merged timestamps
  through `pr-verification.ts`'s `reconcileMerges`, and watch runs have
  reported "merged today" figures in periods where GitHub records no
  merges — the merged-in-window count is a separate definition from the
  open count and shares its surface without sharing its snapshot.
- **The Meetings page carries no PR counter of its own.** The only PR
  number a Meetings viewer sees is the layout sidebar's headline
  counter, fed by server seed and `/api/headline` polling. "The
  Meetings PR count disagrees with the PRs page" is therefore the
  headline counter disagreeing — which is precisely why a per-page fix
  cannot work and a per-count one can.
- **NEEDS YOU.** The headline is computed in `web/lib/lively-home.ts` as
  `pendingTotal + questions.total`. `web/lib/questions-waiting.ts`
  computes `total` over non-merge questions and publishes merge
  requests as a **distinct field** (`mergeRequests`). The definition is:
  the total counts pending approvals and waiting questions; merge
  requests are a separate published count, not a summand. The strip in
  `web/lib/needs-you.ts` nevertheless renders merge requests as a
  waiting-on-you part beside the other two, so the displayed parts sum
  to more than the headline (35 shown, parts 2 + 33 + 6 = 41). The
  number is right; the presentation invites a reader to "fix" it.
- **Sentry.** One page merges two inventories under the word "sites":
  probe samples (`listSiteHealth()` over `site_health_samples`, folded
  with manifest-declared checks by `mergeDeclaredChecks()` in
  `web/lib/sentry.ts`; the tile's "N sites up" is literally the sampled
  project count) and monitoring targets (`loadSentryTargets()`, where a
  target counts as monitored only when its URL came from deployment
  discovery, `monitoredUrl()`). Both can be true at once; the page never
  distinguishes them. The `/api/site-health` response carries no
  provenance at all (RCA item 3).
- **Crew and roster.** There is no canonical crew count. `headlineCounters()`
  counts distinct (project, role) pairs with an activity event in the
  last 5 minutes; `listActiveAgents()` synthesizes agents as distinct
  (project, role) pairs seen over 30 days across `activity_log`,
  `cost_log` and payload arrays, and the Roster renders a non-dormant
  subset over that total ("51 of 70"); Home's presence strip folds the
  same list by person; `web/lib/crew-dashboard.ts` counts rows of the
  `agent_profiles` registry; the jobs panel counts queue rows. At least
  four derivations, three units (seats, people, profiles/jobs), three
  windows (90 seconds, 5 minutes, 30 days), one word: "crew" (RCA
  item 4; #791, partially addressed by #797 for Home/Roster).
- **Questions count vs list.** The waiting count is server-side and
  canonical (`waitingQuestionCounts()`); the Decisions page's list is
  client-only, renders `null` while loading, and its route parses every
  row with an all-or-nothing schema — one malformed row 500s the whole
  inbox while the count keeps reading 33 (RCA item 6).
- **Provenance exists for exactly one response.** `/api/cost` carries
  `web/lib/cost-provenance.ts` (deployment, commit, db label, tenant
  fingerprint, request id, `source_at`, ledger rows), and A1 adds its
  serve receipt and fence. No count response carries anything
  comparable, so two count readings cannot even be shown to be readings
  of the same state.

The Dec 19 one-source-of-truth design already decided the principles
this change applies: one canonical definition per domain (its D5), and
copies may be absent but never substituted (its D6). Its fixed surfaces
— one cost snapshot, one waiting definition, one PR list — are the
surfaces that now agree. C2 is that program finished for counts, plus
the identity and evidence machinery A1 built for spend.

## Goals

- Every count an owner can see has exactly one definition, one computing
  code path, one authoritative store, and one owner surface — recorded
  in a registry that is part of the repo, not tribal knowledge.
- Any two count readings can be compared mechanically: each carries the
  identity of the snapshot it was read from.
- A surface can never silently publish a number that disagrees with the
  canonical read of the same snapshot.
- A correct-by-design count is never "fixed": its definition is
  published where the number appears, so the next reader can reconcile
  it instead of repairing it.
- A future flip claim can be settled — or honestly labelled
  unverifiable — from captured evidence, with no layer blamed before
  the evidence isolates it.

## Decisions

### D1. The definitional registry is the contract

A versioned registry (a document in this repo plus the constants the
code reads) holds one entry per published count:

- **count id** — stable, e.g. `prs.open.confirmed`, `prs.open.listed`,
  `needs_you.total`, `needs_you.merge_requests`,
  `sentry.probed_projects`, `sentry.monitored_targets`,
  `crew.seats_active_5m`, `crew.seats_seen_30d`, `crew.people_present`,
  `crew.profiles_registered`, `questions.waiting`, `prs.merged.window`.
- **definition** — one sentence, in the owner's vocabulary, stating
  exactly what is counted and what is excluded.
- **authoritative store and the single computing path** — table(s) and
  the one function that computes it (e.g. `openPrSummary` for the
  confirmed count, `waitingQuestionCounts` for waiting questions).
- **unit and window** — PRs, people, seats, sites; the exact window
  (5 minutes, 30 days, a named calendar period) or "at the snapshot".
- **scope** — tenant, and repo or project set where the count is
  repo-bound.
- **owner surface and allowed labels** — the surface that owns the
  number, and the exact label text it may appear under. A count may
  appear on other surfaces only by reading the canonical value, under
  its registered label.
- **looks-like notes** — for correct-by-design counts, the apparent
  contradiction a reader will meet and why it is not one (see D5).

Two different definitions under one label is a defect by rule, whether
or not the numbers currently agree. Two definitions may coexist only
under distinct labels: "8 listed · 3 confirmed" is honest; "Open PRs: 3"
beside a list of 8 is the defect this change removes.

### D2. One canonical read model per count

Each registry count is computed by exactly one code path against its
authoritative store, in the pattern the already-fixed surfaces proved:
one snapshot query in `web/lib/runs.ts` for spend, one waiting
definition in `web/lib/questions-waiting.ts`, one PR list behind
`openPrSummary`. Surfaces consume the canonical value; a surface that
needs a different number registers a different count (D1) instead of
re-deriving this one.

Derived and materialized copies are permitted only as labelled
projections: they carry the snapshot identity (D3) of the canonical
read they were taken from and the word or marker that says they are a
copy. Replay's as-of queries (`web/lib/queries-asof.ts`) are the
standing example — they are approximations of a past Floor by their own
docstring, and under this design they publish as approximations with
their as-of, never as the live count. A client-retained "last known"
payload (the Sentry panel deliberately keeps showing last known samples
across a failed refetch) is a derived copy: it renders with its original
snapshot identity and its age, or not at all.

### D3. Every count carries its snapshot identity

Every response that carries one or more registry counts carries a
counts-provenance block, generalizing `web/lib/cost-provenance.ts`:

- `tenant_fp` — the same opaque fingerprint the cost provenance uses;
- `scope` — the repo or project set the counts are bound to, in
  canonical form (a count bound to one repo is never compared against
  a count bound to the tenant);
- `source_at` — the database clock at the read;
- `snapshot_id` — an id for the read itself: a digest over the tenant
  fingerprint, the scope, `source_at`, the registry version, and the
  canonical per-count vector (count id → value), computed the way A1's
  aggregate digest is computed for spend (canonical encoding, sorted
  identities, versioned);
- `deployment_id`, `commit`, `request_id` — as in cost provenance;
- per count: its count id and the registry version of its definition.

Two readings with the same `snapshot_id` are readings of the same
state; if their values differ, the defect is in a serving layer, and
the fence log (D4) plus the serve receipt (D6) say which response
carried it. Two readings with different snapshot ids are not yet a
contradiction — they are two states, and any claim about them follows
the evidence protocol (D6). No migration: like A1's F2 receipt, the
block is computed per response and the receipt is a structured log
line; a durable store needs Sidd's yes on a migration number.

### D4. The serve-time fence for counts

A counts response is assembled from the canonical read model in one
snapshot — the counts in a single response come from a single read, so
a response can never mix a sidebar read from one moment with a list
read from another (the `AwayDigest` hazard in RCA item 5, where digest
parts were re-derived from a client poll of a different snapshot than
the server-rendered strip).

Where a surface still computes a value of its own during migration, the
fence compares it, per count id, against the canonical value from the
same snapshot before serving:

- **agree** — serve, with the snapshot identity attached.
- **disagree** — serve the canonical value, mark the response degraded
  for that count, and write one fence log line naming the surface, the
  count id, both values and the snapshot id. The disagreeing value is
  never served, silently or otherwise.
- **canonical read fails** — serve that count as unavailable. Never a
  retained stale value presented as current, never an invented zero.
  Unrelated counts in the same response keep working.

This differs from A1's fence in one deliberate way: for spend, the
fence refuses the figures because the outgoing body may not have come
from the checked assembly path at all. For counts, the canonical read
is in hand in the same request, so the honest response is the canonical
value with the disagreement on the record — refusing would hide a true
number to punish a false one. What the two fences share is the
invariant: a value that disagrees with the same-snapshot canonical read
is never served as if it were true.

### D5. Correct-by-design counts are published with their definitions

The registry's looks-like notes are not documentation garnish; the
owner surface renders the definition, or a faithful short form of it,
where the number appears, whenever two published counts can be mistaken
for summands of each other or for the same count. The standing entries:

- **NEEDS YOU total** = pending approvals + waiting questions. Merge
  requests are a separate published count (`needs_you.merge_requests`),
  deliberately not a summand — `questions-waiting.ts` already computes
  them apart, because a pending merge prompt is not proof its PR is
  still ready. The strip must present merge requests as a separately
  tracked figure, not as a third part of the total, so the parts a
  reader sees reconcile with the headline by construction. The total
  does not change; the presentation stops inviting the repair.
- **Open PRs, confirmed vs listed.** Both are legitimate; they publish
  under distinct labels everywhere, including the sidebar that appears
  on the Meetings page. A mid-sweep reading that drops confirmations
  shows up as the confirmed count moving, under its own label, never
  as the list's number changing.
- **Sentry's two inventories** publish as "probed projects" (samples
  exist) and "monitored sites" (deployment-discovered targets) — two
  counts, two labels, one page, no shared word.
- **Crew numbers** publish as the distinct counts they are — seats
  active in a stated window, people present, profiles registered,
  jobs by queue state — each under its own label with its window in
  the label or beside it. No surface calls any one of them simply
  "the crew" without its qualifier.

A count whose definition a reader cannot discover from the surface or
the registry is treated as unpublished: it is registered and labelled
before it is shown again.

### D6. The evidence protocol for flip claims (Dot's acceptance rule)

A claim that a layer invented, dropped or altered a count is settled
only when four artifacts are captured together and bound to each other:

1. **the raw response** — bytes, sha256, headers and fetch path, under
   A1's F1 capture discipline (a retelling without raw bytes is a
   transcription and settles nothing);
2. **the rendered surface as displayed** — the card or list the owner
   saw, with its label, captured as displayed (not reconstructed from
   the response);
3. **the correlated serve receipt** — the serving side's record for the
   same request id: A1's F2 receipt where the surface is a spend
   surface, and the counts serve receipt this change adds (one
   structured log line per counts response, keyed by request id,
   holding deployment, commit, tenant fingerprint, scope, snapshot id,
   registry version and the per-count vector's digest — no raw tenant
   ids or secrets);
4. **the same-snapshot canonical identifiers** — tenant fingerprint,
   exact repo or scope, the read's `source_at` and `snapshot_id`, and
   the registry version of each disputed count's definition.

Comparisons report in A1's vocabulary: **match** (the rendered and
served counts equal the canonical read of the identified snapshot),
**diverged** (the artifacts are bound and complete, and a value
differs — this shows divergence at an identified serving step, not yet
a culprit), or **unverifiable** (any artifact missing, snapshots not
comparable, or retention lapsed). A missing receipt is never proof a
response was not ours. And the rule Dot set for this change: **no
layer is blamed — not the read model, not a surface, not a sync, not
an outside assembler — until the four artifacts isolate it.** A claim
filed without them is recorded as an observation, labelled as such,
and the watch keeps collecting; it does not open a repair against a
guessed layer.

### D7. Count and list are one read

Where a count counts a list the owner can open (waiting questions,
open PRs, merge requests), the count and the list's first page come
from the same canonical read in the same snapshot, and the list
renders server-side first, with client polling as refresh only. A
malformed row degrades to a marked row in the list and is excluded
from the count by the count's own predicate — it never blanks the
list, and it never leaves the count counting rows the list cannot
show. This closes RCA item 6 as a class, not as a page fix.

## Risks

- **Registry drift.** A registry that code does not read becomes
  fiction. Mitigation: the registry version is stamped on every counts
  response (D3), and a count id used by a surface but absent from the
  registry fails the tenant-scoping-style check suite, the way
  unregistered routes do today.
- **Fence noise during migration.** Surfaces that still derive their
  own values will disagree legitimately at snapshot boundaries until
  they consume the canonical read. Mitigation: the fence compares
  within one snapshot only (D4), and migration is per surface (below),
  so noise is bounded to the surface being migrated and is itself the
  migration's evidence.
- **Snapshot id overclaim.** A digest over the served vector proves
  two responses carried the same vector; it does not prove the vector
  was true. Truth comes from the canonical read against the
  authoritative store and, for disputes, from the evidence protocol —
  the same limit A1 states for its digest.
- **Scope creep into definitions.** Every historical disagreement will
  tempt a definition change ("just include merge requests"). That is
  out of scope by the proposal's terms; the registry records the
  temptation as a definition-change proposal for the owner, and C2
  proceeds with the definition as registered.

## Migration

No big-bang. Order follows observed harm, and each step leaves every
surface working:

- **K0 — Inventory.** Enumerate every count on every HQ surface with
  its current code path, starting from the Dec 30 RCA and the Dec 29
  inventory, re-verified at current main. The inventory names, per
  count, the candidate registry entry or the duplication it collapses
  into.
- **K1 — Registry and read model for PR and merge counts** (the 6-vs-21
  and merged-today class): `prs.open.confirmed`, `prs.open.listed`,
  `prs.merged.window` behind `openPrSummary` / the list / the
  `pr-verification` merge read model; distinct labels on the sidebar
  and the PRs page.
- **K2 — Snapshot identity and serve receipts** for counts responses,
  headline first, then site-health, roster/crew and meetings; the
  fence in observe mode (log only) for one step, so disagreements are
  collected before any surface is marked degraded.
- **K3 — NEEDS YOU presentation:** the total unchanged; merge requests
  presented as the separate count they are; the definition rendered on
  the strip; a test that the headline equals the sum of the parts it
  displays as parts.
- **K4 — Sentry inventories:** two counts, two labels; the tile counts
  only its registered inventory; site-health responses carry counts
  provenance; retained "last known" payloads carry their snapshot
  identity and age.
- **K5 — Crew and roster:** the surviving derivations registered as
  distinct counts with windows in their labels; every surface reads
  the canonical model (folding in what #797 began for Home/Roster);
  the 5-minute counter labelled as the event count it is.
- **K6 — Decisions count/list unification** under D7, and the fence
  switched from observe to enforce per surface as each migration step
  lands.

Each step follows the usual triangle (build, red team, gate), and no
cure is claimed until repeat live watches pass under the evidence
protocol. Spend surfaces are touched only where a response mixes spend
and counts; the counts in such a response follow this design and the
spend figures remain A1's.
