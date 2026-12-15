# Design

## 1. Spend: what to cap launch at

**Measured** from `cost_log` (all projects, Dec 15, 2026; figures are the
product's own estimates and may be incomplete):

| Measure | Value |
|---|---|
| Decisions that opened a PR | 33 decisions, 53 PRs, about $6.93 |
| Cost per PR | about $0.13 |
| Cost per decision | median $0.05, 90th percentile $0.44, max $2.21 |
| One engineer call (Haiku) | about $0.018 (about 1.0k tokens in, 3.4k out) |
| One planning call (Sonnet) | about $0.025 |

**Launch estimate.** Three sprints of roughly 12, 10 and 10 PRs, about 30
PRs in all.

| Case | Per-PR cost | PRs | Rituals, groomer, reviews | Total |
|---|---|---|---|---|
| Best (median) | $0.13 | 30 | $1.5 | about $5.5 |
| Expected (retries, conflicts) | $0.30 | 30 | $2 | about $11 |
| Bad (p90-like) | $0.80 | 30 | $2 | about $26 |

**Recommendation.**

- `launch_budget_usd` default **$15 per project**, hard cap **$20**.
- Per sprint: **$6, $4.50, $4.50**. A sprint that hits its share stops
  starting new engineer runs and asks the owner to raise it.
- Warn the owner at 70%.
- The launch budget is separate from `sandbox_budget_usd`. The free sandbox
  cap ($25 today) is enough for one launch of $15, but then little is left,
  so the operator funds launch.
- **Caveat.** `cost_log` does not include GitHub Actions minutes, Neon or
  Vercel, and CI retries are not all recorded. Task 0 reruns the numbers on
  a throwaway repo before the default is trusted.

## 2. Lanes

A lane value is attached to every piece of work: initiative items, tasks
and issues (label `lane:<name>`). `lane_state(project)` is a read model:

- `working`: a task `in_progress` or a job `running` carries the lane.
- `queued`: ready items exist, none started.
- `idle`: none of the above, with `last_sweep_at` and `reason`
  ("swept 12 minutes ago, nothing found").

Idle lanes are recorded by a new store, `lane_sweeps` (JSON, Postgres and
factory, plus a migration), so the idle reason is a record, not a guess.

Sources per lane:

| Lane | Source |
|---|---|
| incident, devops, infrastructure, maintainability, bug | existing initiative collectors |
| review | PR review loop and owner sweep |
| security | new collector feeding the Security crew |
| feature, enhancement | new backlog groomer (one LLM call: charter, repo profile and owner guidance in; grounded ready items per lane out) |

Every groomed item must cite its grounding (charter goal or repo fact).
Items that contradict the repo profile are dropped, as in #299.

## 3. Capacity

`CapacityInputs` gains `in_flight_by_lane` and `max_in_flight_per_lane`
(default 1) beside a project cap (default 4; 6 in launch). The open-PR cap
(5; 8 in launch), budget gate, war room and merge freeze gates are
unchanged. Polling lanes costs no LLM calls; the groomer runs only when a
lane's ready queue is below its floor.

## 4. Stage

`classify_stage(profile)` returns `fresh`, `poc_ready` or `unknown` plus
the evidence list. Inputs: runnable stack, tests, CI, deploy config, commit
count and age, open work. `unknown` asks the owner. The result is stored on
the project manifest with `stage_source: classified | owner`.

## 5. Launch mode

`launch_sprint` is derived from the count of launch-marked sprint decisions
(1, 2, 3), not stored separately.

| | Sprint 1 | Sprint 2 | Sprint 3 | After |
|---|---|---|---|---|
| Length | 24h | 48h | 48h | 168h |
| Plan size (max items) | 12 | 10 | 10 | normal |
| Open-PR cap | 8 | 8 | 8 | 5 |

- **Fresh:** the plan is charter-driven: scaffold, CI, tests, deploy, docs,
  then core features, as ordered waves (`depends_on`). The small-repo cap
  does not apply because the charter is the source of work. The grounding
  check still drops items that contradict the repo.
- **POC-ready:** breadth across lanes.
- **Planning gate.** The #229 rule (no planning while an approved sprint is
  in flight) is replaced in launch by: the sprint's time has elapsed and
  every item has a PR, is blocked with a recorded reason, or was dropped.
- **Cadence.** The scheduler already reads `planning_cadence_hours` and
  `scrum_cadence_hours`; launch sets them per sprint and restores 168 after
  sprint 3.
- **Rituals.** Planning, scrum, refinement and the PR review loop exist.
  Retro and demo must be checked against what is built (Task 5); if absent,
  one low-cost sprint-close summary ("what shipped, what is next") covers
  them.

## 6. Autonomy

Owner approval of the sprint is the only human gate for low and medium risk.

**Auto-merge conditions (all):** risk is low or medium; `classify_paths`
finds no protected path (auth, secrets, migrations, workflows,
dependencies, as the policy defines); CI is green on the current head SHA;
every assigned crew reviewer has approved that head SHA (all available
reviewers, security champion included for medium); no
`minions:needs-approval` label; no merge freeze; the tenant has autonomy
on (default on for launch). It merges through the review loop's existing
`merge_pull_request` call, so branch protection still decides.

**Conflicts.** The resolver from #346 runs on low and medium risk PRs. The
head SHA changes after a resolution, so CI and crew review run again before
any merge.

**Ledger.** Every autonomous step (conflict resolved, rebased, merged,
retried, closed) writes an `autonomous_action` activity event with its
evidence and an undo (revert PR link), and notifies the owner at once
through the configured notifier. Home shows them under "Done without you".
The owner can pause autonomy in one click; `MINIONS_AUTONOMY=off` stops it
everywhere.

**Open for owner sign-off:** the exact definition of "medium", which this
design takes from the existing risk field plus the path policy above.

## 7. Risks

- **Merge conflicts between parallel PRs** on a fresh repo: wave ordering
  and the resolver.
- **Review burden:** a review queue with an obvious order (Home).
- **Cost overrun:** per-sprint caps and the 70% warning.
- **A wrong autonomous merge:** the ledger, one-click revert, merge freeze
  and the pause control.
