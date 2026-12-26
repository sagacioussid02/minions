# Clean sprint unblock: rulings that act, one cadence, a close that cannot lie

## Why

The floor change (#637–#651), the crew-lead change (#655/#662/#664,
Phase A #675/#681/#682/#683) and the sprint audit gave every sprint a
window, a floor, a lead record and a verdict. Four fixes since then —
#686 (cadence minimum 1h), #692 (planning recurrence follows the
manifest), #693 (value check binds to terminal floor receipts) and
#694 (PO uses the crew-merge permit; escalation deadlines scale) —
closed individual holes. A clean, timed two-sprint run still cannot
complete, and the reasons are in the seams between those changes.
Evidence is from the code at `6c8e7b8` and the live founder projects,
checked for this change:

1. **A DECIDED "merge the PR" ruling applies nothing.**
   `questions/rulings.py:PrAction` is `another_round | close | leave`
   only. `ruling_of` reads a DECIDED question through
   `normalize_pr_action(q.pr_action) or parse_pr_action(q.decision)`,
   and no pattern in `parse_pr_action` matches "Merge the PR as it
   is", so it returns `(None, "crew")` and `apply_pr_rulings`
   re-asks the owner ("the crew's decision named no action"). The
   module header states the settlement plainly: "Nothing here ever
   merges or approves anything." A PO that decided the obvious
   outcome has no typed way to say it.
2. **The judgment stop trusts a PR reference as merge authority.**
   `questions/judgment.py:hold_meeting` (and `hold_cto`) stop a
   proposal that `acts_around_gates` — merges *or approves* a PR,
   decision, proposal or sprint — unless
   `_permit_allows_merge` passes. That check asks only
   `is_pr_bound(q, proposal)` plus the saved crew-merge permit at
   the judged risk. `is_pr_bound` is true when the question merely
   *carries* a PR reference (`related_pr_url`, the parsed
   `related_pr_repo` / `related_pr_number` pair in
   `questions/view.py:capture_filed_snapshot`, a `pr:` blocks
   scope, or the `merge_pr` kind). So saved consent + any PR
   reference lets a proposal such as "Approve the entire next
   sprint proposal" pass the stop and become DECIDED — the permit
   for merging one PR is being spent on approving a sprint.
3. **Two cadence resolvers disagree.** The sprint window resolves
   settings → manifest → 168 through
   `sprints/window.py:effective_cadence_hours`, fed by
   `scheduled/execute_approved.py:_settings_cadence_hours` (the HQ
   value `web/lib/settings.ts:saveSettings` writes to
   `project_settings`, read back through
   `settings/derive.py:settings_cadence_hours`). The scheduler
   never reads that value: `scheduled/scheduler.py:load_scheduler_inputs`
   builds each `ProjectInput` from `tenant_projects.manifest_json`
   alone, and `cadence_hours(raw, "planning_cadence_hours", …)`
   (#692) follows the manifest only. An owner who saves a 1h cadence
   in HQ gets 1h windows judged against a 168h planning recurrence.
4. **Planning release, carry-over and crediting have no single
   rule.** Planning is blocked by
   `scheduled/scheduler.py:planning_blocker` over
   `IN_FLIGHT_SPRINTS_SQL` (approved, or executed with an open PR) —
   a drain condition, not a close: nothing requires the prior
   sprint's *terminal close receipt* before the next sprint plans,
   and #693's reader (`sprint_audit/value_check.py:latest_close_evidence`)
   makes a missing receipt indistinguishable in effect from an
   inert check (it returns `None`, exactly as for a first sprint).
   Work left over from a sprint has no read-only carry-over shape,
   no single duplicate guard shared by the scheduler and the
   worker's precheck (`scheduled/worker.py:in_flight_sprint` reuses
   the SQL but there is no shared dispatch predicate), and no rule
   for which sprint a late-merging carried PR credits.
5. **The close chain can fail silently, cover too little, and be
   rewritten after the fact.** The close runs inside
   `scheduled/execute_approved.py:execute_approved` under
   `suppress(Exception)` wrappers — the outer calls to
   `_close_launch_sprints`, `_audit_sprints` and `_compute_kpis`,
   and inside `_audit_sprints` the calls to
   `_evaluate_sprint_floors`, the replan, `_steer_in_window_sprints`,
   the learning writer and `_evaluate_sprint_leads`. A failure in
   any of them leaves no record at all: go-tally and ts-tally
   Sprint 0 have tasks and long-ended windows and no `sprint_audits`
   row and no attempt counter. Coverage is capped by design:
   `sprint_audit/close.py:candidates` keeps only a project's
   `NEWEST_SPRINTS = 2` sprints, so S1 falls out of the close the
   moment S2 and S3 exist. And the floor is not frozen at close:
   `sprint_audit/floor.py:evaluate_floors` re-evaluates a closed
   sprint on later sweeps and writes a new `sprint_floor` record
   when the tuple changes, while #693's reader takes the *newest*
   terminal receipt — so a late merge re-sweeps a closed sprint
   from `below_floor` to `met` and history greens itself silently.
