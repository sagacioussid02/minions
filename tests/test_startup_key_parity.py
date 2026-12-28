"""beta-startup-lifecycle S-0: the startup key is the same in Python and TS.

The fixture tests/fixtures/startup_keys.json is the contract; the web side
checks the same file in web/scripts/startup-key-test.cjs.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from minions.startup.identity import startup_key

FIXTURE = json.loads(
    (Path(__file__).resolve().parent / "fixtures" / "startup_keys.json").read_text()
)


@pytest.mark.parametrize("case", FIXTURE["cases"])
def test_python_builds_the_shared_keys(case: dict[str, object]) -> None:
    got = startup_key(case["tenant"], case["project"], int(case["generation"]))  # type: ignore[call-overload]
    assert got == case["key"]


@pytest.mark.parametrize("case", FIXTURE["invalid"])
def test_python_refuses_the_shared_bad_inputs(case: dict[str, object]) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - bad uuid or generation
        startup_key(case["tenant"], case["project"], int(case["generation"]))  # type: ignore[call-overload]
