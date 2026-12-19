const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = flatDomainScript('static/app/app-proactive.js');
const clock = { now: 1_000_000 };
const channels = [];
const queue = [];

class FakeBroadcastChannel {
    constructor(name) {
        this.name = name;
        this.onmessage = null;
        channels.push(this);
    }
    postMessage(data) {
        const copy = JSON.parse(JSON.stringify(data));
        for (const peer of channels) {
            if (peer !== this && peer.name === this.name) {
                queue.push(() => peer.onmessage && peer.onmessage({ data: copy }));
            }
        }
    }
    close() {}
}

function flush() {
    while (queue.length) queue.shift()();
}

function createWindow(pathname, {electronFull=false, relayToPet, runtime=false, role='Lan', pinnedName} = {}) {
    const timers = new Map();
    const intervals = new Map();
    let nextTimer = 1;
    const listeners = { document: {}, window: {} };
    const fetches = [];
    const appState = {
        proactiveChatEnabled: true,
        proactiveNewsChatEnabled: true,
        proactiveChatInterval: 10,
        proactiveChatBackoffLevel: 0,
        proactiveChatTimer: null,
        isRecording: false,
        isProactiveChatRunning: false,
        _proactiveStartupDelayApplied: true,
    };
    const input = {
        nodeType: 1,
        className: 'composer-input',
        disabled: false,
        readOnly: false,
        matches(selector) {
            return String(selector)
                .split(',')
                .some((part) => part.trim() === '#react-chat-window-root textarea.composer-input');
        },
    };
    const document = {
        documentElement: { getAttribute: key => runtime && key === 'data-neko-role-runtime' ? '1' : null },
        activeElement: null,
        hasFocus: () => true,
        body: { classList: { contains: name => electronFull && name === 'neko-electron-runtime' }, getAttribute: name => electronFull && name === 'data-chat-host-kind' ? 'full' : null },
        addEventListener(type, fn) {
            (listeners.document[type] || (listeners.document[type] = [])).push(fn);
        },
        getElementById: () => null,
        querySelector: () => null,
    };
    const window = {
        console: { log() {}, info() {}, debug() {}, warn() {}, error() {} },
        location: { pathname, origin: 'https://local.test' },
        appState,
        lanlan_config: { lanlan_name: role },
        nekoWindowRole: { pinnedName },
        appConst: {},
        lastUserInputTime: 0,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        document,
        navigator: { userAgent: 'node' },
        addEventListener(type, fn) {
            (listeners.window[type] || (listeners.window[type] = [])).push(fn);
        },
        setTimeout(fn, delay) {
            const id = nextTimer++;
            timers.set(id, { fn, delay, due: clock.now + delay });
            return id;
        },
        clearTimeout(id) { timers.delete(id); },
        setInterval(fn, delay) { intervals.set(delay, fn); return delay; },
        clearInterval(id) { intervals.delete(id); },
        fetch(url) {
            fetches.push(url);
            return Promise.resolve({
                ok: true,
                status: 200,
                json: async () => ({ success: false, action: 'pass' }),
            });
        },
        BroadcastChannel: FakeBroadcastChannel,
        nekoTutorialOverlay: { relayToPet },
    };
    window.window = window;
    vm.createContext(window);
    window.__clock = clock;
    vm.runInContext('Date.now = () => globalThis.__clock.now;', window);
    vm.runInContext(source, window, { filename: 'static/app/app-proactive.js' });
    return {
        window, appState, document, input, timers, fetches, listeners, intervals,
        emit(type, target) {
            for (const fn of listeners.document[type] || []) fn({ target });
        },
        scheduledDelay() {
            const timer = appState.proactiveChatTimer && timers.get(appState.proactiveChatTimer);
            return timer ? timer.delay : null;
        },
        async fire() {
            const timer = timers.get(appState.proactiveChatTimer);
            assert.ok(timer, '应有待触发的主动搭话定时器');
            assert.ok(clock.now >= timer.due, '定时器尚未到期');
            timers.delete(appState.proactiveChatTimer);
            await timer.fn();
        },
    };
}

