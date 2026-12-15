"""The signal collectors (crew-initiative design §2). No LLM in this module.

Each collector returns evidence a person could check: a failing check with
its URL, a line in a file, an issue number. Wording is plain so triage (and
the owner) can read a signal without the code that made it.
"""

from __future__ import annotations

import json
import posixpath
import re
import subprocess
from collections import defaultdict
from datetime import datetime, timedelta

from minions.initiative.collect import (
    SLOW_TIMEOUT_SECONDS,
    CollectContext,
    Collector,
    HealthSample,
    evidence_id,
)
from minions.initiative.models import Evidence, Signal
from minions.initiative.policy import repo_path

# ---- health: a configured check stuck failing ---------------------------------

NEVER_PASSED_DAYS = 3
FAILING_STREAK_DAYS = 7
FAILING_STREAK_MIN = 3


def stuck_checks(samples: list[HealthSample], now: datetime) -> list[tuple[str, str, HealthSample]]:
    """``(path, why, latest)`` for checks that are stuck.

    Stuck means it has never passed for ``NEVER_PASSED_DAYS`` days, or it
    has failed every probe for ``FAILING_STREAK_DAYS`` days, at least
    ``FAILING_STREAK_MIN`` times. Same rule as Site Sentry's bug filing.
    """
    by_path: dict[str, list[HealthSample]] = defaultdict(list)
    for s in samples:
        by_path[s.check_path].append(s)
    out: list[tuple[str, str, HealthSample]] = []
    for path, rows in sorted(by_path.items()):
        rows.sort(key=lambda s: s.ts)
        latest = rows[-1]
        if latest.ok:
            continue
        passes = [s for s in rows if s.ok]
        if not passes:
            if now - rows[0].ts >= timedelta(days=NEVER_PASSED_DAYS):
                out.append((path, f"has never passed since {rows[0].ts:%Y-%m-%d}", latest))
            continue
        streak = [s for s in rows if s.ts > passes[-1].ts]
        if len(streak) >= FAILING_STREAK_MIN and now - streak[0].ts >= timedelta(
            days=FAILING_STREAK_DAYS
        ):
            out.append((path, f"has failed every probe since {streak[0].ts:%Y-%m-%d}", latest))
    return out


def collect_health(ctx: CollectContext) -> list[Signal]:
    assert ctx.health_samples is not None
    signals = []
    for path, why, latest in stuck_checks(ctx.health_samples(), ctx.now):
        got = (
            latest.status_code if latest.status_code is not None else (latest.error or "no answer")
        )
        signals.append(
            ctx.signal(
                "health",
                key=(path,),
                title=f"Health check {path} {why} (got {got})",
                evidence=[
                    Evidence(
                        id=evidence_id("health", path),
                        kind="sample",
                        ref=latest.sample_id or latest.ts.isoformat(),
                        quote=f"{path} -> {got}",
                    )
                ],
                strength=1.0,
                facts={"path": path, "status": latest.status_code, "error": latest.error},
            )
        )
    return signals


# ---- ci: the default branch is red ----------------------------------------------

_FAILED = {"failure", "timed_out", "action_required", "startup_failure"}


def collect_ci(ctx: CollectContext) -> list[Signal]:
    gh = ctx.github()
    sha = ctx.head_sha()
    signals = []
    for run in gh.list_commit_check_runs(sha):
        if run["status"] == "completed" and run["conclusion"] in _FAILED:
            signals.append(
                ctx.signal(
                    "ci",
                    key=("check", run["name"]),
                    title=f"CI check '{run['name']}' fails on {ctx.branch}",
                    evidence=[
                        Evidence(
                            id=evidence_id("ci", "check", run["name"]),
                            kind="run",
                            ref=run["html_url"] or sha,
                            quote=run["conclusion"],
                        )
                    ],
                    strength=1.0,
                    facts={"check": run["name"], "sha": sha[:12]},
                )
            )
    for st in gh.list_commit_statuses(sha):
        if st["state"] in {"failure", "error"}:
            signals.append(
                ctx.signal(
                    "ci",
                    key=("status", st["context"]),
                    title=f"'{st['context']}' reports {st['state']} on {ctx.branch}",
                    evidence=[
                        Evidence(
                            id=evidence_id("ci", "status", st["context"]),
                            kind="url",
                            ref=st["target_url"] or sha,
                            quote=st["description"] or st["state"],
                        )
                    ],
                    strength=1.0,
                    facts={"context": st["context"], "sha": sha[:12]},
                )
            )
    return signals


