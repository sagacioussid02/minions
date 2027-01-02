## ADDED Requirements

### Requirement: A logical sprint clock
Sprint windows SHALL be logical UTC intervals keyed by tenant, project and window index. Each window SHALL start exactly at its predecessor's stored end and last the effective cadence version in force when it is created, and its interval SHALL then be immutable; a cadence change SHALL apply from the next window created. Each window SHALL end in exactly one terminal disposition, started or missed. A window with no start SHALL be boundary pending from its logical start to its logical end, MAY start at any time in that interval once a plan is authorized (recording scheduled start, actual start and delay, with nothing backdated), and SHALL be finalized missed at its logical end if still unstartable. A start visit after the window has ended SHALL record missed and SHALL NOT start expired work. A missed or ended window SHALL NOT reopen. A missed window SHALL burn no sprint number and SHALL NOT be a Sprint. Start and close SHALL take one fenced claim per window; an obsolete job identity SHALL be refused and recorded, while the canonical close of a window that actually started SHALL be re-enqueued and run as recovery, judging KPIs on evidence pinned at the window's cutoff, or as unverified when that evidence cannot be reconstructed, never on later evidence presented as on time. A stored interval SHALL NOT be rewritten.

#### Scenario: Frozen payload disagrees with the window
- **WHEN** a job scheduled from a one-hour frozen payload tries to close a window whose stored cadence is weekly
- **THEN** the fence refuses it, the disagreement is recorded, and the stored window is unchanged

#### Scenario: Outage over two windows
- **WHEN** the scheduler is down across two window boundaries
- **THEN** two missed windows are recorded with reason outage, and no sprint is extended

#### Scenario: Late start inside a long window
- **WHEN** the start visit runs two hours into a 168-hour window
- **THEN** the window starts, recording the scheduled start, the actual start and the delay, and backdates nothing

#### Scenario: Late start after a short window ended
- **WHEN** the start visit runs two hours after a one-hour window's boundary
- **THEN** the window is recorded as missed and no work starts in it

#### Scenario: Cadence edit, outage and delayed close
- **WHEN** the cadence changes from one hour to 168 hours during window 3, the scheduler is then down past window 3's end while its work is active, and recovers later
- **THEN** window 3 keeps its one-hour interval and is closed by a recovery close judged on its cutoff evidence (or unverified if that evidence cannot be reconstructed), and window 4's logical start is window 3's end with a 168-hour interval, with its actual start recorded separately after recovery

#### Scenario: Waiting on the owner, approved within the window
- **WHEN** a one-hour window begins at 10:00 with no approved plan, partial start is off, and the owner approves the plan at 10:15
- **THEN** the window is shown as waiting on the owner from 10:00, starts at 10:15 with the delay recorded, and still ends at 11:00

#### Scenario: Waiting on the owner, no approval
- **WHEN** the same window reaches 11:00 with no approved plan
- **THEN** it is finalized missed with reason waiting on the owner, and it never reopens

### Requirement: Sprints close on time
A sprint SHALL close at its window end whether or not its items finished, under the window's fenced claim, and its terminal receipt SHALL release the next window. The closed window's KPI snapshot SHALL be immutable; later merges SHALL only append fulfillment records.

#### Scenario: Unfinished work at window end
- **WHEN** a sprint reaches window end with two items unfinished
- **THEN** it closes on time, its KPIs record the two items as missed, and the next window is released

### Requirement: A KPI snapshot per sprint
At the terminal close, one immutable KPI snapshot SHALL be written for the window, pinned to its cutoff evidence and scoped to one canonical tenant and project, holding the delivery floor as the existing floor result (basis, counts, target, verdict, waiver reason, ready and merged PR ids), every leadership KPI whose definition was frozen at the window's start, carry-over counts counted once per canonical work id, and per-seat rows. Each sprint KPI SHALL be computed by the existing formula over a bounded input set: only events completed or merged in the window and observed by the cutoff, each sample with its exact identity and de-duplicated by it. Each KPI row SHALL keep its tenant, project and repository scope, sample count, reason, source and the cutoff watermark it was read to. A rolling value SHALL be recorded only with its actual interval and SHALL NOT pass or fail a sprint KPI. Each KPI row SHALL have exactly one state: met, missed, no target, inactive, insufficient samples, unknown or unverified; a measured zero SHALL be judged like any value, and a non-finite value, unknown direction or duplicate definition key SHALL be unknown. A definition added, edited, retargeted or deactivated during a window SHALL apply from the next window. Per-seat rows SHALL use ownership pinned at the cutoff, distinguish seat, shared, stand-in, system, unassigned and unknown ownership, never fill unknown from the current roster, count each item once, list recorded blockers for carried items, and carry the review outcomes already recorded by engineer-learning for the seat's items with their scope, receipt, attempt and cutoff, or unknown where none was recorded. Review outcomes SHALL be copied as recorded, SHALL NOT be computed anew, scored, or attributed to another seat, and SHALL NOT gate anything. A later waiver or correction SHALL be appended as a linked disposition. Past snapshots SHALL NOT be recomputed, and per-seat rows SHALL NOT gate dispatch or be read outside the tenant.

