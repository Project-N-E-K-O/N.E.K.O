'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter, getEventListeners } = require('node:events');
const vm = require('node:vm');
const { read } = require('./fixtures/live2d_runtime_fixture.cjs');
const { createFaceFixture } = require('./fixtures/live2d_face_fixture.cjs');

const controller = new vm.Script(read('static/live2d/face/neko-everyday.js'), { filename: 'neko-everyday.js' });
const engine = {};
vm.runInNewContext(read('static/live2d/face/neko-face.js'), engine);
const voice = { voiced: true, env: .35, f0: 220 };

// Use real face analysis and the public controller interface. Only the clock,
// surrounding UI and two rendering sinks are simulated. Each run has its own window.
function scene(tickCost = 0) {
    const im = new EventEmitter();
    const manager = { currentModel: { internalModel: im, x: 900 }, pixi_app: { renderer: { screen: { width: 1200 } } } };
    const face = { enabled: true, state: 'speaking', clock: 0, audio: { nEnv: 20, meanEnv: .35, silentFor: 0 } };
    const ui = { enabled: true, available: true, reduce: Object.assign(new EventTarget(), { matches: false }) };
    const view = { camera: null, expression: null, frames: 0, time: 0 };
    const host = Object.assign(new EventTarget(), {
        document: Object.assign(new EventTarget(), { hidden: false }),
        matchMedia: () => ui.reduce,
        nekoTheaterRuntime: { blocksOrdinaryChat: () => ui.theater },
        NekoSettingsStore: { get: key => key === 'live2dPresenceEnabled' ? ui.enabled : undefined },
        AvatarPopupUI: { hasVisibleOverlay: kind => kind === 'live2d' && ui.overlay },
        NekoPresence: { apply: (_, cue) => { view.expression = cue.variant; view.cue = cue; } },
        NekoLive2DPresenceMotion: {
            create(_, { onCancel }) {
                view.userDrag = onCancel;
                return {
                    apply(shot) { view.camera = shot; view.frames++; return true; },
                    reset() { view.camera = null; },
                    destroy() { view.destroyed = true; },
                };
            },
        },
    });
    controller.runInNewContext({ window: host });
    const moods = new Map();
    const c = host.NekoEveryday.create(manager, {
        face, now: () => (view.time += tickCost), canPlay: () => ui.available, moodOf: id => moods.get(id),
    });
    function plan(text, { id = 'A', origin = 'chat', mood, est = 1 } = {}) {
        c.observe(id, origin, text);
        c.planned(id, text);
        const s = { text, mood, est };
        face.plan = { s, ...engine.NekoFace.analyze(s) };
        return s;
    }
    function frame(time, { id = 'A', current = face.plan?.s, audio = voice, final = true } = {}) {
        face.clock = view.time = time;
        view.expression = null;
        c.update(id, current, audio, final);
        im.emit('beforeModelUpdate');
    }
    return { c, ui, view, face, manager, host, im, plan, frame, moods };
}

test('a non-frozen performance clock cannot cancel a chat gesture or a tap in its first frame', () => {
    for (const source of ['speech', 'tap']) {
        const { c, plan, frame, view } = scene(.0001);
        const id = source === 'speech' ? 'A' : null;
        if (id) plan('（悄悄凑近）嗯。');
        else c.tap();
        frame(10, { id });
        assert.equal(view.frames, 1, source);
        assert.equal(view.cue.elapsed, 0);
        assert.equal(view.cue.chat, !!id);
        frame(11.25, { id });
        assert.ok(view.camera.near > .8, source);
        frame(9.99, { id });
        assert.equal(view.camera, null, 'a real clock reversal still cancels');
    }
});

test('only chat lingers at eye contact, and only while voice is still audible', () => {
    for (const voiced of [false, true]) {
        const { face, plan, frame, view } = scene();
        plan('（靠近）那……');
        frame(0);
        const audio = { ...voice, voiced };
        face.audio.paused = !voiced;
        for (let f = 1; f <= 60; f++) frame(f / 30, { audio });
        assert.equal(view.cue.chat, true);
        assert.equal(view.cue.voiced, voiced);
        assert.ok(Math.abs(view.cue.elapsed - (voiced ? 1.58 : 2)) < .00001);
        frame(3.31, { audio });
        assert.equal(Boolean(view.camera), voiced);
        frame(3.75, { audio });
        assert.equal(view.camera, null);
    }
});

const scripts = [
    // locale, listening, stage direction, giving way, counterexample
    ['zh-CN', '我在听呢。', '（悄悄凑近）嗯。', '我往左挪一点。', '不要靠近。'],
    ['zh-TW', '我在聽呀。', '（輕輕湊近）嗯。', '我向右邊移一點。', '她說「我在聽」。'],
    ['en', 'I’m listening.', '(I lean closer) Go on.', 'I’ll step aside.', 'If I lean closer, can you hear me?'],
    ['ja', '聞いてるよ。', '（そっと近づく）うん。', '少し横によけるね。', '横によけるね？'],
    ['ko', '듣고 있어요.', '(귓가에 다가간다) 응.', '옆으로 비킬게요.', '듣고 있어요?'],
    ['ru', 'Я слушаю.', '(Наклоняюсь к тебе) Да.', 'Я подвинусь.', 'Она сказала «Я подвинусь».'],
    ['es', 'Te escucho.', '(Me acerco a ti) Sí.', 'Me aparto.', '¿Me aparto?'],
    ['pt', 'Estou te ouvindo.', '(Me aproximo de você) Sim.', 'Vou sair da frente.', 'Não vou sair da frente.'],
];

for (const [locale, listen, approach, aside, negative] of scripts) {
    test(locale + ' distinguishes listening, leaning in, moving aside and reported or uncertain actions', () => {
        for (const [text, expected] of [[listen, 'b'], [approach, 'c'], [aside, 'aside'], [negative, null]]) {
            const { c, view, plan, frame } = scene();
            plan(text);
            assert.equal(c.reserves('A'), !!expected, text);
            frame(0);
            frame(1.2);
            if (!expected) {
                assert.equal(view.frames, 0, text);
            } else if (expected === 'aside') {
                assert.equal(view.camera.near, 0);
                // She is right of center. Only the explicit instruction to move left overrides this.
                assert.equal(Math.sign(view.camera.side), locale === 'zh-CN' ? -1 : 1, text);
                assert.equal(view.expression, null);
            } else {
                assert.equal(view.expression, expected, text);
                assert.ok(view.camera.near > 0 && view.camera.side < 0, text);
            }
            frame(6);
            assert.equal(view.camera, null);
            assert.equal(c.reserves('A'), false);
        }
    });
}

