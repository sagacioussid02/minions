# Tasks: clean sprint unblock

Each PR ships as one PR based on `main` and is independently
reviewable. Order is the implementation order, PR-A → PR-E: the
ruling fix first, because it is self-contained and unblocks the
PO's escalations today; the cadence resolver next, because the
close pass (PR-D) freezes windows from it; the release/carry-over
rules before the close pass, because the close pass writes the
receipts they consume; the sub-items last, because PR-E(a) closes
through PR-D's canonical close path and PR-E(b) completes the
lead entries PR-A's rulings produce. This change is spec only —
no task here is built by the PR that lands this change.

- [ ] **0. Spec.** This change: proposal (with amendments note),
  design, spec, tasks. (This PR.)

- [ ] **PR-A. PO merge rulings (design D-A).**
  `questions/rulings.py`: `PrAction` gains `merge`;
  `normalize_pr_action` accepts it; `parse_pr_action` gains no
  merge pattern and never returns it; `ruling_of` returns `merge`
  only for a DECIDED question whose typed `pr_action` is `merge`.
  `apply_pr_rulings` gains the merge branch: preconditions re-read
  at apply time — exact PR from the run record, current head equal
  to `escalated_at_head` (the existing `_head_moved` read; a moved
  head re-asks via `_MOVED`), and
  `settings/permit.py:may(settings, "merge_pr",
  ActionContext(effective_risk=…))` allowed over the saved consent
  (any load failure denies; a consent failure leaves the PR to the
  ordinary `merge_pr` ask, not a re-ask loop). On apply: clear the
  escalation (the `another_round` clearing set, incl.
  `close_episode`) and stamp `ruling_applied_*`, **without**
  zeroing `followup_attempts` / `review_round` and without
  incrementing `rounds_granted_by_crew`; route the PR into the
  existing crew-merge path (exact-head review + CI + budget /
  consent / hold / lease gates, two-write protocol) with the
  ruling as its recorded reason; no GitHub merge/approve/ready
  call in the ruling path itself.
  `questions/judgment.py`: split the gate stop in `hold_meeting`
  and `hold_cto` — the crew-merge permit clears only a typed
  `pr_action="merge"` on the exact PR the question is bound to;
  approving a decision/proposal/sprint escalates to the owner
  regardless of any PR reference (`is_pr_bound` facts are context,
  never authority).
  Tests: DECIDED + prose "Merge the PR as it is" + no typed action
  → no merge ruling; typed `merge` + scoped PR + ruled head +
  consent covering the risk → applied, counters and crew-round
  count unchanged, PR routed; head moved → re-asked, not applied;
  consent inactive / above cap / settings unreadable → not
  applied, PR left to the owner; merge-path gate refusal after
  routing → PR open, refusal on the merge path's record; judgment:
  "Approve the entire next sprint proposal" on a PR-referencing
  question with live crew consent → escalated, not DECIDED; the
  same consent + typed merge on that exact PR → decided.

- [ ] **PR-B. One cadence resolver (design D-B).**
  `sprints/window.py:effective_cadence_hours` becomes the one
  resolver (saved override → manifest → 168, bounds and the 1h
  planning floor as in `settings/model.py` /
  `scheduler.py:cadence_hours`). `scheduled/scheduler.py:load_scheduler_inputs`
  fills `ProjectInput.planning_cadence_hours` from the resolver,
  reading saved settings per tenant project through the existing
  settings store/`settings/derive.py` read (unreadable = no
  override); the manifest-only read is removed for planning.
  Scrum cadence untouched. Pin that `materialize_jobs`'
  rescheduling of untouched scheduler-owned jobs
  (`_ensure` / `reschedule_untouched`) is the mechanism by which
  a changed resolution moves an already-materialized job — no new
  rescheduler. Launch override order pinned (resolve, then
  `launch/mode.py:settings_for`); budget/operator-cap gates
  untouched.
  Tests: saved 1h + manifest 168h → window 1h and recurrence 1h;
  no override → manifest value for both; neither → 168 for both;
  unreadable settings → manifest fallback, never a loosened read;
  cadence change → untouched pending job rescheduled, claimed/
  running/finished job unmoved; launch project → launch gap over
  the resolved value.

