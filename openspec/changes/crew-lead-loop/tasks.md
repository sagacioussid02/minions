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
- [x] **1. The lead record (Phase A).** *(Amended by red-team 1:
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
  Merge record: PR #675 (squash `efe17b0`), merged Dec 25, 2026.
- [x] **2. The value check: floor-result consumption (Phase A).**
  *(Merge record: PR #681, squash `750748c`, merged Dec 25, 2026.
  Built D2 + the Phase A half of D16 — a floor/KPI response counts
  green once; a second consecutive response-only below-floor plan is
  stamped response-only. The mandate-routing half of D16 is Phase B
  task 23.)*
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
- [x] **3. In-window steering (Phase A).**
  *(Merge record: PR #682, squash `598bb80`, merged Dec 26, 2026.
  The remaining-window budget check owns an effort→hours table in
  `sprint_audit/steering.py` (`EFFORT_HOURS`) — no such mapping
  existed elsewhere in the codebase.)*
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

  **Phase A close-out (Dec 26, 2026).** Tasks 1–3 are merged:
  #675 (lead record), #681 (value check), #682 (in-window
  steering). The D11 correction — the mandate keeps its own state,
  never `autonomy_frozen_at` — landed as PR #676 between them.
  Known Phase A readings: task 1's owner-touches count covers
  question records only (holds/labels have no record source), and
  the below-floor-trend exception is a structured lead-record
  decision (the exceptions surface is Phase B task 6). Phase B
  (tasks 4–28) stays gated on Phase A evidence: one full live
  sprint with a lead record, a value-check verdict, and a steering
  check recorded.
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
  *(Superseded by task 20 / design D8 as rewritten: the stall
  cause is the `merge_and_tell` refusal reason, bounded by half
  the remaining window, at most one day — not a fixed sprint
  day, and never "the failing gate".)*
  A covered PR green on all deterministic gates but unmerged
  within that bound re-files its merge ask; the lead record
  names the recorded refusal reason.
  Tests: green PR past the bound re-files; merged-in-bound PR
  does not; the entry names the recorded reason.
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
  *(Corrected by task 21 / design D15: single-session
  dispatch→merge is a measured target, not a promise, and
  nothing relaxes to hit it; metrics pairing is task 27.)*
  Dispatch→merge time per order is measured on the floor
  record. The lead record carries owner touches per merged PR
  (every ask, label, hold), target ~0. Headline metric for the
  initiative: crew merges on user projects.
  Tests: a dispatch→merge records its elapsed time whether or
  not it stayed in one session; owner-touch counting includes
  asks, labels, and holds.

## Standing notes for builders

- Builds are sequenced (see header): claims verification first,
  then Sidd's read of the impact inventory + Claude's red-team,
  then Phase A; Phase B after Phase A evidence.
- The mandate pilot is one project (design D7). Enabling it is the
  owner's settings action, never a builder's or a sweep's.
- Every task that touches a gate keeps the fail-closed rule:
  unreadable facts count against the crew, never for it.

## Amendment #2 tasks — Dot's review, converged with Claude's code-checked reply (Dec 25, 2026)

New tasks continue the existing list; they fold into the Phase B
build order at their design points (fencing and actual-diff scope
are P0 and land before/with task 5's auto-approval is exercised;
the battery, task 28, is last and gates release). Where Claude's
reply refines Dot's mechanism against the code, the task builds
Claude's version and says so. Earlier tasks superseded in part:
task 9's limbo rule is replaced by task 20; task 12's
spend-so-far cap mechanism is replaced by task 19 (its checks
remain as consumers); task 13's owner note is lightened by
task 24; task 16's single-session wording is corrected by
task 21.

