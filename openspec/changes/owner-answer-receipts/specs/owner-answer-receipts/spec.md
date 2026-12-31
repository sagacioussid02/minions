## ADDED Requirements

### Requirement: Explicit sprint close release
The release resolver SHALL recognize only a complete explicit affirmative answer
of the owner for the exact scoped filed release question and SHALL NOT infer
unconditional release from additional or conditional prose. Other independent
planning release grounds SHALL remain unchanged.

#### Scenario: Conditional affirmative is not authority
- **WHEN** a scoped owner answers `release only if tests pass`
- **THEN** the answer does not release planning via the owner-release predicate
- **AND** independently verified or drained predecessors still follow their own rules

### Requirement: Scoped revisioned answer and bounded clarification
Decisions and Crew Room SHALL share an authorized, atomic, idempotent answer
command using exact question revision and canonical scope. The episode SHALL allow
two follow-ups at most, with at most one crew clarification and an explicit owner
answer/reply in the final slot. A fresh linked question SHALL be deduplicated and
require a still-blocked current work item after cap. Answer and effect history
SHALL remain immutable.

#### Scenario: Rival tabs and follow-up cap
- **WHEN** rival owner commands target the same revision or two concurrent follow-ups race for the last turn
- **THEN** the same logical command returns its first receipt and only one competing mutation succeeds
- **AND** no more than two follow-ups or one crew clarification are accepted

#### Scenario: Context must not consume the final answer slot
- **WHEN** the owner answers and adds one contextual follow-up
- **THEN** a second context-only turn is refused without changing the revision
- **AND** the last slot remains available for an explicit answer

### Requirement: Consumer-owned effect receipt
Every applied answer effect SHALL be recorded by the code path that actually
consumes the exact answer revision with typed scope, outcome and resolvable
causal evidence. Answer acceptance SHALL NOT imply consumption. A definite
consumer failure SHALL carry its typed reason; unknown or pending consumption
SHALL remain waiting. Local writes SHALL be atomic and external effects SHALL
be reconciled idempotently before retry. All authorization gates SHALL remain in force.

#### Scenario: Accepted answer with no effect
- **WHEN** an owner answers but the consumer has not persisted evidence of an effect
- **THEN** the answer is waiting, not applied
- **AND** no receipt is manufactured from prose or acceptance status

#### Scenario: Replayed consumption
- **WHEN** a consumer retries the same authorized effect after a restart
- **THEN** it reconciles the exact effect or returns the original receipt without duplicating work

### Requirement: Shared truthful receipt projection
Only after consumer-backed effect receipts exist SHALL Decisions and Crew Room
present the same scoped receipt and verified link, distinguishing waiting,
applied, could-not-apply and unavailable evidence. Free chat SHALL NOT authorize
any action. Unproven or foreign scope SHALL NOT be exposed.

#### Scenario: Prior revision or wrong project
- **WHEN** a new answer exists or a viewer requests another project's receipt
- **THEN** a prior effect is shown only as its own authorized historical revision
- **AND** foreign or unreadable data cannot appear as current applied work
