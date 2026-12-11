/* --- 11 Low-CPU Atom-Friendly Canvas 2D Visualizers (30 FPS, Zero-Alloc Render Loop) --- */
const NUM_BARS = 48;
const NUM_STARS = 150;
const VIZ_KEY = 'plexcast_viz_mode';
const WINAMP_STYLE_KEY = 'plexcast_winamp_style';
const WINAMP_STYLES = ['Smooth Classic', 'Fire Trail', 'Silver Matrix', 'Neon Horizon'];
let vizMode = localStorage.getItem(VIZ_KEY) || 'winamp';
let winampStyle = Number(localStorage.getItem(WINAMP_STYLE_KEY) || 0) % WINAMP_STYLES.length;
let audioCtx = null;
let analyser = null;
let freqBuf = null;
let waveBuf = null;
let specLUT = null;
let barValues = new Uint16Array(NUM_BARS);
let vizOpen = false;
let vizRaf = null;
let lastVizFrame = 0;
let peakCaps = new Float32Array(NUM_BARS);
let specCtx = null;
let barGradient = null;
let fireGradient = null;
let silverGradient = null;
let horizonBarGrad = null;
let horizonRefGrad = null;
let matrixBgCanvas = null;
let horizonBgCanvas = null;
let horizonRipplePath = null;
let mirrorGradient = null;
let gridPath = null;
let scopeGridPath = null;
let vuDialCanvas = null;
let outrunBgCanvas = null;
let outrunVGridPath = null;
let radarGridPath = null;
let vuSmoothL = 0;
let vuSmoothR = 0;

// Terrain (Joy Division) ring buffer: 18 rows x 24 points + smooth blue->gray ramp
const TERRAIN_ROWS = 18;
const TERRAIN_COLS = 24;
const terrainBuf = new Uint8Array(TERRAIN_ROWS * TERRAIN_COLS);
const terrainColors = [];
for (let r = 0; r < TERRAIN_ROWS; r++) {
  const depth = (r + 1) / TERRAIN_ROWS; // 0 = far back, 1 = front
  // Front 8 rows fade smoothly from vibrant cyan-blue into cool silver-gray toward back
  const blueWeight = Math.max(0, Math.min(1, (r - (TERRAIN_ROWS - 9)) / 8));
  const cr = Math.round(150 * (1 - blueWeight) + 0 * blueWeight);
  const cg = Math.round(162 * (1 - blueWeight) + 212 * blueWeight);
  const cb = Math.round(176 * (1 - blueWeight) + 255 * blueWeight);
  const alpha = (0.24 + depth * 0.76).toFixed(2);
  terrainColors.push(`rgba(${cr},${cg},${cb},${alpha})`);
}
let terrainHead = 0;
let terrainTick = 0;

// Radar Sweep state
let radarAngle = 0;

// Water Ripples pool (14 pre-allocated rings, zero GC)
const MAX_RIPPLES = 14;
const ripX = new Float32Array(MAX_RIPPLES);
const ripY = new Float32Array(MAX_RIPPLES);
const ripR = new Float32Array(MAX_RIPPLES);
const ripMax = new Float32Array(MAX_RIPPLES);
const ripLife = new Float32Array(MAX_RIPPLES);
const ripHue = new Uint8Array(MAX_RIPPLES);
let ripSlot = 0;
let bassAvg = 40;
let lastBeatAt = 0;

// Outrun Synthwave scroll phase
let outrunPhase = 0;
let specRows = 26;
let specStep = 8;
let specBarW = 8;
let specSlotW = 10;
let specPadX = 1;

// Precomputed Radial (cos, sin) LUT + Warp Starfield TypedArrays
const radialCos = new Float32Array(NUM_BARS);
const radialSin = new Float32Array(NUM_BARS);
for (let i = 0; i < NUM_BARS; i++) {
  const ang = (i / NUM_BARS) * Math.PI * 2 - Math.PI / 2;
  radialCos[i] = Math.cos(ang);
  radialSin[i] = Math.sin(ang);
}
const starX = new Float32Array(NUM_STARS);
const starY = new Float32Array(NUM_STARS);
const starZ = new Float32Array(NUM_STARS);
const starColor = new Uint8Array(NUM_STARS);
const starPx = new Float32Array(NUM_STARS);
const starPy = new Float32Array(NUM_STARS);
const starSx = new Float32Array(NUM_STARS);
const starSy = new Float32Array(NUM_STARS);
const starVis = new Uint8Array(NUM_STARS);
// Bucket 0: theme-blue (70%); buckets 1-6: full spectrum red-to-blue (30%)
const WARP_COLORS = ['#00d4ff', '#ff3b30', '#ff9500', '#ffd60a', '#30d158', '#00e5ff', '#3b82f6'];
function pickWarpColor() {
  return Math.random() < 0.30 ? 1 + ((Math.random() * (WARP_COLORS.length - 1)) | 0) : 0;
}
for (let i = 0; i < NUM_STARS; i++) {
  starX[i] = (Math.random() - 0.5) * 2;
  starY[i] = (Math.random() - 0.5) * 2;
  starZ[i] = Math.random();
  starColor[i] = pickWarpColor();
}

