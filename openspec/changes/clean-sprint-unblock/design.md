# Design: clean sprint unblock

> Every claim below names the code it rests on at `6c8e7b8`. Where
> this design amends a merged change, the amended decision is named
> (delivery-floor-owner-feedback D1–D9, crew-lead-loop D1–D20,
> sprint-audit D1–D7) so the builder can read the two together.

## D-A. PO merge rulings: a typed `merge` action, scoped to one PR and head

Amends crew-lead-loop's ruling settlement and the
`questions/rulings.py` module contract ("Nothing here ever merges
or approves anything" — the merge half of that sentence is what
changes; the approves half does not).

### D-A1. The action is typed, never parsed from prose

`questions/rulings.py:PrAction` gains a fourth member, `merge`.
The asymmetry is deliberate and is the core of this item:

- `normalize_pr_action` accepts `merge` (and its `_ALIASES`
  spellings) — that is the path a **structured** value takes:
  `questions/judgment.py:Proposal.pr_action`, whose field validator
  already runs `normalize_pr_action`, and the settled question's
  stored `q.pr_action`.
- `parse_pr_action` SHALL NOT return `merge` for any text. The
  prose patterns (`_ANOTHER`, `_CLOSE`, `_LEAVE`) gain no merge
  pattern, and `ruling_of`'s DECIDED branch —
  `normalize_pr_action(q.pr_action) or parse_pr_action(q.decision)`
  — therefore cannot manufacture a merge ruling out of decision
  prose such as "Merge the PR as it is". That sentence keeps
  returning `(None, "crew")` from the prose path; what changes is
  that a meeting which means it can now say so in the typed field.
- `parse_owner_answer` is unchanged: an owner's words are read
  exactly as today (an owner who wants a merge merges, or answers
  through the existing `merge_pr` ask). `merge` is a crew (PO)
  ruling action only; `ruling_of` returns it only for a DECIDED
  question whose typed `pr_action` is `merge`.

### D-A2. Three preconditions, all fail-closed

`apply_pr_rulings` applies a `merge` ruling only when all three
hold at apply time, re-read then, not at decision time:

1. **Exact typed action** — `ruling_of` returned `merge` by the
   D-A1 route (DECIDED + typed `pr_action`).
2. **Scoped PR + head** — the escalation's engineer run record
   (`record.pr_number`, the record `apply_pr_rulings` already
   iterates) names the PR, and the PR's current head equals the
   head the ruling was made about: the record's
   `escalated_at_head`, checked through the existing `_head_moved`
   read. A moved head re-asks, exactly as the existing `_MOVED`
   path does for every other action — a merge ruling about a
   superseded head is never applied to the new head.
3. **Saved consent permitting merge at the ruling's risk** —
   `settings/permit.py:may(settings, "merge_pr",
   ActionContext(effective_risk=<the ruling's risk>))` is allowed,
   with the settings loaded the way
   `questions/judgment.py:_permit_allows_merge` loads them: any
   failure to load, a missing permit, or a non-active consent
   (`settings/model.py:consent_state`) denies. The ruling's risk
   is the question's recorded risk (`q.risk`, set by
   `apply_result`), raised by the same floors the merge path
   itself applies; an unknown risk reads as high, as `may()` reads
   it today, and high is never crew-mergeable.

When any precondition fails, the ruling is **not** applied and the
escalation is re-asked to the owner with the failing precondition
named (the existing `_reask` shape) — except a consent failure,
handled by D-A6 below. Outcomes land in the existing
`RulingOutcome` shape with `action="merge"`.

> **Amendment 1 / A2 — superseded wording.** The earlier
> judgment-call-2 wording, that on a consent failure the
> escalation is left as it stands, is **superseded and
> withdrawn**. As merged, PR-A's consent-denial branch in
> `rulings.py` records outcome `waiting` and leaves
> `record.escalated_question_id` set; while it is set,
> `pr_owner_sweep` returns "awaiting operator answer on
> escalation" and `fix_decision` skips the record, so the
> ordinary `merge_pr` ask is never filed — a silent stall,
> confirmed against `main` at `6d4f4c4`. D-A6 is the replacement
> settlement.

### D-A3. Applying a merge ruling: clear, do not reset; route, do not merge

Applying a `merge` ruling does two things and no more:

- **Clears the escalation with `another_round`'s clearing
  semantics, minus the reset.** The `another_round` branch of
  `apply_pr_rulings` clears `escalated_question_id`,
  `escalated_at_head` and `repair_lease_holder` and calls
  `crews/skip_reasons.py:close_episode`. The merge branch does the
  same clearing, and stamps `ruling_applied_question_id` /
  `ruling_applied_action` / `ruling_applied_at` as every applied
  ruling does — but it SHALL NOT zero `followup_attempts` or
  `review_round`, and SHALL NOT increment
  `rounds_granted_by_crew`. No new repair round was granted; the
  attempt counters keep counting the PR's real history, and the
  crew's one-extra-round budget (`CREW_ROUNDS_PER_PR`) is not
  spent by a merge ruling (nor does that cap block one: the cap
  guards `another_round` grants, not merges).
- **Routes the PR through the existing merge path.** The PR
  re-enters the ordinary crew-merge route for its project — the
  exact-head review, CI on that head, and the budget / consent /
  hold / lease gates, ending in the two-write protocol — with the
  ruling recorded as the reason the PR is in that route. The
  ruling performs **no** GitHub merge, approval or ready-marking
  itself: `apply_pr_rulings` gains no GitHub write beyond the
  comment the other actions already post. If the merge path's
  gates refuse (head moved again, CI red, a hold lands, the lease
  is taken), the PR stays open and unmerged, the refusal is the
  merge path's own record, and the escalation is not silently
  re-opened: a fresh escalation is the repair loop's to file if
  the PR exhausts attempts again.

### D-A4. The judgment stop is split by action; a reference is not authority

`questions/judgment.py:acts_around_gates` matches merging *or
approving* a PR, decision, proposal or sprint in one regex, and
`hold_meeting` / `hold_cto` let any of them through on
`_permit_allows_merge`. That conflation is the bypass. The stop
splits:

- **Merge of an exact PR** is the only gate action the crew-merge
  permit can clear, and only when the proposal carries the typed
  `pr_action="merge"` (D-A1) *and* the question is bound to that
  same PR (the `is_pr_bound` facts: `related_pr_url` /
  `related_pr_repo` + `related_pr_number`, a `pr:` blocks scope,
  or the `merge_pr` kind) *and* the permit allows a merge at the
  judged risk for that PR. The permit answers the question "may
  the crew merge *this* PR", never "may the crew do gate actions
  in general".
