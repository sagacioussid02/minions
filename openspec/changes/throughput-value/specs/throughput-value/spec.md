# Throughput and value

## ADDED Requirements

### Requirement: Stage measurement uses the right grain and exact joins
The stage read SHALL measure each order of an approved plan through its attempts, its PR, the exact merge of that PR and the release of that merge, joined on canonical tenant, project, generation and repo as well as each record's own ids. A taskless legacy decision SHALL be its own category. A PR shared by two orders SHALL count as one PR and one merge, and SHALL NOT by itself prove either order's acceptance outcome. The reviewed head SHALL NOT be used in place of the merge SHA.

#### Scenario: A sibling PR that never merges
- **WHEN** PR A is opened for an order and never merges, and PR B for the same order opens later and merges
- **THEN** B's review span is measured from B's own open time

#### Scenario: Two decisions share one PR
- **WHEN** two decisions carry orders delivered by the same PR
- **THEN** the read counts one PR and one merged outcome, and neither order's outcome is taken as proven

#### Scenario: The reviewed head in place of the merge SHA
- **WHEN** a squash merge's commit differs from the reviewed head and a deploy names the reviewed head
- **THEN** the deploy does not join the merge

### Requirement: Release needs a successful deployed build of the merged commit
A stage SHALL be released only with an authoritative successful deployed-build receipt for the intended environment whose deployed commit is the merge SHA, or a descendant whose ancestry was independently verified. Unhealthy, failed, abandoned and pending deploys SHALL get no release credit, and the provider's deploy time SHALL be kept apart from the observed and verified times.

#### Scenario: A failed deploy with a verified time
- **WHEN** a deploy record for the merge SHA has status failed and a verified time
- **THEN** the order is not released

#### Scenario: The wrong environment
- **WHEN** a healthy deploy of the merge SHA is in a preview environment, not the intended one
- **THEN** the order is not released

#### Scenario: A claimed descendant
- **WHEN** a deploy names a commit said to contain the merge but the ancestry is not verified
- **THEN** the release is unverified

#### Scenario: A deploy for another PR or repo
- **WHEN** a deploy record names an unmerged sibling PR, or a PR with the same number on another repo
- **THEN** it does not join the order's release

### Requirement: An order with no release completes on its exact merge and its acceptance
Release SHALL apply only to an order whose project deploys the change. An order whose release is not applicable SHALL earn verified completion from an evidence-backed non-deployment finding, its exact merge and its applicable behavioural acceptance (for an approved docs-only order, its approved docs criteria), reported apart from release-required orders. A missing evidence contract or an unreadable deploy configuration SHALL read `unknown`, never not-applicable.

#### Scenario: An order with no release
- **WHEN** a library order merges on a project whose non-deployment is backed by evidence and its acceptance checks pass
- **THEN** it is a verified completion, reported apart from release-required orders

#### Scenario: Deploy configuration unreadable
- **WHEN** the project's deploy configuration cannot be read
- **THEN** the order's release reads `unknown`, not not-applicable, and earns no verified completion from its merge alone

### Requirement: Stage times come only from authoritative sources
A stage time SHALL come from an authoritative source timestamp. A time the system only observed SHALL be labelled as observed and SHALL NOT be used as an event time. Events SHALL be read by structured kind, status and reference, never by parsing free text. A repeated observation of the same event SHALL write one receipt, and a new status or retry SHALL write a new one.

#### Scenario: A mirror pass over an old merged record
- **WHEN** the mirror processes a historical merged run today
- **THEN** no stage reads today's time as the PR's open or merge time

#### Scenario: A failed event mentioning a PR URL
- **WHEN** an event with a failed status mentions a PR URL in its text
- **THEN** the PR is not read as opened

### Requirement: Chronology is checked across the whole chain
The read SHALL check the causal edges among approval, queue, claim, preflight, PR opened, review and CI, merge and deploy, each within its own attempt and reviewed head, and SHALL mark a chain that breaks one invalid and leave it out of every statistic. An earlier attempt's events or a retry's second claim SHALL NOT make a chain invalid. Review and CI SHALL be taken for the merged head.

#### Scenario: Merged before approval
- **WHEN** a record says a PR merged before its plan was approved
- **THEN** the chain is invalid

#### Scenario: A retry with its own claim
- **WHEN** an order's first attempt was claimed and failed, and a second attempt was claimed later and opened the PR
- **THEN** the chain is valid, and each attempt's edges are checked on their own

