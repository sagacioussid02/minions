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
  whose usage cannot be established is `unknown` and counts in full.
  Nothing in this design expires, sweeps or estimates an unknown hold
  to zero.

## The bounds

Every admission is checked against each bound that applies to its
scope. A bound is a cap, a window and a committed figure computed by
the shared rule.

| Bound | Cap source today | Window | Counts |
|---|---|---|---|
| Project | manifest `monthly_budget_usd`; `sandbox_budget_usd` when set | calendar month; lifetime for the sandbox cap | the project's effective spend + its live holds |
| Tenant | tenant `cost_cap_daily_usd` (chat), tenant-scoped manifest sums (crew) | UTC day; lifetime where a sandbox cap applies | the tenant's effective spend across its projects, incl. untagged rows, + its live holds |
| Operator | operator daily cap setting (launch `operator_cap`) | UTC day | effective spend of the operator's cohort + its live holds |
| Global | `MINIONS_AGENT_CHAT_GLOBAL_DAILY_BUDGET_USD` (web) | UTC day | effective spend of **all** tenants on the shared key, every surface + all live holds |
| Provider | the shared provider key's own limit, as configured | provider window | the same all-tenant figure, kept distinct so a key change is a registry change, not a code change |

Two corrections fall out of the table and are part of this change:
the global bound stops filtering to `surface = 'agent_chat'` rows (it
bounds the key, not the surface), and the operator bound stops being
launch-only (chat spend under the operator's key counts like crew
spend). Windows are pinned at admission: the admission instant is
captured once, in UTC, as #835 already does for the web reads, and the
hold records the window it was charged against.

## A1. One admission, one transaction

`admit(scope, attempt, size)` runs in one Postgres transaction:

1. Take the scope advisory locks in a fixed order — global, operator,
   tenant, project — so two admissions for different projects of one
   tenant serialize on the shared bounds and cannot deadlock. (Today's
   per-(tenant, project) key, `budget_hold:{tenant_uuid}:{project}`,
   stays the project lock; the wider scopes get keys of the same
   spelling.)
2. For each applicable bound, compute committed with the shared rule
   in one statement per bound (the `committed_in` shape: ledger sum
   plus live-holds sum, one snapshot per statement, all inside the one
   transaction).
3. If any bound's headroom is below the size, refuse with a
   `BudgetExhaustedError` naming that bound, its cap, its committed
   figure and the amount asked. Nothing is written.
4. Otherwise insert one hold carrying: tenant, project, operation, the
   attempt key (A2), the size (A3), the pinned window per bound, and
   the bound vector — each bound's cap and committed figure at
   admission — so a later dispute can be settled from the hold itself.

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
  `budget_holds` gains an attempt-key column with a unique index per
  tenant.
- `admit` with an attempt key that already has a live or settled hold
  returns that hold and writes nothing. A retry after a crash between
  dispatch and settle therefore resumes the same admission instead of
  reserving twice. A genuinely new attempt carries a new key.
- A replayed `admit` whose size or scope differs from the recorded
  hold is refused, not silently fitted to the old reservation.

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
raised to the computed floor. If the actual cost exceeds the
reservation — a provider billed more than its configured maximum —
the true row is still written (the ledger is truth), the hold's
consumption exceeds its amount, the excess counts against every bound
immediately, and the hold is flagged `overrun` in its reason. An
overrun is a visible defect, never a silent drop.

## A4. Settle, release, and the uncertain effect

The existing lifecycle is the lifecycle; this design only binds it to
the admission id and makes each transition idempotent:

- **Settle** (usage known): the cost rows are already written under
  the hold by `record_spend`; settle closes the hold and releases the
  unused remainder. Settling a settled hold returns it unchanged.
- **Release** (no dispatch happened, or the operator's decision):
  requires a reason, as today. Releasing a released hold with the same
  reason returns the existing receipt; with a different reason it is
  refused.
- **Unknown** (dispatched, usage unestablished — timeout, crash,
  provider error after the request may have landed): the hold becomes
  `unknown` and keeps counting **in full** — the whole reservation,
  not an estimate — until a cost row lands under it (which settles
  what is known) or the operator releases it with a reason. There is
  no TTL, no sweeper and no auto-release for unknown holds. A
  reconciliation listing (live unknown holds, oldest first, with their
  bound vectors) is part of the operator surface, so a stuck hold is
  a visible queue, not a silent tax.

## A5. The web chat path joins the same admission

The chat route's sequence becomes: claim the message (the durable,
idempotent claim #752 R-3 specifies) → `admit` under the claim id as
the attempt key → dispatch → write the cost row under the hold →
settle. Concretely:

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
  a rate limit, not a bound, and its fail-open posture is out of scope
  here (recorded, not fixed, by this change).

## A6. Nonbillable work never touches admission

Admission exists only on the paid dispatch path. Planning that makes
no provider call, reads, the Crew Room timeline, local computation and
retries of nonbillable steps never call `admit`, hold no reservation
and are never refused by cap or hold state. If the admission store is
unreadable, paid calls fail closed and everything free continues —
the same split #752 R-3 already requires ("an unreadable cap blocks
the paid reply only; reading the room continues").

## A7. One bounds registry

The table above is the registry: five bounds, each with one cap
source, one window rule and the shared committed rule. Both runtimes
resolve caps from those sources only. Adding a bound, or moving a cap
from an env var to a setting, is a registry change in one place; no
surface grows a private cap. No cap **value** changes in this change.

## Failure behavior

- A bound that cannot be computed refuses the admission and names
  itself; nothing is admitted on a partial vector.
- A refusal writes nothing: no hold, no partial reservation.
- A crash after admission but before dispatch leaves an `open` hold;
  the attempt's retry resumes it by attempt key (A2), and if the
  attempt is abandoned the hold is released with that reason — by the
  caller's error path, never by a timer.
- A crash after dispatch leaves an `unknown` hold counting in full
  (A4). This is deliberate: the failure mode is a visible, releasable
  reservation, never unrecorded spend.

## Phasing

- **Shadow first.** `admit` computes and records its verdict and bound
  vector on the hold it would have written, while the existing paths
  still decide. Shadow verdicts are compared against what the old
  paths did; a disagreement is a defect in this design or in the old
  path, and is settled before enforcement.
- **Then enforce for web chat** (A5), the path with no reservation
  today.
- **Then enforce for crew calls**, replacing the composed
  evaluate-then-reserve sequence with the one admission.
- #752 R-3 stays dark until the web-chat enforcement step has run
  clean; this change does not switch it on.
