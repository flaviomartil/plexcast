"""Unit tests for PlexCast security, provider validation, playback state machine, and Ogg framing."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from types import SimpleNamespace
import unittest
from typing import Any

from fastapi import HTTPException

from plexcast.auth import AuthManager
from plexcast.config import STATIC_DIR, Settings
from plexcast.providers.plex import PlexClient
from plexcast.routes import build_visualizer_bundle, compute_asset_version, render_static_html
from plexcast.streamer import HubState


class _StubProvider:
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def home_shelves(self) -> list[dict[str, Any]]: return []
    async def browse(self, tab: str, start: int = 0, size: int = 60) -> dict[str, Any]: return {}
    async def search(self, query: str) -> dict[str, list[dict[str, Any]]]: return {}
    async def expand_tracks(self, track_id: str, kind: str) -> list[dict[str, Any]]: return []
    async def track_insights(self, track_id: str) -> dict[str, Any]: return {}
    async def build_seed_radio(self, seed_ids: list[str], count: int = 25) -> list[dict[str, Any]]:
        return [{"track_id": "900", "title": "Radio Track", "artist": "Auto", "duration_ms": 180000}]
    async def resolve_stream_source(self, trk: dict[str, Any]) -> tuple[str, dict[str, str]]: return ("", {})
    async def scrobble(self, track_id: str) -> None: ...
    async def fetch_art(self, path: str) -> tuple[bytes, str]: return (b"", "image/jpeg")
    async def open_direct_stream(self, track_id: str, range_header: str | None = None): raise NotImplementedError


class _FakeStdout:
    """Minimal async stream reader for testing _read_ogg_pages framing."""

    def __init__(self, chunks: list[bytes]) -> None:
        self._chunks = list(chunks)

    async def read(self, _n: int) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""


class AuthSecurityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = Settings(
            lan_prefixes=("127.", "192.168.", "10."),
            trusted_proxies=("127.0.0.1", "::1"),
            pair_ttl_s=60.0,
        )
        self.auth = AuthManager(self.cfg)

    def test_empty_ip_is_never_treated_as_lan(self) -> None:
        self.assertFalse(self.auth.is_lan_ip(""))
        self.assertFalse(self.auth.has_valid_session({}, {}, client_host=""))

    def test_xff_ignored_from_untrusted_peer(self) -> None:
        ip = self.auth.client_ip({"x-forwarded-for": "127.0.0.1"}, client_host="203.0.113.9")
        self.assertEqual(ip, "203.0.113.9")
        self.assertFalse(self.auth.is_lan_ip(ip))

    def test_xff_rightmost_non_proxy_hop_prevents_spoof(self) -> None:
        ip = self.auth.client_ip({"x-forwarded-for": "127.0.0.1, 203.0.113.9"}, client_host="127.0.0.1")
        self.assertEqual(ip, "203.0.113.9")
        self.assertFalse(self.auth.is_lan_ip(ip))

    def test_xff_from_trusted_proxy_allows_real_lan_client(self) -> None:
        ip = self.auth.client_ip({"x-forwarded-for": "192.168.4.55"}, client_host="127.0.0.1")
        self.assertEqual(ip, "192.168.4.55")
        self.assertTrue(self.auth.is_lan_ip(ip))

    def test_session_cookie_validity_and_expiry(self) -> None:
        self.auth.active_sessions["good"] = time.time() + 60
        self.auth.active_sessions["old"] = time.time() - 5
        self.assertTrue(self.auth.has_valid_session({"car_session": "good"}, {}, client_host="203.0.113.9"))
        self.assertFalse(self.auth.has_valid_session({"car_session": "old"}, {}, client_host="203.0.113.9"))
        self.assertNotIn("old", self.auth.active_sessions)

    def test_qr_pair_creation_and_token_parsing(self) -> None:
        pid, ttl = self.auth.new_pair()
        self.assertEqual(ttl, 60)
        self.assertIn(pid, self.auth.pair_challenges)
        code = self.auth.pair_challenges[pid]["code"]

        self.assertEqual(
            AuthManager.parse_pair_token(f"https://music.example.com/car/remote?pair={pid}:{code}"),
            (pid, code),
        )
        self.assertEqual(AuthManager.parse_pair_token(f"CARDJ:{pid}:{code}"), (pid, code))
        self.assertEqual(AuthManager.parse_pair_token(f"{pid}:{code}"), (pid, code))
        with self.assertRaises(HTTPException):
            AuthManager.parse_pair_token("malformed-no-colon")

    def test_webauthn_challenge_multi_slot_and_expiry(self) -> None:
        c1 = self.auth.store_webauthn_challenge("auth", b"chal-1", ttl_s=60.0)
        c2 = self.auth.store_webauthn_challenge("auth", b"chal-2", ttl_s=60.0)
        self.assertEqual(self.auth.pop_webauthn_challenge("auth", c1), b"chal-1")
        self.assertIsNone(self.auth.pop_webauthn_challenge("auth", c1))
        self.assertEqual(self.auth.pop_webauthn_challenge("auth", c2), b"chal-2")

        expired = self.auth.store_webauthn_challenge("reg", b"old", ttl_s=-1.0)
        self.assertIsNone(self.auth.pop_webauthn_challenge("reg", expired))

    def test_corrupt_passkeys_file_returns_empty_list(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "passkeys.json"
            p.write_text("{not valid json", encoding="utf-8")
            auth = AuthManager(Settings(passkeys_file=p))
            self.assertEqual(auth.load_passkeys(), [])


class PlexProviderTests(unittest.TestCase):
    def test_art_path_validation_blocks_traversal_and_query_injection(self) -> None:
        self.assertEqual(PlexClient.validate_art_path("/library/metadata/123/thumb/456"), "/library/metadata/123/thumb/456")
        for bad in (
            "",
            "/status/sessions",
            "/library/../status/sessions",
            "/library/metadata/123?X-Plex-Token=leak",
            "/library/metadata/123#frag",
            "/library/metadata/123\r\nX-Inject: 1",
        ):
            with self.assertRaises(HTTPException):
                PlexClient.validate_art_path(bad)

    def test_require_http_raises_runtime_error_when_not_started(self) -> None:
        client = PlexClient(Settings())
        with self.assertRaises(RuntimeError):
            client._require_http()

    def test_track_item_formatting(self) -> None:
        client = PlexClient(Settings())
        item = client.track_item(
            {
                "ratingKey": 123,
                "title": "Song",
                "grandparentTitle": "Artist",
                "parentTitle": "Album",
                "duration": 210000,
                "thumb": "/library/metadata/123/thumb/1",
                "Media": [{"container": "flac", "Part": [{"key": "/library/parts/1/file.flac"}]}],
            }
        )
        self.assertEqual(item["track_id"], "123")
        self.assertNotIn("ratingKey", item)
        self.assertEqual(item["subtitle"], "Artist · Album")
        self.assertEqual(item["container"], "flac")
        self.assertEqual(item["stream_url"], "/car/stream/123")

    def test_static_html_injects_asset_hash_and_uses_defer(self) -> None:
        ver = compute_asset_version()
        self.assertEqual(len(ver), 8)
        html = render_static_html("player.html")
        self.assertIn('<symbol id="ic-play"', html)
        self.assertNotIn("{{INLINE_ICONS}}", html)
        self.assertIn(f'href="/car/static/css/player.css?v={ver}"', html)
        self.assertIn(f'<script defer src="/car/static/js/dom.js?v={ver}"></script>', html)
        self.assertIn(f'<script defer src="/car/static/js/player.js?v={ver}"></script>', html)
        self.assertIn(f'<script defer src="/car/visualizers.bundle.js?v={ver}"></script>', html)

    def test_visualizer_plugins_are_encapsulated_and_concat_safe(self) -> None:
        viz_dir = STATIC_DIR / "js" / "visualizers"
        plugins = sorted(p for p in viz_dir.glob("*.js") if p.name != "engine.js")
        self.assertGreaterEqual(len(plugins), 11)

        # 1. Static IIFE encapsulation check on every plugin file
        strip_comments = re.compile(r"^\s*(?:/\*.*?\*/\s*|//[^\n]*\n\s*)*", re.S)
        for p in plugins:
            src = p.read_text(encoding="utf-8")
            body = strip_comments.sub("", src).strip()
            self.assertTrue(
                body.startswith("(() => {") or body.startswith("(function"),
                f"{p.name} must be wrapped in an IIFE so concat cannot leak declarations",
            )
            self.assertTrue(
                body.endswith("})();"),
                f"{p.name} must terminate its IIFE with '}})();' for safe concatenation",
            )
            self.assertEqual(
                len(re.findall(r"\bregisterVisualizer\s*\(", src)),
                1,
                f"{p.name} must call registerVisualizer() exactly once",
            )

        # 2. Bundle contains engine + every plugin in deterministic order
        bundle = build_visualizer_bundle()
        self.assertIn("function registerVisualizer", bundle)
        for p in plugins:
            self.assertIn(f"/* --- {p.name} --- */", bundle)

        # 3. Runtime VM isolation & concat collision test (when Node.js is available)
        if shutil.which("node"):
            probe = r"""
