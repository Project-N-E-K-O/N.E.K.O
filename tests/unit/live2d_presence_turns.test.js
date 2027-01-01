'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { read } = require('./fixtures/live2d_runtime_fixture.cjs');
const { createFaceFixture } = require('./fixtures/live2d_face_fixture.cjs');

async function scene(t) {
    const f = await createFaceFixture();
    t.after(() => f.release());
    f.setRandom(() => .5);
    f.ctx.NekoFaceBridge.detach();
    f.m._isModelReadyForInteraction = true;
    f.ctx.NekoSettingsStore = { get: key => key === 'disableTts' ? true : undefined };
    for (const name of ['neko-everyday', 'neko-presence']) {
        vm.runInContext(read('static/live2d/face/' + name + '.js'), f.ctx);
    }
    const shots = [];
    f.ctx.NekoLive2DPresenceMotion = {
        create: () => ({ apply(shot) { shots.push(shot); return true; }, reset() {}, destroy() {} }),
    };
    await f.bridge._attachNow(f.m, f.model, '');
    await f.frame();
    const send = (name, turnId, detail) => f.bridge['_on' + name]({ detail: { turnId, ...detail } });
    function turn(id, text, origin = 'chat') {
        send('TurnStart', id);
        send('Text', id, { origin, text, isNewMessage: true });
        send('TurnEnd', id);
    }
    return { f, shots, send, turn };
}

function startup(f) {
    let preference;
    f.ctx.NekoSettingsStore = { get: key => key === 'disableTts' ? preference : undefined };
    const played = [];
    const speak = f.B.face.speak.bind(f.B.face);
    f.B.face.speak = (...args) => {
        played.push([f.B.speakTurn, !!f.B.textOnly]);
        return speak(...args);
    };
    return { played, mute() { preference = true; } };
}

test('a muted startup reply uses the original 1.5 s deadline even when settings arrive after turn-end', async t => {
    const { f, shots, turn } = await scene(t);
    const { played, mute } = startup(f);
    turn('A', '（凑近）听好啦。');
    await f.seconds(.2);
    mute();
    await f.seconds(1.2);
    assert.deepEqual(played, []);
    await f.seconds(.2);
    assert.deepEqual(played, [['A', true]]);
    await f.seconds(.6);
    assert.ok(shots.length > 0);
    await f.frame(20000);
    assert.deepEqual(played, [['A', true]]);
});

test('only the uncancelled muted successor starts when the startup request resolves', async t => {
    const { f, send, turn } = await scene(t);
    const { played, mute } = startup(f);
    turn('A', '不用了。');
    await f.seconds(.2);
    send('SpeechCancel', 'A', { source: 'user_activity' });
    turn('B', '下一句。');
    mute();
    await f.seconds(1.4);
    assert.deepEqual(played, []);
    await f.seconds(.2);
    assert.deepEqual(played, [['B', true]]);
    await f.frame(20000);
    assert.deepEqual(played, [['B', true]]);
});

test('startup mute cannot restart speech that arrived first', async t => {
    const { f, send, turn } = await scene(t);
    const { played, mute } = startup(f);
    turn('A', '我在说话。');
    await f.seconds(.2);
    send('SpeechStart', 'A');
    mute();
    await f.seconds(2);
    assert.deepEqual(played, [['A', false]]);
    send('SpeechEnd', 'A');
    await f.frame(20000);
    assert.deepEqual(played, [['A', false]]);
});

test('a cold native call keeps its full speech window when the text preference arrives', async t => {
    const { f, turn } = await scene(t);
    const { played, mute } = startup(f);
    f.ctx.appState = { isRecording: true };
    turn('A', '晚点再说。');
    await f.seconds(.2);
    mute();
    await f.frame(19700);
    assert.deepEqual(played, []);
    await f.frame(150);
    assert.deepEqual(played, [['A', true]]);
});

test('a proactive bubble retires the finished turn’s gesture before its own audio', async t => {
    const { f, shots, send, turn } = await scene(t);
    turn('A', '我往左挪一下。');
    send('SpeechStart', 'A');
    await f.seconds(1.2);
    send('SpeechEnd', 'A');
    assert.ok(shots.at(-1).side < -.8);
    turn('B', '我往右挪一下。', 'proactive');
    const at = shots.length;
    await f.seconds(2);
    assert.equal(shots.length, at);
});

