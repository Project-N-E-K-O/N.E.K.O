import { afterEach, describe, expect, expectTypeOf, it, vi } from 'vitest';
import { createChatWindowLaunchCoordinator, normalizeLaunchIntent } from './bootstrap-03-launch-coordinator';
import type { LaunchOptions, LaunchOutcome } from './bootstrap-03-launch-coordinator';
import { initBootstrapStateAndGeometry } from './bootstrap-state-and-geometry';
import { getChatHostContext, requireBinding } from './context';
import type { ChatHostBindings } from './context';
import type { BubbleWait, HostMessage, HostState, TurnLifecycle } from './host-contracts';
import { initMessageBundleActionsAndPrompts } from './message-bundle-actions-and-prompts';
import { initMinimizeAndIdleDock } from './minimize-and-idle-dock';
import type { CaptionInput, HostChatStore, HostEventMap, RenderHint } from './message-contracts';

function installHost() {
    const page = {};
    vi.stubGlobal('window', page);
    const host = initBootstrapStateAndGeometry();
    initMessageBundleActionsAndPrompts(page);
    return host;
}

afterEach(() => vi.unstubAllGlobals());

describe('15-day guide startup lock', () => {
    function prepare() {
        const page = {
            addEventListener: vi.fn(),
            appState: { lanlan_name: 'A', isSwitchingCatgirl: false },
            NekoYui15Schedule: { active: true },
        };
        vi.stubGlobal('window', page);
        initBootstrapStateAndGeometry();
        initMessageBundleActionsAndPrompts(page);
        initMinimizeAndIdleDock(page);
        const host = getChatHostContext(page);
        const state = requireBinding(host, 'state');
        const overlay = { hidden: false } as HTMLElement;
        host.getOverlay = () => overlay;
        host.getCurrentChatSurfaceMode = () => state.chatSurfaceMode;
        host.renderWindow = vi.fn();
        host.ensureViewProps = () => state.viewProps || {};
        host.setGalgameModeTemporarilyDisabled = vi.fn();
        state.chatSurfaceMode = 'compact';
        state.compactChatState = 'input';
        const setLocked = requireBinding(host, 'setHomeTutorialInteractionLocked');
        const lock = () => setLocked(true, 'tutorial-pending');
        const unlock = () => setLocked(false, 'tutorial-pending-cleared');
        return { page, host, overlay, state, lock, unlock };
    }

    it('restores only an existing input, preserving ordinary options', () => {
        const { host, state, lock, unlock } = prepare();
        lock();
        expect(state.compactChatState).toBe('default');
        expect(state.homeTutorialInteractionLocked).toBe(true);
        unlock();
        expect(state.compactChatState).toBe('input');
        expect(state.viewProps?.compactChatState).toBe('input');
        expect(host.homeTutorialCompactChatStateSnapshot).toBeNull();
        expect(host.setGalgameModeTemporarilyDisabled).not.toHaveBeenCalled();
    });

    it.each(['initial', 'closed', 'switched', 'switching', 'minimized', 'theater'] as const)(
        'does not expand an unavailable input (%s)', (mode) => {
            const { page, state, host, overlay, lock, unlock } = prepare();
            if (mode === 'initial') state.compactChatState = 'default';
            lock();
            if (mode === 'closed') overlay.hidden = true;
            if (mode === 'switched') page.appState.lanlan_name = 'B';
            if (mode === 'switching') page.appState.isSwitchingCatgirl = true;
            if (mode === 'minimized') state.chatSurfaceMode = 'minimized';
            if (mode === 'theater') state.viewProps = { theaterPresentation: { active: true } };
            unlock();
            expect(state.compactChatState).toBe('default');
            expect(host.homeTutorialCompactChatStateSnapshot).toBeNull();
        },
    );

    it('keeps legacy startup locks unchanged', () => {
        const { page, host, state, lock, unlock } = prepare();
        page.NekoYui15Schedule.active = false;
        lock();
        unlock();
        expect(state.compactChatState).toBe('default');
        expect(host.setGalgameModeTemporarilyDisabled).toHaveBeenCalledTimes(2);
    });
});

