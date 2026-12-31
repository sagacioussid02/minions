# Crew ships end to end — spec delta

## ADDED Requirements

### Requirement: Consent comes from the saved project settings and fails closed

Consent for live actions SHALL come from the project's saved settings, never from a
manifest stamp. A project SHALL be eligible only when a readable saved record
carries present, unexpired, unpaused consent, AND the project is the pilot
allowlist's one entry (`MINIONS_PILOT_ALLOWLIST`). Any other consent state (unreadable store, missing,
expired, paused, revoked) SHALL count as not consented for every live action, with the
state read — or the read failure — recorded on the run record.

#### Scenario: Owner opts the pilot project in
- **WHEN** the owner saves an explicit consent record in the disposable pilot project's
  settings, unexpired and unpaused, and the fleet switch allows live posture
- **THEN** that one project is eligible for live actions, and no other project is

#### Scenario: Settings store unreadable
- **WHEN** a live action is considered for a project whose saved settings cannot be read
- **THEN** no live action is taken, the project is treated as shadow, and the read failure
  is recorded on the run record

#### Scenario: Consent without the allowlist is not enough
- **WHEN** a project carries live consent in its saved settings but is not the pilot
  allowlist's one entry
- **THEN** the project remains shadow: verdicts are computed, no live action is taken

#### Scenario: Derived consent alone is not an opt-in
- **WHEN** a project has no saved settings record, so consent would derive from the
  manifest alone
- **THEN** shadow verdicts may be computed, but no live action is enabled

#### Scenario: Consent revoked mid-pilot
- **WHEN** the owner pauses or revokes consent in a project's saved settings
- **THEN** live merging stops from the next evaluation, while shadow verdicts continue

#### Scenario: Revocation lands between the two writes
- **WHEN** consent is revoked (or the kill switch set, or autonomy frozen) after a PR is
  marked ready but before the merge write
- **THEN** the stop state is re-read before the merge write and the merge does not
  happen; the PR is left ready for the owner with the stop named

#### Scenario: The same consent governs conflict handling
- **WHEN** consent is paused or revoked for a project
- **THEN** live conflict resolution for that project stops too, because it consumes the
  same consent function as the merge path

### Requirement: Pause and kill are proven against every merge path

Before any project goes live, every code path that can merge a PR SHALL be enumerated (a
merge-path census covering at least the autonomy act path, conflict-resolution merges,
and the dossier-PR merge path), and for each path it SHALL be proven — by test, in
isolation, before the pilot enables — that paused or revoked consent and the fleet kill
switch (`MINIONS_AUTONOMY=off`) each stop merges on that path. A merge path that cannot
be stopped by both SHALL block the pilot until it can.

#### Scenario: Kill switch during the pilot
- **WHEN** `MINIONS_AUTONOMY=off` is set while the pilot project is live
- **THEN** no merge path merges any PR, on any project, from the next evaluation

#### Scenario: Census finds an unstoppable path
- **WHEN** the merge-path census finds a merge caller that consent pause and the kill
  switch do not gate
- **THEN** the pilot does not enable live merge until that path is gated or removed

#### Scenario: The review-loop merge path is named and decided
- **WHEN** the census reaches the review-loop merge (`scheduled/pr_review_loop.py`,
  merging today under `allow_merge` and the settings permit, with no `MINIONS_AUTONOMY`
  gate and no `sha=` pin)
- **THEN** the census records the decision for that path: it is put behind the fleet
  kill switch and the reviewed-SHA pin, re-reading consent and freeze like every other
  crew path — or it does not merge at all; the pilot does not enable while it merges
  outside the kill switch

#### Scenario: Owner-approved dossier merges gate differently
- **WHEN** the census reaches the dossier merge path (an owner-approved ask, already
  SHA-pinned and freeze-checked)
- **THEN** it is classified owner-approved: gated by the kill switch and the freeze,
  NOT by crew consent — and its stop-proof covers exactly those two

