# Crew ships end to end — spec delta

## ADDED Requirements

### Requirement: A consented project's crew PR merges itself when every gate passes

For a project with auto_merge consent on record (design D1), the autonomy merge gates
SHALL run live instead of shadow: when every gate passes — review approved, CI green at
the head SHA, risk at or below the project's threshold, no protected paths, no deferred
gate — the crew SHALL mark the PR ready, merge it, and record the verdict and merge on
the PR's run chain. Without consent, "would_merge" is recorded and a human merges.

#### Scenario: All gates pass on a pilot project
- **WHEN** a crew PR on a consented project is approved, CI-green, low risk and touches no
  protected path
- **THEN** the PR is marked ready, merged by the crew, and the merge is an event on the
  task's run record — with no human merge click

#### Scenario: Daily cap reached
- **WHEN** a consented project has already self-merged its `autonomy_daily_cap` of PRs
  today
- **THEN** a further gate-passing PR is left for the owner with the cap named as the reason

### Requirement: Protected paths always park for a human

A crew PR that touches a protected path — auth, payments, CI configuration, dependencies,
infrastructure, migrations, or secrets — SHALL be left for the owner
(`left_for_owner`, labelled `minions:needs-approval`) even when every other gate passes and
the project has auto_merge consent. This guardrail does not relax under any posture in this
change.

#### Scenario: Gate-passing PR touches CI configuration
- **WHEN** an approved, CI-green, low-risk crew PR on a consented project modifies a file
  under `.github/workflows/`
- **THEN** the PR is not merged by the crew and waits for the owner, with the protected
  path named in the verdict

#### Scenario: Risk above the project threshold
- **WHEN** a crew PR's risk floor is above the project's threshold
- **THEN** the PR is left for the owner with the risk named, consent notwithstanding

### Requirement: Merge posture is per project, stored, and shown to the owner

Posture SHALL be data on the project, not only an environment variable: the manifest's
consent record (consented-at, expiry, paused, frozen + reason, daily cap) decides live vs
shadow per project, and the project's HQ settings surface SHALL show the owner the
posture, the consent expiry, and any freeze. A bad merge SHALL freeze the project's
autonomy (the existing freeze record); only the owner lifts a freeze. The fleet kill
switch (`MINIONS_AUTONOMY=off`) SHALL override every project's posture.

#### Scenario: Owner inspects a project
- **WHEN** the owner opens a pilot project's settings
- **THEN** the page shows whether the crew may merge there, when consent expires, and
  whether autonomy is frozen and why

#### Scenario: A self-merge breaks main
- **WHEN** a crew-merged PR is followed by a failing post-merge check attributed to it
- **THEN** the project's autonomy is frozen with the reason recorded, no further PR
  self-merges there, and the owner is the one who lifts the freeze

### Requirement: Changes-requested re-dispatches a fix on the same PR

When a review requests changes on a crew PR, the system SHALL file a fix decision against
that PR's existing branch — the founder fleet's `pr_followup` pattern, targeted at the same
PR instead of a fresh one. The original decision's existing engineer run SHALL NOT make the
fix terminal: the fix decision is a distinct decision record linked to the PR. At most one
fix run per PR SHALL be active at a time, and the fix run's outcome SHALL be posted back on
the PR.

#### Scenario: Reviewer requests changes
- **WHEN** a reviewer requests changes on a crew PR
- **THEN** a fix decision referencing the PR is filed, an engineer run executes against the
  PR's existing branch, and its outcome is posted on the PR

#### Scenario: A second request while a fix is running
- **WHEN** changes are requested again while a fix run for that PR is still active
- **THEN** no second fix decision is filed; the new review waits for the active fix run

#### Scenario: The ts-tally PR #3 case
- **WHEN** the tenant sweep runs over ts-tally, whose PR #3 carries a changes-requested
  review and whose sprint decision already has its one engineer run
- **THEN** the sweep dispatches the fix decision instead of skipping with "engineer run
  already exists"

### Requirement: The repair loop escalates permanent refusals

