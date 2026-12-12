/* Joy Division / Unknown Pleasures 3D perspective FFT terrain with smooth cyan-to-gray depth ramp. */
(() => {
  const TERRAIN_ROWS = 18;
  const TERRAIN_COLS = 24;
  const terrainBuf = new Uint8Array(TERRAIN_ROWS * TERRAIN_COLS);
  const terrainColors = [];
  for (let r = 0; r < TERRAIN_ROWS; r++) {
    const distFromFront = (TERRAIN_ROWS - 1) - r;
    const t = Math.min(1, distFromFront / 9.0);
    const cr = Math.round(0 + t * 185);
    const cg = Math.round(212 + t * (192 - 212));
    const cb = Math.round(255 + t * (204 - 255));
    const alpha = (0.30 + ((r + 1) / TERRAIN_ROWS) * 0.68).toFixed(2);
    terrainColors.push(`rgba(${cr}, ${cg}, ${cb}, ${alpha})`);
  }
  let terrainHead = 0;
  let terrainTick = 0;

  function draw(v) {
    v.sampleBars();
    v.clear();
    const {w: W, h: H, ctx, bars} = v;

    if ((++terrainTick & 1) === 0) {
      terrainHead = (terrainHead + 1) % TERRAIN_ROWS;
      const base = terrainHead * TERRAIN_COLS;
      for (let c = 0; c < TERRAIN_COLS; c++) {
        const i0 = c * 2;
        terrainBuf[base + c] = Math.max(bars[i0], bars[i0 + 1]);
      }
    }

    const cx = W * 0.5;
    const topY = H * 0.14;
    const botY = H * 0.94;
    ctx.lineWidth = 2;

    for (let r = 0; r < TERRAIN_ROWS; r++) {
      const depth = (r + 1) / TERRAIN_ROWS;
      const rowIdx = (terrainHead + 1 + r) % TERRAIN_ROWS;
      const base = rowIdx * TERRAIN_COLS;
      const persp = 0.42 + depth * 0.58;
      const rowW = W * 0.92 * persp;
      const leftX = cx - rowW * 0.5;
      const stepX = rowW / (TERRAIN_COLS - 1);
      const yBase = topY + Math.pow(depth, 1.35) * (botY - topY);
      const amp = (H * 0.40) * (0.45 + depth * 0.55);

      ctx.beginPath();
      ctx.moveTo(leftX, yBase + 18);
      for (let c = 0; c < TERRAIN_COLS; c++) {
        const val = terrainBuf[base + c] / 255;
        const u = (c / (TERRAIN_COLS - 1)) * 2 - 1;
        const taper = Math.max(0.08, 1 - u * u * 0.70);
        ctx.lineTo(leftX + c * stepX, yBase - val * taper * amp);
      }
      ctx.lineTo(leftX + rowW, yBase + 18);
      ctx.closePath();
      ctx.fillStyle = '#05070b';
      ctx.fill();

      ctx.strokeStyle = terrainColors[r];
      ctx.stroke();
    }
  }

  registerVisualizer('terrain', {draw});
})();
