# Leadership KPIs (R18, R19)

Redesign Phase 4. The Principal Engineer (PE) SHALL set and track technical KPIs for each
project, own the design questions engineers raise, and suggest better architecture to the
owner. The Product Owner (PO) SHALL set non-technical KPIs from the owner's targets and
SHALL be able to say, from stored records, how the project stands against its ten-sprint
plan and what happens next.

## Why

Checked against `main` on Dec 18, 2026:

| Need | What exists | Gap |
|---|---|---|
| R18: technical KPIs with current values | Engineer run records, CI check runs, sprint audits | No KPI concept anywhere |
| R18: design questions go to the PE, not the owner | engineer-loop files them with `target_role="principal_engineer"`; the review pass answers them | The owner's overlay, "needs you" count and request lists don't filter by target, so the owner sees them too |
| R18: architecture suggestions to the owner | The PE pitches inside sprint planning | No channel separate from planning |
| R19: non-technical KPIs | `intent` targets in project settings | Nothing turns a target into a tracked value |
| R19: progress against the plan, and what is next | Direction milestones, sprint audit verdicts, upcoming rituals | No single answer from them |

## What changes

1. **The PE's queue.** Design questions leave the owner's surfaces and show on the project
   page under the PE. One the PE could not settle by its deadline takes its default, as today.
2. **Technical KPIs.** A small fixed catalogue, computed from stored records and GitHub
   with no model call. The PE picks which apply and what "good" is.
3. **Architecture suggestions.** At most one open per project, with reasoning and the files
   it is grounded in. The owner accepts (it becomes planning input) or dismisses it.
4. **Non-technical KPIs.** One per owner target. Values the repo can't show are entered by
   the owner and labelled "reported by you".
5. **Progress.** A deterministic view: milestone, sprint verdicts, KPI trends and the next
   rituals, shown on the project page and read by the PO when answering.

## Out of scope

- Test coverage. Nothing records it today; it needs its own change to read CI output.
- Connecting product analytics or revenue systems.
- Building the parked direction phase 2 and page (`ten-sprint-plan` tasks 4 and 5). Where a
  project has no direction, progress says so.

## Impact

- One additive migration (two new tables).
- New `src/minions/kpis/` (model, rules, 3-file store).
- `scheduled/scrum.py` (daily computation; no new job kind).
- Web: project page panels; owner question queries.
