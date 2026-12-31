"""Working agreement readers (openspec dossier-at-onboarding D3).

How a project's code moves (which branch pull requests target, what
protects it, where production deploys from, what CONTRIBUTING asks, and how
changes travel between long-lived branches), read deterministically from
the repo and GitHub. No model is involved: the discoverer's branching
section may only restate these, and the verifier rejects a branching claim
with no matching agreement (D3, task 3).

Each agreement is ``stated`` (the repo or GitHub says so in so many words)
or ``inferred`` (a pattern in the history), and carries its evidence as a
citation the verifier can check (D4):

* ``path:start-end``: lines in the repo;
* ``branch-protection:<branch>``: GitHub's branch protection;
* ``commits:<from>-><to>``: merges counted in the recent history;
* ``github:default-branch``: the repo's settings.

The readers take what they need as arguments: the repo root, the default
branch, the protection as GitHub returned it, and recent merge subjects, so
they are pure and testable from fixtures. ``read_working_agreements`` runs
them all; the analysis fetches the GitHub parts.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

AgreementKind = Literal["stated", "inferred"]
Topic = Literal["default_branch", "protection", "deploy", "contributing", "merge_pattern"]

# A merge pattern needs this many merges between the same two branches.
MIN_MERGES = 3
# At most this many CONTRIBUTING / template lines are quoted.
MAX_RULES = 8


@dataclass(frozen=True)
class WorkingAgreement:
    text: str
    kind: AgreementKind
    evidence: str
    topic: Topic

    def render(self) -> str:
        """One line for the dossier, "(inferred)" when it is."""
        mark = " (inferred)" if self.kind == "inferred" else ""
        return f"{self.text}{mark} [{self.evidence}]"

    def render_cited(self) -> str:
        """The dossier line: the claim, "(inferred)" when it is, then its
        citation in backticks so the verifier can check it (D4)."""
        mark = " (inferred)" if self.kind == "inferred" else ""
        return f"{self.text}{mark} (`{self.evidence}`)"


@dataclass(frozen=True)
class Protection:
    """The parts of GitHub's branch protection the dossier states."""

    required_reviews: int = 0
    required_checks: tuple[str, ...] = ()
    linear_history: bool = False
    code_owner_reviews: bool = False

    @classmethod
    def from_api(cls, body: dict[str, Any] | None) -> Protection | None:
        """Parse ``GET /repos/{repo}/branches/{branch}/protection``."""
        if not body:
            return None
        reviews = body.get("required_pull_request_reviews") or {}
        checks = body.get("required_status_checks") or {}
        names = [c.get("context") for c in checks.get("checks") or [] if c.get("context")]
        names = names or list(checks.get("contexts") or [])
        return cls(
            required_reviews=int(reviews.get("required_approving_review_count") or 0),
            required_checks=tuple(sorted({str(n) for n in names})),
            linear_history=bool((body.get("required_linear_history") or {}).get("enabled")),
            code_owner_reviews=bool(reviews.get("require_code_owner_reviews")),
        )


# ---- the readers ------------------------------------------------------------------


def default_branch_agreement(default_branch: str) -> WorkingAgreement:
    return WorkingAgreement(
        text=f"Pull requests target `{default_branch}`",
        kind="stated",
        evidence="github:default-branch",
        topic="default_branch",
    )


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def protection_agreements(branch: str, protection: Protection | None) -> list[WorkingAgreement]:
    if protection is None:
        return []
    needs: list[str] = []
    if protection.required_reviews:
        needs.append(_plural(protection.required_reviews, "approving review"))
    if protection.code_owner_reviews:
        needs.append("a code owner's review")
    if protection.required_checks:
        checks = ", ".join(f"`{c}`" for c in protection.required_checks)
        needs.append(f"{checks} to pass")
    if protection.linear_history:
        needs.append("a linear history")
    text = (
        f"`{branch}` is protected and requires " + _join(needs)
        if needs
        else f"`{branch}` is protected"
    )
    return [
        WorkingAgreement(
            text=text, kind="stated", evidence=f"branch-protection:{branch}", topic="protection"
        )
    ]


def _join(items: list[str]) -> str:
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


