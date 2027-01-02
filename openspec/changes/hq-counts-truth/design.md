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
  inbox while the count keeps reading 33 (RCA item 6). Note what the
  count's predicate actually decides: eligibility to wait is a property
  of the item, not of its rendering — a row can be unrenderable and
  still be a genuinely waiting question, so any fix that lets the
  display schema vote on the count has changed the definition, not
  repaired the page (D7).
- **Decisions' dossier header.** The Decisions surface can show a
  dossier-only state — "1 dossier approval" above a global "Nothing
  waiting on you from the crew" (Dot's Jan 1 UX pass, recorded on
  #831). The dossier approval is a real pending record; it is not
  evidence of an open PR, and the global empty-state copy claims the
  whole surface while describing only sprint/work waiting. The copy's
  scope is the defect (D5, D7).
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
- **authoritative inclusion rule** — the predicate that decides
  membership, stated against the authoritative store, including the
  identity an item is counted under (for PRs, the normalized
  repo-plus-number, never the number alone — the same number in two
  repos is two items), the freshness the confirming evidence must
  carry, and the timestamp a window is measured from (for merges, the
  actual merge timestamp, never a sync or event timestamp). See D8.
- **change watermark and comparability** — the concrete authoritative
  generation or change marker the count's source snapshot is taken
  from (D3), the membership-affecting input classes that marker
  covers (its completeness), and whether the count is comparable
  across requests at all: a count whose store cannot supply a
  trustworthy change watermark is registered **not comparable**, and
  cross-request disputes about it report unverifiable by rule (D6).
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

### D3. Every count carries its snapshot identity — and its evidence

Identity has two halves that r1 conflated and this design separates:
the identity of the **evidence read**, and a digest of the **answer
computed from it**. A digest that includes the answer cannot detect a
wrong answer — different values from the same evidence would simply
mint different ids and be filed as "two states", which is precisely
the contradiction this change exists to catch.

**Source snapshot identity** — comparable across surfaces, and the
only thing comparability is ever claimed from. Per response, and per
count where counts in one response read different sources:

- `tenant_fp` — the same opaque fingerprint the cost provenance uses;
- `scope` — the tenant, project and repo set the counts are bound to,
  in canonical form (a count bound to one repo is never compared
  against a count bound to the tenant);
- the **source snapshot** — the count's change watermark (below): a
  generation or change marker over the count's membership-affecting
  inputs, as the authoritative store names it. `source_at` (the
  database clock at the read), the request id and the read's
  wall-clock time are carried as provenance fields of the response;
  none of them is the snapshot, an input to it, or evidence of
  sameness or difference;
- `window` — the explicit window or cutoff the count was computed
  over, in the registry's terms (D8);
- `registry_version` — the version of each count's definition;
- `deployment_id`, `commit`, `request_id` — as in cost provenance.

The watermark is defined over the count's **whole
membership-affecting input set**, not over whichever feed happens to
carry a generation counter. Verified at current main for the PR
counts: `openPrRows` (`web/lib/queries.ts`) derives its rows from
engineer runs, dossier observations, decisions, and the tenant
project manifest's project-to-repo binding, and a newer verified
closed observation suppresses a stale open — so a PR-sync generation
alone misses a pure manifest or decision change, and two readings
stamped with the same sync generation can be readings of different
membership. The source snapshot for a count therefore folds in a
change marker for every input class its membership depends on — for
PR counts: PR observations (closed-observation suppression
included), dossier observations, decisions, and the manifest
binding — and the candidates and all those change markers are read
in one consistent snapshot. Where the authoritative store cannot
fold an input class into the snapshot, readings over that class are
marked not comparable (the evidence protocol reports unverifiable,
D6) rather than silently treated as same-state.

