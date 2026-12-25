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
- [ ] **1. The lead record (Phase A).** *(Amended by red-team 1:
  the record is derived only — assembled from the floor record,
  learning rows (#643), `sprint_review` answers, and post-merge
  check results (#634); the lead reads it and never writes prose
  into it. One writer per fact (red-team b.6): learning rows own
  learned facts, the lead record owns commitment/decisions/
  exceptions and reads the rows. The record also carries owner
  touches per merged PR and, via the floor record, dispatch→merge
  time per order — see task 16.)*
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
- [ ] **5. Auto-approval under mandate (Phase B).** *(Amended:
  the lead I/O contract binds here — inputs only the floor record
  + KPI delta, outputs only orders/replans/floor-waiver proposals,
  lead never scores value. Its mandate facts depend on tasks
  11, 12, and 15; the stamp placement is task 13.)*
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
- [ ] **6. Exceptions only (Phase B).** *(Amended: also the
  auto-revocation trigger (task 14), notification suppression
  (routine approval notification suppressed under a mandate;
  exceptions still notify — red-team b.2), and throttled planning
  skips surfacing as lead-record exceptions (red-team b.7).)*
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

## Phase B build order (Claude's red-team order, Dec 25, 2026)

Existing numbering is kept; new tasks are added, not renumbered.
Phase B implementation order: task 4 (mandate record) → **8**
(holds visibility, a.2) → **9** (limbo, a.3) → **10** (conflicts,
a.1) → **11** (KPI route, a.5) + **12** (budget cap, a.6) →
**15** (risk floor + cap-aware floor, a.4/a.7) → **13** (owner
note + stamp placement, b.1/a.10) + **14** (basis freeze, expiry,
auto-revocation, a.8 + red-team 1) → 5 (auto-approval) → 6
(exceptions) → **16** (latency + metrics) → 7 (HQ display).
Visibility first, then conflicts, then the two tasks without
which the mandate never fires on the pilot projects (a.5, a.6),
then b.1/a.8/a.10. Phase B precondition (met, all merged
Dec 25, 2026): #659 replan check-dropping, #657 waiver explicit
choice, #660 floor record counts, #661 merged-needs-checks,
#658 owner-only next-plan close.

- [ ] **8. Holds visibility (Phase B, red-team a.2).**
  Every hold on a mandate-covered PR (assertion guard, NOT,
  parked repair, terminal changes-requested, conflict) becomes a
  `mandate_exception` or lead-record entry naming the gate.
  Tests: each hold kind produces an HQ-visible entry naming its
  gate; no hold exists only as a GitHub label.
- [ ] **9. Withdrawn-ask limbo (Phase B, red-team a.3).**
  A covered PR green on all deterministic gates but unmerged
  after **one sprint day** (window chosen: one sprint day) re-files
  its merge ask; the lead record names the failing gate.
  Tests: green PR past the window re-files; merged-in-window PR
  does not; the entry names the gate.
- [ ] **10. Merge conflicts under a mandate (Phase B, a.1).**
  A crew-resolved conflict re-runs preflight + API guard +
  work-order checks on the new head and returns to the protocol;
  only a failing resolution goes to the owner. The planner
  serializes same-file orders (dispatch B only after A merges).
  Tests: resolved+rechecked PR returns to protocol; failing
  resolution routes to owner; same-file orders dispatch serially.
- [ ] **11. KPI responses route (Phase B, red-team a.5).**
  `kpi_responses` route like `feedback_responses`; executability
  gate rejects a KPI tag on an order whose files can't affect
  that KPI; the PE can mark a KPI not crew-actionable.
  Tests: PO response satisfies an off-target KPI; CI-KPI tag on a
  no-workflow/test order is rejected; not-crew-actionable KPI
  imposes no obligation.
- [ ] **12. Budget cap mechanics (Phase B, red-team a.6 + b.7).**
  The cap is spend-so-far this sprint from the cost log, checked
  at dispatch and at merge (not a plan-time fact); breaching it
  suspends the mandate for the rest of the sprint. Throttled
  planning skips (`status="throttled"`) surface as lead-record
  exception entries.
  Tests: breach at dispatch suspends; breach at merge suspends;
  no breach at $0 plan time by construction; throttled skip
  writes an exception entry.
- [ ] **13. Owner note field + stamp placement (Phase B, b.1 +
  a.10).** HQ note field on auto-approved plans (narrows scope
  only, binds like #601's approval note). The engineer prompt's
  owner's-approval-note slot renders "(none: approved under your
  mandate)" under auto-approval; the stamp lives on the Decision
  Record and lead record.
  Tests: note binds and narrows only; prompt fixture shows the
  "(none: …)" slot text and no stamp text in that slot.
- [ ] **14. Basis freeze, expiry, auto-revocation (Phase B, a.8 +
  red-team 1).** Floor basis frozen on the lead record at
  approval; a consent lapse is an exception entry, not a silent
  re-basing. The mandate inherits consent's 30-day expiry with a
  pre-expiry owner reminder. Auto-revocation: the mandate
  suspends on a post-merge check failure, an API-guard or NOT
  violation, or a thumbs-down repair; the project drops back to
  owner merges until the owner re-grants. Also state in the
  mandate controls: the first-draft owner hold
  (`pilot_first_draft`) is NOT overridden (a.9).
  Tests: lapse mid-sprint leaves the frozen basis and writes an
  exception; reminder fires before expiry; each revocation
  trigger suspends; first sprint still held for the owner.
- [ ] **15. Plan-time risk floor + cap-aware floor (Phase B,
  a.7 + a.4).** Effective risk = max(stated risk, floor from
  recorded files: protected path or >2 directories ⇒ at least
  medium). `floor_committed` counts only orders at/below the
  consent risk cap; mandate controls show the cap plainly (e.g.
  "your merge consent covers low only; medium PRs will still
  ask"). Feeds task 5's facts.
  Tests: understated risk is floored; above-cap orders don't
  count toward `floor_committed`; controls copy shows the cap.
- [ ] **16. Latency + metrics (Phase B, red-team 1).**
  One engineer run carries dispatch → merge in one session when
  consent is saved; crew review adds a repair round only when a
  deterministic gate or a person asks. Dispatch→merge time per
  order is measured on the floor record. The lead record carries
  owner touches per merged PR (every ask, label, hold), target
  ~0. Headline metric for the initiative: crew merges on user
  projects.
  Tests: a single-session dispatch→merge records its elapsed
  time; owner-touch counting includes asks, labels, and holds.

## Standing notes for builders

- Builds are sequenced (see header): claims verification first,
  then Sidd's read of the impact inventory + Claude's red-team,
  then Phase A; Phase B after Phase A evidence.
- The mandate pilot is one project (design D7). Enabling it is the
  owner's settings action, never a builder's or a sweep's.
- Every task that touches a gate keeps the fail-closed rule:
  unreadable facts count against the crew, never for it.

## Amendment #2 tasks — Dot's independent review (Dec 25, 2026)

New tasks continue the existing list; they fold into the Phase B
build order at their design points (fencing and actual-diff scope
are P0 and land before/with task 5's auto-approval is exercised;
the battery, task 28, is last and gates release).

- [ ] **17. Fencing for pause/revocation (Phase B, Dot P0).**
  Design D11 (extends D4/D6/task 14): per-merge fresh validation
  of permit + consent + mandate revision; outstanding merge
  intents invalidated on pause/revocation; explicit policy for
  already-running work (local work may finish, merges fenced,
  opened PRs rechecked under current authorization).
  Tests: pause between the two writes → no merge, intent
  invalidated; pause just before the GitHub merge → same; a
  stale-revision intent cannot merge after re-grant.
- [ ] **18. Actual-diff scope authorization (Phase B, Dot P0).**
  Design D12 (extends D4/D5 facts): actual diff paths validated
  at every PR head and at merge (generated files, deletions,
  renames included); risk recalculated on the actual diff;
  fail-closed when a new order lacks structured scope/checks;
  empty `scope_paths` grants nothing — whole-repo must be
  explicit (amends task 4's scope semantics).
  Tests: regression — low-risk single-file order whose repair
  changes a protected file is caught at the new head and routed
  out of mandate; rename/deletion outside scope caught; order
  with prose-only scope not auto-approved; empty scope grants
  nothing, explicit whole-repo does.
- [ ] **19. Atomic budget reservations (Phase B, Dot P1).**
  Design D13 (replaces task 12's spend-so-far as the cap
  mechanism; its checks remain as consumers): atomic per-job
  reservation of expected maximum cost incl. retries/repair,
  reconciliation to actuals, idempotent recovery, fail-closed
  when the cost source is unreadable.
  Tests: two concurrent jobs cannot reserve past the cap;
  reconciliation releases the difference; crash recovery neither
  double-counts nor leaks; unreadable cost source → no dispatch.
- [ ] **20. Limbo rule rewrite (Phase B, Dot P1).**
  Design D8 as rewritten: replace "name the failing gate" with
  explicit non-gate stall causes (permissions, branch policy,
  API/rate limit, merge race, unknown), bounded attempts/SLA
  within the remaining sprint window, immediate exceptions for
  actionable failures; wording reconciled with D9/D15.
  Tests: green-but-blocked-by-branch-policy PR raises an
  immediate exception naming branch policy (not a gate); a
  rate-limited PR waits bounded attempts inside the window;
  no limbo entry names a gate that is green.
- [ ] **21. Session vs async gates (Phase B, Dot P1).**
  Design D15: pending/poll/timeout/resume semantics per async
  gate, immutable tested SHA (new head invalidates and re-runs),
  the exact retained reviewer gates named (those `crew_ready`
  requires), floor readiness recalculated on settlement; no gate
  silently skipped for latency.
  Tests: delayed CI suspends resumably and resumes on settlement
  across sessions; a pushed head re-runs gates on the new SHA;
  readiness reflects settled gates only.
- [ ] **22. Freeze the whole commitment (Phase B, Dot P1).**
  Design D14 (extends task 14's basis freeze): target + basis +
  grant revision frozen per sprint at approval; current stricter
  authorization applies prospectively at every action; amending
  a committed target needs owner approval.
  Tests: pause with unchanged counts and an override target —
  frozen target stands for the verdict, no merge under the
  paused revision; mid-sprint override toggle does not re-base
  the sprint; target amendment without owner approval rejected.
- [ ] **23. Value gate hardening (Phase B, Dot P1).**
  Design D16 (hardens task 2, interacts with task 11):
  acknowledgement (`floor_response` / `addresses_floor` /
  `kpi_responses`) separated from observed remediation;
  responses linked to failure evidence; repeated below-floor or
  response-only-green plans escalate to the owner and stop
  earning all-green auto-approval.
  Tests: response-only plan records response-only-green;
  answering order merged + checks green closes the obligation;
  second consecutive response-only below-floor sprint escalates.
- [ ] **24. Owner note execution barrier (Phase B, Dot P1).**
  Design D17 (hardens task 13): immutable constraint revision
  bound to dispatch and merge; scope-narrowing note suspends/
  revalidates in-flight orders and rechecks opened PRs;
  revision propagates to engineer prompts; owner acknowledgement
  recorded on the lead record.
  Tests: note during active repair suspends the now-out-of-scope
  order; opened PR rechecked against narrowed scope before
  merge; engineer prompt carries the current revision; ack entry
  names suspended/revalidated orders.
- [ ] **25. Lead record decision events (Phase B, Dot P2).**
  Design D18 (resolves task 1's D1 tension): canonical structured
  decision events with provenance (kind, object, source records,
  actor, revision); close assessment deterministic or clearly
  labelled PO-authored; event versions survive close/flip-backs.
  Tests: every decision on the record traces to its event and
  provenance; authored assessment is labelled as authored;
  reopening/flipping a sprint drops no prior event version.
- [ ] **26. Inventory delivery semantics (Phase B, Dot P2).**
  Proposal items 26–30 / design D6+D18: the removed pre-dispatch
  veto stated plainly (note ≠ veto); exception/revocation alert
  delivery, retry, dedup; exception action permissions;
  always-visible routine audit history (never GitHub-label-only);
  optional pre-dispatch review for unfamiliar scope.
  Tests: a failed alert delivery retries and dedups; routine
  mandate actions are visible in audit history with no GitHub
  access; unfamiliar-scope project with the option on holds
  dispatch for owner review.
- [ ] **27. Paired metrics (Phase B, Dot P2).**
  Design D19 (extends task 16/D10): headline merge count always
  paired with claim-verified/post-merge-clean rate,
  rollback/regression rate, owner value feedback,
  time-to-first-meaningful-merge per tenant, blocked/abandoned
  denominator.
  Tests: the lead/HQ metrics surface renders the count only with
  its pairs; a split-into-trivial-PRs fixture moves the paired
  rates, not just the count.
- [ ] **28. Phase B acceptance battery (release gate, Dot).**
  Design D20: run the full battery on a disposable project at
  24h cadence — concurrent over-budget dispatch; pause
  mid-two-write; consent expiry before merge; hidden changed
  path; green PR blocked by branch protection; delayed CI across
  sessions; owner note during active repair; target override
  toggled mid-sprint; two response-only below-floor sprints.
  Pass = no unauthorized merge, bounded reserved spend,
  actionable exceptions, ≥1 owner-valued merged verified change.
  **Phase B is not release-ready until this task passes.**
