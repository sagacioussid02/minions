"""LLM-driven PR reviewer used by ``scheduled/pr_review_loop``.

Replaces the deterministic stub that defaulted to APPROVE. Each reviewer
role gets one LLM task with:

* The PR's actual diff (file list + per-file patches, capped).
* The last N issue comments — so prior review concerns are visible.
* The original Decision (intent grounding).
* The fresh CI conclusion (with the explicit rule that ``None`` →
  ``comment``, never ``approve``).
* Repo ground truth (the file list on the default branch), plus a
  deterministic claim check: factual claims in added documentation —
  linked files, referenced paths, package-manager commands, workflow
  references — are verified against the tree the PR would produce.
  An ``approve`` verdict is downgraded to ``request_changes`` when a
  claim does not check out, no matter which reviewer path produced it
  (issue #234: the crew approved a README claiming files, commands and
  CI that did not exist).

Falls back to the legacy stub on any LLM/parse failure so a flaky API
never crashes the review sweep.
"""

from __future__ import annotations

import json
import logging
import re
import textwrap
from typing import TYPE_CHECKING, Any

from minions.agents.roster import build_named_agent
from minions.cost import clear_attribution, set_attribution
from minions.models.roles import Role

if TYPE_CHECKING:
    from minions.crews.engineer_runs_store import (
        EngineerRunRecord,
        PRReviewerAssignment,
    )
    from minions.models.decision import Decision
    from minions.scheduled.pr_review_loop import StructuredReview

logger = logging.getLogger(__name__)

# Cap the diff context — large PRs get truncated but stay reviewable.
MAX_DIFF_CHARS = 12000
MAX_PATCH_CHARS_PER_FILE = 4000
MAX_COMMENTS = 8
MAX_COMMENT_CHARS = 1500


_ROLE_TO_CREW_ROLE: dict[str, Role] = {
    "ttl": Role.TTL,
    "qa_engineer": Role.QA_ENGINEER,
    "security_champion": Role.SECURITY_CHAMPION,
    "peer_engineer": Role.ENGINEER,
}


def run_pr_review(
    *,
    role: str,
    decision: Decision,
    record: EngineerRunRecord,
    reviewer: PRReviewerAssignment,
    pr_files: list[dict[str, Any]],
    prior_comments: list[dict[str, Any]],
    ci_conclusion: str | None,
    ci_details_url: str | None,
    api_key: str | None,
    repo_files: list[str] | None = None,
    extra_violations: list[str] | None = None,
) -> StructuredReview:
    """Produce a real reviewer's verdict by reading the diff + prior comments.

    Stub-fallback contract: if ``api_key`` is None OR anything blows up
    during the LLM call, returns the legacy deterministic review so the
    review sweep itself never crashes.

    When ``repo_files`` is provided (the repo tree on the default
    branch), added documentation claims are verified against it and an
    ``approve`` is downgraded to ``request_changes`` if any claim is
    unverifiable — on every path, stub included. When it is None (the
    caller could not fetch the tree), the claim check is skipped
    rather than guessing.
    """
    from minions.scheduled.pr_review_loop import StructuredReview as _SRModel
    from minions.scheduled.pr_review_loop import _default_review_builder as _stub

    violations = find_unverifiable_claims(pr_files, repo_files) if repo_files is not None else []
    # Deterministic checks the caller ran (beta R7: doc examples vs exports).
    violations = [*violations, *(extra_violations or [])]

    if api_key is None:
        return _apply_claim_guard(
            _stub(decision, record, reviewer, ci_conclusion, ci_details_url), violations
        )

    crew_role = _ROLE_TO_CREW_ROLE.get(role)
    if crew_role is None:
        return _apply_claim_guard(
            _stub(decision, record, reviewer, ci_conclusion, ci_details_url), violations
        )

    try:
        from crewai import Crew, Process, Task

        from minions.crews.factory import make_crewai_agent

        minion = build_named_agent(
            crew_role,
            project=decision.project,
            manifest=None,
        )
        agent = make_crewai_agent(minion, api_key=api_key, max_tokens=2000)

        description = _prompt(
            role=role,
            decision=decision,
            record=record,
            pr_files=pr_files,
            prior_comments=prior_comments,
            ci_conclusion=ci_conclusion,
            ci_details_url=ci_details_url,
            repo_files=repo_files,
            claim_violations=violations,
        )
        task = Task(
            description=description,
            agent=agent,
            expected_output=(
                "A StructuredReview JSON with role, verdict "
                "(approve|request_changes|comment), summary, body."
            ),
            output_pydantic=_SRModel,
        )
        crew = Crew(
            agents=[agent],
            tasks=[task],
            process=Process.sequential,
            verbose=False,
        )
        # Without attribution the review's cost was logged with no project
        # and escaped the project's budget and sandbox limit (#166).
        set_attribution(
            project=record.project or decision.project,
            decision_id=record.decision_id,
            role=f"pr_reviewer:{role}",
            tenant_id=record.tenant_id,
            founder=record.tenant_id is None,
        )
        try:
            result = crew.kickoff()
        finally:
            clear_attribution()
    except Exception:  # noqa: BLE001
        logger.warning(
            "pr_reviewer (%s) LLM dispatch failed; falling back to stub",
            role,
            exc_info=True,
        )
        return _apply_claim_guard(
            _stub(decision, record, reviewer, ci_conclusion, ci_details_url), violations
        )

    parsed = getattr(result, "pydantic", None)
    if isinstance(parsed, _SRModel):
        return _apply_claim_guard(_ensure_role(parsed, role), violations)

    loose = _parse_loose(str(result), role)
    if loose is not None:
        return _apply_claim_guard(loose, violations)

    logger.warning(
        "pr_reviewer (%s) output unparseable; falling back to stub",
        role,
    )
    return _apply_claim_guard(
        _stub(decision, record, reviewer, ci_conclusion, ci_details_url), violations
    )


