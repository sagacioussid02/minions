# Atomic Admission

## ADDED Requirements

### Requirement: One atomic admission across every bound
A paid call SHALL be admitted by one operation that, in a single
transaction, computes what every applicable bound (project, tenant,
operator, global, provider) has committed — effective ledger spend
plus live holds, by the shared `budget_holds.committed` rule — and
writes one hold covering all of them, or refuses naming the bound that
failed and writes nothing.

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

#### Scenario: A chat call and a crew call race the global bound
- **WHEN** a web chat reply and a crew call are admitted concurrently
  against the shared provider key and the global headroom covers only
  one
- **THEN** exactly one is admitted; neither path can see a global
  figure that excludes the other's surface

#### Scenario: A bound cannot be computed
- **WHEN** any applicable bound's committed figure cannot be read
- **THEN** the admission is refused, the failing bound is named, and
  no hold is written

#### Scenario: A scope on the JSON hold store
- **WHEN** admission is requested for a scope whose holds live in the
  JSON store, which cannot lock against Postgres writers
- **THEN** the admission is refused with that reason, never admitted
  approximately

### Requirement: A stable admission id per attempt
The hold written by an admission SHALL be the admission's record: its
id is the admission id, and it SHALL carry the caller's attempt key
(a crew run, operation and attempt ordinal, or a chat message claim
id), unique per tenant.

#### Scenario: A retry after a crash
- **WHEN** a caller crashes after admission and retries the same
  logical attempt with the same attempt key
- **THEN** the existing hold is returned and no second reservation is
  written

#### Scenario: A replay with a different size
- **WHEN** an attempt key is presented again with a different scope or
  a smaller size than the recorded hold
- **THEN** the admission is refused, and the recorded hold is unchanged

#### Scenario: A genuinely new attempt
- **WHEN** a caller makes a new attempt under a new attempt key
- **THEN** it is admitted or refused on the bounds as they stand,
  independently of the earlier attempt's hold

### Requirement: The reservation is sized conservatively
The reserved amount SHALL be at least the attempt's worst case from
the one pricing table: the primary model at its configured maximum
output for the input actually sent, plus the configured tool-call
allowance at each tool model's worst case, plus the fallback model at
its maximum output when a fallback is configured. A caller SHALL NOT
reserve less than this floor.

#### Scenario: A fallback fires
- **WHEN** the primary provider fails and the attempt falls back to
  the fallback model
- **THEN** the fallback's cost lands under the same hold, inside the
  amount already reserved; no second admission is made

#### Scenario: Actual cost exceeds the reservation
- **WHEN** a provider bills more than the reserved worst case
- **THEN** the true cost row is written, the excess counts against
  every bound immediately, and the hold is flagged as overrun —
  the excess is never dropped or hidden

### Requirement: Settle and release are idempotent, and uncertainty never expires
Settle and release SHALL be keyed by the admission id and safe to
replay. A dispatched attempt whose usage cannot be established SHALL
become an `unknown` hold that keeps counting its full reservation
against every bound until a cost row lands under it or the operator
releases it with a reason. No timer, sweeper or expiry SHALL zero,
release or discount an unknown hold.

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

### Requirement: Windows are pinned at admission
Each admission SHALL capture one instant, in UTC, and charge the
windows that instant belongs to; the hold SHALL record the window it
was charged against, and settlement SHALL NOT move a charge to a
different window.

#### Scenario: Admission at the edge of UTC midnight
- **WHEN** an admission is taken at 23:59:59 UTC and its cost row
  lands at 00:00:01 UTC
- **THEN** the spend counts against the window captured at admission,
  and both of the day's figures remain explainable from the hold

#### Scenario: An admission computed across midnight
- **WHEN** an admission begins before UTC midnight and its bound
  checks would, read naively, straddle two days
- **THEN** every bound is computed from the one pinned instant, so no
  bound is checked against a different day than another
