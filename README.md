# PlexCast

A lightweight, self-hosted **Plex Music player for in-car browsers (e.g. Tesla)** paired with a **Spotify / Plexamp-style mobile remote** — secured by single-use QR pairing + WebAuthn Passkey (Face ID / Touch ID) over HTTPS.

## Features

- **In-Car Player (`/car/player`)**
  - **Continuous Icecast-style Ogg/Opus Stream (`/car/api/live.ogg`)**: A server-side `ffmpeg` pipeline transcodes tracks from Plex into a single uninterrupted Ogg/Opus radio stream (`STREAM_BITRATE=112k`), so playback continues seamlessly and auto-advances across tracks even when the in-car browser is minimized or backgrounded.
  - **Playing Now Tab**: Large centered cover art, album/source metadata pills (`Source: ...`), scrollable flavor text, and **Insightful Nuggets** — VH1-style trivia bubbles generated via optional local Ollama (with built-in fallback) that pause when playback pauses.
  - **Queue & 100-Track History Tabs**: Car-friendly tappable rows for both the upcoming queue (tapping any queued track jumps right to it) and 100-deep local history (`localStorage`).
  - **End-of-Queue Auto Radio**: Automatically generates a fresh 25-track radio seeded from the genres, similar artists, and tracks of your last 10 played songs.
  - **Slide-Up Visualizer Drawer**: Tap the play-bar cover art to open a low-CPU Canvas 2D visualizer (30 FPS, MCU2/Atom-tuned) with 11 modes: `WINAMP` (tap canvas to cycle 4 styles: Smooth Classic, Fire Trail, Silver Matrix, Neon Horizon), `SCOPE`, `MIRROR`, `RADIAL`, `WARP` (with 30% red-to-blue spectrum warp bursts), `XY` (Lissajous), `TERRAIN`, `RADAR`, `RIPPLES`, `OUTRUN`, and `VU`.
  - **Timeline, MediaSession & Theme**: Tap-to-seek virtual track timeline with elapsed/remaining time toggle, `navigator.mediaSession.metadata` integration for steering-wheel/dash displays, embedded **Remote / Player** view toggle, automatic + manual **Day / Night** theme, and fullscreen toggle (native `requestFullscreen()` with Tesla YouTube redirect fallback).
- **Mobile Remote (`/car/remote`)**
  - Spotify / Plexamp-style shelves, **Home**, **Artists**, **Albums**, **Playlists**, **Radios** (Plexamp Stations + Genre Radios), and debounced search with grouped **Artists / Albums / Playlists / Songs** results.
  - Song-list detail views with **Play All**, **Play All Shuffled**, and single-track playback.
  - Hamburger drawer with synced **History**, **Tesla Pairing**, and **Face ID Passkey** management.
  - Built-in **live on-device QR scanner** (`jsQR`) + iOS Share Sheet ("Send Player URL to Tesla").
- **Security Model**
  - Public access to `/car/player` starts locked behind a single-use, time-limited QR code (`PAIR_TTL_S=120`).
  - Passkey registration and QR approval (`/car/api/pair/approve`) are restricted to trusted LAN / VPN (WireGuard) IPs (`LAN_PREFIXES`).
  - Unlocking issues an `HttpOnly`, `Secure`, `SameSite=Lax` `car_session` cookie to the car browser — no Plex token is ever exposed to clients.

## Prerequisites & Platform Notes