#### Scenario: A green check on a moved head
- **WHEN** CI is green on a head pushed after the reviewed one
- **THEN** it does not stand in for the original review

### Requirement: Missing time is never zero
Each stage value SHALL be a measured duration, unknown, not applicable, censored or invalid, and the read SHALL report the count of each. An unknown end SHALL NOT yield an elapsed time. Statistics SHALL be computed only over the cohort where the stage is measured and SHALL state that cohort. Abandoned, rejected and withdrawn orders SHALL be reported separately.

#### Scenario: No failure time is recorded
- **WHEN** a failed attempt has no recorded end
- **THEN** its span is unknown and counted as such

### Requirement: Intervals are disjoint
Time inside one chain SHALL be split into owner-held, attempt-failed, retry-wait, active, waiting and pending, in that precedence where intervals overlap, and the classes SHALL sum to the chain's measured span with no interval counted twice. A wall-clock span SHALL NOT be reported as active model or build time.

#### Scenario: An owner hold during a retry
- **WHEN** an order is held for the owner while a retry is also pending
- **THEN** the overlapping time is counted once, as owner-held

### Requirement: A failed attempt, its backoff and the queue are kept apart
A failed attempt's duration SHALL be kept apart from the backoff before the next attempt became eligible, and the queue wait from eligibility to the next claim SHALL be waiting, not retry-wait. Where no source gives that boundary, the stretch SHALL be unknown.

#### Scenario: A failure, then a backoff
- **WHEN** an attempt fails after 10 minutes and the next attempt starts an hour later
- **THEN** 10 minutes are attempt-failed and the hour is retry-wait

#### Scenario: A backoff, then a queue
- **WHEN** an attempt fails, becomes eligible again after an hour, and is claimed 20 minutes after that
- **THEN** the hour is retry-wait and the 20 minutes are waiting

#### Scenario: No boundary recorded
- **WHEN** a failure and the next claim are known but no eligible or enqueue time is
- **THEN** the stretch between them is unknown, not split

### Requirement: The stage read is scoped and read-only
The read SHALL be tenant-scoped by default, apply the project filter to every relation, read one snapshot with an explicit as-of time, and change no lock, cadence, concurrency or cap. A cross-tenant aggregate SHALL be a separate operator-only command.

#### Scenario: A project filter
- **WHEN** the read is run for one project
- **THEN** no run, merge or deploy row of another project joins

### Requirement: One frozen order identity and one active claim
An order's identity SHALL be its canonical tenant, project, generation, repo, decision, approved plan revision, order and order revision, frozen before admission, with the disposition, reason and attempt id kept separate. Admission SHALL take one atomic active claim on that identity, and only the claim holder SHALL start paid work on any execute, repair, corrective, preflight or failover path.

#### Scenario: Two visits at once
- **WHEN** two visits for the same order start together, or one restarts after the other admitted it
- **THEN** the provider is called exactly once and the other visit ends duplicate

#### Scenario: A new approved revision
- **WHEN** the owner approves a new revision of the order
- **THEN** it is a new identity and may be admitted

#### Scenario: Another generation
- **WHEN** a stored claim is for an earlier generation of the project
- **THEN** it does not hold the current order

### Requirement: A repair of an opened PR is a bounded episode of the same order
Each attempt SHALL carry an authorized purpose, initial open or repair, outside the order identity. A terminal PR opened SHALL prevent another initial open and SHALL NOT prevent a repair episode keyed to the order's exact PR, its reviewed head and the question or ruling, inside the approved scope.

#### Scenario: Changes requested after the PR opened
- **WHEN** an order's PR is open and its review asks for changes within the approved scope
- **THEN** one repair episode runs on that PR under the order's claim, and no second initial open starts

#### Scenario: The same repair episode twice
- **WHEN** two visits try the same repair episode, or one restarts
- **THEN** the provider is called once and the other ends duplicate

### Requirement: A repair stays inside its episode
A repair SHALL take the order's one active claim, SHALL run only while the head is the reviewed head and the approval is readable, SHALL NOT clear an independent hold and SHALL earn no new order or sprint credit.

#### Scenario: A moved head
- **WHEN** the PR's head moved after the review the repair was keyed to
- **THEN** that repair does not run

