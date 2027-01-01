# Design: canonical policy module

## Context

Read against main `777e91f3` and the merged/open specs this design
builds on:

- `src/minions/autonomy/gates.py` — the eleven merge gates as one pure
  Python function, `evaluate(GateInputs) -> Verdict`, each gate a name,
  a pass/fail/deferred flag and a detail string. "A gate that cannot
  be read fails." Gate 11 is the notifier gate.
- `web/lib/autonomy.ts` and the HQ readers — the web runtime's own
  consent and gate-11 logic, written separately from the Python.
  The #834 spec (P8) already had to order every gate-11 reader onto
  one route snapshot because the copies could disagree.
- The merged #834 specs (`notifier-proof-at-consent`,
  `owner-answer-receipts` slice A5) — the current text of the
  merge/notifier rules and the owner-answer rules, including Sidd's
  Dec 31 rulings: `provider_accepted` alone counts as PROVEN in
  Phase 1; a typed, scoped merge ask supersedes the "a yes is the
  owner's to merge" rule, prose answers stay advice and legacy answers
  are never replayed; a merge grant is capped at 24 hours.
- The atomic-admission spec (B2, #839) — the bounds registry: every
  enforced bound with its cap source, window rule, committed rule,
  exact scope identity and a registry version. B2 owns the registry
  and the committed computation. This design consumes both.
- `budget.evaluate()` and the web chat route — today's second and
  third copies of the bounds rules, which B2's admission replaces;
  the verdict half of those checks is what domain 2 below takes over.

Sidd's decision (Dec 31): a canonical policy module is worth doing
after beta; not Rego/OPA now. One decision-table spec generating a
single Python module and a single TypeScript module, pure functions,
verdict and reasons out, and no merge or gate effect except through
it.

## Goals

- Every gating rule that exists in two runtimes exists exactly once,
  as a table both runtimes are generated from.
- A verdict can be audited after the fact: which table version, which
  facts, which reasons — the same evidence on the Python side and the
  web side.
- A rule change is a table change: one diff, reviewed once, effective
  in both runtimes at the same version, or in neither.
- A missing or unknown fact never widens authority: it refuses, with
  the missing fact named as the reason.

## Non-goals

- No new rules and no changed rules. The v1 tables are a transcription
  of the rules as decided in #834, #839 and the Dec 31 rulings.
- No engine. No Rego/OPA, no expression language beyond the table's
  own row conditions, no runtime service, no database, no settings UI.
- No figure computation. Committed spend, route state, consent state
  and answer bindings are facts gathered by callers; the module
  judges facts, it never fetches them.

## Decisions

### D1. One table per domain, and the table is the rule

Each domain is one declarative data file in the repo
(`policy/tables/<domain>.json`, schema-versioned), containing:

- the domain name and a monotonically increasing `table_version`;
- the fact schema: every fact the domain's verdict may read, with its
  type and whether it is required;
- the rows, in order. Each row has an id, a condition over the facts,
  the verdict it yields (`allow` or `refuse` for gate domains; the
  named effect or `no_effect` for the answer domain) and one or more
  reason codes.

Rows are evaluated in order; the first row whose condition fully
matches decides. The last row is the domain's explicit default, and
for every v1 domain the default refuses (`allow` is never a default).
The generator proves totality at build time: any fact combination no
row covers is a build error unless the explicit default row covers
it, and the default row must be present — a table that can fall
through to silence does not generate.

Conditions are comparisons over named facts (equality, membership,
numeric bounds, boolean combinations of those). Where a rule genuinely
cannot be expressed as row conditions — the full-match affirmative
grammar of domain 3 is the expected case — a row may name a pure
predicate from a small registered predicate set. A named predicate is
implemented once per runtime, is listed in the table file with its
inputs, and is covered by the parity corpus like any row. Named
predicates are the exception: a table that routes most of its rows
through them has failed at being a table, and the spec review should
say so.

### D2. Two generated modules, one generator

One generator reads a table and emits:

- `src/minions/policy/<domain>.py`
- `web/lib/policy/<domain>.ts`

Both expose the same shape: `decide(facts)` returning
`{ verdict, reasons, table_version }`, where `reasons` is a list of
stable machine-readable codes, each with a fixed human line in the
table. Generated files carry a header with the table version and the
table's content hash, and are never hand-edited: CI regenerates from
the table and fails on any diff. A fix to a generated module is a fix
to the table or the generator, never to the output.

### D3. The pure-function contract

A generated module:

- does no I/O, reads no clock, no environment and no randomness.
  Time is a fact: a caller deciding about the 24-hour grant cap
  passes `now` and the grant's issue time, and the table compares
  them;
- is deterministic: same facts, same verdict, in both runtimes;
- fails closed on facts it cannot judge. A required fact that is
  missing, null where the schema forbids it, or of the wrong type
  yields the domain's refuse verdict with reason
  `fact_missing:<name>` or `fact_malformed:<name>` — never a
  permissive default, never an exception escaping to the caller as an
  implicit allow;
- returns reasons for allows as well as refusals, so an effect's
  receipt can record why it was permitted, not only why others were
  stopped.

### D4. Parity is one corpus, run by both suites

Each domain has one fixture corpus (`policy/fixtures/<domain>.json`):
fact sets with the expected verdict and expected reason codes. The
Python suite and the web suite both run the same corpus against their
generated module; a case where the two runtimes disagree fails both
suites. The corpus covers every scenario in this change's spec, every
scenario of the source specs the domain transcribes (#834's notifier
and answer scenarios for domains 1 and 3, B2's bound scenarios for
domain 2), and the Dec 31 ruling cases. Adding a row without adding
its corpus cases is an incomplete change; the generator's totality
check plus the corpus are the whole defence against the two modules
drifting, and they are mechanical, not reviewer vigilance.

Parity proves the two modules agree. It cannot prove the table is
right — a wrong row generates identically wrong code twice. Tables
are therefore reviewed with the same care as a spec, through the
3-way gate, and the corpus cases are the review's evidence.

### D5. The three v1 domains, in order

**Domain 1 — merge/notifier gates.** Facts are the `GateInputs` shape
the Python already uses, extended with gate 11's route facts from
#834: the route state (UNPROVEN, PROVEN, DEGRADED, UNKNOWN) at the
current config generation, the observation label
(`provider_accepted`, `owner_confirmed`), consent state and
generation, and the grant facts for a typed merge ask (scope, issue
time, expiry). The verdict is per gate and overall, matching
`evaluate()`'s semantics: a gate that cannot be read fails; UNKNOWN
route state refuses; `provider_accepted` at the current generation
proves the route in Phase 1. The web stops evaluating its own copy:
it gathers the same facts and calls the generated TypeScript module.

**Domain 2 — cost-cap bounds verdicts.** Facts are, per bound: the
B2 registry entry (bound identity, cap, window rule, scope identity,
registry version) and the committed figure for that bound computed by
B2's shared rule, plus the proposed spend. The verdict names each
bound passed and the first bound failed. The module never computes
committed, never reads the ledger and never redefines a bound: it
compares figures against the registry entry it was handed. A fact set
carrying a registry version the table does not know refuses with
`registry_version_unknown` — a verdict is only ever given against the
registry version it names. Domain 2 lands with or after B2's registry
task, never before it; B2's `admit` remains the transaction and the
hold, and consumes this verdict inside it.

**Domain 3 — owner-answer effects.** Facts are the typed answer (its
kind, its target binding — tenant, canonical project id, question id
and revision, exact decision/PR/head where relevant), the answer's
qualifications as recorded by the #779 episode contract, and current
authority (consent state, authorization epoch). The verdict is the
effect the answer authorizes, or `no_effect` with the reason: prose
and conditional answers are `no_effect`/`advice_only`; only a typed,
scoped, unqualified answer matching its recorded target yields the
named effect; a stale, withdrawn or foreign binding is
`no_effect`/`target_not_current`. The domain transcribes the A1
full-match grammar (via the registered predicate, D1) and the A5
rules; it does not loosen them.

Everything else is out of v1: cadence, enrollment, planning, release
consent, tenant isolation, provider routing. A fourth domain is a new
spec, not a row added in passing.

### D6. The hard rule, and how a domain gets there

Once a domain is flipped to enforcement, every effect site in that
domain must present a verdict from the current table version for the
facts it acted on, and the verdict is recorded with the effect's
existing receipt (the merge receipt, the admission hold's record, the
answer's effect receipt). An effect site handed a verdict from a
stale table version refuses to act on it. Until a domain is flipped,
the hard rule binds only that domain's already-wrapped sites, and the
domain's status (shadow / enforced per site) is recorded in the
table file's rollout section — the spec does not claim a domain is
canonical while a hand-written copy still decides anywhere.

Migration per domain, mirroring B2's shadow discipline:

1. **Wrap.** The existing call sites are wrapped to gather the domain's
   facts and compute the policy verdict alongside the existing path.
2. **Shadow.** The policy verdict is written to a separate shadow
   record; the existing path still decides and still effects. A
   shadow verdict never produces an effect, is counted by nothing,
   and costs nothing. Every disagreement is logged with both verdicts
   and both reason sets.
3. **Compare.** The disagreement log is reviewed. A disagreement is
   either a table bug (fix the table, restart the comparison) or a
   found drift in the old copy (the table is right; the drift is
   recorded as the finding the migration exists to catch).
4. **Flip.** On Sidd's yes, per domain, the generated module decides
   and the hand-written copy is deleted in the same change. There is
   no permanent dual-rule state: a domain is either not yet flipped
   (old path decides, policy shadows) or flipped (policy decides, old
   path gone).

### D7. Versioning and rollback

The table version is stamped on every verdict and recorded wherever
the effect's receipt is recorded, so any past effect can be re-judged
against the exact table that allowed it. Rollback is reverting the
table file and regenerating: no data migration, no stored state to
unwind. Effects already taken under an older version stand, with
their version on their receipt; rollback changes future verdicts
only.

## Risks

- **The table format is too weak for a real rule.** Mitigated by the
  registered-predicate escape hatch (D1), with its abuse named: if
  predicates carry the logic, the tables are theatre. The domain 1
  and 2 rules are comparisons over facts and fit rows; domain 3's
  grammar is the one expected predicate.
- **The generator is a single point of failure.** A generator bug
  produces the same wrong verdict in both runtimes, and parity cannot
  catch it. Mitigated by the corpus: expected verdicts are written by
  hand from the source specs, not generated, so a generator bug shows
  up as a corpus failure.
- **Facts are gathered by callers, and a caller can gather them
  wrong.** The module judges the facts it is handed; a caller that
  passes a stale route state gets a correct verdict on stale facts.
  This is today's failure mode too (P8 of #834 exists because readers
  read different snapshots), and the mitigation is the same one #834
  ordered: per domain, the wrapped call sites read one snapshot of
  the domain's facts, named in the domain's migration task.
- **Scope creep.** Every scattered check looks like a policy. The v1
  domain list is closed (D5); additions are new specs.
- **A second truth during shadow.** Shadow records are verdicts
  nobody acts on; if a surface starts displaying them as decisions,
  the drift problem returns wearing a new label. Shadow records are
  labelled shadow in storage and are not rendered as verdicts in HQ.

## Migration

All of this is post-beta: no task starts before the Jan 9–10, 2027
tester weekend ends, and each step is separately gated.

- **Phase 0 — format and generator.** The table schema, the
  generator, the CI regenerate-and-diff check and the parity harness,
  proven on domain 1's table in shadow only. No effect site changes
  behaviour.
- **Phase 1 — domain 1 (merge/notifier gates).** Table transcribed
  from `gates.py` and #834; shadow beside both runtimes; compare;
  flip on Sidd's yes; the web's hand-written gate copy is deleted in
  the flip change.
- **Phase 2 — domain 2 (bounds verdicts).** Sequenced with B2: the
  registry (B2 task 2) exists first; the verdict module shadows
  inside `admit`'s shadow phase; its enforcement flip rides B2's
  per-bound enforcement approvals and is not a separate widening of
  anything.
- **Phase 3 — domain 3 (owner-answer effects).** Sequenced with
  #834 A5's consumer slices (S1–S4): the verdict module shadows the
  existing release resolver; flip on Sidd's yes with the consumer
  that first acts on verdicts.

Each flip is one domain, one approval, one change that deletes the
old path. Nothing in this design flips a domain as a side effect of
another domain's work.
