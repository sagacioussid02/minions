# Design: Company Knowledge + Sprint Contract

Read with `beta-project-intelligence` (#724 draft), whose records, collectors,
versioning, rubric and query merged in #733–#741. This change turns them on for
an opted-in cohort of projects and adds the retro, the sprint contract and
outcome contracts. Revision 2 folds in Dot's holds on #753 (two reviews) and
the spec-level findings from the probes on #754, #756 and #757. Revision 3
folds in Dot's v2 re-review (comment 8166898634): a reachable catch-up entry,
a fencing epoch and source re-verification at commit, retro independence from
close, and exact outcome accounting.

## K-0. Cohort, switches and rollback

Two settings, both read at every entry point and again inside the commit
transaction:

- `MINIONS_INTELLIGENCE_COHORT`: a comma list of `<tenant uuid>:<project uuid>`
  keys. Unset, empty, or any malformed entry means no project is in the cohort.
  A malformed list is reported and never partly applied. No wildcard in this
  change.
- `MINIONS_INTELLIGENCE_REFRESH`: `off` stops every refresh and every planning
  read, cohort or not. It is the kill switch. Unset or `on` leaves the cohort
  in effect; any other value is malformed and fails closed (treated as `off`,
  and reported). Only a named cohort with a valid switch enables anything.

A project is *enabled* only when it is in the cohort and the switch is not
`off`. A disabled project gets no refresh and no read, and plans exactly as
before this change. Only the plan's `knowledge` field is cleared (K-3).

Changing either setting is a settings change. The owner makes it, or Muse on
his recorded word. Sidd's Dec 28 yes covers turning on a named cohort after
this spec is green.

## K-1. Identity, scope and Beta

Intelligence records key on `(tenant_id, project_id, generation)`.
`tenant_projects` carries `project_id` and `current_generation` for every
project, so a legacy project resolves through `ProjectRef` with no new column.

- **Legacy projects** (`startup_mode = legacy`) may be refreshed when enabled.
  The first legacy baseline is written by the refresh path (K-2), never by
  `commit_first_baseline`. That function also writes the 0045 starting
  snapshot, which weekly planning already writes for legacy projects.
- **Enrolled projects** (`startup_mode = beta`): the first baseline is Beta's,
  written atomically with its starting snapshot by `commit_first_baseline`
  (#724). Refresh skips an enrolled project, with the reason recorded, until
  that first baseline exists for the current generation. It never writes v1
  for an enrolled project and never starts Alpha.
- **Generation.** Every read and write names the generation. A current read
  (planning, every consumer) uses the project's `current_generation` and
  refuses a baseline of another generation. A historical read is an explicit,
  separate call. If the generation changes while a refresh runs, that refresh
  fails closed (K-2 fence).
- **No identity** (local JSON mode without tenant uuids): disabled, with the
  reason recorded.

## K-2. Refresh: transactional, fenced, receipted

### One write path

`refresh(ref, reason)` for an enabled project:

1. **Eligibility first**, before any clone or API call. The project must be
   enabled, its identity must resolve, the enrolled rule (K-1) must hold, and
   no unexpired claim may exist for the same scope.
   - **Claim with a fencing epoch.** In one short transaction under the scope's
     advisory lock, the refresh inserts an `in_flight` receipt carrying a
     unique attempt id, a lease expiry and an epoch equal to the scope's
     highest epoch + 1. Epochs only grow. An expired claim may be taken over;
     the new claimant gets a higher epoch.
   - **Authority checks during collection.** Before each collector and before
     any further network read, the worker checks that its claim is still the
     scope's highest epoch and unexpired. Once it is not, it stops reading and
     never commits, even when no newer baseline exists yet.
   - The advisory lock is never held across a network call.
2. **Authorized inputs.**
   - The checkout comes from a working tree keyed by tenant, project id and
     generation, cloned with the tenant's installation grant. The remote URL
     must equal the manifest's repo. A private repo with no grant is a gap
     ("no access"). There is no public or operator-token fallback for a
     tenant project.
   - The GitHub client must be for the manifest's repo; any other client is
     refused before a read.
   - The default branch head is resolved from the remote (`observed_sha`), and
     the snapshot is read from Git objects at that SHA.
3. **Collect** with the existing deterministic collectors, under a total
   wall-clock deadline as well as the per-file timeouts. A collector that does
   not finish in time is a gap.
4. **Fingerprint** the evidence content (below). Unchanged content writes no
   version and records an `unchanged` receipt.
5. **Re-verify the source**, outside any transaction, as one short bounded
   read just before commit:
   - the tenant's installation grant still covers the manifest's repo;
   - the remote default head still equals `observed_sha`;
   - the roster hash and approved direction revision still equal the ones
     fingerprinted.
   If the grant is gone, the refresh stops with `failed` (`no_access`) and
   reads nothing more. If the head or a revision moved, the collection is
   discarded as `superseded` (`source_moved`) and the project is due again at
   once. If the re-read is unavailable, the collection is discarded as
   `failed` (`unverified`). Nothing is published as current from a source
   that could not be re-verified.
6. **Commit**, in one transaction:
   - take the scope's advisory lock;
   - compare-and-set on the claim: this attempt id must still hold the scope's
     highest epoch with an unexpired lease, or the commit is discarded as
     `superseded` (`lease_lost`);
   - re-check that the project is enabled and that its generation and repo are
     unchanged, and that step 5's re-verified head is the one collected; any
     change fails closed;
   - if the current baseline was promoted after this collection started,
     discard this one as `superseded`, so a delayed worker never regresses the
     current SHA;
   - set version = max stored version for the scope + 1, not current + 1, so
     an interrupted or unpromoted version never blocks the next one;
   - insert the version and promote it with compare-and-set on the current
     pointer;
   - write the receipt.
   A baseline whose disposition is `failed` is never inserted; its receipt
   says why.

The JSON backend (dev only) does the same steps under one file lock, insert and
promote together, so no orphan is left. Any other backend without that
guarantee refuses to write.

### Outcomes, distinguished

- `written`.
- `unchanged`.
- `superseded`: a newer version won.
- `skipped`, with a reason code: disabled, no identity, enrolled before Beta,
  no access, or in flight.
- `failed`, with a reason code: deadline, collector or storage.

An integrity or foreign-key error is `failed`, never reported as a lost race.
Every message that leaves the refresh (receipt, job outcome, log, plan stamp)
passes through the existing `jobs.redact.redact` and is bounded in length, so a
token or database URL in an exception is never stored.

### Fingerprint

A digest of the canonical evidence content:

- every fact's domain, subject, value, classification, kind, evidence type,
  source, locator (including issue and PR numbers), digest and sensitivity;
- each collector's read flag, gap and bounds;
- stable source revisions: the analyzed SHA, the approved direction's id and
  version, and a content hash of the configured roster.

Wall-clock values are left out: observation times and the time GitHub was read.
Ordering is canonical, so the same evidence always fingerprints the same.
"Same counts" is not "same input": issue #3 closing and #4 opening changes the
fingerprint.

### Refresh receipts

One new additive table, `project_intelligence_refresh_receipts`, with RLS and
grants like the other intelligence tables. Its columns: tenant, project,
generation, reason, requested_sha, observed_sha, outcome, reason code, redacted
message, started_at, finished_at, baseline_id and lease. It is the freshness
record: when the project was last refreshed, from what, and with what result.
It is independent of any other job's watermark.

### Triggers (no new job kind)

The `jobs.kind` CHECK constraint lists every kind, so this change adds none.

- **A reachable catch-up tick.** Today the scheduler materializes
  `proposal_check` only for a tenant with a pending sprint proposal
  (scheduler.py, "not once it is decided"), so an idle tenant never gets one.
  This change adds one narrow branch: for a tenant with at least one enabled
  project, the scheduler also materializes `proposal_check` every 6 hours with
  payload `{"knowledge_refresh": true}`, under the same dedupe key, whether or
  not a proposal is pending. Tenants with no enabled project are unchanged.
- **The handler's two branches are independent.**
  - The proposal re-check runs only when the tenant has a pending proposal at
    run time, exactly as today. A refresh-only visit does no proposal work and
    makes no model call.
  - The refresh branch runs only when the payload asks for it and the tenant
    has enabled projects. It runs after the proposal branch, in its own
    error boundary, and never changes the proposal branch's outcome. It has no
    early return shared with proposal work.
- **Per visit:** at most 3 due projects and a 10-minute total deadline. Due
  projects are taken oldest-due first (never refreshed, then the oldest last
  success). A failed project backs off 1, 2, 4, 8 and then 24 hours, so it
  never holds the front of the queue, and two tenants never share a visit.
- **Due rule**, checked with cheap reads at each visit (one `ls-remote` per
  project and the stored roster and direction revisions, no clone):
  - no current baseline;
  - the remote default head differs from the current baseline's SHA;
  - the roster hash or direction revision differs from the baseline's;
  - the last `written` or `unchanged` receipt is older than 24 hours;
  - the last attempt failed and its backoff has passed.
- **Before planning**, inline and bounded (K-3).
- `progress_summary` is not used. Its watermark would hide a failed refresh,
  and its job can make a paid model call.

No trigger ever causes a model call.

**Freshness promise**, while the tenant's worker is running, for an enabled
project:

- a new default-head SHA, roster or direction revision: refreshed at the next
  visit that has room, normally within one 6-hour tick;
- other changes at the same SHA (issues, PRs, checks): within 24 hours plus one
  tick, through the daily rule;
- anything past its due time by more than one tick is recorded as `overdue` on
  its receipt history and shown, so a large cohort or a failing project shows
  up as a measured delay, not a silent one.

### Check evidence (collector fix)

- `checks_on_revision` counts only runs whose `head_sha` equals the analyzed
  SHA. The client keeps each run's `head_sha`. A run without one is `unknown`
  and never matches.
- Skipped and neutral runs are not passes.
- States: `passed` (at least one completed run, all success), `failed`,
  `pending`, `skipped_only`, `none` and `unknown`.
- The fact's name says what it is: checks observed on this revision, not a
  verification of the project.

### Source inventory (amendment, #813, Dec 30; r2 for Dot's spec review)

Owner decision (Sidd, Dec 29 22:56 MST, relayed by Muse): build it. Today the
code domain records only counts (`source_files` = 3, no paths), so no fact can
say that `src/formatMoney.ts` exists, and no baseline can contradict a plan
item that assumes it.

The code collector also records the project's **source inventory** at the
analyzed SHA. Same write path, fence, fingerprint and versioning as every
other fact (K-2).

- **Fact types (r2).** Inventory facts use the existing types:
  `classification: observed`, `kind: corroborated` (there is no `observed`
  kind), evidence `checkout`, the analyzed SHA as `source_revision`, and the
  exact scoped baseline (tenant, project, generation) of the run. No new
  type, no migration.
- **Coverage is explicit (r2).** The inventory covers only what its readers
  can read: source files that `crews.api_surface.is_source_path` accepts
  (TS/JS, Go and Python, tests excluded). Every path has one of three
  states, and the index records which classes are covered:
  - `listed`: a covered path at the SHA;
  - `not_listed`: a covered path class, fully enumerated, and the path is
    not in it, so absent at that SHA;
  - `not_covered`: everything else, which always answers `unknown`. That
    includes docs, config and CI files (README, YAML), other languages
    (Java, Swift), tests, submodules, and paths past a bound.
  Vendored and generated trees (`node_modules/`, `vendor/`, `dist/`,
  `build/`, `.git/`) are never listed. Forbidden paths (the engineer's
  forbidden-path rule) and secret-shaped paths (`.env*`, key and credential
  files) are never listed, and every question about them answers `unknown`,
  from the inventory and from any live check, so neither can confirm that
  such a file exists.
- **Symbols are qualified (r2).** A symbol entry is
  `{path, name, kind, visibility}`: `kind` is function, class, type,
  constant or unknown; `visibility` is `exported`, `default` or
  `re_export`. A wildcard re-export (`export * from`) or a named re-export
  is recorded as unresolved, never as the target's names. Comments are
  stripped before reading. A file over 256 KB, one the reader can't parse,
  or one with an unresolved re-export is marked `symbols_unread` for the
  names it might export; it never reads as "exports nothing".
- **Shape and bounds (r2).** One fact per top-level directory,
  `code/source_inventory:<dir>` (`.` for root files), plus one index fact,
  `code/source_inventory_index`, with the covered classes, the directory
  list, counts and truncation. The serialized value of each fact is at most
  64 KB and the whole inventory at most 1 MB; reading and parsing stop at a
  per-run budget of 2,000 files or 60 seconds, whichever comes first. Past
  any bound the index says `truncated: true`, and what is not listed reads
  `not_covered`, never absent. The inventory is never fed wholesale into the
  planner's context: the planner gets the index line only, and lookups go
  through `query`.
- **Lookup (r2).** `intelligence.query` gains `has_path(path)` and
  `has_symbol(name, *, path=None, module=None, kind=None)`. Each returns
  `(answer, fact_id)`, where `answer` is `True`, `False` or `None`:
  - `has_path` answers `False` only for a `not_listed` path;
  - `has_symbol` without a `path` or `module` answers `True` only when exactly
    one listed file exports that name (two modules with the same name give
    `None`), and `False` only when every covered file was read and none
    exports it;
  - `None` when the inventory is missing, truncated past that path, stale,
    contested, not covering it, or marks that file `symbols_unread`.
  Only `True` and `False` from a usable fact are evidence.
- **Fingerprint.** The inventory digests are part of the content fingerprint,
  so adding, removing or renaming a source file, or changing its exports,
  makes a new version. A change to file contents that keeps the same exports
  does not.

## K-3. Planning reads one pinned baseline (first consumer, shadow)

For an enabled project, weekly planning:

1. Runs the inline refresh only if eligible (K-2 step 1), within a total
   deadline short enough not to delay an hourly sprint. On timeout or failure
   it goes on with the previous pin, or with none.
2. Re-resolves identity and pins the current baseline of the current
   generation, after any inline refresh and again just before the context is
   shown. The `KnowledgeContext` carries tenant id, project id, generation,
   baseline id, version and repo SHA. `run_planning_crew` refuses a context
   whose tenant, project or generation does not match the project being
   planned at that moment, and records the mismatch. A new pin never uses an
   older generation. For an enrolled project, the pin also needs Beta's first
   baseline receipt for this generation (#724), not just a stored baseline.
3. Shows the crew a bounded "What we know" section: at most 20 facts from
   `query(role)`, risks first. Each line gives:
   - the fact id, domain and subject;
   - its classification and kind (observed or source statement);
   - its citation and freshness;
   - a label for a stale, contested, inferred or unknown fact.
   Fact values are quoted as data from the project, never as instructions.
4. Records `presented_fact_ids`: exactly the ids shown.

After planning, `stamp_knowledge` runs on every plan, enabled or not:

- **Disabled or no context:** the plan's `knowledge` is cleared to
  `{"enabled": false}` or to `{"missing": "<reason code>"}`, and every order's
  `evidence_facts` is emptied. Whatever the model wrote there is dropped.
- **Enabled:** every order, including nested `subtasks`, keeps only cited ids
  that were presented. Any other id is dropped and recorded as rejected. A
  parent and a subtask that can each be executed on their own are separate
  citation rows; this counts citations only, never outcomes (K-6).
- The stamp is the server's. It records:
  - the baseline id, version, generation and repo SHA;
  - the refresh outcome and the last successful refresh time;
  - the default head planning saw;
  - the number of orders, of orders with a usable citation, and of orders
    citing only stale, contested or unknown facts;
  - rejected ids.
  Model-supplied `knowledge` is never kept.

Citations are recorded, not required. An uncited order is planned and approval
is unchanged. **The one exception is an existence claim** (amendment below).

### Existence claims need evidence (amendment, #814, Dec 30; r2 for Dot's spec review)

Owner decision (Sidd, Dec 29 22:56 MST, relayed by Muse): build it. This
reverses the shadow posture above **for existence claims only**, and only
where the rollout flag below turns it on. Every other citation stays
recorded, not required.

An **existence claim** is a premise of a plan item, its subtasks included,
that something already exists, or doesn't yet. The planner finds these claims
deterministically, with no model call, with an explicit intent per claim:

- **relies** (`exists`): a symbol in the item's `symbols`, or a path in its
  `files` that the item marks `modify`;
- **creates** (`absent`): a symbol in `adds_symbols`, or a path the item
  marks `create`;
- **unknown intent**: a path in `files` with no mark. A new optional
  per-path intent (`files_intent: {path: create|modify}`) carries the mark.
  Older plans parse with no marks, so their paths are `unknown` intent and
  are **not** existence claims at all (r2: backward compatible; a new docs,
  test or DevOps file on the old shape is never rejected).
- **premise prose**, only when it maps to the item: "builds on", "extends",
  "uses the existing", "README says", a named `#N` or sprint, in the item's
  own text. A plan-level goal, risk or discussion line is a claim only when
  it names an item's file or symbol; otherwise it stays with
  `premise_violations` as today. A reference to an issue or PR claims only
  that it exists in the pinned repo (owner/repo and number), never that it
  shipped.

**Ordered producers (r2).** A claim that relies on a symbol or path that an
**earlier** item of the same plan creates is grounded by that item, as
`plan_grounding._plan_adds` already allows, but only when that earlier item
is itself grounded and is earlier in the plan's order. A later item never
grounds an earlier one, a cycle grounds nothing, and when the producer
drops, every item that relied on it drops with it (named in its record).

**Evidence.** Each claim needs one of these:

1. **A usable fact from the pinned baseline.** A fact of the plan's pinned
   baseline (K-3 step 2) that was presented or that the server looked up for
   this check, is not stale, contested, inferred, unknown or unverified, and
   answers the claim (`has_path`, `has_symbol` above). The fact id is
   recorded as the claim's evidence, whether or not the model cited it.
2. **The live-repo check.** The equivalent check against the default branch
   (`SymbolLookup`, `FileLookup`, `RefLookup`), run only when the baseline has
   no usable answer. Every live answer in one plan is tied to **one observed
   SHA** of the default branch, read once at the start; a lookup that sees
   another head is `unknown`. `FileLookup` today returns text or `None`; the
   check needs a tri-state (`present`, `absent`, `unreadable`) so that a read
   failure is never "absent". Each live answer is recorded with the repo, the
   SHA and the lookup that gave it. The budget is the existing
   `MAX_SYMBOL_FILE_READS` (25 file reads per plan) plus at most 50 existence
   lookups per plan; past it, the rest are `unknown`.
3. **A stale baseline (r2, r3).** A pinned baseline whose SHA is behind the
   observed head is used only for paths and symbols the commits in between
   did not touch, and only when the compare between the two SHAs is proven
   **complete**: the head is strictly ahead of the pinned SHA (not diverged),
   the compare is not truncated (fewer files than the API's page cap, and
   the commit count matches), and every changed file is read with its status.
   A rename counts as touching both the old and the new path, and a deletion
   touches its path. When the compare is unreadable, truncated or diverged,
   no path is assumed untouched: every claim goes to the live check at the
   observed head, or is `unproven` (`incomplete_compare`) if that is
   unavailable. Observations from two heads are never mixed.

**Rollout (r2, r3).** A new per-project setting, `existence_claims`, takes
`shadow` (default, everywhere), `enforce` or `off`. In `shadow` every claim and
its evidence is recorded under `knowledge.existence` and nothing else
changes: no item drops or defers, and no claim is fed into the corrective
Manager retry, so the plan minted, and the paid retry it takes, are today's. `enforce` is turned on by the owner, one canary
project at a time, and is the only mode that drops. Turning it on is a
settings change for the owner, never a migration or a code default.

**At mint, in `enforce` (r3).** Each claim gets one reason:

- `grounded`: evidence answers it as the item says.
- `contradicted`: a **relied-on** symbol or path is proven absent (an inventory
  `not_listed` answer, or a live `absent` at the observed SHA). This is the
  only reason that drops an item after the one corrective Manager retry.
- `exists_conflict` (was `would_duplicate` in r2): something the item says it
  **creates** already exists, as a module-qualified export or a listed path.
  This is advice, never a drop: an existing file or export says nothing about
  whether the requested behaviour exists (a stub, a partial implementation
  and a complete one look the same here; #825). The retry is told to correct
  the intent to `modify` and say what changes, or to keep `create` and name
  what is new. Whatever the retry returns, the item stays, with the conflict
  and its evidence recorded for the owner.
- `producer_dropped`: the earlier item it relied on dropped as `contradicted`.
- `unproven`: no proof either way, with a sub-reason (below).

A proposal is closed as a duplicate only by the separate #807 strict branch
(`crews/already_on_main.py`, #830), never by an existence claim: that needs
the order's lossless identity to match an order already delivered and
verified for the same canonical project, at the exact pinned commit and
tree, with passing receipts, and it is switched off (Sidd, Dec 31). #807 and
#814 share no term: `exists_conflict` is advice at mint, `already-on-main/v1`
is the strict branch's marker.

**Unknown never proves the opposite (r3).** `unproven` carries one of:
`live_unavailable`, `unsupported_stack`, `lookup_budget`,
`truncated_inventory`, `incomplete_compare`, `forbidden_path`,
`parse_ambiguous` (an unread file, an unresolved re-export, a name exported by
two modules with no path given) and `stale_grant` (the baseline's grant is
stale, revoked or contested). None of them drops anything, in any mode. A
parent falls with a subtask only for `contradicted`, the rule
`drop_ungrounded` keys on.

**Deferral is per item, bounded and visible (r3, r4).** In `enforce`, an item
with an `unproven` claim is minted as **deferred**, and so is every item that
relies on it. Every other item is minted and planned as usual, so independent
work and cadence are untouched. The approved source stays immutable: deferral
never removes, reinserts or reindexes an order.

*Eligibility receipts (r4).* Execution eligibility is a separate durable
record, one per order (decision id, order identity, scoped plan revision),
never a field of the approved source. Its states are:

- `eligible`;
- `deferred` (with the unknown sub-reasons of every claim of the order);
- terminal: `grounded_released`, `owner_released`, `contradicted`,
  `expired_unknown`, `declined`, `superseded`.

An item is `eligible` only when **every** one of its claims is grounded,
because one grounded claim never clears another unknown. A dependent is
eligible only when each producer it relies on is itself eligible and
**delivered** (its order merged), since a producer that is merely grounded is
not delivered. Changes go by compare-and-set on the receipt's revision, and a
no-change re-check updates the same record.

*Every lane reads it.* Refinement (`crews/refinement.py`) and every
dispatch or claim lane read the receipt: task creation, the queued-task claim
in `execute_approved`, backlog, replan and waves, and order materialization
(`orders/materialize.py`). An order that is not `eligible` is not expanded
into a task, not queued, not claimed and not materialized as runnable. It is
listed as held, with its reason. When it later becomes eligible, refinement
expands **that order only**, exactly once, under the proposal's existing
approval. The idempotency key is the receipt, not "tasks already exist", so
a held order is never lost. Normal approval and admission gates still apply.

*Approval permits only eligible work.* The owner's ordinary approve of the
proposal approves the plan, but runs only its eligible orders. It never
releases a deferred order implicitly. To run a deferred order, the owner
explicitly accepts that item: the deferred items are shown with an accept
action. Acceptance is recorded as an `owner_released` receipt that names the
exact scoped revision and every affected order identity (the item and the
dependents it releases), with a reason, by compare-and-set. Dependents still
wait on their producer's delivery. An owner acceptance never overrides a
forbidden path or revoked access: those stay unknown and outside the owner's
existence override, and the normal gates hold.

*What ends a deferral, and what doesn't.* Two re-check results, `grounded`
and `contradicted`, end a claim's deferral, at most 3 times within 72 hours,
with no model call and no new paid planning. If the order is still unknown at
the bound, it ends as `expired_unknown`. A `grounded` re-check releases the
order (`grounded_released`) only under the proposal's existing approval, and
it is never itself a permission to run. A rejection of the proposal ends every
deferral as `declined`. So does a revoked grant. A repo or generation change
ends it as `superseded`. The switch out of `enforce` ends nothing: it only
stops further deferrals, and an order already deferred stays held until it
is released or terminal. A stale re-check never overwrites a later owner act,
rejection, revocation or setting change: its compare-and-set fails and it
records nothing.

*All deferred.* A plan with no eligible order mints a proposal whose items
are all held. Approving it starts no active sprint with zero runnable work.
The sprint stays `held` and is closed `no_eligible_work` when every order is
terminal or at the 72-hour bound. It never blocks the next planning run and
never starts a paid replan.

A plan whose every item drops as `contradicted` follows today's "nothing
grounded" path and never mints an empty sprint. Approval, caps and cadence
are unchanged for eligible work.

**Drift** (a newer version promoted after the pin) is recorded at the terminal
close receipt (K-4), not at an earlier visit.

### Other consumers (named, not claimed)

This change wires the planner only. Each of these is its own task, with the same
pin and scope rules and its own tests:

- refinement and work orders, which carry the pin and `evidence_facts` on each
  order;
- engineer and review context;
- initiative proposals;
- HQ, showing the pinned and the latest version;
- the crew room (#752);
- Alpha and the goal meeting (#724).

## K-4. Retro at the terminal close receipt

The retro is written by the existing terminal close path
(`scheduled/sprint_close.py`, at the terminal receipt), idempotently per
`(tenant, project, generation, decision, window)`. It does not use
`write_sprint_close_learnings`' current call site in `execute_approved`.

- Inputs are the receipts the terminal receipt already binds:
  - engineer runs and their end states and reasons;
  - merge receipts (PR number and merge SHA);
  - reverts;
  - preflight failures by step;
  - the floor and lead records;
  - the owner's sprint review answer, if it exists at close.
- Deterministic rules group the receipts by seat and cause into at most five
  lesson candidates per seat. Each candidate carries its receipt ids. A
  candidate without a receipt is not written. A model may word a lesson later
  but never adds a source or a claim.
- The retro record is frozen. An owner answer that arrives after close, a late
  fulfillment, or a correction is appended as an addendum linked to the retro,
  and may write or supersede a lesson. The frozen record is never rewritten.
- **Independent of close.** The retro runs after the terminal receipt is
  written. Its failure never holds, reopens or delays the terminal close, the
  release state or the next sprint. A failed retro is recorded as
  `retro_pending` and retried idempotently on later close-path visits, at most
  3 times, then shown as `retro_unverified`. It is never silent.
- **Addendum dedupe.** An addendum is keyed by retro id, source kind and the
  source's revision (the feedback answer's revision, or the fulfillment's
  merge receipt). The same source revision never appends twice, and a new
  revision appends a new addendum; nothing earlier is rewritten.

## K-5. Lesson state

Lessons are scoped by tenant, project id, generation, seat and lesson version,
and updated atomically. A lesson from one project never reaches another
project's prompt, even with the same name.

- **presented:** shown in a prompt, stamped with the run and decision.
- **cited:** named by an order's `evidence_lessons`.
- **applied:** an approved order that cites the lesson changed what was done,
  shown by its acceptance criterion or check. Recorded when that order's
  outcome is known.
- **verified:** the change met its check: the repeat defect did not recur, or
  the owner's feedback was answered.

Being presented is not use, and a citation is not application. A lesson that
has not been presented for three closed sprints decays (superseded with reason
`decayed`). Owner-stated constraints and safety lessons never decay. Event rows
that a lesson summarizes are marked superseded by it. They are never deleted.

## K-6. Sprint contract (shadow)

### Floor convergence (Muse, Dec 28, recorded)

- The PO sets the sprint's **minimum meaningful units** from capacity and the
  goal's mix.
- A unit is one outcome with its own acceptance criterion and an outcome id
  assigned at approval. Orders, subtasks and PRs map to an outcome id. A
  shared outcome counts once, however many parents, subtasks or PRs serve it.
- The basis is recorded with the target: the capacity figure and the goal's
  mix it was set from.
- Each unit closes in exactly one state: `met`, `missed` (counts 0), `held`,
  `late` or `unknown`. Unknown is never counted as met.
- Renames and duplicates count zero. A legitimate test-only change counts when
  it carries an assurance contract (K-7).
- The floor is never zero, is frozen at approval, and is never lowered during
  the sprint.
- Misses carry forward, named. They don't block the next sprint.
- "Half the plan" is rejected, because splitting games it.

In this change the target and its basis are recorded on the decision at approval
and reported at close beside the live floor. The live floor is unchanged until
task 8, with the owner's yes.

### Category mix

The plan answers each of:

- feature (1–2);
- fix (2–3);
- devops;
- applicable infra or cost;
- docs;
- security: high or critical findings either resolved or explicitly
  outstanding.

Each answer is an item, or an N/A backed by evidence: a cited fact or the
owner's direction.

- "N/A" is distinct from "could not read" and from "outstanding". A stale,
  contested, inferred or unknown fact cannot back an N/A. An evidence-backed
  N/A and an unresolved answer are recorded as different states.
- A feature uses an existing flag mechanism where the baseline shows one
  (open question 2).
- Cost items rest on measured repo or CI evidence and claim no savings without
  K-7 receipts (open question 1).
- Merged, released, held and late are shown as separate states.
- Gaps are reported on the decision and the sprint review. They don't block
  approval.

## K-7. Outcome contracts (after the #747 repair)

Additive `WorkCheckKind` values, used only when an order declares them:

- **behavior:**
  - two runs, on the base SHA and on the candidate tree, each recorded with the
    full test id, the command, the runner revision, and the exact SHA and tree
    digest;
  - the base run must fail on an assertion. Import errors, errors and
    environment failures don't count;
  - the base run uses the base tree with only the candidate's test files
    added. No production change is applied to the base, so the base failure
    shows the named intended difference and nothing else;
  - the candidate run must pass;
  - a deliberately weakened test fails the check.
- **assurance**, for legitimate test-only work: new or strengthened tests of a
  named behavior that pass on base and candidate, with the coverage named. The
  base doesn't have to fail here. The check confirms from the collected test
  inventory that the named tests are new or stronger in the candidate, and
  that no existing assertion was weakened or removed.

Every outcome contract adds to the existing review, preflight and security
gates; none replaces or relaxes one.
- **rollout:**
  - a flag exists and defaults off;
  - tests cover the on and off behavior;
  - a rollback or expiry is named;
  - the result is "merged, off". "Released" needs the merged build and an
    authorized receipt of the flag's state for the target environment. A
    deploy alone, or the key alone, is not enough.
- **finops:** two comparable receipts, with the same workload, runner,
  measurement window and unit, and a stated direction and target. Without both
  the result is `unmeasured`. A missing cache or unused dependency found by
  inference is a proposal, never a saving. Estimated and realized savings are
  separate.

No model-generated command ever runs as a check.

## Failure behavior

Every new gate fails visibly and narrowly:

- an unreadable source is a gap;
- a refresh failure plans with the previous pin and says so;
- a rejected citation drops that citation only;
- a contract gap is a report, not a block.

Hard stops stay where they are: spend, tenant isolation and destructive actions.

## Acceptance (separate from spec green)

Spec green unlocks implementation only. Live acceptance needs all of these:

- a fresh onboarding through a real Alpha to S0 (#724);
- two consecutive new meaningful sprints on a disposable realistic repo, and on
  go-tally and ts-tally in the cohort, with:
  - exact head and merge tests;
  - reviewed, released, held and late shown separately;
  - caps and consent intact;
  - no manual recovery and no duplicate or no-op orders;
  - a retro whose feedback is applied in the next sprint;
- a comparison with a standalone strong model given the same repo snapshot,
  model, time, budget and permissions, judged by blinded behavioral tests, with
  owner minutes counted;
- compatibility: projects outside the cohort behave exactly as before;
- rollback (switch off) stops refresh and the read path without deleting
  evidence or reopening earlier sprints.
