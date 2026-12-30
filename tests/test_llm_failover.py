"""LLM provider failover (#225). See src/minions/llm_failover.py."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from minions import llm_failover
from minions.cost import estimate_cost_usd
from minions.llm_failover import (
    FailoverConfig,
    FailoverLLM,
    FailoverStep,
    FallbackBudgetError,
    LLMProvidersExhaustedError,
    build_failover_llm,
    classify_failure,
    worst_case_cost,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class StatusError(Exception):
    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message)
        self.status_code = status


class APIConnectionError(Exception):
    pass


class FakeLLM:
    def __init__(self, result: Any = "ok", *, max_tokens: int = 1000) -> None:
        self.result = result
        self.max_tokens = max_tokens
        self.stop: list[str] = []
        self.calls = 0

    def call(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result

    async def acall(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        return self.call(messages, *args, **kwargs)

    def supports_function_calling(self) -> bool:
        return True

    def supports_stop_words(self) -> bool:
        return True

    def get_context_window_size(self) -> int:
        return 200_000


def _step(
    label: str, llm: FakeLLM, *, out_per_m: float = 15.0, in_per_m: float = 3.0
) -> FailoverStep:
    return FailoverStep(label, "provider", llm, f"x/{label}", in_per_m, out_per_m)


def _cascade(*steps: FailoverStep, **kw: Any) -> tuple[FailoverLLM, list[tuple[str, str]]]:
    seen: list[tuple[str, str]] = []
    kw.setdefault("budget_guard", lambda step, amount_usd: None)
    llm = FailoverLLM.build(
        list(steps), on_fallback=lambda step, reason: seen.append((step.label, reason)), **kw
    )
    return llm, seen


# ---- trigger discipline ----------------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        StatusError(401, "invalid x-api-key"),
        StatusError(403, "forbidden"),
        StatusError(402, "payment required"),
        StatusError(400, "Your credit balance is too low to access the Anthropic API"),
        StatusError(429, "rate limit exceeded"),
        StatusError(500, "internal error"),
        StatusError(529, "Overloaded"),
        APIConnectionError("connection reset"),
        StatusError(None, "insufficient_quota"),
    ],
    ids=lambda e: f"{getattr(e, 'status_code', None)}-{e}",
)
def test_provider_availability_failures_cascade(exc: Exception) -> None:
    assert classify_failure(exc) == "availability"


@pytest.mark.parametrize(
    "exc",
    [
        StatusError(400, "messages: field required"),
        StatusError(404, "not found"),
        ValueError("bad response model"),
    ],
)
def test_request_errors_do_not_cascade(exc: Exception) -> None:
    assert classify_failure(exc) == "request"


# ---- the cascade -------------------------------------------------------------------


def test_a_credit_balance_failure_completes_on_step_two() -> None:
    primary = FakeLLM(StatusError(400, "Your credit balance is too low"))
    fallback = FakeLLM("from openrouter")
    llm, seen = _cascade(_step("anthropic", primary), _step("openrouter", fallback))
    assert llm.call("hi") == "from openrouter"
    assert llm.served_by == "openrouter"
    assert seen == [("openrouter", "anthropic: StatusError: Your credit balance is too low")]


def test_a_dead_key_completes_on_step_two() -> None:
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(401, "invalid_api_key"))),
        _step("openrouter", FakeLLM("ok")),
    )
    assert llm.call("hi") == "ok"


def test_a_malformed_request_fails_immediately_with_no_cascade() -> None:
    fallback = FakeLLM("never")
    llm, seen = _cascade(
        _step("anthropic", FakeLLM(StatusError(400, "messages: field required"))),
        _step("openrouter", fallback),
    )
    with pytest.raises(StatusError, match="field required"):
        llm.call("hi")
    assert fallback.calls == 0
    assert seen == []


def test_a_broken_fallback_step_skips_to_the_next() -> None:
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(529, "Overloaded"))),
        _step("openrouter", FakeLLM(StatusError(404, "model not found"))),
        _step("gemini-free", FakeLLM("free tier answer")),
    )
    assert llm.call("hi") == "free tier answer"
    assert llm.served_by == "gemini-free"


def test_all_providers_exhausted_is_one_clear_error() -> None:
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(401, "invalid_api_key"))),
        _step("openrouter", FakeLLM(StatusError(402, "no credits"))),
    )
    with pytest.raises(LLMProvidersExhaustedError) as e:
        llm.call("hi")
    assert [r.split(":")[0] for r in e.value.reasons] == ["anthropic", "openrouter"]
    assert "all LLM providers exhausted" in str(e.value)


def test_the_primary_serving_is_not_degraded() -> None:
    llm, seen = _cascade(_step("anthropic", FakeLLM("ok")), _step("openrouter", FakeLLM("no")))
    assert llm.call("hi") == "ok"
    assert seen == []


def test_the_async_path_cascades_too() -> None:
    llm, seen = _cascade(
        _step("anthropic", FakeLLM(StatusError(429, "rate limit"))),
        _step("openrouter", FakeLLM("async ok")),
    )
    assert asyncio.run(llm.acall("hi")) == "async ok"
    assert seen[0][0] == "openrouter"


# ---- price caps ---------------------------------------------------------------------


def test_a_fallback_over_the_per_call_cap_is_refused() -> None:
    pricey = FakeLLM("expensive", max_tokens=100_000)
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(529, "Overloaded"))),
        _step("openrouter", pricey, out_per_m=75.0),
        max_call_usd=0.75,
    )
    with pytest.raises(LLMProvidersExhaustedError, match="per-call cap"):
        llm.call("hi")
    assert pricey.calls == 0


def test_the_tenant_budget_guard_refuses_every_paid_fallback() -> None:
    def guard(step: FailoverStep, amount_usd: float) -> None:
        raise FallbackBudgetError("tenant budget reached ($100.00 of $100.00/mo)")

    fallback = FakeLLM("no")
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(429, "rate limit"))),
        _step("openrouter", fallback),
        budget_guard=guard,
    )
    with pytest.raises(LLMProvidersExhaustedError, match="tenant budget reached"):
        llm.call("hi")
    assert fallback.calls == 0


def test_worst_case_cost_counts_prompt_and_full_output() -> None:
    step = _step("x", FakeLLM(max_tokens=1_000_000), out_per_m=1.0)
    assert worst_case_cost(step, "") == pytest.approx(1.0, rel=0.01)


# ---- building the cascade from config ------------------------------------------------


def _primary() -> FakeLLM:
    p = FakeLLM()
    p.model = "claude-sonnet-4-6"  # type: ignore[attr-defined]
    return p


def _config() -> FailoverConfig:
    return llm_failover.load_config(REPO_ROOT / "config" / "llm_failover.json")


def _build(secrets: dict[str, str], model_id: str = "claude-sonnet-4-6") -> Any:
    return build_failover_llm(
        _primary(),
        model_id=model_id,
        api_key="anthropic-key",
        max_tokens=1000,
        temperature_kwargs={},
        config=_config(),
        secret=secrets.get,
    )


def test_the_shipped_config_builds_the_full_cascade_when_keys_exist() -> None:
    llm = _build({"openrouter-api-key": "or", "gemini-api-key": "gm"})
    assert [(s.label, s.kind) for s in llm.steps] == [
        ("anthropic", "primary"),
        ("openrouter", "provider"),
        ("anthropic-haiku", "cheaper"),
        ("gemini-free", "free"),
    ]
    assert llm.steps[1].model == "openrouter/anthropic/claude-sonnet-4.6"


def test_steps_without_a_key_are_skipped() -> None:
    llm = _build({})
    assert [s.label for s in llm.steps] == ["anthropic", "anthropic-haiku"]


def test_haiku_with_no_keys_is_wrapped_so_its_skipped_steps_stay_visible() -> None:
    # #284: no usable fallback is still worth naming at outage time, so the
    # primary is wrapped rather than returned bare.
    llm = _build({}, model_id="claude-haiku-4-5-20251001")
    assert isinstance(llm, FailoverLLM)
    assert [s.label for s in llm.steps] == ["anthropic"]
    assert llm.skipped == [
        "openrouter: skipped, no key configured",
        "gemini-free: skipped, no key configured",
    ]


def test_a_config_with_no_step_for_the_tier_returns_the_primary_bare() -> None:
    assert isinstance(
        build_failover_llm(
            _primary(), model_id="claude-sonnet-4-6", api_key="k", max_tokens=1000,
            temperature_kwargs={}, config=FailoverConfig(), secret={}.get,
        ),
        FakeLLM,
    )  # fmt: skip


def test_failover_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIONS_LLM_FAILOVER", "0")
    assert isinstance(_build({"openrouter-api-key": "or"}), FakeLLM)


def test_the_wrapper_looks_like_the_primary() -> None:
    llm = _build({"openrouter-api-key": "or"})
    assert llm.model == "claude-sonnet-4-6"
    assert llm.get_context_window_size() == 200_000
    assert llm.supports_function_calling()


def test_free_tier_spend_is_logged_at_its_real_price() -> None:
    _config()  # registers the config's pricing
    assert estimate_cost_usd("gemini-3.5-flash-lite", 1_000_000, 1_000_000) == 0.0
    assert estimate_cost_usd("openai/gemini-3.5-flash-lite", 1_000_000, 1_000_000) == 0.0
    # OpenRouter's Claude models price like Anthropic's.
    assert estimate_cost_usd("anthropic/claude-sonnet-4.6", 1_000_000, 0) == 3.0


def test_the_shipped_config_is_well_formed() -> None:
    raw = json.loads((REPO_ROOT / "config" / "llm_failover.json").read_text())
    assert raw["max_call_usd"] > 0
    for step in raw["steps"]:
        assert {"label", "kind", "key_secret", "models"} <= step.keys()
        assert step["kind"] in {"provider", "cheaper", "free"}


# ---- visibility ------------------------------------------------------------------------


def test_a_fallback_is_recorded_once_per_tenant_and_step(monkeypatch: pytest.MonkeyPatch) -> None:
    from minions import cost

    rows: list[Any] = []
    monkeypatch.setattr("minions.activity.append", lambda entry, **kw: rows.append(entry))
    monkeypatch.setattr(llm_failover, "_recorded", set())
    cost.set_attribution(project="demo-site", role="planning", tenant_id="t1")
    try:
        step = _step("openrouter", FakeLLM())
        llm_failover.record_fallback(step, "anthropic: 401")
        llm_failover.record_fallback(step, "anthropic: 401")
    finally:
        cost.clear_attribution()
    assert len(rows) == 1
    assert rows[0].event == "llm_fallback"
    assert rows[0].tenant_id == "t1"
    assert rows[0].extra == {"step": "openrouter", "kind": "provider", "model": "x/openrouter"}


# ---- exhaustion and config legibility (#284) ----------------------------------------------

CREDIT = StatusError(400, "Your credit balance is too low to access the Anthropic API")


def _build_with(primary: FakeLLM, secrets: dict[str, str], **kw: Any) -> Any:
    return build_failover_llm(
        primary, model_id="claude-sonnet-4-6", api_key="anthropic-key", max_tokens=1000,
        temperature_kwargs={}, config=_config(), secret=secrets.get,
        budget_guard=lambda step, amount_usd: None, on_fallback=lambda step, reason: None, **kw,
    )  # fmt: skip


def test_a_credit_outage_with_no_fallback_keys_names_every_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    primary = _primary()
    primary.result = CREDIT
    llm = _build_with(primary, {}, on_unconfigured=lambda labels: None)
    # The cheaper step shares the primary key, so it fails the same way.
    haiku = FakeLLM(CREDIT)
    llm.steps[1].llm = haiku
    with pytest.raises(LLMProvidersExhaustedError) as e:
        llm.call("hi")
    assert [r.split(":")[0] for r in e.value.reasons] == [
        "anthropic", "openrouter", "anthropic-haiku", "gemini-free",
    ]  # fmt: skip
    assert "credit balance" in e.value.reasons[0]
    assert e.value.reasons[1] == "openrouter: skipped, no key configured"
    assert "credit balance" in e.value.reasons[2]
    assert e.value.reasons[3] == "gemini-free: skipped, no key configured"
    assert str(e.value).startswith("all LLM providers exhausted: anthropic: ")


def test_a_primary_only_cascade_raises_exhausted_with_its_skipped_steps() -> None:
    primary = FakeLLM(CREDIT)
    primary.model = "claude-haiku-4-5-20251001"  # type: ignore[attr-defined]
    llm = build_failover_llm(
        primary, model_id="claude-haiku-4-5-20251001", api_key="k", max_tokens=1000,
        temperature_kwargs={}, config=_config(), secret={}.get,
        on_unconfigured=lambda labels: None,
    )  # fmt: skip
    with pytest.raises(LLMProvidersExhaustedError) as e:
        llm.call("hi")
    assert e.value.reasons[1:] == [
        "openrouter: skipped, no key configured",
        "gemini-free: skipped, no key configured",
    ]


def test_a_request_error_on_a_primary_only_cascade_still_surfaces_as_is() -> None:
    primary = FakeLLM(StatusError(400, "messages: field required"))
    primary.model = "claude-haiku-4-5-20251001"  # type: ignore[attr-defined]
    llm = build_failover_llm(
        primary, model_id="claude-haiku-4-5-20251001", api_key="k", max_tokens=1000,
        temperature_kwargs={}, config=_config(), secret={}.get,
        on_unconfigured=lambda labels: None,
    )  # fmt: skip
    with pytest.raises(StatusError):
        llm.call("hi")


def test_no_cross_account_key_is_flagged_and_any_one_clears_it() -> None:
    assert _build_with(_primary(), {}).unconfigured_cross_account == ["openrouter", "gemini-free"]
    assert _build_with(_primary(), {"gemini-api-key": "gm"}).unconfigured_cross_account == []
    assert _build_with(_primary(), {"openrouter-api-key": "or"}).unconfigured_cross_account == []


def test_the_unconfigured_warning_fires_on_calls_not_at_build() -> None:
    seen: list[list[str]] = []
    llm = _build_with(_primary(), {}, on_unconfigured=seen.append)
    assert seen == []
    llm.call("hi")
    asyncio.run(llm.acall("hi"))
    assert seen == [["openrouter", "gemini-free"], ["openrouter", "gemini-free"]]


def test_the_unconfigured_warning_is_one_activity_row_per_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from minions import cost

    rows: list[Any] = []
    monkeypatch.setattr("minions.activity.append", lambda entry, **kw: rows.append(entry))
    monkeypatch.setattr(llm_failover, "_warned_unconfigured", set())
    llm = _build_with(_primary(), {})
    cost.set_attribution(project="demo-site", role="planning", tenant_id="t1")
    try:
        for _ in range(5):
            llm.call("hi")
        cost.set_attribution(project="demo-site", role="planning", tenant_id="t2")
        llm.call("hi")
    finally:
        cost.clear_attribution()
    assert [r.tenant_id for r in rows] == ["t1", "t2"]
    assert rows[0].event == "llm_fallback_unconfigured"
    assert rows[0].extra == {"steps": ["openrouter", "gemini-free"]}
    assert "an Anthropic outage will stop this tenant's crews" in (rows[0].error or "")


def test_the_unconfigured_warning_skips_unattributed_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    rows: list[Any] = []
    monkeypatch.setattr("minions.activity.append", lambda entry, **kw: rows.append(entry))
    monkeypatch.setattr(llm_failover, "_warned_unconfigured", set())
    _build_with(_primary(), {}).call("hi")
    assert rows == []


def test_a_broken_unconfigured_hook_never_breaks_the_call() -> None:
    def boom(labels: list[str]) -> None:
        raise RuntimeError("activity log down")

    assert _build_with(_primary(), {}, on_unconfigured=boom).call("hi") == "ok"


# ---- #166: the fallback budget check fails closed ---------------------------------------

_T = "fc6c42ab-119b-4dd2-96f1-ad379983cb71"
_OTHER = "9d24dd7e-0000-4000-8000-000000000001"
_FOUNDER = "00000000-0000-4000-8000-00000000f0f0"


def _read(month: str = "0", lifetime: str = "0", **manifest: Any) -> Any:
    from decimal import Decimal

    m = {"monthly_budget_usd": 10, "sandbox_budget_usd": 20, **manifest}
    return llm_failover.BudgetRead(
        manifests=[m], month_usd=Decimal(month), lifetime_usd=Decimal(lifetime),
        keys=("go-tally-key",),
    )  # fmt: skip


def _refusal(**kw: Any) -> str | None:
    base: dict[str, Any] = {
        "tenant_id": _T, "project": "go-tally", "scope_tenant": None, "run_tenant": None,
        "run_project": None, "read": _read(), "amount_usd": 0.01,
        "founder_tenant": _FOUNDER, "founder": False, "run_legacy": False,
    }  # fmt: skip
    base.update(kw)
    return llm_failover.budget_refusal(**base)


def test_budget_refusal_allows_a_fitting_call_and_the_explicit_founder_path() -> None:
    assert _refusal(read=_read("3")) is None
    # The trusted founder path: marked by its entrypoint, no tenant or scope,
    # and either no run or the founder's legacy run for exactly that project.
    assert _refusal(tenant_id="", project="twin", read=None, founder=True) is None
    assert (
        _refusal(
            tenant_id="",
            project="twin",
            read=None,
            founder=True,
            run_tenant=_FOUNDER,
            run_project="twin",
            run_legacy=True,
        )  # fmt: skip
        is None
    )
    # An explicit 0 is no cap (budget.evaluate's policy); sandbox absent is none.
    assert _refusal(read=_read("50", "50", monthly_budget_usd=0, sandbox_budget_usd=None)) is None
    # A run may name its project by key.
    assert _refusal(run_tenant=_T, run_project="go-tally-key") is None


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"tenant_id": "", "scope_tenant": _T, "founder": True}, "inside a tenant scope"),
        # A founder project name alone is not the founder's mark (Dot #795 r3).
        ({"tenant_id": "", "project": "twin"}, "not marked as the founder's"),
        ({"tenant_id": "", "project": "go-tally"}, "not marked as the founder's"),
        (
            {"tenant_id": "", "project": "twin", "founder": True, "run_tenant": _T},
            "inside a tenant's run",
        ),
        (
            {
                "tenant_id": "",
                "project": "twin",
                "founder": True,
                "founder_tenant": None,
                "run_tenant": _FOUNDER,
                "run_legacy": True,
                "run_project": "twin",
            },
            "inside a tenant's run",
        ),
        # An explicit job under the founder's tenant is a tenant job.
        (
            {
                "tenant_id": "",
                "project": "twin",
                "founder": True,
                "run_tenant": _FOUNDER,
                "run_project": "twin",
            },
            "explicit tenant job",
        ),
        (
            {
                "tenant_id": "",
                "project": "twin",
                "founder": True,
                "run_tenant": _FOUNDER,
                "run_legacy": True,
                "run_project": "AaaG",
            },
            "another project than its run",
        ),
        # A founder run with no project doesn't vouch for this project.
        (
            {
                "tenant_id": "",
                "project": "twin",
                "founder": True,
                "run_tenant": _FOUNDER,
                "run_legacy": True,
                "run_project": None,
            },
            "another project than its run",
        ),
        ({"founder": True}, "tenant call marked as the founder's"),
        ({"tenant_id": "", "project": ""}, "no attribution"),
        ({"scope_tenant": _OTHER}, "another tenant than its scope"),
        ({"run_tenant": _OTHER}, "another tenant than its run"),
        ({"run_tenant": _T, "run_project": "ts-tally"}, "another project than its run"),
        ({"project": ""}, "no project attribution"),
        ({"read": None}, "unreadable"),
    ],
)
def test_budget_refusal_checks_attribution_against_scope_and_run(
    kw: dict[str, Any], why: str
) -> None:
    got = _refusal(**kw)
    assert got is not None and why in got


@pytest.mark.parametrize(
    ("read", "why"),
    [
        ({"manifests": []}, "no project row"),
        ({"manifests": [{"monthly_budget_usd": 10}, {"monthly_budget_usd": 10}]}, "more than one"),
        ({"manifests": [{}]}, "monthly budget is missing"),
        ({"manifests": [{"monthly_budget_usd": None}]}, "monthly budget is missing"),
        ({"manifests": [{"monthly_budget_usd": ""}]}, "monthly budget is missing"),
        ({"manifests": [{"monthly_budget_usd": "NaN"}]}, "finite"),
        ({"manifests": [{"monthly_budget_usd": float("inf")}]}, "finite"),
        ({"manifests": [{"monthly_budget_usd": 10, "sandbox_budget_usd": -1}]}, "non-negative"),
        ({"manifests": [{"monthly_budget_usd": True}]}, "not a number"),
        ({"manifests": [{"monthly_budget_usd": "ten"}]}, "not a number"),
        ({"manifests": [{"monthly_budget_usd": [10]}]}, "not a number"),
        ({"month_usd": "NaN"}, "non-finite spend"),
    ],
)
def test_budget_refusal_fails_closed_when_the_budget_is_unknowable(
    read: dict[str, Any], why: str
) -> None:
    from dataclasses import replace
    from decimal import Decimal

    base = _read()
    over = {k: (Decimal(v) if k.endswith("_usd") else v) for k, v in read.items()}
    got = _refusal(read=replace(base, **over))
    assert got is not None and why in got


def test_budget_refusal_counts_this_calls_worst_case_exactly() -> None:
    # At the cap, or past it with this call's worst case: refused.
    assert "tenant budget reached" in str(_refusal(read=_read("10")))
    assert "tenant budget reached" in str(_refusal(read=_read("9.99"), amount_usd=0.015))
    # Exactly fitting is allowed; double precision would have refused this.
    exact = _read("0.10", monthly_budget_usd="0.80")
    assert _refusal(read=exact, amount_usd=0.70) is None
    assert _refusal(read=exact, amount_usd=0.7000001) is not None  # rounded up, not down
    # The sandbox cap counts all time.
    assert "sandbox lifetime cap" in str(_refusal(read=_read("1", "19.995"), amount_usd=0.01))


def _at_cap_cascade(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, FakeLLM, Any]:
    """A real cascade with the real default guard, its database read faked at
    $9.99 of a $10 month."""
    from decimal import Decimal

    from minions import cost

    monkeypatch.setattr(
        llm_failover,
        "read_budget",
        lambda tenant, project, now: llm_failover.BudgetRead(
            manifests=[{"monthly_budget_usd": 10}],
            month_usd=Decimal("9.99"),
            lifetime_usd=Decimal("9.99"),
        ),  # fmt: skip
    )
    token = cost._attribution.set(
        {"project": "go-tally", "decision_id": "d", "role": "engineer", "tenant_id": _T}
    )
    fallback = FakeLLM("paid", max_tokens=1000)
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(529, "Overloaded"))),
        _step("openrouter", fallback, out_per_m=15.0),
        budget_guard=llm_failover.tenant_budget_guard,
    )
    return llm, fallback, token


def test_a_single_call_cannot_pass_the_remaining_cap_sync_or_async(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from minions import cost

    llm, fallback, token = _at_cap_cascade(monkeypatch)
    try:
        with pytest.raises(LLMProvidersExhaustedError, match="tenant budget reached"):
            llm.call("hi")
        with pytest.raises(LLMProvidersExhaustedError, match="tenant budget reached"):
            asyncio.run(llm.acall("hi"))
    finally:
        cost._attribution.reset(token)
    assert fallback.calls == 0


def test_the_default_guard_refuses_when_the_budget_cannot_be_read(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    from minions import cost

    def boom() -> Any:
        raise RuntimeError("db down")

    monkeypatch.setattr("minions.db.connection.connect", lambda **_kw: boom())
    token = cost._attribution.set(
        {"project": "go-tally", "decision_id": "d", "role": "engineer", "tenant_id": _T}
    )
    try:
        with pytest.raises(FallbackBudgetError, match="unreadable"):
            llm_failover.tenant_budget_guard(_step("openrouter", FakeLLM()), 0.01)
    finally:
        cost._attribution.reset(token)


def test_the_default_guard_refuses_unattributed_calls_in_a_tenant_scope_or_run() -> None:
    from minions.db.connection import tenant_scope

    with tenant_scope(_T), pytest.raises(FallbackBudgetError, match="unattributed"):
        llm_failover.tenant_budget_guard(_step("openrouter", FakeLLM()), 0.01)
    with pytest.raises(FallbackBudgetError, match="no attribution"):
        llm_failover.tenant_budget_guard(_step("openrouter", FakeLLM()), 0.01)


def test_the_budget_read_is_one_statement() -> None:
    sql = llm_failover.budget_read_sql()
    assert sql.count("SELECT") >= 3 and sql.strip().startswith("WITH")
    assert "to_regclass" not in sql  # a missing table is an error, never zero


def test_budget_refusal_checks_the_amount_before_rounding_it() -> None:
    for bad in (-0.00000001, -0.0, float("nan"), float("inf")):
        got = _refusal(amount_usd=bad)
        assert got is not None and "unreadable" in got


class _Args(__import__("pydantic").BaseModel):
    path: str
    contents: str


class _Tool:
    name = "write_file"
    description = "Write a file. " * 1000  # a large, valid tool definition
    args_schema = _Args


def test_worst_case_counts_tools_and_response_schema_positionally_or_by_keyword() -> None:
    step = _step("x", FakeLLM(max_tokens=100), in_per_m=3.0, out_per_m=15.0)
    small = worst_case_cost(step, "hi")
    assert small < 0.01
    with_tools = worst_case_cost(step, "hi", tools=[_Tool()])
    assert with_tools > 0.01
    assert worst_case_cost(step, "hi", [_Tool()]) == with_tools
    assert worst_case_cost(step, "hi", response_model=_Args) > small
    # Local handlers and context are not billed.
    assert worst_case_cost(step, "hi", callbacks=[object()], from_agent=object()) == small


@pytest.mark.parametrize(
    ("args", "kwargs", "why"),
    [
        ((), {"extra_body": {"x": 1}}, "unknown request input"),
        ((), {"tools": [object()]}, "cannot be bounded"),
        (([],), {"tools": []}, "given twice"),
        ((None,) * 7, {}, "unexpected request arguments"),
    ],
)
def test_an_unbounded_request_is_refused(
    args: tuple[Any, ...], kwargs: dict[str, Any], why: str
) -> None:
    step = _step("x", FakeLLM(max_tokens=100))
    with pytest.raises(llm_failover.UnboundedRequestError, match=why):
        worst_case_cost(step, "hi", *args, **kwargs)


def test_unbounded_prices_or_output_are_refused() -> None:
    for kw in ({"in_per_m": -1.0}, {"out_per_m": float("nan")}):
        with pytest.raises(llm_failover.UnboundedRequestError):
            worst_case_cost(_step("x", FakeLLM(), **kw), "hi")
    for bad in (-5, 0, None, False, True, 1.5):
        llm = FakeLLM()
        llm.max_tokens = bad  # type: ignore[assignment]
        with pytest.raises(llm_failover.UnboundedRequestError, match="positive explicit output"):
            worst_case_cost(_step("x", llm), "hi")


def test_a_tool_heavy_call_cannot_pass_the_remaining_cap_sync_or_async(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from decimal import Decimal

    from minions import cost

    monkeypatch.setattr(
        llm_failover,
        "read_budget",
        lambda tenant, project, now: llm_failover.BudgetRead(
            manifests=[{"monthly_budget_usd": 10}],
            month_usd=Decimal("9.99"),
            lifetime_usd=Decimal("9.99"),
        ),  # fmt: skip
    )
    token = cost._attribution.set(
        {"project": "go-tally", "decision_id": "d", "role": "engineer", "tenant_id": _T}
    )
    fallback = FakeLLM("paid", max_tokens=100)
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(529, "Overloaded"))),
        _step("openrouter", fallback, in_per_m=3.0, out_per_m=15.0),
        budget_guard=llm_failover.tenant_budget_guard,
    )
    try:
        with pytest.raises(LLMProvidersExhaustedError, match="tenant budget reached"):
            llm.call("hi", tools=[_Tool()])
        with pytest.raises(LLMProvidersExhaustedError, match="tenant budget reached"):
            asyncio.run(llm.acall("hi", [_Tool()]))
        with pytest.raises(LLMProvidersExhaustedError, match="cannot be bounded"):
            llm.call("hi", tools=[object()])
        assert fallback.calls == 0
        # A small call that fits still runs.
        assert llm.call("hi") == "paid"
    finally:
        cost._attribution.reset(token)


def test_the_founder_run_keeps_its_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Dot #795 r2 item 1: a founder planning run records under the
    configured founder tenant while its cost attribution has no tenant."""
    from types import SimpleNamespace

    from minions import cost

    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", _FOUNDER)
    run = SimpleNamespace(
        run=SimpleNamespace(tenant_id=_FOUNDER, project="twin"), founder_legacy=True
    )
    monkeypatch.setattr("minions.runs.api.current_run", lambda: run)
    cost.set_attribution(project="twin", decision_id="d", role="manager", founder=True)
    token = cost._attribution.set(cost.get_attribution())
    fallback = FakeLLM("served")
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(529, "Overloaded"))),
        _step("openrouter", fallback),
        budget_guard=llm_failover.tenant_budget_guard,
    )
    try:
        assert llm.call("hi") == "served"
        # The same run attributed to another project is refused.
        cost.set_attribution(project="go-tally", decision_id="d", founder=True)
        with pytest.raises(LLMProvidersExhaustedError, match="another project than its run"):
            llm.call("hi")
        # Lost attribution (a name only, no mark) is refused.
        cost.set_attribution(project="twin", decision_id="d")
        with pytest.raises(LLMProvidersExhaustedError, match="not marked as the founder's"):
            llm.call("hi")
    finally:
        cost._attribution.reset(token)


