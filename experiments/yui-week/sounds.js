// Week at the desk. Identical PCM for the browser and the frame-based film mixer.
;(function (root) {
  'use strict';
  const api = root.WeekAudio ||= {};
  const peaks = { tap: 0.175, tick: 0.14, pop: 0.24, bite: 0.275, shutter: 0.31, caught: 0.107, oops: 0.109 };
  const tau = 2 * Math.PI;
  const hz = key => 440 * 2 ** ((key - 69) / 12);
  const effects = new Map();

  // Produce each short cue once. A raised-cosine release keeps its last sample at zero.
  function cue(name, length, draw, target = 0.17) {
    effects.set(name, { length, draw, target });
  }
  function effect(name, sr = 48000) {
    const cue = effects.get(name);
    if (!cue) throw new Error('Unknown effect ' + name);
    const { length, draw, target } = cue;
    const data = new Float32Array(Math.ceil(sr * length));
    function add(offset, duration, volume, sample) {
      const begin = Math.round(offset * sr);
      const count = Math.min(data.length - begin, Math.round(duration * sr));
      for (let i = 0; i < count; i++) {
        const x = Math.min(1, (count - 1 - i) / (sr * 0.018));
        data[begin + i] += sample(i / sr) * volume * (0.5 - 0.5 * Math.cos(Math.PI * x));
      }
    }
    function pluck(at, key, gain, decay = 0.085) {
      const f = hz(key);
      add(at, decay * 4, gain, t => {
        const a = tau * f * (t + 0.00016 * (1 - Math.exp(-t / 0.022)));
        const body = Math.sin(a) + 0.41 * Math.sin(2.001 * a) * Math.exp(-18 * t)
          + 0.19 * Math.sin(3.004 * a) * Math.exp(-34 * t);
        const pick = 0.23 * Math.sin(5.022 * a) * Math.exp(-132 * t);
        return (body + pick) * (1 - Math.exp(-t / 0.0016)) * Math.exp(-t / decay);
      });
    }
    function knock(at, f, level, decay) {
      add(at, 6 * decay, level, t => {
        const a = tau * f * t;
        const wood = Math.sin(a) + 0.55 * Math.sin(1.62 * a) + 0.36 * Math.sin(2.73 * a);
        return wood * (1 - Math.exp(-t / 0.0007)) * Math.exp(-t / decay);
      });
    }
    // Seeded, band-limited friction for brittle surfaces and moving parts.
    function friction(seed, lo, hi) {
      const a = 1 - Math.exp(-tau * lo / sr), b = 1 - Math.exp(-tau * hi / sr);
      let low = 0, mid = 0, high = 0;
      return () => {
        seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
        high += b * (seed / 2147483648 - 1 - high);
        mid += b * (high - mid);
        low += a * (mid - low);
        return mid - low;
      };
    }
    draw({ add, pluck, knock, sr, friction });
    let peak = 0;
    for (const sample of data) peak = Math.max(peak, Math.abs(sample));
    if (peak) {
      for (let i = 0; i < data.length; i++) data[i] *= (peaks[name] ?? target) / peak;
    }
    return data;
  }

  cue('tick', 0.16, ({ knock }) => {
    knock(0, 870, 1, 0.024);
    knock(0.013, 1550, 0.32, 0.009);
  });
  cue('start', 0.47, ({ pluck }) => {
    pluck(0, 69, 0.83, 0.072);
    pluck(0.105, 78, 1, 0.091);
    pluck(0.116, 62, 0.61, 0.08);
  });
  cue('tap', 0.11, ({ knock }) => {
    knock(0, 1240, 1, 0.009);
    knock(0.036, 740, 0.69, 0.012);
  });
  cue('caught', 0.42, ({ add, knock, sr }) => {
    // A quick bend up, then the string suddenly goes slack.
    let phase = 0;
    add(0, 0.35, 1, t => {
      const u = t / 0.35;
      phase += tau * 349 * (1 + 0.13 * Math.sin(6.1 * u) - 0.68 * u ** 1.64) / sr;
      const reed = Math.sin(phase) + 0.42 * Math.sin(2 * phase) + 0.15 * Math.sin(3.01 * phase);
      return reed * Math.sin(Math.PI * u) ** 0.6;
    });
    knock(0.305, 525, 0.54, 0.019);
  });
  cue('win', 0.84, ({ pluck }) => {
    pluck(0, 62, 0.89);
    pluck(0.095, 66, 0.81);
    pluck(0.202, 69, 0.91);
    pluck(0.36, 74, 1, 0.12);
    pluck(0.373, 54, 0.46, 0.11);
  });
  cue('wink', 0.35, ({ pluck }) => pluck(0, 74, 1));
  cue('bite', 0.31, ({ add, friction, knock }) => {
    // A closed-mouth tick on the second crunch.
    knock(0.105, 372, 0.52, 0.016);
    add(0.187, 0.121, 0.36, t => {
      const tone = tau * (410 * t + 2.88 * (1 - Math.exp(-t / 0.010)));
      return Math.sin(tone) * (1 - Math.exp(-t * 880)) * Math.exp(-t * 49);
    });
    // A brittle shell breaks into smaller grains as the jaw closes.
    const crack = friction(4307, 780, 7800), crunch = friction(107, 220, 1950);
    for (const [at, level, decay] of [[0, 0.88, 0.012], [0.009, 1, 0.008], [0.028, 0.57, 0.014],
      [0.039, 0.65, 0.006], [0.062, 0.36, 0.008], [0.092, 0.66, 0.018], [0.11, 0.51, 0.007],
      [0.121, 0.57, 0.015], [0.157, 0.44, 0.009], [0.189, 0.25, 0.013], [0.224, 0.16, 0.007]]) {
      add(at, decay * 5, level, t => {
        const grains = Math.tanh(2.9 * crack()) * Math.exp(-t / decay);
        const body = Math.tanh(3.8 * crunch()) * Math.exp(-t / (decay * 1.64));
        return (grains + 0.83 * body) * (1 - Math.exp(-t * 4700));
      });
    }
  });
  cue('shutter', 0.54, ({ add, knock, friction }) => {
    const curtain = friction(526, 700, 4300), frame = friction(817, 130, 1130);
    for (const [at, gain, f] of [[0, 0.83, 509], [0.019, 0.42, 900], [0.043, 0.28, 613],
                                [0.112, 1, 294], [0.125, 0.64, 578], [0.153, 0.22, 420]]) {
      knock(at, f, gain * 0.43, 0.011);
      add(at, 0.081, gain, t => (1 - Math.exp(-t * 5200)) *
        (1.3 * curtain() * Math.exp(-t * 118) + 1.65 * frame() * Math.exp(-t * 61)));
    }
    // Rollers ease up to speed and release the paper.
    const paper = friction(371, 320, 2600);
    add(0.168, 0.365, 0.124, t => {
      const u = t / 0.365;
      const motor = tau * (96 * t + 29 * t * t + 0.012 * Math.sin(tau * 14 * t));
      const rasp = paper() * (1.18 + 0.34 * Math.cos(motor * 0.31));
      return (rasp + 0.19 * Math.sin(motor) + 0.08 * Math.sin(3 * motor)) * Math.sin(Math.PI * u) ** 0.58;
    });
  }, 0.2);
  cue('pop', 0.175, ({ add, knock }) => {
    // The membrane snaps and the air pocket shrinks in a quick upward sweep.
    knock(0, 1630, 0.18, 0.0035);
    add(0, 0.175, 1, t => {
      const phase = tau * (910 * t - 14.3 * (1 - Math.exp(-t / 0.022)));
      const air = Math.sin(phase) + 0.23 * Math.sin(2.03 * phase) * Math.exp(-t * 65);
      return air * (1 - Math.exp(-t * 810)) * Math.exp(-t * 40);
    });
  });

  // A small rubber stamp settles on the paper.
  function press({ add, knock, friction }, level) {
    const pad = friction(235, 80, 1100), paper = friction(913, 550, 5400);
    knock(0.008, hz(50), 0.58 * level, 0.039);
    knock(0.011, 348, 0.28 * level, 0.025);
    add(0, 0.135, level, t => {
      const impact = 2.7 * pad() + 1.03 * paper() * Math.exp(-t * 78);
      return impact * (1 - Math.exp(-t * 950)) * Math.exp(-t * 43);
    });
    // The pad lifts with a quiet tack and the handle settles.
    add(0.135, 0.081, level * 0.47, t =>
      (pad() + 0.84 * paper()) * (1 - Math.exp(-t * 730)) * Math.exp(-t * 60));
    knock(0.151, 471, 0.14 * level, 0.013);
  }
  cue('stamp', 0.27, tools => press(tools, 1), 0.2);
  cue('print', 0.82, ({ add, knock, friction, sr }) => {
    const stock = friction(513, 380, 5100), rollers = friction(851, 78, 720);
    let shaft = 0;
    knock(0, 415, 0.22, 0.012);
    knock(0.044, 231, 0.29, 0.016);
    add(0.04, 0.64, 1, t => {
      const speed = (1 - Math.exp(-t * 35)) * (1 - Math.exp((t - 0.64) * 28));
      shaft += tau * (17.8 + 1.1 * Math.sin(tau * 2 * t)) * speed / sr;
      const tooth = (0.5 + 0.5 * Math.cos(shaft)) ** 5;
      const motor = 0.091 * Math.sin(shaft * 9) + 0.044 * Math.sin(shaft * 27);
      return speed * (motor + (0.36 + 0.57 * tooth) * rollers() + (0.12 + 0.16 * tooth) * stock());
    });
    // The loose edge brushes the slot as the last roller lets go.
    add(0.48, 0.31, 0.31, t =>
      stock() * Math.sin(Math.PI * t / 0.31) ** 2 * (0.9 + 0.22 * Math.sin(135 * t)));
    knock(0.661, 267, 0.25, 0.018);
    knock(0.696, 584, 0.09, 0.012);
  }, 0.18);
  cue('seal', 1.1, tools => {
    press(tools, 0.76);
    const { pluck, add } = tools;
    // Answer the D-major start cue with a lilting sixth and a soft bell.
    pluck(0.072, 57, 0.5, 0.104);
    pluck(0.103, 66, 0.72, 0.091);
    pluck(0.207, 69, 0.61, 0.081);
    pluck(0.306, 71, 0.79, 0.099);
    pluck(0.463, 69, 0.56, 0.072);
    pluck(0.558, 50, 0.53, 0.13);
    pluck(0.574, 66, 0.43, 0.126);
    pluck(0.591, 74, 0.85, 0.126);
    add(0.599, 0.501, 0.25, t => {
      const a = tau * hz(86) * t;
      const chime = Math.sin(a) + 0.38 * Math.sin(1.003 * a) + 0.16 * Math.sin(2.6 * a);
      return chime * (1 - Math.exp(-t * 350)) * Math.exp(-t * 8.6);
    });
  }, 0.19);
  cue('oops', 0.49, ({ add, friction, sr }) => {
    const rosin = friction(733, 1060, 5800);
    let phase = 0;
    add(0, 0.485, 1, t => {
      // Briefly hold the high note before the finger slides down the string.
      const u = Math.max(0, Math.min(1, (t - 0.072) / 0.345));
      const note = 74 - 18.7 * u * u * (3 - 2 * u) + 0.24 * Math.sin(tau * 6.4 * t);
      const f = hz(note);
      phase += tau * f / sr;
      let bow = 0;
      for (let n = 1; n <= 9; n++) {
        const body = 0.48 + 0.62 / (1 + ((n * f - 520) / 160) ** 2)
          + 0.43 / (1 + ((n * f - 2320) / 410) ** 2);
        bow += Math.sin(n * phase) * body / n;
      }
      const env = (1 - Math.exp(-t * 104)) * (1 - Math.exp((t - 0.485) * 24));
      return (bow + rosin() * (0.1 + 0.33 * Math.exp(-t * 46))) * env * (1 - 0.24 * u);
    });
  });


  // Brushed fur and a low, pulsing purr. No live input or external samples.
  cue('pet', 0.68, ({ add, knock, friction, pluck }) => {
    const fur = friction(19789, 280, 1950), throat = friction(3234, 80, 670);
    knock(0.018, 272, 0.083, 0.024);
    pluck(0.074, 69, 0.26, 0.089);
    pluck(0.228, 74, 0.325, 0.078);
    for (const [start, length, level] of [[0, 0.234, 0.31], [0.24, 0.32, 0.156]]) {
      add(start, length, level, t => {
        const v = Math.sin(Math.PI * t / length);
        return v ** 1.6 * Math.tanh(fur() * 3.2) * (0.71 + 0.2 * Math.sin(tau * 19 * t));
      });
    }
    add(0.034, 0.635, 1, t => {
      const a = tau * (23 * t + 1.6 * t * t + 0.040 * Math.sin(18 * t));
      const pulse = 0.5 + 0.5 * Math.sin(a);
      const purr = 0.19 * Math.sin(5 * a) + 0.105 * Math.sin(8 * a) + 0.067 * Math.sin(12 * a);
      return (0.09 + 0.32 * pulse) * (purr + 1.25 * throat()) * Math.sin(Math.PI * t / 0.635) ** 0.67;
    });
  }, 0.142);

  cue('paper', 0.35, ({ add, knock, friction }) => {
    const sheet = friction(20219, 470, 6100), edge = friction(4739, 110, 1090);
    for (const [start, length, level] of [[0, 0.13, 0.53], [0.074, 0.205, 1], [0.244, 0.1, 0.31]]) {
      add(start, length, level, t => {
        const env = Math.sin(Math.PI * t / length);
        return env ** 1.5 * (sheet() + 2.6 * edge()) * (0.74 + 0.25 * Math.sin(121 * t));
      });
    }
    knock(0.238, 274, 0.12, 0.013);
    knock(0.25, 413, 0.072, 0.012);
  }, 0.207);

  // Same three felt strings descending into the small form, then rising again.
  function fold({ add, pluck, knock, friction }, returning) {
    const air = friction(8609, 200, 2700);
    add(0, 0.33, 0.52, t => {
      const u = t / 0.33;
      return Math.sin(Math.PI * u) ** 1.7 * air() * (0.47 + (returning ? u : 1 - u));
    });
    const keys = returning ? [66, 69, 74] : [74, 69, 66];
    for (let i = 0; i < keys.length; i++) pluck(0.024 + i * 0.082, keys[i], 0.57 + i * 0.08, 0.052 + i * 0.017);
    if (!returning) {
      knock(0.231, 255, 0.53, 0.025);
      knock(0.282, 220, 0.32, 0.024);
    } else pluck(0.206, 62, 0.38, 0.098);
  }
  cue('cat', 0.56, tools => fold(tools, false), 0.144);
  cue('back', 0.62, tools => fold(tools, true), 0.144);
  cue('star', 0.71, ({ add }) => {
    for (const [at, key, level] of [[0, 81, 1], [0.078, 86, 0.71], [0.173, 90, 0.45]]) {
      add(at, 0.53, level, t => {
        const a = tau * hz(key) * t;
        const bell = Math.sin(a) + 0.18 * Math.sin(2.36 * a) * Math.exp(-25 * t) + 0.22 * Math.sin(1.006 * a);
        return (1 - Math.exp(-t * 396)) * bell * Math.exp(-t * 8.7);
      });
    }
  }, 0.109);
  cue('stop', 0.29, ({ knock, pluck }) => {
    knock(0, 418, 0.58, 0.013);
    pluck(0.012, 64, 0.78, 0.047);
    pluck(0.078, 57, 0.54, 0.043);
  }, 0.147);

  // A UI click must never eat the shutter or the tail of a bite.
  function lane(id) {
    if (['tap', 'tick', 'pop'].includes(id)) return 'ui';
    if (['bite', 'pet', 'cat', 'back', 'shutter', 'stamp'].includes(id)) return 'action';
    if (['paper', 'print'].includes(id)) return 'paper';
    return 'accent';
  }
  const players = new WeakMap();
  function create(ctx, output = ctx.destination) {
    const cached = players.get(ctx);
    if (cached && cached.output === output) return cached;
    const buffers = new Map();
    const playing = new Map();
    function stop(channel) {
      const last = playing.get(channel);
      if (!last) return;
      playing.delete(channel);
      if (ctx.state === 'closed') return;
      const now = ctx.currentTime;
      const end = now + (channel === 'music' ? 0.012 : 0.006);
      if (last.at >= now) last.source.stop(now);
      else {
        last.gain.gain.setValueAtTime(1, now);
        last.gain.gain.linearRampToValueAtTime(0, end);
        last.source.stop(end);
      }
    }
    function hush(includeMusic = true) {
      for (const channel of playing.keys()) if (includeMusic || channel !== 'music') stop(channel);
    }
    function play(channel, name) {
      if (ctx.state === 'closed') return;
      if (name === 'hush' || name == null) return stop(channel);
      const key = channel + '/' + name;
      if (!buffers.has(key)) {
        const pcm = channel === 'music' ? api.theme(name, ctx.sampleRate) : api.effect(name, ctx.sampleRate);
        const buffer = ctx.createBuffer(1, pcm.length, ctx.sampleRate);
        buffer.getChannelData(0).set(pcm);
        buffers.set(key, buffer);
      }
      stop(channel);
      const source = ctx.createBufferSource();
      const gain = ctx.createGain();
      source.buffer = buffers.get(key);
      source.connect(gain);
      gain.connect(output);
      source.onended = () => {
        source.disconnect();
        gain.disconnect();
        if (playing.get(channel)?.source === source) playing.delete(channel);
      };
      const at = ctx.currentTime;
      playing.set(channel, { source, gain, at });
      source.start(at);
      return source;
    }
    const player = {
      output, hush,
      music: name => play('music', name),
      sfx: name => name === 'hush' ? hush(false) : play(lane(name), name)
    };
    players.set(ctx, player);
    return player;
  }
  Object.assign(api, { create, effect, lane, effects: Array.from(effects.keys()) });
  root.SparkSound = ctx => create(ctx).sfx;
})(typeof window === 'undefined' ? module.exports : window);
