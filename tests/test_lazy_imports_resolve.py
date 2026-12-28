"""Every ``from minions.x import y`` in src resolves, including the lazy
imports inside functions that a test with injected fakes never runs.

Dec 26: the dedicated close pass (#702) imported ``floor_result_from_entry``
from ``sprint_audit.floor`` inside its production-deps builder; the name
lives in ``sprint_audit.lead``. Every unit test injected fakes, so the
import only ran in production, where every sprint_close job failed.
"""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src" / "minions"


def _minions_imports() -> list[tuple[str, int, str, str]]:
    found: list[tuple[str, int, str, str]] = []
    for path in sorted(SRC.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.ImportFrom)
                and node.level == 0
                and node.module is not None
                and node.module.startswith("minions")
            ):
                rel = str(path.relative_to(SRC.parent))
                found.extend((rel, node.lineno, node.module, a.name) for a in node.names)
    return found


def test_every_minions_from_import_names_something_real() -> None:
    missing: list[str] = []
    for rel, line, module, name in _minions_imports():
        if name == "*":
            continue
        try:
            mod = importlib.import_module(module)
        except ImportError as e:  # an optional third-party dep: not this test's job
            if (e.name or "").startswith("minions"):
                missing.append(f"{rel}:{line}: module {module} does not exist")
            continue
        if hasattr(mod, name):
            continue
        try:
            importlib.import_module(f"{module}.{name}")
        except ImportError:
            missing.append(f"{rel}:{line}: {module} has no {name}")
    if missing:
        pytest.fail("unresolvable imports:\n" + "\n".join(missing))
