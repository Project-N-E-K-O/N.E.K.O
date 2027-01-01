import fs from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import { beforeAll, describe, expect, it, vi } from 'vitest';
import type { AppShellRegistry } from '@neko/shared-contracts';
import { createAssistantTurn } from './assistant-turn';
import { appShellTestBuild, hostDocument, prepareHostInit, readBuiltShell, readExpandedTemplate, repoPath } from '../../test/built-shell';

const { JSDOM } = createRequire(import.meta.url)('jsdom');
const bundles = new Map<string, string>();

beforeAll(() => {
    for (const file of appShellTestBuild().entries) {
        bundles.set(file, readBuiltShell(file));
    }
});

class Socket {
    static OPEN = 1;
    static CONNECTING = 0;
    readyState = Socket.CONNECTING;
    sent: string[] = [];
    url: string;
    onopen!: () => void;
    onclose!: (event?: {code: number}) => void;
    onmessage!: (event: { data: unknown }) => void;
    _nekoDroppedTurnTerminal?: boolean;
    _nekoDroppedClosedGameSessionIds?: Record<string, boolean>;

    constructor(url: string) { this.url = url; }
    send(value: string) { this.sent.push(value); }
    deliver(payload: unknown) { this.onmessage({ data: JSON.stringify(payload) }); }
    open() { this.readyState = Socket.OPEN; this.onopen(); }
}