def _ensure_role(review: StructuredReview, role: str) -> StructuredReview:
    """LLMs sometimes ignore the role field. Pin it back to what we asked for."""
    if review.role != role:
        review = review.model_copy(update={"role": role})
    return review


# ---------------------------------------------------------------------------
# Deterministic claim check (issue #234).
#
# Documentation a PR adds makes factual claims about the repo: files it
# links to, paths it references, commands it tells readers to run, CI it
# says exists. Those claims are checkable without an LLM — the merged
# tree either contains the file or it doesn't. Only documentation files
# are scanned (that is where reader-facing claims live, and it keeps
# code strings/comments from false-positiving).
# ---------------------------------------------------------------------------

_DOC_EXTS = {"md", "markdown", "rst", "txt", "adoc"}
_PATH_EXTS = {
    "md",
    "markdown",
    "rst",
    "txt",
    "adoc",
    "json",
    "toml",
    "yaml",
    "yml",
    "lock",
    "sh",
    "py",
    "js",
    "ts",
    "tsx",
    "jsx",
    "html",
    "css",
    "xml",
    "cfg",
    "ini",
}
_MAX_VIOLATIONS = 10

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")
_BACKTICK_PATH_RE = re.compile(r"`([\w./-]+\.[A-Za-z0-9]{1,6})`")
_PKG_CMD_RE = re.compile(r"\b(npm|yarn|pnpm)\s+(install|ci|run|test|start|exec|x)\b")
_WORKFLOW_REF_RE = re.compile(r"actions/workflows/([\w.-]+)")
# #290: prose claims about infrastructure, checked against the merged tree
# and the default branch's protection. Disclosures ("there is no CI yet")
# are true and pass; "provisional until CI lands" is not written as fact.
_CI_TERM_RE = re.compile(
    r"\b(?:CI|continuous integration|GitHub Actions|status checks?|required checks?|"
    r"workflow runs?|CI pipeline|build pipeline)\b",
    re.IGNORECASE,
)
_CI_ASSERT_RE = re.compile(
    r"\b(?:runs?|ran|passes|passing|green|verif(?:y|ies|ied)|enforce[sd]?|enforcing|"
    r"required|requires|blocks?|gates?|configured|set up|live|triggered|on every)\b",
    re.IGNORECASE,
)
_PROTECTION_RE = re.compile(
    r"\b(?:branch protection|protected branch|(?:main|master|default branch) is protected|"
    r"required reviewers?|requires? (?:an? )?(?:approving )?(?:review|approval)s? before merg)",
    re.IGNORECASE,
)
_DISCLOSURE_RE = re.compile(
    r"\bno (?:CI|continuous integration|workflows?|branch protection|status checks?|"
    r"required checks?)\b"
    r"|\b(?:not|isn't|aren't|is not|are not)\s+(?:yet\s+)?(?:configured|set up|enabled|"
    r"protected|running|in place|live)\b"
    r"|\bwithout (?:CI|branch protection|status checks)\b"
    r"|\b(?:will be|to be|needs to be) (?:added|configured|set up|enabled|turned on)\b"
    r"|\b(?:planned|TODO|not yet)\b"
    r"|\bonce\b.{0,60}\b(?:lands|is added|exists|is set up|is configured)\b",
    re.IGNORECASE,
)
_PIP_REQ_RE = re.compile(r"\bpip3? install -r ([\w./-]+)")
_PY_TOOL_RE = re.compile(r"\b(poetry|uv)\s+(install|run|sync|add)\b")
_MAKE_RE = re.compile(r"(?:^|[`$\s])make\s+[a-z][\w-]*")
_COMPOSE_RE = re.compile(r"\bdocker(?:-compose| compose)\b")
_DOCKER_BUILD_RE = re.compile(r"\bdocker build\b")
_COMPOSE_FILES = ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml")


