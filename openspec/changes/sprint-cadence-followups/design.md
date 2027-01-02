# Design: sprints on time, answers followed up

r2 (Dot's r1 red team, Jan 2): a speculative draft reconciled at close (D3),
carry-over as referenced lineage fenced at dispatch (D4), partial start as a
narrow typed subset under an explicit owner decision (D3b), a logical clock
with missed-window and recovery semantics (D1), receipts before any reply
label (D6), and merge and ready as separately authorized effects (D7). The
T4 dispatch guard and the #779 receipt consumer are **dependencies** of this
change, not parallel implementations. Both owner decisions default to deny.

## D1. A logical clock

- **Identity and bounds.** Sprint windows are logical UTC intervals keyed
  `(tenant_id, project_id, window_index)`. Window `k` runs
  `[anchor + k·cadence, anchor + (k+1)·cadence)`; the anchor and the
  cadence version are frozen when window 0 starts. A cadence change takes
  effect from the next window only; it never moves an existing window.
- **Start record.** Each window gets exactly one start record (unique on its
  key), with `scheduled_start` and `actual_start` and the delay between
  them. A late scheduler visit records the real start time; it never
  backdates work or extends the previous window.
- **Missed windows.** A window that passes with no approved or startable
  plan gets a `missed` record (T13: burns no sprint number) with its reason
  (`waiting_on_owner`, `outage`, `no_plan`, `paused`). An owner-required
  wait is recorded as a missed or paused window, never as on-time delivery.
  An outage spanning two windows yields two missed records, not one long
  sprint.
- **Fencing.** Start and close transitions for a window take one fenced
  claim; a late job from an older window, or a job scheduled from a
  disagreeing frozen value (the one-hour payload under a weekly cadence),
  is refused by the fence and recorded as `said_vs_did`, not applied. The
  stored window is not rewritten retroactively.
- B1's startup and Sprint 0 gates stay authoritative for a project's first
  window.

## D2. Close at window end

The close pass's end visit writes the terminal receipt at window end,
whatever is unfinished, under D1's fence. The terminal receipt releases the
next window; inside a window the existing in-flight rule stands. The closed
window's KPI judgment is immutable once written (later merges append
fulfillment records, as today).

## D3. A speculative draft, reconciled at close

- At `window_end − lead`, the crew writes a **speculative draft**: an
  immutable revision with a cutoff time, built on the evidence available at
  the cutoff. It is shown to the owner as provisional.
- At the terminal close, a **reconciliation** step runs once, atomically,
  over the final evidence: the KPI judgment, the retro (when written), and
  the carried items (D4). It produces a versioned delta against the draft.
  - **No material change:** the approved orders of the draft may start; the
    late retro and lessons are linked to the new window as a record.
  - **Material change** (a carried item added or removed, a KPI miss that
    changes scope, a merged item still in the plan): the draft is
    superseded by a new revision that needs its own approval (A2: no
    approval inheritance). An owner approval that races the replacement
    binds only to the revision it named; a superseded approval authorizes
    nothing.
- Retro outcomes: **late** (written after reconciliation) is linked to the
  running window as a record and read by the following plan; **absent or
  failed** is recorded as such, never presented as written; a lesson older
  than its source evidence is marked stale.
- A lesson counts as **applied** only when a plan item cites it and that
  item's outcome is later verified (K-5 states). Inclusion in a prompt is
  only **presented**.
- A proposal has a lifetime: unapproved at its window's end, it is withdrawn
  and re-drafted for the next window with fresh evidence. It never stays
  approvable indefinitely on stale facts.

## D3b. Partial start (owner decision 1, default deny)

Partial start is off unless the owner turns it on explicitly for a project.
It is **not** implied by `file_issue` or by `run_sprint_plan`:
`settings/permit.py:may(run_sprint_plan)` requires non-owner-only settings,
no feature items and proven budget, and issue auto-approval is separate
authority. When turned on, the startable subset is computed per item, on
the immutable draft revision, and an item qualifies only if every check
holds: its own class is auto-approvable under `approval/policy.py` and not
`never_auto_approve`; it has no dependency on an unapproved item; its scope
and risk are within the floor; budget and caps are proven; consent is in
force. Each started item passes B2 admission at the effect. Consent revoked
or expired, a head change on its target, or a budget hold stops it. Missing
setting or unknown evidence means no effect. Zero eligible items means the
window is missed (D1), not started empty. Duplicate scheduler visits start
nothing twice (D1 fence).

