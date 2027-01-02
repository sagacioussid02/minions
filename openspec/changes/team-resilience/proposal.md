# Team resilience: notice, diagnose and fix on the go

## Why

Owner direction (Sidd, Jan 2, 2027):

> "In every case team should be able to be intelligent enough to identify
> issues and fix it on the go if it appears. That's what a team in real org
> does! The error categories can be so many and I want team to be resilient
> enough."

And earlier the same morning: the crew "is set of AI agents working
individually and not as a team ... the team should have learned something is
wrong in main and not in their PRs".

An HQ QA pass on Jan 2 found the portfolio had merged no real crew change for
five days while HQ showed the owner nothing that needed him. The ten findings
are different kinds of failure, but they share one shape: **every signal was
already recorded, each role saw only its own slice, nobody put the slices
together, and nothing reached the owner as a ready decision.**

| # | What happened (Jan 2 QA pass) | Who saw a piece of it |
|---|---|---|
| F1 | A project's main stopped installing (dependency version clash). One task retried 76 times; its job died 62 times in 5 days. No fix PR. | Engineer (each retry), job runner, incident sweep |
| F2 | A project's main failed its own new CI. Two PRs failed the same checks, each hit its repair cap alone. A person found the cause. | QA and TTL per PR, fix loop per PR |
| F3 | Four crew-approved PRs on a project with no CI are left for the owner every 10 minutes, forever. | Merge gate, every sweep |
| F4 | A PR says it adds a CI workflow but adds three READMEs; another changes 0 files while claiming a passing file. | Reviewers, claims check |
| F5 | The owner wrote "merge it" twice; neither matched the fixed options, the default applied, the PR is still open. | Question store |
| F6 | A new tenant's first proposal timed out 8 minutes after it was made; nothing has happened since (14 days). | Planning, approval timeout |
| F7 | Two escalations, a month old, ask the owner to read review comments himself. | Fix loop |
| F8 | One feature became three PRs on the same files; one project planned every hour and ran six sprints in three days. | Planning, engineer |
| F9 | The same two questions were asked and withdrawn about every hour (125 in 7 days). | Question filer |
| F10 | HQ counted role labels and pipeline steps as crew; a sprint was marked met with no crew merge in months. | Dashboard, sprint close |

Adding a rule per row would not help: the next failure will be an eleventh
kind. What is missing is the loop a real team runs without being told:
**notice that progress stopped or something keeps failing, work out why
together, fix what is yours to fix, and bring the owner one clear question
when only he can decide.**

## What already exists (main, Jan 2)

- `incidents/` (self-healing-ops): detects repeating and spreading **job**
  failures and stalled rituals, opens one incident per signature, diagnoses
  platform bugs. It looks at the platform's jobs, not at a project's own
  repo, PRs or owner answers, and it does not reach the owner as an offer.
