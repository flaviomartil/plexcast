const MAX_HISTORY = 100;
const HISTORY_STORAGE_KEY = 'cardj_history_v1';

const qs = new URLSearchParams(location.search);
const tok = qs.get('token') || '';
const tokQ = tok ? ('?token=' + encodeURIComponent(tok)) : '';

const lockEl = document.getElementById('lockScreen');
const qrImg = document.getElementById('qrImg');
const qrStatus = document.getElementById('qrStatus');
const audio = document.getElementById('audio');
const wsBadge = document.getElementById('wsBadge');
const tabBody = document.getElementById('tabBody');
const queueCnt = document.getElementById('queueCnt');
const histCnt = document.getElementById('histCnt');
const npArt = document.getElementById('npArt');
const npArtBtn = document.getElementById('npArtBtn');
const npTitle = document.getElementById('npTitle');
const npSub = document.getElementById('npSub');
const playBtn = document.getElementById('playBtn');
const vizDrawer = document.getElementById('vizDrawer');
const specCanvas = document.getElementById('specCanvas');

const SVG_PLAY = '<svg viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>';
const SVG_PAUSE = '<svg viewBox="0 0 24 24"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>';
const SVG_FS_ENTER = '<svg viewBox="0 0 24 24"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg>';
const SVG_FS_EXIT = '<svg viewBox="0 0 24 24"><path d="M5 16h3v3h2v-5H5v2zm3-8H5v2h5V5H8v3zm6 11h2v-3h3v-2h-5v5zm2-11V5h-2v5h5V8h-3z"/></svg>';

let ws = null;
let pairTimer = null;
let curState = {};
let activeTab = 'now';
let curStreamGen = -1;
let trackHistory = loadHistory();

/* Virtual track timeline & elapsed/remaining toggle */
let showRemaining = false;
let stateBaseOffsetMs = 0;
let stateSyncedAtMs = Date.now();

