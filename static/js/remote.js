/* PlexCast mobile & embedded remote controller. Depends on dom.js ($, $$, el, mount). */

/* --- Constants --- */
const PLAYER_URL = location.origin + '/car/player';
const THEME_KEY = 'plexcast_theme';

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

/* --- Globals & DOM Refs --- */
const urlParams = new URLSearchParams(location.search);
const isEmbed = urlParams.get('embed') === '1';
const tok = urlParams.get('token') || '';
const tokQ = tok ? ('?token=' + encodeURIComponent(tok)) : '';
const themeMql = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;

const contentEl = $('content');
const pairOverlay = $('pairOverlay');
const pairDot = $('pairDot');
const overlayDot = $('overlayDot');
const overlayStatusTitle = $('overlayStatusTitle');
const overlayStatusSub = $('overlayStatusSub');
const drawerQueueCount = $('drawerQueueCount');
const drawerHistCount = $('drawerHistCount');
const drawerPairStatus = $('drawerPairStatus');
const drawerPkStatus = $('drawerPkStatus');
const pairMsg = $('pairMsg');
const pkBtn = $('pkBtn');
const searchInput = $('searchInput');
const searchClear = $('searchClear');

let curState = {};
let activeTab = 'home';
let inHistoryView = false;
let inQueueView = false;
let browseOffset = 0;
let browseTotal = 0;
let browseItems = [];
let searchTimer = null;
let searchSeq = 0;
let searchAbort = null;
let autoPromptedPairing = false;
let pendingPair = urlParams.get('pair') || '';
let qrStream = null;
let qrRaf = null;

/* --- Pure Helpers --- */
const b64uToBuf = (s) => {
  const b = atob((s + '='.repeat((4 - s.length % 4) % 4)).replace(/-/g, '+').replace(/_/g, '/'));
  return Uint8Array.from(b, c => c.charCodeAt(0)).buffer;
};
const bufToB64u = (buf) => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

const fmtDur = (ms) => {
  if (!ms) return '';
  const s = Math.floor(ms / 1000);
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
};

function showToast(text) {
  const t = $('toast');
  t.textContent = text;
  t.classList.add('show');
  clearTimeout(showToast._tm);
  showToast._tm = setTimeout(() => t.classList.remove('show'), 2200);
}

const apiUrl = (path, query = '') => `${path}${tokQ}${query ? (tokQ ? '&' : '?') + query : ''}`;

/* --- DOM Builders & Rendering --- */
const makeCard = (item) => el('div', {cls: 'card' + (item.kind === 'artist' ? ' artist' : ''), onclick: () => onSelectItem(item)},
  item.thumb
    ? el('img', {cls: 'card-art', loading: 'lazy', src: item.thumb, alt: item.title || ''})
    : el('div', {cls: 'card-art-fallback', html: item.kind === 'station' ? icon('radio', 'ic sm') : icon('music', 'ic lg')}),
  el('div', {cls: 'card-t', text: item.title || 'Untitled'}),
  el('div', {cls: 'card-s', text: item.subtitle || item.kind || ''}),
);

const makeSongRow = (trk, defaultMode = 'queue') => el('div', {
  cls: 'song-row',
  onclick: () => playPayload({tracks: [trk], mode: defaultMode, title: trk.title}),
},
  el('img', {src: trk.thumb || '', loading: 'lazy', alt: ''}),
  el('div', {cls: 'song-row-txt'},
    el('div', {cls: 'song-row-t', text: trk.title || 'Track'}),
    el('div', {cls: 'song-row-s', text: trk.subtitle || trk.artist || ''}),
  ),
  el('div', {cls: 'song-dur', text: fmtDur(trk.duration_ms)}),
  defaultMode !== 'play_now' && el('button', {
    cls: 'song-play-now',
    title: 'Play now',
    'aria-label': 'Play now',
    html: icon('play', 'ic sm'),
    onclick: (e) => {
      e.stopPropagation();
      playPayload({tracks: [trk], mode: 'play_now', title: trk.title});
    },
  }),
);