test('stepping aside uses the visible center and desktop viewport unless she names a direction', () => {
    for (const [text, expected] of [['I will move aside.', -1], ['我往右挪一下。', 1]]) {
        const { host, manager, view, plan, frame } = scene();
        host.getLive2DDesktopDefaultViewport = () => ({ width: 1600 });
        manager.getModelScreenBounds = () => ({ centerX: 700 });
        plan(text);
        frame(0);
        frame(1);
        assert.equal(Math.sign(view.camera.side), expected);
    }
});

test('real delivery can carry gestures without a named action, including at different frame rates', () => {
    for (const fps of [20, 24, 30, 60]) {
        function render(text, mood, shape, est = 1) {
            const s = scene();
            s.plan(text, { mood, est });
            for (let i = 0; i <= fps; i++) {
                const t = i / fps;
                const audio = { ...voice, ...(t > .15 ? shape : {}) };
                s.frame(t, {audio});
            }
            return s.view;
        }
        const lift = {f0:285, env:.4};
        const ease = {f0:178, env:.21};
        const listen = render('Go on.', null, ease);
        assert.equal(listen.expression, 'b');
        assert.ok(listen.camera.near > 0 && listen.camera.near <= .3);
        assert.equal(render('Go on.', null, {}).frames, 0);
        assert.equal(render('이어서 얘기해도 돼.', 'sad', ease).frames, 0);
        assert.equal(render('All right.', null, ease, 3).frames, 0);
        assert.equal(render('Really?', 'surprised', lift).expression, 'a');
        assert.equal(render('Really?', 'surprised', {}).frames, 0);
        assert.equal(render('Really?', 'angry', lift).frames, 0);
        assert.equal(render('Really?', 'surprised', {f0:440, env:.4}).frames, 0);
        assert.equal(render('“Really?”', 'surprised', lift).frames, 0);
        const jump = render('できた！', 'happy', lift);
        assert(jump.camera.bob && jump.camera.near < .14);
        assert.equal(render('できた！', 'happy', {}).frames, 0);
    }
});

test('a brief response can be playful, surprised, or listening without repeating the same lean', () => {
    for (const [text, gesture] of [['哇！', 'a'], ['耶！', 'giggle'], ['嗯。', 'b'], ['我听着呢，慢慢说。', 'b']]) {
        const s = scene();
        s.plan(text);
        s.frame(0);
        s.frame(.82);
        assert.equal(s.view.expression, gesture === 'giggle' ? null : gesture);
        assert(s.view.camera.near > 0, text);
    }
    const s = scene();
    s.plan('哈哈。');
    s.frame(0);
    s.frame(.3);
    assert.equal(s.view.camera.near, 0);
    s.moods.set('A', 'sad');
    s.frame(.34);
    assert.equal(s.view.camera, null, 'a late serious mood cancels before the first bounce');
});

test('roleplay markup accepts one balanced action, never a quote or mixed brackets', () => {
    for (const [text, expected] of [
        ['*leans closer* What is it?', 'c'], ['【悄悄靠近】给我看看。', 'c'],
        ['\uE000[竖起耳朵]\uE001嗯。', 'b'], ['（凑近]喵。', null], ['*leans closer', null],
        ['**leans closer**', null], ['她说【凑近】', null], ['*leans closer* means something.', null],
        ['[我在听歌]', null], ['（我在听）【竖起耳朵】', null], ['我听着呢，表示的是专心。', null],
    ]) {
        const s = scene();
        s.plan(text);
        s.frame(0);
        s.frame(1.2);
        assert.equal(s.view.expression, expected, text);
    }
});

test('a real composing pause earns one small listening motion, without taking the next answer', () => {
    const { c, face, frame, view, plan } = scene();
    const tick = seconds => frame(seconds, { id:null, current:null, audio:null });
    face.state = 'listening';
    for (const t of [0,.35,.65,1.2,1.69]) {
        tick(t);
        c.typing(true);
    }
    tick(2.55);
    assert.equal(view.frames, 0);
    tick(2.62);
    tick(3.08);
    assert.equal(view.expression, 'b');
    assert.ok(view.camera.near > .2 && view.camera.near < .30);
    // Editing wins, and an ordinary answer can still animate.
    c.typing(true);
    assert.equal(view.camera, null);
    face.state = 'speaking';
    plan('呵呵。');
    frame(3.15);
    frame(3.82);
    assert.ok(view.camera?.bob);
});

test('drafting pulses expire on pauses, other fields, UI changes and the start of a reply', () => {
    for (const mode of ['single','sparse','other','short','hidden','theater','reduced','drag','thought','reply','stale']) {
        const { c, face, frame, host, ui, view } = scene();
        face.state = 'listening';
        const beats = mode === 'single' ? [1.72] : mode === 'sparse' ? [0,.88,1.72] :
            mode === 'short' ? [.38,.98,1.72] : [0,.6,1.2,1.72];
        for (const t of beats) {
            view.time = t;
            c.typing(mode !== 'other' || t < 1.7);
        }
        if (mode === 'hidden') host.document.hidden = true;
        if (mode === 'theater') ui.theater = true;
        if (mode === 'reduced') ui.reduce.matches = true;
        if (mode === 'drag') view.userDrag();
        if (mode === 'thought') face.state = 'thinking';
        if (mode === 'reply') c.observe('B','chat');
        if (mode !== 'stale') frame(2.68, { id:null, audio:null });
        frame(3.22, { id:null, audio:null });
        assert.equal(view.frames, 0, mode);
    }
});

test('typing never carries an invitation into another surface or a new voice session', () => {
    for (const toggle of [
        { NekoYui15:{active:true} }, { NekoYui15Schedule:{active:true} }, { appState:{isRecording:true} },
        { appState:{voiceChatActive:true} }, { appState:{isSwitchingCatgirl:true} },
        { nekoWindowRole:{leaving:true} }, { newUserIcebreaker:{getActiveSession:()=>({})} }
    ]) for (const moving of [false,true]) {
        const { c, face, host, frame, view } = scene();
        face.state = 'listening';
        for (const t of [0,.55,1.14,1.63]) { view.time = t; c.typing(true); }
        if (moving) {
            frame(2.6, { id:null, audio:null });
            frame(3, { id:null, audio:null });
            assert.equal(view.expression, 'b');
        }
        Object.assign(host,toggle);
        frame(moving ? 3.04 : 2.04, { id:null, audio:null });
        assert.equal(view.camera,null);
        if (!moving) {
            for (const key of Object.keys(toggle)) delete host[key];
            frame(2.6, {id:null,audio:null});
            assert.equal(view.frames,0);
        }
    }
});

