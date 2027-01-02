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
  `MINIONS_BETA_ENROLLMENT=on`. The act is one idempotent step: it
  writes the project's mode, opens its `StartupRecord` and enqueues
  the Beta operation together, with the act recorded (who, when,
  which tenant/project); a retry after a crash returns the existing
  record and enqueues nothing twice. While the sprint counter is
  keyed by project name only (task 8), the act also refuses —
  visibly on the enrollment surface in the HQ console, naming the
  shared-name reason and the name-keyed counter behind it, and
  recorded like the act itself — a project whose name is shared
  with another tenant's project, until the counter is tenant-keyed
  in its own issue. No caller in this task;
  activation is task 11. Medium risk: a wrongly enrolled project
  stops planning, so the write is fail-closed. Reversal is **not**
  the same act: unenrollment is a separate, drained, [OWNER] act
  (design.md, "Migration"), never a flag flip.
- [ ] **2. Discovery package model, publication and query.** The
  package as published immutable revisions, materialized at publish
  time and pinned to (tenant, project, repo, generation, repo head
  SHA, package revision, Beta attempt id, publish time), assembled
  from existing stores: baseline facts (D3), charter link (D2, D11),
  dossier (D2), #753 intelligence facts where present (D3, D7), and
  structured Beta receipts for the sections no store holds. Each
  section stores its source revisions/digests as provenance. Unknown
  is a stored value with a reason, never an absent section. The same
  task adds the per-role query surface: bounded, section-scoped reads
  of one pinned revision (tenant + project + revision named on every
  query), each answer carrying the section's evidence timestamp and
  unknown state. D2's owner confirmation is taken on the HQ console's
  onboarding charter step — the screen that presents the charter for
  the owner's consent; that is the exact surface a new tenant meets,
  and this task wires the confirmation (and later revision
  acceptances and preauthorizations) to that screen, nowhere else.
  Low risk: read-only over existing data, plus the confirmation
  wiring on an existing screen.
- [ ] **3. New collectors.** Lifecycle class and application type
  (D1), deployment environments from repo/CI evidence (D5), GitHub
  gating — branch protection, required checks, review rules (D6) —
  CI/CD shape and gaps (D4), healthcheck/infra/security gap evidence
  (D7), maturity evidence for the six D12 dimensions from the
  #720/#721 briefs and #753 facts, crew-fit inputs (D13), the
  starter backlog from open issues and D7 gaps (D14), and AaaG
  template matches with reason and limits (D15), all through the
  tenant's grant, each writing a receipt that names its method and
  the SHA or API read it rests on. A denied read produces `unknown`
  plus a D9 permissions entry. Medium risk: new API surface against
  the grant; no write calls to GitHub.
- [ ] **4. Beta scorecard and findings.** Beta's operation runs the
  collectors and the assembly and publishes the new package revision
  plus the scorecard (per section: verified + method, or unknown +
  reason; the six D12 maturity scores with evidence links, kept
  visibly separate from the confidence rows; and the prioritized
  findings list) as the evidence on its outcome, via the existing
  transition table. A re-attempt publishes the next revision; it
  never edits a published one. The first baseline write for an
  enrolled project stays Beta's, as today. Medium risk: changes what
  a Beta outcome must carry, for enrolled projects only.
- [ ] **5. Workflow test (dry run).** The nonbillable end-to-end
  harness behind D8/D10: plan → order → review with every effect
  stubbed at the gate, one receipt per stage, runnable against a
  fixture repo and an enrolled project. It bills nothing and opens
  nothing. Medium risk: a stub that leaks an effect is the failure
  mode; the harness asserts zero GitHub writes and zero spend.
- [ ] **6a. Lifecycle mechanics adaptation.** The bounded changes
  design.md names: (i) the Beta correction path — a fresh verification
  attempt publishing a new package revision with a typed `supersedes`
  link, gating reading the latest revision, committed outcomes never
  reopened; (ii) the Alpha resumption transition — a typed transition
  on the `StartupRecord` referencing the immutable close receipt,
  used for acceptance/resumption of `owner_held` / `partial` /
  `blocked` closes; the transition names the package revision,
  generation and close receipt it acts on and is refused, changing
  nothing, if any of them has moved on (compare-and-swap; every
  published revision stays readable); (iii) `sprint_zero_draft` no
  longer authorized under this model (pre-existing drafts untouched).
  Medium risk: touches the startup store's edges; the commit-once
  rules themselves are not weakened anywhere.