#### Scenario: Pre-flip posture census shows one live project
- **WHEN** the pre-flip census lists every project's effective posture (saved or
  derived), founder projects included
- **THEN** exactly one project — the pilot — reads as live under the new rules; any
  other project reading as live (for example a founder manifest deriving active consent)
  blocks enablement until explained and closed

### Requirement: A consented project's crew PR merges itself through the two-write protocol

For an eligible project, the merge gates SHALL run live instead of shadow: when every
gate passes — review approved, CI green at the head SHA, risk at or below the project's
threshold, no protected paths, no deferred gate — the crew SHALL merge the PR by design
D2's two-write protocol (reserve the daily slot, mark ready, recheck, merge pinned to the
reviewed SHA) and record the verdict, transitions, and merge on the run chain. Without
eligibility, only "would_merge" is recorded.

#### Scenario: All gates pass on the pilot project
- **WHEN** a crew PR on the consented pilot project is approved, CI-green, low risk and
  touches no protected path
- **THEN** a slot is reserved, the PR is marked ready, the recheck passes, the PR is
  merged by the crew pinned to the reviewed SHA, and the merge is an event on the task's
  run record — with no human merge click

#### Scenario: Marking ready triggers a new required check
- **WHEN** the ready transition starts a required check that was not in the original gate
  evaluation, and that check has not passed at the recheck
- **THEN** the merge aborts, the reserved slot is released, and the PR is left for the
  owner with the pending check named

#### Scenario: Head moved before the merge
- **WHEN** the PR's head SHA at the recheck is no longer the reviewed SHA
- **THEN** the merge aborts, the reservation is released, and the PR is left for the owner
  with the moved head named

#### Scenario: Crash between the ready write and the merge
- **WHEN** the worker stops after marking a PR ready but before merging
- **THEN** recovery resumes at the recheck under a live reservation or releases the
  reservation and leaves the PR ready for the owner — the PR is never double-merged and
  never wedged

#### Scenario: Merge response is lost
- **WHEN** the merge call's response is lost but GitHub shows the PR merged
- **THEN** the merged outcome is adopted from GitHub's state, the reservation stays
  consumed, and the run chain records the adopted outcome

#### Scenario: First read after a lost response still shows the PR open
- **WHEN** a merge attempt was persisted before the request was sent, its response is
  lost, the first GitHub read still shows the PR open, and a later read shows it merged
- **THEN** the merged outcome is adopted and the reserved slot stays charged from the
  attempt until that proof — no contender acquires it in between — and the open first
  read is not treated as proof the merge failed

#### Scenario: Two workers compete for the last daily slot
- **WHEN** two workers each hold a gate-passing PR and one daily slot remains for the
  project
- **THEN** exactly one reservation is granted and that PR proceeds; the other PR is left
  for the owner with the daily cap named as the reason, and is not marked ready

#### Scenario: Daily cap reached
- **WHEN** a consented project has already consumed its `autonomy_daily_cap` of reserved
  slots today
- **THEN** a further gate-passing PR is left for the owner with the cap named as the
  reason

#### Scenario: TTL releases only an untouched reservation
- **WHEN** a reservation's TTL lapses before any merge was attempted under it
- **THEN** the slot is released and can be reserved by another worker

#### Scenario: Attempted merge, lost response, expiry, and a contender
- **WHEN** a worker attempts a merge and the response is lost, the reservation's TTL
  passes, and a second worker contends for the last daily slot
- **THEN** the slot stays charged to the first worker until GitHub's state proves the
  merge outcome; only then is it consumed (merged) or freed (proven unmerged), and the
  second worker proceeds only after that proof

### Requirement: Consent alone never merges — the merge permission decides

Eligibility SHALL include the saved record's `permissions.merge` posture permitting the
merge: `may(settings, "merge_pr")` at `crew_low` / `crew_low_medium` for the PR's risk.
A project whose consent is live but whose merge posture does not permit the merge SHALL
NOT self-merge.

