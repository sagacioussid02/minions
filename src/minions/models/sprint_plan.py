"""Structured Sprint Proposal payload.

Replaces the free-form markdown blob the planning crew used to write to
``Decision.diff_or_plan``. The Manager-stage prompt now demands strict
JSON conforming to ``StructuredSprintPlan``. ``render_markdown()`` keeps
the legacy ``diff_or_plan`` field populated so email + existing UI keep
working with zero schema awareness.

See openspec/changes/sprint-tasks-memory/ for the full design.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

EffortLevel = Literal["xs", "s", "m", "l", "xl"]
WarRoomPriority = Literal["p0", "p1", "p2"]
# Provenance (#347 Phase 2): where an item came from, stamped by the
# planning Manager at synthesis time — "instruction" when the item directly
# carries out the operator's standing guidance, "crew" when the crew
# proposed it from its own signals. None means the plan predates the stamp
# (or the planner didn't say): the UI shows no tag rather than guessing.
PlanOrigin = Literal["instruction", "crew"]
# ten-sprint-plan D6: where the sprint's goal came from.
GoalSource = Literal["owner", "confirmed", "unconfirmed"]
ItemRisk = Literal["low", "medium", "high"]
# work-orders-plan-gate D1: the fixed DONE WHEN vocabulary. A check the
# planner writes outside this vocabulary is dropped, never a failed plan.
WorkCheckKind = Literal["exports", "test_passes", "file_contains", "base_tests_pass"]


class WorkCheck(BaseModel):
    """One machine-checkable DONE WHEN entry from the fixed vocabulary.

    ``arg`` is the symbol name (exports), the test name (test_passes) or
    the path (file_contains, with the expected content in ``text``).
    ``base_tests_pass`` takes neither.
    """

    model_config = ConfigDict(extra="ignore")

    kind: WorkCheckKind
    arg: str = ""
    text: str = ""


_CHECK_KIND_ALIASES = {
    "export": "exports",
    "exports": "exports",
    "test_passes": "test_passes",
    "testpasses": "test_passes",
    "file_contains": "file_contains",
    "filecontains": "file_contains",
    "base_tests_pass": "base_tests_pass",
    "base_test_pass": "base_tests_pass",
}

_BASE_TESTS_RE = re.compile(r"^base[_\s-]*tests?[_\s-]*pass(?:es)?$", re.IGNORECASE)
_EXPORTS_RE = re.compile(r"^exports?\s*:?\s+(.+)$", re.IGNORECASE)
_TEST_PASSES_RE = re.compile(r"^test[_\s-]+pass(?:es)?\s*:?\s+(.+)$", re.IGNORECASE)
_FILE_CONTAINS_RE = re.compile(r"^file[_\s-]+contains?\s*:?\s+(\S+)\s+(.+)$", re.IGNORECASE)


def _parse_check_string(raw: str) -> WorkCheck | None:
    """Coerce one planner-written check string, or None if unparseable."""
    s = raw.strip()
    if not s:
        return None
    if _BASE_TESTS_RE.match(s):
        return WorkCheck(kind="base_tests_pass")
    m = _EXPORTS_RE.match(s)
    if m:
        return WorkCheck(kind="exports", arg=m.group(1).strip())
    m = _TEST_PASSES_RE.match(s)
    if m:
        return WorkCheck(kind="test_passes", arg=m.group(1).strip())
    m = _FILE_CONTAINS_RE.match(s)
    if m:
        return WorkCheck(kind="file_contains", arg=m.group(1).strip(), text=m.group(2).strip())
    return None


def _coerce_work_check(entry: object) -> WorkCheck | None:
    """Coerce one checks entry (string / dict / WorkCheck); None = drop it."""
    if isinstance(entry, WorkCheck):
        return entry
    if isinstance(entry, str):
        return _parse_check_string(entry)
    if isinstance(entry, dict):
        kind_raw = str(entry.get("kind") or "").strip().lower().replace(" ", "_").replace("-", "_")
        kind = _CHECK_KIND_ALIASES.get(kind_raw)
        if kind is None:
            # A dict whose kind is written as a full string form
            # ("exports FormatMoney") may still parse as a check string.
            return _parse_check_string(str(entry.get("kind") or ""))
        arg = str(entry.get("arg") or "").strip()
        text = str(entry.get("text") or "").strip()
        if kind == "base_tests_pass":
            return WorkCheck(kind="base_tests_pass")
        if kind == "file_contains":
            if arg and not text and " " in arg:
                arg, text = arg.split(None, 1)
            if not arg or not text:
                return None
            return WorkCheck(kind="file_contains", arg=arg, text=text)
        if not arg:
            return None
        return WorkCheck(kind=kind, arg=arg)  # type: ignore[arg-type]
    return None


def render_work_check(check: WorkCheck) -> str:
    """Render a check back to its compact string form for markdown."""
    if check.kind == "exports":
        return f"exports {check.arg}"
    if check.kind == "test_passes":
        return f"test passes {check.arg}"
    if check.kind == "file_contains":
        return f"file contains {check.arg}: {check.text}"
    return "base tests pass"


class PlanItem(BaseModel):
    """One line item in a sprint section.

    Becomes a ``Task`` after the refinement crew runs (Phase 3). For Phase 1
    these are pure data on the Decision — clickable in the UI but not yet
    assigned to a specific agent.

    For items with ``estimated_effort`` of ``l`` or ``xl`` the planning
    crew may populate ``subtasks`` (recursive). When set, the refinement
    crew creates one Task per subtask (parent title prefixed) instead of
    one Task for the parent.
    """

    model_config = ConfigDict(extra="allow")

    title: str
    rationale: str = ""
    acceptance_criteria: str = ""
    estimated_effort: EffortLevel = "m"
    # Hint, not a hard assignment. The refinement crew resolves against the
    # real roster and may pick a different agent if the suggestion is
    # unavailable or ambiguous.
    suggested_owner_role: str | None = None
    # Sub-task decomposition (Phase B of enriched-sprint-planning). Empty
    # for normal items; populated for l/xl items the planning crew chose
    # to break down. Each subtask should be ``s`` or smaller in effort.
    subtasks: list[PlanItem] = Field(default_factory=list)
    # War Room mode (#178, D2): the item's relation to the declared outcome,
    # set by the planning crew only while a war room is live; None otherwise.
    war_room_priority: WarRoomPriority | None = None
    # Provenance stamp (#347 Phase 2): see PlanOrigin above. Optional and
    # backward-compatible — plans written before the stamp parse with None.
    origin: PlanOrigin | None = None
    # The repo paths the item expects to change (#178 D5). Optional; while a
    # war room is live, P0/P1 items whose files don't overlap run in parallel.
    files: list[str] = Field(default_factory=list)
    # Launch sprints (always-busy-crew task 6): the build order. Wave 1 lands
    # first; wave N+1 starts when wave N's PRs are merged. None means the
    # planner gave no order, and the item is not held back by one.
    wave: int | None = None
    # Project direction (project-direction B5): the milestone of the direction
    # in use this item serves, or None for off-roadmap work.
    milestone: str | None = None
    # ten-sprint-plan D5: the item's risk, stated by the crew. Required in
    # spirit when the sprint goal is unconfirmed (no high-risk work then).
    risk: ItemRisk | None = None
    # work-orders-plan-gate D1: the work order. `files` above is the IN
    # field; these are the rest of the order — identifiers the item relies
    # on existing, identifiers it creates, the fixed-vocabulary DONE WHEN
    # checks, and the NOT field (paths / symbols the diff must not touch).
    # All optional: plans written before this change parse with empties.
    symbols: list[str] = Field(default_factory=list)
    adds_symbols: list[str] = Field(default_factory=list)
    # delivery-floor-owner-feedback D7: the key of the KPI this order
    # moves, or None ("none" from the planner). Optional: plans written
    # before this change parse with None.
    kpi: str | None = None
    # delivery-floor-owner-feedback D6: the owner-feedback item ids this
    # order addresses (see minions/questions/feedback.py for the id
    # scheme). Optional: plans written before this change parse empty.
    addresses_feedback: list[str] = Field(default_factory=list)
    # crew-lead-loop D2: the prior sprint this order answers for its
    # below-floor close, naming that sprint (its sprint number as text,
    # e.g. "3"; a bare declaration is also accepted — see the validator).
    # Optional: plans written before this change parse with None.
    addresses_floor: str | None = None
    checks: list[WorkCheck] = Field(default_factory=list)
    not_paths: list[str] = Field(default_factory=list)
    not_symbols: list[str] = Field(default_factory=list)
    # company-knowledge K-3: ids of facts in the plan's pinned knowledge
    # baseline that this order rests on. Checked against that baseline after
    # planning; an id from anywhere else is dropped and recorded on the plan's
    # ``knowledge``. Optional: plans written before this change parse empty.
    evidence_facts: list[str] = Field(default_factory=list)

    @field_validator("evidence_facts", mode="before")
    @classmethod
    def _evidence_facts_text(cls, v: object) -> object:
        """Fact ids as text; anything else is dropped, not fatal."""
        if v is None:
            return []
        if isinstance(v, str):
            return [v.strip()] if v.strip() else []
        if isinstance(v, list):
            return [str(x).strip() for x in v if isinstance(x, str | int) and str(x).strip()]
        return []

    @field_validator("addresses_floor", mode="before")
    @classmethod
    def _addresses_floor_text(cls, v: object) -> object:
        """The prior sprint an order addresses, as text naming it.

        Accepts the sprint number (int or numeric text), a sprint label
        ("Sprint 3"), or a bare ``true`` declaration from the planner.
        Blank / false / malformed means the order makes no floor claim,
        never a failed plan — the value check then treats the prior
        below-floor result as unanswered by this order."""
        if v is None or v is False:
            return None
        if v is True:
            return "prior"
        if isinstance(v, int):
            return str(v) if v >= 1 else None
        if isinstance(v, str):
            s = v.strip()
            if not s or s.lower() in ("false", "none", "no"):
                return None
            return "prior" if s.lower() in ("true", "yes") else s
        return None

    @field_validator("kpi", mode="before")
    @classmethod
    def _kpi_text(cls, v: object) -> object:
        """A KPI key as text; "none", blank or malformed means no KPI.

        The planner writes the key it moves or "none"; anything that is
        not a usable key string is dropped, never a failed plan.
        """
        if not isinstance(v, str):
            return None
        s = v.strip()
        return s if s and s.lower() != "none" else None

    @field_validator("risk", mode="before")
    @classmethod
    def _risk_text(cls, v: object) -> object:
        """An unknown risk word is "not stated", never a failed plan."""
        if isinstance(v, str) and v.strip().lower() in ("low", "medium", "high"):
            return v.strip().lower()
        return None

    @field_validator("milestone", mode="before")
    @classmethod
    def _milestone_text(cls, v: object) -> object:
        """A blank or non-text milestone means off-roadmap, not a failed plan."""
        if not isinstance(v, str) or not v.strip():
            return None
        return v.strip()

    @field_validator("wave", mode="before")
    @classmethod
    def _wave_positive(cls, v: object) -> object:
        """A bad wave is dropped (the item just runs unordered), not fatal."""
        if v is None or isinstance(v, bool):
            return None
        try:
            n = int(str(v).strip())
        except ValueError:
            return None
        return n if n >= 1 else None

    @field_validator(
        "files",
        "symbols",
        "adds_symbols",
        "not_paths",
        "not_symbols",
        "addresses_feedback",
        mode="before",
    )
    @classmethod
    def _files_list(cls, v: object) -> object:
        """A bad list value is dropped, not fatal (files only enables fan-out)."""
        if v is None:
            return []
        if isinstance(v, str):
            return [v] if v.strip() else []
        if isinstance(v, list):
            return [str(f).strip() for f in v if str(f).strip()]
        return []

    @field_validator("checks", mode="before")
    @classmethod
    def _checks_list(cls, v: object) -> object:
        """Checks outside the fixed vocabulary are dropped, never fatal.

        The planner may write a check as a string ("exports FormatMoney",
        "test passes TestFormatMoney", "file contains tally.go
        FormatMoney", "base tests pass"), as a structured dict, or as a
        WorkCheck; anything that does not coerce is dropped.
        """
        if v is None:
            return []
        if isinstance(v, (str, dict, WorkCheck)):
            v = [v]
        if not isinstance(v, list):
            return []
        out: list[WorkCheck] = []
        for entry in v:
            parsed = _coerce_work_check(entry)
            if parsed is not None:
                out.append(parsed)
        return out

    @field_validator("war_room_priority", mode="before")
    @classmethod
    def _normalise_war_room_priority(cls, v: object) -> object:
        """Accept "P0" / " p1 "; anything that isn't p0-p2 is dropped, not fatal."""
        if v is None:
            return None
        s = str(v).strip().lower()
        return s if s in ("p0", "p1", "p2") else None

    @field_validator("origin", mode="before")
    @classmethod
    def _normalise_origin(cls, v: object) -> object:
        """Accept "Instruction" / " crew "; anything else is dropped, not fatal.

        An unrecognised stamp must never fail the plan — it just leaves the
        item untagged, which the UI renders as "origin not recorded".
        """
        if v is None:
            return None
        s = str(v).strip().lower()
        return s if s in ("instruction", "crew") else None


class StructuredSprintPlan(BaseModel):
    """Typed sprint proposal payload."""

    model_config = ConfigDict(extra="allow")

    goal: str  # one-line theme for the sprint
    features: list[PlanItem] = Field(default_factory=list)
    bugs: list[PlanItem] = Field(default_factory=list)
    tech_debt: list[PlanItem] = Field(default_factory=list)
    ops: list[PlanItem] = Field(default_factory=list)
    docs: list[PlanItem] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    # Meeting minutes from the multi-voice debate (Phase A of
    # enriched-sprint-planning). One short line per "X pushed Y,
    # accepted/rejected because Z" turn. Empty list for the legacy
    # 3-agent path and for fallbacks.
    discussion: list[str] = Field(default_factory=list)
    # The direction version the plan was made against (project-direction B5);
    # None when no direction existed. Stamped by planning, not the model.
    direction_version: int | None = None
    # sprint-audit D6: what this plan changes after a thin or invalid sprint
    # (written by the crew), and the verdict it was made after (stamped).
    addresses_audit: str = ""
    audit_verdict: str | None = None
    # ten-sprint-plan D6: where the goal came from (None: the crew wrote it
    # with no settled goal), and the direction milestone the sprint serves.
    goal_source: GoalSource | None = None
    milestone: str = ""
    # delivery-floor-owner-feedback D6: the PO's explicit response per
    # owner-feedback item id it answers without an order ("not doing X
    # because …"), and — stamped by planning after the corrective retry,
    # never written by the planner — the items still unaddressed, as
    # "Not addressed: …" lines. Both empty on plans predating the gate.
    feedback_responses: dict[str, str] = Field(default_factory=dict)
    feedback_unaddressed: list[str] = Field(default_factory=list)
    # crew-lead-loop D2: the PO's explicit response to the prior sprint's
    # below-floor close, written by the planner and rendered in the
    # proposal where the owner reads it (the feedback_responses pattern).
    # Empty on plans predating the value check or with no such close.
    floor_response: str = ""
    # Stamped by planning after the corrective retry, never written by
    # the planner: how the plan answered the prior below-floor close
    # ("order" / "response" / "unanswered"), the stamp line when it did
    # not answer it, and — D16 Phase A — whether the plan is stamped
    # response-only (a second consecutive response-only answer).
    floor_answer: str | None = None
    floor_unaddressed: list[str] = Field(default_factory=list)
    floor_response_only: bool = False
    # clean-sprint-unblock PR-C (D-D5 third state): stamped by planning
    # when this plan's predecessor sprint has no VERIFIED terminal
    # close receipt (unverified / legacy-unknown / fallback-released).
    # "prior close unverified" — never indistinguishable from a first
    # sprint, which carries neither field.
    prior_close_unverified: bool = False
    prior_close_stamp: str = ""
    # company-knowledge K-3: stamped by planning, never written by the
    # planner: the knowledge baseline the plan was made from (id, version,
    # repo SHA), citation coverage and rejected citations; or why there was
    # none. Empty on plans predating the change.
    knowledge: dict[str, Any] = Field(default_factory=dict)

    @field_validator("floor_response", mode="before")
    @classmethod
    def _floor_response_text(cls, v: object) -> object:
        """A PO floor response as text; malformed means no response."""
        return v.strip() if isinstance(v, str) else ""

    @field_validator("floor_answer", mode="before")
    @classmethod
    def _floor_answer_text(cls, v: object) -> object:
        """The stamped floor-answer kind; unknown kinds are dropped."""
        if isinstance(v, str) and v.strip().lower() in ("order", "response", "unanswered"):
            return v.strip().lower()
        return None

    @field_validator("floor_unaddressed", mode="before")
    @classmethod
    def _floor_unaddressed(cls, v: object) -> object:
        """Stamp lines as text; anything else is dropped, not fatal."""
        if v is None:
            return []
        if isinstance(v, str):
            return [v] if v.strip() else []
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    @field_validator("feedback_responses", mode="before")
    @classmethod
    def _feedback_responses(cls, v: object) -> object:
        """Item id → PO response text; malformed entries are dropped,
        never a failed plan (the gate then flags the item unaddressed)."""
        if not isinstance(v, dict):
            return {}
        out: dict[str, str] = {}
        for key, value in v.items():
            k, text = str(key).strip(), str(value).strip() if value is not None else ""
            if k and text:
                out[k] = text
        return out

    @field_validator("feedback_unaddressed", mode="before")
    @classmethod
    def _feedback_unaddressed(cls, v: object) -> object:
        """Stamp lines as text; anything else is dropped, not fatal."""
        if v is None:
            return []
        if isinstance(v, str):
            return [v] if v.strip() else []
        if isinstance(v, list):
            return [str(x).strip() for x in v if str(x).strip()]
        return []

    def total_items(self) -> int:
        return sum(len(getattr(self, k)) for k in ("features", "bugs", "tech_debt", "ops", "docs"))

    def render_markdown(self) -> str:
        """Render to the legacy ``diff_or_plan`` markdown shape.

        Sections with no items are omitted entirely. Risks render as a
        single trailing block so the email / existing UI does not have to
        treat them specially.
        """
        lines: list[str] = []
        lines.append(f"**Sprint goal:** {self.goal}".strip())
        if self.goal_source is not None:
            from minions.settings.wording import GOAL_SOURCE

            lines.append(f"_{GOAL_SOURCE[self.goal_source]}_")
        lines.append("")
        if self.audit_verdict and self.addresses_audit:
            lines.append(
                f"**After the last sprint's audit ({self.audit_verdict}):** {self.addresses_audit}"
            )
            lines.append("")
        for section_key, label in (
            ("features", "Features"),
            ("bugs", "Bugs"),
            ("tech_debt", "Tech Debt"),
            ("ops", "Ops"),
            ("docs", "Docs"),
        ):
            items: list[PlanItem] = getattr(self, section_key)
            if not items:
                continue
            lines.append(f"### {label} ({len(items)})")
            for item in items:
                owner = f" → {item.suggested_owner_role}" if item.suggested_owner_role else ""
                label = f"{item.war_room_priority.upper()} " if item.war_room_priority else ""
                lines.append(f"- {label}**{item.title}** [{item.estimated_effort}]{owner}")
                if item.kpi:
                    lines.append(f"  - _kpi_: {item.kpi}")
                if item.addresses_feedback:
                    lines.append(f"  - _addresses feedback_: {', '.join(item.addresses_feedback)}")
                if item.addresses_floor:
                    lines.append(f"  - _addresses floor_: {item.addresses_floor}")
                if item.rationale:
                    lines.append(f"  - _why_: {item.rationale}")
                if item.acceptance_criteria:
                    lines.append(f"  - _done when_: {item.acceptance_criteria}")
                # work-orders-plan-gate D1: the owner reads the same order
                # the engineer gets — print it under the item when present.
                if item.files:
                    lines.append(f"  - _scope_: {', '.join(item.files)}")
                if item.symbols:
                    lines.append(f"  - _relies on_: {', '.join(item.symbols)}")
                if item.adds_symbols:
                    lines.append(f"  - _adds_: {', '.join(item.adds_symbols)}")
                if item.checks:
                    rendered = ", ".join(render_work_check(c) for c in item.checks)
                    lines.append(f"  - _done when (checked)_: {rendered}")
                not_entries = list(item.not_paths) + list(item.not_symbols)
                if not_entries:
                    lines.append(f"  - _not_: {', '.join(not_entries)}")
            lines.append("")
        if self.feedback_responses:
            # delivery-floor-owner-feedback D6: the PO's answers to owner
            # feedback it did not turn into an order, where the owner
            # reads the proposal.
            lines.append("### Owner feedback responses")
            for item_id, response in self.feedback_responses.items():
                lines.append(f"- {item_id}: {response}")
            lines.append("")
        if self.feedback_unaddressed:
            lines.append("### Owner feedback not addressed")
            for line in self.feedback_unaddressed:
                lines.append(f"- {line}")
            lines.append("")
        if self.floor_response:
            # crew-lead-loop D2: the PO's answer to the prior sprint's
            # below-floor close, where the owner reads the proposal.
            lines.append("### Prior sprint floor response")
            lines.append(f"- {self.floor_response}")
            lines.append("")
        if self.floor_response_only:
            # crew-lead-loop D16 (Phase A): a second consecutive
            # response-only answer is stamped, visibly, on the plan.
            lines.append("### Prior sprint floor: response-only")
            lines.append(
                "- Stamped response-only: a floor response counted as green "
                "once already; this plan answers a second consecutive "
                "below-floor close with a response and no order."
            )
            lines.append("")
        if self.floor_unaddressed:
            lines.append("### Prior sprint floor not addressed")
            for line in self.floor_unaddressed:
                lines.append(f"- {line}")
            lines.append("")
        if self.risks:
            lines.append("### Risks")
            for risk in self.risks:
                lines.append(f"- {risk}")
            lines.append("")
        if self.discussion:
            lines.append("### Discussion")
            for turn in self.discussion:
                lines.append(f"- {turn}")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    @classmethod
    def fallback_from_markdown(
        cls, markdown: str, goal: str = "Sprint proposal"
    ) -> StructuredSprintPlan:
        """Wrap raw markdown as a single ``features`` item.

        Used when the LLM's JSON output cannot be parsed even after a
        retry. The sprint is never dropped — the operator still sees the
        raw content, just as a single chunk.
        """
        return cls(
            goal=goal,
            features=[
                PlanItem(
                    title="Sprint plan (unstructured)",
                    rationale="Planning crew did not produce a structured plan; "
                    "raw content preserved verbatim below.",
                    acceptance_criteria=markdown,
                    estimated_effort="m",
                )
            ],
        )
