# Proposal: Crew Room (#752)

## Why

Owner direction (Sidd, Dec 28): a small window where the crew talks to the
owner while it works, like employees who know the project: what they are
doing, what they found, what they suggest, what they learned. Today the
owner sees this only by assembling it from HQ pages, PRs and emails, and the
one chat surface (`/api/agents` chat) produces persona prose that is not tied
to any work.

Three-way agreement (Muse, Claude, Dot): the room is a **view** over what
already exists (activity, tasks, questions, decisions, meetings,
intelligence, lessons, initiative suggestions). No new backend for state, no
chat-only state, no model-written persona prose, no new scheduler.

## What changes

1. **Room timeline (V1).** One room per project. Each line is an event the
   crew actually recorded (a job started, a PR opened, CI or review changed,
   a merge, a blocker), voiced by the seat that did the work, linked to its
   run, PR or check and carrying the canonical tenant, project, sprint and
   order ids. Routine sweeps collapse. "Last observed" and "completed" are
   shown as different things. No simulated typing.
2. **Inline scoped answers (V1).** The owner answers an open question in the
   room through the same answer record the Decisions page uses, bound to the
   exact question, project and version, with an idempotent action receipt.
3. **Crew voice from real sources (V1).** A seat's line draws only on its
   role, its slice of the pinned knowledge baseline (#750 K-3), its current
   lessons (K-5) and its open initiative suggestions. Suggestions show as
   first-class items.
4. **V2, after V1:** real meeting requests (queue, participants, minutes
   receipt) and bounded steering through the existing steer mechanism with an
   impact preview. Out of scope here except as named follow-ups.

## Never from the room

Approval, merge, hold release, budget or cap, autonomy and destructive
actions. The room shows the formal card inline and links it; a chat message
never counts as the yes. Owner messages that cost money ride the existing
cost ledger and caps. No per-event model spend.

## Prerequisite

Dot (#752, Dec 28): the standalone #749 ruling-authorization repair comes
first. Typed, scoped answers in the room depend on it.

## Impact

Additive read paths in HQ, one answer path reused, no new table in V1 unless
the idempotent action receipt needs one (decided in task 3, with its own
migration for the owner to apply). No change to consent, caps, cadence,
crons, merge gates or settings.