test('a composing tilt returns early and shares the eight second ear repeat limit', () => {
    const { c, face, frame, view } = scene();
    face.state = 'listening';
    function pause(begin) {
        for (const t of [0,.6,1.21,1.77]) {
            view.time = begin + t;
            c.typing(true);
        }
        frame(begin + 2.70, { id:null, audio:null });
        frame(begin + 3.3, { id:null, audio:null });
        const shown = view.expression;
        frame(begin + 4.01, { id:null, audio:null });
        assert.equal(view.camera,null);
        return shown;
    }
    assert.equal(pause(0), 'b');
    assert.equal(pause(4.1), null);
    assert.equal(pause(8.3), 'b');
});

test('the final unpitched syllable does not erase a sustained pitched drop', () => {
    const s = scene();
    s.plan('今天也辛苦啦。', {mood:'happy'});
    s.frame(0);
    s.face.audio.paused = true;
    s.frame(.5, {audio:{voiced:false}});
    s.face.audio.paused = false;
    for (let i = 0; i <= 6; i++) {
        s.frame(.65 + i / 40, {audio:{ voiced:true, env:.13, f0:i < 5 ? 220 : 0 }});
    }
    assert.equal(s.view.expression, 'c');
});

test('an ordinary reply yields smoothly to the next one but user input and other speakers stop immediately', () => {
    for (const interrupt of ['ordinary','cancel','other','drag']) {
        const s = scene();
        s.plan('（凑近）你看。');
        s.frame(0);
        s.frame(1.19);
        const held = s.view.camera.near;
        assert(held > .7);
        s.c.handoff('A', 'B');
        s.plan('这是第二句。', {id:'B',origin:interrupt === 'other' ? 'proactive' : 'chat'});
        if (interrupt === 'cancel') s.c.cancel('A');
        if (interrupt === 'drag') s.view.userDrag();
        const count = s.view.frames;
        let previous = held;
        for (let i = 1; i <= 18; i++) {
            s.frame(1.19 + i / 60, {id:'B'});
            if (interrupt !== 'ordinary') assert.equal(s.view.frames, count);
            else {
                const near = s.view.camera?.near ?? 0;
                assert(previous >= near && previous - near < .11);
                previous = near;
            }
        }
        if (interrupt === 'ordinary') assert.equal(previous, 0);
    }
});

test('ordinary wording, quotes, examples and incomplete actions never reserve the model', () => {
    for (const text of ['我在听歌。', '（她凑近）', '（并没有靠近）', '（凑近', '（凑近）（摇头）',
        '（凑近）是舞台提示。', '(I lean closer) means to move toward you.', '“我在听。”', '> I am listening.',
        '我往左移一下文件。', '我靠近你？', '（靠近）' + '太长了'.repeat(60)]) {
        const { c, view, plan, frame } = scene();
        plan(text);
        assert.equal(c.reserves('A'), false, text);
        frame(0);
        assert.equal(view.frames, 0, text);
    }
});

test('only confirmed chat can move, and later deltas cannot revive a rejected origin or a quoted turn', () => {
    for (const origin of ['avatar', 'proactive', 'system', 'mirror', 'other', undefined]) {
        const { c, view, plan, frame } = scene();
        c.observe('A', origin, '嗯。');
        plan('我在听。');
        frame(0);
        assert.equal(view.frames, 0, String(origin));
    }
    for (const prefix of ['“举个例子。', '「', '\u0060\u0060\u0060', '> example']) {
        const { c, view, plan, frame } = scene();
        c.observe('A', 'chat', prefix);
        plan('我在听。');
        frame(0);
        assert.equal(view.frames, 0, prefix);
    }
});

test('a laugh waits for the last sentence so an explicit action can take priority', () => {
    const { c, view, plan, frame } = scene();
    const laugh = plan('哈哈。');
    c.planned('A', '我往右挪一下。');
    frame(0, { final: false });
    assert.equal(view.frames, 0);
    plan('我往右挪一下。');
    frame(.1, { current: laugh });
    assert.equal(view.frames, 0, 'the plan has to match the active sentence');
    frame(.2, { final: false });
    frame(1.3);
    assert.ok(view.camera.side > 0 && view.camera.near === 0);
    const frames = view.frames;
    frame(6);
    plan('我在听。');
    frame(8);
    assert.equal(view.frames, frames, 'one gesture per turn even after the cooldown');
});

test('a split contraction is safe, while quoted text or a source switch withdraws a gesture', () => {
    for (const [source, text] of [['chat', '"'], ['chat', " 'another speaker"], ['other', 'summary']]) {
        const { c, view, frame, face } = scene();
        c.observe('A', 'chat', 'I');
        c.observe('A', 'chat', "'m listening.");
        const s = { text: "I'm listening." };
        c.planned('A', s.text);
        assert.ok(c.reserves('A'));
        face.plan = { s, ...engine.NekoFace.analyze(s) };
        frame(0);
        frame(1);
        assert.equal(view.expression, 'b');
        c.observe('A', source, text);
        assert.equal(view.camera, null);
        assert.equal(c.reserves('A'), false);
    }
});

test('a final laugh or a short voiced hesitation can animate, mood or punctuation alone cannot', () => {
    for (const [text, mood, audio, est] of [
        ['你说呢？', 'happy'], ['哈哈。', 'sad'], ['嗯？', null, { ...voice, voiced: false }],
        ['嗯？', null, null], ['嗯？', null, { ...voice, f0: 0 }], ['嗯？', null, voice, 5],
    ]) {
        const { plan, frame, view } = scene();
        plan(text, { mood, est });
        frame(0, { audio });
        assert.equal(view.frames, 0, text);
    }
    const { plan, frame, view } = scene();
    plan('哈哈。');
    frame(0);
    frame(.5);
    assert.ok(view.camera.near > 0);
    assert.equal(view.expression, null, 'leave the face engine in charge of the laugh');
    frame(2);
    plan('嗯？', { id: 'B' });
    frame(5.99, { id: 'B' });
    assert.equal(view.camera, null, 'spontaneous gestures have a longer rest period');
    plan('嗯？', { id: 'C' });
    frame(50, { id: 'C' });
    frame(51, { id: 'C' });
    assert.equal(view.expression, 'a');
});

