/* Shared audio analyser (mono + true stereo), 30 FPS canvas loop, and visualizer plugin registry. */

const NUM_BARS = 48;
const VIZ_KEY = 'plexcast_viz_mode';

const vizRegistry = Object.create(null);
let vizMode = localStorage.getItem(VIZ_KEY) || 'winamp';
let audioCtx = null;
let analyser = null;
let analyserL = null;
let analyserR = null;
let freqBuf = null;
let waveBuf = null;
let waveBufL = null;
let waveBufR = null;
let specLUT = null;
const barValues = new Uint16Array(NUM_BARS);
let vizOpen = false;
let vizRaf = null;
let lastVizFrame = 0;

// Single reused plugin context (mutated in-place, zero per-frame allocations)
const vizCtx = {
  w: 0,
  h: 0,
  ctx: null,
  ts: 0,
  numBars: NUM_BARS,
  bars: barValues,
  isPlaying: () => !audio.paused,
  sampleBars: sampleFreqBars,
  sampleWave,
  sampleStereo: sampleStereoWave,
  get freq() { return freqBuf; },
  get wave() { return waveBuf; },
  get waveL() { return waveBufL; },
  get waveR() { return waveBufR; },
  grid: {rows: 26, step: 8, barW: 8, slotW: 10, padX: 1, path: null},
  clear(color = '#05070b') {
    if (this.ctx && this.w && this.h) {
      this.ctx.fillStyle = color;
      this.ctx.fillRect(0, 0, this.w, this.h);
    }
  },
  toast(msg) {
    if (typeof showToast === 'function') showToast(msg);
  },
};

function registerVisualizer(id, plugin) {
  vizRegistry[id] = plugin;
}

function onSpecCanvasTap() {
  const plugin = vizRegistry[vizMode];
  if (plugin && typeof plugin.tap === 'function' && vizCtx.ctx && vizCtx.w && vizCtx.h) {
    plugin.tap(vizCtx);
  }
}

function setVizMode(mode) {
  const prev = vizRegistry[vizMode];
  if (vizOpen && prev && vizMode !== mode && typeof prev.exit === 'function') {
    prev.exit(vizCtx);
  }
  vizMode = mode;
  localStorage.setItem(VIZ_KEY, mode);
  document.querySelectorAll('#vizPills .viz-pill').forEach(b => b.classList.toggle('active', b.dataset.viz === mode));
  if (vizCtx.ctx && vizCtx.w && vizCtx.h) {
    vizCtx.clear();
    const next = vizRegistry[vizMode];
    if (vizOpen && next && typeof next.enter === 'function') {
      next.enter(vizCtx);
    }
  }
}

function createSpectrumLUT(an, numBars, sampleRate) {
  const binCount = an.frequencyBinCount; // 1024 with fftSize=2048
  const nyquist = (sampleRate || 48000) / 2;
  const minHz = 45;
  const maxHz = 16000;
  const ratio = maxHz / minHz;

  const startBins = new Uint16Array(numBars);
  const endBins = new Uint16Array(numBars);
  const gains = new Float32Array(numBars);

  for (let i = 0; i < numBars; i++) {
    const fLow = minHz * Math.pow(ratio, i / numBars);
    const fHigh = minHz * Math.pow(ratio, (i + 1) / numBars);
    const b0 = Math.max(1, Math.floor((fLow / nyquist) * binCount));
    const b1 = Math.min(binCount - 1, Math.max(b0, Math.floor((fHigh / nyquist) * binCount)));
    startBins[i] = b0;
    endBins[i] = b1;
    gains[i] = 0.85 + 0.50 * (i / (numBars - 1));
  }
  return {numBars, startBins, endBins, gains};
}

function ensureAudioAnalyser() {
  if (!audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return;
    try {
      audioCtx = new AC();
      const src = audioCtx.createMediaElementSource(audio);
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 2048;
      analyser.minDecibels = -75;
      analyser.maxDecibels = -20;
      analyser.smoothingTimeConstant = 0.76;
      src.connect(analyser);
      analyser.connect(audioCtx.destination);
      freqBuf = new Uint8Array(analyser.frequencyBinCount);
      waveBuf = new Uint8Array(analyser.fftSize);
      specLUT = createSpectrumLUT(analyser, NUM_BARS, audioCtx.sampleRate || 48000);

      // Parallel true-stereo L/R tap via ChannelSplitterNode
      const splitter = audioCtx.createChannelSplitter(2);
      analyserL = audioCtx.createAnalyser();
      analyserR = audioCtx.createAnalyser();
      analyserL.fftSize = 1024;
      analyserR.fftSize = 1024;
      src.connect(splitter);
      splitter.connect(analyserL, 0);
      splitter.connect(analyserR, 1);
      waveBufL = new Uint8Array(analyserL.fftSize);
      waveBufR = new Uint8Array(analyserR.fftSize);
    } catch {}
  }
  if (audioCtx && audioCtx.state === 'suspended') {
    audioCtx.resume().catch(() => {});
  }
}

