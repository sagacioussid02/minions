# Design: engineer learning

## D1. Capture

When a reviewer posts (review loop), `capture_review(record, reviewer, review)` writes one
`AgentLearningRecord` for the PR's author seat (`owner_agent_id`), `source_type="review"`,
`source_id=<pr_url>#<role>#<round>`, `kind="process"`, the fact being the review summary, and
`themes` (payload) from `themes_of(text)`: keyword rules per theme, pinned by tests. Only
`changes_requested` and comments with an actionable verb count toward themes; approvals are
stored without themes.

## D2. Guidance

`guidance_for(seat, reviews)`: over the seat's last 5 reviewed PRs, each theme raised on 2 or
more becomes one line, most frequent first, at most 4 lines. The engineer crew adds them to the
seat's prompt under "From your reviews". Recomputed from the stored reviews each time; no
separate store.

## D3. Measured and shown

Per theme: PRs raising it before the guidance first appeared, and since. The roster page and
the CLI show the lines with those counts, so "review feedback measurably changes later PRs"
is a number the owner can read.
