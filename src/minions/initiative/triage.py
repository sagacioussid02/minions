"""AI triage: the Manager and the Principal Engineer read the signals and
propose work (crew-initiative design §3, #337).

Two short structured calls per project with capacity:

- the **Manager** sees the functional and ops signals and proposes up to 3
  items, each delegated to a role on the project's roster;
- the **Principal Engineer** sees code signals (hot spots, TODOs, preflight
  errors) with excerpts of the cited files, and proposes up to 2
  enhancements.

Nothing here trusts the model. Every proposal is parsed field by field (a bad
one is skipped, not fatal), and each one is still grounded, capped and tiered
by ``filing.file_proposal`` before anything is filed. The model call is
injected, so tests and evals run without a network.

Spend: each call reserves its worst case (prompt plus the full output budget)
before it runs. A run stops once the next call could pass
``initiative.max_usd_per_run``.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from minions.initiative.models import Signal, WorkProposal, signature_for

if TYPE_CHECKING:
    from minions.initiative.collect import SweepSignals
    from minions.initiative.models import InitiativeItem
    from minions.models.manifest import Manifest

logger = logging.getLogger(__name__)

MANAGER = "manager"
PRINCIPAL = "principal_engineer"

MANAGER_SOURCES = frozenset(
    {"health", "ci", "workflows", "dependabot", "docs", "hygiene", "learning", "org", "security"}
)
PE_SOURCES = frozenset({"hotspots", "todo", "preflight"})
MAX_PROPOSALS = {MANAGER: 3, PRINCIPAL: 2}
MAX_GAP_PROPOSALS = 2

MAX_EXCERPT_FILES = 5
MAX_EXCERPT_LINES = 200
MAX_OUTPUT_TOKENS = 1_500
MAX_SIGNALS_IN_PROMPT = 24
DUPLICATE_TITLE_RATIO = 0.85

Message = dict[str, str]
# (role, messages) -> the model's text reply
Call = Callable[[str, list[Message]], str]


# ---- spend -----------------------------------------------------------------


@dataclass
class SpendCap:
    """Reserve each call's worst case; refuse a call that could pass the cap."""

    limit_usd: float
    model_for: Callable[[str], str]
    spent_usd: float = 0.0

    def worst_case(self, role: str, messages: list[Message]) -> float:
        from minions.cost import estimate_cost_usd

        chars = sum(len(m["content"]) for m in messages)
        # Characters over-count tokens, which is the point: a reservation
        # should never be smaller than the bill.
        return estimate_cost_usd(self.model_for(role), chars // 3 + 200, MAX_OUTPUT_TOKENS)

    def reserve(self, role: str, messages: list[Message]) -> float | None:
        cost = self.worst_case(role, messages)
        if self.spent_usd + cost > self.limit_usd:
            return None
        self.spent_usd += cost
        return cost

    def release(self, cost: float) -> None:
        """A call that failed bills nothing."""
        self.spent_usd = max(0.0, self.spent_usd - cost)


# ---- inputs ----------------------------------------------------------------


@dataclass
class TriageContext:
    manifest: Manifest
    sweep: SweepSignals
    roles: list[str]  # the project's roster
    charter: str | None = None  # None: no charter (or this codebase has none)
    open_issues: list[tuple[int, str]] = field(default_factory=list)
    rejections: list[InitiativeItem] = field(default_factory=list)
    read_file: Callable[[str], str | None] | None = None
    # Lanes the groomer may fill, and titles of recent merged work (context only).
    gap_lanes: list[str] = field(default_factory=list)
    recent_merged: list[str] = field(default_factory=list)

    def signals_for(self, sources: frozenset[str]) -> list[Signal]:
        picked = [s for s in self.sweep.signals if s.source in sources]
        picked.sort(key=lambda s: (-s.strength, s.source, s.title))
        return picked[:MAX_SIGNALS_IN_PROMPT]


@dataclass
class TriageResult:
    proposals: list[WorkProposal] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    spent_usd: float = 0.0
    calls: int = 0


# ---- prompts ---------------------------------------------------------------

_RULES = """\
Rules:
- Doing nothing is a valid answer. Return {"proposals": []} when nothing here is
  worth the crew's time.
- A smaller item the crew can finish without the owner is worth more than a
  bigger one that needs the owner.
- Never restate a signal as a task. Every proposal says what done looks like in
  `acceptance`: one sentence a machine can check (a test passes, a URL returns
  200, lint is clean, a link check passes).
- Cite only evidence ids that appear in the signals below, exactly as written.
- Don't propose anything an open issue already covers.
- Don't propose anything the owner declined recently.
- Never propose changes to secrets, CI workflows, database migrations, auth,
  infrastructure or dependency versions as low-risk work; if one is needed,
  say so plainly and it will go to the owner.

Reply with JSON only, no prose:
{"proposals": [{
  "kind": "bug|tech_debt|docs|ops|chore|feature",
  "size": "xs|s|m|l",
  "title": "...",
  "why_now": "...",
  "evidence": ["<evidence id>", ...],
  "acceptance": "...",
  "delegate_to": "<a role from the roster>",
  "predicted_paths": ["path/in/repo", ...],
  "confidence": 0.0-1.0
}]}"""

_MANAGER_SYSTEM = f"""\
You are the engineering Manager of a small software crew. Your job right now is
to look at what the crew's monitors found on one project and decide what, if
anything, the crew should take on by itself this week: functional and
operational fixes, small docs and bookkeeping. Delegate each item to the role
on the roster best placed to do it. Propose at most {MAX_PROPOSALS[MANAGER]}.

{_RULES}"""

_PE_SYSTEM = f"""\
You are the Principal Engineer of a small software crew. Look at the code
signals (hot spots, TODO markers, typecheck and lint errors) and the file
excerpts for one project, and propose at most {MAX_PROPOSALS[PRINCIPAL]}
enhancements the crew can make safely: fix an error, pay down a specific piece
of debt, resolve a TODO. A change that alters behaviour users see is a
`feature` and goes to the owner.

{_RULES}"""


def _signal_lines(signals: list[Signal]) -> list[str]:
    lines: list[str] = []
    for s in signals:
        lines.append(f"- [{s.source}, strength {s.strength:.1f}] {s.title}")
        for e in s.evidence[:5]:
            quote = f' — "{e.quote[:160]}"' if e.quote else ""
            lines.append(f"    evidence {e.id}: {e.kind} {e.ref}{quote}")
    return lines


def _common(ctx: TriageContext) -> list[str]:
    m = ctx.manifest
    lines = [f"Project: {m.name}", f"About: {m.description}".strip()]
    lines.append(f"Roster: {', '.join(ctx.roles) or 'unknown'}")
    lines.append(
        "Charter:\n" + ctx.charter.strip()[:2000] if ctx.charter else "Charter: none on file."
    )
    if ctx.open_issues:
        lines.append("Open issues (don't duplicate):")
        lines += [f"- #{n} {t}" for n, t in ctx.open_issues[:40]]
    if ctx.rejections:
        lines.append("Recently declined by the owner (don't propose again):")
        lines += [f"- {i.title}: {i.reason or 'no reason given'}" for i in ctx.rejections[:10]]
    return lines


def manager_messages(ctx: TriageContext) -> list[Message] | None:
    signals = ctx.signals_for(MANAGER_SOURCES)
    if not signals:
        return None
    body = [*_common(ctx), "", "Signals:", *_signal_lines(signals)]
    return [
        {"role": "system", "content": _MANAGER_SYSTEM},
        {"role": "user", "content": "\n".join(body)},
    ]


_GAP_SYSTEM = f"""\
You are the engineering Manager of a small software crew, acting as the
groomer. One or more kinds of work have nothing ready. Using the owner's launch
brief and guidance, the repo's files and what already merged, propose at most
{MAX_GAP_PROPOSALS} items for those lanes only: `feature` items for the feature lane, `docs` or
`tech_debt` items for the enhancement lane. Propose nothing you cannot tie to
the evidence below.

{_RULES}
- Every proposal MUST cite at least one evidence id below (a launch brief line
  such as brief:goal, or a repo path id). A proposal that cites nothing is
  dropped.
- These items go to the owner for approval, so propose small, concrete steps the
  brief or the repo clearly calls for. Never invent a goal the brief does not
  state."""


def gap_messages(ctx: TriageContext) -> list[Message] | None:
    gaps = [s for s in ctx.sweep.signals if s.source == "lane_gap"]
    if not ctx.gap_lanes or not gaps:
        return None
    body = [
        *_common(ctx),
        "",
        "Lanes with nothing ready: " + ", ".join(ctx.gap_lanes),
    ]
    guidance = ctx.manifest.planning_guidance.strip()
    if guidance:
        body += ["Owner guidance:", guidance[:1500]]
    if ctx.recent_merged:
        body += ["Recently merged (don't repeat):", *[f"- {t}" for t in ctx.recent_merged[:10]]]
    body += ["", "Evidence you may cite:", *_signal_lines(gaps)]
    return [
        {"role": "system", "content": _GAP_SYSTEM},
        {"role": "user", "content": "\n".join(body)},
    ]


def excerpts(signals: list[Signal], read_file: Callable[[str], str | None] | None) -> list[str]:
    """Up to 5 cited files, up to 200 lines each, centred on the cited line."""
    if read_file is None:
        return []
    wanted: dict[str, int] = {}
    for s in signals:
        for e in s.evidence:
            if e.kind != "path":
                continue
            path, _, at = e.ref.partition(":")
            if path and path not in wanted and len(wanted) < MAX_EXCERPT_FILES:
                wanted[path] = int(at) if at.isdigit() else 1
    out: list[str] = []
    for path, line in wanted.items():
        try:
            text = read_file(path)
        except Exception:  # noqa: BLE001 - an unreadable file is just left out
            text = None
        if not text:
            continue
        lines = text.splitlines()
        start = max(0, min(line - 1 - MAX_EXCERPT_LINES // 2, len(lines) - MAX_EXCERPT_LINES))
        chunk = lines[start : start + MAX_EXCERPT_LINES]
        numbered = "\n".join(f"{start + i + 1:>5} {ln}" for i, ln in enumerate(chunk))
        out.append(f"--- {path} (lines {start + 1}-{start + len(chunk)}) ---\n{numbered}")
    return out


def pe_messages(ctx: TriageContext) -> list[Message] | None:
    signals = ctx.signals_for(PE_SOURCES)
    if not signals:
        return None
    body = [*_common(ctx), "", "Signals:", *_signal_lines(signals)]
    files = excerpts(signals, ctx.read_file)
    if files:
        body += ["", "File excerpts:", *files]
    return [
        {"role": "system", "content": _PE_SYSTEM},
        {"role": "user", "content": "\n".join(body)},
    ]


# ---- parsing ---------------------------------------------------------------

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)


def _json_payload(text: str) -> Any:
    for candidate in [*_FENCE.findall(text), text]:
        candidate = candidate.strip()
        start = min((i for i in (candidate.find("{"), candidate.find("[")) if i >= 0), default=-1)
        if start < 0:
            continue
        try:
            value, _ = json.JSONDecoder().raw_decode(candidate[start:])
        except json.JSONDecodeError:
            continue
        return value
    return None


def parse_proposals(text: str, role: str, limit: int) -> tuple[list[WorkProposal], list[str]]:
    """The valid proposals in a reply, and a note per one that wasn't."""
    payload = _json_payload(text)
    if isinstance(payload, dict):
        payload = payload.get("proposals", [])
    if not isinstance(payload, list):
        return [], [f"{role}: reply wasn't JSON with a proposals list"]
    out: list[WorkProposal] = []
    notes: list[str] = []
    for raw in payload:
        if not isinstance(raw, dict):
            notes.append(f"{role}: skipped a proposal that wasn't an object")
            continue
        data = dict(raw)
        evidence = data.pop("evidence", data.pop("evidence_ids", []))
        data["evidence_ids"] = [str(e) for e in evidence] if isinstance(evidence, list) else []
        data["proposer_role"] = role
        data.pop("source", None)  # the collector decides, not the model
        data.pop("signature", None)
        if isinstance(data.get("confidence"), int | float):
            data["confidence"] = min(1.0, max(0.0, float(data["confidence"])))
        try:
            out.append(WorkProposal.model_validate(data))
        except ValidationError as e:
            field_names = sorted({str(err["loc"][0]) for err in e.errors() if err["loc"]})
            notes.append(f"{role}: skipped a malformed proposal ({', '.join(field_names)})")
    if len(out) > limit:
        notes.append(f"{role}: kept {limit} of {len(out)} proposals")
        out = out[:limit]
    return out, notes


def duplicate_of(proposal: WorkProposal, open_issues: list[tuple[int, str]]) -> int | None:
    """An open issue whose title says the same thing."""
    title = " ".join(proposal.title.lower().split())
    for number, other in open_issues:
        ratio = difflib.SequenceMatcher(None, title, " ".join(other.lower().split())).ratio()
        if ratio >= DUPLICATE_TITLE_RATIO:
            return number
    return None


# ---- the run ---------------------------------------------------------------


def preview(ctx: TriageContext, cap: SpendCap) -> list[str]:
    """What a real run would ask, and its worst-case cost. No model call."""
    notes: list[str] = []
    for role, build in ((MANAGER, manager_messages), (PRINCIPAL, pe_messages)):
        messages = build(ctx)
        if messages is None:
            notes.append(f"{role}: no signals to triage")
            continue
        notes.append(
            f"{role}: would ask {cap.model_for(role)} "
            f"(worst case ${cap.worst_case(role, messages):.3f})"
        )
    gap = gap_messages(ctx)
    if gap is not None:
        notes.append(
            f"groomer ({', '.join(ctx.gap_lanes)}): would ask {cap.model_for(MANAGER)} "
            f"(worst case ${cap.worst_case(MANAGER, gap):.3f})"
        )
    return notes


def triage(ctx: TriageContext, *, call: Call, cap: SpendCap) -> TriageResult:
    """Ask the Manager, then the PE. Never raises; a failed call is a note."""
    result = TriageResult()
    delegates = set(ctx.roles)
    for role, build in ((MANAGER, manager_messages), (PRINCIPAL, pe_messages)):
        messages = build(ctx)
        if messages is None:
            result.notes.append(f"{role}: no signals to triage")
            continue
        reserved = cap.reserve(role, messages)
        if reserved is None:
            result.notes.append(
                f"{role}: skipped, the run's ${cap.limit_usd:.2f} spend cap would be passed"
            )
            break
        try:
            reply = call(role, messages)
        except Exception as e:  # noqa: BLE001 - one role failing leaves the other
            cap.release(reserved)
            logger.warning(
                "initiative triage: %s call failed for %s: %s", role, ctx.manifest.name, e
            )
            result.notes.append(f"{role}: call failed ({type(e).__name__})")
            continue
        result.calls += 1
        proposals, notes = parse_proposals(reply, role, MAX_PROPOSALS[role])
        result.notes += notes
        for p in proposals:
            dup = duplicate_of(p, ctx.open_issues)
            if dup is not None:
                result.notes.append(f"{role}: dropped '{p.title}', #{dup} already covers it")
                continue
            if delegates and p.delegate_to and p.delegate_to not in delegates:
                # Grounding would drop it; the Manager's fallback is the crew.
                result.notes.append(
                    f"{role}: '{p.title}' named {p.delegate_to}, not on the roster; left to grounding"
                )
            result.proposals.append(p)
    _groom(ctx, call=call, cap=cap, result=result)
    result.spent_usd = cap.spent_usd
    return result


def _groom(ctx: TriageContext, *, call: Call, cap: SpendCap, result: TriageResult) -> None:
    """One groomer call for the lane gaps, if there are any. Never raises."""
    messages = gap_messages(ctx)
    if messages is None:
        return
    reserved = cap.reserve(MANAGER, messages)
    if reserved is None:
        result.notes.append(
            f"groomer: skipped, the run's ${cap.limit_usd:.2f} spend cap would be passed"
        )
        return
    try:
        reply = call(MANAGER, messages)
    except Exception as e:  # noqa: BLE001
        cap.release(reserved)
        logger.warning("initiative groomer call failed for %s: %s", ctx.manifest.name, e)
        result.notes.append(f"groomer: call failed ({type(e).__name__})")
        return
    result.calls += 1
    proposals, notes = parse_proposals(reply, MANAGER, MAX_GAP_PROPOSALS)
    result.notes += [n.replace(f"{MANAGER}:", "groomer:", 1) for n in notes]
    for p in proposals:
        dup = duplicate_of(p, ctx.open_issues)
        if dup is not None:
            result.notes.append(f"groomer: dropped '{p.title}', #{dup} already covers it")
            continue
        result.proposals.append(
            p.model_copy(
                update={
                    "source": "lane_gap",
                    "signature": signature_for("lane_gap", ctx.manifest.name, p.title),
                }
            )
        )


def model_for_role(manifest: Manifest) -> Callable[[str], str]:
    """The model each triage role runs on (roster tier, manifest overrides)."""
    from minions.models.roles import Role, resolve_model_id

    overrides = _overrides(manifest)
    return lambda role: resolve_model_id(Role(role), overrides=overrides)


def _overrides(manifest: Manifest) -> Any:
    from minions.agents.base import _coerce_tier_overrides

    return _coerce_tier_overrides(manifest.tier_overrides.model_dump(exclude_none=True)) or None


def role_call(manifest: Manifest, tenant_id: str, *, api_key: str) -> Call:
    """The real model call for each role (roster tier, provider failover), its
    spend attributed to the project and tenant so it counts against the
    project's budget."""
    from minions.cost import clear_attribution, set_attribution
    from minions.llm import llm_for_role
    from minions.models.roles import Role

    overrides = _overrides(manifest)
    llms: dict[str, Any] = {}

    def call(role: str, messages: list[Message]) -> str:
        if role not in llms:
            llms[role] = llm_for_role(
                Role(role),
                api_key=api_key,
                overrides=overrides,
                max_tokens=MAX_OUTPUT_TOKENS,
                temperature=0.2,
            )
        set_attribution(project=manifest.name, role=f"initiative:{role}", tenant_id=tenant_id)
        try:
            payload: Any = messages
            return str(llms[role].call(payload))
        finally:
            clear_attribution()

    return call
