# Sprint window correction

## Why

Before #725 and #726, a console approval left the decision payload without
`resolved_at`. The close pass then froze some sprint windows from the plan's
creation time instead of its approval time. Thirteen closed sprints are
affected (read-only count on Dec 28): hello-minions Sprints 6, 17–22 and 24,
go-tally 0–2, ts-tally 0 and wordtally 0. Some windows ended before the
sprint was approved: hello-minions Sprint 24's by about 16 hours, ts-tally
Sprint 0's by about 6.

#726 fixes new approvals. It cannot fix these sprints. Their audit, floor,
lead and terminal records are immutable by design, and their finished
midpoint and end visit keys mean `close_dues` only ever offers them a grace
visit (the exact-head retest on #726 reproduced both). Re-queuing them under
the original keys, or rewriting the original records, would destroy the
evidence of what the system said at the time.

## What changes

- A **correction** re-judges one closed sprint on the window that starts at
  its approval time and keeps the frozen length. It runs the same audit and
  floor rules the close pass runs, over the same facts (tasks, engineer-run
  merge times, merged PR files), so the corrected verdict differs from the
  original only by the window.
- The result is stored as a **new record** in `sprint_window_corrections`,
  one per sprint per rules version (`window-from-approval/v1`), labelled
  `corrected`, naming both windows and copying the original verdicts for
  comparison. The original records are never changed.
- Its identity and any future job key are versioned and live outside the
  close pass's `…:sprint_close:<decision>:<visit>` key space, so a
  correction is never read as, and never suppresses, an original visit.
- Operators run it per sprint: `minions audit window-corrections` lists the
  affected sprints (read-only) and `minions audit correct-window <id>`
  re-judges one, dry run by default; `--no-dry-run` stores the record.
- A correction files no owner question, sends nothing, writes no learning
  row and does not re-gate planning.

## Out of scope

- Running any correction in production. That waits on the owner's yes.
- Showing corrections in HQ (task 5 below): HQ keeps the original verdict
  until that lands.
- Scheduling corrections as jobs. The key is defined; nothing enqueues it.