In the PR owner sweep, consecutive skips with the *identical* skip reason SHALL count
toward `max_retries_per_pr`, exactly as non-skip attempts do today. At the cap, the sweep
SHALL escalate — an owner question/incident in HQ naming the PR and the repeated reason —
and SHALL stop retrying that PR. A different skip reason, or any non-skip attempt, SHALL
reset the consecutive counter. The counter and the last skip reason SHALL persist on the
PR's engineer run record across sweeps.

#### Scenario: The grounding refusal repeats
- **WHEN** the engineer skips a PR with "every proposed file exceeds the grounding limit"
  on `max_retries_per_pr` consecutive sweeps
- **THEN** the sweep escalates to the owner with that reason and files no further retry

#### Scenario: Reasons differ across sweeps
- **WHEN** a PR is skipped for one reason, then a different reason, then the first again
- **THEN** the consecutive counter never reaches the cap from those skips alone and no
  escalation fires

### Requirement: Every skip names its reason, and blocked shows as blocked

Every engineer-run skip SHALL record a structured reason (a reason code plus the concrete
detail — the blocking question, the task state, the existing run) in the run outcome; a
bare aggregate such as "skipped 3" with no per-item reasons SHALL NOT be a possible sweep
result. HQ SHALL render tasks in a blocked state as **blocked**, with the recorded reason,
on the sprint surface — never folded into a skipped count.

#### Scenario: go-tally's blocked tasks
- **WHEN** the tenant sweep skips go-tally's decision because its tasks are not in a queued
  state
- **THEN** the outcome names the state each task is in (and the question blocking it, when
  one does), and HQ shows those tasks as blocked with that reason

### Requirement: Founder budgets fund at least one work cycle

Each founder project's caps in `minions-org/projects/` SHALL fund at least one full work
cycle (planning + scrum + one engineer execution) under the 80% planning throttle:
`weekly_budget_usd: 3.00` and `monthly_budget_usd: 13.00` in `aaag.yaml`,
`quantumanic.yaml`, `sidspace.yaml`, `sonicrochet.yaml` and `twin.yaml`. This is a config
change in the org repo and lands as its own PR. It changes no project's `auto_merge` value.

#### Scenario: A fresh week on a founder project
- **WHEN** weekly planning runs for a founder project at the start of a week
- **THEN** the 80% throttle does not bind before one full cycle's expected cost fits under
  the weekly cap

### Requirement: Founder decisions execute through the tenant sweep

Founder execution SHALL flow through the minions fleet's tenant sweep over the
`tenant_projects` rows (the org fleet is enqueue-only since the Dec 20 flip): an approved
founder decision SHALL be picked up by that sweep and produce an engineer run. This SHALL
be proven, not assumed (design D7): if founder decisions prove not visible to the tenant
decision store, that gap is a blocking task for this change, named before any founder
project gets a live merge posture.

#### Scenario: The proof run
- **WHEN** an approved founder decision exists and the tenant sweep runs
- **THEN** an engineer run for that decision starts under the founder tenant, or the run
  record names the exact point where the decision was not visible

### Requirement: Acceptance is a closed loop, not merged code

This change is accepted only when the loop closes on the tenant pilot with zero human
merge clicks: one real unit of work travels approval → dispatch → PR → review → self-merge
→ `post_deploy_verify` confirms deployed-and-healthy; and one changes-requested cycle —
ts-tally PR #3, or a fresh equivalent if #3 has been resolved by hand in the meantime —
completes through the re-dispatch requirement above. Both runs SHALL be recorded (run
records and PR links) in the change's close-out.

#### Scenario: The pilot loop closes
- **WHEN** the acceptance run executes on a minionsy project
- **THEN** the unit of work merges with no human merge click and post-deploy verification
  reports the project healthy afterwards

#### Scenario: The changes-requested cycle closes
- **WHEN** the acceptance run drives a changes-requested crew PR through re-dispatch
- **THEN** the fix lands on the same PR, the PR reaches merge (or an explicit owner
  decision recorded on it), and the cycle is visible end to end on the PR