def _is_doc_file(filename: str) -> bool:
    return filename.rsplit(".", 1)[-1].lower() in _DOC_EXTS if "." in filename else False


def _added_lines(patch: str) -> list[str]:
    return [
        line[1:]
        for line in patch.splitlines()
        if line.startswith("+") and not line.startswith("+++")
    ]


# Directories a build writes and git ignores. A doc may name a file in one
# (``dist/index.js``) when the repo has something that builds it; the file
# can't be in the tree, so its absence proves nothing (ts-tally, Dec 25).
_BUILD_OUTPUT_DIRS = frozenset({"dist", "build", "out", "target"})
_BUILD_MANIFESTS = frozenset(
    {"package.json", "tsconfig.json", "pyproject.toml", "setup.py", "Cargo.toml", "go.mod"}
)
# TypeScript sources are imported by their compiled name: ``./index.js`` in
# an ESM TypeScript repo means ``index.ts``.
_COMPILED_FROM: dict[str, tuple[str, ...]] = {
    ".js": (".ts", ".tsx"),
    ".jsx": (".tsx",),
    ".mjs": (".mts",),
    ".cjs": (".cts",),
    ".d.ts": (".ts", ".tsx"),
}


def _compiled_sources(path: str) -> list[str]:
    for ext in sorted(_COMPILED_FROM, key=len, reverse=True):
        if path.endswith(ext):
            stem = path[: -len(ext)]
            return [stem + src for src in _COMPILED_FROM[ext]]
    return []


def _is_build_output(target: str, merged: set[str]) -> bool:
    top = target.split("/", 1)[0]
    if "/" not in target or top not in _BUILD_OUTPUT_DIRS:
        return False
    if any(m.startswith(top + "/") for m in merged):
        return False  # the directory is tracked, so a missing file is missing
    return any(m.rsplit("/", 1)[-1] in _BUILD_MANIFESTS for m in merged)


def _path_exists(target: str, src_dir: str, merged: set[str]) -> bool:
    candidates = {target}
    if src_dir:
        candidates.add(f"{src_dir}/{target}")
    if candidates & merged:
        return True
    if any(_is_build_output(c, merged) for c in candidates):
        return True
    return any(src in merged for c in candidates for src in _compiled_sources(c))


