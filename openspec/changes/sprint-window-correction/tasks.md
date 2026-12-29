# Tasks

- [x] 1. Pure re-judge: find mis-windowed sprints, build the corrected
      window, re-run the audit and floor over merges inside it
      (`sprint_audit/window_correction.py`).
- [x] 2. Store trio and migration `0062_sprint_window_corrections.sql`
      (`window_corrections/`), insert only, versioned identity.
- [x] 3. Build and store a correction (`window_corrections/apply.py`),
      reading GitHub only.
- [x] 4. CLI: `minions audit window-corrections` (read-only list) and
      `minions audit correct-window <id>` (dry run by default).
- [ ] 5. HQ: show the corrected verdict beside the original.
- [ ] 6. With the owner's yes: apply the migration, dry-run all thirteen,
      review, then store them.
