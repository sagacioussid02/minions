# Throughput and value

## ADDED Requirements

### Requirement: Stage measurement uses the right grain and exact joins
The stage read SHALL measure each order of an approved plan through its attempts, its PR, the exact merge of that PR and the release of that merge, joined on canonical tenant, project and repo as well as each record's own ids. A taskless legacy decision SHALL be its own category. A PR shared by two decisions SHALL count as one PR and one merge.

#### Scenario: A sibling PR that never merges
- **WHEN** PR A is opened for an order and never merges, and PR B for the same order opens later and merges
- **THEN** B's review span is measured from B's own open time

#### Scenario: Two decisions share one PR
- **WHEN** two decisions carry orders delivered by the same PR
- **THEN** the read counts one PR and one merged outcome

#### Scenario: A deploy for another PR or repo
- **WHEN** a deploy record names an unmerged sibling PR, or a PR with the same number on another repo
- **THEN** it does not join the order's release

### Requirement: Stage times come only from authoritative sources
A stage time SHALL come from an authoritative source timestamp. A time the system only observed SHALL be labelled as observed and SHALL NOT be used as an event time. Events SHALL be read by structured kind, status and reference, never by parsing free text.

#### Scenario: A mirror pass over an old merged record
- **WHEN** the mirror processes a historical merged run today
- **THEN** no stage reads today's time as the PR's open or merge time

#### Scenario: A failed event mentioning a PR URL
- **WHEN** an event with a failed status mentions a PR URL in its text
- **THEN** the PR is not read as opened

### Requirement: Missing time is never zero
Each stage value SHALL be a measured duration, unknown, not applicable, censored or invalid, and the read SHALL report the count of each. Statistics SHALL be computed only over the cohort where the stage is measured and SHALL state the cohort size. Abandoned, rejected and withdrawn orders SHALL be reported separately.

#### Scenario: No failure time is recorded
- **WHEN** a failed attempt has no recorded end
- **THEN** its failure span is unknown and counted as such

#### Scenario: Impossible chronology
- **WHEN** a record says a PR merged before it opened
- **THEN** the stage is invalid and is left out of every statistic

### Requirement: Intervals are disjoint
Time inside one chain SHALL be split into owner-held, failed, active, waiting and pending, in that precedence where intervals overlap, and no interval SHALL be counted twice. A wall-clock span SHALL NOT be reported as active model or build time.

#### Scenario: An owner hold during a retry
- **WHEN** an order is held for the owner while a retry is also pending
- **THEN** the overlapping time is counted once, as owner-held

### Requirement: The stage read is scoped and read-only
The read SHALL be tenant-scoped by default, apply the project filter to every relation, read one snapshot with an explicit as-of time, and change no lock, cadence, concurrency or cap. A cross-tenant aggregate SHALL be a separate operator-only command.

#### Scenario: A project filter
- **WHEN** the read is run for one project
- **THEN** no run, merge or deploy row of another project joins

### Requirement: A visit that cannot produce a PR ends in a typed disposition
Every engineer visit SHALL end in exactly one of delivered, held_owner, unsupported, machinery, retryable or duplicate, recorded on a durable visit receipt bound to the causal fingerprint of tenant, project, repo, decision, approved revision, order and order revision. An unsupported order SHALL be decided by a deterministic check before any paid model call, never from model output. One output with no allowed changes SHALL be retryable, with a bounded number of attempts.

#### Scenario: One empty model output, then the owner answers
- **WHEN** a valid order's first output has no allowed changes, and the owner then answers and the plan is corrected
- **THEN** the order is attempted again under the corrected plan

#### Scenario: A branch deletion order
- **WHEN** an approved order asks for a branch deletion
- **THEN** it is unsupported before any paid call, goes to the owner as an action, and nothing is deleted automatically

### Requirement: A paid attempt needs a durable visit receipt first
No paid attempt SHALL start unless its visit receipt was written. A stored hold SHALL be honored only when its fingerprint matches the order being visited. An owner question that failed to save SHALL be reconciled on a later visit without paying the engineer again.

#### Scenario: The run store fails
- **WHEN** the visit receipt cannot be saved
- **THEN** no paid attempt starts, the visit is machinery, and the operator is told once

#### Scenario: The question store fails
- **WHEN** the run is saved but its owner question is not
- **THEN** the next visit files the one question without a new paid attempt

#### Scenario: A record for another project
- **WHEN** a stored run has the same decision id but another tenant, project or repo
- **THEN** it does not hold this order and is reported as unverified

### Requirement: Held work is neither dead nor delivered
An execute job whose visits all ended held_owner, unsupported or duplicate SHALL finish as a recorded terminal visit with those counts, SHALL NOT be dead and SHALL NOT count as delivered. Other orders and projects in the same pass SHALL still run. A machinery stop SHALL defer the job with its reason.

#### Scenario: A held-only pass
- **WHEN** every visit in an execute pass is held for the owner
- **THEN** the job ends recorded with the held count, not dead, and the delivered count is unchanged

### Requirement: One concise notice per hold
The owner SHALL get at most one notice per hold fingerprint, giving the one action, its cause and what it unblocks, with a link to the order. An owner-only handoff SHALL be one durable HQ action until it is cleared, with at most one notice and never repeated email.

#### Scenario: The same hold on the next sweep
- **WHEN** the next sweep finds the same hold fingerprint
- **THEN** no second notice is sent
