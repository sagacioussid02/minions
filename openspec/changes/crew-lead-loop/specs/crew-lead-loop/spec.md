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

### Requirement: Lead memory is derived only, one writer per fact

The lead record SHALL be assembled only from records — the floor
record, the learning rows, `sprint_review` answers, and
post-merge check results. The lead SHALL read it and SHALL NOT
write prose into it. Each fact SHALL have one writer: a fact
owned by the learning rows is written there and read by the lead
record, never written by both.

#### Scenario: Lead reads its memory
- **WHEN** the lead acts on a sprint
- **THEN** every fact it uses traces to a floor record, a learning
  row, a `sprint_review` answer, or a post-merge check result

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

The mandate SHALL inherit the consent's 30-day expiry: when the
consent expires, plan auto-approval stops too, and the owner SHALL
be reminded before expiry. The floor basis SHALL be frozen on the
lead record at approval; a mid-sprint consent lapse SHALL be an
exception entry on the lead record, not a silent re-basing. The
mandate SHALL NOT override the first-draft owner hold
(`pilot_first_draft`): a project's first sprint still waits on
the owner.

#### Scenario: Consent expires under a mandate
- **WHEN** the consent under an enabled mandate reaches its
  30-day expiry
- **THEN** auto-approval stops, merge asks resume, and the owner
  has been reminded before the expiry

#### Scenario: First sprint under a mandate
- **WHEN** a mandate is active and a project's first draft plan is
  held for the owner by the first-draft hold
- **THEN** the plan still waits on the owner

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

An order's effective risk SHALL be the max of its stated risk
and a plan-time floor computed from its recorded files (a
protected path or more than 2 directories means at least medium).
`floor_committed` SHALL count only orders whose effective risk is
at or below the consent risk cap, and the mandate controls SHALL
show the cap plainly. The budget cap SHALL be spend-so-far this
sprint from the cost log, checked at dispatch and at merge;
breaching it SHALL suspend the mandate for the rest of the sprint.
Planning SHALL offer a `kpi_responses` route for off-target KPIs;
the executability gate SHALL reject a KPI tag on an order whose
files cannot affect that KPI; the PE SHALL be able to mark a KPI
not crew-actionable. The lead's inputs SHALL be only the floor
record and the KPI delta, and its outputs only orders, replans,
and floor-waiver proposals; the lead SHALL NOT score value (value
is owner thumbs plus post-merge checks staying green).

#### Scenario: Planner understates risk
- **WHEN** an order states low risk but its recorded files touch
  a protected path or more than 2 directories
- **THEN** its effective risk is at least medium and the mandate
  facts use the effective risk

#### Scenario: Floor committed above the consent cap
- **WHEN** a plan reaches its floor target only with orders above
  the consent risk cap
- **THEN** the plan is not floor-committed for mandate purposes
  and is not auto-approved

#### Scenario: Budget cap breached mid-sprint
- **WHEN** spend-so-far this sprint reaches the mandate cap at a
  dispatch or merge check
- **THEN** the mandate is suspended for the rest of the sprint

#### Scenario: KPI tag the order cannot move
- **WHEN** an order is tagged with a KPI its recorded files cannot
  affect
- **THEN** the executability gate rejects the tag

#### Scenario: Auto-approval is stamped
- **WHEN** a plan is auto-approved under a mandate
- **THEN** its Decision Record is stamped as approved under the
  mandate with the product owner named accountable, and the
  approval is recorded on the lead record

The auto-approval stamp SHALL NOT render in the engineer prompt's
owner's-approval-note slot; that slot SHALL render "(none:
approved under your mandate)" and the stamp SHALL live on the
Decision Record and the lead record.

#### Scenario: Engineer prompt under auto-approval
- **WHEN** an engineer run starts for a mandate-approved plan
- **THEN** the owner's-approval-note slot reads "(none: approved
  under your mandate)" and no stamp text appears there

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

### Requirement: The mandate suspends automatically on a trust failure

The mandate SHALL suspend automatically on any of: a post-merge
check failure, an API-guard or NOT violation, or a thumbs-down
repair. On suspension the project SHALL drop back to owner merges
until the owner re-grants.

#### Scenario: Post-merge check fails under a mandate
- **WHEN** a post-merge check fails on a mandate-covered merge
- **THEN** the mandate is suspended and merges return to the
  owner until re-granted

### Requirement: Every hold on a mandate-covered PR is visible in HQ

Every hold on a mandate-covered pull request — assertion guard,
NOT, parked repair, terminal changes-requested, conflict — SHALL
become a `mandate_exception` or lead-record entry naming the gate.

#### Scenario: Assertion guard holds a covered PR
- **WHEN** the assertion guard holds a mandate-covered PR
- **THEN** a lead-record or `mandate_exception` entry names the
  assertion guard as the holding gate

### Requirement: A green-but-unmerged covered PR re-files its ask

A mandate-covered pull request that is green on all deterministic
gates but unmerged after one sprint day SHALL re-file its merge
ask, and the lead record SHALL name the failing gate.

#### Scenario: Covered PR green for a sprint day
- **WHEN** a covered PR has all deterministic gates green and has
  not merged within one sprint day
- **THEN** its merge ask is re-filed and the lead record names
  the failing gate

### Requirement: Crew-resolved conflicts return to the protocol under a mandate

Under a mandate, a crew-resolved merge conflict SHALL re-run
preflight, the API guard, and the work-order checks on the new
head and return to the merge protocol; only a resolution failing
those SHALL go to the owner. The planner SHALL serialize orders
that touch the same files: dispatch B only after A merges.

#### Scenario: Conflict resolved and rechecked
- **WHEN** the crew resolves a conflict on a mandate-covered PR
  and the new head passes preflight, the API guard, and the
  work-order checks
- **THEN** the PR returns to the protocol and does not go to the
  owner

### Requirement: Deterministic gates are the boundary; committee steps are what relaxes

The deterministic gates — plan-time gates, API-surface guard,
NOT/scope, work-order checks, assertion guard, secret scan, and
CI — SHALL stay in force under a mandate. Only committee steps
(stacked LLM reviewers, per-item owner asks, review→repair hops
across cron cycles) relax. One engineer run SHALL carry an order
from dispatch to merge in a single session when consent is saved,
and dispatch→merge time per order SHALL be measured on the floor
record.

#### Scenario: Dispatch to merge in one session
- **WHEN** consent is saved and an order is dispatched under a
  mandate with all deterministic gates green
- **THEN** the order merges in the same engineer session and its
  dispatch→merge time is recorded on the floor record

### Requirement: Mandate-mode notifications and owner channels

Under a mandate, the routine approval notification SHALL be
suppressed and exception notifications SHALL still go out. HQ
SHALL offer a scope-narrowing note field on auto-approved plans,
binding like the owner's approval note. A throttled planning
skip SHALL surface as a lead-record exception. The lead record
SHALL carry owner touches per merged PR, target ~0; the headline
metric is crew merges on user projects.

#### Scenario: Auto-approval notification under a mandate
- **WHEN** a plan is auto-approved under a mandate
- **THEN** no routine approval notification is sent, and any
  exception on that plan still notifies

#### Scenario: Owner note on an auto-approved plan
- **WHEN** the owner adds a note to an auto-approved plan in HQ
- **THEN** the note binds the sprint, narrowing scope only

#### Scenario: Planning throttled under a mandate
- **WHEN** a mandate project's planning is skipped as throttled
- **THEN** the lead record carries an exception entry for the
  skip
