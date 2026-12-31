# Design

Reading order: lanes (1-3), stage and launch (4-6), budget and the beta
report (7), autonomy (8), data (9), rollout (10), failure modes and tests
(11-12), open questions (13).

## 1. Lanes

A lane is a derived label, not a stored one. `lane_of(work)` is a pure
function over fields that already exist:

| Lane | Derived from |
|---|---|
| feature | task category `feature`; initiative kind `feature` |
| bug | category `bug`; initiative kind `bug`; preflight or CI-failure signals |
| maintainability | category `tech_debt`; hotspot, TODO and lint signals |
| infrastructure | dependabot and dependency signals; build and deploy-config signals |
| devops | category `ops` from workflow and CI signals |
| incident | health, site-down and incident signals; Sentry findings |
| security | owner role `security_champion`; security collector signals |
| enhancement | category `docs`; initiative kind `docs`; groomer items tagged enhancement |
| review | PR rows in `reviewing` or `changes_requested` (crew review is the work) |

Anything that fits none falls to its category's lane; nothing is unlabelled.
Tasks carry extra fields already (`Task.payload`), so a lane hint written by
the groomer rides there with no migration.

### Lane state

`lane_state(project)` returns one row per lane:

- `working`: a task is `in_progress`, or a job of that lane is `running`, or a
  PR in that lane is under crew review. Each row names the work and when it
  started.
- `queued`: ready items exist (status `queued`, or initiative `proposed`
  and approved) and none is started.
- `idle`, with exactly one reason:

| Reason | Meaning |
|---|---|
| `swept_nothing_found` | swept at `last_sweep_at`, no signals |
| `swept_signals_waiting` | swept, signals found, not yet triaged into work |
| `sweep_failed` | a collector errored or had no input, so nothing could be swept |
| `at_capacity` | work exists but caps (lane, project, open PRs) hold it |
| `budget_hold` | the budget gate refuses spend |
| `waiting_owner` | an owner-tier item or approval is the only thing left |
| `paused` | initiative or autonomy paused, or a war room is live |
| `no_source` | no collector or groomer covers this lane for this project |
| `never_swept` | the project has not been swept yet |

A lane is never `working` because a timer says so. The presence strip, the
lane view and the engineer pods all read this one function (one source of
truth).

### Sweep record

The one new store is `lane_sweeps` (JSON store, Postgres store, factory,
migration; the 3-file pattern): `(tenant_id, project, lane, swept_at,
signals_found, outcome, detail)`, keeping the latest row per lane plus a
short history for the beta report. Writing it is how "swept 12 minutes ago,
nothing found" is a record, not a guess.

## 2. Sources for each lane

| Lane | Source | New work |
|---|---|---|
| incident, devops, infrastructure, maintainability, bug | initiative collectors (`health`, `ci`, `workflows`, `dependabot`, `hotspots`, `todo`, `preflight`, `docs`, `hygiene`, `learning`) | none |
| review | the PR review loop | make it a tenant job (section 8) |
| security | `crews/security.py` exists | `collect_security`: dependency advisories already surfaced by dependabot, a secret-pattern scan of recent merges (detective), missing security headers or auth on declared routes. No LLM. The same secret scan also runs **before** merge as gate 10 (section 8). |
| feature, enhancement | none | the **lane-gap input** to triage (below) |

### Lane-gap input to triage (the groomer)

Not a new crew. Initiative's triage (Manager and Principal Engineer) already
turns signals into proposals. It gains one input: for each lane whose ready
queue is below its floor, a `lane_gap` record with the project's launch brief
or description, owner guidance, repo profile and the titles of recent merged
work. Triage may propose items for those lanes. Proposals go through the same
grounding check and filing path as every initiative proposal.

- It runs only when the project has capacity and at least one lane is below
  its floor (default 1 ready item per lane; 2 during launch). A project with
  all lanes full costs nothing.
- One triage call per run, capped by `max_usd_per_run` ($0.25 default).
- Every proposal must cite evidence: a signal id, a repo path, or the launch
  brief by line. A proposal that cites nothing is dropped, not filed.
- Autonomy tier: bug and chore items `auto`; feature and enhancement items
  are `owner` tier. `default_yes` (go ahead after 72h of silence) stays **off**
  (`default_yes_enabled: false`) for the beta: silence is not approval. It is
  revisited with data, never turned on by default. Items inside an approved
  sprint need nothing more.
