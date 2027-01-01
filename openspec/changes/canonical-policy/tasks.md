# Tasks: Canonical policy module

No implementation starts until this spec has the 3-way green flag,
and **no implementation task starts before the Jan 9–10, 2027 tester
weekend ends** (Sidd, Dec 31: the canonical policy module is worth
doing after beta). One PR per task, based on `main`. No task here
changes a rule's meaning, a cap value, a setting or a cadence: the
tables transcribe the rules as decided in #834, #839 and Sidd's
Dec 31 rulings, and each domain's enforcement flip is separately
Sidd's to approve. Paid work is not enabled by any task here.

- [ ] **0. Spec.** This change. Spec only; no implementation
  authorized by the merge. (Muse-drafted under the per-item
  fallback; Dot gates, Claude reviews.)
- [ ] **1. Table format, schema and generator (D1, D2).**
  [DEFERRED — post-beta] The per-domain table file
  (`policy/tables/<domain>.json`): fact schema, ordered rows, reason
  codes, an explicit refusing default row, table versioning, and the
  build-time totality check. The generator emitting
  `src/minions/policy/<domain>.py` and `web/lib/policy/<domain>.ts`
  with version + content-hash headers, plus the CI
  regenerate-and-diff check that refuses hand-edited output. The
  registered-predicate mechanism (D1) with its registry in the table
  file. Medium risk.
- [ ] **2. The parity harness (D4).** [DEFERRED — post-beta] One
  fixture corpus per domain (`policy/fixtures/<domain>.json`),
  executed by both the Python suite and the web suite against their
  generated module; a cross-runtime disagreement fails both. Corpus
  cases are written from the source specs, never generated from the
  table. Medium risk.
- [ ] **3. Domain 1 table: merge/notifier gates (D5).**
  [DEFERRED — post-beta] Transcribe the eleven gates from
  `autonomy/gates.py` and gate 11's route facts from
  `notifier-proof-at-consent` (route states, observation labels,
  consent generation, typed-ask scope and the 24-hour grant window).
  Corpus: every scenario in that spec and in this one, plus the
  Dec 31 ruling cases. No gate's meaning changes. Medium risk.
- [ ] **4. Domain 1 shadow (D6).** [DEFERRED — post-beta] Wrap the
  Python gate path and the web gate/consent readers to gather one
  snapshot of domain 1's facts and compute the policy verdict beside
  the existing decision; verdicts land in a separate shadow record
  labelled shadow, disagreements logged with both verdicts and
  reasons. The existing paths still decide; shadow effects nothing.
  Medium risk.
- [ ] **5. Domain 1 enforcement flip (D6).** [DEFERRED — post-beta]
  **[Sidd: the domain 1 flip is yours to approve, after the task 4
  disagreement log is reviewed.]** The generated module decides in
  both runtimes; merge dispatch presents a current-version verdict
  and records it on the merge receipt; the hand-written web gate
  copy is deleted in the same change. Medium-high risk.
- [ ] **6. Domain 2 table: cost-cap bounds verdicts (D5).**
  [DEFERRED — post-beta; starts only after B2's bounds registry
  (atomic-admission task 2) exists] Facts per bound: the registry
  entry (identity, cap, window, scope, registry version) and the
  committed figure from B2's shared rule. The table compares and
  names the failed bound; it computes nothing and redefines nothing.
  An unknown registry version refuses. Corpus from B2's bound
  scenarios. Medium risk.
- [ ] **7. Domain 2 shadow and flip (D6).** [DEFERRED — post-beta]
  Shadow inside B2's `admit` shadow phase, verdicts in the shadow
  record only. **[Sidd: enforcement rides B2's per-bound enforcement
  approvals; this task adds no flip of its own and widens no
  bound.]** Medium risk.
- [ ] **8. Domain 3 table: owner-answer effects (D5).**
  [DEFERRED — post-beta; sequenced with #834 A5's consumer slices
  S1–S4] Transcribe the A1 full-match affirmative grammar (as the
  domain's registered predicate) and the A5 effect rules: typed,
  scoped, unqualified, currently bound answers only; prose and
  conditionals are `advice_only`; stale bindings are
  `target_not_current`; legacy answers never replay. Corpus: every
  scenario in `owner-answer-receipts` and in this spec. Medium risk.
- [ ] **9. Domain 3 shadow and flip (D6).** [DEFERRED — post-beta]
  Shadow beside the existing release resolver, disagreements logged.
  **[Sidd: the domain 3 flip is yours to approve.]** The flip lands
  with the A5 consumer that first acts on verdicts, and the old
  resolver path is deleted in the same change. Medium-high risk.
- [ ] **10. Tests for every scenario in the spec.** Each requirement
  in `specs/canonical-policy/spec.md` lands as corpus cases and,
  where a scenario is about machinery rather than verdicts (CI diff
  check, generation totality, stale-version refusal, shadow
  labelling), as a test of that machinery in the owning suite.
