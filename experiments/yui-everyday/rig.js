(() => {
  'use strict';

  const url = '/static/yui-lolita/yui-lolita.model3.json';
  const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
  const unit = x => clamp(x, 0, 1);
  const mix = (x, y, a) => x + (y - x) * a;
  const follow = (x, y, dt, tau) => mix(x, y, 1 - Math.exp(-dt / tau));

  // Keep the richer direction on the clips. NekoFace now accepts five labels,
  // with a missing label for calm/neutral or unrecognized directions.
  const moods = new Map();
  for (const [label, aliases] of Object.entries({
    happy: 'bright satisfied grateful relieved optimistic hopeful praising cheering cute_proud proud confident '
      + 'laughing chuckling excited eager calling playful teasing cute_meow onee tender caring comforting',
    surprised: 'confused curious nervous tense uncertain doubtful afraid scared danger panting shouting hysterical',
    shy: 'cute_beg intimate close ashamed moved nostalgic',
    angry: 'frustrated sulky complaining cross envious jealous scolding disdainful disgusted sarcastic',
    sad: 'depressed regretful crying pessimistic low disappointed lonely resigned sighing apologetic worried anxious sympathetic'
  })) {
    for (const name of [label, ...aliases.split(' ')]) moods.set(name, label);
  }

  // The expression aliases remain in the voice bank. Optional controls for the
  // director are continuous 0..1 amounts, or a boolean for a single beat.
  const amount = value => unit(Number(value) || 0);
  const width = 1600, height = 900;
  const eyeArt = [66, 67, 68, 73, 86];
  const mouthArt = [71, 72, 78];
  const handArt = [74, 75, 76, 77];

  // A positive input is upward travel. Follow the same stroke at several
  // resonant frequencies, so the ear base arrives before the ribbon and tip.
  // Each step is the exact solution for a piecewise-constant drive.
  function secondaryMotion(get, put) {
    const modes = [[38, .54], [29, .51], [22, .47], [17, .43], [14, .42]]
      .map(([w, z]) => ({ w, decay: w * z, rate: w * Math.sqrt(1 - z * z), q: 0, v: 0 }));
    let active = false, tail = 0;
    function reset() {
      for (const m of modes) m.q = m.v = 0;
      active = false;
      tail = 0;
    }
    function update(pose, dt) {
      const drive = clamp(+pose.spring || 0, -1, 1);
      if (!(drive || active)) return;
      tail = drive ? 0 : tail + dt;
      if (pose.photoLook || tail > .9) return reset();
      active = true;
      for (const m of modes) {
        const x = m.q - drive, v = m.v;
        const e = Math.exp(-dt * m.decay), c = Math.cos(dt * m.rate), s = Math.sin(dt * m.rate) / m.rate;
        m.q = drive + e * (x * c + (v + m.decay * x) * s);
        m.v = e * (v * c - (m.w * m.w * x + m.decay * v) * s);
      }
    }
    const lag = i => clamp(modes[i].q, -1.15, 1.15);
    const add = (id, amount) => put(id, clamp(get(id) + amount, -1, 1));
    // Cubism saves the model *before* this overlay and reloads it immediately
    // after drawing, leaving the live physics and editorial poses untouched.
    function apply() {
      if (!active) return;
      const ear = lag(0), fringe = lag(1), bow = lag(2), ends = lag(3), hem = lag(4);
      add(45, .34 * ear); add(46, .29 * fringe); add(47, .23 * bow);
      add(50, .26 * ear + .11 * fringe); add(51, .28 * bow); add(52, .19 * ends);
      add(20, -.59 * fringe); add(21, -.13 * bow);
      add(79, -.11 * bow); add(97, .12 * ends);
      add(36, -.63 * bow); add(43, -.54 * bow - .19 * ends);
      // Outward when floating, gently inward on takeoff. Opposite hair rigs
      // use the same axis but have different authored ranges.
      const spread = q => q < 0 ? q : q * .42;
      add(25, .23 * spread(fringe)); add(26, .26 * spread(bow));
      add(27, .27 * spread(ends)); add(28, .19 * spread(hem));
      add(30, -.35 * spread(bow)); add(31, -.34 * spread(ends));
      add(32, -.29 * spread(hem)); add(33, -.23 * spread(hem));
      add(63, .41 * (ear - ends)); add(99, .63 * ends);
      add(65, -.39 * bow);
      add(58, -.58 * hem); add(59, -.029 * (ends - hem));
    }
    function trail(part, input, output) {
      // Param37..40 on this Yui export have no visible vertical displacement.
      // Pin both ponytails at their ties and bend the free lengths, in model
      // space before projection. The collar bows pivot around their knots.
      const hair = part === 'Part68' || part === 'Part70';
      const collar = part === 'Part48';
      const root = hair ? .55 : collar ? .372 : .298;
      const sway = part === 'Part70' ? mix(lag(3), lag(4), .55) : lag(3);
      const lift = hair ? .019 * sway : .006 * (collar ? lag(2) : sway);
      for (let i = 0; i < input.length; i += 2) {
        const x = input[i], y = input[i + 1];
        const free = hair ? unit((root - y) / .355)
          : unit(Math.hypot(x * .85, root - y) / .052);
        output[i] = x;
        output[i + 1] = y - free * free * lift;
      }
    }
    return { apply, update, reset, trail, get active() { return active; } };
  }

  // All distances below are in half an eye separation, in a basis which
  // follows the *current* Cubism face. The rim and mouth keep their masks:
  // the renderer, clipping pass and anchor queries use the same vertices.
  function cheekMotion(core, spring) {
    const model = core.getModel();
    const parts = new Set([
      'Part13', 'Part14', 'Part16', 'Part17', 'Part18', 'Part19', 'Part20', 'Part21',
      'Part22', 'Part23', 'Part25', 'Part29', 'Part31', 'Part32', 'Part33', 'Part34',
      'l4', 'r2', 'Part35', 'Part36', 'Part38', 'Part41', 'Part42', 'Part43', 'Part44'
    ]);
    const raw = core.getDrawableVertexPositions.bind(core);
    const changed = core.getDrawableDynamicFlagVertexPositionsDidChange.bind(core);
    const meshes = model.drawables.ids.map((id, i) => {
      const part = model.parts.ids[model.drawables.parentPartIndices[i]];
      const loose = ['Part68', 'Part70', 'Part48', 'Part49'].includes(part);
      if (!loose && !parts.has(part) && id !== 'ArtMesh146') return null;
      return { buffer: new Float32Array(raw(i).length), generation: -1, loose, part };
    });
    const eyeL = core.getDrawableIndex('ArtMesh195');
    const eyeR = core.getDrawableIndex('ArtMesh217');
    const lip = core.getDrawableIndex('ArtMesh230');
    let generation = 0, basis, contact;
    const force = { x: 0, y: 0, depth: 0, lens: 0 };
    function center(i) {
      const v = raw(i);
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (let j = 0; j < v.length; j += 2) {
        x0 = Math.min(x0, v[j]); x1 = Math.max(x1, v[j]);
        y0 = Math.min(y0, v[j + 1]); y1 = Math.max(y1, v[j + 1]);
      }
      return { x: (x0 + x1) / 2, y: -(y0 + y1) / 2 };
    }
    function plane() {
      const l = center(eyeL), r = center(eyeR), m = center(lip);
      const x = (l.x + r.x) / 2, y = (l.y + r.y) / 2;
      const dx = r.x - l.x, dy = r.y - l.y, span = Math.max(.01, Math.hypot(dx, dy));
      const c = dx / span, s = dy / span, size = span / 2;
      const mx = ((m.x - x) * c + (m.y - y) * s) / size;
      const my = ((m.y - y) * c - (m.x - x) * s) / size;
      return { x, y, c, s, size, mx, my };
    }

    function bend(input, output) {
      const { x, y, c, s, size, mx, my } = basis;
      const { x: pull, y: drop, depth, lens } = force;
      for (let j = 0; j < input.length; j += 2) {
        const a = input[j] - x, b = -input[j + 1] - y;
        const u = (a * c + b * s) / size, v = (b * c - a * s) / size;
        const nose = v - .42;
        const falloff = Math.exp(-.18 * u * u - .34 * nose * nose);
        const cheek = Math.exp(-.46 * (u - pull) ** 2 - .34 * (v - .65) ** 2);
        const lipFocus = Math.exp(-1.3 * (u - mx) ** 2 - 2.8 * (v - my) ** 2);
        const lensGain = .47 * lens * Math.exp(-.26 * u * u - .36 * nose * nose);
        // The near eye opens into the pulled cheek. The other eye flattens,
        // without moving the outer hair and the collar with the cheek.
        const du = (pull * (.19 * u * u - .34) - .08 * depth * u) * falloff
          + .21 * pull * cheek + u * lensGain
          + (u - mx) * lipFocus * (.3 * lens + .31 * depth);
        const dv = (.55 * drop - .105 * pull * u) * cheek
          + (.16 * depth + .1 * pull * u) * v * falloff
          + .8 * nose * lensGain + .24 * (v - my) * lens * lipFocus;
        output[j] = input[j] + (du * c - dv * s) * size;
        output[j + 1] = input[j + 1] - (dv * c + du * s) * size;
      }
    }

    // Keep Cubism's WASM arrays pristine. Cache the flexible copy for this
    // render only, even when a drawable doubles as a clipping mask.
    const moving = mesh => mesh && (mesh.loose ? spring.active : !!(force.depth || force.lens));
    core.getDrawableVertexPositions = i => {
      const mesh = meshes[i], input = raw(i);
      if (!moving(mesh)) return input;
      if (mesh.generation !== generation) {
        if (mesh.loose) spring.trail(mesh.part, input, mesh.buffer);
        else {
          basis ??= plane();
          bend(input, mesh.buffer);
        }
        mesh.generation = generation;
      }
      return mesh.buffer;
    };
    core.getDrawableDynamicFlagVertexPositionsDidChange = i =>
      moving(meshes[i]) || changed(i);

    function update(pose, t) {
      ++generation;
      basis = null;
      const p = pose.puni;
      if (pose.photoLook) contact = null;
      else if (amount(p?.strength)) {
        contact = {
          x: clamp(+p.x || 0, -1, 1), y: clamp(+p.y || 0, -1, 1),
          depth: amount(p.strength), last: t
        };
      }
      const dt = contact ? Math.max(0, t - contact.last) : 0;
      if (dt > .38) contact = null;
      // Damped release with zero initial velocity. A single input can end in
      // a natural counter-swing without requiring an artificial negative press.
      const release = Math.exp(-13 * dt) * (Math.cos(30 * dt) + 13 / 30 * Math.sin(30 * dt));
      force.depth = contact ? contact.depth * release : 0;
      force.x = contact ? contact.x * force.depth : 0;
      force.y = contact ? contact.y * force.depth : 0;
      force.lens = pose.photoLook ? 0 : amount(pose.bulge);
    }
    return { force, update };
  }

  window.createYuiRig = async function createYuiRig({ resolution = 1.5, seed = 1228 } = {}) {
    const app = new PIXI.Application({
      width, height, resolution: clamp(resolution, 1, 2), autoStart: false,
      backgroundAlpha: 0, antialias: true, preserveDrawingBuffer: true
    });
    const model = await PIXI.live2d.Live2DModel.from(url, { autoInteract: false, autoUpdate: false });
    app.stage.addChild(model);
    model.anchor.set(.5, 0);
    model.position.set(800, 0);
    const im = model.internalModel;
    const core = im.coreModel;
    model.scale.set(900 / im.originalHeight);
    const profile = await NekoAdapter.profile(app, model, url, { vision: false });
    const opts = NekoAdapter.toFaceOpts(profile);
    const get = id => core.getParameterValueById('Param' + id);
    const put = (id, value) => core.setParameterValueById('Param' + id, value);
    const spring = secondaryMotion(get, put);
    const cheeks = cheekMotion(core, spring);

    let face, pose, close, active, time, play, lastTime, lastTick, mouth, gx, gy, weight;
    let trackX, trackY, scaleRms, frameAnchors, simMs, state;
    const beat = {};
    const channels = ['AngleX', 'AngleY', 'AngleZ', 'BodyAngleX', 'BodyAngleY', 'BodyAngleZ'];
    const saved = new Map();
    const engineMath = Object.create(Math);
    engineMath.random = () => {
      state = (Math.imul(1664525, state) + 1013904223) >>> 0;
      return state / 4294967296;
    };
    const Face = window.yuiFaceClass?.({ now: () => simMs }, engineMath) || NekoFace;
    let winkStart, winkHeld;
    let renderedAlpha = 0, lastPixel = -1;
    const pixel = new Uint8Array(4);

    // The Yui model has no named HitAreas. Sample only its transparent render
    // surface, never the composited stage, and only when an input needs a hit.
    function hit(x, y) {
      if (renderedAlpha <= 0 || !Number.isFinite(x) || !Number.isFinite(y)
          || x < 0 || x >= 1600 || y < 0 || y >= 900) return false;
      const gl = app.renderer.gl;
      if (gl.isContextLost()) return false;
      const col = Math.floor(x * gl.drawingBufferWidth / 1600);
      const row = gl.drawingBufferHeight - 1 - Math.floor(y * gl.drawingBufferHeight / 900);
      const index = row * gl.drawingBufferWidth + col;
      if (index !== lastPixel) {
        gl.readPixels(col, row, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
        lastPixel = index;
      }
      return pixel[3] * renderedAlpha >= 24;
    }

    // Use the deformed meshes, including off-screen tips when deciding whether
    // both ears fit a crop. ArtMesh IDs are from yui-lolita.moc3.
    function anchors() {
      if (frameAnchors) return frameAnchors;
      const screen = (x, y) => {
        const p = model.worldTransform.apply(im.localTransform.apply({ x, y }));
        return { x: p.x, y: p.y };
      };
      const center = id => {
        const b = im.getDrawableBounds('ArtMesh' + id);
        return screen(b.x + b.width / 2, b.y + b.height / 2);
      };
      const tip = id => {
        const v = im.getDrawableVertices('ArtMesh' + id);
        let top = Infinity, x = 0, count = 0;
        for (let i = 1; i < v.length; i += 2) top = Math.min(top, v[i]);
        for (let i = 0; i < v.length; i += 2) {
          if (v[i + 1] <= top + 8) { x += v[i]; ++count; }
        }
        // The opaque contour lies just inside the mesh border.
        return screen(x / count, top + 6);
      };
      const mid = (a, b) => ({ x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 });
      const leftEar = tip(169), rightEar = tip(172);
      const leftEye = center(195), rightEye = center(217);
      const eyes = mid(leftEye, rightEye), crown = mid(leftEar, rightEar);
      const head = { x: mix(crown.x, eyes.x, .5), y: mix(crown.y, eyes.y, .5) };
      frameAnchors = {
        head, leftEar, rightEar, leftEye, rightEye, eyes,
        leftPupil: center(193), rightPupil: center(215),
        leftCheek: center(222), rightCheek: center(221), nose: center(219),
        earTop: Math.min(leftEar.y, rightEar.y), mouth: center(230)
      };
      return frameAnchors;
    }

    // Copy only Yui from the last completed draw. This gives the caller an
    // immutable frame independent of DOM, chat, desktop and later animations.
    function snapshot({ x = 0, y = 0, w = width, h = height, scale = 1 } = {}) {
      const photo = document.createElement('canvas');
      photo.width = Math.max(1, Math.round(w * scale));
      photo.height = Math.max(1, Math.round(h * scale));
      const c = photo.getContext('2d');
      c.globalAlpha = renderedAlpha;
      c.imageSmoothingQuality = 'high';
      const sx = app.view.width / width, sy = app.view.height / height;
      c.drawImage(app.view, x * sx, y * sy, w * sx, h * sy, 0, 0, photo.width, photo.height);
      return photo;
    }

    function restore() {
      for (const [id, value] of saved) put(id, value);
      saved.clear();
    }

    function reset(nextSeed = seed) {
      if (face) {
        restore();
        im.off('beforeMotionUpdate', restore);
        im.off('afterMotionUpdate', steer);
        im.off('beforeModelUpdate', direct);
        face.destroy();
      }
      // Avatar calibration and earlier takes both leave momentum behind.
      // Stabilize from the same neutral pose before each new scene.
      for (let i = 0; i < core.getParameterCount(); ++i) {
        core.setParameterValueByIndex(i, core.getParameterDefaultValue(i));
      }
      if (im.physics) {
        im.physics.initialize?.();
        im.physics.stabilization?.(core);
        // Cubism's fixed-step accumulator survives stabilization.
        if ('_currentRemainTime' in im.physics) im.physics._currentRemainTime = 0;
      }
      core.saveParameters();
      state = nextSeed >>> 0;
      active = close = frameAnchors = null;
      renderedAlpha = 0;
      pose = {};
      spring.reset();
      cheeks.update({ photoLook: 'center' }, 0);
      for (const k in beat) delete beat[k];
      time = simMs = play = mouth = gx = gy = weight = trackX = trackY = 0;
      scaleRms = .155;  // A lesson can wait on its opening frame before any speech.
      lastTime = null;
      lastTick = performance.now();
      winkStart = -1;
      winkHeld = false;
      // Save only the six steering inputs, then let Cubism animate the hair,
      // ears and dress. Restore before NekoFace subtracts its own contributions.
      im.on('beforeMotionUpdate', restore);
      face = new Face(model, { ...opts, getTime: () => play });
      im.on('afterMotionUpdate', steer);
      im.on('beforeModelUpdate', direct);
    }

    function energy(frame) {
      return typeof frame === 'number' ? frame : frame?.[0] || 0;
    }

    function speech(line, at, dt) {
      const previous = play;
      const next = line ? Math.max(0, at) : 0;
      const changed = line !== active || previous > next + .09;
      if (changed && active) face.endSpeech();
      // Since #5286 speak() samples getTime() immediately to skip elapsed cues.
      play = next;
      if (changed) {
        active = line;
        if (line) {
          const frames = line.frames || [];
          const sorted = Array.from(frames, energy).filter(r => r > .01).sort((a, b) => a - b);
          scaleRms = clamp(sorted[Math.floor(sorted.length * .93)] || .155, .065, .255);
          face.speak({ sentences: line.sentences || [{
            start: 0, end: line.duration, text: line.faceText ?? line.text ?? ''
          }] }, moods.get(line.mood));
        }
      }
      let env = 0, f0 = 0;
      if (line && play < line.duration) {
        const frames = line.frames || [];
        const fps = line.fps || 60;
        const pos = play * fps;
        const i = Math.floor(pos);
        const a = frames[i], b = frames[i + 1] ?? a;
        env = mix(energy(a), energy(b), pos - i);
        f0 = (pos - i < .5 ? a : b)?.[1] || 0;
        if (!changed) {
          for (let j = Math.max(i - 3, Math.floor(previous * fps) + 1); j < i; ++j) {
            if (energy(frames[j]) * .8 > env) {
              env = energy(frames[j]) * .8;
              f0 = frames[j]?.[1] || 0;
            }
          }
        }
        face.onAudio({ env, voiced: env > .011, f0, t: play });
      }
      const target = .86 * unit((env - .004) / scaleRms) ** .68;
      mouth = follow(mouth, target, dt, target > mouth ? .018 : .037);
    }

    function clear(ids) { for (const id of ids) put(id, 0); }
    function phase(key) {
      if (!pose[key]) { delete beat[key]; return 0; }
      beat[key] ??= time;
      return time - beat[key];
    }

    function steer() {
      for (const id of channels) saved.set(id, get(id));
      const { headX = 0, headY = 0, tilt = 0, bodyX = 0, bodyY = 0, bodyTilt = 0 } = pose;
      const side = pose.side === -1 ? -1 : 1;
      const rest = amount(pose.contented);
      const rub = rest * Math.sin(phase('contented') * 7.5);
      const shy = amount(pose.shy);
      const shakeAt = phase('shake'), nodAt = phase('nod');
      const no = amount(pose.shake) * Math.sin(shakeAt * 15) * Math.exp(-shakeAt * 2.8);
      const yes = amount(pose.nod) * Math.sin(nodAt * 13) * Math.exp(-nodAt * 4);
      const bite = amount(pose.chew) * Math.sin(phase('chew') * 22);
      let ax = get('AngleX') * (1 - .68 * weight) + headX + trackX
        + 14 * no + side * (3 * rub + 4 * rest - 5 * shy);
      let ay = get('AngleY') * (1 - .4 * weight) + headY + trackY
        - 10 * yes - 2 * bite + 4 * rest - 6 * shy;
      let az = get('AngleZ') + tilt + side * (10 * rest + 5 * rub - 3 * shy) - 2 * no;
      let tx = get('BodyAngleX') + bodyX + .3 * (ax - get('AngleX')) + 1.4 * rest * side;
      let ty = get('BodyAngleY') + bodyY - 1.4 * yes + .9 * rub - shy;
      let tz = get('BodyAngleZ') + bodyTilt + side * (2 * rest + rub);
      // Only the head recoils. The director owns the body's jump or lean.
      const push = cheeks.force;
      ax -= push.x * 15;
      ay -= push.y * 9;
      az -= push.x * 9;
      if (close) {
        // Preserve the directed lean, attenuate asynchronous turns from an
        // excited voice line or an old pointer target.
        const quiet = close.hold * (.43 + .42 * close.gaze);
        ax = mix(ax, headX, quiet);
        ay = mix(ay, headY, quiet * .72);
        az = mix(az, tilt, quiet * .68);
      }
      if (pose.photoLook) {
        const dir = (pose.photoSide ?? pose.side) === -1 ? -1 : 1;
        if (pose.photoLook === 'lost') [ax, ay, az, tx, ty, tz] = [28 * dir, 6, -9 * dir, 3 * dir, 0, 0];
        if (pose.photoLook === 'center') [ax, ay, az, tx, ty, tz] = [0, 0, 0, 0, 0, 0];
        if (pose.photoLook === 'together') [ax, ay, az, tx, ty, tz] = [18 * dir, 1, 10 * dir, 4 * dir, .4, 2 * dir];
      }
      put('AngleX', clamp(ax, -30, 30)); put('AngleY', clamp(ay, -30, 30)); put('AngleZ', clamp(az, -30, 30));
      put('BodyAngleX', clamp(tx, -10, 10)); put('BodyAngleY', clamp(ty, -10, 10)); put('BodyAngleZ', clamp(tz, -10, 10));
    }

    function photoPose(kind, side) {
      clear(eyeArt); clear(mouthArt); clear([69, 70]);
      const lost = kind === 'lost', together = kind === 'together';
      put('EyeBallX', lost ? side : together ? .85 * side : 0);
      put('EyeBallY', lost ? .22 : together ? .05 : 0);
      for (const eye of ['L', 'R']) {
        const near = (eye === 'L' ? -1 : 1) === side;
        put('Eye' + eye + 'Open', lost ? (near ? 1.22 : 1.14) : together ? .86 : .98);
        put('Eye' + eye + 'Smile', lost ? 0 : together ? .88 : .55);
        put('Brow' + eye + 'Y', lost ? (near ? .68 : .26) : .55);
        put('Brow' + eye + 'Angle', lost ? .2 : 0);
        put('Brow' + eye + 'Form', 0);
      }
      put('MouthForm', lost ? -.18 : 1);
      put('MouthOpenY', lost ? .29 : together ? .28 : .085);
      put('Cheek', lost ? .79 : .92);
    }

    // ParamCheek alone has no visible response in this export. Warm the
    // artist's existing cheek, nose bridge and inner ear layers in Cubism.
    // Restore the previous color flags after this render, even on a skip.
    const tint = [
      [221,.17,.10], [222,.17,.10], [226,.078,.044],
      [168,.14,.1], [171,.14,.1], [167,.055,.035], [170,.055,.035]
    ].map(([id,g,b]) => ({ index: im.getDrawableIndex('ArtMesh' + id), g, b }))
      .filter(item => item.index >= 0);
    function warm(amount) {
      for (const item of tint) {
        const { index, g, b } = item;
        const { R,G,B,A } = core.getMultiplyColor(index);
        item.wasSet = core.getOverwriteFlagForDrawableMultiplyColors(index);
        if (item.wasSet) item.saved = [R,G,B,A];
        core.setMultiplyColorByRGBA(index, R, G * (1 - g * amount), B * (1 - b * amount), A);
        core.setOverwriteFlagForDrawableMultiplyColors(index, true);
      }
    }
    function restoreTint() {
      for (const { index, wasSet, saved } of tint) {
        if (wasSet) core.setMultiplyColorByRGBA(index, ...saved);
        core.setOverwriteFlagForDrawableMultiplyColors(index, wasSet);
      }
    }

    // Keep the regular rig active under the close-up. Only authored beats
    // override it. A zero envelope is identical to leaving this field out.
    function intimacy(p) {
      if (!p || pose.photoLook || pose.star) return null;
      const gaze = amount(p.gaze), blink = amount(p.blink), soft = amount(p.soft);
      const flush = amount(p.flush), smile = amount(p.smile), part = amount(p.part);
      const k = unit(Math.max(gaze, soft, flush, smile, part, blink) / .4);
      return k ? { gaze, blink, soft, flush, smile, part, hold:k*k*(3-2*k) } : null;
    }

    function closeExpression() {
      const { gaze, blink, soft, smile, part, hold } = close;
      const blend = (id, value) => put(id, mix(get(id), value, hold));
      clear(eyeArt); clear(mouthArt); clear(handArt); clear([69,70]);
      // Counter-rotate just enough to stay in eye contact as the chin tilts.
      // Small independent movements keep the pupils alive within that lock.
      const x = clamp(-get('AngleX') * .014, -.2, .2) + .025 * Math.sin(4.7*time);
      const y = clamp(.06 - get('AngleY') * .009, -.1, .19) + .012 * Math.sin(3.4*time);
      blend('EyeBallX', mix(clamp(get('EyeBallX'), -.48, .48), x, gaze));
      blend('EyeBallY', mix(clamp(get('EyeBallY'), -.26, .28), y, gaze));
      for (const eye of ['L','R']) {
        const s = eye === 'L' ? -1 : 1;
        const open = 1.005 - .103 * soft + s * .011 * Math.sin(2.8*time);
        blend('Eye' + eye + 'Open', open * (1 - blink));
        blend('Eye' + eye + 'Smile', .18 * soft + .44 * smile + .23 * blink);
        const brow = 'Brow' + eye;
        blend(brow + 'Y', .12 + .21 * smile + .05 * soft + s * .05 * Math.sin(3*time));
        blend(brow + 'Angle', .1 + .13 * soft);
        blend(brow + 'Form', .08);
      }
      blend('MouthForm', .085 + .86 * (1 - (1 - smile) ** 1.3));
      // Speech and breath use different sources. Never hold the lips open
      // across consonants or quiet syllables in a recorded clip.
      if (active) put('MouthOpenY', mouth);
      else blend('MouthOpenY', Math.max(mouth, .22 * part));
      // Use the native lids, brows, jaw and ear controls together. Keep
      // the lip envelope above intact whenever the actress is speaking.
      const acting=pose.shyReaction;
      if (acting) {
        const {caught,avoid,press,duck,peek,smile,sidestep,squint,ears}=acting;
        const shift=(id,n,min=-1,max=1)=>put(id,clamp(get(id)+n,min,max));
        shift('EyeBallX', .60*avoid-.43*sidestep);
        shift('EyeBallY', -.45*avoid+.34*peek-.31*sidestep);
        for(const eye of ['L','R']){
          const s=eye==='L'?-1:1;
          const widen=.165*caught-.15*avoid-.095*smile+.10*peek;
          shift('Eye'+eye+'Open',widen*(1-blink),0,1.2);
          shift('Eye'+eye+'Smile',.51*smile+.35*squint,0,1);
          const brow='Brow'+eye;
          shift(brow+'Y',.46*caught-.47*duck+.21*peek+.12*s*sidestep);
          shift(brow+'Angle',-.36*press-.20*sidestep+.12*smile);
          shift(brow+'Form',-.54*press+.29*smile-.18*sidestep);
        }
        shift('MouthForm',-.44*press-.19*caught+.10*smile);
        shift(45, .28*ears-.08*peek);
        shift(50, .22*ears-.03*peek);
      }
    }

    function direct() {
      spring.apply();
      const { blush = 0, action = '' } = pose;
      const rest = Math.max(amount(pose.contented), amount(pose.squint));
      const shy = amount(pose.shy), chew = amount(pose.chew);
      const smile = Math.max(amount(pose.smile), rest, shy * .55, chew * .4);
      // Reserve large eye symbols and hand switches for deliberate beats.
      // e.g. the wrong photo must never be hidden by an automatic hand gesture.
      if (!pose.autoProps || weight > .5) {
        clear(eyeArt); clear(mouthArt); clear(handArt); clear([69, 70]);
      }
      const lip = get('MouthOpenY') * (active ? .26 : 1);
      const bite = chew ? chew * (.25 + .22 * Math.sin((time - beat.chew) * 22)) : 0;
      put('MouthOpenY', Math.max(mouth, lip, bite,amount(pose.expect)));
      if(pose.stern) {
        const k=amount(pose.stern)
        for(const eye of ['L','R']){
          put('Brow'+eye+'Angle',mix(get('Brow'+eye+'Angle'),-.93,k))
          put('Brow'+eye+'Form',mix(get('Brow'+eye+'Form'),-.6,k))
          put('Brow'+eye+'Y',mix(get('Brow'+eye+'Y'),-.52,k))
          put('Eye'+eye+'Open',mix(get('Eye'+eye+'Open'),.77,k))
        }
        put('MouthForm',mix(get('MouthForm'),-.76,k))
      }
      put('Cheek', Math.max(get('Cheek'), unit(blush), shy, .84 * rest));
      if (weight > .001 || shy > 0) {
        const away = shy * (1 - weight);
        put('EyeBallX', mix(get('EyeBallX'), gx, weight) - away * (pose.side === -1 ? -1 : 1) * .45);
        put('EyeBallY', mix(get('EyeBallY'), gy, weight) - away * .44);
      }
      if (smile > 0) {
        put('MouthForm', mix(get('MouthForm'), 1, smile));
        for (const eye of ['L', 'R']) {
          const open = 'Eye' + eye + 'Open';
          put(open, get(open) * (1 - .28 * smile) * (1 - rest));
          put('Eye' + eye + 'Smile', Math.max(get('Eye' + eye + 'Smile'), smile));
          put('Brow' + eye + 'Y', mix(get('Brow' + eye + 'Y'), .45, smile * .8));
        }
      }
      const push = cheeks.force;
      // A nuzzle deforms the cheek too, but Yui should still shut her eyes.
      const press = amount(push.depth) * (1 - rest);
      const wide = Math.max(amount(pose.wide), press, .45 * push.lens * (1 - rest));
      if (wide && !pose.star && !pose.squeeze && !pose.photoLook) {
        clear(eyeArt); clear(mouthArt);
        for (const eye of ['L', 'R']) {
          const sign = eye === 'L' ? -1 : 1;
          const id = 'Eye' + eye + 'Open';
          put(id, mix(get(id), 1.34 + .12 * push.x * sign, wide));
          put('Eye' + eye + 'Smile', get('Eye' + eye + 'Smile') * (1 - wide));
          const brow = 'Brow' + eye + 'Y';
          put(brow, mix(get(brow), .78 - .14 * push.x * sign, wide));
        }
        put('MouthForm', mix(get('MouthForm'), -.55, press));
        if (!active) {
          put('MouthOpenY', Math.max(get('MouthOpenY'), .55 * press, .17 * wide));
          if (press > .65) put(72, 1); // Yui's own panic mouth, idle beats only.
        }
      }
      if (['lost', 'center', 'together'].includes(pose.photoLook)) {
        photoPose(pose.photoLook, (pose.photoSide ?? pose.side) === -1 ? -1 : 1);
        if (pose.photoLook === 'center' && pose.star) put(68, amount(pose.star));
      } else if (pose.star) {
        clear(eyeArt);
        put(68, amount(pose.star));
        put('EyeLOpen', 1.08); put('EyeROpen', 1.08);
        put(88, .65 * Math.sin(time * 6)); put(89, .65 * Math.sin(time * 6 + 1));
      } else if (pose.squeeze) {
        clear(eyeArt); put(66, 1);
      } else if (rest < .1) {
        const age = time - winkStart;
        if (age >= 0 && age < .38) {
          const a = Math.min(1, age / .075, (.38 - age) / .15);
          clear(eyeArt);
          put('EyeLOpen', get('EyeLOpen') * (1 - a));
          put('EyeROpen', Math.max(get('EyeROpen'), .93 * a));
          put('EyeLSmile', Math.max(get('EyeLSmile'), a));
        }
      }
      if (close) closeExpression();
      if (!action) return;
      clear(handArt);
      if (action === 'heart') { put(72, 0); put(74, 1); }
      if (action === 'cover') {
        put(76, 1);
        put(94, .52 + .42 * Math.sin(time * 12));
      }
      if (action === 'wave' || action === 'both') {
        put(75, 1);
        put(95, .95 * Math.sin(time * 10));
        if (action === 'both') {
          put(77, 1);
          put(96, -.93 * Math.sin(time * 10 + .35));
        }
      }
    }

    function draw(ctx, t, nextPose = {}, line = null, at = 0) {
      const tick = performance.now();
      const elapsed = lastTime === null ? 1 / 60 : t > lastTime ? t - lastTime : (tick - lastTick) / 1000;
      const dt = clamp(elapsed, .001, .1);
      lastTick = tick;
      lastTime = time = t;
      simMs += dt * 1000;
      pose = nextPose;
      close = intimacy(pose.intimacy);
      spring.update(pose, dt);
      cheeks.update(close ? { photoLook:'center' } : pose, time);
      speech(line, at, dt);
      if (pose.wink && !winkHeld) winkStart = time;
      winkHeld = !!pose.wink;
      const { x = 800, y = 350, h = 1900, alpha = 1, lookAt } = pose;
      const aim = Number.isFinite(lookAt?.x) && Number.isFinite(lookAt?.y);
      const focus = unit(pose.focus ?? (aim ? 1 : 0));
      const dx = aim ? Math.tanh((lookAt.x - x) / (.115 * h)) : clamp(pose.gx ?? 0, -1, 1);
      const dy = aim ? Math.tanh((y - lookAt.y) / (.125 * h)) : clamp(pose.gy ?? 0, -1, 1);
      // An eye saccade finishes before the head catches up. Keep the old
      // gx/gy path independent so a timed headX/headY is never added twice.
      if (focus > 0) {
        gx = follow(gx, dx, dt, .023);
        gy = follow(gy, dy, dt, .026);
      }
      weight = follow(weight, focus, dt, focus > weight ? .038 : .082);
      trackX = follow(trackX, aim ? dx * 20 * focus : 0, dt, .135);
      trackY = follow(trackY, aim ? dy * 14 * focus : 0, dt, .148);
      model.scale.set(h / im.originalHeight);
      model.position.set(x, y - h / 6);
      model.update(dt * 1000);
      if (close?.flush) {
        warm(close.flush);
        try { app.renderer.render(app.stage); }
        finally { restoreTint(); }
      } else app.renderer.render(app.stage);
      frameAnchors = null;
      lastPixel = -1;
      ctx.save();
      ctx.globalAlpha *= unit(alpha);
      renderedAlpha = ctx.globalAlpha;
      ctx.drawImage(app.view, 0, 0, width, height);
      ctx.restore();
    }

    reset();
    return { draw, hit, reset, anchors, snapshot, mood: label => face.setMood(moods.get(label)), poke: () => face.poke() };
  };
})();
