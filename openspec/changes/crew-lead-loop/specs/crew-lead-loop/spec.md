# Crew lead loop — spec delta

## ADDED Requirements

### Requirement: The product owner is the crew lead for its project

The per-project product owner SHALL be the named owner of each of
its project's sprint outcomes. No new role is introduced; the
manager's rituals and the tech lead's remit are unchanged.

#### Scenario: A sprint closes below floor
- **WHEN** a sprint's floor verdict is `below_floor`
- **THEN** the sprint's lead record names the product owner as the
  owner of that result

### Requirement: A lead record accounts for every sprint

One activity record (event `sprint_lead`) SHALL exist per (project,
sprint), carrying the committed floor and its approver, the latest
floor counts copied from the floor computation (never recomputed),
the product owner's decisions, and a close assessment. Re-running a
sweep with unchanged facts SHALL write nothing twice. HQ SHALL
display the record; it SHALL NOT recompute it.

#### Scenario: A replan is recorded
- **WHEN** a blocked order is replanned under the existing replan
  rules
- **THEN** the lead record's decisions list gains an entry naming
  the original and replacement tasks

#### Scenario: Status matches the floor record
- **WHEN** the floor computation writes new counts for an in-window
  sprint
- **THEN** the lead record's status carries the same counts

#### Scenario: Close assessment
- **WHEN** a sprint closes
- **THEN** the lead record carries the floor verdict, the KPI
  deltas from the close report, and the product owner's one-line
  assessment against the commitment

### Requirement: The next plan must consume the prior sprint's floor result

Planning SHALL receive a close-evidence block for the prior sprint:
floor verdict and counts, KPI deltas, `sprint_review` state, and
the lead close assessment. When the prior sprint closed
`below_floor` unwaived, the plan SHALL answer it — an order
declaring `addresses_floor`, or an explicit PO response
(`floor_response`) rendered in the proposal — or take one
corrective retry and then carry it stamped visibly. A waived
verdict and a first sprint impose no obligation.

#### Scenario: Below-floor prior, no answer
- **WHEN** the prior sprint closed below floor, unwaived, and the
  new plan neither addresses it nor responds to it
- **THEN** the plan is in violation, is retried once, and if still
  unanswered carries the result stamped on it

#### Scenario: Answered by a PO response
- **WHEN** the plan carries a `floor_response` for the prior
  sprint's below-floor result
- **THEN** the plan satisfies the value check for that result

#### Scenario: Waived prior
- **WHEN** the prior sprint's below-floor verdict was waived by the
  owner
- **THEN** the new plan has no floor-consumption obligation for it

### Requirement: The product owner steers an in-window sprint that trends short

On the floor sweep's in-window visits, when a sprint's window is
past midpoint and its basis count is under half its target, the
product owner SHALL append at most one steering order — smaller,
passing the full plan-time gate set, fitting the remaining window
budget — or record a below-floor-trend exception on the lead
record. Blocked orders SHALL keep the existing replan path.
Steering SHALL NOT file an owner question mid-window.

#### Scenario: Trending short at midpoint
- **WHEN** an in-window sprint is past its midpoint with a basis
  count under half its target and a gate-passing smaller order
  exists
- **THEN** the order is appended as a task on the sprint and the
  decision is recorded on the lead record

#### Scenario: No steering order available
- **WHEN** the trigger fires and no candidate order passes the
  plan-time gates
- **THEN** no order is appended and a below-floor-trend exception
  is recorded on the lead record

#### Scenario: Cap reached
- **WHEN** a sprint already has its one steering order and the
  trigger fires again
- **THEN** no further order is appended

### Requirement: A mandate is a standing grant in saved project settings

Saved project settings SHALL carry an optional mandate: `enabled`,
`paused`, `scope_paths`, `budget_cap_usd`, and an optional
`floor_target` override, editable through the existing settings
machinery. A mandate SHALL be active only when enabled, not
paused, and the saved merge consent it relies on reads active with
a crew merge posture. An absent, unreadable, disabled, or paused
mandate SHALL grant nothing.

#### Scenario: Floor-target override applies only while active
- **WHEN** a mandate carrying a `floor_target` override becomes
  inactive
- **THEN** the floor target falls back to the defaults (1 for a
  first sprint, 2 after)

#### Scenario: Consent lapses under an enabled mandate
- **WHEN** a mandate is enabled and its consent expires
- **THEN** the mandate is inactive and merge asks resume