test('role election: pinned characters both run the real timer, matching default and chat pages share it', async () => {
    channels.length = queue.length = 0;
    clock.now = 1_000_000;
    const a = createWindow('/', { runtime: true, role: 'A', pinnedName: 'A' });
    const b = createWindow('/chat_full', { runtime: true, role: 'B', pinnedName: 'B' });
    const following = createWindow('/', { runtime: true, role: 'A' });
    const chat = createWindow('/chat', { runtime: true, role: 'B', pinnedName: 'B' });
    flush();
    const pages = [a, b, following, chat];
    for (const page of pages) page.window.scheduleProactiveChat();
    clock.now += 12_000;
    for (const page of pages) await page.fire();
    assert.equal(a.fetches.length + following.fetches.length, 1, 'A has one scheduling window');
    assert.equal(b.fetches.length, 1, 'B runs independently');
    assert.equal(chat.fetches.length, 0, 'B chat yields to the higher ranked full page');
});

test('role election: settled default switch releases its old group immediately', async () => {
    channels.length = queue.length = 0;
    clock.now = 1_000_000;
    const following = createWindow('/', { runtime: true, role: 'A' });
    const a = createWindow('/chat', { runtime: true, role: 'A', pinnedName: 'A' });
    const b = createWindow('/chat', { runtime: true, role: 'B', pinnedName: 'B' });
    flush();
    following.window.scheduleProactiveChat();
    const oldTimer = following.appState.proactiveChatTimer;
    assert.equal(a.window.isProactiveLeader(), false);
    assert.equal(b.window.isProactiveLeader(), true);
    following.window.lanlan_config.lanlan_name = 'B';
    assert.equal(following.window.isProactiveLeader(), false, 'old timer cannot stand in for the new role');
    for (const fn of following.listeners.window['neko-character-switch-settled']) fn();
    flush();
    assert.equal(following.timers.has(oldTimer), false);
    assert.equal(a.window.isProactiveLeader(), true);
    assert.equal(b.window.isProactiveLeader(), false);
    clock.now += 12_000;
    await a.fire();
    await following.fire();
    assert.deepEqual([a.fetches.length, following.fetches.length, b.fetches.length], [1, 1, 0]);
});

test('role election: heartbeat catches a rename and releases the previous name before TTL', () => {
    channels.length = queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/', { runtime: true, role: 'A', pinnedName: 'A' });
    const a = createWindow('/chat', { runtime: true, role: 'A' });
    const b = createWindow('/chat', { runtime: true, role: 'B' });
    flush();
    assert.equal(a.window.isProactiveLeader(), false);
    pet.window.lanlan_config.lanlan_name = 'B';
    assert.equal(pet.window.isProactiveLeader(), false, 'do not lead until the pin matches');
    pet.window.nekoWindowRole.pinnedName = 'B';
    clock.now += 5_000;
    pet.intervals.get(5_000)();
    flush();
    assert.equal(a.window.isProactiveLeader(), true);
    assert.equal(b.window.isProactiveLeader(), false);
    assert.equal(pet.window.isProactiveLeader(), true);
});

test('role election: unresolved roles and disabled proactive chat do not start conversations', () => {
    channels.length = queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/', { runtime: true, role: '', pinnedName: 'A' });
    assert.equal(pet.window.isProactiveLeader(), false);
    assert.equal(channels.length, 0);
    pet.appState.proactiveChatEnabled = false;
    pet.appState._proactiveSchedulerInitialized = true;
    pet.window.lanlan_config.lanlan_name = 'A';
    pet.intervals.get(5_000)();
    flush();
    assert.equal(pet.scheduledDelay(), null);
    assert.equal(pet.appState.proactiveChatEnabled, false);
    assert.equal(pet.fetches.length, 0);
});