- [ ] **6. Real Alpha consumer.** Replaces `fake_alpha` for enrolled
  projects (the fake stays for tests): consumes the handoff, re-reads
  the package's evidence at the current head, writes contest entries
  to the overlay keyed (generation, package revision, section) with
  both evidences, and blocks `done` on a contested section until a
  resolving Beta revision, a recorded owner acceptance, or a live
  preauthorization covering a noncritical contest (critical-set
  contests never lift by preauthorization). It also performs the
  existing `alpha_direction` / `alpha_goal_meeting` actions to
  settle direction against the package (owner participation optional
  under a scoped preauthorization) and `alpha_planning` to produce
  the recorded decisions and prioritized plan. Medium risk: Alpha
  reads only; it writes nothing outside startup records and the
  overlay.
- [ ] **7. Alpha delivery demonstration.** The dry-run class wired to
  task 5, then the authorized class: one real low/medium-risk PR
  through the existing gates. The PR is a useful change from D11/D14
  — filler, formatting-only, test-only or Sprint-0-referential
  changes do not count as delivery; the receipt pins the exact head
  SHA with its independent review and green checks, and a merge
  records and verifies the merge commit, the merged head and its
  checks against the pin. Scope approval (open) and merge
  authority (merge) are checked separately and re-read at each
  effect; without merge authority the PR is held for the owner's
  merge and recorded delivered-unmerged, and merge authority without
  scope approval opens nothing — the authorized class is unavailable
  for opening, since merge consent is not permission to create work.
  The two classes stay apart in every receipt and display, and
  `proved` is closed only on meaningful delivered proof (design.md):
  direction and planning exercised, and a useful PR reviewed and
  green at its pinned head and merged with a verified receipt; a
  delivered-unmerged PR closes `owner_held` (the owner's merge the
  only step left) or `partial`, never `proved`, and claims no
  verified merge. **Paid or real effects under this
  task require a separately recorded authorization for the run** —
  on any tenant, not only in task 11; consent and authority are read
  from the project's existing records at effect time, never inferred
  and never carried over from an earlier run. High risk: the first
  real crew effect inside Sprint 0.
