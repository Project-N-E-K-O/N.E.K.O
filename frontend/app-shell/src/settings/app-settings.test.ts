import { afterEach, describe, expect, it, vi } from 'vitest';
import { ensureAppShellRegistry } from '../runtime-registry';
import type { SettingsApi, SettingsStore, Snapshot } from './conversation-settings-contracts';

interface TestWindow extends EventTarget {
    appSettings?: SettingsApi;
    saveNEKOSettings?: SettingsApi['saveSettings'];
    NekoSettingsStore?: SettingsStore;
}

function fakeWindow() {
    const host: TestWindow = new EventTarget();
    const local = new Map<string, string>();
    const fetch = vi.fn(async () => new Response(null, { status: 503 }));
    vi.stubGlobal('window', host);
    vi.stubGlobal('fetch', fetch);
    vi.stubGlobal('localStorage', {
        getItem: (key: string) => local.get(key) ?? null,
        setItem: (key: string, value: string) => local.set(key, value),
    });
    return { host, local, fetch };
}

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.resetModules();
});

describe('conversation settings entry points', () => {
    it.each([
        ['pet', () => import('../entries/pet-shell')],
        ['chat', () => import('../entries/chat-shell')],
    ] as const)('%s waits for the upstream state and binds persistence once', { timeout: 30_000 }, async (_, load) => {
        const { host, local, fetch } = fakeWindow();
        await load();
        const registry = ensureAppShellRegistry();
        expect(registry.hasDomain('app-settings')).toBe(true);
        expect(host.appSettings).toBeUndefined();
        expect(() => registry.initDomain('app-settings')).toThrow('appState, appConst, appUtils');
        expect(local.size).toBe(0);

        expect(fetch).not.toHaveBeenCalled();
        vi.useFakeTimers();
        const bindPersistenceBridge = vi.fn<NonNullable<SettingsStore['bindPersistenceBridge']>>();
        const state = {
            independentAsrEnabled: true,
            independentAsrProviderPreference: 'faster_whisper',
            subtitleEnabled: false,
            userLanguage: null,
        };
        Object.assign(host, {
            appState: state,
            appConst: { DEFAULT_PROACTIVE_CHAT_INTERVAL: 15, DEFAULT_PROACTIVE_VISION_INTERVAL: 10 },
            appUtils: { mapRenderQualityToFollowPerf: () => 'low' },
        });
        host.NekoSettingsStore = { bindPersistenceBridge };
        expect(registry.initDomain('app-settings')).toBe(true);
        expect(registry.initDomain('app-settings')).toBe(false);
        expect(bindPersistenceBridge).toHaveBeenCalledTimes(1);
        const bridge = bindPersistenceBridge.mock.calls[0][0];
        expect(host.saveNEKOSettings).toBe(host.appSettings?.saveSettings);

        expect(fetch).toHaveBeenCalledExactlyOnceWith(
            '/api/config/conversation-settings', expect.objectContaining({ method: 'GET' }),
        );
        const storedBeforeEdit = local.get('project_neko_settings');
        state.independentAsrEnabled = true;
        state.independentAsrProviderPreference = 'faster_whisper';
        bridge.scheduleDebouncedSave({ skipServerSync: true, explicitSharedKeys: ['independentAsrEnabled'] });
        expect(local.get('project_neko_settings')).toBe(storedBeforeEdit);
        expect(bridge.flushDebouncedSave()).toBe(true);
        expect(bridge.flushDebouncedSave()).toBe(false);
        const saved: Snapshot = JSON.parse(local.get('project_neko_settings') ?? '{}');
        expect(saved.independentAsrProviderPreference).toBe('faster_whisper');
        expect(saved._sharedWriteMeta?.changedKeys).toEqual(['independentAsrEnabled']);
        expect(saved._sharedWriteMeta?.asrDecision?.value).toBe(true);
        expect(fetch).toHaveBeenCalledTimes(1);
    });

    it('leaves the standalone desktop window on its own provider', async () => {
        const { host, local, fetch } = fakeWindow();
        await import('../entries/settings-window');
        const registry = ensureAppShellRegistry();
        expect(registry.hasDomain('app-settings-window')).toBe(true);
        expect(registry.hasDomain('app-settings-store')).toBe(true);
        expect(registry.hasDomain('app-settings')).toBe(false);
        expect(host.appSettings).toBeUndefined();
        expect(host.saveNEKOSettings).toBeUndefined();
        expect(fetch).not.toHaveBeenCalled();
        expect(local.size).toBe(0);
    });
});
