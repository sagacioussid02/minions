"""LLM provider failover cascade (#225).

Every crew agent gets its LLM from ``llm.llm_for_role``; this module wraps
that LLM in a ``FailoverLLM``. When the primary provider fails for a reason
the caller can't fix, the call moves down a cascade of other steps instead of
killing the job:

1. primary: the tier's Anthropic model (always first);
2. another provider: the same model class billed to a different account
   (OpenRouter), which survives a dead Anthropic key or zero balance;
3. a cheaper model: Claude Haiku on the primary key, which helps with
   overload and rate limits on the bigger models;
4. a free tier: Gemini via Google's OpenAI-compatible endpoint, the last
   resort.

Steps 2–4 come from ``config/llm_failover.json``. A step without its key
secret, or without a model for the tier's family, is skipped.

Trigger discipline:

* On the **primary**, only provider-availability failures cascade: auth
  (401/403, a dead key is exactly this outage), payment/quota (402, "credit
  balance too low", quota), 429, 5xx/529, timeouts and connection errors.
  Anything else, such as a malformed request, is raised as-is with no
  cascade.
* On a **fallback** step, any failure (wrong model id, unsupported
  parameter) skips to the next step, so a misconfigured fallback never kills
  a call a later step could serve.

Price caps: before a fallback step runs, its worst-case cost for this call
(estimated prompt plus ``max_tokens``) must fit ``max_call_usd``, and the
tenant must still be within its budget across all providers (the cost log
records every provider; see ``cost.register_model_pricing``). A fallback is
never a way past the cap.

Degraded mode is never silent: the first time a tenant is served by a
fallback step (per step, per process), an ``llm_fallback`` activity row
records which step and why, and HQ shows it as an incident.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from crewai import LLM
from crewai.llms.base_llm import BaseLLM
from pydantic import ConfigDict, PrivateAttr

logger = logging.getLogger(__name__)

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "llm_failover.json"
DEFAULT_MAX_CALL_USD = 0.75

StepKind = Literal["primary", "provider", "cheaper", "free"]
FailureKind = Literal["availability", "request"]


class LLMProvidersExhaustedError(RuntimeError):
    """Every step of the cascade failed or was not allowed to run."""

    def __init__(self, reasons: list[str]) -> None:
        super().__init__("all LLM providers exhausted: " + "; ".join(reasons))
        self.reasons = reasons


class FallbackBudgetError(RuntimeError):
    """A fallback step would spend past the tenant's budget cap."""


@dataclass
class FailoverStep:
    label: str
    kind: StepKind
    llm: Any  # a CrewAI LLM (BaseLLM); Any keeps test doubles simple
    model: str
    input_per_m: float
    output_per_m: float


# ---- classification ---------------------------------------------------------------

_AVAILABILITY_TEXT = (
    "credit balance",
    "insufficient_quota",
    "quota",
    "billing",
    "rate limit",
    "overloaded",
    "invalid_api_key",
    "invalid x-api-key",
    "authentication",
)


def classify_failure(exc: BaseException) -> FailureKind:
    """Whether a primary failure should cascade ("availability") or surface."""
    status = getattr(exc, "status_code", None)
    if status is None:
        status = getattr(getattr(exc, "response", None), "status_code", None)
    if isinstance(status, int) and (status in (401, 402, 403, 408, 429) or status >= 500):
        return "availability"
    text = str(exc).lower()
    if any(marker in text for marker in _AVAILABILITY_TEXT):
        return "availability"
    name = type(exc).__name__
    if any(part in name for part in ("Connection", "Timeout", "MissingAPIKey")):
        return "availability"
    return "request"


# ---- the wrapper -----------------------------------------------------------------------


