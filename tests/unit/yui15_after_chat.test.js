'use strict';

const { test } = require('node:test');
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const vm = require('node:vm');
const { webcrypto } = require('node:crypto');

const root = join(__dirname, '../../static/tutorial/yui15');
const read = path => readFileSync(join(root, path), 'utf8');
const controller = new vm.Script(read('after-chat.js'), { filename: 'after-chat.js' });
const scheduler = new vm.Script(read('schedule.js'), { filename: 'schedule.js' });
const sheets = new Map(Array.from({ length: 15 }, (_, i) => {
    const file = String(i + 1).padStart(2, '0') + '.json';
    return [file, JSON.parse(read('after/' + file))];
}));
const languages = { 'zh-CN':'zh-CN', 'zh-Hant':'zh-TW', 'en-US':'en', 'ja-JP':'ja',
    'ko-KR':'ko', 'ru-RU':'ru', 'es-MX':'es', 'pt-BR':'pt' };
// Day, confirmed branch and last actual lesson line (where it selects the branch).
const scenes = [
    [1, 'ear'], [1, 'cushion'], [1, 'other'],
    [2, 'default'], [3, 'default'], [4, 'default'], [5, 'default'], [6, 'default'],
    [7, 'photo', '1-712'], [7, 'declined', '1-713'],
    [8, 'default'], [9, 'default'], [10, 'default'], [11, 'default'], [12, 'default'],
    [13, 'both', '2-1302'], [13, 'one', '2-1303'], [14, 'default'], [15, 'A'], [15, 'B']
];
function row(day, lang, branch) {
    const sheet = sheets.get(String(day).padStart(2, '0') + '.json')[lang];
    return branch === 'default' ? sheet : sheet[branch];
}
const drain = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return { promise, resolve };
}

