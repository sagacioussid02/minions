# Tasks: Atomic admission (#166)

No implementation starts until this spec has the 3-way green flag
(Claude ready, Dot no open probes, Muse verified). One PR per task,
based on `main`. Consent, cap values, cadence, crons, merge gates and
settings stay as they are. Paid concurrency is not enabled by any
task here: enforcement replaces today's checks bound-for-bound, and
any widening of who may spend, or how much, is a separate approval.

- [ ] **0. Spec.** This change. Claude gates (Config B), Muse
  reviews, Dot red-teams. Spec only; no implementation authorized by
  the merge.
- [ ] **1. Migration: attempt key, digest, bound vector and step
  records on `budget_holds`.** Attempt-key and generation columns
  with uniqueness per (tenant, attempt key, generation) and a
  partial unique index allowing at most one live generation per
  attempt; an attempt-digest column; a payload column for the bound
  vector and the pinned windows; per-step dispatch records (effect
  id, fence state, holder token, provider key identity,
  sub-allocation) under the hold, with a unique constraint on effect
  id for cost writes. **[Sidd: the migration number is yours to
  approve before this task starts.]**
  Medium risk.
- [ ] **2. The bounds registry (A7).** Every bound from the design's
  table — project monthly, project sandbox with the projectless
  pool, tenant, launch total, launch per-sprint share, operator,
  global, provider — as one definition both runtimes read: cap
  source, window rule, committed rule and exact scope identity per
  bound (provider entries keyed by non-secret key id, per primary
  and fallback; the provider limit read from the registry's recorded
  operator setting per key). Recording a provider key's spend limit
  is an owner-approved policy act, recorded as such; an
  unprovisioned key's bound stands UNCONFIGURED — failing closed
  only once that bound is activated for enforcement, and evaluated
  in shadow only (never refusing an admission) until then. The
  registry also records each bound's activation state, versioned
  with the registry: shadow-only applies only to a bound whose
  recorded activation state affirmatively reads inactive — a
  missing or unreadable activation record is activation-unknown
  and refuses like an enforced bound, never an inferred off.
  Reconciled against `budget.evaluate()`
  and the web route; display-only figures recorded as display-only.
  Each bound is registered at the scope it has today — the global
  bound as every tenant's chat rows across all key identities plus
  its live holds. No cap value
  changes. Medium risk.
- [ ] **2a. Scope migrations (only on Sidd's approval, per bound).**
  Widening the global bound beyond chat-surface rows, or the
  operator bound beyond launch spend: shadow comparison of old-scope
  vs new-scope committed figures first, the stricter existing scope
  in force until approval, then the registry version bump. Each
  migration is its own approval; neither is implied by task 2 or by
  any enforcement flip. Medium risk.
- [ ] **3. `committed` for every bound.** Extend
  `budget_holds.committed` / `committed_in` from one project and
  window to a per-bound computation (project, tenant incl. untagged
  rows, launch total and per-sprint share, operator cohort, global,
  provider per key identity), each in one statement, with live holds
  counted net of their proven consumption — per key/step
  sub-allocation for provider bounds (no cross-key netting), at the
  summed remainder for the shared bounds — and carried across window
  boundaries. Fixtures prove the per-bound figure equals the Python
  rule on the same ledger, including superseded estimates and
  verified-lineage negative rows. Medium risk.
- [ ] **4. `admit` in shadow mode (A1, A2, A2a, A3).** One
  transaction: scope locks in the canonical order (provider, global,
  operator, tenant, project), per-bound committed, attempt key and
  digest, conservative size and bound vector — computed and recorded
  **in a separate shadow record**, while the existing paths still
  decide. Shadow writes no hold, is counted by nothing, and costs
  nothing. Shadow disagreements are logged with both verdicts.
  Each bound's activation state is read in the same transaction:
  an activation-unknown bound refuses by name rather than
  shadowing, and an affirmatively inactive bound whose shadow
  aggregate cannot be read is logged in the shadow record as
  unknown. A
  scope on the JSON hold store is refused by name. Medium-high
  risk.
- [ ] **5. Adversarial verification on real Postgres.** The fixture
  set under "Fixtures" below, run against native Postgres (not
  PGlite): parallel admissions racing each bound, both runtimes
  racing the shared provider bound, two keys' chat replies racing
  the global bound, midpoint and cross-midnight windows,
  crash at each dispatch point, fallback under one hold, attempt-key
  replay, rollover races (concurrent revalidators, old-token retry),
  release racing a delayed caller, writer races (settle, correction,
  release, cap revision)
  against admissions, and mixed old/new workers under shadow. No
  task after this one starts until these pass. Medium risk.
- [ ] **5a. The paid-writer coverage map and cutover fencing.**
  Enumerate every paid writer per bound (both runtimes, fallback,
  tool loops, old fleet, legacy paths). Per bound: each writer
  admits through the one admission, is drained, or is isolated
  behind its own authorized cap and key identity — or the bound is
  recorded as blocked and stays unenforced. No enforcement task
  starts for a bound its map shows as blocked. Medium risk.
- [ ] **6. Enforce for web chat (A5).** The chat route admits under
  the durable message claim before dispatch, with the per-step
  dispatch fence (A2a); the fallback consumes the same hold; the
  cost row goes through the one writer with the hold and effect ids,
  and a failed write marks the hold `unknown`. Enforcement applies
  per bound, only to bounds task 5a shows as fenced for the chat
  cohort. Activating chat enforcement does not activate the provider
  bound: while that bound is affirmatively not yet activated, an UNCONFIGURED
  provider key is evaluated in shadow only and never refuses a chat
  admission — the fail-closed rule for an unconfigured key starts
  only when the provider bound itself is activated. An activation
  state that cannot be read for an applicable bound answers with
  the same distinct 503 as an unreadable aggregate — never shadow,
  never an inferred off. The #835 429/503 answers are unchanged. **[Sidd: the
  enforcement flip for the chat surface is yours to approve.]**
  Medium-high risk.