- If the repo is mature and clean, lanes stay idle with `swept_nothing_found`.
  That is the honest outcome, and it is shown.

## 3. Capacity

`CapacityInputs` gains `in_flight_by_lane` and `max_in_flight_per_lane`
(default 1) next to `max_in_flight` (project cap; default 4, 6 in launch).
`assess` returns per-lane verdicts as well as the project one, each with all
its reasons, so the lane view can show `at_capacity` precisely. Gates that
stay as they are: budget, war room live, initiative paused, kill switch,
`max_open_prs` (5; 8 in launch), unreadable stores.

Initiative interval drops from 24h to 6h for projects in launch only
(`INITIATIVE_INTERVAL` stays the default). Polling is deterministic: no LLM
call happens unless the groomer input fires.

## 4. Stage

`classify_stage(profile) -> StageVerdict(stage, score, evidence[])`, pure,
over the existing `ProjectProfile` (stack facts, package files, CI files,
commits, README, TODO count, issues). Seven yes/no signals:

1. a runnable entrypoint or run hint was detected
2. tests exist
3. CI config exists
4. deploy config or a deployed URL exists
5. at least 20 commits
6. the README says how to run it
7. at least 500 lines of source

`poc_ready` at 4 or more, `fresh` at 2 or fewer, `unknown` at 3. `unknown`
asks the owner, with the evidence list, and the answer is final. Thresholds
are initial values; the beta report compares the stage with how launch
actually went so they can be tuned.

Stored on the project manifest as `stage`, `stage_source`
(`classified | owner`) and `stage_evidence`. The owner can change the stage
at any time before sprint 1 is approved, and after it with a confirmation
(changing it re-plans the next sprint, not the current one).

### Launch brief

A fresh project needs the owner's goal because the repo cannot supply it. At
onboarding the owner is asked two things, each optional but encouraged:
what the project should do (1-3 lines), and what "POC" means to them (what
they would show someone). Stored as `launch_brief` on the manifest. It is the
grounding source for a fresh project's plan, and plan items cite it. POC-ready
projects may add one; their plans ground in the repo.

## 5. Launch mode

`launch_sprint(project)` is derived, not stored: the number of sprint
decisions for the project that were approved or executed (not rejected, not
dry run), plus one. Launch is active while that count is below 3, unless the
owner turns launch mode off for the project. Deriving it means there is
nothing to reset and nothing to drift.

| | Sprint 1 | Sprint 2 | Sprint 3 | After |
|---|---|---|---|---|
| Gap before the next planning run | 24h | 48h | 48h | project cadence (168h) |
| Scrum | daily | daily | daily | project cadence |
| Max plan items | 12 | 10 | 10 | normal |
| Open-PR cap | 8 | 8 | 8 | 5 |
| Project in-flight cap | 6 | 6 | 6 | 4 |
| Lane ready floor | 2 | 2 | 2 | 1 |

The scheduler computes the effective cadence (`effective_cadence(p)`), so no
manifest is rewritten and nothing has to be restored after sprint 3.

### Planning gate

`planning_blocker` today refuses planning while a sprint is in flight. In
launch that would hold sprint 2 until every sprint 1 PR merged. During
launch the in-flight rule becomes: planning is allowed when the gap has
elapsed and every item of the previous sprint has a PR, is blocked with a
recorded reason, or was dropped. A pending proposal still blocks planning
(one approval at a time, owner decides).

### Fresh projects

The plan is driven by the launch brief and ordered in **waves**:

- wave 1: scaffold, run instructions, CI, tests harness, deploy config
- wave 2: the core flow the brief names
- wave 3 and later: secondary flows, docs, hardening

`PlanItem` gains `wave` (int, default none). Items in a wave run in parallel
only if their `files` do not overlap (the check war room mode uses); overlap
serializes them. Wave N+1 starts when wave N's PRs are merged. With autonomy
on, low and medium risk wave PRs merge themselves, so launch speed depends on
section 8; without it, waves wait on the owner and the review queue says so.

The small-repo cap does not apply to a fresh project (the brief is the work).
The grounding check still drops items that contradict known facts. For a
stack the repo cannot yet show, the brief's stated stack is the reference.

