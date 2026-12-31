# Company knowledge

## ADDED Requirements

### Requirement: Knowledge runs only for an explicit cohort
Refresh and the planning read path SHALL run only for projects named in `MINIONS_INTELLIGENCE_COHORT` while `MINIONS_INTELLIGENCE_REFRESH` is unset or `on`. An unset, empty or malformed cohort SHALL enable no project, and a malformed switch SHALL fail closed as `off`. A disabled project SHALL plan exactly as before this change.

#### Scenario: The setting is unset
- **WHEN** neither setting is set
- **THEN** no refresh runs and no plan shows a knowledge section

#### Scenario: A malformed cohort
- **WHEN** the cohort holds one valid key and one malformed key
- **THEN** no project is enabled and the malformed setting is reported

#### Scenario: A malformed switch
- **WHEN** the switch holds a value other than `on` or `off`
- **THEN** it is treated as `off` and reported

#### Scenario: Kill switch with a cohort
- **WHEN** a project is in the cohort and the switch is `off`
- **THEN** no refresh runs, no baseline is read for planning, and the plan's knowledge field is cleared

### Requirement: One transactional, fenced write path
A refresh SHALL check eligibility before any clone or API call, collect within a total deadline, and commit in one transaction. The commit SHALL take the scope's lock, compare-and-set its claim, re-check enablement, generation and repo, allocate the version from the maximum stored version, insert, compare-and-set the current pointer, and write its receipt. A failed baseline SHALL never be inserted.

#### Scenario: Two refreshes race
- **WHEN** two refreshes of the same scope commit together
- **THEN** exactly one version is promoted and the other records `superseded`

#### Scenario: A delayed worker
- **WHEN** a refresh that collected SHA A commits after a refresh of SHA B was promoted
- **THEN** the A version is discarded as `superseded` and B stays current

#### Scenario: An unpromoted version exists
- **WHEN** a stored version is not current after an interrupted earlier refresh
- **THEN** the next refresh allocates a higher version and succeeds

#### Scenario: The generation changes mid-refresh
- **WHEN** the project's generation is bumped while a refresh collects
- **THEN** the commit fails closed and nothing is promoted

#### Scenario: A storage integrity error
- **WHEN** the insert fails with an integrity or foreign-key error
- **THEN** the receipt says `failed` with a storage reason, never a lost race

#### Scenario: An exception carries a token
- **WHEN** a refresh exception message contains a token or a database URL
- **THEN** no receipt, job outcome, log line or plan stamp stores it

### Requirement: Claims are fenced and sources re-verified
A refresh SHALL claim its scope with a unique attempt id and an epoch higher than any before it, and SHALL stop reading and never commit once its claim is no longer the highest unexpired one. Just before commit it SHALL re-verify its grant, the remote default head and the roster and direction revisions with one bounded read. No lock SHALL be held across a network call.

#### Scenario: A lease expires and another worker takes over
- **WHEN** worker A's lease expires, worker B claims with a higher epoch, and A finishes collecting before B promotes anything
- **THEN** A reads nothing further, its commit is discarded as `superseded` with reason `lease_lost`, and A never promotes

#### Scenario: The grant is revoked during collection
- **WHEN** the tenant's grant is removed while a refresh collects, with the same repo and generation
- **THEN** the re-verification fails, nothing is committed, and the receipt says `failed` with reason `no_access`

#### Scenario: The head moves with no newer version
- **WHEN** the remote default head moves after collection and no newer baseline exists
- **THEN** the collection is discarded as `superseded` with reason `source_moved` and the project is due again

#### Scenario: The re-read is unavailable
- **WHEN** the pre-commit re-verification cannot be read
- **THEN** nothing is published as current and the receipt says `failed` with reason `unverified`

### Requirement: Identity, access and Beta are respected
Refresh SHALL read only through the tenant's grant, from a working tree scoped to tenant, project and generation, whose remote equals the manifest's repo, with a GitHub client for that repo. It SHALL NOT write a first baseline for an enrolled project before Beta's first commit.

