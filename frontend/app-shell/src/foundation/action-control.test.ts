/** @vitest-environment jsdom */
import { afterAll, afterEach, beforeAll, expect, it, vi } from 'vitest';
import { initActionControl } from './action-control';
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
    isPlaying: false, isProactiveChatRunning: false, isSwitchingCatgirl: false,
};
const role = { lanlan_name: 'A' };
const started = vi.fn();
const stopped = vi.fn();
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