function fmtTime(ms) {
  const s = Math.max(0, Math.floor((ms || 0) / 1000));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function getCurrentDurationMs() {
  const active = curState.override_track || curState.current_track || null;
  return Number((active && active.duration_ms) || (insightsData && insightsData.duration_ms) || 0);
}

function getEstimatedPosMs() {
  const dur = getCurrentDurationMs();
  let pos = stateBaseOffsetMs;
  // Only advance the local clock once <audio> has actually buffered enough to output sound
  if (curState.playing && !audio.paused && audio.readyState >= 3) {
    pos += (Date.now() - stateSyncedAtMs);
  }
  if (dur > 0) pos = Math.min(pos, dur);
  return Math.max(0, pos);
}

function updateTimelineUI() {
  const dur = getCurrentDurationMs();
  const pos = getEstimatedPosMs();
  const pct = dur > 0 ? Math.min(100, Math.max(0, (pos / dur) * 100)) : 0;
  const fill = document.getElementById('seekFill');
  const thumb = document.getElementById('seekThumb');
  const tbtn = document.getElementById('timeBtn');
  if (fill) fill.style.width = pct.toFixed(2) + '%';
  if (thumb) thumb.style.left = pct.toFixed(2) + '%';
  if (tbtn) {
    if (!dur) {
      tbtn.textContent = fmtTime(pos);
    } else if (showRemaining) {
      tbtn.textContent = `-${fmtTime(Math.max(0, dur - pos))} / ${fmtTime(dur)}`;
    } else {
      tbtn.textContent = `${fmtTime(pos)} / ${fmtTime(dur)}`;
    }
  }
  checkDueBubbles(pos);
}

function toggleTimeMode() {
  showRemaining = !showRemaining;
  updateTimelineUI();
}

function onSeekTap(e) {
  const dur = getCurrentDurationMs();
  if (!dur) return;
  const bar = document.getElementById('seekBar');
  const rect = bar.getBoundingClientRect();
  const ratio = Math.min(1, Math.max(0, (e.clientX - rect.left) / rect.width));
  const targetMs = Math.round(ratio * dur);
  stateBaseOffsetMs = targetMs;
  stateSyncedAtMs = Date.now();
  updateTimelineUI();
  if (ws && ws.readyState === 1) {
    ws.send(JSON.stringify({type: 'control', action: 'seek', position_ms: targetMs}));
  }
}

setInterval(updateTimelineUI, 500);

/* Playing Now Insights + pause-aware nugget schedule */
let insightsTrackKey = '';
let insightsData = null;
let revealedBubbles = [];
let pendingBubbles = [];

function clearBubbleSchedule() {
  pendingBubbles = [];
}

async function loadTrackInsights(track) {
  const rk = track && track.ratingKey ? String(track.ratingKey) : '';
  if (rk === insightsTrackKey) return;
  insightsTrackKey = rk;
  insightsData = null;
  revealedBubbles = [];
  clearBubbleSchedule();
  if (activeTab === 'now') renderTab();
  if (!rk) return;

  try {
    const r = await fetch(`/car/api/track-insights/${encodeURIComponent(rk)}${tokQ}`);
    if (!r.ok || insightsTrackKey !== rk) return;
    const data = await r.json();
    if (insightsTrackKey !== rk) return;
    insightsData = data;
    if (data.art_url && !track.thumb) npArt.src = data.art_url;
    scheduleVh1Bubbles(data.bubbles || [], data.duration_ms || 210000);
    if (activeTab === 'now') renderTab();
  } catch {}
}

function scheduleVh1Bubbles(bubbles, durationMs) {
  clearBubbleSchedule();
  if (!bubbles.length) return;
  // First nugget guaranteed within 8–22s (<= 30s into playback)
  const firstDelay = 8000 + Math.floor(Math.random() * 14000);
  const totalWindow = Math.max(45000, Math.min(durationMs * 0.78, 220000));
  const remaining = Math.max(1, bubbles.length - 1);
  const step = (totalWindow - firstDelay) / remaining;

  let elapsed = firstDelay;
  pendingBubbles = bubbles.map((text, i) => {
    const triggerMs = i === 0
      ? firstDelay
      : Math.max(elapsed, firstDelay + i * step + (Math.random() - 0.5) * Math.min(6000, step * 0.45));
    elapsed = triggerMs + 5000;
    return {text, side: i % 2 === 0 ? 'left' : 'right', triggerMs: Math.floor(triggerMs)};
  });
}

function checkDueBubbles(posMs) {
  if (!pendingBubbles.length || !curState.playing || audio.paused) return;
  while (pendingBubbles.length && pendingBubbles[0].triggerMs <= posMs) {
    const next = pendingBubbles.shift();
    revealedBubbles.push(next);
    if (activeTab === 'now') appendBubbleToDOM(next);
  }
}

function appendBubbleToDOM(b) {
  const feed = document.getElementById('bubbleFeed');
  if (!feed) return;
  const wait = feed.querySelector('.bubble-wait');
  if (wait) wait.remove();
  const el = document.createElement('div');
  el.className = 'bubble ' + b.side;
  el.textContent = b.text;
  feed.appendChild(el);
  const panel = feed.parentElement;
  if (panel) panel.scrollTo({top: panel.scrollHeight, behavior: 'smooth'});
}

function loadHistory() {
  try {
    const raw = localStorage.getItem(HISTORY_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.slice(-MAX_HISTORY) : [];
  } catch {
    return [];
  }
}

function saveHistory(sync = true) {
  try {
    if (trackHistory.length > MAX_HISTORY) trackHistory = trackHistory.slice(-MAX_HISTORY);
    localStorage.setItem(HISTORY_STORAGE_KEY, JSON.stringify(trackHistory));
  } catch {}
  if (sync && ws && ws.readyState === 1) {
    ws.send(JSON.stringify({type: 'history_sync', history: trackHistory}));
  }
}

/* Media Session API for Tesla native media card & steering-wheel controls */
function updateMediaSession(track, isPlaying) {
  if (!('mediaSession' in navigator)) return;
  if (track) {
    const artSrc = track.thumb || (insightsData && insightsData.art_url) || '/car/favicon-512x512.png';
    const artUrl = new URL(artSrc, location.origin).href;
    try {
      navigator.mediaSession.metadata = new MediaMetadata({
        title: track.title || 'PlexCast',
        artist: track.artist || track.subtitle || 'PlexCast',
        album: track.album || '',
        artwork: [{src: artUrl, sizes: '512x512', type: 'image/png'}],
      });
    } catch {}
  } else {
    navigator.mediaSession.metadata = null;
  }
  try {
    navigator.mediaSession.playbackState = isPlaying ? 'playing' : 'paused';
  } catch {}
}

if ('mediaSession' in navigator) {
  const safeHandler = (action, fn) => {
    try { navigator.mediaSession.setActionHandler(action, fn); } catch {}
  };
  safeHandler('play', () => { if (audio.paused) togglePlay(); });
  safeHandler('pause', () => { if (!audio.paused) togglePlay(); });
  safeHandler('nexttrack', () => handleNext());
  safeHandler('previoustrack', () => handlePrev());
}

/* Play/Pause button ALWAYS reflects actual <audio> playback state */
function syncPlayButton() {
  const actuallyPlaying = !audio.paused && !audio.ended && !!audio.src;
  playBtn.innerHTML = actuallyPlaying ? SVG_PAUSE : SVG_PLAY;
  updateMediaSession(curState.override_track || curState.current_track || null, actuallyPlaying);
}
for (const ev of ['play', 'playing', 'pause', 'ended', 'emptied', 'error']) {
  audio.addEventListener(ev, syncPlayButton);
}
audio.addEventListener('playing', () => {
  stateSyncedAtMs = Date.now();
  updateTimelineUI();
});
audio.addEventListener('error', () => {
  if (curState.playing) {
    setTimeout(() => {
      curStreamGen = -1;
      syncAudioStream(curState.override_track || curState.current_track, true);
    }, 1500);
  }
});

function syncAudioStream(track, shouldPlay) {
  if (!track) {
    npTitle.textContent = 'Nothing playing';
    npSub.textContent = 'Ready';
    if (!audio.paused) audio.pause();
    syncPlayButton();
    return;
  }
  npTitle.textContent = track.title || 'Track';
  npSub.textContent = track.subtitle || '';
  if (track.thumb) npArt.src = track.thumb;

  const gen = Number(curState.stream_gen || 0);
  if (!shouldPlay) {
    if (!audio.paused) audio.pause();
    syncPlayButton();
    return;
  }

  if (gen !== curStreamGen || !audio.src || audio.paused) {
    curStreamGen = gen;
    // Explicitly flush Chromium's internal <audio> decode buffer before reconnecting
    audio.pause();
    audio.removeAttribute('src');
    const sep = tokQ ? '&' : '?';
    audio.src = '/car/stream/live.ogg' + tokQ + sep + 'g=' + gen + '&t=' + Date.now();
    audio.play().catch((err) => {
      syncPlayButton();
      if (err && err.name === 'NotAllowedError') {
        showToast('Tap Play once to enable audio in this tab');
      }
    });
  }
  syncPlayButton();
}

function switchTab(tab) {
  activeTab = tab;
  document.querySelectorAll('.car-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.getElementById('listScroller').scrollTop = 0;
  renderTab();
}

function selectQueueTrack(idx) {
  if (ws && ws.readyState === 1) {
    ws.send(JSON.stringify({type: 'control', action: 'queue_pick', index: idx}));
  }
}

function selectHistoryTrack(idx) {
  const trk = trackHistory[idx];
  if (!trk) return;
  if (ws && ws.readyState === 1) {
    ws.send(JSON.stringify({type: 'now_playing', track: trk, playing: true}));
  }
}

function handleNext() {
  if (ws && ws.readyState === 1) {
    ws.send(JSON.stringify({type: 'control', action: 'next'}));
  }
}

function handlePrev() {
  if (ws && ws.readyState === 1) {
    ws.send(JSON.stringify({type: 'control', action: 'prev'}));
  }
}

function togglePlay() {
  const actuallyPlaying = !audio.paused && !audio.ended && !!audio.src;
  const wantPlay = !actuallyPlaying;
  if (wantPlay) {
    ensureAudioAnalyser();
    const trk = curState.override_track || curState.current_track;
    if (trk) {
      curStreamGen = -1;
      syncAudioStream(trk, true);
    }
  } else {
    audio.pause();
  }
  if (ws && ws.readyState === 1) {
    ws.send(JSON.stringify({type: 'control', action: wantPlay ? 'play' : 'pause'}));
  }
  syncPlayButton();
}

function makeTrackRow(trk, opts) {
  const row = document.createElement('div');
  row.className = 'track-row';
  row.onclick = opts.onClick;

  if (opts.indexLabel !== undefined) {
    const idx = document.createElement('div');
    idx.className = 'row-idx';
    idx.textContent = opts.indexLabel;
    row.appendChild(idx);
  }

  const img = document.createElement('img');
  img.className = 'row-art';
  if (trk.thumb) img.src = trk.thumb;
  img.alt = '';

  const meta = document.createElement('div');
  meta.className = 'row-meta';
  const t = document.createElement('div');
  t.className = 'row-title';
  t.textContent = trk.title || 'Unknown Track';
  const s = document.createElement('div');
  s.className = 'row-sub';
  s.textContent = trk.subtitle || trk.artist || '';
  meta.append(t, s);

  row.append(img, meta);
  return row;
}

function renderPlayingNow(active) {
  if (!active) {
    tabBody.innerHTML = '<div class="empty">Select music on your phone to start playing.</div>';
    return;
  }
  const info = insightsData;
  const artSrc = (info && info.art_url) || active.thumb || '/car/favicon-512x512.png';

  const grid = document.createElement('div');
  grid.className = 'now-grid';

  const left = document.createElement('div');
  left.className = 'now-left';

  const img = document.createElement('img');
  img.className = 'now-art';
  img.src = artSrc;
  img.alt = active.title || '';

  const t = document.createElement('div');
  t.className = 'now-title';
  t.textContent = active.title || 'Unknown Track';

  const a = document.createElement('div');
  a.className = 'now-artist';
  a.textContent = (info && info.artist) || active.artist || '';

  const al = document.createElement('div');
  al.className = 'now-album';
  al.textContent = (info && info.album) || active.album || '';

  const pills = document.createElement('div');
  pills.className = 'meta-pills';
  const addPill = (txt, acc = false) => {
    if (!txt) return;
    const p = document.createElement('span');
    p.className = 'meta-pill' + (acc ? ' accent' : '');
    p.textContent = txt;
    pills.appendChild(p);
  };
  if (info) {
    if (info.year) addPill(String(info.year), true);
    if (info.studio) addPill(info.studio);
    if (info.track_num) addPill('Track #' + info.track_num);
    for (const g of (info.genres || []).slice(0, 2)) addPill(g);
    if (info.audio_format) addPill('Source: ' + info.audio_format);
  }

  left.append(img, t, a, al, pills);
  if (info && info.flavor) {
    const fl = document.createElement('div');
    fl.className = 'now-flavor';
    fl.textContent = info.flavor;
    left.appendChild(fl);
  }

  const right = document.createElement('div');
  right.className = 'now-right';
  const hdr = document.createElement('div');
  hdr.className = 'vh1-hdr';
  hdr.innerHTML = '<span>INSIGHTFUL NUGGETS</span>';
  const feed = document.createElement('div');
  feed.id = 'bubbleFeed';
  feed.className = 'bubble-feed';

  if (revealedBubbles.length) {
    for (const b of revealedBubbles) {
      const el = document.createElement('div');
      el.className = 'bubble ' + b.side;
      el.textContent = b.text;
      feed.appendChild(el);
    }
  } else {
    const w = document.createElement('div');
    w.className = 'bubble-wait';
    w.textContent = info ? 'Listening… first insight popping up shortly.' : 'Gathering track insights…';
    feed.appendChild(w);
  }

  right.append(hdr, feed);
  grid.append(left, right);
  tabBody.innerHTML = '';
  tabBody.appendChild(grid);
}

function renderTab() {
  const q = curState.queue || [];
  queueCnt.textContent = String(q.length);
  histCnt.textContent = String(trackHistory.length);
  const active = curState.override_track || curState.current_track || null;
  document.getElementById('listScroller').classList.toggle('now-mode', activeTab === 'now');

  if (activeTab === 'now') {
    renderPlayingNow(active);
    return;
  }

  tabBody.innerHTML = '';
  const list = document.createElement('div');
  list.className = 'track-list';

  if (activeTab === 'queue') {
    if (!q.length) {
      tabBody.innerHTML = '<div class="empty">Queue is empty — Auto Radio will start when the current song finishes, or pick music on your phone.</div>';
      return;
    }
    q.forEach((trk, idx) => {
      list.appendChild(makeTrackRow(trk, {
        indexLabel: String(idx + 1),
        onClick: () => selectQueueTrack(idx),
      }));
    });
  } else {
    if (!trackHistory.length) {
      tabBody.innerHTML = '<div class="empty">No history yet. Played songs will appear here (up to 100).</div>';
      return;
    }
    for (let idx = trackHistory.length - 1; idx >= 0; idx--) {
      const trk = trackHistory[idx];
      list.appendChild(makeTrackRow(trk, {
        onClick: () => selectHistoryTrack(idx),
      }));
    }
  }
  tabBody.appendChild(list);
}

function render(st) {
  curState = st || {};

  // Sync virtual track clock using server delta (immune to Tesla clock skew)
  const serverNow = Number(curState.server_now || 0);
  const startedAt = Number(curState.track_started_at || 0);
  let baseMs = Number(curState.track_offset_ms || 0);
  if (curState.playing && serverNow > 0 && startedAt > 0) {
    baseMs += Math.max(0, Math.round((serverNow - startedAt) * 1000));
  }
  stateBaseOffsetMs = baseMs;
  stateSyncedAtMs = Date.now();

  if (Array.isArray(curState.history) && curState.history.length > 0) {
    trackHistory = curState.history.slice(-MAX_HISTORY);
    saveHistory(false);
  }

  const active = curState.override_track || curState.current_track || null;
  syncAudioStream(active, !!curState.playing);
  loadTrackInsights(active);
  renderTab();
  updateTimelineUI();
}


const SVG_MODE_REMOTE = '<svg viewBox="0 0 24 24"><path d="M20 2H8c-1.1 0-2 .9-2 2v12c0 1.1.9 2 2 2h12c1.1 0 2-.9 2-2V4c0-1.1-.9-2-2-2zm-2 5h-3v5.5c0 1.38-1.12 2.5-2.5 2.5S10 13.88 10 12.5s1.12-2.5 2.5-2.5c.57 0 1.08.19 1.5.51V5h4v2zM4 6H2v14c0 1.1.9 2 2 2h14v-2H4V6z"/></svg><span>Remote</span>';
const SVG_MODE_PLAYER = '<svg viewBox="0 0 24 24"><path d="M12 2C6.48 2 2 6.48 2 12s4.48 10 10 10 10-4.48 10-10S17.52 2 12 2zm0 14.5c-2.49 0-4.5-2.01-4.5-4.5S9.51 7.5 12 7.5s4.5 2.01 4.5 4.5-2.01 4.5-4.5 4.5zm0-5.5c-.55 0-1 .45-1 1s.45 1 1 1 1-.45 1-1-.45-1-1-1z"/></svg><span>Player</span>';
let remoteMode = false;

function toggleRemoteMode() {
  remoteMode = !remoteMode;
  const frame = document.getElementById('remoteFrame');
  const btn = document.getElementById('modeBtn');
  const tabs = document.getElementById('carTabs');
  if (remoteMode) {
    if (vizOpen) toggleVizDrawer();
    if (!frame.src) {
      const sep = tokQ ? '&' : '?';
      frame.src = '/car/remote' + tokQ + sep + 'embed=1';
    }
    frame.classList.add('open');
    if (tabs) tabs.style.display = 'none';
    if (btn) {
      btn.classList.add('remote-active');
      btn.innerHTML = SVG_MODE_PLAYER;
    }
  } else {
    frame.classList.remove('open');
    if (tabs) tabs.style.display = 'flex';
    if (btn) {
      btn.classList.remove('remote-active');
      btn.innerHTML = SVG_MODE_REMOTE;
    }
  }
}

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const sep = tokQ ? '&' : '?';
  ws = new WebSocket(proto + '//' + location.host + '/car/ws' + tokQ + sep + 'role=player');
  ws.onopen = () => {
    wsBadge.textContent = 'Live';
    if (trackHistory.length) ws.send(JSON.stringify({type: 'history_sync', history: trackHistory}));
  };
  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === 'state') {
      render(msg.state);
    } else if (msg.type === 'heartbeat') {
      stateBaseOffsetMs = Number(msg.position_ms || 0);
      stateSyncedAtMs = Date.now();
      updateTimelineUI();
      if ('mediaSession' in navigator && typeof navigator.mediaSession.setPositionState === 'function') {
        const durSec = Number(msg.duration_ms || 0) / 1000;
        const posSec = Math.min(durSec, Math.max(0, stateBaseOffsetMs / 1000));
        if (durSec > 0) {
          try {
            navigator.mediaSession.setPositionState({
              duration: durSec,
              playbackRate: msg.playing ? 1.0 : 0.0,
              position: posSec,
            });
          } catch {}
        }
      }
    }
  };
  ws.onclose = () => {
    wsBadge.textContent = 'Reconnecting...';
    setTimeout(connectWS, 2000);
  };
}

