## ADDED Requirements

### Requirement: The cause is diagnosed before the fix

Before any runtime change ships, the two decision ids observed on Dec 31 SHALL be examined read-only, and the cause SHALL be named as a duplicate mint, a payload overwrite (naming the writer) or reader drift, with the digests of each stored copy and the field each surface read.

#### Scenario: Reader drift only
- **WHEN** S0 shows the stored snapshot fields did not change and only the rendered field differed
- **THEN** the fix is R3, the one reader, and R2 ships as a guard only

### Requirement: One immutable approval snapshot, write-once while pending

At mint, the store SHALL write one snapshot (goal, rationale, items with order and subtasks, risks, discussion, provenance) with a sha256 digest and revision 1. While the decision is pending, no writer (`save`, `mark_pending`, the `expire_pending` patch, web mutations, the JSON store, replan) SHALL change the snapshot or any payload copy of it. A snapshot field absent or null at mint SHALL NOT be filled by a later save. A refused attempt SHALL be logged.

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

Home, Decisions, Sprint, the executor and the lifecycle sweep SHALL render the proposal from the snapshot by decision id and revision. Approval SHALL be a compare-and-set on tenant, project, decision id, revision, snapshot digest and pending status, and execution SHALL consume that exact snapshot.

#### Scenario: Three surfaces, one id
- **WHEN** Home, Decisions and Sprint show the same pending decision
- **THEN** all three render the same goal text from the same revision

#### Scenario: A stale approval
- **WHEN** the owner approves a card rendered at revision 1 after revision 2 exists
- **THEN** the approval refuses with a typed stale-revision reason and nothing executes

### Requirement: Supersession mints a new revision

An explicit replan, including #827 supersession, SHALL mint a new decision id or revision. The superseded ask SHALL stay auditable, and approvals of it SHALL refuse. Cadence, consent and authority SHALL be unchanged.

#### Scenario: A replan during a pending approval
- **WHEN** a replan runs while the owner has the old card open
- **THEN** the replan produces a new revision or id, the old card's approval refuses, and the old snapshot is unchanged