class FailoverLLM(BaseLLM):
    """A CrewAI LLM that tries each step in order. See the module docstring."""

    model_config = ConfigDict(arbitrary_types_allowed=True)

    _steps: list[FailoverStep] = PrivateAttr(default_factory=list)
    _max_call_usd: float = PrivateAttr(default=DEFAULT_MAX_CALL_USD)
    _budget_guard: Callable[[FailoverStep], None] | None = PrivateAttr(default=None)
    _on_fallback: Callable[[FailoverStep, str], None] | None = PrivateAttr(default=None)
    _served_by: str | None = PrivateAttr(default=None)

    @classmethod
    def build(
        cls,
        steps: list[FailoverStep],
        *,
        max_call_usd: float = DEFAULT_MAX_CALL_USD,
        budget_guard: Callable[[FailoverStep], None] | None = None,
        on_fallback: Callable[[FailoverStep, str], None] | None = None,
    ) -> FailoverLLM:
        if not steps:
            raise ValueError("a failover LLM needs at least the primary step")
        primary = steps[0].llm
        # Present exactly as the primary does (model id, provider, limits), so
        # code that inspects the agent's LLM sees no difference.
        inst = cls(
            model=getattr(primary, "model", None) or steps[0].model,
            provider=getattr(primary, "provider", None) or "anthropic",
            temperature=getattr(primary, "temperature", None),
            max_tokens=getattr(primary, "max_tokens", None),
            stop=list(getattr(primary, "stop", None) or []),
        )
        inst._steps = steps
        inst._max_call_usd = max_call_usd
        inst._budget_guard = budget_guard
        inst._on_fallback = on_fallback
        return inst

    def __getattr__(self, name: str) -> Any:
        # Anything the wrapper doesn't define is the primary's (provider
        # internals such as its SDK client). Pydantic resolves private attrs
        # through __getattr__ too, so try that first.
        try:
            return super().__getattr__(name)  # type: ignore[misc]
        except AttributeError:
            private = object.__getattribute__(self, "__pydantic_private__") or {}
            steps = private.get("_steps")
            if not steps:
                raise
            return getattr(steps[0].llm, name)

    @property
    def steps(self) -> list[FailoverStep]:
        return self._steps

    @property
    def served_by(self) -> str | None:
        """Label of the step that served the most recent call."""
        return self._served_by

    # CrewAI capability queries describe the primary.
    def supports_function_calling(self) -> bool:
        return bool(self._steps[0].llm.supports_function_calling())

    def supports_stop_words(self) -> bool:
        return bool(self._steps[0].llm.supports_stop_words())

    def get_context_window_size(self) -> int:
        return int(self._steps[0].llm.get_context_window_size())

    def call(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        reasons: list[str] = []
        for index, step in enumerate(self._steps):
            if index > 0:
                refusal = self._refuse_fallback(step, messages)
                if refusal:
                    reasons.append(f"{step.label}: {refusal}")
                    continue
            self._sync_stop(step)
            try:
                result = step.llm.call(messages, *args, **kwargs)
            except Exception as exc:  # noqa: BLE001 — classified below
                reason = _short(exc)
                if index == 0 and classify_failure(exc) == "request":
                    raise
                reasons.append(f"{step.label}: {reason}")
                logger.warning("LLM step %s failed: %s", step.label, reason)
                continue
            self._served_by = step.label
            if index > 0 and self._on_fallback is not None:
                try:
                    self._on_fallback(step, reasons[0] if reasons else "")
                except Exception:  # noqa: BLE001 — visibility must not break the call
                    logger.warning("could not record LLM fallback", exc_info=True)
            return result
        raise LLMProvidersExhaustedError(reasons)

    async def acall(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        reasons: list[str] = []
        for index, step in enumerate(self._steps):
            if index > 0:
                refusal = self._refuse_fallback(step, messages)
                if refusal:
                    reasons.append(f"{step.label}: {refusal}")
                    continue
            self._sync_stop(step)
            try:
                result = await step.llm.acall(messages, *args, **kwargs)
            except Exception as exc:  # noqa: BLE001
                if index == 0 and classify_failure(exc) == "request":
                    raise
                reasons.append(f"{step.label}: {_short(exc)}")
                continue
            self._served_by = step.label
            if index > 0 and self._on_fallback is not None:
                try:
                    self._on_fallback(step, reasons[0] if reasons else "")
                except Exception:  # noqa: BLE001
                    logger.warning("could not record LLM fallback", exc_info=True)
            return result
        raise LLMProvidersExhaustedError(reasons)

    def _sync_stop(self, step: FailoverStep) -> None:
        # CrewAI's executor appends its stop words to the agent's LLM; pass them on.
        if self.stop and hasattr(step.llm, "stop"):
            try:
                step.llm.stop = list(self.stop)
            except Exception:  # noqa: BLE001 — a provider without stop support still answers
                pass

    def _refuse_fallback(self, step: FailoverStep, messages: Any) -> str | None:
        worst = worst_case_cost(step, messages)
        if worst > self._max_call_usd:
            return f"worst-case ${worst:.2f} exceeds the ${self._max_call_usd:.2f} per-call cap"
        if self._budget_guard is not None:
            try:
                self._budget_guard(step)
            except FallbackBudgetError as e:
                return str(e)
        return None


def worst_case_cost(step: FailoverStep, messages: Any) -> float:
    """Estimated cost of this call if it uses the whole output budget."""
    prompt_tokens = len(json.dumps(messages, default=str)) // 4
    max_out = int(getattr(step.llm, "max_tokens", None) or 4096)
    return (prompt_tokens * step.input_per_m + max_out * step.output_per_m) / 1_000_000


def _short(exc: BaseException) -> str:
    from minions.jobs.redact import redact

    return redact(f"{type(exc).__name__}: {exc}")[:300]


# ---- building the cascade ----------------------------------------------------------------


@dataclass
class FailoverConfig:
    max_call_usd: float = DEFAULT_MAX_CALL_USD
    steps: list[dict[str, Any]] = field(default_factory=list)


def load_config(path: Path | None = None) -> FailoverConfig:
    target = Path(os.environ.get("MINIONS_LLM_FAILOVER_CONFIG") or path or CONFIG_PATH)
    if not target.exists():
        return FailoverConfig()
    raw = json.loads(target.read_text())
    config = FailoverConfig(
        max_call_usd=float(raw.get("max_call_usd", DEFAULT_MAX_CALL_USD)),
        steps=list(raw.get("steps", [])),
    )
    from minions.cost import register_model_pricing

    for step in config.steps:
        for model, price in (step.get("pricing") or {}).items():
            register_model_pricing(
                model, input_per_m=float(price["input"]), output_per_m=float(price["output"])
            )
    return config


def _family(model_id: str) -> str | None:
    from minions.cost import resolve_tier

    return resolve_tier(model_id)


def _price(model: str) -> tuple[float, float]:
    from minions.cost import _MODEL_PRICING, PRICING, _bare_model, resolve_tier

    exact = _MODEL_PRICING.get(_bare_model(model))
    if exact is not None:
        return exact["input"], exact["output"]
    tier = resolve_tier(model)
    if tier is None:
        # Unknown model: price it like the most expensive tier so the cap is safe.
        return PRICING["opus"]["input"], PRICING["opus"]["output"]
    normalized = model.lower().replace("_", "-").replace(".", "-")
    p = PRICING["opus-4.7" if "opus-4-7" in normalized else tier]
    return p["input"], p["output"]


def build_failover_llm(
    primary: Any,
    *,
    model_id: str,
    api_key: str,
    max_tokens: int,
    temperature_kwargs: dict[str, Any],
    config: FailoverConfig | None = None,
    secret: Callable[[str], str | None] | None = None,
    budget_guard: Callable[[FailoverStep], None] | None = None,
    on_fallback: Callable[[FailoverStep, str], None] | None = None,
) -> BaseLLM:
    """Wrap ``primary`` in the configured cascade.

    Returns ``primary`` unchanged when failover is disabled
    (``MINIONS_LLM_FAILOVER=0``) or no other step is usable.
    """
    if os.environ.get("MINIONS_LLM_FAILOVER", "1") == "0":
        return primary  # type: ignore[no-any-return]
    config = config if config is not None else load_config()
    secret = secret or _secret
    family = _family(model_id)
    in_p, out_p = _price(model_id)
    steps = [FailoverStep("anthropic", "primary", primary, f"anthropic/{model_id}", in_p, out_p)]
    for spec in config.steps:
        models: dict[str, str] = spec.get("models") or {}
        model = models.get(family or "", models.get("*"))
        if not model or model.endswith(model_id):
            continue  # no model for this family, or the primary itself
        key_name = spec.get("key_secret", "")
        key = api_key if key_name == "anthropic" else secret(key_name)
        if not key:
            continue
        kwargs: dict[str, Any] = {"model": model, "api_key": key, "max_tokens": max_tokens}
        if spec.get("base_url"):
            kwargs["base_url"] = spec["base_url"]
        if model.startswith("anthropic/"):
            kwargs.update(temperature_kwargs)
        try:
            llm = LLM(**kwargs)
        except Exception:  # noqa: BLE001 — a step that can't be built is skipped
            logger.warning("could not build LLM failover step %s", spec.get("label"), exc_info=True)
            continue
        step_in, step_out = _price(model)
        steps.append(
            FailoverStep(
                str(spec.get("label") or model),
                spec.get("kind", "provider"),
                llm,
                model,
                step_in,
                step_out,
            )
        )
    if len(steps) == 1:
        return primary  # type: ignore[no-any-return]
    return FailoverLLM.build(
        steps,
        max_call_usd=config.max_call_usd,
        budget_guard=budget_guard if budget_guard is not None else tenant_budget_guard,
        on_fallback=on_fallback if on_fallback is not None else record_fallback,
    )


def _secret(name: str) -> str | None:
    from minions.secrets import SecretNotFound, get_secret

    try:
        return get_secret(name) or None
    except SecretNotFound:
        return None


# ---- the default guard and visibility hooks ----------------------------------------------


def tenant_budget_guard(step: FailoverStep) -> None:
    """Refuse a fallback step once the tenant's project is at its budget cap.

    Spend is read from the cost log, which records every provider, so the cap
    covers all providers combined. Fails closed: if the budget can't be read,
    the fallback is refused rather than risk spending past the cap.
    """
    from minions.cost import cost_by_project, get_attribution, month_to_date_cost

    attr = get_attribution()
    tenant_id = attr.get("tenant_id") or None
    project = attr.get("project") or ""
    if not tenant_id or not project:
        return  # founder or unattributed: the founder's own crons enforce its budget
    try:
        from minions.db.connection import connect

        # tenant_projects has no RLS and minions_app may read it, so this works
        # inside a tenant scope too.
        with connect() as conn, conn.cursor() as cur:
            cur.execute(
                """
                SELECT manifest_json FROM tenant_projects
                WHERE tenant_id = %s
                  AND COALESCE(manifest_json->>'name', project) = %s
                """,
                (tenant_id, project),
            )
            row = cur.fetchone()
        manifest = (row[0] if row else None) or {}
        if isinstance(manifest, str):
            manifest = json.loads(manifest)
        monthly = float(manifest.get("monthly_budget_usd") or 0)
        sandbox = manifest.get("sandbox_budget_usd")
        spent = month_to_date_cost(project, tenant_id=tenant_id)
        lifetime = cost_by_project(tenant_id=tenant_id).get(project, 0.0)
    except Exception as e:  # noqa: BLE001 — fail closed
        raise FallbackBudgetError(
            f"budget unreadable ({type(e).__name__}); fallback refused"
        ) from e
    if monthly and spent >= monthly:
        raise FallbackBudgetError(f"tenant budget reached (${spent:.2f} of ${monthly:.2f}/mo)")
    if sandbox and lifetime >= float(sandbox):
        raise FallbackBudgetError(
            f"sandbox lifetime cap reached (${lifetime:.2f} of ${float(sandbox):.2f})"
        )


_recorded: set[tuple[str, str]] = set()


def record_fallback(step: FailoverStep, reason: str) -> None:
    """Write one ``llm_fallback`` activity row per (tenant, step) per process."""
    from minions.activity import ActivityEntry, append
    from minions.cost import get_attribution

    attr = get_attribution()
    tenant_id = attr.get("tenant_id") or ""
    key = (tenant_id, step.label)
    if key in _recorded:
        return
    _recorded.add(key)
    logger.warning("LLM degraded: served by fallback step %s (%s)", step.label, reason)
    append(
        ActivityEntry(
            timestamp=datetime.now(tz=UTC),
            event="llm_fallback",
            run_id=f"llm-fallback-{step.label}",
            crew=attr.get("role") or "llm",
            project=attr.get("project") or "",
            decision_id=attr.get("decision_id") or "",
            agents=(),
            error=reason or None,
            tenant_id=tenant_id or None,
            extra={"step": step.label, "kind": step.kind, "model": step.model},
        )
    )