function onSpecCanvasTap() {
  if (vizMode !== 'winamp') return;
  winampStyle = (winampStyle + 1) % WINAMP_STYLES.length;
  localStorage.setItem(WINAMP_STYLE_KEY, String(winampStyle));
  if (specCtx && specCanvas.width && specCanvas.height) {
    specCtx.fillStyle = '#05070b';
    specCtx.fillRect(0, 0, specCanvas.width, specCanvas.height);
  }
  showToast('Winamp Style: ' + WINAMP_STYLES[winampStyle]);
}

function setVizMode(mode) {
  vizMode = mode;
  localStorage.setItem(VIZ_KEY, mode);
  document.querySelectorAll('#vizPills .viz-pill').forEach(b => b.classList.toggle('active', b.dataset.viz === mode));
  if (specCtx && specCanvas.width && specCanvas.height) {
    specCtx.fillStyle = '#05070b';
    specCtx.fillRect(0, 0, specCanvas.width, specCanvas.height);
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
    } catch {}
  }
  if (audioCtx && audioCtx.state === 'suspended') {
    audioCtx.resume().catch(() => {});
  }
}

function buildVuDialCanvas(W, H) {
  const off = document.createElement('canvas');
  off.width = W;
  off.height = H;
  const c = off.getContext('2d');
  c.fillStyle = '#05070b';
  c.fillRect(0, 0, W, H);

  const halfW = W / 2;
  const pad = Math.min(22, W * 0.025);
  const labels = ['L', 'R'];
  const dbMarks = ['-20', '-10', '-7', '-5', '-3', '0', '+3'];

  for (let m = 0; m < 2; m++) {
    const gx = m * halfW + pad;
    const gw = halfW - pad * 1.5;
    const gy = pad;
    const gh = H - pad * 2;
    const cx = gx + gw / 2;
    const cy = gy + gh * 0.88;
    const r = Math.min(gw * 0.44, gh * 0.76);

    // Warm retro hi-fi meter face
    const bg = c.createRadialGradient(cx, cy - r * 0.4, r * 0.1, cx, cy, r * 1.25);
    bg.addColorStop(0, '#13263d');
    bg.addColorStop(1, '#09111d');
    c.fillStyle = bg;
    c.strokeStyle = 'rgba(0,212,255,0.28)';
    c.lineWidth = 2;
    c.beginPath();
    c.roundRect(gx, gy, gw, gh, 16);
    c.fill();
    c.stroke();

    // Arc scale (-135 deg to -45 deg)
    const aStart = -Math.PI * 0.78;
    const aEnd = -Math.PI * 0.22;
    const aRed = aStart + (aEnd - aStart) * 0.76;

    c.lineWidth = 4;
    c.strokeStyle = '#00d4ff';
    c.beginPath();
    c.arc(cx, cy, r, aStart, aRed);
    c.stroke();

    c.strokeStyle = '#ef4444';
    c.beginPath();
    c.arc(cx, cy, r, aRed, aEnd);
    c.stroke();

    // Ticks & dB labels
    c.font = '700 12px Inter, system-ui, sans-serif';
    c.textAlign = 'center';
    c.textBaseline = 'middle';
    for (let k = 0; k < dbMarks.length; k++) {
      const frac = k / (dbMarks.length - 1);
      const ang = aStart + (aEnd - aStart) * frac;
      const isRed = frac >= 0.76;
      c.strokeStyle = isRed ? '#ef4444' : '#94a3b8';
      c.lineWidth = 2;
      c.beginPath();
      c.moveTo(cx + Math.cos(ang) * (r - 10), cy + Math.sin(ang) * (r - 10));
      c.lineTo(cx + Math.cos(ang) * (r + 4), cy + Math.sin(ang) * (r + 4));
      c.stroke();
      c.fillStyle = isRed ? '#f87171' : '#cbd5e1';
      c.fillText(dbMarks[k], cx + Math.cos(ang) * (r - 24), cy + Math.sin(ang) * (r - 24));
    }

    c.fillStyle = '#00d4ff';
    c.font = '800 15px Inter, system-ui, sans-serif';
    c.fillText('VU · ' + labels[m], cx, gy + gh * 0.42);
  }
  vuDialCanvas = off;
}

