// A small movement in a quiet room. Each cue is one gesture, never a loop.
;(function () {
  'use strict';
  const tau = Math.PI * 2;
  const ease = t => .5 - .5 * Math.cos(Math.PI * Math.max(0, Math.min(1, t)));
  // Seconds, per-channel sample ceiling. Keep these below the voice by design.
  const cues = {
    cloth: [.615, .026],
    hand: [.377, .039],
    pulse: [.557, .031],
    chime: [1.24, .023]
  };

  // Interleaved L,R float PCM, with a fresh array for each offline mix.
  function stereo(name, rate = 48000) {
    if (!Object.hasOwn(cues, name)) throw new Error('Unknown close gesture ' + name);
    if (!Number.isInteger(rate) || rate < 8000 || rate > 192000) throw new RangeError('Invalid sample rate');
    const [length, peak] = cues[name];
    const frames = Math.round(rate * length);
    const out = new Float32Array(frames * 2);
    let seed = 94507;
    function layer(at, duration, pan, amplitude, draw) {
      const start = Math.round(rate * at);
      const count = Math.min(frames - start, Math.round(duration * rate));
      const angle = (1 + pan) * Math.PI / 4;
      const left = amplitude * Math.cos(angle), right = amplitude * Math.sin(angle);
      for (let i = 0; i < count; i++) {
        const v = draw(i / rate, i / count) * ease((count - 1 - i) / (rate * .018));
        out[2 * (start + i)] += left * v;
        out[2 * (start + i) + 1] += right * v;
      }
    }
    // Two low-pass poles and a high-pass pole separate the sleeve from the
    // finer strands. A seeded irregular envelope follows the moving weave.
    function brush(at, duration, pan, volume, low, high, grain) {
      const cut = 1 - Math.exp(-tau * high / rate);
      const roll = 1 - Math.exp(-tau * low / rate);
      let x = 0, y = 0, z = 0;
      layer(at, duration, pan, volume, (t, u) => {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        x += cut * (seed / 2147483648 - 1 - x);
        y += cut * (x - y);
        z += roll * (y - z);
        const ripple = Math.sin(tau * grain * (t + .11 * t * t) + .8 * Math.sin(tau * 9 * t));
        const grainEnv = .77 + .16 * ripple + .07 * Math.cos(tau * grain * 2.6 * t);
        return (y - z) * grainEnv * Math.sin(Math.PI * u) ** 1.6;
      });
    }
    // The centre of the pad gives way first. Its higher modes fade quickly.
    function touch(at, pan, gain, freq, decay) {
      layer(at, 6 * decay, pan, gain, t => {
        const a = tau * (freq * t + .39 * (1 - Math.exp(-t / .014)));
        const modes = Math.sin(a) + .51 * Math.sin(1.68 * a) + .28 * Math.sin(2.59 * a) * Math.exp(-t * 20);
        return modes * ease(t / .014) * Math.exp(-t / decay);
      });
    }
    if (name === 'cloth') {
      brush(.000, .215, -.24, .62, 125, 1030, 28);
      brush(.103, .126, -.14, .34, 320, 1670, 13);
      brush(.135, .262, -.06, .92, 158, 1470, 34);
      brush(.263, .243, .12, .41, 426, 2860, 27);
      brush(.358, .204, .21, .13, 1450, 5120, 36);
      brush(.411, .146, .02, .38, 160, 1310, 20);
      for (const at of [.226, .273, .296, .366, .412]) {
        brush(at, .048, .06, .15, 780, 3380, 53);
      }
    } else if (name === 'hand') {
      brush(0, .167, .19, .29, 160, 1510, 34);
      brush(.069, .087, .11, .69, 310, 1990, 30);
      touch(.091, .08, .21, 117, .025);
      touch(.105, .06, .08, 267, .017);
      brush(.106, .072, .035, .43, 214, 1100, 53);
      brush(.151, .167, -.04, .34, 213, 1280, 20);
    } else if (name === 'pulse') {
      // Just one asymmetric pair, muted by fabric, with no high pitched tick.
      touch(.012, -.04, 1, 80, .047);
      brush(0, .121, -.09, 1.1, 68, 530, 17);
      touch(.224, -.02, .59, 96, .036);
      brush(.212, .115, .035, .76, 96, 660, 18);
    } else {
      // A single felted D, the same tonic as the entrance piano.
      for (const [hz, pan, amount, decay] of [[293.665, .03, .78, 5.24], [587.33, -.15, 1, 4.2],
        [588.45, .2, .46, 4.1], [1176.8, .02, .19, 9.9], [1582, -.12, .055, 20]]) {
        layer(0, 1.19, pan, amount, t => Math.sin(tau * hz * t) * ease(t / .016) * Math.exp(-decay * t));
      }
    }
    // Short, quiet wall reflections keep the motion near the centre in mono.
    for (const [lag, weight] of [[.017, .062], [.029, .033]]) {
      const shift = Math.round(lag * rate) * 2;
      for (let i = out.length - 1; i >= shift; i--) out[i] += weight * out[(i - shift) ^ 1];
    }
    let top = 0;
    for (const sample of out) top = Math.max(top, Math.abs(sample));
    const gain = peak / (top || 1);
    for (let i = 0; i < frames; i++) {
      const g = gain * ease((frames - 1 - i) / (rate * .037));
      out[i * 2] *= g;
      out[i * 2 + 1] *= g;
    }
    return out;
  }

  // Gain for the music stem only. All three time values are in seconds.
  function gapGain(time, from, to, floor = .035, attack = .44, release = .64) {
    const depth = time < from ? ease(1 + (time - from) / attack)
      : time > to ? ease(1 - (time - to) / release) : 1;
    return 1 - (1 - floor) * depth;
  }

  const buffers = new WeakMap();
  function buffer(ctx, name) {
    if (!buffers.has(ctx)) buffers.set(ctx, new Map());
    const cache = buffers.get(ctx);
    if (cache.has(name)) return cache.get(name);
    const pcm = stereo(name, ctx.sampleRate);
    const clip = ctx.createBuffer(2, pcm.length / 2, ctx.sampleRate);
    for (let c = 0; c < 2; c++) {
      const data = clip.getChannelData(c);
      for (let i = 0; i < data.length; i++) data[i] = pcm[2 * i + c];
    }
    cache.set(name, clip);
    return clip;
  }

  const api = { stereo, buffer, gapGain, names: Object.keys(cues) };
  if (typeof window !== 'undefined') window.CloseAudio = api;
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
})();