#### Scenario: An enrolled project before its first baseline
- **WHEN** an enrolled project has no current baseline
- **THEN** refresh skips it with reason `enrolled_before_beta` and writes nothing

#### Scenario: A client for another repo
- **WHEN** the GitHub client passed in is for a different repo
- **THEN** the refresh refuses before any read

#### Scenario: A revoked grant
- **WHEN** the tenant's grant for a private repo is missing
- **THEN** the checkout is a `no access` gap and no public or operator fallback is tried

#### Scenario: A legacy project
- **WHEN** an enabled legacy project gets its first baseline
- **THEN** its startup mode, enrollment and 0045 snapshot are unchanged

### Requirement: Freshness and catch-up
Each refresh SHALL write a receipt. Each visit SHALL refresh at most 3 due projects, oldest due first, within a 10-minute deadline, with failure backoff. A new default-head SHA, roster or direction revision SHALL be refreshed at the next visit with room, and other same-SHA changes within 24 hours plus one tick. A project past its due time by more than one tick SHALL be recorded as overdue. No trigger SHALL cause a model call.

#### Scenario: Paused, manual or weekly projects
- **WHEN** an enabled project is paused or on a manual or weekly cadence
- **THEN** its refresh due rule is the same, and its sprint cadence is unchanged

#### Scenario: Rotation across projects
- **WHEN** four projects are due and the first one keeps failing
- **THEN** each visit takes the oldest due first, the failing one backs off, and no project waits more than its due time plus one tick without an overdue record

#### Scenario: A refresh fails after a merge
- **WHEN** a refresh attempt fails
- **THEN** a later tick retries it after the backoff, independent of any other job's watermark

#### Scenario: A project with no merges
- **WHEN** an enabled project has no merge for two days
- **THEN** it has a `written` or `unchanged` receipt from each day

#### Scenario: Same SHA, changed issues
- **WHEN** issue #3 closes and #4 opens at the same SHA
- **THEN** the next refresh writes a new version

#### Scenario: Same SHA, revised direction
- **WHEN** the approved direction moves from version 1 to version 2 with the same goal text
- **THEN** the next refresh writes a new version

#### Scenario: Nothing changed
- **WHEN** a refresh reads the same evidence content a day later
- **THEN** it records `unchanged` and writes no version

### Requirement: The catch-up tick is reachable for enabled tenants
For a tenant with an enabled project, the scheduler SHALL materialize a refresh-only `proposal_check` visit every 6 hours whether or not a proposal is pending. Tenants without an enabled project SHALL be unchanged. A refresh-only visit SHALL do no proposal work, and the refresh branch SHALL never change the proposal branch's outcome.

#### Scenario: An idle tenant with no proposal ever pending
- **WHEN** a tenant has an enabled project and has never had a pending proposal, and the scheduler materializes twice 24 hours apart
- **THEN** a refresh-only visit is queued each time and the project is refreshed

#### Scenario: A proposal was pending and is now resolved
- **WHEN** a proposal was pending, a visit ran, the proposal was resolved, and 24 hours pass
- **THEN** a refresh-only visit is still queued for the enabled project

#### Scenario: A tenant outside the cohort
- **WHEN** a tenant has no enabled project and no pending proposal
- **THEN** no `proposal_check` job is queued, exactly as before

#### Scenario: A refresh-only visit
- **WHEN** a visit runs with no pending proposal
- **THEN** no proposal work and no model call happen

### Requirement: Check evidence is exact
Check-run facts SHALL count only runs whose recorded head SHA equals the analyzed SHA, SHALL treat a missing SHA as unknown, and SHALL NOT count skipped or neutral runs as passes.

#### Scenario: Only a skipped check
- **WHEN** the only check run on the SHA completed as skipped
- **THEN** the fact is `skipped_only`, not `passed`

#### Scenario: A run without a SHA
- **WHEN** a check run has no head SHA
- **THEN** it is not counted as on the analyzed revision

