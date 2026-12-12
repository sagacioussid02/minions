"""Check a sprint plan against the repo's current facts (#299, design D2).

Deterministic: no LLM. Three checks per plan item, over its title,
rationale, acceptance criteria and subtasks:

- **References.** An item that plans to act on an issue that is already
  closed, or treats a merged PR as pending, or names an ``#N`` that doesn't
  exist. A bare mention ("builds on #4") passes.
- **Stack.** Tooling from a stack the repo isn't (npm on a Python repo).
  Adding a manifest for the repo's own stack is fine.
- **CI.** Claims that CI exists, passes or gates merges when the repo has
  no CI workflow. Adding one is fine.

The planning crew feeds violations into its one corrective Manager retry,
then drops what still violates.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import ProjectProfile

RefState = Literal["open_issue", "closed_issue", "open_pr", "merged_pr", "closed_pr", "missing"]
# number -> state, or None when it can't be read (unknown is never a violation)
RefLookup = Callable[[int], RefState | None]

SECTIONS: tuple[str, ...] = ("features", "bugs", "tech_debt", "ops", "docs")
MAX_LOOKUPS = 10  # GitHub reads per plan, for numbers the profile doesn't know

_REF = re.compile(r"(?<![\w/])(?:(PR|pull request)\s*)?#(\d{1,6})\b", re.IGNORECASE)
_SENTENCE = re.compile(r"(?<=[.!?;\n])\s+")
# Planning to do the work the ref names.
_ACTS = re.compile(
    r"\b(?:close[sd]?|closing|fix(?:es|ed)?|resolve[sd]?|ship|finish|complete|"
    r"implement|land|address|tackle|deliver|merge|reopen)\b",
    re.IGNORECASE,
)
# Mentioning done work as history, not as the plan.
_HISTORY = re.compile(
    r"\b(?:already|was|were|previously|earlier|follow[- ]up|builds? on|"
    r"(?:closed|merged|shipped|landed|completed) (?:in|by|via|on))\b",
    re.IGNORECASE,
)

_STACK_TERMS: dict[str, tuple[str, ...]] = {
    "node": ("npm", "npx", "package.json", "package-lock.json", "node_modules", "yarn",
             "pnpm", "jest", "vitest", "eslint", "setup-node", "nvm"),
    "python": ("pip install", "pytest", "pyproject.toml", "requirements.txt", "poetry",
               "setup-python", "virtualenv", "tox"),
    "go": ("go.mod", "go test", "go build", "setup-go", "golangci"),
    "rust": ("cargo", "Cargo.toml", "clippy", "rustup"),
    "ruby": ("Gemfile", "bundle exec", "rspec", "rubocop"),
}  # fmt: skip

_CI = re.compile(
    r"\b(?:CI|GitHub Actions|status checks?|workflow (?:files?|runs?)|build pipeline)\b"
    r"|\.github/workflows",
    re.IGNORECASE,
)
_CI_EXISTS = re.compile(
    r"\b(?:live|green|passing|passes|running|already|existing|enforce[sd]?|enforcing|"
    r"required (?:status )?checks?|gate[sd]?|confirm(?:ed|s)?|verif(?:y|ied|ies))\b",
    re.IGNORECASE,
)
_CI_ADDS = re.compile(
    r"\b(?:add(?:s|ing)?|create[sd]?|creating|set(?:s|ting)? up|introduce[sd]?|"
    r"write|writes|bootstrap|first)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Violation:
    section: str
    index: int
    title: str
    reason: str

    def __str__(self) -> str:
        return f'item "{self.title}": {self.reason}'


def _texts(item: PlanItem) -> list[str]:
    out = [item.title, item.rationale, item.acceptance_criteria]
    for sub in item.subtasks:
        out.extend(_texts(sub))
    return [t for t in out if t]


def _sentences(item: PlanItem) -> list[str]:
    return [s for t in _texts(item) for s in _SENTENCE.split(t) if s.strip()]


def _known_states(profile: ProjectProfile) -> dict[int, RefState]:
    known: dict[int, RefState] = {}
    for i in profile.open_issues:
        known[i.number] = "open_issue"
    for done in profile.recently_closed:
        known[done.number] = "closed_issue"
    for pr in profile.recently_merged:
        known[pr.number] = "merged_pr"
    return known


class _Refs:
    """Resolves #N: the profile first, then at most MAX_LOOKUPS GitHub reads."""

    def __init__(self, profile: ProjectProfile, lookup: RefLookup | None) -> None:
        self.known = _known_states(profile) if profile.github_facts else {}
        self.lookup = lookup if profile.github_facts else None
        self.reads = 0

    def state(self, n: int) -> RefState | None:
        if n in self.known:
            return self.known[n]
        if self.lookup is None or self.reads >= MAX_LOOKUPS:
            return None
        self.reads += 1
        try:
            state = self.lookup(n)
        except Exception:  # noqa: BLE001 - unknown, never a violation
            state = None
        if state is not None:
            self.known[n] = state
        return state


