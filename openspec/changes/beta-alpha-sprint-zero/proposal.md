# Proposal: Beta/Alpha as Sprint 0 — the discovery phase before regular sprints

## Why

Owner direction (Sidd, Dec 31, 2026): Beta and Alpha are not ordinary first
sprints. They are the prerequisite phase — Sprint 0 — whose work is heavy
discovery up front: know the project and the owner, test the end-to-end
workflow, and map the future plan, the DevOps/infra, what is built and what is
lacking, what can be done and what permissions it needs. Regular sprints start
only after that phase completes.

Checked against `main` (0f99e40b), the machinery is half there and the
deliverable is missing:

- `src/minions/startup/` already holds identity, records, an action-aware
  gate, Beta transitions and a Beta→Alpha handoff (beta-startup-lifecycle,
  #724; migrations 0063/0064). But enrollment is OFF
  (`MINIONS_BETA_ENROLLMENT` must be exactly `on`) and no code sets a
  project's `startup_mode` to `beta`, so no real project ever enters it.
- The baseline Beta writes (`src/minions/baseline/`) is counts-level only:
  languages, package files, CI files present, has tests / has README, a
  stage guess. It says nothing about project type, deployment environments,
  GitHub gating, CI/CD shape, or permissions.
- Alpha does not exist. `src/minions/startup/fake_alpha.py` is a test-only
  consumer whose receipts every store refuses outside test enrollment. The
  `alpha_*` actions are defined in the gate and nothing performs them.
- The sprint counter (`src/minions/sprints/store.py`,
  `store_postgres.py`) returns 0 on its first bump for a project, so
  every legacy project's first sprint is number 0 — and an enrolled
  project's first regular sprint would be minted "Sprint 0" too,
  colliding with this phase's name, unless the close step advances
  the counter past 0 (item 5). The counter is keyed by project name
  only, not tenant; that is pre-existing and explicitly out of this
  change's scope. Because the close step now *writes* to that
  name-keyed row, this change does gate on the keying without fixing
  it: enrollment refuses a project name shared with another tenant's
  project, and the close advance runs only where the row is provably
  this project's alone (item 5).
- There is no discovery package: no single artifact a owner can read that
  says what was verified, how, and what is still unknown. The charter,
  the baseline, the #753 intelligence facts and the onboarding dossier each
  hold a slice, unassembled.
- #753 (merged) defers the Beta/Alpha lifecycle to #724, and its refresh
  skips an enrolled project before Beta (`enrolled_before_beta`). #720 and
  #721 are the Beta and Alpha briefs. Nothing yet states the Sprint 0
  contract that joins them: one lifecycle, one deliverable, one exit into
  Sprint 1.

## What changes

1. **Sprint 0 is one lifecycle with two phases.** The existing
  `StartupRecord` (phase `beta` → `alpha` → `done`, one per project
  generation) is the Sprint 0 record. No second record, no parallel flow.
  For an enrolled project, no normal sprint is planned before the record
  reaches `done` — the gate already holds cadence actions; this change
  makes that rule normative and closes the enrollment gap (task 1).
  The shipped mechanics are commit-once, so the lifecycle gets a
  bounded adaptation, not a rewrite (design.md, "Lifecycle mechanics
  adaptation"): a committed Beta is corrected by a new package
  revision, a closed Alpha resumes by a typed transition, and
  `sprint_zero_draft` is disabled under this model.
2. **The discovery package is the deliverable.** The package is
  published as immutable, materialized revisions, each pinned to
  (tenant, project, repo, generation, repo head SHA, package revision,
  Beta attempt, publish time), with a section per discovery area
  (design.md D1–D15): project identity, lifecycle class and
  application type, owner knowledge, repo/stack inventory, CI/CD,
  deployment environments, GitHub gating, built vs lacking, crew
  capabilities, permissions required, the workflow test, suggestions
  with the future plan and the charter, a maturity assessment, crew
  fit, a starter backlog, and template matches. Every section names
  its source and its verification; what could not be verified is stated
  as unknown, never filled in. Crew roles query a pinned revision;
  a decision always names the revision it was given against.
3. **Beta gathers and scores.** Beta's phase work is redefined as
  producing the package plus a scorecard: per section, verified (with
  the method), or unknown (with the reason) — and, separately, a
  maturity score per dimension on a defined 0–4 rubric, plus a
  prioritized findings list. Evidence confidence and maturity are
  different judgments and neither substitutes for the other. Sections
  Beta cannot source from existing stores are new collectors (task 3);
  the rest assemble from the baseline, the #753 intelligence facts,
  the charter and the onboarding dossier.
4. **Alpha re-verifies and demonstrates.** A real Alpha consumer replaces
  the fake one for enrolled projects. Alpha re-reads the evidence itself
  (a second pass, not a copy of Beta's receipts); a disagreement records
  a contest in an overlay on that package revision — the package itself
  is never edited. Alpha then demonstrates delivery through the existing
  gates, in two kept-apart classes: dry-run, nonbillable capability
  checks (capability only), and authorized real effects, where scope
  approval to open a PR and merge authority to merge it are checked
  separately and re-read at each effect — a project without merge
  authority still gets its PR, held for the owner's merge, while
  merge authority without scope approval opens nothing. Alpha also
  exercises the existing `alpha_direction` / `alpha_goal_meeting`
  and `alpha_planning` actions, producing decisions and a
  prioritized plan. Alpha closes with the existing dispositions
  (`proved` / `owner_held` / `partial` / `blocked`); `proved`
  requires meaningful delivered proof — direction and planning
  exercised, and a useful PR independently reviewed and checks-green
  at its exact pinned head, merged under merge authority with the
  merge receipt verified — so a delivered-unmerged PR closes
  `owner_held` / `partial` and a dry-run-only close is `partial`
  with reason `capability_only`. An owner may also record a scoped,
  expiring preauthorization for autonomous direction: noncritical
  unknowns then stop blocking after bounded retries, while material
  conflicts, missing grants and prohibited work always block.
5. **Sprint 1 planning is the exit.** When Alpha closes `proved`, or
  `owner_held` / `partial` with the owner's recorded acceptance — or
  a `partial` close only, under a live preauthorization covering its
  noncritical close reasons — Sprint 1 planning is triggered, even
  if an unrelated owner hold exists. A preauthorization never
  substitutes for acceptance of an `owner_held` close: an unresolved
  owner merge or authorization hold is the owner's to lift. A hold
  gates the item it names, never the planning trigger. Close and
  trigger are one durable step, so a crash can neither strand nor
  duplicate the trigger. That same close step advances the project's
  sprint counter past 0 exactly once: the counter's first bump
  returns 0 today (which is why every legacy project's first sprint
  is number 0, unchanged), so without the advance an enrolled
  project's first regular sprint would be minted "Sprint 0" and
  collide with this phase's name — with it, the first regular sprint
  is Sprint 1, and a retried close never advances twice. Two guards
  keep that write from ever touching another tenant's numbering.
  Enrollment refuses — visibly, on the enrollment surface, naming
  the shared-counter reason — a project whose name is shared with
  another tenant's project, until the counter is tenant-keyed in
  its own issue; and the close step advances the counter only
  where it can prove the name-keyed row is this project's alone —
  ambiguous or unreadable ownership blocks the close and the
  trigger with the reason recorded, mutates no counter, and leaves
  every legacy project exactly as it was. A separate scoped-counter
  fix can remove both guards later.
6. **Pause and resume are the same operation.** Pausing drives the
  operation to the real stopped state `reopen()` accepts — merely not
  running is not paused — and a paused Sprint 0 resumes its existing
  operation as a new attempt (the claim/lease/outcome machinery
  already supports this). Resuming changes no cap, grant, consent or
  cadence.
7. **Migration is by approval only.** Legacy projects are untouched and
  run exactly as before. State a project already has (an in-flight Beta,
  existing sprints) maps onto Sprint 0 by its recorded phase value only;
  anything further — and any migration of a live project's state — is a
  separate owner approval per project. Nothing is rewritten
  retroactively.

## Rollout and the owner's decision

- This spec authorizes no activation. Enrollment stays off and no
  project's `startup_mode` changes until Sidd says so, per tenant.
  Tasks that activate anything tenant-facing are marked **[OWNER]** in
  tasks.md.
- The first live run is the acceptance run on the test tenant
  (task 11), after the recorded 3-way green flag on this spec and on
  each implementation PR.
- Off is **not** a rollback, and this proposal does not claim it is:
  `enrollment_enabled()` gates new enrollment only, and an enrolled
  project's state is its persisted `startup_mode`. With enrollment
  off, no new project enrolls; already-enrolled projects stay
  enrolled, held and resumable, with their outstanding orders and
  approvals intact. Removing a project from Sprint 0 is a separate,
  explicit unenrollment act — generation-fenced, drained, and
  [OWNER]-approved (design.md, "Migration").

## Not in this change

- #753's knowledge refresh internals and the #817 source inventory: this
  change consumes their facts as evidence; it does not change them.
- #724's gate mechanics (`authorize`, `gate`, transitions): kept,
  except the five bounded adaptations design.md names (correction by
  revision, Alpha resumption by typed transition, `sprint_zero_draft`
  disabled, enrollment/close durability, acceptance/finish
  compare-and-swap). Where #724's framing and
  this one differ, this change governs the Sprint 0 contract and #724
  governs the mechanics it already shipped.
- No new scheduler, no second database. The package is assembled from
  existing stores plus structured receipts on the Sprint 0 operation;
  a dedicated package table, if receipts prove too small, is a separate
  additive change.
- Caps, cadence, consent and tenant settings do not change. Alpha's
  authorized demonstration uses only consent a project already carries.
- The sprint counter's name-only keying (project name, no tenant) is
  pre-existing and is not fixed, re-keyed or widened by this change;
  it belongs in its own issue. Within that existing keying, this
  change advances an enrolled project's counter past 0 at close only
  under the item 5 guards — enrollment refuses a name shared with
  another tenant's project, and the advance is preconditioned on the
  row being provably this project's alone — so the advance never
  writes another tenant's counter.

## Open questions for the owner

1. **Deployment evidence.** May the deployment-environment section read
   the tenant's hosting account (a new read-only connection), or stay
   with repo and CI evidence (workflow files, deploy configs) for now?
   Until answered, repo and CI evidence only, and the section says so.
2. **Alpha's demonstration on a real repo.** Is one authorized
   low-risk PR under a project's existing scope approval (merged only
   where it also carries merge authority) the right delivered proof
   for `proved`, or should the first live Alpha be dry-run only —
   accepting that its closes then land as `partial` /
   `capability_only`? Until answered, dry-run only outside the test
   tenant.

## Risk

Each task names its risk. Anything that changes how existing sprints are
planned, sets `startup_mode`, turns enrollment on, or migrates a live
project's state goes to the owner first.