### Requirement: Planning reads one pinned, scoped baseline in shadow
For an enabled project, planning SHALL pin the current baseline of the current generation, show at most 20 labelled facts, record the presented ids, and keep only presented ids as citations, in every order including subtasks. The server SHALL stamp the plan's knowledge field on every plan and SHALL drop any model-supplied value. An uncited order SHALL still be planned.

#### Scenario: A citation that was not presented
- **WHEN** an order cites a valid fact id of the pinned baseline that was not shown
- **THEN** the citation is rejected and recorded

#### Scenario: A citation in a subtask
- **WHEN** a subtask cites an id from another project
- **THEN** it is rejected and recorded as that subtask's citation row

#### Scenario: A context for another project
- **WHEN** a knowledge context for one project is passed to planning for another
- **THEN** it is refused and the mismatch recorded

#### Scenario: A stale planning context
- **WHEN** the project's generation changes between pinning and planning
- **THEN** the context is refused for its generation and the plan records the mismatch

#### Scenario: An enrolled project with a stored baseline but no Beta receipt
- **WHEN** a baseline exists but Beta's first baseline receipt for this generation does not
- **THEN** nothing is pinned for planning

#### Scenario: A forged stamp
- **WHEN** the model's output carries a knowledge field and the project is disabled
- **THEN** the stored plan's knowledge field reads disabled and no evidence ids remain

#### Scenario: A stale or contested fact is cited
- **WHEN** an order cites only stale or contested facts
- **THEN** it is counted as citing unusable evidence, not as grounded

#### Scenario: A refresh lands mid-plan
- **WHEN** a newer baseline is promoted while a plan runs
- **THEN** the plan keeps its pinned version and the drift is recorded at the terminal close

#### Scenario: A generation from before a repo replacement
- **WHEN** a baseline of an older generation is passed as current
- **THEN** it is refused for planning

### Requirement: The code inventory records paths and exported symbols (amendment, #813)
The code collector SHALL record, per baseline, the source paths its readers cover at the analyzed SHA and the module-qualified symbols each file exports, as versioned facts with `classification: observed`, `kind: corroborated` and the analyzed SHA as their revision. Every path SHALL be `listed`, `not_listed` (covered and absent) or `not_covered` (unknown); only `not_listed` SHALL answer absent. It SHALL NOT list vendored, generated, forbidden or secret paths, and every question about forbidden or secret paths SHALL answer unknown, from the inventory and from any live check. A file whose symbols cannot be read, including one with an unresolved re-export, SHALL be marked unread, never "exports nothing". Each fact SHALL stay within 64 KB serialized and the inventory within 1 MB, and the planner SHALL receive only the index, never the inventory wholesale.

#### Scenario: A file exists on the analyzed SHA
- **WHEN** `src/formatMoney.ts` exports `formatMoney` at the analyzed SHA
- **THEN** `has_path("src/formatMoney.ts")` and `has_symbol("formatMoney", path="src/formatMoney.ts")` answer true with the inventory fact's id

#### Scenario: The same name in two modules
- **WHEN** two listed files both export `formatMoney`
- **THEN** `has_symbol("formatMoney")` without a path answers unknown

#### Scenario: A file the inventory does not cover
- **WHEN** a plan asks about `README.md`, `.github/workflows/ci.yml`, a Java file or a test
- **THEN** `has_path` answers unknown, never false

#### Scenario: A path past the bound
- **WHEN** the inventory is truncated and a path is not listed
- **THEN** `has_path` answers unknown for it, never false

#### Scenario: A secret or forbidden file
- **WHEN** the checkout holds `.env.production` or a forbidden path
- **THEN** no inventory fact lists it and every lookup about it answers unknown

#### Scenario: A comment, a wildcard or an unparsable file
- **WHEN** a file declares `formatMoney` only in a comment, re-exports with `export * from`, or cannot be parsed
- **THEN** `has_symbol` answers unknown for names it might export, never true or false

#### Scenario: A rename
- **WHEN** a file is renamed and nothing else changes
- **THEN** the fingerprint changes and a new version is written

