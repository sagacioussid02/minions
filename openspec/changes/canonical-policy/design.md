# Design: canonical policy module

## Context

Read against main `777e91f3` and the merged/open specs this design
builds on:

- `src/minions/autonomy/gates.py` — the eleven merge gates as one pure
  Python function, `evaluate(GateInputs) -> Verdict`. A `Gate` is a
  name, a `passed` flag, a detail string and a `deferred` flag: a
  deferred gate does not block a shadow "would merge", but blocks a
  real merge. Deferral arises three ways in the source: the gate's
  data does not exist yet (the scope gate, with no planned scope
  recorded); an input carries the source's not-read marker (consent
  for gate 8, the notifier proof for gate 11); or the gate is known
  to fail in shadow mode (gates 8 and 11 again — shadow records what
  the gates would do whatever the consent or the proof). In `on`
  mode no deferral survives: every deferred gate is rewritten as a
  failure ("not known, so a live merge waits") before the outcome
  is decided. The `Verdict` carries an outcome — `would_merge`,
  `merge` or `left_for_owner` — the `effective_risk`, and every
  gate's result. Inputs include the autonomy mode (`shadow` / `on`
  / `off`), the head SHA beside the reviewed head SHA, a human's
  unanswered changes-requested flag, a live question holding the PR
  (`held_by_question`), and `notify_failed`. The module docstring
  summarizes the unread behaviour as "a gate that cannot be read
  fails" — true for most gates, but gates 8 and 11 are the
  exceptions that summary hides; D5's truth table, not the summary,
  is what the table transcribes. Gate 11 is the notifier gate. The risk floor, protected-path and secret-scan logic
  the gates call lives in pure helpers in
  `src/minions/autonomy/risk.py` (`risk_floor`, `max_risk`,
  `protected_hits`, `scan_secrets`, `only_tests_or_docs`).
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
  the verdict it yields and one or more reason codes. A row's verdict
  is in the domain's typed outcome set, never a generic allow/refuse:
  domain 1 yields `gates.py`'s outcomes (`would_merge`, `merge`,
  `left_for_owner`) with the per-gate results and effective risk the
  source verdict carries; domain 2 yields pass or the named failed
  bound; domain 3 yields the named effect or `no_effect`. Flattening
  a domain's outcomes to a boolean is a transcription bug, and the
  corpus (D4) pins the full typed verdict, not just its sign.

Rows are evaluated in order; the first row whose condition fully
matches decides. The last row is the domain's explicit default, and
for every v1 domain the default yields the domain's non-effect
outcome (`left_for_owner`, a named-bound refusal, `no_effect`) — an
effect is never a default.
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

Two validations run at generation time, so neither can drift in
silently. First, row overlap: because the first full match decides,
two rows whose conditions can both match are an intentional ordering
only if the table declares them so; an undeclared overlap is a build
error. Second, predicates are versioned: a row naming a predicate at
a version the registry does not carry fails generation — an unknown
predicate version never falls back to a nearby one.

Some facts are themselves computed by pure helpers today — the risk
floor, protected-path hits and secret scan in `autonomy/risk.py` are
the domain 1 examples. The table does not re-implement them as hidden
row logic, and a caller does not get to assert their outputs
unlabelled. Each such computation is one of two things: a registered
predicate, implemented once per runtime from the helper's own spec
and pinned to the exact diff/head it runs over; or a precomputed fact
whose value travels with its provenance — the helper's identity and
version and the exact head it was computed over — validated against
the fact schema like any other fact. A precomputed fact whose
provenance names a different head than the facts it sits beside is
malformed, and refuses as such (D3).

### D2. Two generated modules, one generator

One generator reads a table and emits:

- `src/minions/policy/<domain>.py`
- `web/lib/policy/<domain>.ts`

Both expose the same shape: `decide(facts)` returning the domain's
typed verdict object — the outcome, the per-gate results and
effective risk where the domain has them, `reasons`, `table_version`
and the table's content hash. `reasons` is a list of stable
machine-readable codes in a fixed order (the order the deciding rows
and gates produced them), each with a fixed human line in the table;
the order is part of the verdict, and the corpus compares it exactly.
Generated files carry a header with the table version and the
table's content hash, and are never hand-edited: CI regenerates from
the table and fails on any diff. A fix to a generated module is a fix
to the table or the generator, never to the output.

