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

### Source inventory (amendment, #813, Dec 30)

Owner decision (Sidd, Dec 29 22:56 MST, relayed by Muse): build it. Today the
code domain records only counts (`source_files` = 3, no paths), so no fact can
say that `src/formatMoney.ts` exists, and no baseline can contradict a plan
item that assumes it.

The code collector also records the project's **source inventory**: every
source path at the analyzed SHA and the symbols each file exports. Same write
path, fence, fingerprint and versioning as every other fact (K-2).

- **What counts.** A path counts when `crews.api_surface.is_source_path` says
  it is source. Vendored and generated trees (`node_modules/`, `vendor/`,
  `dist/`, `build/`, `.git/`) are never listed. A path that the engineer's
  forbidden-path rule covers, or that names a secret (`.env*`, key or
  credential files), is never listed, so the inventory never says such a
  file exists.
- **Symbols.** Exports come from the existing deterministic readers
  (`py_exports`, `ts_exports`, `go_exports`). A file over 256 KB, or one the
  reader can't parse, is listed with `symbols_unread: true` and no symbols.
  It never reads as "exports nothing".
- **Shape.** One fact per top-level directory, `code/source_inventory:<dir>`
  (`.` for root files). Each fact's value is a sorted list of
  `{path, symbols, symbols_unread}`. One index fact,
  `code/source_inventory_index`, carries the directory list, the counts and
  whether anything was truncated. Every fact is `observed`, kind `observed`,
  evidence `checkout`, with the analyzed SHA as `source_revision` and a digest
  of its value.
- **Bounds.** At most 5,000 paths and 200 symbols per file. Past a bound the
  index says `truncated: true` with the counts left out, and an unlisted path
  is `unknown`, never "absent".
- **Lookup.** `intelligence.query` gains `has_path(path)` and
  `has_symbol(name)`. Each returns `(answer, fact_id)`. The answer is `True`,
  `False`, or `None` when the inventory is missing, truncated past that path,
  stale, contested, or marks that file's symbols unread. Only `True` and
  `False` from a usable fact are evidence.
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

### Existence claims need evidence (amendment, #814, Dec 30)

Owner decision (Sidd, Dec 29 22:56 MST, relayed by Muse): build it. This
reverses the shadow posture above **for existence claims only**. Every other
citation stays recorded, not required.

An **existence claim** is a premise of a plan item, its subtasks included,
that something already exists, or doesn't yet. The planner finds these claims
deterministically, with no model call:

- a symbol in the item's `symbols` (it relies on the symbol existing);
- a path in the item's `files` that the item does not list in a new optional
  `adds_files` field (it changes a file it says exists). Older plans parse
  with an empty `adds_files`, so every path in `files` reads as "exists";
- a symbol in `adds_symbols` or a path in `adds_files` (it says the thing
  doesn't exist yet, so it would duplicate it if it does);
- the premise prose that `plan_grounding` already reads: "builds on",
  "extends", "uses the existing", "README says", a named `#N` or sprint. It
  reads the item's text and the plan's goal, risks and discussion
  (`premise_violations`).

**Evidence.** Each claim needs one of these:

1. **A usable fact from the pinned baseline.** A fact of the plan's pinned
   baseline (K-3 step 2) that was presented or that the server looked up for
   this check, is not stale, contested, inferred, unknown or unverified, and
   answers the claim. `has_path` and `has_symbol` give `True` for "exists",
   or `False` for "doesn't exist yet". The fact id is recorded as the claim's
   evidence, whether or not the model cited it.
2. **The live-repo check.** The equivalent check in `plan_grounding` against
   the default branch: `SymbolLookup`, `FileLookup` or `RefLookup`. It runs
   only when the baseline has no usable answer: the project isn't enabled,
   nothing is pinned, or the inventory answers `None`. Its `True` or `False`
   is evidence. Its `None` (can't tell) is not.

**At mint.** An item with a claim that lacks evidence goes into the planning
crew's one corrective Manager retry, as today's grounding violations do. If
the claim still lacks evidence after the retry, the item is dropped. A parent
falls with its subtask's claim, the same rule `drop_ungrounded` keys on. The
Decision records each drop under `knowledge.existence`, as
`{item, claim, kind, reason, evidence}`. `reason` is one of:

- `contradicted`: the evidence says the opposite, for example a relied-on
  symbol that doesn't exist;
- `would_duplicate`: something it adds already exists;
- `unproven`: no usable answer either way.

An item whose claims all have evidence is planned, and each claim's evidence
id is recorded. A plan whose every item drops follows today's "nothing
grounded" path. It never mints an empty sprint. Approval is unchanged for what
remains.

**Narrow failure.** Each drop is recorded and shown. A drop removes only that
item. A live check that is unavailable (GitHub down) counts as `unproven` for
that claim, never as a pass. The plan records `live_check: unavailable`, so a
run of `unproven` drops shows up as an outage, not as bad plans. No other
citation rule, approval rule, cap or cadence changes.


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
