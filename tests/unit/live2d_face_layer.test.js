'use strict';

// Face layer (static/live2d/face): sentence timing, text understanding and the
// generic model adapter. Rendering-dependent parts (calibration, the engine's
// per-frame writes) need a real Live2D model and are not covered here.

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const FACE_DIR = path.join(__dirname, '..', '..', 'static', 'live2d', 'face');
const bridge = require(path.join(FACE_DIR, 'neko-face-bridge.js'));
const adapter = require(path.join(FACE_DIR, 'neko-face-adapter.js'));
require(path.join(FACE_DIR, 'neko-face.js'));
const NekoFace = globalThis.NekoFace;

// The bridge's 25 s silence timer would keep this process waiting after the last test.
const nodeSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn, ms, ...args) => { const t = nodeSetTimeout(fn, ms, ...args); if (ms >= 20000) t.unref(); return t; };

test('splitSentences keeps the unfinished tail for the next chunk', () => {
    const r = bridge.splitSentences('今天下雨了。本来想出去走走的……可是');
    assert.deepEqual(r.done, ['今天下雨了。', '本来想出去走走的……']);
    assert.equal(r.rest, '可是');
});

test('splitSentences drops punctuation-only pieces and keeps closing quotes', () => {
    const r = bridge.splitSentences('……。“真的吗？”好！');
    assert.deepEqual(r.done, ['“真的吗？”', '好！']);
    assert.equal(r.rest, '');
});

test('Timeline moves to the next sentence on the pause between TTS segments', () => {
    const tl = new bridge.Timeline();
    tl.push('今天天气很好。');
    tl.push('我们出去玩吧。');
    tl.start(100);
    assert.equal(tl.line.sentences.length, 1);
    let t = 100;
    for (let i = 0; i < 60; i++) { t += 1 / 60; tl.step(t, 1 / 60, true); }        // 1 s voiced
    assert.equal(tl.line.sentences.length, 1, 'no switch while still talking');
    for (let i = 0; i < 18; i++) { t += 1 / 60; tl.step(t, 1 / 60, false); }       // 0.3 s pause
    assert.equal(tl.line.sentences.length, 2);
    const [a, b] = tl.line.sentences;
    assert.ok(b.start > 1.2 && b.start < 1.3, `second sentence starts in the pause (${b.start})`);
    assert.ok(a.end <= b.start + 1e-9);
});

test('Timeline does not switch on a short breath early in a sentence', () => {
    const tl = new bridge.Timeline();
    tl.push('这是一个比较长的句子，中间会换一口气，然后继续说完它。');
    tl.push('下一句。');
    tl.start(0);
    let t = 0;
    for (let i = 0; i < 30; i++) { t += 1 / 60; tl.step(t, 1 / 60, true); }
    for (let i = 0; i < 18; i++) { t += 1 / 60; tl.step(t, 1 / 60, false); }
    assert.equal(tl.line.sentences.length, 1);
});

test('Timeline learns the speaking rate from finished sentences', () => {
    const tl = new bridge.Timeline();
    tl.push('一二三四五六七八九十。');
    tl.push('一二三四五六七八九十。');
    tl.start(0);
    const before = tl.rate;
    tl.next(1.0);                                     // ten characters in one second
    assert.ok(tl.rate > before, `rate ${tl.rate} should rise above ${before}`);
});

const feelings = t => { const d = NekoFace.analyze({ text: t }).dims; return Object.fromEntries(NekoFace.DIMS.filter(k => d[k] > .05).map(k => [k, d[k]])); };

test('what she says is not searched for feelings: only sounds, closing marks and stage directions count', () => {
    // any word that can be denied is left to the host's own emotion analysis, so there is nothing to negate here
    for (const t of ['我很开心。', '我不开心。', '我喜欢你。', '我不喜欢你。', '谁说我不喜欢你。', '有点难过。', 'I love you.', "I don't love you.", "I'm so sad.", '大好き。', '好きじゃない。', '사랑해.', '안 좋아해.', '不要走。', '最高气温三十度。'])
        assert.deepEqual(feelings(t), {}, t);
    const has = (t, k) => assert.ok(feelings(t)[k] > .25, `${t}: ${k} ${JSON.stringify(feelings(t))}`);
    for (const t of ['哈哈哈，你好笨。', '好呀嘿嘿', 'hahaha, sure.', 'えへへ、いいよ。', '좋아ㅋㅋㅋ', 'Jajaja, claro.', 'хахаха']) has(t, 'amuse');
    for (const t of ['呜呜，等等我。', 'ㅠㅠ']) has(t, 'sad');
    for (const t of ['唉，下雨了。', 'Sigh. Fine.', 'はぁ、そう。']) has(t, 'weary');
    for (const t of ['哼，随便你。', 'Hmph, whatever.']) has(t, 'sulk');
    for (const t of ['哇，这么大。', 'Wow, look.', '와, 진짜.', 'えっ、そう。']) has(t, 'surprise');
    has('嗯……我想想。', 'hesitant'); has('走吧！', 'excite'); has('去哪？', 'curious');
    // a sound inside another word is not a sound
    for (const t of ['她哼着歌。', '우유와 빵.', 'A lollipop.', 'The umbrella.', '음악을 듣자.']) assert.deepEqual(feelings(t), {}, t);
});

test('a sound word never is an everyday word of another language', () => {
    for (const t of ['와, 진짜!', '정말? 와 대박.', '와아. 와!']) assert.equal(NekoFace.analyze({ text: t }).ev[0].kind, 'startle', t);
    for (const t of ['Eu tenho um gato em casa.', 'Hoje é um dia bonito!', 'Um, dois, três.', '"고양이"와 "강아지"를 봤어.', '숫자 2와 3을 더해.', '(우유)와 빵을 샀어.']) assert.deepEqual(NekoFace.analyze({ text: t }).ev, [], t);
});

test('the lists hold plain words only', () => {
    for (const S of NekoFace.SOUNDS) for (const w of [...S.words, ...S.solo, ...S.free]) assert.match(w, /^[\p{L}]+$/u, w);
    for (const [words] of NekoFace.ACTIONS) for (const w of words) assert.match(w, /^[\p{L}]+$/u, w);
});

test('the host emotion leads for the whole reply and eases a little after the first sentence; sounds add to it', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 5, state: 'speaking', events: [], mood: {}, lastDims: null, audio: {}, cues: [], _cue() {}, _push() {} }, NekoFace.prototype);
    self._symCues = () => {};
    const say = () => { self._startSentence({ text: '好的。', start: 0, end: 1 }); return self.plan.dims.sad; };
    self.hostLabel = 'sad';
    const run = [say(), say(), say(), say()];
    assert.ok(run[0] > run[1] && run[1] > run[2] && run[2] === run[3] && run[3] > .45, run.join(' '));
    self.setState = () => {}; self.speak(null, 'sad');
    assert.equal(say(), run[0], 'the same emotion in the next reply starts at full strength again');
    const d = NekoFace.analyze({ text: '哈哈，好的。', mood: 'angry' }).dims;
    assert.ok(d.anger > .7 && d.amuse > .5);
});

function fakeSource() {
    return {
        n: 8,
        params: [
            { id: 'ParamEyeLOpen', name: '左眼 开闭' },
            { id: 'ParamMouthOpenY', name: '口 开闭' },
            { id: 'Param12', name: '猫耳 左' },
            { id: 'Param13', name: '尾巴 1' },
            { id: 'Param20', name: '泪' },
            { id: 'Param21', name: '衣服切换' },
            { id: 'Param22', name: '马尾 摇' },
            { id: 'Param23', name: '水印' },
        ],
        physics: [
            { name: '猫耳 左', in: ['ParamAngleX'], out: ['Param12'] },
            { name: '尾巴摇摆', in: ['ParamBodyAngleX'], out: ['Param13'] },
            { name: '马尾', in: ['ParamAngleX'], out: ['Param22'] },
        ],
        expressions: [
            { name: 'sad_cry', params: [['Param20', 1, 'Add']] },
            { name: 'exp_07', params: [['ParamEyeLOpen', -0.6, 'Add'], ['ParamMouthOpenY', 0.5, 'Add']] },
            { name: '常驻_衣服', params: [['Param21', 1, 'Overwrite']] },
        ],
    };
}

test('adapter recognises ears, tail and tears by display name, not by id', () => {
    const prof = adapter.analyzeStatic(fakeSource());
    assert.ok(prof.ears.some(e => e.id === 'Param12'), JSON.stringify(prof.ears));
    const tailIds = prof.tails.flatMap(t => t.segs.map(s => s.id));
    assert.ok(tailIds.includes('Param13'), JSON.stringify(prof.tails));
    assert.ok(!tailIds.includes('Param22'), 'a ponytail is not a tail');
    assert.ok(prof.sym.tear || prof.sym.tearful, JSON.stringify(Object.keys(prof.sym)));
});

test('adapter never drives costume / watermark / resident-expression params', () => {
    const prof = adapter.analyzeStatic(fakeSource());
    for (const name of ['衣服切换', '水印']) {
        assert.ok(prof.blocked.includes(name), `${name} should be blocked: ${JSON.stringify(prof.blocked)}`);
    }
    const driven = [...Object.values(prof.sym).map(s => s.id), ...Object.values(prof.ids).flat()];
    assert.ok(!driven.includes('Param21') && !driven.includes('Param23'));
});

test('adapter labels expressions by prefix and skips resident ones', () => {
    const src = fakeSource();
    const prof = adapter.analyzeStatic(src);
    const exps = adapter.classifyExps(src, prof);
    const byName = Object.fromEntries(exps.map(x => [x.name, x]));
    assert.equal(byName.sad_cry.label.emo, 'sad');
    assert.equal(byName['常驻_衣服'], undefined);
});

// The face layer is loaded on demand from the tail of avatar-performance-stage.js
// (templates/index.html is at its external-script ceiling).
function runFaceLoader({ petHost = true, disabled = false, readyState = 'complete' } = {}) {
    const fs = require('node:fs');
    const vm = require('node:vm');
    const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'avatar', 'avatar-performance-stage.js'), 'utf8');
    const tail = source.slice(source.indexOf('// 表情层（static/live2d/face/）'));
    const added = [];
    const listeners = {};
    const document = {
        readyState,
        currentScript: { src: 'http://127.0.0.1:48911/static/avatar/avatar-performance-stage.js?v=abc123' },
        querySelector: sel => (petHost && sel.includes('pet-all') ? {} : null),
        createElement: () => ({}),
        addEventListener: (type, fn) => { listeners[type] = fn; },
        head: { appendChild: el => { added.push(el); setImmediate(() => el.onload && el.onload()); } },
    };
    const window = { localStorage: { getItem: k => (disabled && k === 'neko.face.enabled' ? '0' : null) } };
    vm.runInNewContext(tail, { window, document, console, encodeURIComponent });
    return { added, listeners, window };
}

test('face loader loads adapter, engine and bridge in order on the pet page, with the page version', async () => {
    const { added, window } = runFaceLoader();
    // each file is appended only after the previous one loaded; wait for the chain instead of a fixed delay
    for (let i = 0; i < 100 && added.length < 6; i++) await new Promise(r => setTimeout(r, 10));
    assert.deepEqual(added.map(s => s.src), [
        '/static/live2d/face/neko-face-adapter.js?v=abc123',
        '/static/live2d/face/neko-face.js?v=abc123',
        '/static/live2d/face/neko-presence.js?v=abc123',
        '/static/live2d/live2d-presence-motion.js?v=abc123',
        '/static/live2d/face/neko-everyday.js?v=abc123',
        '/static/live2d/face/neko-face-bridge.js?v=abc123',
    ]);
    assert.equal(window.__nekoFaceLoading, true);
});

test('face loader loads nothing on other pages or when switched off, and waits for DOMContentLoaded', async () => {
    assert.equal(runFaceLoader({ petHost: false }).added.length, 0);
    assert.equal(runFaceLoader({ disabled: true }).added.length, 0);
    const early = runFaceLoader({ readyState: 'loading' });
    assert.equal(early.added.length, 0);
    early.listeners.DOMContentLoaded();
    for (let i = 0; i < 100 && early.added.length < 6; i++) await new Promise(r => setTimeout(r, 10));
    assert.equal(early.added.length, 6);
});

test('motionSummary reads curve peaks and means across linear, bezier and stepped segments', () => {
    const m = adapter.motionSummary({ Curves: [
        { Target: 'Parameter', Id: 'Star', Segments: [0, 0, 0, 0.5, 1, 1, 0.6, 0.5, 0.7, 1, 0.9, 0, 2, 1.2, 0] },
        { Target: 'PartOpacity', Id: 'Part', Segments: [0, 1, 0, 1, 1] },
    ] });
    assert.equal(m.max.Star, 1);
    assert.equal(m.max.Part, undefined);
    assert.ok(m.mean.Star > 0 && m.mean.Star < 1);
});

test('mineAuthor collects which symbols the model author switches on per emotion, and the resting blush', () => {
    const prof = {
        sym: { star: { id: 'PStar', on: 1 }, teeth: { id: 'PTeeth', on: 1 }, blush: { id: 'ParamCheek', on: null } },
        gestures: { coverMouth: { id: 'PCover', on: 1 }, waveR: { id: 'PWaveR', on: 1 } },
    };
    const src = { motions: [
        { group: 'happy', max: { PStar: 1.2, PTeeth: 1.1, PCover: 1.2, ParamCheek: 1.1 }, mean: { ParamCheek: 1.0 } },
        { group: 'happy', max: { PStar: 1.2, PTeeth: 0.2 }, mean: {} },
        { group: 'Idle', max: { PCover: 1.2 }, mean: { ParamCheek: 0.9 } },
        { group: 'neutral', max: { PWaveR: 1.2 }, mean: { ParamCheek: 0.8 } },
        { group: 'TapBody', max: { PStar: 1 }, mean: {} },
    ] };
    const au = adapter.mineAuthor(src, prof);
    assert.deepEqual(au.groups.happy, [['coverMouth', 'star', 'teeth'], ['star']]);
    assert.deepEqual(au.groups.idle, [['coverMouth']]);
    assert.deepEqual(au.groups.neutral, [['waveR']]);
    assert.equal(au.groups.TapBody, undefined);
    assert.equal(au.cheek.idle, 0.9);
    assert.equal(adapter.mineAuthor({ motions: [] }, prof), null);
});