test('role mirror: source cards cannot acquire a new author during the display delay', () => {
    channels.length = queue.length = 0;
    const pet = createWindow('/', { runtime: true, role: 'A' });
    const cards = [];
    let identity = { uid: 'a', name: 'A', identityEpoch: 1 };
    pet.window.appChatAvatarState = {
        getIdentity: () => identity,
        isCurrent: origin => origin.uid === identity.uid && origin.identityEpoch === identity.identityEpoch,
    };
    pet.window.realisticGeminiCurrentTurnId = 'fallback';
    pet.window.reactChatWindowHost = { appendMessage: message => cards.push(message) };
    const schedule = () => {
        pet.window._proactiveAttachmentBuffer = { fallback: { links: [{ title: 'source' }] } };
        pet.window.appProactive._flushProactiveAttachments('fallback');
        return [...pet.timers.values()].at(-1).fn;
    };
    const late = schedule();
    identity = { uid: 'b', name: 'B', identityEpoch: 2 };
    pet.window.lanlan_config.lanlan_name = 'B';
    late();
    assert.equal(cards.length, 0);
    schedule()();
    assert.equal(cards.length, 1);
    assert.equal(cards[0].author, 'B');
    identity = null;
    const localOnly = schedule();
    identity = { uid: 'b', name: 'B', identityEpoch: 3 };
    pet.window.__nekoMirrorChatAppend = () => assert.fail('a local-only card must not be mirrored');
    localOnly();
    assert.equal(cards.length, 2);
    assert.equal(cards[1].author, 'B');
});

test('role election: runtime off keeps a single legacy election', async () => {
    channels.length = queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/', { role: 'A' });
    const chat = createWindow('/chat', { role: 'B' });
    flush();
    pet.window.scheduleProactiveChat();
    chat.window.scheduleProactiveChat();
    clock.now += 12_000;
    await pet.fire();
    await chat.fire();
    assert.deepEqual([pet.fetches.length, chat.fetches.length], [1, 0]);
    assert.ok(channels.every(channel => channel.name === 'neko_proactive_leader'));
});

test('持续输入会刷新判定窗口，到期后才搭话', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    const chat = createWindow('/chat');
    flush();
    assert.equal(pet.window.isProactiveLeader(), true);
    assert.equal(chat.window.isProactiveLeader(), false);

    pet.window.scheduleProactiveChat();
    assert.ok(pet.scheduledDelay() < 20000, '未输入时按基础间隔排定');

    chat.document.activeElement = chat.input;
    chat.emit('focusin', chat.input);
    flush();
    const focusedTimer = pet.appState.proactiveChatTimer;
    const initialDelay = pet.scheduledDelay();
    assert.ok(initialDelay < 20000, '聚焦保留已排定的基础计时器');

    clock.now += initialDelay;
    await pet.fire();
    assert.equal(pet.fetches.length, 0, '原计时器到点时仍在输入窗口内，不得发送');
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
    assert.ok(Math.abs(pet.scheduledDelay() - (30000 - initialDelay)) < 1,
        '只补足到聚焦后的30秒截止时间');
    assert.notEqual(pet.appState.proactiveChatTimer, focusedTimer);

    clock.now = 1_020_000;
    const pendingTimer = pet.appState.proactiveChatTimer;
    chat.emit('input', chat.input);
    flush();
    assert.equal(pet.appState.proactiveChatTimer, pendingTimer, '继续输入只刷新截止时间，保留计时器');

    clock.now = 1_030_000;
    await pet.fire();
    assert.equal(pet.fetches.length, 0, '继续输入将截止时间延长到50秒，30秒时不得发送');
    assert.equal(pet.scheduledDelay(), 20000, '只等待刷新后窗口的剩余20秒');
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);

    clock.now += pet.scheduledDelay();
    await pet.fire();
    assert.equal(pet.fetches.length, 1, '续期窗口到期后应正常搭话');
});

