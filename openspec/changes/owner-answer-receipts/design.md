# Design

## A1 — close release resolver (existing PR-C2 remainder)

The current close planning predicate already distinguishes verified receipt,
owner release, drained fallback, and in-flight hold. Keep that distinction and
all existing schedules. Replace prefix recognition with a full-match grammar
of explicit yes / release planning / go ahead / proceed and short politeness.
Anything conditional, ambiguous, contradictory, more than the accepted phrase,
negated, or an instruction to do other work cannot release. No model or guessed
CI evaluation. The exact same function is used by scheduler, worker and planning
stamp. The scheduler groups question rows by stored tenant/project, the worker
queries its exact tenant/project; mismatched row/payload status/project is not
evidence. Registry/tenant-scoped stores supply the planning caller. Require the
filed release marker, exact decision reference, matching project and actual
owner answer; a stale, withdrawn, automatic, wrong or conflicting question
cannot authorize. Existing valid bare affirmative responses still work. A
conditional response neither releases nor changes unrelated work; verified and
drained release paths retain their own evidence. Do not silently turn an old
question into a new permission. The scheduler's actual blocked outcome states when a scoped current owner
answer did not establish unconditional release; verified/drained release reasons
remain independent. No new question or mutation in A1. Preserve all bare legacy
affirmatives (`yes`, `y`, `release`, `released`, `approve`, `approved`, `go ahead`,
`proceed`, `ok`, `okay`) and explicit polite variants with whitespace/dash/comma
normalization; still full-match. Clarification is A2, not a hidden resolver action.
A2 entry criterion: a conditional/non-release answered card must provide a scoped
clarification/new answer path with an honest awaiting-authority reason, not leave
an answered card silently stuck. HQ's current Jobs summary does not yet render
this scheduler reason; the shared R-2 command must clear stale approval only on
an authorized new revision and A4 renders that same typed state. No old answer
reset or new UI in A1.

## A2 — one shared answer command and clarification episode

Extend the R-2 command, not a second endpoint/store. Resolve authenticated owner
and exact tenant, canonical project id, generation, question id and immutable
question revision; bind the question to exact decision/order/repo/PR/head/action
where relevant, never infer from display name. Legacy unknown cannot grant a new
effect. The command is transactional CAS on current status/revision and saved
authority; reject preview, stale, revoked, withdrawn or foreign requests. Default
crew judgment is distinct from explicit owner consent. Matching logical replay
returns its original acceptance receipt; competing answers never overwrite.
Override or reopen are separate typed actions with new revision and validity
checks; no automatic approval. Preserve original text and history. Recheck
current authority at consuming effect boundary, not merely command acceptance.

A2a defines the typed episode/acceptance contract in `questions.answer_episode`.
It uses a locked in-memory reference store only for tests; no live fallback or
entrypoint. A2b must place authority resolution, persisted binding, exact CAS and
append + question-row update in one PostgreSQL transaction; clients cannot supply
an Authority snapshot, and older writers must not overwrite a bound revision.
A2c wires the actual shared command and proves the current authorized target and
fresh-question deduplication. The first supported typed choice is unqualified
planning release (`release_now`) with no free text. Text may be conditional; it
is recorded as `answer`, not authorization. A subsequent context turn or
clarification invalidates any prior candidate authorization for future effects;
only a new explicit answer/reply can be considered. Historical accepted and
applied receipts remain independent, and the consumer still rechecks the latest
revision and authorization epoch before actual work. A clarification may be
asked only when two follow-up slots remain, leaving a slot for the owner's reply.
After the first follow-up, the final slot must be an explicit answer/reply:
owner context may not strand the owner without a way to re-answer.
No cap/reset, target proof or completed effect is inferred from the episode.

A2b1 adds strict-scope immutable binding and acceptance tables, and an unwired
PostgreSQL ledger transaction that locks current project then question, checks
current trusted authority before history/replay/CAS, verifies the whole bounded
chain and appends once. It cannot create bindings or project question state.
A2b2a makes acceptance append and the existing question-row projection atomic
under the same lock. The projection stores only a version/digest cursor;
legacy answer and approval fields carry no typed consent. A typed row is not
permission for the legacy release parser even if a stale writer put yes in it.
Refuse stale/missing/malformed projection rather than reconstruct it on read.
The actual choice, text, actor and time are in immutable acceptance history.
A2b2b must still implement trusted new filing, server-side current grant/target
resolver, DB-level legacy-writer fence and legacy sweep/withdrawal compatibility
before any activation. The current close question stores a display project and
decision id, not a canonical generation: never backfill that missing proof.
Only a durable authoritative target binding (T-2 where required) and strict
repo grant check can enable it. No new endpoint until those proofs and the
consumer are ready. Do not claim A2b alone provides the shared live command.

