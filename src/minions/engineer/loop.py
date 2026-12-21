"""The engineer loop on a live PR (engineer-loop D1, D5).

``engineer_loop_mode`` says whether the new gates run, and whether they
block: Phase 3 lands during the beta in shadow mode, where they run, post
and record what they would block without blocking.

``verify_live`` reads what the verification needs from GitHub at the PR's
head (its files, the head tree, the merge base, the checks) and runs
``verify.verify_pr``. Every read is best effort: a file that cannot be read
is left out, never guessed, and a PR whose tree cannot be listed is not
verified at all (``None``: unchecked, not clean).
"""

from __future__ import annotations

import json
import logging
import os
import posixpath
import re
from typing import TYPE_CHECKING, Any, Literal

from minions.crews.api_surface import TS_EXTS, is_source_path
from minions.engineer.verify import (
    ChangedFile,
    Verification,
    VerifyInputs,
    added_dependencies,
    is_manifest,
    render,
    verify_pr,
)

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import EngineerRunRecord
    from minions.models.decision import Decision

logger = logging.getLogger(__name__)

Mode = Literal["shadow", "on", "off"]
MAX_FILES_READ = 40
MAX_BYTES = 200_000


def engineer_loop_mode() -> Mode:
    raw = (os.environ.get("MINIONS_ENGINEER_LOOP") or "").strip().lower()
    if raw == "on":
        return "on"
    if raw == "off":
        return "off"
    return "shadow"


def _strip_json_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)
    return re.sub(r"(?m)^\s*//.*$", "", text)


def ts_aliases(tree_paths: set[str], read: Any) -> dict[str, str]:
    """``"@/" -> "web/"`` from each tsconfig's ``compilerOptions.paths``."""
    out: dict[str, str] = {}
    for path in sorted(p for p in tree_paths if posixpath.basename(p) == "tsconfig.json"):
        if "node_modules/" in path:
            continue
        text = read(path)
        if not text:
            continue
        try:
            data = json.loads(re.sub(r",(\s*[}\]])", r"\1", _strip_json_comments(text)))
        except ValueError:
            continue
        opts = data.get("compilerOptions") or {}
        base = posixpath.normpath(
            posixpath.join(posixpath.dirname(path), opts.get("baseUrl") or ".")
        )
        for alias, targets in (opts.get("paths") or {}).items():
            if not alias.endswith("/*") or not targets:
                continue
            target = str(targets[0])
            if not target.endswith("/*"):
                continue
            root = posixpath.normpath(posixpath.join(base, target[:-2]))
            out.setdefault(alias[:-1], "" if root == "." else f"{root}/")
    return out


def _why(decision: Decision, record: EngineerRunRecord) -> list[str]:
    lines = [f"Plan: {decision.summary}"]
    plan = decision.structured_plan
    if plan is not None and plan.goal:
        lines.append(f"Sprint goal: {plan.goal}")
    return lines


def _knowledge(facts: list[str], paths: list[str]) -> list[str]:
    dirs = {posixpath.dirname(p) for p in paths if posixpath.dirname(p)}
    keys = set(paths) | dirs
    return [f for f in facts if any(k and k in f for k in keys)]


def verify_live(
    github: Any,
    record: EngineerRunRecord,
    decision: Decision,
    *,
    head_sha: str,
    facts: list[str] | None = None,
    excused_removals: list[str] | None = None,
) -> Verification | None:
    """The verification of ``record``'s PR at ``head_sha``, or None when the
    pushed tree cannot be read."""
    from minions.autonomy.risk import risk_floor

    number = record.pr_number or 0
    try:
        pr = github.get_pull_request(number)
        raw_files = github.list_pull_request_files(number=number, per_page=100)
        tree_paths = set(github.get_tree_entries(head_sha))
    except Exception as e:  # noqa: BLE001
        logger.warning("verification of %s skipped: %s", record.pr_url, e)
        return None
    try:
        merge_base: str | None = github.get_merge_base(base=pr.base, head=head_sha)
    except Exception:  # noqa: BLE001
        merge_base = None

    cache: dict[str, str | None] = {}

    def read_head(path: str) -> str | None:
        if path not in tree_paths:
            return None
        if path not in cache:
            try:
                text = github.get_text_file(path=path, branch=head_sha)
            except Exception:  # noqa: BLE001
                text = None
            cache[path] = text if text is None or len(text) <= MAX_BYTES else None
        return cache[path]

    def read_base(path: str) -> str | None:
        if merge_base is None:
            return None
        try:
            text = github.get_text_file(path=path, branch=merge_base)
        except Exception:  # noqa: BLE001
            return None
        return None if text is None else str(text)

    files: list[ChangedFile] = []
    for i, f in enumerate(raw_files):
        path, status = str(f.get("filename") or ""), str(f.get("status") or "modified")
        cf = ChangedFile(path, status, int(f.get("additions") or 0), int(f.get("deletions") or 0))
        wanted = is_source_path(path) or path.endswith((".py", *TS_EXTS)) or is_manifest(path)
        if wanted and i < MAX_FILES_READ:
            if status != "removed":
                cf.head = read_head(path)
            if status in ("modified", "renamed"):
                cf.base = read_base(str(f.get("previous_filename") or path))
        files.append(cf)

    try:
        checks = [
            (str(c.get("name") or ""), str(c.get("conclusion") or "") or None)
            for c in github.list_commit_check_runs(head_sha)
        ]
    except Exception:  # noqa: BLE001
        checks = []

    level, reasons = risk_floor(raw_files)
    planner = str(decision.risk or "low")
    risk = (level if level != "low" else planner, "; ".join(reasons) + f" (planner said {planner})")
    default_branch = None
    try:
        default_branch = github.get_default_branch()
    except Exception:  # noqa: BLE001
        pass
    agreements = [f"Targets `{pr.base}`."]
    if default_branch and pr.base != default_branch:
        agreements.append(f"⚠ The default branch is `{default_branch}`, not `{pr.base}`.")

    inputs = VerifyInputs(
        head_sha=head_sha,
        files=files,
        tree_paths=tree_paths,
        read_head=read_head,
        pr_body=pr.body or "",
        checks=checks,
        why=_why(decision, record),
        risk=risk,
        knowledge=_knowledge(facts or [], [f.path for f in files]),
        agreements=agreements,
        new_dependencies=added_dependencies(files),
        excused_removals=list(excused_removals or []),
        aliases=ts_aliases(tree_paths, read_head),
    )
    return verify_pr(inputs)


def verify_and_post(
    github: Any,
    record: EngineerRunRecord,
    decision: Decision,
    *,
    head_sha: str,
    dry_run: bool,
    facts: list[str] | None = None,
) -> Verification | None:
    """Verify the PR at ``head_sha`` once: post the report and record it.

    A head already verified is not verified again (a new push is a new head)."""
    if record.verified_head_sha == head_sha:
        return None
    v = verify_live(github, record, decision, head_sha=head_sha, facts=facts)
    if v is None:
        return None
    record.verified_head_sha = head_sha
    record.verification_ok = v.ok
    record.verification_contradictions = [c.line() for c in v.contradictions]
    if not dry_run:
        try:
            github.comment_on_pull_request(number=record.pr_number or 0, body=render(v))
        except Exception:  # noqa: BLE001 - recorded on the run either way
            logger.warning("could not post the verification on %s", record.pr_url)
    return v
