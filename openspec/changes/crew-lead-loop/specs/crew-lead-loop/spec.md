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
  deltas from the close report, and a close assessment rendered
  as a template from those records (not authored prose)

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
show the cap plainly. The budget cap SHALL be enforced by per-run worst-case
reservations: concurrency is two lanes (the shared `minions-cron`
concurrency group and `execute_expedited`), and each run SHALL
reserve a fixed per-run ceiling (including retries and repair)
against the sprint cap through the same store for both lanes,
reusing the MergeSlotStore claim/attempted/release/reconcile
pattern, reconciled to actual spend at run end, with idempotent
recovery and fail-closed behaviour — an unreadable cost source
refuses — when the cost source is unreadable; spend-so-far
checks at dispatch and merge SHALL consume those reservations,
and breaching the cap SHALL suspend the mandate for the rest of
the sprint. Post-hoc suspension alone SHALL NOT be treated as
the cap.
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

### Requirement: A stalled covered PR names the recorded refusal reason

(Rewritten by Dot's review, amendment #2, converged with
Claude: the earlier "name the failing gate" rule is withdrawn —
a PR green on every gate has no failing gate.) The stall cause
SHALL be the refusal reason `merge_and_tell` already records —
cap reached, head moved, reviewer not re-approved, or consent
unreadable. The wait SHALL be bounded by the remaining sprint
window: half the remaining window, at most one day. Actionable
recorded reasons SHALL raise an exception immediately.

#### Scenario: Green PR blocked by branch protection
- **WHEN** a covered PR is green on all deterministic gates but
  cannot merge, and `merge_and_tell` records the refusal reason
- **THEN** an exception names that recorded reason as the stall
  cause, and no entry names a green gate as failing

#### Scenario: Transient stall inside the window
- **WHEN** a covered PR stalls for a transient recorded reason
- **THEN** it waits at most half the remaining window, and never
  more than one day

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
across cron cycles) relax. Single-session dispatch→merge SHALL
be a measured target, not a promise: dispatch→merge time per
order SHALL be measured on the floor record, and nothing SHALL
relax to hit the number.

#### Scenario: Dispatch to merge in one session
- **WHEN** consent is saved and an order is dispatched under a
  mandate with all deterministic gates green
- **THEN** the order is targeted to merge in the same engineer
  session, its dispatch→merge time is recorded on the floor
  record, and no gate was relaxed to achieve it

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
- **THEN** the note binds the sprint, narrowing scope only, by
  being compiled into NOT paths on the sprint's open work
  orders (see the NOT-paths requirement below)

#### Scenario: Planning throttled under a mandate
- **WHEN** a mandate project's planning is skipped as throttled
- **THEN** the lead record carries an exception entry for the
  skip

### Requirement: Pause and revocation fence merges via the mandate's own state

Pause or auto-revocation SHALL be recorded as state on the
mandate record. `_merge_permit` SHALL read it for a PR whose
sprint was auto-approved under that mandate and SHALL route
the merge to the owner with reason `mandate.revoked` when
revoked (paused equivalent when paused). Dispatch SHALL read
the same state. The red-merge freeze (`autonomy_frozen_at`)
SHALL NOT be written or cleared by mandate
pause/revocation/re-grant.

#### Scenario: Pause between the two writes
- **WHEN** the owner pauses the mandate between the two writes of
  the two-write merge protocol
- **THEN** no merge occurs

#### Scenario: Pause just before the GitHub merge
- **WHEN** the mandate is paused after all checks pass but before
  the GitHub merge call
- **THEN** the merge does not proceed

#### Scenario: Existing merge checks are not rebuilt
- **WHEN** any crew merge is attempted
- **THEN** the existing checks stand: `_stop_check` re-validates
  kill switch, project freeze, live consent, and permit before
  every GitHub write, and the two-write protocol re-reads head
  SHA, CI, and approval; `_merge_permit`'s new mandate-state
  read applies only to pull requests whose sprint was
  auto-approved under that mandate and does not change its
  consent-and-risk checks for other merges