### Requirement: Existence claims need evidence at mint (amendment, #814)
A plan item, subtasks included, whose premise claims, with an explicit create or modify intent, that a file, symbol or prior work exists, or that something it creates does not exist yet, SHALL have evidence for each claim: a usable fact of the pinned baseline, an earlier grounded item of the same plan that creates it, or the live-repo check tied to one observed default-branch SHA. Paths with no intent (older plans) SHALL NOT be claims. Claims and evidence SHALL be recorded under `knowledge.existence` for every plan. In `shadow` (the default) recording SHALL be the only effect: no item SHALL drop or defer, and no claim SHALL be fed into the corrective retry. Only a project whose `existence_claims` setting is `enforce`, set by the owner, SHALL act on claims. After the one corrective retry, only an item whose relied-on claim is `contradicted` SHALL be dropped, and dependents of a dropped producer SHALL drop with it. A create claim on something that exists (`exists_conflict`) SHALL be advice for the retry and SHALL NOT drop the item; only the separate #807 strict branch MAY close a proposal as a duplicate. An `unproven` claim, whatever its sub-reason, SHALL NOT prove the opposite: in `enforce` it SHALL defer only its item and the items that rely on it, re-checked by the proposal lifecycle without a model call or new paid planning at most 3 times within 72 hours, ending in exactly one terminal receipt. Execution eligibility SHALL be a durable per-order receipt, separate from the immutable approved source, joined at refinement and at every dispatch, claim and materialization lane. Ordinary approval SHALL run eligible orders only and SHALL NOT release a deferred order. Only an explicit, recorded owner acceptance of the item SHALL release it, or a grounded re-check under the existing approval. A dependent SHALL run only after its producer is delivered. A stale re-check SHALL NOT overwrite a later owner act, rejection, revocation or setting change. A stale baseline SHALL be used only where the compare between the pinned and observed SHAs is proven complete. Every other citation SHALL stay recorded, not required.

#### Scenario: Shadow by default
- **WHEN** a project's `existence_claims` is unset
- **THEN** every claim and its evidence is recorded, no claim is sent to the corrective retry, and the minted plan and its paid retry are the ones today

#### Scenario: A relied-on symbol that does not exist
- **WHEN** an enforce project's item relies on `formatMoney` in `src/money.ts` and the inventory answers false
- **THEN** after the retry the item is dropped as `contradicted` with the inventory fact id

#### Scenario: Creating what already exists
- **WHEN** an enforce project's item creates `src/formatMoney.ts` and the inventory answers true
- **THEN** the retry is asked to correct the intent to modify or name what is new, the item is kept whatever the retry returns, and the claim is recorded as `exists_conflict` with the inventory fact id

#### Scenario: Creating over an existing stub
- **WHEN** an enforce project's item creates a working `formatMoney` and `src/formatMoney.ts` exports a `formatMoney` that returns an empty string
- **THEN** the item is kept and recorded as `exists_conflict`; nothing at mint treats the stub as the requested behaviour

#### Scenario: Creating over a partial implementation
- **WHEN** an enforce project's item adds negative-value handling to a `formatMoney` that exists and handles positive values only, and the Manager left the intent as create
- **THEN** the item is kept, recorded as `exists_conflict`, and the retry is told to mark the file modify

#### Scenario: A duplicate is closed only by the strict branch
- **WHEN** a pending proposal repeats work already on main
- **THEN** no existence claim closes it; only the #807 strict branch can, under its own conditions, and while that branch is off the owner decides

#### Scenario: An ordered producer
- **WHEN** item 1 creates `src/api.ts` exporting `fetchTotals` and item 2 relies on it
- **THEN** item 2's claim is grounded by item 1; if item 1 drops, item 2 drops as `producer_dropped`; a later item never grounds an earlier one

#### Scenario: Old-shape new files
- **WHEN** an older plan lists new docs, test or CI files in `files` with no intent
- **THEN** those paths are not claims and nothing drops for them