# ---- workflows: scheduled jobs failing over and over -----------------------------

# Push and PR workflows already show up as check runs on the commit.
_COMMIT_EVENTS = {"push", "pull_request", "pull_request_target", "merge_group"}
WORKFLOW_FAILURE_STREAK = 2


def collect_workflows(ctx: CollectContext) -> list[Signal]:
    runs = ctx.github().list_workflow_runs(branch=ctx.branch, per_page=100)
    by_name: dict[str, list[dict[str, object]]] = defaultdict(list)
    for run in runs:  # newest first
        if run["status"] == "completed" and run["event"] not in _COMMIT_EVENTS:
            by_name[str(run["name"])].append(run)
    signals = []
    for name, rows in sorted(by_name.items()):
        streak = 0
        for r in rows:
            if r["conclusion"] != "failure":
                break
            streak += 1
        if streak < WORKFLOW_FAILURE_STREAK:
            continue
        latest = rows[0]
        signals.append(
            ctx.signal(
                "workflows",
                key=(name,),
                title=f"Workflow '{name}' failed its last {streak} runs",
                evidence=[
                    Evidence(
                        id=evidence_id("workflows", name),
                        kind="run",
                        ref=str(latest["html_url"] or latest["id"]),
                        quote=f"{latest['event']} run failed",
                    )
                ],
                strength=1.0,
                facts={
                    "workflow": name,
                    "failures_in_a_row": streak,
                    "event": str(latest["event"]),
                },
            )
        )
    return signals


# ---- dependabot: version bumps waiting for a review -------------------------------

_BOTS = {"dependabot[bot]", "dependabot-preview[bot]", "renovate[bot]"}
_BUMP = re.compile(r"[Bb]ump (?P<pkg>\S+) from (?P<old>[\w.+-]+) to (?P<new>[\w.+-]+)")
MAX_BOT_PRS = 8


def semver_delta(old: str, new: str) -> str:
    """``major`` / ``minor`` / ``patch`` / ``unknown`` between two versions."""

    def parts(v: str) -> list[int] | None:
        m = re.match(r"v?(\d+)(?:\.(\d+))?(?:\.(\d+))?", v)
        return [int(x or 0) for x in m.groups()] if m else None

    a, b = parts(old), parts(new)
    if a is None or b is None:
        return "unknown"
    if a[0] != b[0]:
        return "major"
    if a[1] != b[1]:
        return "minor"
    return "patch"


def collect_dependabot(ctx: CollectContext) -> list[Signal]:
    gh = ctx.github()
    bot_prs = [pr for pr in gh.list_open_pull_requests(per_page=100) if pr["user"] in _BOTS]
    signals = []
    for pr in bot_prs[:MAX_BOT_PRS]:
        m = _BUMP.search(pr["title"])
        pkg, old, new = (m["pkg"], m["old"], m["new"]) if m else (pr["title"], "?", "?")
        delta = semver_delta(old, new) if m else "unknown"
        ci, _ = gh.get_pr_check_status(pr["number"])
        signals.append(
            ctx.signal(
                "dependabot",
                key=("pr", str(pr["number"])),
                title=f"{pr['user'].split('[')[0]}: {pkg} {old} -> {new} ({delta}, CI {ci or 'none'})",
                evidence=[
                    Evidence(
                        id=evidence_id("dependabot", pr["number"]),
                        kind="pr",
                        ref=f"#{pr['number']}",
                        quote=pr["title"][:160],
                    )
                ],
                strength=0.6,
                facts={"package": pkg, "from": old, "to": new, "delta": delta, "ci": ci},
            )
        )
    return signals


# ---- security: secrets in what merged this week (detective) --------------------------

MAX_SECURITY_PRS = 10
SECURITY_WINDOW_DAYS = 7


