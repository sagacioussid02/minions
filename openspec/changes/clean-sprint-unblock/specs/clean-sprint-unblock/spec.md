# Clean sprint unblock — spec delta

This delta amends the merged semantics of
delivery-floor-owner-feedback, crew-lead-loop and sprint-audit.
Where a requirement below restates a merged requirement with new
semantics it appears under MODIFIED; new behaviour appears under
ADDED. Unnamed semantics of the amended changes are unchanged.

## MODIFIED Requirements

### Requirement: PR rulings are carried out by the worker

(Amends `questions/rulings.py`, shipped with crew-lead-loop.)
`apply_pr_rulings` SHALL carry out `another_round`, `close` and
`leave` exactly as before, and SHALL additionally carry out a
`merge` ruling under the requirements below. The crew's
one-extra-round cap (`CREW_ROUNDS_PER_PR`) SHALL guard
`another_round` grants only.

#### Scenario: Existing actions unchanged
- **WHEN** a settled escalation carries `another_round`, `close`
  or `leave`
- **THEN** it is applied with the pre-change semantics, including
  the attempt-counter reset and crew-round increment for a crew
  `another_round`

### Requirement: The judgment stop for gate actions

(Amends `questions/judgment.py:hold_meeting` / `hold_cto`.)
A proposal that merges or approves something SHALL be stopped
unless the branch for its exact action clears it: a merge of one
exact PR may clear through the crew-merge permit under the
merge-ruling requirements below; an approval of a decision,
proposal or sprint SHALL never clear — it is the owner's alone.
A PR reference on the question SHALL NOT count as authority for
any action.

#### Scenario: Approve a sprint proposal on a PR-referencing question
- **WHEN** a question carries a PR reference, the project's saved
  consent permits crew merges, and the PO proposes "Approve the
  entire next sprint proposal"
- **THEN** the meeting escalates to the owner and nothing is
  DECIDED

#### Scenario: CTO step approves something
- **WHEN** the CTO's lower-risk step approves a decision, proposal
  or sprint
- **THEN** it goes to the owner under the same rule, whatever PR
  the question references

### Requirement: The effective planning cadence

(Amends delivery-floor-owner-feedback D9 and the #692 scheduler
settlement.) The planning cadence for a project SHALL be resolved
by one function — saved HQ override
(`project_settings.planning_cadence_hours`), else the manifest's
`planning_cadence_hours` (bounds and the 1h planning floor
unchanged), else 168 — and that resolved value SHALL be used for
both the sprint window (`sprints/window.py:sprint_window`) and
planning recurrence (`scheduled/scheduler.py:materialize_jobs`).
The launch override (`launch/mode.py:settings_for`) SHALL apply
after resolution, explicitly, as today. An unreadable settings
record SHALL read as no override.

#### Scenario: Owner saves a 1h cadence, manifest says 168h
- **WHEN** HQ settings carry `planning_cadence_hours` = 1 and the
  manifest carries 168
- **THEN** new sprint windows are 1h and planning recurrence is
  computed at 1h

#### Scenario: No saved override
- **WHEN** no settings value exists and the manifest sets 120
- **THEN** the window and the recurrence both use 120

#### Scenario: Saved cadence changes with a job already materialized
- **WHEN** the resolved cadence changes and the project's next
  planning job is scheduler-owned, pending and untouched
- **THEN** the next materialize pass reschedules that job to the
  new cadence; a claimed, running or finished job is never moved

#### Scenario: Launch project
- **WHEN** a project is in launch mode
- **THEN** the launch planning gap applies over the resolved
  cadence, and budget and operator-cap gates are unchanged

### Requirement: Planning reads the prior sprint's close

(Amends sprint-audit's planning read and #693's value-check
evidence rule.) Planning for sprint N+1 SHALL be released only by
an exact terminal close receipt for sprint N — the frozen
at-close floor receipt and the sprint's audit row, for the same
(tenant, project, decision) — with the floor and lead records
linked to the same evidence revision (the receipt id). An
in-flight drain (approved, or executed with every PR resolved)
without a receipt SHALL NOT release planning. A missing receipt
for an existing predecessor SHALL be distinguishable from a
first sprint in planning's context and, where a plan is produced
on the owner's direction, SHALL be stamped visibly "prior close
unverified"; the check SHALL NOT fall back to an older sprint's
receipt.

#### Scenario: PRs drained, no close receipt
- **WHEN** sprint N's PRs have all merged or closed but no
  terminal close receipt exists for sprint N
