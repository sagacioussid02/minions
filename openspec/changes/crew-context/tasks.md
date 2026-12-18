# Tasks: Crew context

One PR per task, each based on `main`. Commit titles start with
`[redesign] crew-context <n>:`. No migration.

- [x] **1. The bundle.** `crew_context/` model, `build_context` over injected stores, the
  eight sections with sources and `missing`, caps, `render`. Risk criteria from
  `autonomy/risk.py`; `escalation.py` table pinned to the code paths. Generated
  `crew-context.json` with a drift test. `minions context show <project>`.
- [ ] **2. Agents read it.** `make_crewai_agent(context=...)` replaces the roster preamble;
  crews build it once per run; direct LLM calls prepend it; "context unavailable" noted when
  absent. The acceptance test (the three questions).
- [ ] **3. The console.** `web/lib/crew-context.ts` from the same records and the generated
  text; "What the crew knows" on the project page; a drift test with the Python rendering.
