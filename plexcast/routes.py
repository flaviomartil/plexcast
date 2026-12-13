"""FastAPI application factory, HTTP endpoints, media proxies, and WebSocket hub."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
import io
import json
import random
import re
import secrets
import time

import qrcode
import qrcode.image.svg
from fastapi import Depends, FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_registration_response,
)
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from plexcast.auth import AuthManager
from plexcast.config import FAVICON_SIZES, STATIC_DIR, Settings, logger
from plexcast.providers.plex import PlexClient
from plexcast.streamer import HubState


_STATIC_REF_RE = re.compile(r'((?:src|href)="/car/(?:static/|visualizers\.bundle\.js)[^"?]*)(")')


def compute_asset_version() -> str:
    """Compute a short content hash across static CSS/JS assets for automatic cache-busting."""
    h = hashlib.sha256()
    if STATIC_DIR.exists():
        for p in sorted(STATIC_DIR.rglob("*")):
            if p.is_file() and p.suffix in (".css", ".js"):
                h.update(p.relative_to(STATIC_DIR).as_posix().encode("utf-8"))
                h.update(p.read_bytes())
    return h.hexdigest()[:8]


def build_visualizer_bundle() -> str:
    """Concatenate engine.js + all visualizer plugins into a single zero-build JS bundle."""
    viz_dir = STATIC_DIR / "js" / "visualizers"
    parts: list[str] = []
    engine = viz_dir / "engine.js"
    if engine.exists():
        parts.append(engine.read_text(encoding="utf-8").strip())
    if viz_dir.exists():
        for p in sorted(viz_dir.glob("*.js")):
            if p.name == "engine.js":
                continue
            parts.append(f"/* --- {p.name} --- */\n" + p.read_text(encoding="utf-8").strip())
    return "\n;\n".join(parts) + "\n"


def render_static_html(filename: str) -> str:
    ver = compute_asset_version()
    html = (STATIC_DIR / filename).read_text(encoding="utf-8")
    icons_path = STATIC_DIR / "icons.svg"
    if "{{INLINE_ICONS}}" in html and icons_path.exists():
        html = html.replace("{{INLINE_ICONS}}", icons_path.read_text(encoding="utf-8"))
    return _STATIC_REF_RE.sub(rf"\1?v={ver}\2", html)


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    auth = AuthManager(cfg)
    provider = PlexClient(cfg)
    hub = HubState(cfg=cfg, provider=provider)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await provider.start()
        hub.start()
        logger.info("Started PlexCast (Plex=%s section=%s, Opus=%s)", cfg.plex_url, cfg.plex_section, cfg.stream_bitrate)
        try:
            yield
        finally:
            await hub.stop()
            await provider.stop()

    app = FastAPI(title="PlexCast", lifespan=lifespan)

    @app.get("/car/visualizers.bundle.js")
    async def visualizers_bundle() -> Response:
        return Response(
            content=build_visualizer_bundle(),
            media_type="application/javascript",
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    if STATIC_DIR.exists():
        app.mount("/car/static", StaticFiles(directory=str(STATIC_DIR)), name="car-static")

    # --- Pages & Static Assets ---

    @app.get("/car/player")
    async def player_page(token: str = "") -> HTMLResponse:
        resp = HTMLResponse(render_static_html("player.html"), headers={"Cache-Control": "no-cache"})
        if token and token == cfg.player_token:
            resp.set_cookie("car_token", token, httponly=True, samesite="lax", max_age=86400 * 30)
        return resp

    @app.get("/car/remote")
    async def remote_page(request: Request, token: str = "") -> HTMLResponse:
        auth.require_session(request, token)
        resp = HTMLResponse(render_static_html("remote.html"), headers={"Cache-Control": "no-cache"})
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
        used_pk = auth.verify_assertion(body.get("assertion", ""), body.get("challenge_id", ""))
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
        cid = auth.store_webauthn_challenge("reg", opts.challenge)
        data = json.loads(options_to_json(opts))
        data["challenge_id"] = cid
        return JSONResponse(data)

    @app.post("/car/api/passkey/register/verify", dependencies=[Depends(auth.require_lan)])
    async def passkey_register_verify(request: Request) -> JSONResponse:
        body = await request.json()
        cid = body.pop("challenge_id", "") if isinstance(body, dict) else ""
        challenge = auth.pop_webauthn_challenge("reg", cid)
        if not challenge:
            raise HTTPException(status_code=400, detail="Missing registration challenge")
        ver = verify_registration_response(
            credential=body,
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
        cid = auth.store_webauthn_challenge("auth", opts.challenge)
        data = json.loads(options_to_json(opts))
        data["required"] = True
        data["challenge_id"] = cid
        return JSONResponse(data)

    # --- Library Browse, Search, Radio & Playback ---

    @app.get("/car/state", dependencies=[Depends(auth.require_session)])
    async def get_state() -> JSONResponse:
        return JSONResponse(hub.data)

    @app.get("/car/api/home", dependencies=[Depends(auth.require_session)])
    async def api_home() -> JSONResponse:
        return JSONResponse({"shelves": await provider.home_shelves()})

    @app.get("/car/api/browse", dependencies=[Depends(auth.require_session)])
    async def api_browse(tab: str = "albums", start: int = 0, size: int = 60) -> JSONResponse:
        return JSONResponse(await provider.browse(tab=tab, start=start, size=size))

    @app.get("/car/api/search", dependencies=[Depends(auth.require_session)])
    async def api_search(q: str = "") -> JSONResponse:
        q = q.strip()
        if not q:
            return JSONResponse({"artists": [], "albums": [], "playlists": [], "tracks": [], "items": []})
        return JSONResponse(await provider.search(q))

    @app.get("/car/api/detail", dependencies=[Depends(auth.require_session)])
    async def api_detail(track_id: str = "", kind: str = "album") -> JSONResponse:
        if not track_id:
            raise HTTPException(status_code=400, detail="Missing track_id")
        tracks = await provider.expand_tracks(track_id, kind)
        return JSONResponse({"tracks": tracks, "count": len(tracks)})

    @app.get("/car/api/track-insights/{track_id}", dependencies=[Depends(auth.require_session)])
    async def api_track_insights(track_id: str) -> JSONResponse:
        return JSONResponse(await provider.track_insights(track_id))

    @app.post("/car/api/radio/from-seeds", dependencies=[Depends(auth.require_session)])
    async def api_radio_from_seeds(request: Request) -> JSONResponse:
        tracks = await provider.build_seed_radio((await request.json()).get("seeds") or [], count=25)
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
            tid = str(body.get("track_id") or "")
            if not tid:
                raise HTTPException(status_code=400, detail="Missing track_id")
            tracks = await provider.expand_tracks(tid, str(body.get("kind", "track")))
        if not tracks:
            raise HTTPException(status_code=404, detail="No tracks found")
        shuffle = bool(body.get("shuffle", False))
        if shuffle:
            random.shuffle(tracks)
        start_idx = 0 if shuffle else int(body.get("start_index", 0) or 0)
        if start_idx > 0 and start_idx < len(tracks):
            tracks = tracks[start_idx:]
        title = str(body.get("title", ""))
        mode = str(body.get("mode", "queue")).lower()
        if mode == "play_now":
            await hub.play_now_tracks(tracks, f"Playing {title}" if title else "")
        elif mode == "replace":
            await hub.set_queue(tracks, 0, f"Playing {title}" if title else "")
        else:
            await hub.enqueue_tracks(tracks, f"Queued {title}" if title else "")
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

    @app.post("/car/api/queue/remove", dependencies=[Depends(auth.require_session)])
    async def api_queue_remove(request: Request) -> JSONResponse:
        body = await request.json()
        if "expected_rev" not in body or "index" not in body:
            raise HTTPException(status_code=400, detail="Missing expected_rev or index")
        ok, reason = await hub.propose_remove_queue_item(
            int(body["expected_rev"]),
            int(body["index"]),
            str(body.get("track_id", "")),
        )
        return JSONResponse(
            {"ok": ok, "detail": reason, "state": hub.data},
            status_code=200 if ok else 409,
        )

    @app.post("/car/api/queue/clear", dependencies=[Depends(auth.require_session)])
    async def api_queue_clear(request: Request) -> JSONResponse:
        body = await request.json()
        if "expected_rev" not in body:
            raise HTTPException(status_code=400, detail="Missing expected_rev")
        ok, reason = await hub.propose_clear_queue(int(body["expected_rev"]))
        return JSONResponse(
            {"ok": ok, "detail": reason, "state": hub.data},
            status_code=200 if ok else 409,
        )

    # --- Media Proxies (Artwork & Audio Stream) ---

    @app.get("/car/art", dependencies=[Depends(auth.require_session)])
    async def proxy_art(path: str = Query(...)) -> Response:
        content, media_type = await provider.fetch_art(path)
        return Response(content=content, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/car/stream/live.ogg", dependencies=[Depends(auth.require_session)])
    @app.get("/car/stream/live.mp3", dependencies=[Depends(auth.require_session)])
    async def live_stream(request: Request) -> StreamingResponse:
        """Continuous live Ogg/Opus radio stream so playback auto-advances even when the Tesla browser is minimized."""
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=48)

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
                        if not chunk:
                            break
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

    @app.get("/car/stream/{track_id}", dependencies=[Depends(auth.require_session)])
    async def proxy_stream(track_id: str, request: Request) -> StreamingResponse:
        status, media_type, fwd, chunks = await provider.open_direct_stream(track_id, request.headers.get("range"))
        return StreamingResponse(chunks, status_code=status, media_type=media_type, headers=fwd)

    # --- WebSocket Hub ---

    @app.websocket("/car/ws")
    async def websocket_endpoint(websocket: WebSocket, token: str = "", role: str = "") -> None:
        client_host = websocket.client.host if websocket.client else ""
        if not auth.has_valid_session(websocket.cookies, websocket.headers, client_host, token):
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
                    tracks = await provider.expand_tracks(str(msg.get("track_id", "")), str(msg.get("kind", "track")))
                    if tracks:
                        if msg.get("mode") == "play_now":
                            await hub.play_now_tracks(tracks)
                        else:
                            await hub.enqueue_tracks(tracks)
                elif mtype == "history_sync" and isinstance(msg.get("history"), list):
                    await hub.sync_history(msg["history"])
                elif mtype == "now_playing" and isinstance(msg.get("track"), dict):
                    tid = str(msg["track"].get("track_id") or msg["track"].get("ratingKey") or "").strip()
                    if tid.isdigit():
                        resolved = await provider.expand_tracks(tid, "track")
                        if resolved:
                            await hub.set_override_track(resolved[0], playing=bool(msg.get("playing", True)))
                elif mtype == "auto_radio":
                    tracks = await provider.build_seed_radio(msg.get("seeds") or [], count=25)
                    if tracks:
                        await hub.set_queue(tracks, 0, "Auto Radio · Based on recent tracks")
                elif mtype == "control":
                    await hub.apply_control(
                        str(msg.get("action", "")),
                        int(msg.get("index", 0) or 0),
                        int(msg.get("position_ms", 0) or 0),
                    )
                elif mtype == "player_error":
                    logger.warning(
                        "Player audio event: event=%s code=%s msg=%s gen=%s",
                        str(msg.get("event", ""))[:32],
                        msg.get("code"),
                        str(msg.get("message", ""))[:160],
                        msg.get("gen"),
                    )
        except WebSocketDisconnect:
            pass
        finally:
            hub.ws_clients.discard(websocket)
            if is_player:
                hub.ws_players.discard(websocket)
                await hub.broadcast()

    return app
