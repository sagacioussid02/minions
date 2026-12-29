# Design: sprint window correction

## D1. What counts as mis-windowed

A sprint needs a correction when it is approved or executed, has an approval
time (`resolved_at`, which #726 makes the column of record), has a frozen
window, and the frozen start is more than 60 seconds from the approval time.
A sprint with no terminal close record is not corrected: it has not been
judged yet, and after #726 it freezes the right window itself.

## D2. The corrected window

`[approved_at, approved_at + (frozen_end - frozen_start))`. Only the start
moves. The length is the cadence frozen at the time, so a later cadence
change never reaches into a past sprint.

## D3. What the re-judge reads

- The sprint's tasks and their PR numbers.
- Each PR's merged flag and files, read from GitHub (read-only, the same
  two calls the audit's `gather` makes).
- Each PR's merge time from its engineer run (`merged_at`).

A PR is delivered only when it merged inside the corrected window by its
recorded merge time. A merged PR with no recorded time is not counted and is
named (`merge_time_unknown`), never guessed.

## D4. Same rules, different window

The audit (`audit_sprint`) and the floor (`compute_floor`) run unchanged over
the delivered set. The floor's basis is the original close's basis, so the
correction changes the window and nothing else. The floor's check rule still
applies: a delivered PR whose work-order check result was never recorded does
not count, and is named (`checks_unread`). Today that is every run (the
run stores dropped the PR-time results; a separate fix restores them), so a
corrected floor can still read below the floor for that reason, and says so.

## D5. Storage and identity

`sprint_window_corrections`: one row per (tenant, project, decision, rules
version), id = uuid5 of the same. Insert only: a second run under the same
version keeps the first row. A later rules version writes a new row. The
row holds both windows, the original verdicts (copied, for comparison) and
the corrected audit, floor and per-PR facts, labelled `corrected`.

The JSON / Postgres / factory trio follows the store pattern. The migration
adds one table and changes no existing row.

## D6. Keys never collide with the close pass

The correction's job key is `{tenant}:sprint_close_correction:{decision}:{version}`.
It never matches `finished_close_keys`, never satisfies a close visit and is
never satisfied by one. Nothing enqueues it in this change.

## D7. Side effects

None beyond the one insert, and only with `--no-dry-run`. No question, no
mail, no learning row, no planning release, no write to `sprint_audits`,
`sprint_close_terminal`, `sprint_close_receipts` or the activity log.

## D8. HQ (follow-up)

HQ shows the corrected verdict for a sprint that has a correction, with the
original beside it and the reason. Until then HQ shows the original.
