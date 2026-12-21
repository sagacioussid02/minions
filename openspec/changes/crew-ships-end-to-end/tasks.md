# Tasks: crew ships end to end

Each task ships as one PR based on `main` and is independently reviewable. Order is the
implementation order (revised per the Dec 21 owner review of PR #566): **skip visibility
and bounded retries land first**; the live-merge tasks are gated behind the blocker
contracts (B1–B4); **live merge stays off** until task 10 enables exactly one disposable
pilot project.

The paid-beta bar is separate from this list: a fresh tenant shipping useful work and
starting Sprint 2 even while Sprint 1 still needs the owner is a beta milestone — no task
here requires it, and this change's acceptance (task 11) does not measure it.

- [ ] **0. Spec.** This change: proposal, design, spec, tasks (draft PR; Sidd merges).
  Revised after the owner's review (blockers B1–B4, should-fixes D4–D7, resequencing),
  again after Dot's re-review (allowlist, attempted-merge reservations, per-PR repair
  lease, merge-commit receipts, episode/clock split, task 8↔9 dependency), and again
  after the autopilot's review (fix-loop round cap, founder derivation exception +
  consent-interface fix, `permissions.merge`, named census findings, concrete D4
  ceilings), and again after the follow-up reviews of that revision (repair-lease
  TTL/heartbeat with crash takeover, first-cap-reached ends the fix loop, the
  allowlist named as `MINIONS_PILOT_ALLOWLIST`, task 4 as a task 10 prerequisite,
  D2 write-ahead with the settling-read lost-response test).
- [ ] **1. Structured skip reasons, including pre-run skips (R4, backend).** Every
  `execute_approved` and sweep skip exit records a stable reason code + detail (blocking
  question id, task state, existing run id). Skips that fire before a run record exists are
  recorded on the job or task record they skipped. No behavior change: the same decisions
  skip, now with named, readable reasons. Test: each exit path produces its reason on the
  right record; the sweep summary can no longer aggregate to a bare "skipped N".
- [ ] **2. Blocked renders as blocked (R4, HQ).** The sprint surface renders tasks in a
  blocked state as blocked with the reason from task 1's records (run outcome or job/task
  record). Web suite stays at its baseline (the 7 known failures only).
- [ ] **3. Bounded retries (R3).** `pr_owner_sweep`: persist `last_skip_reason_code`,
  `consecutive_identical_skips`, total skip attempts, and first-skip time on the engineer
  run record. Identical consecutive reason codes count toward `max_retries_per_pr`; at
  the cap, take the existing escalation path and stop retrying that PR. Escalations dedupe
  per (project, PR, reason code) episode; a non-skip attempt closes the episode but never
  the clocks — the total/elapsed ceilings are the manifest `flow_control` fields
  `skip_total_attempts_cap` (default 9) and `skip_elapsed_cap_hours` (default 168), and
  they reset only on resolution or an explicit owner reset. Tests: the grounding-refusal
  sequence escalates at the cap; alternating reasons escalate at the total/elapsed
  ceiling; a second identical episode does not double-escalate; a differing code or a
  non-skip attempt resets only the consecutive counter; an unsuccessful non-skip attempt
  leaves the total and elapsed clocks running.