- **THEN** sprint N+1 is not released for planning

#### Scenario: Terminal receipt exists
- **WHEN** sprint N has its frozen floor receipt and audit row,
  and the lead record links the same receipt id
- **THEN** sprint N+1 planning is released (subject to its own
  approval for dispatch)

#### Scenario: Open PR alone after a verified receipt (Amendment 1 / A7)
- **WHEN** sprint N has a verified terminal close receipt and one
  of its PRs is still open
- **THEN** the open PR alone does NOT block sprint N+1 planning;
  only capacity, duplicate and approval constraints apply —
  while BEFORE any verified terminal receipt exists, sprint N's
  window blocks planning

#### Scenario: Partial close is not a release (Amendment 1 / A7)
- **WHEN** the floor stage succeeded but the lead stage is dead,
  so floor + audit + lead are not linked in ONE committed
  terminal receipt
- **THEN** planning is NOT released

#### Scenario: Audit row of any rules_version (Amendment 1 / A3)
- **WHEN** sprint N's audit row was written under an older
  `rules_version` than the current one
- **THEN** the release check accepts it; it does not re-block
  planning at a rules bump

#### Scenario: Legacy sprint (Amendment 1 / A7)
- **WHEN** a sprint closed before the close-receipt machinery
  existed and has no frozen approval-time evidence
- **THEN** its evidence is marked UNKNOWN — current settings are
  never reconstructed as its historical evidence — and it is
  released only through the bounded, owner-reviewed legacy path

#### Scenario: Missing predecessor close
- **WHEN** a project with a sprint N plans sprint N+1 and sprint N
  has no terminal receipt
- **THEN** planning's context states "prior close unverified" —
  never the first-sprint state — and any plan produced carries
  that stamp visibly

#### Scenario: First sprint
- **WHEN** a project has no predecessor sprint
- **THEN** the release and value-check rules are inert

### Requirement: The close pass and its coverage

(Amends sprint-audit D5 and the delivery-floor close sweep.) The
sprint close SHALL run as a dedicated close pass (design D-D),
not as a section of `execute_approved` nor on the `pr_review`
ticker. Its candidate set SHALL be all unclosed eligible
decisions for the project, not the newest two; per-visit bounds
SHALL be a fair rate limit (oldest first, per tenant/project),
never a coverage limit and never a catch-up burst.

#### Scenario: Three sprints unclosed
- **WHEN** sprints S1, S2 and S3 of one project are all unclosed
  and eligible
- **THEN** S1 remains a close candidate and is visited in sprint
  order across visits until it has a terminal receipt

#### Scenario: Backlog larger than one visit's bound
- **WHEN** the unclosed backlog exceeds the per-visit bound
- **THEN** the oldest sprints are visited first, the rest wait
  for the next ordinary due visit, and no extra jobs fire to
  drain the backlog at once

### Requirement: A sprint closes when its window ends

(Amends `sprint_audit/close.py:closed_by`.) A sprint whose window
has ended SHALL be closable in any task state, including an
empty task list.

#### Scenario: Zero tasks, window ended
- **WHEN** an approved sprint has no tasks and its window has
  ended
- **THEN** `closed_by` returns `window_ended` and the sprint
  closes at the canonical close path

### Requirement: Floor results are recorded once and displayed from the record

(Amends delivery-floor-owner-feedback D2.) A sprint's terminal
floor receipt, written at close, SHALL be immutable: it freezes
GitHub merge times ≤ the close cutoff, each counted PR's exact
head, approval and check facts, and the consent/basis as-of the
cutoff. (Amendment 1 / A10: head/check/approval/consent as-of the
cutoff SHALL come from timestamped immutable events or pinned
snapshots; a grace-visit read of current GitHub/HQ state SHALL
NOT establish an earlier revoked grant or moved head — absent
such evidence the field is `unverified`. The receipt SHALL record
the exact merge SHA and the original reviewed head SEPARATELY,
so a late or squash merge cannot back-date delivery.) After it exists, no sweep SHALL write a further
`sprint_floor` record for that sprint. The lead record and the
value check SHALL bind to the terminal receipt by its id. A late
merge SHALL be recorded only as an append-only
fulfillment/correction record; it SHALL NOT rewrite the receipt,
count toward any floor twice, or change the prior sprint's
verdict as displayed from the receipt. The close report SHALL
show `crew_ready` (owner-ready) and `merged` (shipped) as two
labelled figures, with owner touches and unverified evidence
named.

