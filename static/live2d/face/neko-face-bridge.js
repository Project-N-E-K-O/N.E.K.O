/* neko-face-bridge.js — 把表情层（neko-face.js）接到主界面的 Live2D 角色上
 *
 *  - 模型就绪（live2d-model-ready）→ 通用适配器建档（neko-face-adapter.js，结果按模型缓存）→ 挂上 NekoFace
 *  - 拿 AvatarPerformance 的 expression / motion / lookAt 锁：原来的按情绪切表情、待机动作、随机看向自动让开；
 *    点击 / 音乐等更高优先级的表演抢走锁时表情层暂停，锁空出来再接回
 *  - 眨眼交给表情层（关掉 Live2DManager 自己的眨眼）；口型仍由主程序的口型同步负责，表情层只在它之后补「嘴微张」
 *  - 声音：读播放链上的 appState.globalAnalyser（音量 + 音高）
 *  - 文字：assistant_response 派发的 neko-assistant-text-delta → 按句切开；播放时按句间停顿 + 语速把句子对上时间
 *  - 状态：用户打字 / 说话 = 倾听，回合开始还没出声 = 思考，播放中 = 说话
 *
 *  关闭：localStorage.setItem('neko.face.enabled', '0') 后刷新（或页面里设 window.NEKO_FACE_DISABLED = true）
 */