const makeShelf = (title, items) => (items && items.length ? el('section', {cls: 'shelf'},
  el('div', {cls: 'shelf-title', text: title}),
  el('div', {cls: 'carousel'}, items.map(makeCard)),
) : null);

const makeRadioSection = (title, items, subLabel, gradOffset) => (items && items.length ? [
  el('div', {cls: 'shelf-title', text: title}),
  el('div', {cls: 'radio-grid'}, items.map((item, idx) => el('div', {
    cls: 'radio-tile',
    style: {background: TILE_GRADIENTS[(idx + gradOffset) % TILE_GRADIENTS.length]},
    onclick: () => openDetailView(item),
  },
    el('div', {cls: 'rt-title', text: item.title}),
    el('div', {cls: 'rt-sub', html: `${icon('radio', 'ic sm')} ${subLabel}`}),
  ))),
] : null);

function renderDetailList(cfg) {
  const hero = el('div', {cls: 'detail-hero'},
    cfg.thumb
      ? el('img', {cls: 'detail-art', src: cfg.thumb})
      : el('div', {cls: 'detail-art', html: cfg.fallbackIcon || icon('music', 'ic lg')}),
    el('div', {cls: 'detail-meta'},
      el('div', {cls: 'detail-title', text: cfg.title}),
      el('div', {cls: 'detail-sub', text: cfg.subtitle}),
    ),
  );

  const body = cfg.tracks.length
    ? [
        el('div', {cls: 'detail-actions'},
          el('button', {
            cls: 'act-btn primary',
            html: `${icon('play', 'ic')} Queue All`,
            onclick: () => playPayload({tracks: cfg.tracks, mode: 'queue', shuffle: false, title: cfg.title}),
          }),
          el('button', {
            cls: 'act-btn secondary',
            html: `${icon('shuffle', 'ic sm')} Queue All Shuffled`,
            onclick: () => playPayload({tracks: cfg.tracks, mode: 'queue', shuffle: true, title: cfg.title + ' (Shuffled)'}),
          }),
        ),
        el('div', {cls: 'song-list'}, cfg.tracks.map(t => makeSongRow(t, cfg.defaultMode || 'queue'))),
      ]
    : el('div', {cls: 'empty', text: 'No tracks yet.'});

  mount(contentEl, el('div', {cls: 'detail-wrap'},
    el('button', {cls: 'detail-back', html: `${icon('back', 'ic sm')} Back`, onclick: cfg.onBack}),
    hero,
    body,
  ));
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
  drawerQueueCount.textContent = String((curState.queue || []).length);
  drawerHistCount.textContent = String((curState.history || []).length);
  if (inHistoryView) renderHistoryTracks();
  if (inQueueView) renderQueueTracks();

  if (!autoPromptedPairing) {
    autoPromptedPairing = true;
    if (!connected || pendingPair) openPairing(false);
  }
  const cur = curState.override_track || curState.current_track || null;
  $('npTitle').textContent = cur ? cur.title : 'Nothing playing';
  $('npSub').textContent = cur ? (cur.subtitle || '') : (connected ? 'Tesla ready' : 'Open menu to pair Tesla');
  if (cur && cur.thumb) $('npArt').src = cur.thumb;
  $('playBtn').innerHTML = icon(curState.playing ? 'pause' : 'play', 'ic');
}

