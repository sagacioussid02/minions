# Design: Beta/Alpha as Sprint 0

Read against main `0f99e40b`.

## Grounding: what exists, what is new

| Piece | State today | This change |
|---|---|---|
| `src/minions/startup/identity.py` — `ProjectRef`, `startup_mode` (`legacy`/`beta`), generation | Exists. Enrollment OFF unless `MINIONS_BETA_ENROLLMENT=on`; nothing sets `startup_mode=beta` | Enrollment wiring is task 1, activation stays [OWNER] |
| `src/minions/startup/model.py` — `StartupRecord` (phase `beta`/`alpha`/`done`), `StartupOperation` (claim, lease, one committed outcome) | Exists (migrations 0063/0064) | The record **is** the Sprint 0 record; no new record type |
| `src/minions/startup/authorize.py` + `gate.py` — action-aware Allow/Hold/Legacy, cadence holds, `alpha_*` actions, `AlphaDisposition` | Exists. `CADENCE` holds **eight** actions: `weekly_planning`, `scrum`, `goal_meeting`, `direction`, `initiative`, `judgment_dispatch`, `war_room_replan`, `decision_filing`; the execution actions `execute_approved` / `merge_mutation` are held alongside them in Beta/Alpha, and `remediation` is held in Beta ("remediation waits until the startup phases finish") and admitted in Alpha only bound to a valid Alpha order receipt | Kept. The no-sprint-before-done rule is stated against the full cadence set plus those execution actions, `remediation` included |
| `src/minions/sprints/store.py` + `store_postgres.py` — the per-project sprint counter `weekly_planning` bumps (`counter.bump(manifest.name)`) | Exists: the first `bump()` for a project returns **0**, so every legacy project's first sprint is number 0. Keyed by project name only, not tenant, in both stores | The close step advances an enrolled project's counter past 0 exactly once (see "Exit into Sprint 1"); legacy numbering untouched. Because that advance writes to the shared row, enrollment refuses a name shared with another tenant's project and the advance is preconditioned on the row being provably this project's alone. The name-only keying is pre-existing, is **not** re-keyed here, and belongs in its own issue |
| `src/minions/startup/transitions.py` — Beta outcome table, reopen triggers | Exists | Kept; the outcome table is not extended |
| `src/minions/startup/store.py` — `FINAL_OUTCOMES`, `reopen()` | Exists: `verified`/`partial` commit once; `reopen()` refuses a committed or non-stopped record | Kept; correction and resumption route around it via new revisions and typed transitions (see "Lifecycle mechanics adaptation") |
| `src/minions/startup/handoff.py` + stores — Beta→Alpha handoff with receipts | Exists | Kept; Alpha consumes it. The handoff close stays a handoff close only — it does not close the `StartupRecord` or fire the planning trigger |
| `src/minions/startup/authorize.py` — `_alpha()` allows `sprint_zero_draft` after `owner_held`/`partial` | Exists | Policy change (task 6a): `sprint_zero_draft` is disabled under this model; a pre-existing draft is migrated only under a separate approval |
| `src/minions/startup/fake_alpha.py` | Test-only fake; refused outside test enrollment | Replaced for enrolled projects by the real Alpha consumer (task 6); the fake stays for tests |
| `src/minions/baseline/` — `ProjectBaseline` / `BaselineFacts` | Counts-level: languages, package/CI files, has tests/README, stage | One evidence source for the package; not extended in place |
| #753 intelligence (`project_intelligence_*`, refresh, pinned planning read) | Merged; refresh skips enrolled-before-Beta | Consumed as evidence; unchanged |
| #817 source inventory (spec merged) | Spec only | Consumed when implemented; the package reads unknown until then |
| `project_charters` | Exists (charter per project) | Linked by the package, never copied into it |
| Onboarding dossier (`dossier-at-onboarding`) | Q&A draft analysis at onboarding | Owner-knowledge source for D2; unchanged |
| Discovery package + scorecard | **Does not exist** | New (tasks 2–4): published revisions are immutable, materialized snapshots (see "The discovery package") |
| Package query surface for crew roles | **Does not exist** | New (task 2): bounded per-role queries over a pinned revision |
| Maturity rubric (D12) | **Does not exist** (#720/#721/#753 carry evidence, no rubric) | New (tasks 3–4): evidence-backed scores over the #720/#721 briefs and #753 facts |
| Collectors: project type, deployment environments, GitHub gating | **Do not exist** | New (task 3) |
| Workflow test (dry-run e2e) | **Does not exist** | New (task 5) |
| Real Alpha: re-verification + delivery demonstration | **Does not exist** | New (tasks 6–7) |
| Close outbox: `done` + Sprint 1 trigger as one durable step | **Does not exist** (the handoff stores close only the handoff) | New (task 8): retryable outbox row with a unique (tenant, project, generation, phase) key |

## The Sprint 0 lifecycle

One `StartupRecord` per (tenant, project, generation). Its phases are the
Sprint 0 stages:

- **Beta** — gather evidence, assemble the discovery package, publish the
  scorecard.
- **Alpha** — independently re-verify the package, demonstrate delivery,
  close with a disposition.
- **Done** — Sprint 0 complete; Sprint 1 planning has been triggered.

A repo replacement bumps the generation, and the new generation runs its
own Sprint 0; the old generation's package is never presented as the new
one's start (the baseline model already holds this rule).

For an enrolled project, the gate holds the cadence actions — the
full `CADENCE` set in `authorize.py`: `weekly_planning`, `scrum`,
`goal_meeting`, `direction`, `initiative`, `judgment_dispatch`,
`war_room_replan` and `decision_filing` — until the record is `done`.
The execution actions `execute_approved` and `merge_mutation` are
held alongside the cadence set over the same span, and so is
`remediation`: the gate holds it outright in Beta ("remediation
waits until the startup phases finish") and admits it in Alpha
only bound to a valid Alpha order receipt — it is not a cadence
action, and it does not run freely in either phase. Legacy projects
get `Legacy` from the gate and run exactly as before — Sprint 0 is
opt-in by enrollment, never ambient. Safety actions and merge
observation are not cadence actions: they continue for an enrolled
project throughout Sprint 0.

## Lifecycle mechanics adaptation

The shipped #724 mechanics are commit-once, and this model does not
pretend otherwise. Five bounded adaptations make the lifecycle above
executable on top of them; everything else in `startup/` is unchanged.

- **A committed Beta is corrected by revision, never rewritten.**
  `store.py` commits `verified`/`partial` once and `reopen()` refuses a
  committed record. A Beta fact found wrong after commit is therefore
  corrected by a fresh Beta verification attempt that publishes a new
  package revision for the same generation and records a typed
  `supersedes` link to the revision it corrects. The committed outcome
  and the superseded revision stay exactly as published; gating reads
  the latest revision, history reads all of them.
- **A closed Alpha resumes by a typed transition, never by rewriting
  the close.** `handoff.check_close()` rejects a second, different
  disposition, and the handoff stores close only the handoff. Resuming
  or accepting an `owner_held` / `partial` / `blocked` Alpha is a
  separate typed transition appended to the `StartupRecord` (a new
  Alpha attempt under the existing claim/lease machinery), which
  references the close receipt it follows. The close receipt itself is
  immutable.
- **`sprint_zero_draft` is disabled under this model.**
  `authorize._alpha()` allows it after `owner_held`/`partial` today;
  under Sprint 0 there is no additional draft step — Alpha's work is
  re-verification and demonstration on the one record. A
  `sprint_zero_draft` created before this change is left as it stands
  and migrates only under a separate approval.
- **Enrollment and close are each one durable step.** Enrollment
  (task 1) writes the mode, opens the record and enqueues the Beta
  operation in one idempotent act: a retry after a crash returns the
  existing record and enqueues nothing twice. The act is gated on
  the sprint counter's name-only keying (see "Exit into Sprint 1"):
  enrollment refuses — visibly, on the enrollment surface, naming
  the shared-counter reason — a project whose name is shared with
  another tenant's project, until the counter is tenant-keyed in
  its own issue, and the close step's counter advance is
  preconditioned on proving the name-keyed row is this project's
  alone, blocking with the reason recorded and mutating no counter
  where that proof is unavailable. Close (task 8) writes
  `done` and the Sprint 1 planning trigger as one retryable outbox
  row keyed uniquely by (tenant_id, project_id, generation, phase)
  — the record's full identity, since two projects on one tenant can
  both sit at generation 1: a crash between close, enqueue and
  restart can neither strand the trigger nor mint Sprint 1 planning
  twice, and one project's row can never collide with another's.
  The same close step also advances the project's sprint counter
  past 0 exactly once, where that counter has not yet minted a
  regular sprint (see "Exit into Sprint 1"): the advance is recorded
  with the close, so the outbox retry that replays the close after a
  crash sees it already done and does not advance a second time.
- **Acceptance and finish compare-and-swap on the current
  revision.** The typed transition that accepts a close or finishes
  one names the (tenant, project, generation, package revision,
  close receipt) it acts on, and the write is refused if the
  record's current values have moved on — a stale attempt acting on
  a superseded revision, or against a close receipt that is no
  longer the record's latest, changes nothing. Every published
  snapshot, superseded ones included, remains readable: the
  compare-and-swap guards the write, never the read.

## The discovery package

The package is published, not rendered live. When Beta completes a
verification attempt it materializes one **package revision**: the full
section contents, frozen at publish time. A revision is immutable —
no later charter edit, knowledge refresh, dossier update or Beta
attempt changes it — and it is identified by a complete pin:

`(tenant_id, project_id, repo, generation, repo_head_sha,
package_revision, beta_attempt_id, published_at)`

where `package_revision` counts the generation's published revisions
from 1 and `beta_attempt_id` identifies the single verification
attempt that produced it (the Sprint 0 operation id is reused across
attempts, so the attempt, not the operation, is what the pin names).
Each section additionally records the exact source revisions it rests
on (per-source digests, the analyzed SHA, the API read time) as its
evidence provenance. An approval, an acceptance or an Alpha verdict
always names the revision it was given against; a newer revision never
changes the basis of a decision already recorded against an older one.

Crew roles query a pinned revision, they do not re-render it. The
query surface (task 2) answers per role — product owner, product
engineer, manager, engineers — with bounded, section-scoped reads:
the section's value, its freshness (the evidence timestamp) and its
`unknown` state travel with every answer. There is no whole-repo
prompt stuffing and no cross-tenant reuse: a query names one tenant,
one project, one revision, and returns only that project's sections.
Two projects that share a name are different pins and never share a
package.

| # | Section | Source | Verified by |
|---|---|---|---|
| D1 | Identity & project type: lifecycle class (greenfield vs mature) and application type (web / API / MCP server / mobile / library / CLI / other, from evidence) — two separate fields, never merged into one label | Repo age, history depth, release/deploy traces, entry points, via the tenant's grant | Task 3 collector; Alpha re-read |
| D2 | Owner knowledge: goals, constraints, working style | Onboarding dossier + charter | Owner confirms on the HQ console's onboarding charter step — the screen that presents the charter for the owner's consent (see "Owner confirmation surface" below) |
| D3 | Repo & stack inventory: languages, layout, entry points, tests | Baseline facts + #817 inventory when present | Collector receipts cite the analyzed SHA |
| D4 | CI/CD: workflows, jobs, required checks as configured, and the gaps among them | Repo workflow files + GitHub API | API read receipt |
| D5 | Deployment environments: names, where they run, how a deploy happens | Repo/CI evidence only (proposal open question 1) | Evidence links per environment; none found → unknown, never "no deployments"; no hosting-account access reads `unknown` with reason `no_hosting_access`, never an implied absence |
| D6 | GitHub gating: branch protection, required checks, review rules | GitHub API on the repo | API read receipt; no access → unknown with the missing permission named |
| D7 | Built vs lacking: shipped surface vs the gaps the evidence shows, including healthchecks, infra and security gaps | D3 + D4 + issues/PRs read | Each "lacking" item cites its evidence |
| D8 | What the crew can do here: which existing gates and actions this repo supports | D4 + D6 + a dry-run probe (task 5) | Workflow-test result |
| D9 | Permissions required: what the crew lacks and what each unlock would enable | D6 + grant state | Every entry names the permission and the blocked section |
| D10 | Workflow test: the end-to-end dry run and its result | Task 5 harness | Receipt per stage (plan → order → review), nonbillable |
| D11 | Suggestions, future plan, KPI targets, charter | Beta synthesis over D1–D10 + the charter record | Suggestions cite sections; KPI targets are the owner's/charter's as recorded, or `unknown`; the charter is linked, not copied |
| D12 | Maturity assessment: six dimensions — architecture, design, code, technology, functionality, nonfunctional — each scored on the rubric below from cited evidence | #720/#721 brief evidence + #753 facts + D3/D4/D7 | Beta scores with evidence links per dimension; Alpha re-reads |
| D13 | Crew fit: which crew members, expertise and roles this project needs, and which the crew actually has | Crew roster/capability records + D8 | A needed-but-absent expertise reads as a gap entry, never assumed present |
| D14 | Starter backlog: the project's open GitHub issues plus a low-risk starter list derived from D7's gaps | GitHub issues read + D7 | Every starter item cites its issue or gap evidence and its risk class |
| D15 | Template matches: AaaG approved templates/archetypes this project matches | The AaaG approved template registry | Each match names the template, the reason it matches, and its limits; no match is a valid, stated result |

**The maturity rubric (D12).** Each dimension is scored 0–4 from
evidence, on one defined scale: **0** absent (looked for, not found);
**1** ad hoc (present in places, no pattern); **2** partial
(a working pattern, unevenly applied); **3** established (the pattern
holds across the project and is checked); **4** measured (established,
with health/quality signals the project itself tracks). `unknown`
(could not be assessed, reason named) and `n/a` (the dimension does
not apply to this application type, reason named) are distinct values
and are never scored as 0. The scorecard's verified/unknown rows state
evidence confidence; the rubric states maturity. They are different
judgments and neither substitutes for the other.

**Owner confirmation surface (D2).** The confirmation a new tenant
meets is the charter step of the HQ console's project onboarding: the
screen that presents the charter and takes the owner's consent before
the project goes live. D2's confirmation, and any later acceptance
recorded against a package revision, is taken on that same charter
surface in the console — not by email reply, not by a chat message,
and not inferred from silence.

**Unknown is a first-class value.** A section that cannot be verified
says `unknown` and why (no access, no evidence, ambiguous). An ambiguous
project type is `unknown`, never a guess. Nothing in the package is
filled in from a model's prior about similar projects.

## Beta: gather and score

Beta's operation runs the collectors and the assembly, then publishes:

- a new package revision at its pin (a re-attempt publishes the next
  revision; it never edits a published one), and
- the **scorecard**: one row per section — `verified` (method named:
  API read, file read at SHA, dry-run stage) or `unknown` (reason
  named) — plus the D12 maturity scores with their evidence links,
  and a **prioritized findings list**: the gaps from D7/D12/D14
  ranked by what they block, each finding linking its section and
  evidence. This is the Beta dossier the owner reads; it contains no
  finding that does not trace to a section. The scorecard is the Beta
  outcome's evidence; the existing transition table maps it to
  `verified` / `partial` / `blocked` unchanged. A Beta that reports
  all-verified on a repo it could not read is a failing fixture, not
  a success.

Beta writes the project's first baseline exactly as today (refresh
stays out of the way until then, per #753's `enrolled_before_beta`).

## Alpha: re-verify, then demonstrate

Alpha consumes the Beta→Alpha handoff. It has three parts, in order:

1. **Re-verification.** Alpha re-reads the evidence itself — fresh API
   and file reads at the current head, not Beta's receipts. A section
   whose re-read disagrees with the package is marked **contested** in
   a contest overlay keyed by (generation, package revision, section);
   the overlay is a separate store from the package, the package
   itself is never edited, and each contest entry carries both the
   published (old) evidence and Alpha's (new) evidence. A contested
   section blocks `done` until a Beta re-attempt publishes a revision
   that resolves it, or the block is lifted by acceptance under
   "Owner guidance" below. Contests on superseded revisions stay
   readable against the revision they were raised on.
2. **Direction and planning.** Alpha exercises the gate's existing
   direction actions — `alpha_direction` and `alpha_goal_meeting` —
   to settle direction against the package (the owner's participation
   is optional where a scoped preauthorization covers direction), and
   `alpha_planning` to turn D11's future plan and D14's starter
   backlog into recorded decisions and a prioritized plan. These are
   the `alpha_*` actions the gate already defines; this change
   performs them, it does not add new ones.
3. **Delivery demonstration.** Two classes, never conflated in any
   receipt or display:
   - **Dry-run (nonbillable):** plan → order → review executed against
     the project with every effect stubbed at the gate; proves the
     workflow fits this repo's gating (D8). It proves capability
     only — never delivery, never a merge.
   - **Authorized:** a real low/medium-risk PR through the existing
     gates, drawn from D11's plan or D14's starter backlog: a useful
     change that ships behavior or closes a gap the package recorded.
     A filler, formatting-only, test-only or Sprint-0-referential
     change does not count as delivery. Two authorities are checked
     separately, each re-read at the moment of its own effect (the
     exact grant, consent and head in force then, not the ones Beta
     saw): **scope approval** to open the PR, and **merge authority**
     to merge it. A project without merge authority still gets its PR
     if scope approval exists — the PR is held for the owner's own
     merge, and the demonstration records it as delivered-unmerged.
     Merge authority without scope approval opens nothing: the
     authorized class needs scope approval to create work, and
     holding merge consent is not permission to create it — such a
     project has the class unavailable for opening, exactly as a
     project with neither authority does, and Alpha says so; it is
     never simulated. The PR counts only at its exact head: the
     demonstration receipt pins the head SHA together with the
     independent review and the green checks recorded at that head.
     Where the PR merges, the receipt additionally records the merge
     commit and verifies the merged head and its checks against the
     pin. Where the merge is unavailable or held, the PR is labelled
     delivered-unmerged and no surface claims a verified merge for
     it.

Alpha closes through the existing handoff with an `AlphaDisposition`:
`proved`, `owner_held`, `partial`, or `blocked`, each with its reason.
**`proved` requires meaningful delivered proof**, all of it: direction
and planning exercised (recorded decisions and a prioritized plan
produced), and at least one useful authorized-class PR, independently
reviewed and checks-green at its exact pinned head, merged under merge
authority with the merge receipt verified against the pin. A
delivered-unmerged PR — the merge unavailable or held, including the
scope-approval-without-merge-authority case — closes `owner_held`
when the owner's merge is the only outstanding step, otherwise
`partial`, never `proved`. A close whose demonstration was dry-run
only is `partial` with reason `capability_only` — capability proven,
delivery unproven — and follows the `partial` exit rule. The close
receipt states the demonstration's outcome against the package's KPI
targets (D11): which target the delivered change serves; a target
with no delivered outcome reads unmet, never redefined to fit what
landed.

## Owner guidance: present, absent, preauthorized

Three ways a close can be unblocked, in descending order of strength:

- **Owner acceptance.** The owner accepts a contested section, or a
  `partial` / `owner_held` close, on the charter surface (design.md,
  "Owner confirmation surface"), recorded against the exact package
  revision. Acceptance of an uncertainty is acceptance of the
  *unknown* — it never turns a contested fact verified, and it never
  supplies a permission, a budget or a consent the project does not
  already carry. And it does not lift a critical-set block: where a
  missing grant is required for work in the plan, or a material
  conflict stands on a fact the plan would spend or merge against,
  acceptance leaves the block standing. The owner's safe alternative
  is to record removal of the affected item from the scoped plan —
  the remainder proceeds, the item stays recorded as blocked, and
  acceptance never marks the conflict cleared or a forbidden action
  permitted.
- **Preauthorized direction.** An owner who has chosen autonomous
  direction may record a scoped preauthorization on the charter
  surface: the sections or close reasons it covers, its reason, and
  its expiry. While it is in force, a **noncritical** unknown or
  contest does not block `done`: Alpha retries the read a bounded
  number of times, then continues owner-independently and records
  that it did so under the preauthorization. The preauthorization
  never covers the critical set below, and it expires — it is not a
  standing consent.
- **Neither.** The close waits. Sprint 0 stays in its phase, visibly
  held, until one of the two above arrives or the evidence resolves
  the contest.

The **critical set** always blocks, under any preauthorization: an
exact material conflict (two evidence readings that contradict on a
fact the plan would spend or merge against), a missing grant or
permission the work requires, and work the project's recorded
constraints prohibit. Those end only with the evidence resolving or
the owner acting on the charter surface.

## Exit into Sprint 1

On Alpha closing `proved`, or `owner_held` / `partial` with the owner's
recorded acceptance of the package — or, for a `partial` close whose
reasons a live preauthorization covers, under that preauthorization —
the close triggers Sprint 1 planning (`weekly_planning` for sprint 1)
for that project. A preauthorization covers only noncritical `partial`
close reasons: it never substitutes for acceptance of an `owner_held`
close, and an unresolved owner merge or authorization hold ends only
with the owner. The close and the trigger are the one durable outbox
step of "Lifecycle mechanics adaptation": `done` is not visible
without the trigger durably queued, and the trigger cannot fire twice
for one (tenant, project, generation). Accepting or finishing the
close is the compare-and-swap write of "Lifecycle mechanics
adaptation": it names the current package revision and close receipt,
and a stale attempt is refused. The trigger fires even when an
unrelated owner hold exists: a hold gates the item it names (per the
gate's action scoping) and never the planning trigger. Planning is
not execution — the hold still gates its own item when planning
reaches it. The triggered Sprint 1 plan is built from the pinned
package revision the close was recorded against (D11's future plan,
D14's starter backlog), so what Sprint 1 proposes is traceable to
what Sprint 0 verified. The plan takes the package's recorded KPI
targets (D11) as its basis: Alpha's delivery is reported against
them as outcomes, and the number of PRs Alpha landed neither
redefines nor guarantees them.

**The first regular sprint is number 1, not 0.** The sprint counter
weekly planning bumps (`counter.bump(manifest.name)` in
`weekly_planning.py`, backed by `src/minions/sprints/store.py` and
`store_postgres.py`) returns 0 on its first bump for a project: that
is why every legacy project's first sprint is Sprint 0 today, and it
is left exactly so for legacy projects. For an enrolled project that
0 would collide with this phase's name — its first regular sprint
would be minted "Sprint 0" the moment planning resumes. So the
durable close step above, and no other step, advances the enrolled
project's counter past 0 exactly once, consuming the initial 0
allocation without minting a sprint from it, when the counter has not
yet minted a regular sprint; the next bump then returns 1 and the
first regular sprint is Sprint 1. The advance is recorded with the
close and shares the close step's retry semantics: a crash between
close, advance and restart, followed by the outbox retry, advances
exactly once, never twice. A project whose counter has already
minted regular sprints is left alone — its next number is already
past 0. One boundary, stated plainly: the counter is keyed by
project name only (`data[project]`, `WHERE project = %s`), not by
tenant, in both stores today. That is pre-existing, it is not
Sprint 0's defect to fix, and this change does not re-key it, does
not widen to fix it, and does not claim tenant keying for it
anywhere; it belongs in its own issue. But the advance above is a
*new write* to that shared row, so this change gates on the keying
in two places rather than pretend the row is scoped. First,
**enrollment refuses a shared name**: while the counter is
name-keyed, enrolling a project whose name is shared with another
tenant's project is refused — visibly, on the enrollment surface
(the HQ console path where the owner performs the enrollment act),
naming the shared-name reason and the name-keyed counter behind
it, and recorded like the enrollment act itself would be — until
the counter is tenant-keyed in its own issue. A name that passes
that refusal is then provably this project's alone in the counter
whenever the close advances it. Second, as a backstop at the
moment of the write, **the advance is preconditioned on exclusive
ownership**: the close step advances the counter only where it can
prove the name-keyed row is this project's alone; where ownership
is ambiguous — a same-name project has appeared on another tenant
since enrollment — or unreadable, the close and its Sprint 1
trigger block with the reason recorded, no counter is mutated, and
every legacy project, the other tenant's included, is left exactly
as it was. A separate scoped-counter fix can remove both guards
later; until then, "legacy unaffected" holds by refusal and by
precondition, not by assumption.

## Pause and resume

A Sprint 0 operation is claimed and leased like any startup operation.
Pausing drives the operation to the real stopped state — the state
`reopen()` accepts — and nothing less counts as paused: an operation
merely not running is not resumable and must not be presented as
paused. Resuming reopens the **same** operation as a new attempt under
the existing reopen triggers (`operator_retry`, `owner_retry`,
`reconcile`, …). Resume implies no change to caps, grants, consent,
cadence or enrollment, and asks for none.

## Failure mapping

Failures land on the typed outcomes the machinery already has; this
change invents no new failure state.

- A known empty repo is not a failure. When Beta's read succeeds and
  the repository simply has no commits, the shipped table commits
  `verified` with `repo_sha` `empty` and the `direction_readonly`
  Alpha intent (`bootstrap_write=False`): Alpha proceeds read-only —
  direction, decisions and plan — and package sections that rest on
  repo content record the verified empty state (looked, found
  nothing), not `unknown`. No bootstrap write and no paid action
  happens for an empty repo without a distinct authority recorded
  separately; Sprint 0 does not grant one.
- A repo that cannot be read is a different case, and each cause
  lands on its own shipped row: `grant_revoked`,
  `repo_not_in_installation` and `identity_mismatch` commit `blocked`
  (kind `grant`), reopening only on `grant_restored` or
  `operator_retry`; `token_unavailable` retries within its attempts,
  then commits `blocked` (kind `auth_transient`), reopening on
  `token_available` or `operator_retry`; `machinery_error` retries
  within its attempts, then commits `blocked` (kind `machinery`),
  reopening on `operator_retry` or `reconcile`. There is no "new
  evidence" trigger; the triggers are exactly the ones
  `may_reopen()` defines.
- A collection failure that leaves the repo readable (one
  collector's read denied, a grant revoked mid-run): the affected
  sections read `unknown` with the reason (D9 names the missing
  permission); the Beta outcome follows the transition table from
  the scorecard — it is never upgraded to `verified`.
- Budget or cap refusal: the operation stops on the existing budget
  outcome; Sprint 0 spends nothing to argue with a cap.
- A crash anywhere in enrollment, Beta, Alpha or close: the
  idempotency and outbox rules above are the recovery — a restart
  resumes or retries the same step, it never replays an effect that
  already landed and never mints a record, revision or plan twice.

## Migration

- Legacy projects: untouched. No record is created for them by this
  change.
- A project mid-Beta or mid-Alpha when this ships: its record's phase
  value is its Sprint 0 stage; nothing else is inferred.
- Existing sprints, decisions and baselines: never rewritten. A project
  that already runs normal sprints does not get a retroactive Sprint 0;
  giving it one is a separate owner approval per project [OWNER].
- **Enrollment off is not a rollback.** `enrollment_enabled()` gates
  *new* enrollment only; a project's enrolled state is its persisted
  `startup_mode`. Turning enrollment off stops new enrollments and
  changes nothing for already-enrolled projects: they stay enrolled,
  held and resumable, and no outstanding order or approval is bypassed
  by the flag.
- **Unenrollment is explicit.** Removing a project from Sprint 0 is a
  recorded owner act [OWNER], fenced to the current generation and
  drained first: no operation in flight, no hold silently dropped.
  It never replays past effects and never dispatches the project as
  legacy implicitly — the project returns to legacy only when the
  unenrollment act itself completes.

## Acceptance

On the test tenant, with enrollment on for two fixture projects only:

1. A greenfield fixture and a mature fixture each complete Sprint 0 and
   produce a package whose every section is `verified` or `unknown`
   with a reason — no section absent, none silently filled.
2. Planted-error test: one Beta fact is deliberately wrong (a required
   check that does not exist). Alpha's re-verification must contest
   that section; an Alpha that copies Beta fails the run.
3. The greenfield fixture's Alpha dry-run passes; the mature fixture's
   authorized demonstration merges only under its recorded consent.
4. Sprint 1 planning exists for both projects after close, and an
   unrelated owner hold placed before Alpha closes does not stop the
   trigger.
5. A legacy project on the same tenant plans and runs throughout,
   untouched.
6. Two projects with the same name on different tenants each get their
   own package; a query for one never returns the other's sections.
   A query pinned to revision 1 returns revision 1 after revision 2
   is published and after a charter edit and a knowledge refresh have
   landed in between.
7. A dry-run-only Alpha closes `partial` with reason
   `capability_only`, never `proved`; under a recorded
   preauthorization covering capability-only closes it still triggers
   Sprint 1, and without one it waits for owner acceptance. A
   preauthorization presented against a critical-set contest (a
   material conflict, a missing grant) does not lift the block.
8. The harness survives two restarts mid-run — one during Beta
   collection, one between Alpha close and the planning trigger —
   and the dry run performs no provider, GitHub or database mutations
   beyond the allowed local test receipts: no duplicate record,
   revision, contest or Sprint 1 plan appears after either restart.
9. A project with scope approval but no merge authority receives its
   demonstration PR, held unmerged for the owner; the receipt records
   delivered-unmerged, and no merge is attempted.
10. Two projects on the same tenant, both at generation 1, close
    Sprint 0 across a restart between close and trigger; each
    receives exactly one Sprint 1 planning trigger, and neither
    project's outbox row collides with or consumes the other's.
11. An empty-repo fixture commits Beta `verified` (repo SHA `empty`),
    runs Alpha read-only and writes nothing to the repo; a
    grant-revoked fixture commits `blocked` (kind `grant`) and stays
    closed until `grant_restored` or `operator_retry`.
12. Numbering: each enrolled fixture's first regular sprint after
    close is Sprint 1, never Sprint 0; a crash between close and
    trigger, retried, still advances the counter past 0 exactly once
    and triggers exactly one Sprint 1; the legacy fixture's first
    sprint is number 0, unchanged.
13. Shared counter name, two tenants: tenant B has a legacy project
    whose name tenant A also uses. A's enrollment of that name is
    refused visibly, with the shared-counter reason, and B's counter
    and first sprint number are unchanged. In a crash/retry variant
    where a same-name project appears on another tenant after
    enrollment, the close blocks with the reason recorded and
    mutates no counter; on a unique, legacy-free identity the close
    proceeds and the first regular sprint is still Sprint 1.
