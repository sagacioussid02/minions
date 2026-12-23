"""What a PR body says it changed, checked against what it changed.

First-user test B2: PR #5's body said "README.md: Updated to document the
--top N feature" (README was not in the diff) and "Added
get_top_words(word_counts, n) function" (no such function anywhere), and
its claim check passed. The existing check (#290) reads claims about the
repo (links, CI, commands) only in doc files; it never compared the body's
account of the change with the change.

Pure functions over the PR body and the change set — no GitHub.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Protocol


class _Patch(Protocol):
    path: str
    content: str


_PATH_RE = re.compile(
    r"`?((?:[\w.-]+/)*[\w.-]+\.(?:py|md|rst|txt|toml|cfg|ini|json|ya?ml|ts|tsx|js|jsx|mjs|go|rs))`?"
)
_CHANGE_VERBS = re.compile(
    r"\b(updat\w*|modif\w*|chang\w*|rewr\w*|document\w*|add\w*|edit\w*|extend\w*|"
    r"refactor\w*|creat\w*|new)\b",
    re.IGNORECASE,
)
_NEGATION = re.compile(r"\b(unchanged|not (?:changed|modified|touched)|no changes?)\b", re.I)
_ADD = r"\b(?:add(?:ed|s)?|introduc\w*|creat\w*|new)\s+(?:a\s+|an\s+|the\s+)?(?:new\s+)?"
_KIND = r"(?:public\s+)?(?:function|method|class|helper)"
_NAME = r"`?([A-Za-z_][A-Za-z0-9_]{2,})"
# "Added a new function `top_words`" / "Added get_top_words(word_counts, n) function"
_ADD_SYMBOL_RES = (
    re.compile(_ADD + _KIND + r"\s+" + _NAME, re.IGNORECASE),
    re.compile(_ADD + _NAME + r"`?\s*\([^)]*\)`?\s+" + _KIND, re.IGNORECASE),
)
_VERB_BEFORE = re.compile(
    r"\b(?:updat\w*|modif\w*|chang\w*|rewr\w*|document\w*|add(?:ed|s)?|edit\w*|extend\w*|"
    r"refactor\w*|creat\w*)\b[^.\n]{0,25}$",
    re.IGNORECASE,
)
_LIST_SUBJECT = re.compile(r"\s*(?:[-*+]|\d+\.)?\s*\**\s*")

_DEF_TEMPLATES = (
    r"\bdef\s+{n}\b",
    r"\bclass\s+{n}\b",
    r"\bfunction\s+{n}\b",
    r"\bfunc\s+(?:\([^)]*\)\s*)?{n}\b",
    r"\bfn\s+{n}\b",
    r"\b(?:const|let|var)\s+{n}\b",
    r"^\s*{n}\s*=",
)
# The orchestrator appends its own Verification section later; a body the
# engineer wrote ends before it.
_STOP_HEADINGS = ("## verification",)


def _body_lines(body: str) -> Iterable[str]:
    for line in body.splitlines():
        if line.strip().lower().startswith(_STOP_HEADINGS):
            return
        yield line


def _defines(content: str, name: str) -> bool:
    return any(
        re.search(t.format(n=re.escape(name)), content, re.MULTILINE) for t in _DEF_TEMPLATES
    )


def change_claim_violations(pr_body: str, files: list[_Patch]) -> list[str]:
    """Sentences in the PR body that describe a change the PR does not make.

    * a file the body says it updated/added/documented that is not in the
      change set;
    * a function or class the body says it added that no changed file
      defines.
    """
    changed = {f.path for f in files}
    changed_names = {p.rsplit("/", 1)[-1] for p in changed}
    out: list[str] = []
    seen: set[str] = set()
    for line in _body_lines(pr_body):
        if _NEGATION.search(line):
            continue
        for m in _PATH_RE.finditer(line):
            prefix, rest = line[: m.start()], line[m.end() :]
            # The path is the subject of a change claim: a list item that
            # opens with it and goes on to a change verb, or a change verb
            # right before it. A path merely mentioned is not a claim.
            as_subject = _LIST_SUBJECT.fullmatch(prefix) is not None and bool(
                _CHANGE_VERBS.search(rest)
            )
            as_object = _VERB_BEFORE.search(prefix) is not None
            if not (as_subject or as_object):
                continue
            path = m.group(1)[2:] if m.group(1).startswith("./") else m.group(1)
            name = path.rsplit("/", 1)[-1]
            in_set = path in changed or ("/" not in path and name in changed_names)
            key = f"file:{path}"
            if not in_set and key not in seen:
                seen.add(key)
                out.append(
                    f"The PR description says `{path}` was changed, but this PR does not change it"
                )
        for regex in _ADD_SYMBOL_RES:
            for m in regex.finditer(line):
                name = m.group(1)
                key = f"sym:{name}"
                if key in seen:
                    continue
                if not any(_defines(f.content, name) for f in files):
                    seen.add(key)
                    out.append(
                        f"The PR description says it added `{name}`, but no changed file defines it"
                    )
    return out


__all__ = ["change_claim_violations"]
