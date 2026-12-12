# Question deadlines — design

## Today

- `QuestionRecord` (`models/question.py`) has the statuses `open`,
  `escalated`, `answered`, `cancelled` and `withdrawn` (legacy). Rows live in
  `questions (id, project, status, target_role, created_at, payload JSONB,
  tenant_id)`. Every other field is in `payload`.
- `escalate_question()` sets `escalated` and sends one email. Nothing reads
  `escalated_at` afterwards.
- Who asks today:
  - the planning PO asks product questions ("primary target user segment?");
  - `pr_review_loop` escalates a PR after two rounds of requested changes;
  - `pr_owner_sweep` escalates stuck PRs.
- The scrum (`scheduled/scrum.py`) turns every open or escalated question into
  a blocker. Its next action is the fixed text "Product Owner or PM should
  answer open questions".

## D1. Lifecycle and clocks

The PO owns every blocker it can see: escalated questions and scrum blockers
alike (D6). It always asks the owner first and nudges on a fixed cadence.
Only when the owner stays silent does it decide, and how it decides depends
on the risk (D4).

```
open ──► asked (owner emailed) ──► nudged 24h ──► nudged 72h ──► judged at 96h
                                                                 ├─ low / medium ─► decided   (PO, owner informed, overridable)
                                                                 └─ high ────────► escalated to the CTO
                                                                                    ├─ CTO finds a lower-risk step ─► decided
                                                                                    └─ owner asked ─► nudged 24h ─► nudged 72h
                                                                                                         └─ no answer ─► dropped (owner informed)
owner answers at any point ─► answered
any state ─► withdrawn (moot: its PR or Decision settled, or a duplicate)
```

New statuses: `asked`, `decided` and `dropped`. `withdrawn` becomes a status
the current code writes again. `questions.status` is TEXT with no CHECK
constraint, so no migration is needed for these.

New payload fields:

| Field | Meaning |
|---|---|
| `asked_at`, `nudges_sent`, `last_nudged_at` | the email clock; nudges are idempotent |
| `decide_at` | when the PO judges it |
| `risk` | `low`, `medium` or `high`, as the judge scored it; why goes in `risk_reason` |
| `authority` | who holds it now: `po`, `cto` or `owner` |
| `meeting_run_id` | the meeting that decided, escalated or dropped it |
| `decision`, `decision_rationale`, `devils_advocate`, `judge_verdict` | the record (D4) |
| `withdrawn_reason`, `dropped_reason` | why it closed without an answer |

Clocks (defaults, set by environment):

| Step | When | Variable |
|---|---|---|
| Ask the owner | when the PO takes the question | — |
| Nudge 1 | +24 h | `MINIONS_QUESTION_NUDGE_HOURS` = `24,72` |
| Nudge 2 | +72 h | (same variable) |
| PO judges | +96 h | `MINIONS_QUESTION_DECIDE_AFTER_HOURS` (96) |
| High risk: owner nudges after escalation | +24 h, +72 h | (same as above) |
| High risk: dropped | +96 h after the owner was asked | (same as above) |

Each nudge says what the PO will do if you stay silent. For example: "the
PO decides on Dec 14", or "this is high risk: it's dropped on Dec 14 unless
you answer". `open` questions aimed at a role that stay unanswered for 24 h
move to the PO's bucket and start the clock. That's what strands the two
October PO questions today: they were never asked.

## D2. The question sweep (deterministic, no LLM)

A worker-pass step, like the incident sweep. It runs under an advisory lock
(`hashtext('minions_question_sweep')`) across every tenant, at most once
every 15 minutes. For each live question it takes the first rule that
applies:

1. **Moot?** The question is withdrawn, with its reason, when:
   - its `related_pr_url` PR is merged or closed;
   - its `related_decision_id` was rejected or timed out (an executed
     Decision shipped without the answer, so its question still stands);
   - an older live question in the same project has the same normalized text.
2. **Role question unanswered for 24 h** → into the PO's bucket; ask the
   owner.
3. **A nudge is due** → send it.
4. **`decide_at` passed** → enqueue one `po_judgment` job. The dedupe key is
   the question id plus its authority, so a second sweep can't queue it
   twice.
