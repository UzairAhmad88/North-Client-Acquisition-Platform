"""AIRouter provider-selection and labelling contract (no network)."""
import pytest

from integrations.ai.base import BaseAIProvider
from integrations.ai.models import AICompletionRequest, AICompletionResponse
from integrations.ai.providers.gemini import GeminiAIProvider
from integrations.ai.providers.mock import MockAIProvider
from integrations.ai.router import AIRouter

REQ = AICompletionRequest(prompt="hello")


def _clear(monkeypatch):
    for k in ("AI_ENABLED", "AI_PROVIDER", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)


def test_env_without_key_selects_mock_and_marks_fallback(monkeypatch):
    _clear(monkeypatch)
    r = AIRouter()
    assert isinstance(r.provider, MockAIProvider) and r.is_fallback is True


def test_env_with_key_selects_gemini_not_fallback(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    r = AIRouter()
    assert isinstance(r.provider, GeminiAIProvider) and r.is_fallback is False


def test_ai_disabled_forces_mock_even_with_key(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("AI_ENABLED", "false")
    assert isinstance(AIRouter().provider, MockAIProvider)


@pytest.mark.asyncio
async def test_mock_responses_are_always_labelled_mock_fallback(monkeypatch):
    _clear(monkeypatch)
    assert (await AIRouter().complete(REQ)).provider == "mock_fallback"
    assert (await AIRouter(provider=MockAIProvider()).complete(REQ)).provider == "mock_fallback"


@pytest.mark.asyncio
async def test_injected_real_provider_keeps_its_own_label():
    class Fake(BaseAIProvider):
        provider_name = "fake"

        async def generate_completion(self, request):
            return AICompletionResponse(content="{}", provider="fake", status="SUCCESS")

    r = AIRouter(provider=Fake())
    assert r.is_fallback is False
    assert (await r.complete(REQ)).provider == "fake"


@pytest.mark.asyncio
async def test_provider_failure_falls_back_to_labelled_mock():
    class Boom(BaseAIProvider):
        async def generate_completion(self, request):
            raise RuntimeError("down")

    resp = await AIRouter(provider=Boom()).complete(REQ)
    assert resp.provider == "mock_fallback" and resp.status == "SUCCESS"