**The watermark's form is pinned, not just its coverage.** The
watermark is a change marker: it takes a new value when, and only
when, a membership-affecting input in its covered set changes — a
generation counter, a log sequence, a sync generation with its
completeness flag (the PR counts' marker is of exactly that kind:
the mirror's sync generation plus its completeness flag, folded
with the other input classes above, including mirror corrections,
status changes and window or expiry boundaries where the count's
membership depends on them). It is never a wall-clock time, a read
time, or a request timestamp. Two readings of unchanged inputs
taken a second or an hour apart therefore carry the **same**
watermark and equivalent source identity, and their differing
`source_at` values and request ids are provenance, not a state
change: readings are never filed as two states on time alone, and
never declared the same state on time alone either. Symmetrically,
where a reading's watermark is absent, unreadable, or from a
different generation scheme than the reading it is compared with,
the two are **not comparable**: the comparison reports unverifiable
(D6), subject only to the exception defined next.

**The exception is narrow, and the retained membership evidence
does not meet it.** The retained evidence (below) — the item
identities and membership digest a reading carries — is an *output*
of the read that produced the count: a digest or list copied from
the computed answers is the answer describing itself, and it cannot
vouch for the state it was computed from. Two readings with no
comparable marker can legitimately return six identities and then
twenty-one after a manifest rebind or a newer observation; their
two different retained lists cannot prove serving divergence or
name a layer. Two equal retained lists likewise cannot prove that
both readings did not omit the same eligible items. The exception
is met only by **independently reconstructed evidence**: the
count's complete scoped input set, re-derived from the
authoritative stores — never copied from either reading's retained
identities or digest — for each reading's actual scope and window,
with the provenance of each actual read recorded (which store,
which scope and window, read when), so the reconstruction itself
shows whether the two readings were taken over the same inputs or
over inputs that provably changed. Only that establishes
equivalence (the same complete inputs, so a differing served value
is an actual contradiction) or a genuine difference of state
(inputs provably changed). Partial, truncated, sampled or unbound
membership — a retained list cut at its bound, a digest with no
list behind it, identities with no read provenance — never meets
the exception, however neatly it matches. Where such a
reconstruction is impossible or incomplete, the readings stay not
comparable and the comparison reports unverifiable. A count
registered not comparable across requests (below) stays
noncomparable unless independently verified evidence of exactly
this kind supports the independently scoped comparison. This fence
governs **cross-request** comparison only: the bound same-response
comparison of D6 — the four artifacts for one request — stands on
its own and is neither widened nor narrowed by it. And where the authoritative store cannot
supply a trustworthy change watermark for a count at all, the count
is registered **not comparable across requests** (D1): disputes
about it report unverifiable by rule, however precise its
within-request value is.

Two readings are comparable only when their source identities name
**equivalent input evidence**: same scope, same source snapshot or
watermark, same window, same registry version — `source_at`, the
request id and the read time are not among the fields compared. A headline response and
a list response may legitimately carry different count subsets; the
subsets do not break comparability — the source identity is what is
compared, never the subset.

**Output digest** — a versioned digest over the canonical per-count
vector (count id → value) actually computed, computed the way A1's
aggregate digest is computed for spend (canonical encoding, sorted
identities, versioned). It names the answer; it is never an input to
comparability. Comparison is **per count, over the counts the two
readings share** — never over whole vectors of different shape. Two
readings with equivalent source identity disagree only where a count
id present in **both** carries a different value or a different
membership digest (D3, canonical evidence below): that disagreement
is a serving defect by construction — that is the detection r1's
single digest could not make. The whole-vector output digest is
comparable only when the two readings carry the **exact same count
set and the exact same scope**; different subsets over the same
source necessarily mint different whole-vector digests, and that
difference is not a disagreement. Disjoint subsets share nothing and
so cannot disagree. Concretely: a headline vector {open: 6,
waiting: 2} and a list vector {open: 6} from the same source
**agree** on open; had the list's open read 21, the common count
would be diverged. Two readings with non-equivalent source identity
are not yet a contradiction — they are two states, and any claim
about them follows the evidence protocol (D6).

**Canonical evidence** — an identity and a digest still only
*re-assert* the number. The canonical read therefore retains, per
count, the evidence the number was computed from, in bounded,
privacy-safe form: the stable identities of the items counted (for
PRs, normalized repo-plus-number with head and status; for questions,
row ids with their receipt or status), and a membership digest over
those identities. Bounded: the evidence is capped and digest-first —
the digest always retained, the identity list retained up to the
registry's bound, sampled or truncated only with the truncation
recorded. Privacy-safe: stable repo, PR, plan and row identifiers and
statuses only — no raw tenant ids, no secrets, under A1's log
redaction and retention discipline. This is what makes a disputed
count independently reconstructible: the same count over the same
source snapshot must name the same membership, and an identical count
with different membership is a different claim, not a match.

