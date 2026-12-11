# Question deadlines — tasks

Each chunk is one PR, based on main.

## Chunk 1: Lifecycle, sweep, moot check (D1, D2)

- [ ] `QuestionStatus` adds `decided` and `parked`, and writes `withdrawn`
      again. New payload fields per D1. Old rows still parse.
- [ ] `questions/sweep.py`: escalate role questions open for 48 h, send the
      reminder, withdraw moot questions, queue a huddle at the deadline.
      Advisory lock; runs at most every 15 minutes; activity rows.
- [ ] Worker wiring (`--question-sweep`), turned on in the dispatcher.
- [ ] Tests: clocks, idempotent reminders, moot rules (PR merged or closed,
      Decision resolved, duplicate), the role-question escalation.

## Chunk 2: The huddle (D3, D4, D5)

- [ ] Migration `0037`: `jobs.kind` gains `question_huddle`.
- [ ] Owner-only classifier; parked state.
- [ ] Huddle crew: PO chairs, attendees per D4, JSON output, caps,
      `agile_rituals` row `huddle`, the decision email.
- [ ] PR-loop options (another round, narrow, close); never merges.
- [ ] Override: HQ button + API, plus `OVERRIDE` email replies where the
      inbox is configured; learning note; cancel follow-ups that haven't
      started.
- [ ] Tests: a decided path, a low-confidence park, an owner-only park, a
      cap, an override, no merge.

## Chunk 3: Scrum and HQ (D6, D7)

- [ ] Scrum next actions name an owner and a date; parked questions leave
      the blockers; three scrums in a row moves the deadline to now.
- [ ] "Needs you" questions tile with the next deadline; the inbox shows
      deadlines, reminders, decisions and Override; an "Only you" list.
- [ ] Meetings render `huddle` rituals.

## Chunk 4: The backlog (D8)

- [ ] `minions questions triage [--apply]`: dry run by default; one digest
      email; deadline now + 3 days; 5 huddles a day per tenant.
- [ ] Run it on production with the owner's go-ahead.
