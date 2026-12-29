"""Project identity for the startup lifecycle (beta-startup-lifecycle S-0).

New startup and intelligence tables key on ``(tenant_id, project_id)``, a
uuid that never changes when a project is renamed, plus the project's
``current_generation``, which a repo replacement bumps. Existing stores key
on the display name; :class:`ProjectRef` is the adapter between the two.

Enrollment is OFF. :func:`enrollment_enabled` is False unless the
``MINIONS_BETA_ENROLLMENT`` environment variable is exactly ``on``, and no
code in this change sets a project's ``startup_mode`` to ``beta``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

StartupMode = Literal["legacy", "beta"]
STARTUP_MODES: tuple[StartupMode, ...] = ("legacy", "beta")


class ProjectRefError(LookupError):
    """A project reference that resolves to no project, or to more than one."""


@dataclass(frozen=True)
class ProjectRef:
    """One tenant project, by id, name and generation."""

    tenant_id: str
    project_id: str
    name: str
    generation: int = 1
    startup_mode: StartupMode = "legacy"

    def __post_init__(self) -> None:
        # Normalise both ids to canonical uuid text, so a key built from a
        # uuid column and one built from text never differ (#719).
        object.__setattr__(self, "tenant_id", str(UUID(str(self.tenant_id))))
        object.__setattr__(self, "project_id", str(UUID(str(self.project_id))))
        if self.generation < 1:
            raise ValueError("generation starts at 1")
        if self.startup_mode not in STARTUP_MODES:
            raise ValueError(f"unknown startup mode: {self.startup_mode!r}")

    @property
    def enrolled(self) -> bool:
        return self.startup_mode == "beta"

    def key(self) -> str:
        """The generation-scoped key every startup record uses."""
        return startup_key(self.tenant_id, self.project_id, self.generation)


def startup_key(tenant_id: object, project_id: object, generation: int) -> str:
    """``<tenant uuid>:<project uuid>:g<generation>``, canonical text.

    The one place the key is spelled. The web app's helper must produce the
    same text for the same inputs (task 1's cross-language test)."""
    if generation < 1:
        raise ValueError("generation starts at 1")
    return f"{UUID(str(tenant_id))}:{UUID(str(project_id))}:g{int(generation)}"


def enrollment_enabled() -> bool:
    """Whether new projects may be enrolled in the Beta startup. Off by default."""
    return os.environ.get("MINIONS_BETA_ENROLLMENT", "") == "on"


def ref_from_row(row: Any) -> ProjectRef:
    """A ProjectRef from a ``(tenant_id, project_id, project, current_generation,
    startup_mode)`` row."""
    return ProjectRef(
        tenant_id=str(row[0]),
        project_id=str(row[1]),
        name=str(row[2]),
        generation=int(row[3]),
        startup_mode=row[4],
    )


_REF_COLS = "tenant_id, project_id, project, current_generation, startup_mode"


def resolve_project_ref(
    cur: Any, tenant_id: str, *, name: str | None = None, project_id: str | None = None
) -> ProjectRef:
    """Resolve one tenant project by name or id, through ``cur``.

    Exactly one of ``name`` and ``project_id``. Raises
    :class:`ProjectRefError` when nothing matches, or when a name matches
    more than one row (a name collision is refused, never guessed)."""
    if (name is None) == (project_id is None):
        raise ValueError("pass exactly one of name and project_id")
    if name is not None:
        cur.execute(
            f"SELECT {_REF_COLS} FROM tenant_projects WHERE tenant_id = %s AND project = %s",
            (tenant_id, name),
        )
    else:
        cur.execute(
            f"SELECT {_REF_COLS} FROM tenant_projects WHERE tenant_id = %s AND project_id = %s",
            (tenant_id, project_id),
        )
    rows = cur.fetchall()
    if not rows:
        raise ProjectRefError(f"no project {name or project_id!r} for this tenant")
    if len(rows) > 1:
        raise ProjectRefError(f"project name {name!r} matches {len(rows)} projects; refused")
    return ref_from_row(rows[0])


def refuse_name_collision(cur: Any, tenant_id: str, name: str) -> None:
    """Raise :class:`ProjectRefError` when the tenant already has a project
    with this display name, so a new project never shares a name-keyed
    store's rows with an old one."""
    cur.execute(
        "SELECT 1 FROM tenant_projects WHERE tenant_id = %s AND project = %s LIMIT 1",
        (tenant_id, name),
    )
    if cur.fetchone() is not None:
        raise ProjectRefError(f"this tenant already has a project named {name!r}")


__all__ = [
    "STARTUP_MODES",
    "ProjectRef",
    "ProjectRefError",
    "StartupMode",
    "enrollment_enabled",
    "ref_from_row",
    "refuse_name_collision",
    "resolve_project_ref",
    "startup_key",
]
