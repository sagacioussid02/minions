# Design: delivery floor + owner feedback

## Why a floor on `crew_ready`, not on merges

The draft design counted merged PRs toward the floor. That grades the
crew on a click only the owner can make (merge consent is the owner's;
on the tenant test projects the owner account lacks write access to the
repos entirely, so correct PRs sat unmerged for days). It also pays the
crew to route around the owner. So the floor counts what the crew
controls — work brought to ready — and reports merges separately, where
the owner can see their own part of the wait. When the owner turns crew
merging on for a project, the crew controls merges too, and the floor
moves to `merged`. This is Claude's refinement of the draft, adopted.

## D1. The window is derived, not read from the lifecycle table

The `sprints` table (migration 0053) has `window_start`, `window_end`
and `cadence` columns, and a lifecycle writer exists — in shadow; the
table holds 0 rows in production. A floor that reads its window from an
empty table never fires. The window is therefore derived from records
that exist for every sprint:

- `window_start` = the time the sprint's plan was approved (the Decision
  Record's approval/execution timestamp; `created_at` when no approval
  timestamp is recorded).
- `window_end` = `window_start` + the project's effective
  `planning_cadence_hours` (D9).

One resolver computes the window; when the lifecycle writer leaves
shadow and stamps real rows, it stamps this same window and the
resolver can read it back. Nothing in this change writes `sprints`
rows.

`is_closable` (`launch/close.py`) gains the window: it answers "has
this sprint ended?" given whether the window is still open. While the
window is open, `blocked` no longer counts as ended — a blocked order
is work the replan (D4) may still replace — and the sprint is closable
only when every task has landed (done, or in review with its PR
merged), been cancelled, or been superseded by a replan. Once the
window has ended, the sprint is closable whatever state its tasks are
in, and `sprint_audit/close.py` records the close reason
`window_ended` alongside the existing `all_tasks_ended` and
`next_plan_approved`. Callers that cannot compute a window keep today's
behaviour (the parameter defaults to "window ended"), so the launch
close summary and any other reader are unchanged until they pass a
window.

## D2. Floor accounting is one pure function, written as a record

`sprint_audit/floor.py` computes, for one sprint (decision + its tasks):

- A task's PR is **countable** when `judge_pr` (sprint_audit/rules.py)
  judges it meaningful — the audit's existing line minimums and
  lock/generated/whitespace exclusions, reused unchanged.
- A countable PR is **`crew_ready`** when all of: the autonomy verdict
  for its head passes the merge-ask readiness gates
  (`questions/merge_ask.py:ready_for_owner` — CI, reviewers on the same
  SHA, secret scan); the task's work-order checks pass at PR time
  (`crews/work_order_checks.py`); and a `merge_pr` owner question for
  that PR has been delivered — or the PR has merged, which is ready by
  definition. Unknown is never ready: any signal that cannot be read
  counts against readiness, never for it.
- **`merged`** counts countable PRs GitHub reports merged.
- **`waiting_on_owner`** = `crew_ready` − `merged`, floored at 0.
- **Floor target**: 1 when this is the project's first sprint (its
  lowest sprint number with an approved plan), else 2. One function
  resolves the target, so an owner-set override has exactly one place
  to plug in later.
- **Basis**: the floor applies to `crew_ready`, and to `merged` when
  the project's saved settings permit the crew to merge (the same
  consent signal the merge path itself reads).
- **Verdict**: `met` when the basis count ≥ target; `below_floor`
  otherwise; `waived` when a waiver (D3) is recorded.

The computation is pure over injected readers (tasks, PR facts,
questions, settings) so it is unit-testable without GitHub or a
database, and it runs in the sprint-audit/close sweep for every sprint
that closes and every in-window sprint the sweep already visits. Each
run writes one activity record, event `sprint_floor`, carrying the
counts, target, basis and verdict; the record's run id is stable per
sprint and verdict, so an unchanged verdict writes nothing twice. HQ
displays the latest record: the floor line is a
display of a computed record, never a second computation — the
one-source-of-truth lesson from the HQ flip investigation.

## D3. Below floor: the sprint still closes; the owner is asked once

The timebox wins: a sprint below floor at window end closes (the next
sprint must be plannable), with verdict `below_floor` on its floor
record and audit. Closing below floor files exactly one owner question
of kind `floor_waiver`, related to the sprint's decision, whose text
states the counts and asks the owner to waive the floor for this
sprint, with a reason, or to direct what happens instead. Like
`merge_pr`, the kind is excluded from PO judgment and from
deadline/default handling: a waiver is the owner's act or it does not
exist. The waiver is granted only when the owner's own answer to that
question says to waive; the floor sweep then records the verdict
`waived` with the owner's reason on a new floor record. The PO's part
in a waiver is filing the question — the proposal — and nothing more.

## D4. Automatic replan replaces the blocked-order owner question

Trigger: a task transitions to `blocked` while its sprint's window is
still open. The replan is a planning action by the PO: given the
blocked order, its recorded blocked reason, and the project, produce
ONE replacement item that is strictly smaller in scope and passes the
full plan-time gate set (`grounding_violations`, including the symbol
and executability rules from the work-orders change). On success:

- the replacement is appended to the sprint as a new task on the same
  decision, carrying the original's work order narrowed;
- the original is marked superseded — `payload["replanned_by"]` names
  the replacement task; the replacement carries
  `payload["replan_of"]` — and a superseded task counts as ended for
  `is_closable` (D1) without counting toward the floor either way;
- counters on the decision (`payload["replans"]`) enforce the caps:
  at most one replan per order, at most two per sprint.

