# Crew ships end to end (RCA #4)

## Why

The crew ships nothing. RCA #4 (Dec 21, 2026) traced one unit of work through planning →
approval → dispatch → execution → PR → review → merge on both fleets and found the pipeline's
middle works — hello-minions merged two crew PRs through it — but the design is a supervised
pipeline whose every supervision point defaults to "wait for a human," and at four points it
produces zero output even when every component works as specified:

1. **The merge end defaults to shadow.** Crew PRs open as drafts (`crews/engineer.py`), and
   the eleven autonomy merge gates default to shadow: `MINIONS_AUTONOMY` unset computes
   "would_merge" and never merges (`autonomy/gates.py`). Nothing the crew produces can merge
   itself; a human must merge every PR, forever.
2. **One engineer run per decision, ever.** `execute_approved` treats an existing engineer
   run as terminal, so a changes-requested review never re-dispatches. ts-tally PR #3 got
   changes requested on Dec 16 and no fix run appeared in four days.
3. **The repair loop's retry contract makes escalation unreachable for permanent refusals.**
   `followup_attempts` increments only when the engineer does *not* skip
   (`scheduled/pr_owner_sweep.py`), so a permanent skip — the grounding refusal on
   personas #120/#121 — never reaches the cap and never fires the escalation that exists
   for exactly this case.
4. **Founder budgets are below one work cycle.** Weekly planning throttles a project at 80%
   of caps of $0.50–$1.00/week (`minions-org/projects/*.yaml`), so planning starves before
   work starts.

Two more findings ride along: skips are silent (a sweep reports "skipped 3" and nowhere says
why — BP-3), and the Dec 20 source-of-truth flip fenced the org fleet to enqueue-only, so
founder execution must now provably flow through the minions fleet's tenant sweep over the
backfilled `tenant_projects` rows (BP-9, unverified).

The verdict: this is a **posture change, not a rebuild**. Every mechanism needed already
exists — the gates compute real verdicts in shadow, the consent the worker reads already
lives in the saved project settings, the owner sweep already repairs PRs in place, the
escalation path already exists, and `post_deploy_verify` already implements a
merged → deployed → verified step. This change flips the posture and closes the contract
gaps — but, per the owner review below, flipping the posture is not a config change: the
consent source, the two-write merge, repair authorization, and the deployment proof each
need an explicit contract before any live merge is enabled.

## Owner review revision (Dec 21, 2026)

The owner's review of this spec (PR #566) accepted the direction and named four blockers
plus two should-fixes. This revision resolves them in the spec; the task order is
resequenced around them:

- **B1 — consent.** The consent authority is the *saved project settings* the worker
  actually reads (`settings_consent`, consumed at `src/minions/__main__.py:2944-2951`), not
  a consent record stamped on the manifest. The same consent function also drives conflict
  handling (`__main__.py:3124-3131`), so its semantics are specified for both consumers.
  The pilot is one disposable project with an explicit owner opt-in; unreadable or revoked
  consent fails closed; pause and kill must be proven against every merge path (D1).
- **B2 — ready and merge are two GitHub writes.** The reviewed-SHA pin on the merge call
  (`autonomy/act.py:89-97`) stays, required CI and approval are rechecked after the
  ready write, the daily cap becomes a reserved slot instead of an after-the-fact count,
  and the failure modes — crash between the writes, lost merge response, two workers racing
  for the last slot — are specified with tests (D2).
- **B3 — repair authorization.** The owner sweep already repairs in place
  (`scheduled/pr_owner_sweep.py:351-363`); the fix decision and the sweep share one
  repair lease per PR (revised from a per-head claim in the Dot re-review — see below).
  A changes-requested review is not blanket approval: material scope or risk changes
  re-approve, and a new head gets fresh review and fresh checks (D3).