function fixture(opts = {}) {
    // Advance only this page's clock. Fetch, cover, view and route promises
    // can be released separately, including after a cancellation.
    const timers = new Map();
    let now = 0, serial = 0;
    const noon = new Date(2026, 5, 10, 12).getTime();
    class Clock extends Date {
        constructor(...args) { super(...(args.length ? args : [Clock.now()])); }
        static now() { return noon + now; }
    }
    function schedule(fn, ms) {
        timers.set(++serial, { at: now + ms, fn });
        return serial;
    }
    async function tick(ms = 1000) {
        const end = now + ms;
        await drain();
        while (timers.size) {
            const [id, next] = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
            if (next.at > end) break;
            now = next.at;
            timers.delete(id);
            next.fn();
            await drain();
        }
        now = end;
    }
    const w = new EventTarget();
    const avatar = { name: 'Yui', uid: 'test-yui', identityEpoch: 1 };
    const state = { completedRounds: [] };
    const stories = [], requests = [], files = [], offers = [], closed = [], audio = [], settled = [];
    const owner = { lanlan_name: avatar.name, character_uid: avatar.uid, tid: 'term', pid: 'page' };
    const headers = { 'X-CSRF-Token': 'fixture-only' };
    async function fetch(url, init) {
        const file = /^\/static\/tutorial\/yui15\/after\/(.+)\?v=fixture$/.exec(url)?.[1];
        if (file) {
            files.push(file);

            return { ok: sheets.has(file), json: async () => structuredClone(sheets.get(file)) };
        }
        const episode = /^\/static\/tutorial\/icebreaker\/episodes\/(\d\d\.json)\?v=fixture$/.exec(url)?.[1];
        if (episode) {
            files.push('episodes/' + episode);
            return {ok: !opts.noScript, json: async () => JSON.parse(read('../icebreaker/episodes/' + episode))};
        }
        const action = url.split('/').at(-1), body = JSON.parse(init.body);
        requests.push({ url, action, body, init });
        const result = { ok: true, character_uid: body.character_uid, lanlan_name: body.lanlan_name };
        if (action === 'begin') result.ticket = 'test-ticket';
        else result.status = body.completed ? 'pending' : 'cancelled';
        return { ok: true, json: async () => opts.respond ? opts.respond(result, action, body) : result };
    }
    const manager = {
        currentPage: 'home', isI18nReady: () => true, isLive2dModelLoadBusy: () => false,
        setHomeTutorialPending() {}, clearStartupGreetingRelease() {}, dispatchStartupGreetingRelease() {},
        recordYui15FirstDayEnd() {}, showDay1SystrayIntroModal() {},
    };
    const document = {
        currentScript: { src: '/static/tutorial/yui15/after-chat.js?v=fixture' },
        documentElement: { lang: 'en' }, body: { dataset: {} },
        getElementById: () => null, querySelector: () => null,
    };
    Object.assign(w, {
        top: w, document, innerWidth: 1440, location: new URL('http://localhost' + (opts.path || '/')),
        CustomEvent, i18n: { language: opts.locale || 'en-US' }, nekoWindowRole: {},
        appState: { lanlan_name: avatar.name, socket: { readyState: 1 }, _switchAttemptCounter: 0 },
        appChatAvatarState: { getIdentity: () => avatar },
        nekoTerminalControl: { urlQuery: () => 'tid=term&pid=page', actionScope: () => 'local' },
        nekoLocalMutationSecurity: { getMutationHeaders: async () => headers },
        universalTutorialManager: manager, lanlan_config: { model_type:'live2d' },
        live2dManager: { currentModel: { internalModel: {} } },
        NekoSevenDayTutorialState: {
            ready: async () => {}, loadState: () => state, normalizeRound: day => day,
            getNextAutoRound: () => state.day, isReplayPending: () => false,
            markAutoStartReservation(day, {reservationId}) {
                state.lastAutoReservationId = reservationId;
                return { lastAutoShownDate: 'test' };
            },
            rollbackAutoStartReservation() {},
            markRoundOutcome(day, reason) { if (reason === 'complete') state.completedRounds.push(day); },
        },
        NekoYui15: { muted: Boolean(opts.muted) },
        NekoYui15Cover: { settled: () => opts.cover?.promise },
        Yui15AfterBridge: {
            offer(info, signal) {
                offers.push({ ...structuredClone(info), signal });
                return opts.offer ? opts.offer(info, signal) : true;
            },
            mounted(id, node, signal) {
                if (opts.mount) return opts.mount(id, node, signal);
                return id === offers.at(-1)?.id && !signal.aborted && node === 'root';
            },
            close(id) { closed.push(id); }
        },
        newUserIcebreaker: {
            async startStory(config) {
                stories.push(config);
                const {signal, fields, rows} = config;
                if (!await config.mounted('root') || !config.current()) return false;
                config.ready();
                schedule(() => { if (config.current()) config.end('icebreaker_story_idle'); }, 45000);
                if (!config.silent && !config.alreadySaid) {
                    const sound = {signal, day: fields.day, line: rows.root.line};
                    audio.push(sound);
                    config.voicing(true);
                    const done = () => { sound.disposed = true; config.voicing(false); };
                    if (opts.holdSound) signal.addEventListener('abort', done, {once:true});
                    else done();
                }
                return true;
            }
        }
    });
    if (opts.frame) w.top = {};
    const sandbox = vm.createContext({
        window: w, document, location: w.location, fetch, URL, URLSearchParams, Headers, Date: Clock,
        crypto: webcrypto, CustomEvent, AbortController, AbortSignal,
        setTimeout: schedule, clearTimeout: id => timers.delete(id), console
    });
    const load = () => controller.runInContext(sandbox);
    load();
    scheduler.runInContext(sandbox);
    const chat = w.Yui15AfterChat;
    w.addEventListener('neko:yui15-after-chat-settled', () => settled.push(chat.presented));
    function emit(type, detail = {}) {
        const event = new CustomEvent('neko:' + type, { detail, cancelable: true });
        w.dispatchEvent(event);
        return event.defaultPrevented;
    }
    async function run(day, lastLine, status = 'completed', replay = false, afterChat = undefined) {
        state.day = day;
        w.NekoYui15.run = async () => ({status, lastLine, afterChat});
        const ok = await (replay ? w.NekoYui15Schedule.replay(day) : w.NekoYui15Schedule.startup(manager));
        assert.equal(ok, status === 'completed');
        await drain();
    }
    function candy(branch, extra) {
        return emit('yui15-candy-chat', {branch, lanlanName: avatar.name,
            sessionId: 'icebreaker-day1-candy-fixture', ...extra});
    }
    function curtain(branch, uid = avatar.uid) {
        emit('yui15-curtain-chat', {branch, uid, runId:'curtain-1'});
    }
    const close = (reason, id = offers.at(-1)?.id) => emit('yui15-after-close', {id, reason});
    const actions = () => requests.map(({action, body}) => action === 'begin' ? action : body.completed);
    return { w, owner, avatar, headers, state, chat, stories, requests, files, offers, closed, audio,
        settled, tick, run, emit, candy, curtain, close, actions, load, now:Clock.now };
}