### D3. The pure-function contract

A generated module:

- does no I/O, reads no clock, no environment and no randomness.
  Time is a fact: a caller deciding about the 24-hour grant cap
  passes `now` and the grant's issue time, and the table compares
  them. Facts come in two classes, and the split matters wherever a
  verdict is later re-checked (D6). Durable facts — identities,
  scope, table and registry versions, consent state and epoch, head
  and revision, a grant's issue time and expiry instant — are the
  facts a verdict's canonical digest covers. The evaluation
  timestamp (`now`) is an input to the decision and nothing more:
  it is never part of a digest, because it differs at every honest
  re-check by construction, and a digest that included it would
  stale every delayed effect even when the authority it judged is
  unchanged;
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

Facts cross the module boundary in one canonical typed form, defined
by the domain's fact schema, because the two runtimes' native types
do not agree by accident:

- numbers are finite: NaN and ±Infinity are malformed facts, never
  values a row may compare, and integers beyond the schema's declared
  precision are malformed rather than silently rounded in one
  runtime;
- timestamps are instants: a timestamp fact carries its zone or is
  normalized to UTC by the caller before it is passed, and the table
  compares instants, never wall-clock strings;
- enums are closed: a value outside the schema's named set is
  malformed, not a new case a row may miss;
- "not read" and "read as none" are different facts. A fact the
  caller could not read is absent (or carries the schema's explicit
  unread marker, where the source semantics distinguish it — gate
  inputs use it for deferred), and yields the source's unread
  semantics; a null is a value only where the schema declares one,
  and means what the schema says it means. Conflating the two is a
  malformed fact set.

### D4. Parity is one corpus, run by both suites