test('analyzeStatic pairs "…动画" companion params with their symbol and keeps them out of the symbol slots', () => {
    const src = {
        params: [
            { id: 'P73', name: '眩晕眼' }, { id: 'P82', name: '晕晕眼动画' },
            { id: 'P69', name: '汗' }, { id: 'P83', name: '流汗动画' },
            { id: 'P70', name: '省略号' }, { id: 'P84', name: '省略号动画' },
            { id: 'P75', name: '【开关】右-挥手' }, { id: 'P95', name: '右手-摆手动画' },
            { id: 'P68', name: '星星眼' }, { id: 'P88', name: '外面星星动画1' },
        ],
        physics: [{ name: 'star', in: ['ParamEyeLOpen'], out: ['P88'] }],
        expressions: [],
    };
    const prof = adapter.analyzeStatic(src);
    assert.equal(prof.sym.swirl.id, 'P73');
    assert.equal(prof.sym.sweat.id, 'P69');
    assert.equal(prof.sym.ellipsis.id, 'P70');
    assert.equal(prof.gestures.waveR.id, 'P75');
    const by = Object.fromEntries(prof.anims.map(a => [a.id, a.for]));
    assert.deepEqual(by, { P82: 'swirl', P83: 'sweat', P84: 'ellipsis', P95: 'waveR' });   // physics-driven stars are left alone
});

test('splitSentences ends English sentences on a period followed by space, but not decimals or abbreviations', () => {
    const r = bridge.splitSentences('It costs 3.5 dollars. Mr. Smith is sad. Next');
    assert.deepEqual(r.done, ['It costs 3.5 dollars.', 'Mr. Smith is sad.']);
    assert.equal(r.rest, ' Next');
});

test('a clicked or combo-clicked avatar gets the performance locks and blink back for a while', () => {
    const B = bridge._B, face = { enabled: true, setActive(on) { this.enabled = on; } };
    const released = [];
    globalThis.AvatarPerformance = { getDefaultCoordinator: () => ({ release: id => released.push(id) }) };
    const m = globalThis.live2dManager = { _suspendEyeBlinkOverride: true, CLICK_EFFECT_DURATION: 5000 };
    B.face = face; B.session = { id: 's1' }; B.prevBlink = false;
    bridge._yieldToUser(4);
    assert.equal(face.enabled, false);
    assert.equal(B.session, null);
    assert.deepEqual(released, ['s1']);
    assert.equal(m._suspendEyeBlinkOverride, false, 'the value from before the takeover comes back');
    assert.ok(B.yieldUntil > performance.now() / 1000 + 5.5, 'waits out the 5 s click effect plus its recovery');
    // not holding the lock (a tutorial owns the eyes): a click must not touch the blink switch
    m._suspendEyeBlinkOverride = true; face.enabled = false;
    bridge._yieldToUser(4);
    assert.equal(m._suspendEyeBlinkOverride, true);
    B.face = null; B.yieldUntil = 0; delete globalThis.live2dManager; delete globalThis.AvatarPerformance;
});

test('cancelling a reply stops a text-only performance and the pending turn-end start', async () => {
    const B = bridge._B;
    let ended = 0;
    B.face = { state: 'speaking', endSpeech() { ended++; }, setState() {}, speak() { throw new Error('should not start'); } };
    B.textOnly = performance.now() / 1000 + 20; B.tl.pending = ['还没演完的一句。'];
    bridge._onSpeechCancel();
    assert.equal(B.textOnly, null);
    assert.deepEqual(B.tl.pending, []);
    assert.equal(ended, 1);
    B.face.state = 'thinking'; B.tl.pending = ['新的一句。'];
    bridge._onTurnEnd();
    bridge._onSpeechCancel();
    await new Promise(r => setTimeout(r, 1700));      // the 1.5 s text-only fallback must not fire
    B.face = null; B.tl.pending = [];
});

test('expressions that also flip a blocked switch (costume / watermark) are never used', () => {
    const src = {
        params: [{ id: 'ParamMouthForm', name: '嘴 变形' }, { id: 'PCloth', name: '衣服切换' }],
        physics: [], expressions: [{ name: 'happy_smile', params: [['ParamMouthForm', 1, 'Add'], ['PCloth', 1, 'Add']] }],
    };
    const prof = adapter.analyzeStatic(src);
    assert.ok(prof.blockedIds.includes('PCloth'));
    const exps = adapter.classifyExps(src, prof);
    assert.equal(exps[0].kind, 'costume');
    assert.equal(exps[0].blocked, true);
});

test('_addDeg undoes only what the clamped parameter really took', () => {
    const v = [28];
    const core = {
        getParameterValueByIndex: i => v[i],
        addParameterValueByIndex: (i, d) => { v[i] = Math.min(30, v[i] + d); },
    };
    const self = { P: { headX: { i: 0 } }, core, _added: {} };
    NekoFace.prototype._addDeg.call(self, 'headX', 5);
    assert.equal(self._added.headX, 2);
});

test('mineAuthor splits symbols the author switched on one after another into separate combos', () => {
    const prof = { sym: { halfLid: { id: 'PHalf', on: 1 }, speechless: { id: 'PNo', on: 1 }, blush: { id: 'ParamCheek' } }, gestures: {} };
    const seq = adapter.motionSummary({ Curves: [
        { Target: 'Parameter', Id: 'PHalf', Segments: [0, 0, 0, 0.3, 1, 0, 2.0, 1, 0, 2.3, 0, 0, 6, 0] },
        { Target: 'Parameter', Id: 'PNo', Segments: [0, 0, 0, 2.4, 0, 0, 2.7, 1, 0, 5.0, 1, 0, 5.3, 0] },
    ] });
    const both = adapter.motionSummary({ Curves: [
        { Target: 'Parameter', Id: 'PHalf', Segments: [0, 0, 0, 0.3, 1, 0, 5.0, 1, 0, 5.3, 0] },
        { Target: 'Parameter', Id: 'PNo', Segments: [0, 0, 0, 0.4, 1, 0, 5.0, 1, 0, 5.3, 0] },
    ] });
    const au = adapter.mineAuthor({ motions: [Object.assign({ group: 'angry' }, seq), Object.assign({ group: 'angry' }, both)] }, prof);
    assert.deepEqual(au.groups.angry, [['halfLid'], ['speechless'], ['halfLid', 'speechless']]);
});

test('taking over the model stops idle motion, runtime breath and runtime blink, and handing back restores them', () => {
    const breath = {}, blink = {}, stopped = [];
    const im = { breath, eyeBlink: blink, motionManager: { groups: { idle: 'Idle' }, stopAllMotions: () => stopped.push(1) } };
    const self = { opts: {}, model: { internalModel: im, autoFocus: true }, _active: false, _added: {}, P: {}, core: {}, enabled: false };
    Object.setPrototypeOf(self, NekoFace.prototype);
    self.setActive(true);
    assert.equal(self.enabled, true);
    assert.equal(im.breath, undefined);
    assert.equal(im.eyeBlink, undefined);
    assert.equal(im.motionManager.groups.idle, '__no_idle__');
    assert.equal(self.model.autoFocus, false);
    assert.equal(stopped.length, 1);
    self.setActive(false);
    assert.equal(self.enabled, false);
    assert.equal(im.breath, breath);
    assert.equal(im.eyeBlink, blink);
    assert.equal(im.motionManager.groups.idle, 'Idle');
    assert.equal(self.model.autoFocus, true);
});

// ---- review round 2 (wehos / Codex)

test('music playing, a click action or a click effect make the face layer step aside', () => {
    const B = bridge._B;
    globalThis.live2dManager = { hasActiveActionMotion: () => false, _currentClickEffectId: null };
    globalThis.isMusicAudible = () => true;
    assert.equal(bridge._hostBusy(), 'music');
    B.speaking = true; assert.equal(bridge._hostBusy(), '', 'while speaking the face keeps the lock');
    B.speaking = false; globalThis.isMusicAudible = () => false;
    globalThis.live2dManager.hasActiveActionMotion = () => true;
    assert.equal(bridge._hostBusy(), 'action');
    globalThis.live2dManager.hasActiveActionMotion = () => false; globalThis.live2dManager._currentClickEffectId = 'c1';
    assert.equal(bridge._hostBusy(), 'click');
    delete globalThis.live2dManager; delete globalThis.isMusicAudible;
});

test('a model with too few recognised channels is not taken over; a good one routes setEmotion into the face', async () => {
    const B = bridge._B;
    const made = [];
    class FakeFace { constructor() { made.push(this); this.moods = []; } setActive(on) { this.enabled = on; } hostMood(l) { this.moods.push(l); } knows() { return true; } destroy() {} }
    globalThis.NekoFace = FakeFace;
    let ids = {};
    globalThis.NekoAdapter = { profile: async () => ({ report: [] }), toFaceOpts: () => ({ ids }) };
    globalThis.AvatarPerformance = { getDefaultCoordinator: () => ({ acquire: () => ({ id: 'sx' }), release() {} }) };
    const model = {}, orig = async () => 'host';
    const m = globalThis.live2dManager = { currentModel: model, setEmotion: orig, _applyTemporaryPoseOverride() {} };
    await bridge._attachNow(m, model, '');
    assert.ok(B.face === null, 'no eyes / head / brows: leave the model to the host');
    assert.equal(made.length, 0);
    ids = { eyeLOpen: ['PARAM_EYE_L_OPEN'], angleX: ['PARAM_ANGLE_X'], mouthForm: ['PARAM_MOUTH_FORM'] };
    await bridge._attachNow(m, model, '');
    assert.ok(B.face && B.session);
    assert.equal(await m.setEmotion('sad'), true);
    assert.deepEqual(B.face.moods, ['sad'], 'the host emotion (any language) feeds the face instead of hitting the lock');
    require(path.join(FACE_DIR, 'neko-face-bridge.js'));
    globalThis.NekoFaceBridge.detach();
    assert.equal(m.setEmotion, orig, 'detach puts setEmotion back');
    globalThis.NekoFace = NekoFace;
    delete globalThis.NekoAdapter; delete globalThis.AvatarPerformance; delete globalThis.live2dManager;
});

test('legacy PARAM_* names are recognised', () => {
    const P = ['PARAM_ANGLE_X', 'PARAM_EYE_L_OPEN', 'PARAM_EYE_R_OPEN', 'PARAM_BROW_L_Y', 'PARAM_MOUTH_FORM'].map(id => ({ id, name: '' }));
    const prof = adapter.analyzeStatic({ params: P, physics: [], expressions: [] });
    assert.deepEqual(prof.ids.angleX, ['PARAM_ANGLE_X']);
    assert.deepEqual(prof.ids.eyeLOpen, ['PARAM_EYE_L_OPEN']);
    assert.deepEqual(prof.ids.browLY, ['PARAM_BROW_L_Y']);
    assert.deepEqual(prof.ids.mouthForm, ['PARAM_MOUTH_FORM']);
});

test('names: 红晕 is a blush, Heart pendant is not an ear, twintail is not a tail, CatEar is an ear', () => {
    const prof = adapter.analyzeStatic({
        params: [{ id: 'P1', name: '红晕' }, { id: 'PA', name: 'a' }, { id: 'PB', name: 'b' }, { id: 'PC', name: 'c' }, { id: 'PD', name: 'd' }],
        physics: [
            { name: 'Heart pendant', in: ['ParamAngleX'], out: ['PA'] },
            { name: 'twintail L', in: ['ParamAngleX'], out: ['PB'] },
            { name: 'CatEar L', in: ['ParamAngleX'], out: ['PC'] },
        ],
        expressions: [],
    });
    assert.equal(prof.sym.swirl, undefined);
    assert.equal(prof.sym.blush && prof.sym.blush.id, 'P1');
    const earOut = prof.ears.map(e => e.id), tailOut = prof.tails.flatMap(t => t.segs.map(x => x.id));
    assert.ok(!earOut.includes('PA'));
    assert.ok(!tailOut.includes('PB'));
    assert.ok(earOut.includes('PC'));
});

test('a Multiply 0.5 on the eyes is a half-closed eye, not a widened one', () => {
    const src = {
        params: [{ id: 'ParamEyeLOpen', name: '', def: 1 }, { id: 'ParamEyeROpen', name: '', def: 1 }, { id: 'ParamBrowLY', name: '', def: 0 }, { id: 'ParamBrowRY', name: '', def: 0 }],
        physics: [], expressions: [{ name: 'exp_07', params: [['ParamEyeLOpen', .5, 'Multiply'], ['ParamEyeROpen', .5, 'Multiply'], ['ParamBrowLY', .5, 'Add'], ['ParamBrowRY', .5, 'Add']] }],
    };
    const prof = adapter.analyzeStatic(src);
    const [X] = adapter.classifyExps(src, prof);
    assert.notEqual(X.label && X.label.emo, 'surprise');
});

test('mineAuthor keeps a symbol the author switched on for less than 250 ms', () => {
    const prof = { sym: { star: { id: 'PStar', on: 1 } }, gestures: {} };
    const curve = { Target: 'Parameter', Id: 'PStar', Segments: [0, 0, 0, 0.1, 1, 0, 0.2, 0] };
    const sum = adapter.motionSummary({ Curves: [curve] });
    const au = adapter.mineAuthor({ motions: [Object.assign({ group: 'happy' }, sum)] }, prof);
    assert.ok(au.groups.happy.some(c => c.includes('star')));
});

