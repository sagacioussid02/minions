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
2. **The discovery package is the deliverable.** A versioned package,
  pinned to (project, generation, Beta operation, baseline version), with
  a section per discovery area (design.md D1–D11): project identity and
  type (greenfield vs mature), owner knowledge, repo/stack inventory,
  CI/CD, deployment environments, GitHub gating, built vs lacking,
  crew capabilities, permissions required, the workflow test, and
  suggestions with the future plan and the charter. Every section names
  its source and its verification; what could not be verified is stated
  as unknown, never filled in.
3. **Beta gathers and scores.** Beta's phase work is redefined as
  producing the package plus a scorecard: per section, verified (with
  the method), or unknown (with the reason). Sections Beta cannot source
  from existing stores are new collectors (task 3); the rest assemble
  from the baseline, the #753 intelligence facts, the charter and the
  onboarding dossier.
4. **Alpha re-verifies and demonstrates.** A real Alpha consumer replaces
  the fake one for enrolled projects. Alpha re-reads the evidence itself
  (a second pass, not a copy of Beta's receipts); a disagreement marks
  that package section contested. Alpha then demonstrates delivery
  through the existing gates, in two kept-apart classes: dry-run,
  nonbillable capability checks, and — only where the project already
  carries recorded merge consent — an authorized low/medium-risk PR and
  merge. Alpha closes with the existing dispositions
  (`proved` / `owner_held` / `partial` / `blocked`).
5. **Sprint 1 planning is the exit.** When Alpha closes `proved`, or
  `owner_held` / `partial` with the owner's recorded acceptance, Sprint 1
  planning is triggered — even if an unrelated owner hold exists. A hold
  gates the item it names, never the planning trigger.
6. **Pause and resume are the same operation.** A paused Sprint 0 resumes
  its existing operation as a new attempt (the claim/lease/outcome
  machinery already supports this). Resuming changes no cap, grant,
  consent or cadence.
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
- Off is a true rollback: with enrollment off, every project is legacy
  and plans exactly as before this change.

## Not in this change

- #753's knowledge refresh internals and the #817 source inventory: this
  change consumes their facts as evidence; it does not change them.
- #724's gate mechanics (`authorize`, `gate`, transitions): kept as they
  are. Where #724's framing and this one differ, this change governs the
  Sprint 0 contract and #724 governs the mechanics it already shipped.
- No new scheduler, no second database. The package is assembled from
  existing stores plus structured receipts on the Sprint 0 operation;
  a dedicated package table, if receipts prove too small, is a separate
  additive change.
- Caps, cadence, consent and tenant settings do not change. Alpha's
  authorized demonstration uses only consent a project already carries.

## Open questions for the owner

1. **Deployment evidence.** May the deployment-environment section read
   the tenant's hosting account (a new read-only connection), or stay
   with repo and CI evidence (workflow files, deploy configs) for now?
   Until answered, repo and CI evidence only, and the section says so.
2. **Alpha's demonstration on a real repo.** Is one authorized
   low-risk PR + merge under a project's existing merge consent the
   right proof, or should the first live Alpha be dry-run only? Until
   answered, dry-run only outside the test tenant.

## Risk

Each task names its risk. Anything that changes how existing sprints are
planned, sets `startup_mode`, turns enrollment on, or migrates a live
project's state goes to the owner first.