#### Scenario: A stale baseline
- **WHEN** the pinned SHA is behind the observed head and a claim's path changed in between
- **THEN** that claim goes to the live check at the observed head; untouched paths use the baseline

#### Scenario: The live check is down
- **WHEN** no baseline answers a claim of an enforce project and the live check is unavailable
- **THEN** the claim is `unproven` (`live_unavailable`), only that item and the items relying on it are deferred, the plan's other items are minted as usual, and the deferral is re-checked later without new paid planning

#### Scenario: Every unknown reason defers, never drops
- **WHEN** an enforce project's claim is unproven for `unsupported_stack`, `lookup_budget`, `truncated_inventory`, `incomplete_compare`, `forbidden_path`, `parse_ambiguous` or `stale_grant`
- **THEN** the claim never counts as contradicted or as existing, nothing drops for it, and only its item and dependents defer

#### Scenario: A deferral ends in one receipt
- **WHEN** a deferred order is re-checked or acted on
- **THEN** it ends in exactly one terminal receipt: `grounded_released`, `owner_released`, `contradicted`, `expired_unknown` (after 3 re-checks or 72 hours; the owner may still accept it explicitly), `declined` or `superseded`, recorded on the order

#### Scenario: Approving a mixed plan while a claim is unknown
- **WHEN** the owner approves a plan of A (an unknown claim), B (independent) and C (relies on A)
- **THEN** only B is refined, queued and run; A and C are held with their reasons, their approved source and order ids unchanged

#### Scenario: A deferred item is released
- **WHEN** A's claim re-checks grounded, or the owner explicitly accepts A naming its revision and the affected orders
- **THEN** A alone is refined and queued exactly once under the existing approval, with one terminal receipt; C waits until A is delivered

#### Scenario: Two claims on one item
- **WHEN** an item has one grounded claim and one unknown claim
- **THEN** the item stays deferred until every claim is grounded, or the owner explicitly accepts it

#### Scenario: A stale re-check after an owner act
- **WHEN** a re-check finishes after the owner rejected the proposal, a grant was revoked, or the repo or generation changed
- **THEN** its compare-and-set fails, nothing is released, and the receipt stays `declined` or `superseded`

#### Scenario: Leaving enforce while an item is deferred
- **WHEN** the owner switches `existence_claims` to shadow or off
- **THEN** new plans stop deferring, but an already deferred order stays held until it is released or terminal; the switch is not a permission to run

#### Scenario: Owner acceptance cannot override access
- **WHEN** an item is unknown because its path is forbidden or the grant is revoked
- **THEN** the owner cannot accept it past that, and the normal gates hold

#### Scenario: Everything deferred
- **WHEN** no order of an approved plan is eligible
- **THEN** no active sprint with zero runnable work starts; the sprint is held, closes `no_eligible_work` when every order is terminal or at the bound, and the next planning run and cadence are not blocked

#### Scenario: A deferral never blocks planning
- **WHEN** a proposal holds a deferred item
- **THEN** the proposal is resolved by the owner like any other, no new paid planning is started for the deferral, a later planning run is not held by it, and an independent wave runs as usual

#### Scenario: A compare with a rename or a deletion
- **WHEN** a path a claim names was renamed or deleted between the pinned and observed SHAs
- **THEN** both the old and new paths of the rename, and the deleted path, count as touched and go to the live check

#### Scenario: A compare that cannot be proven complete
- **WHEN** the compare between the pinned and observed SHAs is unreadable, truncated or shows the branches diverged
- **THEN** no path is assumed untouched; every claim goes to the live check at the observed head, or is unproven (`incomplete_compare`) if that is unavailable

#### Scenario: A subtask's claim
- **WHEN** a subtask in an enforce project relies on a symbol that does not exist
- **THEN** its top-level item is dropped and the drop names the subtask's claim

#### Scenario: Every item drops
- **WHEN** every item of an enforce project's plan drops after the retry
- **THEN** no empty sprint is minted and the plan takes today's "nothing grounded" path

