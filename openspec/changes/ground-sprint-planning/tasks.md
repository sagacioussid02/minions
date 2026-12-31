# Tasks: ground sprint planning (#299)

## Chunk 1: Facts (D1, D5)

- [ ] `StackFacts` from `preflight/autodetect.py` on the profile's working tree.
- [ ] `GitHubClient.list_closed_issues(since=)`; profile `recently_closed`,
      `recently_merged` (21 days), `facts_partial`.
- [ ] `to_planning_context()` leads with the Facts section; signal summary
      names the stack and closed/merged counts.
- [ ] `_grounding_note` replaces `_dossier_grounding_note`.
- [ ] Tests: a Python repo with no manifests renders "Stack: python … no
      package.json"; a closed issue appears under Closed, not Open.

## Chunk 2: Grounding check (D2, D3)

- [ ] `crews/plan_grounding.py`: ref, stack and CI checks; pure functions
      over the plan, the facts and a ref lookup.
- [ ] Wire into the existing violations → one Manager retry; drop what
      still violates; skip with "nothing grounded to plan" when empty.
- [ ] `weekly_planning` records the skip with an activity event.
- [ ] Tests: replay the beta proposal shapes (npm CI on Python; "close
      #1" after #1 closed) → violation → retry → dropped or fixed; a bare
      mention of a closed issue passes.

## Chunk 3: Thin repos (D4)

- [ ] 2-item cap with a named file or fact per item when there are no signals.
- [ ] Test: a one-file repo gets at most 2 items.

## Chunk 4: Verify on our own sandbox repo

- [ ] Plan a dry run against a Python-only sandbox repo with a recently
      closed issue; confirm no npm terms and no closed-issue work. Never on
      a customer repo.