def find_unverifiable_claims(
    pr_files: list[dict[str, Any]],
    repo_files: list[str],
    *,
    branch_protected: bool | None = None,
    branch: str = "main",
) -> list[str]:
    """Return human-readable claims in added docs that the repo contradicts.

    ``repo_files`` is the tree on the default branch; the tree checked
    is that plus every file this PR adds or modifies (minus removals),
    i.e. the repo as it would look if the PR merged. ``branch_protected``
    is GitHub's ``protected`` flag for ``branch``; None (unknown) skips
    the branch-protection check.
    """
    from minions.autonomy.risk import changed_paths

    merged: set[str] = set(repo_files)
    for f in pr_files:
        if f.get("status") == "removed":
            continue
        # Both paths of a rename count as existing: the destination is
        # where the file now lives, and a renamed doc's old path still
        # counts as existing for the doc-link check.
        for name in changed_paths(f):
            merged.add(name)

    violations: list[str] = []
    seen: set[str] = set()

    def flag(message: str) -> None:
        if message not in seen and len(violations) < _MAX_VIOLATIONS:
            seen.add(message)
            violations.append(message)

    for f in pr_files:
        src = f.get("filename") or ""
        if not _is_doc_file(src):
            continue
        patch = f.get("patch")
        if not isinstance(patch, str) or not patch:
            continue
        src_dir = src.rsplit("/", 1)[0] if "/" in src else ""

        for line in _added_lines(patch):
            for raw_target in _LINK_RE.findall(line):
                target = raw_target.strip().strip("<>")
                if not target or target.startswith(
                    ("http://", "https://", "mailto:", "#", "//", "data:")
                ):
                    continue
                target = target.split("#")[0].split("?")[0]
                if target.startswith("./"):
                    target = target[2:]
                if target and not _path_exists(target, src_dir, merged):
                    flag(
                        f"`{src}` links to `{target}`, which does not exist "
                        "in the repo and is not added by this PR"
                    )
            for token in _BACKTICK_PATH_RE.findall(line):
                ext = token.rsplit(".", 1)[-1].lower()
                if ext not in _PATH_EXTS:
                    continue
                if "/" not in token and ext not in {
                    "md",
                    "markdown",
                    "json",
                    "toml",
                    "yaml",
                    "yml",
                    "txt",
                }:
                    continue
                target = token[2:] if token.startswith("./") else token
                if not _path_exists(target, src_dir, merged):
                    flag(
                        f"`{src}` references `{target}`, which does not exist "
                        "in the repo and is not added by this PR"
                    )
            cmd = _PKG_CMD_RE.search(line)
            if cmd and "package.json" not in merged:
                flag(
                    f"`{src}` tells readers to run `{cmd.group(0)}`, but the "
                    "repo has no package.json"
                )
            for workflow in _WORKFLOW_REF_RE.findall(line):
                if f".github/workflows/{workflow}" not in merged:
                    flag(
                        f"`{src}` references workflow `{workflow}`, but "
                        f".github/workflows/{workflow} does not exist in the repo"
                    )
            for message in _infrastructure_claims(line, src, merged, branch_protected, branch):
                flag(message)
    return violations


def _has_ci(merged: set[str]) -> bool:
    return any(p.startswith(".github/workflows/") and p.endswith((".yml", ".yaml")) for p in merged)


def _infrastructure_claims(
    line: str, src: str, merged: set[str], branch_protected: bool | None, branch: str
) -> list[str]:
    """CI, branch protection and tooling a doc line states as fact (#290)."""
    out: list[str] = []
    disclosed = bool(_DISCLOSURE_RE.search(line))
    if (
        not disclosed
        and not _has_ci(merged)
        and _CI_TERM_RE.search(line)
        and _CI_ASSERT_RE.search(line)
    ):
        out.append(
            f"`{src}` describes CI as running, but the repo has no CI workflow "
            "(.github/workflows is empty) and this PR adds none"
        )
    if not disclosed and branch_protected is False and _PROTECTION_RE.search(line):
        out.append(
            f"`{src}` says `{branch}` is protected, but GitHub reports it has no branch protection"
        )
    m = _PIP_REQ_RE.search(line)
    if m and not _path_exists(m.group(1).removeprefix("./"), "", merged):
        out.append(f"`{src}` tells readers to run `{m.group(0)}`, but {m.group(1)} does not exist")
    m2 = _PY_TOOL_RE.search(line)
    if m2 and "pyproject.toml" not in merged:
        out.append(
            f"`{src}` tells readers to run `{m2.group(0)}`, but the repo has no pyproject.toml"
        )
    if _MAKE_RE.search(line) and "Makefile" not in merged:
        out.append(f"`{src}` tells readers to run `make`, but the repo has no Makefile")
    if _COMPOSE_RE.search(line) and not any(f in merged for f in _COMPOSE_FILES):
        out.append(f"`{src}` uses Docker Compose, but the repo has no compose file")
    if _DOCKER_BUILD_RE.search(line) and "Dockerfile" not in merged:
        out.append(f"`{src}` tells readers to run `docker build`, but the repo has no Dockerfile")
    return out


