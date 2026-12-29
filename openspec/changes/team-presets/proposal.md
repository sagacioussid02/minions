# Team presets

Owner decision (Dec 17, 2026), redesign Phase 2 (R5, R6). Every project SHALL have a clear
team. The owner chooses it from a preset, at onboarding or later from the project page, and
can adjust its seats. The preset provisions the whole crew: those seats are the agents
that run, and the console shows the same seats. Each new member introduces themselves on
the project. Changing the team reshapes the crew without losing anyone's history.

## Why

Checked against `main` on Dec 17, 2026:

| Need | What exists | Gap |
|---|---|---|
| R5: choose the crew from presets, adjust seats, stored per project | `Manifest.team` (`intern`, `engineers`, `enable_security_champion`): YAML only, founder projects | Tenants cannot choose; nothing is stored in `project_settings`; onboarding's `team` step is skipped |
| R5: the preset drives which agents are instantiated | `agents/roster.py` builds 12 seats per project from `PER_PROJECT_TEMPLATE` | Not driven by any owner choice |
| One roster | `web/lib/roster.ts` is a separate, hand-written org: 4 executives, 7 shared specialists, an engineering pool, 5 auditors | The console and the runtime disagree on who is on the crew |
| R6: shared seats appear once per user | The web shares specialists across projects, the runtime does not | No rule |
| R6: the Auditor is a single role; the UI Healthchecker is a seat | Five audit roles; Site Sentry is a job with no seat | Both missing |
| "The crew says hello" | `Meet your crew` overlay on Home, shown once per browser | Nothing introduces a member who joins later |

## What changes

1. **`team` in project settings.** A preset (`lean` or `full`) and the seats it resolved
   to: engineers (1 to 5), and on/off for the Manager, Security and UI Healthchecker
   seats. Versioned with history like the rest of settings. No migration.
2. **One seat model** (`src/minions/team/`), generated for the web
   (`web/lib/generated/team-presets.json`) with a drift test. The runtime roster and
   `web/lib/roster.ts` both read it.
   - **Lean:** 2 Engineers, Principal Engineer, Product Owner; shared QA, Auditor, Security.
   - **Full:** 3 Engineers, Principal Engineer, Product Owner, Manager; shared QA, Auditor,
     UI Healthchecker.
   - Shared seats appear once per workspace however many projects use them.
   - The Auditor is one seat. It does the work of the five audit roles.
   - The UI Healthchecker is a seat. It does Site Sentry's checks.
3. **The runtime follows the team.** Crews build only the seats the team has. Work of a
   seat the team lacks goes to a named stand-in (the Principal Engineer runs the
   Manager's steps in Lean). Safety checks never depend on seats.
4. **Team panel and overlay** on the project page: who works on the project, the preset,
   the adjustments, and former members.
5. **The crew says hello.** When a seat joins a project, that member posts a short intro
   on the project's feed. `Meet your crew` lists who joined since it was last dismissed.
6. **Onboarding's team step turns on** (`onboarding-v2` D1). Lean is preselected.

## Out of scope

- Leadership seats (CEO, CTO, Managing Director, Org Owner). They are unchanged here;
  `leadership-kpis` (Phase 4) owns them.
- Extended-catalog roles (`team_composition` decisions). They keep working as they do today.
- Per-seat model tiers. Seats keep their roles' tiers.
- Pricing by preset.
