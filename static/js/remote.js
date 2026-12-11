const PLAYER_URL = location.origin + '/car/player';
const urlParams = new URLSearchParams(location.search);
const isEmbed = urlParams.get('embed') === '1';
const tok = urlParams.get('token') || '';
const tokQ = tok ? ('?token=' + encodeURIComponent(tok)) : '';
if (isEmbed) document.body.classList.add('embed');
const contentEl = document.getElementById('content');
const pairOverlay = document.getElementById('pairOverlay');
const pairDot = document.getElementById('pairDot');
const overlayDot = document.getElementById('overlayDot');
const overlayStatusTitle = document.getElementById('overlayStatusTitle');
const overlayStatusSub = document.getElementById('overlayStatusSub');
const drawerHistCount = document.getElementById('drawerHistCount');
const drawerPairStatus = document.getElementById('drawerPairStatus');
const drawerPkStatus = document.getElementById('drawerPkStatus');
const pairMsg = document.getElementById('pairMsg');
const pkBtn = document.getElementById('pkBtn');
const searchInput = document.getElementById('searchInput');
const searchClear = document.getElementById('searchClear');

const SVG_PLAY = '<svg class="ic" viewBox="0 0 24 24"><path d="M8 5v14l11-7z"/></svg>';
const SVG_PAUSE = '<svg class="ic" viewBox="0 0 24 24"><path d="M6 19h4V5H6v14zm8-14v14h4V5h-4z"/></svg>';
const SVG_RADIO_SM = '<svg class="ic sm" viewBox="0 0 24 24"><path d="M3.24 6.15C2.51 6.43 2 7.17 2 8v12c0 1.1.89 2 2 2h16c1.11 0 2-.9 2-2V8c0-1.11-.89-2-2-2H8.3l8.26-3.34L15.88 1 3.24 6.15zM7 20c-1.66 0-3-1.34-3-3s1.34-3 3-3 3 1.34 3 3-1.34 3-3 3zm13-8h-2v-2h-2v2H4V8h16v4z"/></svg>';
const SVG_BACK = '<svg class="ic sm" viewBox="0 0 24 24"><path d="M20 11H7.83l5.59-5.59L12 4l-8 8 8 8 1.41-1.41L7.83 13H20v-2z"/></svg>';
const SVG_SHUFFLE = '<svg class="ic sm" viewBox="0 0 24 24"><path d="M10.59 9.17L5.41 4 4 5.41l5.17 5.17 1.42-1.41zM14.5 4l2.04 2.04L4 18.59 5.41 20 17.96 7.46 20 9.5V4h-5.5zm.33 9.41l-1.41 1.41 3.13 3.13L14.5 20H20v-5.5l-2.04 2.04-3.13-3.13z"/></svg>';
const SVG_MUSIC_NOTE = '<svg class="ic lg" viewBox="0 0 24 24"><path d="M12 3v10.55c-.59-.34-1.27-.55-2-.55-2.21 0-4 1.79-4 4s1.79 4 4 4 4-1.79 4-4V7h4V3h-6z"/></svg>';
const SVG_HISTORY = '<svg class="ic lg" viewBox="0 0 24 24"><path d="M13 3a9 9 0 0 0-9 9H1l3.89 3.89.07.14L9 12H6c0-3.87 3.13-7 7-7s7 3.13 7 7-3.13 7-7 7c-1.93 0-3.68-.79-4.94-2.06l-1.42 1.42A8.954 8.954 0 0 0 13 21a9 9 0 0 0 0-18zm-1 5v5l4.28 2.54.72-1.21-3.5-2.08V8H12z"/></svg>';

let curState = {};
let activeTab = 'home';
let inHistoryView = false;
let browseOffset = 0;
let browseTotal = 0;
let browseItems = [];
let searchTimer = null;
let searchSeq = 0;
let searchAbort = null;
let autoPromptedPairing = false;
let pendingPair = new URLSearchParams(location.search).get('pair') || '';

const TILE_GRADIENTS = [
  'linear-gradient(135deg,#0284c7,#1d4ed8)',
  'linear-gradient(135deg,#059669,#065f46)',
  'linear-gradient(135deg,#ea580c,#991b1b)',
  'linear-gradient(135deg,#7c3aed,#4c1d95)',
  'linear-gradient(135deg,#db2777,#831843)',
  'linear-gradient(135deg,#0d9488,#115e59)',
  'linear-gradient(135deg,#ca8a04,#854d0e)',
  'linear-gradient(135deg,#4f46e5,#312e81)',
];

