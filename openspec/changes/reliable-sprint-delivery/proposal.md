# Reliable sprint delivery

## Why

A useful sprint ends with a reviewed improvement, a judgment against agreed KPIs, and another sprint able to start. The live disposable project reached a dossier but skipped first planning for want of a brief (#543). On current main, normal-cadence planning also waits for an in-flight sprint with an open PR (#548), a project-wide guard introduced to prevent duplicate work (#229). Launch mode partially relaxes this guard; neither mode proves sustained, useful output. The merged display changes (#546, #547) don't change these behaviors.

## What changes

- Persist the owner-visible sprint contract and a replayable lifecycle, with separate planning, execution approval, and dossier decision states.
- Draft on repository evidence; ask one actionable question when genuinely blocked, and promptly resume the first draft after a valid answer.
- Open a planning opportunity at each agreed boundary even if older work remains open; dispatch only independently approved work and within live capacity, budget and repository constraints.
- Freeze an evidence-backed KPI judgment and keep residual work traceable to its original sprint; verify a change in the next sprint's process, not merely a lesson written down.
- Keep HQ a consumer of these facts. This change specifies testable read contracts, not a new UI.

## Scope and gates

Tenant projects only; no changes to founder workflows, approval authority, risk floors, merge rules, infrastructure approval, budget enforcement or store cutover. #166 stays a separate beta gate. Align existing always-busy-crew, sprint-audit, ground-sprint-planning and ten-sprint-plan behavior on the new path rather than introducing competing lifecycle writers. Roadmap items are suggestions, not executable commitments. Review the spec and cutover design first; no implementation or rollout authorization is implied.
