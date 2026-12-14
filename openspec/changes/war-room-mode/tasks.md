# War Room mode — tasks

Each chunk is one PR, based on main.

## Chunk 1: The record, declare/end, the banner (D1, D6)

- [x] Migration `0038_war_rooms.sql`: table, one active per tenant, RLS,
      `minions_app` grant.
- [x] `war_room/` store (JSON + Postgres + factory); `is_live(now)`.
- [x] CLI: `minions war-room status | declare | end`.
- [x] Web: read the live war room; `POST /api/war-room` (declare) and
      `POST /api/war-room/end`, tenant-scoped, validated.
- [x] HQ: banner on every console page; declare form on the Crew page; both
      behind `MINIONS_WAR_ROOM=1`.
- [x] Tests: store round trip and the one-active rule, expiry, the API
      validation, the banner and the form.

## Chunk 2: Priority labels (D2, D3)

- [ ] Migration: `war_room_priority` on decisions/questions/tasks.
- [ ] Planning brief carries the outcome; items labelled; the P0 check.
- [ ] GitHub labels on issues and PRs.
- [ ] HQ: chips on cards; banner P0/P1 counts.

## Chunk 3: Cadence and escalation (D4)

- [ ] Re-plan on P0/P1 merge and on a blocker question.
- [ ] Twice-daily digest: shipped / blocked / needs you.
- [ ] Blockers escalate immediately with the owner action.
- [ ] Expiry sweep records the end; P2 resumes.

## Chunk 4: Fan-out and the parking lot (D5, D6)

- [ ] Parallel claims for independent P0/P1 items, within caps.
- [ ] Drive-by findings to the parking lot; shown after the war room ends.

## Chunk 5: Acceptance

- [ ] Declare on a test repo; within one planning cycle every new artifact
      carries the right label in HQ and GitHub; a planted blocker reaches the
      owner digest in the same cycle; ending it restores the weekly cadence.
- [ ] Remove the `MINIONS_WAR_ROOM` flag.