(function (global) {
  'use strict';

  const disabled = () => {
    if (global.NEKO_FACE_DISABLED === true) return true;
    try { return global.localStorage && global.localStorage.getItem('neko.face.enabled') === '0'; } catch (_) { return false; }
  };

  const OWNER = 'neko-face';
  const CAPS = ['expression', 'motion', 'lookAt'];
  // 中文句末标点；英文句号要后面跟空白，且不是小数 / 常见缩写（3.5、Mr.、e.g.）
  const SENT_END = /(?:[。！？!?…~～\n]+|(?<!\b(?:Mr|Mrs|Ms|Dr|Prof|St|Jr|vs|etc|e\.g|i\.e|No))(?<![\d.])\.+(?=\s))["'”’」』）)]*/g;
  const RATE0 = 4.3;              // 中文 TTS 约 4~5 字/秒；按实际停顿不断校正

  // ------------------------------------------------------------ 文字 → 句子（纯函数，测试用）
  function splitSentences(buf) {
    const out = []; let last = 0, m;
    SENT_END.lastIndex = 0;
    while ((m = SENT_END.exec(buf))) {
      const end = m.index + m[0].length, s = buf.slice(last, end).trim();
      if (s.replace(/[\s。！？!?…~～."'”’」』（）()]/g, '').length) out.push(s);
      last = end;
    }
    return { done: out, rest: buf.slice(last) };
  }
  const visibleLen = s => s.replace(/[\s，,。！？!?…~～、；;：:"'“”‘’「」『』（）()\[\]【】*_]/g, '').length;

  // ------------------------------------------------------------ 句子时间轴：句间停顿 + 估计时长
  class Timeline {
    constructor() { this.reset(); }
    reset() { this.rate = RATE0; this.pending = []; this.line = { sentences: [] }; this.cur = null; this.t0 = 0; this.voicedFor = 0; this.silentFor = 0; this.active = false; }
    push(text) { if (text) this.pending.push(text); }
    start(now) { this.active = true; this.t0 = now; this.line = { sentences: [] }; this.cur = null; this.voicedFor = 0; this.silentFor = 0; this.next(now); }
    time(now) { return this.active ? now - this.t0 : 0; }
    next(now) {
      const t = this.time(now);
      if (this.cur) {                                  // 用这一句实际说了多久校正语速
        const took = t - this.cur.start, n = visibleLen(this.cur.text);
        if (took > .4 && n > 2) this.rate = Math.min(7, Math.max(2.5, this.rate * .7 + (n / took) * .3));
        this.cur.end = Math.max(this.cur.start + .2, t);
      }
      const text = this.pending.shift();
      if (!text) { this.cur = null; return false; }
      const est = Math.max(.7, visibleLen(text) / this.rate) + .15;
      this.cur = { text, start: t, end: t + est, est };
      this.line.sentences.push(this.cur);
      return true;
    }
    // 每帧：voiced = 现在有声音。返回 true 表示切到了下一句
    step(now, dt, voiced) {
      if (!this.active) return false;
      if (voiced) { this.voicedFor += dt; this.silentFor = 0; } else this.silentFor += dt;
      const c = this.cur, t = this.time(now);
      if (!c) { if (voiced && this.pending.length) return this.next(now); return false; }
      const el = t - c.start;
      // TTS 一般逐句合成，句与句之间有一小段静音；说到估计时长一半以上又遇到停顿 → 下一句
      const pauseHit = this.silentFor > .22 && this.voicedFor > .4 && el > c.est * .55;
      const overdue = el > c.est * 1.5 && voiced;
      if ((pauseHit || overdue) && this.pending.length) { this.voicedFor = 0; return this.next(now); }
      if (!this.pending.length && el > c.est) c.end = t + .3;     // 最后一句还没说完：往后顺延
      return false;
    }
  }

  // ------------------------------------------------------------ 音频特征（和 demo 同一套）
  function pitch(b, sr) {          // 简单自相关，120~600 Hz
    const n = 1024, minL = Math.floor(sr / 600), maxL = Math.floor(sr / 120);
    let e0 = 0; for (let i = 0; i < n; i++) e0 += b[i] * b[i];
    if (e0 < 1e-4) return 0;
    let best = 0, bl = 0;
    for (let L = minL; L <= maxL; L += 1) {
      let s = 0; for (let i = 0; i < n; i += 2) s += b[i] * b[i + L];
      if (s > best) { best = s; bl = L; }
    }
    return best / (e0 / 2) > 0.45 ? sr / bl : 0;
  }

  // ------------------------------------------------------------ 桥
  const B = {
    face: null, model: null, url: '', session: null, tl: new Timeline(), buf: '', turnId: null,
    speaking: false, envS: 0, fbuf: null, lastNow: 0, raf: 0, gen: 0, wrapped: null, lockRetry: 0, textOnly: null,
    lastKey: -9, lastPointer: -9, yieldUntil: 0, turnGen: 0,
  };
  const YIELD_S = 4;      // 用户点 / 连点角色：让出这么久，点击表情和动作照常播
  const now = () => performance.now() / 1000;
  const mgr = () => global.live2dManager || null;
  const coordinator = () => {
    const api = global.AvatarPerformance;
    return api && typeof api.getDefaultCoordinator === 'function' ? api.getDefaultCoordinator() : null;
  };

  function acquire() {
    const co = coordinator(), m = mgr();
    if (!co || !m || B.session) return !!B.session;
    const ids = typeof m.getAvatarPerformanceAvatarIds === 'function' ? m.getAvatarPerformanceAvatarIds() : ['main-live2d'];
    // 优先级 1：比点击 / 音乐律动这些短表演低，它们来了就让开
    const s = co.acquire({ owner: OWNER, avatarId: ids[0] || 'main-live2d', capabilities: CAPS, priority: 1, onRelease: () => { if (B.session === s) { B.session = null; deactivate(); } } });
    if (s) { B.session = s; activate(); }
    return !!s;
  }
  // 拿到锁才接管模型（停待机动作、呼吸、运行库眨眼，眨眼改由表情层做）；交出锁就原样还回去
  function activate() {
    const m = mgr();
    if (B.face) B.face.setActive(true);
    if (m && B.wrapped) m._suspendEyeBlinkOverride = true;
  }
  function deactivate() {
    const m = mgr();
    if (B.face) B.face.setActive(false);
    if (m && B.wrapped) m._suspendEyeBlinkOverride = B.wrapped.blink;
  }
  // 用户在角色上按下 / 连点：先把锁、眨眼都还给主程序（点击表情、连点表情、点击动作都要过这几把锁），停一会儿再接回
  function yieldToUser(sec) {
    if (!B.face) return;
    B.yieldUntil = now() + (sec || YIELD_S);
    release();
    deactivate();
  }
  function release() {
    const co = coordinator();
    if (co && B.session) { try { co.release(B.session.id, 'neko-face-detach'); } catch (_) {} }
    B.session = null;
  }

  function detach() {
    B.gen++;
    release();
    if (B.face) { try { B.face.destroy(); } catch (_) {} }
    B.face = null; B.model = null;
    const m = mgr();
    if (m && B.wrapped && m._applyTemporaryPoseOverride === B.wrapped.fn) m._applyTemporaryPoseOverride = B.wrapped.orig;
    if (m && B.wrapped) { m._suspendEyeBlinkOverride = B.wrapped.blink; }
    B.wrapped = null;
  }

  function attach(url) {
    if (disabled() || !global.NekoFace || !global.NekoAdapter) return Promise.resolve();
    const m = mgr(); if (!m || !m.currentModel) return Promise.resolve();
    const model = m.currentModel;
    if (B.face && B.model === model) return Promise.resolve();
    // 同一个模型的建档还在进行（脚本加载和 live2d-model-ready 可能同时触发）：复用，别让两次校准交错
    if (B.attaching && B.attaching.model === model) return B.attaching.p;
    const p = attachNow(m, model, url).finally(() => { if (B.attaching && B.attaching.p === p) B.attaching = null; });
    B.attaching = { model, p };
    return p;
  }
  async function attachNow(m, model, url) {
    const gen = ++B.gen;
    if (B.face) detach();
    B.gen = gen;
    let prof = null;
    try {
      prof = await global.NekoAdapter.profile(m.pixi_app || null, model, String(url || ''), { pauseTicker: true });
    } catch (e) { console.warn('[NekoFace] 建档失败，表情层不启用：', e); return; }
    if (gen !== B.gen || m.currentModel !== model || model.destroyed) return;
    B.model = model;
    B.face = new global.NekoFace(model, Object.assign({
      deferActive: true,             // 先不碰模型：拿到表演锁才接管
      getTime: () => B.tl.time(now()),
      // 开了鼠标跟随且鼠标最近 2 秒在动：眼珠让给鼠标；鼠标停着时视线归表情层（移开 / 回看）
      pointerFollow: () => !!m._mouseTrackingEnabled && now() - B.lastPointer < 2,
    }, global.NekoAdapter.toFaceOpts(prof)));
    // 眨眼由表情层做（频率 / 随视线 / 随停顿）：拿到锁时再关主程序的眨眼（activate）
    B.wrapped = { blink: m._suspendEyeBlinkOverride, orig: m._applyTemporaryPoseOverride, fn: null };
    // 主程序在渲染前最后一刻写口型；在它之后补表情带出来的嘴微张
    const orig = m._applyTemporaryPoseOverride;
    const fn = function (core) {
      const r = typeof orig === 'function' ? orig.apply(this, arguments) : undefined;
      if (B.face && B.model === this.currentModel) { try { B.face.lateWrite(core); } catch (_) {} }
      return r;
    };
    B.wrapped.fn = fn; m._applyTemporaryPoseOverride = fn;
    acquire();
    console.log('[NekoFace] 已接管表情：' + (prof.report || []).length + ' 条档案记录');
  }

  // ------------------------------------------------------------ 每帧：音频 → 引擎；句子时间轴；状态
  function frame() {
    B.raf = global.requestAnimationFrame(frame);
    const t = now(), dt = Math.min(.1, Math.max(0, t - (B.lastNow || t))); B.lastNow = t;
    const F = B.face; if (!F) return;
    if (!B.session && t > B.yieldUntil && t - B.lockRetry > 2) { B.lockRetry = t; acquire(); }
    const S = global.appState || {}, an = S.globalAnalyser;
    let f = { env: 0, voiced: false, f0: 0, t };
    if (B.speaking && an && typeof an.getFloatTimeDomainData === 'function') {
      if (!B.fbuf || B.fbuf.length !== an.fftSize) B.fbuf = new Float32Array(an.fftSize);
      an.getFloatTimeDomainData(B.fbuf);
      let s = 0; for (let i = 0; i < B.fbuf.length; i++) s += B.fbuf[i] * B.fbuf[i];
      const env = Math.min(1, Math.sqrt(s / B.fbuf.length) * 5);
      B.envS = env > B.envS ? B.envS + (env - B.envS) * .6 : B.envS + (env - B.envS) * .25;
      const voiced = B.envS > .04;
      f = { env: B.envS, voiced, f0: voiced ? pitch(B.fbuf, an.context ? an.context.sampleRate : 48000) : 0, t };
    } else B.envS *= .8;
    // 没有分析器（音频节点建不起来时会直连输出）：按估计时长逐句推进，引擎仍收到真实的「没听到声音」
    if (B.speaking) { B.tl.step(t, dt, an ? f.voiced : true); F.onAudio(f); }
    else if (B.textOnly) {                       // 没有声音（TTS 关着）：按估计时长走完文字
      B.tl.step(t, dt, true);
      if (!B.tl.cur && !B.tl.pending.length || t > B.textOnly) { B.textOnly = null; B.tl.active = false; F.endSpeech(); }
    } else {
      const userTalk = S.userRecentSpeechTime && (Date.now() - S.userRecentSpeechTime) < 900;
      const typing = t - B.lastKey < 2.5;
      const want = userTalk || typing ? 'listening' : (F.state === 'thinking' ? 'thinking' : 'idle');
      if (F.state !== want && F.state !== 'speaking') F.setState(want);
    }
  }

  // ------------------------------------------------------------ 事件
  function onText(e) {
    const d = (e && e.detail) || {};
    if (d.ttsEnabled === false) return;            // 只显示不朗读的段落不进时间轴
    if (d.turnId && d.turnId !== B.turnId) { B.turnId = d.turnId; B.buf = ''; if (!B.speaking) B.tl.pending = []; }   // 新回合：上一回合没播的句子作废
    if (d.isNewMessage && B.buf.trim()) { B.tl.push(B.buf.trim()); B.buf = ''; }
    B.buf += String(d.text || '');
    const r = splitSentences(B.buf); B.buf = r.rest; r.done.forEach(s => B.tl.push(s));
  }
  function flushText() { if (B.buf.trim()) B.tl.push(B.buf.trim()); B.buf = ''; }
  function onTurnStart(e) {
    const d = (e && e.detail) || {};
    if (d.turnId && d.turnId !== B.turnId) { B.turnId = d.turnId; B.buf = ''; B.tl.pending = []; }
    if (B.face && !B.speaking) B.face.setState('thinking');
  }
  function onSpeechStart() {
    if (!B.face) return;
    B.textOnly = null; B.speaking = true; B.envS = 0;
    if (!B.tl.pending.length) flushText();
    B.tl.start(now()); B.face.speak(B.tl.line);
  }
  function onSpeechEnd() {
    if (!B.speaking) return;
    B.speaking = false; B.tl.active = false; B.tl.pending = [];
    if (B.face) B.face.endSpeech();
  }
  function onSpeechCancel() {     // 用户打断：有声的、纯文字的、还没开始的都停
    const busy = B.speaking || B.textOnly || (B.face && (B.face.state === 'speaking' || B.face.state === 'thinking'));
    B.turnGen++; B.speaking = false; B.textOnly = null; B.tl.active = false; B.tl.pending = []; B.buf = '';
    if (B.face && busy) B.face.endSpeech();
  }
  function onTurnEnd() {
    flushText();
    if (!B.face || B.speaking) return;
    // 一段时间都没出声：TTS 可能关着，按文字估计时长演完
    const id = B.turnId, gen = B.turnGen;
    setTimeout(() => {
      if (gen !== B.turnGen) return;
      if (!B.face || B.speaking || B.turnId !== id || !B.tl.pending.length) { if (B.face && !B.speaking && B.face.state === 'thinking') B.face.setState('idle'); return; }
      const n = B.tl.pending.reduce((a, s) => a + visibleLen(s), 0);
      B.textOnly = now() + Math.min(30, n / RATE0 + 1);
      B.tl.start(now()); B.face.speak(B.tl.line);
    }, 1500);
  }
  function onInput(e) {
    const el = e && e.target;
    if (!el || !(el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && /^(text|search)?$/.test(el.type || '')) || el.isContentEditable)) return;
    B.lastKey = now();
    if (B.face) B.face.userKey();
  }

  function install() {
    if (disabled()) return;
    global.addEventListener('live2d-model-ready', e => { const p = e && e.detail && e.detail.modelPath; attach(typeof p === 'string' ? p : (p && p.url) || ''); });
    global.addEventListener('neko-assistant-text-delta', onText);
    global.addEventListener('neko-assistant-turn-start', onTurnStart);
    global.addEventListener('neko-assistant-turn-end', onTurnEnd);
    global.addEventListener('neko-assistant-speech-start', onSpeechStart);
    global.addEventListener('neko-assistant-speech-end', onSpeechEnd);
    global.addEventListener('neko-assistant-speech-cancel', onSpeechCancel);
    // 点 / 连点角色：在主程序的点击处理之前（捕获阶段）让开
    global.addEventListener('neko:avatar-click-combo-emotion', () => yieldToUser(5), { capture: true });
    global.addEventListener('pointerdown', e => { const m = mgr(), v = m && m.pixi_app && m.pixi_app.view; if (v && e && e.target === v) yieldToUser(); }, { capture: true, passive: true });
    if (global.document) global.document.addEventListener('input', onInput, true);
    global.addEventListener('pointermove', () => { B.lastPointer = now(); }, { passive: true });
    B.raf = global.requestAnimationFrame(frame);
    // 脚本比模型晚加载：模型已经在了就直接接
    const m = mgr();
    if (m && m.currentModel && m.currentModel.internalModel) {
      const s = m.currentModel.internalModel.settings;
      attach((s && s.url) || '');
    }
  }

  global.NekoFaceBridge = { splitSentences, Timeline, visibleLen, attach, detach, yieldToUser, get face() { return B.face; } };
  if (typeof module !== 'undefined' && module.exports) module.exports = { splitSentences, Timeline, visibleLen, _B: B, _yieldToUser: yieldToUser, _onSpeechCancel: onSpeechCancel, _onTurnEnd: onTurnEnd };
  else if (global.requestAnimationFrame) {
    if (global.document && global.document.readyState === 'loading') global.document.addEventListener('DOMContentLoaded', install);
    else install();
  }
})(typeof window !== 'undefined' ? window : globalThis);