- **Approving a decision, proposal or sprint is owner-only,
  always.** No PR reference, no saved consent and no typed
  `pr_action` clears it: a proposal whose decision or follow-ups
  approve a sprint proposal escalates with the existing reason
  ("the decision would merge or approve something; only the owner
  may", narrowed to name the approval), whatever PR the question
  happens to reference. A PR link or bare number on the question
  is context for the meeting; it is authority for nothing.
- The CTO step (`hold_cto`) takes the same split: its lower-risk
  step is checked against the same two branches, not the old
  combined one.

### D-A5. Amendment 1 / A1: `is_pr_bound` residuals (PR-A2)

Verified state at `6d4f4c4`: PR-A as merged already binds the
permit path on question facts only
(`judgment._permit_allows_merge` → `is_pr_bound_facts(q)`), and
`rulings.apply_pr_rulings` compares the ruling's scoped PR
against the record's PR at apply time (mismatch → re-ask). Two
residuals remain, both carried by the new build item **PR-A2**:

- (a) the legacy `judgment.is_pr_bound(q, proposal)` helper still
  treats a proposal's `pr_action` as binding. It SHALL be removed
  or stripped of the proposal fallback, so no future caller can
  reintroduce model self-binding. It has no remaining src callers
  today — this is defense-in-depth, stated as such.
- (b) the missing test SHALL be pinned: an unbound question + a
  typed merge proposal → escalates (the meeting cannot bind its
  own question).

### D-A6. Amendment 1 / A2: consent failure clears, then the ordinary ask

On consent failure, the merge branch **clears the escalation
exactly as D-A3** — the `another_round` clearing set
(`escalated_question_id`, `escalated_at_head`,
`repair_lease_holder`, `close_episode`), with **no counter reset**
(`followup_attempts` / `review_round` are not zeroed) and **no
crew-round spend** (`rounds_granted_by_crew` is not incremented)
— records
`RulingOutcome(action="merge", status="waiting", reason="consent does not cover merge at <risk>")`,
and the ordinary path then files the `merge_pr` ask. Acceptance
(pinned in PR-A2): consent revoked after the ruling → within one
review pass, exactly one live `merge_pr` ask exists for that
PR+head and no re-ask is filed.

## D-B. One cadence resolver for the window and for recurrence

Amends delivery-floor-owner-feedback D9 and the #692 settlement.

### D-B1. The resolver

One function — the natural home is
`sprints/window.py:effective_cadence_hours`, widened from a window
helper into the project's cadence resolver — resolves the
planning cadence for a project:

1. the saved HQ override (`project_settings.planning_cadence_hours`,
   read through `settings/derive.py:settings_cadence_hours` over
   `load_settings`; an unreadable record is *no override*, never a
   loosened read — the `_settings_cadence_hours` fail-closed read
   in `execute_approved.py` is the model);
2. else the manifest's `planning_cadence_hours`
   (`scheduled/scheduler.py:cadence_hours` keeps its bounds and
   its floors: the 1h planning floor from #686/#692,
   `CADENCE_MIN_HOURS`);
3. else 168.

Both consumers take the resolved value and nothing else:

- the **sprint window**: `sprint_window(decision,
  effective_cadence_hours(...))`, as today;
- **planning recurrence**: `load_scheduler_inputs` fills
  `ProjectInput.planning_cadence_hours` from the resolver, not
  from `cadence_hours(raw, …)` alone, so `materialize_jobs`'s
  `effective_cadence(p)[0]` is the same number the window used.
  The loader therefore reads the saved settings per tenant
  project alongside `tenant_projects.manifest_json` — the one new
  read in this item, through the same settings store the Python
  side already uses, never a second settings implementation.

### D-B2. The launch override stays explicit, and stays last

`scheduler.py:effective_cadence` applies
`launch/mode.py:settings_for(...)`'s `planning_gap_hours` over the
resolved cadence when the project is in launch. That order —
resolve, then launch override — is unchanged and is stated here
because it is the one place a second value may legitimately win:
it is an explicit, owner-visible mode, not a second resolver.
`window.py`'s window does not take the launch override today and
does not gain it.

**Amended Dec 27 (owner decision).** The launch gap applies only when
it is the shorter of the two: `effective_cadence` returns
`min(launch planning_gap_hours, resolved cadence)`. An owner who saved
a shorter cadence (the 1-hour test projects) plans on it; with no
cadence set the resolver gives 168 and the launch gap stands as
before. Reason: with the gap winning, a 1-hour sprint window closed
and the next plan waited 48 hours, so the owner's setting did nothing
for planning.

### D-B3. Already-materialized jobs follow a changed resolution

`materialize_jobs` already reconciles through `_ensure`, which
reschedules an untouched scheduler-owned pending job whose
`run_at` differs (`store.reschedule_untouched`). Because the
recurrence now derives from the resolver, a saved-cadence change
changes the computed `due`, and the next materialize pass moves
the untouched job to it — the spec pins that this path is the
mechanism (no new rescheduler) and that a job already claimed,
running or finished is never moved: `reschedule_untouched`'s own
contract. Budget gates, the operator daily cap (#695) and the
§6.5 throttle are not inputs to the resolver and are untouched.

## D-C. Planning gate release and carry-over

Amends delivery-floor-owner-feedback (the next-plan close rule)
and sprint-audit (what "closed" means for planning).

### D-C1. Release is a receipt, exact and linked

A project may plan sprint N+1 when, and only when, there is a
**terminal close receipt** for sprint N naming the exact
(tenant, project, decision): the at-close floor receipt of D-D
(`closed` true, frozen, carrying its receipt id) together with
the sprint's audit row (`sprint_audits`, unique per
(tenant, decision, rules_version)). The floor record and the
`sprint_lead` record consumed as close evidence SHALL link to the
same evidence revision: the lead snapshot's floor section and
`sprint_audit/value_check.py:latest_close_evidence` both name the
receipt id they read, and a lead record linked to a different
revision than the floor receipt is not evidence.

`planning_blocker` (scheduler) and the worker precheck
(`scheduled/worker.py:in_flight_sprint`, which already shares
`IN_FLIGHT_SPRINTS_SQL`) read the same release fact. The existing
in-flight drain (approved, or executed with an open PR) remains a
*blocker* while it holds, but its clearing is not a release: a
sprint whose PRs all drained without a close pass has no receipt,
so planning stays blocked on it, visibly, until the close pass
(D-D) writes one — including the failure-receipt case, which is
not a release (D-D4).

**Amendment 1 / A7 precision.** BEFORE a verified terminal close
receipt exists, the old sprint's window blocks planning. AFTER
it exists, an old open PR alone is NOT a planning blocker — only
capacity, duplicate and approval constraints apply. Release
requires floor + audit + lead **linked in one committed terminal
receipt**: a partial floor success with a dead lead stage is NOT
a release. The release check accepts the sprint's audit row of
**ANY `rules_version`** (rows are unique per
tenant/decision/rules_version; requiring the current version
would re-block every project at the next rules bump).
**Legacy sprints** (closed before this machinery, no frozen
approval-time evidence): their evidence is marked **UNKNOWN** —
current settings are never reconstructed as historical
evidence — and they get a bounded, owner-reviewed release path.

First sprint: no predecessor exists, and planning is inert
exactly as the value check is inert today — but "no predecessor"
is a fact about sprint numbering (there is no sprint N for this
project), never the same value as "predecessor exists, receipt
missing" (D-D5).

### D-C2. Carry-over is a read-only reference

Work that survives a close — an open PR, a blocked order, an
owner-held item — is visible to the next sprint only as a
**carry-over reference**, a record carrying:

- the original work id and task id (immutable; the original task
  and its decision are not edited);
- the repo, PR number and PR head as of the close receipt;
- the state the close left it in: owner-gated (e.g. a `merge_pr`
  ask outstanding, a hold), blocked (with its reason code), or
  claimed (with the claim holder of D-C3).

The next plan *references* a carry-over; it does not adopt the
work. Nothing in carry-over mutates the old PR, its engineer run
or its task into the new sprint: no re-titling, no decision
re-pointing, no status rewriting. And the slot rule is absolute:
an owner-gated PR is never superseded, closed or otherwise
cleared to free capacity for the new sprint — freeing a slot is
the owner's act (merge, close, or an answer), never the
planner's.

### D-C3. New dispatch: one predicate, a transactional claim

A *new* dispatch (work first dispatched under sprint N+1's plan,
as opposed to a carried PR continuing) requires all of:

1. **The new plan's own approval** — the Decision Record for
   sprint N+1 approved through its own route (owner, within
   policy, or mandate when Phase B lands); a predecessor's
   approval, receipt or waiver approves nothing here.
2. **Capacity** — the project's dispatch capacity as the existing
   gates compute it (open-PR cap, budget/operator cap), with
   carried work counted as already spent (D-C4).
3. **A transactional unique active claim** on the work: one
   active claim per work identity, taken transactionally.
   **Amendment 1 / A8: `MergeSlotStore` is explicitly NOT the
   implementation template** — it has a known concurrent
   last-slot race (#588), is load/check/save, and reads
   unreadable as empty. The claim used here (and by PR-D's close
   pass, D-D2) is: tenant/project-scoped, durable, transactional
   and unique; it carries a **fencing token + holder identity
   checked at side effects AND at commit**; **TTL applies only
   to untouched claims**; lost/uncertain external writes are
   **reconciled before reacquire**; side-effect + receipt are
   **atomic or idempotently reconcilable** (crash after the
   waiver/task/queue write, before the receipt); and capacity is
   reserved **atomically across DISTINCT identities too**
   (same-task uniqueness tests miss final-slot races).
   Acceptance: concurrency tests run as independent processes
   against a real DB, not only fake stores.

The duplicate guard covers both shapes of double dispatch:

- the **same task id** claimed twice; and
- a **new-title duplicate**: a plan item whose issue or scope
  identifies the same work as an already-claimed or carried item
  (same repo issue, or the same recorded files/scope identity the
  plan-time gates use), whatever its title says.

Scheduler and worker share **one predicate** for "may this work
dispatch now": the scheduler's materialize path and the worker's
precheck (`worker.py:in_flight_sprint`'s caller) call the same
function over the same facts (receipt, approval, claim, capacity),
so a work item the scheduler believes dispatched and the worker
believes blocked cannot both be right. Restarted or overlapping
workers therefore produce no duplicate external effects: the
loser's claim fails transactionally before any GitHub write, and
its run records the lost claim as its outcome.

### D-C4. Crediting: a carried PR credits the sprint that ordered it

When a carried PR merges inside sprint N's window:

- **Amendment 1 / A9:** the merge is credited to the immutable
  **ORIGINAL decision** the work belongs to — never "N−1"
  arithmetic (a carry-over can span N−2 or earlier): an
  append-only fulfillment record on that original sprint (the
  D-D fulfillment/correction channel), naming the PR, its head
  at merge, and the merge time. That sprint's terminal floor
  receipt does not change (D-D4); the fulfillment record is how
  the credit is visible without rewriting history;
- it counts **0** toward sprint N's floor — it is not in sprint
  N's `crew_ready` / `merged` counts, however
  `sprint_audit/floor.py:compute_floor` gathers PRs (a PR belongs
  to the sprint of its task's decision, and a carried task's
  decision is its ORIGINAL decision — N−1 in this shape, but
  possibly earlier);
- it counts as **capacity already spent** in sprint N's plan:
  the carried work occupies dispatch capacity in N until it
  merges or the owner disposes of it, and the plan's capacity
  accounting names it as spent, not as headroom.

Exactly once: one merge, one fulfillment record, one credit. A
re-sweep that sees the merged PR again appends nothing (the
fulfillment record's identity is the PR + head at merge).

### D-C5. Acceptance shape (pinned in the spec delta)

S1 holds a PR with another task still running → S2 does not plan
until S1's terminal receipt exists, and dispatches nothing until
S2's own approval; overlapping/restarted workers produce no
duplicate dispatch; S1's PR merging during S2 credits S1's
fulfillment exactly once and S2's floor not at all (S1 is the
ORIGINAL decision in this shape; in general the credit follows
the original decision, per A9, not N−1 arithmetic).

## D-D. The dedicated close pass

Amends delivery-floor-owner-feedback (the close/floor/lead sweeps)
and sprint-audit D5.

### D-D1. A due job of its own, scheduled from the frozen window

The close stops riding `execute_approved`'s tail and the
`pr_review` ticker. A new lightweight job kind (tenant, project)
— `jobs/models.py:JobKind` gains it alongside `PR_REVIEW` — is
materialized per approved sprint from the sprint's **effective
window frozen at approval**: when a plan is approved, the window
the approval creates (start = approval time, end = start + the
D-B resolved cadence, through `sprints/window.py:sprint_window`)
is frozen onto the sprint's records, and later cadence changes do
not move a running sprint's close times (compare crew-lead-loop
D14's commitment freeze). From the frozen window, three due
times are materialized:

- **midpoint + margin** — the in-window visit (floor snapshot,
  steering check, lead status): the midpoint the steering trigger
  (floor D3 / crew-lead D3) already uses, plus a margin so the
  visit lands inside the window's second half even on a 1h
  sprint;
- **window end** — the close itself;
- **window end + grace** — the retry/completion visit for a close
  that could not finish at end (D-D3 partial completion).

The `pr_review` ticker is explicitly not the vehicle: it has been
observed running 3–10 minutes late, which on a 1h sprint can miss
the second half entirely. The close job's due times are its own
dedupe-keyed jobs (`jobs/models.py` key helpers), materialized by
the scheduler like its other kinds.

### D-D2. One claim, one chain, one writer at a time

One scoped durable claim — keyed (tenant, project, decision,
frozen window) — covers the whole chain in order:

audit (`sprint_audit/close.py:audit_closed_sprints`) → floor /
replan (`floor.py:evaluate_floors`, `crews/replan.py`) → steer
(`sprint_audit/steering.py`) → learning (floor D8's close writer)
→ lead (`sprint_audit/lead.py:evaluate_leads`).

The claim is the D-C3 claim at close scope (Amendment 1 / A8:
NOT `MergeSlotStore` — tenant/project-scoped, durable,
transactional, unique, fenced, with holder identity checked at
side effects and at commit): one active holder, a second
claimant (a restarted job, an overlapping `execute_approved`
run) loses and records the loss.
The old path shares or goes: the close sections inside
`execute_approved._audit_sprints` either take the same claim
(and skip, visibly, when they cannot) or are removed in favour of
the close job. There is no configuration in which both write.

### D-D3. Stage receipts: idempotent, cheap, resumable

Per exact sprint/window, each stage writes **one receipt**: a
record keyed **(tenant, project, decision, window, PHASE, stage)**
— **Amendment 1 / A6:** the key gains PHASE ∈ {midpoint,
terminal}; midpoint receipts never satisfy terminal keys; end +
grace visits retry the SAME terminal key — carrying the stage's
outcome from the chain's own vocabulary —
`due → evaluated | declined | added | missed | failed | unverified`
(**Amendment 1 / A4:** `failed` and `unverified` are added; a
stage whose latest receipt is `failed` does NOT satisfy the
idempotence key — it re-runs at the grace visit; a `failed`
receipt is not terminal). The floor is *evaluated*; a waiver or
review ask is *added*, or *declined* when its already-filed
check or its preconditions say no; a steering stage *adds* its
order or *declines*; a sprint the close finds with nothing
dispatched is *missed*, D-E(a). **Every stage gets receipts:**
audit, learning and lead take evaluated/declined + failed, and
floor/replan/steer/waiver/review take theirs as already
assigned, so no stage is invisible. A midpoint visit that
arrives after the window end records `missed` and never adds
work. Receipts carry the reason and the ids of what they wrote. Receipt writing is
bookkeeping over facts the stage already computed: **no LLM call
is made to write a receipt**.

Idempotence is by the key: a stage that already has a receipt for
this sprint/window does not run again for that window, and its
side effects (the one `floor_waiver` question, the one
`sprint_review` question — floor D3/D5's already-filed checks)
are not duplicated. **Partial completion** is the normal retry
shape: the chain stops at the failed stage, the stages before it
keep their receipts, and the grace visit (D-D1) resumes at the
first stage without one — no duplicate waivers, no duplicate
sprint reviews, no re-audit (the audit store's unique
(tenant, decision, rules_version) already gives the audit stage
this property; the receipts extend it to the rest of the chain).

### D-D4. Failure receipts, and the immutable at-close floor

Two halves, both aimed at the same trap: a close the record
cannot be trusted about.

**Failure receipts.** The `suppress(Exception)` wrappers in
`execute_approved` — around `_audit_sprints`,
`_close_launch_sprints` and `_compute_kpis` at the top level, and
around `_evaluate_sprint_floors`, the replan,
`_steer_in_window_sprints`, the learning writer and
`_evaluate_sprint_leads` inside `_audit_sprints` — end as a
silence mechanism. A stage that raises writes, before anything is
suppressed, a **failure receipt** for that sprint and visit:
(stage, error kind — the exception class — and the step inside
the stage, in the `runs/model.py:Failure` shape the audit already
uses for `read_prs`). "No record" is never how a failed close
looks again: the receipt is queryable and displayable like any
other receipt, the chain's remaining stages for *other* sprints
proceed, and the grace visit retries the failed stage. The
audit's own attempt counting (`close.py:_attempts` /
`ATTEMPTS_KEY`, `MAX_ATTEMPTS`) is subsumed by the receipt: a
visit that cannot count attempts still writes the failure
receipt, so a sprint can no longer sit at zero attempts forever.
Acceptance shape: GitHub access broken for one tenant → that
tenant's sprint carries a visible failed receipt naming the step;
every other tenant closes normally.

**Amendment 1 / A3 — release-receipt exits.** The audit's
give-up is an exit that must still write: `sprint_audit/close.py`
stops after `MAX_ATTEMPTS = 3` GitHub read failures and today
writes no audit row — under "floor receipt + audit row" that
project could never plan again. After give-up the close pass
writes a **terminal UNVERIFIED close receipt that does NOT
release planning**, plus **exactly ONE owner question** ("GitHub
couldn't be read for Sprint N; release planning anyway?"); only
the owner's affirmative answer releases. One receipt kind per
broken-GitHub case, precisely: the per-visit/per-stage **FAILURE
receipt** (above) is the record while retries remain; the
terminal **UNVERIFIED close receipt** is the give-up end state.
An unverified close NEVER releases planning on its own.

**The immutable at-close floor.** The floor receipt written at
close is **terminal and frozen**. It freezes, as of the close
cutoff (the frozen window's end):

- which PRs merged, with GitHub merge times **≤ cutoff** — a PR
  whose merge time is after the cutoff is not in this receipt,
  whatever later sweeps observe;
- for each counted PR: number, exact head, the approval and check
  facts the count rested on (the `floor.py:PrSignals` facts —
  verdict, `checks_pass`, ask delivered, post-merge outcome);
- the target, basis and verdict, and the consent/basis **as-of**
  the cutoff (the saved-settings consent state the basis was
  read from).
- **Amendment 1 / A10 — evidence as-of:** head/check/approval/
  consent as-of the cutoff SHALL come from timestamped immutable
  events or pinned snapshots; a grace-visit read of current
  GitHub/HQ state cannot establish an earlier revoked grant or
  moved head — absent such evidence the field is `unverified`.
  The at-close receipt records the exact **merge SHA** and the
  **original reviewed head SEPARATELY**, so a late or squash
  merge cannot back-date delivery.

After the terminal receipt exists, `evaluate_floors` writes no
further `sprint_floor` record for that sprint: the re-sweep that
today flips `below_floor → met` on a late merge has nothing to
write. The **lead record and the value check bind to the receipt
by id**: `latest_close_evidence` reads the terminal receipt *by
its frozen id*, not "the newest terminal receipt" — #693's
newest-reader rule survives only as the way the terminal receipt
is found before it is frozen; once frozen, the id is the binding.
A late merge is recorded on the D-C4 channel: an append-only
fulfillment/correction record naming the PR and its merge time.
It never rewrites the terminal receipt, never counts toward any
floor twice (the fulfillment record is not a floor record), and
never silently greens the prior sprint — a reader who wants the
sprint's full story reads receipt + fulfillments, labelled as
such.

**Owner-ready ≠ shipped.** The close report carries both numbers
the floor already computes — `crew_ready` (owner-ready) and
`merged` (shipped) — as two labelled figures, never one blended
count, plus the owner touches for the sprint (the lead record's
owner-touches count, crew-lead D10) and any evidence the close
could not verify, named as unverified (D-E(a)'s unreadable-repo
case is one instance). A close report that shows only the larger
number is a failed close report.

### D-D5. Missing predecessor, per-order reporting

**Missing predecessor.** `value_check.latest_close_evidence`
returns `None` both for a first sprint and for a prior sprint
with no terminal receipt (#693's rule: no fallback to an older
sprint). The inertness is right; the indistinguishability is the
bug (live in go-tally Sprint 1, which planned with no floor stamp
and reads as ahistorical). The planning context therefore gains a
third state alongside evidence / no-prior: **"prior close
unverified"**, set when a predecessor sprint exists (a lower
sprint number for the project with an approved plan) but carries
no terminal receipt. In that state the dependent plan is either
blocked (when D-C1's release rule blocks it — the normal case) or,
where a plan is nevertheless produced (an owner-directed plan),
carries the visible stamp "prior close unverified" in the
proposal, in the family of `stamp_floor`'s visible stamps. It is
never presented as a first sprint, and the value check never
falls back to an older receipt to fill the gap.

**Per-order close report.** The close report (the audit record's
reasons and the lead close assessment's inputs) reports **each
merged order against its work order**, not PR counts alone: for
each merged PR, the order it traces to (sprint-audit D3's trace),
what the work order asked for, and what the diff actually was
under `sprint_audit/rules.py:judge_pr`'s classification — so a PR
that merged as doc-only under a feature title (ts-tally #5) reads
in the report as doc-only against a cents-fix order, not as a
shipped order. Owner touches are recorded **on the sprint they
belong to**: an owner's answer on an escalation about sprint N's
PR is an owner touch of sprint N (the lead record's
`owner_touches` reads questions by their sprint binding, D-E(b)),
even when the answer lands during sprint N+1.

### D-D6. Coverage: all unclosed eligible decisions, fairly

`sprint_audit/close.py:candidates`' `NEWEST_SPRINTS = 2` cap is
removed as a coverage rule. The close pass considers **all**
unclosed eligible decisions (approved/executed, sprint-numbered,
no terminal receipt), ordered oldest-first so the backlog drains
in sprint order, bounded per visit by a fair-share cap (the
existing `MAX_PER_SWEEP` shape, applied per tenant/project so one
project's backlog cannot starve another's) — and **no catch-up
burst**: a backlog larger than the cap takes several visits at
the ordinary due times, it does not fire extra jobs to drain at
once. The cap is a rate limit, not a coverage limit: every
eligible sprint is eventually visited, which the newest-two rule
could not say.

### D-D7. Amendment 1 / A5: a dead engineer run must not starve the close

Live evidence: go-tally Sprint 0 closed 18:02 UTC Dec 26
(`next_plan_approved`); the execute job died at 18:03 on a
blocked engineer run and NO `sprint_floor`/`sprint_lead` was
ever written, because today's writers sit after the engineer
work in the same sweep. **Acceptance criterion for PR-D (in
addition to the dedicated-job design above):** a blocked or
dead engineer run must not stop the close records (floor/lead)
being written — the close pass is independent of engineer-run
success.

### D-D8. Amendment 1 / A11: machinery blocks are not crew failures

A work order blocked by machinery — e.g. the #697
exports-checker bug that blocked go-tally's FormatMoney — must
NOT be learned as an engineer/crew failure in floor/lead
learning rows. Machinery blocks are recorded **apart from crew
errors** in the learning stage and in the per-order close
report, so the next plan does not learn from a false cause.

## D-E. Sub-items

### D-E(a). Zero-work and skipped sprints close as missed

`sprint_audit/close.py:closed_by` gains the empty-tasks case: a
sprint with **no tasks** whose window has ended
(`window_open=False`) closes as `window_ended` — the current
`tasks` non-empty guard on that branch is the stranding bug
(hello-minions S24: an approved plan, tasks never queued, no
close forever). The close is recorded at the canonical close path
(the D-D chain, not a side path) as:

- **missed / zero dispatched**: the audit verdict for a sprint
  with no merged PRs is already `invalid` ("No pull request
  merged"); the floor verdict is **not met** (`below_floor`
  against its target), and the close report states zero
  dispatched;
- **expected orders from the approved plan**: the plan's items
  (the decision's `structured_plan`) are listed as the expected
  orders, so the report says what should have run;
- **the skip/control reason**: the recorded reason the work
  never queued — e.g. `crews/skip_reasons.py:TASKS_NOT_QUEUED`
  (`tasks_not_queued`) — carried onto the audit/close record;
- **no invented completed tasks**: no task rows are created, no
  task is marked done, and the learning stage writes no
  per-task outcome rows for tasks that do not exist.

GitHub access: the audit stage reads GitHub even when a sprint
has no PRs (that read is how "nothing merged" is a fact rather
than an assumption). When the repo cannot be read, the close
records the sprint **"unverified"** — an explicit state on the
close report, distinct from every verdict — and the sprint is
never shown green on the strength of an unread repo. (This is
the floor's "unknown counts against" rule, stated for the
zero-work case: unverified is a visible outcome, not a pass.)

### D-E(b). Lead ruling entries carry the ruling, and stay on their sprint

`sprint_audit/lead.py:lead_decision_for_ruling` — the structured
decision event (crew-lead-loop D18) the judgment path emits
through `questions/judgment.py:apply_result`'s `record_decision`
— is completed for PR-bound rulings. A ruling entry SHALL carry:

- the **decision/action**: the ruling's typed action where one
  exists (`q.pr_action`, including D-A's `merge`), else the
  ruling outcome (decided / escalated) — the entry names what was
  decided, not only that a meeting happened;
- the **exact PR + head**: PR number and repo (today's optional
  `pr_number`, now required when the question is PR-bound under
  `judgment.py:is_pr_bound`) and the PR's head at ruling time
  (the approval revision `questions/view.py:capture_approval_revision`
  already freezes at settle);
- the **outcome**: what applying the ruling did — for a PR
  ruling, the `questions/rulings.py:RulingOutcome` status
  (applied / waiting / reasked / error) and action once
  `apply_pr_rulings` has run; an entry written at decision time
  is completed by that outcome, not left as a decision with no
  consequence.

And the binding rule: an entry is a **sprint artifact only when
its question belongs to that sprint** — bound through the
question's decision (`related_decision_id` naming a sprint
decision of that project) or its PR's task belonging to the
sprint. `decisions_from_records` derives ruling entries only
from questions so bound; a ruling on a non-sprint decision (a
dossier ask, a direction question, a standalone PR escalation
with no sprint task) is recorded where it belongs and is **not
promoted** onto any sprint's lead record.