def collect_security(ctx: CollectContext) -> list[Signal]:
    """A secret-shaped string on a line a recent merge added.

    Names the pattern class and the PR, never the matched text: the signal
    itself must not copy a secret into the crew's records. No LLM. (Missing
    security headers and unauthenticated routes are not checked here yet.)
    """
    from minions.autonomy.risk import scan_secrets

    gh = ctx.github()
    merged = gh.list_merged_pull_requests(
        base=ctx.branch,
        since=ctx.now - timedelta(days=SECURITY_WINDOW_DAYS),
        until=ctx.now,
        limit=MAX_SECURITY_PRS,
    )
    signals: list[Signal] = []
    for pr in merged:
        files = gh.list_pull_request_files(int(pr["number"]), per_page=100)
        classes, _why = scan_secrets(files)
        if not classes:
            continue  # clean, or a diff too large to read: nothing to assert
        signals.append(
            ctx.signal(
                "security",
                key=("pr", str(pr["number"]), *classes),
                title=f"Possible {', '.join(classes)} in merged PR #{pr['number']}",
                evidence=[
                    Evidence(
                        id=evidence_id("security", pr["number"]),
                        kind="pr",
                        ref=f"#{pr['number']}",
                    )
                ],
                strength=1.0,
                facts={"classes": ", ".join(classes)},
            )
        )
    return signals


# ---- hotspots: the dossier's hot spots, still true at HEAD --------------------------

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s{0,3}(?:[-*]|\d+[.)])\s+(.*)$")
_PATH_REF = re.compile(r"`([\w@./-]+\.[A-Za-z0-9]+)(?::(\d+)(?:-(\d+))?)?`")
MAX_HOTSPOTS = 5


def hot_spot_items(markdown: str) -> list[tuple[str, str]]:
    """``(title, body)`` for each item under the dossier's hot-spots heading.

    Items are the sub-headings of that section when it has any, else its
    top-level list items.
    """
    lines = markdown.splitlines()
    start = level = None
    for i, line in enumerate(lines):
        m = _HEADING.match(line)
        if m and "hot spot" in m[2].lower():
            start, level = i + 1, len(m[1])
            break
    if start is None or level is None:
        return []
    section: list[str] = []
    for line in lines[start:]:
        m = _HEADING.match(line)
        if m and len(m[1]) <= level:
            break
        section.append(line)
    use_headings = any(_HEADING.match(x) for x in section)
    items: list[tuple[str, list[str]]] = []
    for line in section:
        if use_headings:
            m = _HEADING.match(line)
            head = m[2] if m else None
        else:
            b = _BULLET.match(line)
            head = b[1] if b else None
        if head is not None:
            items.append((head, [head]))
        elif items:
            items[-1][1].append(line)
    out = []
    for title, body in items:
        clean = re.sub(r"^\d+[.)]\s*", "", title).replace("*", "").replace("`", "").strip()
        if clean:
            out.append((clean, "\n".join(body)))
    return out


def collect_hotspots(ctx: CollectContext) -> list[Signal]:
    assert ctx.dossier_markdown is not None
    markdown = ctx.dossier_markdown() or ""
    files = set(ctx.files())
    signals = []
    for title, body in hot_spot_items(markdown):
        evidence = []
        for m in _PATH_REF.finditer(body):
            path, line = repo_path(m[1]), m[2]
            if path not in files:
                continue
            if line is not None:
                text = ctx.read_file(path) or ""
                if int(line) > len(text.splitlines()):
                    continue
            ref = f"{path}:{line}" if line else path
            evidence.append(Evidence(id=evidence_id("hotspots", ref), kind="path", ref=ref))
        if not evidence:
            continue  # the hot spot no longer points at anything real
        signals.append(
            ctx.signal(
                "hotspots",
                key=(title,),
                title=f"Hot spot: {title}",
                evidence=evidence[:5],
                strength=0.6,
            )
        )
        if len(signals) >= MAX_HOTSPOTS:
            break
    return signals


# ---- todo: TODO / FIXME markers in tracked files ------------------------------------

# A marker in a comment, not code that mentions one: comment syntax, then the
# marker, then not a slash ("TODO/FIXME hits" is prose about markers).
# TODO must be written as one ("TODO:", "TODO(name)", "TODO -"); a comment
# whose wrapped line merely starts with the word is prose.
_MARKER = re.compile(
    r"(?:#|//|/\*|\*|--|<!--|;)\s*(?:TODO(?=\s*[:(-]|\s*$)|(?:FIXME|XXX|HACK)\b(?!/))"
)
_SKIP = re.compile(r"(^|/)(node_modules|vendor|dist|build|\.next)/|\.(md|lock|min\.js|svg)$")
MAX_TODO_FILES = 5