#### Scenario: Consent without merge permission does not merge
- **WHEN** a project's saved consent is live but its `permissions.merge` posture is
  `owner_only` (or does not permit the PR's risk under `may(settings, "merge_pr")`)
- **THEN** the PR is left for the owner with the merge permission named; consent alone
  never merges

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

### Requirement: Posture, consent, and freeze are shown to the owner

The project's HQ settings surface SHALL show the owner the project's effective posture
(live or shadow), the consent state and expiry from the saved settings, and whether
autonomy is frozen and why. A bad merge SHALL freeze the project's autonomy (the existing
freeze record); only the owner lifts a freeze. The fleet kill switch
(`MINIONS_AUTONOMY=off`) SHALL override every project's posture.

#### Scenario: Owner inspects the pilot project
- **WHEN** the owner opens the pilot project's settings
- **THEN** the page shows whether the crew may merge there, the consent state and when it
  expires, and whether autonomy is frozen and why

#### Scenario: A self-merge breaks main
- **WHEN** a crew-merged PR is followed by a failing post-merge check attributed to it
- **THEN** the project's autonomy is frozen with the reason recorded, no further PR
  self-merges there, and the owner is the one who lifts the freeze

### Requirement: One active repair lease per PR, bound to the triggering review and head

Repairs of a crew PR SHALL run under one active lease per (repo, PR), shared by the fix
decision and the owner sweep's in-place repair, bound to the triggering review and the
reviewed head. A head change SHALL NOT free the PR for a second repair while the lease
is active; a dispatcher finding it held SHALL stand down and record the holder. Before
pushing, the holder SHALL revalidate the lease and the PR's current head. The lease
SHALL carry a TTL the holder heartbeats while it works.

#### Scenario: Reviewer requests changes on a tenant PR
- **WHEN** a reviewer requests changes on a crew PR in the tenant fleet
- **THEN** a fix decision referencing the PR is filed, the repair lease is taken bound
  to that review and the reviewed head, an engineer run executes against the PR's
  existing branch, and its outcome is posted on the PR

#### Scenario: Both dispatchers reach the same PR
- **WHEN** the owner sweep and the fix decision both attempt a repair of the same PR
- **THEN** exactly one repair runs under the lease, and the other records that the
  repair is already leased

#### Scenario: A second request while a repair is running
- **WHEN** changes are requested again while a repair lease for that PR is still active
- **THEN** no second repair is dispatched; the new review waits for the active repair

#### Scenario: The head changes while a repair is running
- **WHEN** a crew PR's head changes (a push lands) while a repair lease for that PR is
  active under the old head
- **THEN** no second repair is dispatched for the new head; the active lease still owns
  the PR's repair

#### Scenario: The head moved under the lease holder
- **WHEN** the lease holder is about to push but the PR's current head is no longer the
  head its repair is based on
- **THEN** the repair stops and re-evaluates instead of pushing onto the stale base

#### Scenario: Lease holder crashes mid-repair
- **WHEN** a repair lease's holder stops heartbeating and the lease's TTL lapses
  mid-repair
- **THEN** the lease may be taken over only after the taker re-reads the PR's current
  head and binds the new lease to the head it read; the takeover is recorded, and no
  second repair runs before the takeover

#### Scenario: The ts-tally PR #3 case
- **WHEN** the tenant sweep runs over ts-tally, whose PR #3 carries a changes-requested
  review and whose sprint decision already has its one engineer run
- **THEN** the sweep dispatches the fix decision instead of skipping with "engineer run
  already exists"

### Requirement: The fix loop is capped by the existing review-round limits

Each fix decision SHALL count as a review round on the PR record toward
`MAX_REVIEW_ROUNDS_PER_PR` (2) and `max_retries_per_pr` (3). At whichever cap is
reached first, no further fix decision SHALL be dispatched; the PR SHALL escalate to
the owner with the round history.

