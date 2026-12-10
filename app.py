"""PlexCast — Tesla browser audio player + mobile remote with QR & Passkey 2FA."""

from __future__ import annotations

import asyncio
import base64
from collections import OrderedDict, deque
import io
import json
import logging
import os
import random
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import qrcode
import qrcode.image.svg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("plexcast")

STATIC_DIR = Path(__file__).parent / "static"
BROWSER_SAFE_CONTAINERS = {"mp3", "mp4", "m4a", "aac", "ogg", "wav"}
FAVICON_SIZES = {"16x16", "32x32", "48x48", "64x64", "180x180", "192x192", "512x512"}


@dataclass(frozen=True)
class Settings:
    plex_url: str = os.environ.get("PLEX_URL", "http://localhost:32400").rstrip("/")
    plex_token: str = os.environ.get("PLEX_TOKEN", "")
    plex_section: str = os.environ.get("PLEX_MUSIC_SECTION", "1")
    player_token: str = os.environ.get("CAR_PLAYER_TOKEN", "")
    rp_id: str = os.environ.get("RP_ID", "localhost")
    rp_origin: str = os.environ.get("RP_ORIGIN", "") or f"https://{os.environ.get('RP_ID', 'localhost')}"
    passkeys_file: Path = Path(os.environ.get("PASSKEYS_FILE", "/etc/plexcast/passkeys.json"))
    passkey_user: str = os.environ.get("PASSKEY_USER", "plexcast")
    lan_prefixes: tuple[str, ...] = tuple(
        p.strip() for p in os.environ.get("LAN_PREFIXES", "127.,192.168.,10.").split(",") if p.strip()
    )
    pair_ttl_s: float = float(os.environ.get("PAIR_TTL_S", "120"))
    session_ttl_s: float = float(os.environ.get("SESSION_TTL_S", "86400"))
    stream_bitrate: str = os.environ.get("STREAM_BITRATE", "112k")
    ollama_url: str = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
    ollama_model: str = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b")


cfg = Settings()


class AuthManager:
    """Handles LAN/WireGuard checks, QR pairing challenges, session cookies, and WebAuthn Passkeys."""

    def __init__(self, settings: Settings) -> None:
        self.cfg = settings
        self.pair_challenges: dict[str, dict[str, Any]] = {}
        self.active_sessions: dict[str, float] = {}
        self.webauthn_challenges: dict[str, bytes] = {}

    def is_lan_ip(self, ip: str) -> bool:
        return not ip or ip.startswith(self.cfg.lan_prefixes)

    def client_ip(self, headers: Any, client_host: str = "") -> str:
        xff = headers.get("x-forwarded-for", "")
        return xff.split(",")[0].strip() if xff else client_host

    def is_lan(self, request: Request) -> bool:
        ip = self.client_ip(request.headers, request.client.host if request.client else "")
        return self.is_lan_ip(ip)

    def has_valid_session(self, cookies: Any, headers: Any, client_host: str = "", token_param: str = "") -> bool:
        now = time.time()
        for k in [k for k, exp in self.active_sessions.items() if exp < now]:
            self.active_sessions.pop(k, None)
        sess = cookies.get("car_session", "")
        if sess and self.active_sessions.get(sess, 0) > now:
            return True
        tok = self.cfg.player_token
        if tok and tok in (token_param, headers.get("x-car-token", ""), cookies.get("car_token", "")):
            return True
        return self.is_lan_ip(self.client_ip(headers, client_host))

    def require_session(self, request: Request, token: str = "") -> None:
        host = request.client.host if request.client else ""
        if not self.has_valid_session(request.cookies, request.headers, host, token):
            raise HTTPException(status_code=401, detail="Unauthorized — scan QR to unlock")

    def require_lan(self, request: Request) -> None:
        if not self.is_lan(request):
            raise HTTPException(status_code=403, detail="Action requires LAN/WireGuard")

    def load_passkeys(self) -> list[dict[str, Any]]:
        if self.cfg.passkeys_file.exists():
            try:
                return json.loads(self.cfg.passkeys_file.read_text(encoding="utf-8"))
            except Exception:
                return []
        return []

    def save_passkeys(self, creds: list[dict[str, Any]]) -> None:
        self.cfg.passkeys_file.parent.mkdir(parents=True, exist_ok=True)
        self.cfg.passkeys_file.write_text(json.dumps(creds, indent=2), encoding="utf-8")
        os.chmod(self.cfg.passkeys_file, 0o600)

    def new_pair(self) -> tuple[str, int]:
        now = time.time()
        for k in [k for k, v in self.pair_challenges.items() if v["expires"] < now]:
            self.pair_challenges.pop(k, None)
        pid = secrets.token_urlsafe(12)
        self.pair_challenges[pid] = {
            "code": secrets.token_urlsafe(16),
            "expires": now + self.cfg.pair_ttl_s,
            "approved": False,
            "claimed": False,
        }
        return pid, int(self.cfg.pair_ttl_s)

    def verify_assertion(self, assertion: str) -> bool:
        creds = self.load_passkeys()
        if not creds:
            return False
        challenge = self.webauthn_challenges.pop("auth", None)
        if not assertion or not challenge:
            raise HTTPException(status_code=401, detail="Face ID Passkey assertion required")
        ass_obj = json.loads(assertion)
        raw_id = (ass_obj.get("rawId") or ass_obj.get("id", "")).rstrip("=")
        matched = next((c for c in creds if c["credential_id"].rstrip("=") == raw_id), None)
        if not matched:
            raise HTTPException(status_code=401, detail="Unknown Passkey")
        ver = verify_authentication_response(
            credential=ass_obj,
            expected_challenge=challenge,
            expected_origin=self.cfg.rp_origin,
            expected_rp_id=self.cfg.rp_id,
            credential_public_key=base64.urlsafe_b64decode(matched["public_key"]),
            credential_current_sign_count=int(matched.get("sign_count", 0)),
            require_user_verification=True,
        )
        matched["sign_count"] = ver.new_sign_count
        self.save_passkeys(creds)
        return True

    @staticmethod
    def parse_pair_token(text: str) -> tuple[str, str]:
        line = (text or "").strip().splitlines()[0] if text else ""
        if "pair=" in line:
            line = (parse_qs(urlparse(line).query).get("pair") or [""])[0]
        elif line.startswith("CARDJ:"):
            line = line[6:]
        parts = line.split(":", 1)
        if len(parts) != 2 or not all(parts):
            raise HTTPException(status_code=400, detail="Malformed pairing payload")
        return parts[0], parts[1]