test('聚焦后 300ms 内输入只补到新的截止时间', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    pet.document.activeElement = pet.input;
    pet.emit('focusin', pet.input);
    const focusedTimer = pet.appState.proactiveChatTimer;
    const focusDelay = pet.scheduledDelay();
    assert.ok(focusDelay >= 30000 && focusDelay < 31000);

    clock.now += 300;
    pet.emit('input', pet.input);
    assert.equal(pet.appState.proactiveChatTimer, focusedTimer, '400ms 内的输入合并进当前定时器');

    clock.now += focusDelay - 300;
    await pet.fire();
    assert.equal(pet.fetches.length, 0, '旧定时器早于新截止时间，不得搭话');
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
    const retryDelay = pet.scheduledDelay();
    assert.ok(retryDelay > 250 && retryDelay <= 400, '只等待剩余窗口，不重开 30 秒');

    clock.now += retryDelay;
    await pet.fire();
    assert.equal(pet.fetches.length, 1);
});

test('语音模式在输入窗口结束前不发送，且不增加无回复计数', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    pet.appState.isRecording = true;
    pet.appState._voiceProactiveNoResponseCount = 0;
    pet.document.activeElement = pet.input;
    pet.emit('focusin', pet.input);
    assert.equal(pet.scheduledDelay(), 10000);

    clock.now += pet.scheduledDelay();
    await pet.fire();
    assert.equal(pet.fetches.length, 0, '输入窗口未结束时语音搭话也不发送');
    assert.equal(pet.appState._voiceProactiveNoResponseCount, 0);
    assert.ok(pet.scheduledDelay() > 15000 && pet.scheduledDelay() <= 20000);

    clock.now += pet.scheduledDelay();
    await pet.fire();
    assert.equal(pet.fetches.length, 1);
    assert.equal(pet.appState._voiceProactiveNoResponseCount, 1);
});

test('只聚焦不继续输入时，窗口结束后仍会搭话', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    pet.document.activeElement = pet.input;
    pet.emit('focusin', pet.input);
    assert.ok(pet.scheduledDelay() >= 30000);

    clock.now += 31000;
    await pet.fire();
    assert.equal(pet.fetches.length, 1, '聚焦本身不能一直关掉主动搭话');
});

test('间隔长于 30 秒时，输入不额外拉长排程', () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    pet.appState.proactiveChatInterval = 60;
    pet.window.scheduleProactiveChat();
    const timer = pet.appState.proactiveChatTimer;
    const delay = pet.scheduledDelay();
    pet.document.activeElement = pet.input;
    pet.emit('focusin', pet.input);
    pet.emit('input', pet.input);
    assert.equal(pet.appState.proactiveChatTimer, timer);
    assert.equal(pet.scheduledDelay(), delay);
});

function holdMutationHeaders(pet) {
    let release;
    pet.window.nekoLocalMutationSecurity = {
        getMutationHeaders() {
            return new Promise((resolve) => {
                release = () => resolve({});
            });
        },
    };
    return () => release;
}

test('取请求头期间开始输入则取消文本搭话', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    const releaseHeaders = holdMutationHeaders(pet);
    pet.window.scheduleProactiveChat();
    clock.now += pet.scheduledDelay();
    const pending = pet.fire();
    assert.equal(typeof releaseHeaders(), 'function');
    pet.document.activeElement = pet.input;
    pet.emit('input', pet.input);
    releaseHeaders()();
    await pending;
    assert.equal(pet.fetches.length, 0, '输入窗口重新打开后不得发送');
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
    assert.ok(pet.scheduledDelay() >= 30000, '取消后按新的输入窗口重新排定');
});