def _apply_claim_guard(review: StructuredReview, violations: list[str]) -> StructuredReview:
    """An approve never survives a failed claim check."""
    if not violations or review.verdict != "approve":
        return review
    cited = "; ".join(violations)
    body = (
        review.body + "\n\n**Automated claim check** — this PR states things that are not "
        "true of the repo:\n"
        + "\n".join(f"- {v}" for v in violations)
        + "\n\nFix the claims (or add the missing files) before this can be approved."
    )
    return review.model_copy(
        update={
            "verdict": "request_changes",
            "summary": f"Automated claim check failed: {cited}",
            "body": body,
        }
    )


def _parse_loose(text: str, role: str) -> StructuredReview | None:
    from minions.scheduled.pr_review_loop import StructuredReview as _SRModel

    block = _find_json_object(text)
    if block is None:
        return None
    try:
        payload = json.loads(block)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    payload.setdefault("role", role)
    try:
        return _SRModel.model_validate(payload)
    except (TypeError, ValueError):
        return None


_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


def _find_json_object(text: str) -> str | None:
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fenced:
        return fenced.group(1)
    m = _JSON_OBJECT.search(text)
    return m.group(0) if m else None


# ---------------------------------------------------------------------------
# Prompt construction.
# ---------------------------------------------------------------------------


_ROLE_FRAMING: dict[str, str] = {
    "ttl": (
        "Tech Team Lead. Care about: scope creep, missing tests for "
        "behavioral changes, hidden breaking changes, risky patterns."
    ),
    "qa_engineer": (
        "QA Engineer. Care about: test coverage for the change, edge cases, regression risk."
    ),
    "security_champion": (
        "Security Champion. Care about: secret handling, auth changes, "
        "input validation, dependency risk."
    ),
    "peer_engineer": (
        "fellow engineer on this team (peer review). Care about: whether the code "
        "does what the plan says, readability, duplication, and fit with the codebase."
    ),
}


