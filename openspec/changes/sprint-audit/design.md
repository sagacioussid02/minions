# Sprint audit: design

## D1. Table

```sql
sprint_audits(
  id uuid PK, tenant_id uuid NOT NULL, project text NOT NULL,
  decision_id text NOT NULL, sprint_number int,
  verdict text NOT NULL CHECK (verdict IN ('valid','thin','invalid')),
  reasons jsonb NOT NULL,            -- [{code, text, prs: [n]}]
  prs jsonb NOT NULL,                -- [{number, task, classes, lines, meaningful, why}]
  closed_by text NOT NULL,           -- 'all_tasks_ended' | 'next_plan_approved'
  rules_version text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, decision_id, rules_version)
)
```

RLS, grants and SCOPED_TABLES as for the other tenant tables. Insert only; a re-audit
after a rules change is a new `rules_version` written by a CLI backfill, not an update.

## D2. Meaningful

```python
IGNORED = lock files, generated (dist/, build/, *.min.*, vendored, snapshots), binary
SIZE = additions + deletions over non-ignored files

meaningful(pr, task_kind) =
    ("code" in classes or "tests" in classes) and SIZE_code_tests >= 10
    or task_kind == "docs"   and "docs" in classes   and SIZE_docs >= 5
    or task_kind == "devops" and classes & {"ci","config","deps"} and SIZE >= 3
```

A PR whose only changes are whitespace (every patch line differs only in whitespace) is
not meaningful. Thresholds live in one place with tests at each edge. `why` records the
classes and sizes in words: "12 lines of code in 2 files".

## D3. Trace

PR → task: `Closes #N` against the sprint's issues, or the engineer run's
`decision_id`/task id. Task → goal: the task is an item of the approved plan of this
sprint (plan items carry the goal by construction). A PR with no task in this sprint is
`untraced`.

## D4. Verdict rules (in order)

1. No merged PR → `invalid` ("No pull request merged").
2. No meaningful merged PR → `invalid` ("Nothing merged changed the code: #12 changed 2
   lines of docs").
3. Shipped meaningful tasks < half of planned tasks → `thin`.
4. Any untraced merged PR → `thin` ("#15 does not belong to any task of this sprint").
5. Else `valid`.

Reasons collect every rule that matched (rules 3 and 4 can both apply).

## D5. When it runs

In the execute-approved sweep, after `_close_launch_sprints`: for each approved sprint
decision with no audit row, if `is_closable(tasks)` or a later sprint's plan is approved,
audit it. GitHub reads are the only I/O; a failure is a machinery failure on the audit's
run and retried next sweep (3 attempts, then the run fails and planning reads "audit
unavailable"). No model call, so no spend.

## D6. Planning

`PlanningContext.last_audit = (verdict, reasons)`. Prompt: "The last sprint was judged
{verdict}: {reasons}. Your plan must say what it changes because of this." For `thin` and
`invalid`, the plan's `addresses_audit` field must be non-empty, or the grounding check
retries once and then files the plan with the gap noted.

## D7. Web

`lib/sprint-audit.ts` reads the row. Sprint board: a verdict chip on each closed sprint,
reasons on expand, each PR linked. Project page: the last verdict in the sprint summary.
Both read the same row.
