"""temperature kwarg gating in src/minions/llm.py.

The current Opus/Sonnet models reject ``temperature`` on Messages.create
(``TypeError: Messages.create() got an unexpected keyword argument
'temperature'``), which killed every tenant planning run on 2026-12-03 in
~1s. llm.py must only forward temperature to models known to accept it.
"""

from minions.llm import llm_for_role, llm_for_tier
from minions.models.roles import ModelTier, Role


def test_sonnet_and_opus_get_no_temperature():
    assert llm_for_tier(ModelTier.SONNET, api_key="sk-test").temperature is None
    assert llm_for_tier(ModelTier.OPUS, api_key="sk-test").temperature is None


def test_haiku_keeps_temperature():
    assert llm_for_tier(ModelTier.HAIKU, api_key="sk-test").temperature == 0.3


def test_llm_for_role_follows_resolved_model():
    # Engineer defaults to Haiku (accepts temperature).
    assert llm_for_role(Role.ENGINEER, api_key="sk-test").temperature == 0.3
    # CEO defaults to Sonnet under v0_frugal (rejects temperature).
    assert llm_for_role(Role.CEO, api_key="sk-test").temperature is None


def test_env_flipped_model_gates_temperature(monkeypatch):
    monkeypatch.setenv("MODEL_ENGINEER", "opus")
    assert llm_for_role(Role.ENGINEER, api_key="sk-test").temperature is None