test('取请求头期间开始输入则取消语音搭话', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    const releaseHeaders = holdMutationHeaders(pet);
    pet.appState.isRecording = true;
    pet.appState._voiceProactiveNoResponseCount = 0;
    pet.window.scheduleProactiveChat();
    assert.equal(pet.scheduledDelay(), 10000);
    clock.now += 10000;
    const pending = pet.fire();
    assert.equal(typeof releaseHeaders(), 'function');
    pet.document.activeElement = pet.input;
    pet.emit('input', pet.input);
    releaseHeaders()();
    await pending;
    assert.equal(pet.fetches.length, 0);
    assert.equal(pet.appState._voiceProactiveNoResponseCount, 0);
    assert.ok(pet.scheduledDelay() !== null);
});

test('输入取消屏幕搭话时不消耗视觉冷却', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    const releaseHeaders = holdMutationHeaders(pet);
    pet.window.proactiveVisionEnabled = true;
    pet.appState.proactiveVisionEnabled = true; // 真实页面由 app-state 桥接，此处补齐模拟状态。
    pet.window.appScreen = {
        acquireOrReuseCachedStream: async () => null,
        fetchBackendScreenshot: async () => ({ dataUrl: 'data:image/jpeg;base64,aa' }),
    };
    pet.appState.proactiveNewsChatEnabled = false;
    pet.appState.proactiveVisionChatEnabled = true;
    pet.appState.proactiveVisionInterval = 120;
    pet.appState._lastProactiveChatScreenTime = 0;
    pet.window.scheduleProactiveChat();
    clock.now += pet.scheduledDelay();
    const pending = pet.fire();
    for (let i = 0; i < 20 && typeof releaseHeaders() !== 'function'; i += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(typeof releaseHeaders(), 'function');
    assert.notEqual(pet.appState._lastProactiveChatScreenTime, 0, '截图准备期间会先占上冷却');
    pet.document.activeElement = pet.input;
    pet.emit('input', pet.input);
    releaseHeaders()();
    await pending;
    assert.equal(pet.fetches.filter((url) => url === '/api/proactive_chat').length, 0);
    assert.equal(pet.appState._lastProactiveChatScreenTime, 0, '请求没发出去，视觉冷却要还回去');
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
});

test('CSRF 重试期间开始输入也会退还视觉冷却', async () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    flush();
    let releaseRefresh;
    pet.window.nekoLocalMutationSecurity = {
        getMutationHeaders: async () => ({}),
        refreshToken() {
            return new Promise((resolve) => { releaseRefresh = resolve; });
        },
    };
    pet.window.fetch = async (url) => {
        pet.fetches.push(url);
        if (url === '/api/proactive_chat') {
            return {
                ok: false,
                status: 403,
                clone() { return this; },
                json: async () => ({ error_code: 'csrf_validation_failed' }),
            };
        }
        return { ok: true, status: 200, json: async () => ({ success: false }) };
    };
    pet.window.proactiveVisionEnabled = true;
    pet.appState.proactiveVisionEnabled = true; // 真实页面由 app-state 桥接，此处补齐模拟状态。
    pet.window.appScreen = {
        acquireOrReuseCachedStream: async () => null,
        fetchBackendScreenshot: async () => ({ dataUrl: 'data:image/jpeg;base64,aa' }),
    };
    pet.appState.proactiveNewsChatEnabled = false;
    pet.appState.proactiveVisionChatEnabled = true;
    pet.appState.proactiveVisionInterval = 120;
    pet.appState._lastProactiveChatScreenTime = 0;
    pet.window.scheduleProactiveChat();
    clock.now += pet.scheduledDelay();
    const pending = pet.fire();
    for (let i = 0; i < 20 && typeof releaseRefresh !== 'function'; i += 1) {
        await new Promise((resolve) => setImmediate(resolve));
    }
    assert.equal(typeof releaseRefresh, 'function');
    assert.equal(pet.fetches.filter((url) => url === '/api/proactive_chat').length, 1);
    assert.notEqual(pet.appState._lastProactiveChatScreenTime, 0);
    pet.document.activeElement = pet.input;
    pet.emit('input', pet.input);
    releaseRefresh();
    await pending;
    assert.equal(pet.fetches.filter((url) => url === '/api/proactive_chat').length, 1, '重试不应再发送');
    assert.equal(pet.appState._lastProactiveChatScreenTime, 0, '重试被输入取消后也要退还视觉冷却');
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
});


