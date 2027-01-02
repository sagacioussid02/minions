# Sprints on time, and every owner answer followed up

## Why

Owner direction (Sidd, Jan 2, 2027):

> "The cadence should keep intact. The KPIs can get affected each Sprint but
> sprints should be planned and started/finished on time. In a real Agile org
> if any engineer work is not completed then Sprint doesn't wait. New Sprint
> starts and engineer work will overflow to next sprint ... Next Sprint the
> crew team should look into previous KPIs and learn some lessons so that
> next sprint will be smooth."

> "I don't see any question follow ups or what actions were taken from my
> questions answering."

What main does today (checked Jan 2 against `5b7f50c` and production, read
only):

**Cadence.**
- `scheduled/scheduler.py:planning_blocker` stops planning while a proposal
  waits for approval, and, outside launch mode, while the previous sprint is
  in flight without a terminal close receipt or an owner release
  (`sprint_audit/gate_release.may_plan_next`).
- The close pass (clean-sprint-unblock D-D) already closes a sprint at its
  window end and writes a terminal receipt, which releases planning. So a
  sprint *can* end on time; three things still break the rhythm:
  1. **An unapproved proposal stops the clock.** Two projects' next sprints
     have waited for approval since Dec 30; earlier proposals timed out
     after about 2.5 days, leaving no sprint at all in between.
  2. **Unfinished work has no formal carry-over.** `sprints/lifecycle.py`
     has `record_carryover` (T11), but nothing calls it. The T4/#548
     carry-over guard named in earlier reviews is still unwired.
  3. **Windows disagree.** One project's current sprint froze a one-hour
     window in its decision payload (`close_window_end` one hour after
     approval) while its close jobs were scheduled on a 168-hour cadence.
     A floor or KPI judged on the frozen window is judged on the wrong time.
- The knowledge layer's retro and lessons (K-4, K-5) run only at a terminal
  close and only for cohort projects; none has closed since joining, so no
  lesson has yet reached a next plan.

**Answers.**
- A written answer is not carried out when given: `questions/outcomes.py`
  turns recent answers into notes for the **next** sprint plan. When that
  plan is blocked (above), the answer waits with it.
- A yes on a merge ask does nothing by design (`questions/merge_answers.py`:
  the owner merges). "Can you merge this one?" was answered on Jan 2 and
  produced no action and no reply.
- The typed answer-episode contract (owner-answer-receipts, #779 A2a) exists
  but is dark: no consumer uses it. The last six answers have no binding,
  acceptance or later activity record.
- Nobody tells the owner what happened to an answer.

## What changes

1. **The sprint clock never waits.** Every sprint has one authoritative
   window, frozen at start and used by the close jobs, the floor, the KPIs
   and HQ alike. At window end the sprint closes, whatever is unfinished.
2. **Plan ahead of the boundary.** A speculative draft is written before
   the current window ends, so the owner has time to approve it, and it is
   reconciled with the final results at close; a material change needs a
   fresh approval. If no plan is approved by the boundary, the window waits,
   shown as waiting on the owner; it starts as soon as a plan is approved
   within the window (recording the real start), and is recorded as missed
   only if it is still unstartable at the window's end. A narrow partial
   start is possible only if the owner turns it on for the project.
   *(Owner decision 1.)*
3. **Unfinished work carries over.** The close writes a durable carry-over
   reference for each unfinished item in the same transaction, keeping its
   original sprint id, so the old sprint's KPIs record the miss honestly and
   the new plan shows it as carried, not new. The existing T11 transition
   records the real handoff later, once the next sprint has started and the
   old claim has ended; a reference whose work merged in the meantime is
   fulfilled and never run again.
4. **The next plan learns from the last.** The close writes an immutable KPI
   snapshot for the sprint: the delivery floor (PRs the crew got ready,
   merged, and left waiting on the owner), the leadership KPIs (changes
   with tests, CI pass rate, CI time, rework rate), carry-over counts, and
   a per-seat view of whose work finished or carried. The next plan must
   answer every missed or unknown KPI with what it changes, or why not.
   Also, for projects in scope (owner decision 2; by default the
   existing knowledge cohort only), a retro. The next plan must read them
   and say what it changes because of them. Lessons go through the
   knowledge layer's lesson path (K-5).
5. **Every answer is followed up.** Each owner answer gets a reply on the
   same question, attempted within one scheduler tick, that reflects its
   receipts: accepted, queued (with the plan, and a date only when
   scheduled), in progress, done (only on a verified effect, with a link),
   failed, unknown (being reconciled), needs a choice (a clarifying offer
   quoting the answer), can't (why, and what the owner can do), or
   withdrawn. The answer binds to a typed consumer effect
   (owner-answer-receipts), never to prose.
6. **Merge answers are carried out where allowed.** A typed merge answer
   bound to an exact PR and full head uses the typed merge ruling
   (clean-sprint-unblock D-A) and the normal merge path when the project's
   consent permits. Marking a draft ready is a separate, separately
   authorized effect. When consent does not permit, nothing changes on the
   PR and the reply says why and links it.

Dependencies: the T4/#548 dispatch guard and the #779 receipt consumer are
built first; this change uses them rather than re-implementing them.

## Owner decisions in this change (both default to deny)

1. **May an unapproved plan start with only policy-auto-approved items?**
   (What changes 2.) If no, the sprint boundary still waits for approval,
   but the plan is drafted early enough to make approval on time likely,
   and the wait is shown as waiting on the owner.
2. **Retros for every project, or only the knowledge cohort?** (What changes
   4.) Widening the cohort is a settings change.

## What stays

- Sprint approval stays owner-only outside the existing auto-approve policy;
  `never_auto_approve` always wins.
- The four safety rules, the merge gate, preflight, the GitHub client's
  branch refusal, consent and caps.
- Specs only: no runtime code, migration, cron or setting changes here.