test('a superseded muted turn can finish its face timeline without starting a late camera move', async t => {
    const { f, shots, turn } = await scene(t);
    turn('A', '我往左挪一下。');
    await f.seconds(.55);
    turn('B', '下一段。', 'proactive');
    await f.seconds(4);
    assert.equal(shots.length, 0);
});

test('a same-turn continuation and new text leave the audible turn alone until speech ends', async t => {
    const { f, shots, send, turn } = await scene(t);
    turn('A', '我往左挪一下。');
    send('SpeechStart', 'A');
    await f.seconds(.4);
    send('TurnStart', 'A');
    send('Text', 'A', { origin: 'chat', text: '这样呢？', isNewMessage: true });
    turn('B', '下一段。');
    await f.seconds(.7);
    assert.equal(f.B.speakTurn, 'A');
    assert.ok(shots.at(-1).side < -.8);
    send('SpeechEnd', 'A');
    const at = shots.length;
    await f.seconds(.3);
    assert.equal(shots.length, at);
    send('SpeechStart', 'B');
    assert.equal(f.B.tl.cur.text, '下一段。');
});

test('a late cancel for A leaves B’s audio, partial text and camera intact', async t => {
    const { f, shots, send, turn } = await scene(t);
    turn('A', '先这样。');
    send('SpeechStart', 'A');
    send('SpeechEnd', 'A');
    turn('B', '我往左挪一下。');
    send('SpeechStart', 'B');
    send('Text', 'B', { origin: 'chat', text: '下一' });
    await f.seconds(.4);
    send('SpeechCancel', 'A', { source: 'stuck_speaking_fallback' });
    await f.seconds(.7);
    assert.equal(f.B.speakTurn, 'B');
    assert.equal(f.B.buf, '下一');
    assert.ok(shots.at(-1).side < -.8);
});

test('cancelling the audible turn preserves the queued successor and its muted fallback', async t => {
    const { f, shots, send, turn } = await scene(t);
    turn('A', '先这样。');
    send('SpeechStart', 'A');
    turn('B', '我往右挪一下。');
    await f.seconds(1.7);
    send('SpeechCancel', 'A');
    await f.seconds(1.2);
    assert.equal(f.B.speakTurn, 'B');
    assert.ok(shots.at(-1).side > .8);
});

test('discarding queued B cannot stop A or resurrect B in the fallback timer', async t => {
    const { f, shots, send, turn } = await scene(t);
    turn('A', '先这样。');
    send('SpeechStart', 'A');
    turn('B', '我往右挪一下。');
    send('SpeechCancel', 'B', { source: 'response_discarded' });
    assert.equal(f.B.speakTurn, 'A');
    send('SpeechEnd', 'A');
    await f.seconds(3);
    assert.equal(f.B.speakTurn, null);
    assert.equal(shots.length, 0);
});

test('a speech generation can be replaced within one turn; a global interruption still wins', async t => {
    const { f, send, turn } = await scene(t);
    turn('A', '先这样。');
    send('SpeechStart', 'A', { speechId: 'old' });
    const current = f.B.tl.cur;
    send('SpeechStart', 'A', { speechId: 'new' });
    assert.equal(f.B.tl.cur, current);
    send('SpeechCancel', 'A', { speechId: 'old' });
    send('SpeechEnd', 'A', { speechId: 'old' });
    assert.equal(f.B.speakTurn, 'A');
    send('SpeechCancel', null, { speechId: 'new' });
    assert.equal(f.B.speakTurn, null);
    turn('B', '轮到我了。');
    send('SpeechStart', 'B');
    turn('C', '下一句。');
    send('SpeechCancel', 'A', { source: 'user_activity' });
    await f.seconds(3);
    assert.equal(f.B.speakTurn, null);
    assert.equal(f.B.queues.size, 0);
});

test('a late turn-end never cuts a new partial sentence in two', async t => {
    const { f, send } = await scene(t);
    send('TurnStart', 'A');
    send('Text', 'A', { origin: 'chat', text: '先这样。' });
    send('TurnStart', 'B');
    send('Text', 'B', { origin: 'chat', text: '我在' });
    send('TurnEnd', 'A');
    send('Text', 'B', { origin: 'chat', text: '听。' });
    send('TurnEnd', 'B');
    send('SpeechStart', 'B');
    assert.equal(f.B.tl.cur.text, '我在听。');
    send('TurnEnd', 'A');
    assert.equal(f.B.endedTurn, 'B');
});