- [ ] **4. Fix decision + one repair lease (R2, blocker B3).** Tenant path: a
  changes-requested review on a crew PR files a fix decision against the PR's existing
  branch (distinct decision record linked to the PR; outcome posted on the PR). Introduce
  the repair lease — one active lease per (repo, PR), bound to the triggering review and
  the reviewed head, carrying a TTL the holder heartbeats — and take it from both this
  path and `pr_owner_sweep`'s in-place
  repair: the second dispatcher stands down and records the lease holder, and a head
  change during an active lease starts no second repair. The lease holder revalidates
  the lease and the PR's current head before pushing; a head that moved under it stops
  the repair for re-evaluation. A lease whose holder is gone (heartbeat stale, TTL
  lapsed) may be taken over only after the taker re-reads the PR's current head and
  binds the new lease to the head it read, with the takeover recorded. Each fix decision
  counts as a review round toward
  `MAX_REVIEW_ROUNDS_PER_PR` (2) / `max_retries_per_pr` (3) — whichever cap is reached
  first ends the loop; at the cap the PR escalates to the owner. A repair that would
  materially change scope or raise risk parks the PR for
  re-approval instead of pushing; a pushed new head requires fresh review + CI before
  merge. Tests: the ts-tally #3 shape dispatches; sweep and fix decision racing the same
  PR produce exactly one repair; a head change mid-repair starts no second repair; a
  scope-exceeding fix parks; a second request during an active lease files nothing; a
  third changes-requested review escalates to the owner instead of dispatching; a lease
  holder crashing mid-repair loses the lease at TTL expiry, and the takeover re-reads
  the head before any second repair runs.
- [ ] **5. Consent from saved settings, fail closed (blocker B1).** First, the interface:
  `settings_consent` today returns only a state string and `load_settings` swallows store
  read errors into the derived fallback (`settings/derive.py:101-128`) — change the
  interface so callers can distinguish **saved / derived / unreadable** as distinct
  outcomes. Posture resolution then reads consent through it, never a manifest stamp:
  live requires a *saved* record, consented, unexpired, unpaused; derived-only,
  unreadable, missing, expired, paused, or revoked resolves to shadow for every live
  action, with the read state recorded on the run record. (Founder manifests derive
  active consent + `crew_low_medium` unconditionally, `derive.py:62-75` — derived is not
  conservative for them, which is why saved-only is the rule.) The same consent governs
  `handle_conflicts`. Deliverables include the merge-path census, completed in isolation
  before any enablement: every merge caller enumerated and classified *crew* (consent +
  kill + freeze) or *owner-approved* (kill + freeze), each proven stoppable by its class's
  switches — including the two named findings: the review-loop merge
  (`scheduled/pr_review_loop.py:1146`, today ungated by `MINIONS_AUTONOMY` and unpinned)
  is put behind the kill switch + SHA pin or stops merging, and the dossier merge
  (~`pr_review_loop.py:1372`) is classified owner-approved. The census also lists every
  project's effective posture (saved or derived), showing only the pilot would be live.
  Tests: unreadable store → no live action and reported as unreadable, not derived;
  revocation stops merge and conflict paths; kill switch stops every censused crew path.
  No live enablement in this task.
- [ ] **6. Two-write merge protocol + reserved daily slot (blocker B2).** In the merge
  action: reserve the day's slot (atomic claim per project/date, consumed by a merge,
  released on abort/refusal; TTL expiry releases only an *untouched* reservation — once
  a merge is attempted the slot stays charged until GitHub proves the outcome) → mark
  ready → recheck required CI + approval at the head SHA → merge pinned to the reviewed
  SHA (existing `act.py` pin kept; the merge attempt is persisted **before** the merge
  request is sent — write-ahead — and lost-response adoption is extended across the
  pair).
  Pause, freeze, and kill are re-read before each GitHub write. Eligibility includes the
  saved record's `permissions.merge` posture (`may(settings, "merge_pr")` at `crew_low` /
  `crew_low_medium` for the PR's risk). The after-the-fact `_merges_today` count no longer
  decides the cap. Failure-injection tests: crash between ready and merge; lost merge
  response — including the settling read: the first post-timeout GitHub read still shows
  the PR open and a later read shows it merged, the slot charged throughout and a
  contender unable to acquire it in between (an open read right after a timeout is not
  proof the merge failed); two workers racing the last slot; **lost response + TTL
  expiry + a second
  contender for the last slot, combined**; consent revoked between ready and merge; ready
  triggering a new required check that fails the recheck. Ships dark: posture still
  shadow/off everywhere.