test('English sentence ends: after an integer, before a closing quote; decimals stay whole', () => {
    assert.deepEqual(bridge.splitSentences('I bought 2. Next ').done, ['I bought 2.']);
    assert.deepEqual(bridge.splitSentences('He said "Hello." Next ').done, ['He said "Hello."']);
    assert.deepEqual(bridge.splitSentences('He said Hello. Next ').done, ['He said Hello.']);
    assert.deepEqual(bridge.splitSentences('3.5 apples are left').done, []);
});

test('alphabetic text is timed by words', () => {
    const n = bridge.visibleLen('Sure, I can help you with that today.');
    assert.ok(n / 4.3 < 3.5, 'about 2-3 s like English TTS, not 6-7 s');
});

test('text-only mode reaches every sentence within its budget and leaves the speech rate alone', () => {
    const tl = new bridge.Timeline();
    for (let i = 0; i < 6; i++) tl.push('这是第' + i + '句话这是第句话这是。');
    const budget = tl.estimate(tl.pending) + 1, rate0 = tl.rate;
    tl.start(0, true);
    for (let t = 0; t < budget; t += 1 / 30) tl.step(t, 1 / 30, false);
    assert.equal(tl.line.sentences.length, 6);
    assert.equal(tl.rate, rate0);
});

test('two turns keep their own sentences; a late TTS start gets the already-shown sentences back', async () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, speak() { this.state = 'speaking'; }, endSpeech() { this.state = 'idle'; } };
    B.face = face; B.queues.clear(); B.turnId = null; B.speaking = false; B.textOnly = null;
    bridge._onTurnStart({ detail: { turnId: 'A' } });
    bridge._onText({ detail: { turnId: 'A', text: '第一回合第一句。第一回合第二句。' } });
    bridge._onSpeechStart({ detail: { turnId: 'A' } });
    bridge._onTurnStart({ detail: { turnId: 'B' } });
    bridge._onText({ detail: { turnId: 'B', text: '第二回合的话。' } });
    assert.deepEqual(B.tl.pending, ['第一回合第二句。'], 'B starting does not wipe what A still has to say');
    bridge._onSpeechEnd({ detail: { turnId: 'A' } });
    assert.deepEqual(B.queues.get('B'), ['第二回合的话。'], 'A ending does not wipe B');
    bridge._onSpeechStart({ detail: { turnId: 'B' } });
    assert.equal(B.tl.line.sentences[0].text, '第二回合的话。');
    bridge._onSpeechEnd({ detail: { turnId: 'B' } });
    // one-sentence reply whose audio arrives 2 s after the text
    B.sawSpeech = false; B.silentRuns = 1;   // TTS already found silent once: the short fallback wait applies
    bridge._onTurnStart({ detail: { turnId: 'C' } });
    bridge._onText({ detail: { turnId: 'C', text: '只有一句。' } });
    bridge._onTurnEnd({ detail: { turnId: 'C' } });
    await new Promise(r => setTimeout(r, 1600));
    assert.ok(B.textOnly, 'no audio yet: the text-only fallback runs');
    bridge._onSpeechStart({ detail: { turnId: 'C' } });
    assert.equal(B.tl.line.sentences.length, 1);
    assert.equal(B.tl.line.sentences[0].text, '只有一句。', 'the real speech still gets its sentence');
    bridge._onSpeechCancel();
    B.face = null;
});

test('the frame loop uses the host frame pacing and stops without a face', () => {
    const B = bridge._B;
    let paced = 0;
    globalThis.nekoFramePacing = { requestPacedFrame: () => { paced++; return () => {}; } };
    B.face = null; B.loop = null;
    bridge._frame();
    assert.equal(paced, 0);
    assert.equal(B.loop, null);
    delete globalThis.nekoFramePacing;
});

test('calibration draws through the raw update, not the host wrapper that rewrites eyes and mouth', async () => {
    const vals = [0];
    const core = {
        getParameterCount: () => 1, getParameterValueByIndex: i => vals[i], setParameterValueByIndex: (i, v) => { vals[i] = v; },
        update() { vals[0] = 1; },                       // host wrapper: forces the eye open
    };
    const raw = function () {};                          // the original update leaves parameters alone
    const model = { internalModel: { coreModel: core } };
    let seen = null;
    await adapter._held(null, model, { rawUpdate: raw }, async () => { core.setParameterValueByIndex(0, 0); adapter._upd(core); seen = vals[0]; });
    assert.equal(seen, 0);
    adapter._upd(core);
    assert.equal(vals[0], 1, 'outside calibration the normal update is used again');
});

test('a failed vision request is marked for retry; the cache key follows the expression list', async () => {
    assert.equal(await adapter._askVision(async () => false, { report: [] }), false);
    assert.equal(await adapter._askVision(async () => 2, { report: [] }), true);
    const mk = ex => ({ internalModel: { settings: { json: { FileReferences: { Expressions: ex, Motions: {} } } } } });
    assert.notEqual(adapter.fingerprint(mk([{ Name: 'a', File: 'a.exp3.json' }])), adapter.fingerprint(mk([{ Name: 'b', File: 'b.exp3.json' }])));
});

test('handing back resets what the face wrote, and idle moments stop when someone talks', () => {
    const vals = { 0: -.61, 1: .3 };
    const core = { getParameterDefaultValue: () => 0, setParameterValueByIndex: (i, v) => { vals[i] = v; } };
    const self = Object.setPrototypeOf({ core, P: { browLY: { i: 0 }, angleX: { i: 1 } }, anims: [] }, NekoFace.prototype);
    self._resetWritten();
    assert.deepEqual(self._pendingReset, [[0, 0]], 'brows go back to default; head angles are additive and already undone');
    const f2 = Object.setPrototypeOf({ getTime: () => 0, clock: 10, state: 'idle', events: [], stateAt: 0, lastUser: 0, base: {}, gaze: {}, typing: {},
        symPop: [{ name: 'halfLid', idle: true, t0: 9, a: .2, h: 3, r: .2 }], pulses: [{ kind: 'idleMoment', idle: true, t0: 9, a: .5, h: 3, r: .8 }] }, NekoFace.prototype);
    f2._maybeGazeBlink = () => {};
    f2.setState('listening');
    assert.ok(f2.symPop[0].h < 1 && f2.pulses[0].h < 1, 'the idle half-lid starts fading now');
});

test('the host emotion fills sentences the text says nothing about', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 5, state: 'speaking', events: [], mood: {}, plan: { dims: Object.fromEntries(NekoFace.DIMS.map(k => [k, 0])) } }, NekoFace.prototype);
    self.hostMood('sad');
    assert.ok(self.plan.dims.sad > .3);
});

// ---- review round 3 (bots)

test('speech starting before the sentence end keeps the unfinished text; neutral clears the host fallback', () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, speak() {}, endSpeech() {} };
    B.face = face; B.queues.clear(); B.turnId = null; B.speaking = false; B.textOnly = null; B.buf = '';
    bridge._onTurnStart({ detail: { turnId: 'D' } });
    bridge._onText({ detail: { turnId: 'D', text: '还没说完的半句' } });
    bridge._onSpeechStart({ detail: { turnId: 'D' } });
    assert.equal(B.tl.line.sentences[0].text, '还没说完的半句');
    bridge._onSpeechCancel(); B.face = null;
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 5, state: 'idle', events: [], mood: {}, speechEnd: null }, NekoFace.prototype);
    self.hostMood('happy'); assert.equal(self.hostLabel, 'happy');
    self.hostMood('neutral'); assert.equal(self.hostLabel, null);
});

test('scripts outside CJK / Latin still get a length (Greek, Arabic, Thai)', () => {
    assert.ok(bridge.visibleLen('Καλημέρα σας, τι κάνετε σήμερα;') >= 6);
    assert.ok(bridge.visibleLen('مرحبا كيف حالك اليوم') >= 5);
    assert.ok(bridge.visibleLen('สวัสดีครับวันนี้เป็นอย่างไรบ้าง') >= 8);
});

test('speech arriving after the text-only run has finished still gets the sentences; a queued turn plays after the current one', async () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, speak() { this.state = 'speaking'; }, endSpeech() { this.state = 'idle'; } };
    B.face = face; B.queues.clear(); B.turnId = null; B.speaking = false; B.textOnly = null; B.buf = ''; B.waiting = [];
    // once audio has been heard this session, a turn end waits longer for slow TTS instead of acting the text out first
    B.sawSpeech = true;
    bridge._onTurnStart({ detail: { turnId: 'W' } });
    bridge._onText({ detail: { turnId: 'W', text: '慢一点的语音。' } });
    bridge._onTurnEnd({ detail: { turnId: 'W' } });
    await new Promise(r => setTimeout(r, 1600));
    assert.equal(B.textOnly, null);
    bridge._onSpeechStart({ detail: { turnId: 'W' } });
    assert.equal(B.tl.line.sentences[0] && B.tl.line.sentences[0].text, '慢一点的语音。');
    bridge._onSpeechEnd({ detail: { turnId: 'W' } });
    B.sawSpeech = false; B.silentRuns = 1;
    bridge._onTurnStart({ detail: { turnId: 'E' } });
    bridge._onText({ detail: { turnId: 'E', text: '一句话。' } });
    bridge._onTurnEnd({ detail: { turnId: 'E' } });
    await new Promise(r => setTimeout(r, 1600));
    assert.ok(B.textOnly);
    // the text-only run ends (frame() would do this), then the audio finally starts
    B.textOnly = null; B.tl.active = false; B.speakTurn = null;
    bridge._onSpeechStart({ detail: { turnId: 'E' } });
    assert.equal(B.tl.line.sentences[0] && B.tl.line.sentences[0].text, '一句话。');
    bridge._onSpeechEnd({ detail: { turnId: 'E' } });
    B.sawSpeech = false; B.silentRuns = 1;   // F / G below simulate TTS being off
    // F plays text-only; G's turn ends meanwhile and must play right after F
    bridge._onTurnStart({ detail: { turnId: 'F' } });
    bridge._onText({ detail: { turnId: 'F', text: '第一段。' } });
    bridge._onTurnEnd({ detail: { turnId: 'F' } });
    await new Promise(r => setTimeout(r, 1600));
    bridge._onTurnStart({ detail: { turnId: 'G' } });
    bridge._onText({ detail: { turnId: 'G', text: '第二段。' } });
    bridge._onTurnEnd({ detail: { turnId: 'G' } });
    await new Promise(r => setTimeout(r, 1600));
    assert.deepEqual(B.waiting, ['G']);
    B.textOnly = 1;                                  // force F's deadline into the past
    globalThis.nekoFramePacing = { requestPacedFrame: () => () => {} };
    globalThis.appState = {};
    face.onAudio = () => {};
    bridge._frame();
    assert.equal(B.speakTurn, 'G');
    assert.equal(B.tl.line.sentences[0].text, '第二段。');
    bridge._onSpeechCancel(); B.face = null; B.loop = null;
    delete globalThis.nekoFramePacing; delete globalThis.appState;
});

// ---- parity with the host's old expression system

test('emotion bindings from the model manager map to expression names; the resident set is left out', () => {
    const model = { internalModel: { settings: { json: { FileReferences: { Expressions: [
        { Name: 'smile_big', File: 'expressions/smile_big.exp3.json' }, { Name: 'cry', File: 'exp\\cry.exp3.json' }, { Name: 'glasses', File: 'expressions/glasses.exp3.json' }] } } } } };
    const m = { getEmotionMapping: () => ({ expressions: { Happy: ['expressions/smile_big.exp3.json'], sad: ['cry.exp3.json', 'missing.exp3.json'], 常驻: ['expressions/glasses.exp3.json'] } }) };
    assert.deepEqual(bridge._mappedExpressions(m, model), { happy: ['smile_big'], sad: ['cry'] });
});

test('the tutorial makes the face step aside; taking the lock back clears a leftover host expression; host fallback breath is skipped while held', async () => {
    const B = bridge._B;
    globalThis.live2dManager = { hasActiveActionMotion: () => false };
    globalThis.nekoYuiGuideFaceForwardLock = true;
    assert.equal(bridge._hostBusy(), 'tutorial');
    delete globalThis.nekoYuiGuideFaceForwardLock;
    globalThis.isNekoHomeTutorialInteractionLocked = () => true;
    assert.equal(bridge._hostBusy(), 'tutorial');
    delete globalThis.isNekoHomeTutorialInteractionLocked;
    // an expression the host switched on while the face had stepped aside (music / after a click) is faded out on taking the lock back
    let cleared = 0, faded = 0, breaths = 0;
    globalThis.live2dManager = { hasActiveTransientExpression: () => true, smoothResetToInitialState: () => { faded++; return Promise.resolve(); }, clearExpression: () => { cleared++; return Promise.resolve(); } };
    const keep = B.face; B.face = null;
    bridge._activate();
    assert.equal(faded, 1); assert.equal(cleared, 0);
    globalThis.live2dManager.hasActiveTransientExpression = () => false;
    bridge._activate();
    assert.equal(faded, 1, 'nothing left over: nothing to fade');
    B.face = keep;
    class FakeFace { setActive() {} hostMood() {} destroy() {} }
    globalThis.NekoFace = FakeFace;
    globalThis.NekoAdapter = { profile: async () => ({ report: [] }), toFaceOpts: () => ({ ids: { eyeLOpen: ['E'], angleX: ['A'], mouthForm: ['M'] } }) };
    globalThis.AvatarPerformance = { getDefaultCoordinator: () => ({ acquire: () => ({ id: 'sb' }), release() {} }) };
    const model = {}, orig = function () { breaths++; };
    const m = globalThis.live2dManager = { currentModel: model, setEmotion: async () => 'host', _applyTemporaryPoseOverride() {}, _updateRuntimeBreath: orig };
    await bridge._attachNow(m, model, '');
    m._updateRuntimeBreath(0.016);
    assert.equal(breaths, 0, 'the face drives breathing while it holds the lock');
    globalThis.NekoFaceBridge.detach();
    assert.equal(m._updateRuntimeBreath, orig);
    globalThis.NekoFace = NekoFace;
    delete globalThis.NekoAdapter; delete globalThis.AvatarPerformance; delete globalThis.live2dManager;
});

