/** @vitest-environment jsdom */
import { afterAll, afterEach, beforeAll, expect, it, vi } from 'vitest';
import { initCrossWindowBus } from './cross-window-bus';
import { initActionControl } from './action-control';
import { initAppTerminalControl } from './app-terminal-control';
import type { TerminalGlobals } from './terminal-types';
import { registerChatFeatures } from '../features';
import { ensureAppShellRegistry } from '../runtime-registry';
import { createVisitAndSettingsHandlers } from '../websocket/handlers/visit-and-settings';
import type { WebSocketServices } from '../websocket/services';
import { initAvatarUiButtonsBaseDomain } from '../avatar/floating-controls';
import {
    _nekoIdleCat1AmbientSoundState as cat, _nekoIdleSleepSoundState as sleep,
} from '../avatar/floating-controls/cat-resources';
import {
    _playNekoIdleCat1AmbientSound, _playNekoIdleCat1DragSound, _playNekoIdleSleepSound,
} from '../avatar/cat-playground/idle-actions-and-audio';
import { _dryRunNekoCatMindActionProvider } from '../avatar/cat-playground/idle-assets-and-question';

const state = {
    socket: {}, proactiveChatEnabled: true, proactiveMusicEnabled: true, proactiveChatInterval: 30,
    isRecording: false, userRecentSpeechTime: 0, gameRouteActive: false,
    isPlaying: false, isProactiveChatRunning: false, isSwitchingCatgirl: false,
};
const role = { lanlan_name: 'A' };
const started = vi.fn();
const stopped = vi.fn();
let setting: (change: { key: string; value: boolean }) => void;
let peer: (data: object) => void;

const handlers = createVisitAndSettingsHandlers({ window, assistant: {}, visit: {} } as unknown as WebSocketServices);
function snapshot(quiet: boolean, name = 'A') {
    handlers.role_action_state({ type: 'role_action_state', lanlan_name: name, quiet });
}

beforeAll(() => {
    vi.useFakeTimers();
    vi.stubGlobal('BroadcastChannel', class {
        onmessage?: (event: { data: object }) => void;
        constructor() { peer = data => this.onmessage?.({ data }); }
        postMessage() {}
        close() {}
    });
    vi.stubGlobal('Audio', class extends EventTarget {
        paused = false;
        play() { started(); return Promise.resolve(); }
        pause() { this.paused = true; stopped(); }
    });
    Object.assign(window, { appState: state, lanlan_config: role });
    vi.stubGlobal('NekoSettingsStore', { subscribe(listener: typeof setting) { setting = listener; } });
    initCrossWindowBus();
    initActionControl();
    expect(window.nekoActions).toBeUndefined();
    document.documentElement.setAttribute('data-neko-role-runtime', '1');
    const registry = ensureAppShellRegistry();
    registerChatFeatures(registry);
    registry.initDomain('app-proactive');
    initAvatarUiButtonsBaseDomain();
    expect(window.nekoActions).toBeDefined();
});

afterEach(() => {
    state.proactiveChatEnabled = state.proactiveMusicEnabled = true;
    state.isRecording = state.gameRouteActive = false;
    localStorage.removeItem('neko.idleCatAudio.enabled');
    vi.stubGlobal('nekoMusicRecommendations', undefined);
    vi.stubGlobal('isMusicOccupied', undefined);
    vi.stubGlobal('nekoTerminalControl', undefined);
    history.replaceState(null, '', '/');
    snapshot(false);
    vi.setSystemTime(Date.now() + 3000);
    vi.clearAllMocks();
});

