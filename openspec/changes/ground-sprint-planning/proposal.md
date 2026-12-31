# Ground sprint planning in the repo's current facts (#299)

Raised by the first beta user's overnight checks (Dec 11, 2026). Blocks the
beta launch.

## Why

Sprint after sprint, the planner proposes work the engineer can't build. On
a small Python repo (placeholder `acme-labs/demo-site`):

| Symptom | Root cause |
|---|---|
| Node/npm CI proposed for a Python repo | The profile lists file counts by extension (`py(1)`), but nothing says "Python, run with `python hello.py`, no package.json". With no package files, the stack goes unstated. |
| "Close issue #1" planned two days after #1 closed via a merged PR | The profile shows only **open** issues. Owner guidance and sprint memory both name #1, and nothing says it's done. |
| The PO step reports "no strong signals found; propose minimal work", then a 5-item sprint | The signal summary counts package files, open issues, tasks.md and TODOs. A tiny repo has none, so the crew plans from memory and guidance instead. |
| "(ungrounded by dossier — none available)" on every tenant proposal | Tenant projects never run discovery. |
| A held "duplicate" sprint that repeats the CI work three times | The same false premise, carried forward. |

This is the planning-layer version of #290 (claims in PRs that aren't
true) and #169 (payloads naming things that don't exist).

## What changes

1. **A facts block the planner can't miss.** The profile states:
   - the detected stack, using the same autodetect as engineer preflight
     (`python`, `node`, `go`, or `unknown`), with how to run it and what's
     absent (e.g. "no package.json, no requirements.txt");
   - issues closed and PRs merged in the last 21 days;
   - whether CI exists.

   The prompt says these facts outrank memory and guidance.
2. **A deterministic check before a proposal is submitted.** Each problem
   becomes a violation and goes through the existing one-shot Manager
   retry:
   - `#N` named as open work when it's closed or merged;
   - an `#N` that doesn't exist;
   - a stack term that contradicts the detected stack (npm on a Python
     repo).

   Items still violating after the retry are dropped and the rationale says
   why. If nothing is left, nothing is submitted ("nothing grounded to plan
   this week") and the activity feed says so.
3. **"No signals" means a small sprint, honestly.** When the profile has no
   signals, the sprint is capped at 2 items, and each must name the file or
   fact it changes.
4. **Tenant projects get a grounding note, not a fake dossier.** The
   rationale says what grounded the plan, e.g. "grounded in the repo
   profile at <sha>; no dossier". Tenant discovery waits for its own change.

## Out of scope

- Tenant dossiers and discovery runs (cost and approval flow; a later change).
- The engineer's and reviewer's claim checks (#290). This change stops false
  premises reaching the engineer, which removes most of #290's input.