test('listening for footsteps leaves only the typed game and never starts a voice', async () => {
    const f = fixture();
    await f.run(3, undefined, 'completed', false, 'text');
    await f.tick();
    assert.equal(f.offers.length, 1);
    assert.equal(f.offers[0].replies.length, 2);
    assert.deepEqual(f.files, ['03.json','episodes/03.json']);
    assert.equal(f.stories[0].silent, true);
    assert.deepEqual(f.actions(), ['begin', true]);
    assert.deepEqual(f.audio, []);
    assert.equal(f.chat.suppressGreeting, true);
});

test('answering the door is an immediate quiet return to the desktop', async () => {
    const f = fixture();
    await f.run(12, undefined, 'completed', false, 'quiet');
    await f.tick(70000);
    assert.equal(f.chat.pending, false);
    assert.equal(f.chat.presented, false);
    assert.equal(f.chat.suppressGreeting, true);
    assert.deepEqual(f.files, []);
    assert.deepEqual(f.actions(), []);
    assert.deepEqual(f.offers, []);
    assert.deepEqual(f.audio, []);
});

for (const [locale, lang] of Object.entries(languages)) {
    test('daily schedule hands off each real ending once in ' + locale, async () => {
        for (const [day, branch, last] of scenes) {
            const f = fixture({locale});
            const tag = day + '/' + branch;
            await f.run(day, last);
            assert.ok(f.chat.pending, tag);
            if (day === 1) {
                // Returning true consumes the cancelable event instead of also
                // presenting the original Galgame handoff for this message.
                assert.equal(f.candy(branch), true, tag);
                f.emit('new-user-icebreaker-ended', {reason:'handoff'});
            }
            if (day === 15) f.curtain(branch);
            await f.tick();
            const item = row(day, lang, branch);
            if (branch === 'other') assert.equal(Object.hasOwn(item,'line'), false, tag);
            assert.equal(f.offers.length, 1, tag);
            const { id, signal, sessionId, probeOnly, ...offer } = f.offers[0];
            assert.equal(probeOnly, true);
            assert.match(sessionId, new RegExp('^icebreaker-yui15-' + day + '-' + branch + '-[a-f0-9]{32}$'));
            assert.match(id, /^yui-after-[a-f0-9]{24}$/);
            assert.equal(signal.aborted, false);
            assert.deepEqual(offer, {
                day, line:branch === 'other' ? '' : item.line, replies:item.replies,
                mode:day <= 6 ? 'open' : day <= 9 ? 'one' : 'fold',
            }, tag);
            assert.deepEqual(f.settled, [true], tag);
            assert.equal(f.chat.pending, false);
            assert.equal(f.chat.presented, true);
            assert.deepEqual(f.actions(), day === 15 ? [] : ['begin', true], tag);
            for (const {url, action, body, init} of f.requests) {
                assert.equal(url, '/api/icebreaker/tutorial-chat/' + action);
                assert.equal(init.method, 'POST');
                assert.equal(init.mode, 'same-origin');
                assert.equal(init.credentials, 'same-origin');
                assert.equal(init.redirect, 'error');
                assert.equal(init.headers.get('X-CSRF-Token'), 'fixture-only');
                const receipt = action === 'finish' ? {ticket:'test-ticket', completed:true} : {};
                assert.deepEqual(body, {...f.owner, day, branch, ...receipt}, tag);
            }
            const file = String(day).padStart(2, '0') + '.json';
            assert.deepEqual(f.files, [file, 'episodes/' + file], tag);
            assert.equal(f.stories.length, 1);
            const {fields, rows, alreadySaid} = f.stories[0];
            assert.deepEqual({...fields}, {...f.owner, day, branch, session_id:sessionId});
            assert.equal(alreadySaid, day === 13 || day === 15 || branch === 'other');
            assert.equal(Object.keys(rows).length, 15);
            assert.deepEqual(structuredClone(rows.BBA),
                JSON.parse(read('../icebreaker/episodes/' + file))[lang][branch].BBA);
            assert.equal(f.audio.length, alreadySaid ? 0 : 1, tag);
            if (!alreadySaid) assert.equal(f.audio[0].line, item.line);
            if (day === 15) f.curtain(branch);
            else if (day !== 1) f.emit('yui15-day-chat', {day, branch});
            await f.tick();
            assert.equal(f.offers.length, 1, tag);
        }
    });
}

