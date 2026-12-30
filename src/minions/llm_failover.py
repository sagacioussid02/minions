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
(an upper bound on the prompt plus ``max_tokens``) must fit ``max_call_usd``, and the
tenant must still be within its budget across all providers (the cost log
records every provider; see ``cost.register_model_pricing``). A fallback is
never a way past the cap.

Degraded mode is never silent: the first time a tenant is served by a
fallback step (per step, per process), an ``llm_fallback`` activity row
records which step and why, and HQ shows it as an incident.

Exhaustion is legible too (#284): a configured step that was skipped (no key
secret, or it could not be built) still appears in the exhausted error, in
cascade order, as "<label>: skipped, no key configured", so the job error
tells "no fallback configured" apart from "the fallback also broke". And a
cascade with no cross-account step (one billed to a different account than
the primary key, so it can survive an Anthropic credit or key outage) writes
one ``llm_fallback_unconfigured`` activity row per tenant per process, on
its first call, before any outage.
"""

from __future__ import annotations

import json
import logging
import math
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal, InvalidOperation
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
    _budget_guard: Callable[[FailoverStep, float], None] | None = PrivateAttr(default=None)
    _on_fallback: Callable[[FailoverStep, str], None] | None = PrivateAttr(default=None)
    _served_by: str | None = PrivateAttr(default=None)
    # #284: configured steps that never made it into the cascade, as
    # (number of real steps before it, "<label>: skipped, <why>").
    _skipped: list[tuple[int, str]] = PrivateAttr(default_factory=list)
    # #284: labels of the configured cross-account steps when none of them
    # is usable; empty when one is, or none is configured for this tier.
    _unconfigured: list[str] = PrivateAttr(default_factory=list)
    _on_unconfigured: Callable[[list[str]], None] | None = PrivateAttr(default=None)

    @classmethod
    def build(
        cls,
        steps: list[FailoverStep],
        *,
        max_call_usd: float = DEFAULT_MAX_CALL_USD,
        budget_guard: Callable[[FailoverStep, float], None] | None = None,
        on_fallback: Callable[[FailoverStep, str], None] | None = None,
        skipped: list[tuple[int, str]] | None = None,
        unconfigured: list[str] | None = None,
        on_unconfigured: Callable[[list[str]], None] | None = None,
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
        inst._skipped = list(skipped or [])
        inst._unconfigured = list(unconfigured or [])
        inst._on_unconfigured = on_unconfigured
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
    def skipped(self) -> list[str]:
        """Configured steps left out of the cascade, with why (#284)."""
        return [text for _, text in self._skipped]

    @property
    def unconfigured_cross_account(self) -> list[str]:
        """Cross-account steps configured for this tier but unusable (#284)."""
        return list(self._unconfigured)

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
        self._warn_unconfigured()
        reasons: list[str] = []
        for index, step in enumerate(self._steps):
            if index > 0:
                refusal = self._refuse_fallback(step, messages, args, kwargs)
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
        raise LLMProvidersExhaustedError(self._with_skipped(reasons))

    async def acall(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self._warn_unconfigured()
        reasons: list[str] = []
        for index, step in enumerate(self._steps):
            if index > 0:
                refusal = self._refuse_fallback(step, messages, args, kwargs)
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
        raise LLMProvidersExhaustedError(self._with_skipped(reasons))

    def _with_skipped(self, reasons: list[str]) -> list[str]:
        """Every configured step's outcome, in cascade order (#284).

        On exhaustion each real step contributed exactly one reason (its
        failure or its refusal), so ``reasons[i]`` is step ``i``'s; skipped
        steps slot in after the real step that preceded them in the config.
        """
        out: list[str] = []
        for index, reason in enumerate(reasons):
            out.append(reason)
            out.extend(text for after, text in self._skipped if after == index + 1)
        return out

    def _warn_unconfigured(self) -> None:
        if not self._unconfigured or self._on_unconfigured is None:
            return
        try:
            self._on_unconfigured(self._unconfigured)
        except Exception:  # noqa: BLE001 — a warning must not break the call
            logger.warning("could not record unconfigured LLM fallback", exc_info=True)

    def _sync_stop(self, step: FailoverStep) -> None:
        # CrewAI's executor appends its stop words to the agent's LLM; pass them on.
        if self.stop and hasattr(step.llm, "stop"):
            try:
                step.llm.stop = list(self.stop)
            except Exception:  # noqa: BLE001 — a provider without stop support still answers
                pass

    def _refuse_fallback(
        self,
        step: FailoverStep,
        messages: Any,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
    ) -> str | None:
        try:
            worst = worst_case_cost(step, messages, *args, **(kwargs or {}))
        except UnboundedRequestError as e:
            return str(e)
        if worst > self._max_call_usd:
            return f"worst-case ${worst:.2f} exceeds the ${self._max_call_usd:.2f} per-call cap"
        if self._budget_guard is not None:
            try:
                self._budget_guard(step, worst)
            except FallbackBudgetError as e:
                return str(e)
        return None


class UnboundedRequestError(ValueError):
    """A request whose billable size or price cannot be bounded."""


#: Positional parameters of ``BaseLLM.call`` after ``messages``, in order.
_CALL_PARAMS = (
    "tools",
    "callbacks",
    "available_functions",
    "from_task",
    "from_agent",
    "response_model",
)
#: Parameters that are sent to the provider and billed as input.
_BILLED = frozenset({"tools", "response_model"})
#: Parameters that stay local (handlers and context objects), never sent.
_LOCAL = frozenset({"callbacks", "available_functions", "from_task", "from_agent"})


def _billable(value: Any) -> Any:
    """What a request part sends to the provider, as JSON-able data; an
    object whose wire form can't be known is refused (Dot, #795 r2)."""
    from pydantic import BaseModel

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {str(k): _billable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_billable(v) for v in value]
    if isinstance(value, type) and issubclass(value, BaseModel):
        return value.model_json_schema()
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    schema = getattr(value, "args_schema", None)
    if isinstance(schema, type) and issubclass(schema, BaseModel):  # a CrewAI tool
        return {
            "name": str(getattr(value, "name", "")),
            "description": str(getattr(value, "description", "")),
            "parameters": schema.model_json_schema(),
        }
    raise UnboundedRequestError(
        f"request input of type {type(value).__name__} cannot be bounded; fallback refused"
    )


def _rate(value: object, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise UnboundedRequestError(f"{what} is not a number; fallback refused")
    if not math.isfinite(value) or value < 0:
        raise UnboundedRequestError(f"{what} is not a finite, non-negative price; fallback refused")
    return float(value)


#: Provider wrapper tokens around the billed content, bounded generously for
#: the configured models (Anthropic direct and via OpenRouter, and an
#: OpenAI-compatible free tier): the request frame, each message's role
#: framing, and the tool-use system prompt a provider adds when tools are
#: sent (Anthropic documents about 350 tokens for it).
_REQUEST_OVERHEAD_TOKENS = 64
_PER_MESSAGE_OVERHEAD_TOKENS = 16
_TOOLS_OVERHEAD_TOKENS = 1024


def input_token_bound(billed: dict[str, Any]) -> int:
    """An upper bound on the input tokens of a request (Dot, #795 r3).

    Byte-level tokenizers emit at most one token per byte of text, so the
    UTF-8 size of the serialized request (which also counts JSON quoting and
    punctuation the provider doesn't bill as text) bounds the content, and
    the wrapper overheads above bound the rest. Conservative by design: it
    can overstate a call several times, never understate it. It is a bound
    for this check, not a guarantee of what a provider's retries bill."""
    text = json.dumps(billed, sort_keys=True, ensure_ascii=False)
    messages = billed.get("messages")
    count = len(messages) if isinstance(messages, list) else 1
    tokens = len(text.encode("utf-8")) + _REQUEST_OVERHEAD_TOKENS
    tokens += count * _PER_MESSAGE_OVERHEAD_TOKENS
    if billed.get("tools") or billed.get("response_model"):
        tokens += _TOOLS_OVERHEAD_TOKENS
    return tokens


def worst_case_cost(step: FailoverStep, messages: Any, *args: Any, **kwargs: Any) -> float:
    """Upper bound on this call's cost if it uses the whole output budget.

    Input is everything the provider bills: the messages and the tools and
    response schema the call passes, positionally or by keyword. Handlers
    and context objects that stay local are not counted. Anything else, an
    unknown argument or an object whose wire form can't be known, raises
    ``UnboundedRequestError`` rather than being priced as free. So do prices
    or an output budget that are not finite and non-negative."""
    if len(args) > len(_CALL_PARAMS):
        raise UnboundedRequestError("unexpected request arguments; fallback refused")
    parts: dict[str, Any] = dict(zip(_CALL_PARAMS, args, strict=False))
    for key, value in kwargs.items():
        if key in parts:
            raise UnboundedRequestError(f"request argument {key} given twice; fallback refused")
        parts[key] = value
    unknown = sorted(set(parts) - _BILLED - _LOCAL)
    if unknown:
        raise UnboundedRequestError(f"unknown request input {', '.join(unknown)}; fallback refused")
    billed = {"messages": _billable(messages)}
    billed.update({k: _billable(v) for k, v in parts.items() if k in _BILLED and v is not None})
    prompt_tokens = input_token_bound(billed)
    max_out = getattr(step.llm, "max_tokens", None)
    if isinstance(max_out, bool) or not isinstance(max_out, int) or max_out <= 0:
        raise UnboundedRequestError(
            "the step has no positive explicit output cap (max_tokens); fallback refused"
        )
    input_rate = _rate(step.input_per_m, "the step's input price")
    output_rate = _rate(step.output_per_m, "the step's output price")
    return (prompt_tokens * input_rate + max_out * output_rate) / 1_000_000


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
    budget_guard: Callable[[FailoverStep, float], None] | None = None,
    on_fallback: Callable[[FailoverStep, str], None] | None = None,
    on_unconfigured: Callable[[list[str]], None] | None = None,
) -> BaseLLM:
    """Wrap ``primary`` in the configured cascade.

    Returns ``primary`` unchanged when failover is disabled
    (``MINIONS_LLM_FAILOVER=0``) or when the config offers this tier no other
    step at all. When the config does offer steps but none is usable (no key
    secret, or the step can't be built), ``primary`` is still wrapped, so an
    outage's error names those skipped steps instead of only the primary's
    failure (#284).
    """
    if os.environ.get("MINIONS_LLM_FAILOVER", "1") == "0":
        return primary  # type: ignore[no-any-return]
    config = config if config is not None else load_config()
    secret = secret or _secret
    family = _family(model_id)
    in_p, out_p = _price(model_id)
    steps = [FailoverStep("anthropic", "primary", primary, f"anthropic/{model_id}", in_p, out_p)]
    skipped: list[tuple[int, str]] = []
    cross_configured: list[str] = []
    cross_built = False
    for spec in config.steps:
        models: dict[str, str] = spec.get("models") or {}
        model = models.get(family or "", models.get("*"))
        if not model or model.endswith(model_id):
            continue  # no model for this family, or the primary itself
        label = str(spec.get("label") or model)
        key_name = spec.get("key_secret", "")
        # A step billed to another account can survive a primary-account
        # outage (zero balance, dead key); one on the primary key cannot.
        cross_account = key_name != "anthropic"
        if cross_account:
            cross_configured.append(label)
        key = api_key if key_name == "anthropic" else secret(key_name)
        if not key:
            skipped.append((len(steps), f"{label}: skipped, no key configured"))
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
            skipped.append((len(steps), f"{label}: skipped, could not be built"))
            continue
        cross_built = cross_built or cross_account
        step_in, step_out = _price(model)
        steps.append(
            FailoverStep(
                label,
                spec.get("kind", "provider"),
                llm,
                model,
                step_in,
                step_out,
            )
        )
    if len(steps) == 1 and not skipped:
        return primary  # type: ignore[no-any-return]
    return FailoverLLM.build(
        steps,
        max_call_usd=config.max_call_usd,
        budget_guard=budget_guard if budget_guard is not None else tenant_budget_guard,
        on_fallback=on_fallback if on_fallback is not None else record_fallback,
        skipped=skipped,
        unconfigured=[] if cross_built else cross_configured,
        on_unconfigured=(
            on_unconfigured if on_unconfigured is not None else record_unconfigured_fallback
        ),
    )


def _secret(name: str) -> str | None:
    from minions.secrets import SecretNotFound, get_secret

    try:
        return get_secret(name) or None
    except SecretNotFound:
        return None


# ---- the default guard and visibility hooks ----------------------------------------------


#: Ledger precision: the cost log stores six decimals (``cost.pg_insert``).
_MICRO = Decimal("0.000001")


def _cap(value: object, what: str, *, required: bool) -> Decimal | None:
    """A cap from a manifest as an exact decimal, or None for no cap.

    An explicit 0 is no cap, the policy ``budget.evaluate`` applies. A
    required cap that is missing, null or empty is unreadable, never "no
    cap" (``Manifest.monthly_budget_usd`` is required); an optional one that
    is absent is none. Anything that is not a finite, non-negative number is
    unreadable."""
    if value is None or value == "":
        if required:
            raise ValueError(f"{what} is missing")
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f"{what} is not a number")
    try:
        cap = Decimal(str(value))
    except InvalidOperation as e:
        raise ValueError(f"{what} is not a number") from e
    if not cap.is_finite() or cap < 0:
        raise ValueError(f"{what} is not a finite, non-negative number")
    return cap or None


def _usd(value: object) -> Decimal:
    """A dollar amount as an exact decimal at ledger precision."""
    out = value if isinstance(value, Decimal) else Decimal(str(value))
    if not out.is_finite():
        raise ValueError("non-finite spend")
    return out


@dataclass(frozen=True)
class BudgetRead:
    """What one snapshot of the database says about a project's budget: every
    project row for the tenant and name, and its committed spend (effective
    project and tenant-unattributed spend plus live holds), this month and
    all time."""

    manifests: list[dict[str, Any]]
    month_usd: Decimal
    lifetime_usd: Decimal
    #: The project keys of those rows (a run may name its project by key).
    keys: tuple[str, ...] = ()


def budget_refusal(
    *,
    tenant_id: str,
    project: str,
    scope_tenant: str | None,
    run_tenant: str | None,
    run_project: str | None,
    read: BudgetRead | None,
    amount_usd: float,
    founder_tenant: str | None = None,
    founder: bool = False,
    run_legacy: bool = False,
) -> str | None:
    """Why a paid fallback step is refused for this call, or None (#166).

    Fails closed on everything that makes the budget unknowable rather than
    reading it as "no cap" (Dot, #776 item 2 and #795):

    - a call with no tenant attribution inside a tenant scope or a tenant's
      run, or with no attribution at all; a call attributed to another tenant
      or project than its scope or run; a tenant call with no project;
    - no project row for the tenant and name, or more than one;
    - a monthly cap that is missing, or any cap that is not a finite,
      non-negative number;
    - non-finite spend.

    The call is refused when committed spend is already at a cap, or when
    committed spend plus this call's worst case (``amount_usd``, rounded up
    to ledger precision) would pass it: the monthly cap against this month,
    the sandbox cap against all time. Arithmetic is exact (``Decimal``).

    A founder call is the founder's own legacy work, whose own crons enforce
    its budget. It is never inferred from a project name, a role or a missing
    tenant (Dot, #795 r2 and r3): the trusted entrypoint marks it explicitly
    (``founder``: ``set_attribution(founder=True)``, which a tenant call can't
    carry), there is no tenant scope, and when a run is current it is the
    founder's legacy run (``run_legacy``: opened with no tenant and recorded
    under ``founder_tenant``) for exactly this project. An explicit tenant job,
    the founder's tenant included, always takes the tenant budget path.
    """
    if not tenant_id:
        if scope_tenant:
            return "unattributed call inside a tenant scope; fallback refused"
        if not project:
            return "call with no attribution; fallback refused"
        if not founder:
            return "unattributed call not marked as the founder's own work; fallback refused"
        if run_tenant is not None:
            if not founder_tenant or not _same_tenant(run_tenant, founder_tenant):
                return "unattributed call inside a tenant's run; fallback refused"
            if not run_legacy:
                return "unattributed call inside an explicit tenant job; fallback refused"
            if run_project != project:
                return "call attributed to another project than its run; fallback refused"
        return None
    if founder:
        return "a tenant call marked as the founder's own work; fallback refused"
    if scope_tenant and not _same_tenant(scope_tenant, tenant_id):
        return "call attributed to another tenant than its scope; fallback refused"
    if run_tenant and not _same_tenant(run_tenant, tenant_id):
        return "call attributed to another tenant than its run; fallback refused"
    if not project:
        return "tenant call with no project attribution; fallback refused"
    if read is None:
        return "budget unreadable; fallback refused"
    if run_project and run_project != project and run_project not in read.keys:
        return "call attributed to another project than its run; fallback refused"
    if len(read.manifests) != 1:
        what = "no project row" if not read.manifests else "more than one project row"
        return f"budget unreadable ({what} for {project}); fallback refused"
    manifest = read.manifests[0]
    try:
        monthly = _cap(manifest.get("monthly_budget_usd"), "monthly budget", required=True)
        sandbox = _cap(manifest.get("sandbox_budget_usd"), "sandbox budget", required=False)
        month, lifetime = _usd(read.month_usd), _usd(read.lifetime_usd)
        raw = _usd(amount_usd)
    except (InvalidOperation, ValueError) as bad:
        return f"budget unreadable ({bad}); fallback refused"
    if raw < 0 or raw.is_signed():
        return "budget unreadable (negative call estimate); fallback refused"
    worst = raw.quantize(_MICRO, rounding=ROUND_CEILING)
    if monthly is not None and (month >= monthly or month + worst > monthly):
        return (
            f"tenant budget reached (${month:.2f} committed plus up to ${worst:.4f} "
            f"for this call, of ${monthly:.2f}/mo)"
        )
    if sandbox is not None and (lifetime >= sandbox or lifetime + worst > sandbox):
        return (
            f"sandbox lifetime cap reached (${lifetime:.2f} committed plus up to "
            f"${worst:.4f} for this call, of ${sandbox:.2f})"
        )
    return None


def _same_tenant(a: str, b: str) -> bool:
    from uuid import UUID

    try:
        return UUID(str(a)) == UUID(str(b))
    except ValueError:
        return str(a) == str(b)


def budget_read_sql() -> str:
    """One statement, so one snapshot: the project rows, and the project's
    committed spend (project plus tenant-unattributed ledger as a budget
    check counts it, and live holds) this month and all time. The admission
    and hold rules are the shared ones (``budget_holds.committed``:
    ``admission_effective_sql``, ``admission_cost_sql``, ``held_sql``); a
    missing table is an error, never zero."""
    from minions.budget_holds.committed import (
        LIVE_SQL,
        admission_cost_sql,
        admission_effective_sql,
        held_sql,
    )

    return f"""
        WITH rows AS (
            SELECT project, manifest_json FROM tenant_projects
            WHERE tenant_id = %(tenant)s::uuid
              AND COALESCE(manifest_json->>'name', project) = %(project)s
        ),
        spend AS (
            SELECT
                COALESCE(SUM(round(({admission_cost_sql("c")})::numeric, 6))
                         FILTER (WHERE c.ts >= %(month)s), 0) AS month,
                COALESCE(SUM(round(({admission_cost_sql("c")})::numeric, 6)), 0) AS lifetime
            FROM cost_log c
            WHERE c.tenant_id = %(tenant)s::uuid
              AND (c.project = %(project)s OR c.project IS NULL OR c.project = '')
              AND {admission_effective_sql("c")}
        ),
        held AS (
            SELECT COALESCE(SUM(round(({held_sql("h")})::numeric, 6)), 0) AS held
            FROM budget_holds h
            WHERE h.tenant_id = %(tenant)s::uuid AND h.project = %(project)s
              AND h.{LIVE_SQL}
        )
        SELECT COALESCE((SELECT jsonb_agg(manifest_json) FROM rows), '[]'::jsonb),
               spend.month + held.held, spend.lifetime + held.held,
               COALESCE((SELECT array_agg(project) FROM rows), ARRAY[]::text[])
        FROM spend, held
    """


def read_budget(tenant_id: str, project: str, *, now: datetime) -> BudgetRead:
    """The project's budget from one database snapshot. Raises when it
    cannot be read, including when a table it needs is missing."""
    from minions.db.connection import connect

    month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    # tenant_projects has no RLS and minions_app may read it, so this works
    # inside a tenant scope too.
    with connect(snapshot=True) as conn, conn.cursor() as cur:
        cur.execute(
            budget_read_sql(), {"tenant": tenant_id, "project": project, "month": month_start}
        )
        row = cur.fetchone()
    if row is None:
        raise ValueError("no budget row")
    raw = row[0]
    rows = json.loads(raw) if isinstance(raw, str) else raw
    manifests: list[dict[str, Any]] = []
    for item in rows or []:
        parsed = json.loads(item) if isinstance(item, str) else item
        if not isinstance(parsed, dict):
            raise ValueError("a project manifest is not an object")
        manifests.append(parsed)
    return BudgetRead(
        manifests=manifests,
        month_usd=_usd(row[1]),
        lifetime_usd=_usd(row[2]),
        keys=tuple(str(k) for k in (row[3] or [])),
    )


def tenant_budget_guard(step: FailoverStep, amount_usd: float) -> None:
    """Refuse a fallback step that would take the tenant's project past a cap.

    ``amount_usd`` is the step's worst case for this call. Spend is read from
    the cost log, which records every provider, so the cap covers all
    providers combined. Fails closed: if attribution, the project row, a cap
    or the spend can't be read, the fallback is refused rather than risk
    spending past the cap (``budget_refusal``).
    """
    from minions.cost import get_attribution
    from minions.db.connection import active_tenant
    from minions.runs.api import current_run

    attr = get_attribution()
    tenant_id = attr.get("tenant_id") or ""
    project = attr.get("project") or ""
    scope_tenant = active_tenant()
    run = current_run()
    run_tenant = run_project = None
    if run is not None and run.run.tenant_id not in ("", "unrecorded"):
        run_tenant, run_project = run.run.tenant_id, run.run.project
    read: BudgetRead | None = None
    if tenant_id and project:
        try:
            read = read_budget(tenant_id, project, now=datetime.now(tz=UTC))
        except Exception as e:  # noqa: BLE001 — fail closed
            raise FallbackBudgetError(
                f"budget unreadable ({type(e).__name__}); fallback refused"
            ) from e
    refusal = budget_refusal(
        tenant_id=tenant_id,
        project=project,
        scope_tenant=scope_tenant,
        run_tenant=run_tenant,
        run_project=run_project,
        read=read,
        amount_usd=amount_usd,
        founder_tenant=(os.environ.get("MINIONS_FOUNDER_TENANT_ID") or "").strip() or None,
        founder=bool(project) and attr.get("founder") == project,
        run_legacy=run is not None and run.founder_legacy,
    )
    if refusal:
        raise FallbackBudgetError(refusal)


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


_warned_unconfigured: set[str] = set()


def record_unconfigured_fallback(labels: list[str]) -> None:
    """Warn once per tenant per process that no cross-account fallback is usable (#284).

    Without a step billed to another account, an Anthropic credit or key
    outage stops this tenant's crews: the cascade has nowhere to go. Say so
    before that outage, as one ``llm_fallback_unconfigured`` activity row,
    not one per call. Founder / unattributed calls are skipped: the
    operator's own config is not a tenant's to act on.
    """
    from minions.activity import ActivityEntry, append
    from minions.cost import get_attribution

    attr = get_attribution()
    tenant_id = attr.get("tenant_id") or ""
    if not tenant_id or tenant_id in _warned_unconfigured:
        return
    _warned_unconfigured.add(tenant_id)
    names = ", ".join(labels)
    logger.warning("LLM failover: no cross-account fallback usable (%s)", names)
    append(
        ActivityEntry(
            timestamp=datetime.now(tz=UTC),
            event="llm_fallback_unconfigured",
            run_id="llm-fallback-unconfigured",
            crew=attr.get("role") or "llm",
            project=attr.get("project") or "",
            decision_id=attr.get("decision_id") or "",
            agents=(),
            error=(
                f"no fallback provider configured ({names} skipped: no key) — "
                "an Anthropic outage will stop this tenant's crews"
            ),
            tenant_id=tenant_id,
            extra={"steps": labels},
        )
    )