const b64uToBuf = (s) => {
  const pad = '='.repeat((4 - s.length % 4) % 4);
  const b = atob((s + pad).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(b, c => c.charCodeAt(0)).buffer;
};
const bufToB64u = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

function fmtDur(ms) {
  if (!ms) return '';
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
}

function showToast(text) {
  const t = document.getElementById('toast');
  t.textContent = text;
  t.classList.add('show');
  clearTimeout(showToast._tm);
  showToast._tm = setTimeout(() => t.classList.remove('show'), 2200);
}

function openDrawer() {
  document.getElementById('drawer').classList.add('open');
  document.getElementById('drawerBackdrop').classList.add('open');
}
function closeDrawer() {
  document.getElementById('drawer').classList.remove('open');
  document.getElementById('drawerBackdrop').classList.remove('open');
}

function openPairing(manual = false) {
  pairOverlay.classList.add('open');
  if (manual) pairMsg.textContent = '';
}
function closePairing() {
  stopQrScanner();
  pairOverlay.classList.remove('open');
}

function updateConnectionUI(connected) {
  pairDot.classList.toggle('connected', !!connected);
  overlayDot.classList.toggle('connected', !!connected);
  drawerPairStatus.textContent = connected ? 'Connected' : 'Not Paired';
  drawerPairStatus.className = 'di-right ' + (connected ? 'ok' : 'warn');
  if (connected) {
    overlayStatusTitle.textContent = 'Tesla Connected';
    overlayStatusSub.textContent = 'Your car player is live. Browse and play anything from Plex.';
    if (!pendingPair && pairOverlay.classList.contains('open') && autoPromptedPairing) {
      closePairing();
      showToast('Tesla connected');
    }
  } else {
    overlayStatusTitle.textContent = 'Tesla Not Paired';
    overlayStatusSub.textContent = 'Send the player URL to your Tesla, then scan its QR code.';
  }
}

function renderState(st) {
  curState = st || {};
  const connected = !!curState.player_connected;
  updateConnectionUI(connected);

  const histLen = (curState.history || []).length;
  drawerHistCount.textContent = String(histLen);
  if (inHistoryView) renderHistoryTracks();

  if (!autoPromptedPairing) {
    autoPromptedPairing = true;
    if (!connected || pendingPair) {
      openPairing(false);
    }
  }

  const cur = curState.override_track || curState.current_track || null;
  document.getElementById('npTitle').textContent = cur ? cur.title : 'Nothing playing';
  document.getElementById('npSub').textContent = cur ? (cur.subtitle || '') : (connected ? 'Tesla ready' : 'Open menu to pair Tesla');
  if (cur && cur.thumb) document.getElementById('npArt').src = cur.thumb;
  document.getElementById('playBtn').innerHTML = curState.playing ? SVG_PAUSE : SVG_PLAY;
}

function makeCard(item) {
  const c = document.createElement('div');
  c.className = 'card' + (item.kind === 'artist' ? ' artist' : '');
  c.onclick = () => onSelectItem(item);
  if (item.thumb) {
    const img = document.createElement('img');
    img.className = 'card-art';
    img.loading = 'lazy';
    img.src = item.thumb;
    img.alt = item.title || '';
    c.appendChild(img);
  } else {
    const fb = document.createElement('div');
    fb.className = 'card-art-fallback';
    fb.innerHTML = item.kind === 'station' ? SVG_RADIO_SM : SVG_MUSIC_NOTE;
    c.appendChild(fb);
  }
  const t = document.createElement('div');
  t.className = 'card-t';
  t.textContent = item.title || 'Untitled';
  const s = document.createElement('div');
  s.className = 'card-s';
  s.textContent = item.subtitle || item.kind || '';
  c.append(t, s);
  return c;
}

function onSelectItem(item) {
  if (item.kind === 'track') {
    playPayload({ratingKey: item.ratingKey, kind: 'track', title: item.title});
  } else {
    openDetailView(item);
  }
}

async function playPayload(payload) {
  showToast('Starting ' + (payload.title || 'playback') + '...');
  try {
    const r = await fetch('/car/api/play' + tokQ, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      showToast(d.detail || 'Could not play item');
      return;
    }
    const data = await r.json();
    if (data.state) renderState(data.state);
    showToast('Playing ' + (payload.title || 'queue'));
  } catch (e) {
    showToast('Play failed: ' + e.message);
  }
}

async function openDetailView(item) {
  inHistoryView = false;
  contentEl.scrollTop = 0;
  contentEl.innerHTML = '<div class="empty">Loading tracks...</div>';
  const sep = tokQ ? '&' : '?';
  const r = await fetch(`/car/api/detail${tokQ}${sep}ratingKey=${encodeURIComponent(item.ratingKey)}&kind=${encodeURIComponent(item.kind)}`);
  const d = await r.json();
  const tracks = d.tracks || [];
  renderDetailList({
    title: item.title || 'Tracks',
    subtitle: `${item.subtitle || item.kind} · ${tracks.length} tracks`,
    thumb: item.thumb || '',
    fallbackIcon: (item.kind === 'station' || item.kind === 'genre') ? SVG_RADIO_SM : SVG_MUSIC_NOTE,
    tracks,
    onBack: () => {
      const q = searchInput.value.trim();
      if (q) runSearch(q);
      else switchTab(activeTab);
    },
  });
}

function openHistoryView() {
  inHistoryView = true;
  contentEl.scrollTop = 0;
  renderHistoryTracks();
}

function renderHistoryTracks() {
  const hist = (curState.history || []).slice().reverse();
  renderDetailList({
    title: 'History',
    subtitle: `${hist.length} recently played tracks on Tesla`,
    thumb: '',
    fallbackIcon: SVG_HISTORY,
    tracks: hist,
    onBack: () => { inHistoryView = false; switchTab(activeTab); },
  });
}

function renderDetailList(cfg) {
  contentEl.innerHTML = '';
  const wrap = document.createElement('div');
  wrap.className = 'detail-wrap';

  const back = document.createElement('button');
  back.className = 'detail-back';
  back.innerHTML = `${SVG_BACK} Back`;
  back.onclick = cfg.onBack;
  wrap.appendChild(back);

  const hero = document.createElement('div');
  hero.className = 'detail-hero';
  if (cfg.thumb) {
    const img = document.createElement('img');
    img.className = 'detail-art';
    img.src = cfg.thumb;
    hero.appendChild(img);
  } else {
    const fb = document.createElement('div');
    fb.className = 'detail-art';
    fb.innerHTML = cfg.fallbackIcon || SVG_MUSIC_NOTE;
    hero.appendChild(fb);
  }
  const meta = document.createElement('div');
  meta.className = 'detail-meta';
  meta.innerHTML = `<div class="detail-title"></div><div class="detail-sub"></div>`;
  meta.querySelector('.detail-title').textContent = cfg.title;
  meta.querySelector('.detail-sub').textContent = cfg.subtitle;
  hero.appendChild(meta);
  wrap.appendChild(hero);

  if (cfg.tracks.length > 0) {
    const acts = document.createElement('div');
    acts.className = 'detail-actions';

    const bAll = document.createElement('button');
    bAll.className = 'act-btn primary';
    bAll.innerHTML = `${SVG_PLAY} Play All`;
    bAll.onclick = () => playPayload({tracks: cfg.tracks, shuffle: false, start_index: 0, title: cfg.title});

    const bShuf = document.createElement('button');
    bShuf.className = 'act-btn secondary';
    bShuf.innerHTML = `${SVG_SHUFFLE} Play All Shuffled`;
    bShuf.onclick = () => playPayload({tracks: cfg.tracks, shuffle: true, title: cfg.title + ' (Shuffled)'});

    acts.append(bAll, bShuf);
    wrap.appendChild(acts);

    const list = document.createElement('div');
    list.className = 'song-list';
    cfg.tracks.forEach((trk, idx) => {
      const row = document.createElement('div');
      row.className = 'song-row';
      row.onclick = () => playPayload({tracks: [trk], shuffle: false, start_index: 0, title: trk.title});

      const img = document.createElement('img');
      if (trk.thumb) img.src = trk.thumb;
      img.loading = 'lazy';
      img.alt = '';

      const txt = document.createElement('div');
      txt.className = 'song-row-txt';
      const tt = document.createElement('div'); tt.className = 'song-row-t'; tt.textContent = trk.title || 'Track';
      const ts = document.createElement('div'); ts.className = 'song-row-s'; ts.textContent = trk.subtitle || trk.artist || '';
      txt.append(tt, ts);

      const dur = document.createElement('div');
      dur.className = 'song-dur';
      dur.textContent = fmtDur(trk.duration_ms);

      row.append(img, txt, dur);
      list.appendChild(row);
    });
    wrap.appendChild(list);
  } else {
    const emp = document.createElement('div');
    emp.className = 'empty';
    emp.textContent = 'No tracks yet.';
    wrap.appendChild(emp);
  }

  contentEl.appendChild(wrap);
}

async function ctrl(action) {
  await fetch('/car/api/control' + tokQ, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action}),
  });
}
function togglePlay() { ctrl(curState.playing ? 'pause' : 'play'); }