const fs = require('fs');
const vm = require('vm');
const vizDir = process.argv[1];
const files = fs.readdirSync(vizDir).filter(f => f.endsWith('.js') && f !== 'engine.js').sort();

// Concat all plugins in forward + reverse order to catch any top-level const/let/function collisions
const concat = files.concat([...files].reverse())
  .map(f => fs.readFileSync(vizDir + '/' + f, 'utf8'))
  .join('\n;\n');

const registered = [];
const store = Object.create(null);
const sandbox = {
  registerVisualizer: (id, plugin) => {
    if (typeof id !== 'string' || !plugin || typeof plugin.draw !== 'function') {
      throw new Error('Invalid plugin registration: ' + id);
    }
    registered.push(id);
  },
  localStorage: { getItem: k => store[k] ?? null, setItem: (k, v) => { store[k] = String(v); } },
  Float32Array, Uint8Array, Uint16Array, Math, Object, Array, Number, String,
};
const baseline = new Set(Object.keys(sandbox));
vm.runInNewContext(concat, sandbox, { filename: 'visualizers.concat.js' });

const leaked = Object.keys(sandbox).filter(k => !baseline.has(k));
if (leaked.length) throw new Error('Visualizer plugins leaked globals: ' + leaked.join(', '));
const unique = new Set(registered);
if (unique.size !== files.length) {
  throw new Error(`Expected ${files.length} unique visualizers, got ${unique.size}`);
}
"""
            res = subprocess.run(["node", "-e", probe, str(viz_dir)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, f"Node encapsulation check failed:\n{res.stderr}")


class HubStateTests(unittest.IsolatedAsyncioTestCase):
    async def test_queue_next_prev_and_auto_radio(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        t1 = {"track_id": "1", "title": "One", "artist": "A", "duration_ms": 100000}
        t2 = {"track_id": "2", "title": "Two", "artist": "B", "duration_ms": 100000}

        await hub.set_queue([t1, t2], bump=False)
        self.assertEqual(hub.current_track()["track_id"], "1")
        self.assertEqual(len(hub.data["queue"]), 1)

        await hub.apply_control("next")
        self.assertEqual(hub.current_track()["track_id"], "2")
        self.assertEqual([h["track_id"] for h in hub.data["history"]], ["1"])

        await hub.apply_control("prev")
        self.assertEqual(hub.current_track()["track_id"], "1")
        self.assertEqual(hub.data["queue"][0]["track_id"], "2")

        await hub.apply_control("next")
        await hub.apply_control("next")
        self.assertEqual(hub.current_track()["track_id"], "900")

    async def test_queue_pick_drops_skipped_items_and_seek_clamps(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        tracks = [{"track_id": str(i), "title": f"T{i}", "duration_ms": 60000} for i in range(1, 5)]
        await hub.set_queue(tracks, bump=False)

        await hub.apply_control("queue_pick", index=1)  # picks T3, drops T2
        self.assertEqual(hub.current_track()["track_id"], "3")
        self.assertEqual([t["track_id"] for t in hub.data["queue"]], ["4"])

        await hub.apply_control("seek", position_ms=999999)
        self.assertEqual(hub.data["track_offset_ms"], 60000)
        await hub.apply_control("seek", position_ms=-500)
        self.assertEqual(hub.data["track_offset_ms"], 0)

    async def test_override_track_preserves_queue_and_resumes_after_end(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        t1 = {"track_id": "1", "title": "Main", "duration_ms": 100000}
        t2 = {"track_id": "2", "title": "NextUp", "duration_ms": 100000}
        hist_pick = {"track_id": "77", "title": "OldFav", "duration_ms": 100000}

        await hub.set_queue([t1, t2], bump=False)
        await hub.set_override_track(hist_pick, playing=True)
        self.assertEqual(hub.current_track()["track_id"], "77")

        await hub.advance_after_track_end()
        self.assertIsNone(hub.data["override_track"])
        self.assertEqual(hub.current_track()["track_id"], "1")
        self.assertEqual([t["track_id"] for t in hub.data["queue"]], ["2"])

    async def test_history_sync_sanitizes_part_key(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        await hub.sync_history([
            {"track_id": "42", "title": "Safe", "part_key": "/:/prefs", "stream_url": "evil"},
            {"ratingKey": "43", "title": "Legacy"},
            {"track_id": "../bad", "title": "Dropped"},
        ])
        self.assertEqual(len(hub.data["history"]), 2)
        self.assertEqual(hub.data["history"][0]["track_id"], "42")
        self.assertEqual(hub.data["history"][1]["track_id"], "43")
        self.assertNotIn("part_key", hub.data["history"][0])

    async def test_bump_stream_sends_eof_sentinel_to_stale_subs(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=4)
        q.put_nowait(b"old-audio")
        hub.stream_subs.add(q)
        hub.bump_stream()
        self.assertEqual(len(hub.stream_subs), 0)
        self.assertEqual(q.get_nowait(), b"")

    async def test_read_ogg_pages_splits_headers_and_audio_pages(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=8)
        hub.stream_subs.add(q)

        p1 = b"OggS_OpusHead_1"
        p2 = b"OggS_OpusTags_2"
        p3 = b"OggS_AudioPage_3"
        p4 = b"OggS_AudioPage_4"
        # Feed split across arbitrary read boundaries + trailing marker to flush p4
        fake_enc = SimpleNamespace(stdout=_FakeStdout([b"junk" + p1 + p2[:6], p2[6:] + p3 + p4 + b"OggS"]))
        hub.encoder_proc = fake_enc  # type: ignore[assignment]

        await hub._read_ogg_pages(fake_enc)  # type: ignore[arg-type]

        self.assertEqual(hub.ogg_header, p1 + p2)
        self.assertEqual(q.get_nowait(), p3)
        self.assertEqual(q.get_nowait(), p4)
        self.assertTrue(q.empty())

    async def test_read_ogg_pages_ignores_bytes_from_superseded_encoder(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=8)
        hub.stream_subs.add(q)

        stale_enc = SimpleNamespace(stdout=_FakeStdout([b"OggS_H1OggS_H2OggS_A1OggS"]))
        hub.encoder_proc = SimpleNamespace(stdout=None)  # type: ignore[assignment]

        await hub._read_ogg_pages(stale_enc)  # type: ignore[arg-type]

        self.assertEqual(hub.ogg_header, b"")
        self.assertTrue(q.empty())

    async def test_enqueue_defaults_to_append_and_autoplays_only_when_idle(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        t1 = {"track_id": "1", "title": "First", "duration_ms": 100000}
        t2 = {"track_id": "2", "title": "Second", "duration_ms": 100000}
        t3 = {"track_id": "3", "title": "Third", "duration_ms": 100000}

        # Nothing playing -> auto-starts first track, queues rest
        await hub.enqueue_tracks([t1, t2])
        self.assertEqual(hub.current_track()["track_id"], "1")
        self.assertEqual([t["track_id"] for t in hub.data["queue"]], ["2"])
        gen_after_start = hub.data["stream_gen"]

        # Track already playing -> appends to queue without bumping stream
        await hub.enqueue_tracks([t3])
        self.assertEqual(hub.current_track()["track_id"], "1")
        self.assertEqual([t["track_id"] for t in hub.data["queue"]], ["2", "3"])
        self.assertEqual(hub.data["stream_gen"], gen_after_start)

    async def test_play_now_forces_next_and_preserves_existing_queue(self) -> None:
        hub = HubState(cfg=Settings(), provider=_StubProvider())
        t1 = {"track_id": "1", "title": "Current", "duration_ms": 100000}
        t2 = {"track_id": "2", "title": "Queued", "duration_ms": 100000}
        t9 = {"track_id": "9", "title": "Interrupt", "duration_ms": 100000}

        await hub.enqueue_tracks([t1, t2])
        gen_before = hub.data["stream_gen"]

        await hub.play_now_tracks([t9])
        self.assertEqual(hub.current_track()["track_id"], "9")
        self.assertEqual([h["track_id"] for h in hub.data["history"]], ["1"])
        self.assertEqual([t["track_id"] for t in hub.data["queue"]], ["2"])
        self.assertGreater(hub.data["stream_gen"], gen_before)


if __name__ == "__main__":
    unittest.main()