#### Scenario: The fix loop reaches its round cap
- **WHEN** a third changes-requested review arrives on a PR that has already consumed
  its review rounds (`MAX_REVIEW_ROUNDS_PER_PR` = 2) in fix decisions
- **THEN** no further fix decision is dispatched; the PR escalates to the owner with
  the round history

### Requirement: A repair is authorized only for the reviewed scope and risk

A changes-requested review SHALL authorize repairing what the review asked for, at the
reviewed scope and risk — it is not blanket approval.

If a repair would materially change
the PR's scope (files or areas outside the reviewed change) or raise its risk
classification, the repair SHALL stop and park the PR for re-approval
(`minions:needs-approval`). After a repair pushes a new head, the earlier approval SHALL
NOT carry to that head (see the new-head scenario below).

#### Scenario: Fix stays inside the reviewed scope
- **WHEN** a repair addresses the requested changes within the files and risk of the
  reviewed change
- **THEN** the fix pushes to the PR's branch under the existing review's authorization

#### Scenario: Fix needs to exceed the reviewed scope
- **WHEN** the only viable fix touches files outside the reviewed change, or raises the
  PR's risk classification
- **THEN** the repair stops, the PR is parked for re-approval with the scope or risk change
  named, and nothing is pushed under the old review

#### Scenario: Fix pushes a new head
- **WHEN** a repair pushes a new head to a crew PR
- **THEN** the PR is treated as unreviewed at that head: it needs a fresh review and fresh
  CI before the merge protocol will merge it

### Requirement: The repair loop escalates permanent refusals, deduped by episode

Skips in the PR owner sweep SHALL be counted by stable reason code. Consecutive skips with
the identical code count toward `max_retries_per_pr`; at the cap the sweep SHALL
escalate to the owner and stop retrying that PR. Escalations SHALL be deduped to one per
(project, PR, reason code) episode.

#### Scenario: The grounding refusal repeats
- **WHEN** the engineer skips a PR with the reason code for "every proposed file exceeds
  the grounding limit" on `max_retries_per_pr` consecutive sweeps
- **THEN** the sweep escalates to the owner with that reason and files no further retry

#### Scenario: Escalation does not repeat within an episode
- **WHEN** a PR has already escalated for a reason code in its current episode and is
  skipped with the same code again
- **THEN** no second escalation is filed for that episode

#### Scenario: A differing code resets only the consecutive counter
- **WHEN** a PR is skipped with a different reason code than the previous sweep
- **THEN** the consecutive-identical counter resets, while the total attempts and
  elapsed clock keep running

### Requirement: Retry clocks persist across attempts and are capped by flow_control ceilings

A non-skip attempt SHALL close the episode but SHALL NOT reset the total-attempt or
elapsed clocks; those clocks SHALL reset only on resolution or an explicit owner reset.
Total attempts and elapsed time SHALL be capped by the manifest `flow_control` values
`skip_total_attempts_cap` (default 9) and `skip_elapsed_cap_hours` (default 168); either
ceiling SHALL escalate with the full reason history, even if reasons alternated. Counters
SHALL persist on the run record across sweeps.

#### Scenario: Reasons alternate
- **WHEN** a PR is skipped for one reason code, then a different one, then the first
  again, repeatedly over days
- **THEN** the consecutive counter never fires on its own, but the total attempts or
  elapsed time reaches its `flow_control` ceiling and the sweep escalates with the
  reason history

#### Scenario: A real attempt closes the episode but not the clocks
- **WHEN** a non-skip engineer attempt occurs on an escalated PR and does not resolve it
- **THEN** the episode closes (a later stuck sequence can escalate again as a new
  episode), while the total-attempt and elapsed clocks keep running toward their
  ceilings; only resolution or an explicit owner reset clears them

### Requirement: Every skip names its reason, and blocked shows as blocked

Every skip SHALL record a structured reason — a stable reason code plus the concrete
detail (the blocking question, the task state, the existing run) — where HQ can read it.

