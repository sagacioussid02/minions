# Design: engineer loop

## D1. The verification report (R13)

`engineer/verify.py: verify_pr(inputs) -> Verification`, pure over:

- `head_files: dict[path, text]` for the changed files and every file that imports a changed
  module (read at the PR's head SHA), plus the head tree's path list;
- `base_exports` of changed source files (read at the merge base);
- the PR diff (`list_pull_request_files`), the decision and task, the planner risk;
- CI check runs at the head SHA (name, conclusion) and the preflight record on the run.

Answers, each line generated from those inputs, never from the engineer's memory:

| Question | Source |
|---|---|
| Why is it needed? | the task title and the plan's goal line |
| What changed, where? | diff: files, lines, top directories |
| Risk, and why | `risk_floor` with its reason, and the planner's label |
| Dossier / knowledge | crew-context knowledge and dossier lines touching the same paths |
| Working agreements | the dossier's agreements: target branch, protected paths, CONTRIBUTING rules found in the diff's terms |
| New dependencies | `dependencies.py` diff of manifests |
| Tests: which gates, what result | CI checks at head + preflight steps, by name and conclusion |

Checks that **contradict** (and block in `on` mode):

- **Broken import.** A Python `from x import y` / `import x`, or a JS/TS relative or `@/`
  import, in a changed file that resolves to no file in the head tree, or names a symbol the
  target no longer defines.
- **Public export removed or renamed, or a dangling re-export** (TS/JS and Go): the
  `crews/api_surface.py` diff (#427), run on the pushed PR. A removal the plan calls for is
  excused, as before the PR opened. Python is checked through its imports: a changed file
  that imports a name a module no longer defines is a broken import.
- **Claimed gate not green.** The PR body names a gate (`tests pass`, `CI green`, `lint`) whose
  check at head did not succeed, or ran no checks at all.

`Verification(head_sha, answers, contradictions, ok)`. Posted as one PR comment
("Self-verification, from the pushed code"), replaced on a new head; stored on the engineer
run record by head SHA.

## D2. Peer review and design questions (R12)

- `_default_reviewers` adds a **peer** pass: the next engineer seat on the project that is not
  the PR's author (`owner_agent_id`), when the team has two or more engineers. Its verdict
  counts like the others in `on` mode; in shadow it is posted and recorded as advisory.
- A reviewer's structured review may carry `design_question: str | None`. When set, the
  engineer files `ask(target_role="principal_engineer", blocks=pr:<url>, why=..., default=
  "The engineer keeps the current approach")`. The question holds that PR's merge
  (question-overlays D2). The PE's next review pass on the PR is given the open design
  questions and answers them; its answer settles the question.

## D3. Merge requirements and the chain (R12, R14, R15)

`merge_requirements(record, team, mode) -> list[Requirement]`, each
`(name, met, detail)`: `peer` (when there is a peer pass), `qa` (when the team has QA,
which every preset does), `verification`, `permission` (the existing merge permit). In `on`
mode the crew merges only when all are met; otherwise the reason is the first unmet one, as
the owner handoff says today. In shadow, unmet `peer`/`verification` are recorded as
`would_block` on the merge run and do not stop the merge.

Each step lands on the task run as an event: assigned, PR opened, each review (by seat),
design question asked/answered, verification (ok/contradicted), requirements, merged or handed
off. A test follows one task from assignment to merge through those events.

## D4. The engineer's PRs (R15)

The roster's engineer page lists the seat's open PRs: state, requirements met, what waits.
From `engineer_runs` by `owner_agent_id`.

## D5. Mode

`engineer_loop_mode() -> "shadow" | "on" | "off"` from `MINIONS_ENGINEER_LOOP`. Read once per
sweep. `off`: no verification, no peer pass, requirements are today's.
