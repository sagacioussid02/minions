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

### Requirement: Typed scoped merge answers become grants, never prose replay (amendment, A5)

An owner's merge answer SHALL become a grant only on a typed merge ask that enumerates its targets (repo id, PR number and node id, full head SHA, action merge) under an immutable set digest. The grant SHALL be parsed once at filing against that ask's closed affirmatives. It SHALL bind tenant, project id, repo id, owner id, question id and revision, consent generation, the set digest and an `expires_at` that is the earlier of 24 hours and any existing authority's expiry. Owner-self phrasing SHALL record `owner_self` with no grant. Prose to any other kind of question SHALL stay advice. The legacy merge-answer path SHALL produce no grant and no merge, historical answers SHALL never be replayed, and legacy rows SHALL be marked `legacy_answer_unverified` and never converted. The legacy changes-requested and close effects SHALL keep working until a typed equivalent replaces each one, but only on a fresh, currently scoped ask: the exact current repo, project and PR, the full current head SHA, and the current owner's authorization. Any other answered row SHALL be marked `legacy_answer_unverified`, with a new scoped question and no replay. A hold SHALL stay a no-op. A merge grant SHALL never close a PR. The consumer SHALL claim each (grant, target) once by compare-and-set, recheck every binding under the row lock, and merge only through the existing crew-merge path, with no direct merge. The consumer MAY undraft a PR the crew itself opened, under existing authority, recording that as a separate receipt; it SHALL NOT undraft any other PR. It SHALL persist the claim and attempt before the call, recheck grant revision, expiry, revocation, repo access, consent, current head and existing gates immediately before both an own-draft undraft and the merge dispatch inside the existing stop and attempt fence, and hold no database transaction across a GitHub call. It SHALL project one logical outcome per target from append-only A3 events, typed `accepted_pending`, `applied` (only with a verified merge commit and causal evidence that this consumer's call made it), `already_merged_externally`, `attribution_unknown`, `could_not_apply`, `declined` or `no_effect`. Every outcome SHALL be shown on the question, and the UI SHALL never show a grant as success.

#### Scenario: A typed scoped yes
- **WHEN** the owner accepts a typed merge ask for one PR at its exact head, and every merge gate passes
- **THEN** the crew-merge path merges it and the question shows `applied` with the merge commit

#### Scenario: Owner-self or the wrong kind
- **WHEN** the owner writes "I'll merge it", or answers yes to a question of another kind
- **THEN** no grant is filed, and the question shows `owner_self` or `wrong_kind`

#### Scenario: A short SHA or a swapped repo
- **WHEN** an ask names a short SHA, or another repo or project with the same PR number
- **THEN** filing refuses and no grant exists

#### Scenario: The head moves, or the grant expires or is revoked
- **WHEN** the head moves while the grant is pending, the grant expires, or it is revoked before the merge call
- **THEN** the target ends `could_not_apply` with that reason, and nothing is re-scoped

#### Scenario: A draft or failing check
- **WHEN** a target PR is a draft or has a failing or missing check
- **THEN** the target shows `accepted_pending` with a typed reason and the next actor
- **AND** if the PR is the crew's own draft, the consumer may undraft it under existing authority with its own undraft receipt, and attempts the merge only after CI finishes at the resulting head; a draft the crew did not open is never undrafted

#### Scenario: A stale worker or a duplicate dispatch
- **WHEN** two workers or sweeps consume the same grant
- **THEN** one claim wins, and the other returns the existing receipt

#### Scenario: A crash after a possible merge
- **WHEN** the worker dies after a merge call whose result is unknown, or the PR was merged by hand
- **THEN** recovery reconciles the exact PR, head, merge commit and causal action evidence, records `applied` only with causal evidence, `already_merged_externally` for a merge it did not make, or `attribution_unknown` with the next actor, and never replays the call

#### Scenario: A partial set or a cross-tenant set
- **WHEN** one target of a set fails, or a set names a PR of another tenant
- **THEN** only that target holds and each member shows its own result, and a cross-tenant set is refused at filing

#### Scenario: The receipt store is unavailable
- **WHEN** a receipt cannot be written or read
- **THEN** the question shows waiting or unverified, never applied

#### Scenario: Toffoli
- **WHEN** qxplore #61, #62 and #63 are reconciled
- **THEN** each shows `legacy_answer_unverified`, `head_missing` or `draft_or_no_checks` as it applies, the Dec 30 "merge it" is never replayed, and a merge happens only after one new typed, scoped ask that Sidd answers, with a receipt per PR

#### Scenario: Revocation or expiry after the claim
- **WHEN** the grant is revoked or expires, the owner or authority changes, or consent is withdrawn after the claim, while CI runs, or immediately before dispatch
- **THEN** the fence refuses before the undraft or merge call and records a refusal before dispatch, distinct from an in-flight outcome

#### Scenario: A verified merge SHA after a timeout
- **WHEN** the merge call times out and the PR later shows a merge commit with no causal evidence from this attempt
- **THEN** the target records `attribution_unknown` with the next actor, not `applied`

#### Scenario: Changes requested and close on a fresh, scoped ask
- **WHEN** the owner answers a fresh ask, bound to the exact current repo, project, PR and full head and authorized by the current owner, with written feedback or an explicit close, before typed equivalents exist
- **THEN** the changes-requested repair or the close happens, and no merge grant is issued

#### Scenario: A stale, prefix-only or missing head on a legacy answer
- **WHEN** a legacy answered row has a short or prefix-only head, no asked head, a head that no longer matches, or no current owner authorization
- **THEN** nothing is closed or repaired from it, the row shows `legacy_answer_unverified`, and a new scoped question is asked
- **AND** historical effects already applied stay immutable

#### Scenario: Undraft and merge stay separate
- **WHEN** the consumer undrafts the crew's own PR and later merges it
- **THEN** two receipts exist, and the undraft receipt is never overwritten by the merge outcome
