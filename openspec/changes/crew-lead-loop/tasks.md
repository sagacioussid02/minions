# Tasks: crew lead loop

Each task ships as one PR based on `main` and is independently
reviewable. Order is the implementation order. Phase A first — the
lead record, the value check, in-window steering — because Phase B's
authority is only safe once the PO's account of a sprint exists and
the value check it must pass is real. Phase B is opt-in per project
and changes approvals; it is ordered mandate record → permit wiring
→ exceptions surface → HQ display, so the authority exists before
anything is suppressed in its name.

Sequencing (Sidd, Dec 25, 2026): this spec is authored under the
standing autopilot pattern, but **builds start only after** (1) the
PR-claims verification initiative completes, and (2) Sidd has seen
the proposal's impact inventory and Claude's red-team of this change
on the Tasklane soul-problem task. Phase B builds additionally wait
for Phase A evidence: at least one full sprint on a live project
with a lead record, a value-check verdict, and a steering check
recorded.

- [ ] **0. Spec.** This change: proposal (with impact inventory),
  design, spec, tasks. (This PR.)
- [ ] **1. The lead record (Phase A).**
  Design D1: activity record event `sprint_lead` per (project,
  sprint) — commitment (floor target/basis + approver), status
  (counts copied from the floor computation), decisions (replans,
  steering, rulings, auto-approvals), close assessment. Stable run
  id per sprint and section; unchanged sections write nothing.
  Writers: the floor/close sweep at close; in-window floor visits
  for status and decisions. The replan (#645) and PO judgment
  ruling paths record their decisions onto the sprint's record.
  Web: the project page's sprint section renders the record beside
  the floor line (display of the record only).
  Tests: one record per sprint, idempotent across sweeps; status
  counts equal the floor record's; a replan lands on the decisions
  list; close assessment carries the floor verdict and names the PO
  on a below-floor close. Web tests: the record renders from a
  fixture.
- [ ] **2. The value check: floor-result consumption (Phase A).**
  Design D2: planning context gains the close-evidence block (prior
  sprint's floor verdict/counts from the `sprint_floor` record, KPI
  deltas from the close report, `sprint_review` state, the lead
  close assessment). `PlanItem` gains optional `addresses_floor`;
  `StructuredSprintPlan` gains `floor_response`. A planning rule in
  `crews/planning.py`, shaped like the feedback rule and feeding the
  same corrective-retry path, flags an unanswered below-floor prior
  result; after the retry it is stamped visibly on the plan.
  `waived` and first-sprint cases are inert. The KPI and feedback
  rules are not modified.
  Tests: below-floor prior + no answer → violation → retry; still
  unanswered → stamped, not dropped; answered by order or PO
  response → passes; waived prior → inert; no prior sprint → inert.
- [ ] **3. In-window steering (Phase A).**
  Design D3: on the floor sweep's in-window visits, when the window
  is past midpoint and the basis count is under half the target,
  the PO appends at most one steering order — drawn from owner
  goals/backlog, passing `grounding_violations` in full, fitting
  the remaining window budget — or records a below-floor-trend
  exception on the lead record. Blocked orders keep the #645
  replan path untouched. The steering decision (taken or declined,
  with reason) is recorded either way.
  Tests: trigger math incl. the first-sprint pro-rate; a
  gate-passing addition is appended and recorded; a gate-failing
  candidate is not appended and the trend exception is recorded;
  cap of one per sprint enforced across sweeps; no steering after
  window end; no owner question filed mid-window.
- [ ] **4. The mandate record + HQ settings (Phase B).**
  Design D4: `ProjectSettings` gains `mandate` (`enabled`,
  `paused`, `scope_paths`, `budget_cap_usd`, `floor_target`) with
  tracked change paths in `settings/model.py` and the generated web
  schema; `web/lib/settings-input.ts` gains the change kinds and
  the project settings page the controls, with copy stating what
  the mandate authorizes and that pause suspends it. Python:
  `settings/derive.py` exposes the mandate read alongside
  `settings_consent` — active only when enabled, unpaused, and the
  saved consent it relies on reads active with a crew merge
  posture; absent/unreadable reads as no mandate.
  `floor_target` consumes the override (design D4) — the one
  behavioural thread in this task, behind the mandate being active.
  Tests: settings validation and save/load round-trip; change
  history records mandate edits; active-read truth table (disabled,
  paused, consent none/expired/paused, owner_only posture → all
  inactive); floor override applies only under an active mandate.
- [ ] **5. Auto-approval under mandate (Phase B).**
  Design D5: `ActionContext` gains the mandate facts
  (`mandate_active`, `plan_gates_passed`, `all_orders_in_scope`,
  `within_mandate_cap`, `plan_max_risk`, `floor_committed`), each
  fail-closed. `may(run_sprint_plan)` consults an active mandate
  first — all facts hold → allowed, feature work included; a
  high-risk order → owner — and otherwise falls through to the
  existing postures unchanged. `weekly_planning` computes the facts
  (gates from the planning pipeline's own verdicts, scope from the
  orders' recorded files against `scope_paths`, cap from the budget
  machinery plus the mandate cap, floor commitment from the plan's
  order count vs the resolved target) and stamps mandate
  auto-approvals on the Decision Record and the lead record.
  Tests: the permit truth table row by row (each fact failing
  routes to the owner or the underlying posture; high-risk always
  the owner; no mandate → today's verdicts byte-identical);
  stamp text on the decision; the auto-approved plan executes
  through `execute_approved` unchanged.
- [ ] **6. Exceptions only (Phase B).**
  Design D6: in mandate mode, merge asks are not filed for PRs the
  mandate's live consent covers (the protocol merges them), and
  open asks for newly covered PRs are withdrawn via
  `withdraw_merge_asks`; coverage ending resumes asks. New question
  kind `mandate_exception`: owner-only, excluded from PO judgment
  and deadline defaults alongside `merge_pr`/`floor_waiver`, filed
  only when an exception needs an owner decision. The remaining
  exception classes land on the lead record (trend, scope hold,
  budget, post-merge failure reference). Mandate pause is checked
  at every suppression and approval site (task 5's read), so the
  kill switch needs no code here beyond the checks themselves.
  Tests: covered PR → no ask, protocol path taken; consent lapses
  mid-flight → asks resume; open ask withdrawn on coverage;
  `mandate_exception` never PO-judged or defaulted; pause stops
  suppression at the next sweep.
- [ ] **7. HQ mandate + exceptions display (Phase B).**
  The project page shows the mandate state (active/paused/off, its
  terms in brief, setter and time from the settings record) and the
  lead record's exception entries for the current sprint, beside
  the floor line and lead record from task 1. Display of records
  only; no web-side recomputation. The settings controls land in
  task 4; this task is the read-side surface.
  Tests: web tests render each mandate state and an exception list
  from fixture records; a paused mandate reads as paused with its
  terms still visible.

## Standing notes for builders

- Builds are sequenced (see header): claims verification first,
  then Sidd's read of the impact inventory + Claude's red-team,
  then Phase A; Phase B after Phase A evidence.
- The mandate pilot is one project (design D7). Enabling it is the
  owner's settings action, never a builder's or a sweep's.
- Every task that touches a gate keeps the fail-closed rule:
  unreadable facts count against the crew, never for it.