- **B4 — deployment receipt.** Acceptance requires a receipt tying the PR's merge commit
  to the deployed build. `post_deploy_verify`'s latest-head read plus URL-probe fallback can
  report health for the wrong release and is explicitly insufficient; an owner handoff is
  a recovery test, not a pass (D8).
- **Should-fixes.** Skips count by stable reason code, escalations dedupe, elapsed retries
  are capped even when reasons alternate, and pre-run skips are recorded on the job or task
  (D4–D5). The founder budget floor must be justified by measuring a full cycle including
  repair, and the YAML → backfill → worker load path must be verified, not assumed
  (D6; the founder execution proof itself is D7).

Sequencing follows the review: skip visibility and bounded retries land first; live merge
stays **off** until B1–B4 are resolved in their tasks; the pilot then enables exactly one
disposable project. The paid-beta bar stays separate from this change's acceptance: a fresh
tenant shipping useful work and starting Sprint 2 while Sprint 1 still needs the owner is a
beta milestone, neither required nor blocked by this change.

## Follow-up revisions (Dec 21, 2026 — Dot re-review + autopilot review of `119bebc`)

Two further reviews of the revised spec landed the same day; this revision folds in both.
All are tightenings of the contracts above, verified against main @ `7bfc70b` where they
cite code:

- **Pilot allowlist + per-write rechecks (Dot).** The pilot requires an explicit
  one-project allowlist *in addition to* saved consent, and pause/freeze/kill are
  rechecked before **each** GitHub write, not only at run start. The merge-path census
  must be proven in isolation before the pilot enables (D1).
- **Reservation expiry (Dot).** The D2 slot TTL releases only an *untouched* reservation;
  once a merge is attempted the slot stays charged until GitHub proves the outcome. The
  combined test — lost response + expiry + second contender — is required (D2).
- **Repair lease (Dot).** The per-head claim becomes **one active lease per PR**, bound
  to the triggering review and the reviewed head, revalidated (lease + current head)
  before pushing — a head change mid-repair no longer opens the door to a second repair
  (D3).
- **Live repair acceptance (Dot).** The acceptance repair runs on the disposable pilot
  through the real autonomous path (fresh review, CI, crew merge); shadow repairs and
  owner decisions are recovery evidence, not a pass. The receipt records the reviewed
  head separately from GitHub's merge commit and matches the **merge commit** (D8).
- **D4 single reading (Dot, adopted as the only text by the autopilot review).** A
  non-skip attempt closes the retry *episode*; the total and elapsed *clocks* persist
  across attempts and close only on resolution or an explicit reset. The ceilings get
  concrete config: `flow_control.skip_total_attempts_cap` (9) and
  `flow_control.skip_elapsed_cap_hours` (168) (D4).
- **Task 8 ↔ 9 dependency (Dot).** The budget measurement depends on the founder
  execution path task 9 proves; task 8 therefore carries a separately approved bounded
  measurement run, and its floor is provisional until task 9 lands (D6–D7).
- **Fix-loop cap (autopilot).** Each fix decision counts as a review round toward
  `MAX_REVIEW_ROUNDS_PER_PR` (2) / `max_retries_per_pr`; at the cap the PR escalates to
  the owner — a third changes-requested review escalates instead of dispatching (D3).
- **Founder derivation exception + consent interface (autopilot).** "Derived is never
  looser" does **not** hold for founder manifests: with `tenant_id is None` they derive
  active consent + `crew_low_medium` unconditionally (`settings/derive.py:62-75`), and
  `settings_consent` / `load_settings` cannot today distinguish saved / derived /
  unreadable (`derive.py:101-128`). The spec says so, and task 5 changes the interface
  (D1). The pilot gate also gains a pre-flip census of every project's *effective*
  posture, showing only the pilot would be live.
- **`permissions.merge` (autopilot).** Eligibility names the merge permission, not just
  consent: `may(settings, "merge_pr")` at `crew_low` / `crew_low_medium` for the PR's
  risk, recorded in task 10's opt-in record. Consent alone never merges (D1–D2).