function buildOutrunAssets(W, H) {
  const off = document.createElement('canvas');
  off.width = W;
  off.height = H;
  const c = off.getContext('2d');
  const horizonY = Math.floor(H * 0.50);

  // Twilight synthwave sky gradient
  const sky = c.createLinearGradient(0, 0, 0, horizonY);
  sky.addColorStop(0, '#090316');
  sky.addColorStop(0.55, '#2b0a4e');
  sky.addColorStop(1, '#9d174d');
  c.fillStyle = sky;
  c.fillRect(0, 0, W, horizonY);

  // Dark floor below horizon
  const floor = c.createLinearGradient(0, horizonY, 0, H);
  floor.addColorStop(0, '#1a062b');
  floor.addColorStop(1, '#05020a');
  c.fillStyle = floor;
  c.fillRect(0, horizonY, W, H - horizonY);

  // Iconic horizontal-striped retro sun clipped above horizon
  const sunR = Math.min(W, H) * 0.23;
  const sunX = W * 0.5;
  const sunY = horizonY - sunR * 0.18;
  c.save();
  c.beginPath();
  c.rect(0, 0, W, horizonY);
  c.clip();
  const sunGrad = c.createLinearGradient(sunX, sunY - sunR, sunX, sunY + sunR);
  sunGrad.addColorStop(0, '#fde047');
  sunGrad.addColorStop(0.55, '#fb7185');
  sunGrad.addColorStop(1, '#c026d3');
  c.fillStyle = sunGrad;
  c.beginPath();
  c.arc(sunX, sunY, sunR, 0, Math.PI * 2);
  c.fill();
  // Cut retro horizontal sunset scanlines into lower half of sun
  c.fillStyle = '#4c0b3a';
  for (let s = 0; s < 6; s++) {
    const sy = sunY + sunR * (0.08 + s * 0.14);
    const sh = 2 + s * 1.4;
    c.fillRect(sunX - sunR - 2, sy, sunR * 2 + 4, sh);
  }
  c.restore();
  outrunBgCanvas = off;

  // Precomputed converging vertical perspective grid lines
  outrunVGridPath = new Path2D();
  const lines = 14;
  for (let i = 0; i <= lines; i++) {
    const bx = ((i / lines) * 2.4 - 0.7) * W;
    outrunVGridPath.moveTo(W * 0.5, horizonY);
    outrunVGridPath.lineTo(bx, H);
  }

  // Precomputed circular radar rings + crosshair
  radarGridPath = new Path2D();
  const rcx = W * 0.5, rcy = H * 0.5, maxR = Math.min(W, H) * 0.45;
  for (let k = 1; k <= 4; k++) {
    const rr = (maxR * k) / 4;
    radarGridPath.moveTo(rcx + rr, rcy);
    radarGridPath.arc(rcx, rcy, rr, 0, Math.PI * 2);
  }
  radarGridPath.moveTo(rcx - maxR, rcy); radarGridPath.lineTo(rcx + maxR, rcy);
  radarGridPath.moveTo(rcx, rcy - maxR); radarGridPath.lineTo(rcx, rcy + maxR);
}

function resizeSpecCanvas() {
  const rect = specCanvas.getBoundingClientRect();
  if (!rect.width || !rect.height) return;
  const W = Math.floor(rect.width);
  const H = Math.floor(rect.height);
  specCanvas.width = W;
  specCanvas.height = H;
  specCtx = specCanvas.getContext('2d', {alpha: false});

  const gap = 2;
  const cellH = Math.max(4, Math.floor(H / 26));
  specStep = cellH + gap;
  specRows = Math.max(8, Math.floor(H / specStep));
  const gridH = specRows * specStep;
  const yTop = H - gridH;

  specSlotW = W / NUM_BARS;
  const gapX = Math.max(2, Math.floor(W / (NUM_BARS * 5)));
  specBarW = Math.max(3, Math.floor((W - gapX * NUM_BARS) / NUM_BARS));
  specPadX = Math.floor((specSlotW - specBarW) / 2);

  // Style 0: Smooth continuous Winamp gradient (green ends by ~40% -> yellow -> orange -> red)
  barGradient = specCtx.createLinearGradient(0, yTop, 0, H);
  barGradient.addColorStop(0.00, '#ef3030');
  barGradient.addColorStop(0.22, '#f97316');
  barGradient.addColorStop(0.42, '#fad71e');
  barGradient.addColorStop(0.62, '#37e150');
  barGradient.addColorStop(1.00, '#16c85f');

  // Style 1: Fire Trail gradient (deep ember red base -> orange -> yellow tips)
  fireGradient = specCtx.createLinearGradient(0, yTop, 0, H);
  fireGradient.addColorStop(0.00, '#fffa8c');
  fireGradient.addColorStop(0.28, '#fabe14');
  fireGradient.addColorStop(0.65, '#eb550a');
  fireGradient.addColorStop(1.00, '#b9120c');

  // Style 2: Silver Matrix gradient + pre-rendered dim unlit LED column background
  silverGradient = specCtx.createLinearGradient(0, yTop, 0, H);
  silverGradient.addColorStop(0.00, '#ffffff');
  silverGradient.addColorStop(1.00, '#a8b3c2');
  const mOff = document.createElement('canvas');
  mOff.width = W; mOff.height = H;
  const mc = mOff.getContext('2d');
  mc.fillStyle = '#06080c';
  mc.fillRect(0, 0, W, H);
  mc.fillStyle = '#1a1e26';
  for (let i = 0; i < NUM_BARS; i++) {
    mc.fillRect(((i * specSlotW) | 0) + specPadX, yTop, specBarW, gridH);
  }
  mc.fillStyle = '#06080c';
  for (let r = 1; r <= specRows; r++) mc.fillRect(0, H - r * specStep, W, gap);
  matrixBgCanvas = mOff;

  // Style 3: Neon Horizon starry twilight background + upper/reflection gradients + water ripple lines
  const hor = Math.floor(H * 0.62);
  const hOff = document.createElement('canvas');
  hOff.width = W; hOff.height = H;
  const hc = hOff.getContext('2d');
  const hSky = hc.createLinearGradient(0, 0, 0, hor);
  hSky.addColorStop(0.00, '#100c2a');
  hSky.addColorStop(0.65, '#261c56');
  hSky.addColorStop(1.00, '#3e367a');
  hc.fillStyle = hSky;
  hc.fillRect(0, 0, W, hor);
  const hWater = hc.createLinearGradient(0, hor, 0, H);
  hWater.addColorStop(0.00, '#18203a');
  hWater.addColorStop(1.00, '#0a0c18');
  hc.fillStyle = hWater;
  hc.fillRect(0, hor, W, H - hor);
  hc.fillStyle = 'rgba(200, 215, 255, 0.55)';
  for (let s = 0; s < 85; s++) {
    const sx = ((s * 97 + 31) % W);
    const sy = ((s * 53 + 17) % Math.max(10, hor - 10));
    hc.fillRect(sx, sy, 2, 2);
  }
  hc.fillStyle = 'rgba(120, 210, 255, 0.75)';
  hc.fillRect(0, hor, W, 1);
  horizonBgCanvas = hOff;

  horizonBarGrad = specCtx.createLinearGradient(0, 10, 0, hor);
  horizonBarGrad.addColorStop(0.00, '#f43f9e');
  horizonBarGrad.addColorStop(0.32, '#4ade80');
  horizonBarGrad.addColorStop(0.65, '#22d3ee');
  horizonBarGrad.addColorStop(1.00, '#3898ff');

  horizonRefGrad = specCtx.createLinearGradient(0, hor, 0, H);
  horizonRefGrad.addColorStop(0.00, 'rgba(56, 152, 255, 0.45)');
  horizonRefGrad.addColorStop(0.45, 'rgba(34, 211, 238, 0.25)');
  horizonRefGrad.addColorStop(1.00, 'rgba(244, 63, 158, 0.05)');

  horizonRipplePath = new Path2D();
  for (let ry = hor + 2; ry < H; ry += 3) horizonRipplePath.rect(0, ry, W, 1);

  // Symmetrical Mirror gradient (cyan outer -> emerald center -> cyan outer)
  mirrorGradient = specCtx.createLinearGradient(0, 0, 0, H);
  mirrorGradient.addColorStop(0, '#00d4ff');
  mirrorGradient.addColorStop(0.5, '#1ed760');
  mirrorGradient.addColorStop(1, '#00d4ff');

  // Precomputed full-width horizontal LED brick gaps
  gridPath = new Path2D();
  for (let r = 1; r <= specRows; r++) gridPath.rect(0, H - r * specStep, W, gap);

  // Precomputed CRT Oscilloscope phosphor grid
  scopeGridPath = new Path2D();
  for (let gx = 1; gx < 10; gx++) {
    const x = Math.floor((W * gx) / 10);
    scopeGridPath.moveTo(x, 0);
    scopeGridPath.lineTo(x, H);
  }
  for (let gy = 1; gy < 6; gy++) {
    const y = Math.floor((H * gy) / 6);
    scopeGridPath.moveTo(0, y);
    scopeGridPath.lineTo(W, y);
  }

  buildVuDialCanvas(W, H);
  buildOutrunAssets(W, H);
}
window.addEventListener('resize', () => { if (vizOpen) resizeSpecCanvas(); });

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