- **`ffmpeg` (with `libopus`)**: Required on the host running `app.py` to encode the continuous `/car/api/live.ogg` Ogg/Opus stream (e.g. `sudo apt install ffmpeg`).
- **Optional Local Ollama**: Set `OLLAMA_URL` and `OLLAMA_MODEL` in your env file to enable LLM-generated **Insightful Nuggets** on the Playing Now tab.
- **HTTPS with an RSA 2048 Certificate (Tesla Compatibility)**
  - Older embedded Chromium browsers (including Tesla's) may reject Let's Encrypt's 4-cert ECDSA chain (`YE2` → `Root YE` → `ISRG Root X2` → `ISRG Root X1`) with *"Connection is not secure"*.
  - Configure your reverse proxy to request an **RSA 2048** certificate (e.g. Caddy `tls { key_type rsa2048 }`) so the certificate chains directly into `ISRG Root X1`.
- **iPhone / iOS**
  - **VPN / LAN required for pairing**: Passkey registration and QR unlock approvals are restricted to `LAN_PREFIXES` (e.g. home Wi-Fi or WireGuard VPN).
  - **Passkeys (Face ID / Touch ID)**: Require valid HTTPS on a real domain (`RP_ID` / `RP_ORIGIN`) with iCloud Keychain enabled.
  - **Safari vs. Home Screen PWA**:
    - Opening `/car/remote` in **Safari** remembers per-site Camera permissions permanently (*Page Settings → Website Settings → Camera → Allow*).
    - iOS Home Screen PWAs run in an isolated WebKit container that often re-prompts for Camera permission on cold launch and cannot intercept `https://` URLs from the native Camera app. However, scanning the Tesla QR with the native iPhone Camera opens Safari, which shares the exact same iCloud Keychain Passkey for instant Face ID unlock.
- **Tesla Browser**
  - The YouTube fullscreen redirect fallback (`youtube.com/redirect?q=...`) only works while the vehicle is in **Park**.
  - Upstream Plex streaming uses a 45-second read timeout to accommodate sleeping NAS/media drives.

## Quick Start

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.env .env
# Edit .env with your PLEX_URL, PLEX_TOKEN, PLEX_MUSIC_SECTION, RP_ID, RP_ORIGIN
set -a && source .env && set +a
.venv/bin/uvicorn app:app --host 127.0.0.1 --port 8090
```

## Reverse Proxy (Caddy Example)

Older embedded Chromium browsers (including Tesla) work best with an RSA 2048 certificate chain (`ISRG Root X1`):

```caddyfile
music.example.com {
    tls {
        key_type rsa2048
    }

    handle /car/* {
        reverse_proxy 127.0.0.1:8090
    }
}
```

## Deploying as a systemd Service

A ready-to-use unit file is included in [`plexcast.service`](plexcast.service).

```bash
# 1. Install app files and virtualenv
sudo mkdir -p /opt/plexcast /etc/plexcast
sudo cp -r app.py requirements.txt static /opt/plexcast/
sudo python3 -m venv /opt/plexcast/.venv
sudo /opt/plexcast/.venv/bin/pip install -r /opt/plexcast/requirements.txt

# 2. Configure environment variables
sudo cp config.example.env /etc/plexcast/env
sudo chmod 600 /etc/plexcast/env
sudo nano /etc/plexcast/env

# 3. Install and start the systemd service
sudo cp plexcast.service /etc/systemd/system/plexcast.service
sudo systemctl daemon-reload
sudo systemctl enable --now plexcast

# 4. Check status and logs
sudo systemctl status plexcast
sudo journalctl -u plexcast -f
```

## Architecture

- `app.py` — FastAPI backend (`Settings`, `AuthManager`, `PlexClient`, `HubState`, continuous `ffmpeg` Ogg/Opus streamer, Ollama insights generator, REST + WebSocket `/car/ws`, artwork proxy).
- `static/player.html` — In-car browser player UI (QR lock screen, Playing Now + Insightful Nuggets, Queue & 100-deep History tabs, 11-mode visualizer drawer, embedded Remote mode, Day/Night theme).
- `static/remote.html` — Mobile remote UI (Material SVG icons, Plex shelves/tabs, grouped search, detail views, live QR scanner, WebAuthn Passkey).
- `static/jsQR.js` — Vendored client-side QR decoder (zero external CDN requests).
- `static/manifest.webmanifest` & `static/favicon*` — PWA manifest and branding icons.

## License

MIT — see [LICENSE](LICENSE).
