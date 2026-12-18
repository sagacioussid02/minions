# Engineer conflicts (R16)

## Why

When a PR conflicts with main, the owner sweep merges the base into the branch (an LLM resolves
simple hunks). When it cannot, it comments "could not merge" with a one-line reason and emails
the owner. R16 asks for an analysis: what conflicts, why (what changed on both sides), and what
resolving it solves, and for the verification gates to run again after a resolution.

## What changes

- `conflicts/analyze.py`: for each conflicted file, the PR's commits and the base's commits since
  the merge base that touch it, with their subjects; a short what / why / what-it-solves text.
- A resolved conflict posts the analysis with "resolved", and the PR is verified again on its
  new head (engineer-loop D1 runs per head SHA; reviews already restart on a new head).
- A conflict the crew cannot resolve becomes a question (`ask`, blocks `pr:<url>`) whose
  context is the analysis, never a bare "blocked".