test('bound expressions win; the host emotion lingers as a big expression after speaking', () => {
    const P = (id) => ({ i: 0, id, min: -1, max: 1, def: 0 });
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 50, state: 'idle', events: [], mood: {}, speechEnd: null, bigLast: -99, bigOn: null,
        bigExps: [{ name: 'auto_smile', emo: 'joy', deg: .7, ps: [P('a')] }],
        mapExps: { happy: [{ name: 'user_smile', emo: 'happy', deg: .8, ps: [P('b')], mapped: true }], wink: [{ name: 'user_wink', emo: 'wink', deg: .8, ps: [P('c')], mapped: true }] },
        prof: null, _push() {}, _nod() {}, setState(s) { this.state = s; } }, NekoFace.prototype);
    const d = {}; for (const k of ['joy', 'amuse', 'sad', 'surprise', 'anger', 'fear', 'worry', 'weary', 'doubt', 'affection', 'tease', 'excite', 'sulk', 'shy', 'curious', 'gentle', 'calm', 'hesitant', 'sleepy']) d[k] = 0;
    d.joy = .9;
    self._bigExprCue(d, 1, {});
    assert.equal(self.bigOn.X.name, 'user_smile', 'the user\'s binding for happy comes first');
    self.bigOn = null; self.bigLast = -99; self.state = 'speaking'; self.plan = null;
    self.hostMood('sad');
    self.state = 'speaking'; self.endSpeech();
    assert.equal(self.bigOn, null, 'no sad expression on this model: nothing to linger with');
    self.hostMood('happy'); self.state = 'speaking'; self.clock += 10; self.endSpeech();
    assert.equal(self.bigOn && self.bigOn.X.name, 'user_smile');
    assert.ok(self.bigOn.h >= 4, 'it stays a few seconds');
    self.bigOn = null; self.bigLast = -99; self.state = 'idle';
    self.hostMood('wink');
    assert.equal(self.bigOn && self.bigOn.X.name, 'user_wink', 'a label we do not know still shows the bound expression');
});

// ---- review round 4 (wehos / bots)

test('a turn whose text-only run is cut by another turn\'s speech is put back and resumed; its late audio still gets the whole text once', async () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, speak() { this.state = 'speaking'; }, endSpeech() { this.state = 'idle'; }, turnMood() {} };
    B.face = face; B.queues.clear(); B.replays.clear(); B.turnId = null; B.speaking = false; B.textOnly = null; B.buf = ''; B.waiting = []; B.sawSpeech = false; B.silentRuns = 1;
    bridge._onTurnStart({ detail: { turnId: 'A' } });
    bridge._onText({ detail: { turnId: 'A', text: '甲一。甲二。甲三。' } });
    bridge._onTurnEnd({ detail: { turnId: 'A' } });
    await new Promise(r => setTimeout(r, 1600));
    assert.ok(B.textOnly && B.speakTurn === 'A');
    bridge._onTurnStart({ detail: { turnId: 'B' } });
    bridge._onText({ detail: { turnId: 'B', text: '乙一。' } });
    bridge._onSpeechStart({ detail: { turnId: 'B' } });
    assert.deepEqual(B.tl.line.sentences.map(x => x.text), ['乙一。']);
    assert.deepEqual(B.waiting, ['A'], 'A goes back in line');
    assert.deepEqual(B.queues.get('A'), ['甲一。', '甲二。', '甲三。'], 'with the sentences it had not finished');
    bridge._onSpeechEnd({ detail: { turnId: 'B' } });
    assert.ok(B.textOnly && B.speakTurn === 'A', 'A resumes after B');
    bridge._onSpeechStart({ detail: { turnId: 'A' } });
    assert.deepEqual([B.tl.line.sentences[0].text, ...B.tl.pending], ['甲一。', '甲二。', '甲三。'], 'A\'s late audio gets its text once, no duplicates');
    bridge._onSpeechCancel(); B.face = null;
});

test('a turn that ends while another turn is speaking waits and plays after it', async () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, speak() { this.state = 'speaking'; }, endSpeech() { this.state = 'idle'; }, turnMood() {} };
    B.face = face; B.queues.clear(); B.replays.clear(); B.turnId = null; B.speaking = false; B.textOnly = null; B.buf = ''; B.waiting = []; B.sawSpeech = false; B.silentRuns = 1;
    bridge._onTurnStart({ detail: { turnId: 'P' } });
    bridge._onText({ detail: { turnId: 'P', text: '先说的。' } });
    bridge._onSpeechStart({ detail: { turnId: 'P' } });
    B.sawSpeech = false; B.silentRuns = 1;                    // keep the short fallback wait for this test
    bridge._onTurnStart({ detail: { turnId: 'Q' } });
    bridge._onText({ detail: { turnId: 'Q', text: '后到的。' } });
    bridge._onTurnEnd({ detail: { turnId: 'Q' } });
    await new Promise(r => setTimeout(r, 1600));
    assert.deepEqual(B.waiting, ['Q']);
    bridge._onSpeechEnd({ detail: { turnId: 'P' } });
    assert.ok(B.textOnly && B.speakTurn === 'Q');
    bridge._onSpeechCancel(); B.face = null;
});

test('the host emotion joins the sentence being spoken as soon as it is known; the next reply starts without it', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 5, state: 'speaking', events: [], mood: {}, lastDims: null, hostLabel: null,
        audio: {}, cues: [], _cue() {}, _push() {} }, NekoFace.prototype);
    self._symCues = () => {};
    self._startSentence({ text: '哈哈，好的。', start: 0, end: 1 });
    assert.ok(self.plan.dims.amuse > .5 && self.plan.dims.anger < .05);
    self.hostMood('angry');
    assert.ok(self.plan.dims.anger > .5 && self.plan.dims.amuse > .5, 'half way through the sentence');
    self._startSentence({ text: '我查一下。', start: 1, end: 2 });
    assert.ok(self.plan.dims.anger > .5);
    self.setState = () => {}; self.speak(null);
    assert.ok(self.hostLabel === null && self.lastDims === null);
});

test('names: nekomimi / catear / LEar / foxtail / LTail are ears and tails; 头晕 / 眼晕 / 目眩 are dizzy, 红晕 is not', () => {
    const phys = ['nekomimi', 'catear', 'LEar', 'REar', 'foxtail', 'LTail'];
    const prof = adapter.analyzeStatic({ params: [{ id: 'P1', name: '头晕' }, ...phys.map((g, i) => ({ id: 'X' + i, name: 'x' + i }))],
        physics: phys.map((g, i) => ({ name: g, in: ['ParamAngleX'], out: ['X' + i] })), expressions: [] });
    assert.deepEqual(prof.ears.map(e => e.id).sort(), ['X0', 'X1', 'X2', 'X3']);
    assert.deepEqual(prof.tails.flatMap(t => t.segs.map(x => x.id)).sort(), ['X4', 'X5']);
    assert.equal(prof.sym.swirl && prof.sym.swirl.id, 'P1');
    const src = { params: [{ id: 'ParamEyeLOpen', name: '', def: 1 }, { id: 'ParamBrowLY', name: '', def: 0 }], physics: [],
        expressions: ['头晕', '眼晕', '目眩', '红晕'].map((n, i) => ({ name: n, params: [['ParamEyeLOpen', .5 + i * .1, 'Multiply'], ['ParamBrowLY', .2 + i * .1, 'Add']] })) };
    const labels = adapter.classifyExps(src, adapter.analyzeStatic(src)).map(x => x.label && x.label.emo);
    assert.deepEqual(labels, ['dizzy', 'dizzy', 'dizzy', null]);
});

test('switching to pointer follow while looking away puts the eyeballs back to default first (multi-frame, with save / load)', () => {
    const ids = ['EX', 'EY', 'EL', 'ER', 'AX', 'AY', 'AZ', 'MF'], def = i => (i === 2 || i === 3 ? 1 : 0), vals = {}, saved = {};
    ids.forEach((id, i) => { vals[i] = saved[i] = def(i); });
    const core = { getParameterIndex: id => ids.indexOf(id), getParameterMinimumValue: i => (i >= 4 && i <= 6 ? -30 : i === 2 || i === 3 ? 0 : -1),
        getParameterMaximumValue: i => (i >= 4 && i <= 6 ? 30 : 1), getParameterDefaultValue: def,
        getParameterValueByIndex: i => vals[i], setParameterValueByIndex: (i, v) => { vals[i] = v; }, addParameterValueByIndex: (i, v) => { vals[i] += v; } };
    const H = {}, model = { internalModel: { coreModel: core, on: (e, f) => { H[e] = f; }, motionManager: { groups: {}, stopAllMotions() {} } }, autoFocus: false };
    let follow = false;
    const F = new NekoFace(model, { ids: { eyeBallX: ['EX'], eyeBallY: ['EY'], eyeLOpen: ['EL'], eyeROpen: ['ER'], angleX: ['AX'], angleY: ['AY'], angleZ: ['AZ'], mouthForm: ['MF'] }, pointerFollow: () => follow });
    const frame = () => { Object.assign(vals, saved); H.beforeMotionUpdate(); H.afterMotionUpdate(); Object.assign(saved, vals); };
    for (let i = 0; i < 20; i++) frame();
    for (let i = 0; i < 3; i++) { F.gaze.x = F.gaze.tx = -.3; frame(); }
    assert.ok(saved[0] < -.2, 'the face wrote the eyes to one side and the runtime saved it');
    follow = true;
    for (let i = 0; i < 60; i++) frame();
    Object.assign(vals, saved); H.beforeMotionUpdate();
    assert.ok(Math.abs(vals[0]) < 1e-6, `the saved base is back at default (${vals[0]})`);
    F.destroy();
});

test('TTS wait: long before any audio, learned from measured delays after, short once TTS is known silent', () => {
    const B = bridge._B, keep = { s: B.sawSpeech, r: B.silentRuns, l: B.ttsLags.slice() };
    B.sawSpeech = false; B.silentRuns = 0; assert.equal(bridge._ttsWait(), 20, 'first turn: TTS may be cold-starting');
    B.silentRuns = 1; assert.equal(bridge._ttsWait(), 1.5);
    B.sawSpeech = true; B.silentRuns = 1; B.ttsLags = [1, 3]; assert.equal(bridge._ttsWait(), 1.5, 'confirmed silence wins over the learned delay');
    B.silentRuns = 0; B.ttsLags = []; assert.equal(bridge._ttsWait(), 8, 'audio came before turn-end: no delay sample yet, wait long');
    B.ttsLags = [1, 3]; assert.equal(bridge._ttsWait(), 5.5, 'slowest recent delay x1.5 + 1');
    B.ttsLags = [0.2]; assert.equal(bridge._ttsWait(), 2);
    B.ttsLags = [17]; assert.equal(bridge._ttsWait(), 8);
    B.sawSpeech = keep.s; B.silentRuns = keep.r; B.ttsLags = keep.l;
});

test('a turn with no audio only counts as "TTS is off" after 25 s of silence; any audio clears it', async () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, speak() { this.state = 'speaking'; }, endSpeech() { this.state = 'idle'; }, turnMood() {} };
    B.face = face; B.queues.clear(); B.replays.clear(); B.turnId = null; B.speaking = false; B.textOnly = null; B.buf = ''; B.waiting = []; B.sawSpeech = false; B.silentRuns = 0;
    const realST = globalThis.setTimeout, timers = [];
    globalThis.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return 0; };
    try {
        bridge._onTurnStart({ detail: { turnId: 'S' } });
        bridge._onText({ detail: { turnId: 'S', text: '（只有旁白）' } });
        bridge._onTurnEnd({ detail: { turnId: 'S' } });
        const t25 = timers.find(x => x.ms === 25000);
        assert.ok(t25, 'a 25 s silence check is armed');
        t25.fn();
        assert.equal(B.silentRuns, 0, 'a stage-direction-only reply is never read aloud: not evidence');
        bridge._onTurnStart({ detail: { turnId: 'S2' } });
        bridge._onText({ detail: { turnId: 'S2', text: '应该读出来的。' } });
        bridge._onTurnEnd({ detail: { turnId: 'S2' } });
        timers.filter(x => x.ms === 25000).pop().fn();
        assert.equal(B.silentRuns, 1, 'a reply that should have been spoken got no audio for 25 s');
        B.silentRuns = 0;
        bridge._onTurnStart({ detail: { turnId: 'S3' } });
        bridge._onText({ detail: { turnId: 'S3', text: '被取消的。' } });
        bridge._onTurnEnd({ detail: { turnId: 'S3' } });
        bridge._onSpeechCancel();
        timers.filter(x => x.ms === 25000).pop().fn();
        assert.equal(B.silentRuns, 0, 'a cancelled turn is not evidence either');
        B.face = face;
        bridge._onTurnStart({ detail: { turnId: 'T' } });
        bridge._onText({ detail: { turnId: 'T', text: '有声的。' } });
        bridge._onTurnEnd({ detail: { turnId: 'T' } });
        bridge._onSpeechStart({ detail: { turnId: 'T' } });
        assert.equal(B.silentRuns, 0, 'audio came: TTS is on after all');
        timers.filter(x => x.ms === 25000).pop().fn();
        assert.equal(B.silentRuns, 0, 'a turn that did get audio is not counted');
    } finally { globalThis.setTimeout = realST; }
    bridge._onSpeechCancel(); B.face = null;
});

