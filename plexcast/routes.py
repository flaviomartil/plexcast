"""FastAPI application factory, HTTP endpoints, media proxies, and WebSocket hub."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import random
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
from plexcast.config import BROWSER_SAFE_CONTAINERS, FAVICON_SIZES, STATIC_DIR, Settings, logger
from plexcast.providers.plex import PlexClient
from plexcast.streamer import HubState


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    auth = AuthManager(cfg)
    plex = PlexClient(cfg)
    hub = HubState(cfg=cfg, provider=plex)
    app = FastAPI(title="PlexCast")

    if STATIC_DIR.exists():
        app.mount("/car/static", StaticFiles(directory=str(STATIC_DIR)), name="car-static")

    @app.on_event("startup")
    async def _startup() -> None:
        await plex.start()
        hub.start()
        logger.info("Started PlexCast (Plex=%s section=%s, Opus=%s)", cfg.plex_url, cfg.plex_section, cfg.stream_bitrate)

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        await hub.stop()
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

    # --- Library Browse, Search, Radio & Playback ---

    @app.get("/car/state", dependencies=[Depends(auth.require_session)])
    async def get_state() -> JSONResponse:
        return JSONResponse(hub.data)

    @app.get("/car/api/home", dependencies=[Depends(auth.require_session)])
    async def api_home() -> JSONResponse:
        return JSONResponse({"shelves": await plex.home_shelves()})

    @app.get("/car/api/browse", dependencies=[Depends(auth.require_session)])
    async def api_browse(tab: str = "albums", start: int = 0, size: int = 60) -> JSONResponse:
        return JSONResponse(await plex.browse(tab=tab, start=start, size=size))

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

    return app