Note what the retained evidence is and is not. It is the read's own
record of its membership — the checklist an independent
reconstruction is verified against, and, under an equivalent source
identity, what makes two readings of the same state comparable —
but it is a product of the read, not an independent witness to the
state it was computed from. The cross-request exception above is
therefore never satisfied by retained identities or digests alone,
however complete they look; it is satisfied only by the
reconstruction itself, from the authoritative stores, with each
read's provenance.

No migration: like A1's F2 receipt, the block is computed per response
and the receipt is a structured log line; a durable store needs
Sidd's yes on a migration number.

### D4. The serve-time fence for counts — over the final payload

A counts response is assembled from the canonical read model in one
snapshot — the counts in a single response come from a single read, so
a response can never mix a sidebar read from one moment with a list
read from another (the `AwayDigest` hazard in RCA item 5, where digest
parts were re-derived from a client poll of a different snapshot than
the server-rendered strip).

The fence verifies the **final serialized payload** — the exact body
that will be sent, with its provenance block — against the canonical
snapshot. Verifying a helper's return value is not enough: a
serializer, cache, proxy or body rewrite downstream of the helper can
publish a different number or a different fingerprint than the helper
computed, which is exactly the A1 / #772 failure (canonical 6 in the
log, 21 in the body). The comparison is therefore made over the
serialized counts and provenance as they will be served, per count id:

- **agree** — serve, with the source snapshot identity (D3) attached.
- **disagree, locally explained** — where the final payload's value
  differs from the canonical value and the correct value is in hand in
  the same request, serve the canonical value, mark the response
  degraded for that count, and write one fence log line naming the
  surface, the count id, both values and the source snapshot identity.
  The disagreeing value is never served, silently or otherwise.
- **mismatch or verification unreadable** — where the final payload
  cannot be verified against the canonical snapshot (the payload's
  provenance does not match the read it claims, the verification
  itself fails or cannot be performed), serve the affected count as
  unavailable and record the integrity evidence. An unverified payload
  is never "repaired" into a numeric substitute on a guess: the
  substitution above is permitted only when verification *succeeded*
  and located the disagreement in a value the canonical read supplies.
  A substitution is not complete when the value is edited in memory:
  the corrected payload SHALL be **re-serialized and re-verified over
  its exact final bytes** before it is served, and if that
  re-verification fails or cannot be performed, the affected count is
  served as unavailable under the mismatch branch instead — the
  substituted value is never served on the strength of the
  pre-substitution verification.
- **canonical read fails** — serve that count as unavailable. Never a
  retained stale value presented as current, never an invented zero.
  Unrelated counts in the same response keep working.

This differs from A1's fence in one deliberate way, and the difference
is now narrower than r1 stated: for spend, the fence refuses the
figures because the outgoing body may not have come from the checked
assembly path at all. For counts, substitution is allowed only on the
same condition A1 demands — the final payload itself was verified, and
the verified-correct value is what is served. Where that condition
cannot be met, counts behave exactly as spend does: unavailable, with
the evidence recorded. What the two fences share is the invariant: a
value that disagrees with the same-snapshot canonical read is never
served as if it were true.

For a response that mixes spend and counts, nothing here weakens A1:
the spend figures follow A1's fence and refusal rules, the counts
follow this one, and a failure in either is recorded against its own
part.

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
- **Empty-state copy is scoped to what it describes.** A global line
  like "Nothing waiting on you from the crew" describes sprint/work
  waiting only; where a surface also carries other waiting kinds —
  the Decisions surface's dossier approvals are the standing case —
  the empty state for one kind never renders as the state of the
  whole surface, and each kind's presence or emptiness is stated in
  its own scope. A dossier approval, in particular, is a pending
  record in its own right: it is presented as one, and it is never
  presented as, or counted as, evidence of an open PR.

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
   holding the sha256 of the exact final body, the path, the request
   id and deployment, the status and content type, the scope and
   registry version, the source snapshot identity (D3), and the
   canonical evidence digest — the digest over the canonical vector
   and membership the body was verified against — under A1's safe
   logging discipline: allowlisted fields, credentials and secrets
   redacted, bounded retention, no raw tenant ids);
