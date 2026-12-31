# Design: Crew context

## D1. The bundle

```python
@dataclass(frozen=True)
class Section:
    key: Literal["dossier", "permissions", "risk", "goal", "plan", "crew", "knowledge", "escalation"]
    title: str
    lines: list[str]          # what the agent reads
    source: str | None        # "project_settings v7", "dossier <sha>", "direction <id>", ...
    missing: str | None       # set when the record could not be read; lines are then empty

@dataclass(frozen=True)
class CrewContext:
    project: str
    sections: list[Section]   # always all eight, in this order
```

`build_context(tenant_id, manifest, *, stores)` takes the stores as arguments, so it is pure
under test. `stores` comes from the factories (`make_settings_store`, the dossier, direction,
question and learning stores). Every read is best effort. A failed read becomes `missing`,
for example "Not available: the settings could not be read." It is never a default that
looks like a fact.

## D2. The sections

| Section | Built from | Says |
|---|---|---|
| dossier | accepted dossier (`dossiers/accepted`) | its path in the repo and its summary lines (≤ 12) |
| permissions | `project_settings` via `may()` and `settings/wording` | merges, sprint plans, issues, consent state: the owner's words |
| risk | `autonomy/risk.py`, `initiative/policy.py` | high: protected paths (the never-classes), > 25 files, > 800 lines, changes outside scope; medium: source in more than one directory; low: tests, docs or one directory. The planner's label can only be raised |
| goal | `goals/settle.goal_for_planning` | the current sprint's goal and its source (set by you / confirmed / not confirmed) |
| plan | `direction` (approved, else proposed, marked) | the milestones, which one this sprint serves |
| crew | `team/seats` (chosen team) or the manifest crew | each seat, its name, shared or not, stand-ins |
| knowledge | `learning/` active records for the project, high and medium confidence | at most 10 facts, newest first, with their source |
| escalation | `crew_context/escalation.py` | who decides what (D3) |

Caps keep it under about 1,500 tokens. Sections are cut at their caps; their order never
changes.

## D3. The escalation chain is data

`ESCALATION` is a table of rules: kind of question, who decides it, and when it goes to the
owner.

- **Design or approach:** the Principal Engineer. In a team without one this never happens,
  because the PE seat is required.
- **Scope, priority or product:** the Product Owner.
- **Sprint plan approval, merges above the permitted risk, high-risk PRs, never-classes,
  budget:** the owner. The owner's own setting comes from permissions.
- **A question to the owner:** it becomes a non-blocking question with a default and a deadline
  (R10, `question-overlays`). The PO's judged meeting decides only low and medium risk
  afterwards.

The PR review loop's reviewer seats (team-presets) and `may()` are unchanged. The table only
says what they already do, and a test pins each row to the code path that enforces it.

## D4. Where agents get it

- `make_crewai_agent(agent, context=...)`: the rendered bundle replaces `team_roster_preamble`
  in the backstory (the crew section supersedes it), followed by the agent's own recent work
  and the safety preamble, which stays last.
- Crews build the context once per run (`context_for(manifest)`, cached for the run) and pass
  it to every agent they make.
- Direct LLM calls (direction session, goal meeting, PO judgment, progress) prepend
  `render(context)` to their system message.
- No context (a dry run, no database): the agent runs as today, and the run record notes
  "context unavailable".

## D5. The console

`web/lib/crew-context.ts` builds the same eight sections from the same tables the project page
already reads. The fixed text (risk criteria, escalation rows, section titles) comes from
`web/lib/generated/crew-context.json`, generated from Python with a drift test. The project
page gets a collapsed "What the crew knows" section. Every line it shows is a line an agent
reads.

## Risks

- **Prompt size.** Capped per section; measured in a test.
- **Stale context within a long run.** Built at the start of a run. A run is minutes long,
  and settings changes take effect on the next run, as they do today.
