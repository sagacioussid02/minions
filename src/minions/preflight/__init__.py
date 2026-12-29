"""Engineer preflight execution — sandboxed build/test before a PR opens.

See ``openspec/changes/engineer-preflight-execution/`` for the contract.

Engineer crew flow with preflight wired in:

    produce FilePatch[]
        → filter_files (forbidden-path safety)
        → run_preflight(patches, manifest, repo_clone)
            ├─ ok=True  → open PR with verified patches
            └─ ok=False → up to two correction attempts with the gate
                          output in the prompt (#428)
                ├─ ok=True  → open PR
                └─ ok=False → file Question Record, skip PR

Steps are the project's derived execution profile (#428, see
``preflight.profile``); inapplicable steps are dropped as recorded
profile adjustments, never as silent failures.

No new Decision Records are filed by preflight. Failures land as Question
Records (operator action surface) or as ``EngineerResult(skipped=True)``.
"""

from minions.preflight.models import (
    PreflightConfig,
    PreflightReport,
    PreflightStepResult,
    ProfileAdjustment,
)

__all__ = ["PreflightConfig", "PreflightReport", "PreflightStepResult", "ProfileAdjustment"]
