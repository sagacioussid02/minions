# Tasks

Each task is one draft PR from `main`, never stacked. Order follows the
rollout in design.md section 10. A task is done when its spec scenarios have
tests, the Python and web suites and the tenant scoping check pass, and
anything that spends money is dry-run by default.

- [ ] **1. Lanes read model and Home view** (`lanes`)
  `lane_of`, `lane_state`, the `lane_sweeps` store (JSON, Postgres, factory,
  migration), sweep recording from the initiative run, and the lane view on
  Home that the presence strip also reads. No behaviour change.

- [ ] **2. Launch report instrumentation** (`launch-budget`)
  Spend attribution by sprint, lane and role; Actions minutes on the execute
  job payload; `minions launch report` and the operator page. Ships before
  anything that changes behaviour, so beta users produce the numbers.

- [ ] **3. Merge gates and the tenant review job, shadow mode** (`autonomy`)
  Port head-SHA pinning, the merge freeze module and the `needs-approval`
  label. Add `JobKind.PR_REVIEW` and its scheduler materialization. Implement
  the eleven gates including the deterministic risk floor and the pre-merge
  secret scan, the `autonomous_action` ledger event, and notifier verification
  (test notification, `notifier_verified_at`, pause on a failed step
  notification). `MINIONS_AUTONOMY` unset = shadow. The definition of medium
  risk is settled (design 13.1).

- [ ] **4. Stage classifier and launch brief** (`stage-and-launch`)
  `classify_stage` over `ProjectProfile`, the onboarding step showing the
  evidence and the override, `launch_brief` capture, manifest fields.

- [ ] **5. Per-lane capacity, security collector and lane-gap input** (`lanes`)
  Per-lane in-flight caps in `assess`, `collect_security`, the lane-gap input
  to triage with evidence-required proposals, launch interval for initiative.

- [ ] **6. Launch mode** (`stage-and-launch`)
  `launch_sprint`, `effective_cadence`, the relaxed planning gate, plan sizes,
  `PlanItem.wave`, wave execution with file-overlap serialization, raised
  caps, daily scrum, the sprint-close summary. Behind `MINIONS_LAUNCH`.
  Depends on 4 and 5.

- [ ] **7. Launch budget** (`launch-budget`)
  `launch_budget_usd`, per-sprint shares, the stricter-wins budget state,
  `budget_hold`, the 70% warning, owner-only raise with a record, and the
  operator cohort cap (LLM spend and Actions minutes per UTC day). Depends on 6.

- [ ] **8. Autonomy on** (`autonomy`)
  The separate consent control (default off, 30-day expiry, scope shown),
  `autonomy_consented_at` and `autonomy_expires_at`, low-risk conflict
  resolution without owner approval (medium waits for shadow data), post-merge
  CI watch with freeze and draft revert, the daily cap, the pause control,
  `MINIONS_AUTONOMY=on` for consenting tenants. Depends on 3 and a reviewed
  shadow cohort.

- [ ] **9. Launch progress and "Done without you" on Home** (`stage-and-launch`, `autonomy`)
  "Launch sprint N of 3", the review queue order (wave, risk, age), the ledger
  list with gate results and undo links. Depends on 6 and 8.

## Beta cohort checkpoints

- The first beta cohort (week of Dec 21, 2026) runs **shadow-only**. Tasks 1
  to 3 may ship alongside it; tasks 6 and 8 are not enabled for anyone until
  the shadow report has been reviewed.
- After 2 and 3: first beta users run with instrumentation and shadow
  autonomy. Review the launch report, every "would merge", the risk floor's
  disagreements with the planner, and the notifier record before 6 and 8.
- After 7: fix the default `launch_budget_usd` from the report.
- After 8: first cohort with autonomy on, watched through the ledger.
