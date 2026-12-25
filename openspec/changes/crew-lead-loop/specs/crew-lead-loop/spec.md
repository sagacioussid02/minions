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

Saved project settings SHALL carry an optional mandate:
`enabled`, `paused`, `scope_paths`, `budget_cap_usd`, and an
optional `floor_target` override. A mandate is active only
when enabled, not paused, and its saved merge consent reads
active with a crew merge posture. An absent, unreadable,
disabled, or paused mandate SHALL grant nothing. An empty
`scope_paths` SHALL NOT be a whole-repo grant (whole-repo SHALL
be explicit), and a new order without structured scope/checks
SHALL fail closed.

#### Scenario: Floor-target override applies only while active
- **WHEN** a mandate carrying a `floor_target` override becomes
  inactive
- **THEN** the floor target falls back to the defaults (1 for a
  first sprint, 2 after)

#### Scenario: Consent lapses under an enabled mandate
- **WHEN** a mandate is enabled and its consent expires
- **THEN** the mandate is inactive and merge asks resume


#### Scenario: Consent expires under a mandate
- **WHEN** the consent under an enabled mandate reaches its
  30-day expiry
- **THEN** auto-approval stops, merge asks resume, and the owner
  has been reminded before the expiry

#### Scenario: First sprint under a mandate
- **WHEN** a mandate is active and a project's first draft plan is
  held for the owner by the first-draft hold
- **THEN** the plan still waits on the owner

#### Scenario: Empty scope_paths
- **WHEN** a mandate is enabled with an empty `scope_paths` and no
  explicit whole-repo value
- **THEN** the mandate grants no scope coverage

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
show the cap plainly. The budget cap SHALL be enforced by atomic per-job reservations
of expected maximum cost (including retries and repair),
reconciled to actual spend, with idempotent recovery and
fail-closed behaviour when the cost source is unreadable;
spend-so-far checks at dispatch and merge SHALL consume those
reservations, and breaching the cap SHALL suspend the mandate
for the rest of the sprint. Post-hoc suspension alone SHALL NOT
be treated as the cap.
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

### Requirement: A stalled covered PR names a non-gate stall cause

(Rewritten by Dot's review, amendment #2: the earlier "name the
failing gate" rule is withdrawn — a PR green on every gate has no
failing gate.) A covered PR that cannot merge SHALL record a
non-gate stall cause: permissions, branch policy, API/rate limit,
merge race, or `unknown`. Attempts and SLA SHALL be bounded by
the remaining sprint window; actionable causes SHALL raise an
exception immediately.

#### Scenario: Green PR blocked by branch protection
- **WHEN** a covered PR is green on all deterministic gates but
  branch protection blocks its merge
- **THEN** an exception is raised immediately naming branch
  policy as the stall cause, and no entry names a green gate as
  failing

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

### Requirement: Pause and revocation fence outstanding work

Every merge under a mandate SHALL re-validate permit, consent,
and mandate revision fresh at the moment of merge. Pausing or
revoking a mandate SHALL invalidate all outstanding merge
intents under that revision. Already-running work SHALL NOT
merge under a fenced revision, and any pull request it opened
SHALL be rechecked under current authorization.

#### Scenario: Pause between the two writes
- **WHEN** the owner pauses the mandate between the two writes of
  the two-write merge protocol
- **THEN** no merge occurs and the merge intent reads invalidated

#### Scenario: Pause just before the GitHub merge
- **WHEN** the mandate is paused after all checks pass but before
  the GitHub merge call
- **THEN** the merge does not proceed under the paused revision

### Requirement: Authorization is checked against the actual diff

Scope and risk authorization under a mandate SHALL be checked
against the actual diff paths — generated files, deletions, and
renames included — at every pull request head and at merge, with
risk recalculated on the actual diff.

#### Scenario: Repair changes a protected file
- **WHEN** a low-risk single-file order's repair changes a
  protected file
- **THEN** the actual-diff check at the new head recalculates its
  risk and routes it out of mandate coverage

### Requirement: The whole sprint commitment is frozen at approval

At plan approval the floor target, floor basis, and grant
revision SHALL be frozen on the lead record for that sprint;
accountability SHALL be judged against the frozen values. Current
stricter authorization SHALL apply prospectively at every action,
and amending a committed target SHALL require owner approval.

