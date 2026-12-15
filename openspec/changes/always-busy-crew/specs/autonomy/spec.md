# Autonomy with an owner ledger

## ADDED Requirements

### Requirement: Tenant PRs are reviewed by the crew
A scheduled PR review job SHALL run per project while it has open crew PRs,
assigning the crew reviewers and recording their verdicts. Review SHALL NOT
merge until the gate list in this spec is implemented.

#### Scenario: No gates, no merge
- **WHEN** the review job runs and the gates are not available
- **THEN** it reviews and never merges

### Requirement: Merging is gated
The crew SHALL merge a PR on its own only when all of these hold, evaluated on
the PR's current head SHA: the decision risk is low or medium; no changed file
matches a protected path; there is no scope mismatch; CI succeeded; every
assigned reviewer approved that SHA; there is no `minions:needs-approval`
label and the owner is not required to merge; there is no merge freeze;
autonomy is on and under its daily cap; the budget state is ok. A gate that
cannot be read SHALL count as failed.

#### Scenario: High risk
- **WHEN** a PR is high risk
- **THEN** it is left for the owner

#### Scenario: Protected path
- **WHEN** a PR changes a migration file
- **THEN** it is left for the owner and the ledger names the path

#### Scenario: Approval on an old SHA
- **WHEN** a reviewer approved the previous head SHA and the branch has moved
- **THEN** the crew reviews again before any merge

#### Scenario: Unreadable gate
- **WHEN** the check status cannot be read
- **THEN** the PR is not merged

### Requirement: Conflicts are resolved by the crew
The crew SHALL resolve merge conflicts on low and medium risk PRs without the
owner. A resolution changes the head SHA, so CI and crew review SHALL run
again before any merge. A PR with commits by the owner SHALL be handed to the
owner, not resolved.

#### Scenario: Resolved and re-reviewed
- **WHEN** a conflict is resolved
- **THEN** the PR is merged only after CI and review pass on the new SHA

### Requirement: Every autonomous step is recorded and told
Each autonomous step (merge, conflict resolution, rebase, closing a superseded
PR, retry) SHALL write an `autonomous_action` event with its action, PR,
decision, risk, head SHA, every gate and its result, and how to undo it, and
SHALL notify the owner at once through the configured notifier. The owner MAY
choose an hourly digest instead.

#### Scenario: Notified
- **WHEN** the crew merges a PR
- **THEN** the owner is notified with the PR, the gates passed and an undo link

#### Scenario: Shown on Home
- **WHEN** the owner opens Home
- **THEN** "Done without you" lists the steps newest first with their gate results

### Requirement: Autonomy needs consent and can be paused
Autonomy SHALL be off for a project until the owner approves a sprint after
reading a consent line saying the crew may merge low and medium risk changes
without asking again. The owner SHALL be able to pause it per project in one
click, and the kill switch `MINIONS_AUTONOMY=off` SHALL stop it everywhere.

#### Scenario: No consent
- **WHEN** a project has never had a sprint approved with the consent line
- **THEN** the crew does not merge on its own

#### Scenario: Paused
- **WHEN** the owner pauses autonomy
- **THEN** the crew still reviews and reports, and does not merge

### Requirement: A bad merge freezes autonomy
If the default branch's CI goes red for a merge the crew made, autonomy for
the project SHALL freeze, a draft revert PR SHALL be opened and never merged
automatically, and the owner SHALL be notified. Only the owner lifts the
freeze.

#### Scenario: Red after merge
- **WHEN** CI fails on the merge commit of an autonomous merge
- **THEN** autonomy freezes, a draft revert PR opens, and the owner is told

### Requirement: Shadow mode comes first
With `MINIONS_AUTONOMY` unset the gates SHALL run and the ledger SHALL record
what would have been merged, and nothing SHALL be merged.

#### Scenario: Shadow
- **WHEN** a PR passes every gate in shadow mode
- **THEN** the ledger records "would merge" and the PR is left open

### Requirement: Safety rules are unchanged
Autonomy SHALL NOT weaken the four rules in `agents/safety.py` or the GitHub
client's refusal to push to `main`, `master`, `trunk` or `develop`. Merges
SHALL go only through `merge_pull_request`, so branch protection still
decides.

#### Scenario: Branch protection blocks
- **WHEN** GitHub refuses the merge
- **THEN** the PR is handed to the owner and the ledger records why