### POC-ready projects

Plans cover breadth across the lanes (hardening, security, tests,
enhancements), with the same size, cadence and caps. No waves unless the plan
asks for them.

### Rituals

| Ritual | Status |
|---|---|
| planning, scrum | exist; launch changes cadence |
| refinement | exists (`refine_approved`) |
| PR review | exists as a founder cron; made a tenant job (section 8) |
| retro, demo | do not exist |

A **sprint-close summary** covers retro and demo with one cheap call: what
shipped (from merged PRs), what slipped and why, what the next sprint will
do, and what the crew did without the owner. It runs when the next planning
gap opens, is saved as a decision-adjacent record, and appears in the feed.
It is the artifact a first-time user shows someone.

### Existing tenants

Stage classification runs at onboarding only, and `launch_sprint` is derived
from sprint decisions already approved. A tenant that already has three or
more sprints is never in launch mode, and no existing tenant is reclassified.
This is intended: launch is for first-time users.

## 6. Launch exit

After sprint 3 the project returns to its normal cadence and caps by itself.
Lanes, per-lane capacity and autonomy stay. The owner can turn launch mode
off earlier, or extend it once for one more sprint.

## 7. Budget and the beta report

Costs are not guessed. The numbers come from beta users, so the product
produces them.

### Launch budget

`launch_budget_usd` per project, set by the operator (default to be fixed
from beta data; $15 with a $20 hard cap is the working assumption, from
`cost_log` Dec 15, 2026: about $0.13 per PR, median $0.05 and 90th
percentile $0.44 per decision). Per-sprint shares 40%, 30%, 30%. It is
separate from `sandbox_budget_usd` and from `monthly_budget_usd`:

- `budget.evaluate` takes the launch state into account while launch is
  active: the stricter of launch, monthly and sandbox fractions wins.
