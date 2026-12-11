"""Optional Ollama-powered VH1-style trivia nuggets ('Insightful Nuggets') with grounded fallback."""

from __future__ import annotations

import json
import random
from typing import Any

import httpx

from plexcast.config import Settings, logger


async def generate_vh1_bubbles(
    http: httpx.AsyncClient,
    cfg: Settings,
    *,
    title: str,
    artist: str,
    album: str,
    year: Any,
    studio: str,
    genres: list[str],
    styles: list[str],
    fmt: str,
    context: str,
) -> list[str]:
    """Generate 3-9 short trivia bubbles via local Ollama, falling back to metadata-grounded facts."""
    pun_hint = (
        " Include one clever, lighthearted music pun or joke related to the song or artist among the bubbles."
        if random.random() < 0.05
        else ""
    )
    prompt = (
        f"You are writing fun, punchy music trivia nuggets for a car music player.\n"
        f"Song: {title}\nArtist: {artist}\nAlbum: {album}\nYear: {year or 'Unknown'}\n"
        f"Label: {studio or 'Unknown'}\nGenres/Styles: {', '.join(genres + styles) or 'Unknown'}\n"
        f"Context:\n{context or 'No extra bio available.'}\n\n"
        f"Return ONLY valid JSON of the form {{\"bubbles\": [\"fact 1\", \"fact 2\", ...]}} with 4 to 7 short, "
        f"engaging, accurate trivia/context nuggets (each 1-2 short sentences, max 140 chars, no numbering, no emojis). "
        f"Stick to grounded facts from the metadata/context and well-known music history.{pun_hint}"
    )
    try:
        r = await http.post(
            f"{cfg.ollama_url}/api/generate",
            json={
                "model": cfg.ollama_model,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.6, "num_predict": 420},
            },
            timeout=22.0,
        )
        if r.status_code == 200:
            raw = r.json().get("response", "{}")
            parsed = json.loads(raw)
            items = [str(b).strip() for b in (parsed.get("bubbles") or []) if str(b).strip()]
            if len(items) >= 3:
                return items[:9]
    except Exception as exc:
        logger.info("Ollama insights fallback for %s: %s", title, exc)

    # Clean grounded fallback bubbles if Ollama is unavailable
    fb: list[str] = []
    if album and year:
        fb.append(f'"{title}" appears on {artist}\'s {year} album {album}.')
    elif album:
        fb.append(f"Featured on the album {album} by {artist}.")
    if studio:
        fb.append(f"Released under {studio}.")
    if genres or styles:
        fb.append(f"Tagged under {', '.join((genres + styles)[:4])}.")
    if fmt:
        fb.append(f"Source file in your Plex library: {fmt}.")
    if context:
        first_sent = context.split(".")[0].strip()
        if len(first_sent) > 25:
            fb.append(first_sent[:150] + ".")
    while len(fb) < 3:
        fb.append("Streaming live via PlexCast Opus audio from your home Plex server.")
    return fb[:9]
