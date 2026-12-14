"""Checks that a PR reference points at the project's own repo (#169).

A crew-written record can carry a ``pr_url``, and HQ renders and counts it
as a real PR. Real PR URLs only come from GitHub API responses, so one that
names a different repo than the project's manifest is a bug or a fabricated
reference. It is flagged, never trusted, and never silently dropped: the
record keeps it, with the reason, so HQ can show it as unverified.
"""

from __future__ import annotations

import re

_PR_URL = re.compile(
    r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+)/pull/\d+(?:[/?#].*)?$"
)


def pr_url_repo(url: str | None) -> str | None:
    """``owner/name`` of a GitHub pull-request URL, or None if it isn't one."""
    if not url:
        return None
    m = _PR_URL.match(url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def pr_url_mismatch(url: str | None, repo: str | None) -> str | None:
    """Why ``url`` is not a PR on ``repo``, or None when it is (or can't be checked).

    With no URL there is nothing to check; with no known repo (a local
    project) there is nothing to check it against.
    """
    if not url or not repo:
        return None
    found = pr_url_repo(url)
    if found is None:
        return f"pr_url is not a GitHub pull request URL on {repo}"
    if found.lower() != repo.strip().lower():
        return f"pr_url points at {found}, not the project's repo {repo}"
    return None
