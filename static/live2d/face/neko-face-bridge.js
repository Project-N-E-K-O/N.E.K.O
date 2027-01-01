/* neko-face-bridge.js — 把表情层（neko-face.js）接到主界面的 Live2D 角色上
 *
 *  - 模型就绪（live2d-model-ready）→ 通用适配器建档（neko-face-adapter.js，结果按模型缓存）→ 挂上 NekoFace
 *  - 拿 AvatarPerformance 的 expression / motion / lookAt 锁：原来的按情绪切表情、待机动作、随机看向自动让开；
 *    用户在模型管理里选过待机动作的，不拿 motion 锁：那个动作照常循环，表情层只管脸，头和身体的小动作叠在上面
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
  const CAPS = ['expression', 'motion', 'lookAt'], CAPS_KEEP_IDLE = ['expression', 'lookAt'];
  const IDLE_GROUP = 'PreviewAll';      // 主程序把用户选的待机动作放在这一组里播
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
  const ST_IN = '\uE000', ST_OUT = '\uE001', QUOTE_IN = '\uE002';       // 私用区字符：标出跨句的旁白段（情绪分析前去掉）；引号里的话不读，但也不是动作描写，单独一种开头
  function scanSpoken(text, stack) {
    let out = '';
    for (const c of String(text || '')) {
      if (BR_PAIRS[c]) stack.push(BR_PAIRS[c]);
      else if (BR_CLOSE.has(c)) { if (stack.length && stack[stack.length - 1] === c) stack.pop(); else if (!stack.length) out += c; }
      else if (!stack.length) out += c;
    }
    return out;
  }
  const stripStage = s => scanSpoken(String(s || '').replace(/[\uE000\uE002][^\uE001]*\uE001/g, ''), []);
  const spokenLen = s => visibleLen(stripStage(s));
  // 括号跨句：「（低头。叹气。）你好。」切成三句时，前两句各缺一半括号。按流记下括号栈（同后端），
  // 把每句里落在括号里的那段用私用区字符包起来，每句单独看也知道哪段是旁白；原文字照样交给情绪分析
  function balanceStage(text) {
    const st = B.brStack || (B.brStack = []), open = () => (/[」』]/.test(st[0]) ? QUOTE_IN : ST_IN);      // 看最外层是哪种括号
    let out = st.length ? open() : '';
    for (const c of String(text)) {
      if (BR_PAIRS[c]) { st.push(BR_PAIRS[c]); if (st.length === 1) out += open(); out += c; }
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
  function pitch(b, sr, n = 1024) {          // 简单自相关，120~600 Hz
    const minL = Math.floor(sr / 600), maxL = Math.floor(sr / 120);
    let e0 = 0; for (let i = 0; i < n; i++) e0 += b[i] * b[i];
    if (e0 < 1e-4) return 0;
    let best = 0, bl = 0;
    for (let L = minL; L <= maxL; L += 1) {
      let s = 0; for (let i = 0; i < n; i += 2) s += b[i] * b[i + L];
      if (s > best) { best = s; bl = L; }
    }
    return best / (e0 / 2) > 0.45 ? sr / bl : 0;
  }

  // Low-rate frames can miss a voiced onset in the second half of the
  // analyser window. Recheck only on demand, without retaining any samples.
  function tailPitch() {
    if (this?.tailPitch !== tailPitch) return 0;
    const n = 1024 - Math.floor(this.sampleRate / 120);
    return n >= 512 ? pitch(B.fbuf.subarray(B.fbuf.length - 1024), this.sampleRate, n) : 0;
  }

  // ------------------------------------------------------------ 桥
  const B = {
    face: null, presence: null, model: null, url: '', session: null, tl: new Timeline(), buf: '', turnId: null,
    speaking: false, speakTurn: null, speechId: null, envS: 0, fbuf: null, lastNow: 0, loop: null, gen: 0, wrapped: null, lockRetry: 0, textOnly: null,
    lastKey: -9, lastPointer: -9, thinkUntil: 0, yieldUntil: 0, turnGen: 0, queues: new Map(), prevBlink: null, busSub: null,
    replays: new Map(), requeued: new Map(), spokenTurns: new Set(), voicedTurns: new Set(), brStack: [], waiting: [], turnEndAt: new Map(), ttsLags: [], sawSpeech: false, silentRuns: 0, silentFor: 0, own: null, fade: null, lastMotion: null,
    moods: new Map(), given: null, endedTurn: null, owed: new Set(), cancelled: new Set(),
  };
  const OWN_LOAD_MAX = 15, OWN_PLAY_MAX = 15, FADE_S = .6;      // 情绪动作：加载 / 播放各自的上限，播完淡回的时长（秒）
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
    B.presence?.planned(id, text);
    if (spokenLen(text) > 0) { B.spokenTurns.add(id || '_'); if (B.spokenTurns.size > 8) B.spokenTurns.delete(B.spokenTurns.values().next().value); }
    if (performing(id)) { B.tl.push(text); const all = B.textOnly && B.replays.get(id || '_'); if (all) all.push(text); }   // 正在演这一回合：直接接到时间轴后面
    else queue(id).push(text);
  }
  const performing = id => !!(B.speaking || B.textOnly) && (id || '_') === (B.speakTurn || '_');

  // ---- 情绪记在回合名下：说哪个回合就用哪个回合的。结果可能在这一段说完之后、下一段开始之后才到
  const moodOf = id => B.moods.get(id || '_');
  function keepMood(id, emotion) { const k = id || '_'; B.moods.delete(k); B.moods.set(k, emotion); if (B.moods.size > 8) { const old = B.moods.keys().next().value; B.moods.delete(old); B.owed.delete(old); } }
  // 主程序先调 setEmotion（不带回合号），紧接着在同一步里发这个事件：等它说清是哪个回合，再给脸用
  function onEmotion(e) {
    const d = (e && e.detail) || {}; if (!d.turnId || !d.emotion) return;
    keepMood(d.turnId, d.emotion);
    if (B.given) B.given.turn = d.turnId;
    else if (B.face && performing(d.turnId)) B.face.turnMood(d.emotion);      // 正让开着，主程序自己挂表情：这边先记下，接回后从下一句用上
  }
  // 结果到了，只看它那一段说到哪了：正在说 → 脸和动作现在就用；还没说到 → 动作等它开口（B.owed），脸用 speak() 带的；
  //  已经说完 → 最近的那段补一下余味和动作，更早的不动
  const nowTurn = () => (B.speaking || B.textOnly ? B.speakTurn : B.turnId);      // 正在说的；没在说就是最近的
  const unsaid = id => !performing(id) && (B.queues.get(id || '_') || []).length > 0;
  function giveMood(m, emotion) {
    const g = B.given = { turn: null };
    return Promise.resolve().then(() => {
      if (B.given === g) B.given = null;
      const cur = nowTurn();
      // 只读终端收到的结果没有回合号，也没有后面那个事件。分析在文字收完之后才做，所以它说的是最近收完的那段，不是刚开始的那段
      const last = B.endedTurn || B.turnId;
      if (g.turn == null && last && global.nekoTerminalControl && global.nekoTerminalControl.isReadonly()) keepMood(g.turn = last, emotion);
      const wait = g.turn != null && unsaid(g.turn);
      if (wait) B.owed.add(g.turn);
      if (g.turn != null && g.turn !== cur) return;
      // 别处临时要的情绪（小游戏、连点）：眼前这一下照演，但不盖掉这个回合自己的，下一句就回来
      const own = g.turn == null ? moodOf(cur) : null;
      try {
        if (g.turn == null && !own && B.face && B.face.knows(emotion)) keepMood(cur, emotion);
        if (B.face) B.face.hostMood(emotion, !!own);
      } catch (_) {}
      if (!wait) { try { emotionMotion(m, emotion, false, g.turn); } catch (_) {} }        // 不等它启动
    });
  }
  // 每帧看一眼：正在说的这个回合还欠着动作（情绪早就到了）就现在放。不在开口那一下放：排着队的可能刚开口就被别段的声音打断
  function laterMotion() {
    const id = B.speakTurn; if (!B.session || !performing(id)) return;
    if (B.owed.delete(id || '_')) { try { emotionMotion(mgr(), moodOf(id), false, id); } catch (_) {} }
  }
  function takeQueue(id) { const k = id || '_', L = B.queues.get(k) || []; B.queues.delete(k); return L; }

  // ---- 锁
  function hostBusy() {      // 宿主有更该看的东西：听歌（律动 / 听歌表情只看锁有没有被占，不会来抢）、点击动作还在播
    const m = mgr();
    try { if (!B.speaking && !B.textOnly && typeof global.isMusicAudible === 'function' && global.isMusicAudible() === true) return 'music'; } catch (_) {}
    try { if (m && typeof m.hasActiveActionMotion === 'function' && m.hasActiveActionMotion() && !ownMotionActive(m)) return 'action'; } catch (_) {}
    if (m && m._currentClickEffectId) return 'click';
    // 剧场自己摆姿势和表情，不拿表演锁（和听歌律动同一个判断）
    try { if (global.nekoGalStage && typeof global.nekoGalStage.state === 'function' && (global.nekoGalStage.state() || {}).began) return 'theater'; } catch (_) {}
    if (B.touchBusy > 0 && now() - B.touchAt < 60) return 'touch';      // 配置的触摸动作还在加载 / 播放：一直让着（60 秒只防 Promise 永远不结束）
    // 新手教程自己摆表情、每帧写参数：整段让开
    if (global.nekoYuiGuideFaceForwardLock === true || global.isInTutorial === true) return 'tutorial';
    try { if (typeof global.isNekoHomeTutorialInteractionLocked === 'function' && global.isNekoHomeTutorialInteractionLocked()) return 'tutorial'; } catch (_) {}
    return '';
  }
  const motionManagerOf = m => { const im = m && m.currentModel && m.currentModel.internalModel; return (im && im.motionManager) || null; };
  // SDK 正在播 / 预约着的动作里有没有别人的（设置页预览这类直接强行放的，不走主程序的动作槽）
  function foreignMotion(st, O) {
    const other = (pri, g, i) => Number(pri || 0) > 1 && !(g === O.group && i === O.index);
    return other(st.currentPriority, st.currentGroup, st.currentIndex) || other(st.reservePriority, st.reservedGroup, st.reservedIndex);
  }
  // 主程序说「有动作在播」，是不是表情层自己放的那个（自己的不算宿主在忙，否则一放就把自己让掉）
  function ownMotionActive(m) {
    const O = B.own, mm = motionManagerOf(m);
    if (!O || O.phase === 'load' || !mm || !mm.state) return false;      // 还在加载文件：没占动作槽，在忙的一定是宿主
    return !foreignMotion(mm.state, O);
  }
  // 主程序自己的动作刚播完，还在把参数淡回去：这时拿锁会让它的淡出作废，参数停在半路
  function hostSettling(m) { const R = m && m._motionResidueFade; return !!(R && R.model === m.currentModel && R.fades && R.fades.size); }
  // 用户选过待机动作吗？只有一个动作文件时主程序会自己挑它当待机，那不算用户选的
  const idleChosen = m => !!m && Array.isArray(m._userIdleAnimations) && m._userIdleAnimations.length > 0 && m._userIdleAutoPicked !== true;
  // 别的动作播完以后，让用户选的待机动作接着循环（主程序自己不一定会接回来）
  function keepIdleGoing() {
    const m = mgr(), mm = motionManagerOf(m), st = mm && mm.state, t = now();
    if (!B.session || !B.keepIdle || !st || typeof m._playIdleMotion !== 'function') return;
    if (Number(st.currentPriority || 0) > 1 || Number(st.reservePriority || 0) > 1 || st.currentGroup === IDLE_GROUP || st.reservedIdleGroup === IDLE_GROUP) return;
    if (t - (B.idleTry || -99) < 2) return;
    B.idleTry = t;
    try { Promise.resolve(m._playIdleMotion(mm)).catch(() => {}); } catch (_) {}
  }
  // 接管会停掉正在播的待机动作：先记下它写着的参数和此刻的值，停掉后从这里淡回复位值，不让手停在半路
  function idlePose(m) {
    try {
      const model = m.currentModel, st = motionManagerOf(m).state, core = model.internalModel.coreModel;
      if (Number(st.currentPriority || 0) !== 1) return null;
      const at = [...(m._getLoadedMotionParameterIds(st.currentGroup, st.currentIndex, model) || [])].map(id => paramIndex(model, id)).filter(i => i >= 0);
      return at.length ? new Map(at.map(i => [i, core.getParameterValueByIndex(i)])) : null;
    } catch (_) { return null; }
  }
  function acquire() {
    const co = coordinator(), m = mgr();
    if (!co || !m || B.session) return !!B.session;
    const ids = typeof m.getAvatarPerformanceAvatarIds === 'function' ? m.getAvatarPerformanceAvatarIds() : ['main-live2d'];
    // 优先级 1：比点击 / 教程这些短表演低，它们来了就让开
    const s = co.acquire({ owner: OWNER, avatarId: ids[0] || 'main-live2d', capabilities: (B.keepIdle = idleChosen(m)) ? CAPS_KEEP_IDLE : CAPS, priority: 1, onRelease: (_, reason) => letGo(s, reason !== 'preempted') });
    if (s) {
      B.session = s;
      const pose = B.keepIdle ? null : idlePose(m);
      activate();
      if (pose) startFade(m, m.currentModel.internalModel.coreModel, new Set(pose.keys()), m.currentModel, pose);
    }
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
    B.presence?.cancel();
    try { if (B.face) B.face.setActive(false); } catch (_) {}   // 换模型时旧模型可能已经销毁（参数表没了），交还不能因此中断
    if (m && B.prevBlink != null) { m._suspendEyeBlinkOverride = B.prevBlink; B.prevBlink = null; }
  }
  // 用户在角色上按下 / 连点：把锁、眨眼还给主程序（点击表情、连点表情、点击动作都要过这几把锁），停一会儿再接回
  function yieldToUser(sec) {
    if (!B.face) return;
    const m = mgr(), click = m && +m.CLICK_EFFECT_DURATION > 0 ? m.CLICK_EFFECT_DURATION / 1000 + 1 : 0;
    B.yieldUntil = Math.max(B.yieldUntil, now() + Math.max(sec || YIELD_S, click));
    release();                                       // 没持有锁时什么都不做，不碰别人设的眨眼开关
  }
  function release() {
    const co = coordinator(), s = B.session; if (!s) return;
    if (co) { try { co.release(s.id, 'neko-face-detach'); } catch (_) {} }
    letGo(s, true);
  }
  // 锁交出去之后的收尾，自己让开和被抢走都走这里，只做一次。顺序不能换：
  //  先撤掉表情层的叠加、放回它写过的参数，再停自己的动作、把动作碰过的参数交给主程序复位（它按当前值往回淡）
  function letGo(s, smooth) {
    if (!s || B.session !== s) return;
    B.session = null;
    deactivate();
    handBackMotion(smooth);
  }

  function presenceChanged() {
    try { global.NekoSettingsStore?.notifyExternalChange?.('live2dPresenceEnabled'); }
    catch (_) { /* The settings window may have been closed. */ }
  }
  function removePresence() {
    const old = B.presence;
    if (!old) return;
    B.presence = null;
    try { old.destroy(); } catch (_) {}
    presenceChanged();
  }
  function detach() {
    B.gen++;
    removePresence();
    release();
    // 纯文字演出只有脸上看得见：脸没了就到此为止，不留到下一个模型。声音之后才来的话，B.replays 里还有整段
    if (B.textOnly) { B.textOnly = null; B.speakTurn = null; B.tl.active = false; B.tl.pending = []; }
    B.waiting = [];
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
    if (B.ownOn) { try { B.ownOn.off('beforeMotionUpdate', beforeOwnMotion); B.ownOn.off('afterMotionUpdate', afterOwnMotion); } catch (_) {} B.ownOn = null; }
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
  // 用户在情绪管理页存过映射（没存过时主程序按名字自动推，名字认不出的全归到「平静」，那不是用户选的）
  const mappingSaved = model => { const S = model && model.internalModel && model.internalModel.settings; return !!(S && S.json && S.json.EmotionMapping); };
  const CALM = /^(neutral|calm|normal)$/i;
  function mappedExpressions(m, model) {
    const map = (typeof m.getEmotionMapping === 'function' ? m.getEmotionMapping() : m.emotionMapping) || {};
    const E = map.expressions || {}, out = {}, list = (modelRefs(model).Expressions || []).filter(e => e && e.File);
    for (const g in E) {
      if (g === '常驻' || !Array.isArray(E[g]) || (CALM.test(g) && !mappingSaved(model))) continue;
      const names = E[g].map(f => { const i = findByFile(list, e => e.File, f); return i >= 0 ? list[i].Name : null; }).filter(Boolean);
      if (names.length) out[g.toLowerCase()] = names;
    }
    return out;
  }
  // 情绪动作：主程序原来会按情绪放模型自带的同名动作（身体、手）；接管期间由这里放（脸仍归表情层）。
  //  不放时返回 null；放的话返回 Promise，值是动作实际有没有启动
  //  turn：这个动作是哪个回合的（别处直接要的没有）；真正启动之前已经轮到别的回合就不放了
  // Bundled models can list their entire namesake group in EmotionMapping,
  // including neutral. A subset, alias or different file is a custom binding.
  function defaultGroup(files, group) {
    if (!files.length) return true;
    if (files.length !== group.length) return false;
    const names = new Set(group.map(item => normPath(item?.File || item?.file)));
    return !names.has('') && files.every(file => names.delete(normPath(file)));
  }
  function emotionMotion(m, emotion, force, turn) {
    const model = m.currentModel, g = String(emotion || '').toLowerCase();
    if (!model || typeof model.motion !== 'function' || !g) return null;
    // 平静本来不比划；用户给它绑了动作的照放
    const bound = ((typeof m.getEmotionMapping === 'function' ? m.getEmotionMapping() : m.emotionMapping) || {}).motions || {};
    const files = [].concat(bound[emotion] || bound[g] || []);
    const calmBound = CALM.test(g) && mappingSaved(model) && files.length > 0;
    if (!force && CALM.test(g) && !calmBound) return null;
    const mm = model.internalModel && model.internalModel.motionManager, defs = (mm && mm.definitions) || {};
    let group = null, index = -1;
    const names = Object.keys(defs), hit = names.find(n => n.toLowerCase() === g);
    const automatic = !!turn && !force && !!hit && /^(happy|surprised|neutral|normal|calm)$/.test(g)
      && defaultGroup(files, defs[hit] || []);
    if (automatic && B.presence?.reserves(turn)) return null;
    if (hit && (defs[hit] || []).length && !(calmBound && !force)) { group = hit; index = Math.floor(Math.random() * defs[hit].length); }
    else {
      const want = files[Math.floor(Math.random() * files.length)];
      if (want) {
        const all = []; for (const n of names) (defs[n] || []).forEach((d, i) => all.push({ n, i, d }));
        const k = findByFile(all, x => x.d && (x.d.File || x.d.file), want);
        if (k >= 0) { group = all[k].n; index = all[k].i; }
      }
    }
    if (!group) return null;
    // 同一种情绪连着来：二十秒内不重放；换了情绪也不是每次都动（真人不会每句话都比划）
    const t = now(), L = B.lastMotion;
    if (!force) {
      if (L && ((L.g === g && t - L.at < 20) || t - L.at < 6)) return null;
      if (Math.random() > .7) return null;
    }
    const started = playOwn(m, model, group, index, turn, automatic);
    if (!started) return null;
    started.then(ok => { if (ok) B.lastMotion = { g, at: now() }; });      // 真放出来才算比划过；被取消、文件坏了的不算
    if (B.face) B.face._log('motion', { group, index });
    return started;
  }

  // ---- 表情层自己放的情绪动作，同一时刻只有一个：B.own.phase = load（加载文件）→ start（已交给主程序，等 SDK 启动）→ play（在播）。
  //  启动、预约、取消、「旧请求不能吃掉后来者的预约」都由主程序的 playActionMotion 管，这里不另记一份；
  //  让开、换请求、超时都只有一个动作：ctl.abort()，走到哪一步都管用
  function playOwn(m, model, group, index, turn, automatic) {
    const prev = B.own, sess = B.session, mm = motionManagerOf(m);
    if (!sess || !mm || typeof mm.loadMotion !== 'function' || typeof m.playActionMotion !== 'function') return null;
    if (prev && (prev.phase !== 'load' || (automatic && !prev.automatic))) return null;      // 自己的还在播：和主程序的动作槽一样，不叠新的
    if (prev) prev.ctl.abort();                          // 前一个文件还没加载完：以新的为准
    const own = B.own = { model, group, index, automatic, phase: 'load', at: now(), ctl: new AbortController(), written: new Set(), hostReset: [] };
    // 启动之前（等文件、等带声音的动作开始出声）还要看是不是仍轮到这个回合、有没有被用户打断；已经在播的不因此中断
    const gen = B.turnGen;
    const current = () => B.own === own && B.session === sess && m.currentModel === model && !own.ctl.signal.aborted
      && (turn == null || own.phase === 'play' || (gen === B.turnGen && nowTurn() === turn));
    const over = () => { if (B.own === own) B.own = null; return false; };
    // 运行库加载文件没有超时：到点或被取消就立刻答复调用方，晚到的文件只留在运行库的缓存里
    const cancelled = new Promise(resolve => own.ctl.signal.addEventListener('abort', () => resolve(null), { once: true }));
    const late = setTimeout(() => own.ctl.abort(), OWN_LOAD_MAX * 1000);
    // 先把文件加载好再占动作槽：加载慢时不挡宿主的动作，也不会过了很久才冒出来
    return Promise.race([Promise.resolve().then(() => mm.loadMotion(group, index)), cancelled]).then(motion => {
      clearTimeout(late);
      if (!motion || !current() || now() - own.at > OWN_LOAD_MAX) return false;      // 电脑睡眠、页面卡住时定时器会晚到，按实际时间再核对一次
      own.phase = 'start';
      // motion 锁是表情层自己拿着的：只在提交请求的这一下放行（playActionMotion 在第一个 await 之前查锁）。
      //  用户选了待机动作时没拿这把锁：不放行，别人拿着就和主程序自己的动作一样被挡下
      const bypass = m._avatarPerformanceBypassLocks;
      if (!B.keepIdle) m._avatarPerformanceBypassLocks = true;
      try { return m.playActionMotion(group, index, { signal: own.ctl.signal, isCurrent: current }); }
      finally { m._avatarPerformanceBypassLocks = bypass; }
    }).then(ok => {
      if (ok !== true || !current()) { own.ctl.abort(); return over(); }
      own.phase = 'play'; own.at = now(); if (!B.keepIdle) ownerPlaying(model);
      // 动作文件里声明的参数：播完按这份淡回。上一段没淡完的参数，这个动作也要写的就交给它
      try { for (const id of (m._getLoadedMotionParameterIds(group, index, model) || [])) { const i = paramIndex(model, id); if (i >= 0) own.written.add(i); } } catch (_) {}
      if (B.fade) B.fade.items = B.fade.items.filter(x => !own.written.has(x[0]));
      // 主程序在动作结束的那一下会把头身角度这几个参数直接写回复位值（动作没用到也写）
      try { own.hostReset = [...m._getDefaultMotionParameterIds()].map(id => paramIndex(model, id)).filter(i => i >= 0); } catch (_) {}
      return true;
    }).catch(() => { clearTimeout(late); return over(); });
  }
  const paramIds = core => (core && core._model && core._model.parameters && core._model.parameters.ids) || [];
  // 不用 getParameterIndex：Cubism 4 会给不存在的 ID 分配一个虚拟序号
  const paramIndex = (model, id) => Array.prototype.indexOf.call(paramIds(model.internalModel.coreModel), id);

  // 在播的动作由主程序包装过的更新照常推进（_motionLockOwnerPlaying 放行，用户存过的参数也照常叠加），这里只看着它收尾：
  //  · 更新之前：记下它碰的参数此刻的值，超时的停掉
  //  · 更新之后、表情层叠加之前：播完了 → 这些参数在约 0.6 秒里淡回主程序的复位值（表情占着的不动），
  //    和主程序自己播完动作的收尾一致；不做的话没有待机动作兜底，会停在最后一帧，下个动作带着上一个的「残影」。
  //    淡回必须写在更新之后：主程序在更新里会把用户存过的参数写回保存值
  //  · 没握锁（让开了）→ 什么都不做，参数已经交给主程序
  const ownPlaying = st => Number((st && st.currentPriority) || 0) > 1;
  const ownerPlaying = model => { const m = mgr(); if (m) m._motionLockOwnerPlaying = model; };
  function beforeOwnMotion() {
    const O = B.own, m = mgr(), mm = motionManagerOf(m);
    if (!B.session || !O || O.phase !== 'play' || O.model !== m.currentModel || !mm || foreignMotion(mm.state, O) || !ownPlaying(mm.state)) return;
    // 主程序在动作结束的那一下会直接写回一部分参数：结束时从这里记的值开始淡，不跟着跳一下
    const core = O.model.internalModel.coreModel;
    O.before = new Map([...O.written, ...O.hostReset].map(i => [i, core.getParameterValueByIndex(i)]));
    if (now() - O.at > OWN_PLAY_MAX) O.ctl.abort();      // 循环动作 SDK 不会自己结束
  }
  function afterOwnMotion() {
    const m = mgr(), model = m && m.currentModel, mm = motionManagerOf(m), core = model && model.internalModel.coreModel;
    if (!B.session || !mm || !core) return;
    stepFade(core, model);
    const O = B.own;
    if (!O || O.phase !== 'play' || O.model !== model) return;
    if (foreignMotion(mm.state, O) || ownPlaying(mm.state)) return;      // 有人强行放了别的动作：hostBusy 会让开，参数那时一起交出去
    B.own = null; ownerPlaying(null);
    B.idleTry = null; keepIdleGoing();
    startFade(m, core, new Set([...O.written, ...O.hostReset]), model, O.before);
  }
  // Only commit a handoff after all gesture checks, including the actual
  // voiced beat. Keep the face lock and use the ordinary motion fade.
  function claimGesture(id) {
    const own = B.own;
    if (!own) return true;
    const m = mgr(), state = motionManagerOf(m)?.state;
    if (!id || !own.automatic || !state || foreignMotion(state, own)
        || m.currentModel !== own.model || B.keepIdle || hostBusy()) return false;
    own.ctl.abort();
    if (B.own === own) {
      if (own.phase === 'play') afterOwnMotion();
      else B.own = null;
    }
    return !B.own;
  }
  function stepFade(core, model) {
    const F = B.fade; if (!F) return;
    if (F.model !== model) { B.fade = null; return; }
    // 待机动作接手了的参数交给它（它自己有淡入），和主程序的规则一样
    const m = mgr(), st = (motionManagerOf(m) || {}).state;
    if (st && Number(st.currentPriority || 0) > 0 && typeof m._getLoadedMotionParameterIds === 'function') {
      const drives = m._getLoadedMotionParameterIds(st.currentGroup, st.currentIndex, model);
      if (drives && drives.size) { const ids = paramIds(core); F.items = F.items.filter(x => !drives.has(ids[x[0]])); }
    }
    const k = Math.min(1, (now() - F.at) / FADE_S), last = k >= 1;
    for (const [i, v0, v1] of F.items) try { core.setParameterValueByIndex(i, last ? v1 : v0 + (v1 - v0) * (k * k * (3 - 2 * k))); } catch (_) {}
    if (last) { B.fade = null; if (B.face) B.face._log('motionReset', { n: F.items.length }); }
  }
  // 表情层每帧整值覆盖的（眉、眼、嘴角）不用管。头身角度、耳朵、尾巴是在原值上叠加的，符号、腮红和张嘴只往「开」的方向推：
  //  原值停在动作最后一帧就会偏着 / 一直亮着，照样要放回
  function faceOwned() {
    const own = new Set();
    if (B.face && B.face.P) for (const k in B.face.P) { const p = B.face.P[k]; if (p && p.i != null && !/^(angle|body|ear:|tail:|s_|cheek$|mouthOpen$)/.test(k)) own.add(p.i); }
    return own;
  }
  function startFade(m, core, written, model, before) {
    let prot = new Set(); try { if (typeof m._getActiveExpressionParamIds === 'function') prot = m._getActiveExpressionParamIds() || prot; } catch (_) {}
    const face = faceOwned(), ids = paramIds(core), items = [];
    for (const i of written) {
      if (face.has(i) || prot.has(ids[i])) continue;     // 表情层 / 当前表情 / 常驻表情占着
      let v1; try { v1 = typeof m._resolveParameterResetTarget === 'function' ? m._resolveParameterResetTarget(core, i) : NaN; } catch (_) { v1 = NaN; }
      if (!Number.isFinite(v1)) try { v1 = core.getParameterDefaultValue(i); } catch (_) { continue; }
      let v0; try { v0 = before && before.has(i) ? before.get(i) : core.getParameterValueByIndex(i); } catch (_) { continue; }
      core.setParameterValueByIndex(i, v0);
      if (Math.abs(v1 - v0) > 1e-4) items.push([i, v0, v1]);
    }
    // 上一段淡出还没完：没被这次覆盖的参数从当前值接着淡回去，不丢
    if (B.fade && B.fade.model === model) for (const [i, , v1] of B.fade.items) {
      if (written.has(i)) continue;
      try { const v = core.getParameterValueByIndex(i); if (Math.abs(v1 - v) > 1e-4) items.push([i, v, v1]); } catch (_) {}
    }
    B.fade = items.length ? { model, items, at: now() } : null;
  }
  // 锁已经交出去：停掉自己的动作（还在加载 / 启动的作废，不会在宿主的表演里冒出来；宿主的动作不碰），
  // 它碰过的、和上一段没淡完的参数交给主程序复位。smooth：主程序慢慢淡回；锁是被抢走的就直接放回，
  // 因为新的持有者一拿到锁，主程序的淡出就作废了
  function handBackMotion(smooth) {
    const O = B.own, F = B.fade, m = mgr();
    B.own = null; B.fade = null; ownerPlaying(null);
    if (O) O.ctl.abort();
    const model = O && O.phase === 'play' ? O.model : F && F.model;
    if (!model || !m || m.currentModel !== model || model.destroyed) return;
    const left = new Set(F ? F.items.map(x => x[0]) : []), face = faceOwned();
    if (O && O.phase === 'play') for (const i of O.written) if (!face.has(i)) left.add(i);
    if (!left.size || typeof m._resetRecordedParameterIds !== 'function') return;
    const ids = paramIds(model.internalModel && model.internalModel.coreModel);
    try { m._resetRecordedParameterIds(new Set([...left].map(i => ids[i])), { preserveExpression: true, smooth }); } catch (_) {}
    B.yieldUntil = Math.max(B.yieldUntil, now() + .5);   // 等主程序淡完（0.3 秒）再接回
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
  // 有表情要靠看图认、聊天模型却看不了图：直接在界面上告诉用户
  function tellNoImages() {
    const key = 'errors.EXPRESSION_MATCH_IMAGE_UNSUPPORTED', text = typeof global.t === 'function' ? global.t(key) : '';
    if (!text || text === key || typeof global.showStatusToast !== 'function') return false;
    global.showStatusToast(text, 9000);
    return true;
  }
  // 建档时停掉主界面的渲染：rAF 的 ticker 或定时器驱动（低帧率 / 空闲时），量完原样恢复。
  // 量的中途模型被换掉：主程序卸载时自己重启过渲染，切到别的模型类型时又停掉，这时不能再替它开
  function hostPause(m, model) {
    const app = m.pixi_app, st = { idle: false, ticker: false };
    return {
      pause() {
        if (m._idleTickMode && m._idleTickTimer) { clearInterval(m._idleTickTimer); m._idleTickTimer = null; st.idle = true; }
        else if (app && app.ticker && app.ticker.started) { app.ticker.stop(); st.ticker = true; }
      },
      resume() {
        if (m.currentModel !== model) return;
        if (st.idle && m._idleTickMode && !m._idleTickTimer && typeof m._startTimerTick === 'function') m._idleTickTimer = m._startTimerTick(m._idleTickFps);
        else if (st.ticker && app && app.ticker) app.ticker.start();
      },
    };
  }
  // 认出的通道太少（例如老命名的模型没认出来）：不接管，主程序原来的待机、眨眼、表情照常
  const lacking = prof => { const ids = global.NekoAdapter.toFaceOpts(prof).ids; return MIN_CH.filter(g => !g.some(k => ids[k])); };
  async function attachNow(m, model, url) {
    const gen = ++B.gen;
    if (B.face) detach();
    B.gen = gen;
    let prof = null;
    try {
      const hp = hostPause(m, model);
      prof = await global.NekoAdapter.profile(m.pixi_app || null, model, String(url || ''), {
        pauseTicker: true, pause: hp.pause, resume: hp.resume,
        usable: p => !lacking(p).length,      // 不会接管的模型不截图、不去问看图模型
        // 看图模型答得慢：先按已经认出来的启用，答完再把标签补上
        onLabelled: done => { if (B.face && B.face.prof === done && typeof B.face.refreshExps === 'function') B.face.refreshExps(); },
        // 只在这个角色还在场时说（文案说的是「这个角色」）
        onNoImages: done => !!m.currentModel && (B.face ? B.face.prof === done && B.model === m.currentModel : m.currentModel === model) && tellNoImages(),
        rawUpdate: typeof m._origCoreModelUpdate === 'function' ? m._origCoreModelUpdate : null,   // 不经过主程序写口型 / 睁眼 / 常驻表情的包装
      });
    } catch (e) { console.warn('[NekoFace] 建档失败，表情层不启用：', e); return; }
    if (gen !== B.gen || m.currentModel !== model || model.destroyed) return;
    const opts = global.NekoAdapter.toFaceOpts(prof);
    const miss = lacking(prof);
    if (miss.length) { console.log('[NekoFace] 这个模型认出的通道不够（缺 ' + miss.map(g => g[0]).join(' / ') + '），表情层不接管'); return; }
    B.model = model;
    opts.mapExps = mappedExpressions(m, model);
    let gestureOwner = null;
    opts.preferChatGesture = () => {
      const id = nowTurn();
      // A reservation without a turn is an active gesture, possibly a tap
      // or a tutorial. Only suppress for this chat's own claim or plan.
      if (!id || !B.presence) return false;
      return B.presence.reserves(null) ? gestureOwner === id : B.presence.reserves(id);
    };
    // 顺序要紧：收尾写的是底值，要赶在表情层（下面构造时挂上）往上叠加之前
    const im = model.internalModel;
    if (im && typeof im.on === 'function') { B.ownOn = im; im.on('afterMotionUpdate', afterOwnMotion); }
    B.face = new global.NekoFace(model, Object.assign({
      deferActive: true,             // 先不碰模型：拿到表演锁才接管
      keepIdle: () => B.keepIdle,
      workPose: () => global.AvatarRuntimeHost?.getWorkPose?.(m),
      getTime: () => B.tl.time(now()),
      // 开了鼠标跟随且鼠标最近 2 秒在动：眼珠让给鼠标；鼠标停着时视线归表情层（移开 / 回看）
      pointerFollow: () => !!m._mouseTrackingEnabled && now() - B.lastPointer < 2,
      neutral: i => m._resolveParameterResetTarget(model.internalModel.coreModel, i),
    }, opts));
    if (im?.on && global.NekoEveryday && global.NekoPresence && global.NekoLive2DPresenceMotion) {
      try {
        B.presence = global.NekoEveryday.create(m, {
          face: B.face, now, moodOf,
          claimGesture: id => {
            if (!claimGesture(id)) return false;
            gestureOwner = id;
            if (id) B.face.yieldAutoExpression?.();
            return true;
          },
          hasShortFollowup() {
            const pending = B.tl.pending;
            if (pending.length !== 1 || B.tl.estimate(pending) >= 2.1
                || /[\uE000\uE002()（）]/u.test(pending[0])) return false;
            const next = global.NekoFace.analyze({ text: pending[0] });
            return /[?？؟]/u.test(pending[0]) && next.dims.curious > .15 &&
              !next.ev.some(e => ['sigh', 'cry', 'huff'].includes(e.kind));
          },
          canPlay: () => !!B.session && m.currentModel === B.model && (!B.own || B.own.automatic) && !B.keepIdle
            && now() >= B.yieldUntil && !hostBusy() && !disabled()
        });
      } catch (_) { B.presence = null; }
      if (B.presence) presenceChanged();
    }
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
          // 递进来时就已经作废的不收，和主程序一样。收下就算办成（马上答复），之后调用方的 isCurrent 会变，不能再拿来判断动作要不要放
          if (options && ((typeof options.isCurrent === 'function' && !options.isCurrent()) || (options.signal && options.signal.aborted))) return Promise.resolve(false);
          const given = giveMood(this, emotion);
          if (options && typeof options.onApplied === 'function') { try { options.onApplied(true); } catch (_) {} }
          return given.then(() => true);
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
        if (B.session && B.face && B.model === this.currentModel) { try { B.face.poke(); B.presence?.tap(); } catch (_) {} return Promise.resolve(); }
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
        if (B.session && B.face && B.model === this.currentModel) return emotionMotion(this, emotion, true) || Promise.resolve(false);   // 返回动作实际有没有启动
        return pm.apply(this, arguments);
      };
      B.wrapped.pm = pm; B.wrapped.pmFn = pmFn; m.playMotion = pmFn;
    }
    if (im && typeof im.on === 'function') im.on('beforeMotionUpdate', beforeOwnMotion);      // 在表情层撤掉上一帧的叠加之后
    joinSpeech();
    if (!hostBusy() && !hostSettling(m)) acquire();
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
    // 模型被卸掉了（切到 VRM 这类别的模型）：整层收掉，不再每帧空跑；换回 Live2D 时由 live2d-model-ready 重新接
    if (B.model && (!mgr() || mgr().currentModel !== B.model)) { detach(); return; }
    B.loop = schedule();
    const t = now(), dt = Math.min(.1, Math.max(0, t - (B.lastNow || t))); B.lastNow = t;
    if (!B.busSub) subscribeTyping();
    const busy = hostBusy();
    if (busy) release();
    // 用户刚选了 / 刚清掉待机动作：换一种拿法（自己的动作和淡回做完再换）
    else if (B.session && !B.own && !B.fade && idleChosen(mgr()) !== B.keepIdle) { release(); acquire(); }
    else if (!B.session && t > B.yieldUntil && t - B.lockRetry > 2 && !hostSettling(mgr())) { B.lockRetry = t; acquire(); }
    keepIdleGoing(); laterMotion();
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
      if (!B.tl.cur && !B.tl.pending.length || t > B.textOnly) { B.presence?.end(B.speakTurn); B.textOnly = null; B.tl.active = false; B.speakTurn = null; F.endSpeech(); startWaiting(); }
    } else idleState(t);
    if (B.presence) {
      try {
        const key = (B.speaking || B.textOnly) ? B.speakTurn : null;
        const complete = key && key === B.endedTurn && !B.buf.trim();
        if (dt > 1 / 30 && f.voiced && !f.f0 && B.fbuf.length >= 2048) {
          f.sampleRate = an.context?.sampleRate || 48000;
          f.tailPitch = tailPitch;
        }
        B.presence.update(key, B.tl.cur, B.speaking ? f : null,
          complete && !B.tl.pending.length, complete && B.tl.pending.length === 1);
      } catch (_) {
        // Isolate the optional layer if a model disappears while it is drawing.
        removePresence();
      } finally {
        if (f.tailPitch) f.tailPitch = null;
      }
    }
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
  function retireGesture(id, successor) {
    if (!id || !B.presence) return;
    if (successor && B.presence.handoff) return B.presence.handoff(id, successor);
    // Only this turn loses the camera. Never clear a queued successor or an
    // independently owned icebreaker just because the text advanced.
    B.presence.observe(id, 'cancelled');
    B.presence.end(id);
  }
  function switchTextTurn(id) {
    flushText();
    // The previous utterance can still be audible when the next bubble opens.
    if (!B.speaking || B.speakTurn !== B.turnId) retireGesture(B.turnId, id);
    B.turnId = id; B.brStack = [];
  }
  function onText(e) {
    const d = (e && e.detail) || {};
    if (d.ttsEnabled === false) return;            // 只显示不朗读的段落不进时间轴
    const id = d.turnId || B.turnId;
    if (B.cancelled.has(id)) return;
    B.presence?.observe(id, d.uiEnabled === false ? 'other' : d.origin, d.text);
    if (d.turnId && d.turnId !== B.turnId) switchTextTurn(d.turnId);
    if (d.isNewMessage) { if (B.buf.trim()) flushText(); B.brStack = []; }
    B.buf += String(d.text || '');
    const r = splitSentences(B.buf); B.buf = r.rest; r.done.forEach(x => pushSentence(id, x));
  }
  function flushText() { if (B.buf.trim()) pushSentence(B.turnId, B.buf.trim()); B.buf = ''; }
  function onTurnStart(e) {
    const d = (e && e.detail) || {};
    B.cancelled.delete(d.turnId);    // An explicit start can reuse a discarded response id.
    if (d.turnId && d.turnId !== B.turnId) {      // 只建这一回合的队列，别的回合的句子不动
      switchTextTurn(d.turnId); queue(d.turnId);
      if (B.face && !B.speaking && !B.textOnly && B.face.turnMood) B.face.turnMood(null);      // 上一段已经说完：它的情绪不再用。还在说的不动
    }
    B.lastKey = -9;                                // 回车之前的打字不算回合开始之后的「倾听」
    if (!B.speaking && !B.textOnly) B.thinkUntil = now() + THINK_MAX;
    if (B.face && !B.speaking && !B.textOnly) B.face.setState('thinking');
  }
  // 还没有脸的时候（模型在首次建档、正在换模型）也照样记账：说完了就是说过了，不会之后再无声重演一遍
  function onSpeechStart(e) {
    const d = e?.detail || {};
    const id = d.turnId || B.turnId || d.speechId;
    if (B.cancelled.has(d.turnId)) return;
    B.thinkUntil = 0;
    if (B.speaking && B.speakTurn === id) {
      // Consecutive audio buffers do not restart the sentence clock.
      if (d.speechId) B.speechId = d.speechId;
      return;
    }
    if (B.speaking) retireGesture(B.speakTurn, id);
    B.speechId = d.speechId || null;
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
    B.speaking = true; B.speakTurn = id; B.envS = 0; B.sawSpeech = true; B.silentRuns = 0; B.silentFor = 0;
    B.voicedTurns.add(k); if (B.voicedTurns.size > 8) B.voicedTurns.delete(B.voicedTurns.values().next().value);   // 先出声后结束回合的也记得出过声
    if (B.turnEndAt.has(k)) { B.ttsLags.push(Math.max(0, now() - B.turnEndAt.get(k))); B.turnEndAt.delete(k); if (B.ttsLags.length > 5) B.ttsLags.shift(); }   // 实测语音延迟
    // 被打断时放回队列最前面的那几句已经在整段里了：按条数去掉（不按文字，同一句话后来又说一遍是另一句）
    const nBack = B.requeued.get(k) || 0; B.requeued.delete(k);
    const q = back ? takeQueue(id).slice(nBack) : takeQueue(id);
    B.tl.pending = (back || []).concat(q);
    B.waiting = B.waiting.filter(x => x !== id);
    B.tl.start(now()); if (B.face) B.face.speak(B.tl.line, moodOf(id));
  }
  // 脸接上的时候她已经在说了：按估计的语速跳过念完的句子，从眼前这句的眼前这个字接着演
  function joinSpeech() {
    if (!B.speaking) return;
    const T = B.tl, rest = (T.cur ? [T.cur.text] : []).concat(T.pending);
    let gone = T.time(now()) - (T.cur ? T.cur.start : 0);
    while (rest.length > 1 && gone > T.estimate(rest.slice(0, 1))) gone -= T.estimate([rest.shift()]);
    T.pending = rest; T.start(now() - Math.max(0, Math.min(gone, T.estimate(rest.slice(0, 1))))); B.face.speak(T.line, moodOf(B.speakTurn));
  }
  function finishPlayback() {
    B.speaking = false; B.textOnly = null; B.speechId = null;
    B.tl.active = false; B.tl.pending = []; B.queues.delete(B.speakTurn || '_'); B.speakTurn = null;
    if (B.face) B.face.endSpeech();
    startWaiting();
  }
  function onSpeechEnd(e) {
    if (!B.speaking) return;
    const d = e?.detail || {};
    if (d.turnId && B.speakTurn && d.turnId !== B.speakTurn) return;
    if (d.speechId && B.speechId && d.speechId !== B.speechId) return;
    if (B.turnId && B.turnId !== B.speakTurn) retireGesture(B.speakTurn, B.turnId);
    else B.presence?.end(B.speakTurn);
    finishPlayback();
  }
  // These operations interrupt the entire queue, even when the caller
  // includes the last audio owner's id for bookkeeping.
  const globalStops = new Set(['user_activity', 'user_activity_delayed', 'clear_audio_queue',
    'clear_audio_queue_without_decoder_reset', 'character_switch', 'socket_close', 'session_ended_by_server', 'game_route_end']);
  // A queued audio start or text delta may already be in flight. Keep ids
  // only, with the same bounded history as the gesture controller.
  function rememberCancelled(id) {
    if (!id) return;
    B.cancelled.add(id);
    if (B.cancelled.size > 12) B.cancelled.delete(B.cancelled.values().next().value);
  }
  function cancelOneTurn(id) {
    rememberCancelled(id);
    retireGesture(id);
    B.queues.delete(id); B.replays.delete(id); B.requeued.delete(id); B.owed.delete(id);
    B.turnEndAt.delete(id); B.waiting = B.waiting.filter(k => k !== id);
    if (id === B.turnId) { B.buf = ''; B.brStack = []; B.thinkUntil = 0; }
    if (id === B.endedTurn) B.endedTurn = null;
    if (performing(id)) finishPlayback();
  }
  function onSpeechCancel(e) {
    const d = e?.detail || {};
    if (!globalStops.has(d.source)) {
      if (d.speechId && B.speechId && d.speechId !== B.speechId) return;
      const id = d.turnId || (d.speechId && d.speechId === B.speechId ? B.speakTurn : d.speechId);
      if (id && ((B.turnId && id !== B.turnId) || (B.speakTurn && id !== B.speakTurn))) {
        cancelOneTurn(id);
        return;
      }
    }
    // 用户打断：有声的、纯文字的、还没开始的都停
    for (const id of [B.turnId, B.speakTurn, d.turnId, ...B.queues.keys()]) rememberCancelled(id);
    B.speechId = null;
    B.presence?.cancelSpeech(d, B.turnId, B.speakTurn, d.turnId);
    const busy = B.speaking || B.textOnly || (B.face && (B.face.state === 'speaking' || B.face.state === 'thinking'));
    // 用户每发一条文字也会走到这里：已经等过的那段不能白等，否则关着 TTS、回得又快的人永远攒不够 25 秒。
    // 同时在等的几个回合是同一段时间，只算等得最久的那个
    let waited = 0; for (const [k, at] of B.turnEndAt) { const w = now() - at; if (w < SILENT_S && unheard(k)) waited = Math.max(waited, w); }   // 满 25 秒的定时器算过了
    countSilence(waited);
    B.turnGen++; B.speaking = false; B.textOnly = null; B.speakTurn = null; B.tl.active = false; B.tl.pending = []; B.buf = ''; B.queues.clear(); B.replays.clear(); B.waiting = []; B.owed.clear();
    B.turnEndAt.clear(); B.requeued.clear(); B.thinkUntil = 0; B.brStack = [];        // 取消的回合不算「TTS 没出声」，也不再思考
    if (B.face && busy) B.face.endSpeech();
  }
  // 「TTS 关着」的证据：回合文字结束后没出声的时间，跨回合累计满 25 秒算一次；出过声就清零（onSpeechStart）
  const SILENT_S = 25;
  const unheard = k => B.spokenTurns.has(k) && !B.voicedTurns.has(k);     // 只算本该朗读的回合：只有括号旁白的回复 TTS 本来就不读
  function countSilence(sec) {
    B.silentFor += sec;
    if (B.silentFor >= SILENT_S) { B.silentFor = 0; B.silentRuns = (B.silentRuns || 0) + 1; }
  }
  function onTurnEnd(e) {
    const id = e?.detail?.turnId || B.turnId, gen = B.turnGen;
    if (B.cancelled.has(id)) return;
    if (!B.turnId || id === B.turnId) {
      flushText();
      B.endedTurn = id;
    }
    if (!B.face) return;           // 正在说别的回合也要排上：定时回调里决定立即演还是排队
    // 一段时间都没出声：TTS 可能关着，按文字估计时长演完（之后真出声了会把句子放回去重来）
    const endAt = now(), ek = id || '_';
    B.turnEndAt.set(ek, endAt); if (B.turnEndAt.size > 6) B.turnEndAt.delete(B.turnEndAt.keys().next().value);
    setTimeout(() => {
      if (gen === B.turnGen && B.turnEndAt.get(ek) === endAt && unheard(ek)) countSilence(SILENT_S);
    }, SILENT_S * 1000);
    const pending = () => gen === B.turnGen && B.turnEndAt.get(ek) === endAt;
    const fallback = () => {
      if (!pending()) return;
      const L = B.queues.get(ek) || [];
      if (!B.face || !L.length) { B.thinkUntil = 0; if (B.face && !B.speaking && !B.textOnly && B.face.state === 'thinking') B.face.setState('idle'); return; }
      if (B.speaking || B.textOnly) { if (!B.waiting.includes(id)) B.waiting.push(id); return; }   // 正在演别的回合：排队，演完接着演
      startTextOnly(id);
    };
    // No speech can be scheduled for a complete, silent stage direction.
    if (!B.spokenTurns.has(ek)) { setTimeout(fallback, 0); return; }
    const disabled = ttsDisabled(), wait = ttsWait(disabled);
    const timer = setTimeout(fallback, wait * 1000);
    // The existing Core request may still be in flight. Re-read its local
    // result once at the muted deadline, without moving the audio deadline.
    if (disabled == null && wait === COLD_WAIT) {
      setTimeout(() => {
        if (!pending() || ttsDisabled() !== true) return;
        clearTimeout(timer);
        fallback();
      }, MUTED_WAIT * 1000);
    }
  }
  const COLD_WAIT = 20, MUTED_WAIT = 1.5;
  function ttsDisabled() {
    if (global.appState?.isRecording) return false;
    try { return global.NekoSettingsStore?.get('disableTts') ?? null; } catch (_) { return null; }
  }
  // 回合文字到齐后等多久语音才算「没来」：
  //   还没出过声：TTS 刚启动时很慢（实测十几秒），等 20 秒；
  //   出过声：按最近几次「回合结束 → 出声」实测的延迟，最慢那次 ×1.5 + 1 秒（2~8 秒）；
  //   确认 TTS 没声音（回合结束后累计 25 秒语音都没来）：1.5 秒
  function ttsWait(disabled = ttsDisabled()) {
    // 用户关了语音播报，或者静音 / 音量拖到 0（主程序会让后端停掉合成）：语音不会来。语音通话里模型自己的声音不走合成，不算
    try {
      const V = global.appVolume && global.appVolume.voice, call = !!(global.appState && global.appState.isRecording);
      if (!call && (disabled === true || V?.isSilent() === true)) return MUTED_WAIT;
    } catch (_) {}
    if (B.silentRuns) return MUTED_WAIT;
    if (B.sawSpeech) return B.ttsLags.length ? Math.min(8, Math.max(2, Math.max(...B.ttsLags) * 1.5 + 1)) : 8;   // 出过声但还没量到延迟（先出声后结束回合）：保守等 8 秒
    return COLD_WAIT;
  }
  function startTextOnly(id) {
    B.thinkUntil = 0; B.requeued.delete(id || '_');
    B.tl.pending = takeQueue(id); B.speakTurn = id;
    // 按回合记下整段：演完（或被别的回合打断）之后它的语音才到，也能把句子拿回来；被打断后接着演的那次不覆盖整段
    const k = id || '_';
    if (!B.replays.has(k)) { B.replays.set(k, B.tl.pending.slice()); if (B.replays.size > 4) B.replays.delete(B.replays.keys().next().value); }
    B.textOnly = now() + Math.min(60, B.tl.estimate(B.tl.pending) + 1);
    B.tl.start(now(), true); B.face.speak(B.tl.line, moodOf(id));
  }
  function startWaiting() {
    while (B.waiting.length && B.face && !B.speaking && !B.textOnly) {
      const id = B.waiting.shift();
      if ((B.queues.get(id || '_') || []).length) { startTextOnly(id); return; }
    }
  }
  function typed(fromComposer = false) {
    B.lastKey = now();
    if (B.presence?.typing) {
      B.presence.typing(fromComposer && !B.speaking && !B.textOnly, B.turnId, B.speakTurn);
    } else B.presence?.cancel(B.turnId, B.speakTurn);
    if (B.face) B.face.userKey();
  }
  function onInput(e) {
    const el = e && e.target;
    if (!el || !(el.tagName === 'TEXTAREA' || (el.tagName === 'INPUT' && /^(text|search)?$/.test(el.type || '')) || el.isContentEditable)) return;
    typed(global.isNekoFaceComposerInput?.(e) === true);
  }
  // 桌面版的输入框在单独的聊天窗口：那边经跨窗口总线发「正在输入」（只有信号，不带文字）
  function subscribeTyping() {
    const bus = global.nekoCrossWindowBus;
    if (!bus || typeof bus.subscribe !== 'function') return;
    try {
      B.busSub = bus.subscribe(TYPING_TOPIC, envelope => typed(
        envelope?.payload?.composer === true && ['compact-chat','full-chat'].includes(envelope.senderRole)
      )) || true;
    } catch (_) { B.busSub = true; }
  }

  function install() {
    if (disabled()) return;
    global.addEventListener('live2d-model-ready', e => { const p = e && e.detail && e.detail.modelPath; attach(typeof p === 'string' ? p : (p && p.url) || ''); });
    global.addEventListener('neko-assistant-text-delta', onText);
    global.addEventListener('neko-assistant-turn-start', onTurnStart);
    global.addEventListener('neko-assistant-turn-end', onTurnEnd);
    global.addEventListener('neko-assistant-emotion-ready', onEmotion);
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

  function playIcebreakerReaction(kind, isCurrent, requestId) {
    try { return !!B.presence?.playIcebreakerReaction(kind, isCurrent, requestId); }
    catch (_) { return false; }
  }
  function playStoryReaction(pose, isCurrent, requestId) {
    try { return !!B.presence?.playStoryReaction(pose, isCurrent, requestId); }
    catch (_) { return false; }
  }
  global.NekoFaceBridge = { splitSentences, Timeline, visibleLen, attach, detach, yieldToUser, playIcebreakerReaction, playStoryReaction,
    get presenceReady() { return !!B.presence && !B.model?.destroyed && mgr()?.currentModel === B.model; },
    get face() { return B.face; }, get holding() { return !!B.session; } };
  if (typeof module !== 'undefined' && module.exports) module.exports = { _spokenLen: spokenLen, _pushSentence: pushSentence, _attach: attach, _idleState: idleState, splitSentences, Timeline, visibleLen, _B: B, _yieldToUser: yieldToUser, _onSpeechCancel: onSpeechCancel, _onTurnEnd: onTurnEnd,
    _onText: onText, _onTurnStart: onTurnStart, _onEmotion: onEmotion, _onSpeechStart: onSpeechStart, _onSpeechEnd: onSpeechEnd, _acquire: acquire, _hostBusy: hostBusy, _attachNow: attachNow, _frame: frame,
    _mappedExpressions: mappedExpressions, _tellNoImages: tellNoImages, _ttsWait: ttsWait, _emotionMotion: emotionMotion, _activate: activate };
  else if (global.requestAnimationFrame) {
    if (global.document && global.document.readyState === 'loading') global.document.addEventListener('DOMContentLoaded', install);
    else install();
  }
})(typeof window !== 'undefined' ? window : globalThis);