- [ ] **PR-C. Planning gate release + carry-over (design D-C).**
  Release fact: a terminal close receipt for the exact
  (tenant, project, decision) — PR-D's frozen floor receipt id +
  the audit row — read by `scheduled/scheduler.py:planning_blocker`
  and the worker precheck through the same facts
  (`IN_FLIGHT_SPRINTS_SQL` stays a blocker while it holds; its
  clearing is not a release). `sprint_audit/value_check.py`:
  floor and lead evidence link the same receipt id; a lead record
  linked to a different revision is not evidence. Missing
  predecessor: planning context gains the "prior close unverified"
  state (predecessor exists, no receipt) distinct from
  first-sprint inertness; an owner-directed plan in that state
  carries the visible stamp; no fallback to an older receipt.
  Carry-over record: read-only reference (original work id, task
  id, repo/PR, head at close, owner/blocker/claim state), produced
  at close, read by the next plan; no mutation path from a
  carry-over to the original task/PR/run; no supersede/close of an
  owner-gated PR for capacity. Dispatch predicate: one shared
  function (approval of the new plan + capacity with carried work
  counted spent + transactional unique active claim) called by
  the scheduler materialize path and the worker precheck; the
  claim store guarantees one active claim per work identity
  transactionally (the `MergeSlotStore` pattern, lifted to a
  uniqueness guarantee) and the duplicate guard covers task id
  and new-title/same-issue/scope. Crediting: a carried PR's merge
  appends exactly one fulfillment record to its own sprint
  (identity: PR + head at merge), counts 0 in the later sprint's
  `compute_floor` inputs, and is counted as spent capacity in the
  later sprint's plan.
  Tests: drain without receipt → no release; receipt + matching
  lead link → release; mismatched lead revision → not evidence;
  missing predecessor → "prior close unverified", never the
  first-sprint state; owner-gated carried PR → never superseded
  or closed by planning; two concurrent claims on one task →
  exactly one wins; restarted worker → no duplicate dispatch;
  new title + same issue/scope → refused; scheduler and worker
  predicate agree on a fixture matrix; carried PR merging in
  sprint N → one fulfillment credit on N−1, 0 in N's floor,
  capacity in N shown spent; re-observation → no second credit.

