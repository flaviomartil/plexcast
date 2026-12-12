"""Google Gemini API insights provider."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping

import httpx

from plexcast.insights.registry import parse_bubbles, register_insights_provider

API_BASE = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_MODEL = "gemini-3.5-flash-lite"


@register_insights_provider("gemini", priority=10)
class GeminiInsightsProvider:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL) -> None:
        self.api_key = api_key
        self.model = model

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> GeminiInsightsProvider | None:
        key = env.get("GEMINI_API_KEY", "").strip()
        if not key:
            return None
        return cls(key, env.get("GEMINI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL)

    async def generate(self, http: httpx.AsyncClient, prompt: str) -> list[str]:
        url = f"{API_BASE}/models/{self.model}:generateContent"
        headers = {"x-goog-api-key": self.api_key}
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.6,
                "maxOutputTokens": 512,
                "responseMimeType": "application/json",
            },
        }
        r = await http.post(url, headers=headers, json=payload, timeout=15.0)
        if r.status_code in (429, 503):
            await asyncio.sleep(1.0)
            r = await http.post(url, headers=headers, json=payload, timeout=15.0)
        if r.status_code != 200:
            raise RuntimeError(f"Gemini HTTP {r.status_code}: {(r.text or '')[:200]}")
        data = r.json()
        parts = (((data.get("candidates") or [{}])[0].get("content") or {}).get("parts")) or []
        raw = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
        return parse_bubbles(raw)