#### Scenario: Both KPI sets recorded
- **WHEN** a sprint closes with two items merged, one carried and the CI pass rate below target
- **THEN** its snapshot records the floor result with its basis and PR ids, each leadership KPI with its frozen target and state, and the carry-over counts

#### Scenario: Unreadable KPI
- **WHEN** the CI data for the window cannot be read
- **THEN** CI pass rate and CI time are recorded as unknown, not zero or met

#### Scenario: Samples outside the window
- **WHEN** a 1h window closes at 08:00 with three CI successes three days earlier and three more after 08:00
- **THEN** the sprint CI pass rate has no samples and is recorded as insufficient samples, and any rolling 14-day value is shown with its interval and does not pass the sprint KPI

#### Scenario: Too few samples in the window
- **WHEN** two CI runs finish in the window and the frozen minimum is three
- **THEN** the KPI is insufficient samples with a count of two, not met or missed

#### Scenario: Target edited mid-window
- **WHEN** the owner changes the CI pass rate target during a window
- **THEN** that window is judged on the target frozen at its start and the new target applies from the next window

#### Scenario: No target defined
- **WHEN** a KPI is measured but its frozen definition has no target
- **THEN** it is recorded as no target with its value, and no verdict is invented

#### Scenario: Another repository's runs
- **WHEN** CI runs from a different repository finish in the window
- **THEN** they are not counted in this repository's sprint KPI

#### Scenario: Owner-reported outcome
- **WHEN** an outcome KPI is owner-reported
- **THEN** the row keeps the owner's value with its as-of time and is not shown as a live measurement

#### Scenario: Whose work carried
- **WHEN** an item owned by engineer seat 2 at the cutoff is carried while waiting on an owner hold
- **THEN** the snapshot's row for seat 2 counts it once as carried with the owner hold as its blocker, and the carry-over reference keeps seat 2 as its owner

#### Scenario: Unassigned item
- **WHEN** an item had no owner at the cutoff
- **THEN** it is counted as unassigned, not under a seat from the current roster

#### Scenario: Later waiver
- **WHEN** the owner waives a below-floor window after its close
- **THEN** the waiver is appended as a linked disposition and the original floor row is unchanged

### Requirement: The next plan answers every missed KPI
The next plan SHALL carry a KPI response, keyed to the exact prior window, snapshot and KPI definition version, for each KPI in the last snapshot that is missed, unknown, unverified or insufficient samples, and for a floor verdict of below floor or unknown. A response SHALL be a named item or process step; for unknown, unverified or insufficient samples, a scoped evidence step or typed reason; or no change with a typed reason from the allowed set, which SHALL NOT waive a security, approval or owner gate. The existing rule that every off-target KPI is named by a plan item SHALL accept any allowed response kind. A plan missing a response SHALL NOT be offered for approval; completeness SHALL be checked on the draft and after the terminal reconciliation, and a changed set SHALL need a new revision. A response SHALL record planned, executed, observed improvement and verified effect separately. Observed improvement SHALL mean the next sprint-window value moved the right way on the same frozen definition with comparable samples. Verified effect SHALL additionally require a discriminating link at the named item: a controlled comparison already available or an independent outcome proof recorded for that item; the item merely being among the samples SHALL NOT suffice. Nothing new SHALL be run or paid for to obtain it, and without it verified effect SHALL be unknown. A seat whose items carried in two distinct windows of the same project SHALL be named with its recorded blockers, and a repeated owner-held carry SHALL be named as owner-held, not as the seat's failure.

#### Scenario: Missed CI pass rate
- **WHEN** the last snapshot shows CI pass rate missed
- **THEN** the next plan names an item or process step that addresses it, or records no change with an allowed typed reason

#### Scenario: Plan without a response
- **WHEN** a draft plan has no response for a missed KPI
- **THEN** it is not offered for approval until the response is added

#### Scenario: Response from another window
- **WHEN** a plan reuses a response written for an earlier window's snapshot
- **THEN** it does not count for the current snapshot

#### Scenario: Unknown KPI does not starve the plan
- **WHEN** the last snapshot has CI pass rate unknown
- **THEN** a scoped step to restore the CI read, or a typed reason, satisfies the response and the plan's other work proceeds