test('late audio and text from the cancelled turn cannot displace its successor', async t => {
    const { f, send, turn } = await scene(t);
    turn('A', '先这样。');
    turn('B', '轮到我了。');
    send('SpeechStart', 'B');
    send('SpeechCancel', 'A');
    send('Text', 'A', { origin: 'chat', text: '旧的一句。' });
    send('SpeechStart', 'A');
    send('TurnEnd', 'A');
    assert.equal(f.B.turnId, 'B');
    assert.equal(f.B.speakTurn, 'B');
    assert.equal(f.B.tl.cur.text, '轮到我了。');
    send('SpeechEnd', 'B');
    turn('A', '新的开头。');
    send('SpeechStart', 'A');
    assert.equal(f.B.tl.cur.text, '新的开头。');
});

// Mirror an untouched bundled group or a deliberate mapping into a different
// group. Use the same real SDK motion and clock for both cases.
async function neutralBinding(f, custom = false) {
    f.native.definitions.neutral = [{ File: 'neutral.motion3.json' }];
    f.native.motionGroups.neutral = [await f.native.loadMotion('happy', 0)];
    const files = custom ? ['happy.motion3.json'] : ['neutral.motion3.json'];
    f.native.settings.json.EmotionMapping = f.m.emotionMapping = { motions: { neutral: files } };
}

test('the previous random neutral gives way on the first frame and the arm eases back', async t => {
    const { f, shots, turn, send } = await scene(t);
    await neutralBinding(f);
    send('TurnStart', 'A');
    assert.equal(await f.bridge._emotionMotion(f.m, 'neutral', false, 'A'), true);
    await f.seconds(.35);
    assert.equal(f.playing(), 'neutral');
    turn('B', '（慢慢靠近）那……草莓能分我一半吗？');
    assert.equal(f.B.presence.reserves('B'), true);
    assert.equal(f.playing(), 'neutral', 'a reservation is read-only');
    send('SpeechStart', 'B');
    await f.frame();
    assert.equal(f.playing(), null);
    assert.equal(shots.length, 1);
    assert.equal(f.B.speakTurn, 'B');
    assert.ok(f.offset('ParamArmLA01') > 11, 'no abrupt reset on takeover');
    await f.seconds(1.3);
    assert.ok(shots.some(s => s.near > .85));
    assert.ok(f.offset('ParamArmLA01') < .01);
    assert.equal(f.starts.length, 1);
});

test('only a measured softer phrase can interrupt the same turn’s automatic motion', async t => {
    const { f, shots, turn, send } = await scene(t);
    let level = .10;
    f.ctx.appState = { globalAnalyser: {
        fftSize: 2048, context: { sampleRate: 48000 },
        getFloatTimeDomainData(buf) {
            for (let i = 0; i < buf.length; i++) buf[i] = level * Math.sin(2 * Math.PI * 240 * i / 48000);
        },
    } };
    turn('A', '别擦……我还想再看一会儿。');
    send('SpeechStart', 'A');
    await f.frames(2);
    const applied = f.m.setEmotion('happy');
    send('Emotion', 'A', { emotion: 'happy' });
    await applied;
    await f.seconds(.65);
    assert.equal(f.playing(), 'happy');
    level = 0;
    await f.seconds(.70);
    assert.equal(f.playing(), 'happy');
    assert.equal(shots.length, 0);
    level = .035;
    await f.seconds(.08);
    assert.equal(f.playing(), 'happy', 'a soft onset alone must not claim the motion slot');
    assert.equal(shots.length, 0);
    await f.seconds(.16);
    assert.equal(f.playing(), null);
    assert.equal(f.B.speakTurn, 'A');
    await f.seconds(1.2);
    assert.ok(shots.some(s => s.near > .85));
    assert.equal(f.starts.length, 1);
});

for (const mode of ['custom neutral', 'negative', 'forced', 'host', 'overlay']) {
    test(mode + ' retains the motion slot and never queues a delayed approach', async t => {
        const { f, shots, send, turn } = await scene(t);
        const group = mode === 'negative' ? 'sad' : 'happy';
        send('TurnStart', 'A');
        if (mode === 'custom neutral') {
            await neutralBinding(f, true);
            turn('B', '我靠近一点。');
            assert.equal(f.B.presence.reserves('B'), true);
            assert.equal(await f.bridge._emotionMotion(f.m, 'neutral', false, 'B'), true);
        } else {
            const started = mode === 'host' ? f.m.setEmotion(group) :
                f.bridge._emotionMotion(f.m, group, mode === 'forced', 'A');
            assert.equal(await started, true);
            await f.seconds(.3);
            turn('B', '我靠近一点。');
        }
        if (mode === 'overlay') f.ctx.AvatarPopupUI = { hasVisibleOverlay: () => true };
        send('SpeechStart', 'B');
        await f.seconds(.35);
        assert.equal(f.playing(), group);
        f.ctx.AvatarPopupUI = null;
        await f.seconds(3);
        assert.equal(shots.length, 0);
        assert.equal(f.B.speakTurn, 'B');
    });
}

