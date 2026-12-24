"""Tests for the working-tree resolver.

We exercise three paths:
- ``source.path`` exists → use it as-is, no clone.
- ``source.path`` is missing but ``source.repo`` is set → fall back to clone.
- Neither set → raise WorkingTreeError.

The "clone" tests use a *local* upstream repo created with `git init`, so we
hit a real git executable but never reach the network.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from minions.models.manifest import (
    AutoApproveRule,
    DeliveryTargets,
    Manifest,
    ManifestSource,
    NeverAutoApproveRule,
    TeamOverrides,
    TierOverrides,
)
from minions.working_tree import WorkingTreeError, resolve_working_tree


def _manifest(*, name: str, path: str | None, repo: str | None) -> Manifest:
    return Manifest(
        name=name,
        description="x",
        source=ManifestSource(kind="github", path=path, repo=repo),
        weekly_budget_usd=1.0,
        monthly_budget_usd=4.0,
        cadence_profile="v0_frugal",
        delivery_targets=DeliveryTargets(scope="portfolio", share_weight=0.5),
        team=TeamOverrides(),
        tier_overrides=TierOverrides(),
        auto_approve=[AutoApproveRule(**{"class": "docs_only"})],
        never_auto_approve=[NeverAutoApproveRule(**{"class": "auth_change"})],
        owner="x@y.com",
    )


def _seed_upstream(path: Path, *, branch: str = "main") -> None:
    """Create a real git repo on disk with one commit on ``branch``."""
    subprocess.run(["git", "init", "-q", "-b", branch, str(path)], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "t@t"], check=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "t"], check=True)
    (path / "README.md").write_text("# upstream")
    subprocess.run(["git", "-C", str(path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True)


def test_resolves_to_local_path_when_present(tmp_path: Path) -> None:
    local = tmp_path / "local"
    local.mkdir()
    m = _manifest(name="demo", path=str(local), repo="ignored/whatever")
    resolved = resolve_working_tree(m, cache_dir=tmp_path / "cache")
    assert resolved == local
    # No cache dir was created — no clone happened.
    assert not (tmp_path / "cache").exists()


def test_clones_when_path_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = tmp_path / "upstream"
    _seed_upstream(upstream)

    # Patch the URL-builder so we clone the local upstream rather than github.com.
    import minions.working_tree as wt

    monkeypatch.setattr(wt, "_clone_url", lambda repo, token: f"file://{upstream}", raising=True)

    m = _manifest(name="demo", path=None, repo="org/demo")
    resolved = resolve_working_tree(m, cache_dir=tmp_path / "cache", token="fixture")

    assert resolved == tmp_path / "cache" / "demo"
    assert (resolved / "README.md").read_text() == "# upstream"
    assert (resolved / ".git").is_dir()


def test_re_runs_use_fetch_not_reclone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    upstream = tmp_path / "upstream"
    _seed_upstream(upstream)

    import minions.working_tree as wt

    monkeypatch.setattr(wt, "_clone_url", lambda repo, token: f"file://{upstream}", raising=True)

    m = _manifest(name="demo", path=None, repo="org/demo")
    cache = tmp_path / "cache"

    first = resolve_working_tree(m, cache_dir=cache, token="fixture")
    first_inode = first.stat().st_ino

    # Add a new commit upstream.
    (upstream / "TASKS.md").write_text("# tasks")
    subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
    subprocess.run(["git", "-C", str(upstream), "commit", "-q", "-m", "tasks"], check=True)

    second = resolve_working_tree(m, cache_dir=cache, token="fixture")

    assert second == first
    assert second.stat().st_ino == first_inode  # same dir, not re-cloned
    assert (second / "TASKS.md").exists()  # but updated


def test_raises_when_neither_path_nor_repo(tmp_path: Path) -> None:
    m = _manifest(name="demo", path=None, repo=None)
    with pytest.raises(WorkingTreeError, match="cannot resolve"):
        resolve_working_tree(m, cache_dir=tmp_path / "cache")


def test_falls_back_to_repo_when_path_does_not_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = tmp_path / "upstream"
    _seed_upstream(upstream)

    import minions.working_tree as wt

    monkeypatch.setattr(wt, "_clone_url", lambda repo, token: f"file://{upstream}", raising=True)

    bogus = tmp_path / "does-not-exist-on-this-host"
    m = _manifest(name="demo", path=str(bogus), repo="org/demo")
    resolved = resolve_working_tree(m, cache_dir=tmp_path / "cache", token="fixture")

    assert resolved == tmp_path / "cache" / "demo"
    assert (resolved / "README.md").exists()


# ---- clone auth: cached clones and tenant tokens ----------------------------


def _git_out(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def test_existing_clone_refreshes_origin_url_before_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cached clone's origin embeds the token from clone time; tenant
    installation tokens die in ~60 minutes, so the fetch must re-point
    origin at the freshly built URL or every later fetch 403s forever."""
    upstream = tmp_path / "upstream"
    _seed_upstream(upstream)

    import minions.working_tree as wt

    monkeypatch.setattr(wt, "_clone_url", lambda repo, token: f"file://{upstream}", raising=True)

    cache = tmp_path / "cache"
    m = _manifest(name="demo", path=None, repo="org/demo")
    target = resolve_working_tree(m, cache_dir=cache, token="tok-1")
    assert target == cache / "demo"

    # Simulate the production state an hour later: origin still carries
    # the (now dead) clone-time token, and upstream has moved on.
    _git_out(
        target,
        "remote",
        "set-url",
        "origin",
        "https://x-access-token:DEAD@github.com/org/demo.git",
    )
    (upstream / "TASKS.md").write_text("tasks")
    subprocess.run(["git", "-C", str(upstream), "add", "."], check=True)
    subprocess.run(["git", "-C", str(upstream), "commit", "-q", "-m", "two"], check=True)

    resolved = resolve_working_tree(m, cache_dir=cache, token="tok-2")

    assert resolved == target
    # Origin was refreshed to the fresh URL before fetching…
    assert _git_out(target, "remote", "get-url", "origin") == f"file://{upstream}"
    # …so the fetch succeeded and the tree is at upstream's new HEAD.
    assert (target / "TASKS.md").exists()
    assert _git_out(target, "rev-parse", "HEAD") == _git_out(upstream, "rev-parse", "HEAD")


