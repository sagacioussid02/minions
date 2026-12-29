"""PreflightRunner — subprocess execution of project build/test commands.

Behavior (matches ``openspec/changes/engineer-preflight-execution/spec.md``):

* Apply the engineer's ``FilePatch`` list to a temp checkout (the caller
  passes an already-cloned working tree; we copy into a scratch dir).
* For each non-empty step (install → typecheck → build → test → lint),
  spawn a subprocess in ``cwd=scratch`` with:
  - secret-stripped env (``*_TOKEN`` / ``*_KEY`` / ``*_SECRET`` /
    ``*PASSWORD*`` removed; only an allowlist propagates),
  - per-step ``timeout`` from the config,
  - network sandbox per ``network:`` (best-effort).
* Required-step failure aborts; optional-step failure is reported but
  doesn't abort. ``test`` is a required step iff
  ``block_on_test_failure=True``.
* Scratch dir is cleaned up in a ``try/finally`` regardless of outcome.

Never executes anything from patched files directly — only the project's
own commands (npm/pnpm/uv/cargo/etc.) which resolve files via standard
tool lookup.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from minions.preflight.autodetect import effective_config
from minions.preflight.models import (
    ALL_STEPS,
    NetworkPosture,
    PreflightConfig,
    PreflightReport,
    PreflightStepResult,
    ProfileAdjustment,
)

logger = logging.getLogger(__name__)

# Env vars we KEEP. Anything else is dropped.
_ENV_ALLOWLIST: frozenset[str] = frozenset(
    {
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "NODE_ENV",
        "PYTHONUNBUFFERED",
        "USER",
        "SHELL",
        "TMPDIR",
        "TERM",
    }
)
# Anything matching these patterns is stripped even if allowlisted.
_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r".*_TOKEN$"),
    re.compile(r".*_KEY$"),
    re.compile(r".*_SECRET$"),
    re.compile(r".*PASSWORD.*", re.IGNORECASE),
    re.compile(r"^AWS_.*"),
    re.compile(r"^GITHUB_.*"),
    re.compile(r"^ANTHROPIC_.*"),
)

MAX_TAIL_LINES = 200


# ---------------------------------------------------------------------------
# Public entrypoint.
# ---------------------------------------------------------------------------


def run_preflight(
    *,
    patches: Iterable[object],  # crews.engineer.FilePatch (avoid import cycle)
    manifest: object,  # models.manifest.Manifest
    repo_clone: Path,
    target_branch: str | None = None,
    config_override: PreflightConfig | None = None,
) -> PreflightReport:
    """Run preflight against ``patches`` applied on top of ``repo_clone``.

    ``patches`` is iterable of objects with ``.path`` and ``.content`` attrs
    (the engineer crew's ``FilePatch``). We type it loosely to avoid an
    import cycle with ``crews/engineer.py``.

    ``config_override`` replaces the manifest/autodetect merge — the
    engineer gate passes the project's derived execution profile (#428)
    in this form.

    Returns a ``PreflightReport``. ``ok`` is True iff every required step
    passed. On any required-step failure, remaining steps are skipped.

    A step that is *inapplicable* to this project — its tool is absent
    from the environment, or the script it names does not exist — is not
    a failure: it is dropped, recorded on the report as a
    :class:`ProfileAdjustment`, and logged loudly (#428). A step whose
    tool runs and reports real errors is a genuine gate failure.
    """
    config = config_override or effective_config(manifest.preflight, repo_clone)  # type: ignore[attr-defined]
    project_name = manifest.name  # type: ignore[attr-defined]
    tenant_id = getattr(manifest, "tenant_id", None)

    if not config.enabled:
        return PreflightReport(
            project=project_name,
            commit_sha=_git_head(repo_clone) or "unknown",
            network_posture=config.network,
            ok=True,
            steps=[],
        )

    scratch = Path(tempfile.mkdtemp(prefix="minions-preflight-"))
    try:
        _populate_scratch(repo_clone, scratch, target_branch=target_branch)
        patches = list(patches)
        _apply_patches(patches, scratch)
        commit_sha = _git_head(scratch) or "unknown"
        scratch_verified = _scratch_is_commit_plus(scratch, patches)

        started = datetime.now(UTC)
        steps: list[PreflightStepResult] = []
        adjustments: list[ProfileAdjustment] = []
        ok = True
        for step_name in ALL_STEPS:
            command = getattr(config, step_name)
            if not command:
                continue
            if step_name == "test" and scratch_verified:
                # Repair A round 5 (Dot): re-check right before the test
                # runs. Install/typecheck/build may rewrite tracked files;
                # a tracked change the patches don't account for leaves
                # the test evidence unbound (delivery is unaffected).
                # Untracked build output (ignored or not) is not counted.
                scratch_verified = _scratch_is_commit_plus(scratch, patches, untracked=False)
            missing = _missing_tool(command, scratch)
            if missing is not None:
                adjustments.append(
                    _adjustment(
                        tenant_id=tenant_id,
                        project=project_name,
                        step=step_name,
                        command=command,
                        reason=missing,
                        evidence="",
                    )
                )
                continue
            result = _run_step(
                step=step_name,  # type: ignore[arg-type]
                command=command,
                scratch=scratch,
                timeout=config.timeout_seconds,
                network=config.network,
            )
            if not result.ok:
                reason = _inapplicable_reason(result)
                if reason is not None:
                    adjustments.append(
                        _adjustment(
                            tenant_id=tenant_id,
                            project=project_name,
                            step=step_name,
                            command=command,
                            reason=reason,
                            evidence=(result.stderr_tail or result.stdout_tail)[-500:],
                        )
                    )
                    continue
            steps.append(result)
            if not result.ok and _step_aborts(step_name, config):
                ok = False
                break

        return PreflightReport(
            project=project_name,
            commit_sha=commit_sha,
            scratch_verified=scratch_verified,
            started_at=started,
            finished_at=datetime.now(UTC),
            network_posture=config.network,
            steps=steps,
            adjustments=adjustments,
            ok=ok,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _adjustment(
    *,
    tenant_id: str | None,
    project: str,
    step: str,
    command: str,
    reason: str,
    evidence: str,
) -> ProfileAdjustment:
    """Build an adjustment and announce it — adjustments are never silent."""
    adjustment = ProfileAdjustment(
        tenant_id=tenant_id,
        project=project,
        step=step,
        command=command,
        reason=reason,
        evidence=evidence,
    )
    logger.warning("PROFILE ADJUSTMENT for %s: %s", project, adjustment.describe())
    return adjustment


# ---------------------------------------------------------------------------
# Inapplicability detection (#428).
# ---------------------------------------------------------------------------

_SHELL_BUILTINS: frozenset[str] = frozenset(
    {
        ".",
        ":",
        "[",
        "cd",
        "echo",
        "eval",
        "exec",
        "export",
        "printf",
        "set",
        "source",
        "test",
        "umask",
    }
)
_MISSING_SCRIPT_RE = re.compile(r"Missing script:?\s*\"?([^\"\s]+)\"?")


def _missing_tool(command: str, scratch: Path) -> str | None:
    """Reason ``command`` cannot run here at all, or None if it can.

    Checks the head binary of each ``&&``/``;`` segment: a bare name must
    resolve on PATH; a path must exist in the scratch tree. Shell builtins
    and ``VAR=value`` prefixes are skipped. This is what separates "the
    step does not belong to this project/environment" (adjust the
    profile) from "the project's own gate ran and failed" (block).
    """
    for segment in re.split(r"&&|;", command):
        try:
            tokens = shlex.split(segment)
        except ValueError:
            return None
        idx = 0
        while idx < len(tokens) and (
            re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[idx]) or tokens[idx] in ("sudo", "env")
        ):
            idx += 1
        if idx >= len(tokens):
            continue
        head = tokens[idx]
        if head in _SHELL_BUILTINS:
            continue
        if "/" in head:
            if not (scratch / head).exists() and not Path(head).exists():
                return f"tool '{head}' not found in the project tree"
        elif shutil.which(head) is None:
            return f"tool '{head}' is not available in this environment"
    return None


def _inapplicable_reason(result: PreflightStepResult) -> str | None:
    """Classify a failed step result as inapplicable, or None if genuine.

    Only unambiguous signals count: exit 127 / "command not found", a
    package manager reporting a script that does not exist, or a missing
    executable. A compiler or test runner reporting real errors in the
    change set is a genuine failure and must block.
    """
    combined = f"{result.stderr_tail}\n{result.stdout_tail}"
    if result.exit_code == 127 or "command not found" in combined:
        return "command not found (the tool is not available in this environment)"
    match = _MISSING_SCRIPT_RE.search(combined)
    if match:
        return f"script '{match.group(1)}' is not defined for this project"
    if "executable file not found" in combined:
        return "executable file not found (the tool is not available in this environment)"
    return None


CheckStep = Literal["install", "typecheck", "build", "test", "lint"]


def run_checks(
    *,
    manifest: object,  # models.manifest.Manifest
    repo_clone: Path,
    steps: Iterable[CheckStep] = ("install", "typecheck", "lint"),
) -> PreflightReport:
    """Run only ``steps`` of the project's own checks on an unpatched copy.

    Same sandbox as ``run_preflight`` (scratch copy, secret-stripped env,
    network posture). Crew initiative (#337) uses it to read lint and
    typecheck errors at HEAD. A failed install stops the run; a failed
    check does not stop the next one, so every error is collected.
    """
    config = effective_config(manifest.preflight, repo_clone)  # type: ignore[attr-defined]
    project_name = manifest.name  # type: ignore[attr-defined]
    wanted = set(steps)
    scratch = Path(tempfile.mkdtemp(prefix="minions-checks-"))
    try:
        _populate_scratch(repo_clone, scratch)
        commit_sha = _git_head(scratch) or "unknown"
        started = datetime.now(UTC)
        results: list[PreflightStepResult] = []
        ok = True
        if config.enabled:
            for step_name in ALL_STEPS:
                command = getattr(config, step_name)
                if step_name not in wanted or not command:
                    continue
                result = _run_step(
                    step=step_name,
                    command=command,
                    scratch=scratch,
                    timeout=config.timeout_seconds,
                    network=config.network,
                )
                results.append(result)
                ok = ok and result.ok
                if not result.ok and step_name == "install":
                    break
        return PreflightReport(
            project=project_name,
            commit_sha=commit_sha,
            started_at=started,
            finished_at=datetime.now(UTC),
            network_posture=config.network,
            steps=results,
            ok=ok,
        )
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# ---------------------------------------------------------------------------
# Step execution.
# ---------------------------------------------------------------------------


def _step_aborts(step: str, config: PreflightConfig) -> bool:
    """A failed required step aborts; optional step failures don't.

    ``test`` is required iff ``block_on_test_failure``. ``lint`` is always
    optional.
    """
    if step in ("install", "typecheck", "build"):
        return True
    if step == "test":
        return config.block_on_test_failure
    return False


_TEST_REPORT_NAME = ".minions-preflight-junit.xml"
_TEST_REPORT_VITEST = ".minions-preflight-vitest.json"
_TEST_REPORT_GO = ".minions-preflight-go.jsonl"


def _with_test_reporter(command: str, scratch: Path) -> tuple[str, str | None, Path | None]:
    """Attach a machine-readable reporter to a direct test command.

    Test-evidence fix (Dot #747 review): the receipts must come from
    the ACTUAL preflight test step's execution, not a second run.
    Only a direct, unchained pytest / vitest / ``go test`` invocation
    without an existing reporter can carry the flags; anything else
    returns the command unchanged with no reporter (no receipts).
    """
    try:
        tokens = shlex.split(command)
    except ValueError:
        return command, None, None
    if not tokens or any(sep in command for sep in ("&&", ";", "|", "`", "$(")):
        return command, None, None
    if any(f in command for f in ("--junitxml", "--reporter", "--outputFile")):
        return command, None, None
    low = command.lower()
    if "pytest" in tokens or any(
        tokens[i : i + 2] == ["-m", "pytest"] for i in range(len(tokens) - 1)
    ):
        report = scratch / _TEST_REPORT_NAME
        return f"{command} --junitxml={report}", "pytest-junit", report
    if "vitest" in tokens:
        report = scratch / _TEST_REPORT_VITEST
        cmd = command if "run" in tokens else command.replace("vitest", "vitest run", 1)
        return f"{cmd} --reporter=json --outputFile={report}", "vitest-json", report
    if tokens[:2] == ["go", "test"] or re.search(r"\bgo\s+test\b", low):
        report = scratch / _TEST_REPORT_GO
        return f"{command} -json > {report}", "go-json", report
    return command, None, None


def _parse_test_receipts(kind: str, text: str) -> dict[str, Any] | None:
    """Per-test execution receipts from a reporter file's text.

    Returns ``{passed, failed, skipped, errored, passed_ids,
    failed_ids, skipped_ids, errored_ids}`` (bare names + full ids),
    or None when nothing parseable was recorded. A SKIPPED testcase
    is a skipped receipt — it never lands in ``passed``.
    """
    import json as _json
    import xml.etree.ElementTree as ET

    passed: list[str] = []
    failed: list[str] = []
    skipped: list[str] = []
    errored: list[str] = []
    ids: dict[str, list[str]] = {
        "passed_ids": [],
        "failed_ids": [],
        "skipped_ids": [],
        "errored_ids": [],
    }
    seen = False
    if kind == "pytest-junit":
        try:
            root = ET.fromstring(text)
        except ET.ParseError:
            return None
        for case in root.iter("testcase"):
            name = case.get("name")
            if not name:
                continue
            seen = True
            full = f"{case.get('classname')}::{name}" if case.get("classname") else name
            if case.find("failure") is not None:
                failed.append(name)
                ids["failed_ids"].append(full)
            elif case.find("error") is not None:
                errored.append(name)
                ids["errored_ids"].append(full)
            elif case.find("skipped") is not None:
                skipped.append(name)
                ids["skipped_ids"].append(full)
            else:
                passed.append(name)
                ids["passed_ids"].append(full)
    elif kind == "vitest-json":
        try:
            data = _json.loads(text)
        except (ValueError, TypeError):
            return None
        suites = data.get("testResults") if isinstance(data, dict) else None
        if not isinstance(suites, list):
            return None
        for suite in suites:
            if not isinstance(suite, dict):
                continue
            for entry in suite.get("assertionResults") or []:
                if not isinstance(entry, dict) or not entry.get("title"):
                    continue
                seen = True
                title = str(entry["title"])
                full = f"{suite.get('name')}::{title}" if suite.get("name") else title
                status = entry.get("status")
                if status == "passed":
                    passed.append(title)
                    ids["passed_ids"].append(full)
                elif status == "failed":
                    failed.append(title)
                    ids["failed_ids"].append(full)
                elif status in ("skipped", "pending", "todo"):
                    skipped.append(title)
                    ids["skipped_ids"].append(full)
    elif kind == "go-json":
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = _json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            test = event.get("Test")
            if not isinstance(test, str) or not test:
                continue
            action = event.get("Action")
            if action == "pass":
                seen = True
                passed.append(test)
                ids["passed_ids"].append(test)
            elif action == "fail":
                seen = True
                failed.append(test)
                ids["failed_ids"].append(test)
            elif action == "skip":
                seen = True
                skipped.append(test)
                ids["skipped_ids"].append(test)
    if not seen:
        return None
    return {
        "passed": sorted(set(passed)),
        "failed": sorted(set(failed)),
        "skipped": sorted(set(skipped)),
        "errored": sorted(set(errored)),
        **{k: sorted(set(v)) for k, v in ids.items()},
    }


def _run_step(
    *,
    step: str,
    command: str,
    scratch: Path,
    timeout: int,
    network: NetworkPosture,
) -> PreflightStepResult:
    safe_env = _safe_env()
    run_command = command
    reporter_kind: str | None = None
    report_path: Path | None = None
    if step == "test":
        run_command, reporter_kind, report_path = _with_test_reporter(command, scratch)
    wrapped = _apply_network_sandbox(run_command, posture=network, step=step)
    start = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(
            wrapped,
            cwd=str(scratch),
            env=safe_env,
            shell=True,
            executable="/bin/bash",
            capture_output=True,
            timeout=timeout,
            text=True,
            check=False,
        )
        exit_code = proc.returncode
        stdout, stderr = proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as e:
        timed_out = True
        exit_code = 124
        stdout = (
            e.stdout.decode("utf-8", errors="replace")
            if isinstance(e.stdout, bytes)
            else (e.stdout or "")
        )
        stderr = (
            e.stderr.decode("utf-8", errors="replace")
            if isinstance(e.stderr, bytes)
            else (e.stderr or "")
        ) + f"\n[preflight] step '{step}' timed out after {timeout}s"
    duration = time.monotonic() - start
    ok = (exit_code == 0) and not timed_out
    receipts: dict[str, Any] | None = None
    if reporter_kind is not None and report_path is not None and report_path.exists():
        try:
            receipts = _parse_test_receipts(reporter_kind, report_path.read_text(errors="replace"))
        except OSError:
            receipts = None
    return PreflightStepResult(
        step=step,  # type: ignore[arg-type]
        command=command,
        exit_code=exit_code,
        stdout_tail=_tail(stdout),
        stderr_tail=_tail(stderr),
        duration_seconds=round(duration, 3),
        timed_out=timed_out,
        ok=ok,
        test_receipts=receipts,
    )


def _tail(text: str, max_lines: int = MAX_TAIL_LINES) -> str:
    if not text:
        return ""
    lines = text.splitlines()
    if len(lines) <= max_lines:
        return text
    return "[…truncated…]\n" + "\n".join(lines[-max_lines:])


# ---------------------------------------------------------------------------
# Network sandbox (best-effort).
# ---------------------------------------------------------------------------


def _apply_network_sandbox(command: str, *, posture: NetworkPosture, step: str) -> str:
    """Wrap ``command`` per the network posture.

    ``deny``: try ``unshare -n`` on Linux when it can actually create a
    namespace here; otherwise fall back to setting proxy env vars to a
    black-hole port. The fallback is best-effort — determined attackers
    can bypass it; the operator sees a WARN log so they know the posture.

    ``allow_install_only``: deny applies to every step EXCEPT ``install``.

    ``allow``: no wrapping.
    """
    if posture == NetworkPosture.ALLOW:
        return command
    if posture == NetworkPosture.ALLOW_INSTALL_ONLY and step == "install":
        return command
    if shutil.which("unshare"):
        if _unshare_usable(os.environ.get("PATH", "")):
            # `unshare -n` drops network namespace. Available on Linux only.
            return f"unshare -n bash -lc {shlex.quote(command)}"
        logger.warning(
            "preflight: network sandbox falling back to proxy-blackhole "
            "(`unshare` present but cannot create a namespace in this environment)"
        )
    else:
        logger.warning(
            "preflight: network sandbox falling back to proxy-blackhole (no `unshare` available)"
        )
    return f"HTTP_PROXY=http://127.0.0.1:1 HTTPS_PROXY=http://127.0.0.1:1 NO_PROXY= {command}"


@functools.lru_cache(maxsize=8)
def _unshare_usable(path_env: str) -> bool:
    """Whether ``unshare -n`` can actually create a namespace here.

    The binary existing is not enough: restricted containers and many CI
    runners deny namespace creation ("Operation not permitted"), and a
    step wrapped in a failing ``unshare`` never runs at all — the wrapper
    exits 1 with its own error, which is indistinguishable from a genuine
    gate failure downstream. Probe once per PATH (tests that stub PATH
    re-probe) so the sandbox falls back instead of blocking every step.
    """
    exe = shutil.which("unshare", path=path_env)
    if exe is None:
        return False
    try:
        proc = subprocess.run(
            [exe, "-n", "true"],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


# ---------------------------------------------------------------------------
# Env hygiene.
# ---------------------------------------------------------------------------


def _safe_env() -> dict[str, str]:
    out: dict[str, str] = {"CI": "1"}
    for key in _ENV_ALLOWLIST:
        if key in os.environ and not _is_secret(key):
            out[key] = os.environ[key]
    return out


def _is_secret(key: str) -> bool:
    return any(p.match(key) for p in _SECRET_PATTERNS)


# ---------------------------------------------------------------------------
# Scratch dir + patch application.
# ---------------------------------------------------------------------------


def _populate_scratch(repo_clone: Path, scratch: Path, *, target_branch: str | None = None) -> None:
    """Copy ``repo_clone`` into ``scratch`` so we don't mutate the cache.

    Using ``cp -a`` (or ``shutil.copytree``) keeps the .git dir intact so
    later commands can introspect commit_sha + branch state.
    """
    # shutil.copytree requires the destination NOT to exist.
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.copytree(repo_clone, scratch, symlinks=True, dirs_exist_ok=False)
    if target_branch:
        # Best-effort: checkout the target if it exists locally. Failure
        # is non-fatal; we still preflight against whatever HEAD is.
        with _SuppressSubproc():
            subprocess.run(
                ["git", "-C", str(scratch), "checkout", target_branch],
                check=False,
                capture_output=True,
                timeout=5,
            )


def _scratch_is_commit_plus(
    scratch: Path, patches: list[object], *, untracked: bool = True
) -> bool:
    """Whether the scratch copy is its HEAD commit plus exactly ``patches``
    (repair A round 4): Git re-hashes every tracked file, and the only
    modified or untracked paths may be the patched ones, each holding its
    patch content. Never raises; unverifiable is False."""
    try:
        subprocess.run(
            ["git", "-C", str(scratch), "update-index", "-q", "--really-refresh"],
            check=False,
            capture_output=True,
            timeout=120,
        )
        status = subprocess.run(
            [
                "git",
                "-C",
                str(scratch),
                "status",
                "--porcelain",
                "--untracked-files=all" if untracked else "--untracked-files=no",
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        ).stdout
    except Exception:  # noqa: BLE001 — unverifiable is not verified
        return False
    wanted = {
        str(getattr(p, "path", "")): getattr(p, "content", None)
        for p in patches
        if isinstance(getattr(p, "path", None), str)
    }
    changed = {line[3:].strip().strip('"') for line in status.splitlines() if line.strip()}
    if not changed <= set(wanted):
        return False
    for path, content in wanted.items():
        try:
            if (scratch / path).read_text() != content:
                return False
        except OSError:
            return False
    return True


def _apply_patches(patches: Iterable[object], scratch: Path) -> None:
    for fp in patches:
        path = getattr(fp, "path", None)
        content = getattr(fp, "content", None)
        if not isinstance(path, str) or not isinstance(content, str):
            continue
        # Refuse path traversal.
        rel = Path(path)
        if rel.is_absolute() or any(p == ".." for p in rel.parts):
            logger.warning("preflight: refusing to write suspicious path %r", path)
            continue
        target = scratch / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)


def _git_head(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    with _SuppressSubproc():
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.stdout.strip() or None
    return None


class _SuppressSubproc:
    """Tiny context manager that swallows subprocess + OS errors."""

    def __enter__(self) -> _SuppressSubproc:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:  # type: ignore[no-untyped-def]
        return exc_type is not None and issubclass(exc_type, (subprocess.SubprocessError, OSError))


__all__ = ["run_preflight"]
