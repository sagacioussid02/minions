"""Which kind of file each changed path is. The summary's checks rest on this,
never on what a PR says about itself."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import PurePosixPath
from typing import Literal

from minions.onboarding.profile import PACKAGE_FILE_NAMES, SOURCE_EXTS, is_ci_path
from minions.onboarding.testfiles import is_test_path

PathClass = Literal["code", "tests", "ci", "docs", "deps", "config"]

LOCK_FILES: frozenset[str] = frozenset(
    {
        "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "poetry.lock", "uv.lock",
        "Cargo.lock", "go.sum", "Gemfile.lock", "Pipfile.lock",
    }
)  # fmt: skip
DOC_EXTS: frozenset[str] = frozenset({".md", ".mdx", ".rst", ".txt", ".adoc"})


def classify_path(rel: str) -> PathClass:
    p = PurePosixPath(rel)
    name = p.name
    if is_test_path(rel):
        return "tests"
    if is_ci_path(rel):
        return "ci"
    if name in PACKAGE_FILE_NAMES or name in LOCK_FILES or name.startswith("requirements"):
        return "deps"
    if p.suffix.lower() in DOC_EXTS or (p.parts and p.parts[0] == "docs"):
        return "docs"
    if p.suffix.lower() in SOURCE_EXTS:
        return "code"
    return "config"


def classify_change_paths(paths: Iterable[str]) -> set[PathClass]:
    return {classify_path(p) for p in paths}