test('a plain click is answered by the face itself; a configured touch reaction still goes to the host', async () => {
    const B = bridge._B;
    class FakeFace { constructor() { this.pokes = 0; } setActive() {} hostMood() {} poke() { this.pokes++; } destroy() {} }
    globalThis.NekoFace = FakeFace;
    globalThis.NekoAdapter = { profile: async () => ({ report: [] }), toFaceOpts: () => ({ ids: { eyeLOpen: ['E'], angleX: ['A'], mouthForm: ['M'] } }) };
    let released = 0;
    globalThis.AvatarPerformance = { getDefaultCoordinator: () => ({ acquire: () => ({ id: 'sp' }), release() { released++; } }) };
    const calls = [], model = {};
    const randomEmotion = async () => calls.push('random'), touchAnim = async () => calls.push('touch:' + (B.session ? 'locked' : 'free'));
    const m = globalThis.live2dManager = { currentModel: model, setEmotion: async () => 'host', _applyTemporaryPoseOverride() {}, triggerRandomEmotion: randomEmotion, _playTouchSetAnimation: touchAnim };
    await bridge._attachNow(m, model, '');
    await m.triggerRandomEmotion();
    assert.deepEqual(calls, [], 'no configured reaction: the host\'s random old expression is not played');
    assert.equal(B.face.pokes, 1);
    assert.ok(B.session, 'the face keeps the lock');
    await m._playTouchSetAnimation('head');
    assert.deepEqual(calls, ['touch:free'], 'a configured reaction plays, after the face has let go');
    assert.equal(released, 1);
    globalThis.NekoFaceBridge.detach();
    assert.equal(m.triggerRandomEmotion, randomEmotion);
    assert.equal(m._playTouchSetAnimation, touchAnim);
    B.yieldUntil = 0;
    globalThis.NekoFace = NekoFace;
    delete globalThis.NekoAdapter; delete globalThis.AvatarPerformance; delete globalThis.live2dManager;
});

test('poke: a startle and a look at you, then a smile / shy / curious beat; the third poke in a short while is a pout', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, enabled: true, clock: 10, events: [], pulses: [], P: { earL: {} }, gaze: {}, blink: {}, stats: { blinks: 0 }, lastDims: null }, NekoFace.prototype);
    self.poke();
    const kinds = self.pulses.map(p => p.kind);
    assert.ok(kinds.includes('startle'));
    assert.ok(kinds.some(k => /^poke(Smile|Shy|Curious)$/.test(k)));
    assert.ok(self.gaze.glanceUntil > 10, 'she looks at you');
    const realNow = performance.now; let ms = performance.now(); performance.now = () => ms;
    try {
        ms += 2000; self.clock = 12; self.poke(); ms += 2000; self.clock = 14; self.pulses = []; self.poke();
        assert.ok(self.pulses.some(p => p.kind === 'pokePout'));
        ms += 30000; self.pulses = []; self.poke();   // real time passed (clock does not move while the page is hidden)
        assert.ok(!self.pulses.some(p => p.kind === 'pokePout'), 'after a quiet while she is not annoyed any more');
    } finally { performance.now = realNow; }
});

test('poke uses the model\'s own symbols the way its author did, never a wave', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, enabled: true, clock: 10, events: [], pulses: [], symPop: [], gaze: {}, blink: {}, stats: { blinks: 0 }, lastDims: null,
        P: { s_squeeze: {}, s_pout: {}, s_waveR: {}, s_coverMouth: {} },
        prof: { author: { groups: { happy: [['squeeze', 'waveR'], ['coverMouth', 'squeeze']], angry: [['pout']] } } } }, NekoFace.prototype);
    const seen = new Set();
    self._pop = k => seen.add(k);
    for (let i = 0; i < 60; i++) { self.pokes = []; self.clock += 20; self.poke(); }
    assert.ok(!seen.has('waveR'), 'no waving when poked');
    assert.ok(seen.has('squeeze') || seen.has('coverMouth'));
    const nowS = performance.now() / 1000; self.pokes = [nowS - 2, nowS - 1]; self.poke();
    assert.ok(seen.has('pout'), 'the third poke pouts with the model\'s own pout');
});

test('symbol-only expressions: content beats a guessed name; unknown ones take the emotion the author used them in', () => {
    const prof = { sym: { squeeze: { id: 'P66' }, teeth: { id: 'P71' } }, gestures: {}, props: {}, ids: {},
        author: { groups: { happy: [['teeth'], ['squeeze', 'teeth'], []], angry: [['pout']] } } };
    const out = adapter.classifyExps({ expressions: [{ name: 'by', params: [['P66', 1, 'Add']] }, { name: 'z1', params: [['P71', 1, 'Add']] }] }, prof);
    assert.equal(out[0].label.emo, 'amuse');
    assert.equal(out[1].label.emo, 'joy');
    assert.equal(out[1].label.src, '作者动作');
});

test('linger: with nothing bound, the author\'s own combo for that emotion stays a while after speaking (no waves)', () => {
    const popped = [];
    const self = Object.setPrototypeOf({ getTime: () => 0, enabled: true, clock: 50, bigLast: 0, bigOn: null, events: [], mapExps: {}, bigExps: [],
        P: { s_pout: {}, s_speechless: {}, s_waveR: {} }, prof: { author: { groups: { angry: [['pout', 'speechless'], ['waveR']] } } } }, NekoFace.prototype);
    self._popCombo = c => popped.push(c.join('+'));
    self._linger('angry');
    assert.deepEqual(popped, ['pout+speechless']);
    assert.equal(self.events.at(-1).type, 'linger');
    popped.length = 0; self.bigLast = 0; self._linger('neutral');
    assert.deepEqual(popped, []);
});

test('a symbol\'s own animation parameter does not make its expression unknown', () => {
    const prof = { sym: { ellipsis: { id: 'P70' } }, gestures: {}, props: {}, ids: {}, anims: [{ id: 'P84', for: 'ellipsis' }] };
    const [X] = adapter.classifyExps({ expressions: [{ name: 'slh', params: [['P70', 1, 'Add'], ['P84', 9.4, 'Add']] }] }, prof);
    assert.equal(X.covered, true);
});

test('stage directions that run over several sentences still set the mood; quoted speech is not a stage direction', () => {
    const B = bridge._B;
    const cut = text => { B.queues.clear(); B.brStack = []; B.buf = ''; B.turnId = null; bridge._onTurnStart({ detail: { turnId: 'SD' } }); bridge._onText({ detail: { turnId: 'SD', text } }); return B.queues.get('SD'); };
    const d = t => NekoFace.analyze({ text: t }).dims;
    const L = cut('（低头。叹气。）你好。');
    assert.ok(d(L[0]).sad > 0, '低头'); assert.ok(d(L[1]).weary > 0, '叹气');
    const Q = cut('「低头。叹气。」你好。');
    assert.equal(d(Q[0]).sad, 0); assert.equal(d(Q[1]).weary, 0);
    assert.equal(bridge._spokenLen(Q[0]) + bridge._spokenLen(Q[1]), 0, 'quotes are not read aloud either, same as the backend');
    B.queues.clear(); B.turnId = null;
});

test('neutral is what the user saved in the parameter editor, read every time; without one it is the model default', () => {
    const vals = [0, 0, 0], P = { brow: { i: 0, min: -1, max: 1, def: 0 }, smile: { i: 1, min: 0, max: 1, def: 0 }, other: { i: 2, min: -1, max: 1, def: .2 } };
    const saved = { 0: .5, 1: .3 };
    const f = Object.setPrototypeOf({ P, opts: { neutral: i => saved[i] }, core: { setParameterValueByIndex(i, v) { vals[i] = v; } } }, NekoFace.prototype);
    f._setN('brow', 0); f._set01('smile', 0); f._setN('other', 0);
    assert.deepEqual(vals, [.5, .3, .2]);
    f._setN('brow', 1); f._set01('smile', 1); assert.deepEqual(vals.slice(0, 2), [1, 1], 'the full range is still reachable');
    f._setN('brow', -1); assert.equal(vals[0], -1);
    saved[0] = -.25; f._setN('brow', 0); assert.equal(vals[0], -.25, 'edited while running');
});

test('an expression that closes the eyes by overwriting them with 0 is a real expression', () => {
    const src = { params: [{ id: 'ParamEyeLOpen', name: '左眼 开闭', def: 1 }, { id: 'ParamEyeROpen', name: '右眼 开闭', def: 1 }, { id: 'ParamCheek', name: '腮红', def: 0 }], physics: [],
        expressions: [{ name: 'exp_9', params: [['ParamEyeLOpen', 0, 'Overwrite'], ['ParamEyeROpen', 0, 'Overwrite']] }, { name: 'exp_10', params: [['ParamCheek', 0, 'Overwrite']] }] };
    const exps = adapter.classifyExps(src, adapter.analyzeStatic(src));
    assert.deepEqual(exps.map(x => x.name), ['exp_9'], 'overwriting with the default changes nothing');
});

test('English names count as whole words: a sweater is not sweat, crystal is not crying, and clothes are never driven', () => {
    const names = ['Sweater', 'Crystal', 'Sleepwear', 'Mistletoe', 'Danger Sign', 'Flower Crown', 'Sparkling Dress', 'Star Eyeliner', 'Star Eyelash', 'STAREYELASH', 'Flower耳饰', 'Flowerイヤリング', 'Puff Sleeve', 'Dynamic Hair', 'Huge Bow'];
    const prof = adapter.analyzeStatic({ params: names.map((name, i) => ({ id: 'P' + i, name })), physics: [], expressions: [] });
    assert.deepEqual([Object.keys(prof.sym), Object.keys(prof.gestures), Object.keys(prof.props)], [[], [], []]);
    for (const n of ['Sweater', 'Sleepwear', 'Flower Crown']) assert.ok(prof.blocked.includes(n), n);
    const want = { Sweat: 'sweat', SweatDrop: 'sweat', Cry: 'tear', Tears: 'tear', TearL: 'tear', Sleeping: 'sleep', Fog: 'fog', Anger: 'anger', Teary: 'tearful', CheekPuff: 'pout', Flower: 'flower', Sparkle: 'star', Sparkle_L: 'star', StarEyeL: 'star', Star_Eye: 'star', stareyes: 'star', 'Star  Eye': 'star', Star__Eye: 'star', STAREYEL: 'star', stareyel: 'star', stareyeright: 'star', 'StarEye开关': 'star', FLOWERL: 'flower', flowerright: 'flower', Flower_1_L: 'flower', 'Flower 12': 'flower', Flower_L: 'flower', FlowerR: 'flower', 汗: 'sweat', 泪: 'tear' };
    for (const [name, role] of Object.entries(want)) assert.deepEqual(Object.keys(adapter.analyzeStatic({ params: [{ id: 'X', name }], physics: [], expressions: [] }).sym), [role], name);
});

test('expression names: English counts as whole words, the usual ways of writing them and the pinyin short forms still work', () => {
    const emo = name => { const [X] = adapter.classifyExps({ params: [], expressions: [{ name, params: [['Px', 1, 'Add']] }] }, { sym: {}, gestures: {}, props: {}, ids: {} }); return X.label && X.label.emo; };
    for (const n of ['Crystal', 'Teardrop Earring', 'Danger', 'Danger Sign', 'Clover', 'Star Eyeliner', 'Star Eyelash', 'STAREYELASH', 'Star Earring', 'Heart Necklace', 'Sweater', 'Flower Crown', 'Sparkling Dress', 'Moths', 'Handbag', 'XXL', 'Gloves', 'Started', 'Mistletoe', 'Huge Bow'])
        assert.equal(emo(n), null, n);
    const want = { sad: ['cry', 'Crying', 'sad_face', 'SadFace', 'sadface', 'tears', 'sad2', '难过', '哭哭'], anger: ['Angry', 'ANGRY', 'angry_01', 'angryface', '生气'], affection: ['heart', 'HeartEyes', 'hearteyes', 'heart_eye', 'exp_love', 'Love2', '爱心'],
        excite: ['star', 'Star1', 'StarEyes', 'star_eyes', 'STAREYEL', 'exp_star', 'Sparkle', 'xxy', '星星眼'], joy: ['smile', 'Smile_01', 'smiling', 'happyface', 'eyeSmile', 'bigsmile', '笑'], shy: ['blush', 'Shy'], surprise: ['surprised', 'Shock', 'shocking'],
        fear: ['scared'], sleepy: ['sleepy', 'bzy'], worry: ['sweat', 'panic'], tease: ['tongue', '舌头'], weary: ['speechless', 'wy', 'by'], dizzy: ['dizzy', 'yyy'], amuse: ['xx', '><'], gesture: ['sbx', 'swz', 'syhs', 'szhs', 'neutral_syhs', 'hand', 'bx'] };
    for (const [e, names] of Object.entries(want)) for (const n of names) assert.equal(emo(n), e, n);
});

test('swapping one motion file for another in the same group rebuilds the profile', () => {
    const model = File => ({ internalModel: { settings: { json: { FileReferences: { Motions: { happy: [{ File }] } } } } } });
    assert.notEqual(adapter.fingerprint(model('a.motion3.json')), adapter.fingerprint(model('b.motion3.json')));
    assert.equal(adapter.fingerprint(model('a.motion3.json')), adapter.fingerprint(model('a.motion3.json')));
});

test('a display name that is not text does not switch the layer off', async () => {
    const realFetch = globalThis.fetch;
    globalThis.fetch = async u => ({ ok: true, json: async () => (u.endsWith('cdi3.json') ? { Parameters: [{ Id: 'ParamAngleX', Name: 123 }, { Id: 'Tear1', Name: 'Tears' }] } : { Meta: { PhysicsDictionary: [{ Id: 'P1', Name: 7 }] }, PhysicsSettings: [{ Id: 'P1', Input: [], Output: [{ Destination: { Id: 'Tear1' } }] }] }) });
    const ids = ['ParamAngleX', 'Tear1'], core = { getParameterCount: () => 2, getParameterDefaultValue: () => 0, getParameterValueByIndex: () => 0, _model: { parameters: { count: 2, ids } } };
    try {
        const prof = await adapter.profile(null, { internalModel: { coreModel: core, settings: { json: { FileReferences: { DisplayInfo: 'a.cdi3.json', Physics: 'a.physics3.json' } } } } }, 'm/x.model3.json', { fresh: true });
        assert.deepEqual([prof.ids.angleX, Object.keys(prof.sym)], [['ParamAngleX'], ['tear']]);
    } finally { globalThis.fetch = realFetch; }
});

