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

- [ ] Migration `0037`: `jobs.kind` gains `po_judgment`.
- [ ] Three seats: the PO's proposal (one revision round); the devil's
      advocate with the project's current state (reusing
      `crews/devils_advocate.py`); the judge's rubric (Principal tier,
      separate call, can only raise risk).
- [ ] `agile_rituals` row `judgment`; caps; tenants skip the free tier.
- [ ] PR-loop options (another round, narrow, close); never merges.
- [ ] Tests:
  - low → decided;
  - unanswered objection → CTO;
  - high before any model;
  - the judge can't lower risk;
  - the cap;
  - no merge.

## Chunk 3: Higher authority, telling the owner, learning (D5, D5b)

- [ ] CTO step: a lower-risk alternative re-judged, or a recommendation to
      the owner with the same nudges; drop and tell.
- [ ] Decision email (medium) and daily digest (low); HQ Override and
      Reopen; `OVERRIDE` email replies where the inbox is configured.
- [ ] Learning records: pattern, correction, risk; the next meeting's
      prompts include recent corrections.

## Chunk 4: Scrum and HQ (D6, D7)

- [ ] Scrum next actions name an owner and a date; non-question blockers
      become PO questions; three scrums in a row means judge now.
- [ ] "Needs you" questions tile; the inbox shows clock, risk, authority,
      the meeting record, Override and Reopen.
- [ ] Meetings render `judgment` rituals.

## Chunk 5: The backlog (D8)

- [ ] `minions questions triage [--apply]`: dry run by default; one digest;
      5 meetings a day per tenant.
- [ ] Run it on production with the owner's go-ahead.
