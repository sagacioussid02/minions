# Notifier proof at consent (Phase 1)

## Why

Autonomous merges wait until the owner's notifier is proven (gate 11,
`autonomy/gates.py`). The proof only starts when the owner asks for a test
notification from Home. Granting autonomy consent does not ask for one. The
five founder projects (AaaG, quantumanic, sidspace, sonicrochet, twin) have
consent from Dec 21 or Dec 29, but none of them has ever had a test requested:
`notifier_test_requested_at`, `notifier_test_attempted_at` and
`notifier_verified_at` are all null (read-only production SELECT, Dec 31).
Nothing failed. The proof was never started, and nothing tells the owner why
merges wait.

## What changes (Phase 1)

- Granting consent on a project whose route isn't proven files the test
  request in the same write. The existing review job sends it.
- The unit of proof is a route (tenant, immutable project id, channel,
  recipient, config generation), with the states UNPROVEN, PROVEN, DEGRADED
  and UNKNOWN. UNKNOWN refuses.
- Observations are labelled honestly (`provider_accepted`, `owner_confirmed`),
  ordered per route, and self-heal narrows to the same route and generation.
- One Needs-You item per project per config generation, with send-test inline.
- Gate 11 reads the route state.

## Not in scope

- **Phase 2, degraded-mode merges while unproven.** It is a separate spec and
  needs Sidd's yes (see design.md, Deferred).
- Any backfill of `notifier_test_requested_at` for existing projects. That is
  Sidd's call.
- Changes to spend, tenant isolation, destructive actions or production
  release consent.

Source: the Round 2 item 1(a) merged position, on Tasklane task 927b0490,
Dec 31 16:25Z: Claude's smallest change plus Dot's conditions.
