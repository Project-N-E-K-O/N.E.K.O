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

test('engine reads sadness and surprise from plain text', () => {
    const sad = NekoFace.analyze({ text: '唉，今天下雨了，有点难过。', start: 0, end: 2 }, null).dims;
    assert.ok(sad.sad > sad.joy, JSON.stringify(sad));
    const wow = NekoFace.analyze({ text: '哇！真的吗？', start: 0, end: 1 }, null).dims;
    assert.ok(wow.surprise > 0.3, JSON.stringify(wow));
});

test('engine does not read "哭了我可不管" as sadness', () => {
    const d = NekoFace.analyze({ text: '你再熬夜，哭了我可不管哦。', start: 0, end: 2 }, null).dims;
    assert.ok(d.sad < 0.3, JSON.stringify(d));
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
    await new Promise(r => setTimeout(r, 20));
    assert.deepEqual(added.map(s => s.src), [
        '/static/live2d/face/neko-face-adapter.js?v=abc123',
        '/static/live2d/face/neko-face.js?v=abc123',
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
    await new Promise(r => setTimeout(r, 20));
    assert.equal(early.added.length, 3);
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
    B.face = face;
    bridge._yieldToUser(4);
    assert.equal(face.enabled, false);
    assert.equal(B.session, null);
    assert.ok(B.yieldUntil > performance.now() / 1000 + 3);
    B.face = null; B.yieldUntil = 0;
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