def _ref_reason(sentence: str, in_title: bool, n: int, state: RefState | None) -> str | None:
    if state == "missing":
        return f"#{n} doesn't exist in the repo"
    if state not in ("closed_issue", "merged_pr", "closed_pr"):
        return None
    if _HISTORY.search(sentence) or not (in_title or _ACTS.search(sentence)):
        return None
    return {
        "closed_issue": f"plans work on #{n}, which is already closed",
        "merged_pr": f"treats PR #{n} as pending, but it is already merged",
        "closed_pr": f"plans work on PR #{n}, which was closed without merging",
    }[state]


def _term(text: str, term: str) -> bool:
    return re.search(rf"(?<![\w.-]){re.escape(term)}(?![\w-])", text, re.IGNORECASE) is not None


def item_violations(item: PlanItem, profile: ProjectProfile, refs: _Refs) -> list[str]:
    reasons: list[str] = []
    title_refs = {int(m.group(2)) for m in _REF.finditer(item.title)}
    for sentence in _sentences(item):
        for m in _REF.finditer(sentence):
            n = int(m.group(2))
            why = _ref_reason(sentence, n in title_refs, n, refs.state(n))
            if why and why not in reasons:
                reasons.append(why)

    text = "\n".join(_texts(item))
    own = set(profile.stack.kinds)
    if own:
        for stack, terms in _STACK_TERMS.items():
            if stack in own:
                continue
            hits = [t for t in terms if _term(text, t)]
            if hits:
                reasons.append(
                    f"uses {', '.join(hits[:3])} ({stack}), but this repo is "
                    f"{'/'.join(profile.stack.kinds)}"
                )

    sentences = _sentences(item)
    adds_ci = any(_CI.search(s) and _CI_ADDS.search(s) for s in sentences)
    if not profile.has_ci and not adds_ci:
        # An item that adds CI may say "done when the run is green".
        for sentence in sentences:
            if (
                _CI.search(sentence)
                and _CI_EXISTS.search(sentence)
                and not _CI_ADDS.search(sentence)
            ):
                reasons.append("assumes CI exists, but the repo has no CI workflow")
                break
    return reasons


def grounding_violations(
    plan: StructuredSprintPlan, profile: ProjectProfile, lookup: RefLookup | None = None
) -> list[Violation]:
    refs = _Refs(profile, lookup)
    out: list[Violation] = []
    for section in SECTIONS:
        for i, item in enumerate(getattr(plan, section)):
            for reason in item_violations(item, profile, refs):
                out.append(Violation(section, i, item.title, reason))
    return out


def drop_ungrounded(
    plan: StructuredSprintPlan, violations: list[Violation]
) -> tuple[StructuredSprintPlan, list[str]]:
    """The plan without the violating items, and a line per dropped item."""
    bad: dict[tuple[str, int], list[str]] = {}
    for v in violations:
        bad.setdefault((v.section, v.index), []).append(v.reason)
    if not bad:
        return plan, []
    update: dict[str, list[PlanItem]] = {}
    dropped: list[str] = []
    for section in SECTIONS:
        keep: list[PlanItem] = []
        for i, item in enumerate(getattr(plan, section)):
            reasons = bad.get((section, i))
            if reasons:
                dropped.append(f'"{item.title}" ({"; ".join(reasons)})')
            else:
                keep.append(item)
        update[section] = keep
    return plan.model_copy(update=update), dropped


# ---- small repos (#299 D4) -----------------------------------------------------

_FILE_EXTS = (
    "md|markdown|rst|txt|py|js|jsx|ts|tsx|mjs|cjs|json|ya?ml|toml|ini|cfg|lock|sh|html|css|"
    "scss|go|rs|rb|java|kt|swift|c|cc|cpp|h|hpp|cs|sql|xml|env\\.example"
)
_NAMES_FILE = re.compile(
    rf"(?<![\w@])(?:[\w.-]+/)*[\w-]+\.(?:{_FILE_EXTS})\b"  # hello.py, docs/setup.md
    r"|(?<![\w])\.(?:github|gitignore|editorconfig|gitattributes|nvmrc|python-version)\b"
    r"|\b(?:README|LICENSE|CHANGELOG|CONTRIBUTING|Makefile|Dockerfile|Procfile)\b",
    re.IGNORECASE,
)


def small_repo_violations(plan: StructuredSprintPlan) -> list[Violation]:
    """On a small repo every item names the file it changes; vague items
    are how invented work gets in."""
    out: list[Violation] = []
    for section in SECTIONS:
        for i, item in enumerate(getattr(plan, section)):
            if not any(_NAMES_FILE.search(t) for t in _texts(item)):
                out.append(Violation(section, i, item.title, "names no file it changes"))
    return out


def cap_items(plan: StructuredSprintPlan, cap: int) -> tuple[StructuredSprintPlan, list[str]]:
    """Keep the first ``cap`` items in section order; name the rest."""
    kept = 0
    update: dict[str, list[PlanItem]] = {}
    dropped: list[str] = []
    for section in SECTIONS:
        keep: list[PlanItem] = []
        for item in getattr(plan, section):
            if kept < cap:
                keep.append(item)
                kept += 1
            else:
                dropped.append(f'"{item.title}" (over the {cap}-item cap for a small repo)')
        update[section] = keep
    return (plan.model_copy(update=update), dropped) if dropped else (plan, [])
