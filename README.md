# PlexCast

Self-hosted **Plex music player for in-car browsers (Tesla MCU2+)** + **mobile remote** with Face ID QR pairing, continuous Ogg/Opus streaming, and 11 Atom-friendly visualizers.

**Project Site:** https://sajacy.github.io/plexcast/

---

## Features

- **Continuous Icecast-style Ogg/Opus stream (`/car/stream/live.ogg`)** — single server-side `ffmpeg` pipeline; keeps playing & auto-advancing even when the Tesla browser is minimized
- **Native car integration** — `navigator.mediaSession.metadata` for steering-wheel controls & Tesla media display
- **Playing Now + Insightful Nuggets** — centered artwork, source bitrate pill, album bio, and VH1-style trivia bubbles via pluggable LLM providers (`gemini`, `openrouter`, `claude`, `ollama`, or fallback chains; 5% pun chance)
- **Queue-First Playback, 100-track History & Auto-Radio** — remote taps append to the backend-mastered queue (auto-starting only when idle), with a muted Play Now override per song and History always overriding immediately; automatic 25-track radio seeded from your last 10 songs
- **11-mode Canvas 2D Visualizer Drawer** — 30 FPS, precomputed LUTs tuned for Intel Atom (`WINAMP` with 4 tap-to-swap styles, `SCOPE`, `VU`, `MIRROR`, `RADIAL`, `WARP`, `XY`, `TERRAIN`, `RADAR`, `RIPPLES`, `OUTRUN`)
- **Mobile & Embedded Remote (`/car/remote`)** — Spotify/Plexamp shelves (live `lastViewedAt:desc` Recently Played artists), grouped search (Artists / Albums / Playlists / Songs), `Queue All` / `Queue All Shuffled`, live on-device `jsQR` scanner
- **QR + WebAuthn Passkey Auth** — single-use rotating QR (`PAIR_TTL_S=120`), Face ID / Touch ID unlock over LAN/VPN (`LAN_PREFIXES`), `HttpOnly` session cookie, zero Plex token exposure

| Playing Now + Nuggets | 11-Mode Visualizer Drawer |
| :---: | :---: |
| ![Playing Now](docs/screenshots/playing-now.png) | ![Visualizer Drawer](docs/screenshots/visualizer.png) |

| Car-Friendly Queue | Embedded / Mobile Remote |
| :---: | :---: |
| ![Queue](docs/screenshots/queue.png) | ![Remote](docs/screenshots/remote.png) |

---

## Getting Started

### Docker Compose (Recommended)

```bash
git clone https://github.com/sajacy/plexcast.git
cd plexcast
cp config.example.env .env   # fill in values below
docker compose up -d
```

### Raw Python + systemd

```bash
sudo apt install ffmpeg python3-venv
git clone https://github.com/sajacy/plexcast.git /opt/plexcast
cd /opt/plexcast && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
sudo mkdir -p /etc/plexcast && sudo cp config.example.env /etc/plexcast/env && sudo chmod 600 /etc/plexcast/env
sudo cp plexcast.service /etc/systemd/system/plexcast.service
sudo systemctl enable --now plexcast
```

### Required `.env` Variables

| Variable | Meaning | How to set |
| --- | --- | --- |
| `PLEX_URL` | Plex server LAN URL | `http://192.168.1.100:32400` |
| `PLEX_TOKEN` | `X-Plex-Token` (server-side only) | Plex Web → track **… → Get Info → View XML** → URL param |
| `PLEX_MUSIC_SECTION` | Music library section ID | `$PLEX_URL/library/sections?X-Plex-Token=$PLEX_TOKEN` → `key` for `type="artist"` |
| `RP_ID` | WebAuthn Relying Party ID | Bare hostname, no scheme/path (`music.example.com`) |
| `RP_ORIGIN` | Full HTTPS origin for Passkeys & QR | `https://music.example.com` (no trailing slash) |

