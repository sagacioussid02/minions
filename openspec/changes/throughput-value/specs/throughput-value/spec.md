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

### Requirement: Stage times come only from authoritative sources
A stage time SHALL come from an authoritative source timestamp. A time the system only observed SHALL be labelled as observed and SHALL NOT be used as an event time. Events SHALL be read by structured kind, status and reference, never by parsing free text. A repeated observation of the same event SHALL write one receipt, and a new status or retry SHALL write a new one.

#### Scenario: A mirror pass over an old merged record
- **WHEN** the mirror processes a historical merged run today
- **THEN** no stage reads today's time as the PR's open or merge time

#### Scenario: A failed event mentioning a PR URL
- **WHEN** an event with a failed status mentions a PR URL in its text
- **THEN** the PR is not read as opened

### Requirement: Chronology is checked across the whole chain
The read SHALL check approval, queue, claim, preflight, PR opened, review and CI, merge and deploy in order, and SHALL mark an impossible order invalid and leave it out of every statistic. Review and CI SHALL be taken for the merged head.

#### Scenario: Merged before approval
- **WHEN** a record says a PR merged before its plan was approved
- **THEN** the chain is invalid

#### Scenario: A green check on a moved head
- **WHEN** CI is green on a head pushed after the reviewed one
- **THEN** it does not stand in for the original review

### Requirement: Missing time is never zero
Each stage value SHALL be a measured duration, unknown, not applicable, censored or invalid, and the read SHALL report the count of each. An unknown end SHALL NOT yield an elapsed time. Statistics SHALL be computed only over the cohort where the stage is measured and SHALL state that cohort. Abandoned, rejected and withdrawn orders SHALL be reported separately.

#### Scenario: No failure time is recorded
- **WHEN** a failed attempt has no recorded end
- **THEN** its span is unknown and counted as such

### Requirement: Intervals are disjoint
Time inside one chain SHALL be split into owner-held, attempt-failed, retry-wait, active, waiting and pending, in that precedence where intervals overlap, and the classes SHALL sum to the chain's measured span with no interval counted twice. A failed attempt's duration SHALL be kept apart from the wait before the next attempt, and SHALL NOT absorb repair or queued work. A wall-clock span SHALL NOT be reported as active model or build time.

#### Scenario: An owner hold during a retry
- **WHEN** an order is held for the owner while a retry is also pending
- **THEN** the overlapping time is counted once, as owner-held

#### Scenario: A failure, then a backoff
- **WHEN** an attempt fails after 10 minutes and the next attempt starts an hour later
- **THEN** 10 minutes are attempt-failed and the hour is retry-wait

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
No paid attempt SHALL start unless the claim and visit receipt were written. A visit whose provider call or PR write may have happened without a record SHALL be uncertain and SHALL be reconciled before any new paid attempt. A failed save of the terminal receipt, question or HQ action SHALL leave the order uncertain, never reported delivered or held. A stored hold SHALL be honored only when its identity matches, and an independent hold SHALL never be overwritten.

#### Scenario: The run store fails
- **WHEN** the visit receipt cannot be saved
- **THEN** no paid attempt starts, the visit is machinery, and the operator is alerted once where that can be stored

#### Scenario: The question store fails
- **WHEN** the run is saved but its owner question is not
- **THEN** the next visit files the one question without a new paid attempt

#### Scenario: An ambiguous PR write
- **WHEN** the visit stopped after asking GitHub to open a PR and before recording the answer
- **THEN** the next visit finds the existing PR and records it, with no new paid attempt

#### Scenario: A record for another project
- **WHEN** a stored run has the same decision id but another tenant, project or repo
- **THEN** it does not hold this order and is reported as unverified

### Requirement: Held and owner-only work is neither dead nor delivered
An execute job whose visits ended held_owner, owner_action_required or duplicate SHALL finish as a recorded terminal visit with those counts, SHALL NOT be dead, SHALL NOT count as delivered and SHALL NOT rerun completed work. Other orders and projects in the same pass SHALL still run. A machinery stop SHALL defer the job with its reason.

#### Scenario: A mixed pass
- **WHEN** one order opens a PR, one is held for the owner and one hits a machinery stop in the same pass
- **THEN** the job records one pr_opened, one held_owner and one machinery, is not dead, and a rerun does not repeat the opened PR

### Requirement: Owner-only work is one HQ action, never email
An order that only the owner can perform SHALL be decided by a deterministic check before any paid call, SHALL end its job at once as a recorded skip with reason owner_action_required, and SHALL become one durable HQ "Waiting on you" action naming the exact items and the one action. It SHALL send no dead-job, routine or recurring digest email, and SHALL make no retry. An existing owner_action_handoff SHALL project into the same action identity. Resolution SHALL close the action once.

#### Scenario: The twin branch cleanup
- **WHEN** approved decision a9cfe4c5 asks to delete two stale branches, and the sweep runs and restarts
- **THEN** there are zero paid calls, zero retries and zero emails, one HQ action names both branches and the action, and unrelated approved orders still run

#### Scenario: A repair handoff
- **WHEN** repair B records an owner-only handoff and the sweep revisits the PR
- **THEN** it is the same single HQ action, with no new question and no email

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
Only a failure that needs the owner's attention SHALL be emailed, at most once per failure identity. The email SHALL lead with one sentence on what was attempted, why it cannot go on and the one action that unblocks it, name the project and decision in plain words, link to HQ and drop empty diagnostic lines; the full diagnostics SHALL stay in HQ.

#### Scenario: A genuine failure
- **WHEN** an order fails in a way only the owner can unblock
- **THEN** one email is sent that reads in under 15 seconds and ends with the single action

#### Scenario: The same failure on the next sweep
- **WHEN** the next sweep finds the same failure identity
- **THEN** no second email is sent
