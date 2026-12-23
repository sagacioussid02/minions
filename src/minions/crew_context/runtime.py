"""Getting the context to the agents (crew-context D4).

A crew enters ``for_run(project)`` once; every agent it makes in that scope
reads the same rendered context, shared seats (QA, audit) included. Outside a
scope, a project agent's own project is used. The context is built once per
(tenant, project) and kept for a few minutes, so a run never reads the stores
once per agent.

With no database configured the context is not built and agents run as they
did before; the run, if there is one, notes "context unavailable". The
lookup is best effort throughout: it never fails a crew run.
"""

from __future__ import annotations

import contextvars
import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from minions.agents.base import MinionAgent
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

UNAVAILABLE = "context unavailable"
TTL_SECONDS = 300.0

_run_project: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "minions_crew_context_project", default=None
)
_cache: dict[tuple[str | None, str], tuple[float, str | None]] = {}
_noted: set[object] = set()


def _tenant() -> str | None:
    from minions.db.connection import active_tenant
    from minions.runs.api import resolve_tenant

    return resolve_tenant(active_tenant())


def _manifest(tenant_id: str | None, project: str) -> Manifest | None:
    from minions.runs.api import resolve_tenant

    if tenant_id and tenant_id != resolve_tenant(None):
        from minions.config.portfolio_per_tenant import load_tenant_manifests

        return load_tenant_manifests().get(f"{tenant_id}:{project}")
    from minions.crew_context.build import repo_root
    from minions.models.manifest import load_active_manifests

    return load_active_manifests(repo_root() / "projects").get(project)


def _build(tenant_id: str | None, project: str) -> str | None:
    from minions.crew_context.build import build_context, sources_for
    from minions.crew_context.model import render

    m = _manifest(tenant_id, project)
    if m is None:
        return None
    return render(build_context(tenant_id, m, sources_for()))


# Swapped in tests; the default builds from the configured stores.
builder: Callable[[str | None, str], str | None] = _build


def enabled() -> bool:
    from minions.db.connection import has_database_url

    try:
        return has_database_url()
    except Exception:  # noqa: BLE001
        return False


def context_text(project: str | None, *, tenant_id: str | None = None) -> str | None:
    """The rendered context for ``project``, or None when it is unavailable."""
    if not project or not enabled():
        return None
    tid = tenant_id or _tenant()
    key = (tid, project)
    hit = _cache.get(key)
    now = time.monotonic()
    if hit is not None and now - hit[0] < TTL_SECONDS:
        return hit[1]
    try:
        text = builder(tid, project)
    except Exception as e:  # noqa: BLE001 - the context never fails a run
        logger.warning("crew context for %s unavailable: %s", project, e)
        text = None
    _cache[key] = (now, text)
    return text


def clear_cache() -> None:
    _cache.clear()


@contextmanager
def for_run(project: str | None) -> Iterator[None]:
    """Agents made inside this scope read ``project``'s context."""
    token = _run_project.set(project)
    try:
        yield
    finally:
        _run_project.reset(token)


def for_agent(agent: MinionAgent) -> str | None:
    """The context ``agent`` reads: its run's project, else its own."""
    text = context_text(_run_project.get() or agent.project)
    if text is None:
        _note_unavailable()
    return text


def _note_unavailable() -> None:
    try:
        from minions.runs.api import current_run

        run = current_run()
        if run is not None and run.id not in _noted:
            _noted.add(run.id)
            run.note(UNAVAILABLE)
    except Exception:  # noqa: BLE001
        pass


def with_context(
    messages: list[dict[str, str]], *, tenant_id: str | None, project: str
) -> list[dict[str, str]]:
    """``messages`` with the context ahead of the system message (direct LLM calls)."""
    text = context_text(project, tenant_id=tenant_id)
    if text is None or not messages or messages[0].get("role") != "system":
        return messages
    first = {**messages[0], "content": f"{text}\n\n{messages[0]['content']}"}
    return [first, *messages[1:]]