async function startPairing() {
  if (pairTimer) clearInterval(pairTimer);
  lockEl.classList.remove('hidden');
  qrStatus.textContent = 'Generating QR...';
  const r = await fetch('/car/api/pair/new', {method: 'POST'});
  const d = await r.json();
  qrImg.src = '/car/api/pair/qr/' + encodeURIComponent(d.pair_id) + '?t=' + Date.now();
  qrStatus.textContent = 'Waiting for iPhone scan...';
  pairTimer = setInterval(async () => {
    const sr = await fetch('/car/api/pair/status/' + encodeURIComponent(d.pair_id));
    const sd = await sr.json();
    if (sd.approved) {
      clearInterval(pairTimer);
      lockEl.classList.add('hidden');
      connectWS();
    } else if (sd.expired) {
      startPairing();
    }
  }, 1500);
}

function showToast(msg) {
  const el = document.getElementById('toast');
  if (!el) return;
  el.textContent = msg;
  el.classList.add('show');
  clearTimeout(showToast._tm);
  showToast._tm = setTimeout(() => el.classList.remove('show'), 3200);
}

function isNativeFullscreen() {
  return !!(document.fullscreenElement || document.webkitFullscreenElement);
}

function isScreenFilled() {
  const sw = window.screen ? window.screen.width : 0;
  const sh = window.screen ? window.screen.height : 0;
  if (!sw || !sh) return false;
  return window.innerWidth >= sw - 40 && window.innerHeight >= sh - 80;
}

