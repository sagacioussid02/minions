"""Named test results from preflight's test step (sprint close test evidence).

A work order's ``test_passes NAME`` and ``base_tests_pass`` checks need a
record of which tests ran and how they ended, for the exact tree the PR
pushes. Text in the output is not that record: a log line can mention a
test that never ran. So for runners that can report results in a
structured form, preflight asks them to, and parses only that:

- ``go test``: ``-json`` is added; each test's pass / fail / skip event is
  read from the JSON stream, and the plain output is rebuilt from its
  ``Output`` events so the step's tail reads the same as before.
- ``pytest`` (also ``python -m pytest``): ``--junitxml`` is added, writing
  to a file in the scratch checkout; each ``testcase`` is read from it.

Any other runner gets no structured record. Its ``test_passes`` checks
stay unknown; ``base_tests_pass`` still reads the step's exit code.
A runner that already chose its own report format is left alone.
"""

from __future__ import annotations

import json
import re
import shlex
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field

JUNIT_FILE = ".minions-preflight-junit.xml"

_GO_TEST = re.compile(r"^(\s*)go\s+test(\s|$)")
_PYTEST = re.compile(r"^(\s*)(pytest|python3?\s+-m\s+pytest)(\s|$)")


class TestRecord(BaseModel):
    """Which tests ran in one test step, by name, and how each ended."""

    model_config = ConfigDict(frozen=True)
    __test__: ClassVar[bool] = False  # not a pytest test class

    reporter: str
    passed: tuple[str, ...] = Field(default_factory=tuple)
    failed: tuple[str, ...] = Field(default_factory=tuple)
    skipped: tuple[str, ...] = Field(default_factory=tuple)

    @property
    def ran(self) -> int:
        return len(self.passed) + len(self.failed)

    def outcome(self, name: str) -> bool | None:
        """True when ``name`` passed, False when it failed, None when no
        test by that name ran (absent, or only skipped).

        A name matches a recorded test exactly, or as its last segment
        (``TestFormatMoney`` matches ``example.com/money::TestFormatMoney``,
        ``test_total`` matches ``tests.test_cart::test_total``), or as the
        parent of subtests and parametrized cases (``TestFormatMoney`` covers
        ``TestFormatMoney/negative``, ``test_total`` covers
        ``test_total[2]``). A failure anywhere in the match wins.
        """
        wanted = name.strip()
        if not wanted:
            return None

        def hit(recorded: str) -> bool:
            # Recorded names are ``<package or class>::<test>``; a Go subtest
            # is ``Test/sub`` and a parametrized pytest case ``test[1]``.
            test = recorded.rsplit("::", 1)[-1]
            return wanted in (
                recorded,
                test,
                test.split("/", 1)[0],
                test.split("[", 1)[0],
            )

        if any(hit(t) for t in self.failed):
            return False
        if any(hit(t) for t in self.passed):
            return True
        return None


Parser = Callable[[str, Path], tuple[TestRecord | None, str]]


def structured(command: str) -> tuple[str, Parser | None]:
    """``command`` rewritten to report structured results, with its parser.

    The parser takes the step's stdout and the scratch checkout and returns
    ``(record, stdout_for_the_tail)``. ``(command, None)`` when the runner
    is not one this module reads, or already sets its own report format."""
    if _GO_TEST.match(command) and "-json" not in command:
        return _GO_TEST.sub(lambda m: f"{m.group(1)}go test -json{m.group(2)}", command, 1), _go
    if _PYTEST.match(command) and "--junitxml" not in command and "--junit-xml" not in command:
        return f"{command} --junitxml={shlex.quote(JUNIT_FILE)}", _junit
    return command, None


def _go(stdout: str, _scratch: Path) -> tuple[TestRecord | None, str]:
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    plain: list[str] = []
    events = 0
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except ValueError:
            plain.append(line)  # build errors and anything else stay as printed
            continue
        if not isinstance(ev, dict):
            plain.append(line)
            continue
        events += 1
        out = ev.get("Output")
        if isinstance(out, str):
            plain.append(out.rstrip("\n"))
        test = ev.get("Test")
        action = ev.get("Action")
        if not isinstance(test, str) or not test:
            continue
        pkg = ev.get("Package")
        name = f"{pkg}::{test}" if isinstance(pkg, str) and pkg else test
        if action == "pass":
            passed.append(name)
        elif action == "fail":
            failed.append(name)
        elif action == "skip":
            skipped.append(name)
    text = "\n".join(plain)
    if events == 0:
        return None, text
    return TestRecord(
        reporter="go-json", passed=tuple(passed), failed=tuple(failed), skipped=tuple(skipped)
    ), text


def _junit(stdout: str, scratch: Path) -> tuple[TestRecord | None, str]:
    path = scratch / JUNIT_FILE
    try:
        root = ET.parse(path).getroot()  # noqa: S314 - written by the test runner we just ran
    except (OSError, ET.ParseError):
        return None, stdout
    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    for case in root.iter("testcase"):
        cls = case.get("classname") or ""
        name = case.get("name") or ""
        if not name:
            continue
        full = f"{cls}::{name}" if cls else name
        tags = {child.tag for child in case}
        if tags & {"failure", "error"}:
            failed.append(full)
        elif "skipped" in tags:
            skipped.append(full)
        else:
            passed.append(full)
    return TestRecord(
        reporter="junit", passed=tuple(passed), failed=tuple(failed), skipped=tuple(skipped)
    ), stdout


__all__ = ["JUNIT_FILE", "TestRecord", "structured"]