test('a voiced short question carries only into the very next brief question in the same turn', () => {
    function call({ first = '咦？', second = '找我吗？', audio = voice, at = 1, est = .8, gap, id = 'A' }) {
        const { plan, view, frame } = scene();
        plan(first, { est });
        frame(0, { audio, final: false });
        frame(.2, { audio, final: false }); // two frames, still the same sentence
        assert.equal(view.expression, null, 'leave room for the first syllable');
        if (gap) {
            plan(gap);
            frame(.6, { final: false });
        }
        plan(second, { id });
        frame(at, { id });
        frame(at + 1, { id });
        return view;
    }
    assert.equal(call({}).expression, 'a');
    const plain = call({ first: '文件？', second: '打开吗？' });
    assert.equal(plain.camera, null, 'neutral double questions leave the avatar in place');
    for (const example of [
        { first: '啊。' }, { first: '（咦？）' }, { second: '听到了。' }, { est: 1.5 }, { at: 2 },
        { audio: null }, { audio: { ...voice, f0: 0 } }, { gap: '等一下。' }, { id: 'B' },
    ]) assert.equal(call(example).frames, 0, JSON.stringify(example));
});

test('a performed laugh can move her, but quoting, explaining or questioning one cannot', () => {
    for (const text of ['哈哈，我就知道。', '「哈哈。」', '这个词是哈哈。', '哈哈？']) {
        const { face, view, plan, frame } = scene();
        plan(text);
        assert.ok(face.plan.ev.some(e => e.kind === 'laugh'), 'the face engine heard a laugh in ' + text);
        frame(0);
        frame(.5);
        assert.equal(!!view.camera?.near, text.startsWith('哈哈，'), text);
    }
});

test('a serious reply keeps the listening pose neutral and can still give way', () => {
    for (const mood of ['sad', 'angry']) {
        const { c, moods, view, plan, frame } = scene();
        plan('我在听。', { mood });
        frame(0);
        assert.equal(view.frames, 0, 'negative sentence analysis');
        moods.set('B', mood);
        plan('我在听。', { id: 'B' });
        assert.equal(c.reserves('B'), false, 'a known serious mood leaves the motion slot free');
        frame(.2, { id: 'B' });
        assert.equal(view.frames, 0);
        moods.set('C', mood);
        plan('我往左挪一下。', { id: 'C', mood });
        assert.ok(c.reserves('C'));
        frame(.4, { id: 'C' });
        frame(1.4, { id: 'C' });
        assert.ok(view.camera.side < 0 && view.camera.near === 0);
    }
});

test('soft speech needs a sustained, pitched drop immediately after the pause', () => {
    for (const fps of [30, 60, 90, 120]) {
        function play({ before = .35, pause = true, level = () => .13, pitch = () => 220,
            gap = 0, changedPlan = false } = {}) {
            const { plan, frame, face, view } = scene();
            plan('今天也辛苦啦。', { mood: 'happy' });
            face.audio.meanEnv = before;
            for (let i = 0; i < fps / 2; i++) frame(i / fps, { audio: { ...voice, env: before } });
            if (pause) {
                face.audio.paused = true;
                frame(.8, { audio: { voiced: false } });
                face.audio.paused = false;
            }
            if (changedPlan) plan('还有一点。', { mood: 'happy' });
            for (let i = 0; i <= fps / 2; i++) {
                const t = i / fps;
                frame(1 + t + (i ? gap : 0), { audio: { voiced: true, env: level(t), f0: pitch(t) } });
                if (view.expression) return { gesture: view.expression, at: t };
            }
            return null;
        }
        const soft = play({ pitch: t => t < .035 ? 0 : 220 });
        assert.equal(soft?.gesture, 'c', 'audible resumption after a breath at ' + fps + ' fps');
        assert.ok(soft.at >= .14 && soft.at <= .2, 'only the gesture waits for acoustic evidence');
        for (const [name, opts] of [
            ['continuous', { pause: false }],
            ['quiet throughout', { before: .13 }],
            ['unpitched', { pitch: () => 0 }],
            ['one pitched frame', { pitch: t => t ? 0 : 220 }],
            ['soft attack only', { level: t => t < .08 ? .10 : .40 }],
            ['brief dip in normal speech', { level: t => t < .04 ? .10 : .32 }],
            ['only the tail is quiet', { level: t => t < .2 ? .35 : .11 }],
            ['too quiet to measure', { level: () => .05 }],
            ['missing samples', { gap: .12 }],
            ['previous sentence paused', { changedPlan: true }],
        ]) assert.equal(play(opts), null, name + ' at ' + fps + ' fps');
    }
});

test('softening must be confirmed in a brief, non-question sentence before the turn deadline', () => {
    function soften(at, { text = '今天也辛苦啦。', est = 1.5, previous = false } = {}) {
        const { plan, frame, face, view } = scene();
        if (previous) {
            plan('嗯。');
            frame(0, { final: false });
        }
        plan(text, { mood: 'happy', est });
        frame(previous ? 1 : 0);
        face.audio.paused = true;
        frame(at - .35, { audio: { voiced: false } });
        face.audio.paused = false;
        const audio = { ...voice, env: .13 };
        for (let i = 5; i >= 0; i--) frame(at - i * .03, { audio });
        return view;
    }
    assert.equal(soften(2.14).expression, 'c');
    assert.equal(soften(2.15).frames, 0);
    assert.equal(soften(2.3, { previous: true }).frames, 0, 'a second sentence cannot reset the deadline');
    assert.equal(soften(1, { text: '今天累不累？' }).frames, 0);
    assert.equal(soften(1, { est: 3 }).frames, 0);
});

test('a late mood belongs to its turn and can withdraw a reserved or visible approach', () => {
    for (const [when, mood] of [[.25, 'sad'], [1.1, 'angry']]) {
        const { plan, c, frame, moods, view } = scene();
        plan('我在听。', { mood: 'happy' });
        frame(0);
        moods.set('other', 'sad');
        frame(when);
        assert.ok(c.reserves('A'));
        assert.equal(view.camera.near > 0, when > 1);
        moods.set('A', mood);
        assert.equal(c.reserves('A'), false, 'the usual emotion need not wait for another render');
        frame(when + .05);
        assert.equal(view.camera, null);
        assert.equal(view.expression, null);
        moods.set('A', 'happy');
        frame(when + .1);
        assert.equal(view.camera, null, 'a revised result cannot replay the interrupted gesture');
    }
});