- [ ] **7. Deployment receipt (blocker B4).** `post_deploy_verify` gains the receipt:
  for a given merge, record {PR, reviewed head SHA, merge commit SHA — separate fields —
  deployed build identifier whose commit is the merge commit, verification result,
  timestamps}. Verification resolves the deployment for the merge commit; the latest-head
  read and the URL-probe fallback no longer produce an acceptance-grade verdict on their
  own, and an already-healthy record counts only when its SHA is the merge commit.
  Close-out reporting classifies any run with a human merge / deploy / verify step as a
  recovery test. Tests: head moved after merge → no receipt; deployment of the exact
  merge commit healthy → receipt issued; deployment of the reviewed head only (squash
  case) → no receipt; probe-only health → no receipt.
- [ ] **8. Founder budget floor + load-path verification (R5, should-fix D6–D7).**
  Depends on the founder execution path task 9 proves; until then the measurement runs
  as a **separately approved bounded measurement run**: the owner approves one founder
  cycle on a named project, spend-capped at the interim floor's weekly amount, executed
  for measurement and costed from the run-level spend records — and the floor it produces
  is provisional until task 9 confirms the production path (re-measure through the proven
  path if it differs). Two parts. (a) Measurement: cost one full founder cycle including
  one repair from the run-level spend records; set the floor at `measured cycle cost /
  0.8` (the interim $3.00/week, $13.00/month stands only if it meets that bar). (b)
  Separate PR on
  `minions-org`: set `weekly_budget_usd` / `monthly_budget_usd` in `projects/aaag.yaml`,
  `projects/quantumanic.yaml`, `projects/sidspace.yaml`, `projects/sonicrochet.yaml`,
  `projects/twin.yaml` (no `auto_merge` changes); then re-run the founder backfill, show
  parity clean, and evidence a worker-side read of the new cap for each project. The task
  is not done on the YAML edit alone.
- [ ] **9. Founder execution proof (R6).** Run one approved founder decision through the
  tenant sweep and record the result (run record link in the close-out). If founder
  decisions are not visible to the tenant decision store, this task converts to the
  blocking gap task — named, scoped, and filed as an issue — and founder live posture
  waits on it. Tenant pilot does not wait on this task.
- [ ] **10. Pilot enablement — one disposable project (R1 rollout; gated).** Requires
  tasks 4, 5, 6, and 7 merged — including task 4's repair lease and its repair-race
  tests (task 11's live repair depends on them), task 5's merge-path census proven in
  isolation, and its pre-flip posture census showing only the pilot would be live.
  Config only:
  `MINIONS_AUTONOMY=on` on the tenant fleet's workflows; an explicit owner opt-in
  saved-settings record on ONE disposable tenant project (not hello-minions / ts-tally /
  go-tally) whose record also carries the merge permission — `permissions.merge` at
  `crew_low_medium` (`may(..., "merge_pr")`), since consent alone never merges; and the
  pilot allowlist set to exactly that project, in addition to its consent — the repo
  Variable `MINIONS_PILOT_ALLOWLIST` on `sagacioussid02/minions`, wired into the tenant
  workflows' env in `_cron-shared.yml` (design D1).
  No other project goes live. No code. (Sidd/autopilot lands the workflow env change —
  Muse's push path cannot write `.github/workflows/`.)
- [ ] **11. Acceptance run (R7).** On the pilot project: (a) one real unit of work travels
  approval → dispatch → PR → review → self-merge via the two-write protocol →
  deployment receipt issued for the PR's merge commit (recorded separately from the
  reviewed head) and healthy, zero human merge clicks; (b) one changes-requested cycle
  **on the pilot project itself** completes via task 4 through the real autonomous path:
  changes requested on a pilot crew PR → fix decision under the lease → push → fresh
  review → fresh CI → crew self-merge → receipt. A shadow repair, or an owner decision
  resolving a PR by hand, is recorded as recovery evidence and does not count toward (b)
  (ts-tally PR #3 may additionally be exercised in shadow as extra evidence). Any run
  where a human merged, deployed, or verified a step is recorded as a recovery test and
  does not count. Record both runs in the close-out; the change is not done until a fully
  autonomous (a) with receipt and a live (b) are recorded.
