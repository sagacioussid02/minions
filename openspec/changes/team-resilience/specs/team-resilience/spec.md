## ADDED Requirements

### Requirement: One scoped, honest project picture
Every crew role that acts on a project SHALL read the same project picture, bound to the tenant, the stable project and repo ids, the observed default head SHA, each PR's head and base SHAs and check suites, and each fact's read time, generation and read outcome. A missing, partial, truncated, unreadable, inaccessible or unconfigured fact SHALL NOT be read as passing, zero or no work. A role's short rendering SHALL NOT drop an affected item or state health it did not read, and any decision SHALL fetch the full scoped facts.

#### Scenario: Two PRs see main's failure
- **WHEN** the observed default head fails a pinned check and a PR fails the same check with the same private failure id
- **THEN** the PR's reviewers and its fix loop receive a picture that shows the default head failing that check

#### Scenario: Knowledge baseline reused
- **WHEN** a project is in the knowledge cohort
- **THEN** the picture takes its slow-moving project facts from the pinned knowledge baseline, records that baseline's id and generation, and adds only live facts

#### Scenario: No CI is not passing
- **WHEN** a project has no CI configured
- **THEN** its head checks read as not configured, never as success

#### Scenario: No cross-scope effect
- **WHEN** another tenant has a project with the same slug, or another repo has a PR with the same number
- **THEN** no fact, failure id, concern or hold crosses between them