4. **the same-snapshot canonical identifiers** — tenant fingerprint,
   exact repo or scope, the read's source snapshot identity (source
   snapshot or watermark, `source_at`, window, registry version — D3),
   and the registry version of each disputed count's definition.

The binding is mechanical, not narrative — and it is **two
bindings, not one**, which r2 conflated:

- **Byte equality.** The raw capture and the receipt describe the
  same *bytes* only when the capture's body hash equals the receipt's
  bound body hash. Equal hashes prove the capture is the body the
  receipt recorded; nothing more is claimed from equality.
- **Same-response correlation.** A capture and a receipt describe
  the same *response* when the capture is independently correlated
  to that receipt's request — by request id, exact deployment, path
  and capture boundary, each established independently of the body
  itself. Correlation does **not** require the hashes to match, and
  this is A1's proven-divergence case, which a hash-equality-only
  rule would erase: a trusted receipt for request R, at an exact
  deployment, path and capture boundary, records the canonical body
  hash H6; a capture of that exact response, independently correlated
  by R, path and boundary, carries hash H21. The differing hash is
  not a reason to discard the capture — it **is** the evidence that
  the bytes diverged downstream of, or at, the serving step the
  receipt identifies. What correlation never does on its own is name
  a culprit beyond that step.

The rendered surface correlates only when its displayed provenance
matches that receipt. Evidence that can be bound **neither** way — a
screenshot with no matching receipt, a capture whose request or
boundary authenticity is not independently established — reports
**unverifiable**; it is never promoted to a culprit.

Comparisons report in A1's vocabulary: **match** (the rendered and
served counts equal the canonical read of the identified snapshot),
**diverged** (the artifacts are bound and complete and a value
differs — including the correlated-capture case above, where the
body hash itself is the differing value; this shows divergence at an
identified serving step, not yet a culprit), or **unverifiable** (any
artifact missing, correlation not independently established,
snapshots not comparable, or retention lapsed). A missing or
ambiguous receipt leaves the claim unverifiable — there is no
receipt to correlate to — and a missing receipt is never proof a
response was not ours. And the rule Dot set for this change: **no
layer is blamed — not the read model, not a surface, not a sync, not
an outside assembler — until the four artifacts isolate it.** A claim
filed without them is recorded as an observation, labelled as such,
and the watch keeps collecting; it does not open a repair against a
guessed layer.

### D7. Count and list are one read — and eligibility is not a rendering property

Where a count counts a list the owner can open (waiting questions,
open PRs, merge requests), the count and the list's first page come
from the same canonical read in the same snapshot, and the list
renders server-side first, with client polling as refresh only.

**Eligibility belongs to the count's registered predicate (D1, D8),
never to the display schema.** A row whose display fields are
malformed — an unrenderable label, a broken formatting field — is
still a member if the predicate says it is: it stays in the count,
and the list shows it as a marked safe row (its verified identity and
state, with the malformed part withheld) rather than dropping it.
Concretely: 33 valid waiting rows plus one genuinely waiting row with
a malformed label is a count of **34** with 34 rows shown, one of them
marked — not 33 achieved by quietly redefining who is waiting. The
incident that motivates this decision had the other shape: the
server count read 33 with the malformed row already inside it — 32
valid rows plus the one malformed-but-waiting row — so the
acceptance fixture (K8) pins both arithmetics: the general rule at
33 + 1 = 34, and the incident's own shape at 32 + 1 = 33, where
dropping the malformed row would have read 32 against a true 33.

The failure is different when the row's **membership or identity
itself** is unreadable — the read cannot establish that the item is a
member, or which item it is. Then the surface is explicitly partial:
the known count is shown as the known count, the unreadable item(s)
are shown as unknown, and no falsely complete total is published.
Nothing renders as a target, and no action is offered, on an
unverified item.

