# Self-healing ops: the org notices, fixes and learns from its own failures

Builds on: `tenant-control-plane` (jobs, worker, dispatcher), the founder
org's GitHub-issues work queue (`github-issues-work-queue`, org repo) and the
agent learning store (`learning/`).

## Why

On 2026-12-09 a Sentry change stored a timestamp in a form the manifest model
rejects (#269). From 21:36 on, every pr_sync and scrum job for our first
customer failed with "manifest not found". Their Site Sentry quietly skipped
63 times. A merged PR stayed open in HQ, so their sprint couldn't close.

No part of the org noticed. Every signal was already in the database: dead
jobs with the same error, a ritual that stopped succeeding, a check that kept
skipping. People found it by reading job rows, and the operator wrote the
diagnosis by hand. The cause was a merge from earlier that day, so the fix was
small (#270).

An org of engineers should treat its own failures like a production incident:
notice within minutes, find the change that caused it, ship a tested fix, tell
the affected customer plainly, and make that class of bug harder to repeat.
Today it does none of these. The operator is the only on-call, and that first
customer is deciding whether to keep the product.

## What changes

1. **Detection (no LLM).** Every dispatcher tick, an incident sweep reads the
   `jobs` table for three signals: the same error repeating for one project, a
   ritual that has stopped succeeding, and the same error across tenants. It
   opens or updates one incident per error signature.
2. **Incidents are records.** A new `incidents` table holds the signature,
   severity, timeline, affected projects and private evidence. One open
   incident per signature; recurrences update it.
3. **A redacted public issue.** The product repo is public, so each incident
   gets an issue with no customer data: no tenant ids, project names, repos,
   URLs, emails or raw error text. Full evidence stays in the private record.
4. **Diagnosis.** A platform on-call agent reads the private evidence, the
   code, and the merges in the window before the first failure. It reproduces
   the failure as a test where it can and posts a redacted diagnosis on the
   issue: the suspected change, the cause, and a proposed fix. Budget-capped.
5. **Fix through the normal gate.** The product repo becomes a project of the
   founder org. The incident issue enters the existing issue work queue, and
   the engineer crew opens a **draft** fix PR with a regression test that
   fails before the fix. The operator approves and merges. Platform fixes are
   never auto-merged, and the safety-critical paths always need approval.
6. **Learning.** When an incident resolves, the org writes a lesson (cause,
   fix, the guard that would have caught it) to the learning store, so
   planning and engineering see it in later work. A recurrence of a fixed
   signature reopens the incident as a **regression**.
7. **Telling the customer.** An affected tenant sees a plain note in HQ while
   the incident is open ("PR sync for <project> has been failing since
   21:36. We're on it.") and a "fixed" note when it resolves. The operator
   gets one email per new incident.

8. **Watching the watcher.** The sweep records when it last ran. A watchdog
   on a separate path (an hourly standalone workflow, with a daily backstop
   in the founder org repo) emails the operator when the sweep or the
   dispatcher goes quiet, and `/admin/incidents` shows the last sweep time. A dead dispatcher can't hide
   itself.

## Stages

**Stage 1, before the Dec 15 beta: notice and tell.** Chunks 1, 2, 2b, 3 and
7: signatures and redaction, the sweep and its watchdog, the redacted issue,
and the HQ note. No LLM, no agent touches the platform's code. This makes the
beta safer on its own.

**Stage 2, gated on the beta passing: diagnose, fix, learn.** Chunks 4–6. They
start only after the beta's acceptance is signed off, the same discipline as
the War Room gate. Until then a Stage 1 incident is diagnosed and fixed by
people, with the issue and evidence already in hand.

## What stays

- Tenant jobs, retries and dead-lettering are unchanged. The sweep only reads
  `jobs` and writes `incidents`.
- No agent touches a customer's repo, settings or data to fix a platform bug.
- Every platform code change is a draft PR the operator merges. The four
  safety rules in `agents/safety.py` and the GitHub client's branch refusal
  are unchanged and are themselves never-auto-approve paths.
- Founder crons keep running from the org repo; tenant dispatch keeps running
  from this one.

## Out of scope (v1)

- Auto-merging any platform fix, auto-rollback of platform deploys.
- Paging (SMS, phone). Email and HQ only.
- Incidents in a customer's own code (Site Sentry covers their site; their
  crew handles their repo).
- LLM calls in detection.
- Vercel or web runtime errors as a signal (job rows only in v1; the web's
  runtime errors are a later signal source).

## Impact

- Python: `src/minions/incidents/` (signature, redaction, sweep, store per the
  3-file pattern), a sweep hook in `minions worker`, migration `00NN_incidents`.
- Web: the tenant's HQ note; the operator's incident list.
- Org repo: the product repo's manifest (`projects/minions-platform.yaml`)
  with its approval policy, and the on-call diagnosis crew.
- Org repo (Stage 1): a daily backstop run of the watchdog check.
- Cost: detection is SQL. Diagnosis is capped at $2 per incident and $10 a
  day, both configurable.

## Success = acceptance

Replay #269 against a copy of the jobs it produced. Within one dispatcher
tick of the third failure, an incident opens and the operator gets one email.
The public issue contains no customer identifiers. The diagnosis points at the
commit window holding #265 and #267. The fix PR carries a failing-then-passing
test. The resolved incident leaves a lesson, and replaying the failures again
reopens it as a regression. The affected tenant's HQ shows the note, then the fix.
