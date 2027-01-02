# Design: sprints on time, answers followed up

r5 (owner amendment, Jan 2): a per-sprint KPI snapshot with both KPI sets
and per-seat rows, and a required response to every missed KPI (D4b).

r3 (Dot's r2): windows chain from the predecessor's end (D1), a durable
carry-over reference before reconciliation and T11 only as the real handoff
(D4), and held items in a partial start (D3b).

r2 (Dot's r1 red team, Jan 2): a speculative draft reconciled at close (D3),
carry-over as referenced lineage fenced at dispatch (D4), partial start as a
narrow typed subset under an explicit owner decision (D3b), a logical clock
with missed-window and recovery semantics (D1), receipts before any reply
label (D6), and merge and ready as separately authorized effects (D7). The
T4 dispatch guard and the #779 receipt consumer are **dependencies** of this
change, not parallel implementations. Both owner decisions default to deny.

## D1. A logical clock

- **Identity and bounds.** Sprint windows are logical UTC intervals keyed
  `(tenant_id, project_id, window_index)`. Window `k` starts exactly at
  window `k−1`'s stored end and lasts the **effective cadence version in
  force when window `k` is created**; its interval is then immutable. A
  cadence change (1 h to 168 h at `k = 3`) takes effect from the next window
  created: window 3 keeps its interval, and window 4 starts at window 3's
  end and lasts 168 h. Missed windows (T13) chain the same way.
- **One terminal disposition.** Each window ends in exactly one of
  **started** or **missed**, unique on its key. From its logical start until
  its logical end a window with no start is **boundary pending** (shown as
  waiting, with the reason, such as waiting on the owner). It may start at
  any time before its logical end once a plan is authorized, recording the
  actual start (a 1 h window at 10:00 whose plan is approved at 10:15 starts
  at 10:15, ending at 11:00; nothing is backdated). If it is still
  unstartable at its logical end, it is finalized **missed** then. A missed
  or ended window never reopens. A missed window is a record, not a Sprint.
- **Late visits.** A start visit that arrives after its window has ended
  records **missed** and never starts expired work (a scheduler 2 h late for
  a 1 h window). One that arrives inside its window may start, recording the
  scheduled start, the actual start and the delay. Nothing is backdated and
  the previous window is never extended.
- **Missed reasons.** `waiting_on_owner`, `outage`, `no_plan`, `paused`. An
  owner-required wait is a missed or paused window, never on-time delivery.
  An outage over two windows gives two missed records.
- **Fencing and recovery.** Start and close for a window take one fenced
  claim. An obsolete job identity (a stale start job, or one built from the
  one-hour frozen payload under a weekly cadence) is refused and recorded as
  `said_vs_did`. A window that actually started and is still running past
  its end is **not** abandoned: its canonical close is re-enqueued and runs
  as a late close or recovery. Its KPI snapshot observes the evidence pinned
  at the window's cutoff, not the time the recovery ran; if that evidence
  cannot be reconstructed, the judgment is **unverified**, and later
  evidence is never substituted as if it were on time. The next window's
  logical start stays the old window's end, and its actual start is recorded
  separately when recovery lets it start. The stored interval is never
  rewritten.
- B1's startup and Sprint 0 gates stay authoritative for a project's first
  window.

## D2. Close at window end

The close pass's end visit writes the terminal receipt at window end,
whatever is unfinished, under D1's fence. The terminal receipt releases the
next window; inside a window the existing in-flight rule stands. The closed
window's KPI snapshot (D4b) is immutable once written (later merges append
fulfillment records, as today).

## D3. A speculative draft, reconciled at close

- At `window_end − lead`, the crew writes a **speculative draft**: an
  immutable revision with a cutoff time, built on the evidence available at
  the cutoff. It is shown to the owner as provisional.
- At the terminal close, a **reconciliation** step runs once, atomically,
  over the final evidence: the KPI snapshot, the retro (when written), and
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

"Consent" here means the action-specific execution authority for that item
(plan, issue, dispatch) plus its own risk and scope bound. Merge consent is
never a substitute.

**Held items.** The items that did not qualify stay **pending, bound to the
exact immutable revision** the partial start used. The started subset is
authorized on its own. If the owner approves a held item later **within the
same live window**, it may start only after A2 reconciliation against the
current state and a fresh B2 admission; if that reconciliation finds new
material scope, it needs a new revision and approval. No held item starts
after its window has ended, and no approval is applied retroactively. With
partial start off, or zero eligible items, nothing executes: the window
stays boundary pending and may still start before its logical end if a plan
is authorized, and is finalized missed at its logical end otherwise.

## D4. Carry-over as referenced lineage

Two distinct records, to break the close/reconcile/start cycle:

- **Carry-over reference (at close).** The terminal close receipt writes,
  in the same transaction, one durable scoped reference per unfinished
  item, unique on `(tenant, project, origin window, canonical work id)`.
  It exists whether or not a next window can start yet, and D3's
  reconciliation reads it. It transfers nothing: an open PR, an in-flight
  run or a possibly-sent effect stays owned by its original claim. A crash
  after the close and before the references is impossible by construction
  (one transaction); a replayed close finds the references by key and
  writes none twice.
- **Handoff (T11).** `record_carryover` is called only when both hold: the
  target is a real started Sprint (a missed-window record is not), and the
  old claim is relinquished or terminal. It runs atomically with the T4
  claim transfer at the dispatch/admission boundary. T11 never mints new
  eligibility while the old PR or run lives; a duplicate handoff finds the
  existing transition and does nothing.
- **Fencing at dispatch.** While the original claim lives, re-dispatch of
  the same canonical work (a reworded issue over the same files, a
  concurrent restart, a third sprint) is refused by the T4 guard.
- **Fulfilled references.** A carried item that merges, or ends
  legitimately, marks its reference **fulfilled**. A fulfilled reference is
  never eligible for another run, even though the old claim is now terminal.
- **KPIs.** The origin window's miss stays immutable. A carried item that
  lands later, before the next window starts or across missed windows, is
  recorded as a carried fulfillment under the window it lands in (or under
  the origin window when no window is running). It never satisfies the new
  window's new-work floor and is never counted in both windows.
- **Keep, reshape, drop.** The next plan decides per reference and records
  the reason. Dropping or reshaping a reference never closes a PR or widens
  authorized scope by itself.
- Independent work in the new window proceeds regardless.

## D4b. The sprint KPI snapshot (owner amendment, Jan 2)

At the terminal close, one immutable **KPI snapshot** is written for the
window, pinned to the window's cutoff evidence, under the same fence as the
close receipt. It holds both existing KPI sets, computed by their existing
code, never re-derived:

- **Delivery floor** (delivery-floor-owner-feedback, `sprint_audit`):
  `crew_ready`, `merged`, `waiting_on_owner`, the floor target and its
  verdict (met, below floor, waived by the owner).
- **Leadership KPIs** (leadership-kpis, `kpis/`): every KPI defined for the
  project, today `changes_with_tests`, `ci_pass_rate`, `ci_duration` and
  `rework_rate`, each with its value for the window, its target and
  direction, and whether it met the target.
- **Carry-over counts:** items planned, finished, carried (by reference,
  D4), and dropped, each with its canonical work id.

A KPI whose input cannot be read is recorded as **unknown**, never as zero
or met. A value first recorded in a recovery close follows D1 (cutoff
evidence or unverified). A KPI definition added later applies from the
next window; past snapshots are never recomputed.

**Per seat.** Each item in the snapshot carries the crew seat that owned it
when the window closed (the existing seat id from `team/seats`). The
snapshot records per seat: items owned, finished, carried and dropped, and
the seat's review outcomes already recorded by engineer-learning. A carried
item keeps its owning seat in the carry-over reference, so the next window
shows whose work carried. This is a record for learning and planning; it is
not a score that gates dispatch, and it is never shown outside the tenant.

**A response to every miss.** The next plan (D3's draft, and again after
reconciliation) must carry a **KPI response** for each KPI in the last
snapshot that missed its target or is unknown: what the plan changes
because of it (an item, a reshaped item, a process step), or an explicit
"no change" with its reason. A response is **applied** only when the item
it names finishes and the next snapshot shows the effect; otherwise it is
recorded as planned, not applied. A plan that lacks a response for a missed
or unknown KPI is incomplete and is not offered for approval. Per-seat
carry-over feeds the response: a seat whose items carried twice is named in
the plan's response.

## D5. Retro into the next plan

The terminal close writes the KPI snapshot (D4b) and, for projects in scope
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
- A closed window's snapshot holds both KPI sets, carry-over counts and
  per-seat rows; an unreadable KPI is unknown; the next plan carries a
  response for every missed or unknown KPI or is not offered.
- Crash, retry and duplicate delivery of an answer produce one effect and
  an honest reply; a missing consumer gives "can't".
- A merge answer on the wrong repo's PR number, a stale revoke-regrant, an
  edited answer, red CI, or a ready that succeeds before a failed merge
  each produce the right receipt and no false "done".
