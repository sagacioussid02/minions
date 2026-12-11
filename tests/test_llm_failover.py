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


def _step(label: str, llm: FakeLLM, *, out_per_m: float = 15.0) -> FailoverStep:
    return FailoverStep(label, "provider", llm, f"x/{label}", 3.0, out_per_m)


def _cascade(*steps: FailoverStep, **kw: Any) -> tuple[FailoverLLM, list[tuple[str, str]]]:
    seen: list[tuple[str, str]] = []
    kw.setdefault("budget_guard", lambda step: None)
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
    def guard(step: FailoverStep) -> None:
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


def test_haiku_has_no_cheaper_step_and_no_keys_means_no_wrapper() -> None:
    assert isinstance(_build({}, model_id="claude-haiku-4-5-20251001"), FakeLLM)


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