6. **Zero-work sprints never close.**
   `sprint_audit/close.py:closed_by([], window_open=False)` returns
   `None` — the `window_ended` branch requires `tasks` to be
   non-empty — so an approved sprint whose tasks were never queued
   (the hello-minions S24 pattern, skip reason
   `crews/skip_reasons.py:TASKS_NOT_QUEUED`) strands its approval
   forever: no audit, no floor verdict, no lead close.
7. **Close reporting counts PRs, not orders, and lead rulings are
   thin.** The audit judges PRs; nothing in the close report checks
   each merged PR against the work order it was supposed to fulfil
   (ts-tally #5 merged as a doc-only change under a cents-fix
   title). And `sprint_audit/lead.py:lead_decision_for_ruling`
   records a ruling's question id, kind and — only when set —
   `related_pr_number`: no decision/action, no exact head, no
   outcome, and rulings on non-sprint questions are derived onto
   sprint records by `decisions_from_records` without a sprint
   binding check.

This change is the conditional-GO batch from the three-way review
of that evidence (Dot's conditional GO, Tasklane `be7a7693`;
Claude's additions, Tasklane `41aca6dd` and `5fbb264c`). It is a
spec only: five build PRs (PR-A…PR-E, tasks.md) follow it in order.

## Amendments

This change amends merged changes; it does not replace them. Each
item names the change whose semantics it changes:

- **D-A (PO merge rulings)** amends **crew-lead-loop** (#655/#662/
  #664: the PO's escalation rulings, the judgment stop in
  `questions/judgment.py`, and lead-record ruling decisions) and the
  question-rulings semantics shipped with it in
  `questions/rulings.py`. `another_round` / `close` / `leave`,
  the crew's one-extra-round cap, and the owner-answer readings are
  unchanged.
- **D-B (cadence resolver unification)** amends
  **delivery-floor-owner-feedback** D9 (#649: cadence in HQ
  settings; the window resolver) and the #692 scheduler settlement
  ("planning recurrence follows the manifest only"), as widened by
  #686 (the 1h floor, `settings/model.py:CADENCE_MIN_HOURS`). The
  floor change's out-of-scope line — "making the planning scheduler
  itself fire on the settings cadence is a follow-up" — is the
  follow-up this item lands.
- **D-C (planning gate release + carry-over)** amends
  **delivery-floor-owner-feedback** (the next-plan close rule in
  `sprint_audit/close.py:approved_by_owner` / `closed_by`) and
  **sprint-audit** (what counts as closed, and planning's read of
  the prior sprint), plus the #693 value-check evidence rule in
  `sprint_audit/value_check.py`.
- **D-D (dedicated close pass)** amends
  **delivery-floor-owner-feedback** (the floor sweep, the waiver,
  `sprint_review`, learning and steering visits in
  `scheduled/execute_approved.py`) and **sprint-audit** (D5's close
  pass, `candidates()` coverage, `closed_by`, the audit's failure
  handling), and binds the **crew-lead-loop** lead record and value
  check to the frozen at-close receipt this item creates.
- **D-E (sub-items)** amends **sprint-audit** (`closed_by` on an
  empty task list) and **crew-lead-loop** D18
  (`lead_decision_for_ruling`'s structured decision events).

## What changes

- **D-A. A merge ruling exists, typed and scoped.** `PrAction`
  gains `merge`, producible only as the structured
  `Proposal.pr_action` value — never parsed out of decision prose.
  It applies only when the question is bound to one exact PR and
  head and the project's saved consent permits a crew merge at the
  ruling's effective risk (`settings/permit.py:may` `merge_pr`).
  Applying it clears the escalation with `another_round`'s clearing
  semantics *without* resetting `followup_attempts` / `review_round`
  or spending `rounds_granted_by_crew`, and hands the PR to the
  existing merge path (exact-head review, CI, budget / consent /
  hold / lease gates, the two-write protocol). The ruling itself
  never calls a merge. Separately, the judgment stop is split by
  action: a PR reference is authority for nothing; only a typed
  merge action on that exact PR can use the merge permit, and
  approving a decision, proposal or sprint stays owner-only.
- **D-B. One cadence resolver.** One function resolves saved
  override → manifest → 168 (launch override explicit, applied
  after, as today in `scheduler.py:effective_cadence` /
  `launch/mode.py:settings_for`). The sprint window
  (`sprints/window.py`) and planning recurrence
  (`scheduler.py:materialize_jobs`) both consume it. A changed
  resolved cadence reschedules already-materialized untouched jobs
  through the existing `_ensure` / `reschedule_untouched` path.
  Budget and operator-cap gates are untouched.
- **D-C. Planning releases on a receipt; carry-over is a
  reference.** A project's next planning is released only by an
  exact tenant/project/decision **terminal close receipt**, with
  the floor and lead records linked to the same evidence revision;
  no receipt, no release — an open-PR drain is not a close.
  Leftover work carries over as a read-only reference to the
  immutable original (work id, task, repo/PR, head, owner/blocker/
  claim state); old PRs and runs are never mutated into a new
  sprint, and an owner-gated PR is never superseded or closed to
  free a slot. New dispatch requires a transactional unique active
  claim, capacity, and the new plan's own approval, guarded
  against duplicate task ids *and* new-title/same-issue/scope
  duplicates, through one predicate the scheduler and the worker
  precheck share. A carried PR merging inside Sprint N credits
  Sprint N−1's append-only fulfillment record, not Sprint N's
  floor, and counts as capacity already spent in Sprint N's plan.
- **D-D. A dedicated close pass, with receipts that cannot be
  rewritten.** A lightweight tenant/project due job, scheduled
  from the window **frozen at approval** (midpoint + margin,
  window end, window end + grace) — not the `pr_review` ticker —
  runs the whole chain audit → floor/replan → steer → learning →
  lead under one scoped durable claim; the `execute_approved`
  close path shares that claim or is removed. Each stage writes
  one idempotent receipt per exact sprint/window
  (`due → evaluated/declined/added/missed` + reason), with no LLM
  call to write receipts, and partial completion retries without
  duplicate waivers or sprint reviews. Coverage is **all** unclosed
  eligible decisions, fairly bounded, no catch-up burst. A failed
  stage writes a visible **failure receipt** (error kind + step)
  per sprint per visit — the `suppress(Exception)` silence ends.
  The at-close floor receipt is **immutable**: it freezes merge
  times ≤ cutoff, exact PR/head/approval/checks and consent/basis
  as-of; lead and value check bind to that receipt's id; late
  merges append fulfillment/correction records and never rewrite
  it, never count twice, never silently green the prior sprint.
  Owner-ready and shipped are reported as two numbers, with owner
  touches and unverified evidence named. A missing predecessor
  close blocks the dependent plan or marks it visibly "prior close
  unverified" — never indistinguishable from a first sprint. The
  close report is per-order: each merged PR checked against its
  work order, and owner touches recorded on the sprint they
  belong to.
- **D-E. Two sub-items.** (a) A zero-work/skipped sprint closes at
  the canonical close path as missed / zero dispatched, with the
  approved plan's expected orders and the skip/control reason,
  verdict not met, no invented completed tasks; an unreadable repo
  is an explicit "unverified", never green. (b) `sprint_lead`
  ruling entries carry the decision/action, exact PR + head and
  outcome for PR-bound rulings, and entries on non-sprint
  decisions are not promoted to sprint artifacts.

## Out of scope

- Any direct merge performed by a ruling, a new merge protocol, or
  a change to merge consent itself: D-A routes through the
  existing consent, permit and two-write gates and inherits their
  semantics.
- Scrum cadence: D-B unifies the *planning* cadence only;
  `scrum_cadence_hours` keeps its manifest read and its 24h ritual
  floor (`scheduler.py:MIN_RITUAL_CADENCE_HOURS`).
- Budget, operator-cap and launch-mode gates: D-B changes which
  cadence value recurrence uses, never what a run may spend or
  whether launch applies. The launch override stays an explicit
  override applied after resolution, exactly as
  `scheduler.py:effective_cadence` applies it today.
- Rewriting history: D-D's immutability is prospective. Existing
  `sprint_floor` / `sprint_audits` records are not backfilled or
  corrected by this change; late merges against already-closed
  sprints append fulfillment records under the new rule from the
  build that lands it.
- The Phase B mandate (crew-lead-loop tasks 4–28): untouched. A
  merge ruling under D-A is a ruling on an escalated PR, not a
  mandate auto-approval, and grants no standing authority.
