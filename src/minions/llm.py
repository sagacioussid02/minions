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
) -> LLM:
    """Build a CrewAI LLM for the given Anthropic tier."""
    return LLM(
        model=f"anthropic/{tier.value}",
        api_key=api_key,
        max_tokens=max_tokens,
        **_temperature_kwargs(tier.value, temperature),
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
) -> LLM:
    """Build a CrewAI LLM for a role, honoring the model registry.

    ``tier`` is the role's already-resolved tier (e.g. from a ``MinionAgent``,
    which bakes in manifest overrides); a ``MODEL_<ROLE>`` env var still wins
    over it. Defaults preserve current behavior exactly.
    """
    model_id = resolve_model_id(role, cadence=cadence, overrides=overrides, tier=tier)
    return LLM(
        model=f"anthropic/{model_id}",
        api_key=api_key,
        max_tokens=max_tokens,
        **_temperature_kwargs(model_id, temperature),
    )