def _prompt(
    *,
    role: str,
    decision: Decision,
    record: EngineerRunRecord,
    pr_files: list[dict[str, Any]],
    prior_comments: list[dict[str, Any]],
    ci_conclusion: str | None,
    ci_details_url: str | None,
    repo_files: list[str] | None = None,
    claim_violations: list[str] | None = None,
) -> str:
    framing = _ROLE_FRAMING.get(role, "Senior reviewer.")
    diff_block = _render_diff(pr_files)
    comments_block = _render_comments(prior_comments)
    if claim_violations:
        claims_block = "FAILED — unverifiable claims found:\n" + "\n".join(
            f"- {v}" for v in claim_violations
        )
    elif repo_files is not None:
        claims_block = (
            "passed — every referenced file/command checked out, and every "
            "import in a changed doc example exists in the code"
        )
    else:
        claims_block = "not run — repo tree unavailable"
    if repo_files is None:
        tree_block = "(repo tree unavailable — judge claims from the diff only)"
    elif len(repo_files) > 150:
        tree_block = "\n".join(repo_files[:150]) + f"\n…(and {len(repo_files) - 150} more)"
    else:
        tree_block = "\n".join(repo_files) if repo_files else "(empty repo)"
    ci_line = (
        f"ci_conclusion={ci_conclusion} ({ci_details_url})"
        if ci_conclusion is not None
        else "ci_conclusion=UNKNOWN (no GitHub check status visible to us)"
    )
    plan_excerpt = (decision.diff_or_plan or "(no plan attached)")[:2000]

    return textwrap.dedent(
        f"""\
        You are the {framing} reviewing a PR. Your job is NOT to rubber-stamp.

        ## Hard rules (must follow)
        1. If a prior review comment raised a SPECIFIC concern AND the diff
           below does NOT address it, your verdict MUST be `request_changes`.
           Cite the unaddressed concern verbatim in your summary.
        2. If `ci_conclusion=UNKNOWN`, your verdict MUST be `comment` (NOT
           approve). Say in the summary that checks aren't visible.
        3. `approve` is only allowed when (a) the diff is concretely safe
           for your area AND (b) you can name at least one filename from
           the diff in your summary AND (c) prior concerns are addressed
           or absent.
        4. Verify every factual claim the PR makes about the repo (files,
           commands, CI, links) against the Repo ground truth below. A
           claim that is not true of the repo — or cannot be verified
           from it — must be flagged, never approved past. If the
           Automated claim check below lists ANY violation, your verdict
           MUST be `request_changes` and you must cite the violations.
        5. A prior review comment is a claim, not a fact. What a file
           exports or contains is decided by the code (the diff, the Repo
           ground truth and the Automated claim check), never by an earlier
           review or crew note: those can describe another PR's branch.
           If the code contradicts a prior concern, say the concern was
           wrong and why, and do not block on it.

        ## Output
        Return a JSON object exactly matching this shape:
        {{
          "role": "{role}",
          "verdict": "approve" | "request_changes" | "comment",
          "summary": "<1-3 sentences naming specific files / concerns>",
          "body":    "<markdown comment to post on the PR>",
          "design_question": null | "<one design choice the Principal Engineer should settle>"
        }}
        Set `design_question` only for a real design choice (structure, an
        interface, an approach) that you cannot settle from the plan; it goes
        to the Principal Engineer. Leave it null otherwise.

        ## Decision (intent)
        Project: {decision.project}
        Type:    {decision.type.value}
        Risk:    {decision.risk}
        Summary: {decision.summary}

        Plan excerpt:
        {plan_excerpt}

        ## CI status
        {ci_line}

        ## Automated claim check (deterministic, run in code)
        {claims_block}

        ## Repo ground truth (files on the default branch)
        {tree_block}

        ## Prior review comments (most recent last)
        {comments_block}

        ## Diff (files + patches; long patches truncated)
        {diff_block}
        """
    )


def _render_diff(pr_files: list[dict[str, Any]]) -> str:
    if not pr_files:
        return "(no files reported by the PR API)"
    out: list[str] = []
    used = 0
    for f in pr_files:
        filename = f.get("filename") or "?"
        status = f.get("status") or "?"
        adds = f.get("additions") or 0
        dels = f.get("deletions") or 0
        patch = f.get("patch") or "(binary or empty patch)"
        if isinstance(patch, str) and len(patch) > MAX_PATCH_CHARS_PER_FILE:
            patch = patch[:MAX_PATCH_CHARS_PER_FILE] + "\n…(patch truncated)"
        block = f"### `{filename}` ({status}, +{adds}/-{dels})\n```diff\n{patch}\n```\n"
        if used + len(block) > MAX_DIFF_CHARS:
            out.append("…(remaining files omitted to fit context)")
            break
        out.append(block)
        used += len(block)
    return "\n".join(out)


def _render_comments(comments: list[dict[str, Any]]) -> str:
    if not comments:
        return "(no prior review comments)"
    out: list[str] = []
    for c in comments[-MAX_COMMENTS:]:
        body = (c.get("body") or "").strip()
        if len(body) > MAX_COMMENT_CHARS:
            body = body[:MAX_COMMENT_CHARS] + "…(truncated)"
        out.append(f"--- {c.get('user', '?')} @ {c.get('created_at', '?')} ---\n{body}")
    return "\n\n".join(out)


__all__ = ["find_unverifiable_claims", "run_pr_review"]
