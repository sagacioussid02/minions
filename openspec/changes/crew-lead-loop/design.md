# Design: crew lead loop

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
- **Close assessment**: at sprint close, the floor verdict, the KPI
  deltas from the close report, and the PO's one-line assessment of
  the sprint against its commitment. A below-floor close names the
  PO as the owner of the result — the record is the naming.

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
- `scope_paths`: path globs the mandate covers; empty means the
  whole repo. An order whose recorded files fall outside the scope
  is out of mandate, however the plan-time scope gate later judges
  its PR;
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

**Withdrawn-ask limbo (a.3).** A covered PR that is green on all
deterministic gates but unmerged after **one sprint day**
re-files its merge ask, and the lead record names the failing
gate. (Window chosen: one sprint day, not N sweeps — a day is the
unit the owner plans in, and sweeps vary in cadence.)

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

Latency: one engineer run carries an order dispatch → merge in a
single session when consent is saved; crew review adds a repair
round only when a deterministic gate or a person asks.
Dispatch→merge time per order is measured on the floor record.

## D10. Metrics on the lead record

- **Headline metric: crew merges on user projects.**
- **Owner touches per merged PR** on the lead record — every ask,
  label, and hold counts — target ~0.
- **Dispatch→merge time per order** (D9), on the floor record.
