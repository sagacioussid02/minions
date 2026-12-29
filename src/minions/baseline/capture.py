"""Write a project's baseline: from its first profile, or rebuilt from the
repo as it stood before minions' first sprint proposal (project-direction A1).

Facts only. A failure here never stops planning; the baseline is retried on
the next run because it is written only when absent.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from datetime import datetime
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from minions.baseline.model import BaselineFacts, ProjectBaseline
from minions.baseline.store import BaselineStoreLike
from minions.onboarding.profile import (
    PACKAGE_FILE_NAMES,
    README_NAMES,
    SKIP_DIRS,
    SOURCE_EXTS,
    ProjectProfile,
    is_ci_path,
)
from minions.onboarding.testfiles import is_test_path

if TYPE_CHECKING:
    from minions.github.client import GitHubClient
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)


def baseline_tenant(manifest: Manifest) -> str | None:
    """The tenant a baseline belongs to: the manifest's, else the founder's.
    None when neither is known; then nothing is written."""
    return manifest.tenant_id or (os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip() or None


def facts_from_profile(profile: ProjectProfile, stage: str | None) -> BaselineFacts:
    return BaselineFacts(
        languages=dict(profile.languages),
        package_files=sorted(p.path for p in profile.package_files),
        ci_files=list(profile.ci_files),
        has_ci=profile.has_ci,
        has_tests=profile.has_tests,
        has_readme=profile.has_readme,
        stage=stage,
        open_issues=len(profile.open_issues) if profile.github_facts else None,
    )


def facts_from_paths(paths: Iterable[str], stage: str | None = None) -> BaselineFacts:
    """The same facts from a file list (a repo tree at one commit)."""
    languages: dict[str, int] = {}
    package_files: list[str] = []
    ci_files: list[str] = []
    has_tests = False
    has_readme = False
    for rel in paths:
        parts = PurePosixPath(rel).parts
        if any(p in SKIP_DIRS for p in parts):
            continue
        name = parts[-1] if parts else rel
        if len(parts) == 1 and name in README_NAMES:
            has_readme = True
        if name in PACKAGE_FILE_NAMES:
            package_files.append(rel)
        if is_ci_path(rel):
            ci_files.append(rel)
        if is_test_path(rel):
            has_tests = True
        ext = PurePosixPath(name).suffix.lower()
        if ext in SOURCE_EXTS:
            key = ext.lstrip(".")
            languages[key] = languages.get(key, 0) + 1
    return BaselineFacts(
        languages=languages,
        package_files=sorted(package_files),
        ci_files=sorted(ci_files),
        has_ci=bool(ci_files),
        has_tests=has_tests,
        has_readme=has_readme,
        stage=stage,
        open_issues=None,
    )


def capture_from_profile(
    store: BaselineStoreLike,
    manifest: Manifest,
    profile: ProjectProfile,
    *,
    head_sha: str | None = None,
    generation: int = 1,
    project_id: str | None = None,
    conn: Any | None = None,
) -> bool:
    """Write the onboarding baseline for ``generation`` if it has none.

    Without ``conn`` it never raises: a baseline never blocks planning.
    With ``conn`` the write joins the caller's transaction (the Beta
    startup writes this snapshot in the same transaction as its first
    intelligence baseline), so a failure raises and rolls both back."""
    tenant = baseline_tenant(manifest)
    if tenant is None:
        return False
    try:
        if store.get(tenant, manifest.name, generation) is not None:
            return False
        sha = head_sha or (profile.recent_commits[0].sha if profile.recent_commits else None)
        return store.save_if_absent(
            ProjectBaseline(
                tenant_id=tenant,
                project=manifest.name,
                source="onboarding",
                head_sha=sha,
                facts=facts_from_profile(profile, manifest.stage),
                generation=generation,
                project_id=project_id,
            ),
            conn=conn,
        )
    except Exception as e:  # noqa: BLE001 - a baseline never blocks planning
        if conn is not None:
            raise
        logger.warning("baseline for %s not written: %s", manifest.name, e)
        return False


def reconstruct(
    store: BaselineStoreLike,
    manifest: Manifest,
    gh: GitHubClient,
    *,
    before: datetime,
    dry_run: bool = True,
) -> str:
    """Rebuild the baseline from the repo's tree at the last commit before
    ``before`` (the first sprint proposal). Returns what happened, in words."""
    tenant = baseline_tenant(manifest)
    if tenant is None:
        return "skipped: no tenant"
    if store.get(tenant, manifest.name) is not None:
        return "skipped: already has a baseline"
    branch = manifest.source.default_branch
    sha = gh.commit_before(branch=branch, until=before)
    if sha is None:
        return f"skipped: no commit on {branch} before {before.isoformat()}"
    facts = facts_from_paths(gh.get_tree_entries(sha), stage=manifest.stage)
    if dry_run:
        return f"would write: {sha[:7]}, {sum(facts.languages.values())} source files"
    written = store.save_if_absent(
        ProjectBaseline(
            tenant_id=tenant,
            project=manifest.name,
            source="reconstructed",
            head_sha=sha,
            facts=facts,
        )
    )
    return f"written: {sha[:7]}" if written else "skipped: written meanwhile"