test('only the main home window can listen, even after a duplicate script load', async () => {
    for (const opts of [{path:'/chat'}, {path:'/chat_full'}, {frame:true}]) {
        assert.equal(fixture(opts).chat, undefined);
    }
    const f = fixture();
    f.load();
    await f.run(3);
    await f.tick();
    assert.equal(f.offers.length, 1);
    assert.deepEqual(f.actions(), ['begin', true]);
});

test('day one accepts a resumed game but refuses previews, impostors and a repeated handoff', async () => {
    const f = fixture();
    assert.equal(f.candy('ear', {sessionId:'icebreaker-day1-old'}), false);
    assert.equal(f.candy('ear', {lanlanName:'Someone else'}), false);
    assert.equal(f.candy('ear', {sessionId:'icebreaker-day1-candy-copy-preview'}), false);
    assert.equal(f.candy('default'), false);
    assert.equal(f.candy('cushion'), true);
    assert.equal(f.candy('cushion'), false);
    f.emit('new-user-icebreaker-ended', {reason:'handoff'});
    await f.tick();
    assert.deepEqual(f.actions(), ['begin', true]);
    f.close('picked');
    assert.equal(f.candy('cushion'), false);
    await f.tick();
    assert.equal(f.offers.length, 1);
    const busy = fixture();
    busy.w.nekoGalStage = {state: () => ({began:true})};
    assert.equal(busy.candy('ear'), false);
    await busy.tick();
    assert.deepEqual(busy.files, []);
});

test('an unclaimed candy scene releases the greeting without speaking twice', async () => {
    const f = fixture();
    await f.run(1);
    f.w.dispatchEvent(new CustomEvent('neko-assistant-turn-start', {detail:{source:'new_user_icebreaker'}}));
    assert.equal(f.chat.pending, true);
    f.w.newUserIcebreaker = {getActiveSession: () => ({})};
    assert.equal(f.candy('ear'), false);
    f.emit('new-user-icebreaker-ended', {reason:'skipped'});
    assert.equal(f.chat.pending, false);
    await f.tick(65000);
    assert.deepEqual(f.settled, [false]);
    assert.deepEqual(f.offers, []);
    assert.deepEqual(f.requests, []);
});

