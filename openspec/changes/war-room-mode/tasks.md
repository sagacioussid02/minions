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

- [x] `war_room_priority` on plan items, Decisions and Tasks. Stored in the
      existing JSON payloads (`decisions.payload` / `structured_plan`,
      `tasks.payload` with `war_room_id`), so no migration.
- [x] Planning brief carries the outcome; items labelled; `label_violations`
      feeds the one corrective retry; `enforce_labels` demotes P0s that don't
      mention the outcome and labels the rest P2.
- [x] GitHub: the engineer labels the PRs it opens `minions:war-room-p0|p1|p2`
      (this repo has no issue work queue, so PRs only).
- [x] HQ: chips on plan-item and task cards; banner P0/P1 open counts.
- Moved to chunk 3: Questions get their label when blocker questions do.

## Chunk 3: Cadence and escalation (D4)

- [ ] Re-plan on P0/P1 merge and on a blocker question.
- [ ] Blocker questions carry `war_room_priority` (P1 when they block a P0).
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
