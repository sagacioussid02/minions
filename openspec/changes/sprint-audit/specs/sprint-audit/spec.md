# Sprint audit

## ADDED Requirements

### Requirement: Every sprint closes and is audited
A sprint SHALL close when all of its tasks have merged, been cancelled or been blocked, or
when the next sprint's plan is approved. Every closed sprint SHALL be audited once and its
verdict recorded with a run.

#### Scenario: All tasks ended
- **WHEN** the last task of an approved sprint merges
- **THEN** the sprint is audited and one verdict is stored for it

#### Scenario: Next plan approved first
- **WHEN** the next sprint's plan is approved while tasks of this sprint are still open
- **THEN** this sprint is audited with what had merged, and the record says it closed because the next plan was approved

### Requirement: Meaningful change is judged from the diff
Whether a pull request makes a meaningful change SHALL be decided only from its changed
paths and their size. Lock files, generated files and whitespace-only changes SHALL NOT
count. The PR's title, description and comments SHALL NOT be read.

#### Scenario: A description that oversells
- **WHEN** a PR described as "implements the billing flow" changes only a lock file and 2 lines of docs
- **THEN** the PR is not meaningful

### Requirement: The verdict has reasons
The verdict SHALL be invalid when nothing merged or nothing merged was meaningful; thin
when fewer than half the planned tasks shipped a meaningful PR or a merged PR belongs to no
task of the sprint; valid otherwise. Every reason SHALL name the pull requests and facts
behind it.

#### Scenario: Nothing merged
- **WHEN** a sprint closes with no merged pull request
- **THEN** the verdict is invalid with the reason "No pull request merged"

### Requirement: The verdict is shown and used
The owner SHALL see each closed sprint's verdict and reasons. The next sprint's planning
SHALL read the last verdict, and after a thin or invalid sprint the plan SHALL say what it
does about it.

#### Scenario: After a thin sprint
- **WHEN** the next sprint is planned after a thin verdict
- **THEN** the plan states how it addresses the audit's reasons
