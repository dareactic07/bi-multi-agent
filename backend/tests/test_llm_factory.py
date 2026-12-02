"""Provider selection tests for local llama.cpp inference."""

import sys
from types import SimpleNamespace

from backend.app.agent.llm_factory import LLMFactory, RuleBasedFallbackChatModel
from backend.app.core.config import Settings


def test_llamacpp_provider_uses_openai_compatible_endpoint(monkeypatch):
    captured = {}

    class FakeChatOpenAI:
        def __init__(self, **kwargs):
            captured.update(kwargs)

    monkeypatch.setitem(sys.modules, "langchain_openai", SimpleNamespace(ChatOpenAI=FakeChatOpenAI))
    settings = Settings(
        _env_file=None,
        LLAMACPP_BASE_URL="http://127.0.0.1:8080/v1",
        LLAMACPP_MODEL="qwen2.5-coder-3b",
        LLAMACPP_API_KEY="local-test-key",
        LLAMACPP_MAX_TOKENS=777,
    )

    model = LLMFactory.get_chat_model(provider="llamacpp", settings=settings)

    assert isinstance(model, FakeChatOpenAI)
    assert captured == {
        "model": "qwen2.5-coder-3b",
        "base_url": "http://127.0.0.1:8080/v1",
        "api_key": "local-test-key",
        "temperature": 0.1,
        "max_tokens": 777,
    }


def test_llamacpp_provider_falls_back_when_dependency_is_missing(monkeypatch):
    monkeypatch.setitem(sys.modules, "langchain_openai", None)

    model = LLMFactory.get_chat_model(provider="llamacpp", settings=Settings(_env_file=None))

    assert isinstance(model, RuleBasedFallbackChatModel)
