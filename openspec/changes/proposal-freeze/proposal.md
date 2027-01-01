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

The source of the five mutations is therefore **not yet known**. The gaps
that remain are:
- `mark_pending` merges `payload || marks` with no guard on which keys it
  writes.
- A stored key that starts null or absent can be filled in by a later save.
- The JSON store has its own save path.
- Readers take proposal text from different places: the column, the payload,
  and on some surfaces a task's title.
- There may be writers outside the store, or a duplicate mint.

## What changes

- **S0, diagnose first.** Name the writer from the two observed ids before any
  code ships.
- **R1.** One immutable approval snapshot with a digest and a revision.
- **R2.** The snapshot is write-once while pending, on every writer.
- **R3.** One reader for Home, Decisions, Sprint, the executor and the
  lifecycle sweep.
- **R4.** Approval is a CAS bound to revision and digest.
- **R5.** Explicit supersession mints a new id or revision, and does not block
  #827.

## Not in scope

- Any change to cadence, consent or authority.
- Any backfill of historical decisions.
- Any migration. If one is needed, its number needs Sidd's yes.
