"""OpenRouter API insights provider (defaults to the free router)."""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from plexcast.insights.registry import parse_bubbles, register_insights_provider

API_BASE = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openrouter/free"


@register_insights_provider("openrouter", aliases=("open_router",), priority=20)
class OpenRouterInsightsProvider:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL) -> None:
        self.api_key = api_key
        self.model = model

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> OpenRouterInsightsProvider | None:
        key = env.get("OPEN_ROUTER_KEY", "").strip()
        if not key:
            return None
        model = env.get("OPEN_ROUTER_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
        return cls(key, model)

    async def generate(self, http: httpx.AsyncClient, prompt: str) -> list[str]:
        r = await http.post(
            f"{API_BASE}/chat/completions",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "HTTP-Referer": "https://github.com/sajacy/plexcast",
                "X-Title": "PlexCast",
            },
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.6,
                "max_tokens": 1536,
                "reasoning": {"exclude": True},
            },
            timeout=10.0,
        )
        if r.status_code != 200:
            raise RuntimeError(f"OpenRouter HTTP {r.status_code}: {(r.text or '')[:200]}")
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        raw = ((choice.get("message") or {}).get("content")) or ""
        if not raw.strip():
            raise RuntimeError(
                f"OpenRouter empty content (model={data.get('model')}, finish={choice.get('finish_reason')})"
            )
        return parse_bubbles(str(raw))
