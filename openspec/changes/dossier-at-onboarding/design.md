# Dossier at onboarding: design

## D1. The job

`JobKind.DOSSIER_ANALYSIS`, dedupe `<tenant>:<project>:dossier_analysis[:onboarding]`.
The handler clones the repo (`working_tree`), runs the readers (D3), runs the discoverer
with the v2 sections, verifies, stores the draft, opens the PR (D5), then queues the next
steps (D6). A run record (`kind=analysis`) records each step: `clone`, `read`, `draft`,
`verify`, `pr`, `queue_next`.

- Machinery failures (clone, model parse, GitHub 5xx) requeue the job; attempt 3 fails the
  run with `kind=machinery` and still queues D6, so a broken analysis never blocks the
  project.
- A verification failure after the discoverer's own retry is a `grounding` failure: the
  draft is stored as `rejected` with the verifier log and D6 runs.
- Budget: the analysis is metered to its run. A tenant over budget gets a `policy` failure
  naming the budget.

## D2. Sections

```python
REQUIRED_SECTION_ORDER_V2 = (
  PURPOSE, FUNCTIONAL, NON_FUNCTIONAL, BUILD, INFRA, BRANCHING,
  ARCHITECTURE, DATA, SECURITY, HOT_SPOTS, TECH_DEBT, INCIDENTS, QUESTIONS,
)
```

`crew_version = "discoverer/v2"`. Readers of a v1 dossier keep working: the digest reads
sections by name and an absent section is empty. `PURPOSE` may cite the owner's
onboarding answers as `owner:onboarding` (a source the verifier accepts only if that
answer exists); everything else cites the repo.

## D3. Working agreement readers

Deterministic; each returns `WorkingAgreement(text, kind: stated|inferred, evidence)`.

| Reader | Source | Example |
|---|---|---|
| default branch | GitHub repo | stated: "Pull requests target `main`" |
| protection | branch protection API | stated: "`main` requires 1 review and `ci` to pass" |
| deploy branches | `.github/workflows/*` `on.push.branches` with a deploy step; `vercel.json` `git.deploymentEnabled` | stated: "Production deploys from `release`" |
| contributing | `CONTRIBUTING.md`, `.github/pull_request_template.md` | stated, quoting the line |
| merge pattern | last 200 merge commits: which branches merge into which | inferred: "Changes reach `release` by merging `main` into it" |

The discoverer's branching section gets the agreements as input and may only restate
them. The verifier rejects a branching claim with no matching agreement.

## D4. Citations

`path:start-end` (as today), `branch-protection:<branch>` (checked via the API at
analysis time), `commits:<from>-><to>` (checked by counting matching merges in the history
read in D3), and `owner:onboarding`. A claim marked inferred renders as "(inferred)".

## D5. PR, then ask

1. Verified draft → `EngineerOutput` override (as today) → PR on a `minions/dossier`
   branch, touching only the dossier path. Ready for review, not draft.
2. File `Decision(type=DOSSIER_MERGE, risk=low, pr_number, head_sha, draft_id)` and notify.
3. Approve → the PR review-loop sweep gains a dossier rule, so no new module calls
   `merge_pull_request` (today: the review loop and `autonomy/act.py`) (`merge_dossier_pr`): merge only if the decision is approved, the
   PR is open, its head is `head_sha`, and its changed paths are exactly the dossier path.
   The owner's approval stands in for the crew review and the risk gate; the merge freeze
   and the client's branch refusal still apply. Draft → `merged`.
4. Reject → close the PR with a comment; draft → `kept`.
5. Head changed (a person pushed) → the decision is superseded and a new one asks again.

One open dossier PR per project: a refresh force-updates the `minions/dossier` branch and
re-files the decision. This replaces the refresh flow's ask-before-open.

## D6. What happens next

After the analysis ends (any outcome): queue `direction_session` (`ten-sprint-plan`), then
`weekly_planning` and `scrum` with the same dedupe keys onboarding used. Planning reads
`accepted_dossier()` = latest `merged` or `kept`, else the latest verified draft (the PR
may still be waiting for the owner).
