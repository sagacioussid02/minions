# Always-busy crew and all-hands launch sprints (#347)

Owner decision (Dec 15, 2026). A first-time user should see the crew working
on something at every moment, and should see the bulk of what the crew can do
inside their first week. Both are product goals for tenants. Scope is tenants
only; the founder portfolio is out of scope for now. The launch-cost numbers
will come from beta users, so this change includes the instrumentation that
produces them.

## Why

A tenant project looks idle most of the time, and the code makes that the
correct behaviour. Every row below was checked against `main` on Dec 15, 2026.

| Limit | Where | Effect |
|---|---|---|
| One sprint plan and one scrum per project per week | `planning_cadence_hours`, `scrum_cadence_hours`, default 168 (`models/manifest.py`) | Nothing new for days |
| No planning while a sprint is pending or in flight | `planning_blocker` in `scheduled/scheduler.py` (#229, #328) | Sprint N+1 waits for every PR of sprint N |
| One initiative item in flight per project, 3 filed per week | `InitiativeConfig` | No parallel work |
| Initiative runs once a day | `INITIATIVE_INTERVAL` = 24h | Slow to notice work |
| A repo with nothing documented gets at most 2 items | `SMALL_REPO_CAP` (#299) | A fresh project gets the smallest sprint |
| 5 open crew PRs per project | `FlowControl.max_open_prs` | Caps parallel PRs |
| Free sandbox lifetime spend cap | `sandbox_budget_usd` | Work stops after a small total |
| No source of feature or enhancement work between sprints | no collector | Only chores are found |
| **No PR review job for tenants** | `JobKind` has no review kind; `pr_review_loop` is a founder cron | Tenant PRs are never crew-reviewed or merged |

The #299 cap is right for a mature repo with nothing to do: the crew must not
invent work it cannot build. A fresh project is different. It has nothing
documented because the work does not exist yet, and the owner's goal is the
source of that work.

### Findings that shape the design

1. **The review loop's merge branch is not safe to turn on for tenants as
   it stands.** It merges when review is `crew_approved`, CI succeeds and
   `owner_must_merge` is false. It has no risk check, no path policy, no
   `needs-approval` label check, no merge freeze, and its approval is not
   pinned to the head SHA. Wiring it to tenants unchanged would merge any
   crew-approved PR. The gates in the autonomy spec come first.
2. **Merge freeze, head-SHA pinning and the dependency guard exist only in
   the org repo.** They must be ported before autonomy is on.
3. **Charters and the kickoff meeting are org-only.** A tenant has a project
   description, owner guidance and the repo profile. A fresh project needs a
   **launch brief** (the owner's goal in a few lines) captured at onboarding.
4. **No retro or demo ritual exists.** Planning, scrum, refinement and the
   PR review loop do.
5. **Lanes can be derived.** Task category, owner role and initiative source
   already say which lane work belongs to, so no `lane` column is needed on
   work items. Only the record that a lane was swept and found nothing is new.
6. **Parallel-safe planning already exists.** War room mode (`PlanItem.files`,
   non-overlapping items run in parallel) is reused for launch waves.

## What changes

1. **Lanes.** Nine lanes per project: feature, bug, review, security, devops,
   maintainability, infrastructure, incident, enhancement. Each shows
   `working` (a task or job says so), `queued`, or `idle` with a recorded
   reason. A security collector and a lane-gap input to initiative triage
   (the "groomer") fill lanes that have no source today.
2. **Per-lane capacity.** One in flight per lane plus a project cap, replacing
   one in flight per project.
3. **Stage at onboarding.** A deterministic score classifies each project
   `fresh`, `poc_ready` or `unknown`, shows the evidence, and lets the owner
   override it. Fresh projects also capture the launch brief.
4. **Launch sprints.** The first three sprints are launch sprints: planning
   gaps of 24h, 48h and 48h, daily scrum, plans of up to 12, 10 and 10 items
   in dependency waves, a higher open-PR cap, and a sprint-close summary.
   No manifest is rewritten; the effective cadence is computed.
5. **Launch budget and the beta report.** A separate operator-funded budget
   with per-sprint caps, and a launch report so beta users produce the real
   cost numbers.
6. **Autonomy with a ledger.** After one owner approval, the crew resolves
   conflicts and merges low and medium risk PRs, behind a gate list, and
   tells the owner about every autonomous step. It ships in shadow mode first.

## Not changing

- The four safety rules in `agents/safety.py` and the GitHub client's refusal
  to push to `main`, `master`, `trunk`, `develop`. Merge stays the explicit
  `merge_pull_request` call; branch protection still decides.
- The sprint decision stays owner-approved. High-risk work stays owner-only.
- No fake activity: an idle lane says why it is idle.
- Dry run by default for anything that spends money.

## Out of scope

The founder portfolio (ported later, as with initiative), GitHub App scope
changes, pricing, and a charter or kickoff meeting for tenants.

## Capabilities

`lanes`, `stage-and-launch`, `launch-budget`, `autonomy`. Requirements and
scenarios are in `specs/`.
