/* Lissajous X-Y phase scope (time-delayed waveform plot). */
(() => {
  function draw(v) {
    v.sampleWave();
    v.clear('rgba(5, 7, 11, 0.30)');
    const {w: W, h: H, ctx, wave} = v;

    if (!wave) return;
    const cx = W * 0.5;
    const cy = H * 0.5;
    const scale = Math.min(W, H) * 0.44;
    const offset = 18;
    const len = Math.min(512, wave.length - offset);

    ctx.strokeStyle = '#1ed760';
    ctx.lineWidth = 2;
    ctx.beginPath();
    for (let i = 0; i < len; i += 2) {
      const x = cx + ((wave[i] - 128) / 128) * scale;
      const y = cy + ((wave[i + offset] - 128) / 128) * scale;
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }

  registerVisualizer('xy', {draw});
})();