function drawWinamp(W, H) {
  sampleFreqBars();

  if (winampStyle === 1) {
    // Style 1: Fire Trail (2 draw calls: translucent fade + batched fire bars)
    specCtx.fillStyle = 'rgba(6, 8, 12, 0.28)';
    specCtx.fillRect(0, 0, W, H);
    specCtx.fillStyle = fireGradient;
    specCtx.beginPath();
    const maxH = H - 8;
    for (let i = 0; i < NUM_BARS; i++) {
      const hPx = (barValues[i] * maxH) >> 8;
      if (hPx > 0) specCtx.rect(((i * specSlotW) | 0) + specPadX, H - hPx, specBarW, hPx);
    }
    specCtx.fill();
    return;
  }

  if (winampStyle === 2) {
    // Style 2: Silver Matrix (3 draw calls: unlit matrix bg + silver bars + brick grid)
    if (matrixBgCanvas) specCtx.drawImage(matrixBgCanvas, 0, 0);
    specCtx.fillStyle = silverGradient;
    specCtx.beginPath();
    for (let i = 0; i < NUM_BARS; i++) {
      let cells = (barValues[i] * (specRows + 1)) >> 8;
      if (cells > specRows) cells = specRows;
      if (cells > 0) {
        const hPx = cells * specStep;
        specCtx.rect(((i * specSlotW) | 0) + specPadX, H - hPx, specBarW, hPx);
      }
    }
    specCtx.fill();
    specCtx.fillStyle = '#06080c';
    specCtx.fill(gridPath);
    return;
  }

  if (winampStyle === 3) {
    // Style 3: Neon Horizon Reflection (4 draw calls: starry sky + upper bars + reflection + water lines)
    if (horizonBgCanvas) specCtx.drawImage(horizonBgCanvas, 0, 0);
    const hor = Math.floor(H * 0.62);
    const maxUp = hor - 12;

    specCtx.fillStyle = horizonBarGrad;
    specCtx.beginPath();
    for (let i = 0; i < NUM_BARS; i++) {
      const u = (i / (NUM_BARS - 1)) * 2 - 1;
      const taper = 1 - u * u * 0.45;
      const hUp = ((barValues[i] * maxUp * taper) | 0) >> 8;
      if (hUp > 0) specCtx.rect(((i * specSlotW) | 0) + specPadX, hor - hUp, specBarW, hUp);
    }
    specCtx.fill();

    specCtx.fillStyle = horizonRefGrad;
    specCtx.beginPath();
    for (let i = 0; i < NUM_BARS; i++) {
      const u = (i / (NUM_BARS - 1)) * 2 - 1;
      const taper = 1 - u * u * 0.45;
      const hRef = ((barValues[i] * (H - hor) * 0.85 * taper) | 0) >> 8;
      if (hRef > 0) specCtx.rect(((i * specSlotW) | 0) + specPadX, hor + 1, specBarW, hRef);
    }
    specCtx.fill();

    specCtx.fillStyle = 'rgba(10, 14, 28, 0.52)';
    specCtx.fill(horizonRipplePath);
    return;
  }

  // Style 0: Smooth Classic Winamp (green ending by 40% -> yellow -> orange -> red)
  specCtx.fillStyle = '#05070b';
  specCtx.fillRect(0, 0, W, H);

  specCtx.fillStyle = barGradient;
  specCtx.beginPath();
  for (let i = 0; i < NUM_BARS; i++) {
    let cells = (barValues[i] * (specRows + 1)) >> 8;
    if (cells > specRows) cells = specRows;
    if (cells > peakCaps[i]) peakCaps[i] = cells;
    else peakCaps[i] = peakCaps[i] > 0.35 ? peakCaps[i] - 0.35 : 0;
    if (cells > 0) {
      const hPx = cells * specStep;
      specCtx.rect(((i * specSlotW) | 0) + specPadX, H - hPx, specBarW, hPx);
    }
  }
  specCtx.fill();

  specCtx.fillStyle = '#05070b';
  specCtx.fill(gridPath);

  specCtx.fillStyle = '#e2f8ff';
  specCtx.beginPath();
  for (let i = 0; i < NUM_BARS; i++) {
    const p = peakCaps[i] | 0;
    if (p >= 1) {
      const py = H - p * specStep - 2;
      specCtx.rect(((i * specSlotW) | 0) + specPadX, py > 0 ? py : 0, specBarW, 2);
    }
  }
  specCtx.fill();
}