Each domain has one fixture corpus (`policy/fixtures/<domain>.json`):
fact sets with the expected full typed verdict — outcome, per-gate
results, effective risk, and the complete reason list in its stable
order. The Python suite and the web suite both run the same corpus
against their generated module, and parity is judged by one aggregate
parity gate over both suites' corpus results: if either suite
mismatches the corpus on any case, the change fails — one suite
passing is not parity, and two suites independently comparing only
their own outputs never constitutes the check. The corpus covers
every scenario in this change's spec, every scenario of the source
specs the domain transcribes (#834's notifier and answer scenarios
for domains 1 and 3, B2's bound scenarios for domain 2), and the
Dec 31 ruling cases. It also carries adversarial cases written to
break naive implementations: overlapping rows decided only by
declared order, a predicate named at an unknown version, a domain 2
fact set carrying a subset of the applicable bound vector, numeric
precision edges, and an unread fact beside a null one. Adding a row
without adding its corpus cases is an incomplete change; the
generator's totality check plus the corpus are the whole defence
against the two modules drifting, and they are mechanical, not
reviewer vigilance.

Parity proves the two modules agree. It cannot prove the table is
right — a wrong row generates identically wrong code twice. Tables
are therefore reviewed with the same care as a spec, through the
3-way gate, and the corpus cases are the review's evidence.

### D5. The three v1 domains, in order

**Domain 1 — merge/notifier gates.** Facts are the `GateInputs` shape
the Python already uses, extended with gate 11's route facts from
#834: the route state (UNPROVEN, PROVEN, DEGRADED, UNKNOWN) at the
current config generation, the latest observation with its per-route
sequence (label `provider_accepted` or `owner_confirmed`, and the
latest failure — #834's rule that an older success does not clear a
newer failure is a fact the table reads, not a caller's summary),
consent state (none / active / expired / paused) and generation, and
the grant facts for a typed merge ask (scope, issue time, expiry).
The mode (`shadow` / `on` / `off`) is a fact, as are the head SHA and
the reviewed head SHA, a human's unanswered changes-requested flag,
and `notify_failed`.

The verdict is `evaluate()`'s own, unflattened: the outcome
(`would_merge`, `merge`, `left_for_owner`), the effective risk, and
every gate's passed / deferred result. The semantics the table must
preserve exactly, starting with each gate's behaviour when its
inputs cannot be read and when they are read and failing. "Unread"
below is the source's not-read marker on that gate's inputs — a
distinct fact value under D3, not an absent fact:

| Gate | Inputs unread | Read and failing |
| --- | --- | --- |
| `risk` | changed files unreadable: fails | effective risk is high: fails |
| `protected_paths` | changed files unreadable: fails | a protected path is hit: fails |
| `scope` | no planned scope recorded: passes, deferred — except a low-risk tests-and-docs-only diff, which passes outright | scope mismatch: fails |
| `ci` | no conclusion ("unknown"): fails | conclusion is not success: fails |
| `reviewers_on_sha` | reviews or head SHA unreadable: fails | no approval on the current SHA: fails |
| `owner_hold` | labels unreadable: fails; changes-requested or held-by-question unreadable: fails | changes requested: fails; a live question holds the PR: fails; hold label or `owner_must_merge`: fails |
| `freeze` | freeze state unreadable: fails | freeze is active: fails |
| `autonomy` | consent not read: fails, deferred; merges-today not read in `on`: fails | consent not active, or the daily cap reached: fails — deferred in shadow, a plain failure in `on`; mode `off`: fails (the kill switch, decided before consent is read) |
| `budget` | budget state unreadable: fails | over a budget or the operator cap: fails |
| `secret_scan` | changed files or the scan unreadable: fails | a secret pattern class is found: fails |
| `notifier` | proof not read: fails, deferred; last-notification state not read in `on`: fails, deferred | not proven, or the last notification failed: fails — deferred in shadow, a plain failure in `on` |

- deferred blocks a real merge but not a shadow `would_merge`: in
  `on` mode every deferred gate is rewritten as a failure ("not
  known, so a live merge waits") before the outcome is decided, so
  no deferral survives into an `on` verdict;
- a known failing `autonomy` or `notifier` gate is deferred in
  shadow — the shadow verdict still records `would_merge`, with
  the gate marked deferred — and is a plain failure in `on`. This
  is the behaviour a blanket "unread fails" transcription would
  silently destroy: shadow `would_merge` would stop being recorded
  wherever consent or notifier proof is missing, and the shadow
  telemetry the migration compares against would change before any
  flip was approved;
- `would_merge` exists only in shadow mode and is observational: it
  records what the gates would do and authorizes nothing, and no
  effect site may act on it;
- `mode=off` yields `left_for_owner` regardless of the gates;
- the reviewed head must be the current head; the owner hold
  (gate 6) covers an unanswered human changes-requested at that
  head and a live question holding the PR (`held_by_question`),
  and either blocks; the hold's own unread inputs fail the gate
  outright, in neither mode deferred (truth table);
- a failed notification (`notify_failed`) keeps its current effect
  on the outcome;
- UNKNOWN route state refuses; `provider_accepted` at the current
  generation proves the route in Phase 1. Gate 11 reads two fact
  groups and they are not interchangeable: the `gates.py` notifier
  inputs (proof read or not read; the last notification landed,
  failed, or — in `on` — not read), whose not-read marker defers
  per the truth table, and #834's route facts, where UNKNOWN is a
  read value that refuses and a route record that cannot be read
  at all is a missing required fact under D3.

The truth table is a transcription, not a redesign: it changes no
gate's observable behaviour in shadow or in `on`. If the team later
decides a gate's behaviour should change — a notifier policy change
is the expected candidate — that change is not a v1 table row: it
is marked in the table file as an owned change and lands only
through the separately approved flip that owns it. #834's Phase 1
rule is not such a change: it decides what fact proves the route
and was decided in #834; it does not alter when gate 11 defers,
and the table alters neither.

Two authority paths run through this domain and never cross. The
autonomous path is the crew acting under consent and the gates. The
owner path is a manual or typed owner grant — the owner merging
their own PR, or a typed scoped ask under the Dec 31 rulings. Facts
from one path do not satisfy the other: a typed owner grant is not
autonomous consent, autonomous consent is not an owner grant, and
`owner_must_merge` keeps its current meaning. The corpus for this
domain is mandatory and exact: every scenario of the #834 notifier
spec — route generation binding, the per-route sequence and
last-failure rules, generation reset on channel / recipient /
provider / owner change, consent revocation — beside every scenario
of this spec. The truth table's parity cases are corpus cases like
any other, in shadow and in `on` mode both: unread consent, unread
notifier proof, known-failing autonomy and notifier gates, the
owner hold on a live question, and the owner hold with unread
inputs — so the deferral behaviour is pinned by the corpus, not
approximated by reviewers. The web stops evaluating its own copy: it gathers the
same facts and calls the generated TypeScript module.

**Domain 2 — cost-cap bounds verdicts.** Facts are, per bound: the
B2 registry entry (bound identity, cap, window rule, scope identity,
registry version) and the committed figure for that bound computed by
B2's shared rule, plus the proposed spend. The verdict names each
bound passed and the first bound failed. The module never computes
committed, never reads the ledger and never redefines a bound: it
compares figures against the registry entry it was handed. A fact set
carrying a registry version the table does not know refuses with
`registry_version_unknown` — a verdict is only ever given against the
registry version it names. The fact set must carry the complete
bound vector for the registry version it names — every applicable
bound, none missing, none duplicated: B2 already refuses admission
on a partial vector, and this domain inherits the rule. A subset
vector refuses with `fact_incomplete:bound_vector`; no subset of the
registered bounds can yield a pass. Completeness is judged against
the registry, never against the caller's paperwork: the applicable
bound set for an effect is the set the registry names for the
effect's scope identity at the named registry version, and a
caller-supplied vector is evidence checked against that set, not
the definition of it — a caller cannot make an inconvenient bound
inapplicable by leaving it out.

Domain 2 also has no carried-in verdict on its enforced path. B2's
admission reads committed spend inside its one transaction, under
its locks; a verdict computed before the transaction judges figures
any concurrent admission can move, so it either refuses under load
on a digest mismatch or merely duplicates the transaction's own
judgement. The enforced verdict is therefore computed inside
`admit` itself, over the registry-derived applicable set and the
committed figures the transaction reads, and that computation is
this domain's D6 re-check — there is no earlier verdict to carry
across a gap. A verdict computed outside the transaction (a shadow
computation, a preview shown to an operator) is observational only
and never authorizes an admission. A concurrent admission landing
between a preview and the real admission is not an error to refuse
on: the in-transaction verdict simply judges the figures as they
now stand — it proceeds if headroom still suffices, and refuses
only on headroom actually insufficient or a figure actually
unknown, naming the bound. Domain 2 lands with or after B2's
registry task, never before it; B2's `admit` remains the
transaction and the hold.

**Domain 3 — owner-answer effects.** Facts are the typed answer (its
kind, its target binding — tenant, canonical project id, question id
and revision, exact decision/PR/head where relevant), the answer's
qualifications as recorded by the #779 episode contract, and current
authority (consent state, authorization epoch). The epoch is not
decoration: the effect site claims the effect through the answer
record's own compare-and-set (D6), so an answer whose epoch moved
after the verdict cannot be claimed on the old verdict. The verdict is the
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

A verdict is evidence, not a capability. A current table version
alone does not make a verdict current authority: facts move after a
verdict is computed — consent is revoked, a grant expires, a head
advances, a question is withdrawn, a budget is spent — and a verdict
computed before the move must not carry an effect after it. So a
verdict binds to one effect identity and one fact set, and the
effect site re-checks both at the moment of the effect:

- the verdict names its effect identity: the tenant, project and
  repo, and the PR and head, task, decision, question and revision
  the domain's effect acts on — and the authority it was earned
  under: the consent or authorization epoch in force when it was
  decided. A verdict presented for any other identity, or under
  any other epoch, is foreign and refuses;
- the verdict carries a canonical digest of the durable facts it
  judged (D3), with the consent / authorization epoch and every
  expiry instant among them. The evaluation timestamp is not in
  the digest (D3): time has always advanced by the time an effect
  is checked, so a digest over `now` would refuse every delayed
  effect even when the authority it judged is intact — and dropping
  expiry checks to dodge that would be worse. The check at the
  effect is therefore a re-decision, not a digest comparison: the
  site re-reads the current relevant facts and re-evaluates the
  table with trusted current time, and the effect proceeds only if
  the fresh decision yields the same typed outcome for the same
  effect identity. Same outcome is necessary, not sufficient: the
  re-decision must also find the authority the presented verdict
  was earned under still in force. If the consent or authorization
  epoch has moved since the verdict — consent revoked and then
  regranted, a grant superseded by a new one — the old verdict
  does not carry the effect, even when the fresh decision under
  the new epoch yields the same typed outcome for the same effect
  identity: authority does not transfer between epochs by outcome
  equality. The site refuses the old verdict, and the effect
  proceeds, if at all, on a new verdict earned under the current
  epoch. A moved epoch will often make the fresh decision refuse
  on its own facts; the fence exists for the case it does not —
  the regrant that restores the same outcome. Anything that
  genuinely moved still refuses, because the fresh facts judge
  differently: revoked consent refuses on the consent facts, an
  advanced head refuses on the head fact and the identity binding,
  a grant whose expiry instant has passed refuses on the
  re-decision's own time comparison. Stale, foreign or missing
  evidence all refuse; the site never falls back to the recorded
  verdict;
- the re-decision happens at the effect's own linearization point,
  as part of the conditional claim that performs the effect: in
  the answer record's compare-and-set for domain 3, and in the
  merge dispatch's head and gate re-check for domain 1. Domain 2
  is the limiting case: its enforced verdict is computed inside
  B2's admission transaction in the first place (D5), so
  computation and re-check are the same act and no verdict crosses
  a gap at all. A verdict checked earlier and carried across the
  gap is exactly the stale-verdict failure this rules out.

The effect's receipt records the digest of the durable facts
actually evaluated at the effect, the evaluation time, the table
version and content hash, and the reasons — enough to re-judge the
effect later, and no more: fact values that are secrets never enter
a fact set, so no receipt can carry one. The digest's role in this
design is audit, not gatekeeping: it records which durable facts
the allowing decision judged, while the re-decision above is what
makes that decision current.

A flip also has to survive a mixed fleet. Deleting the web's copy in
a pull request does not atomically switch the deployed worker, the
web app and every other running executable: old processes keep
running old code, and in-flight work decided under the old path is
still in flight. Each domain therefore carries an enforcement epoch
alongside its table version, and a flip is not complete until:

- every effect and read site in the domain is inventoried — direct
  dispatch paths included, not only the wrapped call sites — and each
  site is recorded as shadow, enforced or fenced;
- every old executable is drained or restarted onto the new epoch,
  or fenced: a site running an older enforcement epoch refuses
  effects fail-closed rather than enforcing the old policy beside
  the new one;
- shadow comparison stays like-for-like: shadow records carry the
  table version they were computed under, and a disagreement across
  versions is a version difference, not a rule disagreement.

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
against the exact table that allowed it.

Versions only move forward. A table version, once superseded, is
never reinstated: rollback is a NEW table version — higher than every
version before it, with a new content hash — whose rows restore the
earlier rules, followed by regeneration. This is not bookkeeping
vanity. If rolling back reinstated the old version number, a delayed
verdict stamped with that version — computed before the bad rule
shipped, carried across the incident — would become "current" again
and could carry an effect; under a forward-only version it stays
stale forever, and the effect site refuses it (D6). The same rule
applies to the enforcement epoch: a rollback of a flip is a new,
higher epoch in which the domain is unenforced, not a return to the
old epoch.

The owner's flip and the owner's rollback are separate decisions
with separate approvals: a flip's approval does not pre-approve its
rollback, because the two have different authority consequences —
one starts effects under new rules, the other stops them. No data
migration and no stored state to unwind either way. Effects already
taken stand, with their version and content hash on their receipts;
a receipt is immutable evidence of what was decided, and it never
authorizes reusing its verdict for a new effect.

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
- **A verdict outlives its facts.** A verdict computed in good faith
  is presented after consent moved, a head advanced or a grant
  expired. Mitigated by D6: the verdict binds to an effect identity,
  and the effect site re-decides at the effect's own linearization
  point over freshly read facts and trusted current time — for
  domain 2 the verdict is not even computed before that point. The
  residual risk is a fact the re-decision does not re-read; the
  domain's fact schema is therefore the complete list of facts its
  effects depend on, and a dependency discovered later is a schema
  change through the gate, not a caller-side addition.
- **A mixed fleet enforces two policies at once.** Old executables
  outlive the flip change. Mitigated by the enforcement epoch and
  the flip fence in D6: inventory, drain, or fail-closed refusal.
  The residual risk is a site the inventory missed; the inventory
  explicitly includes direct dispatch paths, and a site found later
  is fenced on discovery and recorded as a flip defect.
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