#### Scenario: Pause with unchanged counts and an override target
- **WHEN** a mandate with a floor-target override is paused
  mid-sprint with counts unchanged
- **THEN** the sprint's verdict is judged against the frozen
  target and no merge proceeds under the paused revision

### Requirement: Async gates have pending, timeout, and resume semantics

Each asynchronous gate (CI, secret scan, checks, retained reviewer
gates) SHALL bind to one immutable head SHA; a new head SHALL
invalidate and re-run prior gate results. A run waiting on a gate
SHALL be visibly `pending` on that gate and SHA, SHALL suspend
resumably on timeout, and SHALL resume when the gate settles,
across sessions if needed. Floor readiness SHALL be recalculated
on settlement. Latency SHALL NOT be achieved by silently skipping
a gate.

#### Scenario: Delayed CI across sessions
- **WHEN** CI on a covered PR's head SHA settles only after the
  dispatching session ends
- **THEN** the run resumes on settlement, readiness is
  recalculated, and no gate was skipped or assumed green

### Requirement: The value gate separates acknowledgement from remediation

A `floor_response`, `addresses_floor` tag, or `kpi_responses`
entry SHALL count as acknowledgement only, SHALL link to the
failure evidence it answers, and SHALL NOT close the obligation.
Only observed remediation — the answering order merged with
post-merge checks green — closes it. Repeated below-floor
sprints or repeated response-only-green plans SHALL escalate to
the owner and SHALL NOT keep earning mandate auto-approval.

#### Scenario: Two response-only below-floor sprints
- **WHEN** two consecutive sprints close below floor and each
  following plan answers with a response only
- **THEN** the matter escalates to the owner instead of the plan
  being auto-approved as all-green

### Requirement: An owner note is an execution barrier

An owner note on an auto-approved plan SHALL create an immutable
constraint revision bound to dispatch and merge. A scope-narrowing
note SHALL suspend and revalidate in-flight orders, SHALL cause
opened pull requests to be rechecked against the narrowed scope,
SHALL propagate to engineer prompts, and SHALL be acknowledged
on the lead record naming the orders suspended or revalidated.

#### Scenario: Owner note during active repair
- **WHEN** the owner narrows scope while a repair is running on
  an order the note now excludes
- **THEN** that order is suspended and revalidated, its pull
  request is rechecked, and the acknowledgement is recorded

### Requirement: Lead decisions are structured events with provenance

The lead record's decisions and close assessment SHALL be
canonical structured decision events, each carrying provenance
(kind, object, source records, actor, revision in force). The
close assessment SHALL be deterministic from the records or a
clearly labelled PO-authored statement. Event versions SHALL
survive the close transition and any flip-back.

#### Scenario: Sprint flips back after close
- **WHEN** a closed sprint's record flips back or reopens
- **THEN** every prior decision-event version remains intact

### Requirement: Audit history is always visible; alerts are delivered

Routine mandate actions SHALL remain in an always-visible audit
history; visibility SHALL NOT depend on GitHub labels. Exception
and auto-revocation alerts SHALL have delivery, retry, and
deduplication. Exceptions-only alerting SHALL NOT mean
exceptions-only history. The proposal's impact inventory SHALL
state plainly that mandate auto-approval removes the owner's
pre-dispatch veto opportunity and that the owner note is not
equivalent to it.

#### Scenario: Alert delivery fails
- **WHEN** an exception alert cannot be delivered
- **THEN** delivery is retried, duplicates are suppressed, and
  the action remains visible in the audit history regardless

### Requirement: Metrics are paired

The headline crew-merge count SHALL always be reported paired
with claim-verified / post-merge-clean rate, rollback/regression
rate, owner value feedback, time-to-first-meaningful-merge per
tenant, and the blocked/abandoned denominator.

#### Scenario: Merge count reported
- **WHEN** crew merges on user projects are reported
- **THEN** the paired rates, feedback, and denominator are
  reported with the count

### Requirement: Phase B passes Dot's acceptance battery before release

Phase B SHALL NOT be release-ready until Dot's acceptance
battery (design D20) passes on a disposable project at 24h
cadence. Passing SHALL mean: no unauthorized merge, bounded
reserved spend, actionable exceptions, and at least one
owner-valued merged verified change.

#### Scenario: Battery incomplete
- **WHEN** any battery case has not run or has failed
- **THEN** Phase B is not release-ready, whatever else has merged