test('default neutral cannot reclaim a reserved gesture, including on the next beat', async t => {
    const { f, shots, turn, send } = await scene(t);
    await neutralBinding(f);
    turn('B', '我靠近一点。');
    assert.equal(f.bridge._emotionMotion(f.m, 'neutral', false, 'B'), null);
    send('SpeechStart', 'B');
    await f.frames(4);
    assert.equal(f.bridge._emotionMotion(f.m, 'neutral', false, 'B'), null);
    await f.seconds(1.3);
    assert.ok(shots.some(s => s.near > .5));
    assert.equal(f.starts.length, 0);
});

for (const phase of ['load', 'start']) {
    test('a pending random motion yields during ' + phase + ' and never resurfaces', async t => {
        const { f, shots, turn, send } = await scene(t);
        const load = f.native.loadMotion;
        let calls = 0, resume;
        const gate = new Promise(resolve => { resume = resolve; });
        f.native.loadMotion = async (...args) => {
            if (++calls === (phase === 'load' ? 1 : 2)) await gate;
            return load.apply(f.native, args);
        };
        turn('A', '先这样。');
        const started = f.bridge._emotionMotion(f.m, 'happy', false, 'A');
        await f.tick();
        assert.equal(f.B.own.phase, phase);
        turn('B', '（慢慢靠近）草莓能分我一半吗？');
        send('SpeechStart', 'B');
        await f.frame();
        assert.equal(shots.length, 1);
        resume();
        assert.equal(await started, false);
        await f.seconds(1.25);
        assert.ok(shots.some(s => s.near > .85));
        assert.equal(f.starts.length, 0);
        assert.equal(f.native.state.reservePriority, 0);
    });
}

// Use the face engine's normal symbol path with a deterministic author
// profile. The fixture's arm channel stands in for a binary hand layer.
function authorProfile(f) {
    const face = f.B.face;
    const hand = { id: 'ParamArmRA01', i: f.core.getParameterIndex('ParamArmRA01'), min: 0, max: 1, def: 0 };
    face.P.s_heartHands = hand;
    const adapter = require('../../static/live2d/face/neko-face-adapter.js');
    const src = { params: [{ id: hand.id, name: '【开关】比心' }], physics: [], expressions: [],
        motions: [{ group: 'happy', max: { [hand.id]: 1 } }] };
    face.prof = adapter.analyzeStatic(src);
    face.prof.author = adapter.mineAuthor(src, face.prof);
    return face;
}

function voicedFrames(f) {
    const tone = Float32Array.from({ length: 2048 }, (_, i) => .1 * Math.sin(2 * Math.PI * 240 * i / 48000));
    f.ctx.appState = { globalAnalyser: {
        fftSize: tone.length, context: { sampleRate: 48000 },
        getFloatTimeDomainData: buf => buf.set(tone),
    } };
}

for (const origin of ['chat', 'proactive']) {
    test(origin + ' uses the ordinary author combo only outside a voiced close-up', async t => {
        const { f, shots, turn, send } = await scene(t);
        const face = authorProfile(f);
        voicedFrames(f);
        turn('A', '嗯？叫我呀？', origin);
        send('SpeechStart', 'A');
        await f.frames(4);
        const mood = f.m.setEmotion('happy');
        send('Emotion', 'A', { emotion: 'happy' });
        await mood;
        await f.seconds(1.55);
        assert.equal(f.B.tl.cur.text, '叫我呀？');
        assert.ok(face.plan.dims.joy >= .65);
        send('SpeechEnd', 'A');
        let seen = false;
        for (let i = 0; i < 125; i++) {
            await f.frame();
            if (face._symOut.heartHands) seen = true;
        }
        assert.equal(shots.some(s => s.near > .65), origin === 'chat');
        assert.equal(seen, origin === 'proactive');
    });
}