async function loadHome() {
  inHistoryView = false;
  contentEl.innerHTML = '<div class="empty">Loading shelves...</div>';
  const r = await fetch('/car/api/home' + tokQ);
  const d = await r.json();
  contentEl.innerHTML = '';
  for (const sh of (d.shelves || [])) {
    const sec = document.createElement('section');
    sec.className = 'shelf';
    const h = document.createElement('div');
    h.className = 'shelf-title';
    h.textContent = sh.title;
    const row = document.createElement('div');
    row.className = 'carousel';
    for (const it of sh.items) row.appendChild(makeCard(it));
    sec.append(h, row);
    contentEl.appendChild(sec);
  }
  if (!contentEl.children.length) contentEl.innerHTML = '<div class="empty">No shelves found.</div>';
}

async function loadBrowse(tab, append = false) {
  inHistoryView = false;
  if (!append) {
    browseOffset = 0;
    browseItems = [];
    contentEl.innerHTML = '<div class="empty">Loading ' + tab + '...</div>';
  }
  const sep = tokQ ? '&' : '?';
  const r = await fetch(`/car/api/browse${tokQ}${sep}tab=${tab}&start=${browseOffset}&size=60`);
  const d = await r.json();

  if (tab === 'radios') {
    contentEl.innerHTML = '';
    if (d.stations && d.stations.length) {
      const h1 = document.createElement('div');
      h1.className = 'shelf-title';
      h1.textContent = 'Plexamp Stations';
      const g1 = document.createElement('div');
      g1.className = 'radio-grid';
      d.stations.forEach((st, idx) => {
        const tile = document.createElement('div');
        tile.className = 'radio-tile';
        tile.style.background = TILE_GRADIENTS[idx % TILE_GRADIENTS.length];
        tile.onclick = () => openDetailView(st);
        tile.innerHTML = `<div class="rt-title"></div><div class="rt-sub">${SVG_RADIO_SM} Station</div>`;
        tile.querySelector('.rt-title').textContent = st.title;
        g1.appendChild(tile);
      });
      contentEl.append(h1, g1);
    }
    if (d.genres && d.genres.length) {
      const h2 = document.createElement('div');
      h2.className = 'shelf-title';
      h2.textContent = 'Genre Radios';
      const g2 = document.createElement('div');
      g2.className = 'radio-grid';
      d.genres.forEach((gn, idx) => {
        const tile = document.createElement('div');
        tile.className = 'radio-tile';
        tile.style.background = TILE_GRADIENTS[(idx + 3) % TILE_GRADIENTS.length];
        tile.onclick = () => openDetailView(gn);
        tile.innerHTML = `<div class="rt-title"></div><div class="rt-sub">${SVG_RADIO_SM} Genre Radio</div>`;
        tile.querySelector('.rt-title').textContent = gn.title;
        g2.appendChild(tile);
      });
      contentEl.append(h2, g2);
    }
    return;
  }

  browseTotal = d.total || 0;
  browseItems = browseItems.concat(d.items || []);
  browseOffset = browseItems.length;

  contentEl.innerHTML = '';
  if (!browseItems.length) {
    contentEl.innerHTML = `<div class="empty">No ${tab} found in Plex.</div>`;
    return;
  }
  const title = document.createElement('div');
  title.className = 'shelf-title';
  title.textContent = tab.charAt(0).toUpperCase() + tab.slice(1) + ` (${browseTotal})`;
  const grid = document.createElement('div');
  grid.className = 'grid';
  for (const it of browseItems) grid.appendChild(makeCard(it));
  contentEl.append(title, grid);

  if (browseItems.length < browseTotal) {
    const more = document.createElement('button');
    more.className = 'load-more';
    more.textContent = `Load more (${browseItems.length} / ${browseTotal})`;
    more.onclick = () => loadBrowse(tab, true);
    contentEl.appendChild(more);
  }
}

