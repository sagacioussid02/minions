"""Team resilience core (openspec team-resilience, Stage 1: observe only).

Pure functions and records: a scoped project picture in, observations and
canonical concerns out. No I/O, no LLM, no effects. Nothing here pauses,
repairs, offers or notifies; later stages build on these records behind
their own owner-approved switches.
"""

from minions.resilience.concerns import Concern, coalesce
from minions.resilience.detectors import Observation, detect_all
from minions.resilience.identity import FailureEvidence, FailureId, failure_id
from minions.resilience.picture import (
    Attempt,
    CheckFact,
    ClaimFact,
    OwnerInput,
    PrFact,
    ProjectPicture,
    ReadOutcome,
    Scope,
)
from minions.resilience.progress import ProgressState, classify_progress
from minions.resilience.render import render_picture

__all__ = [
    "Attempt",
    "CheckFact",
    "ClaimFact",
    "Concern",
    "FailureEvidence",
    "FailureId",
    "Observation",
    "OwnerInput",
    "PrFact",
    "ProgressState",
    "ProjectPicture",
    "ReadOutcome",
    "Scope",
    "classify_progress",
    "coalesce",
    "detect_all",
    "failure_id",
    "render_picture",
]
