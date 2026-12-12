/* Rotating sonar radar sweep painting a circular frequency heatmap. */
(() => {
  let radarGridPath = null;
  let radarAngle = 0;

  function resize(v) {
    const {w: W, h: H} = v;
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

  function draw(v) {
    v.sampleBars();
    v.clear('rgba(5, 7, 11, 0.045)');
    const {w: W, h: H, ctx, bars} = v;

    const cx = W * 0.5;
    const cy = H * 0.5;
    const maxR = Math.min(W, H) * 0.45;

    ctx.strokeStyle = 'rgba(30, 215, 96, 0.16)';
    ctx.lineWidth = 1;
    if (radarGridPath) ctx.stroke(radarGridPath);

    radarAngle = (radarAngle + 0.045) % (Math.PI * 2);
    const cos = Math.cos(radarAngle);
    const sin = Math.sin(radarAngle);
    const segs = 16;
    const segLen = maxR / segs;

    ctx.lineWidth = 4;
    for (let s = 0; s < segs; s++) {
      const val = bars[s * 3];
      if (val < 22) continue;
      const r0 = s * segLen;
      const r1 = (s + 1) * segLen - 1;
      if (val > 190) ctx.strokeStyle = '#ef4444';
      else if (val > 125) ctx.strokeStyle = '#facc15';
      else if (val > 65) ctx.strokeStyle = '#1ed760';
      else ctx.strokeStyle = '#00d4ff';
      ctx.beginPath();
      ctx.moveTo(cx + cos * r0, cy + sin * r0);
      ctx.lineTo(cx + cos * r1, cy + sin * r1);
      ctx.stroke();
    }

    ctx.strokeStyle = 'rgba(226, 248, 255, 0.75)';
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.moveTo(cx, cy);
    ctx.lineTo(cx + cos * maxR, cy + sin * maxR);
    ctx.stroke();
  }

  registerVisualizer('radar', {resize, draw});
})();
