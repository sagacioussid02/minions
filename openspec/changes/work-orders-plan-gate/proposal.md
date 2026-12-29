# Work orders + plan-time gate

## Why

The crew's plans are prose, and prose can be reinterpreted, padded, or simply
false — and nothing checks a plan against the repo before the engineer is
handed it. The evidence is from the tenant test projects' Sprint 0 plans and
hello-minions Sprint 24 (soul-problem discussion, Dec 24, 2026; Claude's
evidence pass over the product repo, the Neon DB and the tenant git refs):

1. **The plan named a function that doesn't exist.** ts-tally's Sprint 0 plan
   calls the export `splitEvenly` in 4 of its 9 items; `main` exports
   `splitEqually`. `crews/plan_grounding.py` checks issue refs, stack, CI
   existence, prior sprints and quoted file contents — never code symbols.
   Every PR built on those items either broke or renamed the public API to
   match the plan (PR #4's repairs renamed `splitEqually` → `splitEvenly`).
   8 of ts-tally's 9 items failed for plan-level reasons; only the
   formatMoney item (#3) is clean.
2. **The planner plans work the engineer is forbidden to do.** The engineer
   drops `.github/` paths (`crews/engineer.py:is_forbidden_path`), while
   grounding explicitly allows planning CI. hello-minions Sprint 24's two
   tasks were "Add baseline CI pipeline" (forbidden path, rejected) and a
   CONTRIBUTING change depending on it; both blocked, the sprint closed
   invalid with 0 merges. go-tally's "Pin Go 1.22 in CI" and ts-tally's
   "Audit CI pipeline" died the same way.
3. **The composition contract manufactures paperwork.** 
   `StructuredSprintPlan.validate_composition`
   (`models/sprint_plan.py`) requires ≥1 feature, tech-debt, ops and docs
   item and 1–2 bugs, so the planner pads: "Decide formatMoney contract
   (Decision Record before implementation)", "Audit API surface and lock
   it", "Verify branch protection", "Confirm tsc passes" — items whose
   deliverable is a document or a sign-off, which the claim check then
   rightly rejects until the task blocks. One ts-tally docs item states it
   exists to fill "the docs category requirement".
4. **The scope gate never fires.** The autonomy scope gate
   (`autonomy/gates.py`) passes "deferred: no planned scope recorded"
   whenever the planner left the plan item's `files` empty — which is the
   common case, because nothing requires the planner to record scope.

The owner's direction (Dec 24, 2026): a sprint item should be a **concrete
command** — a work order of a few points the agent cannot reinterpret:
**DO** (the imperative title) / **IN** (the files it may touch) / **DONE
WHEN** (checks that are verified, not claimed) / **NOT** (what is out of
scope). Claude's refinement, adopted here: concreteness isn't validity —
ts-tally's orders *were* concrete and false. The order must be **checked
against the repo before it is issued, and checked again after it merges**.

## What changes

- Plan items carry work-order fields: `symbols` and `adds_symbols`,
  a fixed-vocabulary `checks` list, and `not_paths` / `not_symbols`.
  The IN field already exists as `PlanItem.files` (#178 D5); this change
  makes it a required part of the order instead of an optional hint.
  Refinement carries the fields onto the Task (`payload["work_order"]`),
  next to the existing `payload["files"]`.
- Two new deterministic rules in `crews/plan_grounding.py`, feeding the
  existing one-corrective-retry-then-drop path in `crews/planning.py`:
  - **Symbol gate** — every symbol an item relies on must exist on the
    default branch, unless the item (or another item in the same plan)
    declares it adds that symbol.
  - **Executability gate** — an item is refused when its deliverable is
    on a forbidden path, is a sign-off, or is pure verification with
    nothing to change. Refused items are dropped at plan time like other
    ungrounded items; they never reach the engineer.
- The composition contract (`validate_composition`) is removed and
  replaced by the work-order contract: an item is well-formed when it
  records its scope and passes the gates. (Planning already skips the
  composition floor for small repos and owner-goal sprints; this removes
  it for the remaining path.)
- The order's `checks` are evaluated twice: at PR time against the PR
  head, and again on `main` after the merge. A post-merge failure is an
  owner-visible failure, never a silent pass.
- The autonomy scope gate consumes the order's recorded scope, and a diff
  that touches a `not_paths` path or removes/renames a `not_symbols`
  symbol is held with `minions:needs-approval`.
- A regression replay test replays the stored Sprint 0 plans (ts-tally,
  go-tally) and hello-minions Sprint 24 through the new gates and pins
  the verdicts the evidence demands.

Out of scope (sequenced later, separate changes): the delivery floor and
sprint timebox, the owner feedback loop, KPI steering, per-role learning,
the category-versus-diff rule, and PR retitle detection.
