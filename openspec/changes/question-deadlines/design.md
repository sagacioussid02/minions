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

```
open ──(target can't answer)──► escalated ──► reminded ──► decided   (crew, overridable)
  │                                │              │    └──► parked   (only the owner can answer)
  └──────────► answered ◄──────────┴──────────────┘                  (owner answers any time)
any state ──► withdrawn (moot: its PR or Decision settled, or a duplicate)
decided ──(owner overrides)──► answered
```

New statuses: `decided` and `parked`. `withdrawn` becomes a status the
current code writes again. `questions.status` is TEXT with no CHECK
constraint, so no migration is needed for these.

New payload fields:

| Field | Meaning |
|---|---|
| `deadline_at` | when the crew decides; set when the question escalates |
| `reminders_sent`, `last_reminded_at` | the email count; reminders are idempotent |
| `operator_only` | set by the asker, by the classifier (D3) or by the huddle |
| `huddle_run_id` | the meeting that decided or parked it |
| `decision_confidence` | `high`, `medium` or `low` |
| `override_until` | the end of the window for overriding by email (7 days); HQ allows it any time |
| `withdrawn_reason` | why it was moot |

Default clocks, set by environment:

| Step | Default | Variable |
|---|---|---|
| First email | at escalation | — |
| Reminder | 3 days | `MINIONS_QUESTION_REMIND_AFTER_HOURS` (72) |
| Crew decides | 7 days | `MINIONS_QUESTION_DECIDE_AFTER_HOURS` (168) |

The reminder's subject names the deadline: "Crew decides on Dec 17 unless
you answer". `open` questions aimed at a role (not the operator) get their
own clock. If they are still unanswered after 48 h, they escalate. That's
what strands the two October PO questions today: they were never escalated.

## D2. The question sweep (deterministic, no LLM)

A worker-pass step, like the incident sweep. It runs under an advisory lock
(`hashtext('minions_question_sweep')`) across every tenant, at most once
every 15 minutes. For each `open`, `escalated` or `reminded` question it
takes the first rule that applies:

1. **Moot?** The question is withdrawn, with its reason, when:
   - its `related_pr_url` PR is merged or closed (read from `engineer_runs`,
     falling back to the GitHub API);
   - its `related_decision_id` is no longer pending;
   - an older live question in the same project has the same normalized text
     (the duplicate is withdrawn; the older one stays).
2. **Role question unanswered for 48 h** → escalate (the email goes now).
3. **Escalated, reminder due** → email the reminder; the status becomes `reminded`.
4. **Deadline passed** → enqueue one `question_huddle` job for it. The
   dedupe key is the question id, so a second sweep can't queue it twice.