test('replay, skip, cancellation and missing final cues never fabricate a scene', async () => {
    for (const [day, last, status, replay] of [
        [2, undefined, 'skipped'], [9, undefined, 'cancelled'], [14, undefined, 'completed', true],
        [15, undefined, 'completed', true], [7, '1-707'], [13, '2-1305']
    ]) {
        const f = fixture();
        await f.run(day, last, status, replay);
        if (day === 15) f.curtain('B');
        await f.tick(7000);
        assert.equal(f.chat.pending, false);
        assert.deepEqual(f.files, []);
        assert.deepEqual(f.requests, []);
    }
});

test('a curtain needs both actual completion and the matching owner returning to chat', async () => {
    const f = fixture();
    f.curtain('A');
    await f.run(15);
    f.curtain('B', 'other');
    f.emit('yui15-day-chat', {day:15, branch:'B'});
    await f.tick(7000);
    f.curtain('A');
    await f.tick();
    assert.deepEqual(f.files, []);
    assert.equal(f.chat.pending, false);
    assert.deepEqual(f.settled, [false]);
});

test('cover restoration cannot revive a replayed or superseded reservation', async () => {
    for (const change of [f => { f.state.lastAutoReservationId = 'replacement'; },
        f => f.run(5, undefined, 'completed', true), f => f.emit('user-content-sent')]) {
        const cover = deferred();
        const f = fixture({cover});
        await f.run(2);
        await change(f);
        cover.resolve();
        await f.tick(7000);
        assert.equal(f.chat.pending, false);
        assert.equal(f.requests.length, 0);
        assert.equal(f.offers.length, 0);
    }
});

test('no role, page, connection or mutation authority means no offer', async () => {
    for (const deny of [
        f => { f.w.nekoTerminalControl.urlQuery = () => 'tid=term'; },
        f => { f.w.appState.socket.readyState = 3; },
        f => { f.w.nekoWindowRole.pinnedUid = 'pinned'; },
        f => { f.w.nekoTerminalControl.isReadonly = () => true; },
        f => { f.w.nekoTerminalControl.isHandoverPending = () => true; },
        f => { f.avatar.name = 'Other'; },
        f => { delete f.headers['X-CSRF-Token']; }
    ]) {
        const f = fixture();
        deny(f);
        f.candy('ear');
        await f.tick();
        assert.deepEqual(f.requests, []);
        assert.deepEqual(f.offers, []);
        assert.equal(f.chat.presented, false);
    }
});

test('a refused or mismatched lease cannot put text or sound on screen', async () => {
    for (const result of [{ok:false}, {character_uid:'different'}, {lanlan_name:'Other'}, {ticket:''}]) {
        const f = fixture({respond: success => ({...success, ...result})});
        await f.run(3);
        await f.tick();
        assert.deepEqual(f.actions(), ['begin']);
        assert.deepEqual(f.offers, []);
        assert.deepEqual(f.audio, []);
        assert.deepEqual(f.settled, [false]);
    }
});

test('a draft, a missing composer or a rejected receipt withdraws the ticket without voicing the line', async () => {
    for (const visible of [false, true]) {
        const f = fixture({offer: () => visible, respond(result, action, body) {
            return body.completed ? {...result, status:'cancelled'} : result;
        }});
        await f.run(7, '1-713');
        await f.tick();
        assert.deepEqual(f.actions(), visible ? ['begin', true, false] : ['begin', false]);
        assert.equal(f.offers[0].signal.aborted, true);
        assert.deepEqual(f.closed, [f.offers[0].id]);
        assert.deepEqual(f.audio, []);
        assert.equal(f.chat.presented, false);
    }
});