#### Scenario: A claim with evidence
- **WHEN** every claim of an item has evidence
- **THEN** the item is planned and each claim's evidence id is recorded, cited or not

### Requirement: A frozen retro and scoped lessons
The terminal close receipt SHALL write one retro per sprint window, idempotently, whose every line cites a receipt, and at most five lessons per seat with sources. Late feedback SHALL be appended as an addendum. Lessons SHALL be scoped to tenant, project, generation and seat, and SHALL distinguish presented, cited, applied and verified.

#### Scenario: The terminal visit runs twice
- **WHEN** the terminal close visit is retried
- **THEN** one retro exists for the window

#### Scenario: The retro fails
- **WHEN** the retro write fails at the terminal close
- **THEN** the close, the release state and the next sprint are unaffected, the retro reads `retro_pending`, and after 3 failed retries it reads `retro_unverified`

#### Scenario: The same feedback arrives twice
- **WHEN** the same owner answer revision is delivered twice after close
- **THEN** exactly one addendum exists for it

#### Scenario: The owner answers after close
- **WHEN** the sprint review answer arrives after the terminal receipt
- **THEN** an addendum links it and the frozen retro is unchanged

#### Scenario: A presented lesson
- **WHEN** a lesson is shown in a prompt and no order cites it
- **THEN** it is presented, not applied

#### Scenario: Same project name in two tenants
- **WHEN** two tenants each have a project named go-tally
- **THEN** neither's lessons appear in the other's prompt

### Requirement: The sprint contract is recorded honestly in shadow
At approval, the decision SHALL record the minimum meaningful units set from capacity and goal, with that basis, never zero, frozen, each unit with an outcome id, and the category answers with evidence-backed N/A kept separate from unresolved answers. Each unit SHALL close as met, missed, held, late or unknown, and a shared outcome SHALL count once. Gaps SHALL be reported and SHALL NOT block approval or change the live floor.

#### Scenario: Two PRs for one outcome
- **WHEN** two merged PRs share one acceptance criterion
- **THEN** they count as one unit

#### Scenario: A parent and its subtask serve one outcome
- **WHEN** a parent order and its subtask both map to one outcome id
- **THEN** the floor counts that outcome once

#### Scenario: An outcome that cannot be read
- **WHEN** a unit's outcome evidence is missing at close
- **THEN** it reads `unknown` and does not count as met

#### Scenario: N/A on a stale fact
- **WHEN** security is marked N/A citing only a stale fact
- **THEN** the decision shows a security contract gap
- **AND** approval works as it does today

#### Scenario: A flagged feature merges
- **WHEN** a feature behind a default-off flag merges with no flag-state receipt
- **THEN** it shows as merged and off, not released

### Requirement: Outcome contracts pass only on deterministic receipts
Behavior, assurance, rollout and finops checks SHALL pass only on deterministic receipts bound to the tested base and candidate. Missing receipts SHALL read unknown or unmeasured, never pass. No model-generated command SHALL run as a check, and no contract SHALL relax an existing review, preflight or security gate.

#### Scenario: The base fails on an import error
- **WHEN** the named test errors on the base with an import error
- **THEN** the behavior check does not pass

#### Scenario: Test-only assurance
- **WHEN** a new test of a named behavior passes on base and candidate with an assurance contract
- **THEN** the unit counts, and no behavior check is required

#### Scenario: A finops check with one receipt
- **WHEN** only the candidate's CI duration is measured
- **THEN** the finops check reads unmeasured

### Requirement: Behavior and assurance checks isolate the intended change
A behavior check's base run SHALL use the base tree with only the candidate's test files added. An assurance check SHALL confirm from the collected test inventory that the named tests are new or stronger in the candidate and that no existing assertion was weakened or removed.

#### Scenario: A base run with production changes
- **WHEN** a behavior check's base run includes the candidate's production change
- **THEN** the check does not pass

#### Scenario: Test-only work that weakens an assertion
- **WHEN** a test-only change removes an existing assertion while adding a new test
- **THEN** the assurance check does not pass