test('reviewed idle observes typing even with proactive chat disabled, without scheduling chat', () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/');
    pet.appState.proactiveChatEnabled = false;
    const manager = { hasReviewedActions: () => true, _reviewedIdleSince: 1 };
    pet.window.pngtuberManager = manager;
    pet.emit('input', pet.input);
    assert.equal(manager._reviewedIdleSince, null);
    assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt, clock.now);
    assert.equal(pet.appState.proactiveChatTimer, null);
    clock.now += 30001;
    assert.equal(pet.window.getReviewedPNGTuberActivity().busy, false);
});


test('chat-follower input reaches the reviewed owner while proactive chat is off', () => {
    channels.length = 0;
    queue.length = 0;
    clock.now = 2_000_000;
    const pet = createWindow('/'), chat = createWindow('/chat');
    pet.appState.proactiveChatEnabled = chat.appState.proactiveChatEnabled = false;
    flush();
    chat.emit('input', chat.input);
    flush();
    assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt, clock.now);
    assert.equal(pet.appState.proactiveChatTimer, null);
});


test('reviewed typing broadcasts at most once a second with a trailing peer notification', () => {
    channels.length=0;queue.length=0;clock.now=3_000_000;
    const pet=createWindow('/'),chat=createWindow('/chat');flush();
    pet.appState.proactiveChatEnabled=chat.appState.proactiveChatEnabled=false;
    let broadcasts=0;
    const original=FakeBroadcastChannel.prototype.postMessage;
    FakeBroadcastChannel.prototype.postMessage=function(data){if(data.type==='reviewed_input_activity') broadcasts++;original.call(this,data)};
    try {
        for(let i=0;i<10;i++) {clock.now=3_000_000+i*90;chat.emit('input',chat.input);}
        flush();assert.equal(broadcasts,1);
        assert.equal(chat.window.getReviewedPNGTuberActivity().inputAt,3_000_810,'local activity updates on every key');
        clock.now=3_001_000;
        for(const [id,timer] of [...chat.timers]) if(timer.due<=clock.now){chat.timers.delete(id);timer.fn();}
        flush();assert.equal(broadcasts,2);
        assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt,3_000_810,'owner retains the actual trailing input time');
        clock.now=3_001_050;chat.emit('input',chat.input);flush();assert.equal(broadcasts,2);
        assert.equal(chat.window.getReviewedPNGTuberActivity().inputAt,clock.now);
    } finally {FakeBroadcastChannel.prototype.postMessage=original;}
});

test('isolated Electron full chat relays throttled typing without a tutorial bridge or leader participation', () => {
    channels.length=0;queue.length=0;clock.now=4_000_000;
    const pet=createWindow('/');pet.appState.proactiveChatEnabled=false;
    const manager={hasReviewedActions:()=>true,_reviewedIdleSince:1};pet.window.pngtuberManager=manager;
    let sends=0;const chat=createWindow('/chat_full',{electronFull:true});
    pet.window.lanlan_config=chat.window.lanlan_config={lanlan_name:'Lan'};
    chat.appState.socket={readyState:1,send:raw=>{sends++;const message=JSON.parse(raw);pet.window.appProactive.receiveReviewedInputActivity({...message,type:'reviewed_input_activity'});}};
    chat.appState.proactiveChatEnabled=false;assert.equal(channels.length,1,'full chat must not join leader BroadcastChannel');
    chat.emit('input',chat.input);assert.equal(sends,1);assert.equal(manager._reviewedIdleSince,null);assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt,clock.now);
    clock.now+=100;chat.emit('input',chat.input);assert.equal(sends,1);
    const trailing=[...chat.timers.values()].find(timer=>timer.due===4_001_000);assert.ok(trailing);clock.now=4_001_000;trailing.fn();assert.equal(sends,2);
    assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt,4_000_100,'trailing signal retains actual last input time');assert.equal(pet.appState.proactiveChatTimer,null);assert.equal(chat.appState.proactiveChatTimer,null);
    const before=pet.window.getReviewedPNGTuberActivity().inputAt;clock.now+=1;
    for(const payload of [
        {lanlan_name:'other',timestamp:clock.now},
        {lanlan_name:'Lan',timestamp:clock.now-6000},
        {lanlan_name:'Lan',timestamp:clock.now+1},
        {lanlan_name:'Lan',timestamp:NaN},
        {lanlan_name:'Lan',timestamp:before},
    ])pet.window.appProactive.receiveReviewedInputActivity({type:'reviewed_input_activity',...payload});
    assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt,before);
    pet.window.appProactive.receiveReviewedInputActivity({type:'reviewed_input_activity',lanlan_name:'Lan',timestamp:clock.now});
    assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt,clock.now);assert.equal(sends,2);
});