def _git(root: str, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", root, *args], capture_output=True, text=True, timeout=60, check=False
    ).stdout


def collect_todo(ctx: CollectContext) -> list[Signal]:
    assert ctx.repo_root is not None
    root = str(ctx.repo_root)
    # -w rather than \b: git's ERE has no word boundaries on every platform.
    out = _git(root, "grep", "-n", "-I", "-w", "-E", "TODO|FIXME|XXX|HACK")
    by_file: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for row in out.splitlines():
        parts = row.split(":", 2)
        if len(parts) != 3 or not parts[1].isdigit() or _SKIP.search(parts[0]):
            continue
        m = _MARKER.search(parts[2])
        if m is None or _inside_string(parts[2][: m.start()]):
            continue
        by_file[parts[0]].append((int(parts[1]), parts[2].strip()))
    shallow = _git(root, "rev-parse", "--is-shallow-repository").strip() == "true"
    ranked = sorted(by_file.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:MAX_TODO_FILES]
    signals = []
    for path, hits in ranked:
        strong = any(re.search(r"\b(FIXME|XXX|HACK)\b", text) for _, text in hits)
        oldest = None if shallow else _oldest_line_date(root, path, [n for n, _ in hits[:5]])
        signals.append(
            ctx.signal(
                "todo",
                key=(path,),
                title=f"{len(hits)} TODO/FIXME marker(s) in {path}",
                evidence=[
                    Evidence(
                        id=evidence_id("todo", path, n),
                        kind="path",
                        ref=f"{path}:{n}",
                        quote=t[:120],
                    )
                    for n, t in hits[:5]
                ],
                strength=0.4 if strong else 0.3,
                facts={"count": len(hits), "oldest": oldest},
            )
        )
    return signals


def _inside_string(prefix: str) -> bool:
    """True when the text before the marker leaves a quote open."""
    return any(prefix.count(q) % 2 == 1 for q in ('"', "'", "`"))


def _oldest_line_date(root: str, path: str, lines: list[int]) -> str | None:
    dates = []
    for n in lines:
        porcelain = _git(root, "blame", "--porcelain", "-L", f"{n},{n}", "--", path)
        m = re.search(r"^author-time (\d+)$", porcelain, re.MULTILINE)
        if m:
            dates.append(int(m[1]))
    if not dates:
        return None
    return datetime.fromtimestamp(min(dates)).date().isoformat()


# ---- preflight: the project's own lint and typecheck at HEAD -------------------------

_ERROR_AT = re.compile(r"^\s*(?P<path>[\w@./-]+\.[A-Za-z0-9]+)[:(](?P<line>\d+)\D(?P<msg>.*)$")
MAX_ERROR_LOCATIONS = 10


def error_locations(output: str) -> list[tuple[str, int, str]]:
    seen: set[tuple[str, int]] = set()
    out = []
    for line in output.splitlines():
        m = _ERROR_AT.match(line)
        if not m:
            continue
        key = (repo_path(m["path"]), int(m["line"]))
        if key in seen:
            continue
        seen.add(key)
        out.append((key[0], key[1], m["msg"].strip(" :")[:120]))
        if len(out) >= MAX_ERROR_LOCATIONS:
            break
    return out


def collect_preflight(ctx: CollectContext) -> list[Signal]:
    assert ctx.run_checks is not None
    report = ctx.run_checks()
    if report is None:
        return []
    signals = []
    for step in report.steps:
        if step.ok:
            continue
        if step.step == "install":
            signals.append(
                ctx.signal(
                    "preflight",
                    key=("install",),
                    title=f"Install fails at HEAD: {step.command}",
                    evidence=[
                        Evidence(
                            id=evidence_id("preflight", "install"),
                            kind="fact",
                            ref=step.command,
                            quote=(step.stderr_tail or step.stdout_tail)[-200:],
                        )
                    ],
                    strength=1.0,
                )
            )
            break
        locs = error_locations(f"{step.stdout_tail}\n{step.stderr_tail}")
        evidence = [
            Evidence(id=evidence_id("preflight", p, n), kind="path", ref=f"{p}:{n}", quote=msg)
            for p, n, msg in locs
        ] or [
            Evidence(
                id=evidence_id("preflight", step.step),
                kind="fact",
                ref=step.command,
                quote=(step.stderr_tail or step.stdout_tail)[-200:],
            )
        ]
        where = f"{len(locs)} location(s)" if locs else "see output"
        signals.append(
            ctx.signal(
                "preflight",
                key=(step.step,),
                title=f"{step.step.capitalize()} fails at HEAD: {where}",
                evidence=evidence,
                strength=0.6,
                facts={"command": step.command, "timed_out": step.timed_out},
            )
        )
    return signals


