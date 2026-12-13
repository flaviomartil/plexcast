"""Shared playback state, WebSocket hub, and Icecast-style continuous Ogg/Opus ffmpeg broadcaster."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import json
import time
from typing import Any

from fastapi import WebSocket

from plexcast.config import Settings, logger
from plexcast.providers.base import MusicProvider

PCM_SILENCE_CHUNK = b"\x00" * (48000 * 2 * 2 // 5)  # 200ms of 48kHz stereo s16le silence


@dataclass
class HubState:
    """Shared real-time playback state, WebSocket hub & continuous Ogg/Opus broadcaster."""

    cfg: Settings
    provider: MusicProvider
    ws_clients: set[WebSocket] = field(default_factory=set)
    ws_players: set[WebSocket] = field(default_factory=set)
    stream_subs: set[asyncio.Queue[bytes]] = field(default_factory=set)
    stream_ring: deque[bytes] = field(default_factory=lambda: deque(maxlen=4))
    ogg_header: bytes = b""
    active_decoder: asyncio.subprocess.Process | None = None
    encoder_proc: asyncio.subprocess.Process | None = None
    producer_task: asyncio.Task[Any] | None = None
    encoder_reader_task: asyncio.Task[Any] | None = None
    _stream_event: asyncio.Event | None = None
    _state_lock: asyncio.Lock | None = None
    _encoder_primed: bool = False
    _scrobbled_token: str = ""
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
            "queue_rev": 0,
            "track_offset_ms": 0,
            "track_started_at": 0.0,
            "status_text": "Ready",
            "updated_at": time.time(),
        }
    )

    def lock(self) -> asyncio.Lock:
        if self._state_lock is None:
            self._state_lock = asyncio.Lock()
        return self._state_lock

    def start(self) -> None:
        self.producer_task = asyncio.create_task(self._icecast_producer())

    async def stop(self) -> None:
        for task in (self.producer_task, self.encoder_reader_task):
            if task and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        for proc in (self.active_decoder, self.encoder_proc):
            if proc and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                try:
                    await proc.wait()
                except Exception as exc:
                    logger.debug("Subprocess wait error during shutdown: %s", exc)
        self.active_decoder = None
        self.encoder_proc = None

    def event(self) -> asyncio.Event:
        if self._stream_event is None:
            self._stream_event = asyncio.Event()
        return self._stream_event

    def bump_stream(self) -> None:
        self.data["stream_gen"] = int(self.data.get("stream_gen", 0)) + 1
        self.stream_ring.clear()
        self.ogg_header = b""
        # Close stale listeners with an EOF sentinel so the new track never plays into a dying connection
        stale = list(self.stream_subs)
        self.stream_subs.clear()
        for q in stale:
            while not q.empty():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    break
            try:
                q.put_nowait(b"")
            except asyncio.QueueFull:
                pass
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
        if not trk or not trk.get("track_id"):
            return
        hist = self.data["history"]
        if hist and hist[-1].get("track_id") == trk["track_id"]:
            return
        hist.append({k: trk.get(k, "") for k in ("track_id", "kind", "title", "artist", "album", "subtitle", "duration_ms", "thumb", "stream_url", "part_key")})
        if len(hist) > 100:
            self.data["history"] = hist[-100:]

    def _maybe_scrobble(self, trk: dict[str, Any] | None, token: str) -> None:
        """Fire-and-forget scrobble once per track play instance."""
        if not trk or not trk.get("track_id") or not token or self._scrobbled_token == token:
            return
        self._scrobbled_token = token
        asyncio.create_task(self.provider.scrobble(str(trk["track_id"])))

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

    async def broadcast_heartbeat(self, position_ms: int) -> None:
        """Emit a lightweight playback-time heartbeat so player & remote timelines stay sample-accurate."""
        if not self.ws_clients:
            return
        cur = self.current_track()
        dur = int((cur or {}).get("duration_ms", 0) or 0)
        pos = max(0, min(position_ms, dur)) if dur > 0 else max(0, position_ms)
        payload = json.dumps(
            {
                "type": "heartbeat",
                "track_id": (cur or {}).get("track_id", ""),
                "position_ms": pos,
                "duration_ms": dur,
                "playing": bool(self.data.get("playing")),
                "server_now": time.time(),
            }
        )
        dead: list[WebSocket] = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_text(payload)
            except Exception as exc:
                logger.debug("Dropping dead WebSocket client: %s", exc)
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)
            self.ws_players.discard(ws)

    async def broadcast(self) -> None:
        self.data["player_connected"] = len(self.ws_players) > 0
        self.data["server_now"] = time.time()
        self.data["updated_at"] = self.data["server_now"]
        payload = json.dumps({"type": "state", "state": self.data})
        dead: list[WebSocket] = []
        for ws in list(self.ws_clients):
            try:
                await ws.send_text(payload)
            except Exception as exc:
                logger.debug("Dropping dead WebSocket client: %s", exc)
                dead.append(ws)
        for ws in dead:
            self.ws_clients.discard(ws)
            self.ws_players.discard(ws)

    def _bump_queue_rev(self) -> int:
        self.data["queue_rev"] = int(self.data.get("queue_rev", 0)) + 1
        return self.data["queue_rev"]

    async def propose_remove_queue_item(self, expected_rev: int, index: int, track_id: str = "") -> tuple[bool, str]:
        """Optimistic concurrency proposal: delete a single queued item only if rev and identity match."""
        async with self.lock():
            cur_rev = int(self.data.get("queue_rev", 0))
            if expected_rev != cur_rev:
                return (False, "Queue changed — refreshed")
            q = self.data["queue"]
            if index < 0 or index >= len(q):
                return (False, "Track no longer in queue")
            if track_id and str(q[index].get("track_id", "")) != str(track_id):
                return (False, "Queue order changed — refreshed")
            q.pop(index)
            self._bump_queue_rev()
            await self.broadcast()
            return (True, "")

    async def propose_clear_queue(self, expected_rev: int) -> tuple[bool, str]:
        """Optimistic concurrency proposal: clear upcoming queue only if caller observed latest rev."""
        async with self.lock():
            cur_rev = int(self.data.get("queue_rev", 0))
            if expected_rev != cur_rev:
                return (False, "Queue changed — refreshed")
            if self.data["queue"]:
                self.data["queue"] = []
                self._bump_queue_rev()
                await self.broadcast()
            return (True, "")

    async def enqueue_tracks(self, tracks: list[dict[str, Any]], status: str = "") -> None:
        """Append tracks to the backend-mastered queue; auto-start if nothing is currently playing."""
        if not tracks:
            return
        async with self.lock():
            if not self.current_track():
                await self._set_queue_locked(tracks, start_index=0, status=status, bump=True)
                return
            self.data["queue"].extend(tracks)
            self._bump_queue_rev()
            self.data["status_text"] = status or f"Queued {tracks[0].get('title', 'tracks')}"
            await self.broadcast()

    async def play_now_tracks(self, tracks: list[dict[str, Any]], status: str = "") -> None:
        """Force an immediate 'next'-style transition to play tracks now while preserving the existing queue."""
        if not tracks:
            return
        async with self.lock():
            prev = self.current_track()
            if prev and not self.data.get("override_track"):
                self.record_history(prev)
            self.data["override_track"] = None
            self.data["current_track"] = tracks[0]
            # Prepend any remaining tracks ahead of the existing queue so nothing in the queue is lost
            if len(tracks) > 1:
                self.data["queue"] = list(tracks[1:]) + self.data["queue"]
                self._bump_queue_rev()
            self.data["playing"] = True
            self.data["status_text"] = status or f"Playing {tracks[0].get('title', 'Track')}"
            self._reset_clock(0, playing=True)
            self.bump_stream()
            await self.broadcast()

    async def set_queue(self, tracks: list[dict[str, Any]], start_index: int = 0, status: str = "", bump: bool = True) -> None:
        async with self.lock():
            await self._set_queue_locked(tracks, start_index=start_index, status=status, bump=bump)

    async def _set_queue_locked(self, tracks: list[dict[str, Any]], start_index: int = 0, status: str = "", bump: bool = True) -> None:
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
        self._bump_queue_rev()
        self._reset_clock(0, playing=True)
        if bump:
            self.bump_stream()
        await self.broadcast()

    async def set_override_track(self, trk: dict[str, Any], playing: bool = True) -> None:
        async with self.lock():
            self.data["override_track"] = trk
            self.data["playing"] = playing
            self._reset_clock(0, playing=playing)
            self.data["status_text"] = ("Playing " if playing else "Paused ") + str(trk.get("title", "Track"))
            self.bump_stream()
            await self.broadcast()

    async def sync_history(self, items: list[dict[str, Any]]) -> None:
        safe_keys = ("kind", "title", "artist", "album", "subtitle", "duration_ms", "thumb")
        sanitized: list[dict[str, Any]] = []
        for item in items[-100:]:
            if not isinstance(item, dict):
                continue
            tid = str(item.get("track_id") or item.get("ratingKey") or "")
            if not tid.isdigit():
                continue
            sanitized.append({"track_id": tid, **{k: item.get(k, "") for k in safe_keys}})
        async with self.lock():
            self.data["history"] = sanitized
            await self.broadcast()

    async def _start_auto_radio_locked(self, bump: bool) -> bool:
        seeds = [t["track_id"] for t in self.data["history"][-10:] if t.get("track_id")]
        cur = self.current_track()
        if cur and cur.get("track_id") and (not seeds or seeds[-1] != cur["track_id"]):
            seeds = (seeds + [cur["track_id"]])[-10:]
        tracks = await self.provider.build_seed_radio(seeds, count=25)
        if tracks:
            await self._set_queue_locked(tracks, 0, "Auto Radio · Based on recent tracks", bump=bump)
            return True
        return False

    async def apply_control(self, action: str, index: int = 0, position_ms: int = 0) -> None:
        async with self.lock():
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
                            self._bump_queue_rev()
                        elif await self._start_auto_radio_locked(bump=True):
                            return
                    self.data["playing"] = True
                    self._reset_clock(0, playing=True)
                else:
                    self.record_history(self.data.get("current_track"))
                    if q:
                        self.data["current_track"] = q.pop(0)
                        self._bump_queue_rev()
                        self.data["playing"] = True
                        self._reset_clock(0, playing=True)
                    elif await self._start_auto_radio_locked(bump=True):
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
                        self._bump_queue_rev()
                    self.data["current_track"] = hist.pop()
                    self.data["playing"] = True
                    self._reset_clock(0, playing=True)
            elif action in ("queue_pick", "track_index") and q and 0 <= index < len(q):
                if not self.data.get("override_track"):
                    self.record_history(self.data.get("current_track"))
                self.data["override_track"] = None
                self.data["current_track"] = q[index]
                self.data["queue"] = q[index + 1 :]
                self._bump_queue_rev()
                self.data["playing"] = True
                self._reset_clock(0, playing=True)
            self.bump_stream()
            cur = self.current_track()
            if cur:
                self.data["status_text"] = ("Playing " if self.data["playing"] else "Paused ") + cur["title"]
            await self.broadcast()

    async def advance_after_track_end(self) -> None:
        """Called by the live Opus stream when the current track finishes naturally (even when browser is minimized)."""
        async with self.lock():
            q = self.data["queue"]
            if self.data.get("override_track"):
                self.data["override_track"] = None
                if not self.data.get("current_track"):
                    if q:
                        self.data["current_track"] = q.pop(0)
                        self._bump_queue_rev()
                    else:
                        if not await self._start_auto_radio_locked(bump=False):
                            self.data["playing"] = False
                            self._reset_clock(0, playing=False)
                            await self.broadcast()
                        return
            else:
                self.record_history(self.data.get("current_track"))
                if q:
                    self.data["current_track"] = q.pop(0)
                    self._bump_queue_rev()
                else:
                    if not await self._start_auto_radio_locked(bump=False):
                        self.data["playing"] = False
                        self._reset_clock(0, playing=False)
                        await self.broadcast()
                    return
            self._reset_clock(0, playing=True)
            cur = self.current_track()
            if cur:
                self.data["status_text"] = f"Playing {cur['title']}"
            await self.broadcast()

    async def _read_ogg_pages(self, enc: asyncio.subprocess.Process) -> None:
        """Split persistent Opus encoder stdout into Ogg pages; ignore any bytes if this encoder was superseded."""
        if enc.stdout is None:
            return
        buf = b""
        header_pages: list[bytes] = []
        while self.encoder_proc is enc:
            chunk = await enc.stdout.read(8192)
            if not chunk or self.encoder_proc is not enc:
                break
            buf += chunk
            while self.encoder_proc is enc:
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
                    if len(header_pages) == 2 and self.encoder_proc is enc:
                        self.ogg_header = b"".join(header_pages)
                elif self.encoder_proc is enc:
                    self.push_audio_chunk(page, cache=True)

    async def _ensure_opus_encoder(self) -> asyncio.subprocess.Process:
        if self.encoder_proc and self.encoder_proc.returncode is None:
            return self.encoder_proc
        self.ogg_header = b""
        self.stream_ring.clear()
        self._encoder_primed = False
        enc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-fflags", "+nobuffer", "-flags", "+low_delay",
            "-probesize", "32", "-analyzeduration", "0",
            "-f", "s16le", "-ar", "48000", "-ac", "2", "-i", "pipe:0",
            "-c:a", "libopus", "-b:a", self.cfg.stream_bitrate, "-vbr", "on", "-application", "audio",
            "-page_duration", "200000", "-flush_packets", "1", "-f", "ogg", "pipe:1",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        self.encoder_proc = enc
        self.encoder_reader_task = asyncio.create_task(self._read_ogg_pages(enc))
        return enc

    async def _icecast_producer(self) -> None:
        """Single background PCM -> persistent Ogg/Opus broadcaster shared by all /car/stream/live.ogg listeners."""
        while True:
            try:
                if not self.stream_subs:
                    if self.encoder_proc and self.encoder_proc.returncode is None:
                        try:
                            self.encoder_proc.kill()
                        except ProcessLookupError:
                            pass
                        await self.encoder_proc.wait()
                        self.encoder_proc = None
                    try:
                        await asyncio.wait_for(self.event().wait(), timeout=1.0)
                    except asyncio.TimeoutError:
                        pass
                    continue

                enc = await self._ensure_opus_encoder()
                if enc.stdin is None:
                    raise RuntimeError("Opus encoder stdin unavailable")
                trk = self.current_track()
                if not self.data["playing"] or not trk:
                    enc.stdin.write(PCM_SILENCE_CHUNK)
                    await enc.stdin.drain()
                    try:
                        await asyncio.wait_for(self.event().wait(), timeout=0.2)
                    except asyncio.TimeoutError:
                        pass
                    continue

                gen_before = hub_gen = self.data["stream_gen"]
                src_url, src_headers = await self.provider.resolve_stream_source(trk)
                if not src_url:
                    await self.advance_after_track_end()
                    continue

                # Use the explicit track_offset_ms (0 for fresh tracks, >0 only for seeks/resumes)
                # so reconnect/buffering latency never causes -ss to clip the start of a song.
                start_offset_ms = int(self.data.get("track_offset_ms", 0) or 0)
                start_sec = start_offset_ms / 1000.0
                hdr_str = "".join(f"{k}: {v}\r\n" for k, v in src_headers.items())
                # Decode without -re and pace in Python: this lets us burst an instant 1.8s
                # pre-roll into Chromium's <audio> buffer on fresh streams so playback begins
                # at exact 0:00 in ~100ms instead of sitting silent for 2-3 seconds.
                ff_args = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
                if hdr_str:
                    ff_args += ["-headers", hdr_str]
                ff_args += ["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2"]
                if start_sec > 0.5:
                    ff_args += ["-ss", f"{start_sec:.2f}"]
                ff_args += ["-i", src_url, "-vn", "-f", "s16le", "-ar", "48000", "-ac", "2", "pipe:1"]

                dec = await asyncio.create_subprocess_exec(
                    *ff_args,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                self.active_decoder = dec
                interrupted = False
                pcm_bytes = 0
                burst_ms = 0 if self._encoder_primed else 1800
                pace_t0 = 0.0
                last_hb = 0.0
                play_token = f"{gen_before}:{trk.get('track_id', '')}"
                dur_ms = int(trk.get("duration_ms", 0) or 0)
                scrobble_at_ms = min(90000, dur_ms // 2) if dur_ms > 0 else 60000
                try:
                    if dec.stdout is None:
                        raise RuntimeError("Audio decoder stdout unavailable")
                    while self.stream_subs:
                        pcm = await dec.stdout.read(19200)  # 100ms of 48kHz stereo s16le
                        if not pcm:
                            break
                        if pcm_bytes == 0:
                            pace_t0 = time.monotonic()
                            last_hb = pace_t0
                            self._reset_clock(start_offset_ms, playing=True)
                            await self.broadcast_heartbeat(start_offset_ms)
                        enc.stdin.write(pcm)
                        await enc.stdin.drain()
                        pcm_bytes += len(pcm)

                        audio_ms = (pcm_bytes * 1000) / 192000.0
                        if burst_ms and audio_ms >= burst_ms:
                            self._encoder_primed = True
                        target_s = max(0.0, (audio_ms - burst_ms) / 1000.0)
                        sleep_s = target_s - (time.monotonic() - pace_t0)
                        if sleep_s > 0.005:
                            await asyncio.sleep(sleep_s)

                        now_mono = time.monotonic()
                        if now_mono - last_hb >= 7.5:
                            last_hb = now_mono
                            heard_ms = start_offset_ms + max(0, int(audio_ms - burst_ms))
                            self._reset_clock(heard_ms, playing=True)
                            await self.broadcast_heartbeat(heard_ms)
                            if (audio_ms - burst_ms) >= scrobble_at_ms:
                                self._maybe_scrobble(trk, play_token)
                        if self.data["stream_gen"] != hub_gen or not self.data["playing"]:
                            interrupted = True
                            break
                    if not self.stream_subs:
                        interrupted = True
                finally:
                    if dec.returncode is None:
                        try:
                            dec.kill()
                        except ProcessLookupError:
                            pass
                    await dec.wait()
                    if self.active_decoder is dec:
                        self.active_decoder = None

                if not interrupted and self.stream_subs and self.data["stream_gen"] == gen_before and self.data["playing"]:
                    self._maybe_scrobble(trk, play_token)
                    await self.advance_after_track_end()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Opus Icecast producer error: %s", exc)
                await asyncio.sleep(0.5)