test('the same cooldown gates reserving and moving, and skipped gestures do not consume the next slot', () => {
    const { plan, c, frame, view } = scene();
    c.tap();
    frame(0, { id: null });
    c.stop(); // interrupting a touch cannot waive the minimum rest period
    for (const [id, at, ready] of [['early', 2.49, false], ['next', 2.5, true]]) {
        frame(at, { id: null });
        plan('我让开一下。', { id });
        assert.equal(c.reserves(id), ready);
        frame(at, { id });
        assert.equal(!!view.camera, ready);
    }
    frame(8, { id: null });
    for (const [id, at, ready] of [['tooSoon', 8.49, false], ['later', 8.5, true]]) {
        plan('哈哈。', { id });
        frame(at, { id });
        assert.equal(!!view.camera, ready, 'the 6 second quiet period starts with the last successful gesture');
    }
});

test('settings, theater, focus and host controls prevent starting and stop an active gesture', () => {
    for (const [name, block] of Object.entries({
        settings: s => { s.ui.enabled = false; },
        reducedMotion: s => { s.ui.reduce.matches = true; },
        theater: s => { s.ui.theater = true; },
        background: s => { s.host.document.hidden = true; },
        buttons: s => { s.manager._isMouseOverButtons = true; },
        menu: s => { s.manager._freezeFloatingButtonsPosition = true; },
        busy: s => { s.ui.available = false; },
        overlay: s => { s.ui.overlay = true; },
        face: s => { s.face.enabled = false; },
        missingSettings: s => { s.host.NekoSettingsStore.get = () => { throw new Error('unmounted'); }; },
        missingOverlay: s => { s.host.AvatarPopupUI.hasVisibleOverlay = () => { throw new Error('unmounted'); }; },
    })) {
        const s = scene();
        s.plan('我在听。');
        s.frame(0);
        s.frame(.8);
        assert.ok(s.view.camera.near > 0, name);
        block(s);
        s.frame(1);
        assert.equal(s.view.camera, null, name);
        assert.equal(s.view.expression, null, name);
        // A different action keeps the 8 second listening cooldown out of this check.
        s.plan('我往左挪一下。', { id: 'B' });
        s.frame(10, { id: 'B' });
        assert.equal(s.view.camera, null, name);
        s.c.tap();
        s.frame(20, { id: null });
        assert.equal(s.view.camera, null, name);
    }
});

test('disabling before playback, cancelling or receiving a non-chat continuation retires a waiting turn', () => {
    for (const retire of [
        s => { s.ui.enabled = false; s.frame(0, { id: null }); s.ui.enabled = true; },
        s => { s.manager._isModelReadyForInteraction = false; s.frame(0, { id: null }); s.manager._isModelReadyForInteraction = true; },
        s => s.c.cancel('A'),
        s => s.c.observe('A', 'other'),
        s => s.c.end('A'),
    ]) {
        const s = scene();
        s.plan('我在听。');
        assert.ok(s.c.reserves('A'));
        retire(s);
        s.plan('我在听。');
        s.frame(6);
        assert.equal(s.view.frames, 0);
        s.plan('我在听。', { id: 'B' });
        s.frame(8, { id: 'B' });
        assert.equal(s.view.frames, 1, 'a fresh turn can play');
    }
});

test('repeating a listening gesture needs 8 seconds between starts across different turns', () => {
    const { c, view, plan, frame } = scene();
    plan('我在听。');
    frame(0);
    frame(1);
    assert.equal(view.expression, 'b');
    frame(7.99, { id: null });
    plan('我在听。', { id: 'B' });
    assert.equal(c.reserves('B'), false, 'do not displace the usual emotion during cooldown');
    frame(7.99, { id: 'B' });
    assert.equal(view.camera, null);
    frame(8, { id: null });
    plan('我在听。', { id: 'C' });
    assert.ok(c.reserves('C'));
    frame(8, { id: 'C' });
    frame(9, { id: 'C' });
    assert.equal(view.expression, 'b');
});

test('a parameter preview owns the pose until its face-clock deadline', () => {
    const { c, face, plan, frame, view } = scene();
    face._test = { k: 'angleX', n: .5, until: 3 };
    plan('我在听。');
    assert.equal(c.reserves('A'), false);
    frame(0);
    c.tap();
    frame(2.99, { id: null });
    assert.equal(view.frames, 0, 'neither chat nor a tap may compete with the preview');
    frame(3, { id: null });
    plan('我在听。', { id: 'B' });
    assert.ok(c.reserves('B'));
    frame(3, { id: 'B' });
    frame(4, { id: 'B' });
    assert.equal(view.expression, 'b');
    face._test.until = 6;
    frame(4.1, { id: 'B' });
    assert.equal(view.camera, null);
    assert.equal(view.expression, null);
});

test('turning off, hiding or reducing motion cancels active and queued work even with no intervening frames', () => {
    for (const control of ['settings', 'visibility', 'motion']) {
        const { host, ui, c, plan, frame, view } = scene();
        const [target, type, block] = {
            settings: [host, 'neko:settings-changed', off => { ui.enabled = !off; }],
            visibility: [host.document, 'visibilitychange', off => { host.document.hidden = off; }],
            motion: [ui.reduce, 'change', off => { ui.reduce.matches = off; }],
        }[control];
        plan('（凑近）嗯。');
        frame(0);
        frame(1);
        assert.ok(view.camera.near > 0);
        plan('我在听。', { id: 'queued' });
        c.tap();
        // A hidden pet can go from hidden to visible without another animation frame.
        block(true);
        target.dispatchEvent(new Event(type));
        assert.equal(view.camera, null, control);
        block(false);
        target.dispatchEvent(new Event(type));
        frame(7, { id: null });
        frame(8, { id: 'queued' });
        assert.equal(view.frames, 2, 'an old tap or sentence must not reappear on return');
        plan('我在听。', { id: 'fresh' });
        frame(9, { id: 'fresh' });
        frame(10, { id: 'fresh' });
        assert.equal(view.expression, 'b', control);
        c.destroy();
        assert.equal(getEventListeners(target, type).length, 0, control);
    }
});

test('an emitter that fails to attach or release cannot leak host listeners', () => {
    for (const operation of ['on', 'off']) {
        const { c, im, manager, host, ui, face } = scene();
        if (operation === 'on') c.destroy();
        im[operation] = () => { throw Error('retired model'); };
        if (operation === 'on') {
            assert.throws(() => host.NekoEveryday.create(manager, { face, now: () => 0, canPlay: () => true }), /retired model/);
        } else {
            assert.doesNotThrow(() => c.destroy());
        }
        for (const [target, event] of [[ui.reduce, 'change'], [host, 'neko:settings-changed'], [host.document, 'visibilitychange']]) {
            assert.equal(getEventListeners(target, event).length, 0, operation + ' / ' + event);
        }
    }
});

