/* Local foley for the interactive stage. Reuse the page's audio clock,
 * pause state and master gain. No additional context, timer or audio asset. */
(function (global) {
  'use strict';
  const tau = 2 * Math.PI;
  const ease = t => .5 - .5 * Math.cos(Math.PI * Math.min(1, Math.max(0, t)));

  // A single distant, playful grumble. The stage and the offline
  // mix share one 48 kHz curve. No sharp crack before the roll.
  function thunder(add, band) {
    const rumble = band(54, 378), rustle = band(270, 1360);
    // Leave room for the button click. The sound ends before her gasp.
    add(.058, .244, -.12, 1, t => {
      const roll = ease(t / .026) * ease((.244 - t) / .113);
      const ripple = .66 + .34 * Math.cos(tau * (17 * t - 21 * t * t));
      const pitch = tau * (96 * t + 2.7 * (1 - Math.exp(-38 * t)) + .22 * Math.sin(61 * t));
      return roll * ripple * (.203 * rumble() + .050 * rustle() +
        .026 * Math.sin(pitch) + .016 * Math.sin(1.86 * pitch));
    });
  }

  function synth(ctx, key) {
    const rain = key === 'rain', tag = key === 'nameplate', echo = key === 'rebound';
    // Keep first-play latency low. The rain's highest band is below
    // 6 kHz. AudioBufferSourceNode resamples to the device rate.
    const rate = rain ? 16000 : key === 'thunder' ? 48000 : 24000;
    const samples = t => Math.round(t * rate);
    const length = samples(rain ? 5.4 : key === 'thunder' ? .302 : .27), join = rain ? samples(.28) : 0;
    const x = new Float32Array(length + join), y = new Float32Array(length + join);
    let seed = 1620;
    const rand = () => (seed = Math.imul(1664525, seed) + 1013904223 >>> 0) / 4294967296;
    function band(lo, hi) {
      const a = 1 - Math.exp(-tau * hi / rate), b = 1 - Math.exp(-tau * lo / rate);
      let top = 0, mid = 0, bass = 0;
      return () => {
        top += a * (2 * rand() - 1 - top);
        mid += a * (top - mid);
        bass += b * (mid - bass);
        return mid - bass;
      };
    }
    function add(start, span, pan, level, wave) {
      const at = samples(start), stop = Math.min(at + samples(span), x.length);
      const l = level * Math.cos(tau * (pan + 1) / 8), r = level * Math.sin(tau * (pan + 1) / 8);
      for (let i = at; i < stop; i++) {
        const s = wave((i - at) / rate) * ease((stop - i - 1) / (.012 * rate));
        x[i] += l * s; y[i] += r * s;
      }
    }
    if (key === 'thunder') {
      thunder(add, band);
    } else if (rain) {
      const span = x.length / rate;
      for (const side of [-1, 1]) {
        const street = band(260, 4100), breeze = band(92, 560);
        add(0, span, side * .78, .40, t => {
          const drift = .76 + .32 * Math.sin(.89 * t + side) + .12 * Math.sin(1.63 * t);
          return .020 * street() + .077 * drift * breeze();
        });
      }
      // Scatter a small set of distinct impacts across the canopy.
      const grains = Array.from({ length: 16 }, () => {
        const f = 370 + 760 * rand(), grit = band(475, 3100 + 2700 * rand());
        const decay = 32 + 49 * rand();
        const grain = new Float32Array(samples(.115));
        for (let i = 0; i < grain.length; i++) {
          const t = i / rate;
          grain[i] = Math.exp(-decay * t) * (1 - Math.exp(-1880 * t)) * ease((.115 - t) / .015) *
            (grit() + .24 * Math.sin(tau * f * t) * Math.exp(-78 * t));
        }
        return grain;
      });
      for (let at = 0; at < span; at += .004 + .022 * rand()) {
        const depth = rand() ** 3, pan = (rand() < .5 ? -1 : 1) * (.28 + .61 * rand());
        const grain = grains[Math.floor(rand() * grains.length)];
        const level = (.012 + .041 * depth) * .42, angle = tau * (pan + 1) / 8;
        const l = level * Math.cos(angle), r = level * Math.sin(angle);
        const first = samples(at), count = Math.min(grain.length, x.length - first);
        for (let i = 0; i < count; i++) {
          x[first + i] += grain[i] * l;
          y[first + i] += grain[i] * r;
        }
      }
      // Crossfade the overrun into the head, so the loop boundary itself
      // follows a continuous waveform. Both channels share the same fade.
      for (let i = 0; i < join; i++) {
        const a = Math.PI * i / (2 * join), l = Math.sin(a), r = Math.cos(a);
        x[i] = l * x[i] + r * x[length + i];
        y[i] = l * y[i] + r * y[length + i];
      }
    } else {
      const pan = tag ? -.14 : echo ? .24 : .16;
      const hz = tag ? 192 : echo ? 139 : 112;
      const gain = echo ? .68 : 1;
      const brush = (at, span, strength, lo, hi) => {
        const noise = band(lo, hi);
        add(at, span, pan, strength * gain, t => noise() * Math.sin(Math.PI * t / span) ** 2);
      };
      // The bounce event is already the landing. Start the padded thump
      // immediately and let the fabric settle a fraction of a beat later.
      add(0, .24, pan, (tag ? .025 : .061) * gain, t => {
        const a = tau * (hz * t + .92 * (1 - Math.exp(-44 * t)));
        return ease(t / .009) * Math.exp(-23 * t) * (Math.sin(a) + .35 * Math.sin(2.13 * a));
      });
      if (tag) {
        // A short, rising thread tension as the sewn name settles.
        add(.038, .137, pan, .013, t =>
          Math.sin(tau * (451 * t + 636 * t * t)) * ease(t / .004) * Math.exp(-33 * t));
        brush(0, .084, .064, 590, 3250);
        brush(.047, .21, .055, 360, 2220);
        brush(.147, .11, .028, 910, 2860);
      } else {
        brush(0, .15, .075, 154, 1120);
        brush(.063, .19, .047, 340, 1850);
      }
    }
    const buffer = ctx.createBuffer(2, length, rate);
    buffer.getChannelData(0).set(x.subarray(0, length));
    buffer.getChannelData(1).set(y.subarray(0, length));
    return buffer;
  }

  function create(ctx, master) {
    const cache = new Map();
    let rain = null, last = -Infinity;
    return function beat(key) {
      if (!ctx || !master || ctx.state === 'closed') return;
      if (key === 'stop-rain') {
        if (!rain) return;
        const { source, volume, at } = rain, t = ctx.currentTime;
        rain = null;
        volume.gain.cancelScheduledValues(t);
        volume.gain.setValueAtTime(Math.min(1, (t - at) / .53), t);
        volume.gain.linearRampToValueAtTime(0, t + .125);
        source.stop(t + .13);
        return;
      }
      if (key === 'rain') {
        if (rain) return;
      } else if (key === 'squish') {
        if (ctx.currentTime - last < 1) key = 'rebound';
        last = ctx.currentTime;
      } else if (key !== 'nameplate' && key !== 'thunder') return;
      if (!cache.has(key)) cache.set(key, synth(ctx, key));
      const source = ctx.createBufferSource(), at = ctx.currentTime;
      source.buffer = cache.get(key);
      if (key === 'rain') {
        const volume = ctx.createGain();
        source.loop = true;
        source.connect(volume);
        volume.connect(master);
        volume.gain.setValueAtTime(0, at);
        volume.gain.linearRampToValueAtTime(1, at + .53);
        rain = { source, volume, at };
        source.onended = () => { source.disconnect(); volume.disconnect(); };
      } else {
        source.connect(master);
        source.onended = () => source.disconnect();
      }
      source.start(at);
    };
  }
  if (global) global.ShelterAudio = Object.freeze({ create });
  else module.exports = { thunder };
})(typeof window === 'undefined' ? null : window);