DEPLOY_RE = re.compile(
    r"(deploy|vercel|netlify|flyctl|superfly|heroku|gh-pages|wrangler|firebase|"
    r"serverless|cdk |terraform apply|kubectl apply|helm upgrade|pages-artifact)",
    re.IGNORECASE,
)


def _workflow_trigger(doc: dict[Any, Any]) -> Any:
    # YAML 1.1 reads a bare ``on:`` key as True.
    return doc.get("on", doc.get(True))


def _push_branches(trigger: Any) -> list[str]:
    if not isinstance(trigger, dict):
        return []
    push = trigger.get("push")
    if not isinstance(push, dict):
        return []
    branches = push.get("branches")
    if isinstance(branches, str):
        return [branches]
    if isinstance(branches, list):
        return [str(b) for b in branches if isinstance(b, (str, int))]
    return []


def _deploys(doc: dict[Any, Any]) -> bool:
    for job_id, job in (doc.get("jobs") or {}).items():
        if not isinstance(job, dict):
            continue
        if DEPLOY_RE.search(str(job_id)) or DEPLOY_RE.search(str(job.get("name") or "")):
            return True
        if job.get("environment") and "prod" in str(job.get("environment")).lower():
            return True
        for step in job.get("steps") or []:
            if not isinstance(step, dict):
                continue
            blob = " ".join(str(step.get(k) or "") for k in ("uses", "run", "name"))
            if DEPLOY_RE.search(blob):
                return True
    return False


def _line_span(lines: list[str], branches: list[str]) -> tuple[int, int]:
    """1-based lines from the ``push:`` key to the last branch it names."""
    start = next((i for i, ln in enumerate(lines) if re.match(r"\s*push\s*:", ln)), 0)
    end = start
    for i in range(start, min(len(lines), start + 15)):
        if any(
            re.search(rf"(^|[\s\[,'\"-]){re.escape(b)}($|[\s\],'\"])", lines[i]) for b in branches
        ):
            end = i
    return start + 1, end + 1


def deploy_agreements(root: Path) -> list[WorkingAgreement]:
    out: list[WorkingAgreement] = []
    wf_dir = root / ".github" / "workflows"
    files = sorted([*wf_dir.glob("*.yml"), *wf_dir.glob("*.yaml")]) if wf_dir.is_dir() else []
    for path in files:
        try:
            text = path.read_text(encoding="utf-8")
            doc = yaml.safe_load(text)
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if not isinstance(doc, dict) or not _deploys(doc):
            continue
        branches = _push_branches(_workflow_trigger(doc))
        if not branches:
            continue
        start, end = _line_span(text.splitlines(), branches)
        names = " and ".join(f"`{b}`" for b in branches)
        out.append(
            WorkingAgreement(
                text=f"Production deploys from {names} ({path.name})",
                kind="stated",
                evidence=f"{path.relative_to(root).as_posix()}:{start}-{end}",
                topic="deploy",
            )
        )
    out.extend(_vercel_agreements(root))
    return out


def _vercel_agreements(root: Path) -> list[WorkingAgreement]:
    path = root / "vercel.json"
    try:
        text = path.read_text(encoding="utf-8")
        doc = json.loads(text)
    except (OSError, UnicodeDecodeError, ValueError):
        return []
    enabled = ((doc or {}).get("git") or {}).get("deploymentEnabled")
    if not isinstance(enabled, dict):
        return []
    lines = text.splitlines()
    out: list[WorkingAgreement] = []
    for branch, on in enabled.items():
        n = next((i + 1 for i, ln in enumerate(lines) if f'"{branch}"' in ln), 1)
        out.append(
            WorkingAgreement(
                text=f"Vercel deployments are {'on' if on else 'off'} for `{branch}`",
                kind="stated",
                evidence=f"vercel.json:{n}-{n}",
                topic="deploy",
            )
        )
    return out


CONTRIBUTING_FILES = (
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "docs/CONTRIBUTING.md",
    ".github/pull_request_template.md",
    ".github/PULL_REQUEST_TEMPLATE.md",
    "PULL_REQUEST_TEMPLATE.md",
)
RULE_RE = re.compile(
    r"\b(must|always|never|required|require[sd]?|do not|don't|squash|rebase|branch|"
    r"target|pull request|PR|review|sign[- ]off|changelog|conventional commits?)\b",
    re.IGNORECASE,
)


