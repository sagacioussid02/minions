# Design: crew ships end to end

## Why a posture flip, not a rebuild

RCA #4 (Dec 21, 2026; `minions-crew-shipping-rca.md`, with the Dec 20 soul audit
`minions-soul-audit.md`) is the evidence base. Its verdict: the pipeline's middle works —
planning produces decisions, the engineer opens real PRs, the review loop computes real
verdicts, and hello-minions merged two crew PRs through exactly this path with a human
playing the merge role. The drought is at the supervision points, and every mechanism this
change needs already exists somewhere in the system:

| Needed | Already exists as |
|---|---|
| Merge verdicts | The eleven autonomy gates, computing "would_merge" in shadow (`src/minions/autonomy/gates.py`) |
| Owner consent | The saved project settings: `settings_consent(settings_store, tenant, project)`, read by the review-loop worker (`src/minions/settings/derive.py:119-128`, consumed at `src/minions/__main__.py:2944-2951`) |
| Protected-path guard | `protected_hits` / `risk_floor` / `scan_secrets` in `src/minions/autonomy/risk.py`; held PRs already get `minions:needs-approval` |
| In-place repair | The PR owner sweep already re-dispatches the engineer against the PR's existing branch (`src/minions/scheduled/pr_owner_sweep.py:351-363`) |
| Escalation at a retry cap | `pr_owner_sweep` cap → escalate path (`src/minions/scheduled/pr_owner_sweep.py:302-323`) |
| Lost-merge reconciliation | `adopted_merge`: a merge whose response was lost is adopted from GitHub's state (`src/minions/autonomy/act.py:100-110`) |
| Deployed-and-verified | `post_deploy_verify` (Sidd's Dec 20 requirement) |
| Founder registry rows | The Dec 20 backfill: 5 founder projects in `tenant_projects`, parity clean |

So the design rule for this change: **no new machinery where a posture flip or a one-rule
contract fix suffices.** The design moves are D1–D8. D1–D3 and D8 carry the owner review's
four blockers; D4–D7 are the supporting rules.

## D1. Consent is the saved project settings, and it fails closed (R1, blocker B1)

The review-loop worker does not read consent from the manifest. Its `_consent` callback is
`settings_consent(settings_store, tenant, by_name[project])`
(`src/minions/__main__.py:2944-2951`), which reads the project's **saved settings**
(`permissions.consent`), falling back to manifest-derived settings when no saved record
exists or the store cannot be read (`src/minions/settings/derive.py:101-128`). The derived
fallback is conservative by construction ("derived settings are never looser") — **with
one exception that matters: founder manifests.** A manifest with `tenant_id is None`
derives *active* consent and a `crew_low_medium` merge posture unconditionally
(`derive.py:62-75`), so for founder projects "derived" is not conservative at all. That is
exactly why the operative rules below require a *saved* record for live actions and why
the pilot allowlist (below) exists; the spec states this exception explicitly rather
than leaning on the "never looser" slogan. Two interface facts shape task 5:
`settings_consent` returns only a state string, and `load_settings` swallows store read
errors into the derived fallback (`derive.py:107-116`) — so today a caller cannot
distinguish *saved* from *derived* from *unreadable*. Task 5 changes that interface so
the three states are distinct return values, and fail-closed is a property of the code,
not of caller discipline. Derived consent, wherever it comes from, is not an owner's
explicit opt-in — so this change does **not** stamp a second consent record
on the manifest (the manifest's `autonomy_*` fields stay what they are: inputs to the
derived settings and the freeze record). The operative rules:

- **Live requires a saved record.** A project is live only when the fleet allows it
  (D1's posture rule below) *and* a readable saved settings record carries consent in the
  consented state — present, unexpired, not paused. Derived-only consent is enough for
  shadow verdicts, never for live actions.
- **Unreadable or revoked consent stops live actions.** If the settings store cannot be
  read, the record is missing, expired, paused, or withdrawn, the project is treated as
  not consented for every live action: no self-merge, no live conflict resolution, no
  repair push under this change. Fail closed, and record the consent state that was read
  (or the read failure) on the run record so the stop is auditable.
- **One consent, two consumers.** The same `_consent` function is passed to
  `handle_conflicts` (`src/minions/__main__.py:3124-3131`): pausing or revoking consent
  stops live conflict handling exactly as it stops live merging. Any change to consent
  semantics must be evaluated against both consumers; the settings surface remains the one
  place the owner grants, pauses, and revokes.
- **Posture stays per project, fleet env stays the kill switch.** `MINIONS_AUTONOMY`
  (`off` / shadow / `on`) is the master switch: `off` stops everything, everywhere,
  immediately. A project is live only when the fleet allows it *and* its saved-settings
  consent is live *and* it is not frozen (the freeze record the code reads is the
  manifest's `autonomy_frozen_at`, `__main__.py:3131`) *and* — during the pilot — it is
  the one entry on the pilot allowlist (below). Otherwise the project is shadow:
  verdicts computed and recorded, humans merge.
- **Pilot = one disposable project.** Enablement starts with exactly one disposable
  tenant project whose owner opt-in is an explicit saved-settings record created for the
  pilot. No other project goes live in this change.
- **Pilot allowlist.** Consent alone never makes a project live in this change: the
  pilot runs under an explicit allowlist naming exactly one project, in addition to
  that project's saved-settings consent. The allowlist has a concrete home:
  **`MINIONS_PILOT_ALLOWLIST`**, a repo Variable on `sagacioussid02/minions` wired
  into the tenant workflows' env in `.github/workflows/_cron-shared.yml` — the Dec 20
  pattern used for the identity/enforcement vars — and read by the worker from the
  process environment on the same channel as `MINIONS_AUTONOMY` (beside
  `autonomy_mode` in `autonomy/gates.py`). Its value is exactly one project name;
  unset, empty, or multi-entry reads as *no* project live (fail closed). The pre-flip
  posture census reads the same variable, and naming it here is what keeps task 10
  config-only. A consented project that is not on the allowlist stays shadow.
  Widening the allowlist is a follow-up decision, not a config tweak inside this
  change.
- **Stop states are rechecked before each GitHub write.** Pause, freeze, revocation,
  and `MINIONS_AUTONOMY` are re-read immediately before every live GitHub write (each
  step of the D2 protocol, each repair push under D3) — not only when a run starts. A
  stop state landing mid-run aborts the next write, with the reason recorded.
- **Pause and kill are proven per merge path, not asserted.** The implementation task
  includes a merge-path census: enumerate every code path that can merge a PR, and for
  each one a test or a recorded pilot observation showing that (a) paused/revoked consent
  and (b) `MINIONS_AUTONOMY=off` each stop it. The census and its stop-proofs are
  completed **in isolation** (tests and shadow observation, no live project) and recorded
  as a standalone deliverable *before* the pilot task enables anything; the pilot is
  gated on it. A path the census finds that cannot be stopped is a blocking defect for
  the pilot, not a footnote.
- **The census already has two named findings** (verified against main @ `7bfc70b`), and
  the spec decides both now rather than leaving them to discovery:
  - **The review-loop merge** (`src/minions/scheduled/pr_review_loop.py:1146`) merges
    *today* when its caller passes `allow_merge=True`: it is gated by the settings
    permit (`_merge_permit` → `may(settings, "merge_pr")`) but **not** by
    `MINIONS_AUTONOMY`, and it merges **without** the `sha=` pin. Decision: before the
    pilot, this path is put behind the fleet kill switch and the reviewed-SHA pin, and
    it re-reads consent/freeze like every other crew path — or it does not merge at all.
    A live path outside the kill switch is precisely what the census exists to catch;
    this one is caught on paper first.
  - **The dossier merge** (`pr_review_loop.py:1372`) is a different class: it executes
    an *owner-approved* ask (the owner was asked, named the PR/head/file, and approved),
    already pins `sha=head_sha`, and already honors the freeze. It is gated by the kill
    switch and the freeze — **not** by crew consent, which would be category error: the
    owner is the approver, not the crew. The census classifies every path it finds as
    *crew* (consent + kill + freeze) or *owner-approved* (kill + freeze), and each class
    gets its own stop-proof.
- **Pre-flip posture census.** Before the pilot enables, the census deliverable also
  lists **every project's effective posture** — saved or derived, per project, founder
  included — showing that exactly one project (the pilot) would be live under the new
  rules. Given the founder derivation exception above, this listing is evidence, not a
  formality: if any other project would read as live, the pilot does not enable until
  that is explained and closed.

Why per project and not a global flip: the blast radius of a bad self-merge is one
project's repo, the freeze record is already per project, and the beta's first users are
tenants — the tenant fleet proves the posture before any founder repo is exposed to it.

## D2. Ready → recheck → merge, with the daily slot reserved first (R1, blocker B2)

Marking a draft PR ready and merging it are **two separate GitHub writes**, and the
current code performs only the merge (`src/minions/autonomy/act.py:89-97`). In live mode
the merge action is a protocol, in this order:

1. **Reserve the daily slot.** The daily cap is a reservation, not a count. Today
   `_merges_today` counts past `autonomous_action` events with `outcome == "merge"`
   (`src/minions/__main__.py:3003-3013`) — an after-the-fact tally that two concurrent
   workers can both read as "one slot left." Before any write, the worker atomically
   claims one of the day's `autonomy_daily_cap` slots for (project, date). The claim is
   the reservation record; counting merges alone no longer decides anything.
2. **Mark ready.** The draft → ready transition is recorded on the run chain.
3. **Recheck.** Marking ready can trigger new required checks (workflows that run on
   ready-for-review, re-run suites), so after the ready write the worker re-reads the PR:
   required CI at the head SHA and the approval state must *still* pass, and the head SHA
   must still be the reviewed SHA. Anything changed → abort: no merge, reservation
   released, reason recorded, PR left for the owner.
4. **Merge, pinned.** The merge call keeps its existing protection: it pins the reviewed
   head SHA (`github.merge_pull_request(..., sha=sha)`, `act.py:93-97`), so a head that
   moved between review and merge refuses instead of merging unreviewed code. The attempt
   is **written ahead**: before the merge request is sent, the worker persists the
   attempt record (reservation, PR, reviewed SHA), so recovery can always distinguish
   an attempted merge from an unattempted one. A completed merge consumes the
   reservation; an abort or a refused merge releases it.

Reservation semantics: a reservation is held by one worker for one PR, is consumed by a
completed merge, and is released on abort/refusal. A bounded TTL releases a reservation
**only while it is untouched** — no merge yet attempted — so a crash before the merge
write cannot leak the day's slots. Once a merge has been attempted, the slot stays
charged until GitHub's state proves the outcome: merged → consumed; proven unmerged →
released. An attempted-but-unproven reservation never expires back into the pool, and no
second worker can take the slot while the outcome is unproven. Two workers competing for
the last slot: exactly one wins the reservation; the loser leaves its PR for the owner
with the cap named as the reason — it does not mark ready speculatively (unchanged from
the original design on that point).

Failure modes, each a required test in the implementation task:

- **Crash between the writes.** The worker dies after ready, before merge. On restart the
  state is recoverable from the records: PR ready + reservation held (or expired) + no
  merge. Recovery either resumes at the recheck step under a live reservation or releases
  the reservation and leaves the PR ready for the owner — it never double-merges and
  never wedges the PR.
- **Lost merge response.** The merge lands but the response is lost. The existing
  reconciliation (`adopted_merge`, `act.py:100-110`) already adopts GitHub's state for
  exactly this case; the protocol extends the same treatment across the pair: on recovery,
  GitHub's PR state is the truth — but it is read until it settles. The first read after
  the timeout can still show the PR **open** while the merge is landing, and an open PR
  immediately after a timeout is **not** proof the merge failed. Recovery keeps
  re-reading; the reservation stays charged the whole time, no contender can take the
  slot in between, and only a proven outcome settles the reservation — merged →
  consumed, proven unmerged → released. Once the outcome is proven, the run chain
  records the adopted outcome.
- **Two workers, one slot.** Covered above: one reservation wins; the other PR is left
  for the owner with the cap named.
- **Lost response + expiry + contender, together.** Worker A attempts the merge, the
  response is lost, the TTL passes, and worker B contends for the last slot. B does not
  get the slot: A's reservation stays charged until GitHub proves A's outcome, and only
  then is the slot consumed or freed for B. This combined case is a required test, not
  three separate ones.
- **Revocation between the writes.** Consent is revoked (or the kill switch set) after
  mark-ready, before merge: the pre-write recheck (D1) sees the stop state and the merge
  write never happens; the reservation is released and the PR left ready for the owner.

In shadow mode none of this runs: verdicts are recorded, PRs stay drafts, humans merge —
exactly as today.

## D3. One active repair lease per PR, bound to the review and the head (R2, blocker B3)

There are two repair dispatchers, and the design must reconcile them instead of adding a
third. The **owner sweep already repairs in place**: for a changes-requested PR it calls
the runner with `target_branch=record.branch_name`, `existing_pr_number=record.pr_number`,
`is_review_response=True` (`src/minions/scheduled/pr_owner_sweep.py:351-363`). The tenant
path has no equivalent — `execute_approved` terminals on the existing run — so R2 adds the
fix decision there (the founder `pr_followup` pattern of a distinct, auditable decision
record, targeted at the same PR's branch instead of a fresh PR, because the acceptance
cycle is *the same PR* reaching merge: the review conversation, the requested changes, and
the fix belong on one PR; ts-tally #3 is the live instance).

The contract that keeps the two dispatchers from colliding:

- **One lease per PR.** A repair lease is keyed (repo, PR number) — *not* per head. The
  fix decision and the owner sweep take the *same* lease; whoever holds it owns the PR's
  repair, and the other dispatcher stands down and records "repair already leased by
  <path>" instead of dispatching a second engineer onto the same branch. A per-head key
  is not enough: if the head changes while the old worker is still running, a per-head
  claim would let a second repair start on the new head — the lease is per PR precisely
  so that cannot happen. A head change therefore never frees the PR for a second repair
  while a lease is active.
- **Bound to the trigger.** The lease records the triggering review and the reviewed
  head SHA it was granted for. A further changes-requested review arriving while the
  lease is active starts no second repair; it waits for the active one. The lease is
  released when the repair completes, is abandoned at a D4 ceiling, or the PR merges or
  closes.
- **The lease expires; a dead holder locks nothing.** Like the D2 reservations, the
  lease carries a TTL that the holder heartbeats while it works. The release conditions
  above are the normal exits; if the holder dies mid-repair (heartbeat stale, TTL
  lapsed), the lease may be taken over — but only after the taker re-reads the PR's
  current head (the revalidate-before-push rule, applied to takeover) and binds the new
  lease to the head it actually read. The takeover is recorded on the PR. A lease with
  a live heartbeat is never taken over.
- **Revalidate before pushing.** Before each push, the lease holder revalidates both
  that it still holds the lease *and* that the PR's current head is still the head the
  repair is based on. If the head moved under it (someone else pushed), the repair stops
  and re-evaluates instead of pushing onto a stale base.
- **A review request is not blanket approval.** A changes-requested review authorizes
  repairing what the review asked for, at the reviewed scope and risk. If the fix would
  materially change scope (files or areas outside the reviewed change) or raise the PR's
  risk classification, the repair stops and parks the PR for re-approval
  (`minions:needs-approval`) instead of pushing on under the old review.
- **New head, fresh gates.** The original approval never carries to a new head: after a
  fix pushes, the PR needs a fresh review and fresh CI at the new head before any merge —
  the same reviewed-SHA discipline the merge pin (D2) enforces mechanically.
- **The fix loop is capped.** Re-dispatch fixes the dead end; it does not make the loop
  unbounded. Each fix decision counts as a review round on the PR record toward the
  existing caps — `MAX_REVIEW_ROUNDS_PER_PR` (2) and `max_retries_per_pr` (3).
  **Whichever cap is reached first ends the loop.** At the cap, no further fix decision
  is dispatched: the PR escalates to the owner with the round history instead of cycling
  again.

One active lease per PR also preserves the original loop guards: at most one fix run per
PR at a time, fix decisions are distinct auditable records (so the one-run-per-decision
rule does not terminal them), and outcomes post back on the PR.

## D4. Skips burn budget by reason code — deduped, and capped in elapsed time too (R3)

`pr_owner_sweep` increments `followup_attempts` only on non-skip outcomes — deliberately,
so a transient skip doesn't burn budget. The RCA shows the cost: a *permanent* skip
(grounding refusal, preflight apply failure, stale anchor) never advances the counter,
never reaches `max_retries_per_pr` (3), and the escalation written for that case never
fires. Counters observed repeating (#0/3, #1/3 across days) are this rule working as
written.

The revised contract (owner review, D4–D5):

- **Stable reason codes.** Skips are counted by their structured reason *code* (D5's
  enumerated set), never by prose. The record gains `last_skip_reason_code` and
  `consecutive_identical_skips` beside `followup_attempts`. A skip whose code equals the
  previous sweep's increments the consecutive counter; at `max_retries_per_pr` the sweep
  takes the *existing* escalation path and stops retrying that PR.
- **Escalations dedupe — one reading, stated once.** One escalation per (project, PR,
  reason-code) *episode*. A non-skip attempt **closes the episode**: a later stuck
  sequence is a new episode and can escalate again, and the owner gets one question per
  stuck PR per episode, not one per sweep. But closing the episode does **not** reset
  the clocks: the total-attempt and elapsed counters (below) run across attempts and
  episodes alike, and they reset only on **resolution** (the repair completes, or the PR
  merges or closes) or on an **explicit reset** by the owner. Episode and clocks are
  different things with different closing rules; any text elsewhere that merges them is
  superseded by this bullet.
- **Elapsed retries are capped even when reasons alternate.** Alternation must not be an
  escape hatch: beside the consecutive-identical counter, the record tracks total skip
  attempts and the first-skip timestamp for the PR. When either ceiling is reached —
  regardless of how the reasons alternated — the sweep escalates with the full reason
  history and stops. The ceilings are configuration, not constants: the manifest's
  `flow_control.skip_total_attempts_cap` (default **9**) and
  `flow_control.skip_elapsed_cap_hours` (default **168**, seven days), beside the
  existing consecutive cap `max_retries_per_pr` (3). A different reason, and any non-skip
  attempt, still reset only the *consecutive* counter (so transient variety doesn't fire
  the identical-skip escalation early) — never the total or elapsed clocks.
- Retry state lives on the engineer run record (where `followup_attempts` already
  persists), so it survives sweep restarts by construction.

## D5. Skip reasons are structured, recorded pre-run too, and HQ reads the same record (R4)

BP-3's defect is invisibility, not the skip itself: `execute_approved` exits with prose
("refined tasks already claimed or complete") and the sweep's summary aggregates to
"skipped 3". The change gives every skip exit a reason code + detail (blocking question
id, task state, existing run id) recorded where HQ can read it.

One extension from the review: some skips happen **before any run record exists** —
dispatch-level exits like "engineer run already exists" or "tasks already claimed" fire
before a run is created, so a record kept only on run outcomes leaves HQ with nothing real
to show for exactly the skips that dominate the tenant fleet today. Dispatch-level skips
are therefore recorded on the **job or task record** they skipped, with the same code +
detail. HQ's sprint surface renders a task in a blocked state as blocked with that reason,
whether the record came from a run outcome or a job/task record. One record per skip, read
by both the sweep and HQ: no second derivation of "why" (the RCA #3 rule — canonical
predicate, local scope — applied to ourselves).

## D6. The founder budget floor is measured, and the load path is verified (R5)

Planning throttles a founder project at 80% of its weekly cap. At $0.50–$1.00/week the
throttle binds before one planning + scrum + execution cycle completes — the project is
starved by arithmetic, not by judgement. But the review is right that the replacement
figure needs proof, not assertion: at $3.00/week the throttle leaves **$2.40** usable, and
whether that funds a cycle is an empirical question. So:

- **Measure a full cycle, including repair.** Before the floor is called sufficient, one
  real founder cycle — planning + scrum + one engineer execution + one repair cycle (the
  D3 path) — is costed from the run-level spend records (#564's spend detail makes this a
  query, not an estimate). The floor is then set from the measurement:
  `weekly cap ≥ measured cycle cost / 0.8`, rounded up. $3.00/week ($13.00/month) is the
  interim floor until the measurement lands; if the measured cycle costs more, the floor
  rises to fit — the number serves the cycle, not the other way round.
- **Verify the load path, don't assume it.** The tenant worker reads project configuration
  from the backfilled `tenant_projects` rows, not from the org YAMLs directly. Editing
  `minions-org/projects/*.yaml` therefore changes nothing the worker enforces until the
  founder backfill re-runs. The budget task includes the full chain as steps: YAML edit →
  backfill re-run → parity check clean → a worker-side read (or a planning run) showing
  the new cap in effect for each of the five projects. A step that cannot be evidenced
  leaves the task open.
- The other caps still bind above the floor: per-project sandbox limits, the daily merge
  reservation (D2), and the 80% throttle itself. Exact YAML edits, all in
  `minions-org/projects/`: `weekly_budget_usd: 3.00`, `monthly_budget_usd: 13.00` in
  `aaag.yaml`, `quantumanic.yaml`, `sidspace.yaml`, `sonicrochet.yaml`, `twin.yaml`
  (interim values, superseded by the measurement if it disagrees).

## D7. Founder posture waits for the execution proof (R6)

The Dec 20 flip set the org fleet to enqueue-only; its worker fences all claiming
(`scheduled/worker.py`), and the tenant sweep fences identically where execution is not
allowed (`scheduled/tenant_execute.py`). Founder execution must therefore come from the
minions fleet's tenant sweep, which enumerates projects from `tenant_projects`
(`list_tenant_projects`) — rows the backfill created on Dec 20. What is *not* yet proven
is the decision side: whether founder decisions are visible to the tenant decision store
the sweep executes from. The spec makes the proof a validation scenario and the gap, if
found, a blocking task — founder live posture (D1) is gated on it, the tenant pilot is
not.

## D8. Acceptance requires a deployment receipt for the PR's merge commit (R7, blocker B4)

`post_deploy_verify` today verifies *a* release, not necessarily *the* release this
change merged: it resolves "the most-recent merged-to-main commit sha" from the default
branch's current head (`src/minions/scheduled/post_deploy_verify.py:166-176`), reuses an
already-healthy record for that SHA (L188-195), and — outside the Vercel-token path —
falls back to probing the production URL (L205-241). Two merges in one window, or a head
that moved after the merge, and the verdict can attach to the wrong release.

The acceptance contract is therefore a **receipt**, not a health verdict:

- The receipt records: the PR, the **reviewed head SHA** and GitHub's resulting **merge
  commit SHA** as separate fields — for squash and rebase merges the merge commit is a
  new SHA that is not the reviewed head — the deployed build identifier for the merge
  commit (the deployment whose commit is that merge commit, e.g. the Vercel deployment
  id/commit ref), the verification result against that build, and timestamps.
- Verification resolves the deployment *for the merge commit*. The receipt matches the
  merge commit, never the reviewed head. URL probes may supplement the receipt (the build
  is up and answering) but never substitute for the SHA match; an "already verified
  healthy" record counts only when its SHA *is* the merge commit being verified.
- **An owner handoff is a recovery test, not a pass.** If a human merges, deploys, or
  verifies any step of the acceptance run by hand, that run is recorded as a recovery
  test — valuable evidence the recovery path works, explicitly not a pass for the
  autonomous loop. R7's acceptance requires the run with zero human merge clicks *and*
  the receipt.

## Sequencing and gates

- **Order:** skip visibility (D5) and bounded retries (D4) land first — they are useful
  under today's shadow posture and make every later step observable. The repair lease
  (D3), consent (D1), two-write merge (D2), and receipt (D8) contracts land next, still
  with live merge **off**. Only then does the pilot task enable live merge, on the one
  disposable project.
- **Founder order:** the budget task (D6) depends on the execution path the proof task
  (D7) verifies. Rather than renumbering, task 8 carries a **separately approved bounded
  measurement run**: the owner approves one founder cycle (named project, spend-capped)
  executed for measurement and costed from the spend records, and the floor it produces
  is *provisional* until task 9 proves the production path — if task 9 finds the path
  differs or is gapped, the measurement is re-run through the proven path before the
  floor is called final.
- **Live-merge gate:** no project goes live until the tasks implementing B1–B4 are merged
  and the pilot's opt-in record exists. `MINIONS_AUTONOMY` stays unset/off for live
  purposes until the pilot task.
- **Paid-beta bar stays separate.** A fresh tenant shipping useful work and starting
  Sprint 2 even while Sprint 1 still needs the owner is the paid-beta milestone. This
  change neither requires it for acceptance nor is blocked by it; conflating the two
  would let either one silently redefine the other.

## Risks and mitigations

- **A self-merge breaks something.** Mitigations already in the design: protected paths
  park unconditionally (auth, payments, CI, deps, infra, migrations, secrets); risk floor
  and secrets scan are gates, not advice; a *deferred* gate (data not yet existing) blocks
  a real merge even though it wouldn't block a shadow verdict (`autonomy/gates.py`
  header); the daily cap is now a reservation (D2), so concurrency can't overshoot it; a
  bad merge freezes the project's autonomy with only the owner able to lift it;
  `MINIONS_AUTONOMY=off` is a fleet-wide kill switch, proven per merge path (D1). Rollout
  order (one disposable pilot → tenant → founder per project) bounds the blast radius
  while the posture earns trust.
- **Consent is misread or goes stale.** Fail-closed semantics (D1): any doubt — unreadable
  store, missing record, expiry, pause, revocation — resolves to shadow, and the state
  that was read is recorded on the run record.
- **The two-write merge wedges a PR.** The protocol's recovery rules (D2) make every
  intermediate state resumable or owner-handed, with GitHub's PR state as the truth and
  the reservation expiring on a TTL.
- **Two repair dispatchers double-dispatch.** The one-lease rule (D3) makes the fix
  decision and the owner sweep mutually exclusive per PR — including across head
  changes — with the stand-down recorded rather than silent.
- **Runaway retries / fix loops.** One active repair lease per PR (D3); fix decisions are
  distinct auditable records, not silent re-runs; identical-skip escalation plus the
  elapsed/total ceilings (D4) convert an infinite silent retry into one owner question per
  episode; the open-PR cap in `execute_approved` still throttles new work while old PRs
  are unresolved.
- **Spend.** Live posture creates no new spend paths: planning and execution costs are
  unchanged, the merge itself is free, and `post_deploy_verify` already runs. The founder
  floor (D6) is the only new money: sized by measurement, capped, throttled, and visible
  in the run-level spend detail shipped Dec 20 (#564).

## Deliberately not in this change

- **Engineer context budget / verification flip (BP-4).** The 6-file × 3,000-char context
  cap and `MINIONS_ENGINEER_LOOP` staying in shadow are real quality limits — the
  wrong-export PR is their Exhibit A — but they are a quality change, not a posture
  change, and R1's gates consume review + CI as they are. Separate change.
- **Founder approvals (BP-6).** ~25 items wait on Sidd's bulk pass. This change executes
  approved decisions; it does not manufacture approvals.
- **The Truth Engine and #553** — later, per the proposal's out-of-scope list.
