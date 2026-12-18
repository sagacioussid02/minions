# Crew context

Owner decision (Dec 17, 2026), redesign Phase 2 (R11). Before acting, every crew member SHALL
be able to read one shared context bundle for the project. It is built from the same stored
records the console shows, with no per-agent copy:

- the dossier and where it lives;
- the permissions;
- how pull requests are classified by risk;
- the sprint goal and the ten-sprint plan;
- the crew and their roles;
- what the crew has learned about the project;
- the escalation chain.

Acceptance (from the brief): asking any crew agent "what are this sprint's goals, what may
you merge, and who do you escalate design questions to?" yields answers that match the
stored records.

## Why

Checked against `main` on Dec 18, 2026:

| Bundle item | What exists | Gap |
|---|---|---|
| Dossier and location | `dossiers/accepted.summary_lines`; planning and direction read it | Most crews never see it; its path is not stated |
| Permissions | `project_settings`, `may()`, wording | No agent is told what it may merge or run |
| PR risk classification | `autonomy/risk.py` (risk floor: protected paths, 25 files, 800 lines, directories), `initiative/policy.py` never-classes | The criteria live only in code |
| Sprint goal and plan | `goals/settle.py`, `direction/` | Only the planning crew reads them |
| Fellow crew | `agents/team.py` roster preamble (manifest crew) | Does not follow the chosen team; no seats or stand-ins |
| Shared project knowledge | `learning/` (agent learning records) | Each agent sees only its own recent work |
| Escalation chain | Spread over `questions/judgment.py`, `settings/permit.py`, the PR review loop | Not written anywhere an agent reads |

## What changes

1. **`src/minions/crew_context/`**: `CrewContext`, assembled by `build_context(tenant, manifest)`
   from the store factories (settings, dossiers, direction, questions, learning) and the team
   (`Manifest.crew_team`). Each section records the record it came from (kind, id, version).
   A section that cannot be read says so; it is never guessed.
2. **One rendering**, `render(context)`. It produces the markdown every crew agent gets in its
   system prompt (`make_crewai_agent`, replacing the roster-only preamble) and that direct LLM
   calls (direction, goal meeting, judgment) prepend.
3. **The risk criteria and the escalation chain as data**, in one module that the gates
   already read (`autonomy/risk.py` constants, `may()`), so the words and the checks cannot
   drift.
4. **The console shows the same bundle**: a "What the crew knows" section on the project page,
   built by the web from the same records with the same wording (generated JSON for the fixed
   parts), with a drift test.
5. **The acceptance check**: a test asks the three questions against a rendered bundle and
   checks the answers against the stored records. A dry-run CLI, `minions context show
   <project>`, prints the bundle.

## Out of scope

- Changing any gate. The bundle describes the gates; `may()`, the risk floor and the merge
  gate decide.
- Retrieval over the whole repository. The dossier summary and its path are in the bundle;
  the file itself is read on demand by crews that already do.
