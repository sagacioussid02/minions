# Design: atomic admission

## Principles

- **Admission is a reservation, not a reading.** A check that is not
  inside the transaction that writes the hold is a forecast, not a
  bound. Every paid dispatch runs under a hold that was written before
  the dispatch and counts against every bound from that moment.
- **One rule, already written.** What a bound has committed is
  `budget_holds.committed`: effective ledger spend plus live holds'
  remaining, with consumption read from the ledger rows a hold owns,
  never from a stored gross figure. This design extends that rule from
  one project and window to every bound; it does not invent a second
  accounting.
- **The ledger stays the only record of money spent.** A hold is never
  spend. Actual cost lands as cost rows through the one writer
  (`minions.cost.pg_insert` in Python, its web counterpart for chat),
  each stamped with the hold it belongs to.
- **Uncertainty counts, visibly, until it is resolved.** An effect
  whose usage cannot be established is `unknown` and counts — in
  full while nothing about it is known, and by its unresolved
  remainder (per key/step sub-allocation, A3/A4) once part of it is
  proven. Nothing in this design expires, sweeps or estimates an
  unknown hold to zero.

## The bounds

Every admission is checked against each bound that applies to its
scope. A bound is a cap, a window and a committed figure computed by
the shared rule. The registry below enumerates **every bound enforced
in code today** — including the launch bounds `budget.evaluate()`
checks, which an earlier draft of this design omitted. Before any
enforcement task starts, the registry SHALL be reconciled against
`budget.evaluate()` and the web chat route; an enforced bound missing
from the registry blocks enforcement until the registry is amended.
A figure that is only displayed (for example the weekly budget shown
in HQ) is recorded in the registry as display-only and SHALL NOT
become an enforced bound by this change.

Each registry entry names, exactly: the project/repo or the tenant id
or the operator cohort it scopes to; for provider bounds, the actual
provider account/key identity for the primary **and** each fallback,
identified by a non-secret key id (never the raw secret); the cap
value and a registry version; and the window rule. A cap that is
null, missing or malformed refuses admission (fail closed) once
its bound is enforced — a bound whose recorded activation state
affirmatively reads inactive, the UNCONFIGURED provider bound
included, is shadow-only until activation (see the Provider row
and "Phasing"); a bound
is unlimited only when the registry records it as explicitly
unlimited — unlimited is never inferred from absence. Activation
is itself a recorded registry state, read in the admission
transaction: shadow-only is never inferred from a missing or
unreadable activation record. A bound whose activation state
cannot be established from the current registry version is
**activation-unknown** and refuses admission like an enforced
bound, naming itself, before any dispatch — it is not treated as
inactive and is not shadow-evaluated as a substitute.

| Bound | Cap source today | Window | Counts |
|---|---|---|---|
| Project monthly | manifest `monthly_budget_usd` | calendar month | the project's effective spend + its live holds |
| Project sandbox | manifest `sandbox_budget_usd` when set | lifetime | the project's effective spend + its live holds; projectless (untagged) spend counts against the tenant's sandbox projects through the shared projectless pool `budget.evaluate()` uses today |
| Tenant | tenant `cost_cap_daily_usd` (chat), tenant-scoped manifest sums (crew) | UTC day; lifetime where a sandbox cap applies | the tenant's effective spend across its projects, incl. untagged rows, + its live holds |
| Launch total | launch budget setting read by `budget.evaluate()` | launch window | effective spend of the launch cohort + its live holds |
| Launch per-sprint share | launch per-sprint share/held figures read by `budget.evaluate()` | per sprint | the sprint's effective spend + its live holds, against its share of the launch total |
| Operator | operator daily cap setting (launch `operator_cap`) | UTC day | effective spend of the operator's cohort + its live holds |
| Global | `MINIONS_AGENT_CHAT_GLOBAL_DAILY_BUDGET_USD` (web) | UTC day | effective spend of every tenant's `surface = 'agent_chat'` rows — all tenants, all key identities, no key filter and no crew rows, exactly as `agentChatSpendTodayAllTenants()` sums them today — plus the live holds charged against this bound |
| Provider | the bounds registry entry for that key identity: the provider account's configured spend limit for the key, recorded as an operator setting per key id (provisioning that setting is an owner-approved policy act — see below). Until such a setting exists for a key, that key's provider bound is UNCONFIGURED. Once that bound is ACTIVATED for enforcement, admissions under the unconfigured key fail closed; while the bound is affirmatively recorded as not yet activated, it is evaluated in shadow only and never refuses an admission (see "Phasing") | provider window | effective spend of every tenant spending under that key identity, every surface, + all live holds under it |