5. **High risk, owner silent past the clock** → `dropped`. Work that
   depended on it is cancelled or parked, and the owner is told.

Each transition writes an `activity_log` row: `question_withdrawn`,
`question_asked`, `question_nudged`, `question_judgment_queued` or
`question_dropped`.

## D3. Risk, and who may decide

The **judge** scores risk with a fixed rubric. The PO never scores its own
proposal.

| Risk | What it covers | Who decides |
|---|---|---|
| low | reversible within a sprint, no money, no data, no user-visible contract; e.g. closing a stale PR, picking between two small UX options, deferring a nice-to-have | PO, automatically |
| medium | reversible but costs real work or changes scope; e.g. narrowing a feature, choosing a launch data source among planned ones | PO, automatically, with an individual email |
| high | money, credentials, legal or licensing, security, data deletion, the safety rules or protected paths, the charter's goals or target users, anything not reversible | never the PO: CTO, then the owner |

Two rules are fixed:
- Anything matching the owner-only patterns (money, budget, price, payment,
  credential, secret, token, password, license, legal, contract or terms; a
  protected path) is `high` before any model runs.
- The judge can raise the PO's risk, never lower it.

## D4. The judged meeting

`po_judgment` is a new job kind. It's tenant-scoped, durable, retried, and
its cost goes to the tenant's budget. Migration `0037` extends the
`jobs.kind` CHECK. It is one meeting with three seats, written as an
`agile_rituals` row with `ritual = "judgment"` so it shows in Meetings.

1. **PO proposes.** Input:
   - the question, its context and the related PR or Decision, with their
     current state;
   - the charter and dossier excerpt;
   - the current sprint and open PRs;
   - the last three answers the owner gave in this project;
   - the PO's learning notes, including past overrides.

   Output: `{decision, rationale, alternatives[], reversible, follow_ups[]}`.
2. **Devil's advocate challenges.** It reuses the planning crew's
   `crews/devils_advocate.py` persona. It gets the PO's proposal plus the
   project's *current state*:
   - charter goals;
   - sprint progress;
   - open and failing PRs;
   - open incidents;
   - budget left this month;
   - other open questions.

   It answers one question: does this decision make sense for where the
   project is now? Output: `{objections[], verdict: support|revise|oppose,
   strongest_objection}`. On `revise`, the PO gets one revision round with
   the objections.
3. **Judge rules.** This is an LLM-as-judge: a separate call with a fixed
   rubric and no stake in the proposal, at the Principal tier. Input: the
   question, the proposal (revised if there was a round), and the devil's
   advocate's objections. It scores:
   - risk, per D3;
   - whether every serious objection was answered;
   - whether the decision fits the charter and the owner's past answers.

   Output: `{risk, risk_reason, objections_answered: bool, verdict:
   decide|escalate, reason}`.
4. **Outcome:**
   - `low` or `medium`, objections answered, verdict `decide`: the question
     is `decided` and the follow-ups go out through the normal gates.
   - `high`, or verdict `escalate`, or the devil's advocate still opposes:
     the PO drops it from its bucket and it goes to the CTO (D5).

Follow-ups never get around the gates. Decisions still need approval unless
policy auto-approves them. A meeting never merges a PR or approves a
Decision.

**PR-loop questions** ("reviewers still requesting changes after 2 rounds")
have these low-risk options:
1. one more engineer round, with the reviewers' points summarized;
2. narrow the PR;
3. close it with a note. This is the default when the PR is over 30 days old
   with no commits in 14 days.

