/* Winamp spectrum analyzer with 4 tap-to-swap styles: Smooth Classic, Fire Trail, Silver Matrix, Neon Horizon. */
(() => {
  const STYLE_KEY = 'plexcast_winamp_style';
  const STYLES = ['Smooth Classic', 'Fire Trail', 'Silver Matrix', 'Neon Horizon'];
  let styleIdx = Number(localStorage.getItem(STYLE_KEY) || 0) % STYLES.length;
  let peakCaps = null;

  let barGradient = null;
  let fireGradient = null;
  let silverGradient = null;
  let horizonBarGrad = null;
  let horizonRefGrad = null;
  let matrixBgCanvas = null;
  let horizonBgCanvas = null;
  let horizonRipplePath = null;

  function resize(v) {
    const {w: W, h: H, ctx, numBars, grid} = v;
    if (!peakCaps || peakCaps.length !== numBars) peakCaps = new Float32Array(numBars);
    const gap = 2;
    const gridH = grid.rows * grid.step;
    const yTop = H - gridH;

    barGradient = ctx.createLinearGradient(0, yTop, 0, H);
    barGradient.addColorStop(0.00, '#ef3030');
    barGradient.addColorStop(0.22, '#f97316');
    barGradient.addColorStop(0.42, '#fad71e');
    barGradient.addColorStop(0.62, '#37e150');
    barGradient.addColorStop(1.00, '#16c85f');

    fireGradient = ctx.createLinearGradient(0, yTop, 0, H);
    fireGradient.addColorStop(0.00, '#fffa8c');
    fireGradient.addColorStop(0.28, '#fabe14');
    fireGradient.addColorStop(0.65, '#eb550a');
    fireGradient.addColorStop(1.00, '#b9120c');

    silverGradient = ctx.createLinearGradient(0, yTop, 0, H);
    silverGradient.addColorStop(0.00, '#ffffff');
    silverGradient.addColorStop(1.00, '#a8b3c2');
    const mOff = document.createElement('canvas');
    mOff.width = W;
    mOff.height = H;
    const mc = mOff.getContext('2d');
    mc.fillStyle = '#06080c';
    mc.fillRect(0, 0, W, H);
    mc.fillStyle = '#1a1e26';
    for (let i = 0; i < numBars; i++) {
      mc.fillRect(((i * grid.slotW) | 0) + grid.padX, yTop, grid.barW, gridH);
    }
    mc.fillStyle = '#06080c';
    for (let r = 1; r <= grid.rows; r++) mc.fillRect(0, H - r * grid.step, W, gap);
    matrixBgCanvas = mOff;

    const hor = Math.floor(H * 0.62);
    const hOff = document.createElement('canvas');
    hOff.width = W;
    hOff.height = H;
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
      hc.fillRect((s * 97 + 31) % W, (s * 53 + 17) % Math.max(10, hor - 10), 2, 2);
    }
    hc.fillStyle = 'rgba(120, 210, 255, 0.75)';
    hc.fillRect(0, hor, W, 1);
    horizonBgCanvas = hOff;

    horizonBarGrad = ctx.createLinearGradient(0, 10, 0, hor);
    horizonBarGrad.addColorStop(0.00, '#f43f9e');
    horizonBarGrad.addColorStop(0.32, '#4ade80');
    horizonBarGrad.addColorStop(0.65, '#22d3ee');
    horizonBarGrad.addColorStop(1.00, '#3898ff');

    horizonRefGrad = ctx.createLinearGradient(0, hor, 0, H);
    horizonRefGrad.addColorStop(0.00, 'rgba(56, 152, 255, 0.45)');
    horizonRefGrad.addColorStop(0.45, 'rgba(34, 211, 238, 0.25)');
    horizonRefGrad.addColorStop(1.00, 'rgba(244, 63, 158, 0.05)');

    horizonRipplePath = new Path2D();
    for (let ry = hor + 2; ry < H; ry += 3) horizonRipplePath.rect(0, ry, W, 1);
  }

  function tap(v) {
    styleIdx = (styleIdx + 1) % STYLES.length;
    localStorage.setItem(STYLE_KEY, String(styleIdx));
    v.clear();
    v.toast('Winamp Style: ' + STYLES[styleIdx]);
  }

  function draw(v) {
    v.sampleBars();
    const {w: W, h: H, ctx, numBars, bars, grid} = v;
    if (!peakCaps) peakCaps = new Float32Array(numBars);

    if (styleIdx === 1) {
      v.clear('rgba(6, 8, 12, 0.28)');
      ctx.fillStyle = fireGradient;
      ctx.beginPath();
      const maxH = H - 8;
      for (let i = 0; i < numBars; i++) {
        const hPx = (bars[i] * maxH) >> 8;
        if (hPx > 0) ctx.rect(((i * grid.slotW) | 0) + grid.padX, H - hPx, grid.barW, hPx);
      }
      ctx.fill();
      return;
    }

    if (styleIdx === 2) {
      if (matrixBgCanvas) ctx.drawImage(matrixBgCanvas, 0, 0);
      ctx.fillStyle = silverGradient;
      ctx.beginPath();
      for (let i = 0; i < numBars; i++) {
        let cells = (bars[i] * (grid.rows + 1)) >> 8;
        if (cells > grid.rows) cells = grid.rows;
        if (cells > 0) ctx.rect(((i * grid.slotW) | 0) + grid.padX, H - cells * grid.step, grid.barW, cells * grid.step);
      }
      ctx.fill();
      ctx.fillStyle = '#06080c';
      ctx.fill(grid.path);
      return;
    }

    if (styleIdx === 3) {
      if (horizonBgCanvas) ctx.drawImage(horizonBgCanvas, 0, 0);
      const hor = Math.floor(H * 0.62);
      const maxUp = hor - 12;

      ctx.fillStyle = horizonBarGrad;
      ctx.beginPath();
      for (let i = 0; i < numBars; i++) {
        const u = (i / (numBars - 1)) * 2 - 1;
        const taper = 1 - u * u * 0.45;
        const hUp = ((bars[i] * maxUp * taper) | 0) >> 8;
        if (hUp > 0) ctx.rect(((i * grid.slotW) | 0) + grid.padX, hor - hUp, grid.barW, hUp);
      }
      ctx.fill();

      ctx.fillStyle = horizonRefGrad;
      ctx.beginPath();
      for (let i = 0; i < numBars; i++) {
        const u = (i / (numBars - 1)) * 2 - 1;
        const taper = 1 - u * u * 0.45;
        const hRef = ((bars[i] * (H - hor) * 0.85 * taper) | 0) >> 8;
        if (hRef > 0) ctx.rect(((i * grid.slotW) | 0) + grid.padX, hor + 1, grid.barW, hRef);
      }
      ctx.fill();

      ctx.fillStyle = 'rgba(10, 14, 28, 0.52)';
      ctx.fill(horizonRipplePath);
      return;
    }

    // Style 0: Smooth Classic Winamp
    v.clear();
    ctx.fillStyle = barGradient;
    ctx.beginPath();
    for (let i = 0; i < numBars; i++) {
      let cells = (bars[i] * (grid.rows + 1)) >> 8;
      if (cells > grid.rows) cells = grid.rows;
      if (cells > peakCaps[i]) peakCaps[i] = cells;
      else peakCaps[i] = peakCaps[i] > 0.35 ? peakCaps[i] - 0.35 : 0;
      if (cells > 0) ctx.rect(((i * grid.slotW) | 0) + grid.padX, H - cells * grid.step, grid.barW, cells * grid.step);
    }
    ctx.fill();

    ctx.fillStyle = '#05070b';
    ctx.fill(grid.path);

    ctx.fillStyle = '#e2f8ff';
    ctx.beginPath();
    for (let i = 0; i < numBars; i++) {
      const p = peakCaps[i] | 0;
      if (p >= 1) {
        const py = H - p * grid.step - 2;
        ctx.rect(((i * grid.slotW) | 0) + grid.padX, py > 0 ? py : 0, grid.barW, 2);
      }
    }
    ctx.fill();
  }

  registerVisualizer('winamp', {resize, tap, draw});
})();
