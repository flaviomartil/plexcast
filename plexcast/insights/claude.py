"""Anthropic Claude API insights provider."""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from plexcast.insights.registry import parse_bubbles, register_insights_provider

API_BASE = "https://api.anthropic.com/v1"
API_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-haiku-4-5"


@register_insights_provider("claude", aliases=("anthropic",), priority=30)
class AnthropicInsightsProvider:
    def __init__(self, api_key: str, model: str = DEFAULT_MODEL) -> None:
        self.api_key = api_key
        self.model = model

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> AnthropicInsightsProvider | None:
        key = env.get("ANTHROPIC_API_KEY", "").strip()
        if not key:
            return None
        return cls(key, env.get("ANTHROPIC_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL)

    async def generate(self, http: httpx.AsyncClient, prompt: str) -> list[str]:
        r = await http.post(
            f"{API_BASE}/messages",
            headers={
                "x-api-key": self.api_key,
                "anthropic-version": API_VERSION,
            },
            json={
                "model": self.model,
                "max_tokens": 512,
                "temperature": 0.6,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=15.0,
        )
        if r.status_code != 200:
            raise RuntimeError(f"Anthropic HTTP {r.status_code}: {(r.text or '')[:200]}")
        data = r.json()
        blocks = data.get("content") or []
        raw = "".join(str(b.get("text", "")) for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        return parse_bubbles(raw)
