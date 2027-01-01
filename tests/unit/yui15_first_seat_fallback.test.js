'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');

const dir = join(__dirname, '../../static/tutorial/icebreaker');
const scripts = require(join(dir, 'icebreaker_scripts.json'));
const locale = lang => require(join(dir, 'locales', lang + '.json'));
const modules = ['free-text-runtime.js', 'new-user-icebreaker.js'].map(filename =>
    new vm.Script(readFileSync(join(dir, filename), 'utf8'), { filename }));

async function firstMeeting(lang, interpret) {
    const lines = require(join(dir, '../yui15/dialogue', lang + '.json'));
    const prompts = [], messages = [], calls = [], clips = [], offers = [];
    const store = new Map();
    const page = Object.assign(new EventTarget(), {
        document: { visibilityState: 'visible', querySelector: () => null, getElementById: () => null,
            addEventListener() {}, removeEventListener() {} },
        localStorage: { getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: k => store.delete(k) },
        location: { pathname: '/' }, i18next: { language: lang }, lanlan_config: { lanlan_name: 'Yui' },
        nekoLocalMutationSecurity: { getMutationHeaders: async () => ({ 'X-CSRF-Token': 'fixture' }) },
        reactChatWindowHost: {
            isMounted: () => true, openWindow() {}, clearIcebreakerChoicePrompt() {},
            appendMessage: async m => { messages.push(m); return m; },
            setIcebreakerChoicePrompt: p => prompts.push(p)
        },
        NekoYui15: {
            prepareSeat: async () => true, getLine: id => lines['0-' + id],
            playSeat: async id => { clips.push(id); return true; }
        },
        setTimeout: fn => setImmediate(fn), clearTimeout: clearImmediate, CustomEvent
    });
    page.addEventListener('neko:yui15-candy-chat', e => offers.push(e.detail));
    async function fetch(url, req) {
        const reply = data => ({ ok: true, json: async () => data });
        if (url.endsWith('icebreaker_scripts.json')) return reply(scripts);
        if (url.endsWith('/locales/' + lang + '.json')) return reply(locale(lang));
        const route = url.replace('/api/icebreaker/', '');
        calls.push({ route, body: JSON.parse(req.body) });
        return reply(route === 'free-text/interpret' ? interpret() : { ok: true });
    }
    const context = vm.createContext({ window: page, document: page.document, CustomEvent, AbortController, fetch,
        setTimeout: page.setTimeout, clearTimeout: page.clearTimeout, console: { log() {}, warn() {}, error() {} } });
    for (const script of modules) script.runInContext(context);
    assert.equal(await page.newUserIcebreaker.startFromEndState({ day: 1, ended: true, outcome: 'complete' }), true);
    const session = page.newUserIcebreaker.getActiveSession;
    const send = async detail => {
        const event = detail.text ? 'neko:icebreaker-free-text-submitted' : 'neko:icebreaker-choice-selected';
        page.dispatchEvent(new CustomEvent(event, { detail: { ...detail, sessionId: session().sessionId } }));
        // Drain the mocked host and speech timers without waiting for real playback.
        for (let i = 0; i < 10 && (session()?.freeTextInFlight || session()?.choiceInFlight); i++) {
            await new Promise(resolve => setImmediate(resolve));
        }
    };
    return { session, send, prompts, messages, clips, offers,
        bodies: route => calls.filter(c => c.route === route).map(c => c.body),
        completed: () => page.NekoNewUserIcebreakerState.hasCompletedDay(1) };
}

