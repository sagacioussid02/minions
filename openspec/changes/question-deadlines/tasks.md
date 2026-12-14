# Question deadlines — tasks

Each chunk is one PR, based on main.

## Chunk 1: Lifecycle, sweep, moot check (D1, D2)

- [x] Statuses `asked`, `decided`, `dropped`; `withdrawn` written again;
      payload fields per D1. Old rows still parse.
- [x] `questions/sweep.py`:
  - role questions open for 24 h → into the PO's bucket;
  - ask, then nudge at 24 h and 72 h;
  - withdraw moot questions;
  - queue `po_judgment` at 96 h (the hook is in; chunk 2 wires the job,
    until then a due question waits, reported as "due for the PO");
  - drop high-risk questions the owner didn't answer.

  Advisory lock; runs at most every 15 minutes; activity rows.
- [x] Owner-only patterns → `high` (deterministic).
- [x] Worker wiring (`--question-sweep`), turned on in the dispatcher by the
      repo variable `MINIONS_QUESTION_SWEEP=1`; `minions questions sweep`
      previews it (dry run) and `--apply` runs it once.
- [x] HQ inbox shows the clock; a question dropped in the last 14 days can
      be answered there to reopen it.
- [x] Tests: the clock, idempotent nudges, moot rules, role-question pickup,
      the drop.

## Chunk 2: The judged meeting (D3, D4)

- [x] Migration `0037`: `jobs.kind` gains `po_judgment`. The sweep queues one
      job per question and authority, and queues it again after 24 h if the
      job died.
- [x] Three seats: the PO's proposal (one revision round); the devil's
      advocate with the project's current state (the Devil's Advocate role
      and stance, as one direct call rather than the planning crew's CrewAI
      task); the judge's rubric (Principal tier, separate call, can only
      raise risk).
- [x] The meeting is recorded as transcript turns with `crew="judgment"`,
      which is what Meetings reads (the `judgment` ritual is added to both
      sides); caps ($0.75 a meeting, $3 and 5 meetings a workspace a day);
      tenants skip the free tier unless `MINIONS_CHAT_FREE_FALLBACK=all`.
- [x] PR-loop options (another round, narrow, close); a proposal that would
      merge or approve anything is escalated.
- [x] The owner is emailed every outcome. Until chunk 3's CTO step, an
      escalation goes straight back to the owner with a fresh clock and is
      dropped if unanswered.
- [x] Tests:
  - low → decided;
  - unanswered objection → escalated;
  - high before any model;
  - the judge can't lower risk;
  - the cap;
  - no merge.
- [x] Follow-ups are recorded on the question (planned through chunk 3).

## Chunk 3: Higher authority, telling the owner, learning (D5, D5b)

- [x] CTO step: after an escalated meeting (never for owner-only topics),
      one CTO call looks for a lower-risk step; the judge re-scores it with
      the same rubric, and low or medium means `decided` by the CTO.
      Otherwise the owner gets the CTO's recommendation (options, pick,
      costs) with the same reminders, then the question is dropped.
- [x] Decision email (medium) and daily digest (low, at most one a day per
      workspace); HQ Override (answering a decided question) and Reopen
      (answering a dropped one).
- [ ] `OVERRIDE` email replies where the inbox is configured: moved to
      chunk 4 (needs a signed token per question in the email).
- [x] Learning records: an override is a `correction` note
      (`kind="preference"`); a decision that stood for 7 days is a `pattern`
      note. The next meeting's PO and judge prompts include the project's
      recent corrections; two or more raise the risk floor to medium.
- [ ] `risk` notes (a follow-up reverted, or an incident traced to it): needs
      follow-ups linked to PRs; deferred past this change.
- [x] Follow-ups reach the next sprint plan as planning guidance with the
      answers and drops (`questions/outcomes.py`), so they pass the normal
      approval gate. An override replaces the crew's decision there before
      anything starts.

## Chunk 4: Scrum and HQ (D6, D7)

- [x] Scrum next actions name who acts ("You: ...", "{owner} is on it (retry
      k of n)"). A PR blocker seen in two scrums in a row becomes a PO
      question (`scrum-blocker:` context, deduped; branch protection stays
      the owner's). A question blocking three scrums running is judged on the
      next sweep (`decide_at = now`; PO authority only).
- [x] "Needs you" questions tile (count, next PO decision, high-risk drop
      date) linking to `/hq/crew#questions`; the inbox shows clock, risk,
      authority, reminders sent, the meeting record, Override and Reopen.
- [x] Meetings render `judgment` rituals (landed with chunk 3).
- Moved: OVERRIDE email replies belong in the org repo (the email inbox
  lives there). `risk` learning notes wait for follow-ups linked to PRs.

## Chunk 5: The backlog (D8)

- [x] The backlog goes through `minions questions sweep [--apply]` (dry run
      by default) rather than a separate `triage` command: it is the same
      D2 pass, and it already sends one email per workspace. Meetings are
      capped at 5 a day per workspace (`MINIONS_JUDGMENT_MAX_PER_DAY`); past
      the cap the PO waits for the next day's budget.
- [x] Ran on production when the owner turned on `MINIONS_QUESTION_SWEEP`:
      the 2026-12-11 06:59 UTC sweep withdrew 37 of the backlog questions
      (PR merged or closed; 39 withdrawn in all).
- [ ] The 3 still live (one escalated, two open) are asked in one email
      once the product dispatcher can send Gmail. Every send from it has
      dropped (`SMTPServerDisconnected`) since `MINIONS_OWNER_EMAIL` was set
      on 2026-12-10; before that it fell back to the console. The sweep saves
      nothing when its email fails, so it retries every pass. Gmail errors
      now name the step that failed (connect, login, send).
- [ ] Each first-ask entry carrying the PO's likely call and the judge's
      provisional risk: not built. The owner-only check marks risk before
      any model runs; the rest is scored at the meeting.