#### Scenario: Late merge after a below-floor close
- **WHEN** a sprint closes `below_floor` and one of its PRs merges
  after the cutoff
- **THEN** the terminal receipt still reads `below_floor`, a
  fulfillment record names the late merge, and no reader shows
  the sprint as `met` on the receipt

#### Scenario: Value check after a late merge
- **WHEN** the next plan's value check reads the prior sprint
- **THEN** it reads the frozen terminal receipt by id, with its
  at-close counts, and the fulfillment record separately

#### Scenario: Close report numbers
- **WHEN** a sprint closes with 2 crew-ready and 1 merged order
- **THEN** the close report shows "2 ready · 1 merged" as two
  figures, the sprint's owner touches, and any evidence it could
  not verify

## ADDED Requirements

### Requirement: A merge ruling is a typed action

`questions/rulings.py:PrAction` SHALL include `merge`. The action
SHALL be producible only as a structured typed value
(`Proposal.pr_action` through `normalize_pr_action`, stored as
the question's `pr_action`); `parse_pr_action` SHALL NOT return
`merge` for any prose, and `ruling_of` SHALL return `merge` only
for a DECIDED question whose typed `pr_action` is `merge`.

#### Scenario: Prose decision to merge
- **WHEN** a DECIDED question's decision text reads "Merge the PR
  as it is" and its typed `pr_action` is unset or another action
- **THEN** no merge ruling exists; the ruling path treats the
  decision as naming no merge action

#### Scenario: Typed decision to merge
- **WHEN** a DECIDED question's typed `pr_action` is `merge`
- **THEN** `ruling_of` returns (`merge`, "crew")

### Requirement: A merge ruling applies only scoped, permitted and on the ruled head

`apply_pr_rulings` SHALL apply a `merge` ruling only when, at
apply time: the escalation's run record names one exact PR; the
PR's current head equals the head the ruling was made about (the
record's `escalated_at_head`); and the project's saved consent
permits a crew merge at the ruling's effective risk through
`settings/permit.py:may` (`merge_pr`). Any failure to load
settings, read consent or read the head SHALL deny. A moved head
SHALL re-ask the owner; a consent failure SHALL leave the PR to
the owner through the ordinary merge-ask path.

#### Scenario: Head moved since the ruling
- **WHEN** a merge ruling exists and the PR's head has moved past
  `escalated_at_head`
- **THEN** the ruling is not applied and the owner is re-asked
  about the current head

#### Scenario: Consent does not cover the risk
- **WHEN** a merge ruling exists for a PR whose effective risk is
  above the saved consent's crew cap, or consent is not active
- **THEN** the ruling is not applied, the escalation is CLEARED
  exactly as for an applied ruling (no counter reset, no
  crew-round spend — Amendment 1 / A2, superseding the earlier
  "escalation left as it stands" wording), a
  `RulingOutcome(action="merge", status="waiting", reason="consent does not cover merge at <risk>")`
  is recorded, and the ordinary path files the `merge_pr` ask

#### Scenario: Consent revoked after the ruling (Amendment 1 / A2)
- **WHEN** consent is revoked after a merge ruling and the ruling
  reaches the apply pass
- **THEN** within one review pass exactly one live `merge_pr` ask
  exists for that PR+head and no re-ask is filed

#### Scenario: Settings unreadable
- **WHEN** the project's settings cannot be read at apply time
- **THEN** the merge ruling is not applied

### Requirement: Applying a merge ruling clears without resetting, and routes without merging

Applying a `merge` ruling SHALL clear the escalation
(`escalated_question_id`, `escalated_at_head`, the repair lease,
the skip episode — the `another_round` clearing set) and stamp
the ruling as applied, and SHALL NOT reset `followup_attempts` or
`review_round` and SHALL NOT increment `rounds_granted_by_crew`.
It SHALL route the PR into the existing crew-merge path —
exact-head review, CI on that head, and the budget, consent,
hold and lease gates, ending in the two-write protocol — and
SHALL NOT itself merge, approve or mark ready on GitHub. A gate
refusal in that path SHALL leave the PR open and unmerged, with
the refusal recorded by the merge path.

#### Scenario: Merge ruling applied
- **WHEN** a scoped, permitted merge ruling on the ruled head is
  applied
- **THEN** the escalation is cleared, the attempt counters and
  crew-round count are unchanged from before the ruling, and the
  PR enters the merge path

#### Scenario: Merge path refuses
- **WHEN** an applied merge ruling's PR then fails CI or takes a
  hold in the merge path
- **THEN** the PR stays open and unmerged and the refusal is on
  the merge path's record

### Requirement: Carry-over is a read-only reference to the original work

Work surviving a sprint's close SHALL be visible to the next
sprint only as a carry-over reference carrying the original work
id, task id, repo/PR and head as of the close receipt, and the
owner/blocker/claim state the close left it in. Carry-over SHALL
NOT mutate the original task, PR or engineer run into the new
sprint. An owner-gated PR SHALL NOT be superseded, closed or
otherwise cleared to free a slot for a new sprint.

#### Scenario: Owner-held PR at close
- **WHEN** a sprint closes with a PR waiting on its owner
- **THEN** the next sprint sees a carry-over reference naming the
  original work, PR and head and its owner-gated state, and the
  PR itself is unchanged

#### Scenario: Slot pressure
- **WHEN** a new sprint's plan would fit only if an owner-gated
  carried PR were closed or superseded
- **THEN** the plan does not fit; the PR is left to its owner

### Requirement: New dispatch needs approval, capacity and one transactional claim, under one shared predicate

A new dispatch under a plan SHALL require the plan's own
approval, available capacity (carried work counted as spent), and
a transactional unique active claim on the work — one active
claim per work identity, taken so that two claimants cannot both
win. (Amendment 1 / A8: `MergeSlotStore` SHALL NOT be the
implementation template — known concurrent last-slot race #588,
load/check/save, unreadable ⇒ empty. The claim SHALL be
tenant/project-scoped, durable, transactional and unique, carry
a fencing token + holder identity checked at side effects AND at
commit, apply TTL only to untouched claims, reconcile
lost/uncertain external writes before reacquire, make
side-effect + receipt atomic or idempotently reconcilable, and
reserve capacity atomically across DISTINCT identities too.
Concurrency acceptance SHALL run as independent processes against
a real DB, not only fake stores.) The duplicate guard SHALL cover the same task id claimed
twice and a new-title duplicate (same repo issue, or same
recorded scope/files identity, under a different title). The
scheduler and the worker precheck SHALL call one shared
predicate for whether work may dispatch now.

#### Scenario: Overlapping workers, same work
- **WHEN** two workers attempt to dispatch the same task
  concurrently, or a worker restarts and retries a dispatch
- **THEN** exactly one claim wins, exactly one dispatch's
  external effects occur, and the loser records the lost claim

#### Scenario: Final-slot race across distinct identities (Amendment 1 / A8)
- **WHEN** two distinct work identities race for the last unit of
  dispatch capacity, in independent processes against a real DB
- **THEN** exactly one reserves the capacity and the other is
  refused

#### Scenario: Same issue, new title
- **WHEN** a new plan item names a different title for an issue
  or scope already claimed or carried
- **THEN** the duplicate guard refuses the second dispatch

#### Scenario: Scheduler and worker disagree
- **WHEN** the scheduler materializes a dispatch and the worker
  prechecks it
- **THEN** both reach the same dispatch verdict from the same
  predicate and facts

### Requirement: A carried PR merging in a later sprint credits its own sprint

A carried PR that merges inside sprint N's window SHALL be
credited exactly once, to the append-only fulfillment record of
the immutable ORIGINAL decision the work belongs to (Amendment 1
/ A9 — never "N−1" arithmetic; a carry-over can span N−2 or
earlier) (PR, head at merge, merge time); it SHALL count 0
toward sprint N's floor, and SHALL count as capacity already
spent in sprint N's plan until it merges or the owner disposes
of it.

#### Scenario: Acceptance shape — held PR, running task, late credit
- **WHEN** S1 closes with one PR held and another task's work
  carried, S2 plans after its own approval and dispatches under
  it, and S1's PR then merges during S2
- **THEN** S1's fulfillment record gains exactly one credit for
  the merge, S2's floor counts 0 from it, and S2's capacity
  accounting shows the carried work as spent

#### Scenario: Re-sweep sees the merged carried PR again
- **WHEN** a later sweep observes the same carried PR, merged at
  the same head
- **THEN** no second fulfillment record and no second credit
  exists

### Requirement: The close job is scheduled from the frozen window

At a sprint plan's approval, its effective window SHALL be
frozen onto the sprint's records (start = approval time, length
= the cadence resolved at approval); later cadence changes SHALL
NOT move a running sprint's close times. A dedicated close job
per (tenant, project, sprint) SHALL be due at midpoint + margin,
at window end, and at window end + grace. The close SHALL NOT be
scheduled on the `pr_review` ticker.

