# Design: leadership KPIs

## D1. Storage

`project_kpis`: tenant, project, key, kind (`technical` | `outcome`), label, unit, good
direction (`up` | `down`), target (nullable), set_by (seat or owner), source
(`computed` | `owner_reported`), active.

`kpi_values`: tenant, project, key, day, value (nullable), sample size, evidence (PR numbers,
check runs), unique per (tenant, project, key, day).

Both tenant scoped with RLS. A null value means "not measured" and is shown as that, never
as zero.

## D2. Technical catalogue (no model call)

Each is over the trailing 14 days, from the sources named.

| Key | Meaning | Source |
|---|---|---|
| `ci_pass_rate` | checks that passed on the default branch | `list_workflow_runs` |
| `ci_duration` | median minutes per CI run | `list_workflow_runs` |
| `changes_with_tests` | share of merged code PRs that also changed tests | PR files, `classify_path` |
| `rework_rate` | share of crew PRs that got "changes requested" | engineer run reviews |
| `defect_rate` | bug issues opened per merged PR | GitHub issues labelled bug, merged runs |
| `red_merges` | merges whose commit went red | post-merge records |

Under 3 samples the value is null. A project with no CI gets null for the CI keys with the
reason. The PE's defaults are the first four; the PE (or the owner) can add, drop or set a
target. Workflow runs and issues are read live from GitHub; reviews and merges come from stored
records. Task 2 checks each source (and, for GitHub, the install's read permission); one it
can't read stays null with the reason.

Computed by the execute sweep, at most once every 20 hours per project (it has the GitHub
clients and runs far more often than the scrum). Founder projects, which have no workspace id,
are not computed. A failure of one KPI or project never stops another.

`defect_rate` and `red_merges` have no stored source yet. They are in the catalogue and show
"not measured" until one exists.

**Freshness.** The pass depends on the sweep running, so each project stores when its KPIs were
last computed, whether or not any value changed. The panel and `progress_against_plan` show
that time, and mark the values stale when it is more than 36 hours old.

## D3. The PE's queue

A design question (`target_role = "principal_engineer"`) is excluded from the owner's overlay,
"needs you" count, upcoming list and request list, by one rule on each side (web and Python)
pinned by tests. The question sweep no longer hands it to the PO and the owner after a day;
unanswered at the decide deadline, it is withdrawn and the asker's default stands. It reaches
the owner when escalated, or when its topic is owner-only (money, credentials, legal,
protected paths). Questions for other roles are unchanged. The project page lists the PE's
open and recently closed questions, read only.

This applies in every `MINIONS_ENGINEER_LOOP` mode. In shadow the question blocks nothing
and still belongs to the PE.

## D4. Architecture suggestions

A PE pass, at most weekly, reads the dossier, the KPI values and recent PR paths and returns
nothing or one suggestion: problem, proposal, why, and the files it rests on. It is dropped
unless every named file exists. Stored as a question to the owner that blocks nothing, with
the default "not now". Accepted ones are planning input. Dry run unless
`MINIONS_PE_SUGGESTIONS=on`.

## D5. Outcome KPIs

For each `intent` target there is one KPI, at most 5, stored as `outcome`: the target's own
words as the label, "up" as the direction, no unit until the owner gives one. It is made
without a model call, by the same sweep that computes the technical KPIs, so a new target
shows within one sweep. Every outcome KPI is `owner_reported` for now: the owner enters a
value and a unit on the project page, labelled "reported by you" with its day. Computing
one from the repo (milestone items merged) is left for later. A removed target switches its
KPI off and keeps its history; one the owner turned off stays off.

## D6. Progress

`buildPlanProgress` (web/lib/plan-progress.ts), the `progress_against_plan` of this design,, pure over: the direction in use and its
current milestone (or "no direction yet"), sprint number out of 10, the last sprint audit
verdicts, KPI latest value and change over 14 days, pinned sprint goals, and the next
queued rituals. The project page renders it, and the PO's answers are given it as context,
so both say the same thing.
