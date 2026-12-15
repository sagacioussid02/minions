# Always-busy crew and all-hands launch sprints (#347)

Owner decision (Dec 15, 2026). A first-time user should see the crew
working on something at every moment, and should see the bulk of what the
crew can do inside their first week. Both are product goals for tenants.
Scope is tenants only; the founder portfolio is out of scope for now.

## Why

Today a tenant project looks idle most of the time, and the limits in the
code make that the correct behaviour:

| Limit | Where | Effect |
|---|---|---|
| One sprint plan and one scrum per project per week | `planning_cadence_hours` / `scrum_cadence_hours` default 168 | Nothing new for days |
| One initiative item in flight per project, 3 filed per week | `InitiativeConfig` | The crew can't run in parallel |
| No new planning while an approved sprint is in flight (#229) | `scheduled/scheduler.py` | Sprint N+1 waits for every PR of sprint N |
| A repo with nothing documented to do gets at most 2 items | `SMALL_REPO_CAP` (#299) | A fresh project gets the smallest sprint |
| 5 open crew PRs per project | `FlowControl.max_open_prs` | Caps parallel PRs |
| Free sandbox lifetime spend cap | `sandbox_budget_usd` | Stops work after a small total |
| No source of feature or enhancement work between sprints | no collector | Only chores are ever found |

The #299 cap is correct for a mature repo with nothing to do: the crew
must not invent work it cannot build. A fresh project is different. It has
nothing documented because the work does not exist yet, and the owner's
goal (the charter) is the source of that work.

## What changes

1. **Lanes.** Each project has nine lanes: feature, bug, review, security,
   devops, maintainability, infrastructure, incident, enhancement. Each
   lane shows `working` (a task or job says so), `queued`, or `idle` with
   the reason and the time of the last sweep. An agent is shown working
   only when a job or task record says so. A backlog groomer and a security
   collector fill lanes that have no source today.
2. **Per-lane capacity.** One item in flight per lane and a project-wide
   cap, replacing one in flight per project. Budget, open-PR and merge
   freeze gates stay.
3. **Stage at onboarding.** A deterministic check (no LLM) classifies each
   project `fresh` or `poc_ready` from the repo profile, shows the evidence,
   and lets the owner override it.
4. **Launch sprints.** The first three sprints of every project are launch
   sprints: bigger plans, shorter sprints (24h, then 48h, then 48h), more
   parallel PRs, all rituals, and a visible "Launch sprint 2 of 3" state.
   A fresh project plans from its charter to a working POC. A POC-ready
   project plans breadth across the lanes (hardening, security, tests,
   enhancements).
5. **A launch budget.** A separate, operator-funded budget with a cap per
   sprint, so launch spend never silently drains the tenant's own cap.
6. **Autonomy with a ledger.** After one owner approval of the sprint, the
   crew resolves conflicts and merges low and medium risk PRs without
   further approval, and tells the owner about every autonomous step.

## Not changing

- The four safety rules in `agents/safety.py` and the GitHub client's
  refusal to push to `main`, `master`, `trunk`, `develop`.
- The sprint decision stays owner-approved. High-risk work stays owner-only.
- Merge freeze keeps stopping every autonomous merge.
- No fake activity: an idle lane says why it is idle.

## Out of scope

The founder portfolio (the org repo ports this later), changes to the
GitHub App scopes, and pricing.
