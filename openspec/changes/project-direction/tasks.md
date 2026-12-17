# Tasks: Project direction

One PR per task, each based on `main`. The migration (task 0) is applied by
the owner before any PR that needs it merges.

- [x] **0. Migration** (`0045_project_direction.sql`)
  `project_baselines`, `project_summaries`, `project_directions` (tenant_id
  default, RLS like the other tenant tables); `jobs_kind_check` gains
  `progress_summary` and `direction_session`.

## A. What changed

- [x] **1. Baseline store and capture**
  3-file store; `weekly_planning` writes it from the first profile; a
  one-off backfill (`minions direction backfill-baselines`, dry run by
  default) rebuilds it from the repo's GitHub tree at the last commit before
  each project's first proposal, with source `reconstructed`. Pure `baselinePoints(facts)` on the web. Depends on 0.

- [x] **2. Progress summary job**
  3-file store; `progress_summary` job kind and handler (quiet success);
  scheduler queues it after a newer merge, at most once per 6 h;
  `classify_change_paths`; model writer fed titles and changed paths only
  (no PR bodies); checks for citations, area backed by path classes, banned
  status words and named paths; 5-point cap; the path-labelled fallback.
  Tests: a "CI green" body never reaches the writer, an unbacked CI point is
  dropped, "all tests pass" is dropped, fallback labels from paths, burst of
  merges makes one job, dry run makes no call. Depends on 0.

- [ ] **3. What changed card**
  On `/hq/projects/[slug]`: baseline, functional, non-functional, in
  progress, by the numbers; PR disclosure per point; empty and "Updating"
  states; Home project rows link to it. Read-time loaders tenant-scoped,
  `.cjs` tests for the pure parts. Depends on 1 and 2.

## C. Who is asking

- [x] **4. Question attribution**
  `team_of(role)` in `models/roles.py` and a generated web copy with a drift
  test; crew vs system rule (`asker_role` in `RoleName`); system process
  labels; optional `why` and `default_answer` on `QuestionRecord`; the
  inbox, question email and decision page show the asker line; #413's
  escalations fill `why`. No migration.

## B. Direction

- [x] **5. Direction model, store and decision type**
  `ProjectDirection` model with its limits (vision length, 2 to 4 goals, 3
  milestones over 10 sprints, 2 concrete sprints, no date fields);
  `DecisionType.ROADMAP`; 3-file store with the one-approved, one-pending
  rule and supersede on approve. Depends on 0.

- [x] **6. Direction session, phase 1**
  `crews/direction.py`: PO, CTO, Manager voices; question selection (at most
  5, each with asker, `why`, `default_answer`, `decide_at` 72 h); grounding
  checks with one retry; transcript stored as a meeting; dry-run gate.
  Depends on 4 and 5.

- [ ] **7. Direction session, phase 2 and triggers**
  Revise when all answered or the last deadline passed; defaults become
  assumptions; submit the `roadmap` decision and email once. Scheduler:
  on onboarding (same pass as Sprint 0), staggered rollout for existing
  projects, re-plan at sprint 10, never two pending. Direction questions
  skip the PO judgment meeting. Depends on 6.

- [ ] **8. Direction page**
  `/hq/projects/[slug]/direction`: status badge, vision and goals, three
  milestone columns, assumptions, transcript and attributed questions;
  owner approve, edit (new approved version), re-plan and reject. Depends
  on 5 and 7.

- [ ] **9. Planning traces to the direction**
  Direction and current milestone in the planning prompt; `PlanItem.milestone`;
  unknown-milestone grounding check (retry, then off-roadmap); milestone
  chip and off-roadmap count on the Sprint board. Depends on 5.

## Later (own change)

- Milestone check-in between re-plans (drift note from the Manager).
- Portfolio view: every project's vision and current milestone on one page.
- Owner-to-crew discussion about the direction outside the question round.