afterAll(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

it('invalidates only the current role on an effective quiet transition, including while audio starts', async () => {
    const ticket = window.nekoActions!.capture('music');
    snapshot(true, 'B');
    expect(ticket.allowed()).toBe(true);
    cat.active = true;
    const onStarted = vi.fn();
    const results: string[] = [];
    window.addEventListener('neko:cat-mind:action-result', event => {
        results.push((event as CustomEvent).detail.result);
    }, { once: true });
    expect(_playNekoIdleCat1AmbientSound(cat.token, { onStarted })).toBe(true);
    const audio = cat.audio;
    snapshot(true);
    snapshot(false);
    await Promise.resolve();
    audio.dispatchEvent(new Event('ended'));
    expect(onStarted).not.toHaveBeenCalled();
    expect(stopped).toHaveBeenCalledTimes(1);
    expect(results).toEqual(['cancelled']);
    expect(ticket.current()).toBe(false);
    expect(window.nekoActions!.capture('ambient').allowed()).toBe(true);
});

it('keeps unsolicited sound out of work and occupied time while allowing a manual drag', () => {
    snapshot(true);
    cat.active = true;
    sleep.tier = 'cat2';
    expect(_dryRunNekoCatMindActionProvider('cat1_social_ping').reason).toBe('ambient_audio_unavailable');
    expect(_dryRunNekoCatMindActionProvider('cat1_idle_random').reason).not.toBe('ambient_audio_unavailable');
    expect(_playNekoIdleCat1AmbientSound(cat.token)).toBe(false);
    expect(_playNekoIdleSleepSound('cat2', sleep.token)).toBe(false);
    _playNekoIdleCat1DragSound('cat1');
    expect(started).toHaveBeenCalledTimes(1);
    snapshot(false);
    state.isPlaying = true;
    expect(_playNekoIdleSleepSound('cat2', sleep.token)).toBe(false);
    state.isPlaying = false;
    expect(_playNekoIdleSleepSound('cat2', sleep.token)).toBe(true);
    window.dispatchEvent(new Event('neko-assistant-speech-start'));
    expect(sleep.audio).toBeNull();
    expect(stopped).toHaveBeenCalledTimes(1);
});

it('stops an active idle sound when the system effects channel is muted', () => {
    let volume = 1;
    vi.stubGlobal('getSfxGain', () => volume);
    sleep.tier = 'cat3';
    expect(_playNekoIdleSleepSound('cat3', sleep.token)).toBe(true);
    volume = 0;
    window.dispatchEvent(new CustomEvent('neko:volume-changed', { detail: { channel: 'sfx' } }));
    volume = 1;
    expect(stopped).toHaveBeenCalledTimes(1);
    expect(sleep.audio).toBeNull();
});

it('revokes pending music on local composer edits and the existing Chat-to-Pet input relay', () => {
    document.body.innerHTML = '<div id="react-chat-window-root"><textarea class="composer-input"></textarea></div>';
    const ticket = window.nekoActions!.capture('music');
    document.querySelector('textarea')!.dispatchEvent(new Event('input', { bubbles: true }));
    expect(ticket.current()).toBe(false);
    const next = window.nekoActions!.capture('music');
    expect(next.allowed()).toBe(false);
    vi.setSystemTime(Date.now() + 3000);
    expect(next.allowed()).toBe(true);
    peer({ type: 'user_input_reset', id: 'chat' });
    expect(next.current()).toBe(false);
});

it('does not reuse a ticket after a role switch and return, socket replacement or muting', () => {
    const original = window.nekoActions!.capture('music');
    role.lanlan_name = 'B';
    expect(original.current()).toBe(false);
    window.dispatchEvent(new Event('neko-character-switch-settled'));
    role.lanlan_name = 'A';
    window.dispatchEvent(new Event('neko-character-switch-settled'));
    expect(original.current()).toBe(false);
    const reconnected = window.nekoActions!.capture('music');
    state.socket = {};
    expect(reconnected.current()).toBe(false);
    state.proactiveMusicEnabled = false;
    expect(window.nekoActions!.capture('music').allowed()).toBe(false);
    state.proactiveMusicEnabled = true;
});

it.each(['proactiveChatEnabled', 'proactiveMusicEnabled'] as const)(
    'keeps pet effects independent when %s changes, while revoking automatic music', key => {
        const music = window.nekoActions!.capture('music');
        const sound = window.nekoActions!.capture('ambient');
        cat.active = true;
        expect(_playNekoIdleCat1AmbientSound(cat.token)).toBe(true);
        state[key] = false;
        setting({ key, value: false });
        expect(window.nekoActions!.capture('music').allowed()).toBe(false);
        expect(window.nekoActions!.capture('ambient').allowed()).toBe(true);
        expect(sound.allowed()).toBe(true);
        expect(stopped).not.toHaveBeenCalled();
        cat.audio.dispatchEvent(new Event('ended'));

        sleep.tier = 'cat2';
        expect(_playNekoIdleSleepSound('cat2', sleep.token)).toBe(true);
        sleep.audio.dispatchEvent(new Event('ended'));
        state[key] = true;
        expect(music.current()).toBe(false);
    }
);

it('still honors the independent cat audio preference with proactive chat off', () => {
    state.proactiveChatEnabled = false;
    cat.active = true;
    sleep.tier = 'cat3';
    localStorage.setItem('neko.idleCatAudio.enabled', 'false');
    expect(_playNekoIdleCat1AmbientSound(cat.token)).toBe(false);
    expect(_playNekoIdleSleepSound('cat3', sleep.token)).toBe(false);
    expect(started).not.toHaveBeenCalled();
    localStorage.setItem('neko.idleCatAudio.enabled', 'true');
    expect(_playNekoIdleCat1AmbientSound(cat.token)).toBe(true);
    cat.audio.dispatchEvent(new Event('ended'));
});

it('lets the pet play an effect even when another window schedules chat', () => {
    peer({ type: 'heartbeat', id: '!', rank: 0 });
    const allowed = window.nekoActions!.capture('ambient').allowed();
    peer({ type: 'goodbye', id: '!' });
    expect(allowed).toBe(true);
});

it('yields to the music player while ignoring an unanswered recommendation card', () => {
    vi.stubGlobal('nekoMusicRecommendations', { hasPending: () => true });
    cat.active = true;
    expect(_playNekoIdleCat1AmbientSound(cat.token)).toBe(true);
    vi.stubGlobal('isMusicOccupied', () => true);
    window.dispatchEvent(new Event('neko-music-playback-change'));
    expect(cat.audio).toBeNull();
    expect(_playNekoIdleCat1AmbientSound(cat.token)).toBe(false);
});

it.each(['/chat', '/chat_full'])('never plays pet effects in the separate %s window', path => {
    history.replaceState(null, '', path);
    expect(window.nekoActions!.capture('ambient').allowed()).toBe(false);
    expect(window.nekoActions!.capture('music').allowed()).toBe(true);
});

it('still yields to recent voice input, a read-only terminal and active gameplay', () => {
    const ticket = window.nekoActions!.capture('ambient');
    state.isRecording = true;
    state.userRecentSpeechTime = Date.now();
    expect(ticket.allowed()).toBe(false);
    state.isRecording = false;
    vi.stubGlobal('nekoTerminalControl', { blocksProactive: () => true });
    expect(ticket.allowed()).toBe(false);
    vi.stubGlobal('nekoTerminalControl', undefined);
    state.gameRouteActive = true;
    expect(ticket.allowed()).toBe(false);
    state.gameRouteActive = false;
    expect(ticket.allowed()).toBe(true);
});

it('stops playing pet effects on losing control and keeps them on controller scope updates', async () => {
    state.socket = { readyState: WebSocket.OPEN, send: vi.fn() };
    initAppTerminalControl();
    const control = (window as unknown as TerminalGlobals).nekoTerminalControl!;
    cat.active = true;
    sleep.tier = 'cat3';
    const onStarted = vi.fn();
    for (const [sound, play] of [
        [sleep, () => _playNekoIdleSleepSound('cat3', sleep.token, { onStarted })],
        [cat, () => _playNekoIdleCat1AmbientSound(cat.token, { onStarted })],
    ] as const) {
        expect(play()).toBe(true);
        await vi.advanceTimersByTimeAsync(0);
        expect(onStarted).toHaveBeenCalledTimes(1);
        const audio = sound.audio;
        control.receive({ event: 'action_scope', action_scope: 'pet-A' });
        window.dispatchEvent(new Event('neko:action-scope-changed'));
        expect(audio.paused).toBe(false);

        control.receive({ event: 'role', role: 'readonly' });
        expect(audio.paused).toBe(true);
        expect(sound.audio).toBeNull();
        expect(play()).toBe(false);
        control.receive({ event: 'role', role: 'readonly' });
        control.receive({ event: 'role', role: 'controller' });
        expect(stopped).toHaveBeenCalledTimes(1);
        expect(started).toHaveBeenCalledTimes(1);
        vi.clearAllMocks();
    }
});
