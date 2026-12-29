# Delivery floor + owner feedback — spec delta

## ADDED Requirements

### Requirement: A sprint has a window derived from its approval and the project cadence

A sprint's window SHALL be derived as: start = the timestamp its plan
was approved (the Decision Record's approval/execution timestamp, or
its creation time when none is recorded); end = start + the project's
effective `planning_cadence_hours`. The window SHALL NOT be read from
the `sprints` lifecycle table.

#### Scenario: Window for an approved sprint
- **WHEN** a sprint's plan was approved at time T and the project's
  effective cadence is 168 hours
- **THEN** the sprint's window is [T, T + 168h)

#### Scenario: No approval timestamp recorded
- **WHEN** a decision carries no approval timestamp
- **THEN** the window starts at the decision's creation time

### Requirement: Blocked work does not end a sprint inside its window

While a sprint's window is open, a blocked task SHALL NOT count as
ended: the sprint is closable only when every task has landed (done,
or in review with its PR merged), been cancelled, or been superseded
by a replan. Once the window has ended, the sprint SHALL be closable
in any task state, with close reason `window_ended` when no earlier
reason applies. Callers that supply no window SHALL observe the
pre-change closability behaviour.

#### Scenario: All orders blocked, window open
- **WHEN** every task of a sprint is blocked and the window has not
  ended
- **THEN** the sprint is not closable

#### Scenario: All orders blocked, window ended
- **WHEN** every task of a sprint is blocked and the window has ended
- **THEN** the sprint is closable with close reason `window_ended`

#### Scenario: Everything landed early
- **WHEN** every task has landed or been cancelled before the window
  ends
- **THEN** the sprint is closable inside its window

### Requirement: Floor accounting counts crew_ready and merged separately

One pure function SHALL compute per sprint: `crew_ready`, `merged`,
and `waiting_on_owner` (`crew_ready` − `merged`, never negative). A
PR counts only when `sprint_audit/rules.py:judge_pr` judges it
meaningful. A countable PR is `crew_ready` when it is crew-approved
with CI green on the reviewed head, passes its work-order checks at
PR time, and has had its merge ask delivered — or has merged. Any
readiness signal that cannot be read SHALL count against readiness,
never for it.

#### Scenario: Green, approved, asked, unmerged
- **WHEN** a countable PR is crew-approved, CI-green, checks-passing,
  its merge ask was delivered, and the owner has not merged it
- **THEN** it counts toward `crew_ready` and `waiting_on_owner`, not
  toward `merged`

#### Scenario: A signal cannot be read
- **WHEN** a PR's CI state cannot be determined
- **THEN** the PR does not count toward `crew_ready`

#### Scenario: A trivial PR
- **WHEN** a merged PR is judged not meaningful by `judge_pr`
- **THEN** it counts toward neither `crew_ready` nor `merged`

### Requirement: The floor target and basis

The floor target SHALL be 1 for a project's first sprint and 2 for
every later sprint. The floor SHALL be evaluated against `crew_ready`,
and against `merged` when the project's saved settings permit the crew
to merge. The verdict SHALL be `met` when the basis count reaches the
target, else `below_floor`, else `waived` when a waiver is recorded.

#### Scenario: First sprint of a project
- **WHEN** a project's first sprint closes with 1 crew-ready order
- **THEN** the floor verdict is `met`

#### Scenario: Crew merging turned on
- **WHEN** the project's settings permit crew merging and a sprint
  closes with 2 crew-ready orders but 1 merged
- **THEN** the basis is `merged` and the verdict is `below_floor`

### Requirement: Floor results are recorded once and displayed from the record

Each floor evaluation SHALL be written as one activity record (event
`sprint_floor`) carrying the counts, target, basis and verdict, with a
run id stable per sprint and verdict so an unchanged verdict is not
written twice. HQ SHALL display the latest such record for a sprint —
"N ready · M merged · K waiting on you", target, basis, and a BELOW
FLOOR marker for a `below_floor` verdict — and SHALL NOT recompute
the counts in the web layer.

#### Scenario: Unchanged verdict across sweeps
- **WHEN** the floor sweep runs twice with no change in a sprint's
  counts
- **THEN** exactly one `sprint_floor` record exists for that verdict

### Requirement: A below-floor sprint is waived only by its owner

When a sprint closes `below_floor`, the system SHALL file exactly one
owner question of kind `floor_waiver` stating the counts and asking
the owner to waive with a reason or direct otherwise. The kind SHALL
be excluded from PO judgment and from deadline/default handling. A
waiver SHALL exist only as the owner's affirmative answer to that
question, recorded with the owner's reason, changing the verdict to
`waived`. The PO SHALL NOT be able to grant a waiver.

#### Scenario: Owner waives
- **WHEN** the owner answers the `floor_waiver` question affirmatively
  with a reason
- **THEN** the sprint's floor verdict becomes `waived` and the reason
  is recorded

#### Scenario: Nobody answers
- **WHEN** the `floor_waiver` question is never answered
- **THEN** the verdict remains `below_floor` and no default or judged
  answer is recorded

### Requirement: A blocked order is replanned by the PO, not escalated to the owner

When a task blocks inside its sprint's window, the PO SHALL produce
at most one replacement order passing the plan-time gates. A passing
replacement SHALL be appended as a task on the same decision; the
blocked task is marked superseded by it and counts toward neither
floor count. Replans are capped at one per order and two per sprint.
No owner question SHALL ask the owner to edit the plan for a blocked
order while a replan is available or in flight.