function drawScope(W, H) {
  sampleWave();
  specCtx.fillStyle = '#05070b';
  specCtx.fillRect(0, 0, W, H);

  specCtx.strokeStyle = 'rgba(0, 212, 255, 0.12)';
  specCtx.lineWidth = 1;
  specCtx.stroke(scopeGridPath);

  if (!waveBuf) return;
  const pts = 256;
  const stepX = W / (pts - 1);
  const stride = Math.max(1, (waveBuf.length / pts) | 0);
  const midY = H * 0.5;
  const amp = H * 0.44;

  specCtx.strokeStyle = '#1ed760';
  specCtx.lineWidth = 2.5;
  specCtx.beginPath();
  for (let i = 0; i < pts; i++) {
    const v = (waveBuf[i * stride] - 128) / 128;
    const x = i * stepX;
    const y = midY + v * amp;
    if (i === 0) specCtx.moveTo(x, y);
    else specCtx.lineTo(x, y);
  }
  specCtx.stroke();
}

function drawVu(W, H) {
  sampleWave();
  if (vuDialCanvas) specCtx.drawImage(vuDialCanvas, 0, 0);
  else { specCtx.fillStyle = '#05070b'; specCtx.fillRect(0, 0, W, H); }

  let sumL = 0, sumR = 0;
  if (waveBuf) {
    const half = waveBuf.length >> 1;
    for (let i = 0; i < half; i += 4) {
      const a = (waveBuf[i] - 128) / 128;
      const b = (waveBuf[half + i] - 128) / 128;
      sumL += a * a;
      sumR += b * b;
    }
    const n = half >> 2;
    const rmsL = Math.min(1, Math.sqrt(sumL / n) * 2.4);
    const rmsR = Math.min(1, Math.sqrt(sumR / n) * 2.4);
    vuSmoothL = rmsL > vuSmoothL ? vuSmoothL * 0.45 + rmsL * 0.55 : vuSmoothL * 0.84 + rmsL * 0.16;
    vuSmoothR = rmsR > vuSmoothR ? vuSmoothR * 0.45 + rmsR * 0.55 : vuSmoothR * 0.84 + rmsR * 0.16;
  }

  const halfW = W / 2;
  const pad = Math.min(22, W * 0.025);
  const vals = [vuSmoothL, vuSmoothR];
  const aStart = -Math.PI * 0.78;
  const aEnd = -Math.PI * 0.22;

  for (let m = 0; m < 2; m++) {
    const gx = m * halfW + pad;
    const gw = halfW - pad * 1.5;
    const gy = pad;
    const gh = H - pad * 2;
    const cx = gx + gw / 2;
    const cy = gy + gh * 0.88;
    const r = Math.min(gw * 0.44, gh * 0.76);
    const ang = aStart + (aEnd - aStart) * vals[m];

    specCtx.strokeStyle = vals[m] > 0.78 ? '#ef4444' : '#f8fafc';
    specCtx.lineWidth = 3;
    specCtx.beginPath();
    specCtx.moveTo(cx, cy);
    specCtx.lineTo(cx + Math.cos(ang) * (r + 2), cy + Math.sin(ang) * (r + 2));
    specCtx.stroke();

    specCtx.fillStyle = '#00d4ff';
    specCtx.beginPath();
    specCtx.arc(cx, cy, 7, 0, Math.PI * 2);
    specCtx.fill();

    // Clip LED indicator
    specCtx.fillStyle = vals[m] > 0.80 ? '#ef4444' : 'rgba(239,68,68,0.18)';
    specCtx.beginPath();
    specCtx.arc(gx + gw - 20, gy + 20, 6, 0, Math.PI * 2);
    specCtx.fill();
  }
}

