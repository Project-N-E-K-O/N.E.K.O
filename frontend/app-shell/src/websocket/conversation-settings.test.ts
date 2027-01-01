import { afterEach, describe, expect, it, vi } from 'vitest';
import { initAppState } from '../foundation/app-state';
import { init as initSettingsStore } from '../settings/app-settings-store';
import { createConversationSettings } from './conversation-settings';
import type { WebSocketHost } from './types';

function start(core: Promise<Response>) {
    const fetch = vi.fn<typeof globalThis.fetch>().mockReturnValueOnce(core);
    // initAppState installs appState and appConst on this host before the WebSocket domain reads them.
    const host = Object.assign(new EventTarget(), { fetch }) as unknown as WebSocketHost;
    const setItem = vi.fn();
    vi.stubGlobal('window', host);
    vi.stubGlobal('localStorage', { getItem: () => null, setItem });
    vi.stubGlobal('fetch', fetch);
    initSettingsStore();
    initAppState();
    const settings = createConversationSettings({
        window: host, S: host.appState, C: host.appConst, mod: {},
    }, vi.fn());
    // The startup request is already in flight. Join it without opening settings.
    return { host, store: host.NekoSettingsStore, fetch, setItem, ready: settings.refreshCoreApiCapability() };
}

afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

describe('TTS preference before the first text reply', () => {
    it.each([
        [true, true],
        [false, false],
        [undefined, undefined],
        ['true', undefined],
    ] as const)('uses only a boolean from the existing Core request (%j)', async (disableTts, expected) => {
        const { host, store, fetch, setItem, ready } = start(Promise.resolve(Response.json({
            success: true, disableTts, supportsIndependentAsr: true,
        })));
        expect(store.get('disableTts')).toBeUndefined();
        await ready;
        expect(host.appState.coreApiSupportsIndependentAsr).toBe(true);
        expect(store.get('disableTts')).toBe(expected);
        expect(host.appState.speakerMuted).toBe(false);
        expect(fetch).toHaveBeenCalledExactlyOnceWith('/api/config/core_api', expect.objectContaining({ cache: 'no-store' }));
        expect(setItem).not.toHaveBeenCalled();
    });

    it('keeps the preference unknown on an unsuccessful response', async () => {
        vi.spyOn(console, 'warn').mockImplementation(() => {});
        const { store, ready } = start(Promise.resolve(Response.json({ success: false, disableTts: true })));
        await ready;
        expect(store.get('disableTts')).toBeUndefined();
    });

    it.each([true, false])('keeps the store value %s when an older Core response arrives late', async current => {
        let finish!: (response: Response) => void;
        const { host, store, fetch, ready } = start(new Promise(resolve => { finish = resolve; }));
        fetch.mockImplementation(async url => url === '/api/config/core_api'
            ? Response.json({ success: true, disableTts: current })
            : new Response(null, { status: 503 }));
        await store.read();
        expect(store.get('disableTts')).toBe(current);
        finish(Response.json({ success: true, disableTts: !current }));
        await ready;
        expect(host.appState.coreApiDisableTts).toBe(!current);
        expect(store.get('disableTts')).toBe(current);
    });
});