#### Scenario: Cadence changes mid-sprint
- **WHEN** the owner changes the saved cadence while a sprint is
  inside its window
- **THEN** that sprint's close jobs keep the frozen window's due
  times; the next sprint resolves the new cadence

#### Scenario: One-hour sprint
- **WHEN** a sprint's frozen window is 1h
- **THEN** its midpoint visit is due inside the window's second
  half, from its own close job

### Requirement: One claim covers the whole close chain

The close chain — audit → floor/replan → steer → learning →
lead — SHALL run under one scoped durable claim keyed (tenant,
project, decision, frozen window), taken transactionally. The
close sections inside `execute_approved` SHALL share that claim
or be removed; no two writers SHALL run the chain for the same
sprint concurrently.

#### Scenario: Close job and execute-approved overlap
- **WHEN** the close job and an `execute_approved` run reach the
  same sprint's close in the same interval
- **THEN** one takes the claim and runs the chain; the other
  records that it skipped on the held claim

### Requirement: Each close stage writes one idempotent receipt

Per exact sprint and frozen window, each close stage SHALL write
at most one stage receipt keyed (tenant, project, decision,
window, PHASE, stage) — PHASE ∈ {midpoint, terminal}, and
midpoint receipts SHALL NEVER satisfy terminal keys (Amendment 1
/ A6) — carrying its outcome (`evaluated`, `declined`, `added`,
`missed`, `failed` or `unverified`, as the stage's vocabulary
applies; Amendment 1 / A4) and its reason. EVERY stage SHALL have
receipts: audit, learning and lead take evaluated/declined +
failed; floor/replan/steer/waiver/review take theirs as already
assigned. A stage whose latest receipt is `failed` SHALL NOT
satisfy the idempotence key — it re-runs at the grace visit, and
a `failed` receipt is not terminal; end + grace visits retry the
SAME terminal key.
Writing a receipt SHALL require no LLM call. A stage with a
receipt SHALL NOT run again for that window; a chain that
completes partially SHALL resume at the first stage without a
receipt, without duplicating the `floor_waiver` or
`sprint_review` questions or any stage's records.