#### Scenario: An independent hold
- **WHEN** another path holds the PR for the owner to merge
- **THEN** the repair does not clear that hold and gets no sprint credit

### Requirement: A visit ends in a typed state, with bounded retries
Every visit SHALL end in pr_opened, retryable, held_owner, owner_action_required, machinery, uncertain or duplicate, each on a durable idempotent receipt. pr_opened SHALL mean a PR exists, not merged, released or fulfilled. One output with no allowed changes SHALL be retryable, with at most 3 attempts per identity by default and 1-hour then 4-hour backoff, then held_owner. machinery SHALL never require the owner and SHALL be requeued when the machinery recovers.

#### Scenario: One empty model output, then the owner answers
- **WHEN** a valid order's first output has no allowed changes, and the owner then answers and the plan is corrected
- **THEN** the corrected order is attempted again

#### Scenario: The retry cap
- **WHEN** an order is retryable three times
- **THEN** it becomes held_owner with the reason, and no fourth paid attempt starts

#### Scenario: A provider outage
- **WHEN** the model provider is down
- **THEN** the visit is machinery, no owner question is filed, and the order is requeued when the provider recovers

### Requirement: Paid work needs a durable claim, and uncertainty is reconciled without paying again
No paid attempt SHALL start unless the claim and visit receipt were written. A failed save of the terminal receipt, question or HQ action SHALL leave the order uncertain, never reported delivered or held. A stored hold SHALL be honored only when its identity matches, and an independent hold SHALL never be overwritten.

#### Scenario: The run store fails
- **WHEN** the visit receipt cannot be saved
- **THEN** no paid attempt starts, the visit is machinery, and the operator is alerted once where that can be stored

#### Scenario: The question store fails
- **WHEN** the run is saved but its owner question is not
- **THEN** the next visit files the one question without a new paid attempt

#### Scenario: A record for another project
- **WHEN** a stored run has the same decision id but another tenant, project or repo
- **THEN** it does not hold this order and is reported as unverified

### Requirement: An uncertain visit is reconciled on exact evidence
A visit whose provider call or PR write may have happened without a record SHALL be uncertain and SHALL be reconciled before any new paid attempt, against the order, attempt, PR and head together, never only an open PR on a branch of the same name. A result that stays unknowable after bounded reconciliation SHALL be held as machinery with an operator alert, never paid blindly, while independent work continues.

#### Scenario: An ambiguous PR write
- **WHEN** the visit stopped after asking GitHub to open a PR and before recording the answer
- **THEN** the next visit finds the existing PR and records it, with no new paid attempt

#### Scenario: A same-named branch
- **WHEN** an uncertain visit finds an open PR on a branch with the order's branch name but for another attempt or head
- **THEN** it is not taken as this attempt's PR

#### Scenario: An unknowable result
- **WHEN** reconciliation reads still cannot tell whether the provider call happened
- **THEN** the order is held as machinery with one operator alert and no new paid attempt, and other orders run

### Requirement: Held and owner-only work is neither dead nor delivered
An execute job whose visits ended held_owner, owner_action_required or duplicate SHALL finish as a recorded terminal visit with those counts, SHALL NOT be dead, SHALL NOT count as delivered and SHALL NOT rerun completed work. Other orders and projects in the same pass SHALL still run. A machinery stop SHALL defer the job with its reason.

#### Scenario: A mixed pass
- **WHEN** one order opens a PR, one is held for the owner and one hits a machinery stop in the same pass
- **THEN** the job records one pr_opened, one held_owner and one machinery, is not dead, and a rerun does not repeat the opened PR

### Requirement: Owner-only work is one HQ action, never email
An order that only the owner can perform SHALL be decided by a deterministic check before any paid call, SHALL end its order visit at once as a recorded skip with reason owner_action_required while the tenant job carries on, and SHALL become one durable HQ "Waiting on you" action naming the exact items and the one action. Owner-only and permission work SHALL send no email of any kind and SHALL make no retry.

#### Scenario: The twin branch cleanup
- **WHEN** approved decision a9cfe4c5 asks to delete two stale branches, and the sweep runs and restarts
- **THEN** there are zero paid calls, zero retries and zero emails, one HQ action names both branches and the action, and unrelated approved orders still run

