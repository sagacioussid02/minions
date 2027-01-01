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

## R1. One approval snapshot

At mint, the store writes one immutable snapshot with a digest (sha256 of its
canonical JSON) and revision 1. The snapshot holds:
- goal and rationale;
- items, with their order and subtasks;
- risks, discussion and provenance.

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

## R3. One reader

Home, Decisions, Sprint, the executor and the lifecycle sweep all render the
proposal from the snapshot, by decision id and revision. Payload copies become
derived and are never a second source. A surface that shows a task's title
labels it as the task, not as the proposal's goal.

## R4. Approval binds what the owner saw

Approval is a CAS on tenant, project, decision id, revision, snapshot digest
and `status = pending`. A stale revision or digest refuses with a typed
reason. Execution consumes that exact snapshot. The web approve and reject
mutations carry the revision and digest that the card rendered.

## R5. Supersession stays legitimate

An explicit replan, including #827 supersession, mints a new decision id or a
new revision. The old ask stays auditable, and an approval of the old revision
refuses. Nothing here blocks planning on other projects, and cadence, consent
and authority are unchanged.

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
- the executor consuming exactly the approved revision.