Two scope widenings were proposed by an earlier draft and are **not**
corrections this change may make on its own: the global bound today
counts only `surface = 'agent_chat'` rows, and the operator bound
today pauses launch work only. Counting every surface under the
global cap, or chat spend under the operator cap, changes those
bounds' effective scope, not just their values. Each such widening
is a **policy migration**: it requires the owner's explicit approval,
a shadow comparison of old-scope vs new-scope committed figures, and
the stricter existing interpretation stays in force until the
migration is approved. Until then, admission enforces each bound at
exactly the scope it has today — bound-for-bound, no wider and no
narrower.

Two consequences of keeping today's scopes exactly. First, the
global bound's chat scope spans **every** key identity in use: a
chat reply counts against it whichever provider key served it, and
the live holds charged against it count too, until the approved
migration above says otherwise. Second, the provider bound is the
one that follows the key: it counts both surfaces (chat and crew)
spending under its key identity, in spend and in live holds alike —
so a cross-surface race is arbitrated by the shared provider bound
today, and by the global bound only after its scope migration is
approved. And a provider limit does not exist until it is
provisioned: recording a provider account's spend limit in the
registry is itself an owner-approved policy act — setting a cap,
not discovering one — and until that approval the key's bound stays
UNCONFIGURED. An UNCONFIGURED bound fails closed only once it is
ACTIVATED for enforcement; before activation it is shadow-only and
never refuses an admission (A7, "Phasing").

Provider attribution follows the key actually spent under: a tenant's
spend counts against a provider bound only when the call was made
under that bound's key identity, for the primary and for each
fallback separately. Tenants are never attributed to a provider whose
credentials they did not use. Spend whose key identity cannot be
established fails closed — it is attributed to no provider by
inference, and the admission that produced it is refused or, after
dispatch, reconciled as `unknown` (A4).

Windows are pinned at admission: the admission instant is captured
once, in UTC, as #835 already does for the web reads, and the hold
records the window it was charged against. How a pinned window
interacts with actual ledger timestamps is specified under
"Windows, timestamps and carry-over" below.

## A1. One admission, one transaction

`admit(scope, attempt, size)` runs in one Postgres transaction:

1. Take the scope advisory locks in one fixed canonical order —
   provider, global, operator, tenant, project — so two admissions
   for different projects of one tenant serialize on the shared
   bounds and cannot deadlock. (Today's per-(tenant, project) key,
   `budget_hold:{tenant_uuid}:{project}`, stays the project lock; the
   wider scopes, provider included, get keys of the same spelling.)
   Within one class, an attempt that touches several identities — a
   primary and its fallbacks under different provider keys, say —
   takes those locks in one globally sorted order by identity, so
   an attempt falling back A→B and another falling back B→A acquire
   in the same order and cannot deadlock either.
2. For each applicable bound, compute committed with the shared rule
   in one statement per bound (the `committed_in` shape: ledger sum
   plus live-holds sum, one snapshot per statement, all inside the one
   transaction). Each bound's activation state is read from the
   registry in the same transaction: a bound affirmatively recorded
   inactive is evaluated for the shadow record only ("Phasing"), and
   a bound whose activation state cannot be established refuses
   under step 3 like an enforced bound whose figure cannot be read.
3. If any bound's headroom is below the size, refuse with a
   `BudgetExhaustedError` naming that bound, its cap, its committed
   figure and the amount asked. Nothing is written.