test('a pending click yields to speech, and dragging does not bypass the 16 second tap cooldown', () => {
    const { c, view, im, frame } = scene();
    c.tap();
    frame(0);
    frame(.5, { id: null });
    assert.equal(view.frames, 0);
    c.tap();
    frame(1, { id: null });
    frame(2, { id: null });
    assert.equal(view.expression, 'a');
    view.userDrag();
    frame(2.1, { id: null });
    assert.equal(view.expression, null);
    assert.equal(c.reserves(null), false);
    c.tap();
    frame(3, { id: null });
    assert.equal(view.frames, 2, 'a quick second click cannot restart the gesture');
    c.tap();
    frame(16.99, { id: null });
    assert.equal(view.frames, 2, 'the last successful tap was at 1 second');
    c.tap();
    frame(17, { id: null });
    frame(18, { id: null });
    assert.equal(view.expression, 'b');
    c.destroy();
    assert.ok(view.destroyed);
    assert.equal(im.listenerCount('beforeModelUpdate'), 0);
    c.tap();
    frame(20, { id: null });
    assert.equal(view.camera, null);
});

// Drive the actual bridge and Cubism fixture. Keep the face engine and controller
// intact, recording just the camera commands in place of the renderer.
async function bridgeScene(t) {
    const f = await createFaceFixture();
    t.after(() => f.release());
    f.setRandom(() => .5);
    f.ctx.NekoFaceBridge.detach();
    // The fixture builds an SDK model directly. In the app loadModel publishes
    // this flag only after the pose and interaction wiring are ready.
    f.m._isModelReadyForInteraction = true;
    controller.runInContext(f.ctx);
    vm.runInContext(read('static/live2d/face/neko-presence.js'), f.ctx);
    const shots = [];
    f.ctx.NekoLive2DPresenceMotion = {
        create: () => ({ apply: shot => { shots.push(shot); return true; }, reset() {}, destroy() {} }),
    };
    await f.bridge._attachNow(f.m, f.model, '');
    await f.frame();
    assert.ok(f.B.presence && f.B.session);
    const send = (name, turnId, detail) => f.bridge['_on' + name]({ detail: { turnId, ...detail } });
    const delta = (id, text, flags) => send('Text', id, { origin: 'chat', text, ...flags });
    return { f, shots, send, delta };
}

test('a completed silent action moves on turn end, without waiting for an absent audio device', async t => {
    const { f, shots, send, delta } = await bridgeScene(t);
    send('TurnStart', 'pose');
    delta('pose', '（歪头，悄悄');
    await f.seconds(.2);
    assert.equal(shots.length, 0);
    delta('pose', '凑近）');
    send('TurnEnd', 'pose');
    await f.seconds(1.3);
    assert.ok(shots.some(s => s.near > .7));
    assert.equal(f.B.voicedTurns.has('pose'), false);
    const n = shots.length;
    send('SpeechCancel', 'pose');
    await f.seconds(21);
    assert.equal(shots.length, n, 'there must not be a delayed second performance');
});

test('conversational phrasing picks a stable delivery, without affecting touches or the next sentence', () => {
    for (const [intro, type] of [
        ['（歪头凑近）看看！', 'curious'], ['（轻轻靠近）先等等。', 'soft'], ['（慢慢靠近）那……', 'bashful'],
    ]) {
        const { frame, plan, view } = scene();
        plan(intro);
        frame(0);
        assert.equal(view.cue.manner, type, intro);
        frame(.5);
        plan('嗯？');
        frame(1.24);
        assert.equal(view.cue.manner, type, 'do not change a pose halfway through');
        frame(4);
        assert.equal(view.camera, null);
    }
});

test('a voiced short surprise can lead a sentence, but simple punctuation cannot', () => {
    for (const [words, voiced, expected] of [
        ['哇，这么小？', true, 'a'], ['哇，这么小？', false, null], ['哇？', true, null],
        ['这么小？', true, null], ['（哇，真的吗）', true, null], ['「哇，这么小？」', true, null],
    ]) {
        const { frame, plan, view } = scene();
        plan(words);
        frame(0, { audio: { ...voice, voiced } });
        frame(.97, { audio: { ...voice, voiced } });
        assert.equal(view.expression, expected, words);
    }
});

test('settings availability follows controller attachment, model identity, failure and recovery', async t => {
    const { f } = await bridgeScene(t);
    const api = f.ctx.NekoFaceBridge;
    const events = [];
    f.ctx.NekoSettingsStore = {
        get() { return true; },
        notifyExternalChange(key) { events.push([key, api.presenceReady]); },
    };
    assert.equal(api.presenceReady, true);
    f.m.currentModel = null;
    assert.equal(api.presenceReady, false);
    f.m.currentModel = f.model;
    api.detach();
    assert.equal(api.presenceReady, false);
    await f.bridge._attachNow(f.m, f.model, '');
    assert.equal(api.presenceReady, true);
    f.B.presence.update = () => { throw Error('model gone'); };
    await f.frame();
    assert.equal(api.presenceReady, false);
    assert.deepEqual(events, [false, true, false].map(flag => ['live2dPresenceEnabled', flag]));
});

test('the bridge assembles a split stage direction and only performs it once when late TTS replays text', async t => {
    const { f, shots, send, delta } = await bridgeScene(t);
    f.ctx.NekoSettingsStore = { get: key => key === 'disableTts' ? true : undefined };
    send('TurnStart', 'A');
    delta('A', '（悄悄凑');
    assert.equal(f.B.presence.reserves('A'), false);
    delta('A', '近）你听。');
    send('TurnEnd', 'A');
    assert.equal(f.B.presence.reserves('A'), true);
    assert.equal(shots.length, 0, 'text delivery is not playback');
    await f.seconds(6);
    assert.ok(shots.some(s => s.near > .85), 'the silent fallback played the direction');
    const first = shots.length;
    send('SpeechStart', 'A');
    await f.seconds(2);
    assert.equal(shots.length, first);
    send('SpeechEnd', 'A');
});