An episode has an immutable root question id and current answer revision, a
counter for **two total follow-up turns** after the original answer (owner context
or crew clarification), and a separate max-one crew clarification counter. A
clarification consumes one turn; the owner's response consumes another. Each
accepted turn has an immutable id/actor/time/text and predecessor revision;
concurrent writes and retries use CAS + logical idempotency. Owner context never
implicitly unwraps a conditional or changes a completed effect; a new explicit
answer is necessary for a new authorized effect. New information does not reset
the count. No extra email/paid/model loop. At cap, if the same work remains
blocked, the real consumer may file one new, linked question for its current
scoped blocker; unique lineage + incident/revision dedup prevents recursive
question spam. Unrelated work is not held. Existing answered records are
historical; don't fabricate revisions, follow-ups, effects or approvals.

## A3 — effect receipts at consumption, not acceptance

Use a durable append-only receipt store with tenant/project/generation, exact
question + answer revision + action identity, decision/order revision and
approval epoch if applicable, consumer and causal attempt key, observed/source
UTC time, typed disposition and evidence reference. Model IDs cannot stand in
for actual execution evidence. Enforce tenant isolation/RLS, composite scope
and a uniqueness constraint on logical consumer/effect identity, not a browser
idempotency token. Never infer consumption from question ANSWERED, logging,
notification dispatch, plan scan, or model prose.

* **waiting:** an answer revision exists but has no proven terminal effect;
  can include typed clarification/hold/uncertain reason. Missing or unreadable
  receipt data remains waiting/unverified (distinguish read failure in UI).
* **applied:** the owning consumer durably changed/released exactly the scoped
  work, with resolvable typed link (decision/replan/PR/run). For a close release,
  scheduler predicate alone is not proof: record the new durable planning
  action/decision that actually used that answer, with origin decision and
  exact version. A verified-close or drained bypass is not an owner effect.
* **could-not-apply:** a consumer actually evaluated/attempted and found a
  definitive typed cause (expired, stale, withdrawn, missing target, condition
  unsatisfied, etc.) with scope and proof. A transient read/unknown external
  result stays waiting; no invented terminal state.

For a local DB effect, write effect and receipt in the same transaction;
receipt failure cannot leave a committed 'applied' without proof. For an
external side effect, persist claim/outbox before call, fence/recheck scope and
exact revision, reconcile the exact target before retry on unknown result, then
write receipt from authoritative evidence. No new provider or GitHub actions
from receipt itself. Deduplicate repeated sweep/worker, separate acceptance
receipt and consumer effect proof, and record each distinct effect once. An
already-applied historical effect stays immutable if answer superseded; current
card shows current revision and historical receipt with its own revision. Never
credit cross-project or newer/older revision effects. Distinct consumers get
separate typed receipts; projection enumerates rather than picks an arbitrary
success. No runtime producer until the consumer can meet proof contract; start
with the close release, then explicit work-request/replan and other consumers
one by one. For per-order effects require T-2 persisted approval epoch/order
revision; K-5 learning and T-6 release retain their own evidence gates. No backfill
from historical prose.

## A4 — presentation last

Decisions card reads the authoritative question/answer/effect scope in one
consistent snapshot. Show deterministic copy and validated links, not model
text: answer accepted / waiting / applied (what changed) / could-not-apply
(why). Distinguish stale/read error and authoritative zero; no leak from another
project, unproven generation, revoked access or caller-controlled URLs. Display
cap and one scoped clarification if appropriate; present historical revisions
separately. Future R-1 room timeline consumes the same receipt as a read-only
recorded event, not a duplicate paid call or simulated persona, and collapses
replays. An owner free-chat message is never an answer or approval. No new
notifications unless existing policy independently warrants one.

## Rollout

A1 narrow safety repair is separately reviewable; A2–A4 require agreed spec and
independent review at exact heads. Migrations additive, explicit owner-approved
apply, old records parse safely, flags off until producers are verified. Deploy
no paid concurrency and change no existing cadence/approval/cap. Shadow/read-only
first; use a disposable bounded canary with two successive sprints and real
consumer evidence, not test-fixture-only claims. Stop/rollback by disabling the
new projection/consumers, never deleting historical receipts or weakening
existing gates. No assertion of beta readiness from this spec.