### Requirement: Failure identity and counting
The system SHALL identify a failure by a private, typed, complete failure id built from the relevant structured failure evidence (for example failing test node ids with the pinned workflow and check, a dependency resolver's conflicting package, ranges and platform, or a diagnostic code and subject), never from raw output or timing, kept in tenant-scoped records separate from the redacted public display key, and compared by one generic detector rather than a detector per failure kind. It SHALL count unique durable attempts, not observations. A failure with no structured cause evidence SHALL be an unknown identity that never proves two failures are the same.

#### Scenario: One failure polled five times
- **WHEN** one failing attempt is observed five times
- **THEN** it counts once and no repeat concern opens

#### Scenario: Five real failures
- **WHEN** five unique attempts fail with one private failure id within 24 hours
- **THEN** a `same_failure` observation is recorded

#### Scenario: Fallback identity is unknown
- **WHEN** two attempts fail in the same step with no structured cause evidence
- **THEN** their identity is unknown and no `same_failure` observation is recorded from them

#### Scenario: Repeated dependency conflict without tests
- **WHEN** three unique install attempts fail with the same dependency conflict (same package, ranges and platform) and no test ids
- **THEN** they share one private failure id and a `same_failure` observation is recorded

#### Scenario: Different failure in the same step
- **WHEN** one install attempt fails on a dependency conflict and another in the same step fails on a missing fixture
- **THEN** their private failure ids differ

#### Scenario: Distinct parameterized tests stay distinct
- **WHEN** two attempts fail on different parameterized cases of one test function
- **THEN** their private failure ids differ even if their redacted display keys match

### Requirement: Correlation is a hypothesis; matching is not causation
The same pinned workflow and check failing with the same private failure id on a fresh read of the observed default head SHALL corroborate a shared failure only. The system SHALL state that the default branch caused a given PR's failure only when the PR's pinned evidence establishes it (its base includes the failing head, its diff does not touch the failing test or the code under it, and its failure matches) or by a controlled comparison (the PR's same pinned check on a verified comparable tree with only the base moved to the fixed head) or an independently traced artifact. A later pass after the PR's head, workflow, configuration or dependencies also changed SHALL be treated as correlation, not cause. Otherwise it SHALL keep a hypothesis, and no repair, close or main-cause framing SHALL rest on matching ids alone.

#### Scenario: Same label, different workflow
- **WHEN** two PRs fail checks with the same name from different workflows or bases, or the default-head read is stale
- **THEN** no main cause is asserted

#### Scenario: Same test, different cause
- **WHEN** a PR changes a test that also fails on the default head for a different assertion
- **THEN** a shared failure is corroborated but no main cause is asserted for that PR

#### Scenario: Causation shown by a controlled comparison
- **WHEN** the PR's same pinned check, on its unchanged head, workflow and dependencies with only the base moved to the fixed default head, now passes
- **THEN** the default branch is recorded as the cause of that PR's failure

#### Scenario: A later pass with other changes
- **WHEN** the PR passes after main's fix but its head, workflow or dependencies also changed
- **THEN** no cause is recorded; the link stays a hypothesis

### Requirement: Detect by six shapes, with reasons
The system SHALL detect with six shape detectors (no progress, same failure, correlated failure, said vs did, unconsumed owner input, churn), with no LLM. A failure the shapes do not see SHALL be treated as unknown, not as covered. `no_progress` SHALL classify why nothing shipped and SHALL separate crew failure from an overdue owner decision, an owner pause or hold, an explicit non-delivery goal or read-only onboarding, a budget or permission stop, verified-empty work, and stale or unreadable inputs. Delivery SHALL be judged against cadence and KPI evidence, not PR count.

#### Scenario: Approved work not delivered
- **WHEN** an approved deliverable is due and no verified delivery has merged
- **THEN** a `no_progress` observation is recorded as a crew failure with its reason

#### Scenario: Owner pause is not a failure
- **WHEN** the owner has paused the project or it is in read-only onboarding
- **THEN** no `no_progress` concern opens

#### Scenario: Paused project with a critical finding
- **WHEN** an owner-paused project has an independently verified hard-security or said-vs-did finding
- **THEN** the finding is recorded and shown, and no action the pause does not allow is taken

#### Scenario: Waiting on the owner
- **WHEN** nothing ships because a proposal awaits the owner's approval
- **THEN** the observation is labelled waiting on the owner, not crew failure

#### Scenario: Unreadable is unknown
- **WHEN** the inputs for a project cannot be read
- **THEN** an unknown concern opens, and the project is reported neither healthy nor stuck

#### Scenario: Filler is not delivery
- **WHEN** only docs-only or tests-only merges landed against a feature deliverable
- **THEN** they do not count as delivery

#### Scenario: Free-text answer fell to a default
- **WHEN** an owner answer matched no option and the default applied
- **THEN** an `unconsumed_owner_input` observation is recorded

#### Scenario: Duplicate PRs
- **WHEN** two open crew PRs from one order touch overlapping files
- **THEN** a `churn` observation is recorded

### Requirement: One canonical concern per cause
The system SHALL link observations to one canonical concern per tenant, project, repository (for a repo-specific cause) and cause, and only on evidence (a shared failure id, item, claim, owner input or recorded causal link); several detectors MAY feed one concern, distinct causes SHALL remain distinct concerns, and concerns SHALL merge or split only on corroboration with recorded lineage. One open concern per key SHALL be enforced atomically, observations SHALL be idempotent receipts, and triage, offers and repairs SHALL leave through one lease per concern revision and a transactional outbox.

#### Scenario: Two detectors, one cause
- **WHEN** `same_failure` and `no_progress` fire on the same failing install
- **THEN** one concern holds both observations

#### Scenario: Two causes, one project
- **WHEN** a project has an install failure and, separately, duplicate PRs
- **THEN** two concerns open

#### Scenario: Unlinked failure and overdue deliverable
- **WHEN** a project has an overdue deliverable and, at the same time, a failure with no evidence linking the two
- **THEN** two concerns open and they are not merged

#### Scenario: Duplicate restart
- **WHEN** a detector worker restarts and replays the same source records
- **THEN** no duplicate observation, concern or outbox effect results

### Requirement: Stage 1 observes only
Stage 1 SHALL record pictures, observations and concerns and show them in HQ and the crew room, and SHALL NOT pause, triage, repair, offer or send any new notification.

#### Scenario: Jan 2 replay
- **WHEN** the anonymized Jan 2 fixture is replayed
- **THEN** each of the ten findings raises one canonical concern and no effect or notification is produced

#### Scenario: Escalation without a diagnosis
- **WHEN** an existing escalation record asks the owner to investigate and records no cause
- **THEN** a `said_vs_did` observation is recorded in Stage 1

### Requirement: Scoped pause, never a freeze
In Stage 2, an open corroborated concern SHALL hold only the overlapping repeat-spend path for its exact tenant, project, repo, order or PR, head and failure, enforced before dispatch through the existing claim and admission path. It SHALL NOT hold unrelated work, scheduled close or standup, read-only sync, owner receipts, hard-security notifications or the concern's own repair. A concern SHALL lift its own hold in a proof-gated recovery-release step, after its root repair is independently verified at the exact new head and before it clears, allowing each affected item one bounded fresh retry or read-only check through normal admission; an item still held by another concern SHALL stay held. A lease expiry, triage outage or budget pause SHALL record an owner-visible reason and hand the items to an existing bounded non-dispatching hold, and SHALL NOT start a retry known to fail: a fresh claim SHALL be necessary but not sufficient, and resuming SHALL also need new evidence or changed facts, or an explicitly bounded authorized diagnostic probe. A decline SHALL suppress the offer and the repeated spend on the failing path, SHALL NOT stop valid independent work, and SHALL NOT reset a known failing loop or re-ask an unchanged question.

#### Scenario: Fix loops held under a main cause
- **WHEN** a corroborated main-cause concern covers two PRs
- **THEN** neither PR's fix loop dispatches another round, and an unrelated order on the project proceeds

#### Scenario: No deadlock after main is green
- **WHEN** the root repair is verified at the new default head and a held PR's retry is what must resume
- **THEN** the concern lifts its own hold and the PR takes one fresh retry through admission before the concern clears

#### Scenario: Second overlapping hold
- **WHEN** an item is held by two concerns and one reaches recovery release
- **THEN** the item stays held until the other concern also releases

#### Scenario: Lease expiry on an unchanged failure
- **WHEN** triage for a concern stops renewing its lease and the failure is still present
- **THEN** the items move to a bounded non-dispatching hold with a recorded reason and no retry is spent

#### Scenario: Decline
- **WHEN** the owner declines an offer
- **THEN** the offer is suppressed and the failing loop is not resumed until the facts change

### Requirement: Authority per operation
Triage SHALL propose a cause and a step; each operation in the step SHALL be classified by its own existing gate. An operation without an existing authorized consumer (closing a PR, updating a branch, opening a draft PR, changing a setting) SHALL be done by the owner directly or wait for a separately approved typed consumer, and an owner's yes SHALL NOT create an executor or call a generic tool; any operation on a human's PR SHALL be refused; unknown operations, never-classes and the risk floor SHALL fail closed. A permit for one operation SHALL NOT authorize another, and model text or repository output SHALL NOT grant authority.

#### Scenario: Model claims authority
- **WHEN** triage marks a step within bounds but an operation in it has no existing permit
- **THEN** that operation becomes owner-needed and is not executed

#### Scenario: Yes on an unsupported operation
- **WHEN** the owner answers yes to a step that includes closing a PR and no close consumer exists
- **THEN** nothing is executed, and the owner is given the prepared list to act on directly

#### Scenario: Human PR
- **WHEN** a proposed step would close or update a PR authored by a person
- **THEN** the operation is refused

#### Scenario: Platform cause
- **WHEN** triage finds the cause in the platform
- **THEN** the concern hands off to an incident, tracks its acknowledgement and resolution, and the crew does not change the platform

### Requirement: Inert preparation and the bound offer
An owner-needed step SHALL be prepared as a private inert draft in tenant records and SHALL NOT be written externally merely to ask. It SHALL reach the owner as one offer per concern revision, with a cause, the prepared artifact's digest, typed options, the concern revision, scope, operation ids, affected PRs with head and base, authority epoch and expiry, risk, budget and expected effects. An offer without a cause or prepared step SHALL NOT be sent. At execution the offer SHALL be re-checked and a stale, revoked, foreign, expired or changed plan SHALL refuse with a typed receipt. Each consumer SHALL record an effect receipt per offer revision and operation so the effect happens at most once, and an outcome that may have been sent SHALL be marked unknown and reconciled before any retry. A free-text answer SHALL be re-presented as clarification, never replayed as approval.

#### Scenario: Prepared privately
- **WHEN** the owner-needed step is adding CI to a project
- **THEN** the patch is stored privately, no branch or PR is created, and the offer carries its digest

#### Scenario: New head after the answer
- **WHEN** the owner says yes but an affected PR's head changed since the offer
- **THEN** the step refuses with a typed receipt and a new offer revision is prepared

#### Scenario: Duplicate answer or worker restart
- **WHEN** the owner's yes is delivered twice, or the consumer restarts after acting
- **THEN** the effect happens once, and a possibly-sent outcome is reconciled before any retry

#### Scenario: "merge it" without a matching option
- **WHEN** an earlier owner answer said "merge it" and matched no option
- **THEN** the system sends a clarifying offer quoting it and does not merge

### Requirement: Repair through the normal gates
In Stage 3, an authorized repair SHALL run as ordinary crew work (work-queue issue, admission, preflight, review, merge gate) and SHALL NOT bypass any gate. A repair that fails its own gate SHALL return to triage once and then become an offer.

#### Scenario: Repair through the gate
- **WHEN** an authorized repair for main is filed
- **THEN** it opens as a PR that passes preflight, review and the merge gate like any crew PR

### Requirement: Evidence to clear, and role records
Each concern SHALL keep role records (coordination, root cause, independent verification, budget and scope) and SHALL move through detected, hypothesized, corroborated, remediation authorized, attempted, recovery release, verified recovered, failed or unknown. It SHALL reach recovery release only on an independent fresh exact-head read that the root failure is gone, and verified recovered only after every affected item has then resumed or ended legitimately. A merge, a declined or expired offer, or a platform handoff alone SHALL NOT clear it. A lesson SHALL be written only from a verified outcome with its original evidence.

#### Scenario: Repair merged, main still red
- **WHEN** the repair merges and the pinned check still fails on the new default head
- **THEN** the concern stays open as failed and returns to triage

#### Scenario: Verified recovery and lesson
- **WHEN** a fresh read shows the pinned check passing on the new default head, the concern released its hold, and the held PRs have then resumed
- **THEN** the concern is verified recovered and a lesson is written through the knowledge layer's lesson path with the original evidence

#### Scenario: Regression
- **WHEN** a verified-recovered concern's failure id recurs
- **THEN** the concern reopens as a regression
