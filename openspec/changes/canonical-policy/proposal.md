# Canonical policy module

## Why

The rules that decide whether work may proceed — the eleven merge gates,
notifier proof, cost-cap bounds, what an owner answer authorizes — are
written more than once. `src/minions/autonomy/gates.py` evaluates the
merge gates in Python ("pure: inputs in, verdict out"); the HQ web app
carries its own gate and consent logic in `web/lib/autonomy.ts` and its
readers; the cost bounds live in `budget.evaluate()` and again in the
web chat route; the owner-answer grammar lives in the questions
resolvers. Each surface is a separate hand-written copy of the same
rule.

Copies drift. The HQ truth problem is partly this: two surfaces
computing "the same" verdict from the same records and disagreeing,
with no way to say which one is the rule. And every new ruling has to
land in every copy: Sidd's four rulings of Dec 31 (provider acceptance
counts as PROVEN, typed scoped merge asks supersede the prose rule,
crew undrafting its own PRs as a receipt, the 24h merge-grant cap)
each had to be expressed in the Python gates, the web gates and the
answer resolvers separately, and a ruling that lands in one copy only
is a bug that looks like a decision.

## What changes

- One decision table per decision domain, kept as data in the repo.
  The table is the rule. A generator produces exactly one Python
  module and one TypeScript module from it; both are pure functions:
  facts in, verdict plus machine-readable reasons out.
- Three domains in v1, in this order: (1) merge/notifier gate
  decisions, encoding the eleven gates and gate 11's route state from
  the merged #834 spec; (2) cost-cap bounds verdicts, consuming the
  bounds registry the atomic-admission spec (B2) defines — the
  registry stays the source for caps, windows and scopes, this change
  does not redefine a single bound; (3) owner-answer effects, encoding
  the #779/#834 A5 rule that only a typed, scoped, unqualified answer
  authorizes an effect and prose stays advice.
- The hard rule: once a domain is flipped, an effect in that domain —
  a merge dispatch, a gate pass that releases work, a paid admission —
  happens only on a verdict from the current table version, presented
  by the effect site itself.
- Each domain migrates shadow-first, mirroring B2: the policy verdict
  is computed and recorded in a separate shadow record next to the
  existing path's decision, disagreements are logged with both
  verdicts, and enforcement flips per domain only on Sidd's yes, with
  the old hand-written path deleted in the same change.

## Impact

Design only. This spec authorizes no implementation, no migration, no
settings change and no rule change: the v1 tables encode the rules
exactly as they stand after #834 and #839, and changing a rule's
meaning stays a separate decision taken through the normal gate.
Implementation is deferred until after the Jan 9–10, 2027 tester
weekend (Sidd, Dec 31: the canonical policy module is worth doing
after beta), and each domain's enforcement flip is separately
Sidd's to approve.

## Not in scope

- Rego, OPA or any external policy engine, and any runtime policy
  service. The modules are generated code, linked in-process.
- A database, stored policy state, or a settings UI for editing
  tables. Tables change by pull request, through the same review gate
  as a spec.
- Any domain beyond the three named above: cadence, enrollment,
  sprint planning, production release consent, provider routing and
  tenant-isolation checks stay where they are in v1.
- Computing the figures the verdicts judge. The policy module never
  computes committed spend (B2's shared rule does), never reads the
  ledger, and never redefines a bound, a gate or an answer's scope.
- Any change to a cap value, a gate's current meaning, or the Dec 31
  rulings themselves.