- [ ] **PR-D. Dedicated close pass (design D-D).**
  Window freeze at approval: the approved sprint's effective
  window (D-B resolution at approval time) is frozen onto the
  sprint's records. New job kind in `jobs/models.py:JobKind` for
  the close, materialized per (tenant, project, sprint) at
  midpoint + margin, window end, and window end + grace, with its
  own dedupe key — not the `pr_review` ticker, not a section of
  `execute_approved`. One scoped durable claim (tenant, project,
  decision, frozen window) over the chain audit → floor/replan →
  steer → learning → lead; the close sections inside
  `execute_approved._audit_sprints` take the same claim (skipping
  visibly when held) or are removed. Stage receipts keyed
  (decision, window, stage) with outcome + reason, written with
  no LLM call; partial completion resumes at the first stage
  without a receipt, reusing the audit store's uniqueness and the
  floor's already-filed checks so no waiver or `sprint_review`
  duplicates. Failure receipts: every stage failure writes
  (stage, error kind, step — the `runs/model.py:Failure` shape)
  before suppression; the `suppress(Exception)` wrappers in
  `execute_approved` (outer `_audit_sprints` /
  `_close_launch_sprints` / `_compute_kpis` calls and the inner
  floor/replan/steer/learning/lead calls) no longer swallow a
  close failure without a receipt; attempt counting is subsumed
  by the receipt. Immutable at-close floor: the terminal
  `sprint_floor` receipt freezes merge times ≤ cutoff, per-PR
  head/approval/checks, target/basis/verdict and consent/basis
  as-of; `evaluate_floors` writes no further floor record for a
  sprint with a terminal receipt; lead and
  `value_check:latest_close_evidence` bind to the receipt by id;
  late merges append fulfillment/correction records only (shared
  channel with PR-C's crediting). Close report: `crew_ready` and
  `merged` as two labelled figures, owner touches, unverified
  evidence named; per-order section — each merged PR against its
  work order (trace + `judge_pr` classification), owner touches
  recorded on their own sprint. Coverage:
  `sprint_audit/close.py:candidates` loses the `NEWEST_SPRINTS = 2`
  coverage cap; all unclosed eligible decisions, oldest first,
  per-tenant/project fair bound per visit, no catch-up burst.
  Tests: frozen window unmoved by a mid-sprint cadence change;
  1h sprint's midpoint visit due inside its second half; claim
  held → second writer skips visibly, chain runs once; stage
  receipt idempotence across re-visits; partial chain (fail at
  steer) → grace visit resumes at steer, one waiver, one review;
  broken GitHub for one tenant → visible failure receipt naming
  the step for that sprint, other tenants close normally, attempt
  counted; late merge after a below-floor close → terminal
  receipt unchanged, one fulfillment record, value check reads
  the frozen receipt by id; S1+S2+S3 unclosed → S1 still a
  candidate, visited in order, bounded per visit with no extra
  jobs; close report shows ready and merged separately, a
  doc-only PR read against its feature work order, and a late
  owner answer counted on its own sprint.

- [ ] **PR-E. Sub-items (design D-E).**
  (a) `sprint_audit/close.py:closed_by`: the `window_ended`
  branch no longer requires a non-empty task list — an empty
  sprint past its window closes. The close (through PR-D's
  canonical path) records missed / zero dispatched, the approved
  plan's items as expected orders, and the recorded skip/control
  reason (e.g. `crews/skip_reasons.py:TASKS_NOT_QUEUED`); floor
  verdict not met; no task rows created, no per-task learning
  rows for nonexistent tasks. The audit stage still performs its
  GitHub read for a no-PR sprint; an unreadable repo records the
  sprint "unverified" on the close report, never a green verdict.
  (b) `sprint_audit/lead.py:lead_decision_for_ruling`: PR-bound
  ruling entries carry decision/action (typed `pr_action` where
  present, else the ruling outcome), exact PR (repo + number) and
  head at ruling time (the `capture_approval_revision` facts), and
  are completed with the `apply_pr_rulings` outcome
  (applied / waiting / reasked / error + action). Sprint binding:
  `decisions_from_records` derives ruling entries only from
  questions bound to that sprint (via `related_decision_id` or
  the PR's task); non-sprint rulings are not promoted.
  Tests: `closed_by([], window_open=False)` → `window_ended`;
  never-queued approved sprint → closes missed, expected orders
  listed, `tasks_not_queued` on the record, zero tasks invented;
  unreadable repo → "unverified", no green verdict; PR ruling →
  lead entry with action, PR, head and applied outcome; ruling on
  a dossier/direction question → no sprint lead entry.

## Acceptance

### (i) Pinnable by tests now

Every test named in PR-A…PR-E above is a unit/integration test
over injected readers, fake stores and fixture records — the
style the floor, rulings, scheduler and value-check suites
already use. In particular, these are fully pinnable without a
live run:

- the typed-vs-prose merge distinction, the scoped/head/consent
  preconditions, the no-reset clearing, and the judgment-stop
  split (PR-A);
- resolver agreement between window and recurrence, and the
  reschedule of an untouched job (PR-B);
- release-on-receipt, the shared dispatch predicate, the
  transactional claim, both duplicate shapes, and exactly-once
  carry-over crediting (PR-C);
- claim exclusivity, stage-receipt idempotence and resume,
  failure receipts on an injected GitHub failure, terminal-receipt
  immutability against a late merge, and newest-two coverage
  removal (PR-D);
- the empty-sprint close and the lead-entry shape and binding
  (PR-E).

### (ii) Dot's P0 live fixture — live-provable later, not pinnable now

Passing (i) does not close this change. Dot's P0 fixture stays a
release gate, run live after PR-A…PR-E land, and is not replaced
by any test above: **a real timed durable two-sprint run** on a
disposable project at the resolved (saved) cadence, exercising in
one run —

- an **owner hold** on one PR through the first sprint's close,
  carried over and disposed of only by the owner;
- a **separate peer-reviewed merge** (a merge ruling routed
  through the merge path, not merged by the ruling);
- a **late merge** landing after the first sprint's cutoff,
  credited to the first sprint's fulfillment and leaving its
  terminal receipt untouched;
- a **failed test** in the close chain's evidence (a PR whose
  checks fail at close, recorded as such, never counted);
- **worker loss** mid-dispatch and mid-close (restarted workers,
  no duplicate external effects, the close chain resumed from
  its receipts);
- a **red-cap** case (budget/operator cap reached: dispatch and
  merge gates refuse, receipts and reports say so, nothing routes
  around the cap).

The fixture passes when the two sprints close on their frozen
windows, the second sprint plans only on the first's terminal
receipt and dispatches only under its own approval, every case
above is visible on the records it names, and no record was
rewritten after the fact. Until it has run, this change is
built, not proven.