def test_tenant_manifest_resolves_installation_token(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tokenless call sites must not fall back to the operator's token for
    a tenant project — the operator is not on the tenant's installation."""
    import minions.working_tree as wt

    monkeypatch.setattr("minions.github.app_auth.get_installation_token", lambda tid: f"inst:{tid}")
    monkeypatch.setattr("minions.github.auth.get_github_token", lambda: "operator-token")

    tenant_manifest = _manifest(name="demo", path=None, repo="org/demo").model_copy(
        update={"tenant_id": "tenant-1"}
    )
    assert wt._resolve_token_safe(tenant_manifest) == "inst:tenant-1"

    founder_manifest = _manifest(name="demo", path=None, repo="org/demo")
    assert wt._resolve_token_safe(founder_manifest) == "operator-token"


def test_tenant_token_failure_falls_back_to_operator_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import minions.working_tree as wt

    def _boom(tid: str) -> str:
        raise RuntimeError("no installation")

    monkeypatch.setattr("minions.github.app_auth.get_installation_token", _boom)
    monkeypatch.setattr("minions.github.auth.get_github_token", lambda: "operator-token")

    tenant_manifest = _manifest(name="demo", path=None, repo="org/demo").model_copy(
        update={"tenant_id": "tenant-1"}
    )
    assert wt._resolve_token_safe(tenant_manifest) == "operator-token"


def test_cached_clone_tracks_changed_default_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = tmp_path / "upstream"
    _seed_upstream(upstream)

    import minions.working_tree as wt

    monkeypatch.setattr(wt, "_clone_url", lambda repo, token: f"file://{upstream}")
    manifest = _manifest(name="demo", path=None, repo="org/demo")
    cache = tmp_path / "cache"
    target = resolve_working_tree(manifest, cache_dir=cache, token="fixture")

    _git_out(upstream, "checkout", "-b", "release")
    (upstream / "README.md").write_text("# release")
    _git_out(upstream, "add", ".")
    _git_out(upstream, "commit", "-m", "release")
    changed = manifest.model_copy(
        update={"source": manifest.source.model_copy(update={"default_branch": "release"})}
    )
    assert resolve_working_tree(changed, cache_dir=cache, token="fixture") == target
    assert _git_out(target, "branch", "--show-current") == "release"
    assert _git_out(target, "rev-parse", "HEAD") == _git_out(upstream, "rev-parse", "HEAD")
    assert (target / "README.md").read_text() == "# release"

    _git_out(upstream, "checkout", "main")
    (upstream / "README.md").write_text("# main updated")
    _git_out(upstream, "add", ".")
    _git_out(upstream, "commit", "-m", "main updated")
    assert resolve_working_tree(manifest, cache_dir=cache, token="fixture") == target
    assert _git_out(target, "branch", "--show-current") == "main"
    assert _git_out(target, "rev-parse", "HEAD") == _git_out(upstream, "rev-parse", "HEAD")
    assert (target / "README.md").read_text() == "# main updated"


def test_cached_clone_does_not_return_stale_tree_for_missing_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    upstream = tmp_path / "upstream"
    _seed_upstream(upstream)

    import minions.working_tree as wt

    monkeypatch.setattr(wt, "_clone_url", lambda repo, token: f"file://{upstream}")
    manifest = _manifest(name="demo", path=None, repo="org/demo")
    cache = tmp_path / "cache"
    target = resolve_working_tree(manifest, cache_dir=cache, token="fixture")
    head = _git_out(target, "rev-parse", "HEAD")
    changed = manifest.model_copy(
        update={"source": manifest.source.model_copy(update={"default_branch": "missing"})}
    )
    with pytest.raises(WorkingTreeError, match="fetch"):
        resolve_working_tree(changed, cache_dir=cache, token="fixture")
    assert _git_out(target, "rev-parse", "HEAD") == head
    assert _git_out(target, "branch", "--show-current") == "main"
