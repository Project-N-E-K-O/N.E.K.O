((art) => {
  'use strict';

  const clamp = n => Math.max(0, Math.min(1, n));
  const finite = Number.isFinite;
  const point = p => p && finite(p.x) && finite(p.y);
  const heart = new Path2D('M0 10 C-3 7 -14 0 -10 -7 Q-6 -12 0 -6 Q6 -12 10 -7 C14 0 3 7 0 10 Z');
  const star = new Path2D('M0 -12 Q1 -1.5 10 0 Q1 1.5 0 12 Q-1 1.5 -10 0 Q-1 -1.5 0 -12 Z');
  // CSS pixels and rendered hotspot at 1x, from avatar-tools/catalog.ts.
  const sizes = { sugar: [74, 108, 74 * 27 / 55, 108 * 46 / 80], paw: [78, 80, 39, 46] };

  function accent(ctx, path, x, y, angle, size, color) {
    if (size < .025) return;
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(angle);
    ctx.scale(size, size);
    ctx.lineJoin = 'round';
    ctx.lineWidth = 3;
    ctx.strokeStyle = '#fffef7';
    ctx.stroke(path);
    ctx.fillStyle = color;
    ctx.fill(path);
    ctx.restore();
  }

  // Particles travel away from the touch, keeping the eyes and lips legible.
  function respond(ctx, tool, spot, age, bites) {
    if (!tool || !point(spot) || !finite(age) || age < 0 || age >= .95) return;
    const paw = tool === 'paw';
    const last = !paw && bites === 3;
    const { x, y } = spot;
    const p = clamp(age / .29);
    if (p < 1) {
      const ring = new Path2D();
      ring.arc(x, y, 22 + 30 * (1 - (1-p)**3), 0, 2 * Math.PI);
      ctx.save();
      ctx.globalAlpha *= .88 * (1-p)**2;
      ctx.strokeStyle = paw ? '#ffea9c' : '#ff93a2';
      ctx.lineWidth = 4;
      ctx.stroke(ring);
      ctx.lineWidth = 2;
      ctx.strokeStyle = '#fff';
      ctx.stroke(ring);
      ctx.restore();
    }

    for (let i = 0; i < (last || paw ? 3 : 2); i++) {
      const u = clamp((age - i * .065) / (last ? .81 : .56));
      const reach = 1 - (1 - u)**3;
      const rise = Math.sin(Math.PI * u);
      const side = i === 1 ? -1 : 1;
      if (last) {
        const dx = [101, -119, 166][i];
        const dy = [31, 50, 105][i];
        accent(ctx, heart, x + dx * (.36 + .64 * reach), y - 10 - dy * u,
          side * (.12 + .15 * rise), rise * [1.06, 1.3, .8][i], i === 1 ? '#fc718f' : '#ff96a2');
      } else {
        const dx = i === 2 ? 7 : side * (36 + reach * (paw ? 31 : 53));
        const dy = i === 2 ? 59 + 34 * u : paw ? 24 + 46 * u : 4 + 24 * u;
        accent(ctx, star, x + dx, y - dy, side * (.52 * u - .14),
          rise * [1, .8, .65][i], i === 1 ? '#ff96a2' : '#ffc851');
      }
    }
  }

  async function load(src) {
    const img = new Image();
    img.src = src;
    await img.decode();
    return img;
  }

  window.createWeekProps = async function createWeekProps() {
    const images = { sugar: {}, paw: {} };
    await Promise.all(Object.entries(art).flatMap(([key, sets]) =>
      Object.entries(sets).map(async ([kind, urls]) => {
        images[key][kind] = await Promise.all(urls.map(load));
      })
    ));

    // Time belongs to the scene. No animation timers, sampling of user input,
    // or previous-frame dependencies, including when the playhead seeks back.
    function draw(ctx, t, opts = {}) {
      const { tool, pt, pressed = false, hitAge = -1, hitPoint, head, mouth } = opts;
      const bites = Math.max(0, Math.min(3, Math.trunc(opts.bites || 0)));
      const hitTool = opts.hitTool || tool || (bites ? 'sugar' : 'paw');
      respond(ctx, hitTool, hitPoint || (hitTool === 'sugar' ? mouth : head), hitAge, bites);
      if ((tool !== 'sugar' && tool !== 'paw') || !point(pt)) return;
      if (tool === 'sugar' && bites === 3) return;

      const target = tool === 'sugar' ? mouth : head;
      const near = opts.inRange ?? (!point(target) || Math.hypot(pt.x-target.x, pt.y-target.y) < 205);
      const index = tool === 'sugar' ? Math.min(bites, near ? 2 : 1) : Number(!!pressed);
      const img = images[tool][near ? 'icon' : 'pointer'][index];
      const [w, h, ax, ay] = sizes[tool];
      const progress = hitAge >= 0 && hitTool === tool ? clamp(hitAge / .27) : 0;
      const bounce = Math.sin(Math.PI * progress) * (1-progress);
      const zoom = (near ? 1 : .56) * (pressed ? .89 : 1 + .14 * bounce);
      ctx.save();
      ctx.translate(pt.x, pt.y);
      ctx.rotate((tool === 'paw' ? -.13 : .08) * bounce);
      ctx.scale(zoom, zoom);
      ctx.drawImage(img, -ax, -ay, w, h);
      ctx.restore();
    }

    function frame(ctx, t, { rect, ready = false, flashAge = -1, alpha = 1 } = {}) {
      if (!rect || !(alpha > 0)) return;
      const { x, y, w, h } = rect;
      if (![x,y,w,h].every(finite) || Math.min(w,h) <= 0) return;
      const k = Math.min(1, Math.min(w,h) / 380);
      const exposure = clamp(1 - flashAge / .28);
      const shutter = finite(flashAge) && flashAge >= 0 && flashAge < .28;
      const squeeze = shutter ? 6 * Math.sin(Math.PI * exposure) * k : 0;
      ctx.save();
      ctx.globalAlpha *= clamp(alpha);
      if (shutter) {
        ctx.save();
        ctx.globalAlpha *= .53 * exposure**2;
        ctx.fillStyle = '#fffdf7';
        ctx.fillRect(x, y, w, h);
        ctx.restore();
      }
      const marks = new Path2D();
      const arm = 57*k, r = 15*k;
      for (const dx of [-1, 1]) for (const dy of [-1, 1]) {
        const cx = x + w/2 + (w/2 - squeeze)*dx;
        const cy = y + h/2 + (h/2 - squeeze)*dy;
        marks.moveTo(cx, cy - arm*dy);
        marks.lineTo(cx, cy - r*dy);
        marks.quadraticCurveTo(cx, cy, cx - r*dx, cy);
        marks.lineTo(cx - arm*dx, cy);
      }
      ctx.lineCap = 'round';
      ctx.lineJoin = 'round';
      ctx.setLineDash([]);
      ctx.shadowOffsetY = 1;
      ctx.shadowBlur = 5;
      ctx.shadowColor = '#34567464';
      ctx.lineWidth = 8*k;
      ctx.strokeStyle = '#fffffff2';
      ctx.stroke(marks);
      ctx.shadowColor = 'transparent';
      ctx.lineWidth = 3.5*k;
      ctx.strokeStyle = ready ? '#19a78b' : '#6089ac';
      ctx.stroke(marks);
      ctx.restore();
    }
    return { draw, frame };
  };
})(/* WEEK_ART */);