let nativeFsVerified = false;

function updateFsIcon() {
  const btn = document.getElementById('fsBtn');
  if (!btn) return;
  if (!isNativeFullscreen()) nativeFsVerified = false;
  btn.innerHTML = (nativeFsVerified || isScreenFilled()) ? SVG_FS_EXIT : SVG_FS_ENTER;
}
document.addEventListener('fullscreenchange', updateFsIcon);
document.addEventListener('webkitfullscreenchange', updateFsIcon);
window.addEventListener('resize', updateFsIcon);

async function toggleFullscreen() {
  const docEl = document.documentElement;
  const prevW = window.innerWidth;
  const prevH = window.innerHeight;

  if (isNativeFullscreen() && (nativeFsVerified || isScreenFilled())) {
    try {
      if (document.exitFullscreen) await document.exitFullscreen();
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
    } catch {}
    nativeFsVerified = false;
    updateFsIcon();
    return;
  }

  if (isScreenFilled()) {
    showToast(`Already fullscreen (${prevW}×${prevH})`);
    updateFsIcon();
    return;
  }

  let entered = false;
  try {
    const req = docEl.requestFullscreen || docEl.webkitRequestFullscreen;
    if (req) {
      const res = req.call(docEl);
      if (res && typeof res.then === 'function') {
        await Promise.race([res.catch(() => {}), new Promise(r => setTimeout(r, 400))]);
      } else {
        await new Promise(r => setTimeout(r, 350));
      }
      // Give layout a moment to reflect any real viewport resize
      await new Promise(r => setTimeout(r, 150));
      const grew = (window.innerWidth > prevW + 20) || (window.innerHeight > prevH + 20);
      entered = isNativeFullscreen() && (grew || isScreenFilled());
    }
  } catch {
    entered = false;
  }

  if (entered) {
    nativeFsVerified = true;
    updateFsIcon();
    showToast(`Fullscreen active (${window.innerWidth}×${window.innerHeight})`);
    return;
  }

  // Tesla's Chromium often reports fullscreenElement without actually resizing the pane;
  // clear that fake DOM fullscreen state before falling back to YouTube redirect.
  if (isNativeFullscreen()) {
    try {
      if (document.exitFullscreen) await document.exitFullscreen();
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
    } catch {}
  }
  nativeFsVerified = false;
  updateFsIcon();

  const dims = `${window.innerWidth}×${window.innerHeight}`;
  const lastTry = Number(sessionStorage.getItem('plexcast_fs_yt') || 0);
  if (Date.now() - lastTry < 15000) {
    showToast(`Fullscreen unchanged (${dims}) — requires Park`);
    return;
  }
  try {
    sessionStorage.setItem('plexcast_fs_yt', String(Date.now()));
    showToast(`Opening YouTube fullscreen (${dims})...`);
    window.top.location.href = 'https://www.youtube.com/redirect?q=' + encodeURIComponent(location.href);
  } catch {
    showToast(`Fullscreen unavailable (${dims})`);
  }
}