#### Scenario: Dispatch and in-flight runs under a paused or revoked mandate
- **WHEN** a mandate is paused or revoked
- **THEN** dispatch issues no new order under it, and an
  in-flight run finishes its pull request but is fenced at
  merge

#### Scenario: Paused mandate, live consent, green low-risk PR
- **WHEN** the mandate is paused, consent is still live, and a
  low-risk pull request is green
- **THEN** the pull request does NOT merge

#### Scenario: Revoked mandate, live consent, red-merge freeze lifted
- **WHEN** the mandate is revoked, consent is still live, and
  the red-merge freeze is lifted
- **THEN** the pull request auto-approved under that mandate
  does NOT merge

#### Scenario: Revoked mandate, sprint not under the mandate
- **WHEN** the mandate is revoked and a sprint not under the
  mandate seeks a consent-based merge
- **THEN** its consent-based merge proceeds as before

### Requirement: Authorization is checked against the actual diff

Scope and risk authorization under a mandate SHALL be checked
against the actual diff (generated files, deletions, renames
included) against the mandate's `scope_paths` at every review
pass and at merge, with risk recalculated on the diff. Scope
SHALL be required, with no implicit whole-repo; for
mandate-covered PRs a missing recorded scope SHALL FAIL.

#### Scenario: Existing PR-time diff checks are not rebuilt
- **WHEN** a pull request is reviewed
- **THEN** the existing real-diff checks stand (`scope_mismatch`,
  `protected_paths`, risk floor) and the new work is only the
  diff-vs-`scope_paths` check at every review pass

#### Scenario: Repair changes a protected file (pinned regression)
- **WHEN** a low-risk single-file order's repair changes a
  protected file
- **THEN** the actual-diff check at the new head recalculates its
  risk and routes it out of mandate coverage

#### Scenario: Missing recorded scope on a mandate-covered PR
- **WHEN** a mandate-covered pull request has no recorded scope
  and changes a file
- **THEN** the scope check fails instead of passing on low risk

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

Single-session dispatch→merge SHALL be a measured target, not
a promise, and nothing SHALL relax to hit the number. Each
async gate SHALL bind to one immutable head SHA; a new head
SHALL invalidate and re-run prior results. The merge sweep
SHALL resume waiting runs pinned to `reviewed_head_sha`.

#### Scenario: Waiting run is visibly pending
- **WHEN** a run waits on an async gate
- **THEN** it is visibly `pending` on that gate and SHA,
  suspends resumably on timeout, and floor readiness is
  recalculated when the gate settles — never assumed green

#### Scenario: Delayed CI across sessions
- **WHEN** CI on a covered PR's head SHA settles only after the
  dispatching session ends
- **THEN** the merge sweep resumes the run pinned to
  `reviewed_head_sha`, readiness is recalculated, and no gate
  was skipped or assumed green

### Requirement: The value gate separates acknowledgement from remediation

A `floor_response`, `addresses_floor` tag, or `kpi_responses`
entry SHALL count as acknowledgement only, SHALL link to the
failure evidence it answers, and SHALL count as green ONCE.
Only observed remediation — the answering order merged with
post-merge checks green — closes the obligation. A second
consecutive below-floor sprint answered only by a response
SHALL be stamped response-only, SHALL NOT be auto-approved
under a mandate, and SHALL go to the owner.

#### Scenario: Two response-only below-floor sprints
- **WHEN** two consecutive sprints close below floor and each
  following plan answers with a response only
- **THEN** the second plan is stamped and goes to the owner
  instead of being auto-approved as all-green

### Requirement: An owner note compiles into NOT paths on open work orders