function renderQueueTracks() {
  const q = curState.queue || [];
  const hero = el('div', {cls: 'detail-hero'},
    el('div', {cls: 'detail-art', html: icon('queue', 'ic lg')}),
    el('div', {cls: 'detail-meta'},
      el('div', {cls: 'detail-title', text: 'Queue'}),
      el('div', {cls: 'detail-sub', text: `${q.length} upcoming track${q.length === 1 ? '' : 's'}`}),
    ),
  );
  const body = q.length
    ? [
        el('div', {cls: 'detail-actions single'},
          el('button', {
            cls: 'act-btn danger',
            html: `${icon('trash', 'ic sm')} Clear Queue`,
            onclick: proposeQueueClear,
          }),
        ),
        el('div', {cls: 'song-list'}, q.map((trk, idx) => el('div', {
          cls: 'song-row',
          onclick: () => ctrl('queue_pick', idx),
        },
          trk.thumb
            ? el('img', {cls: 'song-thumb', src: trk.thumb, loading: 'lazy'})
            : el('div', {cls: 'song-thumb'}),
          el('div', {cls: 'song-row-txt'},
            el('div', {cls: 'song-row-t', text: trk.title || 'Track'}),
            el('div', {cls: 'song-row-s', text: trk.subtitle || trk.artist || ''}),
          ),
          el('div', {cls: 'song-dur', text: fmtDur(trk.duration_ms)}),
          el('button', {
            cls: 'song-del',
            title: 'Remove from queue',
            'aria-label': 'Remove from queue',
            html: icon('trash', 'ic sm'),
            onclick: (e) => {
              e.stopPropagation();
              proposeQueueRemove(idx, trk);
            },
          }),
        ))),
      ]
    : el('div', {cls: 'empty', text: 'Queue is empty.'});

  mount(contentEl, el('div', {cls: 'detail-wrap'},
    el('button', {cls: 'detail-back', html: `${icon('back', 'ic sm')} Back`, onclick: () => { inQueueView = false; switchTab(activeTab); }}),
    hero,
    body,
  ));
}

function renderHistoryTracks() {
  const hist = (curState.history || []).slice().reverse();
  renderDetailList({
    title: 'History',
    subtitle: `${hist.length} recently played tracks on Tesla`,
    thumb: '',
    fallbackIcon: icon('history', 'ic lg'),
    tracks: hist,
    defaultMode: 'play_now',
    onBack: () => { inHistoryView = false; switchTab(activeTab); },
  });
}

function applyTheme(announce = false) {
  const pref = localStorage.getItem(THEME_KEY) || 'auto';
  const effective = pref === 'auto' ? (themeMql && themeMql.matches ? 'light' : 'dark') : pref;
  document.documentElement.dataset.theme = effective;
  const metaTheme = document.querySelector('meta[name="theme-color"]');
  if (metaTheme) metaTheme.setAttribute('content', effective === 'light' ? '#f1f5f9' : '#0a0d13');
  const label = pref === 'auto' ? 'Auto' : (pref === 'light' ? 'Day' : 'Night');
  const pill = $('drawerThemeStatus');
  if (pill) pill.textContent = label;
  if (announce) showToast('Theme: ' + label);
}

/* --- Event Handlers & Navigation --- */
const openDrawer = () => { $('drawer').classList.add('open'); $('drawerBackdrop').classList.add('open'); };
const closeDrawer = () => { $('drawer').classList.remove('open'); $('drawerBackdrop').classList.remove('open'); };
const openPairing = (manual = false) => { pairOverlay.classList.add('open'); if (manual) pairMsg.textContent = ''; };
const closePairing = () => { stopQrScanner(); pairOverlay.classList.remove('open'); };
const openHistoryView = () => { inQueueView = false; inHistoryView = true; contentEl.scrollTop = 0; renderHistoryTracks(); };
const openQueueView = () => { inHistoryView = false; inQueueView = true; contentEl.scrollTop = 0; renderQueueTracks(); };
const togglePlay = () => ctrl(curState.playing ? 'pause' : 'play');

function onSelectItem(item) {
  if (item.kind === 'track') playPayload({track_id: item.track_id, kind: 'track', mode: 'queue', title: item.title});
  else openDetailView(item);
}