const SVG_THEME_SUN = '<svg viewBox="0 0 24 24"><path d="M6.76 4.84l-1.8-1.79-1.41 1.41 1.79 1.79 1.42-1.41zM4 10.5H1v2h3v-2zm9-9.95h-2V3.5h2V.55zm7.45 3.91l-1.41-1.41-1.79 1.79 1.41 1.41 1.79-1.79zm-3.21 13.7l1.79 1.8 1.41-1.41-1.8-1.79-1.4 1.4zM20 10.5v2h3v-2h-3zm-8-5c-3.31 0-6 2.69-6 6s2.69 6 6 6 6-2.69 6-6-2.69-6-6-6zm-1 16.95h2V19.5h-2v2.95zm-7.45-3.91l1.41 1.41 1.79-1.8-1.41-1.41-1.79 1.8z"/></svg>';
const SVG_THEME_MOON = '<svg viewBox="0 0 24 24"><path d="M12 3a9 9 0 1 0 9 9c0-.46-.04-.92-.1-1.36a5.389 5.389 0 0 1-4.4 2.26 5.403 5.403 0 0 1-3.14-9.8c-.44-.06-.9-.1-1.36-.1z"/></svg>';
const THEME_KEY = 'plexcast_theme';
const themeMql = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;

function applyTheme(announce = false) {
  const pref = localStorage.getItem(THEME_KEY) || 'auto';
  const effective = pref === 'auto' ? (themeMql && themeMql.matches ? 'light' : 'dark') : pref;
  document.documentElement.dataset.theme = effective;
  const btn = document.getElementById('themeBtn');
  if (btn) btn.innerHTML = effective === 'light' ? SVG_THEME_SUN : SVG_THEME_MOON;
  const frame = document.getElementById('remoteFrame');
  if (frame && frame.contentWindow) {
    try { frame.contentWindow.postMessage({type: 'plexcast_theme', pref}, location.origin); } catch {}
  }
  if (announce) {
    const label = pref === 'auto' ? `Auto (${effective === 'light' ? 'Day' : 'Night'})` : (pref === 'light' ? 'Day' : 'Night');
    showToast('Theme: ' + label);
  }
}

function cycleTheme() {
  const cur = localStorage.getItem(THEME_KEY) || 'auto';
  const next = cur === 'auto' ? 'light' : (cur === 'light' ? 'dark' : 'auto');
  localStorage.setItem(THEME_KEY, next);
  applyTheme(true);
}

if (themeMql && themeMql.addEventListener) {
  themeMql.addEventListener('change', () => applyTheme(false));
}
window.addEventListener('storage', (e) => { if (e.key === THEME_KEY) applyTheme(false); });
applyTheme(false);

// Unlock browser autoplay on the first user tap anywhere on the player page
let autoplayUnlocked = false;
document.addEventListener('pointerdown', () => {
  if (autoplayUnlocked) return;
  autoplayUnlocked = true;
  if (curState.playing && audio.paused) {
    const active = curState.override_track || curState.current_track;
    if (active) {
      curStreamGen = -1;
      syncAudioStream(active, true);
    }
  }
}, {passive: true});

(async () => {
  syncPlayButton();
  renderTab();
  const r = await fetch('/car/api/session' + tokQ);
  const d = await r.json();
  if (d.unlocked) {
    lockEl.classList.add('hidden');
    connectWS();
  } else {
    startPairing();
  }
})();