test('a nameless parameter takes its role from the one expression that switches only it on', () => {
    for (const [name, role] of [['neutral_STAREYEL', 'star'], ['neutral_FLOWERL', 'flower']]) {
        const prof = adapter.analyzeStatic({ params: [{ id: 'P1', name: '' }], physics: [], expressions: [{ name, params: [['P1', 1, 'Add']] }] });
        assert.deepEqual(Object.keys(prof.sym), [role], name);
    }
    assert.deepEqual(Object.keys(adapter.analyzeStatic({ params: [{ id: 'P1', name: 'Flower' + '1'.repeat(74) + '耳饰' }], physics: [], expressions: [] }).sym), []);
});

test('a hostile parameter name does not stall the page', () => {
    const t = process.hrtime.bigint();
    adapter.analyzeStatic({ params: [{ id: 'X', name: 'Flower' + '1'.repeat(5000) + 'X' }, { id: 'Y', name: 'Star' + '_'.repeat(5000) }, { id: 'Z', name: 'Flower' + '_'.repeat(5000) + 'X' }], physics: [], expressions: [] });
    assert.ok(Number(process.hrtime.bigint() - t) / 1e6 < 500);
});

test('labels that arrive after switching away and back reach the avatar on screen', async () => {
    const B = bridge._B, prof = { exps: [], report: [] }, done = []; let refreshed = 0;
    globalThis.NekoFace = class { constructor(m, o) { this.prof = o.profile; } setActive() {} destroy() {} refreshExps() { refreshed++; } };
    globalThis.NekoAdapter = { profile: async (app, model, url, o) => { done.push(o.onLabelled); return model.other ? { exps: [], report: [] } : prof; },
        toFaceOpts: p => ({ profile: p, ids: { eyeLOpen: ['E'], angleX: ['A'], mouthForm: ['M'] } }) };
    const a = { internalModel: {} }, b = { internalModel: {}, other: true }, m = globalThis.live2dManager = { currentModel: a };
    const log = console.log; console.log = () => {};
    try {
        await bridge._attachNow(m, a, 'a'); m.currentModel = b; await bridge._attachNow(m, b, 'b');
        done[0](prof); assert.equal(refreshed, 0, 'another model is on screen');
        m.currentModel = a; await bridge._attachNow(m, a, 'a');
        done[0](prof); assert.equal(refreshed, 1); assert.ok(B.face.prof === prof);
    } finally { console.log = log; globalThis.NekoFaceBridge.detach(); globalThis.NekoFace = NekoFace; delete globalThis.NekoAdapter; delete globalThis.live2dManager; }
});

test('an expression the user bound to "calm" is shown; without one, calm only clears the last emotion', () => {
    const X = { name: 'soft', emo: 'neutral', deg: .8, mapped: true, ps: [{ i: 0, v: 1, b: 'Add', min: 0, max: 1 }] };
    const face = mapExps => Object.setPrototypeOf({ clock: 100, bigLast: 0, bigOn: null, events: [], getTime: () => 0, state: 'idle', hostLabel: 'happy', mapExps, bigExps: [] }, NekoFace.prototype);
    const a = face({ neutral: [X] }); a.hostMood('neutral'); assert.equal(a.bigOn.X.name, 'soft'); assert.equal(a.hostLabel, 'neutral');
    const b = face({}); b.hostMood('neutral'); assert.equal(b.bigOn, null); assert.equal(b.hostLabel, null);
    // names nobody sorted all end up under "calm" until the user saves the mapping page: that is not a choice
    const refs = { FileReferences: { Expressions: [{ Name: 'x1', File: 'x1.exp3.json' }] } }, m = { emotionMapping: { expressions: { neutral: ['x1.exp3.json'] } } };
    assert.deepEqual(bridge._mappedExpressions(m, { internalModel: { settings: { json: refs } } }), {});
    assert.deepEqual(bridge._mappedExpressions(m, { internalModel: { settings: { json: { ...refs, EmotionMapping: m.emotionMapping } } } }), { neutral: ['x1'] });
});

test('with TTS switched off or the voice muted the face does not wait for a voice; in a call it still does', () => {
    const B = bridge._B, keep = [B.sawSpeech, B.silentRuns]; B.sawSpeech = false; B.silentRuns = 0;
    let off = true; globalThis.NekoSettingsStore = { get: k => k === 'disableTts' && off };
    try { assert.equal(bridge._ttsWait(), 1.5); off = false; assert.equal(bridge._ttsWait(), 20);
        let silent = true; globalThis.appVolume = { voice: { isSilent: () => silent } }; globalThis.appState = { isRecording: false };
        assert.equal(bridge._ttsWait(), 1.5, 'muted: the host tells the backend to stop synthesising');
        globalThis.appState.isRecording = true; assert.equal(bridge._ttsWait(), 20, 'the model speaks by itself in a call'); off = true; assert.equal(bridge._ttsWait(), 20, 'also with TTS switched off'); off = false;
        globalThis.appState.isRecording = false; silent = false; assert.equal(bridge._ttsWait(), 20); }
    finally { delete globalThis.NekoSettingsStore; delete globalThis.appVolume; delete globalThis.appState; [B.sawSpeech, B.silentRuns] = keep; }
});

test('the profile is handed over before the vision model answers; its labels are added afterwards', async () => {
    const store = {}; globalThis.localStorage = { getItem: k => store[k] ?? null, setItem(k, v) { store[k] = v; } };
    const realFetch = globalThis.fetch, prof = { exps: [{ name: 'e1', kind: 'face', label: null, params: [['A', 1, 'Add']] }], report: [], ids: {} };
    const core = { getParameterCount: () => 1, getParameterValueByIndex: () => 0, setParameterValueByIndex() {}, getParameterDefaultValue: () => 0, update() {}, _model: { parameters: { count: 1, ids: ['A'] } } };
    const P2 = () => ({ x: 1, y: 1, set() {} }), json = { FileReferences: {} };
    const model = { x: 0, y: 0, scale: P2(), anchor: P2(), mask: null, internalModel: { width: 10, height: 10, coreModel: core, settings: { json } } };
    store['nekoAdapter:m'] = JSON.stringify({ v: 12, fp: adapter.fingerprint(model), prof, pendingVision: true, visionAt: 0 });
    const canvas = () => ({ getContext: () => ({ fillRect() {}, drawImage() {} }), toDataURL: () => 'data:image/jpeg;base64,AA' });
    globalThis.PIXI = { RenderTexture: { create: () => ({ destroy() {} }) } }; globalThis.document = { createElement: canvas };
    const app = { renderer: { render() {}, extract: { pixels: () => new Uint8Array(4), canvas } } };
    let answer; globalThis.fetch = () => new Promise(r => { answer = () => r({ ok: true, json: async () => ({ ok: true, text: '{"E1":{"emotion":"shy","intensity":0.8}}' }) }); });
    try {
        await adapter.profile(app, model, 'm', { onLabelled() {}, usable: () => false }); assert.equal(answer, undefined, 'a model the face will not take over is not photographed');
        let labelled = null;
        const got = await adapter.profile(app, model, 'm', { onLabelled: p => { labelled = p; } });
        assert.equal(labelled, null); assert.equal(got.exps[0].label, null);
        assert.equal(JSON.parse(store['nekoAdapter:m']).pendingVision, true, 'closing the app now means asking again later');
        assert.ok(await adapter.profile(app, model, 'm', { onLabelled() {} }) === got, 'switching away and back while it is still answering keeps the same profile');
        answer(); await new Promise(r => setTimeout(r, 5));
        assert.ok(labelled === got); assert.equal(got.exps[0].label.emo, 'shy');
        assert.equal(JSON.parse(store['nekoAdapter:m']).pendingVision, false);
        const f = Object.setPrototypeOf({ prof: got, opts: {}, core: { getParameterIndex: () => 0, getParameterMinimumValue: () => 0, getParameterMaximumValue: () => 1, getParameterDefaultValue: () => 0 }, bigOn: 'kept' }, NekoFace.prototype);
        f.refreshExps(); assert.deepEqual([f.bigExps.map(x => x.emo), f.bigOn], [['shy'], 'kept']);
    } finally { globalThis.fetch = realFetch; delete globalThis.localStorage; delete globalThis.PIXI; delete globalThis.document; }
});

test('a model with very many unknown expressions asks about 24 of them in all, retries included', async () => {
    const realFetch = globalThis.fetch, core = { getParameterCount: () => 1, getParameterValueByIndex: () => 0, setParameterValueByIndex() {}, getParameterDefaultValue: () => 0, update() {}, _model: { parameters: { count: 1, ids: ['A'] } } };
    const P2 = () => ({ x: 1, y: 1, set() {} }), model = { x: 0, y: 0, scale: P2(), anchor: P2(), mask: null, internalModel: { width: 10, height: 10, coreModel: core } };
    let shots = 0; const canvas = () => ({ getContext: () => ({ fillRect() {}, drawImage() {} }), toDataURL: () => { shots++; return 'data:image/jpeg;base64,AA'; } });
    globalThis.PIXI = { RenderTexture: { create: () => ({ destroy() {} }) } }; globalThis.document = { createElement: canvas };
    const app = { renderer: { render() {}, extract: { pixels: () => new Uint8Array(4), canvas } } };
    let calls = 0, failAt = 3; const one = { emotion: 'shy', intensity: .8 };
    globalThis.fetch = async () => (++calls === failAt ? { ok: false, status: 504 } : { ok: true, json: async () => ({ ok: true, text: JSON.stringify({ E1: one, E2: one, E3: one }) }) });
    const prof = { exps: Array.from({ length: 40 }, (_, i) => ({ name: 'e' + i, kind: 'face', label: null, params: [['A', 1, 'Add']] })), report: [], ids: {} };
    try {
        assert.equal(await adapter.labelExpsByVision(app, model, prof), false, 'the third question times out');
        assert.deepEqual([calls, shots], [3, 25], '24 expressions and the reference face');
        const kept = JSON.parse(JSON.stringify(prof));      // the way the cached profile comes back
        assert.equal(await adapter.labelExpsByVision(app, model, kept), 6);
        assert.deepEqual([calls, kept.exps.filter(x => x.label).length, kept.exps.findIndex(x => !x.label)], [9, 24, 24]);
        assert.equal(await adapter.labelExpsByVision(app, model, kept), 0); assert.equal(calls, 9, 'nothing more is asked');
        // an intensity of 0 is an answer ("nothing to see"); only a missing or unreadable one gets the default
        globalThis.fetch = async () => ({ ok: true, json: async () => ({ ok: true, text: '{"E1":{"emotion":"joy","intensity":0},"E2":{"emotion":"joy"},"E3":{"emotion":"joy","intensity":"high"}}' }) });
        const few = { exps: ['a', 'b', 'c'].map(name => ({ name, kind: 'face', label: null, params: [['A', 1, 'Add']] })), report: [], ids: {} };
        await adapter.labelExpsByVision(app, model, few);
        assert.deepEqual(few.exps.map(x => [x.kind, x.label.deg]), [['costume', 0], ['face', .7], ['face', .7]]);
        globalThis.fetch = async () => ({ ok: true, json: async () => ({ ok: true, text: '{"E1":{"emotion":"joy","intensity":" "},"E2":{"emotion":"joy","intensity":false},"E3":{"emotion":"joy","intensity":"0.4"}}' }) });
        for (const x of few.exps) { x.label = null; x.kind = 'face'; }
        await adapter.labelExpsByVision(app, model, few);
        assert.deepEqual(few.exps.map(x => [x.kind, x.label.deg]), [['face', .7], ['face', .7], ['face', .4]]);
    } finally { globalThis.fetch = realFetch; delete globalThis.PIXI; delete globalThis.document; }
});

test('the pictures are sent with the shared token; one that has expired is renewed once', async () => {
    const realFetch = globalThis.fetch, core = { getParameterCount: () => 1, getParameterValueByIndex: () => 0, setParameterValueByIndex() {}, getParameterDefaultValue: () => 0, update() {}, _model: { parameters: { count: 1, ids: ['A'] } } };
    const P2 = () => ({ x: 1, y: 1, set() {} }), model = { x: 0, y: 0, scale: P2(), anchor: P2(), mask: null, internalModel: { width: 10, height: 10, coreModel: core } };
    const canvas = () => ({ getContext: () => ({ fillRect() {}, drawImage() {} }), toDataURL: () => 'data:image/jpeg;base64,AA' });
    globalThis.PIXI = { RenderTexture: { create: () => ({ destroy() {} }) } }; globalThis.document = { createElement: canvas };
    const app = { renderer: { render() {}, extract: { pixels: () => new Uint8Array(4), canvas } } };
    let token = 'old', good = 'new'; const sent = [];
    globalThis.nekoLocalMutationSecurity = { getMutationHeaders: async () => ({ 'X-CSRF-Token': token }), refreshToken: async () => { token = 'new'; } };
    globalThis.fetch = async (_url, { headers }) => { sent.push(headers['X-CSRF-Token']); const ok = headers['X-CSRF-Token'] === good; return { ok, status: ok ? 200 : 403, json: async () => ({ ok: true, text: '{"E1":{"emotion":"shy"}}' }) }; };
    const prof = () => ({ exps: [{ name: 'e', kind: 'face', label: null, params: [['A', 1, 'Add']] }], report: [], ids: {} });
    try {
        const p = prof(); assert.equal(await adapter.labelExpsByVision(app, model, p), 1);
        assert.deepEqual([sent, p.exps[0].label.emo], [['old', 'new'], 'shy']);
        sent.length = 0; good = 'other'; assert.equal(await adapter.labelExpsByVision(app, model, prof()), false); assert.equal(sent.length, 2, 'not again and again');
    } finally { globalThis.fetch = realFetch; delete globalThis.PIXI; delete globalThis.document; delete globalThis.nekoLocalMutationSecurity; }
});

