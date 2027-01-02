# Proposal: Atomic admission (#166, for #752)

## Why

A paid call is admitted today by two different postures that cannot see
each other:

- The **Python crew path** reserves a budget hold before a call
  (`budget_holds`, migration 0067), but one reservation covers one bound:
  `PostgresHoldStore.reserve()` takes the per-(tenant, project) advisory
  lock and checks one caller-supplied `cap_usd` and window in one
  statement. The other bounds — the sandbox lifetime cap, the launch
  sprint share, the operator daily cap — are computed as separate reads in
  `budget.evaluate()`, outside that lock and outside that transaction.
  Two spenders in different scopes can each pass their own check against
  headroom the other is already taking.
- The **web chat path** reserves nothing. The chat route
  (`web/app/api/agents/[agent_id]/chat/route.ts`) reads today's spend
  twice (tenant, then global, at one pinned instant — the #835 posture),
  then dispatches, then records the cost best-effort
  (`recordChatCost` in `web/lib/agent-chat/cost.ts` swallows insert
  failures). Between the read and the charge there is no reservation, so
  any number of concurrent replies can pass the same check; a fallback
  provider can charge a second time against a call whose first charge is
  the only one recorded; and a process that dies after dispatch leaves
  no row and no hold — the spend is simply missing.

The two paths also bound different things. The web global cap sums only
`payload->>'surface' = 'agent_chat'` rows, so crew spend is invisible to
it; the Python operator cap pauses launch work only, so chat spend is
invisible to it. The same shared provider key is therefore guarded by
two numbers, neither of which counts the other's spend.

#752 (Crew Room) already names the consequence: its R-3 paid replies stay
dark until "a durable, exact-scope, idempotent message claim plus cost
admission and reconciliation (including fallback), reusing #166" exists.
This change is that admission. It is the remaining #166 item: the
snapshot race (#776), settlement (#796), the fail-closed paid fallback
(#795), the founder-legacy store (#816) and the validated web aggregates
(#835) are merged; what is left is that admission itself is not one
atomic decision.

## What we know

- `budget_holds.committed` is already the one shared rule for what a
  bound has committed: effective ledger spend (superseded estimates
  excluded, a negative row counting only with verified lineage) plus
  every live hold's remaining. `committed_in` is that rule in SQL for
  one project and one window, in one statement, so one snapshot.
- The hold lifecycle already has the right end states: `open`,
  `settled`, `unknown`, `released`. An `unknown` hold counts in full
  until its usage is known or the operator releases it with a reason
  (`minions budget release`); holds never expire on their own. (A4
  refines the counting for multi-effect holds: per-effect, net of
  what has landed.)
  `reserved()` already turns a failed call into `unknown`.
- `record_spend` is already one transaction: the cost row through the
  one writer (`pg_insert`, which stamps the hold it belongs to) and the
  hold's consumption together, under the same per-project lock.
- The web side already fails closed on an unreadable aggregate
  (#835: `admissionTotal` in `web/lib/runs.ts` validates the raw float8
  before trusting it; the route answers a distinct 503, never an
  invented $0). What it lacks is not honesty but a reservation.
- The JSON hold store (founder-legacy, #816) implements the same store
  protocol but cannot lock against Postgres writers. Any scope whose
  holds live in the JSON store is invisible to a Postgres admission.

## What changes

- **A1. One admission, one transaction.** A single `admit` operation
  checks every applicable bound in the registry (A7) in one
  transaction, against effective spend plus live holds, and writes
  one hold, or refuses naming the bound that failed. Every other
  writer of a bound — cost writes, settlement, release, corrections,
  registry changes — takes the same canonical locks.
- **A2. The hold is the admission.** The hold's id is the admission id.
  The caller supplies a stable attempt key and the server derives an
  attempt digest over the exact scope, payload, pricing and limits;
  admitting the same attempt twice returns the same hold, never a
  second reservation. Attempts are immutable records with
  generations: a window rollover releases the never-sent generation
  and writes the next under the same attempt key — a settled or
  released generation is never resurrected. A per-step dispatch fence (A2a) means the hold
  can never be spent twice: a possibly-sent step is reconciled, never
  resent.
- **A3. Conservative sizing.** The reserved amount covers the primary
  call's worst case, its tool calls and the fallback model's worst
  case, priced from the one parity table (`cost.py` /
  `agent-chat/cost.ts`). A fallback can therefore never charge outside
  a reservation. The reservation is sub-allocated per provider key —
  each step's worst case against the key it will spend under — so
  one key's known cost never consumes another key's outstanding
  exposure, and the shared bounds count the hold once, at its total.
- **A4. Idempotent settle and release, keyed by the admission id.**
  An uncertain provider effect becomes `unknown` and keeps counting;
  no expiry ever zeroes it. Knowledge settles per effect: one landed
  row proves its own step only, and the hold stays `unknown` for the
  unresolved remainder, counted net of what has landed — never the
  full reservation added on top of counted spend. Only settlement on
  evidence for every step, or an operator release with a reason,
  ends a hold. Netting happens inside each key's sub-allocation,
  never across keys; a correction is an idempotent adjustment with
  its own lineage, never a second base charge; and a release fences
  the dispatch fence — revoking unsent tokens in the same write,
  headroom returned only once the revocation is durable — and never
  records or implies that usage became zero.
- **A5. The web chat path joins the same admission.** The chat route
  admits before dispatch, under the durable message claim #752 R-3
  requires; both providers consume the one hold; the cost row is
  written through the one writer with the hold's id, and a failed
  write leaves the hold `unknown`, not the spend invisible.
- **A6. Nonbillable work never touches admission.** Reads, planning,
  local work and the room timeline never call `admit` and are never
  refused by hold or cap state. An unreadable admission store blocks
  paid calls only.
- **A7. One bounds registry.** Every enforced bound — the project,
  tenant, launch, operator, global and provider bounds
  `budget.evaluate()` and the web route check today — with its
  window, cap source and exact scope identity (including the provider
  key identity, per primary and fallback), is named in one place,
  read by both runtimes. No second cap and no second ledger is
  introduced. Widening a bound's counted scope (the global cap beyond
  chat rows, the operator cap beyond launch) is an owner-approved
  policy migration with a shadow comparison, never a silent
  correction inside this change.

## Impact

One new migration (attempt key, attempt digest, bound vector and
per-step dispatch records on or alongside `budget_holds`; its number
is Sidd's to approve). The Python reserve path and the web chat route
change how they admit; caps, cap values, cadence, consent, merge
gates and settings do not change. Shadow mode writes no holds and
reserves nothing. Enforcement lands per bound, only over the writers
the coverage map shows as fenced, drained or isolated, and each
enforcement flip — like each cap-scope migration — is Sidd's to
approve separately. A bound affirmatively recorded as not yet
activated — including
an UNCONFIGURED provider bound whose key has no recorded limit —
is evaluated in shadow only and never refuses an admission; a
bound whose activation state cannot be established refuses like
an enforced bound, never an inferred off; the
fail-closed rule for an unconfigured key applies only once its
provider bound is activated for enforcement, so web-first chat
enforcement cannot refuse every chat reply over a provider bound
nobody has switched on yet. Paid concurrency is **not** enabled by this
change: #752's paid replies stay dark until the chat enforcement step
is proven, and any widening of who may spend, or how much, is a
separate approval.