#### Scenario: Response planned but not applied
- **WHEN** the item named in a KPI response does not finish in the window
- **THEN** the response is recorded as planned, not executed or verified

#### Scenario: Improvement without proof
- **WHEN** the named item finishes and the KPI improves only because of unrelated merges or a changed target
- **THEN** the response is executed but not verified

#### Scenario: Named item among mixed samples
- **WHEN** the named item's runs are among the window's samples, unrelated work also improved CI, and no discriminating link exists for the item
- **THEN** the response is executed with observed improvement, and verified effect is unknown

#### Scenario: Verified effect
- **WHEN** the named item fixed a flaky test and the recorded runs show that test failing before the item and passing on every run after it, on otherwise unchanged inputs
- **THEN** the response records verified effect with that evidence

#### Scenario: Review outcomes per seat
- **WHEN** engineer-learning recorded a review outcome for seat 2's item before the cutoff and none for seat 3's item
- **THEN** seat 2's row carries that outcome with its receipt and seat 3's row records it as unknown, with no score

#### Scenario: Repeated owner-held carry
- **WHEN** an item owned by seat 2 carried in two windows because it waited on the owner both times
- **THEN** the response names it as owner-held with the hold as its blocker, not as seat 2's failure

### Requirement: The next plan learns from the last sprint
The close SHALL write the sprint's KPI snapshot and, for projects in scope under the owner's decision (by default the existing knowledge cohort), a retro through the knowledge layer. The next plan SHALL present them, and the lesson states SHALL follow the knowledge layer (presented, cited, applied only when verified). An absent, failed or stale retro SHALL be recorded as such and never presented as current.

#### Scenario: Project out of scope
- **WHEN** a project is not in the retro scope
- **THEN** its close writes the KPI snapshot and no retro, and the next plan presents the KPI snapshot

#### Scenario: Stale retro
- **WHEN** the only retro available is older than the evidence it would inform
- **THEN** it is marked stale and the plan does not treat it as current

### Requirement: Speculative draft reconciled at close
The next plan SHALL be drafted at a lead time before the window ends as an immutable speculative revision with a cutoff. At the terminal close, one atomic reconciliation over the final KPI snapshot, retro and carried items SHALL produce a versioned delta. An unchanged draft's approved orders MAY start; a material change SHALL supersede the draft with a new revision that needs its own approval, and an approval of a superseded revision SHALL authorize nothing. A lesson SHALL count as applied only when a plan item cites it and its outcome is verified. An unapproved proposal SHALL be withdrawn at its window's end and re-drafted on fresh evidence.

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
Partial start SHALL be off unless the owner turns it on for the project, and SHALL NOT be implied by issue-filing or sprint-plan permits. When on, an item SHALL start only if its class is auto-approvable and not never-auto-approve, it has no dependency on an unapproved item, its scope and risk are within its own bound, budget and caps are proven and its action-specific execution authority is in force (merge consent is not a substitute), and it SHALL pass admission at the effect. Items that do not qualify SHALL stay pending, bound to the exact immutable revision; a later owner approval of a held item within the same live window SHALL start it only after reconciliation against the current state and a fresh admission, and new material scope SHALL need a new revision. No held item SHALL start after its window ends, and no approval SHALL apply retroactively. Missing settings or unknown evidence SHALL mean no effect; with zero eligible items the window SHALL stay boundary pending and be finalized missed at its logical end unless a plan is authorized before then.

#### Scenario: Setting off
- **WHEN** a mixed feature and bug plan is unapproved at the boundary and partial start is off
- **THEN** nothing starts; the window waits on the owner and is finalized missed at its logical end unless the plan is approved before then

#### Scenario: Dependency on a feature
- **WHEN** partial start is on and a bug item depends on an unapproved feature item
- **THEN** the bug item does not start

#### Scenario: Consent expires mid-window
- **WHEN** a partially started item's consent expires
- **THEN** it stops at its next effect and nothing new starts under it

#### Scenario: Held feature approved mid-window
- **WHEN** partial start began with a bug item and the owner approves the held feature item while the window is still running
- **THEN** the feature starts only after reconciliation and a fresh admission

#### Scenario: Held feature approved after close
- **WHEN** the owner approves the held feature item after the window has closed
- **THEN** it does not start in that window; it becomes a carry-over reference for the next plan

#### Scenario: Revocation during a possibly-sent effect
- **WHEN** execution authority is revoked while a started item's effect may have been sent
- **THEN** nothing new starts, and the possibly-sent effect is reconciled before any further action

#### Scenario: Duplicate scheduler visits
- **WHEN** two scheduler visits reach the same boundary
- **THEN** the window's fenced claim lets only one start anything

