# Tasks: Throughput + Value (#751)

No implementation starts until this spec has the recorded 3-way green flag
(Claude ready, Dot no open probes, Muse verified). One PR per task, based on
`main`, titles start with `throughput <n>:`. Each PR is held for Dot's probes
on its current head and Muse's verification. Consent, caps, cadence, crons,
merge gates, the advisory lock, concurrency and settings stay as they are.

Draft PRs #755 and #758 were opened before this gate. They are frozen and will
be rebuilt against this revision.

- [ ] **0. Spec.** This change.
- [ ] **1. Stage read (T-1a).** Read-only: grain and identity, authoritative
  times only, structured events, exact merge and release joins, disjoint
  intervals, unknown/censored/not applicable/invalid counted, cohort-scoped
  statistics, one snapshot, tenant-scoped by default. CLI read only. Low risk.
- [ ] **2. Stage receipts (T-1b).** The additive `order_stage_receipts` table
  (new migration) and idempotent writes from the producers that already know
  each fact. No backfill. Low risk.
- [ ] **3. Typed visit dispositions (T-2).** Durable visit receipt with causal
  fingerprint before any paid attempt; the deterministic pre-model check for
  unsupported orders; bounded retryable attempts; scoped hold matching;
  question reconciliation without re-paying; job outcomes that are neither dead
  nor delivered for held work; bounded typed preflight retries. Medium risk.
- [ ] **4. Owner notice and handoff action (T-2).** One concise notice per hold
  fingerprint; the `owner_action_handoff` as one durable HQ action, no repeated
  email. Medium risk.
- [ ] **5. T-3.** Close-visit dedupe and eager refill. Own spec revision first.
- [ ] **6. T-4 and T-5.** Dispatch through the claim seam with budget holds,
  then the 2-in-flight canary. Sidd's yes before implementation.
- [ ] **7. Acceptance.** As in design.md.

## Negative fixtures every implementation PR keeps green

From Dot on #758 (T-1):

- a PR A that never merges and a sibling PR B that does: B's review time is
  B's own;
- two decisions sharing one PR count one PR and one merge;
- a failed event that mentions a URL is not "opened";
- a missing failure time is `unknown`, not 0;
- merged before opened is `invalid`;
- a mirror pass over a historical merged record does not create an event at
  today's time;
- an unmerged sibling's deploy, or a deploy on another repo with the same PR
  number, never joins;
- a run joined only by decision id, or a merge or deploy row outside the
  project filter, never joins.

From Dot on #755 (T-2):

- one empty model output is `retryable`, and after the owner answers and the
  plan is corrected the order is attempted again;
- a run-store save failure stops the second paid attempt and alerts once;
- a question-store failure after the run is saved reconciles the question on
  the next visit without paying the engineer again;
- a stored run with the same decision id but another tenant, project or repo
  does not hold this order;
- a held-only execute pass is neither `dead` nor delivered, and an independent
  order in the same pass still runs.
