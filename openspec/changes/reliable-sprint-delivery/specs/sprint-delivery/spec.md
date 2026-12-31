# Sprint delivery

## ADDED Requirements

### Requirement: Approved sprint contract and canonical lifecycle
A tenant sprint SHALL have one stable identity per project window and an immutable approved plan revision with an outcome, checklist, measurable KPIs, scope and evidence references. Dossier, sprint execution, infrastructure, and merge decisions SHALL retain independent authority. Lifecycle receipts SHALL be tenant-scoped and remain distinguishable from queue attempts, GitHub state and cost records.

#### Scenario: Dossier decision is unanswered
- **WHEN** repo analysis is complete and contains enough evidence to plan
- **THEN** one draft can be produced while dossier merge remains pending
- **AND** execution and dossier merge require their own existing authorization

#### Scenario: A material edit follows approval
- **WHEN** scope or risk changes after the plan was approved
- **THEN** the previous approval is not permission to execute that revision
- **AND** historical decisions preserve the original approved facts

### Requirement: First planning either drafts or requests actionable input
First planning SHALL use verified repository evidence even when optional onboarding fields are blank. A material evidence deficit SHALL create a typed blocked state that names the next actor and action, not a successful completed-plan receipt. A valid new input revision SHALL make an eligible first draft due by the next healthy tick without duplicating claimed work or bypassing backoff.

#### Scenario: Small but usable repository
- **WHEN** the repo has enough evidence for useful independent work and no launch brief
- **THEN** the crew drafts grounded work without asking for an unnecessary brief

#### Scenario: Empty or unreadable repository
- **WHEN** the repo is truly empty or its evidence cannot be read
- **THEN** missing intent and unreadable evidence are distinct blockers
- **AND** the crew asks only for input the owner can actually provide, without inventing work

#### Scenario: Two saves and a scheduler restart
- **WHEN** two valid brief revisions race with a pending weekly slot and a restart
- **THEN** exactly one eligible first-draft job reflects the latest committed input
- **AND** any existing active lease or retry delay is preserved

### Requirement: A blocked item cannot freeze the next sprint
The agreed boundary SHALL open one new planning opportunity in both launch and normal cadence. A previous sprint's open PR SHALL NOT by itself prevent drafting the next sprint. Independent work SHALL start after separate approval with verified capacity and current gates. Prior work SHALL remain traceable to its original sprint and not be silently cloned, canceled or reassigned.

#### Scenario: Older PR needs the owner and a worker restarts
- **WHEN** Sprint 1 has an owner-gated PR at the Sprint 2 boundary and a worker restarts
- **THEN** exactly one Sprint 2 draft is created on time
- **AND** once separately approved, independent work starts within the remaining capacity
- **AND** Sprint 1's owner action remains visible without a duplicate PR or nudge

#### Scenario: No independent capacity is safe
- **WHEN** the next plan contains work overlapping a live old claim, or the project has no verified remaining capacity
- **THEN** scheduler and worker both exclude conflicting claims and state the specific hold
- **AND** the system does not use the prior PR as a blanket excuse to hide otherwise eligible work

#### Scenario: A proposal is still waiting, or a boundary was missed
- **WHEN** a prior draft still awaits approval or multiple boundaries elapse during an outage
- **THEN** missed opportunities are recorded and the existing proposal is not duplicated or auto-approved
- **AND** recovery does not dispatch obsolete windows in a burst

#### Scenario: External write outcome is ambiguous
- **WHEN** a worker loses its lease after requesting a GitHub write and before committing the result
- **THEN** a new worker reconciles the persisted operation against GitHub before retrying
- **AND** if the outcome cannot be proven, only that item is held with a named next action

### Requirement: Completion is measured against evidence
The crew SHALL report the approved delivery checklist, including deviations, separately from the outcome, delivery, quality, continuity, cost/reliability and learning KPIs. Every KPI SHALL have a met, missed or unverified verdict linked to a stable cutoff and actual evidence. An unresolved high/critical finding SHALL prevent a passing security gate. An independently verified useful merge SHALL be required to pass delivery.

#### Scenario: Tiny useful change and a late merge
- **WHEN** a small reviewed fix passes its behavior check before the cutoff and another PR merges after it
- **THEN** the small fix may count as meaningful and the late PR stays linked to the original sprint as a dated addendum
- **AND** neither is counted twice or credited to an earlier cutoff retroactively

#### Scenario: No security integration or unreliable inputs
- **WHEN** a dependency scan is unavailable, or ledger attribution for the sprint is incomplete
- **THEN** the relevant measure is unverified and the evidence gap is named
- **AND** the failure is not replaced by a zero count or a passing average

#### Scenario: A lesson must be applied
- **WHEN** the prior sprint recorded a repeat failure
- **THEN** the next approved plan links one change to a test, checklist, or agreement
- **AND** learning passes only when use and the recurrence check can be shown

### Requirement: Owner reminders are tied to actionable blockers
Reminders SHALL be bounded, durable, scoped to the exact action and decision revision and sent only through an authorized configured route. Resolution, supersession or escalation SHALL stop reminders for that revision. Lack of response SHALL NOT grant approval.

#### Scenario: Reminder races with resolution
- **WHEN** an approval or PR head changes while a reminder is due
- **THEN** the sender checks current eligibility and suppresses a stale nudge where delivery has not begun
- **AND** a crash with uncertain delivery does not cause repeated sends without reconciliation