function switchTab(tab) {
  inHistoryView = false;
  inQueueView = false;
  activeTab = tab;
  searchInput.value = '';
  searchClear.style.display = 'none';
  $$('.tab-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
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

function cycleTheme() {
  const cur = localStorage.getItem(THEME_KEY) || 'auto';
  localStorage.setItem(THEME_KEY, cur === 'auto' ? 'light' : (cur === 'light' ? 'dark' : 'auto'));
  applyTheme(true);
}

/* --- Async API: Playback, Browse & Search --- */
async function ctrl(action, index = 0) {
  const r = await fetch('/car/api/control' + tokQ, {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({action, index}),
  });
  if (r.ok) {
    const d = await r.json().catch(() => ({}));
    if (d.state) renderState(d.state);
  }
}

async function proposeQueueRemove(index, trk) {
  const expected_rev = Number(curState.queue_rev || 0);
  try {
    const r = await fetch('/car/api/queue/remove' + tokQ, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({expected_rev, index, track_id: (trk && trk.track_id) || ''}),
    });
    const d = await r.json().catch(() => ({}));
    if (d.state) renderState(d.state);
    if (r.status === 409) return showToast(d.detail || 'Queue changed — refreshed');
    if (!r.ok) return showToast(d.detail || 'Could not remove track');
    showToast('Removed ' + ((trk && trk.title) || 'track'));
  } catch (e) {
    showToast('Remove failed: ' + e.message);
  }
}

async function proposeQueueClear() {
  const expected_rev = Number(curState.queue_rev || 0);
  try {
    const r = await fetch('/car/api/queue/clear' + tokQ, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({expected_rev}),
    });
    const d = await r.json().catch(() => ({}));
    if (d.state) renderState(d.state);
    if (r.status === 409) return showToast(d.detail || 'Queue changed — refreshed');
    if (!r.ok) return showToast(d.detail || 'Could not clear queue');
    showToast('Queue cleared');
  } catch (e) {
    showToast('Clear failed: ' + e.message);
  }
}

async function playPayload(payload) {
  const isNow = payload.mode === 'play_now';
  const wasEmpty = !(curState.override_track || curState.current_track);
  showToast((isNow || wasEmpty ? 'Starting ' : 'Queuing ') + (payload.title || 'tracks') + '...');
  try {
    const r = await fetch('/car/api/play' + tokQ, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload),
    });
    if (!r.ok) {
      const d = await r.json().catch(() => ({}));
      return showToast(d.detail || 'Could not queue item');
    }
    const data = await r.json();
    if (data.state) renderState(data.state);
    showToast((isNow || wasEmpty ? 'Playing ' : 'Queued ') + (payload.title || 'tracks'));
  } catch (e) {
    showToast('Action failed: ' + e.message);
  }
}

async function openDetailView(item) {
  inHistoryView = false;
  inQueueView = false;
  contentEl.scrollTop = 0;
  mount(contentEl, el('div', {cls: 'empty', text: 'Loading tracks...'}));
  const d = await (await fetch(apiUrl('/car/api/detail', `track_id=${encodeURIComponent(item.track_id)}&kind=${encodeURIComponent(item.kind)}`))).json();
  const tracks = d.tracks || [];
  renderDetailList({
    title: item.title || 'Tracks',
    subtitle: `${item.subtitle || item.kind} · ${tracks.length} tracks`,
    thumb: item.thumb || '',
    fallbackIcon: (item.kind === 'station' || item.kind === 'genre') ? icon('radio', 'ic sm') : icon('music', 'ic lg'),
    tracks,
    onBack: () => { const q = searchInput.value.trim(); if (q) runSearch(q); else switchTab(activeTab); },
  });
}

async function loadHome() {
  inHistoryView = false;
  inQueueView = false;
  mount(contentEl, el('div', {cls: 'empty', text: 'Loading shelves...'}));
  const d = await (await fetch('/car/api/home' + tokQ)).json();
  const shelves = (d.shelves || []).map(sh => makeShelf(sh.title, sh.items)).filter(Boolean);
  mount(contentEl, shelves.length ? shelves : el('div', {cls: 'empty', text: 'No shelves found.'}));
}

