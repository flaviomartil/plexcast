/* Hyperspace starfield warp with 30% red-to-blue spectrum bursts on heavy bass. */
(() => {
  const NUM_STARS = 150;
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

  function draw(v) {
    v.sampleBars();
    v.clear('rgba(5, 7, 11, 0.42)');
    const {w: W, h: H, ctx, bars} = v;

    const cx = W * 0.5;
    const cy = H * 0.5;
    const bass = (bars[0] + bars[1] + bars[2] + bars[3]) >> 2;
    const speed = 0.010 + (bass / 255) * 0.055;
    const heightened = bass > 175;

    ctx.lineWidth = 2;
    for (let i = 0; i < NUM_STARS; i++) {
      const prevZ = starZ[i];
      const z = prevZ - speed;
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
      ctx.strokeStyle = '#e2f8ff';
      ctx.beginPath();
      for (let i = 0; i < NUM_STARS; i++) {
        if (!starVis[i]) continue;
        ctx.moveTo(starPx[i], starPy[i]);
        ctx.lineTo(starSx[i], starSy[i]);
      }
      ctx.stroke();
    } else {
      for (let c = 0; c < WARP_COLORS.length; c++) {
        ctx.strokeStyle = WARP_COLORS[c];
        ctx.beginPath();
        let any = false;
        for (let i = 0; i < NUM_STARS; i++) {
          if (!starVis[i] || starColor[i] !== c) continue;
          ctx.moveTo(starPx[i], starPy[i]);
          ctx.lineTo(starSx[i], starSy[i]);
          any = true;
        }
        if (any) ctx.stroke();
      }
    }
  }

  registerVisualizer('warp', {draw});
})();