## D4. Carry-over as referenced lineage

- At the cutoff, unfinished work is **referenced** in the next window, not
  reissued: an open PR, an in-flight run or a possibly-sent effect stays
  owned by its original claim.
- **Ordering:** close the old window (terminal receipt) → create or look up
  the next window's record → record the carry-over reference (T11) with the
  item's canonical work id and `original_sprint_id`. T11 is only called
  once the target exists; when no next window can start (missed), the
  reference waits on the missed record.
- **Fencing at dispatch.** The old claim is relinquished or fenced at the
  real dispatch/admission boundary (T4/#548 guard, a dependency): a
  re-dispatch of the same canonical work, including a reworded issue over
  the same files, a concurrent restart or a third sprint, is refused while
  the original claim lives.
- **KPIs.** The original window's miss stays immutable. A late merge of a
  carried item is credited to the window it lands in as carried work,
  distinctly, and never counted twice.
- **Keep, reshape, drop.** The next plan decides per reference, with a
  reason. Dropping or reshaping a reference never closes a PR or widens the
  authorized scope by itself; those stay separate effects with their own
  authority.
- Independent work in the new window proceeds regardless.

## D5. Retro into the next plan

The terminal close writes the KPI judgment and, for projects in scope
(owner decision 2, default: the existing knowledge cohort only), the retro
through K-4. The next draft presents them; D3's reconciliation and K-5
states decide what counts as applied.

## D6. Receipts before replies

Follow-up replies are projections of receipts, never claims:

- Each answer binds through the #779 episode to its exact tenant, project,
  question, answer revision and consumer. The real consumer writes the
  acceptance receipt and, separately, the effect receipt.
- States shown to the owner: **accepted**, **queued** (with the plan and a
  date only when scheduled; otherwise "date not set"), **in progress**,
  **done** (only on a verified terminal effect, with a link), **failed**
  (with why), **unknown** (possibly sent; being reconciled), **needs a
  choice** (free text or an ambiguous answer: an inert clarifying offer
  quoting it), **can't** (no consumer exists; what the owner can do),
  **withdrawn** (the plan or step it waited on was superseded or canceled).
- An unknown effect is reconciled against the external system before any
  retry, and never replayed. Replies go through a durable outbox with
  de-duplication; a queued answer gets a second reply on any terminal
  outcome, including failure or withdrawal.
- An owner edit or revoke creates a new revision; an older revision, an
  answer for another project, or an old answer cannot act.
- "Within one scheduler tick" is the reply **attempt**, with recovery; it
  is not a claim that an external effect finished, and replies follow the
  owner's existing channel preferences.

## D7. Merge and ready, each separately authorized

- Only an authenticated, typed option or confirmation bound to the exact
  canonical tenant, project, repo, PR number and **full head SHA**, and to
  the current answer revision, is actionable. Free text gets an inert
  clarifying offer. A missing asked-head never matches (the existing
  `merge_answers` prefix check that accepts an absent head is tightened as
  part of this change's implementation).
- At the effect, the consumer re-checks: current owner authority, risk,
  reviews at the head, CI, branch protection, consent for `merge_pr`, and
  B2 admission. A head or authority change invalidates the answer.
- **Ready is its own effect.** Marking a draft ready is a separate external
  mutation. It happens only under an explicitly authorized ready transition
  (the owner's typed option names it, or a separate approval), never as a
  side effect of a denied merge and never implied by a merge permit. A
  denial performs neither ready nor merge.
- Receipts distinguish **ready only** from **merged**; a ready that
  succeeds followed by a failed merge is reported as such, never "done".
- Human and foreign PRs are untouched. The same PR number in another repo
  never matches.

## D8. Acceptance

- Window bounds never move after start; an outage over two windows records
  two misses; a late visit records the real start and delay.
- A draft approved before a material KPI miss or carry-over change is
  superseded and re-asked; an unchanged draft starts, with the late retro
  linked.
- Partial start with the setting off starts nothing; with it on, zero
  eligible items is a missed window; a feature dependency blocks its bug.
- A carried open PR is referenced, not reissued; a reworded duplicate is
  refused at dispatch; a late merge is credited once.
- Crash, retry and duplicate delivery of an answer produce one effect and
  an honest reply; a missing consumer gives "can't".
- A merge answer on the wrong repo's PR number, a stale revoke-regrant, an
  edited answer, red CI, or a ready that succeeds before a failed merge
  each produce the right receipt and no false "done".
