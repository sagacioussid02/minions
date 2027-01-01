## ADDED Requirements

### Requirement: The cause is diagnosed before the fix

Before any runtime change ships, the two decision ids observed on Dec 31 SHALL be examined read-only, and the cause SHALL be named as a duplicate mint, a payload overwrite (naming the writer) or reader drift, with the digests of each stored copy and the field each surface read.

#### Scenario: Reader drift only
- **WHEN** S0 shows the stored snapshot fields did not change and only the rendered field differed
- **THEN** the fix is R3, the one reader, and R2 ships as a guard only

### Requirement: One immutable approval snapshot, write-once while pending

At mint, the store SHALL write one snapshot (canonical tenant, project and repo, risk, type, sprint, goal, rationale, items with order and subtasks, risks, discussion, provenance, and every execution-affecting constraint and target) with revision 1 and a versioned, server-derived digest over the complete canonical snapshot that is independent of mutable operational status. While the decision is pending, no writer (`save`, `mark_pending`, the `expire_pending` patch, web mutations, the JSON store, replan) SHALL change the snapshot or any payload copy of it. A snapshot field absent or null at mint SHALL NOT be filled by a later save. A refused attempt SHALL be logged. After approval, rejection or supersession the snapshot and its receipts SHALL stay immutable, and no stale save SHALL restore or reopen the ask.

#### Scenario: A whole-record save of a pending decision
- **WHEN** a stale copy of a pending decision with a changed summary and plan is saved
- **THEN** the stored snapshot, its digest and every payload copy are unchanged, and the attempt is logged

#### Scenario: mark_pending with a snapshot key
- **WHEN** `mark_pending` is called with a key that belongs to the snapshot
- **THEN** the call is refused and nothing is written

#### Scenario: A null plan first, a plan later
- **WHEN** a pending decision was minted with no plan and a later save carries one
- **THEN** the later plan is not written into the pending decision's snapshot

#### Scenario: Operational progress still moves
- **WHEN** a lifecycle mark, engineer dispatch or task state changes on a pending decision
- **THEN** it is written outside the snapshot, and the digest is unchanged

### Requirement: One reader, and approval bound to what was shown

Home, Decisions, Sprint, the executor and the lifecycle sweep SHALL render the proposal from the snapshot by decision id and revision. Approval SHALL be a compare-and-set on tenant, project, decision id, revision, snapshot digest and pending status on every approval path (the generic HQ route, the CLI and approval service, and any existing authorized auto-approval), refusing a missing or mismatched binding before enqueue. Execution SHALL verify the exact accepted snapshot and approval link, never a recomputed live plan, and SHALL never replay dispatched work. A legacy row with a missing or contradictory snapshot field SHALL NOT be rebuilt and executed; it gets a shadow comparison and, on disagreement, a new scoped ask.

#### Scenario: Three surfaces, one id
- **WHEN** Home, Decisions and Sprint show the same pending decision
- **THEN** all three render the same goal text from the same revision

#### Scenario: An empty-body approve
- **WHEN** the generic HQ approve route receives no revision or digest
- **THEN** it refuses before anything is enqueued

#### Scenario: A legacy row that disagrees
- **WHEN** a pending legacy row's column and payload copies disagree
- **THEN** nothing executes from it, and the owner gets a new scoped ask

#### Scenario: A stale approval
- **WHEN** the owner approves a card rendered at revision 1 after revision 2 exists
- **THEN** the approval refuses with a typed stale-revision reason and nothing executes

### Requirement: Supersession mints a new revision

An explicit replan, including #827 supersession, SHALL atomically retire the old ask and mint a new decision id or revision, with one deterministic winner against a concurrent approval. The superseded ask SHALL stay auditable, and approvals of it SHALL refuse. Cadence, consent and authority SHALL be unchanged.

#### Scenario: A replan during a pending approval
- **WHEN** a replan runs while the owner has the old card open
- **THEN** the replan produces a new revision or id, the old card's approval refuses, and the old snapshot is unchanged

#### Scenario: A stale save after supersession
- **WHEN** a stale whole-record save of a superseded or approved ask runs
- **THEN** the ask is not reopened and its snapshot is unchanged
