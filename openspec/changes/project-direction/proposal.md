# Project direction: what changed, where it is going, who is asking

Owner decision (Dec 16, 2026). An owner cannot answer three basic questions
about a project minions works on: what did it look like when minions started,
what has minions actually changed since, and where is the crew taking it. Every
sprint is planned on its own, with no longer arc. Add a short "what changed"
summary, a crew-drafted direction for the next 10 sprints that the owner
approves, and make every question say who is asking. For every workspace, not
only the founder's.

## Why

Checked against `main` on Dec 16, 2026:

| Need | What exists | Gap |
|---|---|---|
| Starting point | The first sprint proposal stores a repo profile | Nothing records it as the baseline or shows it |
| What changed | Decisions, jobs, engineer runs (`pr_state`, `merged_at`), activity, transcripts, questions | Spread over Sprint, Activity, Replay and decision pages; no summary of what is different now |
| Long-term direction | Planning is one sprint at a time; `DecisionType.CHARTER` exists but no product-repo crew or store uses it | No vision, no goals, no roadmap; nothing ties a sprint to a longer plan |
| Who is asking | `QuestionRecord.asker_role` / `asker_agent_id` | The inbox shows the role as small grey text; system processes (`pr_review_loop`, `engineer_guardrail`, `scrum`) use the same field as crew members, so a question can look as if a person asked it |

The two held Sprint 0 proposals in December (#415, #419) showed that plans can
be wrong about the repo. So "what changed" is built from merged PRs, never
from plans.

## What changes

1. **What changed** (per project, at the top of the project page and linked
   from Home). A few points, not a data dump:
   - *When minions started*: 2 to 3 points from the baseline snapshot.
   - *Functional changes*: up to 5 points on what the software now does.
   - *Non-functional changes*: up to 5 points on tests, CI, docs, security,
     dependencies, performance.
   - *In progress*: 1 to 2 points on approved or open work, not merged yet.
   - *By the numbers*: one line (sprints, PRs merged, proposals held, spend).
   Each point expands to the PRs behind it. Only merged work counts as a
   change. Written by a small model when a PR merges, not on page load.

2. **Direction** (vision and a 10-sprint roadmap). Ten sprints is the
   project's "quarter", whatever a sprint's length is (hours, days or weeks).
   The roadmap names sprints, never dates.
   - The crew drafts it in a meeting: the Product Owner (vision, users,
     outcomes), the CTO (technical direction, risk) and the Engineering
     Manager (capacity, sequencing).
   - They ask the owner up to 5 questions, each saying who asks, why, and the
     default they will assume without an answer.
   - They revise with the answers and submit it for the owner's approval, like
     a sprint. The owner can edit it.
   - Every sprint item names the milestone it serves, or is marked
     off-roadmap. After 10 sprints the crew re-plans; the owner can ask
     sooner.
   - If the owner never answers or approves, the crew goes ahead on its
     stated assumptions and the direction shows as "Draft, not approved".
     Sprint planning is never blocked on it.
   - New projects get the meeting right after onboarding, alongside Sprint 0,
     without delaying it. Existing projects get it once at rollout.

3. **Who is asking** (every question, not only direction ones). A crew
   member's question shows their name, role and team ("Maya · Product Owner,
   Product team asks") and a "why I'm asking" line. A question a system
   process raised says "Raised by the system" and names the process; it is
   never presented as a person.

## Out of scope

- Dates or ETAs on the roadmap (the honesty rule: no estimated completion
  times).
- A per-milestone burndown or velocity forecast.
- Changing the founder's own charter flow in the org repo.
- Owner-to-crew free chat about the direction outside the question round.

## Impact

- New stores (3-file pattern): baselines, progress summaries, directions.
- New job kinds: `progress_summary`, `direction_session`; one migration.
- New decision type `roadmap`.
- `QuestionRecord` gains optional `why` and `default_answer`; the web maps
  roles to names and teams.
- Planning prompt and plan items gain a milestone reference.
- Cost: summary about one cheap call per merged batch; direction meeting about
  4 calls per project per 10 sprints. Both count against the budget.