function drawMirror(W, H) {
  sampleFreqBars();
  specCtx.fillStyle = '#05070b';
  specCtx.fillRect(0, 0, W, H);

  const midY = H >> 1;
  const maxHalf = midY - 10;

  specCtx.fillStyle = mirrorGradient;
  specCtx.beginPath();
  for (let i = 0; i < NUM_BARS; i++) {
    const h = (barValues[i] * maxHalf) >> 8;
    if (h > 0) {
      const x = ((i * specSlotW) | 0) + specPadX;
      specCtx.rect(x, midY - h, specBarW, h * 2);
    }
  }
  specCtx.fill();

  specCtx.fillStyle = 'rgba(0, 212, 255, 0.35)';
  specCtx.fillRect(0, midY - 1, W, 2);
}

function drawRadial(W, H) {
  sampleFreqBars();
  specCtx.fillStyle = '#05070b';
  specCtx.fillRect(0, 0, W, H);

  const cx = W * 0.5;
  const cy = H * 0.5;
  const bass = (barValues[0] + barValues[1] + barValues[2] + barValues[3]) >> 2;
  const baseR = Math.min(W, H) * 0.21 + (bass * 0.08);
  const maxExt = Math.min(W, H) * 0.26;

  // Inner pulsing halo ring
  specCtx.strokeStyle = 'rgba(0, 212, 255, 0.65)';
  specCtx.lineWidth = 3;
  specCtx.beginPath();
  specCtx.arc(cx, cy, baseR - 4, 0, Math.PI * 2);
  specCtx.stroke();

  // All 48 radial bars in 1 batched stroke call
  specCtx.strokeStyle = '#1ed760';
  specCtx.lineWidth = Math.max(3, Math.floor((Math.min(W, H) * 0.015)));
  specCtx.lineCap = 'round';
  specCtx.beginPath();
  for (let i = 0; i < NUM_BARS; i++) {
    const ext = (barValues[i] * maxExt) / 255;
    const c = radialCos[i];
    const s = radialSin[i];
    specCtx.moveTo(cx + c * baseR, cy + s * baseR);
    specCtx.lineTo(cx + c * (baseR + Math.max(4, ext)), cy + s * (baseR + Math.max(4, ext)));
  }
  specCtx.stroke();
}

function drawWarp(W, H) {
  sampleFreqBars();
  // Slight trail fade for smooth motion blur feel
  specCtx.fillStyle = 'rgba(5, 7, 11, 0.42)';
  specCtx.fillRect(0, 0, W, H);

  const cx = W * 0.5;
  const cy = H * 0.5;
  const bass = (barValues[0] + barValues[1] + barValues[2] + barValues[3]) >> 2;
  const speed = 0.010 + (bass / 255) * 0.055;

  const heightened = bass > 175;
  specCtx.lineWidth = 2;

  for (let i = 0; i < NUM_STARS; i++) {
    const prevZ = starZ[i];
    let z = prevZ - speed;
    if (z <= 0.02) {
      starX[i] = (Math.random() - 0.5) * 2;
      starY[i] = (Math.random() - 0.5) * 2;
      starZ[i] = 1.0;
      starColor[i] = pickWarpColor();
      starVis[i] = 0;
      continue;
    }
    starZ[i] = z;
    const sx = cx + (starX[i] / z) * cx;
    const sy = cy + (starY[i] / z) * cy;
    if (sx >= 0 && sx <= W && sy >= 0 && sy <= H) {
      starPx[i] = cx + (starX[i] / prevZ) * cx;
      starPy[i] = cy + (starY[i] / prevZ) * cy;
      starSx[i] = sx;
      starSy[i] = sy;
      starVis[i] = 1;
    } else {
      starVis[i] = 0;
    }
  }

  if (!heightened) {
    specCtx.strokeStyle = '#e2f8ff';
    specCtx.beginPath();
    for (let i = 0; i < NUM_STARS; i++) {
      if (!starVis[i]) continue;
      specCtx.moveTo(starPx[i], starPy[i]);
      specCtx.lineTo(starSx[i], starSy[i]);
    }
    specCtx.stroke();
  } else {
    for (let c = 0; c < WARP_COLORS.length; c++) {
      specCtx.strokeStyle = WARP_COLORS[c];
      specCtx.beginPath();
      let any = false;
      for (let i = 0; i < NUM_STARS; i++) {
        if (!starVis[i] || starColor[i] !== c) continue;
        specCtx.moveTo(starPx[i], starPy[i]);
        specCtx.lineTo(starSx[i], starSy[i]);
        any = true;
      }
      if (any) specCtx.stroke();
    }
  }
}

function drawXY(W, H) {
  sampleWave();
  specCtx.fillStyle = 'rgba(5, 7, 11, 0.30)';
  specCtx.fillRect(0, 0, W, H);

  if (!waveBuf) return;
  const cx = W * 0.5;
  const cy = H * 0.5;
  const scale = Math.min(W, H) * 0.44;
  const offset = 18;
  const len = Math.min(512, waveBuf.length - offset);

  specCtx.strokeStyle = '#1ed760';
  specCtx.lineWidth = 2;
  specCtx.beginPath();
  for (let i = 0; i < len; i += 2) {
    const x = cx + ((waveBuf[i] - 128) / 128) * scale;
    const y = cy + ((waveBuf[i + offset] - 128) / 128) * scale;
    if (i === 0) specCtx.moveTo(x, y);
    else specCtx.lineTo(x, y);
  }
  specCtx.stroke();
}