function sampleFreqBars() {
  if (analyser && freqBuf && specLUT && !audio.paused) {
    analyser.getByteFrequencyData(freqBuf);
    const {startBins, endBins, gains} = specLUT;
    for (let i = 0; i < NUM_BARS; i++) {
      let peak = 0;
      const end = endBins[i];
      for (let b = startBins[i]; b <= end; b++) {
        if (freqBuf[b] > peak) peak = freqBuf[b];
      }
      const scaled = (peak * gains[i]) | 0;
      barValues[i] = scaled > 255 ? 255 : scaled;
    }
  } else {
    barValues.fill(0);
  }
}

function sampleWave() {
  if (analyser && waveBuf && !audio.paused) {
    analyser.getByteTimeDomainData(waveBuf);
  } else if (waveBuf) {
    waveBuf.fill(128);
  }
}

function sampleStereoWave() {
  if (analyserL && analyserR && waveBufL && waveBufR && !audio.paused) {
    analyserL.getByteTimeDomainData(waveBufL);
    analyserR.getByteTimeDomainData(waveBufR);
  } else {
    if (waveBufL) waveBufL.fill(128);
    if (waveBufR) waveBufR.fill(128);
  }
}

function resizeSpecCanvas() {
  const rect = specCanvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const W = Math.floor(rect.width);
  const H = Math.floor(rect.height);
  specCanvas.width = W;
  specCanvas.height = H;
  vizCtx.w = W;
  vizCtx.h = H;
  vizCtx.ctx = specCanvas.getContext('2d', {alpha: false});

  const gap = 2;
  const cellH = Math.max(4, Math.floor(H / 26));
  const step = cellH + gap;
  const rows = Math.max(8, Math.floor(H / step));
  const slotW = W / NUM_BARS;
  const gapX = Math.max(2, Math.floor(W / (NUM_BARS * 5)));
  const barW = Math.max(3, Math.floor((W - gapX * NUM_BARS) / NUM_BARS));
  const padX = Math.floor((slotW - barW) / 2);

  const path = new Path2D();
  for (let r = 1; r <= rows; r++) path.rect(0, H - r * step, W, gap);
  vizCtx.grid = {rows, step, barW, slotW, padX, path};

  for (const id of Object.keys(vizRegistry)) {
    const p = vizRegistry[id];
    if (p && typeof p.resize === 'function') p.resize(vizCtx);
  }
}
window.addEventListener('resize', () => { if (vizOpen) resizeSpecCanvas(); });

function drawSpectrum(ts) {
  if (!vizOpen) { vizRaf = null; return; }
  vizRaf = requestAnimationFrame(drawSpectrum);
  if (ts - lastVizFrame < 33) return; // Cap at ~30 fps for low CPU
  lastVizFrame = ts;

  if (!vizCtx.w || !vizCtx.h || !vizCtx.ctx) return;
  vizCtx.ts = ts;

  const plugin = vizRegistry[vizMode] || vizRegistry.winamp;
  if (plugin) plugin.draw(vizCtx);
}

function toggleVizDrawer() {
  vizOpen = !vizOpen;
  vizDrawer.classList.toggle('open', vizOpen);
  vizDrawer.setAttribute('aria-hidden', vizOpen ? 'false' : 'true');
  npArtBtn.classList.toggle('drawer-open', vizOpen);
  if (vizOpen) {
    ensureAudioAnalyser();
    setTimeout(() => {
      resizeSpecCanvas();
      const active = vizRegistry[vizMode];
      if (active && typeof active.enter === 'function' && vizCtx.ctx && vizCtx.w && vizCtx.h) {
        active.enter(vizCtx);
      }
      if (!vizRaf) vizRaf = requestAnimationFrame(drawSpectrum);
    }, 60);
  } else {
    const active = vizRegistry[vizMode];
    if (active && typeof active.exit === 'function') active.exit(vizCtx);
    if (vizRaf) {
      cancelAnimationFrame(vizRaf);
      vizRaf = null;
    }
  }
}

setVizMode(vizMode);
