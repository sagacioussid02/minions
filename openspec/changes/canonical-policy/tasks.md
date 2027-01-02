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
- [ ] **1. Table format, schema and generator (D1, D2, D3).**
  [DEFERRED — post-beta] The per-domain table file
  (`policy/tables/<domain>.json`): fact schema with the canonical
  typed forms (finite numbers, instants, closed enums, unread
  distinguished from null) and precomputed-fact provenance fields,
  ordered rows yielding the domain's typed verdict, reason codes in
  their stable order, an explicit refusing default row, table
  versioning, and the build-time totality check. The generator also
  validates declared row overlap (undeclared overlap is a build
  error) and predicate versions (an unknown version fails
  generation). The generator emitting
  `src/minions/policy/<domain>.py` and `web/lib/policy/<domain>.ts`
  with version + content-hash headers, plus the CI
  regenerate-and-diff check that refuses hand-edited output. The
  registered-predicate mechanism (D1) with its registry in the table
  file. Medium risk.
- [ ] **2. The parity harness (D4).** [DEFERRED — post-beta] One
  fixture corpus per domain (`policy/fixtures/<domain>.json`) with
  expected full typed verdicts, executed by both the Python suite
  and the web suite against their generated module, judged by one
  aggregate parity gate over both suites' results — either suite
  mismatching fails the change. Corpus cases are written from the
  source specs, never generated from the table, and include the
  adversarial set (declared-order overlaps, unknown predicate
  version, incomplete bound vector, precision edges, unread beside
  null). Medium risk.
- [ ] **3. Domain 1 table: merge/notifier gates (D5).**
  [DEFERRED — post-beta] Transcribe the eleven gates from
  `autonomy/gates.py` with their typed verdict intact (outcomes
  `would_merge` / `merge` / `left_for_owner`, per-gate passed and
  deferred, effective risk; mode, changes-requested and
  `notify_failed` as facts; the risk / protected-path / secret
  helpers as registered predicates or provenance-carrying
  precomputed facts, never re-implemented in rows), and gate 11's
  route facts from `notifier-proof-at-consent` (route states,
  per-route sequence and latest failure, consent state and
  generation, generation reset, typed-ask scope and the 24-hour
  grant window, the two authority paths kept uncrossed). The
  transcription is gate by gate against the design's truth table,
  not from the module docstring's summary: unread consent and
  unread notifier proof defer (and in `on` mode are rewritten as
  failures), a known failing autonomy or notifier gate defers in
  shadow and fails in `on`, the scope gate defers when no scope is
  recorded, every other gate fails on unread inputs, and the owner
  hold covers `held_by_question` as well as changes-requested.
  Corpus: every scenario in that spec and in this one, plus the
  Dec 31 ruling cases, plus the gate-parity cases pinning each of
  those behaviours in shadow and in `on` mode. No gate's meaning
  changes, and no behaviour change is smuggled in as a
  transcription: a decided change is marked in the table file as
  an owned change and lands only through its own approved flip.
  Medium risk.
- [ ] **4. Domain 1 shadow (D6).** [DEFERRED — post-beta] Wrap the
  Python gate path and the web gate/consent readers to gather one
  snapshot of domain 1's facts and compute the policy verdict beside
  the existing decision; verdicts land in a separate shadow record
  labelled shadow, disagreements logged with both verdicts and
  reasons. The existing paths still decide; shadow effects nothing.
  Medium risk.
- [ ] **5. Domain 1 enforcement flip (D6, D7).** [DEFERRED — post-beta]
  **[Sidd: the domain 1 flip is yours to approve, after the task 4
  disagreement log is reviewed; a later rollback is a separate
  approval, not implied by this one.]** The generated module decides
  in both runtimes; merge dispatch presents a current-version
  verdict bound to the merge's identity and fact digest, re-decides
  at dispatch — re-evaluating the table over freshly read facts with
  trusted current time inside its head and gate re-check (the
  evaluation timestamp is never part of the digest) — and refuses a
  verdict whose authority epoch has moved: a verdict earned under
  a since-revoked epoch does not carry the effect even when the
  fresh decision under the regranted epoch reaches the same
  outcome, and takes a new verdict under the current epoch — and records
  digest, evaluation time, version, hash and reasons on the merge
  receipt; the hand-written web gate copy is deleted in the same
  change. The flip carries the domain's enforcement epoch: every
  effect and read site (direct dispatch paths included) is
  inventoried as shadow / enforced / fenced, and old executables
  are drained or refuse effects fail-closed — the flip is not
  complete while an old-epoch site can still effect. Medium-high
  risk.
- [ ] **6. Domain 2 table: cost-cap bounds verdicts (D5).**
  [DEFERRED — post-beta; starts only after B2's bounds registry
  (atomic-admission task 2) exists] Facts per bound: the registry
  entry (identity, cap, window, scope, registry version) and the
  committed figure from B2's shared rule, carried as the complete
  bound vector for the named registry version — a subset or
  duplicated vector refuses `fact_incomplete:bound_vector`. The
  applicable bound set is the registry's set for the effect's scope
  identity: a caller-supplied vector is checked against it and
  never defines it. The table compares and names the failed bound;
  it computes nothing
  and redefines nothing. An unknown registry version refuses.
  Corpus from B2's bound scenarios. Medium risk.
- [ ] **7. Domain 2 shadow and flip (D6).** [DEFERRED — post-beta]
  Shadow inside B2's `admit` shadow phase, verdicts in the shadow
  record only; at enforcement the verdict is computed inside the
  admission transaction itself — over the registry-derived
  applicable set and the committed figures the transaction reads
  under its locks — which stays the effect's linearization point; a
  shadow or preview verdict never authorizes an admission, and a
  concurrent admission between preview and admission is
  re-evaluated on the figures as they stand, not refused merely
  for having moved. **[Sidd: enforcement rides B2's per-bound
  enforcement approvals; this task adds no flip of its own and
  widens no bound.]** Medium risk.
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
  with the A5 consumer that first acts on verdicts — the effect is
  claimed through the answer record's compare-and-set, with the
  verdict's identity and epoch re-checked in that same write — and
  the old resolver path is deleted in the same change. Medium-high
  risk.
- [ ] **10. Tests for every scenario in the spec.** Each requirement
  in `specs/canonical-policy/spec.md` lands as corpus cases and,
  where a scenario is about machinery rather than verdicts (CI diff
  check, generation totality and overlap / predicate-version
  validation, stale-version refusal, same-version stale-fact and
  cross-identity refusal, revoke-and-regrant refusal at the same
  outcome, the gate-parity deferral cases (unread and known-failing
  autonomy / notifier gates in shadow and in `on`, the question
  hold, unread owner-hold inputs), grant re-decision across an
  advanced clock (still valid, and expired), domain 2's in-transaction
  verdict (concurrent admission between preview and admit, an
  applicable bound omitted by the caller), the mixed-fleet fence,
  forward-only
  rollback, shadow labelling), as a test of that machinery in the
  owning suite.
