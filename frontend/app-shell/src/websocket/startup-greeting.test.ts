import { afterEach, describe, expect, it, vi } from 'vitest';
import { createStartupGreeting } from './startup-greeting';
import type { WebSocketHost } from './types';

const reason = 'yui15-after-chat';

function setup() {
    vi.useFakeTimers();
    vi.stubGlobal('localStorage', { getItem: () => null });
    vi.stubGlobal('document', { querySelectorAll: () => [], body: { classList: { contains: () => false } } });
    vi.stubGlobal('WebSocket', { OPEN: 1 });
    vi.spyOn(console, 'log').mockImplementation(() => {});
    const sent: Record<string, unknown>[] = [];
    const host = Object.assign(new EventTarget(), {
        universalTutorialManager: {},
        live2dManager: {},
        Yui15AfterChat: { pending: true, presented: false },
    }) as unknown as WebSocketHost;
    const state: WebSocketHost['appState'] = {
        _modelReady: true, conversationLanguageHydrated: true,
        socket: { readyState: 1, send: (json: string) => sent.push(JSON.parse(json)) },
    };
    const greeting = createStartupGreeting({ window: host, S: state, C: host.appConst, mod: {} }, {
        getConversationLanguageForCurrentCharacter: () => 'zh-CN',
        getExplicitConversationLanguageForCurrentCharacter: () => 'ja',
    } as Parameters<typeof createStartupGreeting>[1]);
    const start = () => {
        greeting._markGreetingCheckPending(false, 'ws-open');
        greeting.sendStartupGreetingReleaseRequest('ws-open');
    };
    const release = (why = 'tutorial-completed') => host.dispatchEvent(
        new CustomEvent('neko:startup-greeting-release', { detail: { released: true, reason: why } }),
    );
    const settle = (presented: boolean) => {
        host.Yui15AfterChat = { pending: false, presented };
        host.dispatchEvent(new Event('neko:yui15-after-chat-settled'));
    };
    return { host, state, greeting, sent, start, release, settle };
}

afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe('startup greeting after the desktop lesson', () => {
    it.each(['seatSkipped', 'seatInterrupted'])('does not keep a released seat blocking the greeting (%s)', flag => {
        const f = setup();
        const entry: Record<string, unknown> = { started: true, completed: false, updatedAt: Date.now() };
        const days: Record<string, unknown> = { 1: entry };
        vi.stubGlobal('localStorage', { getItem: () => JSON.stringify({ days }) });
        delete f.host.Yui15AfterChat;
        f.start();
        f.release();
        expect(f.sent).toHaveLength(0);
        entry[flag] = true;
        expect(f.greeting.isNewUserIcebreakerPeriodActive()).toBe(false);
        // Skip stays silent. Already pending greeting checks have their own retry.
        vi.advanceTimersByTime(800);
        expect(f.sent.map(item => item.reason)).toEqual(['tutorial-completed']);
        expect(vi.getTimerCount()).toBe(0);
        f.host.newUserIcebreaker = { getActiveSession: () => ({}) };
        expect(f.greeting.isNewUserIcebreakerPeriodActive()).toBe(true);
        delete f.host.newUserIcebreaker;
        days[2] = { triggeredAt: Date.now() };
        expect(f.greeting.isNewUserIcebreakerPeriodActive()).toBe(true);
        delete days[2];
        entry[flag] = 'true';
        expect(f.greeting.isNewUserIcebreakerPeriodActive()).toBe(true);
    });

    it('uses the same language and session handshake once after chat appears, with no delayed greeting', () => {
        const f = setup();
        f.start();
        f.release();
        vi.advanceTimersByTime(6000);
        f.greeting._sendGreetingCheckIfReady();
        expect(f.sent).toEqual([]);
        f.settle(true);
        f.settle(true);
        f.host.dispatchEvent(new Event('neko:new-user-icebreaker-ended'));
        vi.advanceTimersByTime(70000);
        expect(f.sent).toEqual([{ action:'greeting_check', is_switch:false, render_language:'zh-CN', language:'ja', reason }]);
        expect(f.state._greetingCheckPending).toBe(false);
        expect(vi.getTimerCount()).toBe(0);
    });

    it('syncs the session silently when the player leaves to answer the door', () => {
        const f = setup();
        f.start();
        f.host.Yui15AfterChat = { pending:false, presented:false, suppressGreeting:true };
        f.release();
        vi.advanceTimersByTime(70000);
        expect(f.sent).toEqual([{ action:'greeting_check', is_switch:false, render_language:'zh-CN', language:'ja', reason }]);
        expect(vi.getTimerCount()).toBe(0);
    });

    it.each([true,false])('preserves the ordinary opener if handoff failed before release: %s', early => {
        const f = setup();
        f.start();
        if (early) f.settle(false);
        expect(f.sent).toEqual([]);
        f.release();
        if (!early) f.settle(false);
        vi.advanceTimersByTime(70000);
        expect(f.sent.map(item=>item.reason)).toEqual(['tutorial-completed']);
    });

    it('keeps waiting when the finale is still playing without the ordinary manager lock', () => {
        const f = setup();
        f.host.NekoYui15 = {active:true};
        f.host.Yui15AfterChat.pending = false;
        f.start();
        vi.advanceTimersByTime(65000);
        expect(f.sent).toEqual([]);
        f.host.NekoYui15.active = false;
        f.host.Yui15AfterChat.pending = true;
        f.release();
        f.settle(true);
        expect(f.sent.map(item=>item.reason)).toEqual([reason]);
        expect(vi.getTimerCount()).toBe(0);
    });

    it('sends a silent handshake at the existing deadline even during a long first-day tray visit', () => {
        const f = setup();
        f.host.newUserIcebreaker = {getActiveSession: () => ({})};
        f.start();
        f.release();
        vi.advanceTimersByTime(64999);
        expect(f.sent).toEqual([]);
        vi.advanceTimersByTime(1);
        f.settle(false);
        vi.advanceTimersByTime(5000);
        expect(f.sent.map(item=>item.reason)).toEqual([reason]);
        expect(vi.getTimerCount()).toBe(0);
    });

    it('covers release before socket open, model readiness, retry and a reconnect after closing', () => {
        const f = setup();
        f.host.__NEKO_STARTUP_GREETING_RELEASED__ = {released:true,reason:'tutorial-completed'};
        f.state._modelReady = false;
        f.state.conversationLanguageHydrated = false;
        f.start();
        f.settle(true);
        f.host.dispatchEvent(new Event('vrm-model-loaded'));
        expect(f.sent).toEqual([]);
        f.state.conversationLanguageHydrated = true;
        f.state.isPlaying = true;
        f.greeting._sendGreetingCheckIfReady();
        expect(f.sent).toEqual([]);
        f.state.isPlaying = false;
        vi.advanceTimersByTime(800);
        f.greeting._markGreetingCheckPending(false,'ws-open');
        f.greeting._sendGreetingCheckIfReady();
        expect(f.sent.map(item=>item.reason)).toEqual([reason,reason]);
    });

    it('keeps switches, unrelated sessions, skips and cat returns independent', () => {
        const f = setup();
        f.start();
        f.release();
        f.greeting._resetGreetingCheckRetry(true);
        f.greeting._markGreetingCheckPending(true,'character-switch');
        f.greeting._sendGreetingCheckIfReady();
        f.settle(true);
        f.host.dispatchEvent(new CustomEvent('neko:cat-greeting-check',{detail:{durationSeconds:181}}));
        delete f.host.Yui15AfterChat;
        f.start();
        f.release('tutorial-skipped');
        vi.advanceTimersByTime(70000);
        expect(f.sent).toHaveLength(3);
        expect(f.sent[0]).toMatchObject({action:'greeting_check',reason:'character-switch',is_switch:true});
        expect(f.sent[1]).toMatchObject({action:'cat_greeting_check',cat_duration_seconds:181});
        expect(f.sent[2]).toMatchObject({action:'greeting_check',reason:'tutorial-skipped',is_switch:false});
    });
});
