# Atomic Admission

## ADDED Requirements

### Requirement: One atomic admission across every bound
A paid call SHALL be admitted by one operation that, in a single
transaction, computes what every applicable bound in the registry
(project monthly, project sandbox, tenant, launch total, launch
per-sprint share, operator, global, provider) has committed —
effective ledger spend plus live holds, by the shared
`budget_holds.committed` rule — and writes one hold covering all of
them, or refuses naming the bound that failed and writes nothing.

#### Scenario: Two spenders race one project bound
- **WHEN** two admissions for one project run concurrently and the
  project headroom covers only one
- **THEN** exactly one hold is written, and the other is refused
  naming the project bound

#### Scenario: Two projects race the operator bound
- **WHEN** admissions for two different projects of one operator run
  concurrently and the operator's daily headroom covers only one
- **THEN** exactly one is admitted, although each project's own bound
  had headroom for both

#### Scenario: A chat call and a crew call race the shared provider bound
- **WHEN** a web chat reply and a crew call are admitted concurrently
  under the same provider key and that key's provider headroom covers
  only one
- **THEN** exactly one is admitted; the provider bound counts both
  surfaces spending under its key, in spend and in live holds alike

#### Scenario: Two keys' chat replies race the global bound
- **WHEN** two chat replies served under two different provider keys
  are admitted concurrently and the global (service-wide chat)
  headroom covers only one
- **THEN** exactly one is admitted: the global bound counts every
  tenant's chat rows across all key identities, with no key filter,
  exactly as it does today, plus the live holds charged against it

#### Scenario: A bound cannot be computed
- **WHEN** any applicable bound's committed figure cannot be read
- **THEN** the admission is refused, the failing bound is named, and
  no hold is written

#### Scenario: A scope on the JSON hold store
- **WHEN** admission is requested for a scope whose holds live in the
  JSON store, which cannot lock against Postgres writers
- **THEN** the admission is refused with that reason, never admitted
  approximately