function drawTerrain(W, H) {
  sampleFreqBars();
  // Push a fresh 24-point downsampled FFT row into the ring buffer every 2nd frame (~15 Hz scroll)
  if ((++terrainTick & 1) === 0) {
    terrainHead = (terrainHead + 1) % TERRAIN_ROWS;
    const base = terrainHead * TERRAIN_COLS;
    for (let c = 0; c < TERRAIN_COLS; c++) {
      const i0 = c * 2;
      terrainBuf[base + c] = Math.max(barValues[i0], barValues[i0 + 1]);
    }
  }

  specCtx.fillStyle = '#05070b';
  specCtx.fillRect(0, 0, W, H);

  const cx = W * 0.5;
  const topY = H * 0.14;
  const botY = H * 0.94;
  specCtx.lineWidth = 2;

  // Draw oldest (back) to newest (front) so foreground ridges cleanly occlude background ridges
  for (let r = 0; r < TERRAIN_ROWS; r++) {
    const depth = (r + 1) / TERRAIN_ROWS; // 0 = far, 1 = near
    const rowIdx = (terrainHead + 1 + r) % TERRAIN_ROWS;
    const base = rowIdx * TERRAIN_COLS;
    const persp = 0.42 + depth * 0.58;
    const rowW = W * 0.92 * persp;
    const leftX = cx - rowW * 0.5;
    const stepX = rowW / (TERRAIN_COLS - 1);
    const yBase = topY + Math.pow(depth, 1.35) * (botY - topY);
    const amp = (H * 0.40) * (0.45 + depth * 0.55);

    specCtx.beginPath();
    specCtx.moveTo(leftX, yBase + 18);
    for (let c = 0; c < TERRAIN_COLS; c++) {
      const val = terrainBuf[base + c] / 255;
      // Bell-curve edge taper like Joy Division's Unknown Pleasures
      const u = (c / (TERRAIN_COLS - 1)) * 2 - 1;
      const taper = Math.max(0.08, 1 - u * u * 0.70);
      specCtx.lineTo(leftX + c * stepX, yBase - val * taper * amp);
    }
    specCtx.lineTo(leftX + rowW, yBase + 18);
    specCtx.closePath();
    specCtx.fillStyle = '#05070b';
    specCtx.fill();

    specCtx.strokeStyle = terrainColors[r];
    specCtx.stroke();
  }
}

function drawRadar(W, H) {
  sampleFreqBars();
  // Slow phosphor decay so older sweep angles remain visible as a circular heatmap
  specCtx.fillStyle = 'rgba(5, 7, 11, 0.045)';
  specCtx.fillRect(0, 0, W, H);

  const cx = W * 0.5;
  const cy = H * 0.5;
  const maxR = Math.min(W, H) * 0.45;

  specCtx.strokeStyle = 'rgba(30, 215, 96, 0.16)';
  specCtx.lineWidth = 1;
  specCtx.stroke(radarGridPath);

  radarAngle = (radarAngle + 0.045) % (Math.PI * 2);
  const cos = Math.cos(radarAngle);
  const sin = Math.sin(radarAngle);
  const segs = 16;
  const segLen = maxR / segs;

  // Stamp 16 frequency-colored segments along the current sweep angle
  specCtx.lineWidth = 4;
  for (let s = 0; s < segs; s++) {
    const val = barValues[s * 3];
    if (val < 22) continue;
    const r0 = s * segLen;
    const r1 = (s + 1) * segLen - 1;
    if (val > 190) specCtx.strokeStyle = '#ef4444';
    else if (val > 125) specCtx.strokeStyle = '#facc15';
    else if (val > 65) specCtx.strokeStyle = '#1ed760';
    else specCtx.strokeStyle = '#00d4ff';
    specCtx.beginPath();
    specCtx.moveTo(cx + cos * r0, cy + sin * r0);
    specCtx.lineTo(cx + cos * r1, cy + sin * r1);
    specCtx.stroke();
  }

  // Crisp leading sweep beam
  specCtx.strokeStyle = 'rgba(226, 248, 255, 0.75)';
  specCtx.lineWidth = 2;
  specCtx.beginPath();
  specCtx.moveTo(cx, cy);
  specCtx.lineTo(cx + cos * maxR, cy + sin * maxR);
  specCtx.stroke();
}

