"""What initiative work may never start without the owner (crew-initiative design §5).

The same rails as minions-org's ``approval/policy.py``: protected classes of
change, matched by path (diff check) and by keyword (intake check). A
project adds classes with ``never_auto_approve``; the baseline classes can't
be switched off. These only cap the autonomy tier. They never loosen
anything: merging still goes through the existing gate.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from minions.models.manifest import Manifest

NEVER_CLASS_PATHS: dict[str, list[str]] = {
    "auth_change": ["**/auth/**", "**/authn/**", "**/authz/**", "**/*auth*.*", "**/middleware.*"],
    "db_migration": ["**/migrations/**", "**/alembic/**", "**/*.sql", "**/schema.prisma"],
    "secret_handling_change": ["**/.env*", "**/secrets/**", "**/*secret*.*", "**/*credential*.*"],
    "ci_change": [".github/workflows/**", ".github/actions/**", "**/Jenkinsfile", ".gitlab-ci.yml"],
    "dependency_change": [
        "**/package.json",
        "**/package-lock.json",
        "**/pnpm-lock.yaml",
        "**/yarn.lock",
        "**/requirements*.txt",
        "**/pyproject.toml",
        "**/uv.lock",
        "**/Cargo.toml",
        "**/go.mod",
    ],  # fmt: skip
    "infra_change": ["**/terraform/**", "**/*.tf", "**/cdk/**", "**/Dockerfile", "**/k8s/**"],
    "billing_change": ["**/billing/**", "**/payments/**", "**/*stripe*.*"],
    "deploy_target_change": ["vercel.json", "**/fly.toml", "**/netlify.toml", "**/amplify.yml"],
}
NEVER_CLASS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "auth_change": (
        r"\bauth\b",
        r"authenticat",
        r"authoriz",
        r"\blogin\b",
        r"password",
        r"oauth",
        r"permission",
    ),  # fmt: skip
    "db_migration": (r"migration", r"schema change", r"alter table", r"database schema"),
    "secret_handling_change": (r"\bsecret", r"api key", r"credential", r"private key"),
    "ci_change": (r"github actions", r"workflow file", r"ci pipeline", r"ci/cd"),
    "dependency_change": (r"upgrade dependenc", r"bump dependenc", r"major version"),
    "infra_change": (r"terraform", r"infrastructure", r"dockerfile", r"kubernetes"),
    "billing_change": (r"billing", r"payment", r"stripe", r"invoice"),
    "deploy_target_change": (r"deploy target", r"deployment target", r"hosting provider"),
}
# Always on, whatever a manifest lists.
BASELINE_NEVER_CLASSES = (
    "secret_handling_change",
    "ci_change",
    "db_migration",
    "auth_change",
    "infra_change",
    "dependency_change",
)


@dataclass(frozen=True)
class PolicyResult:
    ok: bool
    reason: str


def never_classes(manifest: Manifest) -> list[str]:
    declared = [r.cls for r in manifest.never_auto_approve]
    return list(dict.fromkeys([*BASELINE_NEVER_CLASSES, *declared]))


def never_globs(manifest: Manifest, risky_paths: list[str] | None = None) -> list[str]:
    globs: list[str] = []
    for cls in never_classes(manifest):
        globs += NEVER_CLASS_PATHS.get(cls, [])
    globs += risky_paths or []
    return list(dict.fromkeys(globs))


def classify_text(text: str, manifest: Manifest) -> PolicyResult:
    """Intake check: the proposal's words name a protected class of change."""
    lowered = text.lower()
    for cls in never_classes(manifest):
        for pattern in NEVER_CLASS_KEYWORDS.get(cls, ()):
            if re.search(pattern, lowered):
                shown = pattern.replace("\\b", "")
                return PolicyResult(False, f"mentions '{shown}' ({cls} needs the owner)")
    return PolicyResult(True, "no protected class named")


def classify_paths(
    paths: list[str], manifest: Manifest, risky_paths: list[str] | None = None
) -> PolicyResult:
    """Path check: a predicted path matches a protected glob."""
    patterns = [(g, glob_to_regex(g)) for g in never_globs(manifest, risky_paths)]
    for path in paths:
        norm = repo_path(path)
        for glob, rx in patterns:
            if rx.match(norm):
                return PolicyResult(False, f"{path} matches protected path '{glob}'")
    return PolicyResult(True, "no predicted path is protected")


def repo_path(path: str) -> str:
    """``./a/b`` and ``/a/b`` as ``a/b``. Only the prefix goes: ``lstrip("./")``
    would also eat the dot of ``.env`` or ``.github``."""
    path = path.strip()
    while path.startswith("./"):
        path = path[2:]
    return path.lstrip("/")


_RX_CACHE: dict[str, re.Pattern[str]] = {}


def glob_to_regex(glob: str) -> re.Pattern[str]:
    """A gitignore-style glob (``**`` crosses directories) as a regex."""
    cached = _RX_CACHE.get(glob)
    if cached is not None:
        return cached
    g = repo_path(glob)
    out: list[str] = []
    i = 0
    while i < len(g):
        if g.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif g.startswith("**", i):
            out.append(".*")
            i += 2
        elif g[i] == "*":
            out.append("[^/]*")
            i += 1
        elif g[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(g[i]))
            i += 1
    rx = re.compile("^" + "".join(out) + "$")
    _RX_CACHE[glob] = rx
    return rx
