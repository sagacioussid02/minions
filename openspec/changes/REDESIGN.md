# Minions redesign: the plan

Owner decision (Dec 17, 2026). This file indexes the redesign brief's requirements (R1 to
R19 plus the cross-cutting rules) as 14 OpenSpec changes in 6 phases. Each change has its
own proposal, design, spec and tasks. Each task ships as one PR based on `main`.

Design goals, in priority order:

1. **Debuggability first.** One run record per unit of work. States are always explicit. A
   stall says where it stopped and why.
2. **Grounded, always.** A repo fact is derived from the repo and cites its source.
3. **Permissions are data.** They are stored per project, shown to the owner, and checked
   before the crew acts.
4. **The owner is never blocked.** Questions don't block anything. Each one has a default
   and a deadline.

## Phases

| Phase | Change | Covers | Status |
|---|---|---|---|
| 0 | `run-records` | Cross-cutting: run records, machinery-first failures, spend per run, one source of truth | Done |
| 0 | `project-settings` | R10 (permissions as data), and the R15 risk gate's stored permission | Done (org repo port open) |
| 1 | `onboarding-v2` | R1 (kept), R3 (default storage shown as a choice), R5 step, R10 step, resumable flow | Done |
| 1 | `dossier-at-onboarding` | R7, R8: dossier at onboarding, working agreements, dossier PR merges on approval | Done |
| 1 | `ten-sprint-plan` | R4, R9. Absorbs `project-direction` tasks 7 and 8; the sprint goal flow | Done except tasks 4 and 5 (parked) |
| 1 | `sprint-audit` | Every sprint must have merged PRs with meaningful changes; the Auditor validates each sprint | Done |
| 2 | `team-presets` | R5, R6: one roster source, Lean/Full presets, the crew says hello, a Team panel | Done |
| 2 | `crew-context` | R11: one shared context bundle built from stored records | Done |
| 2 | `question-overlays` | R10: non-blocking overlays, each question scoped to the work it blocks | Done |
| 3 | `engineer-loop` | R12, R13, R14, R15: peer review, design questions to the PE, QA gating, self-verification | Done (shadow by default) |
| 3 | `engineer-conflicts` | R16: the engineer resolves conflicts, re-runs checks, escalates with analysis | Spec written |
| 3 | `engineer-learning` | R17: review themes become guidance the next PR reads | Spec written |
| 4 | `leadership-kpis` | R18, R19: PE technical KPIs and design queue, PO non-technical KPIs and progress | |
| 5 | `byo-storage` | R2: the owner's own S3 location; per-tenant encryption keys | |

## Decisions already made

- **Storage.** R3 (default storage, presented as an explicit choice) ships in Phase 1. R2
  ships last, once everything else is in. The storage choice states only what is true:
  "Stored in Minions' database, encrypted at rest by our database provider."
- **Sprint goals.** The owner can set a goal for each of the next 4 sprints. These goals are
  pinned and labelled "set by you". The crew plans around them and never overwrites them.
  Sprint 1 uses the owner's goal word for word.
- **Sprint goal when the owner set none.** The crew drafts a grounded goal: it cites the
  dossier, the direction's milestone and recent work. The owner is asked to confirm it, with
  a deadline. With no answer by the deadline, the CTO, PO and PE settle on a goal that stays
  within low to medium risk. The sprint goes ahead on that goal, and the proposal says it
  was not confirmed.
- **Every sprint is audited.** When a sprint closes, the Auditor checks it. It must have
  merged PRs. Each PR must make a meaningful change, judged from its diff (paths and size),
  never from its description. The work must trace to the sprint goal. The verdict is valid,
  thin or invalid, with reasons. It is recorded and shown to the owner, and the next
  sprint's planning reads it.
- **Teams.** Every project has a clear team. A preset provisions the whole crew, each
  member introduces themselves on the project, and the project page shows who works on it.
- **One merge gate for every project.** The founder's projects included. Existing projects
  are migrated to settings that match today's behaviour.
- **Order.** Phase 0 first.

## Delivery

The owner authorized merging redesign PRs to `main` without review. Every commit title
starts with `[redesign] <change> <task>:` so the commits can be found and reverted.
Migrations are additive only: new tables and new nullable columns.

## Beta cut line (proposed)

Phase 0, Phase 1, `team-presets` and `question-overlays` ship before the beta cohort starts.
These are the parts a beta user sees. Phases 3 and 4 land during the beta in shadow mode.
Phase 5 comes last.

## Parked

`project-direction` tasks 7 (phase 2 of the direction meeting and its triggers) and 8 (the
direction page) are parked. They return inside `ten-sprint-plan`.