```env
PLEX_URL=http://192.168.1.100:32400
PLEX_TOKEN=AbCdEf123456GhIjKl78
PLEX_MUSIC_SECTION=4
RP_ID=music.example.com
RP_ORIGIN=https://music.example.com
LAN_PREFIXES=127.,192.168.1.,10.8.0.
STREAM_BITRATE=112k
# Optional: pluggable insights provider (auto | gemini | openrouter | claude | ollama | none)
# Comma-separated fallback chains also work:
INSIGHTS_PROVIDER=gemini,ollama
GEMINI_API_KEY=your-gemini-key
GEMINI_MODEL=gemini-3.5-flash-lite
OLLAMA_URL=http://127.0.0.1:11434
OLLAMA_MODEL=qwen2.5:3b
```

### WAN, Reverse Proxy & VPN

- **HTTPS with RSA 2048 cert + unbuffered stream** — older Tesla Chromium rejects Let's Encrypt's 4-cert ECDSA chain (`key_type rsa2048` in Caddy fixes *"Connection is not secure"*), and `flush_interval -1` keeps live Ogg/Opus streaming smooth:
  ```caddyfile
  music.example.com {
      tls { key_type rsa2048 }
      handle /car/stream/* {
          reverse_proxy 127.0.0.1:8090 { flush_interval -1 }
      }
      handle /car/* { reverse_proxy 127.0.0.1:8090 }
  }
  ```
- **LAN / WireGuard VPN** — keep phone pairing & Passkey registration restricted to `LAN_PREFIXES` while `/car/player` stays reachable from the car over cellular (locked behind QR).

---

## Tested Environments (Testers Wanted!)

| Model / Platform | Server | Audio & Controls | Status |
| --- | --- | --- | --- |
| **2021 Tesla Model Y** — MCU2 (Intel Atom) | Dell OptiPlex 7090 (i7-11700T, Proxmox LXC) | Live Ogg/Opus `112k`, steering-wheel controls, native media display | Daily driven |
| **Google Nest Hub Max** — HA Lovelace Cast | Dell OptiPlex 7090 (i7-11700T) | Touch UI + synced Opus audio | Tested |
| **Tesla MCU3 (Ryzen) / Rivian / Android Automotive** | *Your server here* | Opus + MediaSession | **Testers wanted — open an Issue/PR!** |

---

## Prerequisites & Other Backends

- **Required:** Plex Media Server (Music library), `ffmpeg` (`libopus`), HTTPS domain (RSA 2048), LAN/VPN for pairing
- **Optional:** Insights provider (`GEMINI_API_KEY`, `OPEN_ROUTER_KEY`, `ANTHROPIC_API_KEY`, or local `Ollama` `qwen2.5:3b`) for Insightful Nuggets
- **Want Jellyfin, Navidrome, or Subsonic?** Library calls live behind `MusicProvider` (provider-agnostic `track_id`) in [`plexcast/providers/base.py`](plexcast/providers/base.py) — PRs & requests welcome!

---

## Project Layout

```text
app.py                      # Uvicorn shim (`uvicorn app:app`)
plexcast/
  config.py                 # Env Settings & constants
  auth.py                   # LAN/VPN checks, QR pairing, WebAuthn Passkeys
  insights/
    registry.py             # Auto-discovery, fallback chains & shared prompt
    {gemini,openrouter,claude,ollama}.py
  streamer.py               # HubState, WS hub & ffmpeg Ogg/Opus pipeline
  routes.py                 # FastAPI HTTP/WS routes, asset hashing & visualizer bundle
  providers/
    base.py                 # MusicProvider protocol (track_id interface)
    plex.py                 # Plex implementation (encapsulates ratingKey)
static/
  player.html, remote.html  # Zero-build HTML shells (inline icons.svg sprite)
  icons.svg                 # Shared SVG <symbol> sprite
  css/{player,remote}.css   # Dark/light styles
  js/
    dom.js                  # Shared DOM helpers
    player.js, remote.js    # Player & remote controllers
    visualizers/            # Shared engine.js + 11 standalone visualizer plugins
tests/
  test_plexcast.py          # Auth, provider, HubState, Ogg, insights & viz contract tests
```

## License

MIT — see [LICENSE](LICENSE).