function switchTab(tab) {
  inHistoryView = false;
  activeTab = tab;
  searchInput.value = '';
  searchClear.style.display = 'none';
  document.querySelectorAll('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  contentEl.scrollTop = 0;
  if (tab === 'home') loadHome();
  else loadBrowse(tab);
}

function onSearchInput(val) {
  searchClear.style.display = val ? 'flex' : 'none';
  clearTimeout(searchTimer);
  if (searchAbort) { searchAbort.abort(); searchAbort = null; }
  const q = val.trim();
  if (!q) { searchSeq++; switchTab(activeTab); return; }
  searchTimer = setTimeout(() => runSearch(q), 420);
}

function clearSearch() {
  clearTimeout(searchTimer);
  if (searchAbort) { searchAbort.abort(); searchAbort = null; }
  searchSeq++;
  searchInput.value = '';
  searchClear.style.display = 'none';
  switchTab(activeTab);
}

async function runSearch(q) {
  inHistoryView = false;
  const seq = ++searchSeq;
  if (searchAbort) searchAbort.abort();
  searchAbort = new AbortController();
  contentEl.innerHTML = '<div class="empty">Searching...</div>';
  const sep = tokQ ? '&' : '?';
  try {
    const r = await fetch(`/car/api/search${tokQ}${sep}q=${encodeURIComponent(q)}`, {signal: searchAbort.signal});
    const d = await r.json();
    if (seq !== searchSeq) return; // Ignore stale out-of-order response
    contentEl.innerHTML = '';
    const artists = d.artists || [];
    const albums = d.albums || [];
    const playlists = d.playlists || [];
    const tracks = d.tracks || [];
    if (!artists.length && !albums.length && !playlists.length && !tracks.length) {
      contentEl.innerHTML = `<div class="empty">No results for "${q}"</div>`;
      return;
    }

    const addShelf = (label, list) => {
      if (!list.length) return;
      const sec = document.createElement('section');
      sec.className = 'shelf';
      const h = document.createElement('div');
      h.className = 'shelf-title';
      h.textContent = label;
      const row = document.createElement('div');
      row.className = 'carousel';
      for (const it of list) row.appendChild(makeCard(it));
      sec.append(h, row);
      contentEl.appendChild(sec);
    };

    addShelf('Artists', artists);
    addShelf('Albums', albums);
    addShelf('Playlists', playlists);

    if (tracks.length) {
      const sec = document.createElement('section');
      sec.className = 'shelf';
      const h = document.createElement('div');
      h.className = 'shelf-title';
      h.textContent = 'Songs';
      const list = document.createElement('div');
      list.className = 'song-list';
      list.style.padding = '0 16px';
      for (const trk of tracks) {
        const row = document.createElement('div');
        row.className = 'song-row';
        row.onclick = () => playPayload({tracks: [trk], shuffle: false, start_index: 0, title: trk.title});

        const img = document.createElement('img');
        if (trk.thumb) img.src = trk.thumb;
        img.loading = 'lazy';
        img.alt = '';

        const txt = document.createElement('div');
        txt.className = 'song-row-txt';
        const tt = document.createElement('div'); tt.className = 'song-row-t'; tt.textContent = trk.title || 'Track';
        const ts = document.createElement('div'); ts.className = 'song-row-s'; ts.textContent = trk.subtitle || trk.artist || '';
        txt.append(tt, ts);

        const dur = document.createElement('div');
        dur.className = 'song-dur';
        dur.textContent = fmtDur(trk.duration_ms);

        row.append(img, txt, dur);
        list.appendChild(row);
      }
      sec.append(h, list);
      contentEl.appendChild(sec);
    }
  } catch (e) {
    if (e.name !== 'AbortError' && seq === searchSeq) {
      contentEl.innerHTML = '<div class="empty">Search failed.</div>';
    }
  }
}

/* Pairing & Passkey */
async function shareToTesla() {
  if (navigator.share) {
    try {
      await navigator.share({title: 'PlexCast Player', text: 'Open PlexCast in Tesla', url: PLAYER_URL});
      pairMsg.textContent = 'Sent! Now open the QR Scanner below.';
      return;
    } catch (e) {
      if (e.name === 'AbortError') return;
    }
  }
  copyPlayerUrl();
}

async function copyPlayerUrl() {
  try {
    await navigator.clipboard.writeText(PLAYER_URL);
    pairMsg.textContent = 'Copied ' + PLAYER_URL;
  } catch {
    pairMsg.textContent = PLAYER_URL;
  }
}

async function refreshPasskeyBadge() {
  try {
    const r = await fetch('/car/api/passkey/status' + tokQ);
    const d = await r.json();
    pkBtn.textContent = d.registered ? 'Face ID Passkey Active' : 'Setup Face ID Passkey';
    drawerPkStatus.textContent = d.registered ? 'Active' : 'Setup';
    drawerPkStatus.className = 'di-right' + (d.registered ? ' ok' : '');
  } catch {}
}

async function registerPasskey() {
  try {
    const optR = await fetch('/car/api/passkey/register/options', {method: 'POST'});
    if (!optR.ok) { showToast('Connect over WireGuard or home Wi-Fi'); return; }
    const opts = await optR.json();
    opts.challenge = b64uToBuf(opts.challenge);
    opts.user.id = b64uToBuf(opts.user.id);
    if (opts.excludeCredentials) opts.excludeCredentials.forEach(c => c.id = b64uToBuf(c.id));
    const cred = await navigator.credentials.create({publicKey: opts});
    const body = {
      id: cred.id,
      rawId: bufToB64u(cred.rawId),
      type: cred.type,
      response: {
        attestationObject: bufToB64u(cred.response.attestationObject),
        clientDataJSON: bufToB64u(cred.response.clientDataJSON),
      },
    };
    const verR = await fetch('/car/api/passkey/register/verify', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
    const ver = await verR.json();
    if (ver.registered) {
      pairMsg.textContent = 'Face ID Passkey registered!';
      showToast('Face ID Passkey active');
      refreshPasskeyBadge();
    }
  } catch (e) {
    pairMsg.textContent = 'Passkey cancelled or failed: ' + e.message;
  }
}

async function getPasskeyAssertion() {
  const optR = await fetch('/car/api/passkey/auth/options', {method: 'POST'});
  if (!optR.ok) throw new Error('Connect over WireGuard or home Wi-Fi to unlock.');
  const opts = await optR.json();
  if (!opts.required) return '';
  opts.challenge = b64uToBuf(opts.challenge);
  opts.allowCredentials.forEach(c => c.id = b64uToBuf(c.id));
  const ass = await navigator.credentials.get({publicKey: opts});
  return JSON.stringify({
    id: ass.id,
    rawId: bufToB64u(ass.rawId),
    type: ass.type,
    response: {
      authenticatorData: bufToB64u(ass.response.authenticatorData),
      clientDataJSON: bufToB64u(ass.response.clientDataJSON),
      signature: bufToB64u(ass.response.signature),
      userHandle: ass.response.userHandle ? bufToB64u(ass.response.userHandle) : null,
    },
  });
}

if (pendingPair) {
  history.replaceState(null, '', '/car/remote' + tokQ);
  openPairing(false);
  approvePendingPair();
}

async function approvePendingPair() {
  if (!pendingPair) return;
  pairMsg.textContent = 'QR scanned — verifying Face ID...';
  try {
    const assertion = await getPasskeyAssertion();
    const r = await fetch('/car/api/pair/approve', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({pair: pendingPair, assertion}),
    });
    const d = await r.json();
    if (r.ok) {
      pendingPair = '';
      document.getElementById('pendingPairCard').style.display = 'none';
      pairMsg.textContent = d.message || 'Tesla unlocked!';
      showToast('Tesla unlocked');
      setTimeout(() => closePairing(), 800);
    } else {
      document.getElementById('pendingPairCard').style.display = 'block';
      pairMsg.textContent = d.detail || 'Unlock failed.';
    }
  } catch (e) {
    const card = document.getElementById('pendingPairCard');
    card.style.display = 'block';
    card.scrollIntoView({behavior: 'smooth', block: 'center'});
    pairMsg.textContent = 'Tap Unlock Tesla (Face ID) to confirm.';
  }
}

let qrStream = null;
let qrRaf = null;

function stopQrScanner() {
  if (qrRaf) { cancelAnimationFrame(qrRaf); qrRaf = null; }
  if (qrStream) { qrStream.getTracks().forEach(t => t.stop()); qrStream = null; }
  const box = document.getElementById('qrScannerBox');
  const video = document.getElementById('qrVideo');
  if (video) video.srcObject = null;
  if (box) box.classList.remove('open');
}

async function startQrScanner() {
  stopQrScanner();
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    pairMsg.textContent = 'Camera API unavailable — use iPhone Camera on the Tesla QR.';
    return;
  }
  const box = document.getElementById('qrScannerBox');
  const video = document.getElementById('qrVideo');
  const canvas = document.getElementById('qrCanvas');
  const ctx = canvas.getContext('2d', {willReadFrequently: true});
  pairMsg.textContent = 'Point camera at the Tesla QR code...';
  try {
    qrStream = await navigator.mediaDevices.getUserMedia({
      video: {facingMode: {ideal: 'environment'}},
      audio: false,
    });
    video.srcObject = qrStream;
    await video.play();
    box.classList.add('open');
    let lastScan = 0;
    const tick = (ts) => {
      if (!qrStream) return;
      if (ts - lastScan > 130 && video.readyState === video.HAVE_ENOUGH_DATA) {
        lastScan = ts;
        const scale = Math.min(1, 480 / (video.videoWidth || 480));
        const w = Math.floor((video.videoWidth || 480) * scale);
        const h = Math.floor((video.videoHeight || 480) * scale);
        if (w > 0 && h > 0) {
          canvas.width = w;
          canvas.height = h;
          ctx.drawImage(video, 0, 0, w, h);
          const imgData = ctx.getImageData(0, 0, w, h);
          const code = window.jsQR ? window.jsQR(imgData.data, w, h, {inversionAttempts: 'dontInvert'}) : null;
          if (code && code.data && (code.data.includes('pair=') || code.data.startsWith('CARDJ:'))) {
            stopQrScanner();
            pendingPair = code.data;
            approvePendingPair();
            return;
          }
        }
      }
      qrRaf = requestAnimationFrame(tick);
    };
    qrRaf = requestAnimationFrame(tick);
  } catch (e) {
    pairMsg.textContent = 'Camera error: ' + e.message;
  }
}

