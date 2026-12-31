"""Check a sprint plan against the repo's current facts (#299, design D2).

Deterministic: no LLM. Checks per plan item, over its title,
rationale, acceptance criteria and subtasks:

- **References.** An item that plans to act on an issue that is already
  closed, or treats a merged PR as pending, or names an ``#N`` that doesn't
  exist. A bare mention ("builds on #4") passes.
- **Stack.** Tooling from a stack the repo isn't (npm on a Python repo).
  Adding a manifest for the repo's own stack is fine.
- **CI.** Claims that CI exists, passes or gates merges when the repo has
  no CI workflow. Adding one is fine.
- **Prior sprints** (#328). Citing a sprint as an approval or decision
  ("per the Sprint 21 decision", "approval already on record from Sprint
  21") when that sprint shipped nothing (its PR closed unmerged), was
  rejected or is still pending.
- **File contents** (#328). "README.md says/decided X" where X is quoted or
  names a license: X must actually be in that file on the default branch.
- **Symbols** (work-orders-plan-gate D2). An item that relies on a symbol
  the default branch does not export and no item in the plan adds.
- **Executability** (work-orders-plan-gate D3). An item whose deliverable
  is on a path the engineer is forbidden to change, is a sign-off, or is
  pure verification with no recorded scope.

The last two also run over the plan's goal, risks and discussion (the
premise prose around the items), see ``premise_violations``.

The planning crew feeds violations into its one corrective Manager retry,
then drops what still violates.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal

from minions.crews.api_surface import go_exports, is_source_path, py_exports, ts_exports
from minions.crews.engineer import is_forbidden_path
from minions.models.sprint_plan import PlanItem, StructuredSprintPlan
from minions.onboarding.profile import ProjectProfile

# What became of a prior sprint, for citation checks (#328).
SprintFact = Literal["shipped", "in_progress", "not_started", "not_shipped", "rejected", "pending"]
# path -> the file's text on the default branch, or None when it can't be read
FileLookup = Callable[[str], str | None]

RefState = Literal["open_issue", "closed_issue", "open_pr", "merged_pr", "closed_pr", "missing"]
# number -> state, or None when it can't be read (unknown is never a violation)
RefLookup = Callable[[int], RefState | None]

# symbol name -> True (exists on the default branch), False (does not
# exist), or None when it can't be determined (unknown is never a violation)
SymbolLookup = Callable[[str], bool | None]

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

# "Sprint 21" cited as authority: approval, a decision, a selection on record.
_SPRINT = re.compile(r"\bsprint\s*#?\s*(\d{1,4})\b", re.IGNORECASE)
_AUTHORITY = re.compile(
    r"\b(?:approv\w*|decision(?:\s+record)?|decided|selected|selecting|selection|"
    r"signed[- ]off|sign[- ]off|on record|agreed|mandated|per)\b",
    re.IGNORECASE,
)
_UNCITABLE: dict[str, str] = {
    "not_shipped": "its PR was closed without merging, so nothing from it is on record",
    "rejected": "it was rejected",
    "pending": "it is still waiting for approval",
}

# "README.md says ..." / "the LICENSE decided ..." — a claim about a file's contents.
_FILE_CLAIM = re.compile(
    r"(?P<file>\b(?:README|LICENSE|CHANGELOG|CONTRIBUTING|SECURITY)(?:\.(?:md|txt|rst))?\b"
    r"|(?<![\w@/])(?:[\w.-]+/)*[\w-]+\.(?:md|markdown|rst|txt|toml|ya?ml|json|cfg|ini)\b)"
    r"[`'\"’]*(?:\s+(?:file|section))?\s+(?:already\s+|explicitly\s+|clearly\s+)?"
    r"(?P<verb>says|said|states|stated|decided|declares|declared|specifies|specified|lists|"
    r"listed|documents|documented|mentions|mentioned|names|named|selects|selected|reads|"
    r"records|recorded|claims|claimed|chose|chooses|picks|picked|uses)\b(?P<rest>[^.;\n]*)",
    re.IGNORECASE,
)
_QUOTED = re.compile(r"[\"“`']([^\"”`']{3,80})[\"”`']")
_LICENSES = (
    "MIT", "Apache", "GPL", "AGPL", "LGPL", "BSD", "MPL", "ISC", "Unlicense", "CC0",
    "CC-BY", "EPL", "Zlib", "Boost",
)  # fmt: skip
MAX_FILE_READS = 5
MAX_EXISTENCE_READS = 12  # #807: per plan, for the already-on-main check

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
    # #807 r2 (Dot): an advisory finding goes into the one corrective retry
    # (the Manager can switch create to modify, or pin real evidence), but
    # never drops an item, withdraws a proposal or fails a replan by itself.
    advisory: bool = False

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


# How far before ``#N`` an action verb still acts on it ("fix the crash in #12").
ACT_WINDOW = 40


def _ref_reason(
    sentence: str, in_title: bool, n: int, state: RefState | None, start: int | None = None
) -> str | None:
    if state == "missing":
        return f"#{n} doesn't exist in the repo"
    if state not in ("closed_issue", "merged_pr", "closed_pr"):
        return None
    # #328: the verb must act on the ref, not on other work in the same
    # sentence ("PR #4 put a merge gate in CONTRIBUTING.md; implement it"
    # plans CI, not PR #4), so look just before the ref.
    near = sentence if start is None else sentence[max(0, start - ACT_WINDOW) : start]
    if _HISTORY.search(sentence) or not (in_title or _ACTS.search(near)):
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
            why = _ref_reason(sentence, n in title_refs, n, refs.state(n), m.start())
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


# ---- "there is no X" claims (#419) ----------------------------------------------
#
# A plan that says the repo has no tests, README or CI, or is a clean slate, is
# stating a fact the profile can check. The pattern needs the noun to END the
# claim ("no existing CI gate", "no tests."), so "no tests for the parser" or
# "no CI cache" is a narrower claim and is left alone.

_END = r"(?=\s*(?:[,.;:)—–-]|$|\band\b|\bor\b|\byet\b|\bexists?\b|\bconfigured\b))"
_NO = r"\b(?:no|without|lacks?|missing)\s+(?:an?\s+|any\s+)?(?:existing\s+|current\s+)?"
_NO_CI = re.compile(
    _NO
    + r"(?:CI|continuous integration|GitHub Actions)(?:\s+(?:gate|pipeline|workflows?|config(?:uration)?|setup))?"
    + _END,
    re.IGNORECASE,
)
_NO_README = re.compile(_NO + r"README(?:\.md)?" + _END, re.IGNORECASE)
_NO_TESTS = re.compile(_NO + r"(?:tests?|test suite|test files?|unit tests?)" + _END, re.IGNORECASE)
_CLEAN_SLATE = re.compile(
    r"\bclean slate\b"
    r"|\b(?:empty|blank)\s+(?:repo|repository|project|codebase)\b"
    r"|\b(?:repo|repository|project|codebase)\s+is\s+(?:effectively\s+|essentially\s+)?empty\b",
    re.IGNORECASE,
)


def negative_claim_reasons(sentence: str, profile: ProjectProfile | None) -> list[str]:
    """A sentence that says something is absent which the repo profile shows is there."""
    if profile is None:
        return []
    out: list[str] = []
    if profile.has_ci and _NO_CI.search(sentence):
        out.append("says there is no CI, but the repo has CI workflows")
    if profile.has_readme and _NO_README.search(sentence):
        out.append("says there is no README, but the repo has one")
    if profile.has_tests and _NO_TESTS.search(sentence):
        out.append("says there are no tests, but the repo has test files")
    if _CLEAN_SLATE.search(sentence) and (
        profile.package_files or sum(profile.languages.values()) > 0
    ):
        out.append("calls the repo empty or a clean slate, but it already has code")
    return out


# Bump when the deterministic grounding rules change materially (#389). It is
# stamped on every proposal, so a pending one minted by an older build says so.
PLANNER_VERSION = "grounding-4"


@dataclass
class PlanFacts:
    """Facts beyond the profile that premises are checked against (#328).

    ``sprints``: what became of each prior sprint of this project.
    ``read_file``: a file's text on the default branch (None when unknown).
    Anything missing here is unknown, and unknown is never a violation.
    """

    sprints: dict[int, SprintFact] = field(default_factory=dict)
    read_file: FileLookup | None = None
    _files: dict[str, str | None] = field(default_factory=dict)
    _reads: int = 0
    _exists_reads: int = 0

    def exact_text(self, path: str) -> str | None:
        """The file at exactly ``path`` (no ``.md`` fallback), on its own
        read budget (#807) so the already-on-main check never starves the
        file-claim checks. None when absent or unknown."""
        if path in self._files:
            return self._files[path]
        if self.read_file is None or self._exists_reads >= MAX_EXISTENCE_READS:
            return None
        self._exists_reads += 1
        try:
            text = self.read_file(path)
        except Exception:  # noqa: BLE001 - unknown, never a violation
            return None
        self._files[path] = text
        return text

    def file_text(self, name: str) -> str | None:
        candidates = [name]
        if "." not in name.rsplit("/", 1)[-1]:
            candidates = [f"{name}.md", name]
        for path in candidates:
            if path in self._files:
                text = self._files[path]
            elif self.read_file is None or self._reads >= MAX_FILE_READS:
                continue
            else:
                self._reads += 1
                try:
                    text = self.read_file(path)
                except Exception:  # noqa: BLE001 - unknown, never a violation
                    text = None
                self._files[path] = text
            if text is not None:
                return text
        return None


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def sprint_citation_reasons(sentence: str, facts: PlanFacts) -> list[str]:
    """A sentence that cites a prior sprint as approval or a decision."""
    if not facts.sprints or not _AUTHORITY.search(sentence):
        return []
    reasons: list[str] = []
    for m in _SPRINT.finditer(sentence):
        n = int(m.group(1))
        why = _UNCITABLE.get(facts.sprints.get(n, ""))
        if why:
            reasons.append(f"cites Sprint {n} as an approval or decision, but {why}")
    return reasons


def file_claim_reasons(sentence: str, facts: PlanFacts) -> list[str]:
    """A sentence that says a file says something the file doesn't say."""
    if facts.read_file is None and not facts._files:
        return []
    reasons: list[str] = []
    for m in _FILE_CLAIM.finditer(sentence):
        rest = m.group("rest")
        claimed = [q.strip() for q in _QUOTED.findall(rest)]
        claimed += [lic for lic in _LICENSES if _term(rest, lic)]
        if not claimed:
            continue
        name = m.group("file").strip("`'\"’")
        text = facts.file_text(name)
        if text is None:
            continue
        body = _norm(text)
        for value in claimed:
            if _norm(value) not in body:
                reasons.append(f'says {name} {m.group("verb").lower()} "{value}", but it does not')
    return reasons


def _fact_reasons(
    sentences: list[str], facts: PlanFacts | None, profile: ProjectProfile | None = None
) -> list[str]:
    if facts is None and profile is None:
        return []
    reasons: list[str] = []
    for sentence in sentences:
        found = negative_claim_reasons(sentence, profile)
        if facts is not None:
            found += sprint_citation_reasons(sentence, facts) + file_claim_reasons(sentence, facts)
        for why in found:
            if why not in reasons:
                reasons.append(why)
    return reasons


# ---- symbol gate (work-orders-plan-gate D2) ------------------------------------
#
# An item that says it relies on a symbol the repo does not have — and no
# item in the plan adds — is an order the engineer cannot fulfil as
# written (the ts-tally ``splitEvenly`` rename). Existence comes from an
# injected SymbolLookup; unknown is never a violation, like every other
# lookup in this file.

MAX_SYMBOL_FILE_READS = 25  # default-branch files read per plan to build the surface


def _plan_adds(plan: StructuredSprintPlan) -> set[str]:
    """Every symbol any item or subtask in the plan declares it creates."""
    adds: set[str] = set()

    def walk(item: PlanItem) -> None:
        adds.update(item.adds_symbols)
        for sub in item.subtasks:
            walk(sub)

    for section in SECTIONS:
        for item in getattr(plan, section):
            walk(item)
    return adds


def _symbol_reasons(
    item: PlanItem,
    plan_adds: set[str],
    lookup: SymbolLookup,
    inherited: tuple[str, ...] = (),
) -> list[str]:
    """Symbol violations for one top-level item, subtasks included.

    A subtask's effective symbols are its own plus its parent's (the
    ``_texts`` recursion pattern); every reason is reported against the
    top-level item, which is what ``drop_ungrounded`` keys on.
    """
    reasons: list[str] = []
    seen: set[str] = set()

    def walk(node: PlanItem, parent_symbols: tuple[str, ...]) -> None:
        effective = parent_symbols + tuple(node.symbols)
        for name in effective:
            if name in plan_adds or name in seen:
                continue
            seen.add(name)
            try:
                exists = lookup(name)
            except Exception:  # noqa: BLE001 - unknown, never a violation
                exists = None
            if exists is False:
                reasons.append(
                    f"relies on {name}, which does not exist on the default branch "
                    "and no item in this plan adds it"
                )
        for sub in node.subtasks:
            walk(sub, effective)

    walk(item, inherited)
    return reasons


def surface_symbol_lookup(
    read_file: FileLookup | None,
    list_files: Callable[[], Iterable[str] | None] | None,
) -> SymbolLookup | None:
    """The production SymbolLookup: the default branch's public surface,
    extracted with the ``api_surface`` extractors.

    ``read_file`` is the same default-branch reader ``PlanFacts`` is built
    on; ``list_files`` supplies the repo tree listing (the GitHub client's
    ``list_files`` at the planning call sites — every production caller
    has one, so no plan-derived file list is needed). The surface is
    built lazily on the first lookup and cached: source files (per
    ``api_surface.is_source_path``, test files excluded) are read in
    sorted order, at most ``MAX_SYMBOL_FILE_READS`` per plan, mirroring
    ``PlanFacts``' read cap. A name found in the scanned files exists;
    a name not found is "does not exist" only when the scan was complete
    — beyond the cap, or when any read failed, it is unknown (None).
    Returns None (gate inert) when either source is unavailable.
    """
    if read_file is None or list_files is None:
        return None
    state: dict[str, object] = {}

    def build() -> tuple[set[str], bool]:
        if "surface" not in state:
            surface: set[str] = set()
            complete = True
            try:
                paths = list_files()
            except Exception:  # noqa: BLE001 - unknown, never a violation
                paths = None
            if paths is None:
                complete = False
                paths = []
            sources = sorted(p for p in paths if is_source_path(p))
            if len(sources) > MAX_SYMBOL_FILE_READS:
                complete = False
                sources = sources[:MAX_SYMBOL_FILE_READS]
            for path in sources:
                try:
                    content = read_file(path)
                except Exception:  # noqa: BLE001 - unknown, never a violation
                    content = None
                if content is None:
                    complete = False
                    continue
                if path.endswith(".py"):
                    exports = py_exports(content, package_init=path.endswith("__init__.py"))
                    if exports is None:
                        complete = False
                    else:
                        surface.update(exports)
                elif path.endswith((".go",)):
                    surface.update(go_exports(content))
                else:
                    surface.update(ts_exports(content).named)
            state["surface"] = surface
            state["complete"] = complete
        return state["surface"], state["complete"]  # type: ignore[return-value]

    def lookup(name: str) -> bool | None:
        surface, complete = build()
        if name in surface:
            return True
        return False if complete else None

    return lookup


# ---- executability gate (work-orders-plan-gate D3) ------------------------------
#
# An item the engineer cannot execute as written is refused in the same
# pass, with the same retry-then-drop fate as any other violation. The
# forbidden-path test is the engineer's own ``is_forbidden_path`` (imported
# at module level: engineer.py does not import this module, directly or
# transitively, so there is no cycle). ``_NAMES_FILE`` is defined further
# down with the small-repo rules; it is only read at call time.

# Deliverable phrasing that makes an item a sign-off, not a change.
# A sign-off phrase in the title names the deliverable itself, so a bare
# match there refuses. Acceptance criteria are also a deliverable
# statement, but a bare mention there is not enough: an item may only
# *reference* a decision record (the #328 LICENSE item ships a file whose
# text was approved in one). Criteria refuse only when they ask for a
# sign-off to be made or obtained — a creation/obtaining verb within
# ~60 chars before the sign-off noun, a passive form of one just after
# it, or a "... before implementation" phrase. A negated mention ("no
# Decision Record is required") or one already on record never matches.
_SIGN_OFF_TITLE_PHRASES: tuple[str, ...] = (
    "decision record",
    "sign-off",
    "sign off",
    "operator approval",
    "approval before implementation",
    "sign-off before",
    "record before implementation",
)
_SIGN_OFF_TARGET = re.compile(r"decision record|sign-off|sign off|approval", re.IGNORECASE)
_SIGN_OFF_VERB = re.compile(
    r"\b(?:creat\w+|produc\w+|writ\w+|wrote|record\w+|draft\w+|submit\w+|obtain\w+|"
    r"seek\w+|decid\w+|fil\w+|get\w+)\b",
    re.IGNORECASE,
)
_SIGN_OFF_PASSIVE = re.compile(
    r"^\s*(?:is|be|been|being|was|were|must be|will be)\s+"
    r"(?:creat\w+|produc\w+|writ\w+|wrote|record\w+|draft\w+|submit\w+|obtain\w+|"
    r"seek\w+|decid\w+|fil\w+|get\w+)\b",
    re.IGNORECASE,
)
_SIGN_OFF_BEFORE_IMPL: tuple[str, ...] = (
    "decision record before implementation",
    "approval before implementation",
)
_NEGATED_BEFORE = re.compile(r"\b(?:no|not)\s+(?:a\s+|an\s+|the\s+)?$", re.IGNORECASE)


def _sign_off_negated(text: str, start: int, end: int) -> bool:
    """A mention that asks for nothing: negated, or already on record."""
    if _NEGATED_BEFORE.search(text[:start]):
        return True
    after = text[end : end + 40].lower()
    return "already on record" in after or "not required" in after


def _title_sign_off(text: str) -> str | None:
    lowered = text.lower()
    return next((p for p in _SIGN_OFF_TITLE_PHRASES if p in lowered), None)


def _acceptance_sign_off(text: str) -> str | None:
    lowered = text.lower()
    for m in re.finditer(r"operator approval", lowered):
        if not _sign_off_negated(text, m.start(), m.end()):
            return "operator approval"
    for phrase in _SIGN_OFF_BEFORE_IMPL:
        for m in re.finditer(re.escape(phrase), lowered):
            if not _sign_off_negated(text, m.start(), m.end()):
                return phrase
    for m in _SIGN_OFF_TARGET.finditer(text):
        if _sign_off_negated(text, m.start(), m.end()):
            continue
        window = lowered[max(0, m.start() - 60) : m.start()]
        for verb in _SIGN_OFF_VERB.finditer(window):
            if verb.group(0).lower().startswith("fil"):
                # "file" the noun ("a LICENSE file containing ...") is not
                # filing anything; the verb is followed by its object.
                following = re.match(r"\s*(\w+)", window[verb.end() :])
                if following is None or following.group(1) not in ("a", "an", "the", "for"):
                    continue
            return m.group(0).lower()
        if _SIGN_OFF_PASSIVE.match(text[m.end() : m.end() + 48]):
            return m.group(0).lower()
    return None


# A title leading with a verification verb: an optional article or -ly
# adverb, an optional "re-" prefix, then the verb at a word boundary.
_VERIFICATION_LEAD = re.compile(
    r"^\s*(?:(?:the|a|an)\s+)?(?:\w+ly\s+)?(?:re-)?"
    r"(?:verify|confirm|audit|check|ensure)\b",
    re.IGNORECASE,
)


def _walk(item: PlanItem) -> Iterable[PlanItem]:
    yield item
    for sub in item.subtasks:
        yield from _walk(sub)


def _executability_reasons(item: PlanItem) -> list[str]:
    """Executability violations for one top-level item, subtasks included.

    Every reason is reported against the top-level item, the convention
    ``_symbol_reasons`` follows and ``drop_ungrounded`` keys on.
    """
    reasons: list[str] = []

    def add(reason: str) -> None:
        if reason not in reasons:
            reasons.append(reason)

    # 1. Forbidden path: recorded in ``files``, or named in the item's text.
    for node in _walk(item):
        for path in node.files:
            if is_forbidden_path(path):
                add(f"deliverable is on a path the engineer is forbidden to change: {path}")
    for text in _texts(item):
        for m in _NAMES_FILE.finditer(text):
            path = m.group(0)
            if is_forbidden_path(path):
                add(f"deliverable is on a path the engineer is forbidden to change: {path}")

    # 2. Sign-off deliverable: one reason per item, first match wins. The
    # title is matched bare; acceptance criteria need a deliverable pattern.
    for node in _walk(item):
        matched = _title_sign_off(node.title) or _acceptance_sign_off(node.acceptance_criteria)
        if matched is not None:
            add(f"deliverable is a sign-off, not a change: {matched}")
            break

    # 3. Pure verification: a verification lead verb and no recorded scope.
    if _VERIFICATION_LEAD.search(item.title):
        has_files = any(node.files for node in _walk(item))
        has_adds = any(node.adds_symbols for node in _walk(item))
        names_file = any(_NAMES_FILE.search(t) for t in _texts(item))
        if not has_files and not has_adds and not names_file:
            add("pure verification with nothing to change (names no file, records no scope)")
    return reasons


# ---- completeness rule (work-orders-plan-gate D4) ------------------------------
#
# The work-order contract that replaces the category composition floor:
# sections may be empty, but every executable item must record its planned
# scope. This generalises the small-repo rule (#299 D4, ``_NAMES_FILE`` as
# ``small_repo_violations`` uses it) to all repos: ``files`` empty across
# the item and its subtasks, and no file named in its text, means the item
# is not an order the engineer can fulfil — or the scope gate can check.


def _scope_reasons(item: PlanItem) -> list[str]:
    """Completeness violations for one top-level item, subtasks included."""
    has_files = any(node.files for node in _walk(item))
    names_file = any(_NAMES_FILE.search(t) for t in _texts(item))
    if not has_files and not names_file:
        return ["records no planned scope (files) and names no file it changes"]
    return []


# ---- already on main (#807) ----------------------------------------------------
#
# Every other check here flags what does NOT exist. ts-tally Sprint 3 proposed
# src/formatMoney.ts and said it would ADD formatMoney, which was already on
# main in that very file, and the order passed every check.
#
# The check is narrow on purpose (Dot r1): an order is already done on the
# default branch only when it says it creates something (adds_symbols) and
# every one of those symbols is already exported by one of the order's own
# files there (module-scoped: another module exporting the same name is no
# proof), every file it names exists there, and every DONE WHEN check that can
# be read off the branch already holds there. A fix, which relies on symbols
# rather than adding them, is never flagged: a symbol that exists says nothing
# about whether its behaviour is right. Anything unknown is never a violation.


def _exported_by(path: str, text: str) -> set[str] | None:
    """The names ``path`` exports, or None when its kind can't be read."""
    if not is_source_path(path):
        return None
    if path.endswith(".py"):
        found = py_exports(text, package_init=path.endswith("__init__.py"))
        return set(found) if found is not None else None
    if path.endswith(".go"):
        return go_exports(text)
    if path.endswith((".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".mts", ".cts")):
        return set(ts_exports(text).named)
    return None


# #807 r2 (Dot): a commented-out declaration is not an export, and a
# re-export (`export { x } from "./y"`, `export * from`) is not resolved here.
_REEXPORT = re.compile(r"^\s*export\s+(?:\*|\{[^}]*\}|type\s+\{[^}]*\})\s+from\b", re.MULTILINE)
_BLOCK_COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)
_LINE_COMMENT = re.compile(r"(?m)^\s*(?://|#).*$")


def _strip_comments(path: str, text: str) -> str:
    if not path.endswith(".py"):
        text = _BLOCK_COMMENT.sub("", text)
    return _LINE_COMMENT.sub("", text)


def _already_on_main_reasons(item: PlanItem, facts: PlanFacts | None) -> list[str]:
    if facts is None or not item.files or not item.adds_symbols or item.subtasks:
        return []
    texts: dict[str, str] = {}
    for path in item.files:
        text = facts.exact_text(path)
        if text is None:
            return []  # a new file, or unknown
        texts[path] = text
    exported: set[str] = set()
    for path, text in texts.items():
        if _REEXPORT.search(text):
            return []  # a re-export's target is unresolved here: unknown
        names = _exported_by(path, _strip_comments(path, text))
        if names is not None:
            exported |= names
    for name in item.adds_symbols:
        if name not in exported:
            return []
    proof: list[str] = [f"exports {n}" for n in item.adds_symbols[:3]]
    for check in item.checks:
        if check.kind == "base_tests_pass":
            continue
        if check.kind == "test_passes":
            return []  # running a test is unknown here
        if check.kind == "exports":
            if check.arg not in exported:
                return []
        elif check.kind == "file_contains":
            text = texts.get(check.arg) or facts.exact_text(check.arg)
            if text is None or check.text not in text:
                return []
            proof.append(f"{check.arg} contains {check.text!r}")
    files = ", ".join(item.files[:3]) + (" …" if len(item.files) > 3 else "")
    return [
        f"it says it adds what {files} may already declare ("
        f"{'; '.join(dict.fromkeys(proof))}): make it a change to the existing code, "
        "or pin a check that fails on the default branch today"
    ]


def grounding_violations(
    plan: StructuredSprintPlan,
    profile: ProjectProfile,
    lookup: RefLookup | None = None,
    facts: PlanFacts | None = None,
    symbol_lookup: SymbolLookup | None = None,
) -> list[Violation]:
    refs = _Refs(profile, lookup)
    plan_adds = _plan_adds(plan) if symbol_lookup is not None else set()
    out: list[Violation] = []
    for section in SECTIONS:
        for i, item in enumerate(getattr(plan, section)):
            for reason in item_violations(item, profile, refs):
                out.append(Violation(section, i, item.title, reason))
            for reason in _fact_reasons(_sentences(item), facts, profile):
                out.append(Violation(section, i, item.title, reason))
            if symbol_lookup is not None:
                for reason in _symbol_reasons(item, plan_adds, symbol_lookup):
                    out.append(Violation(section, i, item.title, reason))
            for reason in _executability_reasons(item):
                out.append(Violation(section, i, item.title, reason))
            for reason in _scope_reasons(item):
                out.append(Violation(section, i, item.title, reason))
            for reason in _already_on_main_reasons(item, facts):
                out.append(Violation(section, i, item.title, reason, advisory=True))
    return out


def _split(text: str) -> list[str]:
    return [s for s in _SENTENCE.split(text) if s.strip()]


def premise_violations(
    plan: StructuredSprintPlan,
    facts: PlanFacts | None,
    profile: ProjectProfile | None = None,
) -> list[str]:
    """The same fact checks over the prose around the items: goal, risks and
    discussion. Fed into the one corrective retry, like item violations."""
    out: list[str] = []
    for why in _fact_reasons(_split(plan.goal), facts, profile):
        out.append(f"sprint goal: {why}")
    for field_name in ("risks", "discussion"):
        for line in getattr(plan, field_name):
            for why in _fact_reasons(_split(line), facts, profile):
                out.append(
                    f'{field_name[:-1] if field_name == "risks" else field_name} "{line[:60]}": {why}'
                )
    return out


def drop_ungrounded_premises(
    plan: StructuredSprintPlan,
    facts: PlanFacts | None,
    profile: ProjectProfile | None = None,
) -> tuple[StructuredSprintPlan, list[str]]:
    """Strip risk and discussion lines that still rest on a false premise
    after the retry, and replace a goal that does with the items' titles.
    The owner never reads a premise the facts contradict."""
    if facts is None and profile is None:
        return plan, []
    notes: list[str] = []
    update: dict[str, object] = {}
    for field_name in ("risks", "discussion"):
        keep = []
        for line in getattr(plan, field_name):
            reasons = _fact_reasons(_split(line), facts, profile)
            if reasons:
                notes.append(f"removed a {field_name} line ({'; '.join(reasons)})")
            else:
                keep.append(line)
        update[field_name] = keep
    goal_reasons = _fact_reasons(_split(plan.goal), facts, profile)
    if goal_reasons:
        titles = [item.title for section in SECTIONS for item in getattr(plan, section)]
        update["goal"] = "; ".join(titles) if titles else "Sprint proposal"
        notes.append(f"rewrote the sprint goal ({'; '.join(goal_reasons)})")
    return plan.model_copy(update=update), notes


def drop_ungrounded(
    plan: StructuredSprintPlan, violations: list[Violation]
) -> tuple[StructuredSprintPlan, list[str]]:
    """The plan without the violating items, and a line per dropped item."""
    bad: dict[tuple[str, int], list[str]] = {}
    for v in violations:
        if v.advisory:
            continue  # #807 r2: advice for the retry, never a drop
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


def cap_items(
    plan: StructuredSprintPlan, cap: int, *, why: str = "a small repo"
) -> tuple[StructuredSprintPlan, list[str]]:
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
                dropped.append(f'"{item.title}" (over the {cap}-item cap for {why})')
        update[section] = keep
    return (plan.model_copy(update=update), dropped) if dropped else (plan, [])