#### Scenario: Midpoint receipts do not satisfy the terminal key (Amendment 1 / A6)
- **WHEN** a midpoint visit has written provisional floor + lead
  receipts and the window-end visit runs
- **THEN** the end visit writes DISTINCT terminal floor + linked
  lead receipts despite the existing midpoint receipts, and
  repeat/grace visits duplicate nothing

#### Scenario: Scheduler down across midpoint and end (Amendment 1 / A6)
- **WHEN** the scheduler is down across both the midpoint and the
  window end and later recovers
- **THEN** the terminal close still runs on recovery under the
  same terminal key, and a midpoint visit arriving after the
  window end records `missed` and adds no work

#### Scenario: Chain fails at steering, grace visit retries
- **WHEN** a close completes audit and floor, then fails at the
  steering stage, and the grace visit runs
- **THEN** audit and floor are not re-run, exactly one waiver and
  one sprint review exist for the sprint, and the chain resumes
  at steering

### Requirement: A failed close writes a visible failure receipt

A close stage that fails SHALL write a failure receipt for that
sprint and visit — stage, error kind and step — before any
suppression of the error, and the failure SHALL be queryable and
displayable like any other receipt. No close failure SHALL be
represented by the absence of a record. Other sprints' closes
SHALL proceed.

#### Scenario: GitHub access broken for one tenant
- **WHEN** the close pass cannot read GitHub for one tenant's
  sprint
- **THEN** that sprint carries a visible failure receipt naming
  the stage and step, its attempt is counted, and other tenants'
  sprints close normally

#### Scenario: Audit give-up writes an unverified close receipt (Amendment 1 / A3)
- **WHEN** the audit stage exhausts `MAX_ATTEMPTS = 3` GitHub read
  failures for a sprint
