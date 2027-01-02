"""Scoped GitHub REST client.

By design this client cannot:
  - push commits to ``main``/``master``/``trunk``/``develop`` (refused at
    the client level AND by server-side branch protection on the repo)

These are belt-and-suspenders against any prompt-injection or mistake that
gets past the agent's safety preamble. PR merge is allowed only through the
explicit ``merge_pull_request`` method, which lets GitHub branch protection make
the final decision.
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from minions.github.models import BranchRef, Issue, PullRequest, Repo


class GitHubError(RuntimeError):
    """A GitHub API call failed."""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class ProtectedBranchError(RuntimeError):
    """The caller attempted to write to a protected branch name."""


_PROTECTED_BRANCHES: frozenset[str] = frozenset({"main", "master", "trunk", "develop"})
# Environments treated as production when GitHub does not flag it itself (#262).
_PRODUCTION_ENVIRONMENTS: frozenset[str] = frozenset({"github-pages", "production"})


@dataclass(frozen=True)
class ReadResult:
    """A strict read: the items, and whether the read is provably complete.

    ``outcome`` is ``complete``, ``truncated`` (more pages or a total count
    above what was returned), ``unreadable`` (wrong shape or error) or
    ``no_access`` (401/403/404). Never an empty complete list for a read
    that was not provably complete.
    """

    items: list[dict[str, Any]]
    outcome: str
    detail: str = ""


def _status_outcome(e: GitHubError) -> str:
    return "no_access" if e.status_code in (401, 403, 404) else "unreadable"


def _json_or_none(r: httpx.Response) -> Any:
    """The body, or None when it is not JSON (a strict read says unreadable)."""
    try:
        return r.json()
    except ValueError:
        return None


def _pos_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _nonneg_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def _is_sha(v: str) -> bool:
    return len(v) == 40 and all(c in "0123456789abcdef" for c in v)


class GitHubClient:
    """Thin REST client scoped to a single repo."""

    def __init__(
        self,
        *,
        token: str,
        repo: str,
        api_base: str = "https://api.github.com",
        transport: httpx.BaseTransport | None = None,
        timeout: float = 30.0,
        before_request: Callable[[], None] | None = None,
        timeout_for: Callable[[], float] | None = None,
    ) -> None:
        """``before_request`` and ``timeout_for`` are optional and unset for
        every existing caller: the knowledge refresh (company-knowledge K-2)
        uses them to check its fence before each HTTP request (pages and
        follow-up reads included) and to clamp each request's timeout to the
        time it has left."""
        if "/" not in repo or repo.count("/") != 1:
            raise ValueError(f"repo must be 'owner/name', got {repo!r}")
        self.repo = repo
        self._before_request = before_request
        self._timeout_for = timeout_for
        self.api_base = api_base.rstrip("/")
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "minions-org/0.0.1",
        }
        self._client = httpx.Client(
            base_url=self.api_base,
            headers=headers,
            timeout=timeout,
            transport=transport,
        )
        # #318: cached per instance by repo_has_ci_workflows(); a sweep opens
        # one client per repo, so this costs at most one extra API call.
        self._has_ci_workflows: bool | None = None
        self._has_ci_workflows_checked = False

    # ---- Lifecycle ----

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> GitHubClient:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ---- Internals ----

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Any | None = None,
        params: Any | None = None,
    ) -> httpx.Response:
        if self._before_request is not None:
            self._before_request()  # may raise; nothing is sent then
        extra: dict[str, Any] = {}
        if self._timeout_for is not None:
            extra["timeout"] = self._timeout_for()
        try:
            response = self._client.request(method, path, json=json, params=params, **extra)
        except httpx.RequestError as e:
            raise GitHubError(f"network error on {method} {path}: {e}") from e
        if response.status_code >= 400:
            try:
                detail = response.json().get("message", response.text)
            except Exception:
                detail = response.text
            raise GitHubError(
                f"GitHub {method} {path} returned {response.status_code}: {detail}",
                status_code=response.status_code,
            )
        return response

    def _check_not_protected(self, branch: str, *, operation: str = "push") -> None:
        if branch.lower() in _PROTECTED_BRANCHES:
            from minions.activity import record_guardrail_block

            details = f"{operation} refused on {branch!r} in {self.repo}"
            record_guardrail_block(
                layer="layer2_tooling",
                kind="protected_branch",
                details=details,
                project=self.repo.split("/", 1)[-1] if "/" in self.repo else self.repo,
            )
            raise ProtectedBranchError(
                f"refusing to operate on protected branch {branch!r}. "
                f"Create a feature branch (e.g., minions/<role>/<summary>) and open a PR."
            )

    # ---- Deployments (read-only; tenant Site Sentry, #262) ----

    def latest_production_deployment(
        self, *, max_deployments: int = 10
    ) -> tuple[str, str, str | None] | None:
        """``(environment_url, status_created_at, sha)`` of the newest
        production deployment that reported success, or None.

        Production means GitHub flagged it (``production_environment``) or
        its environment is ``github-pages`` or ``production``. A deployment's
        latest status becomes ``inactive`` once a newer one succeeds, so the
        whole status history is checked, not only the latest entry. Needs the
        App's "Deployments: read" permission; without it GitHub answers 403
        and this raises ``GitHubError``.
        """
        r = self._request(
            "GET", f"/repos/{self.repo}/deployments", params={"per_page": max_deployments}
        )
        for d in r.json():
            env = str(d.get("environment") or "").strip().lower()
            if not (d.get("production_environment") is True or env in _PRODUCTION_ENVIRONMENTS):
                continue
            statuses = self._request(
                "GET",
                f"/repos/{self.repo}/deployments/{d['id']}/statuses",
                params={"per_page": 30},
            ).json()
            for st in statuses:
                url = st.get("environment_url")
                if st.get("state") == "success" and isinstance(url, str) and url:
                    return url, str(st.get("created_at") or ""), d.get("sha")
        return None

    def merged_pull_request_for_commit(self, sha: str) -> dict[str, Any] | None:
        """The merged PR whose merge commit is ``sha`` (a deploy's commit), or
        None. Only an exact merge-commit match counts, so a PR that merely
        contains the commit isn't blamed for the deploy."""
        r = self._request("GET", f"/repos/{self.repo}/commits/{sha}/pulls")
        for pr in r.json():
            if pr.get("merged_at") and pr.get("merge_commit_sha") == sha:
                return {
                    "number": int(pr["number"]),
                    "node_id": str(pr["node_id"]),
                    "head": str((pr.get("head") or {}).get("ref") or ""),
                    "html_url": str(pr.get("html_url") or ""),
                }
        return None

    def open_draft_revert(self, *, pull_request_node_id: str, title: str, body: str) -> str:
        """Open a **draft** PR reverting a merged PR (GitHub's "Revert"
        button, GraphQL ``revertPullRequest``). Returns its URL.

        GitHub creates a new ``revert-…`` branch for it; nothing is pushed to
        a protected branch and nothing is merged. Merging stays with people.
        """
        mutation = (
            "mutation($id: ID!, $title: String!, $body: String!) {"
            " revertPullRequest(input: {pullRequestId: $id, title: $title, body: $body,"
            " draft: true}) { revertPullRequest { url } } }"
        )
        r = self._request(
            "POST",
            "/graphql",
            json={
                "query": mutation,
                "variables": {"id": pull_request_node_id, "title": title, "body": body},
            },
        )
        data = r.json()
        if data.get("errors"):
            raise GitHubError(f"revertPullRequest failed: {data['errors'][0].get('message')}")
        url = (
            ((data.get("data") or {}).get("revertPullRequest") or {}).get("revertPullRequest") or {}
        ).get("url")
        if not isinstance(url, str) or not url:
            raise GitHubError("revertPullRequest returned no PR")
        return url

    # ---- Repo info ----

    def get_repo(self) -> Repo:
        r = self._request("GET", f"/repos/{self.repo}")
        return Repo.model_validate(r.json())

    def get_default_branch(self) -> str:
        return self.get_repo().default_branch

    def get_branch_protection(self, branch: str) -> dict[str, Any] | None:
        """Branch protection as GitHub returns it (read-only), or None when the
        branch is unprotected or the token may not read it (404/403)."""
        try:
            r = self._request("GET", f"/repos/{self.repo}/branches/{branch}/protection")
        except GitHubError as e:
            if e.status_code in (403, 404):
                return None
            raise
        body: dict[str, Any] = r.json()
        return body

    def recent_merge_subjects(self, branch: str, *, limit: int = 200) -> list[str]:
        """First lines of the merge commits among ``branch``'s last ``limit``
        commits (read-only; dossier working agreements)."""
        out: list[str] = []
        seen = 0
        page = 1
        while seen < limit:
            r = self._request(
                "GET",
                f"/repos/{self.repo}/commits",
                params={"sha": branch, "per_page": "100", "page": str(page)},
            )
            items = r.json()
            if not items:
                break
            for c in items:
                seen += 1
                if len(c.get("parents") or []) > 1:
                    msg = str((c.get("commit") or {}).get("message") or "")
                    out.append(msg.splitlines()[0] if msg else "")
                if seen >= limit:
                    break
            page += 1
        return out

    def get_branch_ref(self, branch: str) -> BranchRef:
        r = self._request("GET", f"/repos/{self.repo}/git/ref/heads/{branch}")
        body = r.json()
        return BranchRef(name=branch, sha=body["object"]["sha"])

    # ---- Issues ----

    def list_open_issues(
        self,
        *,
        label: str | None = None,
        per_page: int = 50,
    ) -> list[Issue]:
        """List open issues. PRs (which appear in the issues feed) are filtered out."""
        params: dict[str, Any] = {"state": "open", "per_page": per_page}
        if label:
            params["labels"] = label
        r = self._request("GET", f"/repos/{self.repo}/issues", params=params)
        out: list[Issue] = []
        for item in r.json():
            if "pull_request" in item:
                continue
            out.append(_normalize_issue(item))
        return out

    def list_closed_issues(self, *, since: datetime, limit: int = 20) -> list[dict[str, Any]]:
        """Issues closed since ``since``, newest first (PRs filtered out).
        Read-only: planning needs to know what's already done (#299)."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/issues",
            params={
                "state": "closed",
                "since": since.isoformat(),
                "sort": "updated",
                "direction": "desc",
                "per_page": "100",
            },
        )
        items = r.json()
        out: list[dict[str, Any]] = []
        for it in items if isinstance(items, list) else []:
            if "pull_request" in it or not it.get("closed_at"):
                continue
            at = datetime.fromisoformat(str(it["closed_at"]).replace("Z", "+00:00"))
            if at < since:
                continue  # `since` filters on updated_at; a comment can bump an old close
            out.append(
                {
                    "number": int(it["number"]),
                    "title": str(it.get("title") or ""),
                    "closed_at": at,
                    "state_reason": it.get("state_reason"),
                }
            )
        out.sort(key=lambda i: i["closed_at"], reverse=True)
        return out[:limit]

    def ref_state(self, number: int) -> str | None:
        """What ``#number`` is now: open_issue, closed_issue, open_pr,
        merged_pr, closed_pr, or missing. None when it can't be read.
        Read-only: planning checks the numbers a plan names (#299)."""
        try:
            item = self._request("GET", f"/repos/{self.repo}/issues/{number}").json()
        except GitHubError as e:
            return "missing" if e.status_code in (404, 410) else None
        if not isinstance(item, dict):
            return None
        closed = item.get("state") == "closed"
        pr = item.get("pull_request")
        if isinstance(pr, dict):
            if pr.get("merged_at"):
                return "merged_pr"
            return "closed_pr" if closed else "open_pr"
        return "closed_issue" if closed else "open_issue"

    def get_issue(self, number: int) -> Issue:
        r = self._request("GET", f"/repos/{self.repo}/issues/{number}")
        return _normalize_issue(r.json())

    def list_issue_comments(self, *, number: int, per_page: int = 30) -> list[dict[str, Any]]:
        """List conversation comments on an issue / PR (most-recent last).

        PR comments live on the issue-comments endpoint; PR reviews
        (file-level inline) live on a separate one we don't need here.
        Returns flattened ``{user, created_at, body}`` dicts.
        """
        r = self._request(
            "GET",
            f"/repos/{self.repo}/issues/{number}/comments",
            params={"per_page": per_page},
        )
        out: list[dict[str, Any]] = []
        for c in r.json():
            user_obj = c.get("user") or {}
            out.append(
                {
                    "user": user_obj.get("login", ""),
                    "created_at": c.get("created_at", ""),
                    "body": c.get("body", "") or "",
                }
            )
        return out

    def comment_on_issue(self, *, number: int, body: str) -> None:
        self._request(
            "POST",
            f"/repos/{self.repo}/issues/{number}/comments",
            json={"body": body},
        )

    def create_issue(
        self,
        *,
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> Issue:
        """Create a new GitHub issue. No assignees, no milestones — keep it minimal."""
        payload: dict[str, Any] = {"title": title, "body": body}
        if labels:
            payload["labels"] = labels
        r = self._request("POST", f"/repos/{self.repo}/issues", json=payload)
        return _normalize_issue(r.json())

    def update_issue(self, *, number: int, state: str, labels: list[str]) -> None:
        """Open or close an issue and replace its labels (incident issues, D4)."""
        if state not in ("open", "closed"):
            raise ValueError(f"state must be 'open' or 'closed', got {state!r}")
        self._request(
            "PATCH",
            f"/repos/{self.repo}/issues/{number}",
            json={"state": state, "labels": labels},
        )

    def add_labels(self, *, number: int, labels: list[str]) -> None:
        """Add labels to an issue or pull request, keeping the ones it has."""
        if not labels:
            return
        self._request(
            "POST",
            f"/repos/{self.repo}/issues/{number}/labels",
            json={"labels": labels},
        )

    def ensure_label(self, *, name: str, color: str, description: str = "") -> None:
        """Create a label if the repo doesn't have it. Idempotent."""
        try:
            self._request(
                "POST",
                f"/repos/{self.repo}/labels",
                json={"name": name, "color": color, "description": description},
            )
        except GitHubError as e:
            if e.status_code != 422:  # 422: already exists
                raise

    # ---- Branching ----

    def create_branch(self, *, name: str, base_sha: str) -> BranchRef:
        """Create a new ref. Refuses protected branch names."""
        self._check_not_protected(name, operation="create_branch")
        r = self._request(
            "POST",
            f"/repos/{self.repo}/git/refs",
            json={"ref": f"refs/heads/{name}", "sha": base_sha},
        )
        return BranchRef(name=name, sha=r.json()["object"]["sha"])

    def delete_branch(self, *, name: str) -> None:
        """Delete a branch ref. Refuses protected branches.

        Used by the engineer crew to roll back a stranded branch when PR
        creation fails, and by the branch sweeper to garbage-collect old
        engineer-created branches that never got a PR opened.
        """
        self._check_not_protected(name, operation="delete_branch")
        # GitHub returns 204 on success, 422 if the ref does not exist. Treat
        # 422/404 as a no-op so callers can be idempotent.
        try:
            self._request("DELETE", f"/repos/{self.repo}/git/refs/heads/{name}")
        except GitHubError as e:
            if e.status_code in (404, 422):
                return
            raise

    # ---- Git data (merge commits; see crews/branch_update.py) ----

    def get_merge_base(self, *, base: str, head: str) -> str:
        r = self._request("GET", f"/repos/{self.repo}/compare/{base}...{head}")
        return str(r.json()["merge_base_commit"]["sha"])

    def compare_commits(self, *, base: str, head: str) -> list[dict[str, str]]:
        """The commits on ``head`` since ``base``, oldest first: sha and subject."""
        r = self._request("GET", f"/repos/{self.repo}/compare/{base}...{head}")
        return [
            {
                "sha": str(c.get("sha") or ""),
                "subject": str((c.get("commit") or {}).get("message") or "").split("\n", 1)[0],
            }
            for c in (r.json().get("commits") or [])
        ]

    def list_commit_shas(self, *, ref: str, path: str, per_page: int = 30) -> list[str]:
        """The latest commits on ``ref`` that touched ``path``, newest first."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/commits",
            params={"sha": ref, "path": path, "per_page": per_page},
        )
        return [str(c.get("sha") or "") for c in (r.json() or [])]

    def get_commit_tree_sha(self, commit_sha: str) -> str:
        r = self._request("GET", f"/repos/{self.repo}/git/commits/{commit_sha}")
        return str(r.json()["tree"]["sha"])

    def get_tree_entries(self, commit_sha: str) -> dict[str, tuple[str, str]]:
        """``{path: (mode, sha)}`` for every file at ``commit_sha``."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/git/trees/{self.get_commit_tree_sha(commit_sha)}",
            params={"recursive": "1"},
        )
        body = r.json()
        if body.get("truncated"):
            raise GitHubError(f"tree of {commit_sha} is too large to list")
        return {
            item["path"]: (item["mode"], item["sha"])
            for item in body.get("tree", [])
            if item.get("type") != "tree"
        }

    def get_blob(self, sha: str) -> bytes:
        r = self._request("GET", f"/repos/{self.repo}/git/blobs/{sha}")
        return base64.b64decode(r.json()["content"])

    def create_tree(self, *, base_tree: str, entries: list[dict[str, str | None]]) -> str:
        r = self._request(
            "POST",
            f"/repos/{self.repo}/git/trees",
            json={"base_tree": base_tree, "tree": entries},
        )
        return str(r.json()["sha"])

    def create_commit(self, *, message: str, tree: str, parents: list[str]) -> str:
        r = self._request(
            "POST",
            f"/repos/{self.repo}/git/commits",
            json={"message": message, "tree": tree, "parents": parents},
        )
        return str(r.json()["sha"])

    def update_branch_ref(self, *, branch: str, sha: str) -> None:
        """Fast-forward ``branch`` to ``sha``. Refuses protected branches."""
        self._check_not_protected(branch, operation="update_branch_ref")
        self._request(
            "PATCH",
            f"/repos/{self.repo}/git/refs/heads/{branch}",
            json={"sha": sha, "force": False},
        )

    def list_commits_ahead_of(self, *, base: str, head: str) -> list[dict[str, Any]]:
        """Commits on ``head`` that ``base`` does not have (at most 250)."""
        r = self._request("GET", f"/repos/{self.repo}/compare/{base}...{head}")
        commits: list[dict[str, Any]] = r.json().get("commits", [])
        return commits

    def list_branches(self, *, prefix: str | None = None) -> list[BranchRef]:
        """List branches in the repo, optionally filtered by name prefix.

        Paginates through all branches; intended for low-traffic admin paths
        (the branch sweeper) — not the engineer hot path.
        """
        out: list[BranchRef] = []
        page = 1
        while True:
            r = self._request(
                "GET",
                f"/repos/{self.repo}/branches",
                params={"per_page": "100", "page": str(page)},
            )
            items = r.json()
            if not items:
                break
            for item in items:
                name = item.get("name")
                sha = (item.get("commit") or {}).get("sha")
                if not isinstance(name, str) or not isinstance(sha, str):
                    continue
                if prefix is not None and not name.startswith(prefix):
                    continue
                out.append(BranchRef(name=name, sha=sha))
            if len(items) < 100:
                break
            page += 1
        return out

    def list_branch_commits(self, *, branch: str, limit: int = 100) -> list[dict[str, Any]]:
        """Return raw commit objects for a branch (newest first).

        Each item has at least: ``sha``, ``commit.message``, ``commit.author``
        (with ``name``, ``email``, ``date``). Used by the branch sweeper to
        verify ownership trailers and age before deleting.
        """
        r = self._request(
            "GET",
            f"/repos/{self.repo}/commits",
            params={"sha": branch, "per_page": str(min(limit, 100))},
        )
        items = r.json()
        return items if isinstance(items, list) else []

    def commit_before(self, *, branch: str, until: datetime) -> str | None:
        """SHA of the newest commit on ``branch`` at or before ``until``. Read-only."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/commits",
            params={"sha": branch, "until": until.isoformat(), "per_page": "1"},
        )
        items = r.json()
        if not isinstance(items, list) or not items:
            return None
        return str(items[0]["sha"])

    def list_merged_pull_requests(
        self, *, base: str, since: datetime, until: datetime, limit: int = 20
    ) -> list[dict[str, Any]]:
        """PRs merged into ``base`` in ``[since, until]``, newest first.
        Read-only: the incident diagnosis looks for the change that caused it."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/pulls",
            params={
                "state": "closed",
                "base": base,
                "sort": "updated",
                "direction": "desc",
                "per_page": "100",
            },
        )
        items = r.json()
        out: list[dict[str, Any]] = []
        for pr in items if isinstance(items, list) else []:
            merged = pr.get("merged_at")
            if not merged:
                continue
            at = datetime.fromisoformat(str(merged).replace("Z", "+00:00"))
            if since <= at <= until:
                out.append(
                    {
                        "number": int(pr["number"]),
                        "title": str(pr.get("title") or ""),
                        "merged_at": at,
                        "head": str((pr.get("head") or {}).get("ref") or ""),
                    }
                )
        out.sort(key=lambda p: p["merged_at"], reverse=True)
        return out[:limit]

    def list_recent_pull_requests(self, *, since: datetime) -> list[dict[str, Any]]:
        """PRs of any state updated since ``since`` (one page of 100, newest
        first), with their bodies. Read-only: incidents look for the PR that
        says it fixes their issue."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/pulls",
            params={"state": "all", "sort": "updated", "direction": "desc", "per_page": "100"},
        )
        items = r.json()
        out: list[dict[str, Any]] = []
        for pr in items if isinstance(items, list) else []:
            updated = datetime.fromisoformat(str(pr.get("updated_at")).replace("Z", "+00:00"))
            if updated < since:
                break
            out.append(
                {
                    "number": int(pr["number"]),
                    "body": str(pr.get("body") or ""),
                    "state": str(pr.get("state") or ""),
                    "merged": bool(pr.get("merged_at")),
                }
            )
        return out

    # ---- Read-only signal reads (crew initiative, #337) ----

    def list_open_pull_requests(self, *, per_page: int = 50) -> list[dict[str, Any]]:
        """Open PRs, newest first: number, title, author login, head ref and sha."""
        r = self._request(
            "GET", f"/repos/{self.repo}/pulls", params={"state": "open", "per_page": per_page}
        )
        items = r.json()
        return [
            {
                "number": int(pr["number"]),
                "title": str(pr.get("title") or ""),
                "user": str((pr.get("user") or {}).get("login") or ""),
                "head": str((pr.get("head") or {}).get("ref") or ""),
                "head_sha": str((pr.get("head") or {}).get("sha") or ""),
                "html_url": str(pr.get("html_url") or ""),
                "created_at": str(pr.get("created_at") or ""),
            }
            for pr in (items if isinstance(items, list) else [])
        ]

    def list_commit_check_runs(self, sha: str) -> list[dict[str, Any]]:
        """Check runs on a commit: name, status, conclusion, url, and the run's
        own ``head_sha`` (company-knowledge K-2: a run counts for a revision
        only when its own head SHA is that revision)."""
        r = self._request(
            "GET", f"/repos/{self.repo}/commits/{sha}/check-runs", params={"per_page": 100}
        )
        return [
            {
                "name": str(run.get("name") or ""),
                "status": str(run.get("status") or ""),
                "conclusion": str(run.get("conclusion") or ""),
                "html_url": str(run.get("html_url") or run.get("details_url") or ""),
                "head_sha": run.get("head_sha") or None,
                "id": str(run.get("id") or ""),
            }
            for run in (r.json().get("check_runs") or [])
        ]

    # ---- Strict reads (team-resilience R3) ----
    # Additive: existing methods keep their contracts. These report whether
    # a read is provably complete, so a caller never takes a short page, a
    # wrong shape or a capped total for "nothing there".

    def read_open_pull_requests(self, *, per_page: int = 100) -> ReadResult:
        """Open PRs. Any malformed element (no positive integer number, a
        head SHA that is not 40 hex, a missing repo or base) or a repeated
        number makes the whole read ``unreadable``: nothing is dropped
        silently and no duplicate is promoted to coverage."""
        try:
            r = self._request(
                "GET", f"/repos/{self.repo}/pulls", params={"state": "open", "per_page": per_page}
            )
        except GitHubError as e:
            return ReadResult([], _status_outcome(e), str(e))
        body = _json_or_none(r)
        if not isinstance(body, list) or not all(isinstance(pr, dict) for pr in body):
            return ReadResult([], "unreadable", "unexpected response shape")
        items: list[dict[str, Any]] = []
        partial = False
        for pr in body:
            head, base = pr.get("head"), pr.get("base")
            number = pr.get("number")
            if not _pos_int(number) or not isinstance(head, dict) or not isinstance(base, dict):
                return ReadResult([], "unreadable", "malformed pull request")
            head_repo, base_repo = head.get("repo"), base.get("repo")
            if not isinstance(base_repo, dict) or (
                head_repo is not None and not isinstance(head_repo, dict)
            ):
                return ReadResult([], "unreadable", "malformed pull request repository")
            item = {
                "number": number,
                "head_sha": str(head.get("sha") or ""),
                "head_repo": str((head_repo or {}).get("full_name") or ""),
                "base_ref": str(base.get("ref") or ""),
                "base_sha": str(base.get("sha") or ""),
                "base_repo": str(base_repo.get("full_name") or ""),
            }
            if (
                not _is_sha(item["head_sha"])
                or not _is_sha(item["base_sha"])
                or not str(item["base_ref"]).strip()
            ):
                return ReadResult([], "unreadable", "malformed pull request")
            if str(item["base_repo"]).lower() != self.repo.lower():
                return ReadResult([], "unreadable", "a pull request targets another repository")
            if not item["head_repo"]:
                partial = True  # e.g. a deleted fork: the head's origin is unknown
            items.append(item)
        if len({i["number"] for i in items}) != len(items):
            return ReadResult([], "unreadable", "repeated pull request number")
        more = 'rel="next"' in (r.headers.get("link") or "")
        full = not more and len(body) < per_page and not partial
        detail = "a pull request's head repository is unknown" if partial else ""
        return ReadResult(items, "complete" if full else "truncated", detail)

    def read_check_runs(self, sha: str, *, per_page: int = 100) -> ReadResult:
        """Check runs on ``sha``. Every element must have a positive integer
        id and app id, a name, a known status and this head SHA, or the read
        is ``unreadable``; a repeated id is ``unreadable``; it is complete
        only when the unique ids equal ``total_count`` with no next page."""
        try:
            r = self._request(
                "GET", f"/repos/{self.repo}/commits/{sha}/check-runs", params={"per_page": per_page}
            )
        except GitHubError as e:
            return ReadResult([], _status_outcome(e), str(e))
        body = _json_or_none(r)
        runs = body.get("check_runs") if isinstance(body, dict) else None
        total = body.get("total_count") if isinstance(body, dict) else None
        if not isinstance(runs, list) or not _nonneg_int(total):
            return ReadResult([], "unreadable", "unexpected response shape")
        items: list[dict[str, Any]] = []
        for run in runs:
            if not isinstance(run, dict):
                return ReadResult([], "unreadable", "malformed check run")
            raw_app, raw_suite = run.get("app"), run.get("check_suite")
            app: dict[str, Any] = raw_app if isinstance(raw_app, dict) else {}
            suite: dict[str, Any] = raw_suite if isinstance(raw_suite, dict) else {}
            status = run.get("status")
            if (
                not _pos_int(run.get("id"))
                or not _pos_int(app.get("id"))
                or not str(run.get("name") or "").strip()
                or status not in ("queued", "in_progress", "completed", "waiting", "requested",
                                  "pending")
                or str(run.get("head_sha") or "") != sha
            ):  # fmt: skip
                return ReadResult([], "unreadable", "malformed check run")
            items.append(
                {
                    "id": str(run["id"]),
                    "name": str(run["name"]),
                    "status": str(status),
                    "conclusion": str(run.get("conclusion") or ""),
                    "head_sha": sha,
                    "app_id": str(app["id"]),
                    "suite_id": str(suite.get("id") or ""),
                    "started_at": str(run.get("started_at") or ""),
                }
            )
        if len({i["id"] for i in items}) != len(items):
            return ReadResult([], "unreadable", "repeated check run id")
        more = 'rel="next"' in (r.headers.get("link") or "")
        full = not more and total == len(items)
        return ReadResult(items, "complete" if full else "truncated")

    def read_branch_protection(self, branch: str) -> tuple[str, dict[str, Any] | None]:
        """("protected", body); ("unprotected", None) only with affirmative
        evidence, a readable branch that says ``protected: false``; else
        ("no_access" | "unreadable", None). A 404 on /protection alone is not
        verified absence (it is also what a reader without admin sees, and
        rulesets live elsewhere), and a 403 is never read as unprotected."""
        try:
            r = self._request("GET", f"/repos/{self.repo}/branches/{branch}/protection")
        except GitHubError as e:
            if e.status_code != 404:
                return _status_outcome(e), None
            try:
                rb = self._request("GET", f"/repos/{self.repo}/branches/{branch}")
            except GitHubError as e2:
                return _status_outcome(e2), None
            branch_body = _json_or_none(rb)
            if isinstance(branch_body, dict) and branch_body.get("protected") is False:
                return "unprotected", None
            return "unreadable", None
        body = _json_or_none(r)
        if not isinstance(body, dict):
            return "unreadable", None
        return "protected", body

    def list_commit_statuses(self, sha: str) -> list[dict[str, Any]]:
        """Latest commit status per context (Vercel reports here): context, state, url."""
        r = self._request("GET", f"/repos/{self.repo}/commits/{sha}/status")
        return [
            {
                "context": str(st.get("context") or ""),
                "state": str(st.get("state") or ""),
                "target_url": str(st.get("target_url") or ""),
                "description": str(st.get("description") or ""),
            }
            for st in (r.json().get("statuses") or [])
        ]

    def list_workflow_runs(self, *, branch: str, per_page: int = 50) -> list[dict[str, Any]]:
        """Recent Actions runs on ``branch``, newest first."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/actions/runs",
            params={"branch": branch, "per_page": per_page},
        )
        return [
            {
                "id": int(run["id"]),
                "name": str(run.get("name") or ""),
                "event": str(run.get("event") or ""),
                "status": str(run.get("status") or ""),
                "conclusion": str(run.get("conclusion") or ""),
                "html_url": str(run.get("html_url") or ""),
                "created_at": str(run.get("created_at") or ""),
                "run_started_at": str(run.get("run_started_at") or ""),
                "updated_at": str(run.get("updated_at") or ""),
            }
            for run in (r.json().get("workflow_runs") or [])
        ]

    def list_issues_least_recently_updated(self, *, per_page: int = 100) -> list[dict[str, Any]]:
        """Open issues (not PRs), least recently updated first."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/issues",
            params={"state": "open", "sort": "updated", "direction": "asc", "per_page": per_page},
        )
        items = r.json()
        return [
            {
                "number": int(i["number"]),
                "title": str(i.get("title") or ""),
                "updated_at": str(i.get("updated_at") or ""),
                "labels": [str(lb.get("name")) for lb in i.get("labels") or [] if lb.get("name")],
            }
            for i in (items if isinstance(items, list) else [])
            if "pull_request" not in i
        ]

    def find_pull_request_for_branch(self, *, branch: str) -> PullRequest | None:
        """Return the most recent PR whose head ref is ``branch``, any state."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/pulls",
            params={"head": f"{self.repo.split('/')[0]}:{branch}", "state": "all", "per_page": "1"},
        )
        items = r.json()
        if not isinstance(items, list) or not items:
            return None
        return _normalize_pull_request(items[0])

    # ---- File commits (single file via Contents API) ----

    def get_file_sha(self, *, path: str, branch: str) -> str | None:
        """Return the blob SHA for an existing file, or None if it doesn't exist."""
        try:
            r = self._request("GET", f"/repos/{self.repo}/contents/{path}", params={"ref": branch})
        except GitHubError as e:
            if e.status_code == 404:
                return None
            raise
        body = r.json()
        if isinstance(body, list):
            # Path is a directory; not what the caller asked for.
            return None
        return body.get("sha")

    def branch_protected(self, branch: str) -> bool | None:
        """GitHub's ``protected`` flag for ``branch`` (needs only read access).
        None when it can't be read. Read-only (#290)."""
        try:
            body = self._request("GET", f"/repos/{self.repo}/branches/{branch}").json()
        except GitHubError:
            return None
        flag = body.get("protected") if isinstance(body, dict) else None
        return flag if isinstance(flag, bool) else None

    def get_text_file(self, *, path: str, branch: str) -> str | None:
        """Read a UTF-8 text file through the GitHub Contents API.

        This is intentionally read-only and returns None for missing files,
        directories, non-base64 payloads, or files GitHub does not inline.
        """
        try:
            r = self._request("GET", f"/repos/{self.repo}/contents/{path}", params={"ref": branch})
        except GitHubError as e:
            if e.status_code == 404:
                return None
            raise
        body = r.json()
        if isinstance(body, list) or body.get("encoding") != "base64":
            return None
        raw = body.get("content")
        if not isinstance(raw, str):
            return None
        try:
            return base64.b64decode(raw).decode("utf-8", errors="ignore")
        except (ValueError, TypeError):
            return None

    def list_files(self, *, branch: str) -> list[str]:
        """List repository file paths using the read-only git tree endpoint."""
        r = self._request(
            "GET",
            f"/repos/{self.repo}/git/trees/{branch}",
            params={"recursive": "1"},
        )
        return [
            item["path"]
            for item in r.json().get("tree", [])
            if item.get("type") == "blob" and isinstance(item.get("path"), str)
        ]

    def update_file(
        self,
        *,
        branch: str,
        path: str,
        content: bytes | str,
        message: str,
        sha: str | None = None,
    ) -> str:
        """Create or update a single file on a branch via the Contents API.

        For an existing file, ``sha`` MUST be the file's current blob SHA
        (use :meth:`get_file_sha`). Returns the resulting commit SHA.
        Refuses protected branches.
        """
        return str(
            self.update_file_commit(
                branch=branch, path=path, content=content, message=message, sha=sha
            )["sha"]
        )

    def update_file_commit(
        self,
        *,
        branch: str,
        path: str,
        content: bytes | str,
        message: str,
        sha: str | None = None,
    ) -> dict[str, Any]:
        """:meth:`update_file`, returning the write's own commit receipt
        (``sha``, ``parents``: list of parent SHAs, ``tree``) from the same
        response, so a caller can prove the chain it wrote without a later
        read (repair A round 5). Refuses protected branches."""
        self._check_not_protected(branch, operation="update_file")
        content_bytes = content.encode("utf-8") if isinstance(content, str) else content
        body: dict[str, Any] = {
            "message": message,
            "branch": branch,
            "content": base64.b64encode(content_bytes).decode("ascii"),
        }
        if sha is not None:
            body["sha"] = sha
        r = self._request("PUT", f"/repos/{self.repo}/contents/{path}", json=body)
        commit = r.json()["commit"]
        return {
            "sha": commit["sha"],
            "parents": [p.get("sha") for p in commit.get("parents") or []],
            "tree": (commit.get("tree") or {}).get("sha"),
        }

    # ---- Pull requests ----

    def open_pull_request(
        self,
        *,
        title: str,
        body: str,
        head: str,
        base: str = "main",
        draft: bool = True,
    ) -> PullRequest:
        """Open a PR. Default is draft. Refuses head=protected branch."""
        if head.lower() in _PROTECTED_BRANCHES:
            from minions.activity import record_guardrail_block

            record_guardrail_block(
                layer="layer2_tooling",
                kind="protected_branch",
                details=f"open_pull_request refused with head={head!r} in {self.repo}",
                project=self.repo.split("/", 1)[-1] if "/" in self.repo else self.repo,
            )
            raise ProtectedBranchError(
                f"refusing to open a PR with head={head!r}; "
                f"feature branches must be of the form minions/<role>/<summary>."
            )
        r = self._request(
            "POST",
            f"/repos/{self.repo}/pulls",
            json={
                "title": title,
                "body": body,
                "head": head,
                "base": base,
                "draft": draft,
            },
        )
        return _normalize_pull_request(r.json())

    def comment_on_pull_request(self, *, number: int, body: str) -> None:
        # PR comments use the issues comments endpoint.
        self.comment_on_issue(number=number, body=body)

    def get_pull_request(self, number: int) -> PullRequest:
        r = self._request("GET", f"/repos/{self.repo}/pulls/{number}")
        return _normalize_pull_request(r.json())

    def close_pull_request(self, *, number: int) -> PullRequest:
        """Close an open PR without merging it."""
        r = self._request(
            "PATCH",
            f"/repos/{self.repo}/pulls/{number}",
            json={"state": "closed"},
        )
        return _normalize_pull_request(r.json())

    def get_pull_request_review_state(self, number: int) -> str | None:
        """GitHub's actual review state for a PR (One Source of Truth PR 5).

        GitHub owns review state; Minions owns approvals. Returns the
        strongest standing review across reviewers — each reviewer's
        *latest* decisive review is what counts, so a stale approval
        superseded by the same reviewer's changes-requested (or the
        reverse) resolves to the newer one:

          * ``"changes_requested"`` — a reviewer's latest is CHANGES_REQUESTED
          * ``"approved"`` — a reviewer's latest is APPROVED (and none above)
          * ``"commented"`` — reviews exist but none are decisive
          * ``None`` — no reviews at all (renders "No review yet" in HQ,
            and only after a successful sync established that)

        Raises GitHubError on transport/API failure; a 404 propagates so
        callers can apply the terminal-nonexistent rule.
        """
        r = self._request(
            "GET",
            f"/repos/{self.repo}/pulls/{number}/reviews",
            params={"per_page": 100},
        )
        items = r.json()
        if not isinstance(items, list) or not items:
            return None
        latest_by_user: dict[str, str] = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            state = str(item.get("state") or "").upper()
            if state in ("DISMISSED", "PENDING"):
                continue
            user = item.get("user") or {}
            login = str(user.get("login") or "") if isinstance(user, dict) else ""
            if state in ("APPROVED", "CHANGES_REQUESTED"):
                latest_by_user[login] = state
            elif login not in latest_by_user:
                latest_by_user[login] = "COMMENTED"
        states = set(latest_by_user.values())
        if "CHANGES_REQUESTED" in states:
            return "changes_requested"
        if "APPROVED" in states:
            return "approved"
        return "commented"

    def get_commit_check_conclusion(self, sha: str) -> str | None:
        """GitHub's check state for a commit: the worst standing conclusion.

        Returns ``"pending"`` while any check is queued/in progress,
        otherwise the most severe completed conclusion (``"failure"`` /
        ``"cancelled"`` / ``"timed_out"`` / ``"action_required"`` /
        ``"neutral"`` / ``"skipped"`` / ``"success"``), or ``None`` when
        the commit has no check runs at all. Best-effort by design: an API
        failure returns ``None`` (unknown), never a fabricated state.
        """
        try:
            r = self._request("GET", f"/repos/{self.repo}/commits/{sha}/check-runs")
        except GitHubError:
            return None
        body = r.json()
        runs = body.get("check_runs") if isinstance(body, dict) else None
        if not isinstance(runs, list) or not runs:
            return None
        severity = [
            "failure",
            "timed_out",
            "cancelled",
            "action_required",
            "neutral",
            "skipped",
            "success",
        ]
        worst: str | None = None
        for run in runs:
            if not isinstance(run, dict):
                continue
            if str(run.get("status") or "") != "completed":
                return "pending"
            conclusion = str(run.get("conclusion") or "")
            if conclusion in severity and (
                worst is None or severity.index(conclusion) < severity.index(worst)
            ):
                worst = conclusion
        return worst

    def mark_pull_request_ready(self, *, number: int, node_id: str | None = None) -> None:
        """Mark a draft PR ready for review (GraphQL
        ``markPullRequestReadyForReview``) — the first of the two GitHub
        writes in the D2 merge protocol; merging is the second."""
        if node_id is None:
            node_id = self.get_pull_request(number).node_id
        if not node_id:
            raise GitHubError(f"PR #{number} has no node id; cannot mark it ready")
        mutation = (
            "mutation($id: ID!) {"
            " markPullRequestReadyForReview(input: {pullRequestId: $id})"
            " { pullRequest { number } } }"
        )
        r = self._request(
            "POST",
            "/graphql",
            json={"query": mutation, "variables": {"id": node_id}},
        )
        data = r.json()
        if data.get("errors"):
            raise GitHubError(
                f"markPullRequestReadyForReview failed: {data['errors'][0].get('message')}"
            )

    def get_pr_merge_state(self, number: int) -> str | None:
        """Return GitHub's mergeability state for a PR when available.

        GitHub computes this field asynchronously, so callers should treat
        ``None`` or ``"unknown"`` as inconclusive and retry on a later sweep.
        """
        return self.get_pull_request(number).mergeable_state

    def merge_pull_request(
        self,
        *,
        number: int,
        commit_title: str | None = None,
        commit_message: str | None = None,
        method: str = "squash",
        sha: str | None = None,
    ) -> bool:
        """Ask GitHub to merge a PR.

        ``sha`` pins the head commit the caller reviewed: GitHub refuses (409)
        if the branch has moved since, so an approval never covers new code.

        This does not bypass branch protection. GitHub returns 405/409/422 when
        required reviews, checks, or repo rules block the merge; callers should
        treat those as a human/operator handoff.
        """
        body: dict[str, Any] = {"merge_method": method}
        if commit_title:
            body["commit_title"] = commit_title
        if commit_message:
            body["commit_message"] = commit_message
        if sha:
            body["sha"] = sha
        r = self._request("PUT", f"/repos/{self.repo}/pulls/{number}/merge", json=body)
        return bool(r.json().get("merged", False))

    def repo_has_ci_workflows(self) -> bool | None:
        """Whether the repo has any CI workflow files, or None when unreadable.

        Reads the ``.github/workflows`` directory on the default branch via
        the Contents API: 404 or an empty listing means no CI; a listing with
        at least one ``.yml``/``.yaml`` file means CI exists. Any other error
        returns None (unknown) so callers keep their previous behaviour —
        this is a best-effort read, like ``branch_protected`` (#318).
        """
        if self._has_ci_workflows_checked:
            return self._has_ci_workflows
        self._has_ci_workflows_checked = True
        try:
            r = self._request("GET", f"/repos/{self.repo}/contents/.github/workflows")
        except GitHubError as e:
            if e.status_code == 404:
                self._has_ci_workflows = False
                return False
            return None
        body = r.json()
        if not isinstance(body, list):
            return None
        self._has_ci_workflows = any(
            isinstance(item, dict)
            and item.get("type") == "file"
            and str(item.get("name") or "").lower().endswith((".yml", ".yaml"))
            for item in body
        )
        return self._has_ci_workflows

    def get_pr_check_status(self, number: int) -> tuple[str | None, str | None]:
        """Return ``(conclusion, details_url)`` for the latest CI on a PR.

        ``conclusion`` is one of ``"success"`` / ``"failure"`` / ``"pending"`` /
        ``"none"`` (the repo has no CI workflows, so no check can ever run —
        #318) / ``None`` (no checks visible: a CI-configured repo whose PR
        has reported no checks yet, or the status could not be read).
        Aggregates across all check-runs on the PR's head SHA: any failure
        wins; otherwise any in-flight check makes it ``"pending"``; otherwise
        ``"success"`` when ≥1 check completed.
        """
        pr = self.get_pull_request(number)
        if not pr.head_sha:
            return None, None
        conclusion, details_url = self.get_commit_check_status(pr.head_sha)
        if conclusion is None and self.repo_has_ci_workflows() is False:
            return "none", None
        return conclusion, details_url

    def get_commit_check_status(self, sha: str) -> tuple[str | None, str | None]:
        """``(conclusion, details_url)`` for the CI on one commit, aggregated as
        in ``get_pr_check_status`` (used for a merge commit on the default branch)."""
        # Best-effort read. The head SHA can disappear from the repo (force-push,
        # rebase, branch deleted before sweep) and the check-runs endpoint also
        # 403s on some private-repo + token combinations. Either way, "unknown"
        # is the right answer — the sweep should not error on a stale PR.
        try:
            r = self._request("GET", f"/repos/{self.repo}/commits/{sha}/check-runs")
        except GitHubError as e:
            if e.status_code in {403, 404, 422}:
                return None, None
            raise
        runs = r.json().get("check_runs", []) or []
        if not runs:
            return None, None

        details_url: str | None = None
        had_failure = False
        had_pending = False
        for run in runs:
            status = (run.get("status") or "").lower()
            concl = (run.get("conclusion") or "").lower() or None
            if status != "completed":
                had_pending = True
                continue
            if concl in {"failure", "timed_out", "cancelled", "action_required"}:
                had_failure = True
                if not details_url:
                    details_url = run.get("html_url") or run.get("details_url")

        if had_failure:
            return "failure", details_url
        if had_pending:
            return "pending", None
        return "success", None

    def list_pull_request_files(self, number: int, *, per_page: int = 30) -> list[dict[str, Any]]:
        """Return PR files: filename, status, additions, deletions, patch (when
        present), and previous_filename for a rename (the source path — the
        autonomy gates check it as well as the destination).

        GitHub caps per_page at 100 and excludes patches over 5MB. This is good
        enough for an audit pass — large PRs get summarized, not whole-diffed.
        """
        r = self._request(
            "GET",
            f"/repos/{self.repo}/pulls/{number}/files",
            params={"per_page": per_page},
        )
        out: list[dict[str, Any]] = []
        for f in r.json():
            out.append(
                {
                    "filename": f.get("filename", ""),
                    "previous_filename": f.get("previous_filename"),
                    "status": f.get("status", ""),
                    "additions": int(f.get("additions", 0) or 0),
                    "deletions": int(f.get("deletions", 0) or 0),
                    "patch": f.get("patch"),  # may be None for binary / huge files
                }
            )
        return out

    def list_pull_request_reviews(self, number: int) -> list[dict[str, Any]]:
        """Every submitted review on a PR, oldest first (first-user test B3).

        A review is not an issue comment: an owner's "Request changes" lives
        only here, so a repair that reads issue comments alone never sees it.
        Returns flattened ``{id, user, user_type, state, body, commit_id,
        submitted_at}`` dicts; PENDING (unsubmitted) reviews are dropped.
        """
        r = self._request(
            "GET",
            f"/repos/{self.repo}/pulls/{number}/reviews",
            params={"per_page": 100},
        )
        out: list[dict[str, Any]] = []
        items = r.json()
        if not isinstance(items, list):
            return out
        for item in items:
            if not isinstance(item, dict):
                continue
            state = str(item.get("state") or "").upper()
            if state == "PENDING":
                continue
            user = item.get("user") or {}
            out.append(
                {
                    "id": str(item.get("id") or ""),
                    "user": str(user.get("login") or "") if isinstance(user, dict) else "",
                    "user_type": str(user.get("type") or "") if isinstance(user, dict) else "",
                    "state": state,
                    "body": str(item.get("body") or ""),
                    "commit_id": str(item.get("commit_id") or ""),
                    "submitted_at": str(item.get("submitted_at") or ""),
                }
            )
        return out

    def list_pull_request_review_comments(
        self, number: int, *, per_page: int = 100
    ) -> list[dict[str, Any]]:
        """Inline (file/line) review comments on a PR, oldest first.

        Returns ``{user, path, line, body, created_at, review_id}`` dicts.
        """
        r = self._request(
            "GET",
            f"/repos/{self.repo}/pulls/{number}/comments",
            params={"per_page": per_page},
        )
        out: list[dict[str, Any]] = []
        items = r.json()
        if not isinstance(items, list):
            return out
        for c in items:
            if not isinstance(c, dict):
                continue
            user = c.get("user") or {}
            out.append(
                {
                    "user": str(user.get("login") or "") if isinstance(user, dict) else "",
                    "path": str(c.get("path") or ""),
                    "line": c.get("line") or c.get("original_line"),
                    "body": str(c.get("body") or ""),
                    "created_at": str(c.get("created_at") or ""),
                    "review_id": str(c.get("pull_request_review_id") or ""),
                }
            )
        return out

    # No merge_pull_request method exists by design.


