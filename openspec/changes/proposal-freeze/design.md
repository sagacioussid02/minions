# Design: proposal freeze

Read against main `ad58153`:
- `approval/store_postgres.py`: `_UPSERT_SET`, `save`, `mark_pending`,
  `expire_pending`, `_decision_from_row`;
- `approval/store.py`: `IMMUTABLE_PROPOSAL_FIELDS`;
- `web/lib/mutations.ts`;
- the Home, Decisions and Sprint read paths in `web/lib`.

## S0. Diagnose before building

For the two decision ids Muse observed on Dec 31, record read-only:
- the digest of the `structured_plan` column;
- the digest of `payload->'structured_plan'`;
- the digests of `payload->>'summary'`, `payload->>'diff_or_plan'` and
  `payload->>'rationale'`;
- `created_at` and `status`;
- for each surface where the goal text was seen, the exact field it read.

Then name the cause:
- a **duplicate mint** (a new id each time, seen as the same ask);
- a **payload overwrite** (which writer: `mark_pending` keys, a first null then
  a filled value, the JSON store, or a writer outside the store);
- **reader drift** (the same stored row rendered from different fields).

No code path ships on a guess. If S0 shows the store already holds one frozen
copy and only the readers drift, R2 shrinks to a guard and R3 is the fix.

Because the stored copies agree now, S0 also captures at the next observed
mutation:
- the goal as each surface rendered it;
- the stored plan's own goal field and the digests above, from the same read;
- the build and deployment that served each surface;
- whether Home took `t.title` through its `COALESCE`.

## R1. One approval snapshot

At mint, the store writes one immutable snapshot with revision 1 and a
versioned digest. The server derives the digest over the complete canonical
snapshot, independent of mutable operational status. The snapshot holds:
- canonical tenant, project and repo;
- risk, type and sprint;
- goal and rationale;
- items, with their order and subtasks;
- risks, discussion and provenance;
- every execution-affecting constraint and target.

Operational progress stays outside it: task state, claims, lifecycle marks,
engineer dispatch, duplicate proofs.

## R2. Write-once while pending, on every writer

While the row is pending:
- No `save`, `mark_pending`, `expire_pending` patch, web mutation or replan may
  change the snapshot or any payload copy of it.
- `save` keeps the stored snapshot fields even where the stored value is null.
  A snapshot field that is absent at mint stays absent, and it is never filled
  by a later save.
- `mark_pending` and every other payload merge refuse snapshot keys.
- The JSON store enforces the same rule.
- An attempt to change the snapshot is logged and refused. It is never merged
  silently.
- The freeze outlives the pending state. After approval, rejection or
  supersession, the snapshot and its receipts stay immutable. No stale
  whole-record save may restore or reopen a superseded, rejected or approved
  ask.

## R3. One reader

Home, Decisions, Sprint, the executor and the lifecycle sweep all render the
proposal from the snapshot, by decision id and revision. Payload copies become
derived and are never a second source. A surface that shows a task's title
labels it as the task, not as the proposal's goal.

## R4. Approval binds what the owner saw

Approval is a CAS on tenant, project, decision id, revision, snapshot digest
and `status = pending`. It is enforced on every approval path:
- the generic HQ approve route, which today accepts an empty body;
- the CLI and the approval service;
- any existing, independently authorized auto-approval path.

A missing binding, or a revision or digest that doesn't match, refuses with a
typed reason before anything is enqueued. This adds no new authorization and
changes no dossier-only control.

At execution, the executor verifies the exact accepted snapshot and its
approval link, not a recomputed live plan. Work already dispatched is never
replayed.

R4 covers sprint proposals only. The generic approve route keeps serving
dossier and other non-sprint controls exactly as today.

For an existing default-yes or initiative route, the binding covers the exact
snapshot plus that route's current, independent authorization and
conditions. A digest is not consent, and it never bypasses live authority.

## R4b. Legacy rows and mixed versions

A legacy row with a missing or contradictory snapshot field is not proof of
what the owner saw. It is never silently rebuilt and executed.
- Consistency is not retroactive authorization. A consistent pending legacy
  row with no exact approval binding is not approved by backfilling a digest
  onto the old card. Either the owner sees a new versioned snapshot and
  approves that, or an existing, independently authorized auto-policy creates
  its own typed binding.
- On disagreement, the owner gets a new scoped ask.
- Until every scoped producer, reader and approval path enforces the fence,
  the fence runs in shadow only. An old client or worker cannot bypass it
  once it is on.
- A rollback never reinterprets an old approval.
- Historical approved and executed rows stay immutable, and work already
  dispatched under an authorized approval is not stranded or replayed.

## R5. Supersession stays legitimate

There are two kinds of supersession, and they stay distinct.

**Withdrawal only.** This covers the #827 pre-knowledge supersession and the
lifecycle sweep's other withdrawals.
- It retires a pending ask with a pending-only CAS (`expire_pending`), even
  when the repo is unreadable.
- It mints nothing. The next scheduled planning run proposes the replacement,
  so nothing is planned outside the cadence and an obsolete ask never keeps
  blocking planning.
- #827's existing guard stays. If the owner approves or rejects first, the
  withdrawal refuses and their decision stands.
- The withdrawn snapshot stays immutable and auditable, and any approval of
  it refuses.

**Explicit replacement replan.** This is a replan that produces the next
proposal itself.
- It retires the old ask and mints the new id or revision atomically, in one
  operation. On failure, neither happens.

The race with an approval has one deterministic winner in both kinds:
- **The approval CAS commits first:** the accepted snapshot and its work
  orders stay valid. The withdrawal or replan of that ask refuses, unless a
  separately authorized cancellation or revision procedure runs.
- **The retirement commits first:** the old approval CAS, and any enqueue
  from it, refuse.

No supersession resurrects or silently withdraws approved work. Nothing here
blocks planning on other projects, and cadence, consent and authority are
unchanged.

## Tests

All tests use the real store (JSON and native Postgres), both readers, the
approve path and the executor. A helper called twice doesn't count. The cases:
- a whole-record `save` of a pending decision that tries to change `summary`
  and the plan;
- `mark_pending` carrying a snapshot key;
- a first save with a null plan, then a save with a plan;
- a concurrent replan during a pending approval;
- an approval at a stale revision or digest;
- Home, Decisions and Sprint rendering the same snapshot for one id;
- the executor consuming exactly the approved revision;
- mixed old and new producers and readers;
- a stale approval after supersession;
- a missing digest;
- an empty-body approve on the generic HQ route;
- a stale whole-record save trying to reopen a superseded or approved row.

No migration or launch activation is authorized by merging this spec.
