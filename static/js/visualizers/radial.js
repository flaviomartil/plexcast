/* Circular radial spectrum ring with bass-pulsing inner halo. */
(() => {
  let radialCos = null;
  let radialSin = null;

  function ensureAngles(n) {
    if (radialCos && radialCos.length === n) return;
    radialCos = new Float32Array(n);
    radialSin = new Float32Array(n);
    for (let i = 0; i < n; i++) {
      const ang = (i / n) * Math.PI * 2 - Math.PI / 2;
      radialCos[i] = Math.cos(ang);
      radialSin[i] = Math.sin(ang);
    }
  }

  function draw(v) {
    v.sampleBars();
    v.clear();
    const {w: W, h: H, ctx, numBars, bars} = v;
    ensureAngles(numBars);

    const cx = W * 0.5;
    const cy = H * 0.5;
    const bass = (bars[0] + bars[1] + bars[2] + bars[3]) >> 2;
    const baseR = Math.min(W, H) * 0.21 + bass * 0.08;
    const maxExt = Math.min(W, H) * 0.26;

    ctx.strokeStyle = 'rgba(0, 212, 255, 0.65)';
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR - 4, 0, Math.PI * 2);
    ctx.stroke();

    ctx.strokeStyle = '#1ed760';
    ctx.lineWidth = Math.max(3, Math.floor(Math.min(W, H) * 0.015));
    ctx.lineCap = 'round';
    ctx.beginPath();
    for (let i = 0; i < numBars; i++) {
      const ext = (bars[i] * maxExt) / 255;
      const c = radialCos[i];
      const s = radialSin[i];
      ctx.moveTo(cx + c * baseR, cy + s * baseR);
      ctx.lineTo(cx + c * (baseR + Math.max(4, ext)), cy + s * (baseR + Math.max(4, ext)));
    }
    ctx.stroke();
  }

  registerVisualizer('radial', {draw});
})();