### Requirement: Carry-over as referenced lineage
The terminal close receipt SHALL write, in the same transaction, one durable carry-over reference per unfinished item, unique per tenant, project, origin window and canonical work id, whether or not a next window can start. A reference SHALL transfer nothing: an open PR, in-flight run or possibly-sent effect SHALL stay owned by its original claim. The lifecycle handoff (T11) SHALL run only when the target is a started Sprint and the old claim is relinquished or terminal, atomically with the dispatch-guard claim transfer, and SHALL be idempotent. Re-dispatch of the same canonical work SHALL be refused while the original claim lives. A carried item that merges or ends legitimately SHALL mark its reference fulfilled, and a fulfilled reference SHALL NOT be eligible for another run. The origin window's miss SHALL stay immutable; a carried item landing later SHALL be recorded once as a carried fulfillment, SHALL NOT satisfy a new window's new-work floor and SHALL NOT be counted in two windows. The next plan SHALL record a reason for keeping, reshaping or dropping each reference, and that decision SHALL NOT by itself close a PR or widen authorized scope.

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
- **THEN** the carry-over reference stays on record and no handoff happens until a started Sprint exists and the old claim is terminal

#### Scenario: Replayed close
- **WHEN** the close is replayed after a crash
- **THEN** the references are found by key and none is written twice

#### Scenario: Duplicate handoff
- **WHEN** two workers attempt the same handoff
- **THEN** one transition is recorded and the other does nothing

#### Scenario: Late merge across missed windows
- **WHEN** a carried PR merges while the next two windows are missed
- **THEN** its reference is fulfilled and never run again, it is recorded once as a carried fulfillment, not as new work, and the origin window's miss is unchanged

#### Scenario: Drop with a reason
- **WHEN** the next plan drops a carried reference
- **THEN** the reason is recorded and the PR stays as it is

### Requirement: Replies are projections of receipts
A reply reflecting the answer's current receipts SHALL be attempted within one scheduler tick of the answer and of each later receipt change, with recovery on failure, through the owner's existing channel preferences; the attempt SHALL NOT claim an effect that has not been verified. Each owner answer SHALL bind to its exact tenant, project, question, answer revision and consumer, with acceptance and effect receipts written by the real consumer. The owner SHALL be shown accepted, queued (with plan and date only when scheduled), in progress, done (only on a verified terminal effect), failed, unknown (possibly sent, being reconciled), needs a choice, can't, or withdrawn. An unknown effect SHALL be reconciled before any retry and never replayed; replies SHALL go through a durable de-duplicated outbox; a queued answer SHALL get a second reply on any terminal outcome. An older revision, another project's answer or an old answer SHALL NOT act.

#### Scenario: Crash after the effect
- **WHEN** the consumer crashes after acting and before writing its effect receipt
- **THEN** the state is unknown, it is reconciled against the external system, the effect is not repeated, and the reply reflects the reconciled outcome

#### Scenario: Queued plan superseded
- **WHEN** an answer was queued for a plan that is then superseded
- **THEN** the owner receives a withdrawn reply saying what happened

#### Scenario: Free-text instruction
- **WHEN** the owner answers "Commit the example file" and no typed option matches
- **THEN** the owner receives an inert clarifying offer quoting the answer, and nothing executes

#### Scenario: Reply attempt and recovery
- **WHEN** an answer is accepted and the first reply attempt fails to send
- **THEN** the reply is retried from the outbox without duplication, and the owner's channel preferences are kept

#### Scenario: Owner edits or revokes an answer
- **WHEN** the owner edits or revokes an answer before its effect
- **THEN** the old revision does not act, and the reply reflects the new revision or the revocation

#### Scenario: Missing consumer
- **WHEN** the answer asks for something no consumer supports
- **THEN** the reply is can't, with why and what the owner can do

### Requirement: Merge and ready are separately authorized
Only an authenticated typed option bound to the exact tenant, project, repo, PR number, full head SHA and current answer revision SHALL be actionable for a merge; a missing asked head SHALL never match. At the effect the consumer SHALL re-check owner authority, risk, reviews at the head, CI, branch protection, merge consent and admission, and a head or authority change SHALL invalidate the answer. Marking a draft ready SHALL be a separate effect, authorized explicitly, never a side effect of a denied or merely permitted merge. Receipts SHALL distinguish ready-only from merged, and human or foreign PRs SHALL be untouched.

#### Scenario: Authorized ready and merge succeed
- **WHEN** the owner's typed option authorizes ready and merge for a crew-approved draft PR at its current full head, and every re-check passes
- **THEN** the PR is marked ready and merged through the gate, the receipts record both effects, and the reply says done with a link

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
