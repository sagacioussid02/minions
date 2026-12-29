# Design: Crew Room (#752)

## Principles

- **A view, not a store.** Every line in the room is derived at read time
  from a record that already exists: `activity_log` events, tasks, questions,
  decisions, meetings, the pinned knowledge baseline, lessons and initiative
  suggestions. If the source record is gone or unreadable, the line is gone
  or says so; the room never holds a copy that could disagree.
- **Voice is attribution, not invention.** A line is "spoken" only by the
  seat that actually acted. A job, the system or a GitHub event is shown
  under a fixed, attributed system label, and an observer is never shown as
  the actor; no persona is invented when the actor is absent. Its words come
  from a fixed template per event kind filled with the event's own facts,
  never from a model call per line.
- **Scope is exact.** Every line, card and answer requires a proven tenant
  id, canonical project id and generation; an event without them never
  reaches a room. Only an optional sprint or order that is unavailable is
  labelled unbound. Nothing is ever joined by name.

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
  plain reason; the current card is shown only if the caller is authorized
  to see it, and a generic refusal otherwise.
- Each answer is applied once per logical question revision and action: an
  identical replay from two tabs, a reconnect or a double click returns the
  first receipt, and a different or stale answer is refused with no write.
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

## Amendments from Dot's review of #778

### R-1: scope and provenance, not a name filter

- Today `listRecentEvents` filters by tenant and project *name*, and an
  activity event carries no canonical project id or generation. A row whose
  project or tenant cannot be proven is not shown in any room: labelling it
  "unbound" is not enough. Only an event proven to the canonical project
  and generation is shown; within that, a missing sprint or order is shown
  as unbound. No historical identity is ever synthesised from today's name.
- The server resolves the signed-in member, the project and the grant, and
  checks every source join. Caches, polling, cursors and links are scoped
  the same way. The founder preview is read-only.
- Actor, subject and observer are distinct: a job system or a GitHub event
  is not the engineer speaking. With no actor, the line carries a fixed
  attributed system label, never an invented persona.
- Lines are deduplicated by their typed source receipt or event id, keep
  source and observed times apart, and page by a stable cursor and
  watermark that survives a reconnect and out-of-order arrival. Only
  genuine no-change events collapse; a failure, question or action is never
  hidden.
- Links go only to allow-listed exact repos and resources. Credentials,
  personal data and restricted evidence are redacted; text is escaped,
  never rendered as raw HTML or passed on as instructions.

### R-2: one shared, exact answer command

- The current answer route accepts only a question id and an answer,
  updates by tenant and id (including dropped and decided questions) and
  then dispatches the request workflow. It pins no version, scope or head
  and has no idempotency key, so it is not reused as is.
- Decisions and the room share one new transactional answer command. It
  takes the current session's owner (not the preview), checks the exact
  tenant, canonical project, generation, repo, decision, task, question,
  version, action and head that apply, the current allowed state and the
  permission, and then compares-and-sets. The answer and its action
  receipt (with an outbox for the resume) are written atomically.
- One logical identity covers tabs rendered independently and retries. The
  same answer replayed returns the earlier receipt; a different answer, or a
  stale, withdrawn or revoked question, writes nothing and has no side
  effect. Only an explicit, separate owner reopen card may use the existing
  correction path. An uncertain downstream dispatch is reconciled under the
  receipt, never sent twice blindly. A card the caller may not see answers
  with a generic forbidden.
- R-4 is refined: a free chat message never starts work, while a typed,
  authorized answer may resume only the work it unblocks, through the
  existing execution path. Unrelated work is independent.

### R-3: grounded replies and their cost

- The existing persona chat is not the model for the room. The room may
  reuse its provider, thread and storage plumbing, not its prompt: today it
  parses a project name from the agent id, builds context from older
  dossier and memory, and turns a caller's context note into the system
  prompt.
- The server binds the real current roster seat, the canonical room and
  generation, versioned knowledge and lesson references, and authorized
  exact work receipts. Thread history is scoped (no old-generation,
  restricted or corrected memory). Client-supplied evidence or identity is
  ignored; repo and chat text are untrusted data.
- Replies cite what was presented and keep observation, unknown and
  suggestion apart from action. A reply never claims an action it has no
  receipt for ("I contacted Vera", "I'll report in an hour"). V1 says
  plainly that meetings and steering are not available yet and links the
  formal path.
- Provider calls happen only on an explicit owner turn, with bounded
  context and output: none for polling, retry, reconnect, absence or an
  event. The current chat cap reads 0 on error, its preflight is not
  atomic, cost recording is best effort and a fallback provider can charge
  again. R-3 does not extend these: a paid reply needs a durable,
  exact-scope, idempotent message claim plus cost admission and
  reconciliation (including fallback), reusing #166 and T-2. An unreadable
  tenant or global cap blocks the paid reply only; reading the room
  continues. No second cap or ledger.

### Phasing

- R-1, the read-only timeline, ships once this spec is green.
- R-1 is independent. R-2 depends on the shared answer command above (#760 is already merged). R-3 stays dark until K-1, K-5 and a safe paid claim are proven.
- R-3 depends on the #750 baseline, K-5 scoped retrieval and #166
  admission, and stays unavailable until those are proven.
- The room never jumps ahead of meaningful sprint delivery, and never
  adds a second knowledge store.
- V2 (real meetings with minutes and actions, and bounded steering with an
  impact preview) is still required for the owner's full ask; V1 does not
  complete it.

## Failure behavior

- An unreadable source shows its line as unavailable, never as an empty
  success.
- An answer that cannot be bound exactly is refused, never applied
  approximately.
- Another tenant's events are never visible, whatever the URL.
