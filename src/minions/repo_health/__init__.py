"""Per-project repo-read (clone) failure state for the planning sweep (#518)."""

from minions.repo_health.store import (
    CloneFailureState,
    CloneHealthStore,
    CloneHealthStoreLike,
    apply_failure,
    cooldown_for,
    error_signature,
    in_cooldown,
)
from minions.repo_health.store_factory import make_clone_health_store

__all__ = [
    "CloneFailureState",
    "CloneHealthStore",
    "CloneHealthStoreLike",
    "apply_failure",
    "cooldown_for",
    "error_signature",
    "in_cooldown",
    "make_clone_health_store",
]