4. Otherwise insert one hold carrying: tenant, project, operation, the
   attempt key and attempt digest (A2), the size (A3), the pinned
   window per bound, and the bound vector — each bound's cap and
   committed figure at admission — so a later dispute can be settled
   from the hold itself.

The locks are not admission's alone. **Every writer** that can move a
bound's committed figure — admission, cost-row writes and settlement
(`record_spend`), release, signed corrections/adjustments, and
cap or key changes to the bounds registry itself — SHALL take the
locks for every scope it touches, in the same canonical order, or
run under a serializable isolation level that provably excludes the
same races. A per-statement snapshot is safe only because every
writer is fenced this way and admission rechecks under the locks;
an unfenced writer is a defect in this design, not an optimisation.
For a writer acting on a hold — settle, release, correction —
"every scope it touches" means every bound in the hold's bound
vector and every provider key in its sub-allocations (A3), acquired
in the same canonical order, within-class sorted by identity.

The JSON hold store cannot take part: it cannot lock against Postgres
writers. A scope still on the JSON store is refused by `admit` with a
named reason until it migrates; it is never admitted approximately.
(Founder-legacy scopes keep today's behaviour until they migrate;
admission does not silently widen to cover them.)

## A2. The hold is the admission; a stable attempt key

- The hold's id is the admission id. Settle, release, mark-unknown and
  every cost row name it.
- The caller supplies an attempt key that identifies the logical
  attempt: for a crew call, its run id, operation and attempt ordinal;
  for a chat reply, the durable message claim id #752 R-3 requires.
  `budget_holds` gains an attempt-key column and a generation
  column (below).
- The attempt's identity is not the caller's word alone. The server
  derives an **attempt digest** over the exact scope, the payload
  hash, the pricing-table version, the configured limits and the
  claim id, and stores it on the hold. `admit` with an attempt key
  that already has a live or settled hold returns that hold and
  writes nothing **only when the presented digest matches the
  recorded one**; a replay whose digest, size or scope differs — in
  either direction, larger or smaller — is refused, and the recorded
  hold is unchanged. A genuinely new attempt carries a new key.
