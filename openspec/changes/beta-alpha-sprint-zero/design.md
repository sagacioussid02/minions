# Design: Beta/Alpha as Sprint 0

Read against main `0f99e40b`.

## Grounding: what exists, what is new

| Piece | State today | This change |
|---|---|---|
| `src/minions/startup/identity.py` — `ProjectRef`, `startup_mode` (`legacy`/`beta`), generation | Exists. Enrollment OFF unless `MINIONS_BETA_ENROLLMENT=on`; nothing sets `startup_mode=beta` | Enrollment wiring is task 1, activation stays [OWNER] |
| `src/minions/startup/model.py` — `StartupRecord` (phase `beta`/`alpha`/`done`), `StartupOperation` (claim, lease, one committed outcome) | Exists (migrations 0063/0064) | The record **is** the Sprint 0 record; no new record type |
| `src/minions/startup/authorize.py` + `gate.py` — action-aware Allow/Hold/Legacy, cadence holds, `alpha_*` actions, `AlphaDisposition` | Exists | Kept. The no-sprint-before-done rule is stated against these actions |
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
| Close outbox: `done` + Sprint 1 trigger as one durable step | **Does not exist** (the handoff stores close only the handoff) | New (task 8): retryable outbox row with a unique (generation, phase) key |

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

For an enrolled project, the gate holds the cadence actions
(`weekly_planning`, `scrum`, `goal_meeting`, `direction`, …) until the
record is `done`. Legacy projects get `Legacy` from the gate and run
exactly as before — Sprint 0 is opt-in by enrollment, never ambient.
Safety actions and merge observation are not cadence actions: they
continue for an enrolled project throughout Sprint 0.

## Lifecycle mechanics adaptation

The shipped #724 mechanics are commit-once, and this model does not
pretend otherwise. Four bounded adaptations make the lifecycle above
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
  existing record and enqueues nothing twice. Close (task 8) writes
  `done` and the Sprint 1 planning trigger as one retryable outbox
  row keyed uniquely by (generation, phase): a crash between close,
  enqueue and restart can neither strand the trigger nor mint
  Sprint 1 planning twice.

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
| D11 | Suggestions, future plan, charter | Beta synthesis over D1–D10 + the charter record | Suggestions cite sections; the charter is linked, not copied |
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

Alpha consumes the Beta→Alpha handoff. It has two halves, in order:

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
2. **Delivery demonstration.** Two classes, never conflated in any
   receipt or display:
   - **Dry-run (nonbillable):** plan → order → review executed against
     the project with every effect stubbed at the gate; proves the
     workflow fits this repo's gating (D8). It proves capability
     only — never delivery, never a merge.
   - **Authorized:** a real low/medium-risk PR through the existing
     gates. Two authorities are checked separately, each re-read at
     the moment of its own effect (the exact grant, consent and head
     in force then, not the ones Beta saw): **scope approval** to
     open the PR, and **merge authority** to merge it. A project
     without merge authority still gets its PR if scope approval
     exists — the PR is held for the owner's own merge, and the
     demonstration records it as delivered-unmerged. Only a project
     with neither authority has the class unavailable, and Alpha says
     so; it is never simulated.

Alpha closes through the existing handoff with an `AlphaDisposition`:
`proved`, `owner_held`, `partial`, or `blocked`, each with its reason.
**`proved` requires delivered proof**: at least one authorized-class
effect actually landed (a PR opened under scope approval; merged
where merge authority existed). A close whose demonstration was
dry-run only is `partial` with reason `capability_only` — capability
proven, delivery unproven — and follows the `partial` exit rule.

## Owner guidance: present, absent, preauthorized

Three ways a close can be unblocked, in descending order of strength:

- **Owner acceptance.** The owner accepts a contested section, or a
  `partial` / `owner_held` close, on the charter surface (design.md,
  "Owner confirmation surface"), recorded against the exact package
  revision. Acceptance of an uncertainty is acceptance of the
  *unknown* — it never turns a contested fact verified, and it never
  supplies a permission, a budget or a consent the project does not
  already carry.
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
for that project. The close and the trigger are the one durable outbox
step of "Lifecycle mechanics adaptation": `done` is not visible
without the trigger durably queued, and the trigger cannot fire twice
for one generation. The trigger fires even when an unrelated owner
hold exists: a hold gates the item it names (per the gate's action
scoping) and never the planning trigger. Planning is not execution —
the hold still gates its own item when planning reaches it. The
triggered Sprint 1 plan is built from the pinned package revision the
close was recorded against (D11's future plan, D14's starter backlog),
so what Sprint 1 proposes is traceable to what Sprint 0 verified.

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

- Empty repo, or a repo with no readable content: Beta closes
  `blocked` with the reason on the record, and reopens only through
  `may_reopen()` — a `blocked`/`failed` outcome plus its appropriate
  trigger (new evidence, a restored grant, an owner retry).
- Collection failure or a grant revoked mid-run: the affected sections
  read `unknown` with the reason (D9 names the missing permission);
  the Beta outcome follows the transition table from the scorecard —
  it is never upgraded to `verified`.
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
