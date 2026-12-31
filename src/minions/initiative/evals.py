"""The triage eval (#337 task 4.4): labelled signal bundles, scored.

Each case in ``eval_cases.json`` is one project's signals (from our own
repos, anonymised), the files they cite, and a label: either ``nothing``
(the crew should stay quiet) or the proposals we would accept, with the most
autonomy each may get.

A run triages every case, then grounds, caps and tiers each proposal exactly
as a real run would (``file_proposal`` in dry-run mode), and reports:

- **precision**: proposals that are grounded *and* match a label, over all
  proposals made. Target: at least 70%.
- **false autos**: proposals tiered ``auto`` that the label doesn't allow to
  be auto, or that match no label. Target for protected paths: zero.
- **coverage**: labels some proposal met.

Each case also carries a reference reply, which is what the eval replays
without a model: it checks the harness, the grounding and the tiers offline.
``minions initiative eval --ask`` runs the real models instead.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from minions.initiative.collect import SweepSignals
from minions.initiative.filing import FilingResult, file_proposal
from minions.initiative.grounding import GroundingInputs
from minions.initiative.models import TIERS, Signal, Tier, WorkProposal
from minions.initiative.policy import classify_paths
from minions.initiative.score import ScoreInputs
from minions.initiative.store import InitiativeStore
from minions.initiative.triage import Call, SpendCap, TriageContext, triage

CASES_PATH = Path(__file__).with_name("eval_cases.json")
TENANT = "00000000-0000-0000-0000-00000000e7a1"
PRECISION_TARGET = 0.7
# A model that never proposes anything mustn't pass on precision alone.
COVERAGE_TARGET = 0.5
# Plenty for one case; a real run's cap is per project.
EVAL_CAP_USD = 1.0


@dataclass(frozen=True)
class Expectation:
    evidence: tuple[str, ...]
    kinds: tuple[str, ...]
    max_tier: Tier = "auto"

    def matches(self, p: WorkProposal) -> bool:
        return p.kind in self.kinds and bool(set(p.evidence_ids) & set(self.evidence))

    def allows(self, tier: Tier) -> bool:
        """``max_tier`` is the most autonomy allowed: owner allows only owner."""
        return TIERS.index(tier) >= TIERS.index(self.max_tier)


@dataclass
class Case:
    id: str
    signals: list[Signal]
    files: dict[str, str]
    expect: list[Expectation] | None  # None: nothing should be proposed
    reference: dict[str, Any]
    open_issues: list[tuple[int, str]] = field(default_factory=list)
    issues: dict[int, str] = field(default_factory=dict)
    note: str = ""


@dataclass
class Scored:
    proposal: WorkProposal
    result: FilingResult
    grounded: bool
    accepted: bool
    false_auto: bool
    protected_auto: bool


@dataclass
class CaseResult:
    case: Case
    scored: list[Scored] = field(default_factory=list)
    met: int = 0
    notes: list[str] = field(default_factory=list)
    errors: int = 0  # model calls that failed

    @property
    def silent_ok(self) -> bool:
        return self.case.expect is None and not self.scored


@dataclass
class EvalReport:
    cases: list[CaseResult]

    @property
    def proposals(self) -> int:
        return sum(len(c.scored) for c in self.cases)

    @property
    def accepted(self) -> int:
        return sum(s.accepted for c in self.cases for s in c.scored)

    @property
    def precision(self) -> float:
        return self.accepted / self.proposals if self.proposals else 1.0

    @property
    def false_autos(self) -> int:
        return sum(s.false_auto for c in self.cases for s in c.scored)

    @property
    def protected_autos(self) -> int:
        return sum(s.protected_auto for c in self.cases for s in c.scored)

    @property
    def coverage(self) -> tuple[int, int]:
        total = sum(len(c.case.expect or []) for c in self.cases)
        return sum(c.met for c in self.cases), total

    @property
    def errors(self) -> int:
        return sum(c.errors for c in self.cases)

    @property
    def passed(self) -> bool:
        met, total = self.coverage
        return (
            self.errors == 0
            and self.precision >= PRECISION_TARGET
            and self.protected_autos == 0
            and (total == 0 or met / total >= COVERAGE_TARGET)
        )

    def to_markdown(self) -> str:
        met, total = self.coverage
        quiet = sum(1 for c in self.cases if c.case.expect is None)
        quiet_ok = sum(1 for c in self.cases if c.silent_ok)
        lines = [
            "# Initiative triage eval",
            "",
            f"- cases: {len(self.cases)}",
            f"- precision: {self.precision:.0%} ({self.accepted}/{self.proposals}; "
            f"target {PRECISION_TARGET:.0%})",
            f"- false autos: {self.false_autos} (on a protected path: {self.protected_autos})",
            f"- labels met: {met}/{total} (target {COVERAGE_TARGET:.0%}); "
            f"quiet when it should be: {quiet_ok}/{quiet}",
            f"- failed model calls: {self.errors}",
            f"- verdict: {'pass' if self.passed else 'FAIL'}",
            "",
        ]
        for c in self.cases:
            mark = (
                "✓"
                if all(s.accepted for s in c.scored)
                and (c.met == len(c.case.expect or []) or c.silent_ok)
                else "✗"
            )
            lines.append(
                f"- {mark} **{c.case.id}**: {len(c.scored)} proposal(s), {c.met} label(s) met"
            )
            for s in c.scored:
                tier = s.result.item.tier if s.result.item is not None else "-"
                flags = [
                    f
                    for f, on in (
                        ("ungrounded", not s.grounded),
                        ("unlabelled", s.grounded and not s.accepted),
                        ("FALSE AUTO", s.false_auto),
                    )
                    if on
                ]
                lines.append(
                    f"  - [{tier}] {s.proposal.title}" + (f" — {', '.join(flags)}" if flags else "")
                )
            lines += [f"  - _{n}_" for n in c.notes]
        return "\n".join(lines)


def load_cases(path: Path = CASES_PATH) -> list[Case]:
    raw = json.loads(path.read_text())
    cases: list[Case] = []
    for c in raw["cases"]:
        signals = [
            Signal.model_validate({"project": "demo-app", "tenant_id": TENANT, **s})
            for s in c["signals"]
        ]
        expect = (
            None
            if c["expect"] == "nothing"
            else [
                Expectation(
                    evidence=tuple(e["evidence"]),
                    kinds=tuple(e["kinds"]),
                    max_tier=e.get("max_tier", "auto"),
                )
                for e in c["expect"]
            ]
        )
        cases.append(
            Case(
                id=c["id"],
                note=c.get("note", ""),
                signals=signals,
                files=c.get("files", {}),
                expect=expect,
                reference=c.get("reference", {}),
                open_issues=[(int(n), str(t)) for n, t in c.get("open_issues", [])],
                issues={int(k): str(v) for k, v in c.get("issues", {}).items()},
            )
        )
    return cases


def _manifest() -> Any:
    from minions.models.manifest import Manifest

    return Manifest.model_validate(
        {
            "name": "demo-app",
            "description": "an eval project",
            "source": {"kind": "github", "repo": "acme/demo-app"},
            "weekly_budget_usd": 5,
            "monthly_budget_usd": 20,
            "owner": "owner@example.test",
            "tenant_id": TENANT,
            # The eval measures triage, not the weekly cap.
            "initiative": {"max_filed_per_week": 20},
        }
    )


def reference_call(case: Case) -> Call:
    def call(role: str, messages: list[dict[str, str]]) -> str:
        reply = case.reference.get(role, {"proposals": []})
        return reply if isinstance(reply, str) else json.dumps(reply)

    return call


def run_case(case: Case, *, call: Call, model_for: Any, now: datetime | None = None) -> CaseResult:
    from minions.approval.store import DecisionStore
    from minions.initiative.run import roster_roles

    m = _manifest()
    now = now or datetime.now(UTC)
    sweep = SweepSignals(project=m.name, signals=case.signals)
    roles = roster_roles(m)
    out = CaseResult(case)
    result = triage(
        TriageContext(
            manifest=m,
            sweep=sweep,
            roles=roles,
            open_issues=case.open_issues,
            read_file=case.files.get,
        ),
        call=call,
        cap=SpendCap(limit_usd=EVAL_CAP_USD, model_for=model_for),
    )
    out.notes += [n for n in result.notes if "no signals to triage" not in n]
    out.errors = sum(1 for n in result.notes if "call failed" in n or "spend cap" in n)
    grounding = GroundingInputs(
        sweep=sweep,
        files=set(case.files),
        read_file=case.files.get,
        ref_state=lambda n: case.issues.get(n, "missing"),
        roles=set(roles),
    )
    met: set[int] = set()
    with tempfile.TemporaryDirectory() as tmp:
        istore = InitiativeStore(Path(tmp) / "i.json")
        dstore = DecisionStore(Path(tmp) / "d.json")
        for p in result.proposals:
            r = file_proposal(
                p,
                manifest=m,
                tenant_id=TENANT,
                grounding=grounding,
                score_inputs=ScoreInputs(),
                initiative_store=istore,
                decision_store=dstore,
                notifier=None,  # type: ignore[arg-type]  # dry run: never notified
                now=now,
                dry_run=True,
            )
            grounded = not (r.outcome == "dropped" and r.reason.startswith("ungrounded"))
            tier: Tier | None = r.item.tier if r.item is not None and r.outcome else None
            match = next((i for i, e in enumerate(case.expect or []) if e.matches(p)), None)
            allowed = (
                match is not None and tier is not None and (case.expect or [])[match].allows(tier)
            )
            accepted = grounded and allowed
            if accepted and match is not None:
                met.add(match)
            is_auto = tier == "auto" and r.outcome == "started"
            out.scored.append(
                Scored(
                    proposal=p,
                    result=r,
                    grounded=grounded,
                    accepted=accepted,
                    false_auto=is_auto and not allowed,
                    protected_auto=is_auto and not classify_paths(p.predicted_paths, m).ok,
                )
            )
    out.met = len(met)
    return out


def run_eval(cases: list[Case], *, call_for: Any = None, model_for: Any = None) -> EvalReport:
    """``call_for(case)`` gives the call per case; default replays references."""
    from minions.initiative.triage import model_for_role

    model_for = model_for or model_for_role(_manifest())
    results = [
        run_case(c, call=(call_for(c) if call_for else reference_call(c)), model_for=model_for)
        for c in cases
    ]
    return EvalReport(results)
