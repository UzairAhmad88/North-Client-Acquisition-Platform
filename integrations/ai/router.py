"""AI Router managing model selection, real provider wiring, and safe fallback policies."""

import logging
import os
from typing import Optional

from integrations.ai.base import BaseAIProvider
from integrations.ai.models import AICompletionRequest, AICompletionResponse
from integrations.ai.providers.gemini import GeminiAIProvider
from integrations.ai.providers.mock import MockAIProvider

logger = logging.getLogger("integrations.ai.router")


class AIRouter:
    """Router handling AI completion requests and deterministic fallback policies."""

    def __init__(self, provider: Optional[BaseAIProvider] = None) -> None:
        if provider is not None:
            self.provider = provider
            self.is_fallback = isinstance(provider, MockAIProvider)
            return

        ai_enabled = os.getenv("AI_ENABLED", "true").lower() in ("true", "1", "yes")
        preferred = os.getenv("AI_PROVIDER", "gemini").strip().lower()
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()

        if ai_enabled and preferred == "gemini" and gemini_key:
            self.provider = GeminiAIProvider(api_key=gemini_key)
            self.is_fallback = False
        else:
            self.provider = MockAIProvider()
            self.is_fallback = True

    async def complete(self, request: AICompletionRequest) -> AICompletionResponse:
        """Route completion request to configured provider with graceful fallback."""
        try:
            response = await self.provider.generate_completion(request)
            if self.is_fallback and response.provider == "mock":
                response.provider = "mock_fallback"
            return response
        except Exception as exc:
            logger.warning(
                f"AI provider '{getattr(self.provider, 'provider_name', 'unknown')}' failed: {exc}. "
                "Falling back to deterministic mock response."
            )
            fallback = MockAIProvider()
            resp = await fallback.generate_completion(request)
            resp.provider = "mock_fallback"
            return resp
