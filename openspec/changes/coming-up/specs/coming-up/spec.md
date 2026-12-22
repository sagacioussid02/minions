# Coming up

## ADDED Requirements

### Requirement: Only scheduled or enforced times are shown
Every item with a time SHALL take it from a record (a pending job, a question's
`decide_at`, a decision's `proceed_after` or `created_at`, a manifest's
`autonomy_expires_at`) or from the drift-tested cron schedule. No item SHALL
carry an estimated completion time for work.

#### Scenario: No record, no time
- **WHEN** a PR is waiting on CI with no scheduled run
- **THEN** it is not an item on Coming up

### Requirement: Deadlines need an enforcer
A deadline SHALL be shown only when a job or cron enforces it for that
workspace. A pending item with no enforced time SHALL be listed as waiting
since it was created, with no deadline.

#### Scenario: Tenant proposal
- **WHEN** a tenant has a pending sprint proposal
- **THEN** it shows "Waiting on you since …", not an expiry

#### Scenario: Question deadline
- **WHEN** a live question has `decide_at`
- **THEN** it shows "The crew decides without you at …"

### Requirement: Overdue work is visible
A pending job whose `run_at` is more than 15 minutes past SHALL be shown as
overdue, with how late it is.

#### Scenario: Stuck scrum
- **WHEN** a scrum job was due 3 hours ago and is still pending
- **THEN** Coming up says "Standup was due 3h ago and hasn't run"

#### Scenario: Late recurring check
- **WHEN** a site check was due 2 hours ago and is still pending, with a later one queued
- **THEN** the late one is shown as overdue and the later one stays in the collapsed row

#### Scenario: A founder ritual that never ran
- **WHEN** the crew heartbeat recorded a missed standup and no later standup has run
- **THEN** Coming up shows it as overdue, sourced to the missed-ritual record

#### Scenario: A PR sweep that stopped
- **WHEN** the CI status on an open PR the crew is working on is older than its sweep's cadence allows
- **THEN** Coming up says the PR status has not been refreshed for that long

#### Scenario: A PR the crew has stopped on
- **WHEN** an old PR was handed to the owner or hit its review-round cap
- **THEN** its old check date does not make the sweep look late

### Requirement: Recurring checks collapse
Site checks, PR review passes and initiative runs SHALL appear as one row per
kind and project, with the interval and the next run.

#### Scenario: Site checks
- **WHEN** site checks run every 10 minutes
- **THEN** there is one row "Site checks every 10 minutes, next 21:48"

### Requirement: Owner items come first
Items the owner must act on SHALL be listed before crew items, and the card
SHALL show at most 8 rows within 7 days, counting what it leaves out.

#### Scenario: Busy week
- **WHEN** there are 12 items in the next 7 days
- **THEN** the card shows 8 and says "4 more on the schedule"

### Requirement: One loader
The Home card, the schedule page and the Meetings "Upcoming" list SHALL read
from the same loader, scoped to the tenant.

#### Scenario: Same answer everywhere
- **WHEN** the next scrum is Wed 14:07 UTC
- **THEN** all three places say so

### Requirement: Mirrored numbers are tested against their enforcer
Any interval or timeout the web repeats from Python (reminder hours, the
proposal timeout) SHALL be checked by a test that reads the Python source.

#### Scenario: Drift
- **WHEN** the Python default for the question reminders changes
- **THEN** the web test fails until the loader matches

### Requirement: Calendar subscription is announced, not faked
The UI SHALL show a disabled "Add to your calendar" control labelled "Coming
soon" with one line on what it will do, and SHALL NOT render a link or token.

#### Scenario: Clicking it
- **WHEN** the owner clicks the control
- **THEN** nothing is subscribed and the label still says "Coming soon"

### Requirement: Failures are said
A failed read SHALL show that Coming up could not load, never an empty
schedule.

#### Scenario: Database down
- **WHEN** the jobs table cannot be read
- **THEN** the card says it could not load what's coming up
