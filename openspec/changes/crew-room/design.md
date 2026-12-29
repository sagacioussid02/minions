# Design: Crew Room (#752)

## Principles

- **A view, not a store.** Every line in the room is derived at read time
  from a record that already exists: `activity_log` events, tasks, questions,
  decisions, meetings, the pinned knowledge baseline, lessons and initiative
  suggestions. If the source record is gone or unreadable, the line is gone
  or says so; the room never holds a copy that could disagree.
- **Voice is attribution, not invention.** A line is "spoken" by the seat
  that recorded the event. Its words come from a fixed template per event
  kind filled with the event's own facts, never from a model call per line.
- **Scope is exact.** Every line, card and answer is bound to canonical
  tenant id, project id, generation, sprint, decision and order where the
  source has them. A line with a missing binding is shown as unbound and
  never joined by name.

## R-1. Timeline

- Source: `activity_log` rows for the project (tenant-scoped by RLS), plus
  the task, question and decision records they reference.
- Each line: seat (role and display name), what happened, when the source
  says it happened, when it was last observed, and links (run, PR, check).
- Kinds in V1: job started, PR opened, CI changed, review changed, merged,
  blocked, question asked, question answered, suggestion made, lesson
  recorded, sprint planned, sprint closed.
- Routine sweeps with no change collapse into one "checked N times, nothing
  new" line per window.
- Completed and last-observed are separate: a job that started and was never
  seen finishing reads "last seen running at …", never "done".
- Paging and a fixed window; the room never loads unbounded history.

## R-2. Inline scoped answers

- An open question addressed to the owner shows inline with the same answer
  form as Decisions, and posts to the same answer record.
- The answer is bound to the exact question id, its tenant and project, and
  the question's version (a re-asked or edited question is a new version).
  A stale card (answered elsewhere, re-asked, withdrawn) is refused with a
  plain reason and the current card.
- Each answer carries an idempotency key from the card; two tabs, a
  reconnect or a double click apply it exactly once.
- Depends on the #749 ruling-authorization repair: before any answer or
  default is applied, the tenant, project, repo, task, decision, question and
  version must match, and a missing, moved or unreadable head never routes or
  clears a hold.

## R-3. Crew voice from real sources

- A seat's context in the room is: its role; the facts of the pinned
  baseline that its seat reads (#750 K-3), quoted with their ids; its current
  lessons (K-5, visible only within the same tenant, project and
  generation); and its open initiative suggestions.
- Suggestions appear as items with their source signals and their tier
  (`auto`, `default_yes`, `owner`). Acting on one goes through the existing
  initiative and approval paths; the room only links.
- When the owner writes to the room, the reply path is the existing agent
  chat, given only this seat's sourced context and the owner's message. It
  rides the existing cost ledger and caps. Its reply is labelled as a reply,
  never as a recorded event.

## R-4. What the room never does

- No approval, merge, hold release, budget or cap change, autonomy change or
  destructive action from a room message. The formal card is shown inline
  and linked; only its own control counts.
- No new execution scheduler; a room message never starts, stalls or
  re-orders work. Work continues when the owner is absent.
- No chat-only state: closing the room loses nothing.

## Failure behavior

- An unreadable source shows its line as unavailable, never as an empty
  success.
- An answer that cannot be bound exactly is refused, never applied
  approximately.
- Another tenant's events are never visible, whatever the URL.