- `crew_context/` (crew-context): a per-role bundle of project facts. It has
  no live health (main's CI, open PRs and their files, recent failures).
- `initiative/` (crew-initiative): proposes work when there is capacity, with
  `auto` / `default_yes` / `owner` tiers. It proposes features and chores, not
  repairs of a stuck pipeline.
- `questions/`, `owner_answer_*` (owner-answer-receipts, question-overlays):
  the owner's answers and their bindings.
- The knowledge layer (company-knowledge, K-1 to K-5): versioned project
  baselines and facts, frozen retros and scoped lessons. It records what the
  crew knows about the code and past sprints; it does not watch live health
  or act. This change reads its baseline for project facts and writes lessons
  through its lesson path instead of building parallel ones.
- `learning/`, `lessons/`: lessons recorded after the fact.
- The merge gate (`autonomy/gates.py`), the fix-loop cap and the PR review
  loop, which each decide alone per PR.

## What changes

One loop per project, run by the team, with four parts:

1. **One shared picture (no LLM).** A per-project health snapshot every role
   reads before it acts: default branch head and its check result, open PRs
   with the files they touch and their check results, recent failure
   signatures from every source (jobs, preflight, CI, fix loops, gates,
   question outcomes), the last crew merge, and what is waiting on the owner.
   It extends the crew-context bundle; it is derived from existing stores.

2. **Generic stall and repeat detection (no LLM).** Not one rule per failure
   kind. A small fixed set of *shape* detectors over the picture:
   - **No progress:** planned or approved work exists but nothing merged in a
     window, or a tenant has never had a PR.
   - **Same failure, again:** one failure signature recurs past a threshold,
     from any source, for one item or across items.
   - **Correlated failure:** two or more items fail with the same signature,
     or an item fails the same way the default branch does.
   - **Said vs did:** a recorded claim disagrees with the artifact (PR body
     vs diff, sprint close vs merges, a count vs its source).
   - **Unconsumed owner input:** an owner answer or approval exists and no
     later record acted on it.
   - **Churn:** the same item, question or plan is created and withdrawn or
     replaced repeatedly.
   Each detection opens or updates one **team concern** keyed by project and
   signature. A concern is a record, like an incident, scoped to a project.

3. **Team triage (bounded LLM).** The project's lead roles (Tech Team Lead,
   Principal, QA, Manager) look at the concern with the same picture and
   agree a likely root cause and a next step. The step is classified by the
   existing permission rules (`settings/permit.py`, never-classes, risk
   floor): **within bounds** (the crew may do it now) or **needs the owner**.
   Per-item loops that the concern covers (fix rounds, retries, re-asks) are
   paused while it is open, so the team stops repeating the failure.

4. **Fix on the go, or one ready offer.** A step whose every operation an
   existing permit covers goes through the normal path: an issue in the work
   queue, a PR through preflight, review and the merge gate. Operations with
   no authorized consumer today (closing PRs, updating branches, opening
   draft PRs) are prepared privately for the owner to do directly; his yes
   does not create an executor. A step that needs the owner becomes **one**
   offer per concern, with the work already prepared and his answer as a
   typed option ("Main fails its checks and two open PRs duplicate a third.
   Fix main and close them?"). On his yes the prepared work proceeds through
   the normal gates; on no, the concern records it and stays quiet until the
   facts change. When the concern clears, a lesson is written.

The ten findings above are the acceptance tests (`design.md` D7). Failures
the six shapes do not see are treated as unknown, not as covered.

## Stages

**Stage 1: observe only.** The shared picture, the detectors, observations
and concerns, shown in HQ and the crew room. No LLM, no pause, no triage, no
repair, no new notification. Success: replaying Jan 2's data raises one
concern per finding F1-F10, and the negative fixtures stay quiet.

**Stage 2: pause, triage and offer.** Behind its own owner-authorized flag,
shadow first. Holds are scoped to the exact repeat-spend path; offers carry
privately prepared, inert work.

**Stage 3: repair.** Authorized repairs run through the existing gates,
independently approved, with rollback and drain safety. A stage flag is not
consent: every effect still needs its own authority (design D5).

Success is measured, not claimed: unique retries, duplicate PRs, spend,
time to verified recovery, owner touches, healthy throughput and false
holds, before and after, plus two clean live sprint proofs (design D8).

## What stays

- The four safety rules, the GitHub client's branch refusal, the merge gate,
  preflight, the never-auto-approve classes and the owner's existing
  permission settings. The loop adds no new authority: it can only do what
  the crew may already do, and everything else becomes an offer.
- Platform bugs stay with `incidents/`. A concern whose cause is the
  platform hands off to an incident instead of asking the crew to fix it.
- Dry-run default, frugal tiers and per-project budgets.

## Non-goals

- No new migration, cron or setting in this change: specs only.
- No auto-merge of repairs that the owner's settings don't already allow.
- No free-text owner answers treated as authority; offers carry typed options.
