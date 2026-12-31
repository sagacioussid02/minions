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

- [x] Migration `0039_war_room_cadence.sql`: `war_rooms.last_digest_at` /
      `last_replan_at`; `jobs.kind` accepts `war_room_replan`.
- [x] Re-plan on P0/P1 merge and on a blocker question: a `war_room_replan`
      job (own kind, so the weekly schedule is untouched), at most hourly.
      It plans while the sprint is in flight, never over a pending proposal.
- [x] Blocker questions carry `war_room_priority` (P1 when they block P0/P1
      work, else P2) and `war_room_id`.
- [x] Twice-daily digest at 08:00 / 16:00 in the project's timezone
      (manifest `timezone`, default UTC): shipped / blocked / needs you.
- [x] Blockers escalate at once with the owner action.
- [x] Expiry: the sweep records the end at the time box and tells the owner;
      the weekly cadence and P2 work simply carry on.
- [x] `minions cron war-room` for the founder's org-repo crons (founder
      re-plans come from the weekly planning cron, not the job queue).

## Chunk 4: Fan-out and the parking lot (D5, D6)

- [x] Plan items carry `files` (the repo paths they change); the war-room
      brief asks for them on P0/P1 items; refinement copies them to the task.
- [x] Parallel claims for independent P0/P1 items, within caps:
      `execute_approved` claims up to `MINIONS_WAR_ROOM_FANOUT` (default 3,
      max 5) P0/P1 tasks of a sprint per pass when their files are declared
      and disjoint; `max_runs`, the open-PR cap and the budget still apply to
      each run. Unknown files run alone.
- [x] Drive-by findings to the parking lot: the brief tells the crew to put
      them in P2; P2 tasks of the live room are not claimed and run once it
      ends; the Crew page lists them for 14 days after it ends.

## Chunk 5: Acceptance

- [x] Acceptance as an automated end-to-end test
      (`tests/test_war_room_acceptance.py`), through the real planning,
      refinement, execution, labelling and sweep code with the LLM and
      GitHub faked at their edges: declare; one planning cycle labels the
      proposal, its items, the tasks and the PRs (`minions:war-room-p0/p1`),
      with P0/P1 fanned out and P2 parked; a planted blocker is escalated,
      listed in the digest under Blocked and Needs you, and queues a
      re-plan; ending it brings back unlabelled planning and runs the
      parked P2 work.
- [ ] Live drill on the sandbox repo (spends a few dollars; run by hand).
- [x] Remove the `MINIONS_WAR_ROOM` flag: the banner, the declare form, the
      parking lot and both API routes are on for everyone (the form shows
      only when the tenant has a project to pick).