test('a chat model that cannot read images is mentioned once per character; a timeout is not', async () => {
    const store = {}; globalThis.localStorage = { getItem: k => store[k] ?? null, setItem(k, v) { store[k] = v; } };
    const realFetch = globalThis.fetch, realNow = Date.now; let clock = 1e12; Date.now = () => clock;
    const core = { getParameterCount: () => 1, getParameterValueByIndex: () => 0, setParameterValueByIndex() {}, getParameterDefaultValue: () => 0, update() {}, _model: { parameters: { count: 1, ids: ['A'] } } };
    const P2 = () => ({ x: 1, y: 1, set() {} });
    const model = { x: 0, y: 0, scale: P2(), anchor: P2(), mask: null, internalModel: { width: 10, height: 10, coreModel: core, settings: { json: { FileReferences: {} } } } };
    const prof = { exps: [{ name: 'e1', kind: 'face', label: null, params: [['A', 1, 'Add']] }], report: [], ids: {} };
    store['nekoAdapter:m'] = JSON.stringify({ v: 12, fp: adapter.fingerprint(model), prof, pendingVision: true, visionAt: 0 });
    const canvas = () => ({ getContext: () => ({ fillRect() {}, drawImage() {} }), toDataURL: () => 'data:image/jpeg;base64,AA' });
    globalThis.PIXI = { RenderTexture: { create: () => ({ destroy() {} }) } }; globalThis.document = { createElement: canvas };
    const app = { renderer: { render() {}, extract: { pixels: () => new Uint8Array(4), canvas } } };
    let reason, told = 0, onScreen = true;
    globalThis.fetch = async () => ({ ok: true, json: async () => ({ ok: false, reason }) });
    const load = async r => { reason = r; clock += 7 * 3600 * 1000; await adapter.profile(app, model, 'm', { onNoImages: () => { if (onScreen) told++; return onScreen; } }); return told; };
    try {
        assert.equal(await load('TimeoutError'), 0);
        onScreen = false; assert.equal(await load('image_unsupported'), 0, 'the character is not on screen when the answer comes');
        onScreen = true; assert.equal(await load('TimeoutError'), 0, 'a retry that times out says nothing, and does not forget');
        clock -= 7 * 3600 * 1000 - 1; assert.equal(await load('image_unsupported'), 1, 'said when it is back, without asking the model again');
        assert.equal(await load('image_unsupported'), 1, 'asked again hours later, but not mentioned again');
        const said = []; globalThis.t = k => (k === 'errors.EXPRESSION_MATCH_IMAGE_UNSUPPORTED' ? 'cannot read images' : k); globalThis.showStatusToast = s => said.push(s);
        bridge._tellNoImages(); assert.deepEqual(said, ['cannot read images']);
        globalThis.t = k => k; bridge._tellNoImages(); assert.equal(said.length, 1, 'no raw key on screen');
    } finally { Date.now = realNow; globalThis.fetch = realFetch; for (const k of ['localStorage', 'PIXI', 'document', 't', 'showStatusToast']) delete globalThis[k]; }
});

test('an expression the user bound shows exactly the values in its file, while speaking and while it lingers; the layer\'s own pick stays softer', () => {
    for (const mapped of [true, false]) for (const how of ['speaking', 'lingering']) {
        let v = 0;
        const X = { name: 'hat', emo: 'happy', deg: .7, mapped, ps: [{ i: 0, v: 1, b: 'Add', min: 0, max: 1 }] };
        const f = Object.setPrototypeOf({ clock: 100, bigLast: 0, bigOn: null, events: [], getTime: () => 0, mapExps: mapped ? { happy: [X] } : {}, bigExps: mapped ? [] : [{ ...X, emo: 'joy' }],
            core: { getParameterValueByIndex: () => 0, setParameterValueByIndex(i, x) { v = x; } } }, NekoFace.prototype);
        if (how === 'speaking') f._startBig(X, 0, .7); else f._linger('happy');
        assert.ok(f.bigOn, how);
        f.clock = f.bigOn.at + f.bigOn.a + f.bigOn.h / 2; f._writeBig();
        if (mapped) assert.equal(v, 1, how); else assert.ok(v > .4 && v < .9, `${how}: ${v}`);
    }
});

test('an expression the user bound to an emotion is used even if it flips a costume switch', () => {
    const src = { params: [{ id: 'ParamMouthForm', name: '嘴 变形' }, { id: 'PCloth', name: '衣服切换' }], physics: [],
        expressions: [{ name: 'hat', params: [['PCloth', 1, 'Add']] }] };
    const prof = adapter.analyzeStatic(src); prof.exps = adapter.classifyExps(src, prof);
    assert.equal(prof.exps[0].blocked, true);
    const ids = ['ParamMouthForm', 'PCloth'];
    const core = { getParameterIndex: id => ids.indexOf(id), getParameterMinimumValue: () => 0, getParameterMaximumValue: () => 1, getParameterDefaultValue: () => 0 };
    const f = Object.setPrototypeOf({ core, opts: { profile: prof, mapExps: { happy: ['hat'] } } }, NekoFace.prototype);
    f._resolveParams();
    assert.deepEqual(f.mapExps.happy.map(x => x.name), ['hat']);
    assert.equal(f.bigExps.length, 0, 'but never picked on its own');
});

test('one broken expression file is skipped; a server hiccup keeps the profile out of the cache and the vision model unasked', async () => {
    const model = { internalModel: { settings: { json: { FileReferences: { Expressions: [{ Name: 'ok', File: 'ok.exp3.json' }, { Name: 'bad', File: 'bad.exp3.json' }] } } },
        coreModel: { getParameterCount: () => 0, _model: { parameters: { count: 0, ids: [] } } } } };
    const realFetch = globalThis.fetch;
    const files = { 'ok.exp3.json': { ok: true, json: async () => ({ Parameters: [{ Id: 'A', Value: 1 }] }) }, 'bad.exp3.json': { ok: true, json: async () => { throw new SyntaxError('x'); } } };
    globalThis.fetch = async u => files[u.split('/').pop()];
    try {
        let src = await adapter.loadSource(model, 'm/x.model3.json');
        assert.deepEqual(src.expressions.map(e => e.name), ['ok']); assert.equal(src.partial, false);
        for (const Parameters of [{}, [null], 5]) {
            files['bad.exp3.json'] = { ok: true, json: async () => ({ Parameters }) };
            assert.deepEqual((await adapter.loadSource(model, 'm/x.model3.json')).expressions.map(e => e.name), ['ok'], 'valid JSON of the wrong shape');
        }
        files['bad.exp3.json'] = { ok: false, status: 404 };
        assert.equal((await adapter.loadSource(model, 'm/x.model3.json')).partial, false, 'a missing file stays missing');
        files['bad.exp3.json'] = { ok: true, json: async () => { throw new TypeError('network error'); } };
        assert.equal((await adapter.loadSource(model, 'm/x.model3.json')).partial, true, 'cut off while reading the body');
        files['bad.exp3.json'] = { ok: false, status: 503 };
        assert.equal((await adapter.loadSource(model, 'm/x.model3.json')).partial, true);
        const store = {}; globalThis.localStorage = { getItem: k => store[k] ?? null, setItem(k, v) { store[k] = v; } };
        await adapter.profile(null, model, 'm/x.model3.json'); assert.deepEqual(Object.keys(store), []);
        files['bad.exp3.json'] = { ok: false, status: 404 };
        await adapter.profile(null, model, 'm/x.model3.json'); assert.equal(Object.keys(store).length, 1);
    } finally { globalThis.fetch = realFetch; delete globalThis.localStorage; }
});

test('rendering paused for measuring is resumed, unless the model was swapped out meanwhile', async () => {
    const ticker = { started: true, start() { this.started = true; }, stop() { this.started = false; } };
    const model = { internalModel: {} };
    const m = globalThis.live2dManager = { currentModel: model, pixi_app: { ticker } };
    let swap = false;
    globalThis.NekoAdapter = { profile: async (app, mo, url, o) => { o.pause(); assert.equal(ticker.started, false); if (swap) m.currentModel = null; o.resume(); return { report: [] }; }, toFaceOpts: () => ({ ids: {} }) };
    const log = console.log; console.log = () => {};
    try {
        await bridge._attachNow(m, model, ''); assert.equal(ticker.started, true);
        swap = true; await bridge._attachNow(m, model, ''); assert.equal(ticker.started, false, 'the host stopped it for another kind of avatar');
    } finally { console.log = log; delete globalThis.NekoAdapter; delete globalThis.live2dManager; }
});

test('measuring frees its texture when the model is destroyed half way', async () => {
    let gone = false, freed = 0; const realST = globalThis.setTimeout;
    const guard = () => { if (gone) throw new Error('released'); };
    const core = { _model: { parameters: { count: 1, ids: ['A'] } }, getParameterDefaultValue: () => 0, getParameterValueByIndex: () => 0, getParameterMinimumValue: () => 0, getParameterMaximumValue: () => 1,
        setParameterValueByIndex() { guard(); }, update() { guard(); } };
    const P2 = () => ({ x: 1, y: 1, set() {} });
    const model = { x: 0, y: 0, scale: P2(), anchor: P2(), visible: true, mask: null, internalModel: { width: 10, height: 10, coreModel: core } };
    globalThis.PIXI = { RenderTexture: { create: ({ width, height }) => ({ width, height, destroy() { freed++; } }) } };
    globalThis.setTimeout = fn => { gone = true; return realST(fn, 0); };
    try { await assert.rejects(adapter.calibrate({ renderer: { render() {}, extract: { pixels: () => new Uint8Array(4) } } }, model, { ids: {}, report: [] })); }
    finally { globalThis.setTimeout = realST; delete globalThis.PIXI; }
    assert.equal(freed, 1);
});

test('two models measured at the same time each use their own raw update', async () => {
    const make = () => { const c = { raw: 0, wrapped: 0, getParameterCount: () => 0, update() { this.wrapped++; } }; return { c, model: { internalModel: { coreModel: c } } }; };
    const a = make(), b = make(); let endA;
    const A = adapter._held(null, a.model, { pause() {}, resume() {}, rawUpdate() { a.c.raw++; } }, () => new Promise(r => { endA = r; }));
    const B = adapter._held(null, b.model, { pause() {}, resume() {}, rawUpdate() { b.c.raw++; } }, async () => {
        adapter._upd(a.c); adapter._upd(b.c); endA(); await A; adapter._upd(b.c);      // the old model finishes first
    });
    await B;
    assert.deepEqual([a.c.raw, a.c.wrapped, b.c.raw, b.c.wrapped], [1, 0, 2, 0]);
});

test('a measuring step that throws half way still puts the model back and resumes rendering', async () => {
    const P2 = (x, y) => ({ x, y, set(a, b) { this.x = a; this.y = b ?? a; } });
    const model = { x: 10, y: 20, scale: P2(2, 2), anchor: P2(.5, .5), visible: true, mask: 'M', internalModel: { coreModel: { getParameterCount: () => 0 } } };
    let resumed = 0;
    await assert.rejects(adapter._held(null, model, { pause() {}, resume() { resumed++; } }, async () => { model.scale.set(9); model.x = 0; model.mask = null; throw new Error('x'); }));
    assert.deepEqual([model.x, model.y, model.scale.x, model.mask, resumed], [10, 20, 2, 'M', 1]);
});

test('typing then Enter: the face thinks until the reply comes (typing before the turn does not count), and gives up thinking after 30 s', () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, turnMood() {}, onAudio() {}, userKey() {} };
    const realNow = performance.now; let t = 5000000; performance.now = () => t;
    try {
        B.face = face; B.speaking = false; B.textOnly = null; B.turnId = null;
        bridge._typed && bridge._typed();
        B.lastKey = t / 1000;                       // typed just now
        t += 500;
        bridge._onTurnStart({ detail: { turnId: 'K' } });
        for (let k = 0; k < 10; k++) { t += 100; bridge._idleState(); }
        assert.equal(face.state, 'thinking');
        B.lastKey = t / 1000; bridge._idleState();
        assert.equal(face.state, 'listening', 'typing again after the turn began');
        t += 3000; bridge._idleState();
        assert.equal(face.state, 'thinking', 'back to waiting for the reply');
        t += 31000; bridge._idleState();
        assert.equal(face.state, 'idle', 'a turn-start without a turn-end does not leave her thinking forever');
    } finally { performance.now = realNow; B.face = null; B.thinkUntil = 0; }
});

test('the face does not take over a model the host has not finished setting up (emotion mapping, physics, position)', async () => {
    const B = bridge._B;
    let profiled = 0;
    globalThis.NekoFace = class { destroy() {} setActive() {} };
    globalThis.NekoAdapter = { profile: async () => { profiled++; return { report: [] }; }, toFaceOpts: () => ({ ids: {} }) };
    const model = { internalModel: { settings: { url: 'm.model3.json' } } };
    globalThis.live2dManager = { currentModel: model, _isModelReadyForInteraction: false };
    try {
        await bridge._attach('m.model3.json');
        assert.equal(profiled, 0, 'not ready yet: wait for live2d-model-ready');
        globalThis.live2dManager._isModelReadyForInteraction = true;
        await bridge._attach('m.model3.json');
        assert.equal(profiled, 1);
    } finally { globalThis.NekoFaceBridge.detach(); globalThis.NekoFace = NekoFace; delete globalThis.NekoAdapter; delete globalThis.live2dManager; B.attaching = null; }
});