test('the bridge looks one short question ahead without advancing speech or waiting for a second onset', async t => {
    const { f, shots, send, delta } = await bridgeScene(t);
    // A deterministic tone and silence exercise the bridge's envelope, pitch and pause detection.
    const tone = Float32Array.from({ length: 2048 }, (_, i) => .1 * Math.sin(2 * Math.PI * 240 * i / 48000));
    let voiced = true;
    f.ctx.appState = { globalAnalyser: {
        fftSize: tone.length, context: { sampleRate: 48000 },
        getFloatTimeDomainData: out => voiced ? out.set(tone) : out.fill(0),
    } };
    const tails = ['我知道了。', '唉？', '（低头）找我吗？', '找我吗？还有别的事？', '你刚才说的那一段能不能请你再重复一遍呢？'];
    for (const [index, tail] of tails.entries()) {
        const id = 'skip-' + index;
        send('TurnStart', id);
        delta(id, '咦？' + tail);
        send('TurnEnd', id);
        send('SpeechStart', id);
        await f.frames(4);
        assert.equal(shots.length, 0, tail);
        send('SpeechCancel', id);
    }
    send('TurnStart', 'A');
    delta('A', '咦？找我吗？');
    send('SpeechStart', 'A');
    await f.frames(4);
    assert.equal(shots.length, 0, 'the turn is still open');
    send('TurnEnd', 'A');
    await f.seconds(.8);
    assert.equal(f.B.tl.cur.text, '咦？');
    assert.ok(shots.some(shot => shot.near > 0), 'the first voiced question starts the gesture');
    voiced = false;
    await f.seconds(.65);
    assert.equal(f.B.tl.cur.text, '找我吗？');
    assert.ok(shots.some(shot => shot.near > .7));
    send('SpeechEnd', 'A');
});

test('the bridge can deliver a serious mood after speech begins without stopping speech itself', async t => {
    const { f, shots, send, delta } = await bridgeScene(t);
    send('TurnStart', 'A');
    delta('A', '我在听。');
    send('SpeechStart', 'A');
    await f.seconds(.25);
    assert.ok(f.B.presence.reserves('A'));
    send('Emotion', 'A', { emotion: 'sad' });
    assert.equal(f.B.presence.reserves('A'), false);
    await f.seconds(1);
    assert.ok(f.B.speaking);
    assert.ok(shots.every(shot => shot.near === 0 && shot.side === 0));
    send('SpeechEnd', 'A');
});

test('the bridge drops hidden or unspoken text, cancelled deltas and speech from a previous user turn', async t => {
    const { f, shots, send, delta } = await bridgeScene(t);
    for (const [id, flags] of [['display', { ttsEnabled: false }], ['summary', { uiEnabled: false }]]) {
        send('TurnStart', id);
        delta(id, '我在听。', flags);
        send('SpeechStart', id);
        await f.frames(4);
        send('SpeechEnd', id);
    }
    send('TurnStart', 'old');
    send('SpeechCancel', 'old');
    delta('old', '我在听。');
    send('SpeechStart', 'old');
    await f.frames(6);
    send('SpeechEnd', 'old');
    assert.equal(shots.length, 0);
    send('TurnStart', 'new');
    delta('new', '我往左挪一下。');
    send('SpeechStart', 'new');
    await f.seconds(1);
    assert.ok(shots.some(s => s.side < -.8));
    send('SpeechCancel', 'new');
    const count = shots.length;
    await f.seconds(1);
    assert.equal(shots.length, count);
});

test('every localized story pose has a distinct quiet beat and leaves the camera and mouth alone', () => {
    const poses = new Set();
    for (let day = 1; day <= 15; day++) {
        const bank = JSON.parse(read('static/tutorial/icebreaker/episodes/' + String(day).padStart(2, '0') + '.json'));
        for (const language of Object.values(bank)) for (const route of Object.values(language)) {
            for (const row of Object.values(route)) poses.add(row.pose);
        }
    }
    const { c, frame, view } = scene();
    const profiles = new Set();
    let turn = 0;
    for (const pose of poses) {
        const id = 'icebreaker-tts-' + (++turn);
        const start = view.time;
        assert.equal(c.playStoryReaction(pose, () => true, id), true, pose);
        const beats = [];
        for (const at of [.31,.56,1.02,1.83]) {
            frame(start + at, {id:null, audio:null});
            const {beat, voiced} = view.cue;
            assert.equal(voiced, false);
            assert.ok(Object.values(beat).every(Number.isFinite));
            assert.ok(Math.max(Math.abs(beat.headX), Math.abs(beat.headY), Math.abs(beat.tilt)) <= 9);
            assert.equal(beat.mouthOpen, undefined);
            beats.push(beat);
        }
        assert.ok(beats[0].look > .9 && beats.at(-1).look < .03);
        profiles.add(JSON.stringify(beats));
        frame(start + 1.95, {id:null, audio:null});
        assert.equal(c.reserves(null), false);
        assert.equal(c.playStoryReaction(pose, () => true, id), false, 'same bubble twice');
    }
    assert.equal(profiles.size,11);
    assert.equal(view.frames,0);
});

test('a fast story choice replaces only a retired line and never silences the next ordinary chat', () => {
    const { c, frame, view, plan, im } = scene();
    let old = true;
    assert.equal(c.playStoryReaction('unknown', () => true, 'x'), false);
    assert.equal(c.playStoryReaction('blush', () => { throw Error('unmounted'); }, 'x'), false);
    assert.equal(c.playStoryReaction('ask', () => old, 'old'), true);
    frame(.17, {id:null});
    assert.equal(c.playStoryReaction('blush', () => true, 'next'), false);
    old = false;
    assert.equal(c.playStoryReaction('blush', () => true, 'next'), true);
    frame(1.1, {id:'project-tts'});
    assert.ok(view.cue.beat.flush > .78);
    assert.equal(view.cue.voiced,true);
    assert.equal(view.camera,null);
    plan('（凑近一点）你看。');
    assert.equal(c.playStoryReaction('lean', () => true, 'late'), false);
    frame(1.24);
    assert.ok(view.camera, 'the story spent no daily gesture cooldown');
    c.stop();
    let alive = true;
    c.end('A');
    assert.ok(c.playStoryReaction('nod', () => alive, 'third'));
    c.update(null, null, null);
    alive = false;
    view.cue = null;
    im.emit('beforeModelUpdate');
    assert.equal(view.cue,null, 'ownership can end between the clock tick and Cubism draw');
    assert.equal(c.reserves(null),false);
});

