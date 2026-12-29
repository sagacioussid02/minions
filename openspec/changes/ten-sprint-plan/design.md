# Ten-sprint plan: design

## D1. Intent

```python
class SprintGoal(_Strict):
    sprint: int = Field(ge=1)              # absolute sprint number
    text: str = Field(min_length=1, max_length=200)

class Intent(_Strict):
    vision: str = Field(default="", max_length=600)
    targets: list[str] = Field(default_factory=list, max_length=5)
    sprint_goals: list[SprintGoal] = Field(default_factory=list, max_length=4)
```

- `sprint_goals` hold only sprints after the current one, at most 4 ahead. The overlay
  shows the next 4 sprint numbers. A goal for a sprint already planned is kept in history
  and dropped from the section when that sprint is planned.
- Tracked history paths: `intent.vision`, `intent.targets`, `intent.sprint_goals`.
- No date fields; the direction model's date check is applied to all three.

## D2. Direction triggers

| Trigger | Queued by | Dedupe |
|---|---|---|
| Onboarding analysis ended | `dossier-at-onboarding` D6 | `<t>:<p>:direction_session:onboarding` |
| Current sprint ≥ `starts_at_sprint + 9` | scheduler | `<t>:<p>:direction_session:<starts_at>` |
| Owner pressed Re-plan | web action | `<t>:<p>:direction_session:owner:<n>` |
| Existing projects, no direction | scheduler, staggered (≤ 2 per tenant per hour) | as onboarding |

Skipped while a draft or proposed direction exists (never two pending). Dry run unless
the tenant's runs are live, as for planning.

## D3. Inputs

`DirectionInputs` gains `intent: Intent | None` and `dossier: list[str]` (purpose,
functional, non-functional, branching: one line each from the accepted dossier). The PO
prompt gets one of two rules:

- **Intent present:** "The owner's vision, targets and sprint goals are fixed. Build the
  milestones around them; milestone 1 must serve the owner's sprint 1 goal."
- **No intent:** "Derive 2 to 4 goals from the dossier. Weigh whether the project can make
  money, whether it looks like a personal project, and what it does today. State each
  judgement as an assumption."

The grounding check gains: every assumption about monetization or personal use names the
dossier section or file it came from.

## D4. Phase 2

Triggered by the question sweep when the session's questions are all answered or past
`decide_at`:
1. Answers are added as owner facts; defaults of unanswered questions become
   `Assumption(from_question=…)`.
2. The Manager revises once (same limits, grounding check, one retry).
3. The direction is stored `proposed`; `Decision(type=ROADMAP)` filed; one email. Direction
   questions skip the PO judgment meeting.
4. Approve → `approved` (supersedes the last). Reject with a reason → a new session with
   `owner_reason`. Edit on the page → a new approved version (by the owner).

## D5. Settling a sprint goal

`settle_goal(project, sprint)` runs when sprint `n` is approved, for sprint `n + 1`:

1. Owner goal for `n + 1` in intent → `source = owner`, done.
2. Else the PO drafts a goal from: the direction's milestone for `n + 1`, the accepted
   dossier, the last sprint audit (`sprint-audit`), and recent merges. Each part of the
   goal cites one of these. A `sprint_goal` question is filed with the draft as
   `default_answer`, a `why`, and `decide_at = min(72 h, half the planning cadence)`.
3. Owner answers (confirm or edit) → `source = confirmed`.
4. `decide_at` passes, or planning is due first → the CTO, PO and PE each review the draft
   in one short meeting (transcript stored) and return the goal; the Manager records it
   with `source = unconfirmed`. Planning then drops any high-risk item and says so.

The question never blocks: planning runs on whichever goal is settled when it is due.

## D6. Planning

`StructuredSprintPlan` gains `goal_source: owner|confirmed|unconfirmed` and
`milestone: str`. With `source = owner`, the plan's `goal` is the owner's text, unedited
(checked; a mismatch is a grounding failure and the text is restored). The proposal and
the Sprint board show the source: "Set by you", "Confirmed by you", "Not confirmed: chosen
by the CTO, PO and PE".

## D7. Web

- **Intent overlay** from the project card (HQ and project page): vision, targets, the
  next 4 sprint numbers with a goal field each, saved through `/api/settings` (an `intent`
  change kind).
- **Direction page:** status badge, vision and goals, three milestone columns with the
  current one marked, assumptions with where each came from, the transcript and attributed
  questions; approve, edit, re-plan, reject. Sprints by number only.