# ---- Dot #795 r3: the founder's own work, marked at its trusted entrypoints ----


class _NoStore:
    """A run store that records nothing (run persistence never raises)."""


def _guarded_cascade(monkeypatch: pytest.MonkeyPatch) -> tuple[FailoverLLM, FakeLLM]:
    def unreadable(tenant: str, project: str, now: Any) -> Any:
        raise RuntimeError("no tenant budget in this test")

    monkeypatch.setenv("MINIONS_FOUNDER_TENANT_ID", _FOUNDER)
    monkeypatch.setattr(llm_failover, "read_budget", unreadable)
    fallback = FakeLLM("served")
    llm, _ = _cascade(
        _step("anthropic", FakeLLM(StatusError(529, "Overloaded"))),
        _step("openrouter", fallback),
        budget_guard=llm_failover.tenant_budget_guard,
    )
    return llm, fallback


def test_a_real_legacy_founder_run_keeps_its_fallback_and_an_explicit_one_does_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from minions import cost
    from minions.runs.api import run_scope

    llm, _ = _guarded_cascade(monkeypatch)
    store: Any = _NoStore()
    try:
        # The legacy YAML plan: run opened with no tenant, recorded under the
        # founder; the planning entrypoint marks its own attribution.
        with run_scope("plan", "Plan for twin", tenant_id=None, project="twin", store=store) as r:
            assert r.run.tenant_id == _FOUNDER and r.founder_legacy
            cost.set_attribution(project="twin", role="planning", founder=True)
            assert llm.call("hi") == "served"
            # Lost attribution: a name only, no mark.
            cost.set_attribution(project="twin", role="planning")
            with pytest.raises(LLMProvidersExhaustedError, match="not marked as the founder's"):
                llm.call("hi")
        # An explicit job naming the founder's tenant takes the tenant path,
        # with or without the mark.
        with run_scope("job", "twin job", tenant_id=_FOUNDER, project="twin", store=store) as r:
            assert r.run.tenant_id == _FOUNDER and not r.founder_legacy
            cost.set_attribution(project="twin", role="planning", founder=True)
            with pytest.raises(LLMProvidersExhaustedError, match="explicit tenant job"):
                llm.call("hi")
            cost.set_attribution(project="twin", role="planning", tenant_id=_FOUNDER)
            with pytest.raises(LLMProvidersExhaustedError, match="budget unreadable"):
                llm.call("hi")
        # A legacy run with no project doesn't vouch for one.
        with run_scope("plan", "Plan", tenant_id=None, project=None, store=store):
            cost.set_attribution(project="twin", role="planning", founder=True)
            with pytest.raises(LLMProvidersExhaustedError, match="another project than its run"):
                llm.call("hi")
    finally:
        cost.clear_attribution()