- **THEN** the close pass writes a terminal UNVERIFIED close
  receipt that does NOT release planning, plus exactly ONE owner
  question ("GitHub couldn't be read for Sprint N; release
  planning anyway?"), and only the owner's affirmative answer
  releases planning; while retries remain, the per-visit/
  per-stage FAILURE receipt is the record, and an unverified
  close never releases planning on its own

#### Scenario: Stage raises inside the old suppress wrappers
- **WHEN** any stage of the chain raises
- **THEN** a failure receipt exists for that sprint and stage;
  the sprint does not sit with no audit row and no attempt
  counter

### Requirement: The close report is per-order, and owner touches belong to their sprint

The close report SHALL report each merged PR against its work
order: the order it traces to, what the order asked for, and the
diff's actual classification under `sprint_audit/rules.py:judge_pr`
— never PR counts alone. Owner touches SHALL be recorded on the
sprint they belong to, including an owner's answer on an
escalation about that sprint's PR that lands during a later
sprint.

#### Scenario: Machinery block is not a crew failure (Amendment 1 / A11)
- **WHEN** a work order was blocked by machinery (e.g. the #697
  exports-checker bug that blocked go-tally's FormatMoney)
- **THEN** the close report and the floor/lead learning rows
  record it apart from crew errors, and it is NOT learned as an
  engineer/crew failure

#### Scenario: Doc-only PR under a feature title
- **WHEN** a PR merged under a cents-fix order's title changes
  only docs
- **THEN** the close report shows that order as a doc-only diff
  against its work order, not as a shipped order

#### Scenario: Owner answers late
- **WHEN** the owner answers an escalation about sprint N's PR
  during sprint N+1
- **THEN** the touch is recorded on sprint N's lead record

### Requirement: A zero-work sprint closes as missed, with its expected orders

A sprint with no tasks whose window has ended SHALL close at the
canonical close path as missed / zero dispatched: its floor
verdict SHALL be not met, its close report SHALL list the
approved plan's items as the expected orders and SHALL carry the
recorded skip/control reason (e.g. `tasks_not_queued`), and no
completed tasks SHALL be invented or recorded. When the sprint's
repo cannot be read, the close SHALL record the sprint as
explicitly "unverified", never as any green verdict.

#### Scenario: Approved plan, tasks never queued
- **WHEN** a sprint's plan was approved, its tasks were never
  queued (reason `tasks_not_queued`), and its window ends
- **THEN** it closes as missed with zero dispatched, the plan's
  items listed as expected, the reason on the record, and no
  task rows created

#### Scenario: Unreadable repo, no PRs
- **WHEN** a zero-work sprint closes and its repo cannot be read
- **THEN** the close record states "unverified" and shows no
  green verdict for the sprint

### Requirement: Lead ruling entries carry the ruling and stay on their sprint

A `sprint_lead` ruling entry for a PR-bound ruling SHALL carry
the decision/action (the typed `pr_action` where one exists, else
the ruling outcome), the exact PR (repo + number) and its head at
ruling time, and — once `apply_pr_rulings` has run — the ruling's
outcome (applied / waiting / reasked / error, with its action).
An entry SHALL be a sprint artifact only when its question is
bound to that sprint (through its decision, or its PR's task);
entries on non-sprint decisions SHALL NOT be promoted onto a
sprint's lead record.

#### Scenario: PR ruling recorded
- **WHEN** the PO judges a ruling on a sprint PR and the ruling is
  applied
- **THEN** the sprint's lead record carries one entry naming the
  action, the PR and head, and the applied outcome

#### Scenario: Ruling on a non-sprint decision
- **WHEN** a ruling lands on a question whose decision is not a
  sprint decision of the project
- **THEN** no sprint lead record gains an entry for it

### Requirement: The legacy proposal-binding helper cannot reintroduce self-binding (Amendment 1 / A1)

PR-A as merged binds the permit path on question facts only
(`judgment._permit_allows_merge` → `is_pr_bound_facts(q)`), and
`apply_pr_rulings` compares the ruling's scoped PR against the
record's PR at apply time (mismatch → re-ask). The legacy
`judgment.is_pr_bound(q, proposal)` helper, which treats a
proposal's `pr_action` as binding, SHALL be removed or stripped
of the proposal fallback (PR-A2). It has no remaining src
callers today; this is defense-in-depth.

#### Scenario: Unbound question, typed merge proposal
- **WHEN** a question is not bound to a PR and a proposal carries
  a typed `pr_action="merge"`
- **THEN** the meeting escalates — it cannot bind its own
  question

### Requirement: A dead engineer run does not starve the close (Amendment 1 / A5)

The close pass SHALL be independent of engineer-run success: a
blocked or dead engineer run SHALL NOT stop the close records
(floor/lead) being written. (Live evidence: go-tally Sprint 0
closed 18:02 UTC Dec 26; the execute job died at 18:03 on a
blocked engineer run and no `sprint_floor`/`sprint_lead` was
ever written.)

#### Scenario: Engineer run dies before the close records
- **WHEN** an engineer run is blocked or dead in the interval in
  which a sprint's close falls due
- **THEN** the floor and lead close records are still written by
  the close pass
