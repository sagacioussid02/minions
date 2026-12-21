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
  Revised once after the owner's review (blockers B1–B4, should-fixes D4–D7, resequencing).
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
  `consecutive_identical_skips`, episode total attempts, and first-skip time on the
  engineer run record. Identical consecutive reason codes count toward
  `max_retries_per_pr`; at the cap, take the existing escalation path and stop retrying
  that PR. Escalations dedupe per (project, PR, reason code) episode; the episode's total
  or elapsed ceiling escalates with the reason history even when codes alternated.
  Tests: the grounding-refusal sequence escalates at the cap; alternating reasons escalate
  at the elapsed/total ceiling; a second identical episode does not double-escalate; a
  differing code or a non-skip attempt resets only the consecutive counter.
- [ ] **4. Fix decision + one repair claim (R2, blocker B3).** Tenant path: a
  changes-requested review on a crew PR files a fix decision against the PR's existing
  branch (distinct decision record linked to the PR; outcome posted on the PR). Introduce
  the repair claim keyed (repo, PR, reviewed head SHA) and take it from both this path and
  `pr_owner_sweep`'s in-place repair — the second dispatcher stands down and records the
  claim holder. A repair that would materially change scope or raise risk parks the PR for
  re-approval instead of pushing; a pushed new head releases the claim and requires fresh
  review + CI before merge. Tests: the ts-tally #3 shape dispatches; sweep and fix
  decision racing the same PR produce exactly one repair; a scope-exceeding fix parks;
  a second request during an active claim files nothing.
- [ ] **5. Consent from saved settings, fail closed (blocker B1).** Posture resolution
  reads consent via `settings_consent` (the saved project settings), never a manifest
  stamp: live requires a readable saved record, consented, unexpired, unpaused; unreadable
  / missing / expired / paused / revoked resolves to shadow for every live action, with the
  read state recorded on the run record. The same consent governs `handle_conflicts`.
  Deliverable includes the merge-path census: every merge caller enumerated, each proven
  stoppable by consent pause and by `MINIONS_AUTONOMY=off` (test or recorded observation).
  Tests: unreadable store → no live action; revocation stops merge and conflict paths;
  kill switch stops every censused path. No live enablement in this task.
- [ ] **6. Two-write merge protocol + reserved daily slot (blocker B2).** In the merge
  action: reserve the day's slot (atomic claim per project/date, consumed by a merge,
  released on abort/refusal, TTL expiry) → mark ready → recheck required CI + approval at
  the head SHA → merge pinned to the reviewed SHA (existing `act.py` pin kept; lost-response
  adoption extended across the pair). The after-the-fact `_merges_today` count no longer
  decides the cap. Failure-injection tests: crash between ready and merge; lost merge
  response; two workers racing the last slot; ready triggering a new required check that
  fails the recheck. Ships dark: posture still shadow/off everywhere.
- [ ] **7. Deployment receipt (blocker B4).** `post_deploy_verify` gains the receipt:
  for a given merge, record {PR, exact merge SHA, deployed build identifier whose commit
  is that SHA, verification result, timestamps}. Verification resolves the deployment for
  the merge SHA; the latest-head read and the URL-probe fallback no longer produce an
  acceptance-grade verdict on their own, and an already-healthy record counts only when
  its SHA is the merge SHA. Close-out reporting classifies any run with a human merge /
  deploy / verify step as a recovery test. Tests: head moved after merge → no receipt;
  deployment of the exact SHA healthy → receipt issued; probe-only health → no receipt.
- [ ] **8. Founder budget floor + load-path verification (R5, should-fix D6–D7).** Two
  parts. (a) Measurement: cost one full founder cycle including one repair from the
  run-level spend records; set the floor at `measured cycle cost / 0.8` (the interim
  $3.00/week, $13.00/month stands only if it meets that bar). (b) Separate PR on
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
  tasks 5, 6, and 7 merged. Config only: `MINIONS_AUTONOMY=on` on the tenant fleet's
  workflows; an explicit owner opt-in saved-settings record on ONE disposable tenant
  project (not hello-minions / ts-tally / go-tally). No other project goes live. No code.
  (Sidd/autopilot lands the workflow env change — Muse's push path cannot write
  `.github/workflows/`.)
- [ ] **11. Acceptance run (R7).** On the pilot project: (a) one real unit of work travels
  approval → dispatch → PR → review → self-merge via the two-write protocol →
  deployment receipt issued for the exact merge SHA and healthy, zero human merge clicks;
  (b) one changes-requested cycle (ts-tally PR #3, or a fresh equivalent if #3 was resolved
  by hand — if the equivalent runs on a non-pilot project it exercises the repair claim in
  shadow and is recorded as such) completes via task 4. Any run where a human merged,
  deployed, or verified a step is recorded as a recovery test and does not count. Record
  both runs in the close-out; the change is not done until a fully autonomous (a) with
  receipt is recorded.