test('expiry and ordinary dismissal undo the exact pending scene and stop the performer', async () => {
    for (const reason of ['dismissed', 'hidden', 'busy', 'timeout']) {
        const f = fixture({holdSound:true});
        await f.run(4);
        await f.tick(260);
        const [{id, signal}] = f.offers;
        f.close('hidden', 'obsolete');
        await f.tick(44999);
        assert.equal(f.chat.speaking, true);
        assert.equal(signal.aborted, false);
        if (reason !== 'timeout') f.close(reason);
        await f.tick(1);
        assert.deepEqual(f.actions(), ['begin', true, false]);
        const { body, init } = f.requests.at(-1);
        assert.deepEqual(body, {...f.owner, day:4, branch:'default', ticket:'test-ticket', completed:false});
        assert.equal(init.signal.aborted, false, 'withdrawal has its own signal');
        assert.deepEqual(f.closed, [id]);
        assert.equal(signal.aborted, true);
        assert.equal(f.audio[0].disposed, true);
        assert.equal(f.chat.speaking, false);
        assert.equal(f.chat.presented, true);
    }
});

test('editing or picking a suggestion before confirmation preserves the authorized reply but never talks over typing', async () => {
    for (const reason of ['edit','picked']) {
        const gate = deferred();
        const f = fixture({ async respond(value, action, body) {
            if (body.completed) await gate.promise;
            return value;
        }});
        await f.run(2);
        await f.tick();
        assert.deepEqual(f.actions(), ['begin', true]);
        f.close(reason);
        gate.resolve();
        await f.tick(50000);
        assert.equal(f.chat.presented, false);
        assert.deepEqual(f.audio, []);
        assert.deepEqual(f.actions(), ['begin', true]);
        assert.deepEqual(f.closed, [f.offers[0].id]);
    }
});

test('a confirmed draft or sent turn stops audio without cancelling the actual reply context', async () => {
    for (const leave of [f => f.close('edit'), f => f.close('picked'), f => f.emit('user-content-sent', {source:'text'})]) {
        const f = fixture({holdSound:true});
        await f.run(3);
        await f.tick();
        assert.equal(f.chat.speaking, true);
        leave(f);
        await drain();
        assert.equal(f.chat.speaking, false);
        assert.equal(f.audio[0].disposed, true);
        await f.tick(50000);
        assert.deepEqual(f.actions(), ['begin', true]);
        assert.equal(f.closed.length, 1);
    }
});

test('before presentation, an ordinary turn, call, draft or teardown ends the reservation', async () => {
    for (const event of ['user-content-sent','voice-session-started','theater-before-draft',
        'new-user-icebreaker-reset','tutorial-skipped','tutorial-ended-without-completion',
        'neko-character-switch-settled','neko-assistant-turn-start','pagehide']) {
        const f = fixture();
        await f.run(3);
        assert.equal(f.chat.pending, true);
        f.w.dispatchEvent(new CustomEvent(event.startsWith('neko-') || event === 'pagehide' ? event : 'neko:' + event));
        await f.tick(7000);
        assert.deepEqual(f.requests, [], event);
        assert.equal(f.chat.pending, false);
        assert.deepEqual(f.settled, [false]);
    }
});

test('late begin after interruption is withdrawn, never shown', async () => {
    for (const interrupt of [f => f.emit('user-content-sent'), f => f.emit('voice-session-started'),
        f => { f.w.appState.isRecording = true; }]) {
        const gate = deferred();
        const f = fixture({ async respond(value, action) {
            if (action === 'begin') await gate.promise;
            return value;
        }});
        await f.run(8);
        await f.tick();
        assert.deepEqual(f.actions(), ['begin']);
        interrupt(f);
        gate.resolve();
        await f.tick(7000);
        assert.deepEqual(f.offers, []);
        assert.deepEqual(f.actions(), ['begin', false]);
        assert.equal(f.requests[1].body.ticket, 'test-ticket');
        assert.equal(f.chat.pending, false);
    }
});

test('a slow composer loses its lease; a stale show cannot finish on behalf of the next day', async () => {
    const gate = deferred();
    const f = fixture({offer: x => x.day === 9 ? gate.promise : true});
    await f.run(9);
    await f.tick(5500);
    assert.deepEqual(f.actions(), ['begin', false]);
    assert.equal(f.offers[0].signal.aborted, true);
    assert.equal(f.chat.pending, false);
    await f.run(10);
    await f.tick();
    gate.resolve();
    f.close('dismissed', f.offers[0].id);
    await f.tick();
    assert.deepEqual(f.actions(), ['begin', false, 'begin', true]);
    assert.equal(f.offers[1].signal.aborted, false);
    assert.deepEqual(f.audio.map(clip => clip.day), [10]);
});

