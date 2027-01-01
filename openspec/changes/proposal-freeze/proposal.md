# Proposal freeze

## Why

On Dec 31, Muse saw the goal text change five times under the same two
pending decision ids. The owner approves what they were shown. If the plan
can change under a pending id, or if two views show different text for the
same id, an approval can bind work the owner never saw.

## What we know, and a correction

Main `ad58153` already protects part of this:
- `PostgresDecisionStore.save` keeps the `structured_plan` column write-once
  (`COALESCE(decisions.structured_plan, EXCLUDED.structured_plan)`).
- `save` also keeps the payload keys in `IMMUTABLE_PROPOSAL_FIELDS` (`summary`,
  `diff_or_plan`, `structured_plan`, `sprint_number`, `rationale`) from the
  stored row, because the stored keys go on the right of `EXCLUDED.payload ||`.
  This was added in #199.

This corrects Claude's Tasklane comment of Jan 1, 00:26Z, which said `save`
replaces those payload keys. It doesn't, unless the stored value is null or
absent.

Muse's S0 starter evidence (production Neon, Jan 1 02:37Z, read only):
- The two rows are ts-tally Sprint 4 (`43120d44`, pending, created Dec 30
  23:00:15Z) and go-tally Sprint 7 (`d66b3276`, pending, created Dec 30
  22:51:58Z).
- On both rows, md5 of the `structured_plan` column equals md5 of
  `payload->'structured_plan'`.
- On both rows, `payload->>'summary'` is the generic "Sprint N proposal for
  <project>", not the goal text the watch saw change.

So the two stored plan copies agree now. Dot's pre-review (00:56Z) also
confirmed that whole-record save alone can't explain five changing non-null
goals.

The source of the five mutations is therefore **not yet known**. The gaps
that remain are:
- `mark_pending` merges `payload || marks` with no guard on which keys it
  writes.
- A stored key that starts null or absent can be filled in by a later save.
- The JSON store has its own save path.
- Readers take proposal text from different places: the column, the payload,
  and on some surfaces a task's title.
- There may be writers outside the store, or a duplicate mint.
- Normal save overwrites project, type, risk and status, and a stale status
  update can reopen a superseded row (Dot).
- The goal may live in a plan field that a replan rewrites in both copies
  together, or writes between observations may have later converged (Muse).

## What changes

- **S0, diagnose first.** Name the writer from the two observed ids before any
  code ships.
- **R1.** One immutable approval snapshot with a digest and a revision.
- **R2.** The snapshot is write-once while pending, on every writer.
- **R3.** One reader for Home, Decisions, Sprint, the executor and the
  lifecycle sweep.
- **R4.** Approval is a CAS bound to revision and digest.
- **R5.** #827's withdrawal-only supersession keeps its pending-only retire,
  with the next scheduled run planning the replacement. An explicit
  replacement replan retires and mints atomically.

## Not in scope

- Any change to cadence, consent or authority.
- Any backfill of historical decisions.
- Any migration. If one is needed, its number needs Sidd's yes.