function drawRipples(W, H, ts) {
  sampleFreqBars();
  specCtx.fillStyle = 'rgba(5, 7, 11, 0.24)';
  specCtx.fillRect(0, 0, W, H);

  const bass = (barValues[0] + barValues[1] + barValues[2] + barValues[3]) >> 2;
  const snare = (barValues[14] + barValues[18] + barValues[22] + barValues[26]) >> 2;
  const energy = Math.max(bass, snare);
  bassAvg = bassAvg * 0.90 + energy * 0.10;

  const thresh = Math.min(205, Math.max(55, bassAvg * 1.10));
  const beatHit = energy > thresh && (ts - lastBeatAt) > 150;
  const steadyPulse = energy > 35 && (ts - lastBeatAt) > 650;

  if (!audio.paused && (beatHit || steadyPulse)) {
    lastBeatAt = ts;
    const s = ripSlot;
    ripSlot = (ripSlot + 1) % MAX_RIPPLES;
    ripX[s] = W * (0.16 + Math.random() * 0.68);
    ripY[s] = H * (0.16 + Math.random() * 0.68);
    ripR[s] = 6;
    ripMax[s] = Math.min(W, H) * (0.26 + (energy / 255) * 0.36);
    ripLife[s] = 1.0;
    ripHue[s] = snare > bass ? 1 : 0; // 0 = cyan (kick), 1 = emerald (snare/vocal)
  }

  for (let i = 0; i < MAX_RIPPLES; i++) {
    if (ripLife[i] <= 0.01) continue;
    ripLife[i] -= 0.022;
    ripR[i] += (ripMax[i] - ripR[i]) * 0.085 + 2.2;
    const a = Math.max(0, ripLife[i]);
    specCtx.strokeStyle = ripHue[i] ? `rgba(30, 215, 96, ${a.toFixed(2)})` : `rgba(0, 212, 255, ${a.toFixed(2)})`;
    specCtx.lineWidth = 1 + a * 3.5;
    specCtx.beginPath();
    specCtx.arc(ripX[i], ripY[i], ripR[i], 0, Math.PI * 2);
    specCtx.stroke();
  }
}

function drawOutrun(W, H) {
  sampleFreqBars();
  // 1 drawImage call for pre-rendered twilight sky + striped retro sun
  if (outrunBgCanvas) specCtx.drawImage(outrunBgCanvas, 0, 0);
  else { specCtx.fillStyle = '#090316'; specCtx.fillRect(0, 0, W, H); }

  const horizonY = Math.floor(H * 0.50);
  const gridH = H - horizonY;
  const bass = (barValues[0] + barValues[1] + barValues[2] + barValues[3]) >> 2;
  outrunPhase = (outrunPhase + 0.016 + (bass / 255) * 0.045) % 1;

  // Converging vertical grid lines (1 stroke call)
  specCtx.strokeStyle = 'rgba(236, 72, 153, 0.58)';
  specCtx.lineWidth = 1.5;
  specCtx.stroke(outrunVGridPath);

  // Scrolling quadratic horizontal perspective lines (1 batched stroke call)
  specCtx.strokeStyle = 'rgba(0, 212, 255, 0.65)';
  specCtx.beginPath();
  const hLines = 9;
  for (let i = 0; i < hLines; i++) {
    const t = (i + outrunPhase) / hLines;
    const y = horizonY + t * t * gridH;
    specCtx.moveTo(0, y);
    specCtx.lineTo(W, y);
  }
  specCtx.stroke();

  // Mirrored wireframe mountains flanking the center road along the horizon
  const pts = 24;
  const stepX = W / (pts - 1);
  const maxMt = horizonY * 0.62;
  specCtx.beginPath();
  specCtx.moveTo(0, horizonY);
  for (let i = 0; i < pts; i++) {
    // Distance from center (0 in center road, 1 at outer edges)
    const dist = Math.abs((i / (pts - 1)) * 2 - 1);
    const mask = dist < 0.22 ? 0 : Math.pow((dist - 0.22) / 0.78, 1.15);
    const binIdx = Math.min(NUM_BARS - 1, Math.floor(dist * 32));
    const h = (barValues[binIdx] / 255) * maxMt * mask;
    specCtx.lineTo(i * stepX, horizonY - h);
  }
  specCtx.lineTo(W, horizonY);
  specCtx.closePath();
  specCtx.fillStyle = 'rgba(15, 5, 30, 0.85)';
  specCtx.fill();
  specCtx.strokeStyle = '#00d4ff';
  specCtx.lineWidth = 2;
  specCtx.stroke();
}

function drawSpectrum(ts) {
  if (!vizOpen) { vizRaf = null; return; }
  vizRaf = requestAnimationFrame(drawSpectrum);
  if (ts - lastVizFrame < 33) return; // Cap at ~30 fps for low CPU
  lastVizFrame = ts;

  const W = specCanvas.width;
  const H = specCanvas.height;
  if (!W || !H || !specCtx) return;

  if (vizMode === 'winamp') drawWinamp(W, H);
  else if (vizMode === 'scope') drawScope(W, H);
  else if (vizMode === 'vu') drawVu(W, H);
  else if (vizMode === 'mirror') drawMirror(W, H);
  else if (vizMode === 'radial') drawRadial(W, H);
  else if (vizMode === 'warp') drawWarp(W, H);
  else if (vizMode === 'xy') drawXY(W, H);
  else if (vizMode === 'terrain') drawTerrain(W, H);
  else if (vizMode === 'radar') drawRadar(W, H);
  else if (vizMode === 'ripples') drawRipples(W, H, ts);
  else if (vizMode === 'outrun') drawOutrun(W, H);
}

setVizMode(vizMode);

function toggleVizDrawer() {
  vizOpen = !vizOpen;
  vizDrawer.classList.toggle('open', vizOpen);
  vizDrawer.setAttribute('aria-hidden', vizOpen ? 'false' : 'true');
  npArtBtn.classList.toggle('drawer-open', vizOpen);
  if (vizOpen) {
    ensureAudioAnalyser();
    setTimeout(() => {
      resizeSpecCanvas();
      if (!vizRaf) vizRaf = requestAnimationFrame(drawSpectrum);
    }, 60);
  } else if (vizRaf) {
    cancelAnimationFrame(vizRaf);
    vizRaf = null;
  }
}