def _rule_text(line: str) -> str:
    text = re.sub(r"^\s*(?:[-*+]|\d+[.)]|>|- \[[ xX]\])\s*", "", line).strip()
    return re.sub(r"\s+", " ", text)


def contributing_agreements(root: Path) -> list[WorkingAgreement]:
    out: list[WorkingAgreement] = []
    for rel in CONTRIBUTING_FILES:
        path = root / rel
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        in_code = False
        for i, line in enumerate(lines, start=1):
            if line.lstrip().startswith("```"):
                in_code = not in_code
                continue
            if in_code or line.lstrip().startswith(("#", "<!--")):
                continue
            text = _rule_text(line)
            if len(text) < 12 or len(text) > 240 or not RULE_RE.search(text):
                continue
            out.append(
                WorkingAgreement(
                    text=f'{rel} says: "{text}"',
                    kind="stated",
                    evidence=f"{rel}:{i}-{i}",
                    topic="contributing",
                )
            )
            if len(out) >= MAX_RULES:
                return out
    return out


_MERGE_PATTERNS = (
    re.compile(
        r"^Merge (?:remote-tracking )?branch '(?:origin/)?(?P<src>[^']+)' into (?P<dst>\S+)"
    ),
    re.compile(r"^Merge branch '(?P<src>[^']+)'$"),
    re.compile(r"^Merge pull request #\d+ from [^/\s]+/(?P<src>\S+)"),
)


def parse_merge(subject: str, default_branch: str) -> tuple[str, str] | None:
    """(from, to) for a merge commit subject, or None. A subject that names
    no target merged into the branch the history was read from."""
    first = subject.strip().splitlines()[0] if subject.strip() else ""
    for pat in _MERGE_PATTERNS:
        m = pat.match(first)
        if m:
            groups = m.groupdict()
            return groups["src"], groups.get("dst") or default_branch
    return None


def count_merges(subjects: list[str], default_branch: str, src: str, dst: str) -> int:
    """How many of ``subjects`` merge ``src`` into ``dst`` (the D4 check for
    a ``commits:<from>-><to>`` citation)."""
    return sum(1 for s in subjects if parse_merge(s, default_branch) == (src, dst))


@dataclass
class MergeHistory:
    """Recent merge subjects per branch they were read from."""

    by_branch: dict[str, list[str]] = field(default_factory=dict)


def merge_pattern_agreements(history: MergeHistory) -> list[WorkingAgreement]:
    pairs: Counter[tuple[str, str]] = Counter()
    for branch, subjects in history.by_branch.items():
        for s in subjects:
            pair = parse_merge(s, branch)
            if pair is not None and pair[0] != pair[1]:
                pairs[pair] += 1
    out: list[WorkingAgreement] = []
    for (src, dst), n in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0])):
        if n < MIN_MERGES:
            continue
        out.append(
            WorkingAgreement(
                text=f"Changes reach `{dst}` by merging `{src}` into it ({n} recent merges)",
                kind="inferred",
                evidence=f"commits:{src}->{dst}",
                topic="merge_pattern",
            )
        )
    return out


def history_branches(root: Path, default_branch: str) -> list[str]:
    """Branches whose merge history to read: the default branch, then every
    branch a deploy workflow runs on (where a release flow shows up)."""
    out = [default_branch]
    for a in deploy_agreements(root):
        out.extend(b for b in re.findall(r"`([^`]+)`", a.text) if b not in out)
    return out


def read_working_agreements(
    root: Path,
    *,
    default_branch: str,
    protection: Protection | None = None,
    history: MergeHistory | None = None,
) -> list[WorkingAgreement]:
    """Every agreement, in the dossier's order."""
    return [
        default_branch_agreement(default_branch),
        *protection_agreements(default_branch, protection),
        *deploy_agreements(root),
        *contributing_agreements(root),
        *merge_pattern_agreements(history or MergeHistory()),
    ]
