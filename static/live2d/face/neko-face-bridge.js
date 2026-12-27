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
  const TYPING_TOPIC = 'neko-face-typing';
  // 中文句末标点；英文句号要后面跟空白（中间可隔闭引号），且不是常见缩写（Mr.、e.g.）；小数 3.5 后面没有空白，本来就不切
  const SENT_END = /(?:[。！？!?…~～\n]+|(?<!\b(?:Mr|Mrs|Ms|Dr|Prof|St|Jr|vs|etc|e\.g|i\.e|No))(?<!\.)\.+(?=["'”’」』）)]*\s))["'”’」』）)]*/g;
  const RATE0 = 4.3;              // 中文 TTS 约 4~5 字/秒；按实际停顿不断校正

  // ------------------------------------------------------------ 文字 → 句子（纯函数，测试用）
  function splitSentences(buf) {
    const out = []; let last = 0, m;
    SENT_END.lastIndex = 0;
    while ((m = SENT_END.exec(buf))) {
      const end = m.index + m[0].length, s = buf.slice(last, end).trim();
      if (s.replace(/[\s。！？!?…~～."'”’」』（）()]/g, '').length) out.push(s);
      else if (/[()（）\[\]［］【】〈〉〔〕「」『』]/.test(s)) { if (out.length) out[out.length - 1] += s; else out.push(s); }   // 只剩括号的碎片也要过括号栈（分块到达的「）」）
      last = end;
    }
    return { done: out, rest: buf.slice(last) };
  }
  // 「读多久」的单位按一个汉字算：假名 / 韩文音节读得快一些；拉丁字母按词（一个词约 1.5 个汉字的时长）
  const visibleLen = s => {
    s = String(s || '');
    const han = (s.match(/[\u3400-\u9fff\uf900-\ufaff]/g) || []).length;
    const kana = (s.match(/[\u3040-\u30ff]/g) || []).length, hangul = (s.match(/[\uac00-\ud7af]/g) || []).length;
    const WORD = /[A-Za-z\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff]+(?:'[A-Za-z]+)?/g, NUM = /\d+(?:[.,]\d+)?/g;
    const words = (s.match(WORD) || []).length, nums = (s.match(NUM) || []).length;
    // 其它文字（阿拉伯文、泰文……）：按字母数粗估，不让长句被估成最短时长
    const rest = s.replace(/[\u3400-\u9fff\uf900-\ufaff\u3040-\u30ff\uac00-\ud7af]/g, '').replace(WORD, '').replace(NUM, '');
    const other = (rest.match(/\p{L}/gu) || []).length;
    return han + kana * .6 + hangul * .8 + words * 1.5 + nums * 1.5 + other * .4;
  };

  // 真正读出来的长度：和后端 TtsBracketStripper 同一套规则——逐字扫描，闭括号只和栈顶配对才出栈；
  //  栈外不配对的闭括号照常读，栈里不配对的丢掉；括号段整个不读（括号种类和它的 _PAIRS 一致）
  const BR_PAIRS = { '(': ')', '（': '）', '[': ']', '［': '］', '【': '】', '〈': '〉', '〔': '〕', '「': '」', '『': '』' };
  const BR_CLOSE = new Set(Object.values(BR_PAIRS));
  const ST_IN = '\uE000', ST_OUT = '\uE001';       // 私用区字符：标出跨句的旁白段（情绪分析前去掉）
  function scanSpoken(text, stack) {
    let out = '';
    for (const c of String(text || '')) {
      if (BR_PAIRS[c]) stack.push(BR_PAIRS[c]);
      else if (BR_CLOSE.has(c)) { if (stack.length && stack[stack.length - 1] === c) stack.pop(); else if (!stack.length) out += c; }
      else if (!stack.length) out += c;
    }
    return out;
  }
  const stripStage = s => scanSpoken(String(s || '').replace(/\uE000[^\uE001]*\uE001/g, ''), []);
  const spokenLen = s => visibleLen(stripStage(s));
  // 括号跨句：「（低头。叹气。）你好。」切成三句时，前两句各缺一半括号。按流记下括号栈（同后端），
  // 把每句里落在括号里的那段用私用区字符包起来，每句单独看也知道哪段是旁白；原文字照样交给情绪分析
  function balanceStage(text) {
    const st = B.brStack || (B.brStack = []);
    let out = st.length ? ST_IN : '';
    for (const c of String(text)) {
      if (BR_PAIRS[c]) { if (!st.length) out += ST_IN; st.push(BR_PAIRS[c]); out += c; }
      else if (BR_CLOSE.has(c) && st.length) { out += c; if (st[st.length - 1] === c) { st.pop(); if (!st.length) out += ST_OUT; } }
      else out += c;
    }
    if (st.length > 16) st.splice(0, st.length - 16);
    return st.length ? out + ST_OUT : out;
  }

  // ------------------------------------------------------------ 句子时间轴：句间停顿 + 估计时长
  class Timeline {
    constructor() { this.reset(); }
    reset() { this.rate = RATE0; this.pending = []; this.line = { sentences: [] }; this.cur = null; this.t0 = 0; this.voicedFor = 0; this.silentFor = 0; this.active = false; this.textOnly = false; }
    push(text) { if (text) this.pending.push(text); }
    // textOnly：没有声音，按估计时长切句，也不拿来校正语速
    start(now, textOnly) { this.active = true; this.textOnly = !!textOnly; this.t0 = now; this.line = { sentences: [] }; this.cur = null; this.voicedFor = 0; this.silentFor = 0; this.next(now); }
    // 已经拿出来演过的句子（纯文字演出中途真的出声时放回去重来）
    taken() { return this.line.sentences.map(x => x.text); }
    // 按当前语速估一串句子要多久
    estimate(list) { return list.reduce((a, x) => a + (spokenLen(x) ? Math.max(.7, spokenLen(x) / this.rate) + .15 : 0), 0); }
    time(now) { return this.active ? now - this.t0 : 0; }
    next(now) {
      const t = this.time(now);
      if (this.cur && !this.textOnly) {                // 用这一句实际说了多久校正语速
        const took = t - this.cur.start, n = spokenLen(this.cur.text);
        if (took > .4 && n > 2) this.rate = Math.min(7, Math.max(2.5, this.rate * .7 + (n / took) * .3));
      }
      if (this.cur) this.cur.end = Math.max(this.cur.start + .2, t);
      let text = this.pending.shift();
      if (!text) { this.cur = null; return false; }
      // 只有动作描写（不读）的一句：并到下一句前面，一起拿去判断情绪，不单独占时间
      while (!spokenLen(text) && this.pending.length) text = text + this.pending.shift();
      const n = spokenLen(text), est = n ? Math.max(.7, n / this.rate) + .15 : .3;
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
      if (this.textOnly) {                              // 没有声音：到估计时长就下一句
        if (el >= c.est && this.pending.length) return this.next(now);
        return false;
      }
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
    speaking: false, speakTurn: null, envS: 0, fbuf: null, lastNow: 0, loop: null, gen: 0, wrapped: null, lockRetry: 0, textOnly: null,
    lastKey: -9, lastPointer: -9, thinkUntil: 0, yieldUntil: 0, turnGen: 0, queues: new Map(), prevBlink: null, busSub: null,
    replays: new Map(), requeued: new Map(), spokenTurns: new Set(), voicedTurns: new Set(), brStack: [], lastResult: null, waiting: [], turnEndAt: new Map(), ttsLags: [], sawSpeech: false, silentRuns: 0, ownMotion: null, lastMotion: null,
  };
  const YIELD_S = 4;      // 用户在角色上按下：至少让出这么久；点击效果更长时按它的时长
  const MIN_CH = [['eyeLOpen', 'eyeROpen'], ['angleX', 'angleY', 'angleZ'], ['browLY', 'browRY', 'browLA', 'browRA', 'mouthForm']];
  const now = () => performance.now() / 1000;
  const THINK_MAX = 30;
  const mgr = () => global.live2dManager || null;
  const coordinator = () => {
    const api = global.AvatarPerformance;
    return api && typeof api.getDefaultCoordinator === 'function' ? api.getDefaultCoordinator() : null;
  };

  // ---- 每个回合自己的句子队列：前后两个回合（第二段回复、主动搭话）互不清掉
  const queue = id => { const k = id || '_'; if (!B.queues.has(k)) { B.queues.set(k, []); if (B.queues.size > 6) B.queues.delete(B.queues.keys().next().value); } return B.queues.get(k); };
  function pushSentence(id, text) {
    if (!text) return;
    text = balanceStage(text);
    if (spokenLen(text) > 0) { B.spokenTurns.add(id || '_'); if (B.spokenTurns.size > 8) B.spokenTurns.delete(B.spokenTurns.values().next().value); }
    if ((B.speaking || B.textOnly) && (id || '_') === (B.speakTurn || '_')) B.tl.push(text);   // 正在演这一回合：直接接到时间轴后面
    else queue(id).push(text);
  }
  function takeQueue(id) { const k = id || '_', L = B.queues.get(k) || []; B.queues.delete(k); return L; }

  // ---- 锁
  function hostBusy() {      // 宿主有更该看的东西：听歌（律动 / 听歌表情只看锁有没有被占，不会来抢）、点击动作还在播
    const m = mgr();
    try { if (!B.speaking && !B.textOnly && typeof global.isMusicAudible === 'function' && global.isMusicAudible() === true) return 'music'; } catch (_) {}
    try { if (m && typeof m.hasActiveActionMotion === 'function' && m.hasActiveActionMotion() && !ownMotionPlaying(m)) return 'action'; } catch (_) {}
    if (m && m._currentClickEffectId) return 'click';
    if (B.touchBusy > 0 && now() - B.touchAt < 60) return 'touch';      // 配置的触摸动作还在加载 / 播放：一直让着（60 秒只防 Promise 永远不结束）
    // 新手教程自己摆表情、每帧写参数：整段让开
    if (global.nekoYuiGuideFaceForwardLock === true || global.isInTutorial === true) return 'tutorial';
    try { if (typeof global.isNekoHomeTutorialInteractionLocked === 'function' && global.isNekoHomeTutorialInteractionLocked()) return 'tutorial'; } catch (_) {}
    return '';
  }
  // 表情层自己放的情绪动作：在播的时候不算「宿主在播动作」（否则一放就把自己让掉）
  function ownMotionPlaying(m) {
    const O = B.ownMotion; if (!O) return false;
    const st = m && m.currentModel && m.currentModel.internalModel && m.currentModel.internalModel.motionManager && m.currentModel.internalModel.motionManager.state;
    // 核对当前 / 预约的就是这次放的那个动作（同优先级的宿主动作不算自己的）；还在加载（1.5 秒内、还没进 current）也算
    const mine = (g, i) => g === O.group && i === O.index;
    const curOther = !!st && Number(st.currentPriority || 0) > 1 && st.currentGroup !== undefined && !mine(st.currentGroup, st.currentIndex);
    const resOther = !!st && Number(st.reservePriority || 0) > 1 && st.reservedGroup !== undefined && !mine(st.reservedGroup, st.reservedIndex);
    if (curOther || resOther) { B.ownMotion = null; return false; }      // 当前在播 / 预约着的是宿主的别的动作
    const busy = !!st && ((Number(st.currentPriority || 0) > 1 && (st.currentGroup === undefined || mine(st.currentGroup, st.currentIndex)))
      || (Number(st.reservePriority || 0) > 1 && (st.reservedGroup === undefined || mine(st.reservedGroup, st.reservedIndex)))
      || ((O.loading || now() - O.at < 1.5) && !(Number(st.currentPriority || 0) > 1)));
    if (!busy && now() - O.at > 1) { B.ownMotion = null; return false; }
    // 15 秒还没完（循环动作 SDK 不会自己结束 / 一直在加载）：先把它停掉再放下记录，不能把还在播的留给宿主
    if (now() - O.at > 15) { O.failed = true; if (!O.loading) stopOwn(m); B.ownMotion = null; return false; }
    return true;
  }
  function stopOwn(m) {
    const mm = m && m.currentModel && m.currentModel.internalModel && m.currentModel.internalModel.motionManager;
    try { if (mm) mm.stopAllMotions(); } catch (_) {}
  }
  function acquire() {
    const co = coordinator(), m = mgr();
    if (!co || !m || B.session) return !!B.session;
    const ids = typeof m.getAvatarPerformanceAvatarIds === 'function' ? m.getAvatarPerformanceAvatarIds() : ['main-live2d'];
    // 优先级 1：比点击 / 教程这些短表演低，它们来了就让开
    const s = co.acquire({ owner: OWNER, avatarId: ids[0] || 'main-live2d', capabilities: CAPS, priority: 1, onRelease: () => { if (B.session === s) { B.session = null; dropDrive(); deactivate(); } } });
    if (s) { B.session = s; activate(); }
    return !!s;
  }
  // 拿到锁才接管模型（停待机动作、呼吸、运行库眨眼，眨眼改由表情层做）；交出锁就原样还回去
  function activate() {
    const m = mgr();
    if (B.face) B.face.setActive(true);
    // 让开期间（听歌、点击后、首次建档时）主程序切上去的 exp3 表情不会自己过期，接回后 setEmotion 又都转给了表情层，
    // 主程序再没机会清它：接回时淡出（常驻表情由主程序自己补回）
    try {
      if (m && typeof m.hasActiveTransientExpression === 'function' && m.hasActiveTransientExpression()) {
        const r = typeof m.smoothResetToInitialState === 'function' ? m.smoothResetToInitialState() : typeof m.clearExpression === 'function' ? m.clearExpression() : null;
        if (r && typeof r.catch === 'function') r.catch(() => {});
      }
    } catch (_) {}
    if (m && B.wrapped && B.prevBlink == null) { B.prevBlink = !!m._suspendEyeBlinkOverride; m._suspendEyeBlinkOverride = true; }   // 接管那一刻的值，交还时放回
  }
  function deactivate() {
    const m = mgr();
    try { if (B.face) B.face.setActive(false); } catch (_) {}   // 换模型时旧模型可能已经销毁（参数表没了），交还不能因此中断
    if (m && B.prevBlink != null) { m._suspendEyeBlinkOverride = B.prevBlink; B.prevBlink = null; }
  }
  // 用户在角色上按下 / 连点：把锁、眨眼还给主程序（点击表情、连点表情、点击动作都要过这几把锁），停一会儿再接回
  function yieldToUser(sec) {
    if (!B.face) return;
    const m = mgr(), click = m && +m.CLICK_EFFECT_DURATION > 0 ? m.CLICK_EFFECT_DURATION / 1000 + 1 : 0;
    B.yieldUntil = Math.max(B.yieldUntil, now() + Math.max(sec || YIELD_S, click));
    if (B.session) { release(); deactivate(); }      // 没持有锁时不碰别人设的眨眼开关
  }
  function release() {
    dropDrive();                                     // 让开了：没播完的动作交给主程序（它的更新不再被锁挡住），旧的收尾作废
    const co = coordinator();
    if (co && B.session) { try { co.release(B.session.id, 'neko-face-detach'); } catch (_) {} }
    B.session = null;
  }

  function detach() {
    B.gen++;
    if (B.session) { release(); deactivate(); }
    if (B.face) { try { B.face.destroy(); } catch (_) {} }
    B.face = null; B.model = null;
    const m = mgr();
    if (m && B.wrapped) {
      if (m._applyTemporaryPoseOverride === B.wrapped.fn) m._applyTemporaryPoseOverride = B.wrapped.orig;
      if (m.setEmotion === B.wrapped.emoFn) m.setEmotion = B.wrapped.emo;
      if (B.wrapped.breathFn && m._updateRuntimeBreath === B.wrapped.breathFn) m._updateRuntimeBreath = B.wrapped.breath;
      if (B.wrapped.tsaFn && m._playTouchSetAnimation === B.wrapped.tsaFn) m._playTouchSetAnimation = B.wrapped.tsa;
      if (B.wrapped.rndFn && m.triggerRandomEmotion === B.wrapped.rndFn) m.triggerRandomEmotion = B.wrapped.rnd;
      if (B.wrapped.pmFn && m.playMotion === B.wrapped.pmFn) m.playMotion = B.wrapped.pm;
    }
    if (B.driveOn) { try { B.driveOn.im.off('beforeMotionUpdate', B.driveOn.fn); } catch (_) {} B.driveOn = null; }
    dropDrive();
    B.wrapped = null;
    stopLoop();
  }

  const base = f => String(f || '').split(/[\\/]/).pop().replace(/\.exp3\.json$|\.motion3\.json$/i, '').toLowerCase();
  const modelRefs = model => { const S = model && model.internalModel && model.internalModel.settings; return (S && S.json && S.json.FileReferences) || {}; };
  // 模型管理里给情绪绑定的表情文件 → 表情名（{ happy: [名字…] }）；「常驻」不算
  // 绑定文件 → 模型里的那一项：先按完整相对路径，文件名只在唯一时才用（a/common 和 b/common 不混）
  const normPath = f => String(f || '').replace(/\\/g, '/').replace(/^(\.\/)+/, '').toLowerCase();
  function findByFile(list, fileOf, f) {
    const want = normPath(typeof f === 'string' ? f : f && (f.File || f.file)); if (!want) return -1;
    let i = list.findIndex(x => normPath(fileOf(x)) === want); if (i >= 0) return i;
    const suf = list.map((x, j) => { const p = normPath(fileOf(x)); return p && (p.endsWith('/' + want) || want.endsWith('/' + p)) ? j : -1; }).filter(j => j >= 0);
    if (suf.length === 1) return suf[0];       // 路径一头多了模型文件夹前缀；有歧义就不猜
    if (suf.length > 1) return -1;
    const b = base(want), hits = list.map((x, j) => base(fileOf(x)) === b ? j : -1).filter(j => j >= 0);
    return hits.length === 1 ? hits[0] : -1;
  }
  function mappedExpressions(m, model) {
    const map = (typeof m.getEmotionMapping === 'function' ? m.getEmotionMapping() : m.emotionMapping) || {};
    const E = map.expressions || {}, out = {}, list = (modelRefs(model).Expressions || []).filter(e => e && e.File);
    for (const g in E) {
      if (g === '常驻' || !Array.isArray(E[g])) continue;
      const names = E[g].map(f => { const i = findByFile(list, e => e.File, f); return i >= 0 ? list[i].Name : null; }).filter(Boolean);
      if (names.length) out[g.toLowerCase()] = names;
    }
    return out;
  }
  // 情绪动作：主程序原来会按情绪放模型自带的同名动作（身体、手）；接管期间由这里放（脸仍归表情层）
  function emotionMotion(m, emotion, force) {
    const model = m.currentModel, g = String(emotion || '').toLowerCase();
    if (!model || typeof model.motion !== 'function' || !g || (!force && /^(neutral|calm|normal)$/.test(g))) return false;
    const mm = model.internalModel && model.internalModel.motionManager, defs = (mm && mm.definitions) || {};
    let group = null, index = -1;
    const names = Object.keys(defs), hit = names.find(n => n.toLowerCase() === g);
    if (hit && (defs[hit] || []).length) { group = hit; index = Math.floor(Math.random() * defs[hit].length); }
    else {
      const map = (typeof m.getEmotionMapping === 'function' ? m.getEmotionMapping() : m.emotionMapping) || {};
      const files = (map.motions || {})[emotion] || (map.motions || {})[g] || [];
      const want = files[Math.floor(Math.random() * files.length)];
      if (want) {
        const all = []; for (const n of names) (defs[n] || []).forEach((d, i) => all.push({ n, i, d }));
        const k = findByFile(all, x => x.d && (x.d.File || x.d.file), want);
        if (k >= 0) { group = all[k].n; index = all[k].i; }
      }
    }
    if (!group) return false;
    // 同一种情绪连着来：二十秒内不重放；换了情绪也不是每次都动（真人不会每句话都比划）
    const t = now(), L = B.lastMotion;
    if (!force) {
      if (L && ((L.g === g && t - L.at < 20) || t - L.at < 6)) return false;
      if (Math.random() > .7) return false;
    }
    B.lastMotion = { g, at: t };
    const prev = B.ownMotion, own = B.ownMotion = { at: t, group, index, prev, failed: false, loading: true };
    // 表情层握着 motion 锁时，主程序包装过的动作更新整段跳过：动作由表情层自己逐帧推进（见 driveOwnMotion）
    const D = B.drive && B.drive.model === model ? B.drive : (B.drive = { model, written: new Set(), ids: new Set(), at: t });
    const prevOwn = D.own;
    D.at = t; D.own = own;
    // 没启动（SDK 拒了 / 加载失败 / 让开了）：沿前驱链退回最近一个没失败的自己的动作，它的归属和收尾记录原样保留
    const alive = o => { while (o && o.failed) o = o.prev; return o || null; };
    const fail = () => {
      own.failed = true; own.loading = false;
      if (B.ownMotion === own) B.ownMotion = alive(prev);
      if (B.drive === D && D.own === own) { const back = alive(prevOwn); if (back) D.own = back; else if (!D.started) B.drive = null; }
      return false;
    };
    // 先把动作文件加载好，启动前再核对：还握着锁、这次请求没被作废。否则慢加载完成后可能吃掉宿主新预约的同一个 group/index
    const sess = B.session;
    const load = mm && typeof mm.loadMotion === 'function' ? Promise.resolve().then(() => mm.loadMotion(group, index)) : Promise.resolve(true);
    const result = load.then(mo => {
      if (mo === undefined || mo === null || own.failed || B.session !== sess || !B.session || B.model !== model && B.model) return fail();
      own.loading = false; own.at = now();
      return Promise.resolve(model.motion(group, index, 2)).then(ok => ok === false ? fail() : true, fail);
    }, fail);
    B.lastResult = result;
    // 动作文件里声明的参数（浏览器有缓存）：播完按这份淡回；主程序的包装不在时 SDK 自己推进，也得靠这份知道动了哪些
    const def = (defs[group] || [])[index], file = def && (def.File || def.file);
    if (file && typeof fetch === 'function') {
      let url = null; try { url = new URL(file, new URL(String(model.internalModel.settings.url || ''), global.location ? global.location.href : 'http://x/')).href; } catch (_) {}
      if (url) Promise.resolve(fetch(url)).then(x => x && x.ok ? x.json() : null).then(json => {
        if (!json || B.drive !== D) return;
        for (const c of json.Curves || []) if (c && c.Target === 'Parameter' && c.Id) D.ids.add(c.Id);
      }).catch(() => {});
    }
    if (B.face) B.face._log('motion', { group, index });
    return true;
  }

  // 每帧动作更新之前（beforeMotionUpdate）：
  //  · 自己的动作在播 → 调 SDK 原本的更新推进它，同时记下它写了哪些参数
  //  · 播完了 → 这些参数在约 0.6 秒里淡回主程序的复位值（表情占着的不动），和主程序自己播完动作的收尾一致；
  //    不做的话没有待机动作兜底，会停在最后一帧，下个动作带着上一个的「残影」
  //  · 没握锁（让开了）→ 什么都不做，交给主程序
  function driveOwnMotion() {
    const m = mgr(), model = m && m.currentModel;
    const D = B.drive;
    if (!B.session || !model) return;
    const im = model.internalModel, core = im && im.coreModel, mm = im && im.motionManager;
    if (!core || !mm) return;
    if (D && D.model === model) {
      const st = mm.state || {}, playing = Number(st.currentPriority || 0) > 0 || Number(st.reservePriority || 0) > 0;
      if ((playing || now() - D.at < 1.5) && now() - D.at < 40) {
        // 只在主程序的包装真会跳过这一帧时才自己推进：包装装着（口型覆盖装上后才有）、motion 锁被占、也没有别人有意暂停动作。
        // 包装不在时 SDK 自己会推进，再推一次动作就走双倍速
        const upd = typeof m._origMotionManagerUpdate === 'function' && Object.prototype.hasOwnProperty.call(mm, 'update') ? m._origMotionManagerUpdate : null;
        let skipped = false;
        try { skipped = !m._temporaryMotionSuspendToken && typeof m.isAvatarPerformanceCapabilityLocked === 'function' && m.isAvatarPerformanceCapabilityLocked('motion'); } catch (_) {}
        if (upd && skipped) {
          const set = core.setParameterValueByIndex, had = Object.prototype.hasOwnProperty.call(core, 'setParameterValueByIndex');
          if (typeof set === 'function') core.setParameterValueByIndex = function (i) { D.written.add(i); return set.apply(this, arguments); };
          // 和运行库自己调用时一样：时间按秒（Live2DModel.elapsedTime 是毫秒）
          try { if (upd(core, (model.elapsedTime != null ? model.elapsedTime : performance.now()) / 1000)) D.started = true; } catch (_) {}
          finally { if (had) core.setParameterValueByIndex = set; else delete core.setParameterValueByIndex; }
        }
        return;
      }
      B.drive = null;
      const all = new Set(D.written); for (const id of D.ids) { try { const i = core.getParameterIndex(id); if (i >= 0) all.add(i); } catch (_) {} }
      if (all.size) startFade(m, core, all, model);
    }
    const F = B.fade;
    if (F && F.model === model) {
      const k = Math.min(1, (now() - F.at) / F.dur), last = k >= 1;
      for (const [i, v0, v1] of F.items) try { core.setParameterValueByIndex(i, last ? v1 : v0 + (v1 - v0) * (k * k * (3 - 2 * k))); } catch (_) {}
      if (last && B.fade === F) { B.fade = null; if (B.face) B.face._log('motionReset', { n: F.items.length }); }
    } else if (F && B.fade === F) B.fade = null;
  }
  function startFade(m, core, written, model) {
    let prot = new Set(); try { if (typeof m._getActiveExpressionParamIds === 'function') prot = m._getActiveExpressionParamIds() || prot; } catch (_) {}
    // 表情层每帧整值覆盖的（眉、眼、嘴、符号……）不用管；头身角度、耳朵、尾巴是在原值上叠加的，原值停在动作最后一帧就会偏，照样淡回
    const face = new Set(); if (B.face && B.face.P) for (const k in B.face.P) { const p = B.face.P[k]; if (p && p.i != null && !/^(angle|body|ear:|tail:)/.test(k)) face.add(p.i); }
    const ids = core._model && core._model.parameters && core._model.parameters.ids, items = [];
    for (const i of written) {
      if (face.has(i)) continue;
      const id = ids ? ids[i] : null;
      if (id && prot.has(id)) continue;            // 当前表情 / 常驻表情占着
      let v1; try { v1 = typeof m._resolveParameterResetTarget === 'function' ? m._resolveParameterResetTarget(core, i) : NaN; } catch (_) { v1 = NaN; }
      if (!Number.isFinite(v1)) try { v1 = core.getParameterDefaultValue(i); } catch (_) { continue; }
      let v0; try { v0 = core.getParameterValueByIndex(i); } catch (_) { continue; }
      if (Math.abs(v1 - v0) > 1e-4) items.push([i, v0, v1]);
    }
    // 上一段淡出还没完：没被这次覆盖的参数从当前值接着淡回去，不丢
    const old = B.fade;
    if (old && old.model === model) for (const [i, , v1] of old.items) {
      if (items.some(x => x[0] === i) || written.has(i)) continue;
      try { const v = core.getParameterValueByIndex(i); if (Math.abs(v1 - v) > 1e-4) items.push([i, v, v1]); } catch (_) {}
    }
    B.fade = items.length ? { model, items, at: now(), dur: .6 } : null;
  }
  // 让开时：自己的情绪动作（还在加载 / 预约 / 在播）停掉，别在宿主的表演里冒出来；宿主自己的动作不碰
  function dropDrive() {
    const O = B.ownMotion, m = mgr(), mm = m && m.currentModel && m.currentModel.internalModel && m.currentModel.internalModel.motionManager;
    const st = mm && mm.state, mine = (g, i) => !!O && g === O.group && i === O.index;
    if (O && st && ((Number(st.currentPriority || 0) > 1 && mine(st.currentGroup, st.currentIndex)) || (Number(st.reservePriority || 0) > 1 && mine(st.reservedGroup, st.reservedIndex)) || (now() - O.at < 1.5 && !(Number(st.currentPriority || 0) > 1)))) { try { mm.stopAllMotions(); } catch (_) {} }
    for (let o = O; o; o = o.prev) o.failed = true;     // 还在加载的请求作废：加载完也不启动
    B.ownMotion = null; B.drive = null; B.fade = null;
  }

  function attach(url) {
    if (disabled() || !global.NekoFace || !global.NekoAdapter) return Promise.resolve();
    const m = mgr(); if (!m || !m.currentModel) return Promise.resolve();
    // 主程序先设 currentModel，再读情绪映射、等物理稳定、摆位置，最后才派发 live2d-model-ready：没 ready 之前不接（ready 事件会再叫）
    if (m._isModelReadyForInteraction === false) return Promise.resolve();
    const model = m.currentModel;
    if (B.face && B.model === model) return Promise.resolve();
    // 同一个模型的建档还在进行（脚本加载和 live2d-model-ready 可能同时触发）：复用，别让两次校准交错
    if (B.attaching && B.attaching.model === model) return B.attaching.p;
    const p = attachNow(m, model, url).finally(() => { if (B.attaching && B.attaching.p === p) B.attaching = null; });
    B.attaching = { model, p };
    return p;
  }
  // 建档时停掉主界面的渲染：rAF 的 ticker 或定时器驱动（低帧率 / 空闲时），量完原样恢复
  function hostPause(m) {
    const app = m.pixi_app, st = { idle: false, ticker: false };
    return {
      pause() {
        if (m._idleTickMode && m._idleTickTimer) { clearInterval(m._idleTickTimer); m._idleTickTimer = null; st.idle = true; }
        else if (app && app.ticker && app.ticker.started) { app.ticker.stop(); st.ticker = true; }
      },
      resume() {
        if (st.idle && m._idleTickMode && !m._idleTickTimer && typeof m._startTimerTick === 'function') m._idleTickTimer = m._startTimerTick(m._idleTickFps);
        else if (st.ticker && app && app.ticker) app.ticker.start();
      },
    };
  }
  async function attachNow(m, model, url) {
    const gen = ++B.gen;
    if (B.face) detach();
    B.gen = gen;
    let prof = null;
    try {
      const hp = hostPause(m);
      prof = await global.NekoAdapter.profile(m.pixi_app || null, model, String(url || ''), {
        pauseTicker: true, pause: hp.pause, resume: hp.resume,
        rawUpdate: typeof m._origCoreModelUpdate === 'function' ? m._origCoreModelUpdate : null,   // 不经过主程序写口型 / 睁眼 / 常驻表情的包装
      });
    } catch (e) { console.warn('[NekoFace] 建档失败，表情层不启用：', e); return; }
    if (gen !== B.gen || m.currentModel !== model || model.destroyed) return;
    const opts = global.NekoAdapter.toFaceOpts(prof);
    // 认出的通道太少（例如老命名的模型没认出来）：不接管，主程序原来的待机、眨眼、表情照常
    const miss = MIN_CH.filter(g => !g.some(k => opts.ids[k]));
    if (miss.length) { console.log('[NekoFace] 这个模型认出的通道不够（缺 ' + miss.map(g => g[0]).join(' / ') + '），表情层不接管'); return; }
    B.model = model;
    opts.mapExps = mappedExpressions(m, model);
    B.face = new global.NekoFace(model, Object.assign({
      deferActive: true,             // 先不碰模型：拿到表演锁才接管
      getTime: () => B.tl.time(now()),
      // 开了鼠标跟随且鼠标最近 2 秒在动：眼珠让给鼠标；鼠标停着时视线归表情层（移开 / 回看）
      pointerFollow: () => !!m._mouseTrackingEnabled && now() - B.lastPointer < 2,
    }, opts));
    B.wrapped = { orig: m._applyTemporaryPoseOverride, fn: null, emo: m.setEmotion, emoFn: null };
    // 主程序在渲染前最后一刻写口型；在它之后补表情带出来的嘴微张
    const orig = m._applyTemporaryPoseOverride;
    const fn = function (core) {
      const r = typeof orig === 'function' ? orig.apply(this, arguments) : undefined;
      if (B.face && B.model === this.currentModel) { try { B.face.lateWrite(core); } catch (_) {} }
      return r;
    };
    B.wrapped.fn = fn; m._applyTemporaryPoseOverride = fn;
    // 主程序算出的情绪（回合结束后的情绪分析，任何语言）：表情层持锁时它的 setEmotion 会被锁挡掉，改由表情层收下
    const emo = m.setEmotion;
    if (typeof emo === 'function') {
      const emoFn = function (emotion, options) {
        if (B.session && B.face && B.model === this.currentModel && !(options && options.performanceSession)) {
          try { B.face.hostMood(emotion); } catch (_) {}
          try { emotionMotion(this, emotion); } catch (_) {}
          if (options && typeof options.onApplied === 'function') { try { options.onApplied(true); } catch (_) {} }
          return Promise.resolve(true);
        }
        return emo.apply(this, arguments);
      };
      B.wrapped.emoFn = emoFn; m.setEmotion = emoFn;
    }
    // 点击：用户在「触摸设置」里给这个部位配了反应 → 让开给主程序播；没配（主程序会随机放一个旧表情）→ 表情层自己反应
    const tsa = m._playTouchSetAnimation, rnd = m.triggerRandomEmotion;
    if (typeof tsa === 'function') {
      const tsaFn = function () {
        if (!(B.face && B.model === this.currentModel)) return tsa.apply(this, arguments);
        yieldToUser(); B.touchBusy = (B.touchBusy || 0) + 1; B.touchAt = now();
        const done = () => { B.touchBusy = Math.max(0, (B.touchBusy || 0) - 1); B.yieldUntil = Math.max(B.yieldUntil, now() + 1); };
        let r; try { r = tsa.apply(this, arguments); } catch (e) { done(); throw e; }
        Promise.resolve(r).then(done, done);
        return r;
      };
      B.wrapped.tsa = tsa; B.wrapped.tsaFn = tsaFn; m._playTouchSetAnimation = tsaFn;
    }
    if (typeof rnd === 'function') {
      const rndFn = function () {
        if (B.session && B.face && B.model === this.currentModel) { try { B.face.poke(); } catch (_) {} return Promise.resolve(); }
        return rnd.apply(this, arguments);
      };
      B.wrapped.rnd = rnd; B.wrapped.rndFn = rndFn; m.triggerRandomEmotion = rndFn;
    }
    // 主程序的后备呼吸（SDK 呼吸停了它就补上）：接管期间呼吸由表情层按情绪推，别叠两份
    const br = m._updateRuntimeBreath;
    if (typeof br === 'function') {
      const breathFn = function () { if (B.session && B.face && B.model === this.currentModel) return; return br.apply(this, arguments); };
      B.wrapped.breath = br; B.wrapped.breathFn = breathFn; m._updateRuntimeBreath = breathFn;
    }
    // 主程序 / 插件直接要的情绪动作（forge 反应的 playMotion('happy') 等）：表情层握着 motion 锁时它会被挡掉，改由表情层代播
    const pm = m.playMotion;
    if (typeof pm === 'function') {
      const pmFn = function (emotion) {
        if (B.session && B.face && B.model === this.currentModel) return emotionMotion(this, emotion, true) ? B.lastResult : Promise.resolve(false);   // 返回动作实际有没有启动
        return pm.apply(this, arguments);
      };
      B.wrapped.pm = pm; B.wrapped.pmFn = pmFn; m.playMotion = pmFn;
    }
    // 自己的情绪动作逐帧推进 / 收尾（主程序包装的动作更新在锁被占时整段跳过）
    const im = model.internalModel;
    if (im && typeof im.on === 'function') { B.driveOn = { im, fn: driveOwnMotion }; im.on('beforeMotionUpdate', driveOwnMotion); }
    if (!hostBusy()) acquire();
    startLoop();
    console.log('[NekoFace] 已接管表情：' + (prof.report || []).length + ' 条档案记录');
  }

  // ------------------------------------------------------------ 每帧：音频 → 引擎；句子时间轴；状态
  //  走主程序的帧率调度（低帧率 / 空闲时由定时器驱动，不另开一条按刷新率跑的 rAF）；没挂模型就停
  function schedule() {
    const P = global.nekoFramePacing;
    if (P && typeof P.requestPacedFrame === 'function') return P.requestPacedFrame(frame);
    const id = global.requestAnimationFrame(frame); return () => global.cancelAnimationFrame(id);
  }
  function startLoop() { if (!B.loop && global.requestAnimationFrame) B.loop = schedule(); }
  function stopLoop() { if (B.loop) { try { B.loop(); } catch (_) {} B.loop = null; } }
  function frame() {
    B.loop = null;
    const F = B.face; if (!F) return;
    B.loop = schedule();
    const t = now(), dt = Math.min(.1, Math.max(0, t - (B.lastNow || t))); B.lastNow = t;
    if (!B.busSub) subscribeTyping();
    const busy = hostBusy();
    if (busy) { if (B.session) { release(); deactivate(); } }
    else if (!B.session && t > B.yieldUntil && t - B.lockRetry > 2) { B.lockRetry = t; acquire(); }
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
      B.tl.step(t, dt, false);
      if (!B.tl.cur && !B.tl.pending.length || t > B.textOnly) { B.textOnly = null; B.tl.active = false; B.speakTurn = null; F.endSpeech(); startWaiting(); }
    } else idleState(t);
  }
  // 不在说话时：倾听 / 思考 / 空闲
  function idleState(t) {
    const F = B.face; if (!F) return;
    if (t == null) t = now();
    const S = global.appState || {};
    const userTalk = S.userRecentSpeechTime && (Date.now() - S.userRecentSpeechTime) < 900;
    const typing = t - B.lastKey < 2.5;
    // 回合开始后在等回复：思考（最多 30 秒；只发 turn-start 不发 turn-end 的路径也会退出来）；回合开始后又打字 / 说话才是倾听
    const want = userTalk || typing ? 'listening' : t < B.thinkUntil ? 'thinking' : 'idle';
    if (F.state !== want && F.state !== 'speaking') F.setState(want);
  }

  // ------------------------------------------------------------ 事件
  function onText(e) {
    const d = (e && e.detail) || {};
    if (d.ttsEnabled === false) return;            // 只显示不朗读的段落不进时间轴
    const id = d.turnId || B.turnId;
    if (d.turnId && d.turnId !== B.turnId) { flushText(); B.turnId = d.turnId; B.brStack = []; }
    if (d.isNewMessage) { if (B.buf.trim()) flushText(); B.brStack = []; }
    B.buf += String(d.text || '');
    const r = splitSentences(B.buf); B.buf = r.rest; r.done.forEach(x => pushSentence(id, x));
  }
  function flushText() { if (B.buf.trim()) pushSentence(B.turnId, B.buf.trim()); B.buf = ''; }
  function onTurnStart(e) {
    const d = (e && e.detail) || {};
    if (d.turnId && d.turnId !== B.turnId) {      // 只建这一回合的队列，别的回合的句子不动；上一回合的情绪标签不再兜底
      flushText(); B.turnId = d.turnId; B.brStack = []; queue(d.turnId);
      if (B.face && typeof B.face.newTurn === 'function') B.face.newTurn();
    }
    B.lastKey = -9;                                // 回车之前的打字不算回合开始之后的「倾听」
    if (!B.speaking && !B.textOnly) B.thinkUntil = now() + THINK_MAX;
    if (B.face && !B.speaking && !B.textOnly) B.face.setState('thinking');
  }
  function onSpeechStart(e) {
    if (!B.face) return;
    B.thinkUntil = 0;
    const id = ((e && e.detail) || {}).turnId || B.turnId;
    // TTS 来得慢：这一回合的文字已经按纯文字演过（演到一半或已演完），句子放回去跟着声音重来
    const k = id || '_', same = (B.speakTurn || '_') === k;
    let back = null;
    if (B.textOnly && same) back = B.tl.taken().concat(B.tl.pending);
    else {
      // 另一个回合正在纯文字演：它还没演到的句子放回它的队列、排在这一回合后面接着演（它的语音之后才到也还能整段拿回来）
      if (B.textOnly && B.speakTurn != null) {
        const A = B.speakTurn, rest = (B.tl.cur ? [B.tl.cur.text] : []).concat(B.tl.pending);
        if (rest.length) { queue(A).unshift(...rest); B.requeued.set(A || '_', (B.requeued.get(A || '_') || 0) + rest.length); if (!B.waiting.includes(A)) B.waiting.push(A); }
      }
      if (B.replays.has(k)) back = B.replays.get(k).slice();
    }
    B.replays.delete(k);
    B.textOnly = null; B.speakTurn = null;
    if (id === B.turnId) flushText();             // 先把还没断句的文字收进这一回合的队列，再切到「在说」
    B.speaking = true; B.speakTurn = id; B.envS = 0; B.sawSpeech = true; B.silentRuns = 0;
    B.voicedTurns.add(k); if (B.voicedTurns.size > 8) B.voicedTurns.delete(B.voicedTurns.values().next().value);   // 先出声后结束回合的也记得出过声
    if (B.turnEndAt.has(k)) { B.ttsLags.push(Math.max(0, now() - B.turnEndAt.get(k))); B.turnEndAt.delete(k); if (B.ttsLags.length > 5) B.ttsLags.shift(); }   // 实测语音延迟
    // 被打断时放回队列最前面的那几句已经在整段里了：按条数去掉（不按文字，同一句话后来又说一遍是另一句）
    const nBack = B.requeued.get(k) || 0; B.requeued.delete(k);
    const q = back ? takeQueue(id).slice(nBack) : takeQueue(id);
    B.tl.pending = (back || []).concat(q);
    B.waiting = B.waiting.filter(x => x !== id);
    B.tl.start(now()); B.face.speak(B.tl.line);
  }
  function onSpeechEnd(e) {
    if (!B.speaking) return;
    const id = ((e && e.detail) || {}).turnId;
    if (id && B.speakTurn && id !== B.speakTurn) return;        // 别的回合的结束事件
    B.speaking = false; B.tl.active = false; B.tl.pending = []; B.queues.delete(B.speakTurn || '_'); B.speakTurn = null;
    if (B.face) B.face.endSpeech();
    startWaiting();
  }
  function onSpeechCancel() {     // 用户打断：有声的、纯文字的、还没开始的都停
    const busy = B.speaking || B.textOnly || (B.face && (B.face.state === 'speaking' || B.face.state === 'thinking'));
    B.turnGen++; B.speaking = false; B.textOnly = null; B.speakTurn = null; B.tl.active = false; B.tl.pending = []; B.buf = ''; B.queues.clear(); B.replays.clear(); B.waiting = [];
    B.turnEndAt.clear(); B.requeued.clear(); B.thinkUntil = 0; B.brStack = [];        // 取消的回合不算「TTS 没出声」，也不再思考
    if (B.face && busy) B.face.endSpeech();
  }
  function onTurnEnd(e) {
    flushText();
    if (!B.face) return;           // 正在说别的回合也要排上：定时回调里决定立即演还是排队
    // 一段时间都没出声：TTS 可能关着，按文字估计时长演完（之后真出声了会把句子放回去重来）
    const id = ((e && e.detail) || {}).turnId || B.turnId, gen = B.turnGen;
    const endAt = now(), ek = id || '_';
    B.turnEndAt.set(ek, endAt); if (B.turnEndAt.size > 6) B.turnEndAt.delete(B.turnEndAt.keys().next().value);
    // 回合结束 25 秒都没出声，才算「TTS 关着」的证据（只有括号旁白的回复 TTS 本来就不读，不能据此缩短等待）
    // 只算本该朗读的回合（有括号外的正文）
    setTimeout(() => { if (gen === B.turnGen && B.turnEndAt.get(ek) === endAt && B.spokenTurns.has(ek) && !B.voicedTurns.has(ek)) B.silentRuns = (B.silentRuns || 0) + 1; }, 25000);
    setTimeout(() => {
      if (gen !== B.turnGen) return;
      const L = B.queues.get(id || '_') || [];
      if (!B.face || !L.length) { B.thinkUntil = 0; if (B.face && !B.speaking && !B.textOnly && B.face.state === 'thinking') B.face.setState('idle'); return; }
      if (B.speaking || B.textOnly) { if (!B.waiting.includes(id)) B.waiting.push(id); return; }   // 正在演别的回合：排队，演完接着演
      startTextOnly(id);
    }, ttsWait() * 1000);
  }
  // 回合文字到齐后等多久语音才算「没来」：
  //   还没出过声：TTS 刚启动时很慢（实测十几秒），等 20 秒；
  //   出过声：按最近几次「回合结束 → 出声」实测的延迟，最慢那次 ×1.5 + 1 秒（2~8 秒）；
  //   确认 TTS 没声音（回合结束 25 秒语音都没来）：1.5 秒
  function ttsWait() {
    if (B.silentRuns) return 1.5;
    if (B.sawSpeech) return B.ttsLags.length ? Math.min(8, Math.max(2, Math.max(...B.ttsLags) * 1.5 + 1)) : 8;   // 出过声但还没量到延迟（先出声后结束回合）：保守等 8 秒
    return 20;
  }
  function startTextOnly(id) {
    B.thinkUntil = 0; B.requeued.delete(id || '_');
    B.tl.pending = takeQueue(id); B.speakTurn = id;
    // 按回合记下整段：演完（或被别的回合打断）之后它的语音才到，也能把句子拿回来；被打断后接着演的那次不覆盖整段
    const k = id || '_';
    if (!B.replays.has(k)) { B.replays.set(k, B.tl.pending.slice()); if (B.replays.size > 4) B.replays.delete(B.replays.keys().next().value); }
    B.textOnly = now() + Math.min(60, B.tl.estimate(B.tl.pending) + 1);
    B.tl.start(now(), true); B.face.speak(B.tl.line);
  }
  function startWaiting() {
    while (B.waiting.length && B.face && !B.speaking && !B.textOnly) {
      const id = B.waiting.shift();
      if ((B.queues.get(id || '_') || []).length) { startTextOnly(id); return; }
    }
  }
  function typed() { B.lastKey = now(); if (B.face) B.face.userKey(); }
  function onInput(e) {
    const el = e && e.target;
    if (!el || !(el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && /^(text|search)?$/.test(el.type || '')) || el.isContentEditable)) return;
    typed();
  }
  // 桌面版的输入框在单独的聊天窗口：那边经跨窗口总线发「正在输入」（只有信号，不带文字）
  function subscribeTyping() {
    const bus = global.nekoCrossWindowBus;
    if (!bus || typeof bus.subscribe !== 'function') return;
    try { B.busSub = bus.subscribe(TYPING_TOPIC, () => typed()) || true; } catch (_) { B.busSub = true; }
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
    if (global.document) global.document.addEventListener('input', onInput, true);
    global.addEventListener('pointermove', () => { B.lastPointer = now(); }, { passive: true });
    subscribeTyping();
    // 脚本比模型晚加载：模型已经在了就直接接
    const m = mgr();
    if (m && m.currentModel && m.currentModel.internalModel) {
      const st = m.currentModel.internalModel.settings;
      attach((st && st.url) || '');
    }
  }

  global.NekoFaceBridge = { splitSentences, Timeline, visibleLen, attach, detach, yieldToUser, get face() { return B.face; } };
  if (typeof module !== 'undefined' && module.exports) module.exports = { _spokenLen: spokenLen, _pushSentence: pushSentence, _ownMotionPlaying: ownMotionPlaying, _dropDrive: dropDrive, _attach: attach, _idleState: idleState, _driveOwnMotion: driveOwnMotion, splitSentences, Timeline, visibleLen, _B: B, _yieldToUser: yieldToUser, _onSpeechCancel: onSpeechCancel, _onTurnEnd: onTurnEnd,
    _onText: onText, _onTurnStart: onTurnStart, _onSpeechStart: onSpeechStart, _onSpeechEnd: onSpeechEnd, _acquire: acquire, _hostBusy: hostBusy, _attachNow: attachNow, _frame: frame,
    _mappedExpressions: mappedExpressions, _ttsWait: ttsWait, _emotionMotion: emotionMotion, _activate: activate };
  else if (global.requestAnimationFrame) {
    if (global.document && global.document.readyState === 'loading') global.document.addEventListener('DOMContentLoaded', install);
    else install();
  }
})(typeof window !== 'undefined' ? window : globalThis);
