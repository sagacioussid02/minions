"""Authorized inputs for a refresh (company-knowledge K-2 step 2).

:class:`TenantSource` reads one tenant project with that tenant's GitHub App
installation grant only. There is no public or operator-token fallback for a
tenant project: a repo the grant does not reach is "no access".

* The checkout is a working tree keyed by tenant, project id and generation,
  and its remote must be the manifest's repo.
* The GitHub client is for the manifest's repo; any other client is refused.
* The default head is read from the remote, and the snapshot is read from Git
  objects at that SHA.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from minions.intelligence.collect import GitHubInputs, GitSnapshot, OwnerInputs
from minions.intelligence.fingerprint import roster_hash
from minions.intelligence.refresh import NoAccess, SourceInputs, Verify
from minions.startup.identity import ProjectRef

DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "data" / "intelligence-trees"
GIT_TIMEOUT = 60


def _repo_of_url(url: str) -> str | None:
    m = re.search(r"github\.com[/:]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url.strip())
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def _safe(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Exception:  # noqa: BLE001 - an unreadable source is a gap, never "absent"
        return None


def gather_github(client: Any, sha: str, *, revision: str) -> GitHubInputs:
    """GitHub metadata for ``sha``. A failed read leaves its field None (a
    gap). Each check run keeps its own ``head_sha`` from GitHub."""

    def deployments() -> list[dict[str, Any]]:
        got = client.latest_production_deployment()
        if got is None:
            return []
        _url, _at, dsha = got
        return [{"environment": "production", "state": "success", "sha": dsha}]

    return GitHubInputs(
        check_runs=_safe(lambda: list(client.list_commit_check_runs(sha))),
        deployments=_safe(deployments),
        open_issues=_safe(
            lambda: [{"number": getattr(i, "number", None)} for i in client.list_open_issues()]
        ),
        open_prs=_safe(
            lambda: [{"number": p.get("number")} for p in client.list_open_pull_requests()]
        ),
        revision=revision,
    )


def gather_owner(
    *, direction: Any | None, direction_read: bool, roster: Mapping[str, str] | None
) -> tuple[OwnerInputs, str | None]:
    """The owner's approved goals and team, and the direction revision."""
    goals: list[str] | None
    revision: str | None
    if not direction_read:
        goals, revision = None, None
    elif direction is None:
        goals, revision = [], "no-approved-direction"
    else:
        goals = [g.text for g in direction.body.goals]
        revision = f"{direction.id}:v{direction.version}"
    digest = roster_hash(roster)
    rev = "|".join(x for x in (revision, digest) if x) or None
    return OwnerInputs(goals=goals, roster=roster, revision=rev), revision


