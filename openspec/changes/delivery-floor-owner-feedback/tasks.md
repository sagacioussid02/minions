# Tasks: delivery floor + owner feedback

Each task ships as one PR based on `main` and is independently
reviewable. Order is the implementation order (Claude's sequence from
the soul-problem discussion): the timebox first, because the floor has
no meaning until a sprint ends at its window end; then the floor
itself; then the replan that keeps orders alive inside the window;
then the feedback loop; then the steering inputs (KPIs, learning);
cadence last, because the window resolver it feeds lands in task 1.
Autopilot grant (Sidd, Dec 24, 2026, extended to this change Dec 25,
2026): these PRs are created and merged by Muse; every merge is
reported.

- [x] **0. Spec.** This change: proposal, design, spec, tasks. (This PR.)
- [x] **1. Timebox: a sprint ends at its window end.**
  New window resolver (design D1): window start = the decision's
  approval timestamp (fallback `created_at`); window end = start +
  effective cadence, where effective cadence resolves settings →
  manifest → 168 through one function (task 8 later changes what the
  settings step reads; here it reads the manifest only).
  `launch/close.py:is_closable` gains a window parameter (default:
  window ended = today's behaviour): while the window is open, blocked
  does not count as ended, and landed/cancelled/superseded are the only
  ended states; after the window, closable in any state.
  `sprint_audit/close.py:closed_by` returns `window_ended` when the
  window has passed and no earlier reason applies. Callers in
  `scheduled/execute_approved.py` pass the computed window.
  Tests: blocked-inside-window not closable; blocked-after-window
  closable with reason `window_ended`; all-landed closable inside the
  window; legacy callers (no window) unchanged.
- [x] **2. Floor accounting, HQ display, and the waiver ask.**
  New `sprint_audit/floor.py` (design D2): pure computation of
  `crew_ready` / `merged` / `waiting_on_owner` / target / basis /
  verdict over injected readers, reusing `judge_pr` and
  `merge_ask.ready_for_owner`; unknown signals count against
  readiness. Wired into the sprint-audit/close sweep: every closing
  sprint and every in-window sprint the sweep visits gets a
  `sprint_floor` activity record (stable run id per sprint+verdict;
  unchanged verdict writes nothing). Closing below floor files one
  `floor_waiver` Question Record (design D3), excluded from PO
  judgment and deadline defaults alongside `merge_pr`; an owner's
  affirmative answer records verdict `waived` with the reason.
  Web: the project page's sprint section shows the latest floor
  record — "N ready · M merged · K waiting on you", the target and
  basis, and a BELOW FLOOR marker when the verdict is `below_floor`
  (display of the record only; no web-side recomputation).
  Tests: ready requires every signal (CI/review/checks/ask) and fails
  closed on unknown; meaningfulness gate via `judge_pr`; basis flips
  to `merged` when crew merging is on; floor 1 on a first sprint, 2
  after; waiver only from the owner's answer; record idempotence.
  Web tests: the floor line renders from a fixture record.
- [x] **3. Automatic replan of blocked orders.**
  Design D4: when a task transitions to blocked inside its sprint's
  window, a PO replan action produces one smaller replacement item
  that must pass `grounding_violations` (symbol + executability
  included) before it is appended as a task on the same decision;
  original marked `payload["replanned_by"]`, replacement
  `payload["replan_of"]`, caps (1 per order, 2 per sprint) counted on
  the decision payload. A superseded task counts as ended for
  `is_closable` and toward neither floor count. The question sweep
  files no blocked-order "Edit the plan so…" question while a replan
  is available or in flight. Replan failure leaves the task blocked
  and records the failure on it.
  Tests: blocked → gate-passing replacement appended and original
  superseded; gate-failing replacement not appended; caps enforced;
  no owner question filed; replan not attempted after window end.
- [x] **4. The `sprint_review` owner ask at sprint close.**
  Design D5: the close sweep files one Question Record of kind
  `sprint_review` per closed sprint, `filed_snapshot` carrying the
  shipped orders (task id, title, PR ref) — merged orders, plus
  crew-ready ones when the floor basis is `crew_ready`. The kind is
  excluded from PO judgment and deadline defaults. The owner's answer
  is parsed once, where it is recorded, into per-order thumbs keyed by
  task id plus the look-into text, stored on the record.
  Tests: one ask per sprint (idempotent across sweeps); snapshot
  lists exactly the shipped orders; unanswered ask never defaults;
  answer parses into the stored shape.
- [x] **5. Feedback consumption gate + thumbs-down repair orders.**
  Design D6: feedback items for a project = look-into lines from its
  latest answered `sprint_review` + a repair item per thumbs-down on
  a merged order. `PlanItem` gains optional `addresses_feedback`
  (feedback item ids); `StructuredSprintPlan` gains
  `feedback_responses` (item id → PO response). A planning rule in
  `crews/planning.py`, shaped like `audit_violations` and feeding the
  same corrective-retry path, flags every unconsumed item; after the
  retry, unconsumed items are stamped visibly on the plan (the
  `stamp_audit` pattern). The proposal rendering shows the mapping
  and the PO responses.
  Tests: plan consuming every item passes; missing item → violation →
  retry; still missing after retry → stamped, not dropped; a
  thumbs-down repair consumed by an order or a PO response.
- [x] **6. KPI targets steer planning; close report shows the change.**
  Design D7: planning context gains the KPI block (active defs with
  targets, latest `kpi_values` value vs target, off-target marked;
  unmeasured is never off-target). `PlanItem` gains optional `kpi`
  (a KPI key or `"none"`); the planning prompt asks for it. Plan
  rule: ≥1 item naming each off-target KPI, same retry/stamp path.
  The sprint-close report records, per KPI named by a shipped order,
  the value at window start and the latest value.
  Tests: off-target computation incl. direction and unmeasured;
  plan missing an off-target KPI → violation; close report carries
  start/latest for named KPIs only.
- [x] **7. Learning rows at sprint close; the planner reads them.**
  Design D8: the close sweep writes one `AgentLearningRecord` per
  task (`source_type="sprint_close"`, `source_id`=task id; outcome =
  merged / blocked reason code; the sprint_review answer supersedes
  the row with the owner's thumbs when it lands).
  `capture_ritual` no longer captures scrum rituals. Planning context
  includes the project's top `list_relevant` rows, sprint-close rows
  first, matching both the bare project key and the
  `<tenant>:<project>` key.
  Tests: one row per task, idempotent on re-close; scrum ritual
  writes nothing, other rituals still capture; planner context
  includes rows stored under either key.
- [x] **8. Cadence in HQ settings; the window uses it.**
  Design D9: `ProjectSettings` gains `planning_cadence_hours`
  (integer 24–720) with a settings change kind in
  `web/lib/settings-input.ts`, rendered as a control on the project
  page with copy stating it sets the sprint window. Python:
  `minions/settings/derive.py` exposes the setting and the window
  resolver's effective-cadence function (task 1) reads settings →
  manifest → 168.
  Tests: settings validation bounds; save/load round-trip; resolver
  prefers the settings value, falls back to the manifest, then 168.
  Web tests: the control renders and posts the change kind.

## Completion record (Dec 25, 2026, autopilot under Sidd's grant)

- Spec: PR #637. Builds: task 1 #638, task 2 #642, task 3 #645,
  task 4 #647, task 5 #648, task 6 #640, task 7 #643, task 8 #649 —
  all merged. (#639/#641/#644 were superseded unmerged first cuts.)
- Suite: 2976 tests before task 1 → 3083 after task 8,
  0 failures / 0 errors / 59 skipped throughout; web suite 855 → 859,
  0 failures.
- The floor now runs the loop end to end: a sprint ends at its window
  end (cadence from HQ settings → manifest → 168h); the floor counts
  crew_ready vs merged against its target and files an owner-only
  waiver ask below floor; blocked orders are replanned smaller inside
  the window instead of escalating; the sprint_review ask collects the
  owner's thumbs, and the next plan must consume every look-into line
  and thumbs-down repair — or carry it stamped, unconsumed, in the open.
