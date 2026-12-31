"""Production model call for the Principal Engineer's weekly pass: its own
tier, provider failover, spend attributed to the project's tenant."""

from __future__ import annotations

from typing import Any

from minions.suggestions.run import Call

MAX_OUTPUT_TOKENS = 900


def pe_call(*, tenant_id: str, project: str) -> Call:
    from crewai import LLM

    from minions.cost import clear_attribution, set_attribution
    from minions.crew_context.runtime import with_context
    from minions.llm import _temperature_kwargs
    from minions.llm_failover import build_failover_llm, load_config
    from minions.models.roles import Role, resolve_model_id
    from minions.secrets import get_anthropic_api_key

    api_key = get_anthropic_api_key()
    model = resolve_model_id(Role.PRINCIPAL)
    temp: dict[str, Any] = dict(_temperature_kwargs(model, 0.2))
    config = load_config()
    config.steps = [s for s in config.steps if s.get("kind") != "free"]  # tenant work: never free
    primary = LLM(model=f"anthropic/{model}", api_key=api_key, max_tokens=MAX_OUTPUT_TOKENS, **temp)
    llm = build_failover_llm(
        primary, model_id=model, api_key=api_key, max_tokens=MAX_OUTPUT_TOKENS,
        temperature_kwargs=temp, config=config,
    )  # fmt: skip

    def _call(messages: list[dict[str, str]]) -> str:
        set_attribution(
            project=project, decision_id=f"pe-suggestion-{project}",
            role=Role.PRINCIPAL.value, tenant_id=tenant_id,
        )  # fmt: skip
        try:
            payload: Any = with_context(messages, tenant_id=tenant_id, project=project)
            return str(llm.call(payload))
        finally:
            clear_attribution()

    return _call
