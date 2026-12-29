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
from minions.intelligence.refresh import Fence, Fenced, NoAccess, SourceInputs, Verify
from minions.startup.identity import ProjectRef

DEFAULT_CACHE = Path(__file__).resolve().parents[3] / "data" / "intelligence-trees"
GIT_TIMEOUT = 60


def _repo_of_url(url: str) -> str | None:
    m = re.search(r"github\.com[/:]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", url.strip())
    return f"{m.group(1)}/{m.group(2)}".lower() if m else None


def _safe(read: Callable[[], Any]) -> Any:
    try:
        return read()
    except Fenced:
        raise  # a lost claim or a passed deadline stops the attempt, never a gap
    except Exception:  # noqa: BLE001 - an unreadable source is a gap, never "absent"
        return None


def gather_github(client: Any, sha: str, *, revision: str, fence: Fence) -> GitHubInputs:
    """GitHub metadata for ``sha``. The fence is checked before every read,
    so an attempt that lost its claim makes no further read. A failed read
    leaves its field None (a gap). Each check run keeps its own head_sha."""

    def read(fn: Callable[[], Any]) -> Any:
        fence.check()  # Fenced propagates: the attempt stops here
        return _safe(fn)

    def deployments() -> list[dict[str, Any]]:
        got = client.latest_production_deployment()
        if got is None:
            return []
        _url, _at, dsha = got
        return [{"environment": "production", "state": "success", "sha": dsha}]

    return GitHubInputs(
        check_runs=read(lambda: list(client.list_commit_check_runs(sha))),
        deployments=read(deployments),
        open_issues=read(
            lambda: [{"number": getattr(i, "number", None)} for i in client.list_open_issues()]
        ),
        open_prs=read(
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


def roster_of(manifest: Any) -> dict[str, str]:
    """The configured team, seat by seat: each seat's stable id (role,
    project and seat number) to its display name, from the same roster logic
    the crews use. Names and seat counts are content (K-2 roster hash)."""
    from minions.agents.roster import build_project_agents

    return {a.name: a.display_name or "" for a in build_project_agents(manifest)}


class TenantSource:
    """One tenant project's scoped, authorized inputs.

    ``token_for(tenant, fresh)`` must be installation-only (no fallback);
    ``covers(token, repo)`` proves the installation lists the repo;
    ``manifest_now()`` reloads the project's configuration from its row, so
    re-verification reads the configuration as it is now."""

    def __init__(
        self,
        manifest: Any,
        ref: ProjectRef,
        fence: Fence,
        *,
        repo: str,
        token_for: Callable[[str, bool, Fence], str],
        covers: Callable[[str, str, Fence], bool],
        client_for: Callable[[str, str, Fence], Any],
        manifest_now: Callable[[], Any | None],
        roster_for: Callable[[Any], Mapping[str, str] | None] = roster_of,
        direction_for: Callable[[str, str], tuple[Any | None, bool]],
        cache_dir: Path = DEFAULT_CACHE,
    ) -> None:
        m_repo = str(getattr(getattr(manifest, "source", None), "repo", "") or "")
        if not repo or "/" not in repo or m_repo.lower() != repo.lower():
            raise NoAccess("the manifest's repository is not the project's canonical repository")
        if str(getattr(manifest, "tenant_id", "") or "") != ref.tenant_id:
            raise NoAccess("the manifest belongs to another tenant")
        if getattr(manifest, "name", None) != ref.name:
            raise NoAccess("the manifest is for another project")
        self.manifest, self.ref, self.repo = manifest, ref, repo
        self.branch = str(getattr(manifest.source, "default_branch", None) or "main")
        self._token_for, self._covers, self._client_for = token_for, covers, client_for
        self.manifest_now, self.roster_for, self.direction_for = (
            manifest_now, roster_for, direction_for,
        )  # fmt: skip
        self.tree = cache_dir / ref.tenant_id / ref.project_id / f"g{ref.generation}"
        self.token = self._grant(fence, fresh=False)

    def _grant(self, fence: Fence, *, fresh: bool) -> str:
        """An installation token that provably covers the repo, or NoAccess."""
        fence.check()
        try:
            token = self._token_for(self.ref.tenant_id, fresh, fence)
        except Fenced:
            raise
        except Exception as e:  # noqa: BLE001 - no grant is no access, never a fallback
            raise NoAccess(f"no installation grant for this tenant ({type(e).__name__})") from e
        fence.check()
        try:
            covered = self._covers(token, self.repo, fence)
        except Fenced:
            raise
        except Exception as e:  # noqa: BLE001 - an unreadable answer is not a grant
            raise NoAccess(f"the grant could not be verified ({type(e).__name__})") from e
        if not covered:
            raise NoAccess("the installation does not include the repository")
        return token

    def _url(self, token: str) -> str:
        return f"https://x-access-token:{token}@github.com/{self.repo}.git"

    def _git(self, fence: Fence, *args: str, cwd: Path | None = None) -> str:
        return subprocess.run(
            ["git", *(["-C", str(cwd)] if cwd else []), *args],
            check=True, capture_output=True, text=True, timeout=fence.timeout(GIT_TIMEOUT),
        ).stdout  # fmt: skip

    def _head_with(self, token: str, fence: Fence) -> str | None:
        try:
            out = self._git(fence, "ls-remote", self._url(token), f"refs/heads/{self.branch}")
        except subprocess.CalledProcessError as e:
            if "403" in (e.stderr or "") or "not found" in (e.stderr or "").lower():
                raise NoAccess("the grant does not reach the repository") from None
            return None
        except (subprocess.SubprocessError, OSError):
            return None
        parts = out.split()
        return parts[0] if parts and re.fullmatch(r"[0-9a-f]{40}", parts[0]) else None

    def head(self, fence: Fence) -> str | None:
        return self._head_with(self.token, fence)

    def probe(self, fence: Fence) -> tuple[str | None, str | None, str | None]:
        """The catch-up due rule's cheap reads (K-2 task 2): the remote default
        head (one ``ls-remote``, no clone), the roster hash and the direction
        revision. A value that cannot be read is None (unknown)."""
        head = self.head(fence)
        fence.check()
        roster = _safe(lambda: self.roster_for(self.manifest))
        fence.check()
        try:
            direction, read = self.direction_for(self.ref.tenant_id, self.ref.name)
        except Fenced:
            raise
        except Exception:  # noqa: BLE001 - an unreadable direction is unknown
            direction, read = None, False
        _owner, revision = gather_owner(direction=direction, direction_read=read, roster=roster)
        return head, (roster_hash(roster) if roster is not None else None), revision

    def _checkout(self, sha: str, fence: Fence) -> Path:
        self.tree.mkdir(parents=True, exist_ok=True)
        if not (self.tree / ".git").is_dir():
            self._git(fence, "init", "-q", cwd=self.tree)
            self._git(fence, "remote", "add", "origin", self._url(self.token), cwd=self.tree)
        else:
            self._git(fence, "remote", "set-url", "origin", self._url(self.token), cwd=self.tree)
        remote = _repo_of_url(self._git(fence, "remote", "get-url", "origin", cwd=self.tree))
        if remote != self.repo.lower():
            raise NoAccess("the working tree's remote is not the project's repository")
        self._git(fence, "fetch", "-q", "--depth=1", "origin", sha, cwd=self.tree)
        return self.tree

    def inputs(self, sha: str, fence: Fence) -> SourceInputs:
        from datetime import UTC, datetime

        try:
            root = self._checkout(sha, fence)
        except subprocess.CalledProcessError as e:
            raise NoAccess("the repository could not be fetched with the grant") from e
        fence.check()
        roster = _safe(lambda: self.roster_for(self.manifest))
        fence.check()
        direction, read = self.direction_for(self.ref.tenant_id, self.ref.name)
        owner, direction_rev = gather_owner(direction=direction, direction_read=read, roster=roster)
        client = self._client_for(self.token, self.repo, fence)
        if str(getattr(client, "repo", "")).lower() != self.repo.lower():
            raise NoAccess("the GitHub client is not for the project's repository")
        return SourceInputs(
            snapshot=GitSnapshot(root, sha, timeout_for=fence.timeout),
            github=gather_github(
                client, sha, revision=datetime.now(tz=UTC).isoformat(), fence=fence
            ),
            owner=owner,
            direction_revision=direction_rev,
            roster_digest=roster_hash(roster),
        )

    def reverify(
        self, sha: str, roster_digest: str | None, direction_revision: str | None, fence: Fence
    ) -> Verify:
        """A freshly minted grant that still lists the repo, the head read
        with it, and the configuration reloaded from its row now."""
        try:
            token = self._grant(fence, fresh=True)
            head = self._head_with(token, fence)
        except NoAccess:
            return "no_access"
        if head is None:
            return "unavailable"
        if head != sha:
            return "moved"
        fence.check()
        fresh = _safe(self.manifest_now)
        if fresh is None:
            return "unavailable"
        repo_now = str(getattr(getattr(fresh, "source", None), "repo", "") or "")
        if repo_now.lower() != self.repo.lower():
            return "moved"
        # The branch that defines the default head must be the one read.
        branch_now = str(getattr(fresh.source, "default_branch", None) or "main")
        if branch_now != self.branch:
            return "moved"
        roster = _safe(lambda: self.roster_for(fresh))
        fence.check()
        direction, read = self.direction_for(self.ref.tenant_id, self.ref.name)
        if not read:
            return "unavailable"
        _owner, now_rev = gather_owner(direction=direction, direction_read=read, roster=roster)
        if roster_hash(roster) != roster_digest or now_rev != direction_revision:
            return "moved"
        return "ok"


def live_source(
    manifest: Any,
    ref: ProjectRef,
    fence: Fence,
    *,
    repo: str,
    manifest_now: Callable[[], Any | None],
    cache_dir: Path = DEFAULT_CACHE,
) -> TenantSource:
    """The production :class:`TenantSource`: installation-only grants (the
    founder gets no operator-token fallback here), membership proof, and the
    project's canonical repo from its row."""
    from minions.github.app_auth import get_installation_token_strict, installation_covers_repo
    from minions.github.client import GitHubClient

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
        fence,
        repo=repo,
        token_for=lambda tenant, fresh, f: get_installation_token_strict(
            tenant, fresh=fresh, before_request=f.check, timeout_for=lambda: f.timeout(10.0)
        ),
        covers=lambda token, r, f: installation_covers_repo(
            token, r, before_request=f.check, timeout_for=lambda: f.timeout(10.0)
        ),
        # Every request (pages and follow-up reads included) is fenced and
        # its timeout clamped to the time left.
        client_for=lambda token, r, f: GitHubClient(
            token=token, repo=r, before_request=f.check, timeout_for=lambda: f.timeout(15.0)
        ),
        manifest_now=manifest_now,
        direction_for=direction,
        cache_dir=cache_dir,
    )


__all__ = [
    "DEFAULT_CACHE",
    "TenantSource",
    "gather_github",
    "gather_owner",
    "live_source",
    "roster_of",
]