- The attempt record is immutable once written; admissions under it
  are **generations**. Uniqueness is per (tenant, attempt key,
  generation), and at most one generation of an attempt is ever
  live: a partial unique index allows at most one non-terminal hold
  per (tenant, attempt key). A generation ends settled, released or
  resolved from `unknown`; the window rollover (see "Windows,
  timestamps and carry-over") writes the **next** generation as a
  new hold under the same attempt record — it never mutates or
  resurrects a terminal generation, and a settled or released
  generation stays terminal forever.
- A replay of a settled or released attempt returns the stored reply
  or receipt only. It never dispatches, never reserves and never
  produces a new provider effect.

## A2a. The dispatch fence: a hold is not permission to send twice

Returning the same hold to a retry is safe only if the hold cannot
be spent twice. Each provider effect an attempt may make — the
primary call, each fallback call, and each tool call in a bounded
tool loop — is a **step** with its own stable effect id under the
hold, recorded before any wire call:

- Before a step is sent, the dispatcher durably records the step's
  pre-send marker by compare-and-swap: the step moves from `claimed`
  to `sending` under a holder token, in the same store as the hold.
  Only the current token holder may make that step's provider call,
  and only while its claim is still authorized and unexpired.
- Immediately before the wire call, the dispatcher rechecks, under
  the fence: the claim is still active and its own, the attempt's
  authorization still stands, and the step's priced worst case still
  fits the hold's remaining size. A step whose price cannot be
  established, or whose tool/context bounds are not bounded, fails
  closed — it is never sent on an estimate.
- A step found in `sending` when its claim is retried — the process
  may have sent it before dying — is **possibly sent**. It is never
  resent. It reconciles read-only: the step, and the hold's
  unresolved remainder, go `unknown` (A4) until evidence settles
  them. The same applies to a late claimant presenting a stale token:
  its fence transition fails, and it sends nothing.
- Each step's cost row carries the step's effect id, and the cost
  writer's write is idempotent on that id: a repeated write of the
  same effect returns the existing row. Two rows for one effect —
  and therefore a double bill — cannot be written.
- The reservation precedes every effect, including thread creation
  or any other provider-side effect a surface performs before its
  main call: no provider effect happens before `admit` has written
  the hold and the step's marker is fenced.

The pre-send CAS is the **irreversible decision point** of a step.
Before it, revoking the claim refuses the step outright (A4's
release rules); after it, the step is possibly sent and can only
reconcile — it is never replayed, and no second holder may dispatch
a step standing in `sending`. The fence is a durable marker plus
the holder-token check, not a database lock held across the wire:
no transaction or advisory lock is held open during the provider
call itself.

## A3. Conservative sizing

The size is computed by the admission, from the call's own configured
limits and the one pricing table (`minions/cost.py`, mirrored by
`web/lib/agent-chat/cost.ts` under the parity test):

- the primary model at its configured maximum output, at the input
  size actually being sent;
- plus a tool-call allowance: the maximum number of tool calls the
  attempt may make, each at its own model's worst case;
- plus the fallback model at its maximum output, when a fallback is
  configured for the attempt.

The caller may ask for more, never less: an under-sized reservation is
raised to the computed floor. If any element of the floor cannot be
priced — a model missing from the parity table, a tool call with no
configured maximum, an unbounded context — admission refuses: an
attempt whose worst case cannot be bounded is never admitted on a
partial estimate.

**The reservation is sub-allocated per provider key.** The combined
floor is what the shared bounds (project, tenant, operator, global,
launch) reserve — counted once, at the hold's total. But each
step's priced worst case is also recorded as a sub-allocation
against the provider key that step will actually spend under: the
primary's worst case against the primary's key, each fallback's
against its own key, each tool call against its model's key. A
provider bound is charged its key's sub-allocations, never the
hold's combined total; if the primary and a fallback share one key,
their sub-allocations combine under that key. Consumption nets per
sub-allocation (A4): a landed row for a step under key A reduces
A's outstanding exposure and no other key's — there are no
cross-key credits, and no key is ever charged for exposure another
key holds. (Example: primary $0.40 under A, fallback max $0.60
under B — the shared bounds reserve $1.00 once, A's provider bound
carries $0.40, B's carries $0.60, and A's known cost never consumes
B's outstanding $0.60.) If the actual cost exceeds the reservation — a
provider billed more than its configured maximum — the true row is
still written (the ledger is truth), the hold's consumption exceeds
its amount, the excess counts against every bound immediately, and
the hold is flagged `overrun` in its reason. An overrun is a visible
defect, never a silent drop; while a hold stands in unreconciled
overrun, new paid admissions in its scope are refused naming the
overrun, until the operator reconciles it — the true cost is always
written regardless.

## A4. Settle, release, and the uncertain effect

The existing lifecycle is the lifecycle; this design only binds it to
the admission id and makes each transition idempotent:

- **Settle** (usage known): the cost rows are already written under
  the hold by `record_spend`, per step (A2a); when every step's usage
  is known, settle closes the hold and releases the unused remainder.
  Settling a settled hold returns it unchanged.
- **Release** (no dispatch happened, or the operator's decision):
  requires a reason, as today. A release is fenced against the
  dispatch fence: it compare-and-swaps the hold's current claim and
  step-marker state and **revokes every unsent step's holder token
  in the same write**, and headroom is returned only once that
  revocation is durable — a delayed caller holding a revoked token
  fails its pre-send CAS and sends nothing. If any step already
  stands in `sending`, the release cannot make that step unsent:
  the hold's unresolved remainder stays `unknown` (below) unless
  the separately authorized override release for unknown holds is
  used, and no release — of either kind — ever records or implies
  that proven usage became zero; late actual rows still land and
  count. Releasing a released hold with the same reason returns the
  existing receipt, without mutation; with a different reason it is
  refused.
- **Unknown** (dispatched, usage unestablished — timeout, crash,
  provider error after the request may have landed): the hold becomes
  `unknown` and keeps counting — subject to the partial rule below —
  until every step is accounted for or the operator releases it.
  There is no TTL, no sweeper and no auto-release for unknown holds.
  The counting starts at the step's pre-send marker (A2a), not at any
  later marking: a process that crashes before it can mark the hold
  leaves the marker behind, so the uncertainty already counts —
  including after the claim's lease expires. A reconciliation listing
  (live unknown holds, oldest first, with their bound vectors) is
  part of the operator surface, so a stuck hold is a visible queue,
  not a silent tax.
- **Partial knowledge settles per effect, never the whole hold.** A
  hold's steps settle one by one: a cost row for the primary proves
  the primary's effect and nothing else. While any step is
  unresolved, the hold stays `unknown` for the unresolved remainder:
  committed counts the hold's **remaining** — its reservation net of
  the consumption its own landed rows prove, by the shared committed
  rule — never the full reservation added on top of spend already
  counted from those rows. The netting is **per sub-allocation**
  (A3): each provider key's remaining is its sub-allocation net of
  the consumption its own steps' landed rows prove, and the hold's
  remaining for the shared bounds is the sum of the sub-allocation
  remainders. A row under key A never nets against key B's
  remainder. Only when every step is settled, or released as below,
  does the hold close, releasing the verified unused remainder.
- **Corrections keep their own lineage.** A proven signed correction
  or a verified estimate adjustment to a step's cost is recorded as
  an adjustment with its own lineage and an idempotent adjustment
  receipt, linked to the step's effect id — never as a second base
  charge for that effect. Replaying the adjustment returns its
  receipt unchanged; the base row is written exactly once (A2a).
- **Explicit release of an unknown hold** requires the operator
  authorized for that scope under the existing override policy —
  this design does not expand who may override — acting on the
  current state of the hold, with an immutable reason and the
  evidence relied on recorded on the hold. An explicit release is
  applied at most once: a replay presenting the same reason returns
  the stored receipt without mutation; a different reason is
  refused. It never records or implies that the hold's usage was
  proven zero. A late cost row that lands after a release still lands:
  it is written in full, counts against the bounds, and is linked to
  the released hold, so a release never erases real spend.

## Windows, timestamps and carry-over

Two different times are kept distinct, and neither overwrites the
other:

- A cost row carries its **actual** charged/observed timestamp — when
  the spend really happened, as the ledger records it today.
- A hold carries its **pinned admission window** per bound, bound to
  the attempt by the immutable attempt link (attempt key + digest).
  Settlement never moves a charge to a different window, and never
  rewrites a row's actual timestamp to match the pinned window.

Committed for a window is then: the window's effective ledger spend
(rows by actual timestamp) plus the **remaining** of every live hold
in scope — where remaining is the reservation net of the consumption
the hold's own rows prove, wherever those rows are timestamped.
Because the landed rows are netted out of the hold's remaining, a
row is never counted twice: once as spend and again inside the
reservation that covered it.

A live hold's remaining **carries over**: a hold pinned just before
UTC midnight with no usage yet — or with a fallback still pending —
keeps counting in the new day's committed figure as outstanding
exposure until it closes. The new day's cap is never treated as free
of yesterday's open or unknown reservations, and yesterday's
reservation cannot be released-and-reused as though it were new
headroom; it ends only by settling on evidence or by an operator
release with a reason.

If dispatch has not yet happened and the pinned window rolls over
before any step's pre-send fence (A2a), the stale admission is not
spent: the attempt **revalidates** atomically, in one transaction
under the canonical locks, before any sending marker exists.
Revalidation is a compare-and-swap on the live generation (A2),
allowed only when the record proves no step could have been sent —
no step stands `claimed` or `sending` — and in that one transaction
it fences the old generation's holder token so it can never pass a
pre-send CAS, releases the old generation with the window-rollover
reason, and writes the next generation against the new window,
recording both generations' bound vectors on the attempt record.
Exactly one caller wins the CAS; a concurrent rollover or replay
caller receives the winning generation or the terminal receipt,
never a second live hold. A settled or released generation is
never resurrected — revalidation applies only to a live, never-sent
hold. If revalidation refuses — a step was already fenced, or the
new window's bounds have no headroom — nothing is dispatched, and
the old generation's exposure carries (above) until it settles on
evidence or is safely released. An old generation's holder token
presented after a rollover fails its fence transition and sends
nothing. A hold settled in a prior window is never returned as a
current admission; a replay returns its receipt only (A2).

## A5. The web chat path joins the same admission

The chat route's sequence becomes: claim the message (the durable,
idempotent claim #752 R-3 specifies) → `admit` under the claim id as
the attempt key → fence each step (A2a) → dispatch → write the cost
row under the hold and effect id → settle. Concretely:

- The two spend reads and `admissionTotal` remain as the route's
  honest-unavailable behaviour: an admission that cannot compute a
  bound answers the same distinct 503 as today, with no invented
  figure. Admission replaces the check-then-call gap, not the
  fail-closed reads it builds on.
- A fallback dispatch consumes the **same** hold — its cost was
  reserved in A3 — and writes its own row under it. There is no
  second admission for the fallback and no charge outside a hold.
- `recordChatCost`'s best-effort posture ends for admitted calls: the
  row is written through the one writer path with the hold id, and if
  that write fails the hold is marked `unknown`, so the money is
  accounted as unestablished rather than invisible.
- The per-minute rate limit is unchanged and stays where it is; it is
  a rate limit, not a bound, and its existing fail-open posture is
  retained **unchanged and out of scope** for this change. No gate
  decision about it is recorded here, and nothing in this change
  should be read as the owner approving or revisiting it. (For
  orientation only: the rate limit smooths bursts rather than
  bounding spend, and every bound is enforced by admission, which
  fails closed. Changing the limiter's posture is a separate
  change, not a silent fix inside this one.)
- The durable claim is also the dispatch fence: the claim id is the
  attempt key (A2), and the per-step pre-send markers (A2a) are
  recorded under it before any provider call, so a crashed reply is
  reconciled from its markers, never resent on a retry.

## A6. Nonbillable work never touches admission

Admission exists only on the paid dispatch path. Planning that makes
no provider call, reads, the Crew Room timeline, local computation and
retries of nonbillable steps never call `admit`, hold no reservation
and are never refused by cap or hold state. If the admission store is
unreadable, paid calls fail closed and everything free continues —
the same split #752 R-3 already requires ("an unreadable cap blocks
the paid reply only; reading the room continues").

## A7. One bounds registry

The table above is the registry: every enforced bound, each with one
cap source, one window rule, its exact scope identity (project/repo,
tenant id, operator cohort, or provider key identity) and the shared
committed rule. Both runtimes resolve caps from those sources only.
Adding a bound, moving a cap from an env var to a setting, changing a
bound's counted scope, or re-pointing a provider bound at a different
key identity is a registry change in one place, versioned in the
registry, and — for scope and key changes — an owner-approved policy
migration (see "The bounds" above); no surface grows a private cap.
Registry changes take the canonical locks (A1), so a cap or key
change cannot race the admissions it governs. No cap **value**
changes in this change. Recording a provider key's spend limit in
the registry is an owner-approved policy act — a cap being set, not
a fact being transcribed; until it is approved and recorded, that
key's provider bound is UNCONFIGURED. Activation is what makes an
UNCONFIGURED bound refuse: once the provider bound is activated
for enforcement, admissions under an unconfigured key fail closed;
while the bound is affirmatively recorded as not yet activated, its verdict is computed and
recorded in shadow only and it never refuses an admission that the
enforced bounds admit — activating enforcement for other bounds
(for example web-chat-first enforcement of the chat bounds) does
not by itself activate the provider bound. Activation state is
part of the registry record for each bound and is read
affirmatively in the admission transaction (A1): a bound is
shadow-only only when that record reads inactive under the
current registry version. A missing or unreadable activation
record makes the bound activation-unknown, and an
activation-unknown bound refuses like an enforced one (see
"Failure behavior"); an affirmatively inactive bound whose shadow
aggregate cannot be read is recorded in the shadow record as
unknown and never refuses (see "Phasing").

## Failure behavior

- A bound that cannot be computed refuses the admission and names
  itself; nothing is admitted on a partial vector.
- A bound whose activation state cannot be established from the
  current registry version refuses the admission and names itself,
  before any dispatch (on the web path, the distinct 503
  unavailable answer of A5); it is never treated as inactive and
  never shadow-evaluated as a substitute. An affirmatively
  inactive bound whose shadow aggregate cannot be read is not a
  failure: its shadow verdict is recorded as unknown and the
  admission proceeds on the enforced bounds.
- A refusal writes nothing: no hold, no partial reservation.
- A crash after admission but before any step's pre-send marker
  leaves an `open` hold with no possibly-sent step; the attempt's
  retry resumes it by attempt key (A2), and if the attempt is
  abandoned the hold is released with that reason — by the caller's
  error path, never by a timer.
- A crash after a step's pre-send marker — before the wire call, in
  the call, after the response, or before the cost-row write —
  leaves that step possibly sent: it reconciles as `unknown` (A2a,
  A4) from the marker, counting in full until evidence settles it.
  This is deliberate: the failure mode is a visible, releasable
  reservation, never unrecorded spend and never a resend.

## Phasing

- **Coverage map first.** Before any enforcement, enumerate every
  paid writer that can charge a bound: both runtimes, primary and
  fallback dispatch, tool loops, and any old-fleet or legacy path
  still running. The map names, per bound, which writers share it.
- **Shadow second — and shadow never reserves.** `admit` computes its
  verdict and bound vector and records them in a separate shadow
  record, while the existing paths still decide. A shadow record is
  not a hold: it is never written to `budget_holds`, never counted by
  committed or settled, and costs nothing. Shadow verdicts are
  compared against what the old paths did; a disagreement is a defect
  in this design or in the old path, and is settled before
  enforcement.
- **A bound affirmatively recorded as not yet activated never
  refuses, even when it is UNCONFIGURED.** Enforcement activates
  per bound, not per surface or per change. A provider bound whose
  activation record reads inactive — including one whose key has
  no recorded limit and so stands UNCONFIGURED — is evaluated in
  shadow only: its verdict and bound vector are recorded in the
  shadow record, and it never refuses an admission decided by the
  bounds that are enforced. Shadow-only is a recorded state, not a
  default: it applies only when the bound's activation record
  affirmatively reads inactive under the current registry version.
  If that record is missing or unreadable, the bound is
  activation-unknown and refuses like an enforced bound (A7,
  "Failure behavior") — a failed activation read never turns an
  enforced cap into a shadow. And when an affirmatively inactive
  bound's shadow aggregate itself cannot be read, the shadow
  record marks that bound's verdict unknown; the admission is
  still decided by the enforced bounds alone. In particular,
  web-chat-first enforcement does not activate the provider bound:
  while that bound is unconfigured and affirmatively not yet
  activated, a chat admission that passes every enforced bound is
  admitted, not refused for the provider bound. The fail-closed
  rule for an unconfigured key applies only from the moment its
  provider bound is activated for enforcement.
- **Enforcement is per bound, and only over a fenced cohort.** A
  bound may be enforced only when every writer sharing it either
  admits through the one admission (with the dispatch fence), or is
  drained before enforcement, or is provably isolated behind its own
  separately authorized cap and key identity. A bound shared with an
  unfenced writer — a legacy crew path writing the ledger directly,
  a founder scope on the JSON store, an old-fleet worker — stays
  unenforced: admission does not claim a bound it cannot actually
  hold, and no mixed-version path may widen the headroom a bound
  appears to have. Web-chat-first enforcement therefore applies to
  the bounds the coverage map shows as chat-only or fully fenced;
  bounds shared with the crew wait for the crew step.
- **Then enforce for crew calls**, replacing the composed
  evaluate-then-reserve sequence with the one admission.
- Every activation, migration and cap-scope change in this phasing
  is separately owner-gated. #752 R-3 stays dark until the web-chat
  enforcement step has run clean; this change does not switch it on,
  and paid concurrency stays off.
