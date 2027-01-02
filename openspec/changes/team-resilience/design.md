# Design: team resilience

r2 (Dot's r1 red team, Jan 2): fact completeness and causality (D1), why no
delivery and one canonical concern (D2, D3), atomic scoped pause (D4),
authority per operation (D5), evidence to clear and real teamwork (D6),
observe-only Stage 1 and safe rollout (D8). r3 (Dot's r2): a proof-gated
release step so holds cannot deadlock (D4, D6), matching ids corroborate a
shared failure but not causation (D1), an owner's yes does not create a
missing executor and effects are at most once (D5), and suppression and
coalescence are scoped and evidence-linked (D2, D3). The six shapes and three
stages stand. Nothing here claims universal detection: a failure the six shapes do
not see is **unknown until evidence**, not covered.

## D1. The shared picture: scoped, fresh, and honest about gaps

`ProjectPicture` is a read model over existing stores and the GitHub
client. Every fact carries its scope and provenance:

- **Scope:** `tenant_id`, stable `project_id` and `repo_id` (never a slug or a
  PR number alone). Two tenants with the same project slug, or two repos with
  the same PR number, never share a fact, a signature or an effect.
- **Observation:** the default branch and its observed head SHA; per PR the
  head SHA, base SHA and check-suite id; per check the workflow path and
  check name pinned to that SHA.
- **Freshness:** read time, source generation, and a read outcome:
  `complete`, `partial`, `truncated`, `unreadable`, `no_access`,
  `not_configured` (e.g. no CI). None of these is ever read as passing,
  zero or "no work". A project with no CI has `head_checks =
  not_configured`, not `success`.

| Field | Source |
|---|---|
| default head, `head_checks` | GitHub client check runs at the observed head |
| `open_prs[]` (head, base, author kind, files, checks, review state, linked order/decision) | GitHub client, `issue_mirror`, `engineer_runs` |
| `attempts[]`: unique durable attempts with outcome | `order_attempts`/receipts, `jobs`, preflight receipts, fix-loop records, gate verdicts, question outcomes |
| `last_crew_merge`, delivery evidence per merge | `engineer_runs`, sprint-close receipts, value checks |
| `waiting_on_owner[]`, holds and pauses | questions, pending decisions, gate `left_for_owner`, owner pause/hold |
| `open_concerns[]` | concern store (D3) |

**Reuse of the knowledge layer (company-knowledge, K-1 to K-5).** The
picture does not re-derive what the knowledge layer already records. For a
project in the knowledge cohort, slow-moving project facts (code inventory,
stack, documented commands, baselines) come from its pinned baseline, with
the baseline's id and generation recorded in the picture. The picture adds
only the live facts the knowledge layer does not hold: the default head and
its checks, open PRs, attempts, owner inputs and holds. A project outside the
cohort shows those facts as `not_configured`, not as empty.

**Counting.** A repeat counts unique durable attempts or receipts, never
observations: one failing PR polled five times is one failure.

**Failure identity.** Two keys, kept apart:
- a **private failure id**: typed and complete, built from the **relevant
  structured failure evidence** the failing step reports, never from raw
  output or timing. By evidence type, for example: a test failure is the
  pinned workflow and check plus the sorted full failing node ids; a
  dependency resolution failure is the conflicting package, the requested
  ranges and the platform; a compiler or type error is its diagnostic code
  and subject (file and symbol); a job failure is its typed failure kind and
  step. These are typed receipts that one generic detector compares, not a
  detector per failure kind. It is stored only in the tenant-scoped record;
- a **public display key**: the existing redacted `incidents/signature.py`
  key, safe for the public issue. It truncates and collapses identifiers
  (distinct parameterized cases can merge, see #833), so it is never used to
  decide that two failures are the same.

A failure with **no structured cause evidence** (only a step, a command or
raw output) is an **unknown identity**: it can link observations for display
but never proves two failures are the same.

**Correlation is a hypothesis; matching is not causation.** A shared check
*name* across PRs is a lead. The same pinned workflow and check failing with
the same private failure id on a fresh read of the observed default head
**corroborates a shared failure**. It does not by itself prove that main
caused a given PR's failure: a PR may change the same test or behaviour while
main fails the same node for another reason. Causation for a PR is
established only when QA compares that PR's pinned evidence (its base
includes the failing default head, its diff does not touch the failing test
or the code under it, and its failure output matches main's) or by a
controlled comparison: the PR's same pinned check re-run on a verified
comparable tree (the same PR head and workflow configuration and dependency
context, with only the base moved to the fixed default head), or an
independently traced artifact. A PR that merely passes later, after its
head, workflow, configuration or dependencies also changed, shows
correlation, not cause. Until then the
concern states a hypothesis, and no repair, close or main-cause framing is
based on matching ids alone.

**The rendering is not authority.** Each role gets a short rendering (about
40 lines) of the picture. It may summarize but never drops an affected item
or states health it did not read; when it truncates it says so. Any decision
fetches the full scoped facts by id.

Owner text and tenant identifiers never leave the tenant's own records and
HQ; the public issue path keeps its existing redaction.

## D2. Six shapes, and why nothing is shipping

Six pure detectors, picture in, observations out, no LLM, no I/O:

| Detector | Fires on (defaults) |
|---|---|
| `no_progress` | see below |
| `same_failure` | one private failure id on ≥3 unique attempts of one item, or ≥5 unique attempts across items, in 24h |
| `correlated_failure` | ≥2 open items share a private failure id; asserts a main cause only under D1's rule |
| `said_vs_did` | a claims check, PR-claims verification, sprint-close receipt or count reconciliation disagrees with its artifact |
| `unconsumed_owner_input` | an owner answer, approval or grant has no later record acting on it within its window, or it fell to a default because it matched no option |
| `churn` | one item, question, plan or PR set created and withdrawn or replaced on ≥3 unique records in 24h; or ≥2 open crew PRs from one order touch overlapping files |

**`no_progress` always carries a reason.** It first classifies the project:

| Classification | Concern? |
|---|---|
| active approved deliverable, due or overdue, no verified delivery | yes: crew failure |
| owner decision overdue (unapproved proposal, pending opt-in) | yes, but labelled **waiting on owner**, not crew failure |
| owner hold or pause, explicit non-delivery goal, read-only onboarding | `no_progress` is non-actionable (no concern from it) |
| budget or permission stop | yes, labelled with the stop; not crew failure |
| no runnable work, verified empty | no |
| stale or unreadable inputs | yes: **unknown**, never "healthy" and never "stuck" |

Delivery is judged against the sprint's cadence and KPI evidence, not PR
count: docs-only, tests-only or filler merges do not prove delivery.

An owner pause or read-only onboarding suppresses only `no_progress`. Other
separately evidenced observations on that project (a hard-security finding,
a `said_vs_did` claim) are still recorded and shown, with no action the
pause does not allow.

## D3. One canonical concern, many observations

Detectors emit **observations**. A concern is the canonical record of one
**cause**, keyed `(tenant_id, project_id, repo_id, cause_key)` for a
repo-specific cause (`repo_id` is null only for a cause that is genuinely
project-wide, such as a stalled sprint with no linked failure). Observations
link to a concern only on evidence: a shared private failure id, item, claim
or owner input, or a recorded causal link. Several detectors can feed one
concern (F1 is `same_failure` + `no_progress` on one failing install). An
unrelated overdue deliverable is never attached to a concurrent failure just
because both are open. Where the cause is not known, each hypothesis stays
its own concern; concerns merge or split only on corroboration, and the
record keeps the lineage. Until triage (Stage 2) names a cause, the Stage 1 cause key is
deterministic: the private failure id, the claim id, the owner input id, or
the churned item id; `no_progress` with no linked failure is its own concern.

**Concurrency (native Postgres).** A partial unique index allows one open
concern per key. Observations are idempotent detector receipts keyed by the
source record id; counters are monotonic. Each concern revision has one
lease/claim, and triage, offers and repairs leave through a transactional
outbox, so a restart or a duplicate worker cannot double-act. Stores follow
the 3-file pattern; the migration number is requested from the owner when
Stage 1 is approved.

States (D6): `detected → hypothesized → corroborated → remediation_authorized
→ attempted → recovery_release → verified_recovered`, plus `failed`,
`unknown`, `declined`, `handed_to_incident`. A verified-recovered concern that recurs reopens as a
regression.

## D4. Pause: scoped, atomic, recoverable, never a freeze

Stage 2 only. An open, corroborated concern holds **only the overlapping
repeat-spend path**: the fix rounds, engineer retries, re-asks or replans of
the exact tenant/project/repo, order or PR, head and private failure id it
covers. The hold is enforced before dispatch through the existing
claim/admission path (B2), so it is not a second dispatch authority. The
existing T4/#548 carry-over guard stays the owner of sprint-level carry-over.

Never held: unrelated orders or PRs, scheduled close and standup, read-only
sync, owner receipts, hard-security notifications, and the concern's own
repair.

- **Overlap:** an item under several concerns is released only when every
  relevant hold on it has released.
- **Release is proof-gated (no circular wait).** A concern's hold lifts in
  its own `recovery_release` step (D6), before the concern clears: once the
  root repair is independently verified at the exact new head, the concern
  atomically lifts only its own hold and allows a bounded fresh retry or a
  read-only check of each affected item through normal admission. Items
  still held by another concern stay held.
- **Outage or expiry:** a lease expiry, triage outage or budget pause records
  an owner-visible reason and hands the affected items to an existing
  bounded, non-dispatching hold. It never freezes indefinitely, and it never
  starts a retry known to fail. A fresh claim through admission is necessary
  but not sufficient: resuming also needs new evidence or changed facts (the
  failure gone on a fresh read, a new head, a changed dependency), or an
  explicitly bounded, authorized diagnostic probe. An unchanged red retry is
  never spent.
- **Decline:** the owner's no suppresses the offer and the repeated spend on
  the failing path. It does not stop valid independent work, does not reset
  the failing loop back to repeated spend, and an unchanged question is not
  re-asked; only changed facts reopen either.

## D5. Authority per operation, and the bound offer

Triage proposes; rules classify. `settings/permit.py` today knows four
actions: `merge_pr`, `run_sprint_plan`, `file_issue`, `approve_direction`.
Each operation a step needs is checked against its **own** existing gate:

| Operation | Existing gate | Without one |
|---|---|---|
| file a repair issue | `file_issue` | owner-needed |
| dispatch the engineer on it | existing issue claim + admission | owner-needed |
| merge a repair PR | `merge_pr` + merge gate | never past the gate |
| close a crew PR, update a branch, open a draft PR, change a setting | none today | **owner acts directly**, or a separately approved typed consumer is built first |
| anything touching a human's PR | none | forbidden |

A permit to file an issue does not authorize dispatch, a repo write, a
setting or a merge. Unknown operations, never-classes and the risk floor fail
closed. Repository output and model text cannot grant authority.

**An owner's yes does not create an executor.** For an operation with no
existing authorized consumer, the offer asks the owner to act directly (with
the prepared artifact and exact steps), or it waits until a separately
approved typed consumer for that operation exists. No answer ever calls a
generic tool.

**At most once.** Every consumer records an effect receipt keyed by the offer
revision and operation id before and after acting. Outbox redelivery is not
external idempotency: an outcome that may have been sent (timeout, crash
after the call) is marked unknown and reconciled against the external system
before any retry.

**Owner-needed steps are inert.** Their work is prepared as a private draft
artifact in the tenant's records (a patch, an issue body, a list of PRs to
close) and is not written to GitHub merely to ask. Only an operation an
existing permission already covers may write externally before the answer.

**The bound offer** carries: concern revision, tenant/project/repo, the
operation ids, affected PRs with head and base, the prepared artifact's
digest, authority epoch and expiry, risk and budget, and the expected
effects. At the consumer it is re-checked (exact claim, as in #779, A2, B2):
a stale, revoked, foreign, expired or changed plan refuses with a typed
receipt and does nothing. A duplicate answer or retry produces at most the
one authorized effect.

**Free text is clarification, not approval.** An unconsumed "merge it" that
matched no option (F5) is re-presented as a clarifying offer quoting it; it
is never replayed as an approval.

## D6. Evidence to clear, and the team's roles

Each concern keeps a role record, deterministic where no model is needed:

| Role | Records |
|---|---|
| Tech Team Lead | coordination: which items and loops the concern covers |
| Principal Engineer | root-cause hypothesis and its evidence |
| QA | independent verification of the cause and, later, of recovery |
| Manager | budget, scope, and whether the owner must decide |

Triage runs through B2 admission with a bounded number of attempts and no
re-run on unchanged facts.

**Clearing needs proof, in two steps.** First `recovery_release`: an
independent, fresh, exact-head read shows the root failure gone (for a main
cause, the pinned workflow and check pass on the new default head); the
concern then lifts its own hold and lets each affected item take one bounded
fresh retry or read-only check through admission (D4). Then
`verified_recovered`: every affected item has resumed or ended legitimately,
each recorded. A merge, a declined or
expired offer, or a platform handoff alone is not clearance. An incident
handoff tracks the incident's acknowledgement and resolution as part of the
concern.

A lesson is written only from a verified outcome, with the original evidence
and receipt, never from inference. It goes through the knowledge layer's
lesson path (K-5) with its states (presented, cited, applied, verified) and
seat scope, not a separate lesson store.

## D7. Acceptance: the Jan 2 replay

An anonymized fixture of Jan 2's recorded state (no tenant identifiers)
drives the tests. Stage 1 must raise each row as **one canonical concern**
with the observations shown, with no LLM and no offer:

| Case | Observations → concern | Stage 2 expected step |
|---|---|---|
| F1 install clash on main | `same_failure` + `no_progress` → one cause | repair issue; hold the retrying task |
| F2 main fails its CI | `correlated_failure`, main cause corroborated by D1's rule | repair issue; hold both PRs' fix loops |
| F3 no CI, approved PRs stuck | `no_progress` (head checks `not_configured`) | repair issue to add CI if `file_issue` permits, else owner acts on a privately prepared patch |
| F4 claim vs diff | `said_vs_did` | reopen item; reject claim |
| F5 "merge it" fell to default | `unconsumed_owner_input` | clarifying offer quoting it; not an approval |
| F6 new tenant stalled | `no_progress`, labelled waiting-on-owner or crew per D2 | re-propose Sprint 0 or offer |
| F7 escalation without diagnosis | Stage 1: `said_vs_did` on an escalation record whose outcome asks the owner to investigate with no cause recorded | triage writes cause and step |
| F8 duplicate PRs | `churn` (overlapping files, one order) | owner closes duplicates from a prepared list (no close consumer exists) |
| F9 repeating questions | `churn` + `same_failure` → one cause | stop re-asking; one offer |
| F10 wrong count / sprint close | `said_vs_did` | flag the record; platform cause → incident |

Negative and boundary fixtures (must open no concern unless stated):
- one failure observed five times → no `same_failure`; five real failures → yes
- same check label on a different workflow or base, or a stale main read → no asserted main cause
- same slug in another tenant, same PR number in another repo → no cross-scope effect
- owner pause, read-only onboarding, verified-empty backlog → no concern
- unreadable inputs → an **unknown** concern, not "healthy"
- a useful merge vs a filler merge → only the useful one counts as delivery
- two causes on one project → two concerns
- a concurrent unlinked failure and an overdue deliverable → two concerns, never merged
- an owner-paused project with an independent verified critical finding → no `no_progress` concern; the finding is recorded and shown, no action taken
- a PR that changes the same test main fails for a different assertion → shared failure corroborated, no main cause asserted for that PR
- a failure with only a step or command and no structured cause → unknown identity, no `same_failure`
- F1 with no test ids: the same dependency conflict (package, ranges, platform) on repeated attempts → `same_failure`; an unrelated missing-fixture failure in the same step → a different identity
- a PR that passes after main's fix but whose head, workflow or dependencies also changed → no cause recorded; cause only from a controlled pinned-base comparison

Stage 2 and 3 scenarios: no deadlock once main is green (the held PR gets
its fresh retry); a second overlapping hold stays in place; expiry on an
unchanged red failure spends nothing; a PR's same pinned check passing on a
comparable tree with only the base moved to the fixed head establishes
causation; a duplicate owner answer or worker restart
yields one effect; a yes on an unsupported operation executes nothing;
simultaneous detector and dispatch; duplicate restart; repair merged but main still red; stale check; declined and expired
offers; owner answer after a new head or revoke; a forbidden close of a human
PR; an owner-needed draft never written externally; an incident handoff
without acknowledgement; regression after clear; unrelated orders keep
moving under a hold; lease expiry and budget hold release with a reason.

## D8. Stages and rollout

- **Stage 1, observe only.** Picture, detectors, observations and concerns,
  shown in HQ and the crew room. No pause, no triage, no repair, no new
  notification.
- **Stage 2, pause, triage and offer.** Behind its own owner-authorized flag,
  shadow first (records what it would hold and offer), then live.
- **Stage 3, repair.** Independently approved and scoped, with rollback and
  drain safety.

A stage flag is not consent for any operation: each effect still needs its
D5 authority.

Before any claim of success: baseline and after-figures for unique retries,
duplicate PRs, spend, time to verified recovery, owner touches, healthy
delivery throughput and false-positive holds; independent real-worker
fixtures; native Postgres concurrency and restart tests; and two clean live
sprint proofs.

This spec approves no runtime code, migration, setting, spend or production
change.