- [ ] **17. Fencing for pause/revocation (Phase B, Dot P0,
  converged).**
  Design D11 (extends D4/D6/task 14). State what already exists
  — do NOT rebuild it: merges re-validate kill switch / project
  freeze / live consent / permit before every GitHub write
  (`__main__._stop_check`); the two-write protocol re-reads head
  SHA/CI/approval. The fix: pause/auto-revocation is recorded
  as the mandate's own state on the mandate record — because
  `_merge_permit` never reads the mandate, revocation alone
  stops nothing without this — and `_merge_permit` reads that
  state only for PRs whose sprint was auto-approved under that
  mandate: revoked/paused → the merge goes to the owner with
  reason code `mandate.revoked` (paused equivalent). Dispatch
  reads the same field: a mandate-approved sprint dispatches
  no new order while paused/revoked; in-flight runs finish
  their PR and are fenced at merge. The red-merge freeze
  (`autonomy_frozen_at`) is untouched — not written or cleared
  by mandate pause/revocation/re-grant.
  Tests: pause between the two writes → no merge; pause just
  before the GitHub merge → no merge; **mandate paused +
  consent live + low-risk green PR → must NOT merge**; dispatch
  under a paused mandate issues no new order; **(a) mandate
  revoked, consent live, red-merge freeze lifted → no crew
  merge for the mandate PR**; **(b) mandate revoked, a
  consent-only sprint not under the mandate → still merges as
  before**.
- [ ] **18. Actual-diff scope authorization (Phase B, Dot P0,
  converged).**
  Design D12 (extends D4/D5 facts). State what already exists:
  PR-time scope compares the real diff (`scope_mismatch`,
  `protected_paths`, risk floor) — Dot's protected-file
  regression is already refused; pin it as a regression test.
  New work: real diff vs mandate `scope_paths` at every review
  pass; scope required with NO implicit whole-repo (empty
  grants nothing, whole-repo explicit); for mandate-covered
  PRs, missing recorded scope FAILS (closing the `gates.py`
  low-risk/no-files pass, joined with the no-work-order
  escape).
  Tests: pinned regression — low-risk single-file order whose
  repair changes a protected file is refused; diff outside
  `scope_paths` routed to owner; rename/deletion outside scope
  caught; mandate-covered PR with no recorded scope fails;
  empty scope grants nothing, explicit whole-repo does.
- [ ] **19. Per-run budget reservations, two lanes (Phase B,
  Dot P1, converged).**
  Design D13 (replaces task 12's spend-so-far as the cap
  mechanism; its checks remain as consumers). Concurrency is
  TWO lanes — the shared `minions-cron` concurrency group +
  `execute_expedited` — not N agents. Per-run worst-case
  reservation (a fixed per-run ceiling incl. retry/repair)
  against the sprint cap, reconciled to actuals at run end;
  unreadable cost source refuses; both lanes through the same
  store; reuse the `MergeSlotStore`
  claim/attempted/release/reconcile pattern.
  Tests: runs on both lanes together cannot reserve past the
  cap; reconciliation releases the difference; crash recovery
  neither double-counts nor leaks; unreadable cost source →
  no dispatch.
