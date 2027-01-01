// A shared D-major greeting. Day seven completes the two-note knock from day one.
;(function (root) {
  'use strict';
  const api = root.WeekAudio ||= {};
  const tau = 2 * Math.PI;
  const themes = new Map();
  // [seconds, MIDI key, velocity, amount of wood in the attack]
  function set(name, length, peak, notes) {
    themes.set(name, { length, peak, notes });
  }
  const knock = [[0, 62, 0.91, 0.91], [0.268, 66, 1, 0.73]];
  set('day1', 1.23, 0.108, knock);
  set('day2', 1.37, 0.093, [
    [0, 66, 0.81, 0.58], [0.167, 69, 0.92, 0.42], [0.206, 59, 0.4, 0],
    [0.415, 66, 0.64, 0.15]
  ]);
  set('day3', 1.59, 0.088, [
    [0, 62, 0.92, 0.45], [0.48, 69, 0.9, 0.17], [0.513, 64, 0.54, 0]
  ]);
  set('day4', 1.44, 0.092, [
    [0, 69, 0.95, 0.56], [0.157, 66, 0.8, 0.44], [0.362, 62, 0.7, 0.25],
    [0.387, 55, 0.48, 0]
  ]);
  set('day5', 1.61, 0.083, [
    [0, 62, 0.83, 0.36], [0.203, 66, 0.87, 0.15], [0.381, 71, 0.74, 0.11],
    [0.482, 81, 0.33, 0]
  ]);
  set('day6', 1.26, 0.094, [
    [0, 62, 0.79, 0.83], [0.133, 64, 0.92, 0.72], [0.266, 69, 1, 0.65], [0.28, 57, 0.45, 0]
  ]);
  set('day7', 1.67, 0.093, [
    ...knock, [0.504, 69, 0.73, 0.18], [0.536, 59, 0.47, 0]
  ]);
  set('finish', 1.98, 0.118, [
    [0, 62, 0.83, 0.63], [0.268, 66, 0.97, 0.48], [0.486, 69, 0.73, 0.19],
    [0.820, 50, 0.59, 0.11], [0.842, 59, 0.36, 0], [0.867, 66, 0.46, 0], [0.893, 74, 0.78, 0.08]
  ]);
  // Alternate paths through lessons one and two use the same greeting.
  themes.set('day8', themes.get('day1'));
  themes.set('day9', themes.get('day2'));
  // Also accept cues from the earlier three-scene prototype.
  themes.set('door', themes.get('day1'));
  set('newPage', 1.36, 0.079, [[0, 66, 0.83, 0.46], [0.206, 69, 1, 0.22], [0.232, 59, 0.44, 0]]);
  set('photo', 1.49, 0.078, [[0, 69, 0.87, 0.19], [0.355, 64, 1, 0.38], [0.378, 57, 0.39, 0]]);

  function render(name, sr = 48000) {
    const theme = themes.get(name);
    if (!theme) throw new Error('Unknown theme ' + name);
    const pcm = new Float32Array(Math.ceil(sr * theme.length));
    for (const [offset, key, velocity, wood] of theme.notes) {
      const from = Math.round(sr * offset);
      const f = 440 * 2 ** ((key - 69) / 12);
      const damping = 3.9 + (key - 62) * 0.042;
      const end = Math.min(pcm.length, from + Math.round(sr * 1.41));
      for (let i = from; i < end; i++) {
        const t = (i - from) / sr;
        const phase = tau * f * t;
        // Muted electric piano. The tine softens faster than the resonating bar.
        const tine = 0.42 * velocity * Math.exp(-16 * t) * Math.sin(2.003 * phase);
        const bar = 0.77 * Math.sin(phase + tine) + 0.23 * Math.sin(phase + tau * 0.83 * t);
        const piano = (bar + 0.132 * Math.sin(2.009 * phase) * Math.exp(-8 * t))
          * (1 - Math.exp(-148 * t)) * Math.exp(-damping * t);
        let knock = 0;
        if (wood && t < 0.16) {
          const body = tau * (139 + f * 0.24) * t;
          knock = wood * (Math.sin(body) + 0.53 * Math.sin(1.71 * body) + 0.27 * Math.sin(3.16 * body))
            * (1 - Math.exp(-950 * t)) * Math.exp(-54 * t);
        }
        const release = Math.min(1, (end - i - 1) / (sr * 0.13));
        pcm[i] += velocity * (0.61 * piano + knock) * (0.5 - 0.5 * Math.cos(Math.PI * release));
      }
    }

    // Very short reflections leave the dry note close to the listener.
    for (const [delay, level] of [[0.029, 0.088], [0.051, 0.062], [0.094, 0.044]]) {
      const lag = Math.round(sr * delay);
      for (let i = pcm.length - 1; i >= lag; i--) pcm[i] += level * pcm[i - lag];
    }
    let peak = 0;
    for (let i = 0; i < pcm.length; i++) {
      pcm[i] *= Math.min(1, (pcm.length - 1 - i) / (0.07 * sr));
      peak = Math.max(peak, Math.abs(pcm[i]));
    }
    const gain = theme.peak / (peak || 1);
    for (let i = 0; i < pcm.length; i++) pcm[i] *= gain;
    return pcm;
  }
  // Six short gestures. Keep the piano's D-major colour, but give each
  // physical contact a distinct attack. The same data feeds the offline mixer.
  const baseEffect = api.effect;
  const gestures = {
    bounce: [.245, .193, ({ tone, rub, layer }) => {
      // One low landing, a spring unloading, then a much smaller second hop.
      rub(0, .048, .29, 78, 1160);
      tone(0, .071, .76, 218, 114, .012);
      layer(.003, .231, .84, t => {
        const a = tau * 276 * t - 11.3 * Math.sin(tau * 9.6 * t) * Math.exp(-t * 14);
        return (Math.sin(a) + .22 * Math.sin(2.03 * a)) * (1 - Math.exp(-t * 440)) * Math.exp(-t * 18);
      });
      tone(.108, .112, .285, 306, 468, .018);
    }],
    squish: [.305, .129, ({ tone, rub }) => {
      // Pressure builds gradually. The material slips, then peels away.
      rub(0, .145, .22, 130, 1100);
      tone(.003, .159, .58, 436, 187, .078, .28, .015);
      tone(.024, .109, .18, 787, 440, .039, .16, .013);
      rub(.145, .058, .13, 550, 2400);
      tone(.141, .138, .44, 220, 430, .039);
    }],
    pounce: [.235, .219, ({ tone, rub }) => {
      // Air arrives first, then the pad, then the toes briefly touch glass.
      rub(0, .086, .86, 285, 2200, .66);
      rub(.057, .085, .8, 96, 1210, .14);
      tone(.065, .158, 1, 245, 100, .013, .28);
      tone(.065, .071, .33, 453, 307, .012);
      for (const [i, hz] of [1194, 1512, 965].entries()) {
        tone(.068 + i * .009, .046, .19 - i * .034, hz, hz * .98, .01);
      }
    }],
    tickle: [.315, .115, ({ tone, rub }) => {
      // The last two fluttering strokes come closer together.
      for (const [at, hz, v] of [[0, 339, .84], [.084, 411, 1], [.154, 370, .76], [.212, 475, .62]]) {
        rub(at, .065, .37 * v, 380, 2450);
        tone(at + .005, .089, .63 * v, hz, hz * 1.39, .023, .21, .006);
      }
    }],
    idea: [.465, .122, ({ bell }) => {
      bell(0, 880, .78);
      bell(.123, 659.255, 1);
      bell(.131, 329.628, .33);
    }],
    snap: [.539, .246, ({ bell, data, sr }) => {
      // Match the camera already on the desk. Only the two curtains belong
      // here. A pair of answers takes the place of the paper feed motor.
      const shutter = baseEffect('shutter', sr);
      const n = Math.round(.168 * sr);
      for (let i = 0; i < n; i++) data[i] = shutter[i] * Math.min(1, (n - 1 - i) / (.018 * sr));
      bell(.138, 739.989, .086);
      bell(.213, 880, .099);
    }]
  };
  function effect(name, sr = 48000) {
    if (!Object.hasOwn(gestures, name)) return baseEffect(name, sr);
    const [length, target, draw] = gestures[name];
    const data = new Float32Array(Math.ceil(sr * length));
    function layer(start, duration, volume, sample) {
      const at = Math.round(start * sr);
      const n = Math.min(data.length - at, Math.round(duration * sr));
      for (let i = 0; i < n; i++) {
        const fade = Math.min(1, (n - 1 - i) / (.014 * sr));
        data[at + i] += volume * sample(i / sr) * (.5 - .5 * Math.cos(Math.PI * fade));
      }
    }
    function tone(at, length, volume, from, to, bend, overtone = .22, attack = .002) {
      // Integral of an exponential pitch glide. Continuous phase even when
      // changing direction or switching sample rates.
      layer(at, length, volume, t => {
        const a = tau * (to * t + (from - to) * bend * (1 - Math.exp(-t / bend)));
        return (Math.sin(a) + overtone * Math.sin(2.015 * a) * Math.exp(-t * 18))
          * (1 - Math.exp(-t / attack)) * Math.exp(-t * 3.65 / length);
      });
    }
    function bell(at, f, v) {
      layer(at, .33, v, t => {
        const a = tau * f * t;
        return (Math.sin(a) + .24 * Math.sin(1.005 * a) + .15 * Math.sin(2.42 * a) * Math.exp(-27 * t))
          * (1 - Math.exp(-t * 470)) * Math.exp(-12 * t);
      });
    }
    let seed = 21529;
    function rub(at, length, volume, low, high, peak = .42) {
      let a = 0, b = 0, c = 0;
      const lp = 1 - Math.exp(-tau * high / sr), hp = 1 - Math.exp(-tau * low / sr);
      layer(at, length, volume, t => {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        a += lp * (seed / 2147483648 - 1 - a);
        b += lp * (a - b);
        c += hp * (b - c);
        const u = t / length;
        const env = Math.sin(.25 * tau * Math.min(u / peak, (1 - u) / (1 - peak)));
        return Math.tanh((b - c) * 3.5) * env * env;
      });
    }
    draw({ tone, rub, bell, layer, data, sr });
    let peak = 0;
    for (const v of data) peak = Math.max(peak, Math.abs(v));
    for (let i = 0; i < data.length; i++) data[i] *= target / peak;
    return data;
  }
  api.effect = effect;
  api.effects.push(...Object.keys(gestures));

  Object.assign(api, { theme: render, themes: Array.from(themes.keys()) });
  root.lessonChime = (ctx, name) => api.create(ctx).music(name);
  if (typeof window === 'undefined') module.exports = root;
})(typeof window === 'undefined' ? require('./sounds.js') : window);