async function loadBrowse(tab, append = false) {
  inHistoryView = false;
  inQueueView = false;
  if (!append) {
    browseOffset = 0;
    browseItems = [];
    mount(contentEl, el('div', {cls: 'empty', text: `Loading ${tab}...`}));
  }
  const d = await (await fetch(apiUrl('/car/api/browse', `tab=${tab}&start=${browseOffset}&size=60`))).json();

  if (tab === 'radios') {
    return mount(contentEl,
      makeRadioSection('Plexamp Stations', d.stations || [], 'Station', 0),
      makeRadioSection('Genre Radios', d.genres || [], 'Genre Radio', 3),
    );
  }

  browseTotal = d.total || 0;
  browseItems = browseItems.concat(d.items || []);
  browseOffset = browseItems.length;
  if (!browseItems.length) return mount(contentEl, el('div', {cls: 'empty', text: `No ${tab} found in Plex.`}));

  mount(contentEl,
    el('div', {cls: 'shelf-title', text: `${tab.charAt(0).toUpperCase() + tab.slice(1)} (${browseTotal})`}),
    el('div', {cls: 'grid'}, browseItems.map(makeCard)),
    browseItems.length < browseTotal && el('button', {
      cls: 'load-more',
      text: `Load more (${browseItems.length} / ${browseTotal})`,
      onclick: () => loadBrowse(tab, true),
    }),
  );
}

async function runSearch(q) {
  inHistoryView = false;
  inQueueView = false;
  const seq = ++searchSeq;
  if (searchAbort) searchAbort.abort();
  searchAbort = new AbortController();
  mount(contentEl, el('div', {cls: 'empty', text: 'Searching...'}));
  try {
    const r = await fetch(apiUrl('/car/api/search', `q=${encodeURIComponent(q)}`), {signal: searchAbort.signal});
    const d = await r.json();
    if (seq !== searchSeq) return; // Drop stale out-of-order responses
    const artists = d.artists || [], albums = d.albums || [], playlists = d.playlists || [], tracks = d.tracks || [];
    if (!artists.length && !albums.length && !playlists.length && !tracks.length) {
      return mount(contentEl, el('div', {cls: 'empty', text: `No results for "${q}"`}));
    }
    mount(contentEl,
      makeShelf('Artists', artists),
      makeShelf('Albums', albums),
      makeShelf('Playlists', playlists),
      tracks.length ? el('section', {cls: 'shelf'},
        el('div', {cls: 'shelf-title', text: 'Songs'}),
        el('div', {cls: 'song-list', style: {padding: '0 16px'}}, tracks.map(t => makeSongRow(t, 'queue'))),
      ) : null,
    );
  } catch (e) {
    if (e.name !== 'AbortError' && seq === searchSeq) mount(contentEl, el('div', {cls: 'empty', text: 'Search failed.'}));
  }
}

/* --- Async Pairing, WebAuthn Passkeys & QR Scanner --- */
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
  try { await navigator.clipboard.writeText(PLAYER_URL); pairMsg.textContent = 'Copied ' + PLAYER_URL; }
  catch { pairMsg.textContent = PLAYER_URL; }
}

async function refreshPasskeyBadge() {
  try {
    const d = await (await fetch('/car/api/passkey/status' + tokQ)).json();
    pkBtn.textContent = d.registered ? 'Face ID Passkey Active' : 'Setup Face ID Passkey';
    drawerPkStatus.textContent = d.registered ? 'Active' : 'Setup';
    drawerPkStatus.className = 'di-right' + (d.registered ? ' ok' : '');
  } catch {}
}