#### Scenario: The launch bound is the one that fails
- **WHEN** the launch total (or a sprint's per-sprint share) is
  exhausted while the project, tenant, operator, global and provider
  bounds all have headroom
- **THEN** the admission is refused naming the launch bound; a
  registry that omitted the launch bounds would have admitted it

#### Scenario: Projectless spend draws on the shared pool
- **WHEN** untagged (projectless) spend accumulates under a tenant
  with two sandbox-capped projects
- **THEN** it counts against the shared projectless pool exactly as
  `budget.evaluate()` counts it today, and admissions for either
  project see the pool's committed figure

### Requirement: The bounds registry is complete and exact
The registry SHALL enumerate every bound enforced in code, and each
entry SHALL name its exact scope identity — project/repo, tenant id
or operator cohort, and for provider bounds the provider account/key
identity of the primary and of each fallback, by a non-secret key id
— plus the cap value, a registry version and the window rule. A cap
that is null, missing or malformed SHALL refuse admission once its
bound is enforced (a not-yet-activated bound is shadow-only, per
the shadow requirement below); a bound
SHALL be unlimited only when the registry records it as explicitly
unlimited. A figure that is only displayed SHALL be recorded as
display-only and SHALL NOT be enforced. Recording a provider key's
spend limit in the registry SHALL be an owner-approved policy act;
until it is approved and recorded, that key's provider bound SHALL
stand UNCONFIGURED. An UNCONFIGURED provider bound SHALL fail
closed only once that bound is ACTIVATED for enforcement; while
the bound is not yet activated, it SHALL be evaluated in shadow
only and SHALL NOT refuse an admission. A bound SHALL be treated
as not yet activated only when its activation state, recorded per
bound in the registry, affirmatively reads inactive under the
current registry version; shadow-only SHALL NOT be inferred from
a missing or unreadable activation record. A bound whose
activation state is missing or unreadable SHALL be
activation-unknown and SHALL refuse admission like an enforced
bound — naming itself, before any dispatch, and on the web chat
path with the distinct unverifiable (503) answer — and SHALL NOT
be evaluated in shadow as a substitute.

#### Scenario: A provider cap is not configured, and the bound is activated
- **WHEN** the provider bound has been activated for enforcement and
  admission is requested under a provider key identity that has no
  recorded limit in the registry
- **THEN** the admission is refused naming the provider bound as
  unconfigured; no limit is inferred from another key or surface

#### Scenario: Provisioning a provider limit is a policy act
- **WHEN** a provider key has no recorded limit and a limit is
  proposed for recording in the registry
- **THEN** the limit takes effect only as an owner-approved policy
  act recorded in the registry; before that approval the bound stays
  unconfigured — failing closed only if the bound is activated for
  enforcement, and shadow-only until then — and the limit is never
  treated as an already-existing cap

#### Scenario: A cap value is malformed
- **WHEN** an enforced bound's recorded cap cannot be read as a number
- **THEN** admissions against that bound are refused, never admitted
  as though the bound were unlimited

#### Scenario: Activation state unreadable for a required bound
- **WHEN** admission is requested and an applicable bound's recorded
  activation state is missing or cannot be read from the current
  registry version
- **THEN** the admission is refused before any dispatch, naming
  that bound — on the web chat path, the distinct
  unverifiable-spend (503) answer — no hold is written, and the
  bound is not evaluated in shadow as a substitute: a failed
  activation read never turns an enforced cap into a shadow

### Requirement: A bound's scope changes only by approved migration
A bound SHALL be enforced at exactly the scope it has today until a
scope change is approved as a policy migration by the owner, with a
shadow comparison of the old-scope and new-scope committed figures
recorded. Widening the global bound beyond chat-surface rows, or the
operator bound beyond launch spend, SHALL NOT take effect inside an
admission change without that approval; until then the stricter
existing interpretation stays in force. The global bound's current
scope SHALL be preserved exactly until then: every tenant's
chat-surface rows across all key identities, with no key filter and
no crew rows, plus the live holds charged against that bound. The
provider bound SHALL count both surfaces (chat and crew) spending
under its key identity, in spend and in live holds alike. Spend
SHALL be attributed to a provider bound only under the key identity
actually used, for the primary and each fallback separately; spend
whose key identity cannot be established SHALL fail closed and
SHALL NOT be attributed by inference.

#### Scenario: The global scope migration is not yet approved
- **WHEN** crew spend exists under the shared key and the migration
  widening the global bound beyond chat rows has not been approved
- **THEN** the global bound is enforced at its current chat-row
  scope — every tenant's chat rows across all key identities, plus
  the live holds charged against it — the crew spend is counted by
  the bounds that do cover it today (the shared provider bound among
  them), and the shadow comparison records what the widened figure
  would have been

#### Scenario: Two keys, two provider bounds
- **WHEN** one tenant spends under key A and another under key B,
  and a third attempt falls back from key A to key B
- **THEN** each spend counts against its own key's provider bound —
  the fallback step against B's — no tenant is attributed to a
  provider whose credentials it did not use, and an attempt spending
  only under key A is neither charged against nor refused by key B's
  bound

#### Scenario: Key identity unknown
- **WHEN** a dispatch's provider key identity cannot be established
- **THEN** the admission is refused before dispatch; after dispatch
  the effect reconciles as `unknown`, never attributed by inference

### Requirement: A stable admission id per attempt
The hold written by an admission SHALL be the admission's record: its
id is the admission id, and it SHALL carry the caller's attempt key
(a crew run, operation and attempt ordinal, or a chat message claim
id), unique per tenant, together with a server-derived attempt digest
over the exact scope, the payload hash, the pricing-table version,
the configured limits and the claim id. The attempt record SHALL be
immutable once written; admissions under one attempt key SHALL be
generations of that attempt, unique per (tenant, attempt key,
generation), and at most one generation of an attempt SHALL be live
(non-terminal) at any time. A settled or released generation SHALL
never be resurrected.

#### Scenario: A retry after a crash
- **WHEN** a caller crashes after admission and retries the same
  logical attempt with the same attempt key and a matching digest
- **THEN** the existing hold is returned and no second reservation is
  written

#### Scenario: A replay with a different size
- **WHEN** an attempt key is presented again with a different scope,
  a different payload or limits (a different digest), or a larger or
  smaller size than the recorded hold
- **THEN** the admission is refused, and the recorded hold is unchanged

#### Scenario: A genuinely new attempt
- **WHEN** a caller makes a new attempt under a new attempt key
- **THEN** it is admitted or refused on the bounds as they stand,
  independently of the earlier attempt's hold

#### Scenario: A settled attempt is replayed
- **WHEN** an attempt key whose hold is settled or released is
  presented again
- **THEN** the stored reply or receipt is returned and nothing is
  dispatched, reserved or charged again

#### Scenario: Rollover takes the next generation, never a resurrection
- **WHEN** a live, never-sent hold's pinned window rolls over and
  the attempt revalidates under the windows requirement
- **THEN** the old generation is released with the window-rollover
  reason and the next generation is written under the same attempt
  key in the same transaction; a settled or released generation is
  never resurrected

#### Scenario: Two callers race a rollover
- **WHEN** two callers concurrently revalidate or replay the same
  attempt at a window rollover
- **THEN** exactly one wins the compare-and-swap; the other receives
  the winning generation or the terminal receipt, and never a second
  live hold

#### Scenario: An old token retries after a rollover
- **WHEN** a caller holding the previous generation's holder token
  presents it after a rollover
- **THEN** its fence transition fails and it sends nothing

### Requirement: Dispatch is fenced per step, before any wire call
Each provider effect an attempt may make — the primary call, each
fallback call, each tool call in a bounded tool loop — SHALL be a
step with its own stable effect id under the hold. Before a step's
wire call, the dispatcher SHALL durably record the step's pre-send
marker by compare-and-swap under a holder token; only the current
token holder, with its claim still authorized, may send that step,
and SHALL recheck authorization and the step's priced fit against
the hold's remaining size immediately before sending. No provider
effect, including thread creation, SHALL precede the admission and
the step's marker. A step that may already have been sent SHALL
never be resent. The pre-send compare-and-swap SHALL be the step's
irreversible decision point: before it, a revocation refuses the
step; after it, the step is possibly sent and SHALL only reconcile,
never replay, and no second holder SHALL dispatch a step standing
in `sending`. No database lock SHALL be held across the provider
wire call; the fence is the durable marker plus the holder-token
check.

#### Scenario: Two workers race one attempt key
- **WHEN** two real workers present the same attempt key and digest
  concurrently and both reach for the primary step
- **THEN** exactly one wins the step's fence and sends; the other
  sends nothing, and exactly one cost row exists for the effect

#### Scenario: Crash at the pre-send marker
- **WHEN** a process dies after recording a step's pre-send marker
  but before the wire call, and the attempt is retried
- **THEN** the step is treated as possibly sent: it is not resent,
  and it reconciles as `unknown` until evidence settles it

#### Scenario: Crash after the send, before the cost row
- **WHEN** a process dies after the provider answered but before the
  cost row was written, and the attempt is retried
- **THEN** the step is not resent; the retry reconciles the step as
  `unknown`, and a later idempotent write of the step's cost row —
  keyed by its effect id — settles it without a second row

#### Scenario: A late, stale claimant
- **WHEN** a claimant whose lease expired presents its old holder
  token for a step another worker has since fenced
- **THEN** its fence transition fails and it sends nothing

#### Scenario: A release revokes an unsent token
- **WHEN** a hold is released while a delayed caller still holds a
  step's unsent holder token
- **THEN** the release revokes the token in the same write and
  returns headroom only once the revocation is durable; the delayed
  caller's fence transition fails and it sends nothing

#### Scenario: A step cannot be priced
- **WHEN** a step's model is missing from the pricing table, or a
  tool loop has no configured maximum
- **THEN** the step fails closed before any wire call; it is never
  sent on an estimate

### Requirement: The reservation is sized conservatively
The reserved amount SHALL be at least the attempt's worst case from
the one pricing table: the primary model at its configured maximum
output for the input actually sent, plus the configured tool-call
allowance at each tool model's worst case, plus the fallback model at
its maximum output when a fallback is configured. A caller SHALL NOT
reserve less than this floor. The reservation SHALL also be
sub-allocated per provider key: each step's priced worst case SHALL
be recorded against the key identity that step will spend under, and
a provider bound SHALL be charged its key's sub-allocations —
combined where steps share one key — never the hold's combined
total; the shared bounds SHALL count the hold once, at its total.

#### Scenario: A fallback fires
- **WHEN** the primary provider fails and the attempt falls back to
  the fallback model
- **THEN** the fallback's cost lands under the same hold, inside the
  amount already reserved; no second admission is made

#### Scenario: Primary and fallback under different keys
- **WHEN** an attempt's primary is priced at $0.40 under key A and
  its fallback at $0.60 under key B
- **THEN** the shared bounds reserve the combined $1.00 once, key
  A's provider bound carries a $0.40 sub-allocation and key B's a
  $0.60 sub-allocation, and no key is charged the other's exposure

#### Scenario: Primary and fallback under the same key
- **WHEN** an attempt's primary and fallback both spend under key A
- **THEN** their sub-allocations combine under key A, and the shared
  bounds still count the hold once, at its total

#### Scenario: Actual cost exceeds the reservation
- **WHEN** a provider bills more than the reserved worst case
- **THEN** the true cost row is written, the excess counts against
  every bound immediately, and the hold is flagged as overrun —
  the excess is never dropped or hidden

#### Scenario: The worst case cannot be computed
- **WHEN** any element of the floor — primary, a tool call, or the
  fallback — has no price in the parity table, or a tool/context
  bound is unbounded
- **THEN** the admission is refused; the attempt is never admitted
  on a partial estimate

#### Scenario: An unreconciled overrun blocks the scope
- **WHEN** a hold stands flagged overrun and unreconciled, and a new
  paid admission is requested in its scope
- **THEN** the admission is refused naming the overrun, until the
  operator reconciles it; true cost rows are still written in the
  meantime

### Requirement: Settle and release are idempotent, and uncertainty never expires
Settle and release SHALL be keyed by the admission id and safe to
replay. A dispatched step whose usage cannot be established SHALL
count as `unknown` from its pre-send marker — before any process has
a chance to mark it — and SHALL keep counting until that step is
settled on evidence or released as below. Knowledge SHALL settle per
step: a hold closes only when every step is settled or released, and
while any step is unresolved the hold SHALL count its remaining,
netted per sub-allocation: each provider key's remaining is its
sub-allocation net of the consumption its own steps' landed rows
prove, the hold's remaining for the shared bounds is the sum of the
sub-allocation remainders, and a row under one key SHALL NOT net
against another key's remainder — never the full reservation added
on top of spend already counted from those rows. No timer, sweeper
or expiry SHALL zero, release or discount an unknown hold or an
unresolved step. An explicit release of an unknown hold SHALL
require the operator authorized for that scope under the existing
override policy and SHALL record an immutable reason and the
evidence relied on; a release SHALL be applied at most once — a
replay with the same reason SHALL return the stored receipt without
mutation, and a different reason SHALL be refused. A release SHALL
compare-and-swap the hold's current claim and step-marker state and
SHALL revoke every unsent step's holder token in the same write,
returning headroom only once the revocation is durable; a release
SHALL NOT record or imply that proven usage became zero. A proven
signed correction or verified estimate adjustment to a step's cost
SHALL be recorded as an adjustment with its own lineage and an
idempotent adjustment receipt linked to the step's effect id, never
as a second base charge for that effect. A cost row that lands after
a release SHALL still be written in full and count.

#### Scenario: Settle replayed
- **WHEN** settle is called twice for one admission
- **THEN** the second call returns the settled hold unchanged

#### Scenario: A crash after dispatch
- **WHEN** the process dies after the provider request was sent and
  no cost row was written
- **THEN** the hold is `unknown`, counts in full, and still counts in
  full a day later; it appears on the operator's unknown-hold listing

#### Scenario: A release with a different reason
- **WHEN** a released hold is released again with a different reason
- **THEN** the second release is refused and the original receipt stands

#### Scenario: A release replayed with the same reason
- **WHEN** a released hold is released again with the same reason
- **THEN** the stored receipt is returned and nothing is mutated

#### Scenario: Release races a delayed caller
- **WHEN** a hold with a claimed but unsent step is released while
  the step's caller is delayed
- **THEN** the release revokes the caller's token in the same write;
  when the caller wakes, its fence transition fails and it sends
  nothing, and the headroom was returned only after the revocation
  was durable

#### Scenario: A known cost under one key does not consume another key's exposure
- **WHEN** the primary's $0.40 cost row lands under key A while the
  fallback's $0.60 under key B is still unknown
- **THEN** key A's sub-allocation is consumed by the landed row, key
  B's provider bound still counts the full $0.60 outstanding, and
  the shared bounds count the landed $0.40 plus the $0.60 remainder
  — never $1.40 and never $0.40 alone

#### Scenario: A correction is an adjustment, not a second charge
- **WHEN** a proven signed correction adjusts a step's
  already-written cost
- **THEN** the correction lands as an adjustment with its own
  lineage and an idempotent receipt linked to the effect id;
  replaying it returns the receipt, and the effect still has
  exactly one base charge

#### Scenario: The primary is known, the fallback is not
- **WHEN** the primary step's cost row has landed and the fallback
  step's usage cannot be established
- **THEN** the hold stays `unknown` for the fallback's remainder
  only: committed counts the primary's landed spend plus the
  unresolved remainder — not the full reservation on top of the
  landed spend — and the verified unused remainder is released only
  when the fallback resolves or is released

#### Scenario: A late cost row lands after a release
- **WHEN** an unknown hold was released by an authorized operator
  and the step's true cost row arrives afterwards
- **THEN** the row is written in full, counts against the bounds,
  and is linked to the released hold; the release is not undone and
  the spend is not hidden

#### Scenario: A duplicate cost write
- **WHEN** the same step's cost row is written twice, by a retry or
  a second worker
- **THEN** exactly one row exists for that effect id, and the bound
  figures count it once

### Requirement: The web chat path admits before it dispatches
A paid chat reply SHALL be admitted under its durable message claim
id before any provider dispatch; its cost row SHALL be written
through the one writer, stamped with the hold's id; and a failed cost
write SHALL leave the hold `unknown` rather than the spend unrecorded.

#### Scenario: Concurrent replies at the cap
- **WHEN** several chat replies for one tenant are admitted
  concurrently and the tenant's remaining headroom covers one
- **THEN** one is dispatched and the rest are refused with the
  known-cap answer, not dispatched and reconciled later

#### Scenario: Spend unverifiable
- **WHEN** a bound's aggregate cannot be read or is malformed
- **THEN** the reply is refused with the distinct unverifiable-spend
  answer (503, no spend figure), exactly as the #835 posture requires

#### Scenario: The cost write fails after a successful reply
- **WHEN** the provider answered and the cost row cannot be written
- **THEN** the hold is marked `unknown` with that reason, so the
  spend is accounted as unestablished, never invisible

#### Scenario: A crashed reply is reconciled, not resent
- **WHEN** the chat process dies after a step's pre-send marker and
  the message claim is retried
- **THEN** the reply is not sent a second time; the claim reconciles
  from the step markers, and the unresolved steps count as `unknown`

### Requirement: Every writer obeys the bound locks
Every write that can move a bound's committed figure — admission,
cost-row writes and settlement, release, signed corrections and
adjustments, and cap or key changes to the bounds registry — SHALL
take the advisory locks for every scope it touches in the one
canonical order (provider, global, operator, tenant, project), or
run under a serializable isolation level that provably excludes the
same races. No writer SHALL move a bound unfenced. A writer acting
on a hold SHALL take the locks of every bound in the hold's bound
vector and every provider key in its sub-allocations. Within one
lock class, locks over several identities SHALL be acquired in one
globally sorted order by identity.

#### Scenario: Settlement races an admission
- **WHEN** a settle for one hold and an admission against the same
  bound run concurrently on real Postgres
- **THEN** they serialize on the bound's locks: the admission sees
  the settled figure or the pre-settle figure, never a torn state,
  and the bound is never overspent

#### Scenario: A cap revision races an admission
- **WHEN** a registry change lowers a cap while an admission against
  that bound is in flight
- **THEN** the admission is decided entirely under the old registry
  version or entirely under the new one — its recorded bound vector
  names the version — never under a mixture

#### Scenario: A correction races a release
- **WHEN** a signed correction to a hold's cost rows and a release
  of the same hold run concurrently
- **THEN** exactly one ordering is observed by both, and the final
  committed figure reflects the true rows and the release's recorded
  reason, with no spend lost or double-counted

#### Scenario: Opposite fallback orders cannot deadlock
- **WHEN** one attempt falls back from key A to key B while another
  falls back from key B to key A, concurrently
- **THEN** both acquire the provider-class locks in the same
  globally sorted order by key identity, and neither deadlocks

### Requirement: Nonbillable work is never blocked by admission
Work that makes no paid provider call SHALL NOT call admission, hold
a reservation, or be refused by cap, hold or admission-store state.

#### Scenario: The admission store is down
- **WHEN** the hold store cannot be reached
- **THEN** paid calls fail closed, and reads, planning, local work
  and the Crew Room timeline continue unaffected

#### Scenario: A tenant at its cap keeps working for free
- **WHEN** a tenant's bounds are fully committed
- **THEN** its nonbillable work proceeds; only a new paid dispatch is
  refused

### Requirement: Shadow never reserves, and enforcement covers every writer of a bound
Shadow-mode verdicts SHALL be recorded in a separate shadow record:
a shadow observation SHALL NOT write a hold, SHALL NOT be counted
by committed or settled figures, and SHALL cost nothing. Before a
bound is enforced, a coverage map SHALL name every paid writer that
can charge it — both runtimes, primary and fallback dispatch, tool
loops, old-fleet and legacy paths. A bound SHALL be enforced only
when every writer sharing it admits through the one admission, is
drained, or is provably isolated behind its own separately
authorized cap and key identity; a bound shared with an unfenced
writer — including a scope on the JSON hold store or a path writing
the ledger directly — SHALL stay unenforced, and no mixed-version
path SHALL widen the headroom a bound appears to have. A bound
affirmatively recorded as not yet activated for enforcement SHALL
be evaluated in shadow only and SHALL NOT refuse an admission,
whatever its cap state — including a provider bound that stands
UNCONFIGURED because its key has no recorded limit; activating
enforcement for one bound or surface SHALL NOT by itself activate
another bound. Shadow-only SHALL apply only on that affirmative
record: a bound whose activation state is missing or unreadable is
activation-unknown and refuses under the registry requirement,
never shadow. A shadow evaluation whose aggregate cannot be read
SHALL be recorded in the shadow record as unknown and SHALL NOT
refuse the admission. Each
activation, migration and cap-scope change SHALL be separately
owner-approved, and #752's paid concurrency SHALL stay dark.

#### Scenario: Shadow mode leaves the books untouched
- **WHEN** `admit` runs in shadow mode against live traffic on real
  Postgres, with old and new workers mixed
- **THEN** no hold is written, committed and settled figures are
  exactly what the deciding old paths produce, and the shadow
  records show the verdicts admission would have given — with no
  double reservation anywhere

#### Scenario: A bound shared with an unfenced writer stays unenforced
- **WHEN** the coverage map shows a bound is also charged by a
  legacy path that does not admit, and that path is neither drained
  nor isolated behind its own authorized cap and key
- **THEN** enforcement does not claim that bound: admissions against
  it continue under the existing checks, and the map records the
  bound as blocked by that writer

#### Scenario: Web-first enforcement over a chat-only bound
- **WHEN** the coverage map shows a bound is charged only by the
  web chat path, and web enforcement is activated for it
- **THEN** chat admissions enforce the bound atomically, and bounds
  shared with the crew are untouched until the crew step

#### Scenario: An unconfigured provider bound that is not yet activated never refuses a chat reply
- **WHEN** web chat enforcement is active for the chat bounds, the
  provider bound has NOT been activated for enforcement, and the
  provider key a chat reply would spend under has no recorded limit
  in the registry, so that bound stands UNCONFIGURED
- **THEN** the provider bound is evaluated in shadow only — its
  verdict is recorded in the shadow record — and the reply is
  admitted or refused solely by the bounds that are enforced: a
  reply passing every enforced bound is admitted, never refused
  for the unconfigured provider bound. Only once the provider
  bound itself is activated does an unconfigured key under it
  fail closed

#### Scenario: A shadow-only bound's unreadable aggregate is logged as unknown
- **WHEN** a provider bound is affirmatively recorded as not yet
  activated for enforcement, and its shadow aggregate cannot be
  read
- **THEN** the shadow record marks that bound's verdict unknown,
  and the admission is admitted or refused solely by the enforced
  bounds: the known-inactive provider bound does not block the
  reply

### Requirement: Windows are pinned at admission, and exposure carries over
Each admission SHALL capture one instant, in UTC, and charge the
windows that instant belongs to; the hold SHALL record the window it
was charged against, bound to the attempt by its immutable attempt
link. A cost row SHALL keep its actual charged/observed timestamp;
settlement SHALL NOT move a charge to a different window and SHALL
NOT rewrite a row's timestamp. A live hold's remaining — its
reservation net of the consumption its own rows prove — SHALL keep
counting in later windows' committed figures as outstanding exposure
until the hold closes, and SHALL never be counted twice alongside
the rows that prove its consumption. A rollover revalidation SHALL
follow the generation rules of the admission-id requirement: it
SHALL be one compare-and-swap transaction under the canonical locks,
allowed only when the record proves no step was claimed or sent; it
SHALL fence the old generation's holder token, release that
generation with the window-rollover reason, and write the next
generation against the new window; exactly one concurrent caller
SHALL win; and a previous generation's holder token SHALL fail its
fence transition after a rollover.

#### Scenario: Admission at the edge of UTC midnight
- **WHEN** an admission is taken at 23:59:59 UTC and its cost row
  lands at 00:00:01 UTC
- **THEN** the row keeps its actual 00:00:01 timestamp, the hold's
  pinned window stays the admission's, and both days' figures remain
  explainable from the hold without the row being counted in both

#### Scenario: An admission computed across midnight
- **WHEN** an admission begins before UTC midnight and its bound
  checks would, read naively, straddle two days
- **THEN** every bound is computed from the one pinned instant, so no
  bound is checked against a different day than another

#### Scenario: Yesterday's reservation is not today's free headroom
- **WHEN** a hold is pinned just before UTC midnight with no usage
  yet — or with a fallback still pending — and the new day begins
- **THEN** the hold's remaining still counts in the new day's
  committed figure; a new admission is refused if the carried-over
  exposure leaves no headroom, and the old hold ends only by
  settling on evidence or by an operator release with a reason

#### Scenario: Partial consumption across a month boundary
- **WHEN** a hold pinned in one month is partly consumed, its
  remaining is still open at the month boundary, and a new ledger
  row lands in the new month
- **THEN** the new month's committed figure counts the new row plus
  the hold's remaining net of all its proven consumption, and no
  amount is counted in both months' spend

#### Scenario: Dispatch delayed past the pinned window
- **WHEN** an attempt was admitted in one window, no step has been
  fenced yet, and the window rolls over before dispatch
- **THEN** the stale admission is not spent: under the canonical
  locks, and only if the record proves no step was claimed or sent,
  the old generation's holder token is fenced, the old generation is
  released with the window-rollover reason, and the next generation
  is written against the new window in the same transaction — or
  the attempt is refused, in which case the old exposure carries
  until it settles on evidence or is safely released; a hold settled
  in a prior window is returned as a receipt only, never as a
  current admission