test('owner, locale and ordinary chat are rechecked after the local delay', async () => {
    for (const change of [
        f => { f.avatar.uid = 'replacement'; }, f => { f.avatar.identityEpoch++; },
        f => { f.w.appState._switchAttemptCounter++; }, f => { f.w.appState.socket = {readyState:1}; },
        f => { f.w.nekoTerminalControl.actionScope = () => 'elsewhere'; },
        f => { f.w.i18n.language = 'ja'; }, f => { f.w.appState.voiceChatActive = true; },
        f => { f.w.nekoTheaterRuntime = {blocksOrdinaryChat: () => true}; },
        f => { f.w.newUserIcebreaker = {getActiveSession: () => ({})}; }
    ]) {
        const f = fixture();
        await f.run(4);
        change(f);
        await f.tick();
        assert.deepEqual(f.requests, []);
        assert.deepEqual(f.offers, []);
        assert.deepEqual(f.settled, [false]);
    }
});

test('an in-flight handoff cannot show or voice an obsolete language', async () => {
    for (const point of ['begin', 'finish', 'mount']) {
        const gate = deferred();
        const f = fixture({
            locale:'ja-JP',
            async respond(result, action) {
                if (point === action) await gate.promise;
                return result;
            },
            async mount() {
                if (point === 'mount') await gate.promise;
                return true;
            },
        });
        await f.run(5);
        await f.tick();
        assert.equal(f.offers.length, point === 'begin' ? 0 : 1);
        assert.deepEqual(f.audio, []);
        f.w.i18n.language = 'es-MX';
        f.w.dispatchEvent(new CustomEvent('localechange'));
        gate.resolve();
        await f.tick();
        assert.equal(f.chat.pending, false);
        if (point === 'begin') assert.deepEqual(f.offers, []);
        else assert.equal(f.offers[0].signal.aborted, true);
        assert.deepEqual(f.audio, []);
        assert.deepEqual(f.actions(), point === 'begin' ? ['begin', false] : ['begin', true, false]);
    }
});

test('locale aliases keep an active offer, but a language switch retires its text, ticket and audio', async () => {
    for (const [locale, alias, other] of [
        ['ja', 'ja-JP', 'es-MX'], ['pt-BR', 'pt', 'ko-KR'],
        ['zh-Hant', 'zh-HK', 'zh-CN'], ['zh-CN', 'zh-Hans', 'zh-TW']
    ]) {
        const f = fixture({locale, holdSound:true});
        await f.run(5);
        await f.tick();
        const [{id, signal}] = f.offers;
        f.w.i18n.language = alias;
        f.w.dispatchEvent(new CustomEvent('localechange'));
        await f.tick();
        assert.equal(f.chat.speaking, true, alias);
        assert.equal(f.offers.length, 1);
        assert.deepEqual(f.closed, []);
        f.w.i18n.language = other;
        f.w.dispatchEvent(new CustomEvent('localechange'));
        await drain();
        assert.equal(signal.aborted, true, other);
        assert.equal(f.audio[0].disposed, true);
        assert.equal(f.chat.speaking, false);
        assert.deepEqual(f.closed, [id]);
        assert.deepEqual(f.actions(), ['begin', true, false]);
        await f.tick(50000);
        assert.equal(f.offers.length, 1);
        assert.equal(f.audio.length, 1);
    }
});