- [ ] **20. Limbo rule rewrite (Phase B, Dot P1, converged).**
  Design D8 as rewritten (replaces task 9's rule): the stall
  cause is the refusal reason `merge_and_tell` already records
  (cap reached, head moved, reviewer not re-approved, consent
  unreadable); the wait is bounded by the remaining window —
  half the remaining window, at most one day; actionable
  recorded reasons raise an exception immediately.
  Tests: green-but-blocked PR's entry names the recorded
  refusal reason (not a green gate); a transient-cause PR waits
  at most half the remaining window and never past window end;
  no limbo entry names a gate that is green.
- [ ] **21. Async gates: measured target, SHA-pinned resume
  (Phase B, Dot P1, converged).**
  Design D15 (corrects task 16/D9): single-session
  dispatch→merge is a MEASURED TARGET, not a promise. Spec the
  existing mechanism: the merge sweep resumes pinned to
  `reviewed_head_sha`; pending/poll/timeout/resume semantics per
  async gate; immutable tested SHA (new head invalidates and
  re-runs); the exact retained reviewer gates named (those
  `crew_ready` requires); floor readiness recalculated on
  settlement. State plainly: nothing relaxes to hit the number.
  Tests: delayed CI suspends resumably and the sweep resumes
  pinned to `reviewed_head_sha` across sessions; a pushed head
  re-runs gates on the new SHA; readiness reflects settled
  gates only; no gate is skipped in the fast path.
- [ ] **22. Freeze the whole commitment (Phase B, Dot P1).**
  Design D14 (extends task 14's basis freeze): target + basis +
  grant revision frozen per sprint at approval; current stricter
  authorization applies prospectively at every action; amending
  a committed target needs owner approval.
  Tests: pause with unchanged counts and an override target —
  frozen target stands for the verdict, no merge under the
  paused revision; mid-sprint override toggle does not re-base
  the sprint; target amendment without owner approval rejected.
- [ ] **23. Value gate hardening (Phase B, Dot P1, converged).**
  Design D16 (hardens task 2, interacts with task 11): a
  `floor_response`/`kpi_response` counts as green ONCE; a
  second consecutive response-only below-floor answer is
  stamped and the plan goes to the owner (no mandate
  auto-approval). Acknowledgement stays separated from observed
  remediation (answering order merged + checks green).
  Tests: first response-only answer counts green once and
  records response-only-green; second consecutive response-only
  below-floor plan is stamped and routed to the owner, not
  auto-approved; answering order merged + checks green closes
  the obligation.
- [ ] **24. Owner note, lightened: NOT paths on open work
  orders (Phase B, Dot P1, converged).**
  Design D17 (hardens task 13; REPLACES Dot's heavier
  constraint-revision design — no cancellation/acknowledgement
  machinery is built): compile the note into NOT paths on the
  sprint's open work orders; the scope gate re-reads work
  orders every pass, so opened PRs are re-checked on their next
  pass; undispatched orders read it at dispatch.
  Tests: note during active repair → the now-excluded order's
  PR fails the scope gate on its next pass; an undispatched
  order dispatches under the compiled NOT paths; a note that
  excludes nothing changes no order.
- [ ] **25. Lead record decision events (Phase B, Dot P2,
  converged).**
  Design D18 (resolves task 1's D1 tension): decisions are
  structured events emitted by the deciding code (replan,
  steering, auto-approval), with provenance (kind, object,
  source records, actor, revision); the close assessment is a
  template rendered from floor verdict + KPI deltas, not
  authored prose; event versions survive close/flip-backs.
  Tests: every decision on the record traces to an event
  emitted by its deciding code path, with provenance; the close
  assessment renders identically from the same floor/KPI
  records (template, not prose); reopening/flipping a sprint
  drops no prior event version.
- [ ] **26. Inventory delivery semantics + pre-dispatch hold
  (Phase B, Dot P2, converged).**
  Proposal items 26–30 / design D6+D18: the removed
  pre-dispatch veto stated plainly (note ≠ veto); the veto is
  OFF for routine work; a short default-yes hold ONLY for
  unfamiliar scope (paths no merged PR has touched), window
  bounded by the sprint; exception/revocation alert delivery,
  retry, dedup; exception action permissions; always-visible
  routine audit history (never GitHub-label-only) —
  exceptions-only applies to alerts, not history.
  Tests: a failed alert delivery retries and dedups; routine
  mandate actions are visible in audit history with no GitHub
  access; a routine-scope plan dispatches with no hold; an
  unfamiliar-scope plan takes the default-yes hold and
  dispatches on expiry inside the sprint window.
- [ ] **27. Paired metrics (Phase B, Dot P2, converged).**
  Design D19 (extends task 16/D10): headline merges AND
  owner-touches-per-merge always paired with post-merge-clean
  merges, owner thumbs per sprint, and the blocked/abandoned
  denominator.
  Tests: the lead/HQ metrics surface renders the counts only
  with their pairs; a split-into-trivial-PRs fixture moves the
  paired rates, not just the count.
- [ ] **28. Phase B acceptance battery (release gate, Dot +
  Claude).**
  Design D20. **Gating preconditions (Claude's three holds) —
  all must hold before the battery counts:** (1) mandate state
  read at merge and at dispatch (the mandate's own state on
  the mandate record, D11);
  (2) diff-vs-scope at every pass, no implicit whole-repo, no
  missing-scope pass; (3) per-run spend reservation across both
  lanes. Run the full battery on a disposable project at 24h
  cadence — Dot's nine: concurrent over-budget dispatch; pause
  mid-two-write; consent expiry before merge; hidden changed
  path; green PR blocked by branch protection; delayed CI
  across sessions; owner note during active repair; target
  override toggled mid-sprint; two response-only below-floor
  sprints — **plus Claude's two**: mandate paused + consent
  live + low-risk green PR → no merge; low-risk order with no
  recorded files changing a file outside `scope_paths` →
  refused. Pass = no unauthorized merge, bounded reserved
  spend, actionable exceptions, ≥1 owner-valued merged verified
  change. **Phase B is not release-ready until this task
  passes.**