test('all eight languages supply both first-seat fallback lines', () => {
    const { redirectKey, releaseKey } = scripts.firstSeat.fallback;
    for (const lang of ['zh-CN', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt']) {
        const copy = locale(lang);
        assert.ok(copy[redirectKey]?.trim(), lang + ' redirect');
        assert.ok(copy[releaseKey]?.trim(), lang + ' release');
        assert.notEqual(copy[redirectKey], copy[releaseKey], lang);
    }
});

for (const [lang, reason, input] of [
    ['zh-CN', 'free_text_interpreter_failed', '我有个新点子'],
    ['en', 'llm_api_not_configured', 'I have another idea']
]) {
    test(lang + ' retries each candy question once, then releases without inventing a discovery', async () => {
        const f = await firstMeeting(lang, () => ({ ok: false, reason }));
        const { redirectKey, releaseKey } = scripts.firstSeat.fallback;
        const copy = locale(lang);
        for (const node of ['seat-1601', 'seat-1604']) {
            if (node === 'seat-1604') await f.send({ choice: 'A' });
            const before = f.prompts.at(-1);
            await f.send({ text: input, requestId: node });
            const reply = f.messages.at(-1);
            assert.equal(reply.role, 'assistant');
            assert.equal(reply.blocks[0].text, copy[redirectKey]);
            assert.equal(reply.icebreaker.fallback, 'respond_and_keep_options');
            assert.equal(f.session().nodeId, node);
            const retry = f.prompts.at(-1);
            assert.notEqual(retry, before);
            assert.equal(retry.seatStage, 'question');
            assert.equal(retry.options.length, 2);
            assert.deepEqual(retry.options, before.options);
            assert.equal(f.completed(), false);
        }
        await f.send({ text: input, requestId: 'retry' });
        assert.deepEqual(f.bodies('free-text/interpret').map(b => [b.node_id, b.free_text_derail_streak]),
            [['seat-1601', 0], ['seat-1604', 0], ['seat-1604', 1]]);
        assert.equal(f.messages.at(-1).blocks[0].text, copy[releaseKey]);
        assert.equal(f.messages.at(-1).icebreaker.fallback, 'release');
        assert.deepEqual(f.bodies('speak').map(b => b.line), [copy[redirectKey], copy[redirectKey], copy[releaseKey]]);
        assert.deepEqual(f.bodies('route/end').map(b => b.reason), ['icebreaker_free_text_release']);
        assert.deepEqual(f.clips, [1601, 1602, 1604]);
        assert.deepEqual(f.offers, []);
        assert.equal(f.session(), null);
        assert.equal(f.completed(), true);
    });
}

for (const kind of ['unavailable', 'soft_derail', 'release']) {
    test('the last hiding reply reaches ordinary chat once and before the farewell on ' + kind, async () => {
        const f = await firstMeeting('zh-CN', () => {
            if (kind === 'unavailable') return { ok: false, reason: 'llm_api_not_configured' };
            if (kind === 'release') return { ok: true, action: 'release', topic_state: 'hard_exit' };
            return { ok: true, action: 'respond_and_keep_options', topic_state: 'soft_derail', reply: '再说一次？' };
        });
        await f.send({ choice: 'A' });
        const hidden = '再猜一次。';
        if (kind !== 'release') await f.send({ text: hidden, requestId: 'first' });
        const last = '我今天有点难过，能聊聊吗？';
        await f.send({ text: last, requestId: 'last' });
        const context = f.bodies('context');
        assert.equal(context.some(b => b.text === hidden), false);
        assert.equal(context.filter(b => b.role === 'user' && b.text === last).length, 1);
        assert.deepEqual(context.slice(-2).map(b => [b.role, b.text, b.request_id]), [
            ['user', last, 'last'],
            ['assistant', locale('zh-CN')[scripts.firstSeat.fallback.releaseKey], 'last'],
        ]);
        assert.equal(f.session(), null);
        assert.deepEqual(f.offers, []);
    });
}

test('an explicit exit without a generated reply uses the release line immediately', async () => {
    const f = await firstMeeting('en', () => ({ ok: true, action: 'release', topic_state: 'hard_exit', reply: '' }));
    await f.send({ text: 'Can we talk about something else?' });
    assert.equal(f.messages.at(-1).blocks[0].text, locale('en')[scripts.firstSeat.fallback.releaseKey]);
    assert.deepEqual(f.clips, [1601]);
    assert.equal(f.session(), null);
    assert.equal(f.completed(), true);
});

test('a failed interpreter request cannot trap the player at the invitation', async () => {
    const f = await firstMeeting('zh-CN', () => { throw new TypeError('offline'); });
    await f.send({ text: '可以换个游戏吗？', requestId: 'one' });
    await f.send({ text: '先说点别的吧。', requestId: 'two' });
    assert.deepEqual(f.bodies('free-text/interpret').map(b => b.free_text_derail_streak), [0, 1]);
    assert.equal(f.messages.at(-1).blocks[0].text, locale('zh-CN')[scripts.firstSeat.fallback.releaseKey]);
    assert.deepEqual(f.clips, [1601]);
    assert.equal(f.session(), null);
    assert.equal(f.completed(), true);
});
