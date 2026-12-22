"""The owner's intent after a sprint is planned (ten-sprint-plan D1).

A goal is set for a sprint that has not been planned yet. Once that sprint is
planned, its goal leaves the intent section; the settings history keeps it.
"""

from __future__ import annotations

import logging

from minions.settings.store import SettingsStoreLike, StaleSettingsError

logger = logging.getLogger(__name__)

# Who the history names for this change.
PLANNER = "crew:planning"


def drop_planned_goals(store: SettingsStoreLike, tenant_id: str, project: str, sprint: int) -> bool:
    """Drop the goals for sprints up to ``sprint``. True when something changed.

    Compare-and-set: if the owner saves at the same moment, read again and
    retry once; never overwrite their change."""
    for _ in range(2):
        stored = store.get(tenant_id, project)
        if stored is None:
            return False
        intent = stored.settings.intent
        kept = intent.without_planned(sprint)
        if kept.sprint_goals == intent.sprint_goals:
            return False
        updated = stored.settings.model_copy(update={"intent": kept})
        try:
            store.save(tenant_id, project, updated, by=PLANNER, expected_version=stored.version)
        except StaleSettingsError:
            continue
        return True
    logger.warning("planned goals for %s stay in the intent: settings kept changing", project)
    return False