class PlexClient:
    """Thin async Plex Music API wrapper."""

    def __init__(self, settings: Settings) -> None:
        self.cfg = settings
        self.http: httpx.AsyncClient | None = None
        self._machine_id: str = ""
        self.insights_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()

    @property
    def headers(self) -> dict[str, str]:
        return {"Accept": "application/json", "X-Plex-Token": self.cfg.plex_token}

    async def start(self) -> None:
        self.http = httpx.AsyncClient(timeout=httpx.Timeout(45.0, connect=6.0))

    async def stop(self) -> None:
        if self.http:
            await self.http.aclose()

    async def get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.http is not None
        resp = await self.http.get(f"{self.cfg.plex_url}{path}", headers=self.headers, params=params)
        resp.raise_for_status()
        return resp.json().get("MediaContainer", {})

    async def machine_id(self) -> str:
        if not self._machine_id:
            self._machine_id = (await self.get_json("/")).get("machineIdentifier", "")
        return self._machine_id

    def track_item(self, m: dict[str, Any], token: str = "") -> dict[str, Any]:
        rk = str(m.get("ratingKey", ""))
        media = (m.get("Media") or [{}])[0]
        part = (media.get("Part") or [{}])[0]
        thumb = m.get("thumb") or m.get("parentThumb") or m.get("grandparentThumb") or ""
        tok_qs = f"?token={token}" if token else ""
        art_tok = f"&token={token}" if token else ""
        return {
            "ratingKey": rk,
            "kind": "track",
            "title": m.get("title", "Unknown Track"),
            "artist": m.get("grandparentTitle") or m.get("originalTitle") or "",
            "album": m.get("parentTitle") or "",
            "subtitle": " · ".join(x for x in (m.get("grandparentTitle"), m.get("parentTitle")) if x),
            "duration_ms": m.get("duration", 0),
            "part_key": part.get("key", ""),
            "container": str(media.get("container", "")).lower(),
            "thumb": f"/car/art?path={thumb}{art_tok}" if thumb else "",
            "stream_url": f"/car/stream/{rk}{tok_qs}",
        }

    def card_item(self, m: dict[str, Any], kind: str) -> dict[str, Any]:
        if kind == "track":
            return self.track_item(m)
        thumb = m.get("thumb") or m.get("parentThumb") or ""
        sub_map = {
            "album": m.get("parentTitle") or "",
            "artist": "Artist",
            "playlist": f"Playlist ({m.get('leafCount', '')} tracks)",
        }
        return {
            "ratingKey": str(m.get("ratingKey", "")),
            "kind": kind,
            "title": m.get("title", "Untitled"),
            "artist": m.get("parentTitle") or m.get("title", ""),
            "album": m.get("title", "") if kind == "album" else "",
            "subtitle": sub_map.get(kind, kind.title()),
            "thumb": f"/car/art?path={thumb}" if thumb else "",
            "stream_url": "",
        }

    def station_item(self, m: dict[str, Any]) -> dict[str, Any]:
        thumb = m.get("thumb") or m.get("art") or ""
        return {
            "ratingKey": str(m.get("key", "")),
            "kind": "station",
            "title": m.get("title", "Station"),
            "subtitle": "Plexamp Station",
            "thumb": f"/car/art?path={thumb}" if thumb else "",
        }

    async def expand_tracks(self, rk: str, kind: str) -> list[dict[str, Any]]:
        assert self.http is not None
        sec, tok = self.cfg.plex_section, self.cfg.player_token
        if kind == "station":
            ident = await self.machine_id()
            path = rk if rk.startswith("/") else f"/library/sections/{sec}/stations/{rk}"
            resp = await self.http.post(
                f"{self.cfg.plex_url}/playQueues",
                headers={**self.headers, "X-Plex-Client-Identifier": "plexcast"},
                params={
                    "type": "audio",
                    "uri": f"server://{ident}/com.plexapp.plugins.library{path}",
                    "continuous": "1",
                    "shuffle": "0",
                    "repeat": "0",
                },
            )
            resp.raise_for_status()
            metas = resp.json().get("MediaContainer", {}).get("Metadata", [])
            return [self.track_item(m, tok) for m in metas[:100]]

        if kind == "genre":
            mc = await self.get_json(
                f"/library/sections/{sec}/all",
                {"type": 10, "genre": rk, "sort": "random", "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 40},
            )
            return [self.track_item(m, tok) for m in mc.get("Metadata", [])[:40]]

        url_map = {
            "track": f"/library/metadata/{rk}",
            "album": f"/library/metadata/{rk}/children",
            "artist": f"/library/metadata/{rk}/allLeaves",
            "playlist": f"/playlists/{rk}/items",
        }
        mc = await self.get_json(url_map.get(kind, f"/library/metadata/{rk}/children"))
        return [self.track_item(m, tok) for m in mc.get("Metadata", [])[:100]]

    async def search(self, query: str) -> dict[str, list[dict[str, Any]]]:
        sec = self.cfg.plex_section
        q_low = query.lower()

        async def search_kind(kind: str, ptype: int, limit: int) -> list[dict[str, Any]]:
            try:
                mc = await self.get_json(f"/library/sections/{sec}/search", {"type": ptype, "query": query})
                return [self.card_item(m, kind) for m in mc.get("Metadata", [])[:limit]]
            except Exception:
                return []

        async def search_playlists() -> list[dict[str, Any]]:
            try:
                mc = await self.get_json("/playlists", {"playlistType": "audio"})
                return [
                    self.card_item(m, "playlist")
                    for m in mc.get("Metadata", [])
                    if q_low in str(m.get("title", "")).lower()
                ][:10]
            except Exception:
                return []

        artists, albums, playlists, tracks = await asyncio.gather(
            search_kind("artist", 8, 12),
            search_kind("album", 9, 12),
            search_playlists(),
            search_kind("track", 10, 16),
        )
        return {
            "artists": artists,
            "albums": albums,
            "playlists": playlists,
            "tracks": tracks,
            "items": artists + albums + playlists + tracks,
        }

    async def track_insights(self, rating_key: str) -> dict[str, Any]:
        """Gather Plex rich metadata, internet artwork fallback, and 3-9 VH1 Pop-Up Video trivia bubbles."""
        if rating_key in self.insights_cache:
            self.insights_cache.move_to_end(rating_key)
            return self.insights_cache[rating_key]

        assert self.http is not None

        async def fetch_meta(rk: str) -> dict[str, Any]:
            if not rk:
                return {}
            try:
                ms = (await self.get_json(f"/library/metadata/{rk}")).get("Metadata", [])
                return ms[0] if ms else {}
            except Exception:
                return {}

        tm = await fetch_meta(rating_key)
        if not tm:
            raise HTTPException(status_code=404, detail="Track not found")

        am, arm = await asyncio.gather(
            fetch_meta(str(tm.get("parentRatingKey", ""))),
            fetch_meta(str(tm.get("grandparentRatingKey", ""))),
        )

        title = tm.get("title") or "Unknown Track"
        artist = tm.get("grandparentTitle") or arm.get("title") or ""
        album = tm.get("parentTitle") or am.get("title") or ""
        year = tm.get("year") or am.get("year") or None
        released = am.get("originallyAvailableAt") or ""
        studio = am.get("studio") or ""
        genres = [g.get("tag", "") for g in (am.get("Genre") or arm.get("Genre") or []) if g.get("tag")][:4]
        styles = [s.get("tag", "") for s in (am.get("Style") or arm.get("Style") or []) if s.get("tag")][:4]

        media = (tm.get("Media") or [{}])[0]
        stream = ((media.get("Part") or [{}])[0].get("Stream") or [{}])[0]
        codec = str(media.get("audioCodec") or media.get("container") or "").upper()
        bitrate = media.get("bitrate") or 0
        sample_rate = stream.get("samplingRate") or 0
        fmt_parts = [p for p in (codec, f"{bitrate} kbps" if bitrate else "", f"{sample_rate/1000:.1f} kHz" if sample_rate else "") if p]

        thumb_path = tm.get("thumb") or tm.get("parentThumb") or am.get("thumb") or arm.get("thumb") or ""
        art_url = f"/car/art?path={thumb_path}" if thumb_path else ""
        if not art_url and (artist or title):
            # Fallback: iTunes Search API for crisp 600x600 cover art
            try:
                r = await self.http.get(
                    "https://itunes.apple.com/search",
                    params={"term": f"{artist} {title}".strip(), "entity": "song", "limit": 1},
                    timeout=5.0,
                )
                if r.status_code == 200:
                    res = r.json().get("results") or []
                    if res and res[0].get("artworkUrl100"):
                        art_url = res[0]["artworkUrl100"].replace("100x100bb", "600x600bb")
            except Exception:
                pass

        album_summary = (am.get("summary") or "").strip()
        artist_summary = (arm.get("summary") or "").strip()
        flavor = album_summary or artist_summary
        if len(flavor) > 900:
            cut = flavor[:900]
            end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
            if end > 200:
                flavor = cut[: end + 1].strip()

        wiki_extract = ""
        if len(album_summary) + len(artist_summary) < 160 and artist:
            try:
                slug = artist.replace(" ", "_")
                wr = await self.http.get(
                    f"https://en.wikipedia.org/api/rest_v1/page/summary/{slug}",
                    headers={"User-Agent": "PlexCast/1.0"},
                    timeout=4.0,
                )
                if wr.status_code == 200:
                    wiki_extract = (wr.json().get("extract") or "")[:900]
            except Exception:
                pass

        bubbles = await self._generate_vh1_bubbles(
            title=title, artist=artist, album=album, year=year, studio=studio,
            genres=genres, styles=styles, fmt=" · ".join(fmt_parts),
            context="\n\n".join(x for x in (album_summary[:1000], artist_summary[:1000], wiki_extract) if x),
        )

        result = {
            "ratingKey": rating_key,
            "title": title,
            "artist": artist,
            "album": album,
            "year": year,
            "released": released,
            "studio": studio,
            "track_num": tm.get("index"),
            "disc_num": tm.get("parentIndex"),
            "duration_ms": tm.get("duration") or 0,
            "genres": genres,
            "styles": styles,
            "audio_format": " · ".join(fmt_parts),
            "art_url": art_url,
            "flavor": flavor,
            "bubbles": bubbles,
        }
        self.insights_cache[rating_key] = result
        while len(self.insights_cache) > 50:
            self.insights_cache.popitem(last=False)
        return result

    async def _generate_vh1_bubbles(
        self,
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
        assert self.http is not None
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
            r = await self.http.post(
                f"{self.cfg.ollama_url}/api/generate",
                json={
                    "model": self.cfg.ollama_model,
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
            fb.append(f"\"{title}\" appears on {artist}'s {year} album {album}.")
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
            fb.append(f"Streaming live via PlexCast Opus audio from your home Plex server.")
        return fb[:9]

    async def build_seed_radio(self, seed_keys: list[str], count: int = 25) -> list[dict[str, Any]]:
        sec, tok = self.cfg.plex_section, self.cfg.player_token
        clean = [str(k) for k in seed_keys if str(k).isdigit()][-10:]
        seed_set = set(clean)

        async def fetch_one(rk: str) -> dict[str, Any] | None:
            try:
                ms = (await self.get_json(f"/library/metadata/{rk}")).get("Metadata", [])
                return ms[0] if ms else None
            except Exception:
                return None

        t_metas = [m for m in await asyncio.gather(*(fetch_one(k) for k in clean)) if m]
        artist_rks = list(dict.fromkeys(str(m.get("grandparentRatingKey", "")) for m in t_metas if m.get("grandparentRatingKey")))
        a_metas = [m for m in await asyncio.gather(*(fetch_one(a) for a in artist_rks[:6])) if m]

        genre_ids = list(dict.fromkeys(str(g.get("id", "")) for a in a_metas for g in a.get("Genre", []) if g.get("id")))
        sim_names = list(dict.fromkeys(str(s.get("tag", "")).strip() for a in a_metas for s in a.get("Similar", []) if s.get("tag")))
        random.shuffle(sim_names)

        candidates: dict[str, dict[str, Any]] = {}

        async def collect(path: str, params: dict[str, Any] | None = None, limit: int = 12) -> None:
            try:
                for m in (await self.get_json(path, params)).get("Metadata", [])[:limit]:
                    rk = str(m.get("ratingKey", ""))
                    if rk and rk not in seed_set and rk not in candidates:
                        candidates[rk] = self.track_item(m, tok)
            except Exception:
                pass

        async def collect_similar(name: str) -> None:
            try:
                ms = (await self.get_json(f"/library/sections/{sec}/search", {"type": 8, "query": name})).get("Metadata", [])
                if ms and ms[0].get("ratingKey"):
                    await collect(f"/library/metadata/{ms[0]['ratingKey']}/allLeaves", limit=6)
            except Exception:
                pass

        tasks = [
            collect(f"/library/sections/{sec}/all", {"type": 10, "genre": gid, "sort": "random", "X-Plex-Container-Start": 0, "X-Plex-Container-Size": 20}, 20)
            for gid in genre_ids[:4]
        ] + [collect_similar(n) for n in sim_names[:6]] + [
            collect(f"/library/metadata/{ark}/allLeaves", limit=8) for ark in artist_rks[:4]
        ]
        if tasks:
            await asyncio.gather(*tasks)

        pool = list(candidates.values())
        if len(pool) < 5:
            try:
                for t in await self.expand_tracks(f"/library/sections/{sec}/stations/1", "station"):
                    if t["ratingKey"] not in seed_set and t["ratingKey"] not in candidates:
                        pool.append(t)
            except Exception:
                pass

        random.shuffle(pool)
        ordered, deferred = [], []
        for trk in pool:
            (deferred if ordered and trk.get("artist") == ordered[-1].get("artist") else ordered).append(trk)
        return (ordered + deferred)[:count]


@dataclass
class HubState:
    """Shared real-time playback state, WebSocket hub & continuous Ogg/Opus broadcaster."""

    ws_clients: set[WebSocket] = field(default_factory=set)
    ws_players: set[WebSocket] = field(default_factory=set)
    stream_subs: set[asyncio.Queue[bytes]] = field(default_factory=set)
    stream_ring: deque[bytes] = field(default_factory=lambda: deque(maxlen=2))
    ogg_header: bytes = b""
    active_decoder: asyncio.subprocess.Process | None = None
    encoder_proc: asyncio.subprocess.Process | None = None
    producer_task: asyncio.Task[Any] | None = None
    encoder_reader_task: asyncio.Task[Any] | None = None
    _stream_event: asyncio.Event | None = None
    data: dict[str, Any] = field(
        default_factory=lambda: {
            "carousel": [],
            "current_track": None,
            "queue": [],
            "history": [],
            "current_index": 0,
            "override_track": None,
            "playing": False,
            "player_connected": False,
            "stream_gen": 0,
            "track_offset_ms": 0,
            "track_started_at": 0.0,
            "status_text": "Ready",
            "updated_at": time.time(),
        }
    )

    def event(self) -> asyncio.Event:
        if self._stream_event is None:
            self._stream_event = asyncio.Event()
        return self._stream_event

    def bump_stream(self) -> None:
        self.data["stream_gen"] = int(self.data.get("stream_gen", 0)) + 1
        self.stream_ring.clear()
        self.ogg_header = b""
        for q in list(self.stream_subs):
            while not q.empty():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break
        for proc in (self.active_decoder, self.encoder_proc):
            if proc and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        ev = self.event()
        ev.set()
        ev.clear()

    def push_audio_chunk(self, chunk: bytes, cache: bool = True) -> None:
        if cache:
            self.stream_ring.append(chunk)
        for q in list(self.stream_subs):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(chunk)
            except asyncio.QueueFull:
                pass

    def record_history(self, trk: dict[str, Any] | None) -> None:
        if not trk or not trk.get("ratingKey"):
            return
        hist = self.data["history"]
        if hist and hist[-1].get("ratingKey") == trk["ratingKey"]:
            return
        hist.append({k: trk.get(k, "") for k in ("ratingKey", "kind", "title", "artist", "album", "subtitle", "duration_ms", "thumb", "stream_url", "part_key")})
        if len(hist) > 100:
            self.data["history"] = hist[-100:]

    def current_track(self) -> dict[str, Any] | None:
        return self.data.get("override_track") or self.data.get("current_track")

    def current_position_ms(self) -> int:
        off = int(self.data.get("track_offset_ms", 0) or 0)
        if self.data.get("playing") and self.data.get("track_started_at"):
            off += int((time.time() - float(self.data["track_started_at"])) * 1000)
        cur = self.current_track()
        dur = int((cur or {}).get("duration_ms", 0) or 0)
        return max(0, min(off, dur)) if dur > 0 else max(0, off)

    def _reset_clock(self, offset_ms: int = 0, playing: bool = True) -> None:
        self.data["track_offset_ms"] = max(0, int(offset_ms))
        self.data["track_started_at"] = time.time() if playing else 0.0

    async def broadcast(self) -> None:
        self.data["player_connected"] = len(self.ws_players) > 0
        self.data["server_now"] = time.time()
        self.data["updated_at"] = self.data["server_now"]
        payload = json.dumps({"type": "state", "state": self.data})
        dead: list[WebSocket] = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_text(payload)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)
            self.ws_players.discard(ws)

    async def set_queue(self, tracks: list[dict[str, Any]], start_index: int = 0, status: str = "", bump: bool = True) -> None:
        prev = self.current_track()
        if prev and not self.data.get("override_track"):
            self.record_history(prev)
        idx = max(0, min(start_index, len(tracks) - 1))
        active = tracks[idx]
        upcoming = tracks[idx + 1 :]
        self.data.update(
            current_track=active,
            queue=upcoming,
            carousel=tracks[:18],
            current_index=0,
            override_track=None,
            playing=True,
            status_text=status or f"Playing {active['title']}",
        )
        self._reset_clock(0, playing=True)
        if bump:
            self.bump_stream()
        await self.broadcast()

    async def _start_auto_radio(self, bump: bool) -> bool:
        seeds = [t["ratingKey"] for t in self.data["history"][-10:] if t.get("ratingKey")]
        cur = self.current_track()
        if cur and cur.get("ratingKey") and (not seeds or seeds[-1] != cur["ratingKey"]):
            seeds = (seeds + [cur["ratingKey"]])[-10:]
        tracks = await plex.build_seed_radio(seeds, count=25)
        if tracks:
            await self.set_queue(tracks, 0, "Auto Radio · Based on recent tracks", bump=bump)
            return True
        return False

    async def apply_control(self, action: str, index: int = 0, position_ms: int = 0) -> None:
        q = self.data["queue"]
        if action == "play":
            if not self.data["playing"]:
                self._reset_clock(self.data.get("track_offset_ms", 0), playing=True)
            self.data["playing"] = True
        elif action == "pause":
            if self.data["playing"]:
                self._reset_clock(self.current_position_ms(), playing=False)
            self.data["playing"] = False
        elif action == "seek":
            cur = self.current_track()
            dur = int((cur or {}).get("duration_ms", 0) or 0)
            pos = max(0, min(int(position_ms), dur)) if dur > 0 else max(0, int(position_ms))
            self._reset_clock(pos, playing=bool(self.data["playing"]))
        elif action == "next":
            if self.data.get("override_track"):
                self.data["override_track"] = None
                if not self.data.get("current_track"):
                    if q:
                        self.data["current_track"] = q.pop(0)
                    elif await self._start_auto_radio(bump=True):
                        return
                self.data["playing"] = True
                self._reset_clock(0, playing=True)
            else:
                self.record_history(self.data.get("current_track"))
                if q:
                    self.data["current_track"] = q.pop(0)
                    self.data["playing"] = True
                    self._reset_clock(0, playing=True)
                elif await self._start_auto_radio(bump=True):
                    return
                else:
                    self.data["playing"] = False
                    self._reset_clock(0, playing=False)
        elif action == "prev":
            self.data["override_track"] = None
            hist = self.data["history"]
            if hist:
                if self.data.get("current_track"):
                    q.insert(0, self.data["current_track"])
                self.data["current_track"] = hist.pop()
                self.data["playing"] = True
                self._reset_clock(0, playing=True)
        elif action in ("queue_pick", "track_index") and q and 0 <= index < len(q):
            if not self.data.get("override_track"):
                self.record_history(self.data.get("current_track"))
            self.data["override_track"] = None
            self.data["current_track"] = q[index]
            self.data["queue"] = q[index + 1 :]
            self.data["playing"] = True
            self._reset_clock(0, playing=True)
        self.bump_stream()
        cur = self.current_track()
        if cur:
            self.data["status_text"] = ("Playing " if self.data["playing"] else "Paused ") + cur["title"]
        await self.broadcast()

    async def advance_after_track_end(self) -> None:
        """Called by the live Opus stream when the current track finishes naturally (even when browser is minimized)."""
        q = self.data["queue"]
        if self.data.get("override_track"):
            self.data["override_track"] = None
            if not self.data.get("current_track"):
                if q:
                    self.data["current_track"] = q.pop(0)
                else:
                    if not await self._start_auto_radio(bump=False):
                        self.data["playing"] = False
                        self._reset_clock(0, playing=False)
                        await self.broadcast()
                    return
        else:
            self.record_history(self.data.get("current_track"))
            if q:
                self.data["current_track"] = q.pop(0)
            else:
                if not await self._start_auto_radio(bump=False):
                    self.data["playing"] = False
                    self._reset_clock(0, playing=False)
                    await self.broadcast()
                return
        self._reset_clock(0, playing=True)
        cur = self.current_track()
        if cur:
            self.data["status_text"] = f"Playing {cur['title']}"
        await self.broadcast()


auth = AuthManager(cfg)
plex = PlexClient(cfg)
hub = HubState()
app = FastAPI(title="PlexCast")


@app.on_event("startup")
async def _startup() -> None:
    await plex.start()
    hub.producer_task = asyncio.create_task(_icecast_producer())
    logger.info("Started PlexCast (Plex=%s section=%s, Opus=%s)", cfg.plex_url, cfg.plex_section, cfg.stream_bitrate)


@app.on_event("shutdown")
async def _shutdown() -> None:
    for task in (hub.producer_task, hub.encoder_reader_task):
        if task:
            task.cancel()
    for proc in (hub.active_decoder, hub.encoder_proc):
        if proc and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    await plex.stop()


# --- Pages & Static Assets ---

@app.get("/car/player")
async def player_page(token: str = "") -> HTMLResponse:
    resp = HTMLResponse((STATIC_DIR / "player.html").read_text(encoding="utf-8"))
    if token and token == cfg.player_token:
        resp.set_cookie("car_token", token, httponly=True, samesite="lax", max_age=86400 * 30)
    return resp


@app.get("/car/remote")
async def remote_page(request: Request, token: str = "") -> HTMLResponse:
    auth.require_session(request, token)
    resp = HTMLResponse((STATIC_DIR / "remote.html").read_text(encoding="utf-8"))
    if token and token == cfg.player_token:
        resp.set_cookie("car_token", token, httponly=True, samesite="lax", max_age=86400 * 30)
    return resp


@app.get("/car/manifest.webmanifest")
async def manifest() -> FileResponse:
    return FileResponse(STATIC_DIR / "manifest.webmanifest", media_type="application/manifest+json")


@app.get("/car/jsQR.js")
async def jsqr_lib() -> FileResponse:
    return FileResponse(STATIC_DIR / "jsQR.js", media_type="application/javascript")


@app.get("/car/favicon.ico")
async def favicon_ico() -> FileResponse:
    return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon", headers={"Cache-Control": "public, max-age=86400"})


@app.get("/car/favicon-{size}.png")
async def favicon_png(size: str) -> FileResponse:
    if size not in FAVICON_SIZES:
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(STATIC_DIR / f"favicon-{size}.png", media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


# --- Session, QR Pairing & WebAuthn Passkeys ---

@app.get("/car/api/session")
async def api_session(request: Request, token: str = "") -> JSONResponse:
    host = request.client.host if request.client else ""
    return JSONResponse({"unlocked": auth.has_valid_session(request.cookies, request.headers, host, token)})


@app.post("/car/api/lock")
async def api_lock(request: Request) -> JSONResponse:
    auth.active_sessions.pop(request.cookies.get("car_session", ""), None)
    resp = JSONResponse({"locked": True})
    resp.delete_cookie("car_session")
    return resp


@app.post("/car/api/pair/new")
async def pair_new() -> JSONResponse:
    pid, ttl = auth.new_pair()
    return JSONResponse({"pair_id": pid, "expires_in": ttl})


@app.get("/car/api/pair/qr/{pair_id}")
async def pair_qr(pair_id: str) -> Response:
    ch = auth.pair_challenges.get(pair_id)
    if not ch or ch["expires"] < time.time():
        raise HTTPException(status_code=404, detail="QR expired")
    payload = f"{cfg.rp_origin}/car/remote?pair={pair_id}:{ch['code']}"
    buf = io.BytesIO()
    qrcode.make(payload, image_factory=qrcode.image.svg.SvgPathImage, box_size=12, border=2).save(buf)
    return Response(content=buf.getvalue(), media_type="image/svg+xml", headers={"Cache-Control": "no-store"})


@app.get("/car/api/pair/status/{pair_id}")
async def pair_status(pair_id: str) -> JSONResponse:
    ch = auth.pair_challenges.get(pair_id)
    if not ch or ch["expires"] < time.time():
        return JSONResponse({"approved": False, "expired": True})
    if ch["approved"] and not ch["claimed"]:
        ch["claimed"] = True
        tok = secrets.token_urlsafe(32)
        auth.active_sessions[tok] = time.time() + cfg.session_ttl_s
        resp = JSONResponse({"approved": True, "expired": False})
        resp.set_cookie("car_session", tok, httponly=True, secure=True, samesite="lax", max_age=int(cfg.session_ttl_s))
        return resp
    return JSONResponse({"approved": False, "expired": False})


@app.post("/car/api/pair/approve", dependencies=[Depends(auth.require_lan)])
async def pair_approve(request: Request) -> JSONResponse:
    body = await request.json()
    used_pk = auth.verify_assertion(body.get("assertion", ""))
    pid, pcode = auth.parse_pair_token(body.get("pair", ""))
    ch = auth.pair_challenges.get(pid)
    if not ch or ch["expires"] < time.time():
        raise HTTPException(status_code=404, detail="QR code expired — refresh Tesla screen")
    if not secrets.compare_digest(ch["code"], pcode):
        raise HTTPException(status_code=403, detail="Invalid QR code")
    ch["approved"] = True
    logger.info("Approved PlexCast session via QR (passkey=%s)", used_pk)
    return JSONResponse({"approved": True, "message": "Tesla unlocked!"})


@app.get("/car/api/passkey/status", dependencies=[Depends(auth.require_session)])
async def passkey_status() -> JSONResponse:
    creds = auth.load_passkeys()
    return JSONResponse({"registered": bool(creds), "count": len(creds)})


@app.post("/car/api/passkey/register/options", dependencies=[Depends(auth.require_lan)])
async def passkey_register_options() -> JSONResponse:
    opts = generate_registration_options(
        rp_id=cfg.rp_id,
        rp_name="PlexCast",
        user_id=f"{cfg.passkey_user}-plexcast".encode(),
        user_name=cfg.passkey_user,
        user_display_name=cfg.passkey_user.title(),
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.PREFERRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
    )
    auth.webauthn_challenges["reg"] = opts.challenge
    return JSONResponse(json.loads(options_to_json(opts)))


@app.post("/car/api/passkey/register/verify", dependencies=[Depends(auth.require_lan)])
async def passkey_register_verify(request: Request) -> JSONResponse:
    challenge = auth.webauthn_challenges.pop("reg", None)
    if not challenge:
        raise HTTPException(status_code=400, detail="Missing registration challenge")
    ver = verify_registration_response(
        credential=await request.json(),
        expected_challenge=challenge,
        expected_origin=cfg.rp_origin,
        expected_rp_id=cfg.rp_id,
        require_user_verification=True,
    )
    creds = auth.load_passkeys()
    creds.append({
        "credential_id": base64.urlsafe_b64encode(ver.credential_id).decode("ascii"),
        "public_key": base64.urlsafe_b64encode(ver.credential_public_key).decode("ascii"),
        "sign_count": ver.sign_count,
    })
    auth.save_passkeys(creds)
    return JSONResponse({"registered": True, "count": len(creds)})


@app.post("/car/api/passkey/auth/options", dependencies=[Depends(auth.require_lan)])
async def passkey_auth_options() -> JSONResponse:
    creds = auth.load_passkeys()
    if not creds:
        return JSONResponse({"required": False})
    opts = generate_authentication_options(
        rp_id=cfg.rp_id,
        allow_credentials=[PublicKeyCredentialDescriptor(id=base64.urlsafe_b64decode(c["credential_id"])) for c in creds],
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    auth.webauthn_challenges["auth"] = opts.challenge
    data = json.loads(options_to_json(opts))
    data["required"] = True
    return JSONResponse(data)


# --- Plex Browse, Search, Radio & Playback ---

@app.get("/car/state", dependencies=[Depends(auth.require_session)])
async def get_state() -> JSONResponse:
    return JSONResponse(hub.data)


@app.get("/car/api/home", dependencies=[Depends(auth.require_session)])
async def api_home() -> JSONResponse:
    sec = cfg.plex_section
    mc = await plex.get_json(f"/hubs/sections/{sec}", {"includeStations": 1, "count": 14})
    shelves = []
    for h in mc.get("Hub", []):
        metas = h.get("Metadata") or []
        hid = (h.get("hubIdentifier") or "").lower()
        items = [
            plex.station_item(m) if ("station" in hid or str(m.get("key", "")).startswith(f"/library/sections/{sec}/stations/"))
            else plex.card_item(m, m.get("type") or "album")
            for m in metas
            if ("station" in hid or (m.get("type") or "album") in ("artist", "album", "track", "playlist"))
        ]
        if items:
            shelves.append({"title": h.get("title", "Mix"), "id": hid, "items": items})
    return JSONResponse({"shelves": shelves})


@app.get("/car/api/browse", dependencies=[Depends(auth.require_session)])
async def api_browse(tab: str = "albums", start: int = 0, size: int = 60) -> JSONResponse:
    sec = cfg.plex_section
    if tab in ("artists", "albums"):
        ptype, sort, kind = (8, "titleSort", "artist") if tab == "artists" else (9, "addedAt:desc", "album")
        mc = await plex.get_json(f"/library/sections/{sec}/all", {"type": ptype, "sort": sort, "X-Plex-Container-Start": start, "X-Plex-Container-Size": size})
        items = [plex.card_item(m, kind) for m in mc.get("Metadata", [])]
        return JSONResponse({"items": items, "total": mc.get("totalSize", len(items))})
    if tab == "playlists":
        mc = await plex.get_json("/playlists", {"playlistType": "audio"})
        items = [plex.card_item(m, "playlist") for m in mc.get("Metadata", [])]
        return JSONResponse({"items": items, "total": len(items)})
    if tab == "radios":
        hub_mc = await plex.get_json(f"/hubs/sections/{sec}", {"includeStations": 1, "count": 12})
        stations = [plex.station_item(m) for h in hub_mc.get("Hub", []) if "station" in (h.get("hubIdentifier") or "").lower() for m in h.get("Metadata", [])]
        gen_mc = await plex.get_json(f"/library/sections/{sec}/genre")
        genres = [{"ratingKey": str(g.get("key", "")), "kind": "genre", "title": g.get("title", "Genre"), "subtitle": "Genre Radio", "thumb": ""} for g in gen_mc.get("Directory", [])]
        return JSONResponse({"stations": stations, "genres": genres})
    raise HTTPException(status_code=400, detail="Unknown tab")


@app.get("/car/api/search", dependencies=[Depends(auth.require_session)])
async def api_search(q: str = "") -> JSONResponse:
    q = q.strip()
    if not q:
        return JSONResponse({"artists": [], "albums": [], "playlists": [], "tracks": [], "items": []})
    return JSONResponse(await plex.search(q))


@app.get("/car/api/detail", dependencies=[Depends(auth.require_session)])
async def api_detail(ratingKey: str = "", kind: str = "album") -> JSONResponse:
    if not ratingKey:
        raise HTTPException(status_code=400, detail="Missing ratingKey")
    tracks = await plex.expand_tracks(ratingKey, kind)
    return JSONResponse({"tracks": tracks, "count": len(tracks)})


@app.get("/car/api/track-insights/{rating_key}", dependencies=[Depends(auth.require_session)])
async def api_track_insights(rating_key: str) -> JSONResponse:
    return JSONResponse(await plex.track_insights(rating_key))


@app.post("/car/api/radio/from-seeds", dependencies=[Depends(auth.require_session)])
async def api_radio_from_seeds(request: Request) -> JSONResponse:
    tracks = await plex.build_seed_radio((await request.json()).get("seeds") or [], count=25)
    if not tracks:
        raise HTTPException(status_code=404, detail="Could not build radio from seeds")
    await hub.set_queue(tracks, 0, "Auto Radio · Based on recent tracks")
    return JSONResponse({"ok": True, "state": hub.data})


@app.post("/car/api/play", dependencies=[Depends(auth.require_session)])
async def api_play(request: Request) -> JSONResponse:
    body = await request.json()
    provided = body.get("tracks")
    if isinstance(provided, list) and provided:
        tracks = list(provided)
    else:
        rk = str(body.get("ratingKey", ""))
        if not rk:
            raise HTTPException(status_code=400, detail="Missing ratingKey")
        tracks = await plex.expand_tracks(rk, str(body.get("kind", "track")))
    if not tracks:
        raise HTTPException(status_code=404, detail="No tracks found")
    shuffle = bool(body.get("shuffle", False))
    if shuffle:
        random.shuffle(tracks)
    start_idx = 0 if shuffle else int(body.get("start_index", 0) or 0)
    title = str(body.get("title", ""))
    await hub.set_queue(tracks, start_idx, f"Playing {title}" if title else "")
    return JSONResponse({"ok": True, "state": hub.data})


@app.post("/car/api/control", dependencies=[Depends(auth.require_session)])
async def api_control(request: Request) -> JSONResponse:
    body = await request.json()
    await hub.apply_control(
        str(body.get("action", "")),
        int(body.get("index", 0) or 0),
        int(body.get("position_ms", 0) or 0),
    )
    return JSONResponse({"ok": True, "state": hub.data})


# --- Media Proxies (Artwork & Audio Stream) ---

@app.get("/car/art", dependencies=[Depends(auth.require_session)])
async def proxy_art(path: str = Query(...)) -> Response:
    if not path.startswith("/library/"):
        raise HTTPException(status_code=400, detail="Invalid artwork path")
    assert plex.http is not None
    resp = await plex.http.get(f"{cfg.plex_url}{path}", headers={"X-Plex-Token": cfg.plex_token}, params={"width": 400, "height": 400, "minSize": 1})
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail="Artwork fetch failed")
    return Response(content=resp.content, media_type=resp.headers.get("content-type", "image/jpeg"), headers={"Cache-Control": "public, max-age=86400"})


async def _resolve_plex_part_url(trk: dict[str, Any]) -> str:
    part_key = trk.get("part_key") or ""
    if not part_key:
        metas = (await plex.get_json(f"/library/metadata/{trk['ratingKey']}")).get("Metadata", [])
        if metas:
            media = (metas[0].get("Media") or [{}])[0]
            part_key = ((media.get("Part") or [{}])[0]).get("key", "")
    return f"{cfg.plex_url}{part_key}" if part_key else ""


PCM_SILENCE_CHUNK = b"\x00" * (48000 * 2 * 2 // 5)  # 200ms of 48kHz stereo s16le silence


async def _read_ogg_pages(enc: asyncio.subprocess.Process) -> None:
    """Split persistent Opus encoder stdout into Ogg pages; ignore any bytes if this encoder was superseded."""
    assert enc.stdout is not None
    buf = b""
    header_pages: list[bytes] = []
    while hub.encoder_proc is enc:
        chunk = await enc.stdout.read(8192)
        if not chunk or hub.encoder_proc is not enc:
            break
        buf += chunk
        while hub.encoder_proc is enc:
            idx = buf.find(b"OggS")
            if idx < 0:
                buf = b""
                break
            if idx > 0:
                buf = buf[idx:]
            nxt = buf.find(b"OggS", 4)
            if nxt < 0:
                break
            page = buf[:nxt]
            buf = buf[nxt:]
            if len(header_pages) < 2:
                header_pages.append(page)
                if len(header_pages) == 2 and hub.encoder_proc is enc:
                    hub.ogg_header = b"".join(header_pages)
            elif hub.encoder_proc is enc:
                hub.push_audio_chunk(page, cache=True)


async def _ensure_opus_encoder() -> asyncio.subprocess.Process:
    if hub.encoder_proc and hub.encoder_proc.returncode is None:
        return hub.encoder_proc
    hub.ogg_header = b""
    hub.stream_ring.clear()
    enc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-hide_banner", "-loglevel", "error",
        "-fflags", "+nobuffer", "-flags", "+low_delay",
        "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
        "-c:a", "libopus", "-b:a", cfg.stream_bitrate, "-vbr", "on", "-application", "audio",
        "-page_duration", "200000", "-flush_packets", "1", "-f", "ogg", "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    hub.encoder_proc = enc
    hub.encoder_reader_task = asyncio.create_task(_read_ogg_pages(enc))
    return enc


async def _icecast_producer() -> None:
    """Single background PCM -> persistent Ogg/Opus broadcaster shared by all /car/stream/live.ogg listeners."""
    while True:
        try:
            if not hub.stream_subs:
                if hub.encoder_proc and hub.encoder_proc.returncode is None:
                    try:
                        hub.encoder_proc.kill()
                    except ProcessLookupError:
                        pass
                    await hub.encoder_proc.wait()
                    hub.encoder_proc = None
                try:
                    await asyncio.wait_for(hub.event().wait(), timeout=1.0)
                except asyncio.TimeoutError:
                    pass
                continue

            enc = await _ensure_opus_encoder()
            assert enc.stdin is not None
            trk = hub.current_track()
            if not hub.data["playing"] or not trk:
                enc.stdin.write(PCM_SILENCE_CHUNK)
                await enc.stdin.drain()
                try:
                    await asyncio.wait_for(hub.event().wait(), timeout=0.2)
                except asyncio.TimeoutError:
                    pass
                continue

            gen_before = hub.data["stream_gen"]
            src_url = await _resolve_plex_part_url(trk)
            if not src_url:
                await hub.advance_after_track_end()
                continue

            start_sec = hub.current_position_ms() / 1000.0
            ff_args = [
                "ffmpeg", "-hide_banner", "-loglevel", "error",
                "-re",
                "-headers", f"X-Plex-Token: {cfg.plex_token}\r\n",
                "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2",
            ]
            if start_sec > 0.5:
                ff_args += ["-ss", f"{start_sec:.2f}"]
            ff_args += ["-i", src_url, "-vn", "-f", "s16le", "-ar", "48000", "-ac", "2", "pipe:1"]
            dec = await asyncio.create_subprocess_exec(
                *ff_args,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
            hub.active_decoder = dec
            interrupted = False
            try:
                assert dec.stdout is not None
                while hub.stream_subs:
                    pcm = await dec.stdout.read(19200)  # 100ms of 48kHz stereo s16le
                    if not pcm:
                        break
                    enc.stdin.write(pcm)
                    await enc.stdin.drain()
                    if hub.data["stream_gen"] != gen_before or not hub.data["playing"]:
                        interrupted = True
                        break
                if not hub.stream_subs:
                    interrupted = True
            finally:
                if dec.returncode is None:
                    try:
                        dec.kill()
                    except ProcessLookupError:
                        pass
                await dec.wait()
                if hub.active_decoder is dec:
                    hub.active_decoder = None

            if not interrupted and hub.stream_subs and hub.data["stream_gen"] == gen_before and hub.data["playing"]:
                await hub.advance_after_track_end()
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Opus Icecast producer error: %s", exc)
            await asyncio.sleep(0.5)


@app.get("/car/stream/live.ogg", dependencies=[Depends(auth.require_session)])
@app.get("/car/stream/live.mp3", dependencies=[Depends(auth.require_session)])
async def live_stream(request: Request) -> StreamingResponse:
    """Continuous Icecast-style Ogg/Opus stream so playback auto-advances even when the Tesla browser is minimized."""
    q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=12)

    async def gen():
        hub.stream_subs.add(q)
        hub.event().set()
        hub.event().clear()
        sent_header = False
        try:
            for cached in list(hub.stream_ring):
                if not sent_header and hub.ogg_header:
                    yield hub.ogg_header
                    sent_header = True
                yield cached
            while not await request.is_disconnected():
                try:
                    chunk = await asyncio.wait_for(q.get(), timeout=2.0)
                    if not sent_header and hub.ogg_header:
                        yield hub.ogg_header
                        sent_header = True
                    yield chunk
                except asyncio.TimeoutError:
                    continue
        finally:
            hub.stream_subs.discard(q)

    return StreamingResponse(
        gen(),
        media_type="audio/ogg",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate",
            "X-Accel-Buffering": "no",
            "icy-name": "PlexCast",
        },
    )


@app.get("/car/stream/{rating_key}", dependencies=[Depends(auth.require_session)])
async def proxy_stream(rating_key: str, request: Request) -> StreamingResponse:
    assert plex.http is not None
    metas = (await plex.get_json(f"/library/metadata/{rating_key}")).get("Metadata", [])
    if not metas:
        raise HTTPException(status_code=404, detail="Track not found")
    media = (metas[0].get("Media") or [{}])[0]
    part_key = ((media.get("Part") or [{}])[0]).get("key", "")
    container = str(media.get("container", "")).lower()

    if container in BROWSER_SAFE_CONTAINERS and part_key:
        url, params = f"{cfg.plex_url}{part_key}", None
    else:
        url = f"{cfg.plex_url}/music/:/transcode/universal/start.mp3"
        params = {"path": f"/library/metadata/{rating_key}", "mediaIndex": "0", "partIndex": "0", "protocol": "http", "audioCodec": "mp3", "maxAudioBitrate": "320"}

    hdrs = {"X-Plex-Token": cfg.plex_token}
    if "range" in request.headers:
        hdrs["Range"] = request.headers["range"]
    up = await plex.http.send(plex.http.build_request("GET", url, headers=hdrs, params=params), stream=True)
    fwd = {h: up.headers[h] for h in ("content-length", "content-range", "accept-ranges") if h in up.headers}

    async def chunks():
        try:
            async for chunk in up.aiter_bytes(chunk_size=65536):
                yield chunk
        finally:
            await up.aclose()

    return StreamingResponse(chunks(), status_code=up.status_code, media_type=up.headers.get("content-type", "audio/mpeg"), headers=fwd)


# --- WebSocket Hub ---

@app.websocket("/car/ws")
async def websocket_endpoint(websocket: WebSocket, token: str = "", role: str = "") -> None:
    if not auth.has_valid_session(websocket.cookies, websocket.headers, "", token):
        await websocket.close(code=4401)
        return
    await websocket.accept()
    hub.ws_clients.add(websocket)
    is_player = role == "player"
    if is_player:
        hub.ws_players.add(websocket)
        await hub.broadcast()
    try:
        hub.data["player_connected"] = len(hub.ws_players) > 0
        await websocket.send_text(json.dumps({"type": "state", "state": hub.data}))
        while True:
            try:
                msg = json.loads(await websocket.receive_text())
            except json.JSONDecodeError:
                continue
            mtype = msg.get("type")
            if mtype == "play":
                tracks = await plex.expand_tracks(str(msg.get("ratingKey", "")), str(msg.get("kind", "track")))
                if tracks:
                    await hub.set_queue(tracks)
            elif mtype == "history_sync" and isinstance(msg.get("history"), list):
                hub.data["history"] = msg["history"][-100:]
                await hub.broadcast()
            elif mtype == "now_playing" and isinstance(msg.get("track"), dict) and msg["track"].get("ratingKey"):
                trk = msg["track"]
                hub.data["override_track"] = trk
                hub.data["playing"] = bool(msg.get("playing", True))
                hub._reset_clock(0, playing=hub.data["playing"])
                hub.data["status_text"] = ("Playing " if hub.data["playing"] else "Paused ") + str(trk.get("title", "Track"))
                hub.bump_stream()
                await hub.broadcast()
            elif mtype == "auto_radio":
                tracks = await plex.build_seed_radio(msg.get("seeds") or [], count=25)
                if tracks:
                    await hub.set_queue(tracks, 0, "Auto Radio · Based on recent tracks")
            elif mtype == "control":
                await hub.apply_control(
                    str(msg.get("action", "")),
                    int(msg.get("index", 0) or 0),
                    int(msg.get("position_ms", 0) or 0),
                )
    except WebSocketDisconnect:
        pass
    finally:
        hub.ws_clients.discard(websocket)
        if is_player:
            hub.ws_players.discard(websocket)
            await hub.broadcast()