- [ ] **7. Enforce for crew calls (A1).** `reserved()` and its
  callers move to the one admission; `budget.evaluate()`'s separately
  read bounds (sandbox lifetime, launch total and per-sprint share,
  operator pause) stop being separate decisions for admitted calls.
  Enforcement applies per bound, only to bounds task 5a shows as
  fenced for the crew cohort. **[Sidd: the enforcement flip for the
  crew surface is yours to approve.]** Medium-high risk.
- [ ] **8. The unknown-hold operator surface (A4).** A listing of
  live `unknown` holds, oldest first, with bound vectors and the
  release-with-reason action (`minions budget release` reaches the
  same holds). No auto-release, no expiry job. Low risk.
- [ ] **9. #752 hand-off note.** Record in the Crew Room change that
  R-3's admission prerequisite is met by tasks 6–7 being live and
  clean. R-3 itself stays dark; switching it on is #752's own gate,
  not this change's. Low risk.

## Fixtures every implementation PR keeps green

- two admissions racing one project bound on real Postgres: exactly
  one hold, one refusal naming the bound;
- two projects of one operator racing the operator bound: exactly
  one admission, although both project bounds had headroom;
- a Python admission and a web admission racing the shared provider
  bound: exactly one, and the provider bound counts both surfaces
  under its key;
- two chat replies under two different provider keys racing the
  global bound: both count against it regardless of key, exactly one
  admitted; attempts under independent keys are neither charged
  against nor refused by each other's provider bounds;
- an admission whose size is below the conservative floor is raised
  to the floor; a fallback dispatch charges inside the same hold;
- a cost row above the reserved amount is written in full, counts
  immediately, and flags the hold as overrun;
- the same attempt key admitted twice returns one hold; the same key
  with a different scope or smaller size is refused;
- settle and release replayed return the original receipt; a release
  with a different reason is refused;
- a crash after dispatch leaves an `unknown` hold counting in full,
  with no expiry path able to zero it;
- an admission pinned at 23:59:59 UTC settles into its own window
  after midnight, and a straddling admission checks every bound
  against the one pinned instant;
- a bound that cannot be read refuses the admission and writes
  nothing; a malformed aggregate keeps the #835 503 behaviour;
- with the admission store unreachable, paid calls fail closed and
  nonbillable work — reads, planning, the room timeline — proceeds;
- a scope still on the JSON hold store is refused by name, never
  admitted approximately;
- the launch total (and a sprint's per-sprint share) exhausted while
  every other bound has headroom: the admission is refused naming the
  launch bound; projectless spend across two sandbox projects draws
  on the shared pool as `budget.evaluate()` counts it today;
- two real workers racing one attempt key: exactly one sends, one
  cost row per effect; crashes at the pre-send marker, in the send,
  after the response and before the row write each reconcile as
  `unknown` on retry and are never resent; a late stale claimant
  sends nothing; a settled attempt replayed returns its receipt and
  dispatches nothing;
- the primary's row landed and the fallback's usage unknown: the
  hold counts the landed spend plus the unresolved remainder, never
  the full reservation on top; a duplicate cost write for one effect
  id yields one row; a late row after an operator release lands in
  full and counts;
- a hold pinned before midnight with no usage, and one partly
  consumed across a month boundary: the remaining carries into the
  new window's committed figure without double counting, and a
  delayed dispatch past the pinned window revalidates atomically or
  is refused;
- writer races on real Postgres: settle vs admission, correction vs
  release, cap revision vs admission, provider-key routing change vs
  admission — each observes exactly one ordering, and no bound is
  overspent;
- window rollover: two concurrent revalidators/replayers produce
  exactly one next generation; the old generation's token fails its
  fence afterwards; a rollover with a step already fenced is refused
  and the old exposure carries; a settled generation is never
  resurrected;
- per-key sub-allocations: primary $0.40 under key A and fallback
  $0.60 under key B reserve $1.00 once at the shared bounds and
  $0.40/$0.60 at the keys; A's landed row does not reduce B's
  outstanding; the same steps under one key combine; a signed
  correction lands as an idempotent adjustment, never a second base
  charge;
- release racing a delayed caller: the release revokes the unsent
  token in the same write, headroom returns only after the
  revocation is durable, and the delayed caller sends nothing; a
  release replayed with the same reason returns the receipt
  unmutated;
- opposite fallback orders (A→B vs B→A) acquiring provider locks in
  globally sorted order: no deadlock on real Postgres;
- shadow mode over mixed old/new workers: no hold written, committed
  and settled figures unchanged from the deciding paths, and no
  double reservation; a bound the coverage map shows as shared with
  an unfenced writer stays unenforced;
- an UNCONFIGURED provider bound that is affirmatively not yet activated, under
  web-first chat enforcement: the provider verdict is recorded in
  shadow only and a chat reply passing every enforced bound is
  admitted, never refused for the provider bound; the same key,
  after the provider bound is activated, is refused naming the
  provider bound as unconfigured;
- an enforced bound whose recorded activation state is missing or
  unreadable at admission: the admission is refused before dispatch
  (web chat: the distinct 503), no hold is written, and the bound
  is not shadow-evaluated as a substitute; an affirmatively
  inactive provider bound whose shadow aggregate cannot be read:
  the shadow record marks its verdict unknown and a chat reply
  passing every enforced bound is still admitted;
- spend under two different provider keys, and a fallback from one
  key to the other: each step counts against its own key's provider
  bound; an attempt whose key identity cannot be established is
  refused before dispatch.