**Continuations and refreshes stay in the snapshot.** A paginated
continuation is bound to the source snapshot identity (D3) of the
read that produced the first page; a page from a different snapshot is
not appended to it. Refresh and push updates (poll, SSE) dedupe
stably by item identity: a response carrying an older source identity
never overwrites a newer one, and a single rendered list never mixes
count and rows from different generations — the surface either moves
to the newer snapshot whole, or keeps the older one labelled with its
age.

The Decisions dossier header (Context; D5) is this decision's copy
case: the dossier approval renders in its own scope as the pending
record it is, the sprint/work empty state renders in its scope, and
neither is stated in the other's terms or the whole surface's.

This closes RCA item 6 as a class, not as a page fix.

### D8. Inclusion, watermark and window are pinned per count

A label and a definition sentence are not enough to reproduce a
count; the registry entry (D1) also pins the mechanics a second
implementation would need to land on the same number:

- **Identity.** An item is counted under its canonical identity in the
  authoritative store. For PRs that is the normalized repo-plus-number
  — the same number in two repos is two items, and a count that keys
  on the number alone is defective even when it happens to be right.
- **Confirmation and freshness.** Where a count rests on confirmed
  evidence (the confirmed-open PR count is the standing case), the
  entry states what confirms it and how fresh that evidence must be.
  Evidence that cannot be read — no access, an incomplete upstream
  read — yields unconfirmed or unavailable, never absence: an
  unreadable repo is not an empty repo.
- **Watermark and window.** The entry states the exact window or
  cutoff and the timestamp it is measured from. A merged-in-window
  count is measured from the PR's actual merge timestamp, never a
  sync, ingest or event timestamp. The watermark itself is defined
  over every membership-affecting input class (D3): a change in any
  covered class — a manifest binding change with no PR event is the
  standing case — changes the snapshot identity, and an input class
  the snapshot cannot cover marks comparisons over it unverifiable.
  The watermark is a change marker over those inputs, never a
  timestamp: the timestamps in this entry are the ones windows are
  measured from, and a window's measured-from timestamp is not a
  watermark — a count whose only candidate marker is a read time is
  registered not comparable across requests (D1, D3).
  A zero is a claim like any other:
  "no merges since Dec 28" may be published only when the repo set is
  complete and the window's reads are verified; over an incomplete
  repo set or an unverified window the count is unavailable, not zero.