- [ ] **8. Sprint 1 trigger.** On Alpha closing `proved`, or
  `owner_held` / `partial` with a recorded owner acceptance (for a
  `partial` close only, a live preauthorization covering its
  noncritical close reasons — never for an `owner_held` close),
  trigger Sprint 1 planning for the project, built from the pinned
  package revision the close was recorded against and taking that
  revision's KPI targets (D11) as its basis. Close + trigger are one
  durable step: an outbox row with a unique (tenant_id, project_id,
  generation, phase) key — two generation-1 projects on one tenant
  must never collide — retried after a crash, firing exactly once.
  The same durable step advances the project's sprint counter past 0
  exactly once, where the counter has not yet minted a regular
  sprint: the counter's first `bump()` returns 0 in both shipped
  stores (`src/minions/sprints/store.py`, `store_postgres.py`), so
  without the advance the first regular sprint after `done` would be
  minted "Sprint 0", colliding with this phase's name; with it, the
  first regular sprint is Sprint 1. The advance is recorded with the
  close, so a crash-and-retry of the close step advances exactly
  once, never twice; a counter that has already minted regular
  sprints is left alone, and legacy numbering is untouched (a legacy
  project's first sprint stays 0). The counter is keyed by project
  name only in both stores — pre-existing; this task does **not**
  re-key it (its own issue), and no text or test here may imply
  tenant keying for it. Because the advance writes to that shared
  row, it is preconditioned on exclusive ownership: enrollment
  refuses a name shared with another tenant's project (task 1), and
  this task advances the counter only where the name-keyed row is
  provably this project's alone — where ownership is ambiguous or
  unreadable, the close and the trigger block with the reason
  recorded, no counter is mutated, and every legacy project is left
  unchanged. A separate scoped-counter fix may remove the
  precondition later. An unrelated owner hold does not stop the
  trigger and still gates its own item. Medium risk: touches the
  boundary between the startup gate and planning.
- [ ] **9. Pause/resume surface.** Show Sprint 0 state (phase,
  scorecard, contests, disposition) where the owner already works,
  with pause and resume acting on the same operation. Pause drives
  the operation to the real stopped state `reopen()` accepts —
  anything less is not shown as paused. Resume writes no settings.
  Low risk: display plus two actions on existing machinery.
- [ ] **10. Migration report (dry run only).** For a named project,
  report what its Sprint 0 mapping would be (phase from its record,
  or "no Sprint 0 — legacy") and change nothing. Executing any
  migration a report proposes is **[OWNER]**, per project, and is
  not part of this task. Low risk.
- [ ] **11. [OWNER] Live acceptance.** With Sidd's recorded approval,
  enroll the two test-tenant fixture projects (one greenfield, one
  mature) and run design.md "Acceptance" end to end, including the
  planted-error contest, the unrelated-hold trigger test, the
  capability-only close, the delivered-unmerged demonstration, and
  the two-restart dry run (one restart during Beta collection, one
  between Alpha close and the planning trigger) asserting no
  provider, GitHub or database mutations beyond the allowed local
  test receipts and no duplicated record, revision, contest or plan.
  This task is also the separately recorded authorization for task
  7's real effects on the test tenant. No production tenant and no
  other project is enrolled by this task. High risk: the first live
  Sprint 0.

## Negative fixtures every implementation PR keeps green

Legacy project plans while a tenant-mate is mid-Sprint-0; enrolled
project mints no sprint before `done`; repo replacement opens a new
generation's Sprint 0 and never reuses the old package; a denied
branch-protection read yields D6 `unknown` and a D9 entry, never a
skipped section; a repo with no deploy evidence reads D5 `unknown`,
never "no deployments"; a project with no hosting-account access
reads D5 `unknown` with reason `no_hosting_access`; an ambiguous
project type reads `unknown`; a maturity dimension that does not
apply reads `n/a` and one that cannot be assessed reads `unknown`,
neither recorded as 0; Beta with a revoked grant reports `no_access`
unknowns, never all-verified; a charter edit after publication
leaves revision 1 byte-identical, and a query pinned to revision 1
returns revision 1 after revision 2, a charter edit and a knowledge
refresh; two same-name projects on different tenants never return
each other's sections; a committed Beta fact found wrong is
corrected only by a superseding revision — the committed outcome is
never reopened; an owner-held Alpha accepted later gains a typed
transition while its close receipt still reads `owner_held`; an
enrollment act retried after a crash returns the same record and
enqueues Beta once; turning enrollment off mid-Beta leaves the
project enrolled and resumable with its holds intact; Alpha given a
planted wrong Beta fact contests the section and blocks `done`; a
noncritical contest under a live preauthorization lifts after bounded
retries, and a critical-set contest under the same preauthorization
does not; an owner acceptance of an unknown section leaves the
section `unknown` and the missing grant still missing; a dry run
opens no PR, merges nothing and bills nothing, and a dry-run-only
Alpha closes `partial`/`capability_only`, never `proved`; an
authorized demonstration on a project with scope approval but no
merge authority opens the PR, attempts no merge, and records
delivered-unmerged; merge authority revoked between Beta and the
merge step stops the merge at the recheck; an unrelated owner hold
at Alpha close does not stop the Sprint 1 trigger and still gates
its own item; Alpha closing `blocked` triggers no planning; a crash
between close and trigger yields exactly one Sprint 1 planning after
restart; two projects on one tenant, both generation 1, each close
and receive exactly one Sprint 1 trigger, neither consuming the
other's; an enrolled project with no prior regular sprint mints its
first regular sprint as Sprint 1, never Sprint 0, and a close step
retried after a crash between the counter advance and the trigger
advances the counter past 0 exactly once, not twice, while a legacy
project's first sprint stays number 0; enrolling a project name
shared with another tenant's project is refused visibly with the
shared-counter reason, and that tenant's counter and first sprint
number are unchanged; a close whose counter row cannot be proven
to be the project's alone blocks with the reason recorded and
mutates no counter, across a crash and retry, while a close on a
unique, legacy-free identity still mints Sprint 1; an acceptance transition naming a superseded package
revision is refused and the superseded revision still reads; a
project with merge authority but no scope approval opens no PR and
the authorized class reads unavailable for opening; a test-only or
formatting-only demonstration PR does not close `proved`, and a
delivered-unmerged demonstration closes `owner_held`/`partial`,
never `proved`, claiming no verified merge; a preauthorization
offered against an `owner_held` close triggers no planning; pause
reaches the stopped state and resume reopens the same operation with
every setting unchanged; a known empty repo commits Beta `verified`
with the `direction_readonly` successor, Alpha proceeds read-only
and no bootstrap write occurs, while a repo whose grant is revoked
commits `blocked` (grant) and reopens only on
`grant_restored`/`operator_retry`; a shipped-but-unactivated build
leaves enrollment off and every project legacy; the migration report
changes no record. Every fixture is shown failing on the parent
before it passes on the PR where that is possible.
