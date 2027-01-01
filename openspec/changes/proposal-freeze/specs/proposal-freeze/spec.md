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

Home, Decisions, Sprint, the executor and the lifecycle sweep SHALL render the proposal from the snapshot by decision id and revision. Approval SHALL be a compare-and-set on tenant, project, decision id, revision, snapshot digest and pending status on every approval path (the generic HQ route, the CLI and approval service, and any existing authorized auto-approval), refusing a missing or mismatched binding before enqueue. Execution SHALL verify the exact accepted snapshot and approval link, never a recomputed live plan, and SHALL never replay dispatched work. This approval binding SHALL apply to sprint proposals only; the generic approve route SHALL keep serving dossier and other non-sprint controls unchanged. A legacy row with a missing or contradictory snapshot field SHALL NOT be rebuilt and executed. A consistent pending legacy row without an exact approval binding SHALL NOT be treated as approved by backfilling a digest: the owner approves a new versioned snapshot, or an existing independently authorized auto-policy creates its own typed binding. The fence SHALL run in shadow until every scoped producer, reader and approval path enforces it, old clients or workers SHALL NOT bypass it once enforced, and a rollback SHALL NOT reinterpret an old approval. A default-yes or initiative binding SHALL also bind that route's current independent authorization; a digest is not consent.

#### Scenario: Three surfaces, one id
- **WHEN** Home, Decisions and Sprint show the same pending decision
- **THEN** all three render the same goal text from the same revision

#### Scenario: An empty-body approve
- **WHEN** the generic HQ approve route receives no revision or digest
- **THEN** it refuses before anything is enqueued

#### Scenario: A consistent legacy row with no binding
- **WHEN** a pending legacy row's copies agree but it has no exact approval binding
- **THEN** no digest is backfilled onto the old card, and it executes only after the owner approves a new versioned snapshot or an existing authorized auto-policy binds it

#### Scenario: A mixed old client
- **WHEN** an old client or worker approves without a revision and digest after the fence is enforced
- **THEN** the approval refuses before enqueue

#### Scenario: A dossier control is unaffected
- **WHEN** the generic approve route serves a dossier or other non-sprint control
- **THEN** its behaviour is unchanged by this fence

#### Scenario: A legacy row that disagrees
- **WHEN** a pending legacy row's column and payload copies disagree
- **THEN** nothing executes from it, and the owner gets a new scoped ask

#### Scenario: A stale approval
- **WHEN** the owner approves a card rendered at revision 1 after revision 2 exists
- **THEN** the approval refuses with a typed stale-revision reason and nothing executes

### Requirement: Supersession retires safely, in two kinds

A withdrawal-only supersession, including #827's pre-knowledge supersession, SHALL retire a pending ask with a pending-only compare-and-set even when the repo is unreadable, SHALL mint nothing, and SHALL leave the replacement to the next scheduled planning run. An explicit replacement replan SHALL atomically retire the old ask and mint a new decision id or revision, or do neither on failure. In both, if the approval CAS commits first, the accepted snapshot and work orders SHALL stay valid and the withdrawal or replan of that ask SHALL refuse unless a separately authorized cancellation or revision runs; if the retirement commits first, the old approval and any enqueue from it SHALL refuse. No proposal SHALL resurrect or silently withdraw approved work. The superseded ask SHALL stay auditable, and approvals of it SHALL refuse. Cadence, consent and authority SHALL be unchanged.

#### Scenario: #827 withdrawal on an unreadable repo
- **WHEN** the lifecycle sweep supersedes a pending pre-knowledge proposal and the repo cannot be read
- **THEN** the ask is retired pending-only with no new proposal minted, it no longer blocks planning, and the next scheduled planning run proposes the replacement

#### Scenario: Supersession commits first
- **WHEN** a replacement replan commits while the owner has the old card open
- **THEN** the replan produces a new revision or id, the old card's approval refuses with nothing enqueued, and the old snapshot is unchanged

#### Scenario: Approval commits first
- **WHEN** the owner's approval CAS commits before a concurrent replan
- **THEN** the approved snapshot and its work orders stay valid, and the replan of that ask refuses

#### Scenario: Supersession transaction fails
- **WHEN** an explicit replacement replan's retire-and-mint transaction fails partway
- **THEN** neither the retirement nor the new revision exists, and the old ask is unchanged

#### Scenario: A stale save after supersession
- **WHEN** a stale whole-record save of a superseded or approved ask runs
- **THEN** the ask is not reopened and its snapshot is unchanged