def _normalize_issue(item: dict[str, Any]) -> Issue:
    labels: list[str] = []
    for raw_label in item.get("labels") or []:
        if isinstance(raw_label, dict) and isinstance(raw_label.get("name"), str):
            labels.append(raw_label["name"])
        elif isinstance(raw_label, str):
            labels.append(raw_label)
    user_obj = item.get("user") or {}
    return Issue(
        number=item["number"],
        title=item.get("title") or "",
        body=item.get("body"),
        state=item.get("state") or "open",
        labels=labels,
        html_url=item.get("html_url") or "",
        user=user_obj.get("login") if isinstance(user_obj, dict) else None,
    )


def _normalize_pull_request(item: dict[str, Any]) -> PullRequest:
    head_obj = item.get("head") or {}
    base_obj = item.get("base") or {}
    return PullRequest(
        number=item["number"],
        title=item.get("title") or "",
        body=item.get("body"),
        state=item.get("state") or "open",
        head=head_obj.get("ref", "") if isinstance(head_obj, dict) else "",
        head_sha=head_obj.get("sha") if isinstance(head_obj, dict) else None,
        base=base_obj.get("ref", "") if isinstance(base_obj, dict) else "",
        draft=bool(item.get("draft", False)),
        html_url=item.get("html_url") or "",
        merged=bool(item.get("merged", False)),
        merged_at=item.get("merged_at"),
        closed_at=item.get("closed_at"),
        updated_at=item.get("updated_at"),
        mergeable_state=item.get("mergeable_state"),
        merge_commit_sha=item.get("merge_commit_sha"),
        node_id=item.get("node_id"),
        labels=[
            str(lbl.get("name"))
            for lbl in (item.get("labels") or [])
            if isinstance(lbl, dict) and lbl.get("name")
        ],
    )
