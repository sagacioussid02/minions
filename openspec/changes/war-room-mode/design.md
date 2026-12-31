# War Room mode — design

## D1. The record

One `war_rooms` row per declaration (migration `0038_war_rooms.sql`):
`id`, `tenant_id` (UUID, RLS like every tenant table), `project`, `outcome`,
`ends_at`, `status` (`active` | `ended`), `declared_by`, `created_at`,
`ended_at`, `end_reason`.

- **At most one active war room per tenant** (partial unique index on
  `tenant_id WHERE status = 'active'`), per the v1 scope.
- **Live** means `status = 'active' AND ends_at > now()`. An expired time box
  needs no sweep to stop the war room: every reader checks `ends_at`. A
  later sweep marks it `ended` with `end_reason = 'time box ran out'` for the
  record (chunk 3).
- Python follows the store pattern: `war_room/store.py` (interface + JSON),
  `store_postgres.py`, `store_factory.py`. The web reads and writes the
  table directly, tenant-filtered, like every other HQ mutation.

## D2. Priority is its own field

Decisions already carry `priority: p1 | p2 | p3`, derived from the
requesting role. War-room priority is a different axis (relation to the
declared outcome), so it gets its own field, `war_room_priority: p0 | p1 |
p2 | null`, on Decisions, Questions and Tasks. It is stamped at creation
(like `tenant_id`, PR #176 discipline) and never inferred later: work created
outside a war room stays `null`. The GitHub label is derived from it.

Storage: Decisions and Tasks already persist a JSON payload, so the field
lives there (Tasks also record `war_room_id`, which the banner counts by);
no column or migration is needed. Questions take the field in chunk 3,
with blocker escalation.

## D3. Who labels

The planning crew, when a war room is live on its project, gets the outcome
in its brief and labels each item it proposes: P0 if it delivers the
outcome, P1 if it unblocks a P0, P2 otherwise. A deterministic check refuses
a plan whose P0 items don't mention the outcome's subject, so labels can't
be handed out freely. P2 items are filed but not executed while the war room
is live.

## D4. Cadence

While live: a planning job is queued on every merge of a P0/P1 PR and on
every new blocker question (deduplicated per hour), instead of the weekly
tick; the digest job runs at 08:00 and 16:00 in the owner's timezone. The
weekly schedule is untouched, so ending the war room restores it with no
state to unwind.

Implementation (chunk 3): one war room sweep runs after every worker pass,
under an advisory lock, next to the question sweep. It ends expired rooms,
labels and escalates blocker questions, queues `war_room_replan` jobs
(hourly dedupe key plus `last_replan_at`) and sends the digest when the
latest 08:00/16:00 slot is newer than `last_digest_at`. A blocker is a
question tied to a P0/P1 task's PR or a P0/P1 sprint. The project's
timezone comes from its manifest's `timezone`, defaulting to UTC.

## D5. Fan-out

`execute_approved` claims up to N (default 3) independent P0/P1 items at once
for the war-room project, where independent means no shared files in the
plan. Spend caps apply to the sum.

Implementation (chunk 4): plan items gain an optional `files` list, which
refinement copies onto the task. The first claim is the highest-priority
task; another P0/P1 task joins only when it and every claimed task declared
files and none overlap (a directory overlaps the paths under it), so
unknown files fall back to the serial queue. The runs happen in one pass
(each opens its own draft PR on its own branch). `max_runs`, the open-PR
cap and the per-run budget check still apply to every claim. P2 tasks of
the live room are the parking lot: not claimed while it is live, run in the
normal cadence once it ends, and listed on the Crew page.

## D6. UI

- **Banner** (every `/hq` and `/admin` page): outcome, project, time left,
  P0/P1 counts, and an "End" control for the owner.
- **Declare**: a form on the Crew page (project, outcome, time box of 24 h,
  48 h, 72 h or 7 days).
- **Labels**: P0/P1/P2 chips on Sprint and Decisions cards.
- **Parking lot**: a list on the Crew page, shown after the war room ends.

Until the crew honoured a war room (chunks 2–4), declaring one sat behind
the web flag `MINIONS_WAR_ROOM=1`, so beta users never saw a control that
did nothing. Chunk 5 removed the flag.