Each transition writes an `activity_log` row: `question_withdrawn`,
`question_escalated`, `question_reminded` or `question_huddle_queued`. HQ and
the hero (#284 triage) can show them.

## D3. Owner-only questions

Before a huddle runs, a question is classified as owner-only when any of
these holds:

- the asker set `operator_only`;
- the text matches money, budget, price, payment, credential, secret, token,
  password, license, legal, contract or terms;
- it names a protected path (`agents/safety.py`, `approval/**`, …).

An owner-only question is never decided by the crew. At its deadline it
becomes `parked`:

- the scrum drops it from its blockers;
- the work behind it is marked waiting-on-owner;
- HQ lists it under "Only you";
- one weekly digest lists every parked question.

The huddle can also park a question it finds is really the owner's call.

## D4. The huddle

`question_huddle` is a new job kind. It's tenant-scoped, durable, retried,
and its cost goes to the tenant's budget. Migration `0037` extends the
`jobs.kind` CHECK.

- **Who:** the PO chairs. The asker's role and the target role attend. The
  Principal joins when the question names code, a PR or architecture.
  Personas and models come from the roster (`build_named_agent`).
- **Input:**
  - the question, its context and the related PR or Decision, with its
    current state;
  - the project charter and dossier excerpt;
  - the last three answers the owner gave in this project, so the crew
    follows the owner's known preferences;
  - the agent-learning notes for the attendees.
- **Output:** JSON `{decision, rationale, confidence, reversible, park,
  park_reason, follow_ups[]}`. Follow-ups are concrete actions:
  - close PR #N with a note;
  - give the engineer one more round with this guidance;
  - open a planning issue;
  - re-plan the sprint.
- **Rules:**
  - `low` confidence is parked, not decided;
  - a decision that isn't `reversible` is parked;
  - follow-ups go through the normal gates: Decisions still need approval
    unless policy auto-approves them, and nothing merges.
- **Result:**
  - the question becomes `decided` with
    `answered_by = "crew (huddle <run id>)"`;
  - the transcript is written as an `agile_rituals` row with
    `ritual = "huddle"`, so it shows in Meetings next to scrums;
  - the decision email goes out (D5).
- **Cost:** about $0.05–0.30 per huddle. The caps are $0.50 per huddle and
  $3 a day per tenant (environment variables). Past the daily cap, huddles
  wait.
- **LLM failover:** huddles use the normal cascade. Tenant questions hold
  tenant data, so the free fallback tier (which may train on prompts) is
  skipped for tenants unless `MINIONS_CHAT_FREE_FALLBACK=all`. That's the
  same rule as the web chat (#285).

### PR-loop questions

"Reviewers still requesting changes after 2 rounds" is the most common
escalation. If the PR is still open at the huddle, the choices are:

1. one more engineer round, with the reviewers' points summarized;
2. narrow the PR: split out the contested part;
3. close it with a note.

Option 3 is the default when the PR is over 30 days old with no commits in
14 days. A huddle never merges a PR.

## D5. Telling the owner, and overriding

The decision email is one message:

> Subject: "[minions/demo-site] The crew decided: <question>"
>
> Body: the decision, the reasons, the confidence, the follow-ups queued, and
> a link to the meeting.

There are two ways to override:

- **HQ:** an "Override" button on the question's card, available any time.
- **Email:** reply `OVERRIDE <your answer>`, where inbox replies are
  configured (`approval/email_reply.py`; self-hosted installs). This works
  until `override_until`.

An override:

- stores the owner's answer (`answered`, `answered_by = "operator"`);
- cancels follow-ups that haven't started;
- re-queues planning for the project;
- records a learning note ("owner overrode the crew on X: prefer Y") for the
  attendees.

## D6. Scrum blockers get owners

`scrum._next_actions` stops emitting "PO or PM should answer…". Each blocker
gets an owner and a date instead:

| Blocker | Next action |
|---|---|
| question | "<PO> decides <question> on <deadline> unless you answer" |
| parked question | not a blocker; listed once under "waiting on you" |
| PR with failing CI | "<PR owner> is on it (retry N of 2)" |
| PR with changes requested | the same; past the limit, its huddle date |

A question that appears in three scrums in a row moves its deadline to now:
the sweep queues its huddle on the next pass.

## D7. HQ

- **"Needs you":** gains a questions tile, e.g. "3 questions · the crew
  decides the next one Dec 14". It links to the questions inbox.
- **Questions inbox:** shows each question's deadline, how many reminders
  went out, and for decided questions the decision with an Override button.
- **"Only you":** lists parked questions.

## D8. The one-time backlog triage

A `minions questions triage [--apply]` CLI command runs the D2 sweep over the
backlog. It's a dry run by default. With `--apply`:

1. Moot questions are withdrawn. Expected: most of the 30-odd PR-loop
   escalations, since their PRs merged or closed months ago.
2. The rest get `deadline_at = now + 3 days`, not an immediate huddle, so
   the owner has one last window.
3. The owner gets ONE digest email listing them, each with a one-line
   default the crew will take.
4. At the deadline, huddles run at most 5 a day per tenant, to keep spend and
   noise flat.

## Risks

- **The crew decides something the owner wouldn't.** Low confidence parks the
  question. Decisions are reversible by rule and visible, and overrides
  become learning notes.
- **Email fatigue.** A question gets at most two emails before the decision,
  and the backlog gets one digest.
- **A huddle loops on the same PR.** A question is decided once; a second
  question about the same PR within 14 days is parked.