function renderer(pathname: string, initSrc?: string, hostDoc?: Document) {
    const page = pathname === '/' ? 'pet' : 'chat';
    const file = 'neko-' + page + '-shell.iife.js';
    const listeners = new Map<string, ((event: unknown) => void)[]>();
    const order: string[] = [];
    const events: unknown[] = [];
    const errors = vi.fn();
    const fetch = vi.fn((_url: string) => new Promise<unknown>(() => {}));
    const loadInspection = vi.fn(async (_url: string) => ({ handleScreenInspection: vi.fn() }));
    const intervals = new Map<number, () => void>();
    const timeouts = new Map<number, { fn: () => void; delay: number }>();
    let sequence = 0;
    const host = {
        location: { protocol: 'https:', host: 'neko.test', pathname },
        __NEKO_MULTI_WINDOW__: true,
        lanlan_config: { lanlan_name: '猫' },
        t: (key: string) => key,
        fetch,
        addEventListener(name: string, listener: (event: unknown) => void) {
            listeners.set(name, [...listeners.get(name) || [], listener]);
        },
        dispatchEvent(event: { type: string; detail: unknown }) {
            order.push(event.type);
            events.push(event.detail);
            for (const listener of listeners.get(event.type) || []) listener(event);
        },
        nekoVisitParentBridge: { onStateChange() { order.push('parent'); } },
        nekoVisitChat: { handleFrame() { order.push('visit'); } },
        enqueueIncomingAudioBlob: vi.fn(),
        appendReactChatBlocks: vi.fn(),
        handleCatgirlSwitch: vi.fn(),
        changeLanguage: vi.fn(),
        handleReactTaskOutcomeStage: vi.fn(),
        handleReactTaskOutcomeCommit: vi.fn(),
        connectWebSocket: undefined as unknown as () => void,
        appWebSocket: undefined as unknown as Record<string, (...args: unknown[]) => unknown>,
        __NEKO_APP_SHELL__: undefined as unknown as AppShellRegistry,
    };
    const state = {
        socket: null as Socket | null,
        suppressAssistantStreamUntilNextSession: true,
        settingsHydrated: true,
        independentAsrAuthoritative: true,
        independentAsrEnabled: true,
    };
    const context = vm.createContext({
        window: host,
        navigator: {},
        document: hostDoc ?? {
            baseURI: 'https://neko.test' + pathname,
            currentScript: null,
            documentElement: { setAttribute() {} },
            querySelectorAll: () => [],
            getElementById: () => null,
            addEventListener() {},
        },
        console: { log() {}, warn() {}, error: errors },
        fetch, Blob, URL, crypto, loadInspection, WebSocket: Socket,
        CustomEvent: class {
            type: string;
            constructor(type: string, init: object) { this.type = type; Object.assign(this, init); }
        },
        setInterval(fn: () => void) { intervals.set(++sequence, fn); return sequence; },
        clearInterval(id: number) { intervals.delete(id); },
        setTimeout(fn: () => void, delay: number) { timeouts.set(++sequence, { fn, delay }); return sequence; },
        clearTimeout(id: number) { timeouts.delete(id); },
    });
    // Intercept only the lazy loader. The built handler still computes its real URL.
    const source = bundles.get(file)!;
    const code = initSrc === undefined ? source : source.replace(
        /\bimport\((?=["']\/static\/dist\/app-shell\/neko-screen-inspection\.js["'])/, 'loadInspection(',
    );
    vm.runInContext(code, context, { filename: '/static/dist/app-shell/' + file + '?v=123' });
    const registry = host.__NEKO_APP_SHELL__;
    const init = () => {
        if (hostDoc) {
            // Isolate WebSocket side effects, but let the built entry decide
            // exactly when to install it in the real Pet / Chat document.
            const entry = prepareHostInit(hostDoc, name => name === 'websocket' && registry.initDomain(name));
            entry.run();
            expect(registry.isDomainInitialized('websocket')).toBe(false);
            for (const dependency of hostDoc.querySelectorAll('script[data-shell-dependency]')) {
                entry.complete(dependency);
            }
            expect(registry.isDomainInitialized('websocket')).toBe(true);
            return;
        }
        context.document.currentScript = { src: initSrc, dataset: { initDomain: 'websocket' } };
        try { vm.runInContext(bundles.get('init.js')!, context); }
        finally { context.document.currentScript = null; }
    };
    function activate() {
        Object.assign(host, { appState: state, appConst: { HEARTBEAT_INTERVAL: 20_000 } });
        init();
    }
    return { host, registry, state, init, activate, listeners, order, events, fetch, intervals, timeouts, errors, loadInspection, context };
}

function agentWarmupPage() {
    const { host, state, activate, fetch } = renderer('/chat');
    activate();
    const agent = Object.assign(host, {
        _agentStatusSnapshot: { flags: { marker: 'initial' } },
        _agentTaskMap: new Map<string, unknown>(),
        _agentBuiltinActivity: {} as Record<string, { marker: string }>,
        agentStateMachine: { updateCache: vi.fn() },
        AgentHUD: { showAgentTaskHUD: vi.fn(), updateAgentTaskHUD: vi.fn() },
    });
    host.connectWebSocket();
    const socket = state.socket!;
    function open(marker: string) {
        let release!: () => void;
        const ready = new Promise<void>(resolve => { release = resolve; });
        const data: Record<string, unknown> = {
            '/api/agent/health': {},
            '/api/agent/flags': { success: true, analyzer_enabled: true, agent_flags: { marker } },
            '/api/agent/state': { success: true, snapshot: { active_tasks: [
                { id: marker, status: 'running' },
                { id: 'foreign', lanlan_name: 'Other', status: 'running' },
            ] } },
            '/api/agent/builtin/activity': { activity: [{ group: 'browser', state: 'started', marker }] },
        };
        fetch.mockImplementation(url => url in data
            ? ready.then(() => ({ ok: true, json: () => data[url] }))
            : new Promise(() => {}));
        socket.open();
        return async () => {
            release();
            await new Promise<void>(resolve => setImmediate(resolve));
        };
    }
    return { agent, state, socket, open };
}

describe('Agent warmup ownership', () => {
    it.each(['replacement', 'character switch', 'closing socket'])('ignores a delayed response after %s', async reason => {
        const { agent, state, socket, open } = agentWarmupPage();
        const finish = open('stale');
        if (reason === 'replacement') {
            state.socket = null;
            agent.connectWebSocket();
            expect(state.socket).not.toBe(socket);
        } else if (reason === 'character switch') {
            agent.lanlan_config.lanlan_name = 'New';
        } else {
            socket.readyState = 2;
        }
        await finish();
        expect(agent._agentStatusSnapshot.flags.marker).toBe('initial');
        expect(agent._agentBuiltinActivity.browser).toBeUndefined();
        expect(agent._agentTaskMap.size).toBe(0);
        expect(agent.agentStateMachine.updateCache).not.toHaveBeenCalled();
        expect(agent.AgentHUD.updateAgentTaskHUD).not.toHaveBeenCalled();
    });

    it('keeps the newest snapshot when the same desktop proxy opens again', async () => {
        const { agent, open } = agentWarmupPage();
        const finishOld = open('old');
        const finishNew = open('new');
        await finishNew();
        await finishOld();
        expect(agent._agentStatusSnapshot.flags.marker).toBe('new');
        expect(agent._agentBuiltinActivity.browser.marker).toBe('new');
        expect([...agent._agentTaskMap.keys()]).toEqual(['new']);
        expect(agent.agentStateMachine.updateCache).toHaveBeenCalledTimes(1);
        expect(agent.AgentHUD.updateAgentTaskHUD).toHaveBeenCalledTimes(1);
    });
});

describe('Assistant turn diagnostics', () => {
    it.each([null, new Error('private response body')])('redacts subtitle and emotion failures (%#)', async failure => {
        const logError = vi.spyOn(console, 'error').mockImplementation(() => {});
        const logWarning = vi.spyOn(console, 'warn').mockImplementation(() => {});
        vi.useFakeTimers();
        try {
            const fullText = 'private synthetic subtitle';
            const host = {
                appState: {},
                appConst: { HEARTBEAT_INTERVAL: 20_000, VOICE_TRANSCRIPT_MERGE_WINDOW: 300 },
                _agentTaskMap: new Map(),
                fetch: vi.fn(),
                location: { hostname: 'neko.test' },
                t: (key: string) => key,
                AssistantTurnPipeline: { getSnapshot: () => ({ fullText }) },
                analyzeEmotion: vi.fn().mockRejectedValue(failure),
                translateAndShowSubtitle: vi.fn().mockRejectedValue(failure),
            };
            const turn = createAssistantTurn({ window: host, S: host.appState, C: host.appConst, mod: {} });
            turn.finalizeAssistantTurn('synthetic-turn');
            await vi.advanceTimersByTimeAsync(101);
            expect(host.translateAndShowSubtitle).toHaveBeenCalledWith(fullText);
            expect(host.analyzeEmotion).toHaveBeenCalledWith(fullText);
            expect(logError.mock.calls).toEqual([['console.translationProcessFailed']]);
            expect(logWarning.mock.calls).toEqual([['console.emotionAnalysisFailed']]);
        } finally {
            vi.useRealTimers();
            logError.mockRestore();
            logWarning.mockRestore();
        }
    });
});

describe('WebSocket app-shell registration', () => {
    it.each(['index', 'chat'])('activates synchronously in the %s template at the old dependency boundary', page => {
        const html = readExpandedTemplate(page + '.html');
        const fragment: DocumentFragment = JSDOM.fragment(html);
        const dist = '/static/dist/app-shell/';
        const slots = [...fragment.querySelectorAll('script[src]')].flatMap(script => {
            const src = script.getAttribute('src')!.split('?')[0];
            if (!src.startsWith(dist)) return [src];
            expect(script.matches('[async],[defer],[nomodule],[type="module"]'), src).toBe(false);
            if (src !== dist + 'init.js') return [src];
            const names = (script.getAttribute('data-init-domain') ?? '').split(',').map(name => name.trim());
            expect(names.every(Boolean), src).toBe(true);
            return names;
        });
        const required = [
            '/static/debug-health.js', dist + 'neko-terminal-boot.iife.js',
            'app-readonly-lock', 'app-terminal-control', 'session-control-store',
            dist + (page === 'index' ? 'neko-pet-shell.iife.js' : 'neko-chat-shell.iife.js'),
            'app-state', 'interpage', 'app-settings',
            page === 'index' ? '/static/avatar/avatar-reaction-bubble.js' : '/static/common-ui-hud.js',
            'app-plugin-views', 'app-agent', 'app-character', 'websocket',
            'game-route-sync', 'app-telemetry', 'app-buttons', 'app',
        ];
        expect(slots.filter(slot => required.includes(slot))).toEqual(required);
        expect(html).not.toContain('/static/app/app-websocket.js');
        expect(fs.existsSync(repoPath('static/app/app-websocket.js'))).toBe(false);
    });

    it.each([
        ['/', '/static/dist/app-shell/init.js?v=51', '?v=51'],
        ['/chat', 'https://neko.test/static/dist/app-shell/init.js?unrelated=1&v=a%2Bb%26c#fragment', '?v=a%2Bb%26c'],
        ['/chat_full', '/static/dist/app-shell/init.js?other=1', ''],
        ['/chat', 'https://[invalid', ''],
    ])('loads the inspection module lazily with the activation version on %s', (pathname, src, query) => {
        const { activate, host, state, loadInspection } = renderer(pathname, src);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        expect(loadInspection).not.toHaveBeenCalled();
        socket.deliver({ type: 'request_screen_inspection', operation: 'status', request_id: 'probe' });
        expect(loadInspection.mock.calls).toEqual([['/static/dist/app-shell/neko-screen-inspection.js' + query]]);
    });

    it.each(['/', '/chat', '/chat_full'])('retains the host version in lazy inspection after %s init.js returns', pathname => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        try {
            const { activate, host, state, loadInspection } = renderer(pathname, '', doc);
            activate();
            expect(doc.currentScript).toBeNull();
            host.connectWebSocket();
            const socket = state.socket!;
            socket.open();
            expect(loadInspection).not.toHaveBeenCalled();
            socket.deliver({ type: 'request_screen_inspection', operation: 'status', request_id: 'probe' });
            expect(loadInspection.mock.calls).toEqual([['/static/dist/app-shell/neko-screen-inspection.js?v=a%2Bb%26c']]);
        } finally {
            doc.defaultView!.close();
        }
    });

    it('excludes the socket from lightweight surfaces', () => {
        for (const file of ['neko-terminal-boot.iife.js', 'neko-avatar-buttons-base.iife.js', 'neko-minimized-preview.iife.js']) {
            const host: { __NEKO_APP_SHELL__?: AppShellRegistry } = {};
            vm.runInNewContext(bundles.get(file)!, { window: host });
            expect(host.__NEKO_APP_SHELL__?.hasDomain('websocket')).toBe(false);
        }
    });
});

it('keeps simultaneous album reads separate when chat windows share the pet socket', () => {
    const frame = { type: 'life_surface', revision: 'a', lanlan_name: '猫', mode: 'leisure',
        work: null, working: false, discover: false, can_read_memory: true, can_browse_album: true };
    const open = (path: string) => {
        const doc = hostDocument('chat.html', path);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate } = renderer(path, '', doc);
        const receive = vi.fn();
        host.addEventListener('neko:life-memory', receive);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        socket.deliver(frame);
        const snapshot = () => Reflect.get(host, '__nekoLifeSurface');
        let reader: string | undefined;
        const read = (album: string, article_key?: string) => {
            const action = { op: 'show_source', memory_request: 'story_1', album, article_key };
            expect(host.appWebSocket.sendLifeAction(snapshot(), action)).toBe(true);
            const payload = JSON.parse(socket.sent.at(-1)!);
            reader ??= payload.album_reader;
            expect(payload).toEqual({ ...action, action: 'life_surface', revision: 'a',
                album_reader: reader,
                memory_request: expect.stringMatching(/^[a-zA-Z0-9_-]{1,64}$/) });
            return payload.memory_request;
        };
        return { socket, receive, snapshot, read, reader: () => reader };
    };
    const compact = open('/chat');
    const full = open('/chat_full');
    const first = compact.read('first');
    const last = full.read('last');
    expect(compact.reader()).toMatch(/^[a-zA-Z0-9_-]{1,64}$/);
    expect(full.reader()).toMatch(/^[a-zA-Z0-9_-]{1,64}$/);
    expect(full.reader()).not.toBe(compact.reader());
    // Both renderers start their local sequence at story_1. The pet forwards
    // each response to both, including the renderer that did not request it.
    const respond = (memory_request: string, article: object | null) => {
        for (const window of [compact, full]) {
            window.socket.deliver({ ...frame, op: 'show_source', result: 'ok', memory_request, article,
                album_reader: 'unexpected-echo' });
        }
    };
    const journal = { key: 'jr', kind: 'journal', position: 1, total: 2, title: '第一篇', created: '2026-12-01', text: '故事' };
    const cover = { key: 'cv', kind: 'cover', position: 2, total: 2, title: '封面', created: '2026-12-02', image: 'print' };
    respond(last, cover);
    expect(compact.receive).not.toHaveBeenCalled();
    expect(compact.snapshot()).toEqual(frame);
    respond(first, journal);
    for (const [reader, article] of [[compact, journal], [full, cover]] as const) {
        expect(reader.receive).toHaveBeenCalledTimes(1);
        expect(reader.receive.mock.calls[0][0].detail).toMatchObject({ memory_request: 'story_1', article });
        expect(reader.snapshot()).toMatchObject({ memory_request: 'story_1', result: 'ok' });
        expect(reader.snapshot()).not.toHaveProperty('article');
        expect(reader.snapshot()).not.toHaveProperty('album_reader');
        expect(reader.receive.mock.calls[0][0].detail).not.toHaveProperty('album_reader');
    }
    const next = compact.read('next', journal.key);
    const previous = full.read('prev', cover.key);
    respond(first, journal); // Local request ID reused after a renderer remount.
    respond(previous, journal);
    respond(next, cover);
    expect(compact.receive.mock.calls[1][0].detail.article).toEqual(cover);
    expect(full.receive.mock.calls[1][0].detail.article).toEqual(journal);
    respond(compact.read('related', cover.key), journal);
    respond(full.read('first'), null);
    expect(compact.receive.mock.calls[2][0].detail.article).toEqual(journal);
    expect(full.receive.mock.calls[2][0].detail.article).toBeNull();
    expect(compact.receive).toHaveBeenCalledTimes(3);
    expect(full.receive).toHaveBeenCalledTimes(3);
    const missing = { kind: 'unavailable', key: 'gap', position: 2, total: 3 };
    respond(compact.read('next', journal.key), missing);
    expect(compact.receive.mock.calls[3][0].detail.article).toEqual(missing);
    expect(compact.snapshot()).not.toHaveProperty('article');
    expect(full.receive).toHaveBeenCalledTimes(3);
    respond(compact.read('prev', missing.key), journal);
    expect(compact.receive.mock.calls[4][0].detail.article).toEqual(journal);
});

it('retains one album reader through repeated panel closes but starts fresh on reconnect', () => {
    const doc = hostDocument('chat.html', '/chat');
    doc.documentElement.setAttribute('data-neko-role-runtime', '1');
    const { host, state, activate } = renderer('/chat', '', doc);
    activate();
    const connect = () => {
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        socket.deliver({ type: 'life_surface', revision: 'a', lanlan_name: '猫', mode: 'leisure',
            work: null, working: false, discover: false, can_read_memory: true, can_browse_album: true });
        return socket;
    };
    function send(action: object) {
        expect(host.appWebSocket.sendLifeAction(Reflect.get(host, '__nekoLifeSurface'), action)).toBe(true);
        return JSON.parse(state.socket!.sent.at(-1)!);
    }
    const socket = connect();
    const requests = new Set<string>();
    const readers = new Set<string>();
    for (let i = 0; i < 10; ++i) {
        const request = send({ op: 'show_source', memory_request: 'story_1', album: i % 2 ? 'first' : 'last' });
        requests.add(request.memory_request);
        readers.add(request.album_reader);
        host.dispatchEvent({ type: 'neko:life-memory-closed', detail: { memory_request: 'story_1' } });
    }
    expect(requests.size).toBe(10);
    expect(readers.size).toBe(1);
    expect(send({ op: 'show_source', memory_request: 'old', work_key: 'draft' })).not.toHaveProperty('album_reader');
    expect(send({ op: 'show_book' })).not.toHaveProperty('album_reader');
    socket.readyState = 3;
    expect(connect()).not.toBe(socket);
    const fresh = send({ op: 'show_source', memory_request: 'story_1', album: 'last' });
    expect(readers.has(fresh.album_reader)).toBe(false);
});

describe.each(['/', '/chat', '/chat_full'])('WebSocket in %s', pathname => {
    it('does not sample globals during bundle load, installs once and sends a version-safe handshake', () => {
        const { host, registry, state, init, activate, listeners, intervals, fetch, errors } = renderer(pathname);
        expect(fetch).not.toHaveBeenCalled();
        expect(listeners.size).toBe(0);
        expect(registry.hasDomain('websocket')).toBe(true);
        expect(registry.isDomainInitialized('websocket')).toBe(false);
        expect(init).toThrow(/appState, appConst/);
        activate();
        const api = host.appWebSocket;
        init();
        expect(host.appWebSocket).toBe(api);
        expect(fetch).toHaveBeenCalledTimes(1);
        expect(listeners.get('neko:cat-greeting-check')).toHaveLength(1);
        expect(host.connectWebSocket).toBe(api.connectWebSocket);
        host.connectWebSocket();
        const socket = state.socket!;
        expect(socket.url).toBe('wss://neko.test/ws/%E7%8C%AB?caps=task_outcome,spoken_delta');
        socket.open();
        expect(state.suppressAssistantStreamUntilNextSession).toBe(false);
        host.connectWebSocket();
        expect(state.socket).toBe(socket);
        socket.send(JSON.stringify({ action: 'start_session', request_id: 'same-id' }));
        const handshake = JSON.parse(socket.sent.at(-1)!);
        expect(handshake).toMatchObject({ action: 'start_session', request_id: 'same-id', independent_asr_enabled: true });
        expect(handshake.lifecycle_trace).toMatch(/^app-(pet|chat)-shell\.js:\d+:\d+(;app-[a-z-]+\.js:\d+:\d+){0,3}$/);
        expect(intervals.size).toBe(1);
        for (const tick of intervals.values()) tick();
        expect(JSON.parse(socket.sent.at(-1)!)).toEqual({ action: 'ping' });
        expect(errors).not.toHaveBeenCalled();
    });

    it('passes a Duplex handoff only to the acknowledged audio restart', () => {
        const { host, state, activate, timeouts } = renderer(pathname);
        Object.assign(host, {
            sessionStartNotificationIsRetired: () => false,
            sessionStartClaimSeq: () => 1,
            sessionStartsSince: () => false,
        });
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const accepted = vi.fn();
        Object.assign(state, {
            sessionStartedResolver: accepted, _pendingSessionStartMode: 'audio',
            _pendingSessionStartRequestId: 'active',
        });
        const frame = { type: 'session_started', input_mode: 'audio', microphone_route: 'native', duplex_handoff: true };
        socket.deliver({ ...frame, request_id: 'stale' });
        for (const timer of timeouts.values()) if (timer.delay === 500) timer.fn();
        expect(accepted).not.toHaveBeenCalled();
        socket.deliver({ ...frame, request_id: 'active' });
        for (const timer of timeouts.values()) if (timer.delay === 500) timer.fn();
        expect(accepted).toHaveBeenCalledExactlyOnceWith('audio', true);
    });

    it.each([false, true])('settles an old audio ack without clearing a newer text start (Duplex %s)', duplex => {
        const { host, state, activate, timeouts } = renderer(pathname);
        Object.assign(host, {
            sessionStartNotificationIsRetired: () => false,
            sessionStartClaimSeq: () => 1,
            sessionStartsSince: () => true,
        });
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const audio = vi.fn();
        const text = vi.fn();
        const slot = Object.assign(state, {
            sessionStartedResolver: audio, _pendingSessionStartMode: 'audio', _pendingSessionStartRequestId: 'A',
        });
        socket.deliver({
            type: 'session_started', request_id: 'A', input_mode: 'audio', microphone_route: 'native',
            ...(duplex ? { duplex_handoff: true } : {}),
        });
        Object.assign(slot, {
            sessionStartedResolver: text, _pendingSessionStartMode: 'text', _pendingSessionStartRequestId: 'B',
        });
        for (const timer of timeouts.values()) if (timer.delay === 500) timer.fn();
        expect(audio.mock.calls).toEqual([duplex ? ['audio', true] : ['audio']]);
        expect(text).not.toHaveBeenCalled();
        expect(slot.sessionStartedResolver).toBe(text);
        expect(slot._pendingSessionStartMode).toBe('text');
        expect(slot._pendingSessionStartRequestId).toBe('B');
    });

    it('renders the deferred Duplex capability once as a local toast', () => {
        const { host, state, activate } = renderer(pathname);
        const toast = vi.fn();
        Object.assign(host, { showStatusToast: toast });
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        toast.mockClear();
        socket.deliver({ type: 'status', message: JSON.stringify({ code: 'GEMINI_DUPLEX_TOOLS_DEFERRED' }) });
        expect(toast).toHaveBeenCalledExactlyOnceWith('errors.GEMINI_DUPLEX_TOOLS_DEFERRED', 5000);
    });

    it('keeps the failed voice start id on cleanup and leaves manual stops unscoped', () => {
        const { host, state, activate } = renderer(pathname);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        socket.send(JSON.stringify({ action: 'end_session', failed_start_request_id: 'window-b-1' }));
        expect(JSON.parse(socket.sent.at(-1)!)).toMatchObject({
            action: 'end_session', failed_start_request_id: 'window-b-1',
        });
        socket.send(JSON.stringify({ action: 'end_session' }));
        expect(JSON.parse(socket.sent.at(-1)!)).not.toHaveProperty('failed_start_request_id');
    });

    it.each(['capture', 'screen', 'duplex-screen', 'duplex-denied', 'duplex-ended', 'duplex-ended-error', 'takeover'])('scopes microphone restart cleanup to the %s phase', async phase => {
        const takeover = phase === 'takeover';
        const { host, state, activate, timeouts } = renderer(pathname);
        const mic = Object.assign(state, { isRecording: true, screenCaptureStream: null as object | null });
        let displaced = false;
        const stopped = vi.fn();
        const toast = vi.fn();
        const keepMic = phase === 'duplex-screen' || phase === 'duplex-denied';
        const ended = phase === 'duplex-ended' || phase === 'duplex-ended-error';
        const startScreenSharing = vi.fn(async () => {
            displaced = takeover;
            if (ended) {
                toast.mockClear();
                mic.isRecording = false;
                if (phase === 'duplex-ended') return;
            }
            if (phase === 'duplex-denied') return;
            throw new Error('screen failed');
        });
        Object.assign(host, {
            sessionStartClaimSeq: () => 1,
            sessionStartsSince: () => false,
            sessionStartSuperseded: () => displaced,
            supersededByAudioStart: () => displaced,
            voiceStartEpochIsCurrent: () => true,
            sessionStartIsCurrent: () => !displaced,
            sessionStartRequestId: () => 'restart-id',
            showStatusToast: toast,
            claimSessionStart: (_mode: string, resolve: (mode: string, handoff: boolean) => void) => {
                resolve('audio', keepMic || ended || takeover);
                return resolve;
            },
            releaseSessionStart: vi.fn(),
            startMicCapture: async () => {
                if (phase === 'capture') {
                    mic.isRecording = false;
                    throw new Error('microphone unavailable');
                }
                mic.isRecording = true;
                mic.screenCaptureStream = {};
                return true;
            },
            startScreenSharing,
            isManualScreenSharing: () => false,
            stopRecording: (options?: { notifyServer?: boolean }) => {
                // The capture module returns early after isRecording is reset.
                if (mic.isRecording && options?.notifyServer === false) stopped();
                mic.isRecording = false;
            },
        });
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        Object.assign(state, { _conversationLanguageHydration: Promise.resolve() });
        socket.deliver({ type: 'status', message: JSON.stringify({ code: 'CHARACTER_DISCONNECTED' }) });
        const restart = [...timeouts.values()].find(timer => timer.delay === 7500);
        expect(restart).toBeDefined();
        socket.sent.length = 0;
        await restart!.fn();
        expect(startScreenSharing).toHaveBeenCalledTimes(phase === 'capture' ? 0 : 1);
        expect(stopped).toHaveBeenCalledTimes(phase === 'screen' ? 1 : 0);
        expect(mic.isRecording).toBe(takeover || keepMic);
        if (keepMic) expect(toast).toHaveBeenCalledWith('errors.GEMINI_DUPLEX_SCREEN_RESUME_FAILED', 5000);
        const ends = socket.sent.map(frame => JSON.parse(frame)).filter(msg => msg.action === 'end_session');
        if (ended) expect(toast).not.toHaveBeenCalled();
        expect(ends).toHaveLength(takeover || keepMic || ended ? 0 : 1);
        if (!takeover && !keepMic && !ended) {
            expect(ends[0].failed_start_request_id).toBe('restart-id');
            expect(ends[0].capture_failed).toBe(phase === 'capture' ? true : undefined);
        }
    });

    it('keeps the pinned UID through reconnect and reconciles a rejected binding before retrying', async () => {
        const { host, state, activate, timeouts } = renderer(pathname);
        activate();
        const role = { pinnedName: '猫', pinnedUid: '', recover: vi.fn(async () => true) };
        Object.assign(host, { nekoWindowRole: role });
        host.connectWebSocket();
        expect(state.socket).toBeNull();
        role.pinnedUid = 'a'.repeat(32);
        host.connectWebSocket();
        const first = state.socket!;
        expect(new URL(first.url).searchParams.get('character_uid')).toBe(role.pinnedUid);
        host.connectWebSocket();
        first.onclose({ code: 4409 });
        expect(role.recover).not.toHaveBeenCalled();
        const second = state.socket!;
        second.onclose({ code: 4409 });
        await [...timeouts.values()].find(timer => timer.delay === 3000)!.fn();
        expect(role.recover).toHaveBeenCalledOnce();
        expect(state.socket).toBe(second);
    });

    it('routes synchronously, relays unknown visit frames and preserves per-window ownership', () => {
        const { host, state, activate, order, errors } = renderer(pathname);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.deliver({ type: 'visit_state_change', state: 'ready' });
        expect(order).toEqual(pathname === '/'
            ? ['neko-visit-frame', 'parent', 'visit']
            : ['neko-visit-frame', 'visit']);
        socket.deliver({ type: 'visit_future_feature' });
        expect(order.slice(-1)).toEqual(['neko-visit-frame']);
        for (const type of ['future_event', 'constructor', 'toString', '__proto__']) socket.deliver({ type });
        const audio = new Blob(['audio']);
        socket.onmessage({ data: audio });
        expect(host.enqueueIncomingAudioBlob).toHaveBeenCalledWith(audio);
        // Display-only posts and task outcomes are independent of stream suppression.
        socket.deliver({ type: 'chat_blocks', id: 'post' });
        socket.deliver({ type: 'task_outcome_stage', id: 'task' });
        socket.deliver({ type: 'task_outcome_commit', id: 'task' });
        expect(host.appendReactChatBlocks).toHaveBeenCalledWith({ type: 'chat_blocks', id: 'post' });
        expect(host.handleReactTaskOutcomeStage).toHaveBeenCalledTimes(1);
        expect(host.handleReactTaskOutcomeCommit).toHaveBeenCalledTimes(1);
        expect(errors).not.toHaveBeenCalled();
    });

    it('binds the studio to the live role, revision and controller without touching chat', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate, errors } = renderer(pathname, '', doc);
        let readonly = false;
        Object.assign(host, {
            nekoTerminalControl: {
                urlQuery: () => 'tid=local', isReadonly: () => readonly,
                receive: (msg: { role: string }) => { readonly = msg.role === 'readonly'; },
            },
        });
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const requests = () => socket.sent.map(frame => JSON.parse(frame)).filter(frame => frame.action === 'life_surface');
        expect(requests()).toEqual([{ action: 'life_surface', op: 'sync' }]);
        const snapshot = () => Reflect.get(host, '__nekoLifeSurface');
        const frame = { type: 'life_surface', revision: 'a', lanlan_name: '猫', mode: 'work', work: null, working: false, discover: false };
        socket.deliver(frame);
        const first = snapshot();
        expect(first).toEqual(frame);
        socket.deliver({ ...frame, lanlan_name: '乙' });
        expect(snapshot()).toBe(first);
        expect(host.appWebSocket.sendLifeAction(first, { op: 'compare' })).toBe(true);
        socket.deliver({ ...frame, revision: 'b' });
        expect(host.appWebSocket.sendLifeAction(first, { op: 'review' })).toBe(false);
        const second = snapshot();
        socket.deliver({ type: 'terminal_control', event: 'role', role: 'readonly' });
        expect(snapshot()).toBeNull();
        expect(host.appWebSocket.sendLifeAction(second, { op: 'reserve' })).toBe(false);
        expect(requests().slice(1)).toEqual([{ action: 'life_surface', op: 'compare', revision: 'a' }]);
        socket.deliver({ type: 'terminal_control', event: 'role', role: 'controller' });
        expect(requests().at(-1)).toEqual({ action: 'life_surface', op: 'sync' });
        const finished = { ...frame, mode: 'leisure', work: { key: 'same', complete: true, kind: 'cover', title: 'A', stage: 4 } };
        socket.deliver({ ...finished, discover: true });
        socket.deliver({ ...finished, revision: 'new-day' });
        expect(snapshot().discover).toBe(true);
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'displayed' })).toBe(true);
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'displayed' })).toBe(false);
        socket.deliver({ ...finished, revision: 'new-day' });
        expect(snapshot().discover).toBe(false);
        socket.deliver({ ...finished, discover: true });
        socket.deliver({ ...finished, work: { ...finished.work, key: 'different' } });
        expect(snapshot().discover).toBe(false);
        socket.onclose();
        expect(snapshot()).toBeNull();
        expect(host.appendReactChatBlocks).not.toHaveBeenCalled();
        expect(errors).not.toHaveBeenCalled();
    });

    it('refreshes an existing studio once on handback without losing a pending discovery', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate, errors } = renderer(pathname, '', doc);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const syncs = () => socket.sent.map(frame => JSON.parse(frame))
            .filter(frame => frame.action === 'life_surface' && frame.op === 'sync');
        const snapshot = () => Reflect.get(host, '__nekoLifeSurface');
        const visit = (action: string, visit_id = 'first') =>
            socket.deliver({ type: 'visit_state_change', action, visit_id, side: 'host' });
        const live = { type: 'life_surface', revision: 'before', lanlan_name: '猫', mode: 'leisure',
            creation_enabled: true, plan: { status: 'ready' } };
        socket.deliver(live);
        const before = snapshot();
        for (const action of ['started', 'ending_soon', 'wrap_up']) visit(action);
        expect(syncs()).toHaveLength(1);
        visit('ending');
        expect(syncs()).toHaveLength(2);
        expect(snapshot()).toBe(before);
        socket.deliver({ ...live, revision: 'after', creation_enabled: false, plan: null });
        visit('ending');
        visit('ended');
        expect(syncs()).toHaveLength(2);
        expect(snapshot()).toMatchObject({ revision: 'after', creation_enabled: false, plan: null });
        expect(host.appWebSocket.sendLifeAction(before, { op: 'review' })).toBe(false);

        const finished = { ...live, plan: null, work: { key: 'same', complete: true, kind: 'cover' } };
        socket.deliver({ ...finished, discover: true });
        visit('ended', 'early-exit');
        expect(syncs()).toHaveLength(3);
        socket.deliver({ ...finished, revision: 'same-work', discover: false });
        expect(snapshot().discover).toBe(true);
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'displayed' })).toBe(true);
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'displayed' })).toBe(false);
        expect(host.appendReactChatBlocks).not.toHaveBeenCalled();
        expect(errors).not.toHaveBeenCalled();
    });

    it('forwards an album transition once without reviving an in-flight read', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate } = renderer(pathname, '', doc);
        const received = vi.fn();
        const updates = vi.fn();
        host.addEventListener('neko:life-memory', received);
        host.addEventListener('neko:life-surface', updates);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const snapshot = () => Reflect.get(host, '__nekoLifeSurface');
        const frame = { type: 'life_surface', revision: 'a', lanlan_name: '猫', mode: 'work',
            work: { key: 'w', kind: 'journal', stage: 1 }, working: true, discover: false,
            can_read_memory: true, can_browse_album: true };
        socket.deliver(frame);
        const read = () => {
            const action = { op: 'show_source', memory_request: 'read', album: 'last' };
            expect(host.appWebSocket.sendLifeAction(snapshot(), action)).toBe(true);
            return JSON.parse(socket.sent.at(-1)!).memory_request;
        };
        const reply = (memory_request: string) => socket.deliver({
            ...frame, op: 'show_source', result: 'ok', memory_request, article: null,
        });
        const first = read();
        socket.deliver({ ...frame, op: 'sync', result: 'ok' });
        reply('other-window');
        reply(first);
        expect(received).toHaveBeenCalledTimes(1);
        const old = read();
        const changed = { ...frame, revision: 'b', work: { ...frame.work, stage: 2 } };
        socket.deliver({ ...changed, album_continues: true });
        socket.deliver({ ...changed, op: 'sync', result: 'ok' });
        reply(old);
        expect(updates.mock.calls.filter(([event]) => event.detail?.album_continues)).toHaveLength(1);
        expect(received).toHaveBeenCalledTimes(1);
        expect(snapshot()).toEqual({ ...changed, op: 'sync', result: 'ok' });
    });

    it('keeps the latest work state when an album read is dismissed before its reply', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate } = renderer(pathname, '', doc);
        const received = vi.fn();
        host.addEventListener('neko:life-memory', received);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const snapshot = () => Reflect.get(host, '__nekoLifeSurface');
        const frame = { type: 'life_surface', revision: 'a', lanlan_name: '猫', mode: 'leisure',
            work: null, working: false, discover: false, can_read_memory: true };
        socket.deliver(frame);
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'show_source', memory_request: 'closed' })).toBe(true);
        const request = JSON.parse(socket.sent.at(-1)!);
        host.dispatchEvent({ type: 'neko:life-memory-closed', detail: { memory_request: 'closed' } });
        const latest = { ...frame, revision: 'b', mode: 'work', working: true,
            work: { key: 'work-b', kind: 'journal', stage: 2, title: '新稿', complete: false } };
        const reply = { ...latest, op: 'show_source', result: 'ok', memory_request: request.memory_request,
            article: { text: 'dismissed text', source_image: 'dismissed image' } };
        socket.deliver({ ...reply, memory_request: 'other-window' });
        expect(snapshot()).toEqual(frame);
        socket.deliver(reply);
        expect(snapshot()).toEqual(latest);
        expect(received).not.toHaveBeenCalled();
        expect(host.appendReactChatBlocks).not.toHaveBeenCalled();
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'leisure' })).toBe(true);
        expect(JSON.parse(socket.sent.at(-1)!)).toMatchObject({ op: 'leisure', revision: 'b' });
        socket.deliver({ ...reply, revision: 'a' });
        expect(snapshot()).toEqual(latest);
    });

    it('uses the latest desk from a stale reader reply after an intervening update without reopening the story', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate } = renderer(pathname, '', doc);
        const received = vi.fn();
        host.addEventListener('neko:life-memory', received);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const snapshot = () => Reflect.get(host, '__nekoLifeSurface');
        const first = { type: 'life_surface', revision: 'a', lanlan_name: '猫', mode: 'leisure',
            work: null, working: false, discover: false, can_read_memory: true };
        socket.deliver(first);
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'show_source', memory_request: 'story' })).toBe(true);
        const request = JSON.parse(socket.sent.at(-1)!);
        socket.deliver({ ...first, revision: 'b', mode: 'work', opening: 'pending' });
        const latest = { ...first, revision: 'c', mode: 'work', working: true,
            work: { key: 'draft', kind: 'journal', stage: 1, title: '新稿', complete: false } };
        socket.deliver({ ...latest, op: 'show_source', result: 'stale', memory_request: request.memory_request });
        expect(snapshot()).toEqual(latest);
        expect(received).not.toHaveBeenCalled();
        expect(host.appWebSocket.sendLifeAction(snapshot(), { op: 'leisure' })).toBe(true);
        expect(JSON.parse(socket.sent.at(-1)!)).toMatchObject({ op: 'leisure', revision: 'c' });
    });

    it('delivers one requested pair only to the open studio, without caching the article', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate, errors } = renderer(pathname, '', doc);
        const received = vi.fn();
        host.addEventListener('neko:life-memory', received);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const snapshot = () => Reflect.get(host, '__nekoLifeSurface');
        const frame = { type: 'life_surface', revision: 'a', lanlan_name: '猫', mode: 'leisure',
            work: null, working: false, discover: false };
        const article = { text: 'a print', source_image: 'data:image/svg+xml;base64,QQ==' };
        const sent = new Map<string, string>();
        const read = (memory_request: string) => {
            const ok = host.appWebSocket.sendLifeAction(snapshot(), { op: 'show_source', memory_request });
            if (ok) sent.set(memory_request, JSON.parse(socket.sent.at(-1)!).memory_request);
            return ok;
        };
        const reply = (local: string) => socket.deliver({ ...frame, can_read_memory: true, op: 'show_source',
            memory_request: sent.get(local), result: 'ok', article });
        socket.deliver(frame);
        expect(read('older-server')).toBe(false);
        socket.deliver({ ...frame, can_read_memory: true });
        expect(host.appWebSocket.sendLifeAction(snapshot(), {
            op: 'show_source', memory_request: 'unsupported', album: 'last',
        })).toBe(false);
        expect(read('first')).toBe(true);
        host.dispatchEvent({ type: 'neko:life-memory-closed', detail: { memory_request: 'first' } });
        reply('first');
        expect(read('second')).toBe(true);
        reply('first');
        expect(received).not.toHaveBeenCalled();
        reply('second');
        reply('second');
        expect(received).toHaveBeenCalledTimes(1);
        expect(received.mock.calls[0][0].detail).toEqual({
            memory_request: 'second', revision: 'a', lanlan_name: '猫', article,
        });
        expect(snapshot()).not.toHaveProperty('article');
        expect(read('visit')).toBe(true);
        let visiting = true;
        Object.assign(host.nekoVisitChat, { isActive: () => visiting });
        host.dispatchEvent({ type: 'neko-visit-status-change', detail: { phase: 'active', active: true } });
        visiting = false;
        reply('visit');
        expect(read('rewrite')).toBe(true);
        socket.deliver({ ...frame, can_read_memory: true, revision: 'b' });
        reply('rewrite');
        expect(snapshot().revision).toBe('b');
        expect(received).toHaveBeenCalledTimes(1);
        expect(host.appendReactChatBlocks).not.toHaveBeenCalled();
        expect(errors).not.toHaveBeenCalled();
    });

    it('restores a missing studio once when a visit hands input back on the same socket', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate, errors } = renderer(pathname, '', doc);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        socket.open();
        const syncs = (ws: Socket) => ws.sent.map(frame => JSON.parse(frame))
            .filter(frame => frame.action === 'life_surface');
        const visit = (ws: Socket, action: string, visit_id = 'a') =>
            ws.deliver({ type: 'visit_state_change', action, visit_id, side: 'host' });
        // The initial sync goes unanswered while the visit owns input.
        for (const action of ['started', 'departed', 'ending_soon', 'wrap_up', 'voice_off']) visit(socket, action);
        visit(socket, 'ended', '');
        expect(syncs(socket)).toEqual([{ action: 'life_surface', op: 'sync' }]);
        visit(socket, 'ending');
        expect(syncs(socket)).toHaveLength(2);
        visit(socket, 'ending');
        visit(socket, 'ended');
        expect(syncs(socket)).toHaveLength(2);

        // A failed send cannot consume the fallback 'ended' for this visit.
        vi.spyOn(socket, 'send').mockImplementationOnce(() => { throw new Error('unavailable'); });
        visit(socket, 'ending', 'failed-send');
        visit(socket, 'ended', 'failed-send');
        expect(syncs(socket)).toHaveLength(3);

        // No 'ending' for an admission failure. An old connection cannot
        // consume the handback or trigger the new connection's subscription.
        socket.readyState = 3;
        host.connectWebSocket();
        const next = state.socket!;
        next.open();
        visit(socket, 'ended', 'b');
        expect(syncs(socket)).toHaveLength(3);
        expect(syncs(next)).toHaveLength(1);
        visit(next, 'ended', 'b');
        expect(syncs(next)).toHaveLength(2);
        // Promotion has its own sync. A delayed ended must not double it.
        let readonly = false;
        Object.assign(host, { nekoTerminalControl: {
            isReadonly: () => readonly,
            receive: (msg: { role: string }) => { readonly = msg.role === 'readonly'; },
        } });
        next.deliver({ type: 'terminal_control', event: 'role', role: 'readonly' });
        visit(next, 'ending', 'd');
        expect(syncs(next)).toHaveLength(2);
        next.deliver({ type: 'terminal_control', event: 'role', role: 'controller' });
        visit(next, 'ended', 'd');
        expect(syncs(next)).toHaveLength(3);
        // A live shelf refreshes at ending. Promotion then needs its own
        // snapshot, but a delayed ended must not trigger a third request.
        next.deliver({ type: 'life_surface', revision: 'again', lanlan_name: '猫', mode: 'work' });
        visit(next, 'ending', 'e');
        expect(syncs(next)).toHaveLength(4);
        next.deliver({ type: 'terminal_control', event: 'role', role: 'readonly' });
        next.deliver({ type: 'terminal_control', event: 'role', role: 'controller' });
        visit(next, 'ended', 'e');
        expect(syncs(next)).toHaveLength(5);
        expect(host.appendReactChatBlocks).not.toHaveBeenCalled();
        expect(errors).not.toHaveBeenCalled();
    });

    it('merges visit handback with socket restoration and discards it on a new role', () => {
        const doc = hostDocument(pathname === '/' ? 'index.html' : 'chat.html', pathname);
        doc.documentElement.setAttribute('data-neko-role-runtime', '1');
        const { host, state, activate } = renderer(pathname, '', doc);
        activate();
        host.connectWebSocket();
        const socket = state.socket!;
        const syncs = (ws: Socket) => ws.sent.map(frame => JSON.parse(frame))
            .filter(frame => frame.action === 'life_surface');
        const visit = (action: string, visit_id: string) =>
            socket.deliver({ type: 'visit_state_change', action, visit_id });
        const settle = () => {
            Object.assign(state, { isSwitchingCatgirl: false });
            host.dispatchEvent({ type: 'neko-character-switch-settled', detail: null });
        };
        socket.open();
        Object.assign(state, { isSwitchingCatgirl: true });
        visit('ending', 'first');
        expect(syncs(socket)).toHaveLength(1);
        state.socket = null;
        host.appWebSocket.syncLifeSurface();
        state.socket = socket;
        host.appWebSocket.syncLifeSurface();
        settle();
        visit('ended', 'first');
        expect(syncs(socket)).toHaveLength(2);

        // A failed switch can also leave the live studio and socket intact.
        socket.deliver({ type: 'life_surface', revision: 'live', lanlan_name: '猫', mode: 'work' });
        Object.assign(state, { isSwitchingCatgirl: true });
        visit('ending', 'deferred');
        visit('ended', 'deferred');
        expect(syncs(socket)).toHaveLength(2);
        settle();
        expect(syncs(socket)).toHaveLength(3);
        visit('ended', 'deferred');
        expect(syncs(socket)).toHaveLength(3);

        Object.assign(state, { isSwitchingCatgirl: true });
        visit('ending', 'second');
        socket.readyState = 3;
        host.lanlan_config.lanlan_name = '乙';
        host.connectWebSocket();
        const next = state.socket!;
        next.open();
        settle();
        visit('ended', 'second');
        expect(syncs(socket)).toHaveLength(3);
        expect(syncs(next)).toHaveLength(1);
    });

    it('keeps browser pairing on the live controlling window and clears it on handover', () => {
        const { host, state, activate, errors } = renderer(pathname);
        const pairing = { reset: vi.fn(), receive: vi.fn() };
        const finish = vi.fn();
        const rollback = vi.fn();
        let readonly = false;
        Object.assign(host, {
            nekoBrowserPairing: pairing,
            nekoTerminalControl: { urlQuery: () => 'tid=local', isReadonly: () => readonly, receive: vi.fn() },
            appButtons: { finishPairingPrompt: finish },
            reactChatWindowHost: { clearPendingRollbackDraft: rollback },
        });
        activate();
        host.connectWebSocket();
        const current = state.socket!;
        expect(pairing.reset).toHaveBeenCalledTimes(1);
        expect(host.appWebSocket.sendBrowserPairing('forget', 'r', 'p')).toBe(false);
        current.open();
        expect(host.appWebSocket.sendBrowserPairing('forget', 'r', 'p')).toBe(true);
        expect(JSON.parse(current.sent.at(-1)!)).toEqual({
            action: 'browser_pairing', op: 'forget', request_id: 'r', pairing_id: 'p',
        });
        current.deliver({ type: 'browser_pairing', prompt: true, request_id: 'r' });
        expect(finish).toHaveBeenCalledWith('r');
        expect(rollback).toHaveBeenCalledWith('r');
        expect(pairing.receive).toHaveBeenCalledTimes(1);
        current.deliver({ type: 'terminal_control', event: 'handover_pending' });
        expect(pairing.reset).toHaveBeenCalledTimes(2);
        readonly = true;
        expect(host.appWebSocket.sendBrowserPairing('forget', 'r', 'p')).toBe(false);
        current.onclose();
        expect(pairing.reset).toHaveBeenCalledTimes(3);
        expect(errors).not.toHaveBeenCalled();
    });

    it('rejects retired socket output, retaining switch and dropped terminal evidence across reconnects', () => {
        const { host, state, activate, errors, timeouts } = renderer(pathname);
        activate();
        host.connectWebSocket();
        const old = state.socket!;
        old.deliver({ type: 'conversation_settings_changed', ui_language: 'ja', ui_language_revision: 4 });
        host.lanlan_config.lanlan_name = 'New';
        host.connectWebSocket();
        const live = state.socket!;
        live.deliver({ type: 'conversation_settings_changed', ui_language: 'es', ui_language_revision: 3 });
        expect(host.changeLanguage.mock.calls).toEqual([['ja']]);
        old.open();
        old.onmessage({ data: new Blob(['retired']) });
        old.deliver({ type: 'chat_blocks' });
        old.deliver({ type: 'system', data: 'turn end' });
        old.deliver({ type: 'game_window_state_change', action: 'closed', session_id: 'g1', game_type: 'd' });
        old.deliver({ type: 'catgirl_switched', new_catgirl: 'Stale' });
        old.deliver({ type: 'catgirl_switched', new_catgirl: 'New', old_catgirl: '猫', switch_revision: 5 });
        old.onclose();
        expect(host.enqueueIncomingAudioBlob).not.toHaveBeenCalled();
        expect(host.appendReactChatBlocks).not.toHaveBeenCalled();
        expect(old._nekoDroppedTurnTerminal).toBe(true);
        expect(old._nekoDroppedClosedGameSessionIds?.g1).toBe(true);
        expect(host.handleCatgirlSwitch.mock.calls).toEqual([['New', '猫', { switchRevision: 5 }]]);
        expect(state.suppressAssistantStreamUntilNextSession).toBe(true);
        expect(state.socket).toBe(live);
        expect([...timeouts.values()].some(timer => timer.delay === 3000)).toBe(false);
        expect(errors).not.toHaveBeenCalled();
    });
});

