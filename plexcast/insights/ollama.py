"""Local Ollama insights provider."""

from __future__ import annotations

from collections.abc import Mapping

import httpx

from plexcast.insights.registry import parse_bubbles, register_insights_provider

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen2.5:3b"


@register_insights_provider("ollama", priority=100)
class OllamaInsightsProvider:
    def __init__(self, url: str = DEFAULT_URL, model: str = DEFAULT_MODEL) -> None:
        self.url = url.rstrip("/")
        self.model = model

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> OllamaInsightsProvider | None:
        url = env.get("OLLAMA_URL", DEFAULT_URL).strip()
        if not url:
            return None
        model = env.get("OLLAMA_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
        return cls(url, model)

    async def generate(self, http: httpx.AsyncClient, prompt: str) -> list[str]:
        r = await http.post(
            f"{self.url}/api/generate",
            json={
                "model": self.model,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.6, "num_predict": 420},
            },
            timeout=22.0,
        )
        if r.status_code != 200:
            raise RuntimeError(f"Ollama HTTP {r.status_code}: {(r.text or '')[:200]}")
        return parse_bubbles(r.json().get("response", "{}"))
