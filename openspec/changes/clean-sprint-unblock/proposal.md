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
spec only: the build PRs (PR-A…PR-E, tasks.md) follow it in order.
PR-A has since merged (#698); Amendment 1 below adds PR-A2 and
reorders the remaining builds (see the Amendments note).

## Amendments

### Amendment 1 (fast-pass clarifications on #696)

Amends this change in place, following the #662/#664 amendment
precedent: the original D-structure stands, the affected sections
are amended, and this note names the sources. Sources: Claude's
fast-pass clarifications, Tasklane `0ea23ede` and `53eccd44`;
Dot's fast-pass clarifications, Tasklane `4280cea4` and
`0a5aad46` — all on #696. The code facts they rest on were
verified against `main` at `6d4f4c4` (spec #696 + PR-A #698
merged) before this amendment was written.

- **A1 — `is_pr_bound` residuals → new build PR-A2.** PR-A as
  merged already binds the permit path on question facts only
  (`judgment._permit_allows_merge` → `is_pr_bound_facts(q)`) and
  `rulings.apply_pr_rulings` compares the ruling's scoped PR
  against the record's PR at apply time (mismatch → re-ask). Two
  residuals remain and are recorded as PR-A2 (design D-A): the
  legacy `judgment.is_pr_bound(q, proposal)` helper, which still
  treats a proposal's `pr_action` as binding and must be removed
  or stripped of the proposal fallback (defense-in-depth — it has
  no remaining src callers today), and the missing pinned test
  that an unbound question + a typed merge proposal escalates.
- **A2 — consent-gap fallback strands the PR (confirmed defect in
  merged PR-A) → PR-A2.** On consent failure the merge branch now
  CLEARS the escalation exactly as D-A3 (no counter reset, no
  crew-round spend), records
  `RulingOutcome(action="merge", status="waiting", reason="consent does not cover merge at <risk>")`,
  and the ordinary path then files the `merge_pr` ask. This
  **supersedes** the earlier judgment-call-2 wording that the
  escalation is left as it stands on a consent failure — that
  wording is withdrawn (see design D-A2/D-A3).
- **A3 — release-receipt exits.** An audit give-up writes a
  terminal UNVERIFIED close receipt that does NOT release
  planning, plus exactly one owner release question; only the
  owner's affirmative answer releases. One receipt kind per
  broken-GitHub case (per-visit/per-stage FAILURE receipt while
  retries remain; terminal UNVERIFIED close receipt at give-up);
  an unverified close never releases planning on its own. The
  release check accepts the sprint's audit row of ANY
  `rules_version`.
- **A4 — stage vocabulary.** Stage-receipt outcomes gain `failed`
  and `unverified`; a stage whose latest receipt is `failed` does
  NOT satisfy the idempotence key and re-runs at the grace visit.
  EVERY stage gets receipts (audit, learning and lead take
  evaluated/declined + failed; floor/replan/steer/waiver/review
  as already assigned), so no stage is invisible.
- **A5 — dead engineer run must not starve the close.** New PR-D
  acceptance: a blocked or dead engineer run must not stop the
  close records (floor/lead) being written; the close pass is
  independent of engineer-run success (live evidence: go-tally
  Sprint 0, below).
- **A6 — receipt key gains PHASE.** The receipt key is
  (tenant, project, decision, window, PHASE, stage), phase ∈
  {midpoint, terminal}; midpoint receipts never satisfy terminal
  keys. End + grace visits retry the SAME terminal key; a
  `failed` receipt is not terminal. A midpoint visit arriving
  after window end records `missed` and never adds work.
- **A7 — D-C1 precision + rollout reorder.** Before a verified
  terminal close receipt exists, the old sprint's window blocks
  planning; after it, an old open PR alone is NOT a planning
  blocker — only capacity, duplicate and approval constraints
  apply. Release requires floor + audit + lead LINKED IN ONE
  committed terminal receipt (partial floor success with a dead
  lead stage is NOT a release). Legacy sprints' frozen
  approval-time evidence is marked UNKNOWN — never reconstructed
  from current settings — with a bounded, owner-reviewed release
  path. **Rollout: PR-D lands BEFORE PR-C** switches the planning
  predicate (the shadow/dark alternative for PR-C is recorded but
  not chosen); build order is now
  PR-A → PR-A2 → PR-B → PR-D → PR-C → PR-E.
- **A8 — claims are NOT `MergeSlotStore`.** `MergeSlotStore` is
  explicitly NOT the implementation template for the D-C/D-D
  claim (known concurrent last-slot race, #588; load/check/save;
  unreadable ⇒ empty). The claim is tenant/project-scoped,
  durable, transactional and unique, with a fencing token +
  holder identity checked at side effects AND at commit, TTL
  only on untouched claims, reconciliation of lost/uncertain
  external writes before reacquire, atomic-or-idempotently-
  reconcilable side-effect + receipt, and capacity reserved
  atomically across DISTINCT identities too. Acceptance:
  concurrency tests as independent processes against a real DB,
  not only fake stores.
- **A9 — carry-over credit = ORIGINAL decision.** Credit always
  goes to the immutable ORIGINAL decision the work belongs to,
  never "N−1" arithmetic (a carry-over can span N−2 or earlier).
- **A10 — evidence as-of.** Head/check/approval/consent as-of the
  cutoff must come from timestamped immutable events or pinned
  snapshots; a grace-visit read of current state cannot establish
  an earlier revoked grant or moved head — absent such evidence
  the field is `unverified`. The at-close receipt records the
  exact merge SHA and the original reviewed head SEPARATELY.
- **A11 — machinery blocks are not crew failures.** A work order
  blocked by machinery (e.g. the #697 exports-checker bug that
  blocked go-tally's FormatMoney) must NOT be learned as an
  engineer/crew failure in floor/lead learning rows; machinery
  blocks are recorded apart from crew errors.

### Follow-ups (recorded, not part of this batch)

- **#697 residual (Dot).** The exports surface scan is capped at
  200 source files and appends new paths after existing ones, so
  on large repos a valid new-file export can still be rejected;
  unverified ≠ passed. Follow-up only — no fix is specced here.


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
  *(Amendment 1 / A1–A2: PR-A as merged already binds the permit
  path on question facts only; PR-A2 removes or strips the legacy
  `is_pr_bound(q, proposal)` proposal fallback, pins the
  unbound-question test, and fixes the consent-gap fallback so a
  consent failure clears the escalation per D-A3 and the ordinary
  `merge_pr` ask is filed — see design D-A.)*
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
  precheck share.   A carried PR merging inside Sprint N credits the immutable
  ORIGINAL decision the work belongs to (Amendment 1 / A9 —
  never "N−1" arithmetic; a carry-over can span N−2 or earlier),
  not Sprint N's floor, and counts as capacity already spent in
  Sprint N's plan. *(Amendment 1 / A7: before a verified terminal
  close receipt exists the old sprint's window blocks planning;
  after it, an old open PR alone is NOT a blocker — only
  capacity, duplicate and approval constraints apply. Release
  requires floor + audit + lead linked in ONE committed terminal
  receipt. Legacy sprints' evidence is UNKNOWN, with a bounded,
  owner-reviewed release path. Amendment 1 / A8: the dispatch
  and close claims are NOT `MergeSlotStore` — see design
  D-C3/D-D2.)*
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
  belong to. *(Amendment 1 / A3–A6, A10–A11: stage outcomes gain
  `failed`/`unverified` and every stage gets receipts; the
  receipt key gains PHASE ∈ {midpoint, terminal}; an audit
  give-up writes a terminal UNVERIFIED close receipt that does
  not release planning plus exactly one owner release question;
  cutoff evidence must be as-of timestamped events/snapshots,
  with merge SHA and original reviewed head recorded separately;
  machinery blocks are recorded apart from crew errors and never
  learned as crew failures; and a blocked or dead engineer run
  must not stop the floor/lead close records being written.)*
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
- The #697 exports-scan residual (200-file cap, new paths
  appended after existing ones): a recorded follow-up only (see
  the Amendment 1 follow-ups above); no fix is in this batch.
- The Phase B mandate (crew-lead-loop tasks 4–28): untouched. A
  merge ruling under D-A is a ruling on an escalated PR, not a
  mandate auto-approval, and grants no standing authority.