async function registerPasskey() {
  try {
    const optR = await fetch('/car/api/passkey/register/options', {method: 'POST'});
    if (!optR.ok) return showToast('Connect over WireGuard or home Wi-Fi');
    const opts = await optR.json();
    const challengeId = opts.challenge_id || '';
    delete opts.challenge_id;
    opts.challenge = b64uToBuf(opts.challenge);
    opts.user.id = b64uToBuf(opts.user.id);
    if (opts.excludeCredentials) opts.excludeCredentials.forEach(c => c.id = b64uToBuf(c.id));
    const cred = await navigator.credentials.create({publicKey: opts});
    const ver = await (await fetch('/car/api/passkey/register/verify', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        challenge_id: challengeId,
        id: cred.id,
        rawId: bufToB64u(cred.rawId),
        type: cred.type,
        response: {
          attestationObject: bufToB64u(cred.response.attestationObject),
          clientDataJSON: bufToB64u(cred.response.clientDataJSON),
        },
      }),
    })).json();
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
  if (!opts.required) return {assertion: '', challengeId: ''};
  const challengeId = opts.challenge_id || '';
  delete opts.challenge_id;
  opts.challenge = b64uToBuf(opts.challenge);
  opts.allowCredentials.forEach(c => c.id = b64uToBuf(c.id));
  const ass = await navigator.credentials.get({publicKey: opts});
  return {
    challengeId,
    assertion: JSON.stringify({
      id: ass.id,
      rawId: bufToB64u(ass.rawId),
      type: ass.type,
      response: {
        authenticatorData: bufToB64u(ass.response.authenticatorData),
        clientDataJSON: bufToB64u(ass.response.clientDataJSON),
        signature: bufToB64u(ass.response.signature),
        userHandle: ass.response.userHandle ? bufToB64u(ass.response.userHandle) : null,
      },
    }),
  };
}

async function approvePendingPair() {
  if (!pendingPair) return;
  pairMsg.textContent = 'QR scanned — verifying Face ID...';
  try {
    const {assertion, challengeId} = await getPasskeyAssertion();
    const r = await fetch('/car/api/pair/approve', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({pair: pendingPair, assertion, challenge_id: challengeId}),
    });
    const d = await r.json();
    if (r.ok) {
      pendingPair = '';
      $('pendingPairCard').style.display = 'none';
      pairMsg.textContent = d.message || 'Tesla unlocked!';
      showToast('Tesla unlocked');
      setTimeout(closePairing, 800);
    } else {
      $('pendingPairCard').style.display = 'block';
      pairMsg.textContent = d.detail || 'Unlock failed.';
    }
  } catch {
    const card = $('pendingPairCard');
    card.style.display = 'block';
    card.scrollIntoView({behavior: 'smooth', block: 'center'});
    pairMsg.textContent = 'Tap Unlock Tesla (Face ID) to confirm.';
  }
}

function stopQrScanner() {
  if (qrRaf) { cancelAnimationFrame(qrRaf); qrRaf = null; }
  if (qrStream) { qrStream.getTracks().forEach(t => t.stop()); qrStream = null; }
  const video = $('qrVideo'), box = $('qrScannerBox');
  if (video) video.srcObject = null;
  if (box) box.classList.remove('open');
}

async function startQrScanner() {
  stopQrScanner();
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    pairMsg.textContent = 'Camera API unavailable — use iPhone Camera on the Tesla QR.';
    return;
  }
  const box = $('qrScannerBox'), video = $('qrVideo'), canvas = $('qrCanvas');
  const ctx = canvas.getContext('2d', {willReadFrequently: true});
  pairMsg.textContent = 'Point camera at the Tesla QR code...';
  try {
    qrStream = await navigator.mediaDevices.getUserMedia({video: {facingMode: {ideal: 'environment'}}, audio: false});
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
          canvas.width = w; canvas.height = h;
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
  const ws = new WebSocket(`${proto}//${location.host}/car/ws${tokQ}`);
  ws.onmessage = (e) => { const msg = JSON.parse(e.data); if (msg.type === 'state') renderState(msg.state); };
  ws.onclose = () => setTimeout(connectWS, 2000);
}

/* --- Global Listeners & Bootstrap --- */
if (isEmbed) document.body.classList.add('embed');
if (themeMql && themeMql.addEventListener) themeMql.addEventListener('change', () => applyTheme(false));
window.addEventListener('storage', (e) => { if (e.key === THEME_KEY) applyTheme(false); });
window.addEventListener('message', (e) => {
  if (e.origin === location.origin && e.data && e.data.type === 'plexcast_theme') applyTheme(false);
});
applyTheme(false);

if (pendingPair) {
  history.replaceState(null, '', '/car/remote' + tokQ);
  openPairing(false);
  approvePendingPair();
}
if (!isEmbed) { connectWS(); refreshPasskeyBadge(); }
loadHome();