### Requirement: An owner action keeps one identity until it is resolved
An owner action's identity SHALL be a stable scoped incident id (tenant, project, repo, order identity and action class), with run, PR, head and question as mutable provenance, so the same unresolved incident, retried or re-asked, SHALL stay one action. An existing owner_action_handoff SHALL project into that identity with #760's head and withdrawal semantics. Resolution SHALL close the action once, and a genuine new occurrence after it SHALL get a new identity.

#### Scenario: A repair handoff
- **WHEN** repair B records an owner-only handoff and the sweep revisits the PR with a new run and a re-asked question
- **THEN** it is the same single HQ action, with no new question and no email

#### Scenario: A new occurrence after resolution
- **WHEN** the owner resolves the action and the same chore later recurs on new work
- **THEN** a new action is created for the new incident

### Requirement: Two distinct incidents suggest one prevention rule
Two distinct verified incidents of the same chore, keyed by tenant, project, repo, action class and the work's own identity, SHALL add one suggested native platform rule to the same HQ action, with its evidence, the setting's current state and scope, and the tradeoff. A retry, restart or repeat of one incident SHALL NOT count as distinct.

#### Scenario: Two real incidents
- **WHEN** two different merged crew branches are left behind in two separate sprints and the delete-on-merge setting is read as off
- **THEN** the existing HQ action gains one suggestion to turn it on, explaining that it covers future merged head branches only

#### Scenario: One incident, retried
- **WHEN** the same cleanup order is retried and the sweep restarts
- **THEN** no suggestion is made

### Requirement: A prevention claim needs a verified, eligible setting
A prevention rule SHALL be suggested only after reading the setting and the items it would cover. An unknown or already-enabled setting, or an ineligible item, SHALL give no prevention claim. A repository-wide setting SHALL be approved by the owner and never changed by the crew.

#### Scenario: The setting is unknown or already on
- **WHEN** the setting cannot be read, or is already on, or the branch is protected or on a fork
- **THEN** no prevention is suggested

#### Scenario: The owner has not answered
- **WHEN** a suggestion is on the HQ action and the owner has not approved it
- **THEN** the repository setting is unchanged

### Requirement: A suggestion nudges once
A dismissed or ignored suggestion SHALL NOT create another nudge, changed facts SHALL supersede it in place, and it SHALL count as delivered only once the owner answers it.

#### Scenario: A dismissed suggestion
- **WHEN** the owner dismisses the suggestion and a third incident occurs
- **THEN** no new nudge is created

### Requirement: Email is for genuine failures, and reads fast
Only a genuine operational incident that needs the owner's decision SHALL be emailed, at most once per failure identity. Work the owner must unblock because of a protected branch, a missing permission or an owner-only chore SHALL be a nudge, not an email.

#### Scenario: A protected branch
- **WHEN** an order cannot proceed because the branch is protected or the crew lacks permission
- **THEN** it is one HQ action and no email

#### Scenario: The same failure on the next sweep
- **WHEN** the next sweep finds the same failure identity
- **THEN** no second email is sent

### Requirement: A failure email reads in under 15 seconds
The email SHALL lead with one sentence on what was attempted, why it cannot go on and the one action that unblocks it, name the project and decision in plain words, link to HQ and drop empty diagnostic lines; the full diagnostics SHALL stay in HQ.

#### Scenario: A genuine failure
- **WHEN** a merged change's verified release health check fails and a rollback decision is needed
- **THEN** one email is sent that reads in under 15 seconds and ends with the single action

### Requirement: Merged, verified and released are three separate clocks
An order's merge, its verified delivery and its production release SHALL be recorded and reported separately. A sprint SHALL close on schedule on what is merged and verified at its cutoff, and pending verification SHALL be carried over, never counted as a pass or a crew failure.

#### Scenario: Verification still pending at close
- **WHEN** a sprint's cutoff arrives with a merged order whose verification is still queued
- **THEN** the sprint closes on schedule, the order is carried over as pending verification, and the frozen floor counts only verified units

#### Scenario: Verification lands after close
- **WHEN** that order is verified after its origin sprint closed
- **THEN** fulfilment is appended to the origin sprint exactly once, its frozen verdict is not rewritten and the next sprint gets no credit

### Requirement: Unfinished verification escalates once after three scheduled windows
An item still unverified after three subsequent elapsed scheduled sprint windows, counted on the cadence pinned at admission, SHALL produce exactly one owner decision (re-verify now, keep waiting with a reason, propose a rollback, or accept and promote) and SHALL take no automatic action.