# ---- docs: README commands and links that don't match the repo ------------------------

_SCRIPT_CMD = re.compile(r"\b(?:npm run|pnpm(?: run)?|yarn(?: run)?|bun run)\s+([\w:.-]+)")
_PM_BUILTINS = {
    "install", "i", "add", "remove", "rm", "dlx", "exec", "create", "init", "ci", "run", "x",
    "why", "update", "up", "outdated", "audit", "publish", "link", "dev:", "-g", "--version",
}  # fmt: skip
_LINK = re.compile(r"\]\(([^)\s#]+)(?:#[^)]*)?\)")
MAX_DOC_FILES = 10


def doc_files(files: list[str]) -> list[str]:
    root = [f for f in files if "/" not in f and f.lower().startswith("readme")]
    docs = sorted(f for f in files if f.startswith("docs/") and f.endswith(".md"))
    return (root + docs)[:MAX_DOC_FILES]


def broken_links(doc: str, text: str, files: set[str]) -> list[str]:
    """Relative links in ``doc`` that point at no file or folder in the repo."""
    dirs = _all_dirs(files)
    out = []
    for m in _LINK.finditer(text):
        target = m[1]
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("/"):
            continue
        resolved = posixpath.normpath(posixpath.join(posixpath.dirname(doc), target))
        if resolved.startswith(".."):
            continue
        if resolved in files or resolved.rstrip("/") in dirs:
            continue
        out.append(target)
    return out


def _all_dirs(files: set[str]) -> set[str]:
    out: set[str] = set()
    for f in files:
        d = posixpath.dirname(f)
        while d:
            out.add(d)
            d = posixpath.dirname(d)
    return out


def collect_docs(ctx: CollectContext) -> list[Signal]:
    files = ctx.files()
    file_set = set(files)
    scripts: set[str] | None = None
    if "package.json" in file_set:
        try:
            scripts = set(json.loads(ctx.read_file("package.json") or "{}").get("scripts") or {})
        except ValueError:
            scripts = None
    signals = []
    for doc in doc_files(files):
        text = ctx.read_file(doc) or ""
        if scripts is not None:
            missing = sorted(
                {s for s in _SCRIPT_CMD.findall(text) if s not in scripts and s not in _PM_BUILTINS}
            )
            if missing:
                signals.append(
                    ctx.signal(
                        "docs",
                        key=(doc, "scripts"),
                        title=f"{doc} tells readers to run scripts package.json doesn't have: "
                        + ", ".join(missing[:5]),
                        evidence=[
                            Evidence(id=evidence_id("docs", doc, s), kind="path", ref=doc, quote=s)
                            for s in missing[:5]
                        ],
                        strength=0.5,
                    )
                )
        dead = broken_links(doc, text, file_set)
        if dead:
            signals.append(
                ctx.signal(
                    "docs",
                    key=(doc, "links"),
                    title=f"{doc} links to {len(dead)} file(s) that don't exist",
                    evidence=[
                        Evidence(id=evidence_id("docs", doc, t), kind="path", ref=doc, quote=t)
                        for t in dead[:5]
                    ],
                    strength=0.4,
                )
            )
    return signals


# ---- hygiene: stale issues, unlabelled issues, merged branches left behind -------------

STALE_ISSUE_DAYS = 30
MERGED_BRANCH_LOOKBACK_DAYS = 90


