# Design: crew lead loop

> Amendment #2 folds in BOTH Dot's independent review and
> Claude's code-checked reply to it (Tasklane task 927b0490,
> comments 487e70ae and 59e3a9e9, Dec 25, 2026). D11–D20 land the
> converged position; the "Converged / still open" note after
> D20 records where Dot and Claude still differ and which
> position this spec takes.

## Why the PO, and why a record

The lead could have been a new persona, the manager, or the tech
lead. Sidd settled it (Dec 25, 2026): the lead is the project's PO.
The PO is the only per-project role that already touches every part
of the loop this change closes — it writes the plan
(`scheduled/weekly_planning.py`), replans blocked orders
(`crews/replan.py`, #645), judges owner questions and carries out
escalation rulings (`questions/judgment.py`), and answers for the
plan's KPI and feedback consumption (#640/#648). The manager's
rituals and the tech lead's engineering remit are unchanged.

Accountability needs a surface that outlives a run. The floor change
established the pattern this reuses: a pure computation written as
an activity record, displayed by HQ, never recomputed web-side
(`sprint_audit/floor.py`, event `sprint_floor`). The lead record is
the same shape, owned by the PO.

## D1. The lead record: one per project and sprint, written by the sweeps

For each (project, sprint) an activity record, event `sprint_lead`,
carrying:

- **Commitment**: the floor target and basis in force for the sprint
  (from `floor_target`, D3 of the floor change, plus any mandate
  override), recorded when the plan is approved — by the owner, by
  `within_policy`, or under a mandate (D4); the approver is named.
- **Status**: the latest floor counts (`crew_ready` / `merged` /
  `waiting_on_owner`) copied from the floor computation on each
  in-window visit — copied, not recomputed, so the two records can
  never disagree.
- **Decisions**: an append-only list of the PO's decisions for the
  sprint, each with its kind and its object: replan (original task,
  replacement task), steering addition (task), escalation ruling
  carried out, plan auto-approval under mandate (the mandate's terms
  summary), steering declined (with the reason). These are decisions
  the PO already makes in scattered places; the record is where they
  become one accountable account.
- **Close assessment**: at sprint close, the floor verdict and the
  KPI deltas from the close report, rendered as a template from
  those records (D18 — not authored prose). A below-floor close
  names the PO as the owner of the result — the record is the
  naming.

**Derived only.** The lead record is the lead's memory, and it is
assembled from records only: the floor record, the learning rows
(#643), `sprint_review` answers, and post-merge check results
(#634). The lead reads it; no run writes prose into it. Where a
fact also lives in the learning rows, the learning rows are the
writer and the lead record reads them — one writer per fact
(red-team b.6).

The record's run id is stable per sprint and per section, following
the floor record's idempotence rule: an unchanged section writes
nothing twice. Writers are the sweeps that already visit the sprint
— the floor/close sweep at close, the in-window floor visits for
status and decisions — so no new cadence exists. HQ displays the
latest record in the project page's sprint section, beside the
floor line: display of a record only.

## D2. The value check: the next plan must consume the close evidence

The floor change shipped three consumption instances: the audit rule
(`sprint_audit/planning.py:audit_violations`), the feedback rule and
the KPI rule (both in `crews/planning.py`, one corrective retry, then
a visible stamp). What none of them consumes is the **floor result
itself** — the sprint's own delivery verdict. This change adds that
instance and assembles the block it reads:

- **Close-evidence block**: planning's context gains, for the prior
  sprint, the floor verdict and counts (from the `sprint_floor`
  record), the KPI deltas (from the close report), the
  `sprint_review` state (answered or still open), and the lead
  record's close assessment. Facts from records, not recomputation.
- **The rule**: a prior sprint that closed `below_floor` (and was not
  waived) must be answered in the new plan — by an order that
  addresses the shortfall (a new optional `PlanItem` field,
  `addresses_floor`, naming the prior sprint), or by an explicit PO
  response in the plan (`floor_response`, rendered in the proposal
  where the owner reads it, the `feedback_responses` pattern). An
  unanswered below-floor result is a plan violation: one corrective
  retry, then the failure is stamped visibly on the plan ("Prior
  sprint closed below floor; this plan does not address it"), never
  silently dropped. A `waived` verdict needs no answer — the owner
  already decided it. A first sprint has no prior result and the
  rule is inert.
- The semantics are deliberately the family's semantics — retry,
  then stamp — not a hard block: a hard block would strand planning
  exactly the way unanswered owner questions stranded it before
  #645, and a stamp the owner reads at approval is a stronger
  instrument than a queue that never moves.

Phase A, all projects: the gate improves the loop everywhere, and
mandate mode (D4) later *requires* it green rather than stamped.

## D3. In-window steering: steer while steering can still work

The floor sweep already visits in-window sprints and computes their
counts. The steering check rides those visits:

- **Trigger**: the window is past its midpoint and the basis count
  (`crew_ready`, or `merged` when the floor basis is `merged`) is
  under half the target. Pro-rated, so a one-order first sprint
  steers on a zero count at midpoint.
- **Actions, in order**: (1) blocked orders keep the #645 replan
  path — unchanged, caps unchanged; (2) if the sprint is short for
  non-blocked reasons, the PO may append **one steering order**: a
  smaller order drawn from the project's owner goals or backlog,
  which must pass the full plan-time gate set
  (`grounding_violations` — symbol, executability, completeness) and
  fit the remaining window budget; (3) if no action is available,
  the PO records a **below-floor-trend exception** on the lead
  record, visible to the owner immediately.
- **Caps**: at most one steering addition per sprint (the replan
  caps are separate and unchanged). The addition and its outcome are
  lead-record decisions (D1). Steering never files an owner question
  mid-window; the trend exception is a record entry, and the close
  keeps its existing `floor_waiver` ask if the sprint lands short.

This is the latency fix: the same information the floor evaluates at
close is acted on at midpoint, while a smaller order can still land.

## D4. The mandate: a standing grant in saved settings

The mandate is a block on `ProjectSettings`
(`settings/model.py`), set through the existing settings machinery
(HQ controls, `/api/settings`, tracked change history) — the same
home the cadence setting took in floor D9:

- `enabled` and `paused` (the kill switch; pausing is one settings
  change, effective at the next check, and is recorded like every
  settings change, with who and when);
- `scope_paths`: path globs the mandate covers. **Amended
  (Dot P0): an empty `scope_paths` is NOT a whole-repo grant** —
  it grants nothing; whole-repo coverage must be set explicitly
  (an explicit whole-repo value in the mandate record). An order
  whose recorded files fall outside the scope is out of mandate,
  however the plan-time scope gate later judges its PR;
- `budget_cap_usd`: the crew-spend ceiling per sprint the mandate
  authorizes, checked alongside the existing budget machinery (the
  §6.5 throttle and the autonomy budget gate keep their own say;
  the mandate cap can only tighten, never loosen);
- `floor_target`: an optional override, consumed by
  `floor_target` at the plug-in point the floor change left for it;
  `None` keeps the defaults;
- the setter and time come from the settings record itself
  (`StoredSettings.updated_by` / `updated_at` and the
  `SettingsChange` history), so the grant's provenance is the
  settings system's, not a new log.

**Merge consent is not forked.** A mandate is *active* only while
the saved consent it relies on is active: `permissions.merge` is a
crew posture (`crew_low` / `crew_low_medium`) and the `Consent`
record reads `active` through `settings_consent` (#577's
saved/derived/unreadable read). The floor-basis flip to `merged`
already keys on that same signal. If consent lapses, expires, or is
paused, the mandate's merge coverage lapses with it and merge asks
resume — the mandate cannot outlive the consent it stands on.

**Budget cap mechanics (red-team a.6).** The cap is spend-so-far
this sprint from the cost log, checked at dispatch and at merge —
not a plan-time fact (at plan time spend is $0 and the check would
be trivially true, or, with no plan cost estimate anywhere, always
unknown and never firing). Breaching the cap suspends the mandate
for the rest of the sprint.

**Expiry and basis freeze (red-team a.8).** The mandate inherits
consent's 30-day expiry — stated plainly: when consent expires,
auto-approval stops too, not only merges. The owner gets a
reminder *before* expiry. The floor basis is frozen on the lead
record at approval; a mid-sprint consent lapse is an exception
entry on the lead record, not a silent re-basing of the sprint.

**First-sprint owner hold (red-team a.9).** The mandate does NOT
override `pilot_first_draft` / the first-draft owner hold. A
project's first sprint still waits on the owner; nobody should
expect the pilot's first sprint to run hands-off.

**Fail-closed, everywhere.** Following `permit.may()`'s founding
rule — a missing record reads as the strictest settings — an absent,
unreadable, disabled, or paused mandate grants nothing, and every
auto-approval re-reads the mandate at the moment it acts. Nothing is
ever allowed because a record could not be read.

## D5. Auto-approval under mandate: the permit seam, widened under terms

`scheduled/weekly_planning.py:_plan_permit` is where a plan earns
the right to run without the owner today, and `permit.may()` is
where that right is judged. The mandate extends that seam; it does
not grow a second one:

- `ActionContext` gains mandate facts, each fail-closed (`None`
  counts against, never for): `mandate_active`, `plan_gates_passed`
  (grounding, audit, feedback, KPI, and the D2 value check — green,
  not stamped), `all_orders_in_scope`, `within_mandate_cap`,
  `plan_max_risk`, `floor_committed` (the plan's orders can reach
  the target: at least the target's count of orders, each with
  recorded scope).
- `may(run_sprint_plan)`: when an active mandate is present, the
  plan is allowed iff every mandate fact holds — **feature work
  included** (the deliberate widening over `within_policy`, flagged
  in the proposal's inventory) — except that a high-risk order
  (`plan_max_risk == "high"`) always routes the plan to the owner,
  mirroring the merge branch's high-risk rule. When any fact fails,
  or no mandate is active, the existing postures decide exactly as
  today (`owner_approves`, then `within_policy`).
- An auto-approval under mandate stamps the Decision Record the way
  the `within_policy` path already stamps its reason — extended:
  "approved under mandate: <terms summary>; accountable: product
  owner" — and writes the decision onto the lead record (D1). The
  Decision Record itself, and execution by the `execute_approved`
  sweep, are unchanged: the mandate changes whose approval is
  recorded, not what a sprint is.
- A plan the owner must see is not delayed by the mandate: it files
  for owner approval through the same Decision flow as today.

**The lead's I/O contract (red-team 1).** This seam is where the
contract binds: the lead's only inputs are the floor record and
the KPI delta; its only outputs are orders, replans, and
floor-waiver proposals. The lead may read value signals but never
scores value — value is owner thumbs plus post-merge checks
staying green.

**Plan-time risk floor (red-team a.7).** `plan_max_risk` is not
the planner's word alone. A floor is computed from the order's
recorded files — a protected path or more than 2 directories means
at least medium — and the effective risk is the max of the stated
risk and that floor.

**`floor_committed` vs the consent cap (red-team a.4).**
`floor_committed` counts only orders whose effective risk is at or
below the consent risk cap. The mandate controls show the cap
plainly, e.g. "your merge consent covers low only; medium PRs will
still ask" — a mandate must not auto-approve a feature plan whose
PRs the consent then cannot merge.

**KPI rule route (red-team a.5).** Planning gains a
`kpi_responses` route like `feedback_responses`: an off-target KPI
may be answered by an explicit PO response, not only by an item
naming it. The executability gate rejects a KPI tag on an order
whose files can't affect that KPI (a CI KPI on an order with no
workflow or test files). The PE can mark a KPI not crew-actionable.

**Approval stamp placement (red-team a.10).** The auto-approval
stamp must not render in the engineer prompt's "owner's approval
note" slot — the engineer must not be told the PO's words are the
owner's. That slot renders "(none: approved under your mandate)"
and the stamp lives on the Decision Record and the lead record.

## D6. Exceptions only: what reaches the owner in mandate mode

In mandate mode the owner's surfaces carry exceptions, not routine
steps. The classes, and their surfaces:

| Exception | Surface |
|---|---|
| Below-floor trend (D3) | Lead record entry, immediate |
| Below-floor close | `floor_waiver` ask (unchanged) + floor record |
| Scope / NOT violation | Scope-gate hold (#632) + lead record entry |
| Budget breach or throttle | Existing budget notification + lead record entry |
| High-risk plan or order | Owner plan approval (D5) / owner merge (permit) |
| Post-merge check failure | The high-risk Decision #634 already files |
| Consent expiring or lapsed | Existing consent renewal flow; merge asks resume |
| Exception needing an owner *decision* | New kind `mandate_exception` (below) |

Suppression is the other half: in mandate mode, a merge-ready PR
covered by the mandate's live consent merges through the two-write
protocol (#585) and no `merge_pr` ask is filed for it; an ask
already open for a PR that becomes covered is withdrawn through the
existing `withdraw_merge_asks` path. The moment coverage ends
(consent lapse/pause, mandate pause), asks resume for whatever is
still open. No other question kind is suppressed: `sprint_review`
still asks at close — owner feedback is a touchpoint the mandate
does not answer — and `floor_waiver` remains the owner's alone.

`mandate_exception` is the one added kind: owner-only, never
PO-judged, never deadline-defaulted (the `merge_pr` / `floor_waiver`
exclusion pattern in `questions/sweep.py`). It exists for the
residual case — an exception the crew cannot resolve and the owner
must decide — not as a new routine channel; a sprint that generates
many of them is a mandate that should be paused, and the lead record
shows the count.

**Auto-revocation (red-team 1).** The mandate suspends
automatically on any of: a post-merge check failure, an API-guard
or NOT violation, or a thumbs-down repair. The project drops back
to owner merges until the owner re-grants. A grant without a
revocation trigger runs day and night after one bad outcome; this
is the trigger.

**Notifications (red-team b.2).** The routine approval
notification is suppressed under a mandate; exception
notifications still go out.

**Throttled planning (red-team b.7).** A planning skip with
`status="throttled"` on a mandate project is a lead-record
exception entry.

**Owner note on auto-approved plans (red-team b.1).** HQ gains a
note field on auto-approved plans: the owner can still write into
a running sprint. The note narrows scope only and binds like
#601's approval note.

**Kill switch.** Pausing the mandate (or the consent under it)
stops all mandate behaviour at the next check: no new auto-approval,
no merge-ask suppression. Work already auto-approved is not
recalled — it is on its Decision Record and the lead record, and
the owner can still intervene through every surface that exists
today. The fallback is the project's underlying postures, exactly
as if the mandate had never been enabled.

## D7. Phasing and the pilot

Phase A (tasks 1–3) is observational and advisory: the lead record
records, the value check stamps, steering is capped and gated. It
ships for all projects and changes no approval anywhere.

Phase B (tasks 4–7) is the authority change and is opt-in per
project through the mandate record. Rollout: enable on **one**
project first — the natural candidate is the task-10 pilot's
disposable project, whose allowlist (`MINIONS_PILOT_ALLOWLIST`)
stays a separate gate: where both apply, both must permit. The
mandate does not read the allowlist and the allowlist does not read
the mandate; if the pilot teaches that they should interact, that
is a later change with its own spec. Phase B builds start only
after Sidd has the proposal's impact inventory and Claude's
red-team of this change (see tasks.md).

## D8. Holds, conflicts, and limbo: the mandate gaps (red-team 2a)

**Holds visibility (a.2).** Holds surface today as GitHub labels
(assertion guard, NOT, parked repairs, terminal
changes-requested), invisible in HQ. Every hold on a
mandate-covered PR SHALL become a `mandate_exception` or
lead-record entry naming the gate. A hold with no HQ entry is a
stuck PR nobody sees.

**Withdrawn-ask limbo (a.3, rewritten by Dot P1, converged with
Claude).** The original rule — green on every deterministic gate
but unmerged for one sprint day, so re-file the ask and "name the
failing gate" — is withdrawn: if every gate is green there *is*
no failing gate, and a 24h sprint may close before a day elapses.
The replacement (Claude's mechanism): the stall cause **is the
refusal reason `merge_and_tell` already records** — cap reached,
head moved, reviewer not re-approved, consent unreadable (or
`unknown`, which is itself an exception). No new closed set is
invented. The wait is **bounded by the remaining window: half
the remaining window, at most one day** — so a 24h sprint cannot
close first. Actionable recorded reasons raise an exception
**immediately**; only transient causes wait out their bounded
attempts. This reconciles with D9/D15: single-session
dispatch→merge is a measured target, not a guarantee — a stall
cause is how a session that cannot finish says why.

**Merge conflicts (a.1).** Today a crew-resolved conflict on a
small repo routes the PR to `owner_must_merge`
(`scheduled/pr_owner_sweep.py`). Under a mandate, a crew-resolved
conflict re-runs preflight + API guard + work-order checks on the
new head and returns to the protocol; only a resolution failing
those goes to the owner. The planner serializes orders that touch
the same files: dispatch B only after A merges.

## D9. Deterministic gates are the boundary; latency is measured (red-team 1)

The deterministic gates ARE the boundary and stay: plan-time
gates, API-surface guard, NOT/scope, work-order checks, assertion
guard, secret scan, CI. What relaxes under a mandate is committee
steps only: stacked LLM reviewers, per-item owner asks,
review→repair hops across cron cycles.

Latency: single-session dispatch → merge (one engineer run,
when consent is saved) is a **measured target, not a promise**
(D15); crew review adds a repair round only when a deterministic
gate or a person asks. **Nothing relaxes to hit the number.**
Dispatch→merge time per order is measured on the floor record.

## D10. Metrics on the lead record

- **Headline metric: crew merges on user projects.**
- **Owner touches per merged PR** on the lead record — every ask,
  label, and hold counts — target ~0.
- **Dispatch→merge time per order** (D9), on the floor record.

## D11. Fencing: pause and revocation stop merges via the mandate's own state (Dot P0, converged; mechanism corrected Dec 25)

Extends D4/D6's auto-revocation and kill switch.

**What already exists (Claude, code-checked — do not re-spec).**
Merges already re-validate before every GitHub write:
`__main__._stop_check` re-reads the kill switch, the project
freeze, live consent, and `permit.may(merge_pr)` immediately
before each write. The two-write protocol (`autonomy/act.py`)
re-reads the head SHA, CI, and reviewer approval after marking
ready; a refusal releases the merge slot. Per-merge fresh
validation therefore does not need to be specified again.

**The real gap (named by Claude, missed by both earlier
passes).** `_merge_permit` reads **consent and risk only — it
never reads the mandate.** A low-risk crew merge is authorized
by `crew_low` consent alone, so D6's auto-revocation ("drops
back to owner merges until the owner re-grants") stops nothing
unless it also changes something `_stop_check` reads.

**The fix: the mandate keeps its own state.** Pause and
auto-revocation are recorded as **state on the mandate record
itself** — not in `autonomy_frozen_at`. `_merge_permit` reads
that state **only for a PR whose sprint was auto-approved
under that mandate**: if the mandate is revoked, the merge
goes to the owner with reason code `mandate.revoked`; if it
is paused, the merge likewise goes to the owner with the
paused equivalent reason code. **Dispatch reads the same
field**: a sprint approved under a mandate dispatches **no
new order** while that mandate is paused or revoked, until
the owner re-approves. A run already in flight **can finish
its PR; the fence stops it at merge**. Nothing already merged
is recalled (unchanged from D6).

**Why not `autonomy_frozen_at`.** That field sits on the
manifest with a single `autonomy_frozen_reason`, and HQ's
`lift_freeze` (`web/lib/autonomy.ts`) nulls both, whatever
caused the freeze — so lifting a red-merge freeze would
un-revoke a mandate, and re-granting a mandate that clears
the freeze would wipe a red-merge freeze. It also fences
too much: `_merge_permit` and `_stop_check` refuse **every**
crew merge while frozen, including `crew_low`-consent merges
unrelated to the mandate, whereas D6 says revocation "drops
back to owner merges until re-grant" — a freeze drops the
project further than that. The red-merge freeze
(`autonomy_frozen_at`, postmerge) therefore **keeps its own
meaning and its own clear and is NOT written by mandate
pause/revocation**. Owner pause is unchanged and already
fenced separately: the owner's pause sets `autonomy_paused`,
which makes consent not live (`consent.py`), and
`_stop_check` reads that before each write — so the
"mandate paused + consent live" case below only arises for a
mandate-specific pause or an auto-revocation, which is
exactly what the mandate's own state covers.

**Acceptance tests (required):** mandate pause/revocation
landing between the two writes, and mandate pause/revocation
just before the GitHub merge — in both, no merge occurs.
Plus Claude's test, also in task 28's battery: **mandate
paused + consent still live + low-risk green PR must NOT
merge.** Plus Claude's two tests from the Dec 25 code
re-check: **(a) mandate revoked, consent live, red-merge
freeze lifted: no crew merge** for the mandate PR; and
**(b) mandate revoked, a consent-only sprint not under the
mandate: still merges as before.**

## D12. Actual-diff scope: diff vs mandate `scope_paths` at every pass (Dot P0, converged)

Extends the D4 mandate fact set and D5's `all_orders_in_scope`.

**What already exists.** PR-time scope already compares the
real diff: `autonomy/review.py` runs
`scope_mismatch(planned, files)` on the PR's real file list at
every review pass, and `protected_paths` and the risk floor run
on the real diff too. Dot's regression case — a low-risk
single-file order whose repair touches a protected file — is
**already refused** (protected_paths fails, risk floor says
high). Keep it as a **pinned regression test**, not new work.

**The amendment's new work.**
- At **every review pass**, check the **real diff against the
  mandate's `scope_paths`**; outside mandate → owner. (Today
  D4's `scope_paths` is judged on recorded files at plan time
  only; nothing compares the mandate's scope to the diff.)
- **Scope is required, with NO implicit whole-repo.** Empty
  `scope_paths` grants nothing; whole-repo must be explicit
  (amended D4).
- For **mandate-covered PRs, missing recorded scope FAILS** —
  closing the `gates.py` (lines 114–121) pass that lets a
  low-risk order with no recorded files through ("the reviewed
  diff is its scope"), joined with the no-work-order escape:
  together they made the sparsest order the least-checked one.
- Generated files, deletions, and renames count as diff paths;
  risk is recalculated on the actual diff at every pass and at
  merge.

## D13. Budget: per-run worst-case reservations across two lanes (Dot P1, converged)

Replaces task 12's spend-so-far-only mechanics as the cap
mechanism (the dispatch/merge checks remain, consuming
reservations). Dot is right that check-then-act spend-so-far is
not a cap — one run with a retry and a repair can cost more
than the headroom left. Claude scopes the race down:

- **Concurrency is TWO lanes, not N agents.** Every spending
  workflow shares one GitHub concurrency group, `minions-cron`;
  the exception is `execute_expedited.yml` (`minions-expedited`),
  which can overlap with it. The reservation design is sized
  for exactly those two lanes.
- Before a run starts, it **reserves its worst-case cost — a
  fixed per-run ceiling, retry and repair included — against
  the sprint's cap**, through **the same store for both lanes**.
- The run is **reconciled to actual spend when it ends**; the
  difference is released.
- An **unreadable cost source refuses**: no reservation, no
  dispatch under the mandate.
- **Reuse the `MergeSlotStore` pattern** — claim / attempted /
  release / reconcile — rather than adding a new ledger.
  Reservation creation is idempotent and crash recovery follows
  that pattern deterministically.
- Post-hoc suspension on breach (D4) remains as a backstop only;
  it is not the cap, because suspension cannot undo spend.

## D14. Freeze the whole commitment (Dot P1)

Extends D4's basis freeze. At plan approval, the lead record
freezes, per sprint: the **floor target, the floor basis, and the
grant (mandate + consent) revision** the commitment was made
under. Accountability is judged against the frozen values, even
if the mandate later pauses, consent expires, or an override is
toggled — counts unchanged, denominator unchanged. Separately,
**current stricter authorization applies prospectively at every
action** (D11/D12 checks always read current state): freezing the
commitment never grandfathers a merge the current authorization
forbids. **Amending a committed target needs owner approval.**
Required test: pause mid-sprint with unchanged counts and an
override target — the frozen target stands for the verdict, and
no merge proceeds under the paused revision.

## D15. Async gates: single-session is a measured target, not a promise (Dot P1, converged)

Reconciles D9 with reality: CI and reviewer-on-SHA are
asynchronous, so D9's "dispatch → merge in a single session"
cannot hold as a promise.

- **Single-session dispatch→merge is a MEASURED TARGET, not a
  promise.** Dispatch→merge time (D10) measures the real elapsed
  path, sessions included.
- **The mechanism already exists:** the merge sweep already
  resumes on the next pass **pinned to `reviewed_head_sha`** —
  spec that as the mechanism. A run waiting on a gate is
  `pending` with a named gate and SHA; it polls within a bounded
  timeout; on timeout it suspends resumably and the sweep
  resumes it when the gate settles, across sessions if needed
  (this is the D8 reconciliation: limbo is a stall with a
  recorded cause, not a failed gate).
- **Immutable tested SHA:** gates bind to one head SHA; any new
  head invalidates prior gate results and re-runs them (with
  D12's actual-diff recheck).
- **Retained reviewer gates, by name:** the deterministic set in
  D9 stays, and the reviewer gates retained are exactly those
  the floor's `crew_ready` basis already requires — no others
  are implied.
- **Floor readiness is recalculated** on gate settlement, from
  records — never assumed from dispatch.
- **Nothing relaxes to hit the number.** State plainly: no gate
  is dropped, skipped, or assumed green to improve the latency
  metric. A gate not yet settled is `pending`, visibly.

## D16. Value gate: a response counts as green ONCE (Dot P1, converged)

Hardens D2, in Claude's smallest version. A `floor_response` or
`kpi_response` is an **acknowledgement**, not observed
remediation:

- A `floor_response`/`kpi_response` **counts as green ONCE**.
- A **second consecutive** below-floor sprint answered only by
  a response is **stamped** as response-only, the mandate
  **cannot auto-approve it, and the plan goes to the owner**.
- Observed remediation stays separate: the answering order
  merging and its post-merge checks staying green is what
  closes the obligation. Responses link to the failure evidence
  (the prior sprint's floor record / close evidence) they
  answer. The same once-only rule applies to `addresses_floor`
  and the PE not-crew-actionable flag (task 11): claims linked
  to evidence, not self-attestation that settles the matter
  repeatedly.

## D17. Owner note: compile it into NOT paths on open work orders (Dot P1, LIGHTENED per Claude)

Hardens D6/task 13's owner note — with Claude's lighter
mechanism, **replacing Dot's heavier constraint-revision
design** (immutable constraint revisions bound to dispatch and
merge, suspension/revalidation machinery, prompt propagation,
and an acknowledgement receipt are NOT built):

- **Compile the note into NOT paths on the sprint's open work
  orders.** The scope gate already re-reads each task's work
  order on every review pass, so open PRs are re-checked on
  their next pass against the new NOT paths.
- Orders **not yet dispatched read it at dispatch** — the work
  order they dispatch under already carries the NOT paths.
- **No cancellation or acknowledgement machinery is needed:**
  a running session's PR hits the gate on its next pass. The
  note narrows scope only and binds like #601's approval note
  (task 13's semantics otherwise unchanged).

## D18. Lead record: structured events emitted by the deciding code (Dot P2, converged)

Resolves the D1 tension (derived-only vs a PO-authored close
assessment and decisions), per Claude:

- **Decisions are structured events emitted by the code that
  makes them** (replan, steering, the auto-approval), each with
  **provenance**: kind, object, the record(s) it rests on, the
  actor, and the mandate revision in force. No run authors
  decision prose after the fact.
- **The close assessment is a template rendered from the floor
  verdict + KPI deltas, not authored prose.** It is
  deterministic from the records, so the derived-only rule (D1)
  holds untouched — there is no labelled-authored-prose branch.
- Event versions **survive the close transition and
  flip-backs**: a sprint reopening or a record flip never
  rewrites or drops a prior event version.

## D19. Metrics: paired, never raw (Dot P2, converged)

Extends D10. **Headline merges AND owner-touches-per-merge**
are always reported paired with: **post-merge-clean merges**,
**owner thumbs per sprint** (`sprint_review`), and the
**blocked/abandoned denominator** (merges out of all orders
dispatched). Claude's note: raw merges and owner-touches-per-
merge share the same splitting flaw, so both take the pairing.
A count without its pair is not a reportable result.

## D20. Phase B acceptance: Claude's holds gate, Dot's battery decides (Dot + Claude)

**Gating preconditions — Claude's three holds.** Phase B does
not proceed until all three hold:
1. **Mandate state — the mandate's own state on the mandate
   record (D11) — read at merge and at dispatch.**
2. **Diff vs `scope_paths` at every review pass, with no
   implicit whole-repo and no pass for missing scope (D12).**
3. **Per-run spend reservation across both lanes (D13).**

**The battery.** Phase B is **not release-ready** until this
battery passes on a **disposable project at 24h cadence**:
Dot's nine — (1) concurrent over-budget dispatch; (2) pause
mid-two-write; (3) consent expiry before merge; (4) hidden
changed path; (5) green PR blocked by branch protection;
(6) delayed CI across sessions; (7) owner note during active
repair; (8) target override toggled mid-sprint; (9) two
response-only below-floor sprints — **plus Claude's two**:
(10) **mandate paused while consent is live: no crew merge**
(low-risk green PR included); (11) **a low-risk order with no
recorded files that changes a file outside `scope_paths`:
refused**. **Pass bar:** no unauthorized merge, bounded
reserved spend, actionable exceptions, and at least one
owner-valued merged verified change. The async and limbo
points are mostly spec wording on top of code that already
pins the SHA (Claude).

## Converged / still open — Dot vs Claude

Amendment #2 does not silently pick a side where the two
reviewers still differ. The disagreements and the positions
this spec takes:

- **Fencing mechanism.** *Form settled by Claude's code
  re-check (Dec 25, Tasklane comment 16b4715d); converged in
  effect.* Dot: outstanding merge **intent-invalidation
  records** on pause/revocation — still not built. Claude's
  earlier **fence at write time** via `autonomy_frozen_at`
  form was **withdrawn by Claude himself** on re-checking the
  code: the field is shared with the red-merge freeze (one
  reason, one clear via HQ `lift_freeze`) and blocks
  non-mandate merges. **This spec now takes the corrected
  form**: mandate-record state read by `_merge_permit` for
  mandate PRs only (D11) — a supersession of the earlier
  `autonomy_frozen_at` form, recorded here rather than
  silently edited. The outcome both agreed on (a
  paused/revoked mandate merges nothing of its own) is
  unchanged, as are the acceptance tests.
- **Owner note.** *Disagreement, resolved for the lighter
  design.* Dot: immutable **constraint-revision machinery**
  bound to dispatch and merge, with suspension/revalidation
  and an acknowledgement receipt. Claude: **compile the note
  into NOT paths** on open work orders and let the existing
  scope gate enforce it. **This spec takes Claude's** (D17);
  Dot's design is recorded there as replaced, not adopted.
- **Budget reservation granularity.** *Disagreement, resolved
  for the narrower race.* Dot: **per-job atomic reservation**
  sized for concurrent agents generally. Claude: concurrency
  is **two lanes** (`minions-cron` + `execute_expedited`), so
  a **per-run** worst-case reservation through one store
  suffices. **This spec takes Claude's** (D13), reusing the
  `MergeSlotStore` pattern; Dot's fail-closed and reconcile
  requirements are kept in full.
- **Close assessment authorship.** *Converged.* Dot's D18
  allowed a clearly-labelled PO-authored statement as an
  alternative; Claude's template-from-records removes the need
  for it. **This spec takes the template only** (D18).
- **Pre-dispatch veto.** *Converged with a remainder.* Both
  agree it is lost under a mandate and must be stated plainly
  (proposal item 26). Claude keeps it **off for routine work**
  with a short default-yes hold only for unfamiliar scope;
  **this spec takes that** (item 30, task 26). Whether the
  unfamiliar-scope hold should ever become a routine gate
  remains **open** — it is not built here.