On failure — no gate-passing smaller order, or a cap already hit — the
task stays blocked, the failure is recorded on the task, and no owner
question is filed: the block surfaces at window end through the floor
record and the sprint audit, which is where the owner reads it. While
a replan is still available, the question sweep files no "Edit the
plan so…" question for a blocked order; that question class is the
failure mode this replaces (four stood open, unanswered, on Dec 24).

## D5. Owner feedback is a Question Record of kind `sprint_review`

At sprint close (the same sweep that audits the sprint), one question
of kind `sprint_review` is filed for the sprint, related to its
decision. Its `filed_snapshot` carries one entry per shipped order —
orders that reached `merged`, or `crew_ready` when the basis is
`crew_ready` — with task id, title and PR reference, so HQ and the
email render the shipped list from the record, and the answer binds to
exactly those orders. The question text is the compact ask: per order
a thumbs up or down, plus one line, "look into next: …". Delivery,
reminders and HQ display are the question machinery's, unchanged; the
compact email format (#625) renders it. Like `merge_pr` and
`floor_waiver`, the kind is never PO-judged and never
deadline-defaulted — a defaulted thumbs-up would be the crew grading
itself.

The owner's answer is stored on the record in the question system's
answer shape: per-order thumbs keyed by task id, and the look-into
text. Parsing the owner's reply into that shape happens once, where
the answer is recorded; consumers read the parsed shape, never the
raw text.

## D6. The next plan must consume the feedback

Feedback items for a project = every look-into line in its latest
answered `sprint_review`, plus a repair item for every thumbs-down on
a merged order (D5). Consumption is a plan rule in `crews/planning.py`
shaped like `sprint_audit/planning.py:audit_violations`, feeding the
same one-corrective-retry-then-stamp path as the audit rule:

- A plan item declares what it addresses with a new optional field,
  `addresses_feedback`, listing feedback item ids (the look-into
  line's id, or the thumbs-downed task's id).
- A plan may instead answer an item without an order: the plan's
  `feedback_responses` map carries an explicit PO response per item
  id ("not doing X because …"), rendered in the proposal where the
  owner reads it.
- Every feedback item must appear in one of the two, or the plan has a
  violation and gets its one corrective retry. After the retry, an
  item still unaddressed is stamped onto the plan, visibly
  ("Not addressed: …"), the same way `stamp_audit` stamps an
  unanswered audit — never silently dropped.
- A thumbs-down repair item is satisfied by an order (the repair) or
  by a PO response the owner can overrule next sprint; it is not
  satisfied by silence.

Thumbs are never an input to the floor computation (D2): the floor
stays objective; thumbs feed this gate and the learning rows (D7).

## D7. KPIs steer through planning, with no new store

`KpiDef` already carries `target` and `set_by`; outcome KPIs already
derive from the owner's targets (`kpis/outcomes.py`). What is missing
is consumption:

- Planning's context gains a KPI block: for each active KPI def with a
  target, the latest `KpiValue` against the target and its direction
  (`good`), marking the KPI off-target when the latest value misses
  the target in the bad direction. A KPI with no current value is
  "unmeasured", never off-target and never zero.
- `PlanItem` gains an optional `kpi` field: the key of the KPI the
  order moves, or `"none"`. The planning prompt asks for it on every
  item.
- Plan rule: at least one item per off-target KPI must name that KPI,
  or the plan has a violation (same retry/stamp path as D6).
- At sprint close, the close report records, for each KPI named by a
  shipped order, the value at sprint start and the latest value — the
  change per order, as recorded facts on the audit record. No new
  store, no new computation engine: `kpi_values` is daily, so start =
  the value on the last day ≤ window start, close = the latest.

## D8. Learning rows are written at sprint close, and the planner reads them

- At sprint close, for each task in the sprint, one
  `AgentLearningRecord` is written through the existing learning store:
  role = the role that owned the order (the task's recorded agent
  role, else `engineer`); kind = the order's category; fact = one
  compact line — "<project> order '<title>' merged (PR #n)" /
  "blocked: <blocked reason code>" / "owner gave <title> a thumbs
  down" when the sprint_review answer is in. `source_type` =
  `sprint_close`, `source_id` = the task id, so the store's
  save-unique dedupe makes a re-run of the close sweep write nothing
  twice. Owner thumbs arrive after close; when a `sprint_review` is
  answered, the affected orders' rows are superseded with the thumbs
  outcome (the store's existing `supersede`).
- `learning/capture.py:capture_ritual` stops capturing scrum rituals:
  the hourly scrum restatement rows are the noise (~1,300 rows, mostly
  restatements). Other rituals keep capturing.
- The planner reads: the planning context block includes the project's
  top learning rows via the store's `list_relevant`, outcome rows
  (`sprint_close`) first — e.g. "orders touching `.github` never ship
  here", "the owner disliked docs-only PRs".
- The project-key split (`go-tally` vs `<tenant>:go-tally`): reads
  match both keys (a row belongs to the project when its project key
  is the bare name or ends with `:<name>` for the sprint's tenant);
  writes use the bare project key, as the sprint-close writer does.
  Historical rows are not migrated.

## D9. Cadence: settings override, manifest fallback, one effective value

`ProjectSettings` (web/lib/settings.ts) gains
`planning_cadence_hours` (integer, 24–720 — the manifest field's own
bounds, with #610's 24h floor), settable through the existing
`/api/settings` change machinery and shown on the project page next to
the other settings. The Python settings derivation
(`minions/settings/derive.py`, which already reads `project_settings`
for the worker) exposes it, and the window resolver (D1) takes the
effective cadence from one function: settings value when set, else
the manifest's `planning_cadence_hours`, else 168. The planning
scheduler's own firing cadence is unchanged (see proposal, out of
scope) — the setting governs the sprint window, which is what the
floor and the close are judged against, and the design says so on the
settings control itself rather than implying more.