#### Scenario: Blocked order replaced
- **WHEN** an order blocks inside its window and a smaller
  gate-passing replacement exists
- **THEN** the replacement is appended to the sprint, the original is
  marked superseded, and no owner question is filed for the block

#### Scenario: Replan cap reached
- **WHEN** a sprint has already used its two replans and another
  order blocks
- **THEN** the order stays blocked, the cap is recorded, and the
  block surfaces at window end through the floor record and audit

#### Scenario: Block after window end
- **WHEN** an order blocks after its sprint's window has ended
- **THEN** no replan is attempted

### Requirement: The owner is asked for feedback once per closed sprint

At sprint close the system SHALL file one Question Record of kind
`sprint_review` per sprint, its filed snapshot listing the shipped
orders (task id, title, PR reference). The ask SHALL request a
thumbs up/down per order and one "look into next" line. The kind
SHALL be excluded from PO judgment and deadline/default handling.
The owner's answer SHALL be parsed once, where recorded, into
per-order thumbs plus the look-into text.

#### Scenario: Sprint closes with two shipped orders
- **WHEN** a sprint closes having shipped two orders (merged, or
  crew-ready when the floor basis is `crew_ready`)
- **THEN** exactly one `sprint_review` question exists for it,
  listing those two orders

#### Scenario: Owner never answers
- **WHEN** a `sprint_review` question is never answered
- **THEN** no thumbs or look-into items are recorded for the sprint

### Requirement: The next plan must consume the feedback

Feedback items SHALL be every look-into line in a project's latest
answered `sprint_review`, plus one repair item per thumbs-down on a
merged order. A plan SHALL account for each item via an item whose
`addresses_feedback` names it, or a PO response in
`feedback_responses`. An unaccounted item SHALL trigger the
pipeline's one corrective retry; if still unaccounted, it SHALL be
stamped on the plan as not addressed. Thumbs SHALL NOT feed the
floor.

#### Scenario: Look-into becomes an order
- **WHEN** the owner's look-into line asks for X and the next plan
  contains an item with `addresses_feedback` naming that line
- **THEN** the plan passes the consumption rule

#### Scenario: PO declines a look-into line
- **WHEN** the plan carries a `feedback_responses` entry for the line
  explaining why it is not being done
- **THEN** the plan passes the consumption rule and the response is
  visible in the proposal

#### Scenario: Thumbs-down on a merged order
- **WHEN** the owner gives a merged order a thumbs down
- **THEN** the next plan must include a repair order naming it or a
  PO response for it

### Requirement: KPIs with targets steer planning

Planning SHALL receive each active KPI definition carrying a target
with its latest `kpi_values` value, marked off-target when the value
misses the target in the direction the KPI's `good` field defines as
bad; a KPI with no current value SHALL be unmeasured, never
off-target. Each plan item SHALL name the KPI it moves in its `kpi`
field or `"none"`. A plan SHALL include at least one item naming each
off-target KPI, under the corrective-retry rule.

#### Scenario: KPI off target
- **WHEN** `rework_rate` has target 20 (good: down) and its latest
  value is 35
- **THEN** planning sees it as off-target and the plan must include
  an item with `kpi` = `rework_rate` or fail the rule

#### Scenario: KPI unmeasured
- **WHEN** a KPI has a target but no current value
- **THEN** planning sees it as unmeasured and no item is required
  for it

#### Scenario: Close report shows the change per order
- **WHEN** a sprint closes and a shipped order named `rework_rate`
- **THEN** the close report records that KPI's value at window start
  and its latest value

### Requirement: Sprint outcomes are written as learning, and the planner reads them

At sprint close the system SHALL write exactly one learning record
per task through the existing learning store (`source_type`
`sprint_close`, `source_id` the task id), stating the outcome.
Answered `sprint_review` thumbs SHALL supersede the affected
orders' records. Scrum ritual records SHALL NOT be captured as
learning. Planning SHALL include the project's top learning records
in its context, sprint-close first, matching rows under either
project key; new records use the bare project key.

#### Scenario: Sprint closes
- **WHEN** a sprint with three tasks closes
- **THEN** three `sprint_close` learning records exist, one per
  task, and re-running the close writes no duplicates

#### Scenario: Hourly scrum runs
- **WHEN** a scrum ritual record is saved
- **THEN** no learning record is captured from it

#### Scenario: Split keys
- **WHEN** a project's learning rows exist under both `go-tally` and
  `<tenant>:go-tally`
- **THEN** planning's context can include rows from both

### Requirement: The owner can set the planning cadence in HQ settings

`ProjectSettings` SHALL carry `planning_cadence_hours` as an integer
within 24–720, settable through the project settings change machinery
and shown on the project page with copy stating it sets the sprint
window. The effective cadence used for the sprint window SHALL
resolve: the settings value when set, else the manifest's
`planning_cadence_hours`, else 168.

#### Scenario: Owner sets the cadence
- **WHEN** the owner sets `planning_cadence_hours` to 72 in HQ
  settings
- **THEN** sprints planned afterwards have a 72-hour window

#### Scenario: No setting
- **WHEN** no settings value exists and the manifest sets
  `planning_cadence_hours` to 120
- **THEN** the effective cadence is 120
