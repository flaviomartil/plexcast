"""PlexCast — Tesla browser audio player + mobile remote with QR & Passkey 2FA."""

from __future__ import annotations

import asyncio
import base64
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

    async def search(self, query: str, limit: int = 24) -> list[dict[str, Any]]:
        sec = self.cfg.plex_section
        results: list[dict[str, Any]] = []
        for kind, ptype in (("album", 9), ("track", 10), ("artist", 8)):
            try:
                mc = await self.get_json(f"/library/sections/{sec}/search", {"type": ptype, "query": query})
                results.extend(self.card_item(m, kind) for m in mc.get("Metadata", [])[:8])
            except Exception:
                continue
        return results[:limit]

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
    """Shared real-time playback state & WebSocket hub."""

    ws_clients: set[WebSocket] = field(default_factory=set)
    ws_players: set[WebSocket] = field(default_factory=set)
    data: dict[str, Any] = field(
        default_factory=lambda: {
            "carousel": [],
            "queue": [],
            "history": [],
            "current_index": -1,
            "override_track": None,
            "playing": False,
            "player_connected": False,
            "status_text": "Ready",
            "updated_at": time.time(),
        }
    )

    def current_track(self) -> dict[str, Any] | None:
        q, idx = self.data["queue"], self.data["current_index"]
        return self.data.get("override_track") or (q[idx] if 0 <= idx < len(q) else None)

    async def broadcast(self) -> None:
        self.data["player_connected"] = len(self.ws_players) > 0
        self.data["updated_at"] = time.time()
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

    async def set_queue(self, tracks: list[dict[str, Any]], start_index: int = 0, status: str = "") -> None:
        idx = max(0, min(start_index, len(tracks) - 1))
        self.data.update(
            queue=tracks,
            carousel=tracks[:18],
            current_index=idx,
            override_track=None,
            playing=True,
            status_text=status or f"Playing {tracks[idx]['title']}",
        )
        await self.broadcast()

    async def apply_control(self, action: str, index: int = 0) -> None:
        q = self.data["queue"]
        if action == "play":
            self.data["playing"] = True
        elif action == "pause":
            self.data["playing"] = False
        elif action in ("next", "prev", "track_index") and q:
            self.data["override_track"] = None
            if action == "next":
                self.data["current_index"] = (self.data["current_index"] + 1) % len(q)
            elif action == "prev":
                self.data["current_index"] = (self.data["current_index"] - 1) % len(q)
            elif 0 <= index < len(q):
                self.data["current_index"] = index
            self.data["playing"] = True
        cur = self.current_track()
        if cur:
            self.data["status_text"] = ("Playing " if self.data["playing"] else "Paused ") + cur["title"]
        await self.broadcast()


auth = AuthManager(cfg)
plex = PlexClient(cfg)
hub = HubState()
app = FastAPI(title="PlexCast")


@app.on_event("startup")
async def _startup() -> None:
    await plex.start()
    logger.info("Started PlexCast (Plex=%s section=%s)", cfg.plex_url, cfg.plex_section)


@app.on_event("shutdown")
async def _shutdown() -> None:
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
    return JSONResponse({"items": await plex.search(q.strip()) if q.strip() else []})


@app.get("/car/api/detail", dependencies=[Depends(auth.require_session)])
async def api_detail(ratingKey: str = "", kind: str = "album") -> JSONResponse:
    if not ratingKey:
        raise HTTPException(status_code=400, detail="Missing ratingKey")
    tracks = await plex.expand_tracks(ratingKey, kind)
    return JSONResponse({"tracks": tracks, "count": len(tracks)})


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
    await hub.apply_control(str(body.get("action", "")), int(body.get("index", 0) or 0))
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
                hub.data["status_text"] = ("Playing " if hub.data["playing"] else "Paused ") + str(trk.get("title", "Track"))
                await hub.broadcast()
            elif mtype == "auto_radio":
                tracks = await plex.build_seed_radio(msg.get("seeds") or [], count=25)
                if tracks:
                    await hub.set_queue(tracks, 0, "Auto Radio · Based on recent tracks")
            elif mtype == "control":
                await hub.apply_control(str(msg.get("action", "")), int(msg.get("index", 0) or 0))
    except WebSocketDisconnect:
        pass
    finally:
        hub.ws_clients.discard(websocket)
        if is_player:
            hub.ws_players.discard(websocket)
            await hub.broadcast()