test('an explicit plan protects its peak and linger without spending the gesture or overriding bindings', async t => {
    const { f, shots, turn, send } = await scene(t);
    const face = authorProfile(f);
    const mapped = { name: 'heart', emo: 'happy', mapped: true, ps: [] };
    turn('A', '（凑近）听好啦。');
    face._bigExprCue({ joy: .9 }, .2, {});
    face._linger('happy');
    assert.equal(face.symPop.length, 0);
    assert.equal(face.bigLast, -99);
    assert.equal(shots.length, 0);
    face.bigExps = [{ ...mapped, mapped: false, emo: 'joy', deg: .7 }];
    face._linger('happy');
    assert.equal(face.bigOn, null);
    face.mapExps.happy = [mapped];
    face._bigExprCue({ joy: .9 }, .2, {});
    assert.equal(face.bigOn.X, mapped);
    send('SpeechStart', 'A');
    await f.seconds(1.25);
    assert.ok(shots.some(s => s.near > .85));
    assert.equal(face.bigOn.X, mapped);
    face.bigOn = null;
    face.bigLast = -99;
    send('SpeechEnd', 'A');
    face._linger('happy');
    assert.equal(face.bigOn.X, mapped);
});

test('a later gesture drops automatic symbols while keeping an independent tap', async t => {
    const { f, turn, send } = await scene(t);
    const face = authorProfile(f);
    face._linger('happy');
    face._popCombo(['heartHands'], null, 2, {});
    assert.equal(face.symPop.length, 2);
    turn('A', '（凑近）听好啦。');
    send('SpeechStart', 'A');
    await f.frames(3);
    assert.equal(face.symPop.length, 1);
    assert.equal(face.symPop[0].name, 'heartHands');
    assert.equal(face.symPop[0].h, 2);
});

test('an icebreaker reserve cannot silence automatic author expressions', async t => {
    const { f, send } = await scene(t);
    const face = authorProfile(f);
    send('TurnStart', 'local');
    assert.equal(f.ctx.NekoFaceBridge.playIcebreakerReaction('invite', () => true), true);
    face._linger('happy');
    assert.ok(face.symPop.some(p => p.name === 'heartHands'));
});

test('ordinary chat keeps its automatic peaks, but a scheduled combo rechecks ownership', async t => {
    const { f, turn, send } = await scene(t);
    const face = authorProfile(f);
    turn('A', '嗯？叫我呀？');
    send('SpeechStart', 'A');
    face._bigExprCue({ joy: .75 }, .6, {});
    assert.ok(face.cues.some(c => !c.done && c.author), 'the expression is queued until the voiced beat');
    assert.equal(face.bigLast, -99);
    voicedFrames(f);
    await f.seconds(.9);
    assert.ok(f.B.presence.reserves('A'));
    assert.equal(face.symPop.some(p => p.name === 'heartHands'), false);
    send('SpeechEnd', 'A');
    turn('B', '今天天气真好。');
    assert.equal(face.bigLast, -99, 'a cancelled cue did not spend the cooldown');
    face._linger('happy');
    assert.ok(face.symPop.some(p => p.name === 'heartHands'));
});

test('an automatic expression file that yields before its first frame leaves the previous cooldown intact', async t => {
    const { f, turn, send } = await scene(t);
    const face = f.B.face;
    face.bigExps = [{ name: 'smile', emo: 'joy', deg: .7, ps: [] }];
    turn('A', '嗯？叫我呀？');
    send('SpeechStart', 'A');
    const before = face.bigLast;
    face._bigExprCue({ joy: .75 }, 1.3, {});
    assert.equal(face.bigOn.X.name, 'smile');
    voicedFrames(f);
    await f.seconds(.9);
    assert.ok(f.B.presence.reserves('A'));
    assert.equal(face.bigOn, null);
    assert.equal(face.bigLast, before);
    send('SpeechEnd', 'A');
    turn('B', '今天天气真好。');
    face._linger('happy');
    assert.equal(face.bigOn.X.name, 'smile');
    await f.seconds(.4);
    const started = face.bigLast;
    face.yieldAutoExpression();
    assert.equal(face.bigLast, started, 'an expression that already appeared still counts');
});

test('a scheduled author combo spends its cooldown only when it plays, once', async t => {
    const { f, turn, send } = await scene(t);
    const face = authorProfile(f);
    turn('A', '今天天气真好。');
    send('SpeechStart', 'A');
    face._bigExprCue({ joy: .75 }, .6, {});
    face._bigExprCue({ joy: .75 }, .7, {});
    assert.equal(face.bigLast, -99);
    await f.seconds(.8);
    assert.ok(face.bigLast > 0);
    assert.equal(face.symPop.filter(p => p.name === 'heartHands').length, 1);
    face._linger('happy');
    assert.equal(face.symPop.filter(p => p.name === 'heartHands').length, 1);
});
