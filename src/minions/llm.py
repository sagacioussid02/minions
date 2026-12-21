"""LLM factory mapping a ModelTier to a CrewAI LLM instance.

CrewAI's native ``LLM`` class wraps LiteLLM under the hood, so model names
take the form ``<provider>/<model-id>``. We use Anthropic's published model
ids verbatim.
"""

from __future__ import annotations

from inspect import signature
from typing import TypedDict

from anthropic.resources import Messages
from crewai import LLM
from crewai.llms.base_llm import BaseLLM

from minions.models.roles import (
    CadenceProfile,
    ModelTier,
    Role,
    resolve_model_id,
)

# The SDK itself must accept temperature as well as the model: Anthropic 2.x
# removed it from Messages.create, including for Haiku.
_MODELS_ACCEPTING_TEMPERATURE = ("claude-haiku-4-5",)


class _TemperatureKwargs(TypedDict, total=False):
    temperature: float


def _temperature_kwargs(model_id: str, temperature: float) -> _TemperatureKwargs:
    if model_id.startswith(_MODELS_ACCEPTING_TEMPERATURE) and (
        "temperature" in signature(Messages.create).parameters
    ):
        return {"temperature": temperature}
    return {}


def llm_for_tier(
    tier: ModelTier,
    *,
    api_key: str,
    max_tokens: int = 4096,
    temperature: float = 0.3,
) -> BaseLLM:
    """Build a CrewAI LLM for the given Anthropic tier, with provider failover."""
    return _with_failover(
        tier.value, api_key=api_key, max_tokens=max_tokens, temperature=temperature
    )


def llm_for_role(
    role: Role,
    *,
    api_key: str,
    cadence: CadenceProfile = "v0_frugal",
    tier: ModelTier | None = None,
    overrides: dict[Role, ModelTier] | None = None,
    max_tokens: int = 4096,
    temperature: float = 0.3,
) -> BaseLLM:
    """Build a CrewAI LLM for a role, honoring the model registry.

    ``tier`` is the role's already-resolved tier (e.g. from a ``MinionAgent``,
    which bakes in manifest overrides); a ``MODEL_<ROLE>`` env var still wins
    over it. Defaults preserve current behavior exactly.
    """
    model_id = resolve_model_id(role, cadence=cadence, overrides=overrides, tier=tier)
    return _with_failover(model_id, api_key=api_key, max_tokens=max_tokens, temperature=temperature)


def _with_failover(model_id: str, *, api_key: str, max_tokens: int, temperature: float) -> BaseLLM:
    """The tier's Anthropic LLM, wrapped in the provider failover cascade (#225).

    Returns the plain LLM when failover is disabled or the config offers this
    tier no fallback step. Configured steps without a key are still named in
    the exhausted error, so an outage shows what could not serve (#284).
    """
    from minions.llm_failover import build_failover_llm

    temperature_kwargs = _temperature_kwargs(model_id, temperature)
    primary = LLM(
        model=f"anthropic/{model_id}",
        api_key=api_key,
        max_tokens=max_tokens,
        **temperature_kwargs,
    )
    return build_failover_llm(
        primary,
        model_id=model_id,
        api_key=api_key,
        max_tokens=max_tokens,
        temperature_kwargs=dict(temperature_kwargs),
    )
