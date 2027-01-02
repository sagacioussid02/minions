## ADDED Requirements

### Requirement: A logical sprint clock
Sprint windows SHALL be logical UTC intervals keyed by tenant, project and window index, with the anchor and cadence version frozen at the first start; a cadence change SHALL apply from the next window only. Each window SHALL have exactly one start record with its scheduled and actual start. A window that passes with no startable plan SHALL be recorded as missed with its reason and SHALL burn no sprint number. Start and close SHALL take one fenced claim per window; a late or disagreeing job SHALL be refused and recorded, and a stored window SHALL NOT be rewritten.

#### Scenario: Frozen payload disagrees with the window
- **WHEN** a job scheduled from a one-hour frozen payload tries to close a window whose stored cadence is weekly
- **THEN** the fence refuses it, the disagreement is recorded, and the stored window is unchanged

#### Scenario: Outage over two windows
- **WHEN** the scheduler is down across two window boundaries
- **THEN** two missed windows are recorded with reason outage, and no sprint is extended

#### Scenario: Late start
- **WHEN** the start visit runs two hours after the boundary
- **THEN** the start record keeps the scheduled start, records the actual start and the delay, and backdates nothing

#### Scenario: Waiting on the owner
- **WHEN** a boundary passes with no approved plan and partial start is off
- **THEN** the window is recorded as missed, waiting on the owner, not as on time

### Requirement: Sprints close on time
A sprint SHALL close at its window end whether or not its items finished, under the window's fenced claim, and its terminal receipt SHALL release the next window. The closed window's KPI judgment SHALL be immutable; later merges SHALL only append fulfillment records.

#### Scenario: Unfinished work at window end
- **WHEN** a sprint reaches window end with two items unfinished
- **THEN** it closes on time, its KPIs record the two items as missed, and the next window is released

### Requirement: Speculative draft reconciled at close
The next plan SHALL be drafted at a lead time before the window ends as an immutable speculative revision with a cutoff. At the terminal close, one atomic reconciliation over the final KPI judgment, retro and carried items SHALL produce a versioned delta. An unchanged draft's approved orders MAY start; a material change SHALL supersede the draft with a new revision that needs its own approval, and an approval of a superseded revision SHALL authorize nothing. A lesson SHALL count as applied only when a plan item cites it and its outcome is verified. An unapproved proposal SHALL be withdrawn at its window's end and re-drafted on fresh evidence.

#### Scenario: Approved draft, then a material miss
- **WHEN** the owner approves the draft and the closing sprint then misses a KPI that changes scope
- **THEN** reconciliation supersedes the draft and asks for approval of the new revision; the old approval authorizes nothing

#### Scenario: Approved draft, no material change
- **WHEN** reconciliation finds no material change
- **THEN** the approved orders start at the boundary and the retro is linked to the new window

#### Scenario: Late or failed retro
- **WHEN** the retro is written after reconciliation, or fails
- **THEN** a late retro is linked as a record for the following plan, and a failed one is recorded as failed and never presented as written

#### Scenario: Prompt inclusion is not application
- **WHEN** a lesson appears in the plan prompt but no plan item cites it
- **THEN** it is recorded as presented, not applied

### Requirement: Partial start only by explicit owner decision
Partial start SHALL be off unless the owner turns it on for the project, and SHALL NOT be implied by issue-filing or sprint-plan permits. When on, an item SHALL start only if its class is auto-approvable and not never-auto-approve, it has no dependency on an unapproved item, its scope and risk are within the floor, budget and caps are proven and consent is in force, and it SHALL pass admission at the effect. Missing settings or unknown evidence SHALL mean no effect; zero eligible items SHALL mean a missed window.

#### Scenario: Setting off
- **WHEN** a mixed feature and bug plan is unapproved at the boundary and partial start is off
- **THEN** nothing starts and the window is missed, waiting on the owner

#### Scenario: Dependency on a feature
- **WHEN** partial start is on and a bug item depends on an unapproved feature item
- **THEN** the bug item does not start

#### Scenario: Consent expires mid-window
- **WHEN** a partially started item's consent expires
- **THEN** it stops at its next effect and nothing new starts under it

