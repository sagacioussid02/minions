# Tasks: Beta/Alpha as Sprint 0

No implementation starts until this spec has the recorded 3-way green
flag (Claude ready, Dot no open probes, Muse verified). One PR per
task, based on `main`. Each PR is held for Dot's probes on its current
head and Muse's verification. Tasks marked **[OWNER]** activate
something tenant-facing and need Sidd's separate recorded approval
before they run; shipping their code is not the approval. Enrollment,
`startup_mode`, consent, caps, cadence, crons and settings stay as
they are except where a task says otherwise.

- [ ] **0. Spec.** This change.
- [ ] **1. Enrollment wiring.** Nothing sets `startup_mode=beta`
  today: add the one path that does, behind
  `MINIONS_BETA_ENROLLMENT=on`, writing the project's mode and opening
  its `StartupRecord` in one act, with the act recorded (who, when,
  which tenant/project). No caller in this task; activation is
  task 11. Medium risk: a wrongly enrolled project stops planning, so
  the write is fail-closed and reversible to `legacy` by the same act.
- [ ] **2. Discovery package model and assembly.** The pinned package
  (project, generation, Beta operation, baseline version) rendered
  from existing stores: baseline facts (D3), charter link (D2, D11),
  dossier (D2), #753 intelligence facts where present (D3, D7), and
  structured Beta receipts for the sections no store holds. Unknown
  is a stored value with a reason, never an absent section. Low risk:
  read-only over existing data.
- [ ] **3. New collectors.** Project type (D1), deployment
  environments from repo/CI evidence (D5), GitHub gating — branch
  protection, required checks, review rules (D6) — and CI/CD shape
  (D4), all through the tenant's grant, each writing a receipt that
  names its method and the SHA or API read it rests on. A denied read
  produces `unknown` plus a D9 permissions entry. Medium risk: new
  API surface against the grant; no write calls to GitHub.
- [ ] **4. Beta scorecard.** Beta's operation runs the collectors and
  the assembly and publishes the scorecard (per section: verified +
  method, or unknown + reason) as the evidence on its outcome, via
  the existing transition table. The first baseline write for an
  enrolled project stays Beta's, as today. Medium risk: changes what
  a Beta outcome must carry, for enrolled projects only.
- [ ] **5. Workflow test (dry run).** The nonbillable end-to-end
  harness behind D8/D10: plan → order → review with every effect
  stubbed at the gate, one receipt per stage, runnable against a
  fixture repo and an enrolled project. It bills nothing and opens
  nothing. Medium risk: a stub that leaks an effect is the failure
  mode; the harness asserts zero GitHub writes and zero spend.
- [ ] **6. Real Alpha consumer.** Replaces `fake_alpha` for enrolled
  projects (the fake stays for tests): consumes the handoff, re-reads
  the package's evidence at the current head, writes contest receipts
  for disagreements, and blocks `done` on a contested section until
  a Beta re-attempt or a recorded owner acceptance. Medium risk:
  Alpha reads only; it writes nothing outside startup records.
- [ ] **7. Alpha delivery demonstration.** The dry-run class wired to
  task 5, then the authorized class: one real low/medium-risk PR
  through the existing gates, merged only where the project already
  carries recorded merge consent, with the two classes kept apart in
  every receipt and display. High risk: the first real crew effect
  inside Sprint 0; consent is read from the project's existing
  record, never inferred.
- [ ] **8. Sprint 1 trigger.** On Alpha closing `proved`, or
  `owner_held` / `partial` with a recorded owner acceptance, trigger
  Sprint 1 planning for the project. An unrelated owner hold does not
  stop the trigger and still gates its own item. Medium risk:
  touches the boundary between the startup gate and planning.
- [ ] **9. Pause/resume surface.** Show Sprint 0 state (phase,
  scorecard, contests, disposition) where the owner already works,
  with pause and resume acting on the same operation. Resume writes
  no settings. Low risk: display plus two actions on existing
  machinery.
- [ ] **10. Migration report (dry run only).** For a named project,
  report what its Sprint 0 mapping would be (phase from its record,
  or "no Sprint 0 — legacy") and change nothing. Executing any
  migration a report proposes is **[OWNER]**, per project, and is
  not part of this task. Low risk.
- [ ] **11. [OWNER] Live acceptance.** With Sidd's recorded approval,
  enroll the two test-tenant fixture projects (one greenfield, one
  mature) and run design.md "Acceptance" end to end, including the
  planted-error contest and the unrelated-hold trigger test. No
  production tenant and no other project is enrolled by this task.
  High risk: the first live Sprint 0.

## Negative fixtures every implementation PR keeps green

Legacy project plans while a tenant-mate is mid-Sprint-0; enrolled
project mints no sprint before `done`; repo replacement opens a new
generation's Sprint 0 and never reuses the old package; a denied
branch-protection read yields D6 `unknown` and a D9 entry, never a
skipped section; a repo with no deploy evidence reads D5 `unknown`,
never "no deployments"; an ambiguous project type reads `unknown`;
Beta with a revoked grant reports `no_access` unknowns, never
all-verified; Alpha given a planted wrong Beta fact contests the
section and blocks `done`; a dry run opens no PR, merges nothing and
bills nothing; an authorized demonstration on a project without
recorded merge consent reports the class unavailable and simulates
nothing; an unrelated owner hold at Alpha close does not stop the
Sprint 1 trigger and still gates its own item; Alpha closing
`blocked` triggers no planning; pause + resume reopens the same
operation with every setting unchanged; a shipped-but-unactivated
build leaves enrollment off and every project legacy; the migration
report changes no record. Every fixture is shown failing on the
parent before it passes on the PR where that is possible.