test('stage directions in brackets are not read aloud: they take no time and ride along with the next sentence', () => {
    assert.equal(bridge._spokenLen('（猫耳耷拉下来，尾巴也垂着，声音发颤）'), 0);
    assert.equal(bridge._spokenLen('（叹气）我没事。'), bridge._spokenLen('我没事。'));
    const tl = new bridge.Timeline();
    ['（猫耳耷拉下来，尾巴也垂着，声音发颤）', '我没事。', '真的没事！'].forEach(x => tl.push(x));
    tl.start(0);
    assert.equal(tl.cur.text, '（猫耳耷拉下来，尾巴也垂着，声音发颤）我没事。', 'the description is analysed with the first spoken sentence');
    assert.ok(tl.cur.est < 2, 'timed by the spoken part only');
    const r0 = tl.rate;
    // one second of speech, then a pause: switch on time, and the learned rate is not pushed up by unread text
    for (let t = 0; t < 1.0; t += .05) tl.step(t, .05, true);
    for (let t = 1.0; t < 1.3; t += .05) tl.step(t, .05, false);
    assert.equal(tl.cur.text, '真的没事！');
    assert.ok(tl.rate <= r0 * 1.2);
});

test('a host emotion after an earlier speech fades from now, and speech without text does not replay the last reply', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, enabled: true, clock: 100, events: [], state: 'idle', mood: {}, mapExps: {}, bigExps: [], bigLast: 0,
        speechEnd: 40, plan: null, lastDims: null, audio: {}, setState(s) { this.state = s; } }, NekoFace.prototype);
    self._linger = () => {};
    self.hostMood('sad');
    assert.equal(self.speechEnd, 100, 'not 60 s old');
    self.plan = { dims: { anger: .8 } }; self.cues = [1];
    self.speak(null);
    assert.equal(self.plan, null);
});

test('review round: bound aliases, host label vs. carried mood, no pout while speaking', () => {
    // a new host label wins over the previous sentence's carried mood
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 10, hostLabel: 'anger', lastDims: Object.assign(Object.fromEntries(NekoFace.DIMS.map(k => [k, 0])), { shy: .8 }) }, NekoFace.prototype);
    self._startSentenceDims = null;
    const P0 = NekoFace.analyze({ text: '好的，我查一下。' }, null);
    assert.ok(!NekoFace.DIMS.some(k => P0.dims[k] > .05), 'the sentence has no emotion of its own');
});

test('adapter review round: LEar / REar keep their sides; a symbol and its animation count once', () => {
    const prof = adapter.analyzeStatic({ params: [{ id: 'X0', name: '' }, { id: 'X1', name: '' }, { id: 'ParamEyeLOpen', name: '' }],
        physics: [{ name: 'LEar', in: ['ParamAngleX'], out: ['X0'] }, { name: 'REar', in: ['ParamAngleX'], out: ['X1'] }], expressions: [], motions: [] });
    const side = id => (prof.ears.find(e => e.id === id) || {}).side;
    assert.equal(side('X0'), 'L'); assert.equal(side('X1'), 'R');
    const p2 = { sym: { sweat: { id: 'S' }, pout: { id: 'P' } }, gestures: {}, props: {}, ids: {}, anims: [{ id: 'SA', for: 'sweat' }] };
    const [X] = adapter.classifyExps({ expressions: [{ name: 'e1', params: [['S', 1, 'Add'], ['SA', 1, 'Add'], ['P', 1, 'Add']] }] }, p2);
    assert.equal(X.label.emo, 'sulk');
});

test('bridge review round: binding by full path, own motion vs host motion, touch loading, tutorial, requeued sentences by count', async () => {
    const B = bridge._B;
    // a/common vs b/common
    const model = { internalModel: { settings: { json: { FileReferences: { Expressions: [{ Name: 'A', File: 'a/common.exp3.json' }, { Name: 'B', File: 'b/common.exp3.json' }] } } } } };
    assert.deepEqual(bridge._mappedExpressions({ emotionMapping: { expressions: { happy: ['b/common.exp3.json'] } } }, model), { happy: ['B'] });
    assert.deepEqual(bridge._mappedExpressions({ emotionMapping: { expressions: { happy: ['common.exp3.json'] } } }, model), {}, 'ambiguous file name: not guessed');
    // a host motion of the same priority is not "ours"
    const st = { currentPriority: 2, currentGroup: 'Tap', currentIndex: 0, reservePriority: 0 };
    const m = globalThis.live2dManager = { currentModel: { internalModel: { motionManager: { state: st } } }, hasActiveActionMotion: () => true };
    const realNow = performance.now; let ms = 9e6; performance.now = () => ms;
    try {
        B.own = { phase: 'play', at: ms / 1000 - 3, group: 'happy', index: 1 };
        assert.equal(bridge._hostBusy(), 'action');
        st.currentGroup = 'happy'; st.currentIndex = 1;
        assert.equal(bridge._hostBusy(), '');
        m.hasActiveActionMotion = () => false; B.own = null;
        // touch reaction still loading
        B.touchBusy = 1; B.touchAt = ms / 1000; assert.equal(bridge._hostBusy(), 'touch'); B.touchBusy = 0;
        globalThis.isInTutorial = true; assert.equal(bridge._hostBusy(), 'tutorial'); delete globalThis.isInTutorial;
    } finally { performance.now = realNow; delete globalThis.live2dManager; }
    // the same sentence said again later is a new sentence, not a duplicate of the replayed one
    B.replays.clear(); B.requeued.clear(); B.queues.clear();
    B.replays.set('R', ['好。']); B.queues.set('R', ['好。']);
    B.face = { state: 'idle', setState() {}, speak() {}, endSpeech() {}, turnMood() {} }; B.speaking = false; B.textOnly = null; B.turnId = 'R';
    bridge._onSpeechStart({ detail: { turnId: 'R' } });
    assert.deepEqual(B.tl.taken().concat(B.tl.pending), ['好。', '好。']);
    bridge._onSpeechCancel(); B.face = null;
});

test('with TTS off, replying before the 25 s are up still adds up: the wait drops to 1.5 s after a few turns', () => {
    const B = bridge._B, realNow = performance.now, realST = globalThis.setTimeout; let ms = 3e7;
    performance.now = () => ms; globalThis.setTimeout = () => 0;
    const turn = (id, text) => { bridge._onTurnStart({ detail: { turnId: id } }); bridge._onText({ detail: { turnId: id, text } }); bridge._onTurnEnd({ detail: { turnId: id } }); };
    const fresh = () => { bridge._onSpeechCancel(); B.sawSpeech = false; B.silentRuns = 0; B.silentFor = 0; B.voicedTurns.clear(); B.spokenTurns.clear(); };
    try {
        B.face = { state: 'idle', setState(s) { this.state = s; }, speak() {}, endSpeech() {}, turnMood() {} }; B.turnId = null; B.buf = ''; fresh();
        for (const id of ['Q1', 'Q2']) { turn(id, '今天天气很好。'); ms += 12000; bridge._onSpeechCancel(); }
        assert.equal(bridge._ttsWait(), 20, '24 s so far');
        turn('Q3', '出去走走吧。'); ms += 12000; bridge._onSpeechCancel();
        assert.equal(bridge._ttsWait(), 1.5);
        fresh();      // two turns waiting at the same time are the same 12 s, not 24
        turn('W1', '第一段。'); turn('W2', '第二段。'); ms += 12000; bridge._onSpeechCancel();
        turn('W3', '第三段。'); ms += 12000; bridge._onSpeechCancel();
        assert.equal(bridge._ttsWait(), 20);
        fresh();      // stage directions are never read aloud, so their silence says nothing
        for (const id of ['P1', 'P2', 'P3']) { turn(id, '（低头）'); ms += 12000; bridge._onSpeechCancel(); }
        assert.equal(bridge._ttsWait(), 20);
        fresh();      // any audio starts the count over
        for (const id of ['A1', 'A2']) { turn(id, '等一下。'); ms += 12000; bridge._onSpeechCancel(); }
        turn('A3', '来啦。'); bridge._onSpeechStart({ detail: { turnId: 'A3' } }); bridge._onSpeechCancel();
        turn('A4', '走吧。'); ms += 12000; bridge._onSpeechCancel();
        assert.equal(B.silentRuns, 0);
    } finally { fresh(); B.face = null; performance.now = realNow; globalThis.setTimeout = realST; }
});

test('review round 6: cancel ends thinking, voiced turns are not silence, brackets across sentences', () => {
    const B = bridge._B;
    const face = { state: 'idle', setState(s) { this.state = s; }, speak() { this.state = 'speaking'; }, endSpeech() { this.state = 'idle'; }, turnMood() {}, onAudio() {} };
    const realST = globalThis.setTimeout, timers = [];
    globalThis.setTimeout = (fn, ms) => { timers.push({ fn, ms }); return 0; };
    try {
        B.face = face; B.queues.clear(); B.replays.clear(); B.turnId = null; B.speaking = false; B.textOnly = null; B.buf = ''; B.waiting = []; B.silentRuns = 0; B.brStack = [];
        // cancelled before speech: not thinking for the rest of 30 s
        bridge._onTurnStart({ detail: { turnId: 'C1' } });
        bridge._onSpeechCancel();
        bridge._idleState();
        assert.equal(face.state, 'idle');
        // speech starts before the text turn ends: still a voiced turn
        bridge._onTurnStart({ detail: { turnId: 'V' } });
        bridge._onText({ detail: { turnId: 'V', text: '有声的。' } });
        bridge._onSpeechStart({ detail: { turnId: 'V' } });
        bridge._onSpeechEnd({ detail: { turnId: 'V' } });
        bridge._onTurnEnd({ detail: { turnId: 'V' } });
        timers.filter(x => x.ms === 25000).pop().fn();
        assert.equal(B.silentRuns, 0, 'the turn was heard');
        // a bracket opened in one sentence and closed in the next
        B.queues.clear(); B.brStack = [];
        bridge._onTurnStart({ detail: { turnId: 'BR' } });
        bridge._onText({ detail: { turnId: 'BR', text: '（低头。叹气。）你好。' } });
        const L = B.queues.get('BR');
        assert.equal(bridge._spokenLen(L[0]) + bridge._spokenLen(L[1]), 0, 'both halves are stage directions');
        assert.ok(bridge._spokenLen(L[2]) > 0);
        assert.equal(bridge._spokenLen('（低头（小声））嗯。'), bridge._spokenLen('嗯。'), 'nested');
    } finally { globalThis.setTimeout = realST; B.face = null; B.queues.clear(); B.thinkUntil = 0; B.speaking = false; B.voicedTurns.clear(); }
});

test('a configured touch reaction that takes longer than 15 s to load still keeps the face away', () => {
    const B = bridge._B, realNow = performance.now, ms = 2e7;
    globalThis.live2dManager = {}; performance.now = () => ms;
    try { B.touchBusy = 1; B.touchAt = ms / 1000 - 20; assert.equal(bridge._hostBusy(), 'touch'); }
    finally { B.touchBusy = 0; performance.now = realNow; delete globalThis.live2dManager; }
});

test('a sentence without its own emotion carries the previous sentence\'s mood when there is no host label', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 5, state: 'speaking', events: [], mood: {}, hostLabel: null,
        lastDims: Object.assign(Object.fromEntries(NekoFace.DIMS.map(k => [k, 0])), { shy: .8 }), audio: {}, cues: [], _cue() {}, _push() {} }, NekoFace.prototype);
    self._symCues = () => {};
    self._startSentence({ text: '好的，我查一下。', start: 0, end: 1 });
    assert.ok(self.plan.dims.shy > .2, 'the shy mood lingers into a neutral sentence');
});

test('review round 7: brackets follow the backend stripper (top-of-stack pairing, chunked closers, reset on a new turn)', () => {
    const B = bridge._B;
    assert.equal(bridge._spokenLen('（a［b）c］。'), 0, 'a mismatched closer does not end the stage direction');
    assert.ok(bridge._spokenLen('50) 个') > 0, 'an unmatched closer outside brackets is read');
    const face = { state: 'idle', setState(s) { this.state = s; }, turnMood() {}, endSpeech() {} };
    try {
        B.face = face; B.queues.clear(); B.turnId = null; B.speaking = false; B.textOnly = null; B.buf = ''; B.brStack = [];
        bridge._onTurnStart({ detail: { turnId: 'K1' } });
        bridge._onText({ detail: { turnId: 'K1', text: '（低头。' } });
        bridge._onText({ detail: { turnId: 'K1', text: '）\n你好。' } });
        const L = B.queues.get('K1');
        assert.equal(bridge._spokenLen(L.join('')), bridge._spokenLen('你好。'), 'the closer that came alone still ends the stage direction');
        assert.ok(bridge._spokenLen(L[L.length - 1]) > 0);
        // a turn that ends inside a bracket does not swallow the next turn
        bridge._onText({ detail: { turnId: 'K1', text: '（转身。' } });
        bridge._onTurnStart({ detail: { turnId: 'K2' } });
        bridge._onText({ detail: { turnId: 'K2', text: '你好。我们出去吧。' } });
        assert.ok(B.queues.get('K2').every(x => bridge._spokenLen(x) > 0));
        bridge._onText({ detail: { turnId: 'K2', text: '（叹气。' } }); bridge._onSpeechCancel();
        assert.deepEqual(B.brStack, []);
    } finally { B.face = null; B.queues.clear(); B.brStack = []; }
    // the private-use marks never reach the emotion reading
    assert.ok(NekoFace.analyze({ text: '\uE000（叹气）\uE001唉，算了。' }).dims.weary > .3);
});

test('a new host label beats the previous sentence\'s mood on a sentence with no emotion of its own', () => {
    const self = Object.setPrototypeOf({ getTime: () => 0, clock: 5, state: 'speaking', events: [], mood: {}, hostLabel: 'angry',
        lastDims: Object.assign(Object.fromEntries(NekoFace.DIMS.map(k => [k, 0])), { shy: .8 }), audio: {}, cues: [], _cue() {}, _push() {} }, NekoFace.prototype);
    self._symCues = () => {};
    self._startSentence({ text: '好的，我查一下。', start: 0, end: 1 });
    assert.ok(self.plan.dims.anger > .3);
    assert.ok(self.plan.dims.anger > self.plan.dims.shy, 'the host label leads');
});