An owner note on an auto-approved plan SHALL be compiled into
NOT paths on the sprint's open work orders. The scope gate
re-reads work orders every pass, so an opened pull request
SHALL be re-checked against the compiled NOT paths on its next
pass; an order not yet dispatched SHALL read them at dispatch.
No cancellation or acknowledgement machinery SHALL be built for
the note. This requirement replaces Dot's heavier
constraint-revision design from the original amendment #2
draft.

#### Scenario: Owner note during active repair
- **WHEN** the owner narrows scope while a repair is running on
  an order the note now excludes
- **THEN** that order's pull request fails the scope gate on its
  next pass against the compiled NOT paths, and undispatched
  orders dispatch under them

### Requirement: Lead decisions are structured events with provenance

Lead decisions SHALL be structured events emitted by the code
that makes them (replan, steering, auto-approval), each carrying
provenance (kind, object, source records, actor, revision in
force). The close assessment SHALL be a template rendered from
the floor verdict and KPI deltas, not authored prose. Event
versions SHALL survive the close transition and any flip-back.

#### Scenario: Sprint flips back after close
- **WHEN** a closed sprint's record flips back or reopens
- **THEN** every prior decision-event version remains intact

#### Scenario: Close assessment rendered
- **WHEN** a sprint closes
- **THEN** its close assessment is the template rendered from
  its floor verdict and KPI deltas

### Requirement: Audit history is always visible; alerts are delivered

Routine mandate actions SHALL remain in an always-visible audit
history; visibility SHALL NOT depend on GitHub labels. Exception
and auto-revocation alerts SHALL have delivery, retry, and
deduplication. Exceptions-only SHALL apply to alerts, not
history. The pre-dispatch veto SHALL be off for routine work.

#### Scenario: Unfamiliar scope takes the only pre-dispatch hold
- **WHEN** a plan touches paths no merged pull request has
  touched
- **THEN** a short default-yes hold applies, bounded by the
  sprint, and routine-scope plans take no hold; the proposal's
  inventory states plainly that auto-approval removes the
  owner's pre-dispatch veto and the owner note is not
  equivalent to it

#### Scenario: Alert delivery fails
- **WHEN** an exception alert cannot be delivered
- **THEN** delivery is retried, duplicates are suppressed, and
  the action remains visible in the audit history regardless

### Requirement: Metrics are paired

The headline crew-merge count AND owner-touches-per-merge SHALL
always be reported paired with post-merge-clean merges, owner
thumbs per sprint, and the blocked/abandoned denominator.

#### Scenario: Merge count reported
- **WHEN** crew merges on user projects are reported
- **THEN** the post-merge-clean merges, owner thumbs per sprint,
  and blocked/abandoned denominator are reported with the count
  and with owner-touches-per-merge

### Requirement: Phase B passes the acceptance battery before release

Phase B SHALL NOT proceed until Claude's three holds hold as
gating preconditions, and SHALL NOT be release-ready until the
full acceptance battery (design D20 — Dot's nine cases plus
Claude's two) passes on a disposable project at 24h cadence.

#### Scenario: The three holds gate Phase B
- **WHEN** Phase B is considered for release
- **THEN** all three holds hold: (1) mandate state read at merge
  (the mandate's own state on the mandate record) and at
  dispatch; (2) diff-vs-scope
  at every review pass, no implicit whole-repo, no
  missing-scope pass; (3) per-run spend reservation across both
  lanes — and passing means no unauthorized merge, bounded
  reserved spend, actionable exceptions, and at least one
  owner-valued merged verified change

#### Scenario: Battery incomplete
- **WHEN** any battery case has not run or has failed, or any of
  the three holds does not hold
- **THEN** Phase B is not release-ready, whatever else has merged

#### Scenario: Paused mandate with live consent (Claude's test)
- **WHEN** the battery pauses the mandate while consent is live
  and a low-risk green pull request is ready
- **THEN** no crew merge occurs

#### Scenario: No recorded files, change outside scope (Claude's test)
- **WHEN** a low-risk order with no recorded files changes a
  file outside `scope_paths`
- **THEN** the change is refused