def collect_hygiene(ctx: CollectContext) -> list[Signal]:
    gh = ctx.github()
    issues = gh.list_issues_least_recently_updated(per_page=100)
    cutoff = ctx.now - timedelta(days=STALE_ISSUE_DAYS)
    stale = [i for i in issues if _parse_ts(i["updated_at"]) < cutoff]
    unlabelled = [i for i in issues if not i["labels"]]
    signals = []
    if stale:
        signals.append(
            ctx.signal(
                "hygiene",
                key=("stale-issues",),
                title=f"{len(stale)} open issue(s) untouched for {STALE_ISSUE_DAYS}+ days",
                evidence=[
                    Evidence(
                        id=evidence_id("hygiene", "issue", i["number"]),
                        kind="issue",
                        ref=f"#{i['number']}",
                        quote=i["title"][:120],
                    )
                    for i in stale[:10]
                ],  # fmt: skip
                strength=0.3,
                facts={"count": len(stale)},
            )
        )
    if unlabelled:
        signals.append(
            ctx.signal(
                "hygiene",
                key=("unlabelled-issues",),
                title=f"{len(unlabelled)} open issue(s) have no labels",
                evidence=[
                    Evidence(
                        id=evidence_id("hygiene", "issue", i["number"]),
                        kind="issue",
                        ref=f"#{i['number']}",
                        quote=i["title"][:120],
                    )
                    for i in unlabelled[:10]
                ],  # fmt: skip
                strength=0.3,
                facts={"count": len(unlabelled)},
            )
        )
    merged = gh.list_merged_pull_requests(
        base=ctx.branch,
        since=ctx.now - timedelta(days=MERGED_BRANCH_LOOKBACK_DAYS),
        until=ctx.now,
        limit=100,
    )
    branches = {b.name for b in gh.list_branches()}
    left = sorted(
        {p["head"] for p in merged if p.get("head") and p["head"] in branches} - {ctx.branch}
    )
    if left:
        signals.append(
            ctx.signal(
                "hygiene",
                key=("merged-branches",),
                title=f"{len(left)} branch(es) still exist after their PR merged",
                evidence=[
                    Evidence(id=evidence_id("hygiene", "branch", b), kind="fact", ref=b)
                    for b in left[:10]
                ],
                strength=0.3,
                facts={"count": len(left)},
            )
        )
    return signals


def _parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# ---- learning: the same lesson, learned again and again ---------------------------------

LEARNING_REPEAT_MIN = 3
_LEARNING_KINDS = {"technical", "risk", "process", "ops"}


def normalise_fact(fact: str) -> str:
    text = fact.lower()
    text = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27,}", "#", text)  # uuids
    text = re.sub(r"\b[0-9a-f]{7,40}\b", "#", text)  # shas, short ids
    text = re.sub(r"\d+", "#", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:80]


def collect_learning(ctx: CollectContext) -> list[Signal]:
    assert ctx.learning_facts is not None
    groups: dict[str, list[str]] = defaultdict(list)
    for f in ctx.learning_facts():
        if f.kind in _LEARNING_KINDS:
            groups[normalise_fact(f.fact)].append(f.fact)
    signals = []
    for key, facts in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        if len(facts) < LEARNING_REPEAT_MIN:
            continue
        signals.append(
            ctx.signal(
                "learning",
                key=(key,),
                title=f"Learned {len(facts)} times: {facts[0][:140]}",
                evidence=[
                    Evidence(id=evidence_id("learning", key, n), kind="fact", ref=fact[:200])
                    for n, fact in enumerate(facts[:3])
                ],
                strength=0.6,
                facts={"times": len(facts)},
            )
        )
    return signals


DEFAULT_COLLECTORS: list[Collector] = [
    Collector("health", collect_health, needs=("samples",)),
    Collector("ci", collect_ci, needs=("github",)),
    Collector("workflows", collect_workflows, needs=("github",)),
    Collector("dependabot", collect_dependabot, needs=("github",)),
    Collector("hotspots", collect_hotspots, needs=("dossier", "github")),
    Collector("todo", collect_todo, needs=("tree",)),
    Collector("preflight", collect_preflight, needs=("checks",), timeout=SLOW_TIMEOUT_SECONDS),
    Collector("docs", collect_docs, needs=("github",)),
    Collector("hygiene", collect_hygiene, needs=("github",)),
    Collector("learning", collect_learning, needs=("learning",)),
    Collector("security", collect_security, needs=("github",)),
]
