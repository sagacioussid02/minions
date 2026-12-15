# Design: ground sprint planning (#299)

## D1. Facts in the profile

`onboarding/profile.py` gains:

- `stack: StackFacts` from `preflight/autodetect.py`, run over the working
  tree `build_profile` already resolves. Fields:
  - `kind`: `python` | `node` | `go` | `unknown`;
  - `run_hint`, e.g. `python hello.py` (from a single entry-point script),
    or a package script;
  - `manifests_present` and `manifests_absent`, from a fixed list:
    `package.json`, `requirements*.txt`, `pyproject.toml`, `go.mod`.
- `recently_closed: list[IssueRef]` and `recently_merged: list[PrRef]`, for
  the last 21 days, from `list_closed_issues` (new, mirrors
  `list_open_issues`) and the existing `list_merged_pull_requests`.
  Fetched only when a GitHub client is present. A failed fetch leaves the
  lists empty and sets `facts_partial = True`; it never stops planning.

`to_planning_context()` puts a `## Facts (current, outrank memory and
guidance)` section first:

```
- Stack: python. Run: `python hello.py`. No package.json, no requirements.txt, no pyproject.toml.
- CI configured: no.
- Closed in the last 21 days: #1 "Add a CONTRIBUTING.md" (closed by PR #4).
- Merged in the last 21 days: PR #7 "README: prerequisites and usage", PR #4 ...
- Open issues: none.
```

`_conversation_signal_summary` adds the stack and the closed and merged
counts. A repo whose only facts are "python, 1 file, no issues" says so.
It does not say "no strong signals".

## D2. Grounding check (deterministic)

New `crews/plan_grounding.py`:

```python
def grounding_violations(plan: StructuredSprintPlan, facts: Facts, lookup: RefLookup) -> list[Violation]
```

For each item (title, why, done_when):
- **Issue and PR refs.** Every `#N` and `PR #N` is resolved:
  - first against the profile's open, closed and merged lists;
  - otherwise through `lookup` (one GitHub call per unknown number, cached
    per run).

  If an item plans to close, fix, ship or finish an issue that is already
  closed, or treats a merged PR as pending, that's a violation:
  `item "<title>": #1 is closed (PR #4, Dec 9)`. A number GitHub doesn't
  know is a violation too.
- **Stack terms.** A per-stack word list, matched on word boundaries:
  - node: `npm`, `package.json`, `node_modules`, `yarn`, `pnpm`, `jest`;
  - python: `pip`, `pytest`, `pyproject`, `requirements.txt`, `poetry`;
  - go: `go.mod`, `go test`.

  A term from a stack the repo isn't is a violation. Proposing to *add* a
  manifest of the repo's own stack is allowed ("add requirements.txt" on a
  Python repo). The `unknown` stack skips this check.
- **CI claims.** "CI is live" or "the CI check passes" when
  `has_ci` is false is a violation.

## D3. Where it runs

`planning.py` already collects `composition_violations` and makes one
corrective `_retry_manager_synthesis` call. Grounding violations are added
to the same list, with the facts block in the retry prompt. After the
retry:

- items that still violate are removed from the structured plan;
- the rationale gets `Dropped N ungrounded item(s): ...`;
- if the plan has no items left, `run_planning_crew` returns a skip, not a
  Decision. `weekly_planning` records `status="skipped"` with reason
  `nothing grounded to plan` and an activity event, so HQ shows why there's
  no sprint.

The checker needs no LLM call. Its GitHub calls go through the same client
`build_profile` uses.

## D4. Thin repos

If the signal summary is empty apart from the stack, the Manager prompt
says: "at most 2 items; each names the file or fact it changes". The
validator enforces the cap as a composition rule. For these repos the
cap overrides the #180 composition floor, so the floor can't force
invented items back in.

## D5. Grounding note

`_dossier_grounding_note` is renamed `_grounding_note` and always says what
was used:
- `grounded in the repo profile at <sha> (facts complete | partial); dossier: ok@<sha> | stale | none`;
- plus `Dropped N ...` when D3 dropped items.

## Risks

- **False positives on `#N` in quoted text** ("unlike #12, ..."). The check
  only fires when the item *plans action* on a closed or merged ref (verbs:
  close, fix, ship, finish, resolve, complete, implement, land). Bare
  mentions pass.
- **Stack detection is wrong for mixed repos.** `kind` comes from
  autodetect's precedence, but the word list accepts terms from *every*
  stack whose manifest is present. Only absent stacks are flagged.
- **Fewer, smaller sprints.** That's the goal. An empty week is reported,
  not hidden.