**Cost:** three to four calls, about $0.10–0.40 per meeting. The caps are
$0.75 per meeting and $3 a day per tenant (environment variables). Past the
daily cap, meetings wait. Tenant meetings skip the free fallback tier, which
may train on prompts, unless `MINIONS_CHAT_FREE_FALLBACK=all`. That's the
same rule as the web chat (#285).

## D5. Higher authority, the owner, and dropping

- **The CTO** gets the high-risk question with the full meeting record. It
  has one job, so it is one call:
  - find a lower-risk step that unblocks the work, then re-judge it with the
    same rubric. Example: "ship with text-only ingestion behind a flag;
    decide on PDF later". If the judge scores the step `low` or `medium`, it
    is `decided`, attributed to the CTO.
  - otherwise, write the owner a recommendation: the options, the crew's
    pick, and what each would cost.
- **The owner** gets the recommendation as a question with the same nudges
  (24 h, 72 h). The email says it will be dropped if unanswered.
- **Dropped** after 96 h with no answer. The question closes as `dropped`.
  Follow-ups that haven't started are cancelled, and dependent tasks are
  parked so they stop blocking scrums. The owner gets one email: what was
  dropped, what that leaves undone, and how to reopen it (HQ "Reopen").

## D5b. Telling the owner, and learning

- **Every decision tells the owner.** A `medium` decision gets its own email.
  `low` decisions go into one daily digest, so a busy week doesn't send ten
  emails. The email has the decision, the reasons, the devil's advocate's
  strongest objection and how it was answered, the judge's risk call, and a
  link to the meeting.
- **Override** works any time from HQ, or by replying `OVERRIDE <answer>`
  where inbox replies are configured. An override restores the owner's
  answer, cancels follow-ups that haven't started, and re-queues planning.
- **The PO learns.** Each outcome becomes an agent-learning record for the PO
  (and the judge's calibration notes):

  | Outcome | Learning record |
  |---|---|
  | decided and its follow-ups landed | `kind="pattern"` |
  | overridden by the owner | `kind="correction"`, with the owner's answer |
  | follow-up reverted, or an incident traced to it | `kind="risk"` |

  The next meeting's PO and judge prompts include the project's recent
  corrections. So a decision the owner overrode twice is scored at least one
  risk level higher next time.

## D6. Scrum blockers get owners

`scrum._next_actions` stops emitting "PO or PM should answer…". Each blocker
gets an owner and a date instead:

| Blocker | Next action |
|---|---|
| question | "<PO> asked you on <date>; decides on <decide_at> unless you answer" |
| high-risk question | "with <CTO / you>; dropped on <date> if unanswered" |
| dropped or parked work | not a blocker; listed once under "waiting on you" |
| PR with failing CI | "<PR owner> is on it (retry N of 2)" |
| PR with changes requested | the same; past the limit, it becomes a PO question |

A scrum blocker that isn't a question (e.g. "PR #N stuck in review for 3
weeks") becomes a PO question automatically, so the same clock applies. A
blocker that appears in three scrums in a row skips the remaining nudges: the
PO judges it on the next pass.

## D7. HQ

- **"Needs you":** gains a questions tile, e.g. "3 questions · the PO decides
  the next one Dec 14 · 1 high-risk drops Dec 15". It links to the questions
  inbox.
- **Questions inbox:** shows each question's clock, nudges, risk and
  authority. For decided questions it shows the meeting record with an
  Override button; for dropped ones, a Reopen button.

## D8. The one-time backlog triage

A `minions questions triage [--apply]` CLI command runs the D2 sweep over the
backlog. It's a dry run by default. With `--apply`:

1. Moot questions are withdrawn. Expected: most of the 30-odd PR-loop
   escalations, since their PRs merged or closed months ago.
2. The rest enter the PO's bucket with `asked_at = now`, so the normal
   24 h and 72 h nudges apply. The first ask is ONE digest email, not 40.
   Each entry has the PO's likely call and the judge's provisional risk.
3. At the deadline, meetings run at most 5 a day per tenant, to keep spend
   and noise flat.

## Risks

- **The PO decides something the owner wouldn't.** Several things limit this:
  - the PO only decides after asking twice;
  - only low and medium risk, as scored by a judge that isn't the PO;
  - the devil's advocate must be answered;
  - decisions are visible and can be overridden, and overrides raise future
    risk scores.
- **The judge rubber-stamps.** It can only raise risk, and the owner-only
  patterns are high before any model runs. The judge's calls and their
  overrides are reviewed in the monthly portfolio review.
- **Email fatigue.** At most three emails before a decision (ask plus two
  nudges). Low-risk decisions arrive as a daily digest, and the backlog
  starts with one digest.
- **A meeting loops on the same PR.** A question is decided once. A second
  question about the same PR within 14 days goes straight to the CTO.