A
skip that occurs before a run record exists SHALL be recorded on the job or task record it
skipped. A bare aggregate ("skipped 3") with no per-item reasons SHALL NOT be a possible
sweep result. HQ SHALL render blocked tasks as **blocked**, with the recorded reason, on
the sprint surface.

#### Scenario: go-tally's blocked tasks
- **WHEN** the tenant sweep skips go-tally's decision because its tasks are not in a queued
  state
- **THEN** the outcome names the state each task is in (and the question blocking it, when
  one does), and HQ shows those tasks as blocked with that reason

#### Scenario: A pre-run skip is visible
- **WHEN** dispatch skips a decision because an engineer run already exists, before any new
  run record is created
- **THEN** the skip and its reason code are recorded on the decision's job or task record,
  and HQ can show that record instead of an unexplained absence

### Requirement: Founder budgets fund at least one measured work cycle

Each founder project's caps in `minions-org/projects/` SHALL fund at least one work cycle
(planning + scrum + execution + one repair) under the 80% throttle, the weekly cap set
from a measured cycle: weekly cap ≥ measured cycle cost / 0.8.

The interim floor (`weekly_budget_usd: 3.00`, `monthly_budget_usd: 13.00`) SHALL stand
only if it meets that bar, SHALL be verified end to end (backfill re-run, clean parity,
worker-side read), and SHALL change no project's `auto_merge` value.

#### Scenario: The measured cycle sets the floor
- **WHEN** a full founder cycle including one repair has been costed from the spend
  records
- **THEN** each founder project's weekly cap is at least the measured cycle cost divided
  by 0.8, and the interim $3.00 stands only if it meets that bar

#### Scenario: The new cap provably reaches the worker
- **WHEN** the org YAML caps have been raised and the backfill re-run with clean parity
- **THEN** a worker-side read of each founder project's effective cap shows the new value,
  and weekly planning for a founder project is no longer throttled at the old cap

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

### Requirement: Acceptance is a closed loop with a deployment receipt, not merged code

Acceptance requires the loop to close on the pilot with zero human merge clicks, plus a
deployment receipt tying the PR's merge commit to its deployed build; the reviewed head
SHALL be recorded separately from the merge commit, and the receipt SHALL match the
merge commit. A health verdict from the latest head, or a URL probe without a SHA
match, SHALL NOT satisfy the receipt. Any run with a human-performed step is a recovery
test, not a pass.

#### Scenario: The pilot loop closes
- **WHEN** the acceptance run executes on the pilot project
- **THEN** the unit of work merges with no human merge click, and the close-out contains a
  receipt recording the reviewed head and the merge commit as separate fields, whose
  deployed build is the deployment of the merge commit, verified healthy

#### Scenario: Verification points at the wrong release
- **WHEN** deployment verification reports healthy but the deployed build's commit is not
  the merge commit of the acceptance PR (for example, the branch head moved after the
  merge, or the build is the reviewed head's rather than the squash merge commit's)
- **THEN** the receipt is not issued and the acceptance run is not counted as passed

#### Scenario: The owner lends a hand
- **WHEN** the owner merges or deploys a step of the acceptance run manually
- **THEN** the run is recorded in the close-out as a recovery test, and acceptance still
  requires a fully autonomous run with a receipt

#### Scenario: The repair acceptance runs the real path on the pilot
- **WHEN** the acceptance run drives a changes-requested cycle on a crew PR of the pilot
  project itself
- **THEN** the fix lands on the same PR under the repair lease, the new head gets a fresh
  review and fresh CI, the crew merges it, and a receipt is issued for its merge commit —
  the cycle is visible end to end on the PR

#### Scenario: A shadow repair does not pass acceptance
- **WHEN** the changes-requested cycle is exercised only in shadow posture, or closed by
  an owner's decision on the PR
- **THEN** it is recorded in the close-out as recovery evidence, and acceptance still
  requires the live same-PR repair on the pilot
