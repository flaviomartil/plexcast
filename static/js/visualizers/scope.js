/* CRT Oscilloscope waveform visualizer. */
(() => {
  let scopeGridPath = null;

  function resize(v) {
    const {w: W, h: H} = v;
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
  }

  function draw(v) {
    v.sampleWave();
    v.clear();
    const {w: W, h: H, ctx, wave} = v;

    ctx.strokeStyle = 'rgba(0, 212, 255, 0.12)';
    ctx.lineWidth = 1;
    if (scopeGridPath) ctx.stroke(scopeGridPath);

    if (!wave) return;
    const pts = 256;
    const stepX = W / (pts - 1);
    const stride = Math.max(1, (wave.length / pts) | 0);
    const midY = H * 0.5;
    const amp = H * 0.44;

    ctx.strokeStyle = '#1ed760';
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    for (let i = 0; i < pts; i++) {
      const val = (wave[i * stride] - 128) / 128;
      const x = i * stepX;
      const y = midY + val * amp;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }

  registerVisualizer('scope', {resize, draw});
})();
