# Ten-sprint plan and sprint goals

Owner decision (Dec 17, 2026), redesign Phase 1. Every project SHALL end onboarding with a
stored ten-sprint plan (its direction) that sprint planning follows. The owner SHALL be
able to record, per project, a vision, targets and a goal for each of the next 4 sprints.
Goals the owner sets are pinned, labelled "set by you", and outrank anything the crew
infers. Sprint 1 uses the owner's goal word for word. When the owner set no goal, the crew
drafts a grounded one and asks the owner to confirm it; without an answer by the deadline,
the CTO, PO and PE settle on a goal within low to medium risk and the plan says it was not
confirmed. This change absorbs `project-direction` tasks 7 and 8.

## Why

Checked against `main` on Dec 17, 2026:

| Need | What exists | Gap |
|---|---|---|
| R9: a 10-sprint plan | `direction/` (model: 3 milestones over 10 sprints, 2 concrete sprints, no dates), store, phase 1 session (PO, CTO, Manager, at most 5 questions with defaults and a 72 h decide-at), `DecisionType.ROADMAP`, planning traces items to a milestone (#438) | Nothing queues the session; phase 2 (revise, submit) is not built; no page shows it (parked tasks 7 and 8) |
| R9: goals from the analysis when the owner gave none | The session reads the profile, baseline and brief | It does not read the dossier, and does not weigh monetization, personal use or functionality as stated assumptions |
| R4: vision, targets, 4 sprint goals | Fragments: onboarding brief `goal`, Q&A purpose; `ProjectDirection.vision` | No structured place for the owner's own vision, targets or per-sprint goals; no overlay |
| Owner's goal outranks the crew's | Planning writes its own `goal` | Nothing pins a goal |

## What changes

1. **Intent in project settings.** A new `intent` section: vision (≤ 3 sentences),
   targets (≤ 5), and sprint goals keyed by absolute sprint number for the next 4 sprints.
   Versioned with history like the rest of settings. Set at onboarding (`onboarding-v2`)
   or in an overlay opened from the project card.
2. **Direction session triggers and phase 2** (parked task 7). Queued after the onboarding
   analysis (`dossier-at-onboarding`), at sprint 10 of the current direction, and on the
   owner's "re-plan". Never two pending. Phase 2 revises once every question is answered or
   its deadline passed; unanswered defaults become assumptions; the `roadmap` decision is
   filed and the owner emailed once. The owner's intent is the session's first input;
   with none, the PO derives goals from the dossier, weighing monetization potential,
   personal use and functionality, and states each as an assumption.
3. **Direction page** (parked task 8): `/hq/projects/[slug]/direction`.
4. **Sprint goal flow.** Before each sprint is planned its goal is settled:
   - **Set by you:** the owner's pinned goal, word for word.
   - **Confirmed:** the crew drafted a grounded goal (citing the dossier, the milestone and
     recent work) and the owner confirmed or edited it.
   - **Not confirmed:** no answer by the deadline; the CTO, PO and PE picked the goal, and
     the plan holds only low- and medium-risk items.

   The sprint proposal records the goal, its source and the milestone it serves.
5. **Planning works to the direction in use.** The approved direction, else the proposed
   one shown as "not approved yet", so sprint 1 always traces to milestone 1.

## Out of scope

- PO and PE KPIs (`leadership-kpis`).
- Milestone check-ins between re-plans, the portfolio view (`project-direction` "Later").

## Impact

- `settings/model.py` (`Intent`), generated schema and wording, Settings history paths.
- `direction/` (phase 2, triggers, inputs from intent and dossier), worker handler for
  `direction_session`, scheduler triggers.
- `scheduled/weekly_planning.py` and `crews/planning.py` (the settled goal, goal source,
  risk cap when not confirmed).
- `questions/` (a `sprint_goal` question kind with default and deadline).
- Web: intent overlay, direction page, goal source chip on the Sprint board.
- No migration: `jobs_kind_check` already has `direction_session` (0045).
