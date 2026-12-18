# Design: Team presets

## D1. The stored shape

`ProjectSettings.team: Team | None`. `None` means the owner has not chosen yet.

```python
class Team(_Strict):
    preset: Literal["lean", "full"]
    engineers: int = Field(ge=1, le=5)
    manager: bool
    security: bool
    ui_healthchecker: bool
```

Choosing a preset writes every field from that preset. An adjustment changes one field and
keeps `preset`. `adjusted` is derived (fields differ from the preset's) and the console
says "Lean, adjusted". The fields are stored resolved, so the history of a change reads as
the seats that changed, and a later change to a preset's definition never reshapes an
existing team. History paths: `team.preset`, `team.engineers`, `team.manager`,
`team.security`, `team.ui_healthchecker`.

The Product Owner, Principal Engineer, QA and Auditor seats are always on. Every sprint
is audited, planning needs the PO and PE, and QA gates merges.

## D2. Seats

`src/minions/team/seats.py` is the one source:

| Seat | Scope | Roles whose work it does |
|---|---|---|
| `product_owner` | project | `product_owner` |
| `principal_engineer` | project | `principal_engineer`, `tech_team_lead`, `team_architect` |
| `manager` | project | `manager` |
| `engineer` (×n) | project | `engineer`, `senior_engineer`, `intern` |
| `qa` | shared | `qa_engineer`, `test_architect` |
| `auditor` | shared | `chief_auditor`, `process_auditor`, `code_auditor`, `cost_auditor`, `devils_advocate` |
| `security` | shared | `security_champion`, `devsecops` |
| `ui_healthchecker` | shared | `ui_healthchecker` (new role; Site Sentry's checks) |

`seats(team, project)` returns the project's seats. `workspace_seats(teams)` returns the
union: project seats per project, plus each shared seat once if any project has it on.
Seat ids are stable: `<seat>@<project>#<n>` for project seats and `<seat>@shared` for
shared ones. `seat_of(role)` maps an activity row's role to its seat, so past activity
is shown under the seat that now does that work.

`web/lib/generated/team-presets.json` holds the presets, the seat table and titles. A
test fails when it drifts, the same way `role-teams.json` works.

A new `Role.UI_HEALTHCHECKER` gets a Haiku tier, a title and a team. Site Sentry records
its runs under that role.

## D3. Stand-ins

A crew step written for a role whose seat the team lacks runs as the stand-in seat, and
the activity and transcripts say so ("Asha, Principal Engineer, standing in for the
Manager"):

- `manager` → `principal_engineer`
- `security` → `principal_engineer` (the PR review's security pass)
- `ui_healthchecker` → no stand-in. Site Sentry runs as a system job, as it does today.

`acting_role(team, role)` resolves this. The planning crew, the goal meeting, direction
and refinement call it where they build a named agent today.

**Safety is never a seat.** The four rules in `agents/safety.py`, preflight, the
dependency guard, `classify_paths`, the merge gate and the merge freeze run the same with
any team. The security seat adds a reviewer voice; it does not switch on any check.

## D4. Projects without a team

`team is None` keeps today's behaviour for that project. The runtime uses the manifest
template and `Manifest.team`. The console keeps the per-project part of today's
`roster.ts` and shows "Choose a team" on the Team panel. Shared layers from today's
`roster.ts` are shown only while some project has no team. Nothing guesses a preset for
an existing project: the owner picks it. The founder's projects stay as they are until
the founder chooses.

## D5. Reshaping without losing history

Seat ids are stable, so lowering engineers from 3 to 2 retires `engineer@p#2`:

- Its profile, activity and transcripts stay.
- It is listed under "Former crew" on the Team panel with the sprint it left.
- A run in flight finishes. The engineer sweep assigns nothing new to a retired seat.
  Its claimed issues go back to ready on the next sweep.

Raising engineers adds `engineer@p#2` again. If that seat id was retired, it returns with
its history.

## D6. Hello

When the settings route saves a `team` change, it writes one `crew_hello` activity row per
seat that joined the project, in the same request (as `launch-setup.ts` writes its
rows). Shared seats say hello once per workspace. The intro is composed deterministically
from stored fields, as `meet-the-crew.ts` does: name, seat title, what the seat does on
this project, and specialties when the profile records any. No model call is made.

`Meet your crew` stores the newest `crew_hello` id it showed, not a single "seen" flag. It
opens again listing only members who joined since.

## D7. The console

- **Team panel** on the project page:
  - who works on the project, by seat, with names;
  - shared seats marked "shared across your projects";
  - preset and adjustments;
  - former crew;
  - a "Change team" button that opens the Team overlay.
- **Team overlay:**
  - the two preset cards with their seats;
  - an engineers stepper (1 to 5);
  - toggles for Manager, Security and UI Healthchecker.
  - It notes in plain words that more seats spend more of the project's budget per
    sprint. It states no dollar figures.
  - It saves through `/api/settings`.
- **Roster (`roster.ts`):** built from `workspace_seats` for projects with a team, and
  from D4 for projects without one.
- **Onboarding team step:**
  - the same cards, one row per project, Lean preselected;
  - its answer goes in `payload.projects.<slug>.team`;
  - the complete route writes it to settings and the hellos follow.

## Risks

- **Crew steps that hard-code `Role.MANAGER`** (10 sites). `acting_role` must be used at
  each site. A test lists the sites, as `test_machinery_first` does.
- **Cost.** Full runs more agent steps. Budget caps are unchanged and still bind.