for(const change of ['character','socket','disconnect','unload'])test(`pending input is discarded after ${change}`,()=>{
    channels.length=0;queue.length=0;clock.now=5_000_000;
    const chat=createWindow('/chat_full',{electronFull:true});let sends=0;
    chat.window.lanlan_config={lanlan_name:'Lan'};
    chat.appState.socket={readyState:1,send:()=>sends++};
    chat.emit('input',chat.input);assert.equal(sends,1);
    clock.now+=100;chat.emit('input',chat.input);
    const pending=[...chat.timers.values()].find(x=>x.due===5_001_000);assert.ok(pending);
    if(change==='character')chat.window.lanlan_config.lanlan_name='Other';
    if(change==='socket')chat.appState.socket={readyState:1,send:()=>sends++};
    if(change==='disconnect')chat.appState.socket.readyState=3;
    if(change==='unload')for(const fn of chat.listeners.window.beforeunload||[])fn();
    clock.now=5_001_000;pending.fn();assert.equal(sends,1);
    clock.now+=1000;chat.window.lanlan_config.lanlan_name='Lan';
    chat.appState.socket={readyState:1,send:()=>sends++};chat.emit('input',chat.input);
    assert.equal(sends,2,'new input resumes on the current connection');
});


for(const scenario of ['role-switch','expired','delayed-valid'])test(`reviewed BroadcastChannel activity validates original role and time (${scenario})`,()=>{
 channels.length=0;queue.length=0;clock.now=6_000_000;
 const pet=createWindow('/'),chat=createWindow('/chat');flush();
 chat.emit('input',chat.input);flush();const initial=pet.window.getReviewedPNGTuberActivity().inputAt;
 clock.now+=100;chat.emit('input',chat.input);
 const trailing=[...chat.timers.values()].find(timer=>timer.due===6_001_000);assert.ok(trailing);
 if(scenario==='role-switch')chat.window.lanlan_config={lanlan_name:'Other'};
 clock.now=scenario==='expired'?6_006_000:6_001_000;trailing.fn();
 if(scenario==='delayed-valid')clock.now+=400;
 flush();assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt,scenario==='delayed-valid'?6_000_100:initial);
});

test('reviewed BroadcastChannel receiver rejects another role and expired activities',()=>{
 channels.length=0;queue.length=0;clock.now=7_000_000;
 const pet=createWindow('/'),chat=createWindow('/chat');flush();
 const channel=channels.find(x=>x.onmessage);
 for(const payload of [{lanlan_name:'Other',timestamp:clock.now},{lanlan_name:'Lan',timestamp:clock.now-6000}]){
  channel.onmessage({data:{type:'reviewed_input_activity',id:'foreign',rank:99,...payload}});
 }
 assert.equal(pet.window.getReviewedPNGTuberActivity().inputAt,0);
});
