# Crew initiative: the crew finds and ships low-risk work on its own

Requested by the owner on Dec 14, 2026, after a two-week stretch in which the
founder org shipped almost nothing:

- Sprint proposals and dossier refreshes timed out unseen, because approval
  emails weren't being delivered.
- Planning rotated to projects with no charter.
- A health check that had never passed sat for three months without anyone
  turning it into work.

The owner's ask: *"Crew should exercise some autonomy on deciding if a low
risk bug, issue, dependabot review, vercel check can be taken care of … label
these … and if the owner doesn't approve, the crew should take some
accountability on low-risk changes."* Then: *"Managers should be able to
delegate and identify the functional ones. PE can identify enhancements. Add
some intelligence to it using AI."*

## Why

Today the crew only works on what a plan or the owner hands it. When the
owner is busy, the org goes idle, even though:

- **The signals are already collected and then dropped.** Site Sentry sees
  stuck checks, discovery writes hot spots into the dossier, CI and Vercel
  report failures, Dependabot opens PRs, and the org's own crons fail. Each
  one ends in a report, not in work.
- **There's a policy saying what may start without a click.**
  `approval/policy.py` auto-starts bug, tech-debt and docs work up to medium
  risk, and `never_auto_approve` always wins. Nothing *generates* that work,
  though, so the policy is rarely used.
- **Silence means "no".** A decision that goes 72 hours without a response
  is escalated, and the work never happens. For a docs fix or a dossier
  refresh, that's the wrong default.

## What changes

1. **Idle capacity is detected per project.** No in-flight run, a thin ready
   queue and budget headroom mean the crew is free.
2. **Signal sweeps gather evidence, not ideas.** They read:
   - stuck health checks and failing CI or Vercel checks on the default branch;
   - open Dependabot PRs;
   - dossier hot spots, and TODO/FIXME lines with their locations;
   - lint and type errors from the project's own preflight commands;
   - docs drift;
   - stale issues and branches, and unlabelled or unowned work;
   - failing org crons.

   The sweeps are cheap, deterministic and need no LLM.
3. **Role-based AI triage turns signals into proposals.**
   - The **Manager** handles functional work: bugs, broken flows, ops,
     bookkeeping. It decides what is worth doing and delegates each item to a
     crew role.
   - The **Principal Engineer** handles enhancements: reliability,
     maintainability, performance and test gaps found in the code.
   - Every proposal must cite its evidence. Proposals that aren't grounded are
     dropped, using the same discipline as #328's premise checks.
4. **A deliverability score decides how much autonomy each proposal gets.**
   It combines deterministic gates (policy, size, predicted paths, a
   machine-checkable acceptance test, preflight available) with the model's
   confidence. The result is one of three tiers:
   - `autonomy:auto`: the crew starts now.
   - `autonomy:default-yes`: the crew asks, and goes ahead if the owner says
     nothing for 72 hours.
   - `autonomy:owner`: the owner must decide, as today.
5. **Silence is consent, for the low-risk tier only.** A `default-yes` item
   or decision the owner hasn't answered proceeds to a **draft PR** and gets a
   comment saying so, instead of being escalated.
   - Merging is unchanged: the existing auto-merge gate, or the owner.
   - `never_auto_approve`, charter risky paths and the four safety rules are
     untouched.
6. **The crew is accountable for what it starts.** A per-project scorecard
   tracks what was proposed, started, merged, closed by the owner and
   reverted.
   - Owner rejections become learning facts, and similar proposals are
     suppressed.
   - A low acceptance rate demotes the project's autonomy.
   - A revert or incident traced to autonomous work pauses autonomy on that
     project until the owner resumes it.
7. **Caps keep the noise and spend bounded.** Per-project weekly caps on
   filed proposals and items in flight, a per-run LLM spend cap, signature
   dedupe, and a 30-day cool-off after a rejection.
8. **It's visible.** The work is labelled `minions:initiative` in GitHub. HQ
   gets a "Taken on by the crew" feed and a digest section, and the activity
   profile describes `initiative_*` events (#335).

## Projects with no charter

Charterless projects get **bookkeeping, docs and ops only**: nothing that
changes product code. The Manager also files one proposal to run the
project's kickoff. That is how a charterless project gets unstuck without the
owner noticing first.

## Out of scope

- Merging anything outside the existing auto-merge gate.
- Loosening `never_auto_approve` or the dependency rail (#63). Dependabot
  PRs are **reviewed and labelled** by the crew. Merging a patch bump stays
  the owner's call unless they opt the project into the separate
  `dependabot_patch` class (open question 1 in `design.md`).
- Rotating credentials. A failing org cron becomes an `autonomy:owner` ops
  issue that says exactly what to rotate; the crew can't hold secrets.

## Impact

- New package `src/minions/initiative/`:
  - signals, triage, scoring, scorecard;
  - a store following the 3-file pattern;
  - migration `00NN_initiative`.
- New cron `minions cron initiative`, daily, run after the standup.
- Changes to:
  - `approval/service.py` expiry: default-yes proceeds instead of escalating;
  - `approval/policy.py`, minions-org only: `predicted_paths` check;
  - work-queue adapters: GitHub issues (minions-org) and tasks/decisions
    (this repo);
  - HQ: the feed, the scorecard and the `initiative_*` activity lines.