- A sprint at its share stops starting engineer runs and groomer calls, files
  an owner question ("Sprint 2 has used its $4.50. Raise it, or let it
  wait?"), and shows `budget_hold` on the lanes.
- Warning to the owner at 70% of the launch budget (once).
- Raising the budget is the owner's act; it is recorded.

### Operator cap

Per-project caps do not bound the operator's own cost across a cohort: launch
cadence multiplies Actions minutes and LLM calls by the number of projects.
One operator-level daily threshold (`MINIONS_OPERATOR_DAILY_CAP_USD` for
LLM spend, and a daily Actions-minutes ceiling) covers all tenants in launch.
When reached, launch spend and autonomy pause cohort-wide until the next UTC
day or until the operator raises it, and the operator is notified once. It
never pauses a tenant's own non-launch work, and it is shown on the operator
page with the day's running total.

### Launch report

A launch report per project and per cohort, from existing tables plus new
attribution, so the first beta cohort answers "what does a launch cost":

- spend by sprint, by lane and by role (`cost_log`, attributed through
  `decision_id` to sprint)
- PRs opened, merged, reverted, per sprint; cost per PR; retries per PR
- engineer run duration and GitHub Actions minutes used by the worker
  workflow runs in this repo (these are the operator's minutes, not the
  tenant's); recorded from the workflow run API per execute job
- groomer and triage calls: count, cost, items filed, items dropped
- autonomy: merges, conflicts resolved, reverts, owner pauses
- the stage given, the stage the owner chose, and how the launch went
  (merged PR share, owner approvals, time to first merged PR)

Surface: an operator CLI (`minions launch report [--project] [--cohort]`) and
an operator page. Every figure labels its source and says when it is
incomplete (for example, cost rows with no decision id).

## 8. Autonomy

### Make the review loop a tenant job

Add `JobKind.PR_REVIEW` per project (materialized by the scheduler, hourly
while a project has open crew PRs, like `pr_sync`). It runs the same review
assignment as today, with the new gates below. Until the gates exist the job
does not merge.

### Auto-merge gate

All must hold, evaluated on the PR's **current head SHA** and recorded:

| # | Gate | Source |
|---|---|---|
| 1 | **Effective risk** is `low` or `medium` (the risk floor below) | `max(Decision.risk, floor)` |
| 2 | No changed file matches a protected path (auth, secrets, migrations, workflows, dependency manifests, per the path policy) | `classify_paths` over the PR's actual changed files from GitHub, not predicted paths |
| 3 | No scope mismatch (changed files within the plan item's files) | existing `scope_mismatch_files` |
| 4 | CI succeeded on the head SHA | `get_pr_check_status` |
| 5 | Every assigned reviewer approved **that SHA** (security champion included for medium) | port `reviewed_head_sha` from the org repo |
| 6 | No `minions:needs-approval` label and `owner_must_merge` is false | label constant ported |
| 7 | No merge freeze on the tenant | port the freeze module (store, status, freeze, lift) |
| 8 | Autonomy is on for the project and under its daily cap (default 10 merges per project per day) | project setting |
| 9 | Budget state is `ok`, and the operator's cohort cap is not reached | `budget.evaluate`; operator cap (section 7) |
| 10 | No secret pattern in the PR diff | the security collector's scan, run pre-merge |
| 11 | The owner's notifier is proven (a test notification was delivered) and the last step-notification landed | notifier verification (below) |

Any gate that cannot be read counts as failed. The gate list with each result
is stored on the ledger event, so the owner can see why a merge did or did not
happen.

### Risk floor

The planner assigns `Decision.risk`, and a label can be wrong, so it is never
the only input. `floor(pr)` is computed from the PR itself, deterministically:

| Evidence | Floor |
|---|---|
| a changed file matches a protected path (auth, secrets, migrations, workflows, dependency manifests) | `high` |
| scope mismatch (files outside the plan item), or more than 25 files, or more than 800 changed lines | `high` |
| source files outside tests and docs, in more than one top-level directory | `medium` |
| only tests, docs, or one directory of source | `low` |

`effective_risk = max(Decision.risk, floor)`. Deterministic checks may raise a
PR's risk and never lower it: an LLM label of `low` on a PR whose floor is
`high` is `high`, and an LLM label of `high` stays `high`. The thresholds are
initial values the shadow report can tune. This is the definition of
"medium" the owner signed off, plus the floor.

### Conflicts

The conflict resolver (#346) runs without owner approval on **low-risk** PRs
only until a shadow cohort shows its record (how often a resolution passed
CI and review, and how often a human later changed it). A resolution changes
the head SHA, so CI and crew review run again before any merge (gates 4 and 5
see the new SHA). Medium-risk conflicts go to the owner. The resolver's own
"operator commits present" guard still hands any PR with owner commits to the
owner.

### After the merge

A post-merge check watches the default branch's CI for the merge commit. If it
goes red: freeze autonomy for the project, open a **draft** revert PR (never
auto-merged), and notify the owner. The freeze is lifted by the owner.

### Consent, ledger, pause

- **Consent is its own opt-in.** The sprint approval card has a separate
  control, default off, beside Approve: "Let the crew merge low and medium
  risk changes in this project without asking each time. You will be told
  about each one. Lasts 30 days, then asks again." Approving a sprint without
  ticking it grants nothing, and declining consent does not require rejecting
  the sprint. Granting records `autonomy_consented_at` and `autonomy_expires_at`
  on the project; expiry returns the project to review-only until the owner
  renews. The scope and the duration are on the card, next to the control.
- **A working notifier is required.** Autonomy stays in shadow for a project
  until a test notification to its owner was delivered
  (`notifier_verified_at`). Each autonomous step writes its ledger event
  first, then merges, then notifies; if the notification fails, further
  merges for the project pause until one is delivered, and Home shows why.
  A silent merge is not allowed.
- **Ledger.** Every autonomous step writes an `autonomous_action` activity
  event: `action` (`merge`, `conflict_resolved`, `rebase`, `close_superseded`,
  `retry`), `pr_url`, `decision_id`, `risk`, `head_sha`, `gates` (name,
  passed, detail), and `undo` (the revert instruction or PR link).
- **Notify.** Each ledger event notifies the owner at once through the
  configured notifier. Owner preference can batch them into one digest per
  hour; the default is each one, as asked.
- **Home.** "Done without you" lists ledger events newest first with the gate
  results and an undo link.
- **Pause.** One click per project; `MINIONS_AUTONOMY=off` stops it everywhere.
  A paused crew still reviews and reports, and does not merge.

### Shadow mode first

Repo variable `MINIONS_AUTONOMY`: unset = shadow (gates run, the ledger
records "would merge", nothing merges), `on` = acts, `off` = stopped.
Shadow mode runs during the first beta cohort so the gates are proven on real
PRs before any merge happens.

## 9. Data

| Change | Where |
|---|---|
| `lane_sweeps` table and store | migration, 3-file pattern |
| `stage`, `stage_source`, `stage_evidence`, `launch_brief`, `launch_budget_usd`, `autonomy`, `autonomy_consented_at` | tenant project manifest JSON (no migration) |
| `PlanItem.wave` | `models/sprint_plan.py`, optional |
| `JobKind.PR_REVIEW` | `jobs/models.py` and the scheduler |
| `reviewed_head_sha` on engineer runs | payload field (no migration); already in the org repo |
| merge freeze store | port the org module and its migration |
| `autonomous_action` event | `activity_log`, no schema change |
| launch attribution | derived by join on `decision_id` and `sprint_number`; Actions minutes recorded on the execute job payload |

Every store goes through its factory, scoped by `tenant_id`; the tenant
scoping check must stay at zero unfiltered references.

## 10. Rollout

Order matters. Each step ships dark and is turned on per project.

**The first beta cohort (the week of Dec 21, 2026) runs shadow-only.** Tasks 1
to 3 ship alongside it because they change no behaviour. Launch mode (task 6)
and autonomy on (task 8) change the exact behaviours the cohort is there to
validate, so their enablement waits for a review of the shadow report: every
"would merge", the risk floor's disagreements with the planner's label, the
notifier's record, and the launch report. Nothing in this change is turned on
for a tenant before that review.

1. Lanes read model and Home view (no behaviour change).
2. Launch report instrumentation (so beta produces data from day one).
3. Review job and gates in shadow mode.
4. Stage classifier and launch brief at onboarding.
5. Per-lane capacity and the lane-gap input.
6. Launch mode, behind `MINIONS_LAUNCH` (unset = dry run, `on` = acts).
7. Launch budget caps enforced.
8. Autonomy `on` for beta tenants who consented.

## 11. Failure modes

| Risk | Mitigation |
|---|---|
| Parallel PRs conflict on a fresh repo | waves; `files` overlap serializes; the resolver; the review queue order |
| Review burden: a dozen PRs for a first-time user | review queue ordered by wave, risk and age; autonomy handles low and medium |
| Cost overrun | per-sprint caps, 70% warning, groomer capped per run, polling is free |
| A wrong autonomous merge | nine gates, head-SHA pinning, daily cap, post-merge check, draft revert, freeze, pause |
| Busy-ness that is not real | lane state is derived from job and task records; idle states carry reasons; no timers |
| Planning for a fresh repo invents the wrong thing | the brief is cited per item; the owner approves the sprint; contradictions are dropped |
| Stage guessed wrong | evidence shown; owner overrides; `unknown` asks |
| A tenant with no consent gets autonomy | consent recorded at approval; default is off without it |

## 12. Tests

- Pure functions: `lane_of`, `lane_state`, `assess` per lane, `classify_stage`
  (each signal and each threshold edge), `effective_cadence`, `launch_sprint`,
  `planning_blocker` in launch, the nine gates (one test per gate, each with a
  passing and failing case), and the gate-unreadable-fails case.
- Scheduler: launch cadence 24/48/48 then 168, daily scrum, the relaxed
  planning gate, a pending proposal still blocking.
- Planning: fresh plan with waves and the cap lifted; grounding drops a
  contradiction; the small-repo cap still applies to a mature repo.
- Autonomy: shadow mode merges nothing and records; conflict resolution
  re-triggers review; post-merge red freezes and opens a draft revert.
- Budget: a sprint at its share stops engineer runs; the 70% warning fires once.
- UI: lanes never show `working` without a job or task; parity guard stays
  green; every Home number still has one source.
- Tenant scoping check and the full suites for Python and web.

## 13. Open questions

1. ~~The definition of medium risk~~ Settled Dec 15, 2026: `Decision.risk`
   plus the protected-path policy, with the deterministic risk floor added
   after review.
2. Default `launch_budget_usd`: set from the first beta cohort's report.
3. Whether a POC-ready project should also get the full launch cadence, or
   only the lane breadth. This design gives it both; beta data may argue for
   less.
4. Whether the sprint-close summary replaces retro and demo or the product
   should add them as real rituals later.
