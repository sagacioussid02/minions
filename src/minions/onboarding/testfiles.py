"""One rule for "is this path a test file", shared by the repo profile and the
launch stage classifier (#419). Dependency-free so either can import it."""

from __future__ import annotations

_TEST_SUFFIXES = (
    "_test.go",
    "_test.py",
    "_test.rs",
    "_spec.rb",
    "Test.java",
    "Tests.cs",
)


def is_test_path(rel: str) -> bool:
    """True for a repo-relative path that is a test file or sits in a test directory."""
    rel = rel.replace("\\", "/")
    name = rel.rsplit("/", 1)[-1]
    return (
        rel.startswith(("tests/", "test/"))
        or "/__tests__/" in rel
        or "/tests/" in rel
        or "/test/" in rel
        or name.startswith("test_")
        or ".test." in name
        or ".spec." in name
        or name.endswith(_TEST_SUFFIXES)
    )