def test_a_tenant_call_cannot_carry_the_founder_mark() -> None:
    from minions import cost

    with pytest.raises(ValueError, match="not the founder's own work"):
        cost.set_attribution(project="go-tally", tenant_id=_T, founder=True)


def test_the_portfolio_review_keeps_its_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    import contextlib

    from minions.crews import portfolio_review

    llm, _ = _guarded_cascade(monkeypatch)
    served: list[str] = []

    class _Stop(Exception):
        pass

    def produce(**kw: Any) -> Any:
        served.append(llm.call("hi"))
        raise _Stop

    monkeypatch.setattr(portfolio_review, "_produce_review", produce)
    monkeypatch.setattr(portfolio_review, "crew_run", lambda **kw: contextlib.nullcontext())
    with pytest.raises(_Stop):
        portfolio_review.run_portfolio_review(inputs=portfolio_review.PortfolioReviewInputs())
    assert served == ["served"]


@pytest.mark.parametrize("which", ["fix", "diagnosis"])
def test_founder_platform_repair_keeps_its_fallback(
    monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    import minions.llm
    import minions.secrets

    llm, _ = _guarded_cascade(monkeypatch)
    monkeypatch.setattr(minions.llm, "llm_for_role", lambda *a, **kw: llm)
    monkeypatch.setattr(minions.secrets, "get_anthropic_api_key", lambda: "k")
    if which == "fix":
        from minions.incidents.fix import engineer_call

        call, _ = engineer_call()
    else:
        from minions.incidents.diagnosis import principal_call

        call, _ = principal_call()
    assert call([{"role": "user", "content": "hi"}], "inc-1") == "served"


def test_the_input_bound_never_undercounts_and_small_calls_still_fit() -> None:
    # Dot's illustration: 10,000 alphanumeric characters, which a reference
    # tokenizer reads as 7,155 tokens; the old len // 4 said 2,504.
    import random

    text = "".join(random.Random(7).choices("abcdefghijklmnopqrstuvwxyz0123456789", k=10_000))
    bound = llm_failover.input_token_bound({"messages": text})
    assert bound >= 10_000 > 7_155
    # Non-ASCII text counts its UTF-8 bytes, at least one per byte.
    assert llm_failover.input_token_bound({"messages": "é" * 1000}) >= 2000
    # Tools add the provider's tool-use prompt on top of their own bytes.
    plain = llm_failover.input_token_bound({"messages": "hi"})
    assert llm_failover.input_token_bound({"messages": "hi", "tools": [{"n": 1}]}) > plain + 1000
    # An ordinary small call is still well inside the per-call cap.
    step = _step("x", FakeLLM(max_tokens=4096), in_per_m=3.0, out_per_m=15.0)
    assert worst_case_cost(step, [{"role": "user", "content": "x" * 2000}]) < 0.75