class TenantSource:
    """One tenant project's scoped, authorized inputs."""

    def __init__(
        self,
        manifest: Any,
        ref: ProjectRef,
        *,
        token_for: Callable[[str], str],
        client_for: Callable[[str, str], Any],
        roster_for: Callable[[Any], Mapping[str, str] | None],
        direction_for: Callable[[str, str], tuple[Any | None, bool]],
        cache_dir: Path = DEFAULT_CACHE,
    ) -> None:
        repo = getattr(getattr(manifest, "source", None), "repo", None)
        if not repo or "/" not in str(repo):
            raise NoAccess("the project names no GitHub repository")
        if getattr(manifest, "tenant_id", None) and str(manifest.tenant_id) != ref.tenant_id:
            raise NoAccess("the manifest belongs to another tenant")
        self.manifest, self.ref, self.repo = manifest, ref, str(repo)
        self.branch = str(getattr(manifest.source, "default_branch", None) or "main")
        try:
            self.token = token_for(ref.tenant_id)
        except Exception as e:  # noqa: BLE001 - no grant is no access, never a fallback
            raise NoAccess(f"no installation grant for this tenant ({type(e).__name__})") from e
        client = client_for(self.token, self.repo)
        if str(getattr(client, "repo", "")).lower() != self.repo.lower():
            raise NoAccess("the GitHub client is not for the project's repository")
        self.client = client
        self.roster_for, self.direction_for = roster_for, direction_for
        self.tree = cache_dir / ref.tenant_id / ref.project_id / f"g{ref.generation}"

    def _url(self) -> str:
        return f"https://x-access-token:{self.token}@github.com/{self.repo}.git"

    def _git(self, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *(["-C", str(cwd)] if cwd else []), *args],
            check=True, capture_output=True, text=True, timeout=GIT_TIMEOUT,
        ).stdout  # fmt: skip

    def head(self) -> str | None:
        try:
            out = self._git("ls-remote", self._url(), f"refs/heads/{self.branch}")
        except subprocess.CalledProcessError as e:
            if "403" in (e.stderr or "") or "not found" in (e.stderr or "").lower():
                raise NoAccess("the grant does not reach the repository") from None
            return None
        except (subprocess.SubprocessError, OSError):
            return None
        parts = out.split()
        return parts[0] if parts and re.fullmatch(r"[0-9a-f]{40}", parts[0]) else None

    def _checkout(self, sha: str) -> Path:
        self.tree.mkdir(parents=True, exist_ok=True)
        if not (self.tree / ".git").is_dir():
            self._git("init", "-q", cwd=self.tree)
            self._git("remote", "add", "origin", self._url(), cwd=self.tree)
        else:
            self._git("remote", "set-url", "origin", self._url(), cwd=self.tree)
        remote = _repo_of_url(self._git("remote", "get-url", "origin", cwd=self.tree))
        if remote != self.repo.lower():
            raise NoAccess("the working tree's remote is not the project's repository")
        self._git("fetch", "-q", "--depth=1", "origin", sha, cwd=self.tree)
        return self.tree

    def inputs(self, sha: str) -> SourceInputs:
        try:
            root = self._checkout(sha)
        except subprocess.CalledProcessError as e:
            raise NoAccess("the repository could not be fetched with the grant") from e
        from datetime import UTC, datetime

        roster = _safe(lambda: self.roster_for(self.manifest))
        direction, read = self.direction_for(self.ref.tenant_id, self.ref.name)
        owner, direction_rev = gather_owner(direction=direction, direction_read=read, roster=roster)
        return SourceInputs(
            snapshot=GitSnapshot(root, sha),
            github=gather_github(self.client, sha, revision=datetime.now(tz=UTC).isoformat()),
            owner=owner,
            direction_revision=direction_rev,
            roster_digest=roster_hash(roster),
        )

    def reverify(
        self, sha: str, roster_digest: str | None, direction_revision: str | None
    ) -> Verify:
        try:
            head = self.head()
        except NoAccess:
            return "no_access"
        if head is None:
            return "unavailable"
        if head != sha:
            return "moved"
        roster = _safe(lambda: self.roster_for(self.manifest))
        direction, read = self.direction_for(self.ref.tenant_id, self.ref.name)
        if not read:
            return "unavailable"
        _owner, now_rev = gather_owner(direction=direction, direction_read=read, roster=roster)
        if roster_hash(roster) != roster_digest or now_rev != direction_revision:
            return "moved"
        return "ok"


def live_source(manifest: Any, ref: ProjectRef, *, cache_dir: Path = DEFAULT_CACHE) -> TenantSource:
    """The production :class:`TenantSource` for a tenant manifest."""
    from minions.github.app_auth import get_installation_token
    from minions.github.client import GitHubClient

    def roster(m: Any) -> Mapping[str, str] | None:
        from minions.agents.roster import project_role_slots

        return {r.value: r.value for r in project_role_slots(m)}

    def direction(tenant_id: str, project: str) -> tuple[Any | None, bool]:
        try:
            from minions.direction.store import approved
            from minions.direction.store_factory import make_direction_store

            return approved(make_direction_store().history(tenant_id, project)), True
        except Exception:  # noqa: BLE001 - an unreadable direction is a gap
            return None, False

    return TenantSource(
        manifest,
        ref,
        token_for=get_installation_token,
        client_for=lambda token, repo: GitHubClient(token=token, repo=repo),
        roster_for=roster,
        direction_for=direction,
        cache_dir=cache_dir,
    )


__all__ = ["DEFAULT_CACHE", "TenantSource", "gather_github", "gather_owner", "live_source"]
