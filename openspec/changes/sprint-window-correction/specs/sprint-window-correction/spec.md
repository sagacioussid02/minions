# sprint-window-correction

## ADDED Requirements

### Requirement: Mis-windowed sprints are found, not guessed

The system SHALL treat a closed sprint as mis-windowed only when it was
approved, has an approval time and a frozen window, and the frozen start is
more than 60 seconds from the approval time.

#### Scenario: Window frozen from creation time
- **WHEN** a sprint was created at 03:00, approved at 19:53, and its frozen window starts at 03:00
- **THEN** it is listed for correction, with the window moved 16.9 hours later

#### Scenario: Window frozen at approval
- **WHEN** a sprint's frozen window starts within 60 seconds of its approval time
- **THEN** it is not listed

#### Scenario: Sprint not closed yet
- **WHEN** a mis-windowed sprint has no terminal close record
- **THEN** it is not corrected

### Requirement: The corrected window keeps the frozen length

The corrected window SHALL start at the approval time and keep the frozen
window's length.

#### Scenario: One-hour sprint
- **WHEN** the frozen window was one hour long
- **THEN** the corrected window is one hour from the approval time

### Requirement: The re-judge uses the close pass's own rules

The correction SHALL run the same audit and floor rules as the close pass,
counting a PR as delivered only when it merged inside the corrected window by
its recorded merge time, and SHALL keep the original close's floor basis.

#### Scenario: Merge inside and after the corrected window
- **WHEN** one PR merged 30 minutes after approval and another 3 hours after, in a one-hour sprint
- **THEN** only the first counts as delivered

#### Scenario: Merge time unknown
- **WHEN** a merged PR has no recorded merge time
- **THEN** it is not counted and the correction names it

#### Scenario: Work-order check result missing
- **WHEN** a delivered PR's work order has checks but no recorded result
- **THEN** the floor does not count it and the correction names it as unread

### Requirement: Corrections sit beside the originals

The system SHALL store a correction as a new record labelled `corrected`,
naming both windows and copying the original verdicts, and SHALL NOT change
the original audit, floor, lead, terminal or receipt records.

#### Scenario: Correction stored
- **WHEN** an operator stores a correction
- **THEN** one new record exists and the original close records are unchanged

#### Scenario: Run twice
- **WHEN** a correction under the same rules version is stored again
- **THEN** the first record is kept and no second one is written

#### Scenario: New rules version
- **WHEN** the rules version changes
- **THEN** a new record is written beside the earlier one

### Requirement: Correction keys never collide with close visits

A correction's identity and job key SHALL be versioned and SHALL NOT match
any close-pass visit key.

#### Scenario: Finished original visits
- **WHEN** a sprint's original midpoint and end visits are finished
- **THEN** a correction for it is neither suppressed by them nor counted as one of them

### Requirement: Corrections are dry run and side-effect free

Correcting a sprint SHALL be a dry run by default, SHALL read GitHub only,
and SHALL file no question, send nothing, write no learning row and not
re-gate planning.

#### Scenario: Dry run
- **WHEN** an operator runs the correction without `--no-dry-run`
- **THEN** the corrected verdicts are printed and nothing is stored