test('presentation belongs to the character, not the old socket or a later tutorial', async () => {
    const f = fixture({holdSound:true});
    await f.run(5);
    await f.tick();
    f.w.appState.socket = {readyState:1};
    f.emit('action-scope-changed');
    await drain();
    assert.equal(f.chat.speaking, false);
    assert.equal(f.chat.presented, true);
    assert.deepEqual(f.actions(), ['begin', true, false]);
    assert.deepEqual(f.requests.at(-1).body, {...f.owner, day:5, branch:'default', ticket:'test-ticket', completed:false});
    f.avatar.uid = 'other';
    f.w.dispatchEvent(new Event('chat-avatar-display-updated'));
    assert.equal(f.chat.presented, false);
    await f.run(6);
    await f.tick();
    assert.equal(f.chat.presented, true);
    await f.run(6, undefined, 'completed', true);
    assert.equal(f.chat.presented, false);
    assert.equal(f.offers.length, 2);
});

test('on character switch, only the old owner and page can be named on the withdrawal', async () => {
    const f = fixture({holdSound:true});
    await f.run(7, '1-712');
    await f.tick();
    f.avatar.uid = 'another-avatar';
    f.avatar.name = f.w.appState.lanlan_name = 'Different';
    f.w.nekoTerminalControl.urlQuery = () => 'tid=another-terminal&pid=another-page';
    f.w.dispatchEvent(new Event('chat-avatar-display-updated'));
    f.w.dispatchEvent(new Event('neko-character-switch-settled'));
    await f.tick(50000);
    assert.equal(f.chat.presented, false);
    assert.equal(f.chat.speaking, false);
    assert.deepEqual(f.actions(), ['begin', true, false]);
    assert.deepEqual(f.requests.at(-1).body, {
        ...f.owner, day:7, branch:'photo', ticket:'test-ticket', completed:false
    });
    assert.deepEqual(f.closed, [f.offers[0].id]);
});

test('a pending real reply takes precedence even after the editor has cleared', async () => {
    const f = fixture();
    f.w.appState.pendingTextTurnSubmitAt = f.now() - 1000;
    await f.run(2);
    await f.tick(7000);
    assert.deepEqual(f.requests, []);
    assert.deepEqual(f.offers, []);
    assert.equal(f.chat.pending, false);
    assert.equal(f.chat.presented, false);
    await f.tick(20000);
    await f.run(3);
    await f.tick();
    assert.equal(f.offers.length, 1);
    assert.equal(f.offers[0].day, 3);
    assert.equal(f.chat.presented, true);
    await f.tick(24 * 60 * 60 * 1000);
    assert.equal(f.chat.presented, false);
});

test('only mounted stories can use project TTS and the mute preference survives the handoff', async () => {
    for (const opts of [{noScript:true}, {mount:() => false}]) {
        const f = fixture(opts);
        await f.run(3);
        await f.tick();
        assert.equal(f.chat.presented, false);
        assert.deepEqual(f.audio, []);
        assert.deepEqual(f.actions(), opts.noScript ? [] : ['begin', true, false]);
    }
    for (const day of [4, 15]) {
        const f = fixture({muted:true});
        await f.run(day);
        if (day === 15) f.curtain('B');
        await f.tick();
        assert.equal(f.stories[0].silent, true);
        assert.deepEqual(f.audio, []);
        assert.ok(f.stories[0].rows.AAB.line);
    }
});

test('an idle draft closes without withdrawing the confirmed story from the next turn', async () => {
    const f = fixture();
    await f.run(2);
    await f.tick();
    f.stories[0].end('icebreaker_story_idle', true);
    await f.tick(45001);
    assert.ok(f.stories[0].signal.aborted);
    assert.deepEqual(f.actions(), ['begin', true]);
    assert.equal(f.closed.length, 1);
});

test('a completed conversation or an X preserves its last confirmed context for one ordinary reply', async () => {
    for (const reason of ['icebreaker_handoff','icebreaker_free_text_release','icebreaker_story_dismissed']) {
        const f = fixture();
        await f.run(2);
        await f.tick();
        f.stories[0].end(reason);
        await f.tick(60000);
        assert.ok(f.stories[0].signal.aborted);
        assert.deepEqual(f.actions(), ['begin', true]);
        assert.equal(f.closed.length, 1);
    }
});