#### Scenario: A 1-hour project
- **WHEN** an item on a project with a 1-hour cadence stays unverified for three scheduled windows
- **THEN** one owner decision is created after about three hours, not after three worker sweeps

#### Scenario: A failed check
- **WHEN** a required verification stage fails
- **THEN** one scoped follow-up is tracked at once and the item does not wait for the threshold

### Requirement: Delivery is proven by a pinned evidence contract for one artifact
Verified delivery SHALL require every stage in the verification subset (test deploy and required QA) of the owner-confirmed, version-pinned evidence contract to succeed for the same artifact; the production-release subset SHALL be judged separately and SHALL NOT be required for verified delivery. A missing or ambiguous contract SHALL read `unknown`, and a plan-only job, an unrelated workflow or a mutable artifact SHALL prove nothing.

#### Scenario: qxplore's partial deploy
- **WHEN** the plan and test apply succeed but a required build fails and the later stages are skipped
- **THEN** the test stage has a failed receipt, one follow-up is opened, production reads skipped rather than waiting on a gate, and no delivered or production credit is given

#### Scenario: A rerun of another artifact
- **WHEN** a rerun succeeds for a different artifact than the merge
- **THEN** it does not verify the order

### Requirement: The crew approves only an owner-confirmed test environment
The crew SHALL approve a deployment only for an owner-confirmed test environment, for the exact run, attempt and artifact, after a fresh permission check. Production and ambiguous gates SHALL remain the owner's, with one waiting action and at most one reminder per release candidate.

#### Scenario: A production gate
- **WHEN** a verified candidate waits on the production environment's approval
- **THEN** the crew does not approve it and the owner gets one action and at most one reminder

#### Scenario: Accept and promote
- **WHEN** the owner explicitly accepts and promotes an unverified candidate
- **THEN** it is shown as waived, earns no QA or floor credit and no GitHub gate is bypassed

#### Scenario: Test verified, production held
- **WHEN** the verification subset succeeds for the merged artifact and the production gate waits indefinitely
- **THEN** the order earns verified delivery credit and its release stays pending

### Requirement: The threshold clock is pinned and paused only by the owner
The 3-sprint threshold SHALL count only elapsed eligible scheduled windows of the cadence and boundaries pinned at admission. An explicit owner pause SHALL suspend accrual and preserve the windows already accrued; an outage or backlog SHALL NOT. A missing or invalid cadence SHALL make the threshold unknown.

#### Scenario: Pause after two windows
- **WHEN** an item accrues two windows, the owner pauses the project for longer than three windows and then resumes it
- **THEN** one remaining window is due after resume, on the originally pinned cadence, and no duplicate notice is sent

#### Scenario: Scheduler outage
- **WHEN** the scheduler is down for three scheduled windows
- **THEN** those windows still count toward the threshold

### Requirement: One release candidate, one active incident per stage
A release candidate SHALL be pinned to canonical tenant, project, generation, repo, exact merge, contract revision, intended environment and artifact, and SHALL map each order it covers explicitly. There SHALL be at most one active incident per candidate and stage; a retry or recovery SHALL append evidence to it.

#### Scenario: Two failed attempts of one stage
- **WHEN** the same required stage fails twice for one candidate
- **THEN** there is one incident with both attempts, and no second owner decision or email

#### Scenario: Inaccessible run
- **WHEN** a required stage's run cannot be read because access is denied
- **THEN** the stage is `unknown`, not `failed` or `missing`

### Requirement: A direct-to-prod release needs production proof
For a direct-to-prod project, release and verification SHALL require an owner-confirmed direct-prod contract and production deployment of the exact artifact with smoke and health evidence. A failed or unknown health result SHALL earn no credit.

#### Scenario: Direct-prod merge, failed smoke
- **WHEN** a direct-prod merge deploys but its smoke check fails
- **THEN** no release or verification credit is given and one scoped fix-forward or revert proposal is opened

### Requirement: Test-gate approval needs its own permission
Merge consent alone SHALL NOT authorize approving a deployment. The crew SHALL approve a test gate only with a separately scoped, current test-gate permission for the exact environment, rechecked at the moment of approval against the current run, attempt, artifact and pending state.

#### Scenario: Permission revoked between check and approval
- **WHEN** the test-gate permission is revoked after the crew checked it and before it approves
- **THEN** nothing is approved and the gate is left for the owner