test('story reactions respect the current settings, composer input, motion ownership and teardown', () => {
    const { c, frame, ui, host, view } = scene();
    const play = key => c.playStoryReaction('peek', () => true, key);
    for (const [o, field, veto] of [[ui,'available',false],[ui,'theater',true],[ui,'overlay',true],
        [ui,'enabled',false],[ui.reduce,'matches',true],[host.document,'hidden',true]]) {
        const previous = o[field];
        o[field] = veto;
        assert.equal(play('a'),false, field);
        o[field] = previous;
    }
    assert.ok(play('a'));
    frame(.4, {id:null});
    c.typing(false);
    assert.equal(c.reserves(null), false);
    assert.ok(play('b'));
    ui.reduce.matches = true;
    ui.reduce.dispatchEvent(new Event('change'));
    assert.equal(c.reserves(null), false);
    ui.reduce.matches = false;
    c.destroy();
    assert.equal(play('c'), false);
    assert.equal(view.frames, 0);
});

test('the actual bridge keeps its own story speech handover, honors a newer cancellation and writes only one frame', async t => {
    const {f, shots, send} = await bridgeScene(t);
    const play = f.ctx.NekoFaceBridge.playStoryReaction;
    const key = 'icebreaker-tts-1760000000000-abc123';
    assert.equal(play('listen', () => true, key), true);
    send('SpeechCancel', 'prior', {source:'user_activity', icebreakerRequestId:key});
    send('SpeechCancel', 'prior', {source:'clear_audio_queue_without_decoder_reset', icebreakerRequestId:key});
    send('SpeechStart', 'local');
    const tilt = [], mouth = [];
    f.model.internalModel.on('beforeModelUpdate', () => {
        tilt.push(f.value('ParamAngleZ'));
        mouth.push(f.value('ParamMouthOpenY'));
    });
    const token = {};
    assert.ok(f.m.beginLipSync(token));
    f.m.setMouth(.52,token);
    await f.seconds(1.1);
    assert.ok(tilt.some(n => Math.abs(n) > 2));
    assert.ok(mouth.some(n => n > .5));
    assert.equal(f.m.hasActiveLipSync(), true);
    assert.equal(f.B.speaking,true);
    assert.equal(f.B.speakTurn,'local');
    assert.equal(shots.length,0);
    assert.equal(f.B.presence.reserves(null),true);
    send('SpeechCancel', 'local', {source:'user_activity', icebreakerRequestId:key + '-other'});
    assert.equal(f.B.presence.reserves(null),false);
    assert.equal(f.m.hasActiveLipSync(),true);
    f.m.endLipSync(token);
    f.ctx.NekoFaceBridge.detach();
    assert.equal(play('listen', () => true, 'late'),false);
});

test('a confirmed invitation can lean in once and yields immediately to a newer icebreaker node', async t => {
    const { f, shots, send } = await bridgeScene(t);
    const react = f.ctx.NekoFaceBridge.playIcebreakerReaction;
    let valid = true;
    assert.equal(react('other', () => true), false);
    assert.equal(react('invite'), false);
    assert.equal(react('invite', () => false), false);
    assert.equal(react('invite', () => { throw Error('unmounted'); }), false);
    assert.equal(react('invite', () => valid), true);
    assert.equal(react('cushion', () => true), false);
    // The local bubble has no mirrored chat delta.
    send('SpeechStart', 'local');
    await f.seconds(1.35);
    assert.ok(shots.some(s => s.near > .8));
    const before = shots.length;
    valid = false;
    await f.frames(3);
    assert.equal(shots.length, before);
    assert.equal(f.B.presence.reserves('local'), false);
    send('SpeechEnd', 'local');
    await f.seconds(5);
    assert.equal(react('cushion', () => true), true);
    await f.seconds(1.6);
    const beat = shots.slice(before);
    assert.ok(beat.some(s => s.bob > .7 && s.side < 0));
    assert.ok(beat.some(s => s.bob > .6 && s.side > 0));
    assert.ok(beat.some(s => s.bob < -.3));
    send('SpeechCancel', 'local');
    assert.equal(f.B.presence.reserves(), false);
});

test('only the new line’s own audio takeover leaves its already accepted gesture intact', async t => {
    const { f, shots, send } = await bridgeScene(t);
    const key = 'icebreaker-tts-1760000000000-abc123';
    const play = f.ctx.NekoFaceBridge.playIcebreakerReaction;
    let current = true;
    assert.equal(play('cushion', () => current, key), true);
    send('SpeechCancel', 'prior', { source: 'user_activity', icebreakerRequestId: key });
    send('SpeechCancel', 'prior', { source: 'clear_audio_queue_without_decoder_reset', icebreakerRequestId: key });
    await f.seconds(.7);
    assert.ok(shots.some(shot => shot.bob > .62));
    const before = shots.length;
    send('SpeechCancel', null, { source: 'user_activity_delayed', icebreakerRequestId: key });
    await f.seconds(.5);
    assert.ok(shots.slice(before).some(shot => shot.bob > .59));
    current = false;
    send('SpeechCancel', null, { source: 'user_activity', icebreakerRequestId: key });
    assert.equal(f.B.presence.reserves(), false);
    for (const [source, icebreakerRequestId] of [
        ['user_activity', undefined], ['user_activity', key + '-old'], ['character_switch', key],
        ['clear_audio_queue_without_decoder_reset', null], ['socket_close', key],
    ]) {
        await f.seconds(6);
        assert.equal(play('invite', () => true, key), true);
        send('SpeechCancel', 'old', { source, icebreakerRequestId });
        assert.equal(f.B.presence.reserves(), false, source);
    }
});

test('a confirmed icebreaker obeys user settings and stops when ordinary chat takes over', () => {
    const { c, plan, ui, frame, view } = scene();
    ui.enabled = false;
    assert.equal(c.playIcebreakerReaction('cushion', () => true), false);
    ui.enabled = true;
    assert.equal(c.playIcebreakerReaction('cushion', () => true), true);
    frame(.4, { id: null });
    assert.equal(view.expression, 'cushion');
    plan('今天有点冷。');
    frame(.55);
    assert.equal(view.camera, null);
    assert.equal(view.expression, null);
});

test('the theater taking the pose lock interrupts speech without replaying the old gesture on return', async t => {
    const { f, shots, send, delta } = await bridgeScene(t);
    send('TurnStart', 'A');
    delta('A', '我在听。');
    send('SpeechStart', 'A');
    await f.seconds(.8);
    assert.ok(shots.some(s => s.near > .25));
    const count = shots.length;
    f.ctx.nekoGalStage = { state: () => ({ began: true }) };
    await f.frames(2);
    assert.equal(f.bridge._hostBusy(), 'theater');
    assert.equal(f.B.presence.reserves('A'), false);
    delete f.ctx.nekoGalStage;
    await f.seconds(3);
    assert.ok(f.B.session, 'the face engine reacquires the model');
    assert.equal(shots.length, count);
});