function connectWS() {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = new WebSocket(proto + '//' + location.host + '/car/ws' + tokQ);
  ws.onmessage = (e) => {
    const msg = JSON.parse(e.data);
    if (msg.type === 'state') renderState(msg.state);
  };
  ws.onclose = () => setTimeout(connectWS, 2000);
}

const THEME_KEY = 'plexcast_theme';
const themeMql = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;

function applyTheme(announce = false) {
  const pref = localStorage.getItem(THEME_KEY) || 'auto';
  const effective = pref === 'auto' ? (themeMql && themeMql.matches ? 'light' : 'dark') : pref;
  document.documentElement.dataset.theme = effective;
  const metaTheme = document.querySelector('meta[name="theme-color"]');
  if (metaTheme) metaTheme.setAttribute('content', effective === 'light' ? '#f1f5f9' : '#0a0d13');
  const pill = document.getElementById('drawerThemeStatus');
  if (pill) pill.textContent = pref === 'auto' ? 'Auto' : (pref === 'light' ? 'Day' : 'Night');
  if (announce) showToast('Theme: ' + (pref === 'auto' ? 'Auto' : (pref === 'light' ? 'Day' : 'Night')));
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
window.addEventListener('message', (e) => {
  if (e.origin === location.origin && e.data && e.data.type === 'plexcast_theme') applyTheme(false);
});
applyTheme(false);

if (!isEmbed) {
  connectWS();
  refreshPasskeyBadge();
}
loadHome();
