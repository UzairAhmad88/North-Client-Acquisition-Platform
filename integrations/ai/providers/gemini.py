"""Google Gemini AI Provider using httpx (no extra SDK dependency)."""

import json
import os
import time
from typing import Any, Dict, Optional

import httpx

from integrations.ai.base import BaseAIProvider
from integrations.ai.models import AICompletionRequest, AICompletionResponse


class GeminiAIProvider(BaseAIProvider):
    """Calls Google Gemini generateContent REST API with bounded timeout."""

    provider_name: str = "gemini"

    def __init__(
        self,
        api_key: Optional[str] = None,
        model_name: Optional[str] = None,
        timeout_seconds: float = 20.0,
    ) -> None:
        self.api_key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
        self.model_name = model_name or os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip()
        self.timeout_seconds = timeout_seconds

    async def generate_completion(
        self, request: AICompletionRequest
    ) -> AICompletionResponse:
        if not self.api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model_name}:generateContent"
        )
        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }
        payload: Dict[str, Any] = {
            "contents": [{"parts": [{"text": request.prompt}]}],
            "generationConfig": {
                "temperature": getattr(request, "temperature", 0.2),
                "maxOutputTokens": getattr(request, "max_tokens", 1024),
            },
        }
        if getattr(request, "system_prompt", None):
            payload["systemInstruction"] = {
                "parts": [{"text": request.system_prompt}]
            }

        start = time.time()
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()

        latency_ms = int((time.time() - start) * 1000)
        candidates = data.get("candidates", [])
        text_out = ""
        if candidates:
            parts = candidates[0].get("content", {}).get("parts", [])
            text_out = "".join(p.get("text", "") for p in parts if isinstance(p, dict))

        usage = data.get("usageMetadata", {})
        in_tokens = int(usage.get("promptTokenCount", len(request.prompt.split()) * 2))
        out_tokens = int(usage.get("candidatesTokenCount", len(text_out.split()) * 2))
        total_tokens = int(usage.get("totalTokenCount", in_tokens + out_tokens))

        structured: Optional[Dict[str, Any]] = None
        stripped = text_out.strip()
        if stripped.startswith("{") and stripped.endswith("}"):
            try:
                structured = json.loads(stripped)
            except json.JSONDecodeError:
                structured = None

        return AICompletionResponse(
            content=text_out,
            structured_data=structured,
            input_tokens=in_tokens,
            output_tokens=out_tokens,
            total_tokens=total_tokens,
            estimated_cost=round((total_tokens / 1_000_000) * 0.20, 6),
            latency_ms=latency_ms,
            provider=self.provider_name,
            model=self.model_name,
            status="SUCCESS",
        )
