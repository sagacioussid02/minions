"""LLM factory mapping a ModelTier to a CrewAI LLM instance.

CrewAI's native ``LLM`` class wraps LiteLLM under the hood, so model names
take the form ``<provider>/<model-id>``. We use Anthropic's published model
ids verbatim.
"""

from __future__ import annotations

from crewai import LLM

from minions.models.roles import (
    CadenceProfile,
    ModelTier,
    Role,
    resolve_model_id,
)

# The current Opus/Sonnet models (claude-opus-4-7, claude-sonnet-4-6) reject
# the ``temperature`` parameter on Messages.create — the API raises
# ``TypeError: Messages.create() got an unexpected keyword argument
# 'temperature'`` and the crew dies instantly (this is what killed every
# tenant planning run on 2026-12-03). Only pass temperature to models known
# to accept it; the rest run at their default sampling temperature.
_MODELS_ACCEPTING_TEMPERATURE = ("claude-haiku-4-5",)


def _temperature_kwargs(model_id: str, temperature: float) -> dict[str, float]:
    if model_id.startswith(_MODELS_ACCEPTING_TEMPERATURE):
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
