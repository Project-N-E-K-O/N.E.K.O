/**
 * 一次靠近的表情。宿主给出已经过的秒数，不在角色身上挂计时器或动作。
 * 在 NekoFace 的 beforeModelUpdate 末尾调用一次 apply(face, cue)。
 * 此时 Cubism 已保存底姿，绘制后自行 loadParameters。中断时停止传 cue 即可。
 */
(function (global) {
  'use strict';

  const timing = {
    a: { start: .18,  peak: .88,  end: 3.33, blink: .245, laugh: 1.74 },
    b: { start: .095, peak: .86,  end: 3.20, blink: .293, laugh: 1.97 },
    c: { start: .25,  peak: 1.05, end: 3.28, blink: .53,  laugh: 2.18 }
  };
  const clamp = (n, lo, hi) => Math.min(hi, Math.max(lo, n));
  const mix = (a, b, k) => a + (b - a) * k;
  function smooth(n) {
    const x = clamp(n, 0, 1);
    return x * x * (3 - 2 * x);
  }

  // A 一眼认出，B 侧过耳朵听，C 躲一下再回看。先看、再靠近、最后才笑。
  // 头部为角度，视线为相对中性点的比例，其余强度均为 0..1。
  function sample(variant, elapsed, side = 1, chat = false, manner) {
    if (variant === 'cushion' && Number.isFinite(elapsed) && elapsed > 0 && elapsed < 2.57) {
      const t = elapsed, dir = side < 0 ? -1 : 1;
      const bump = (center, radius) => 1 - smooth(Math.abs(t - center) / radius);
      const first = bump(.4, .33), second = bump(.96, .32);
      const both = first + second, roll = (first - second) * dir;
      const peek = smooth((t - 1.15) / .38);
      return {
        look: smooth(t / .19) * (1 - smooth((t - 1.88) / .69)), gaze: peek,
        headX: 8 * roll, headY: -9 * both + 2 * peek, tilt: -8 * roll + 5 * peek,
        gx: .36 * roll, gy: -.5 * (1 - peek), blink: bump(.46, .12) + bump(1.05, .1),
        soft: .48, flush: .33 * peek, smile: .45 * both + .52 * peek
      };
    }
    if (variant !== 'a' && variant !== 'b' && variant !== 'c') return null;
    const { start, peak, end, blink, laugh } = timing[variant];
    if (!Number.isFinite(elapsed) || elapsed <= 0 || elapsed >= end) return null;
    const a = variant === 'a', b = variant === 'b', dir = side < 0 ? -1 : 1;
    const ramp = (from, to) => smooth((elapsed - from) / (to - from));
    const span = (i, j, k, l) => ramp(i, j) * (1 - ramp(k, l));
    const flutter = (at, hold) => span(at, at + .064, at + .064 + hold, at + .205 + hold);
    const look = span(.025, .18, end - .64, end);
    const dip = span(.025, .21, .28, .79);
    const shoulder = span(start, peak - .08, end - .93, end - .13);
    const lean = span(start + .065, peak + .053, end - .88, end - .043);
    const settle = span(peak - .16, peak + .10, peak + .14, peak + .42);
    const chin = span(1.51, 1.92, 2.01, 2.41);
    const ear = b ? span(.28, .77, .98, 1.84) : 0;
    const shy = variant === 'c' ? span(.17, .46, .70, 1.21) : 0;
    const away = a ? span(2.45, 2.68, 2.75, end) : b ? span(2.26, 2.45, 2.58, end) : span(2.03, 2.29, 2.48, 2.86);
    const gaze = a ? span(.435, .75, 2.45, 3.04) : b ? span(.70, 1.21, 2.33, 2.92)
      : span(.78, 1.07, 2.05, 2.36) + .82 * span(2.58, 2.82, 2.91, 3.22);
    const bright = a ? span(.77, 1.48, 2.66, end) : b ? span(1.30, 1.94, 2.58, end) : span(1.05, 1.73, 2.60, end);
    const beat = {
      look, gaze,
      headX: dir * ((b ? 13 : a ? -6 : 6) * lean + 6 * dip - 5 * away + 5 * ear - 15 * shy),
      headY: -7 * dip + 1.3 * settle - (b ? 2.9 : 1.6) * lean - 4.1 * chin - (variant === 'c' ? 6.1 : 0) * away + 3 * ear,
      tilt: dir * ((b ? 11.5 : a ? -5.6 : 7.3) * lean + (a ? 2.7 : -1.6) * bright + 1.7 * dip + 4.5 * ear - 13 * shy),
      gx: dir * (.23 * dip - .28 * away + (b ? .16 : -.13) * (1 - gaze) * shoulder + .19 * ear - .35 * shy),
      gy: -.23 * dip - .15 * (1 - gaze) * shoulder - .22 * away,
      blink: flutter(blink, a ? .012 : b ? .042 : .034) + flutter(laugh, a ? .079 : b ? .066 : .087),
      soft: (b ? .85 : .57) * look + .15 * bright,
      flush: clamp((a ? .25 : b ? .28 : .53) * lean + .38 * bright + .14 * away, 0, 1),
      smile: .18 * look + .17 * shoulder + .56 * bright
    };
    return chat ? conversation(beat, variant, elapsed, dir, span, manner) : beat;
  }

  // 日常对话沿用原来靠近的身位。眼睛先看过去，在说话间隙才放松嘴角。
  // 这一层只接收到本轮的时间、方向和语音状态，不接触消息正文。
  function conversation(beat, variant, t, dir, span, manner) {
    if (variant !== 'c') {
      const listen = variant === 'b';
      const notice = span(.08, .31, .37, .75);
      const nod = listen ? span(1.42, 1.76, 1.86, 2.19) : span(1.1, 1.36, 1.4, 1.72);
      const soften = span(1.24, 1.89, 2.33, 2.96);
      beat.headY += 3.6 * notice - (listen ? 5.2 : 2.6) * nod;
      beat.gy += .17 * notice;
      beat.brow = .32 * notice - .18 * nod;
      beat.ears = (listen ? .32 : .18) * notice - .13 * nod;
      beat.earSide = dir * (listen ? .28 : .12) * span(.33, .69, .94, 1.6);
      beat.corner = (listen ? .37 : .68) * soften + .12 * notice;
      beat.flush *= listen ? .24 : .46;
      return beat;
    }

    // 好奇时先眨一下，再睁眼端详，最后才撤回一步。听到笑声时不要跟着大幅闭眼。
    if (manner === 'curious') {
      const see = span(.31, .84, 1.92, 2.33);
      const check = span(.94, 1.32, 1.64, 2.18);
      const hesitate = span(1.67, 1.98, 2.04, 2.41);
      const ask = span(2.04, 2.42, 2.70, 3.16);
      beat.gaze = .85 * span(.43, .67, 1.05, 1.31) + .95 * ask;
      beat.gx = dir * (.42 * check - .38 * hesitate);
      beat.gy = -.32 * check + .20 * ask;
      beat.headX = dir * (9 * check - 6 * hesitate - 3 * ask);
      beat.headY = -5 * see - 6 * check + 6 * ask;
      beat.tilt = dir * (-12 * see + 4 * check + 9 * ask);
      beat.blink = span(.19, .30, .47, .66) + .20 * hesitate;
      beat.brow = .30 * see - .21 * check + .37 * ask;
      beat.purse = .85 * hesitate;
      beat.soft = .28 + .21 * check + .18 * ask;
      beat.flush = .23 * see + .80 * span(1.32, 2.15, 2.66, 3.26);
      beat.smile = .17 + .14 * check + .68 * ask;
      beat.corner = .14 + .21 * see - .42 * hesitate + .69 * ask;
      beat.ears = .25 * see - .38 * hesitate + .19 * ask;
      beat.earSide = .19 * dir * check;
      return beat;
    }

    // 轻声说话时把一侧耳朵送过来。先侧身，停一下，用眼睛找回来，头再慢慢扶正。
    if (manner === 'soft') {
      const near = span(.10, .89, 2.04, 3.22);
      const offer = span(.63, 1.57, 2.11, 2.84);
      const shy = span(.94, 1.42, 1.72, 2.28);
      const peek = span(1.64, 2.03, 2.58, 3.09);
      beat.gaze = .72 * span(.07, .38, .56, .99) + .98 * peek;
      beat.gx = dir * (-.50 * offer + .33 * peek);
      beat.gy = -.42 * shy + .16 * peek;
      beat.headX = dir * (8 * near + 9 * offer - 6 * peek);
      beat.headY = 2 * near - 12 * shy + 3 * peek;
      beat.tilt = dir * (8 * near + 10 * offer - 11 * span(2.1, 2.62, 2.72, 3.2));
      beat.blink = .76 * span(1.07, 1.26, 1.29, 1.53);
      beat.brow = -.25 * shy + .19 * peek;
      beat.purse = .56 * shy;
      beat.soft = .29 + .46 * offer + .19 * peek;
      beat.flush = .84 * span(.48, 1.72, 2.15, 3.25);
      beat.smile = .22 + .15 * near + .56 * peek;
      beat.corner = .26 - .45 * shy + .57 * peek;
      beat.ears = -.16 * shy + .20 * peek;
      beat.earSide = .28 * dir * offer;
      return beat;
    }

    // 想凑过去看，又察觉自己挨得有点近。视线先躲，耳朵和下巴稍慢半拍。
    // 偷看时头还没抬起来，红晕比笑意退得更迟。
    const first = span(.06, .26, .31, .62);
    const turn = span(.23, .52, .63, 1.04);
    const contact = span(.62, 1.03, 1.29, 1.60);
    const catchBreath = span(1.01, 1.26, 1.33, 1.57);
    const away = span(1.31, 1.54, 1.86, 2.19);
    const tuck = span(1.45, 1.83, 1.96, 2.53);
    const closed = span(1.60, 1.75, 1.91, 2.18);
    const peek = span(1.99, 2.24, 2.36, 2.64);
    const meet = span(2.05, 2.35, 2.65, 3.11);
    const grin = span(1.69, 2.16, 2.43, 3.12);
    const lips = span(1.25, 1.53, 1.66, 1.93);
    beat.gaze = contact + .91 * meet;
    beat.gx = dir * (.34 * first - .57 * turn + .68 * away - .31 * peek);
    beat.gy = .08 * first - .27 * turn - .61 * away + .38 * peek;
    beat.headX = dir * (-12 * turn + 3 * contact + 13 * tuck - 5 * meet);
    beat.headY = 3 * first - 5 * turn + 3 * catchBreath - 15 * tuck + 3 * meet;
    beat.tilt = dir * (-10 * turn + 7 * contact + 12 * tuck - 6 * meet);
    beat.blink = span(.37, .45, .48, .62) + closed;
    beat.brow = .34 * catchBreath - .51 * tuck + .30 * peek;
    beat.purse = lips;
    beat.soft = .18 + .37 * turn + .35 * tuck + .40 * grin;
    beat.flush = .12 * first + .43 * span(.27, 1.21, 2.59, 3.27)
      + .55 * span(1.21, 1.98, 2.38, 3.17);
    beat.smile = .17 + .18 * contact - .15 * lips + .80 * grin;
    beat.corner = .11 + .22 * contact - .53 * lips + .77 * grin;
    beat.ears = .15 * first - .13 * turn + .21 * catchBreath - .36 * tuck + .15 * peek;
    beat.earSide = dir * (.11 * turn - .12 * tuck + .07 * meet);
    return beat;
  }

  // 避让换眼、整套表情和参数预览。不要把作者的闭眼或手动表情清掉。
  function occupied(face, count) {
    if (face._test && face.clock < face._test.until) return true;
    if (face.bigOn && face.clock >= face.bigOn.at) return true;
    for (const key of ['star', 'heart', 'money', 'swirl', 'tear', 'tearful', 'squeeze', 'halfLid', 'speechless', 'sleep']) {
      const p = face.P['s_' + key];
      if (!p || !(p.i >= 0 && p.i < count && p.max > p.min)) continue;
      if (face._symOut?.[key] > .05) return true;
      // 用户直接打开的图层不会出现在表情引擎的输出里。
      if (Math.abs(face.core.getParameterValueByIndex(p.i) - p.def) > .05 * (p.max - p.min)) return true;
    }
    return false;
  }

  // 这版悠怡的 ParamCheek 不改变画面。只在已核对的模型上给脸颊、鼻梁和猫耳原画添暖色。
  // 固定的绘制索引也要核对网格 ID 和顶点数，模型更新后宁可跳过。
  const yuiLayers = new Map([
    // drawable → [ArtMesh, vertices, green, blue]
    [202, [221, 46, .17, .10]], [337, [222, 46, .17, .10]], [365, [226, 46, .078, .044]],
    [154, [168, 257, .14, .10]], [157, [171, 257, .14, .10]],
    [153, [167, 189, .055, .035]], [156, [170, 189, .055, .035]]
  ]);
  const blushDraws = new WeakMap();

  function prepareYuiBlush(face, im, renderer) {
    const { model, core } = face;
    const moc = im.settings?.moc || im.settings?.json?.FileReferences?.Moc;
    if (!/(?:^|[/\\])yui-lolita\.moc3(?:[?#].*)?$/.test(moc) ||
        core.getParameterCount?.() !== 137 || core.getDrawableCount?.() !== 413 ||
        typeof renderer.getModel !== 'function' || renderer.getModel() !== core ||
        typeof core.getOverwriteFlagForModelMultiplyColors !== 'function' ||
        typeof core.getOverwriteFlagForDrawableMultiplyColors !== 'function' ||
        typeof core.getMultiplyColor !== 'function' || typeof renderer.drawModel !== 'function') return null;
    for (const [i, [mesh, vertices]] of yuiLayers) {
      if (core.getDrawableId?.(i) !== 'ArtMesh' + mesh || core.getDrawableVertexCount?.(i) !== vertices) return null;
    }

    // PIXI 在同一次 _render 内执行 update → im.draw → renderer.drawModel。
    // 不改镜头的 im.draw，不写 Cubism 颜色和覆盖标志，用户自定义的颜色优先。
    const draw = renderer.drawModel, color = core.getMultiplyColor;
    const ownDraw = Object.hasOwn(renderer, 'drawModel'), ownColor = Object.hasOwn(core, 'getMultiplyColor');
    let strength = 0, armed = false;
    function warm(i) {
      const c = color.call(this, i), layer = yuiLayers.get(i);
      if (!layer || this !== core || core.getOverwriteFlagForDrawableMultiplyColors(i)) return c;
      return { R: c.R, G: c.G * (1 - layer[2] * strength), B: c.B * (1 - layer[3] * strength), A: c.A };
    }
    function release() {
      if (!armed) return;
      armed = false;
      model.off?.('destroy', release);
      if (renderer.drawModel !== paint) return;
      if (ownDraw) renderer.drawModel = draw;
      else delete renderer.drawModel;
    }
    function paint(...args) {
      if (renderer.drawModel !== paint || this !== renderer) return draw.apply(this, args);
      release();
      const manager = global.live2dManager, view = manager?.pixi_app?.renderer;
      if (!face.enabled || model.destroyed || face.model !== model || model.internalModel !== im || im.renderer !== renderer ||
          im.coreModel !== core || renderer.getModel() !== core || core.getMultiplyColor !== color ||
          (manager && manager.currentModel !== model) || view?.renderTexture?.current ||
          view?.objectRenderer?.renderingToScreen === false || core.getOverwriteFlagForModelMultiplyColors() ||
          !Reflect.set(core, 'getMultiplyColor', warm)) return draw.apply(this, args);
      try { return draw.apply(this, args); }
      finally {
        if (core.getMultiplyColor === warm) {
          if (ownColor) core.getMultiplyColor = color;
          else delete core.getMultiplyColor;
        }
      }
    }
    return amount => {
      if (renderer.drawModel !== draw || !Reflect.set(renderer, 'drawModel', paint)) return false;
      armed = true;
      strength = amount;
      // 更新后跳过绘制（或更新抛错）也不能让下一次截图带上这帧的腮红。
      if (global.queueMicrotask) global.queueMicrotask(release);
      else Promise.resolve().then(release);
      if (model.off) model.on?.('destroy', release);
      return true;
    };
  }

  function yuiBlush(face, amount) {
    const im = face.model?.internalModel, renderer = im?.renderer;
    if (!(amount > 0) || !Number.isFinite(amount) || !renderer || im.coreModel !== face.core) return false;
    let cached = blushDraws.get(face);
    if (!cached || cached.im !== im || cached.renderer !== renderer || cached.core !== face.core) {
      cached = { im, renderer, core: face.core, arm: prepareYuiBlush(face, im, renderer) };
      blushDraws.set(face, cached);
    }
    return cached.arm?.(Math.min(1, amount)) || false;
  }

  function apply(face, cue) {
    if (!cue || !face?.enabled || face.model?.destroyed || !face.P || !face.core) return false;
    const { variant, elapsed, side, weight = 1 } = cue;
    if (!Number.isFinite(weight) || weight <= 0) return false;
    const beat = cue.beat || sample(variant, elapsed, side, cue.chat, cue.manner);
    if (!beat?.look) return false;
    const w = beat.look * Math.min(1, weight);
    const { P, prof, core } = face;
    const lipSync = face.model?.internalModel?.motionManager?.lipSyncIds;
    const count = core.getParameterCount?.() ?? Infinity;
    if (occupied(face, count)) return false;
    // A full blink already happened. Let #5286 count it towards the normal
    // interval, so a second automatic blink does not interrupt the next glance.
    if (cue.chat && beat.blink * w > .94 && face.blink && Number.isFinite(face.clock)) {
      face.blink.last = face.clock;
      face.blink.double = false;
      face.blink.next = Math.max(face.blink.next, face.clock + .86);
    }
    // 同一参数可能同时对应左右眼。嘴部与口型优先，即使档案里其他通道误用了同一编号。
    const used = new Set([P.mouthOpen?.i, P.mouthUp?.i, P.mouthDown?.i]);
    let changed = yuiBlush(face, beat.flush * w);
    function channel(key, goal) {
      const p = P[key];
      if (!p || !Number.isInteger(p.i) || p.i < 0 || p.i >= count || used.has(p.i) ||
          !(p.min < p.max) || !Number.isFinite(p.def) || prof?.blockedIds?.includes(p.id) || lipSync?.includes(p.id)) return;
      const value = core.getParameterValueByIndex(p.i);
      const next = goal(value, p);
      if (!Number.isFinite(next)) return;
      used.add(p.i);
      if (next !== value) {
        core.setParameterValueByIndex(p.i, clamp(mix(value, next, w), p.min, p.max));
        changed = true;
      }
    }
    function axis(key, target, amount) {
      let result = 0;
      channel(key, (value, p) => {
        const base = face._neutral ? face._neutral(p) : p.def;
        if (!(p.min < base && base < p.max)) return value;
        const want = base + target * (target < 0 ? base - p.min : p.max - base);
        const next = mix(value, want, amount);
        const final = mix(value, next, w);
        result = (final - base) / (final < base ? base - p.min : p.max - base);
        return next;
      });
      return result;
    }

    // 只有明确独立的双向嘴角通道可以微调。说话时降低权重，开口量始终归口型层。
    if (beat.corner != null && P.mouthForm?.min < 0 && P.mouthForm.max > 0 &&
        !P.mouthUp && !P.mouthDown && !Object.values(P).some(p => p !== P.mouthForm && p?.i === P.mouthForm.i)) {
      axis('mouthForm', beat.corner, cue.voiced ? .43 : .88);
    }
    used.add(P.mouthForm?.i);
    // 保留底层呼吸、点头。向镜头回看时抵消转头造成的眼珠偏移。
    const yaw = axis('angleX', beat.headX / 30, .72);
    const pitch = axis('angleY', beat.headY / 30, .67);
    axis('angleZ', beat.tilt / 30, .76);
    // Authored poses stay inside the model's calibrated body channels.
    for (const k of ['bodyX', 'bodyY', 'bodyZ']) if (Number.isFinite(beat[k])) axis(k, beat[k], .78);
    const x = clamp(-yaw * .42, -.2, .2) + .025 * Math.sin(4.7 * elapsed);
    const y = clamp(.06 - pitch * .27, -.1, .19) + .012 * Math.sin(3.4 * elapsed);
    const intent = cue.chat && variant === 'c' ? .90 : .66;
    const focus = mix(face._ptrFollow ? .18 : intent, .95, beat.gaze);
    axis('eyeBallX', mix(beat.gx, x, beat.gaze), focus);
    axis('eyeBallY', mix(beat.gy, y, beat.gaze), focus);

    for (const eye of ['L', 'R']) {
      const sign = eye === 'L' ? -1 : 1;
      channel('eye' + eye + 'Open', (value, p) => {
        const shut = p.def - p.min >= p.max - p.def ? p.min : p.max;
        const open = 1.005 - .103 * beat.soft + sign * .011 * Math.sin(2.8 * elapsed);
        const blink = eye === 'L' && beat.wink ? Math.max(beat.blink, beat.wink) : beat.blink;
        const want = shut + (p.def - shut) * open * (1 - blink);
        return shut === p.min ? Math.min(value, want) : Math.max(value, want);
      });
      channel('eye' + eye + 'Smile', (value, p) => {
        const smile = .18 * beat.soft + .44 * beat.smile + .23 * beat.blink;
        return Math.max(value, mix(p.def, p.max, smile));
      });
      axis('brow' + eye + 'Y', .12 + .21 * beat.smile + .05 * beat.soft + sign * .05 * Math.sin(3 * elapsed) + (beat.brow || 0), cue.chat ? .77 : .55);
      axis('brow' + eye + 'A', .1 + .13 * beat.soft - .4 * (beat.purse || 0), .5);
      if (beat.purse != null) axis('brow' + eye + 'F', .23 * beat.smile - .50 * beat.purse, .75);
    }
    // 只叠加已校准方向的耳朵，保留物理更新与模型原有的不对称。
    if (beat.ears != null && Array.isArray(prof?.ears)) {
      for (const { id, side, up } of prof.ears) {
        if (!up) continue;
        const offset = side === 'L' ? beat.earSide : side === 'R' ? -beat.earSide : 0;
        const change = up * (beat.ears + offset);
        channel('ear:' + id, (value, p) => value + change * (change < 0 ? p.def - p.min : p.max - p.def));
      }
    }
    const blush = prof?.sym?.blush;
    if (blush && blush.id === P.cheek?.id && blush.fade !== false && beat.flush > 0) {
      channel('cheek', (value, p) => {
        const on = blush.on ?? p.max;
        const want = mix(p.def, on, beat.flush);
        return on >= p.def ? Math.max(value, want) : Math.min(value, want);
      });
    }
    return changed;
  }

  global.NekoPresence = { sample, apply };
  if (typeof module !== 'undefined' && module.exports) module.exports = global.NekoPresence;
})(typeof window !== 'undefined' ? window : globalThis);