#### Scenario: Duplicate scheduler visits
- **WHEN** two scheduler visits reach the same boundary
- **THEN** the window's fenced claim lets only one start anything

### Requirement: Carry-over as referenced lineage
At close, unfinished work SHALL be referenced in the next window, not reissued: an open PR, in-flight run or possibly-sent effect SHALL stay owned by its original claim. The carry-over reference SHALL be recorded only after the old window's terminal receipt and once the target window exists, with the canonical work id and original sprint id. Re-dispatch of the same canonical work SHALL be refused at the dispatch and admission boundary while the original claim lives. The original window's miss SHALL stay immutable and a late success SHALL be credited once, as carried work. Keeping, reshaping or dropping a reference SHALL NOT by itself close a PR or widen authorized scope.

#### Scenario: Open PR at close
- **WHEN** a sprint closes with a crew PR still open
- **THEN** the next window references the PR and no new run is dispatched for the same work

#### Scenario: Reworded duplicate
- **WHEN** the next plan contains a reworded issue over the same files as a carried item whose claim lives
- **THEN** its dispatch is refused at admission

#### Scenario: Late merge
- **WHEN** a carried PR merges in the next window
- **THEN** it is credited once to that window as carried work, and the original window's miss is unchanged

#### Scenario: No next window yet
- **WHEN** the next window is missed
- **THEN** the carry-over reference waits on the missed record and is recorded when a window starts

### Requirement: Replies are projections of receipts
Each owner answer SHALL bind to its exact tenant, project, question, answer revision and consumer, with acceptance and effect receipts written by the real consumer. The owner SHALL be shown accepted, queued (with plan and date only when scheduled), in progress, done (only on a verified terminal effect), failed, unknown (possibly sent, being reconciled), needs a choice, can't, or withdrawn. An unknown effect SHALL be reconciled before any retry and never replayed; replies SHALL go through a durable de-duplicated outbox; a queued answer SHALL get a second reply on any terminal outcome. An older revision, another project's answer or an old answer SHALL NOT act.

#### Scenario: Crash after the effect
- **WHEN** the consumer crashes after acting and before writing its effect receipt
- **THEN** the state is unknown, it is reconciled against the external system, the effect is not repeated, and the reply reflects the reconciled outcome

#### Scenario: Queued plan superseded
- **WHEN** an answer was queued for a plan that is then superseded
- **THEN** the owner receives a withdrawn reply saying what happened

#### Scenario: Free-text instruction
- **WHEN** the owner answers "Commit the example file" and no typed option matches
- **THEN** the owner receives an inert clarifying offer quoting the answer, and nothing executes

#### Scenario: Missing consumer
- **WHEN** the answer asks for something no consumer supports
- **THEN** the reply is can't, with why and what the owner can do

### Requirement: Merge and ready are separately authorized
Only an authenticated typed option bound to the exact tenant, project, repo, PR number, full head SHA and current answer revision SHALL be actionable for a merge; a missing asked head SHALL never match. At the effect the consumer SHALL re-check owner authority, risk, reviews at the head, CI, branch protection, merge consent and admission, and a head or authority change SHALL invalidate the answer. Marking a draft ready SHALL be a separate effect, authorized explicitly, never a side effect of a denied or merely permitted merge. Receipts SHALL distinguish ready-only from merged, and human or foreign PRs SHALL be untouched.

#### Scenario: Merge not permitted
- **WHEN** the owner's typed merge option is for a draft PR and consent does not permit a crew merge
- **THEN** neither ready nor merge happens, and the reply explains why and links the PR

#### Scenario: Wrong repo
- **WHEN** a merge answer names a PR number that exists in another repo of the same project
- **THEN** it does not match and nothing happens

#### Scenario: Ready succeeds, merge fails
- **WHEN** an authorized ready succeeds and the merge then fails a gate
- **THEN** the receipt records ready only and the reply says the merge did not happen and why

#### Scenario: Edited answer or stale regrant
- **WHEN** the owner edits the answer, or consent is revoked and regranted after the answer
- **THEN** the old revision does not act and a fresh confirmation is asked