describe('chat host message bindings', () => {
    it('declares the message store, lifecycle and allowed render operations', () => {
        expectTypeOf<ChatHostBindings['state']>().toEqualTypeOf<HostState>();
        expectTypeOf<HostState['messages']>().toEqualTypeOf<HostMessage[]>();
        expectTypeOf<HostMessage['blocks'][number]>().not.toBeAny();
        expectTypeOf<ChatHostBindings['dispatchHostEvent']>().parameter(0).toEqualTypeOf<keyof HostEventMap>();
        expectTypeOf<HostEventMap['galgame-mode-change']>().toEqualTypeOf<{ enabled: boolean }>();
        expectTypeOf<{ drained: true; cancelled: true }>().not.toMatchTypeOf<BubbleWait>();
        expectTypeOf<{ drained: false; cancelled: false; timedOut: true }>().toMatchTypeOf<BubbleWait>();
        expectTypeOf<NonNullable<ChatHostBindings['chatStore']>>().toEqualTypeOf<HostChatStore>();
        expectTypeOf<ChatHostBindings['setTurnLifecycle']>().parameter(0).toEqualTypeOf<TurnLifecycle | null>();
        expectTypeOf<ChatHostBindings['renderWindow']>().parameter(0).toEqualTypeOf<RenderHint | undefined>();
        expectTypeOf<{ type: 'patchMessage'; messageId: string }>().not.toMatchTypeOf<RenderHint>();
        expectTypeOf<{ type: 'patchSlices'; slices: ['messages'] }>().not.toMatchTypeOf<RenderHint>();
        expectTypeOf<{ type: 'patchSlices'; slices: ['composer'] }>().toMatchTypeOf<RenderHint>();
    });

    it('keeps DOM events, launch sources and cancelled boot attempts distinct', async () => {
        type Coordinator = ChatHostBindings['launchCoordinator'];
        expectTypeOf<Coordinator['openWindow']>().parameter(0).toEqualTypeOf<LaunchOptions | undefined>();
        expectTypeOf<Coordinator['openWindow']>().returns.resolves.toEqualTypeOf<LaunchOutcome>();
        expectTypeOf<Coordinator['getState']>().returns.toHaveProperty('bootPhase')
            .toEqualTypeOf<'idle' | 'booting' | 'ready'>();
        expectTypeOf<{ source: 'invalid' }>().not.toMatchTypeOf<LaunchOptions>();
        expect(normalizeLaunchIntent({ preventDefault() {} })).toMatchObject({
            source: 'user', requireExpanded: true, auto: false,
        });

        const overlay = { hidden: true };
        const coordinator = createChatWindowLaunchCoordinator({
            parts: {}, getOverlay: () => overlay, ensureBundleLoaded: () => Promise.resolve(), mountWindow: () => true,
        });
        const pending = coordinator.openWindow({ source: 'auto' });
        expect(coordinator.openWindow({ source: 'theater', desiredCompactState: 'input' })).toBe(pending);
        expect(coordinator.getState().pendingIntent).toMatchObject({ source: 'theater', desiredCompactState: 'input' });
        coordinator.notifyClosed('user');
        await expect(pending).resolves.toMatchObject({ opened: false, cancelled: true, reason: 'stale-generation' });
        expect(overlay.hidden).toBe(true);
        expect(coordinator.getState()).toMatchObject({ bootPhase: 'idle', pendingIntent: null });
    });

    it('returns an explicit timeout while an older queue is still processing', async () => {
        const page = { _isProcessingRealisticQueue: true };
        initMessageBundleActionsAndPrompts(page);
        const wait = requireBinding(getChatHostContext(page), 'waitForAssistantBubblesFlushed');
        await expect(wait(0)).resolves.toEqual({ drained: false, cancelled: false, timedOut: true });
        page._isProcessingRealisticQueue = false;
        await expect(wait(0)).resolves.toEqual({ drained: true, cancelled: false });
    });

    it('installs before bootstrap and resolves dependencies only when invoked', () => {
        const page = {};
        initMessageBundleActionsAndPrompts(page);
        const host = getChatHostContext(page);
        const setLifecycle = requireBinding(host, 'setTurnLifecycle');
        expect(() => setLifecycle(null)).toThrow('missing binding: state');

        vi.stubGlobal('window', page);
        expect(initBootstrapStateAndGeometry()).toBe(host);
        const lifecycle = { turnId: 'reply', acceptStreaming: false, turnEnded: true, gameClosed: true };
        expect(setLifecycle(lifecycle)).toEqual(lifecycle);
        expect(requireBinding(host, 'state').turnLifecycle).toEqual(lifecycle);
        expect(setLifecycle(null)).toBeNull();
    });

    it('coalesces streaming segments, ignores stale settlement and isolates separate windows', () => {
        const first = installHost();
        const second = installHost();
        const push = requireBinding(first, 'setCompactCaption');
        const start: CaptionInput = {
            turnId: 't1', segmentId: 'a', text: 'one', isEnded: false, isTurnEnded: false,
        };
        push(start);
        push({ ...start, text: 'once' });
        push({ ...start, segmentId: 'b', text: 'more' });
        const end = { ...start, text: '', settlementOnly: true, isEnded: true, isTurnEnded: true };
        expect(push({ ...end, turnId: 't0' })).toMatchObject({ text: 'once more', isEnded: false });
        expect(push(end)).toMatchObject({
            text: 'once more', isEnded: true, isTurnEnded: true,
            segments: [{ segmentId: 'a', text: 'once' }, { segmentId: 'b', text: 'more' }],
        });
        expect(requireBinding(second, 'getCompactCaption')()).toBeNull();
        expect(push(null)).toBeNull();
    });

    it('releases deferred audio on the currently installed renderer only', () => {
        const host = installHost();
        const state = requireBinding(host, 'state');
        const update = requireBinding(host, 'handleAudioMessageActiveChange');
        const original = vi.fn<ChatHostBindings['renderWindow']>();
        const next = vi.fn<ChatHostBindings['renderWindow']>();
        state.audioMessageTarget = 'Neko';
        state.deferredAudioMessageTarget = '';
        host.renderWindow = original;
        update(true, 'sending');
        expect(state.audioMessageTarget).toBe('Neko');
        host.renderWindow = next;
        update(false, 'idle');
        expect(state.audioMessageTarget).toBe('');
        expect(state.deferredAudioMessageTarget).toBeNull();
        expect(original).not.toHaveBeenCalled();
        expect(next).toHaveBeenCalledExactlyOnceWith({ type: 'patchSlices', slices: ['composer'] });
    });
});
