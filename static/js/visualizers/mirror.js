/* Symmetrical center-mirrored spectrum bars. */
(() => {
  let mirrorGradient = null;

  function resize(v) {
    mirrorGradient = v.ctx.createLinearGradient(0, 0, 0, v.h);
    mirrorGradient.addColorStop(0, '#00d4ff');
    mirrorGradient.addColorStop(0.5, '#1ed760');
    mirrorGradient.addColorStop(1, '#00d4ff');
  }

  function draw(v) {
    v.sampleBars();
    v.clear();
    const {w: W, h: H, ctx, numBars, bars, grid} = v;

    const midY = H >> 1;
    const maxHalf = midY - 10;

    ctx.fillStyle = mirrorGradient;
    ctx.beginPath();
    for (let i = 0; i < numBars; i++) {
      const h = (bars[i] * maxHalf) >> 8;
      if (h > 0) {
        const x = ((i * grid.slotW) | 0) + grid.padX;
        ctx.rect(x, midY - h, grid.barW, h * 2);
      }
    }
    ctx.fill();

    ctx.fillStyle = 'rgba(0, 212, 255, 0.35)';
    ctx.fillRect(0, midY - 1, W, 2);
  }

  registerVisualizer('mirror', {resize, draw});
})();