#### Scenario: Settings cannot be read
- **WHEN** a project's settings record cannot be read
- **THEN** no mandate behaviour occurs for that project

### Requirement: The mandate relies on consent and never replaces it

A mandate SHALL NOT extend, renew, pause, or otherwise modify the
consent record. Losing the consent — expiry, pause, or a posture
change to `owner_only` — SHALL deactivate the mandate's merge
coverage at the next check, whatever the mandate's own fields say.

#### Scenario: Owner pauses consent, mandate still enabled
- **WHEN** the consent under an enabled mandate is paused
- **THEN** the mandate grants no merge coverage and merge asks
  resume

### Requirement: Inside an active mandate, a fully-gated plan is auto-approved by the product owner

When a mandate is active, a sprint plan SHALL be auto-approved by
the product owner under the mandate if and only if every plan-time
gate passes green (not stamped), every order is within the
mandate's scope, spend is within the mandate cap and the existing
budget machinery, the plan's orders can reach the floor target,
and no order is high-risk. Otherwise the existing postures
(`owner_approves`, then `within_policy`) SHALL decide exactly as
before this change.

#### Scenario: Feature plan inside the mandate
- **WHEN** a mandate is active and a plan with feature work passes
  every gate, is in scope, within cap, floor-committed, and carries
  no high-risk order
- **THEN** the plan is auto-approved under the mandate

#### Scenario: One gate stamped, not green
- **WHEN** a mandate is active and the plan carries a stamped,
  unconsumed value-check failure
- **THEN** the plan is not auto-approved under the mandate

#### Scenario: High-risk order
- **WHEN** a mandate is active and a plan contains a high-risk
  order
- **THEN** the plan goes to the owner for approval

#### Scenario: No mandate
- **WHEN** a project has no active mandate
- **THEN** plan approval behaves exactly as it did before this
  change

#### Scenario: Auto-approval is stamped
- **WHEN** a plan is auto-approved under a mandate
- **THEN** its Decision Record is stamped as approved under the
  mandate with the product owner named accountable, and the
  approval is recorded on the lead record

### Requirement: In mandate mode the owner sees exceptions only

In mandate mode, merge-ready pull requests covered by the
mandate's live consent SHALL merge through the existing two-write
protocol and SHALL NOT file a `merge_pr` owner question; an open
ask for a pull request that becomes covered SHALL be withdrawn.
When coverage ends, asks SHALL resume for open pull requests. The
`sprint_review` and `floor_waiver` asks SHALL still be filed.
Exceptions SHALL be recorded on the lead record.

#### Scenario: Covered pull request
- **WHEN** a mandate is active, its consent is live, and a covered
  pull request becomes merge-ready
- **THEN** no `merge_pr` question is filed and the merge proceeds
  through the two-write protocol

#### Scenario: Coverage ends with an open pull request
- **WHEN** the consent under an active mandate is paused while a
  covered pull request is still open
- **THEN** a `merge_pr` question is filed for it as before this
  change

#### Scenario: Sprint closes in mandate mode
- **WHEN** a sprint closes in mandate mode
- **THEN** the `sprint_review` ask is filed and, if the sprint
  closed below floor, the `floor_waiver` ask is filed

### Requirement: The mandate_exception question kind is owner-only

An exception that needs an owner decision SHALL file one question
of kind `mandate_exception`. The kind SHALL be owner-only: never
PO-judged and never deadline-defaulted, like `merge_pr` and
`floor_waiver`.

#### Scenario: Exception needs a decision
- **WHEN** an exception arises in mandate mode that the crew
  cannot resolve and the owner must decide
- **THEN** exactly one `mandate_exception` question is filed for
  it, and it is never answered by PO judgment or a deadline
  default

### Requirement: Pausing the mandate suspends it at the next check

Pausing a mandate (or the consent under it) SHALL stop all mandate
behaviour — auto-approvals and merge-ask suppression — at the next
check, and planning and merging SHALL fall back to the project's
underlying postures. Work already auto-approved SHALL NOT be
recalled; it remains on its Decision Record and the lead record.

#### Scenario: Pause mid-sprint
- **WHEN** an owner pauses the mandate while a mandate-approved
  sprint is running
- **THEN** the running sprint is not recalled, and the next plan is
  judged under the project's underlying postures
