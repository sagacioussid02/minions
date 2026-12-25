# Delivery floor + owner feedback

## Why

The work-orders change (#626–#636) made sprint items concrete and checked
them at plan time, at PR time, and again on `main` after merge. But a sprint
can still deliver nothing and nobody with authority finds out in time to
steer. The evidence is from the soul-problem discussion (Dec 24, 2026;
Claude's evidence pass over the product repo and the Neon DB):

1. **"Blocked" is terminal and counts as "ended".**
   `launch/close.py:is_closable` treats a sprint as over when every task is
   merged, cancelled or blocked, and `sprint_audit/close.py` closes on the
   same predicate. A sprint whose orders all block can close within hours
   with zero merges — hello-minions Sprint 24 closed invalid exactly this
   way — and nothing re-dispatches a blocked order when its cause is fixed
   (go-tally's FormatMoney stayed blocked on a Dec 21 failure whose cause
   #612/#619 removed). Blocked orders go to the owner as "Edit the plan
   so…" questions instead of the crew replanning.
2. **There is no timebox.** A sprint is a Decision Record with a number.
   The `sprints` lifecycle table (window, cadence, kpi_verdict) exists but
   holds 0 rows in production; ts-tally and go-tally Sprint 0 opened
   Dec 16–17 and are still open. A sprint either never ends (it waits on
   the owner) or ends at once (everything blocked). Without a window,
   "the sprint must deliver at least N" has no moment at which it is
   checked.
3. **Nothing counts delivery.** KPIs report engineering health
   (`project_kpis`: ci_pass_rate, ci_duration, rework_rate,
   changes_with_tests — all PE-set, none owner-set) and planning reads
   none of them. No number answers "did this sprint ship enough?", and
   merges are the wrong unit anyway: merging is owner-gated today, so a
   floor on merges would punish the crew for the owner's wait and push
   the crew toward PRs that dodge the owner.
4. **Owner feedback evaporates.** The owner can answer questions and set
   goals, but "what I liked / what to look into next" about a sprint's
   shipped work is recorded nowhere planning is obliged to read.
   `agent_learning` holds ~1,300 rows, but most are hourly scrum
   restatements — a log, not learning — split across two project keys
   (`go-tally` and `<tenant>:go-tally`), and only the engineer reads any
   of it (review themes). The planner never learns, so it keeps planning
   the same failing shapes.

The owner's direction (Dec 24, 2026): every sprint delivers against a
**floor** — a minimum number of work orders brought to ready per sprint —
the sprint runs on a **cadence the owner sets**, and at sprint close the
owner gives **feedback the next plan must consume**. Claude's refinements,
adopted here: timebox first; count `crew_ready` and `merged` separately
and put the floor on `crew_ready` until the owner turns crew merging on;
the PO replans blocked orders automatically instead of asking the owner
to edit the plan; the waiver is the owner's alone; feedback rides the
existing Question Records, not a new store.

## What changes

- **Timebox.** A sprint's window is derived from facts that exist: the
  sprint's approval time plus the project's effective
  `planning_cadence_hours`. Inside its window a sprint no longer closes
  because its tasks blocked; it closes at window end (or when everything
  landed, or when the next plan is approved, as today), and the floor is
  evaluated at close.
- **Floor accounting.** One pure computation over a sprint's tasks, PRs
  and questions yields `crew_ready` (crew-approved, CI green, work-order
  checks passing, merge ask delivered, and the PR meaningful under
  `sprint_audit/rules.py:judge_pr`), `merged`, and `waiting_on_owner`.
  The floor is 1 for a project's first sprint and 2 after; it applies to
  `crew_ready`, and to `merged` once the owner has turned crew merging
  on for the project. The result is written as a `sprint_floor` activity
  record and shown in HQ as "N ready · M merged · K waiting on you",
  with a BELOW FLOOR state when the sprint closes short.
- **Waiver.** Closing below floor files one owner question
  (kind `floor_waiver`) proposing a waiver. Only the owner's answer
  grants it, recorded with the owner's reason. The PO can propose; it
  cannot grant, and the question is never PO-judged or
  deadline-defaulted.
- **Automatic replan.** When an order blocks inside its sprint's window,
  the PO replaces it with one smaller order that passes the plan-time
  gates — at most one replan per order, two per sprint. The blocked
  order is marked superseded by its replacement instead of ending, and
  no "Edit the plan so…" owner question is filed for a blocked order the
  replan can still replace.
- **Owner feedback.** At sprint close the owner gets one compact
  Question Record (kind `sprint_review`): thumbs up/down per shipped
  order plus one "look into next" line. The next plan cannot pass the
  planning rules until every look-into line and every thumbs-down repair
  maps to a plan item or an explicit PO response the owner can see.
  A thumbs-down on a merged order files a repair order into the next
  sprint. Thumbs never count toward the floor.
- **KPI steering.** Owner and PO KPIs carry targets in the existing
  `project_kpis` store (`KpiDef.target` already exists). Planning
  receives current-versus-target from `kpi_values`; every plan item
  names the KPI it moves or "none"; a plan rule requires at least one
  order per off-target KPI; the sprint-close report shows the change
  per order.
- **Learning that is learning.** At sprint close, one `agent_learning`
  row per order: role, kind of order, outcome (merged / blocked reason
  code / owner's thumbs). The planner reads the top rows for its project
  (both project keys). Scrum restatements stop being written as
  learning rows.
- **Cadence the owner can set.** `planning_cadence_hours` is exposed in
  HQ project settings (the `project_settings` store the Python side
  already reads); the effective cadence — settings override, else the
  manifest value — is the sprint window the timebox uses.

## Out of scope

- The category-versus-diff rule, repair-direction rule, and retitle
  detection from the same discussion (guardrails follow-up).
- Making the planning scheduler itself fire on the settings cadence
  (the window uses it; the scheduler's firing cadence is a follow-up).
- Any change to merge consent: the floor never merges anything, and
  `crew_ready` exists precisely so the crew is not graded on the
  owner's merge click.
- Migrating or merging the historical split `agent_learning` rows;
  reads normalise across both keys, writes use the bare project key.