- **Named census findings (autopilot).** The census decides two paths on paper: the
  review-loop merge (`scheduled/pr_review_loop.py:1146` — merges today under
  `allow_merge` + settings permit, with no `MINIONS_AUTONOMY` gate and no SHA pin) goes
  behind the kill switch + SHA pin or stops merging; the dossier merge
  (~`pr_review_loop.py:1372`, owner-approved) is gated by kill switch + freeze only,
  **not** crew consent (D1).

## What changes

- **Merge posture (R1).** For a project whose saved settings carry live consent, the
  autonomy gates run live: a crew PR whose gates all pass (review approved, CI green, risk
  at or below the project's threshold, no protected paths) is marked ready and merged by
  the crew through the two-write protocol (D2). Protected paths — auth, payments, CI, deps,
  infra, migrations, secrets — still park for a human; that guardrail does not relax. The
  pilot is one disposable tenant project with an explicit owner opt-in, a
  `permissions.merge` posture that permits the merge (`crew_low` / `crew_low_medium` via
  `may(..., "merge_pr")` — consent alone never merges), and the one entry on the pilot
  allowlist.
- **Re-dispatch (R2).** A changes-requested review on a crew PR files a fix decision
  against the PR's existing branch, under the one-lease rule shared with the owner sweep
  (D3). "Engineer run already exists" is no longer terminal for that case. One active
  repair lease per PR, capped by the existing review-round limits; the outcome posts back
  on the PR.
- **Repair-loop escalation (R3).** Skips count toward the retry budget by stable reason
  code — consecutive identical codes exactly as non-skip attempts do — escalations dedupe
  per episode, and an elapsed/total ceiling escalates even when reasons alternate. At the
  cap the loop escalates to the owner instead of retrying silently. Retry state persists
  across sweeps.
- **Skip visibility (R4).** Every skip — including dispatch-level skips that happen before
  a run record exists — is recorded with its reason code on the job or task, and HQ shows
  blocked tasks as blocked, with the reason — no silent "skipped" aggregates.
- **Founder budget floor (R5).** Founder caps rise to fund one full *measured* work cycle
  (planning + scrum + execution + one repair) under the 80% throttle — $3.00/week is the
  interim floor until the measurement lands — in the five `minions-org` project YAMLs,
  with the backfill re-run and worker load path verified. Lands as a separate org PR.
- **Founder execution proof (R6).** The change's validation plan proves the tenant sweep
  picks up an approved founder decision from the backfilled rows — or names the gap as a
  blocking task.
- **Acceptance (R7).** The change is done when the loop closes on the pilot with zero
  human merge clicks — including one full changes-requested cycle run live on the pilot
  itself — and the deployment step produces a receipt tying the PR's merge commit
  (recorded separately from the reviewed head) to the deployed build (D8). An owner
  handoff during the run is recorded as a recovery test, not a pass. Scenarios in the spec.

## Out of scope

- New features beyond this posture change. The HQ Truth Engine stays a later design;
  #553 (owner-instructions intake) stays post-beta.
- Live merge enablement beyond the single disposable pilot project. Widening the pilot is
  a follow-up decision after the acceptance run, not part of this change.
- The engineer-loop enforcement flip and the engineer context budget (RCA BP-4) — a
  separate change; review and CI gates in R1 are the autonomy gates' existing inputs.
- The founder approval backlog pass (BP-6) — Sidd's decision, taken in parallel; this
  change assumes founder decisions exist to execute, it does not approve them.
- The org PAT rotation (BP-8) — operations, tracked on minions-org #147.
- qxplore's stuck deploy (minions-org #40, BP-11) — project-local; quantumanic's
  `auto_merge` stays `false` until Sidd flips it.
- The paid-beta bar (a fresh tenant ships useful work and starts Sprint 2 even while
  Sprint 1 still needs the owner) — a separate beta milestone, tracked outside this
  change's acceptance.
