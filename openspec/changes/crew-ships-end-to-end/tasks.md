# Tasks: crew ships end to end

Each task ships as one PR based on `main` and is independently reviewable. Order matters
only where noted.

- [ ] **0. Spec.** This change: proposal, design, spec, tasks (draft PR; Sidd merges).
- [ ] **1. Structured skip reasons (R4, backend).** Every `execute_approved` skip exit
  records a reason code + detail (blocking question id, task state, existing run id) on
  the run outcome. No behavior change: the same decisions skip, now with named reasons.
  Test: each exit path produces its reason; the sweep summary can no longer aggregate to
  a bare "skipped N".
- [ ] **2. Blocked renders as blocked (R4, HQ).** The sprint surface renders tasks in a
  blocked state as blocked with the reason from task 1's record. Web suite stays at its
  baseline (the 7 known failures only).
- [ ] **3. Fix decision on changes-requested (R2).** Tenant path: a changes-requested
  review on a crew PR files a fix decision against the PR's existing branch (distinct
  decision record linked to the PR; one active fix run per PR; outcome posted on the PR).
  The original decision's existing run no longer terminals it. Tests: the ts-tally #3
  shape (changes-requested + run exists) dispatches; a second request during an active
  fix files nothing.
- [ ] **4. Identical-skip escalation (R3).** `pr_owner_sweep`: persist `last_skip_reason`
  + `consecutive_identical_skips` on the engineer run record; identical consecutive skips
  count toward `max_retries_per_pr`; at the cap, take the existing escalation path and
  stop retrying that PR. Tests: the grounding-refusal sequence escalates at the cap; a
  differing reason resets the counter; a non-skip attempt resets it.
- [ ] **5. Live merge posture for consented projects (R1).** Effective posture per
  project (fleet env as master switch × manifest consent); in live mode a gate-passing
  verdict marks the PR ready and merges it, recording both transitions; deferred gates
  block real merges; daily cap and freeze honored; posture + consent + freeze shown on
  the project settings surface. Tests: the spec's scenarios — all-gates-pass merges,
  protected path parks, above-threshold parks, no-consent stays shadow, cap names itself.
- [ ] **6. Tenant pilot enablement (R1 rollout).** Config only: `MINIONS_AUTONOMY=on` on
  the tenant fleet's workflows; consent records on hello-minions, ts-tally, go-tally.
  No code. (Sidd/autopilot lands the workflow env change — Muse's push path cannot
  write `.github/workflows/`.)
- [ ] **7. Founder budget floor (R5).** Separate PR on `minions-org`:
  `weekly_budget_usd: 3.00`, `monthly_budget_usd: 13.00` in `projects/aaag.yaml`,
  `projects/quantumanic.yaml`, `projects/sidspace.yaml`, `projects/sonicrochet.yaml`,
  `projects/twin.yaml`. No `auto_merge` changes.
- [ ] **8. Founder execution proof (R6).** Run one approved founder decision through the
  tenant sweep and record the result (run record link in the close-out). If founder
  decisions are not visible to the tenant decision store, this task converts to the
  blocking gap task — named, scoped, and filed as an issue — and founder live posture
  waits on it. Tenant pilot does not wait on this task.
- [ ] **9. Acceptance run (R7).** On the tenant pilot: (a) one real unit of work travels
  approval → dispatch → PR → review → self-merge → `post_deploy_verify` healthy, zero
  human merge clicks; (b) one changes-requested cycle (ts-tally PR #3, or a fresh
  equivalent if #3 was resolved by hand) completes via task 3. Record both in the
  close-out; the change is not done until both are recorded.