describe('icebreaker speech handoff', () => {
    function playback(delayed = false) {
        const { host, state, activate, registry, timeouts, order, events, errors, context } = renderer('/');
        // The grace timer uses window.setTimeout, but clearTimeout is a VM global.
        Object.assign(host, { setTimeout: context.setTimeout });
        context.localStorage = { getItem: () => null };
        const stop = vi.fn();
        const slot = Object.assign(state, {
            assistantTurnId: 'current' as string | null,
            assistantSpeechActiveTurnId: delayed ? null : 'current',
            assistantTurnCompletedId: delayed ? 'current' : null,
            scheduledSources: [{ _nekoAssistantTurnId: 'queued', stop }],
            pendingAudioChunkMetaQueue: [], incomingAudioBlobQueue: [], audioBufferQueue: [],
            interruptedSpeechId: null as string | null,
            incomingAudioEpoch: 0, pendingDecoderReset: false,
        });
        activate();
        registry.initDomain('app-audio-playback');
        host.connectWebSocket();
        const activity = (extra: object) => state.socket!.deliver({
            type: 'user_activity', interrupted_speech_id: 'old-speech', ...extra,
        });
        const cancels = () => events.filter((_, i) => order[i] === 'neko-assistant-speech-cancel');
        function expire() {
            const timers = [...timeouts.entries()].filter(([, timer]) => timer.delay === 700);
            expect(timers).toHaveLength(1);
            const [id, timer] = timers[0];
            timeouts.delete(id);
            timer.fn();
        }
        return { slot, stop, activity, cancels, expire, errors };
    }

    it.each([false, true])('scopes the request to the handoff and its queue clear (delayed=%s)', delayed => {
        const { slot, stop, activity, cancels, expire, errors } = playback(delayed);
        activity({ icebreaker_request_id: 'icebreaker-tts-1' });
        if (delayed) {
            expect(cancels()).toEqual([]);
            expect(stop).not.toHaveBeenCalled();
            expire();
        }
        expect(errors).not.toHaveBeenCalled();
        expect(cancels()).toEqual([
            expect.objectContaining({ source: delayed ? 'user_activity_delayed' : 'user_activity',
                turnId: 'current', icebreakerRequestId: 'icebreaker-tts-1' }),
            expect.objectContaining({ source: 'clear_audio_queue_without_decoder_reset',
                turnId: 'queued', icebreakerRequestId: 'icebreaker-tts-1' }),
        ]);
        expect(stop).toHaveBeenCalledOnce();
        expect(slot.scheduledSources).toHaveLength(0);
        expect(slot.assistantTurnId).toBeNull();
        expect(slot.interruptedSpeechId).toBe('old-speech');
        expect(slot.pendingDecoderReset).toBe(true);

        slot.scheduledSources.push({ _nekoAssistantTurnId: 'next', stop });
        activity({ request_id: 'ordinary' });
        expect(cancels()).toHaveLength(4);
        for (const event of cancels().slice(2)) expect(event).not.toHaveProperty('icebreakerRequestId');
    });

    it('a handoff without a current turn or queued audio does not manufacture a second cancel', () => {
        const { slot, activity, cancels, errors } = playback();
        slot.assistantTurnId = null;
        slot.assistantSpeechActiveTurnId = null;
        slot.scheduledSources.length = 0;
        activity({ icebreaker_request_id: 'icebreaker-tts-2' });
        expect(errors).not.toHaveBeenCalled();
        expect(cancels()).toEqual([
            expect.objectContaining({ source: 'user_activity', icebreakerRequestId: 'icebreaker-tts-2' }),
        ]);
        expect(cancels()[0]).not.toHaveProperty('turnId');
    });

    it.each([undefined, 'replacement'])('a newer activity uses only its own request id (%s)', id => {
        const { activity, cancels, expire } = playback(true);
        activity({ icebreaker_request_id: 'replaced' });
        activity({ icebreaker_request_id: id });
        expire();
        expect(cancels()).toHaveLength(2);
        for (const event of cancels()) {
            if (id) expect(event).toHaveProperty('icebreakerRequestId', id);
            else expect(event).not.toHaveProperty('icebreakerRequestId');
        }
    });

    it('a resumed turn suppresses the delayed cancellation and its handoff marker', () => {
        const { slot, activity, cancels, expire, stop } = playback(true);
        activity({ icebreaker_request_id: 'resumed' });
        slot.assistantSpeechActiveTurnId = 'current';
        expire();
        expect(cancels()).toEqual([]);
        expect(stop).not.toHaveBeenCalled();
        activity({ icebreaker_request_id: { id: 'malformed' } });
        expect(cancels()).toHaveLength(2);
        for (const event of cancels()) expect(event).not.toHaveProperty('icebreakerRequestId');
    });
});
