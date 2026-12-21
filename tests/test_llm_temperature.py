"""temperature kwarg gating in src/minions/llm.py.

Temperature must be supported by both the model and the installed SDK.
"""

from minions import llm
from minions.llm import llm_for_role, llm_for_tier
from minions.models.roles import ModelTier, Role


def test_sonnet_and_opus_get_no_temperature():
    assert llm_for_tier(ModelTier.SONNET, api_key="sk-test").temperature is None
    assert llm_for_tier(ModelTier.OPUS, api_key="sk-test").temperature is None


def test_haiku_keeps_temperature_when_sdk_supports_it(monkeypatch):
    def create_with_temperature(self, *, model, messages, max_tokens, temperature=None):
        pass

    monkeypatch.setattr(llm.Messages, "create", create_with_temperature)
    assert llm_for_tier(ModelTier.HAIKU, api_key="sk-test").temperature == 0.3


def test_llm_for_role_follows_resolved_model(monkeypatch):
    def create_with_temperature(self, *, model, messages, max_tokens, temperature=None):
        pass

    monkeypatch.setattr(llm.Messages, "create", create_with_temperature)
    # Engineer defaults to Haiku (accepts temperature).
    assert llm_for_role(Role.ENGINEER, api_key="sk-test").temperature == 0.3
    # CEO defaults to Sonnet under v0_frugal (rejects temperature).
    assert llm_for_role(Role.CEO, api_key="sk-test").temperature is None


def test_env_flipped_model_gates_temperature(monkeypatch):
    monkeypatch.setenv("MODEL_ENGINEER", "opus")
    assert llm_for_role(Role.ENGINEER, api_key="sk-test").temperature is None


def test_haiku_omits_temperature_when_sdk_does_not_accept_it(monkeypatch):
    def create_without_temperature(self, *, model, messages, max_tokens):
        pass

    monkeypatch.setattr(llm.Messages, "create", create_without_temperature)
    assert llm_for_tier(ModelTier.HAIKU, api_key="sk-test").temperature is None
    assert llm_for_role(Role.ENGINEER, api_key="sk-test").temperature is None


def test_haiku_native_call_omits_temperature_when_sdk_rejects_it(monkeypatch):
    from types import SimpleNamespace

    from anthropic.types import Message, TextBlock, Usage

    def create_without_temperature(self, *, model, messages, max_tokens):
        pass

    monkeypatch.setattr(llm.Messages, "create", create_without_temperature)
    instance = llm_for_role(Role.ENGINEER, api_key="sk-test")
    sent = {}

    def fake_create(**kwargs):
        sent.update(kwargs)
        return Message(
            id="test",
            type="message",
            role="assistant",
            model="claude-haiku-4-5-20251001",
            content=[TextBlock(type="text", text="ok")],
            stop_reason="end_turn",
            usage=Usage(input_tokens=10, output_tokens=1),
        )

    # The failover wrapper (#225/#284) delegates to its primary step; the
    # SDK client to stub is the primary's.
    from minions.llm_failover import FailoverLLM

    primary = instance.steps[0].llm if isinstance(instance, FailoverLLM) else instance
    monkeypatch.setattr(
        primary,
        "_get_sync_client",
        lambda: SimpleNamespace(messages=SimpleNamespace(create=fake_create)),
    )
    assert instance.call("Reply with the word ok.") == "ok"
    assert "temperature" not in sent