- **Preserved distinctions.** Consistency is not flattening. The
  distinctions earlier fixes landed stay registered as distinctions:
  confirmed open vs listed open, crew-approved, current-head green
  and pending among merge requests (#793, #811 — the latter landed as
  #823); Activity's raw records vs Replay's grouped windows and cap
  (#802, landed as #821); jobs active vs recent history (#820);
  Sentry probed vs monitoring (#810, landed as #822). A C2 migration
  step that would collapse one of these into a neighbour re-opens the
  defect those fixes closed.
- **One generation per related group.** The inventory (K0) records,
  per count, its scope, unit and cutoff, and each related group of
  surfaces (a headline and the list it summarises; a strip and its
  parts) is served from one coherent generation across server render,
  push and poll: a late response from an incompatible generation is
  discarded, or retained only as explicitly stale with its age shown
  (the refresh rule in D7, stated for groups). No repair in this
  change is designed from a transcription of a surface; each is
  designed from the code path the inventory verified.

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
- **Snapshot identity overclaim.** The source snapshot identity proves
  two readings were taken from the evidence they name; the output
  digest proves what was computed from it; neither proves the
  canonical read itself was true. Truth comes from the canonical read
  against the authoritative store, checked against the retained
  membership evidence (D3), and, for disputes, from the evidence
  protocol — the same limit A1 states for its digest.
- **Membership evidence retention.** Retaining item identities behind
  a count costs storage and needs the privacy bound D3 states
  (digest-first, capped, stable identifiers only). The alternative —
  a count that cannot be reconstructed — is the status quo that made
  every flip an argument; the bound, not the retention, is the part
  to negotiate.
- **Scope creep into definitions.** Every historical disagreement will
  tempt a definition change ("just include merge requests"). That is
  out of scope by the proposal's terms; the registry records the
  temptation as a definition-change proposal for the owner, and C2
  proceeds with the definition as registered.

## Migration

No big-bang. Order follows observed harm, and each step leaves every
surface working. (Step labels are the task numbers in `tasks.md`.)

- **K0 — Inventory.** Enumerate every count on every HQ surface with
  its current code path, starting from the Dec 30 RCA and the Dec 29
  inventory, re-verified at current main. The inventory names, per
  count, the candidate registry entry or the duplication it collapses
  into — and per count its scope, unit and cutoff, its authoritative
  inclusion rule (D8), and the related group it must stay in one
  generation with.
- **K1–K2 — Registry and read model for PR and merge counts** (the 6-vs-21
  and merged-today class): `prs.open.confirmed`, `prs.open.listed`,
  `prs.merged.window` behind `openPrSummary` / the list / the
  `pr-verification` merge read model; distinct labels on the sidebar
  and the PRs page; identity by normalized repo-plus-number, merges
  measured from the actual merge timestamp (D8).
- **K3–K4 — Snapshot identity and serve receipts** for counts responses,
  headline first, then site-health, roster/crew and meetings: source
  snapshot identity and output digest as separate fields (D3), the
  canonical membership evidence retained per count, and the serve
  receipt binding the final body hash (D6); the fence in observe mode
  (log only) for one step, so disagreements are collected before any
  surface is marked degraded.
- **K5 — NEEDS YOU presentation:** the total unchanged; merge requests
  presented as the separate count they are; the definition rendered on
  the strip; a test that the headline equals the sum of the parts it
  displays as parts.
- **K6 — Sentry inventories:** two counts, two labels; the tile counts
  only its registered inventory; site-health responses carry counts
  provenance; retained "last known" payloads carry their snapshot
  identity and age.
- **K7 — Crew and roster:** the surviving derivations registered as
  distinct counts with windows in their labels; every surface reads
  the canonical model (folding in what #797 began for Home/Roster);
  the 5-minute counter labelled as the event count it is.
- **K8 — Decisions count/list unification** under D7 — eligibility
  kept by the predicate, partial states explicit, continuations and
  refreshes bound to the snapshot, the dossier header scoped to its
  own kind — and the fence switched from observe to enforce per
  surface as each migration step lands.
- **K10 — Acceptance fixtures.** The two canonical cases are pinned as
  acceptance before any cure is claimed: on identical evidence, a
  canonical 6 against a served 21, and zero independently verified
  merges against a claimed 2 — each with the rendered card or list and
  the raw receipt bound to the capture (D6) — by body hash where the
  bytes are claimed equal, or by independently established request
  correlation where they differ — reporting diverged, with no
  layer named beyond what the artifacts isolate.
  A third fixture pins the watermark's coverage (Dot's fixture for
  the existing watermark hold): two requests at different times with
  unchanged complete inputs agree on per-count source identity and
  canonical membership; then only the scoped tenant project-to-repo
  binding changes — no GitHub event — and later a verified newer
  closed observation is added; each membership-affecting change must
  alter the evidence identity or mark the comparison explicitly
  unverifiable, and the fixture captures the raw body, the rendered
  count and list and the correlated receipt, not just the count.
  A fourth fixture pins the watermark's form: two readings over the
  same unchanged mirror generation at different request timestamps,
  one serving 6 and the other 21, report diverged — never two
  states — and the same pair under a changed or unknown generation
  reports not comparable / unverifiable.
  Three companion fixtures pin the exception's fence. An unknown
  marker with different retained lists — six identities, then
  twenty-one, as a manifest rebind would produce — reports
  unverifiable: the lists are outputs of the two reads and prove
  neither divergence nor a culprit. A genuine complete independent
  reconstruction of the same scoped inputs for both reads, with each
  read's provenance, against one reading's served 21 reports
  diverged. And a partial or truncated retained list that happens to
  match across the two readings establishes nothing — not a match,
  not equivalence.
  This is source-level scope evidence for the identity definition;
  it is not the RCA of the live 21-vs-6 incident, and it prescribes
  no new migration.

Each step follows the usual triangle (build, red team, gate), and no
cure is claimed until repeat live watches pass under the evidence
protocol. Spend surfaces are touched only where a response mixes spend
and counts; the counts in such a response follow this design and the
spend figures remain A1's.
