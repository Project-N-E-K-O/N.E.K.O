/**
 * frontend/app-shell/src/chat-host/message-bundle-actions-and-prompts.ts
 * Host-side controller for the exported React chat window.
 *
 * Contract copied from the original entrypoint:
 * - Dynamically loads the React bundle if needed
 * - Owns window open/close/minimize/drag state
 * - Owns chat view props + messages state
 * - Exposes a stable bridge for host code / IPC adapters
 */

import { getChatHostContext, requireBinding, requireHostFields } from './context';
import type { CompactCaption, DrainPromise, MessageBlock } from '../chat/adapter-contracts';
import type { AudioMessage, DetailEvent, Emotion, HistoryDrop } from '../media/app-buttons-contracts';
import type {
    AvatarInteraction, AvatarToolState, BubbleWait, ChoicePrompt, ChromeSlice,
    GalgameOption, HistorySnapshot, HostMessage, HostState, IncomingMessage,
    MessageAction, SwitchSnapshot, TurnLifecycle, ViewProps,
} from './host-contracts';
import type {
    CaptionInput, ChatBundle, ComposerDetail, ComposerSlice, GalgameHandoff, GalgamePayload,
    GameLaunch, GameResolution, HistoryRow, HostChatStore, HostEventMap, HostTimer, LaunchIntent, LiveBubble,
    MessageWindow, NonMessageSlices, PreparePopup, PromptOption,
    ReactionTarget, RenderHint, SliceName, StickerDetail, StoreMount, StoreSyncState,
    SubtitleChange, SurfaceSlice, SwitchOptions, WatchLaunch,
} from './message-contracts';

function getDefaultWindow(): MessageWindow {
    if (typeof window !== 'undefined') return window as MessageWindow;
    return globalThis as MessageWindow;
}

function getDefaultDocument(targetWindow: MessageWindow): Document | null {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
}

export function initMessageBundleActionsAndPrompts(targetWindow?: unknown, targetDocument?: unknown): void {
    const window = (targetWindow || getDefaultWindow()) as MessageWindow;
    const document = (targetDocument || getDefaultDocument(window)) as Document;
    window.reactChatWindowHost = window.reactChatWindowHost || {};
    const I = getChatHostContext(window);
    I.ensureBundleLoaded = function ensureBundleLoaded() {
        if (hasReactChatMountApi(window.NekoChatWindow)) {
            return Promise.resolve(window.NekoChatWindow);
        }

        if (I.loadedPromise) return I.loadedPromise;

        I.loadedPromise = new Promise<ChatBundle>(function (resolve, reject) {
            const existing = document.querySelector<HTMLScriptElement & { readyState?: string }>('script[data-react-chat-window-bundle="true"]');
            if (existing) {
                // Script already finished loading but API is missing — re-create it
                if (existing.readyState === 'loaded' || existing.readyState === 'complete' || existing.dataset.loaded === 'true') {
                    if (hasReactChatMountApi(window.NekoChatWindow)) {
                        resolve(window.NekoChatWindow);
                    } else {
                        existing.parentNode?.removeChild(existing);
                        // Fall through to create a fresh script element below
                    }
                } else if (existing.dataset.error === 'true') {
                    // Script previously failed to load — remove stale element and recreate
                    existing.parentNode?.removeChild(existing);
                    // Fall through to create a fresh script element below
                } else {
                    existing.addEventListener('load', function () {
                        existing.dataset.loaded = 'true';
                        if (hasReactChatMountApi(window.NekoChatWindow)) {
                            resolve(window.NekoChatWindow);
                        } else {
                            existing.dataset.error = 'true';
                            reject(new Error('React chat bundle loaded but API is missing'));
                        }
                    }, { once: true });
                    existing.addEventListener('error', function () {
                        existing.dataset.error = 'true';
                        reject(new Error('React chat bundle failed to load'));
                    }, { once: true });
                    return;
                }
            }

            var script = document.createElement('script');
            script.src = I.BUNDLE_SRC + '?v=' + Date.now();
            script.async = true;
            script.dataset.reactChatWindowBundle = 'true';

            script.onload = function () {
                if (hasReactChatMountApi(window.NekoChatWindow)) {
                    script.dataset.loaded = 'true';
                    resolve(window.NekoChatWindow);
                } else {
                    script.dataset.error = 'true';
                    reject(new Error('React chat bundle loaded but API is missing'));
                }
            };

            script.onerror = function () {
                script.dataset.error = 'true';
                reject(new Error('React chat bundle failed to load'));
            };

            document.body.appendChild(script);
        }).catch(function (error) {
            I.loadedPromise = null;
            throw error;
        });

        return I.loadedPromise;
    }

    I.getStoredPosition = function getStoredPosition() {
        try {
            var rawLeft = localStorage.getItem(requireBinding(I, 'STORAGE_LEFT_KEY'));
            var rawTop = localStorage.getItem(requireBinding(I, 'STORAGE_TOP_KEY'));
            if (rawLeft === null || rawTop === null) return null;
            var left = Number(rawLeft);
            var top = Number(rawTop);
            if (Number.isFinite(left) && Number.isFinite(top)) {
                return { left: left, top: top };
            }
        } catch (_) {}
        return null;
    }

    I.persistPosition = function persistPosition(left: number, top: number) {
        try {
            localStorage.setItem(requireBinding(I, 'STORAGE_LEFT_KEY'), String(Math.round(left)));
            localStorage.setItem(requireBinding(I, 'STORAGE_TOP_KEY'), String(Math.round(top)));
        } catch (_) {}
    }

    I.rememberExpandedShellPosition = function rememberExpandedShellPosition(left: number, top: number) {
        if (requireBinding(I, 'isMobileWidth')()) return;
        if (!Number.isFinite(left) || !Number.isFinite(top)) return;
        I.savedExpandedShellPosition = {
            left: Math.round(left),
            top: Math.round(top)
        };
    }

    function snapshotExpandedShellPositionFromShell() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell || requireBinding(I, 'isMobileWidth')()) return;
        var rect = shell.getBoundingClientRect();
        requireBinding(I, 'rememberExpandedShellPosition')(rect.left, rect.top);
    }
    void snapshotExpandedShellPositionFromShell;

    I.persistSize = function persistSize(width: number, height: number) {
        try {
            localStorage.setItem(requireBinding(I, 'STORAGE_WIDTH_KEY'), String(Math.round(width)));
            localStorage.setItem(requireBinding(I, 'STORAGE_HEIGHT_KEY'), String(Math.round(height)));
        } catch (_) {}
    }

    function getStoredSize() {
        try {
            var rawWidth = localStorage.getItem(requireBinding(I, 'STORAGE_WIDTH_KEY'));
            var rawHeight = localStorage.getItem(requireBinding(I, 'STORAGE_HEIGHT_KEY'));
            if (rawWidth === null || rawHeight === null) return null;
            var width = Number(rawWidth);
            var height = Number(rawHeight);
            if (Number.isFinite(width) && Number.isFinite(height) && width >= 320 && height >= 280) {
                return { width: width, height: height };
            }
        } catch (_) {}
        return null;
    }

    function restoreSize() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell || requireBinding(I, 'isMobileWidth')()) return;

        var stored = getStoredSize();
        if (stored) {
            shell.style.width = stored.width + 'px';
            shell.style.height = stored.height + 'px';
        }
    }

    I.clampPosition = function clampPosition(left: number, top: number, options?: { fullHeight?: boolean }) {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) {
            return { left: left, top: top };
        }

        var rect = shell.getBoundingClientRect();
        var width = rect.width || 960;
        var headerHeight = 52;
        var visibleHeight = options && options.fullHeight === true
            ? (rect.height || headerHeight)
            : headerHeight;
        var maxLeft = Math.max(0, window.innerWidth - width);
        var maxTop = Math.max(0, window.innerHeight - visibleHeight);

        return {
            left: Math.max(0, Math.min(maxLeft, left)),
            top: Math.max(0, Math.min(maxTop, top))
        };
    }

    I.ensureChatSurfaceVisible = function ensureChatSurfaceVisible() {
        var mode = requireBinding(I, 'getCurrentChatSurfaceMode')();
        var isMinimized = typeof I.isSurfaceMinimized === 'function'
            ? I.isSurfaceMinimized()
            : (mode === 'minimized' || !!I.minimized);
        if (mode === 'compact' && !isMinimized) {
            var currentCompactRect = requireBinding(I, 'getCurrentCompactSurfaceRect')();
            var compactTarget = requireBinding(I, 'getCompactSurfaceTarget')();
            if (!currentCompactRect || !compactTarget) return false;

            var compactHeight = compactTarget.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT');
            var compactChanged = Math.abs(compactTarget.left - currentCompactRect.left) >= 0.5
                || Math.abs(compactTarget.top - currentCompactRect.top) >= 0.5
                || Math.abs(compactTarget.width - currentCompactRect.width) >= 0.5
                || Math.abs(compactHeight - currentCompactRect.height) >= 0.5;
            if (!compactChanged) return false;

            return !!requireBinding(I, 'applyCompactSurfaceRect')(
                compactTarget.left,
                compactTarget.top,
                compactTarget.width,
                compactHeight,
                { persist: false }
            );
        }

        if (mode !== 'full' || isMinimized) return false;
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return false;

        var rect = shell.getBoundingClientRect();
        if (!(rect.width > 0) || !(rect.height > 0)) return false;

        var clamped = requireBinding(I, 'clampPosition')(rect.left, rect.top, { fullHeight: true });
        if (Math.abs(clamped.left - rect.left) < 0.5 && Math.abs(clamped.top - rect.top) < 0.5) {
            return false;
        }

        shell.style.left = clamped.left + 'px';
        shell.style.top = clamped.top + 'px';
        shell.style.transform = 'none';
        return true;
    }

    I.applyPosition = function applyPosition(left: number, top: number) {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        var clamped = requireBinding(I, 'clampPosition')(left, top);
        shell.style.left = clamped.left + 'px';
        shell.style.top = clamped.top + 'px';
        shell.style.transform = 'none';
    }

    I.applyCompactSurfacePosition = function applyCompactSurfacePosition(left: number, top: number) {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        var rect = shell.getBoundingClientRect();
        var metrics = requireBinding(I, 'getCompactSurfaceMetrics')();
        var width = metrics.width || rect.width || requireBinding(I, 'COMPACT_SURFACE_MAX_WIDTH');
        var height = metrics.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT');
        requireBinding(I, 'applyCompactSurfaceRect')(left, top, width, height, { persist: true });
    }

    function positionWindowAtLeftMiddle() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell || requireBinding(I, 'isMobileWidth')()) return;

        var rect = shell.getBoundingClientRect();
        var left = Math.max(0, Math.round(window.innerWidth * requireBinding(I, 'DESKTOP_DEFAULT_LEFT_RATIO')));
        var top = Math.max(0, Math.round((window.innerHeight - rect.height) / 2));
        requireBinding(I, 'applyPosition')(left, top);
        requireBinding(I, 'rememberExpandedShellPosition')(left, top);
        requireBinding(I, 'persistPosition')(left, top);
    }

    I.restorePosition = function restorePosition() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        if (requireBinding(I, 'isMobileWidth')()) {
            // 宽度由 CSS calc(100vw - 12px) 控制；transform 的 translate 会污染 applyPosition 坐标。
            shell.style.removeProperty('width');
            shell.style.removeProperty('transform');
            // 不清 height：清掉会让 shell 瞬间回到 CSS 的 `height:auto;max-height:85vh`，
            // grid `auto 1fr auto` 父容器塌缩会把 .message-list 的 clientHeight 挤到几十 px，
            // 浏览器 clamp scrollTop → 0，下一帧 syncMobileContentLayout() 恢复 height 时已经来不及。
            // 保留旧像素值，让紧随其后的 syncMobileContentLayout() 直接覆写，避免中间态。
            // 不清 left/top：手机端允许 expanded 在任意位置飘；只按新视口 clamp 一次，避免旋屏/键盘后溢出。
            if (shell.style.left || shell.style.top) {
                var rect = shell.getBoundingClientRect();
                var clampedLeft = Math.max(0, Math.min(rect.left, window.innerWidth - rect.width));
                var clampedTop = Math.max(0, Math.min(rect.top, window.innerHeight - rect.height));
                shell.style.left = clampedLeft + 'px';
                shell.style.top = clampedTop + 'px';
            }
            return;
        }

        restoreSize();

        var stored = requireBinding(I, 'getStoredPosition')();
        if (stored) {
            requireBinding(I, 'applyPosition')(stored.left, stored.top);
            requireBinding(I, 'rememberExpandedShellPosition')(stored.left, stored.top);
        } else {
            positionWindowAtLeftMiddle();
        }
    }

    // full 专属位置恢复（桌面）：有用户拖/缩后记住的位置就还原过去，否则保持 base
    // CSS 的居中（top/left:50% + translate）。绝不退回 restorePosition() 的
    // positionWindowAtLeftMiddle() —— 那会把完整窗口甩到屏幕左中。
    I.restoreFullPosition = function restoreFullPosition() {
        // Electron 完整窗自引入起就由桌面端按 fullChat 保存和恢复原生尺寸与位置。
        if (document.body?.matches('.neko-electron-runtime[data-chat-host-kind="full"]')) return;
        if (requireBinding(I, 'isMobileWidth')()) return;
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;
        var stored = requireBinding(I, 'getStoredPosition')();
        if (!stored) return; // 无记忆位置 → 维持 CSS 居中
        restoreSize();
        requireBinding(I, 'applyPosition')(stored.left, stored.top);
        requireBinding(I, 'rememberExpandedShellPosition')(stored.left, stored.top);
    }

    function hasChatStoreSliceBuilders() {
        return typeof I.buildSurfaceSlice === 'function'
            && typeof I.buildComposerSlice === 'function'
            && typeof I.buildExtensionsSlice === 'function'
            && typeof I.buildChromeSlice === 'function'
            && typeof I.buildHandlersSlice === 'function';
    }

    function hasReactChatStoreApi(api: ChatBundle | undefined): api is ChatBundle & StoreMount {
        return !!(
            api
            && typeof api.createStore === 'function'
            && typeof api.mountWithStore === 'function'
            && hasChatStoreSliceBuilders()
        );
    }

    function hasReactChatMountApi(api: ChatBundle | undefined): api is ChatBundle {
        return !!(
            api
            && (
                (typeof api.createStore === 'function' && typeof api.mountWithStore === 'function')
                || typeof api.mount === 'function'
                || typeof api.mountChatWindow === 'function'
            )
        );
    }

    function isValidChatStore(store: Partial<HostChatStore> | null): store is HostChatStore {
        return !!(
            store
            && typeof store.appendMessage === 'function'
            && typeof store.patchMessage === 'function'
            && typeof store.removeMessages === 'function'
            && typeof store.replaceMessages === 'function'
            && typeof store.patchSurface === 'function'
            && typeof store.patchComposer === 'function'
            && typeof store.patchExtensions === 'function'
            && typeof store.patchChrome === 'function'
            && typeof store.setHandlers === 'function'
            && typeof store.getSnapshot === 'function'
            && typeof store.subscribeSlice === 'function'
            && typeof store.getErrorResetSeq === 'function'
            && typeof store.subscribeErrorReset === 'function'
        );
    }

    function createEmptyStoreSyncState(): StoreSyncState {
        return {
            messagesDirty: true,
            nonMessageDirty: true,
            extensionsDirty: false,
            hadCatMessages: false,
            lastHostMessagesRef: null,
            chatSurfaceMode: undefined,
            compactChatState: undefined,
            catLocalTextOnly: false,
            compactInputLocked: undefined,
            userName: undefined,
            assistantName: undefined,
            compactUnfoldFrom: null,
            compactMinimizeCancelSeq: 0,
            rollbackDraft: '',
            rollbackKey: '',
            avatarToolDeactivationKey: ''
        };
    }

    function ensureStoreSyncState(): StoreSyncState {
        if (!I._chatStoreSyncState) {
            I._chatStoreSyncState = createEmptyStoreSyncState();
        }
        return I._chatStoreSyncState;
    }

    function markChatStoreDirtyFromHint(renderHint: RenderHint | undefined) {
        var syncState = ensureStoreSyncState();
        if (!renderHint || typeof renderHint !== 'object') {
            syncState.messagesDirty = true;
            syncState.nonMessageDirty = true;
            return;
        }
        if (renderHint.type === 'noop') return;
        if (renderHint.type === 'appendMessage'
                || renderHint.type === 'patchMessage'
                || renderHint.type === 'removeMessages'
                || renderHint.type === 'replaceMessages') {
            syncState.messagesDirty = true;
            if (renderHint.patchExtensions) {
                syncState.extensionsDirty = true;
            }
            return;
        }
        if (renderHint.type === 'patchSlices') {
            syncState.nonMessageDirty = true;
            return;
        }
        syncState.messagesDirty = true;
        syncState.nonMessageDirty = true;
    }

    function releaseAudioMessageLeaseForStoreSwitch() {
        if (!I.state || !I.state.audioMessageActive) return;
        I.state.audioMessageActive = false;
        I.state.audioMessagePhase = 'idle';
        if (I.shellStateMachine && typeof I.shellStateMachine.syncAudioMessageLease === 'function') {
            I.shellStateMachine.syncAudioMessageLease(false, 'idle');
        }
        if (typeof I.state.deferredAudioMessageTarget === 'string') {
            I.state.audioMessageTarget = I.state.deferredAudioMessageTarget;
            I.state.deferredAudioMessageTarget = null;
        }
    }

    function teardownOwnedChatStore(releaseAudioLease: boolean) {
        var oldStore = I.chatStore;
        if (!oldStore) return;
        if (releaseAudioLease) {
            releaseAudioMessageLeaseForStoreSwitch();
        }
        I.chatStore = null;
        I.chatStoreRoot = null;
        I.chatStoreApi = null;
        I.mounted = false;
        var syncState = ensureStoreSyncState();
        syncState.messagesDirty = true;
        syncState.nonMessageDirty = true;
        syncState.extensionsDirty = false;
        syncState.hadCatMessages = false;
        syncState.lastHostMessagesRef = null;
        if (typeof oldStore.dispose === 'function') {
            try {
                oldStore.dispose();
            } catch (_) {}
        }
    }

    function recordSurfaceScalars(syncState: StoreSyncState, surface: SurfaceSlice) {
        syncState.chatSurfaceMode = surface.chatSurfaceMode;
        syncState.compactChatState = surface.compactChatState;
        syncState.catLocalTextOnly = surface.catLocalTextOnly;
        syncState.compactInputLocked = surface.compactInputLocked;
        syncState.compactUnfoldFrom = surface.compactUnfoldFrom;
        syncState.compactMinimizeCancelSeq = surface.compactMinimizeCancelSeq;
    }

    function recordComposerScalars(syncState: StoreSyncState, composer: ComposerSlice) {
        syncState.rollbackDraft = composer.rollbackDraft || '';
        syncState.rollbackKey = composer._rollbackKey || '';
        syncState.avatarToolDeactivationKey = composer._avatarToolDeactivationKey || '';
    }

    function recordChromeScalars(syncState: StoreSyncState, chrome: ChromeSlice) {
        syncState.userName = chrome.userName;
        syncState.assistantName = chrome.assistantName;
    }

    function buildAllNonMessageSlices(): NonMessageSlices {
        var visitView = typeof I.getVisitChatView === 'function' ? I.getVisitChatView() : null;
        return {
            surface: requireBinding(I, 'buildSurfaceSlice')(),
            composer: requireBinding(I, 'buildComposerSlice')(visitView),
            extensions: requireBinding(I, 'buildExtensionsSlice')(visitView),
            chrome: requireBinding(I, 'buildChromeSlice')(),
            handlers: requireBinding(I, 'buildHandlersSlice')()
        };
    }

    function syncAllNonMessageSlices(store: HostChatStore, syncState: StoreSyncState) {
        var slices = buildAllNonMessageSlices();
        store.patchSurface(slices.surface);
        store.patchComposer(slices.composer);
        store.patchExtensions(slices.extensions);
        store.patchChrome(slices.chrome);
        store.setHandlers(slices.handlers);
        syncState.nonMessageDirty = false;
        syncState.extensionsDirty = false;
        recordSurfaceScalars(syncState, slices.surface);
        recordComposerScalars(syncState, slices.composer);
        recordChromeScalars(syncState, slices.chrome);
        return slices;
    }

    function buildErrorResetLegacyProps(syncedSlices: NonMessageSlices, store: HostChatStore, fallbackMessages: HostMessage[]) {
        var snapshot = typeof store.getSnapshot === 'function' ? store.getSnapshot() : null;
        var extensions = syncedSlices && syncedSlices.extensions ? syncedSlices.extensions : null;
        var avatarToolRequests = extensions && extensions.avatarToolRequests ? extensions.avatarToolRequests : null;
        var props = Object.assign(
            {},
            syncedSlices && syncedSlices.surface,
            syncedSlices && syncedSlices.composer,
            extensions,
            avatarToolRequests,
            syncedSlices && syncedSlices.chrome,
            syncedSlices && syncedSlices.handlers,
            {
                messages: snapshot && Array.isArray(snapshot.messages)
                    ? snapshot.messages
                    : fallbackMessages
            }
        );
        delete props.avatarToolRequests;
        return props;
    }

    function triggerErrorResetIfFlat(store: HostChatStore, errorResetSeqBefore: number | null, syncedSlices: NonMessageSlices | null, fallbackMessages: HostMessage[]) {
        if (errorResetSeqBefore === null
                || store.getErrorResetSeq() !== errorResetSeqBefore
                || typeof store.ingestLegacyProps !== 'function') {
            return;
        }
        // Unchanged host renders do not mutate any slice, so errorResetSeq stays flat.
        // Re-ingesting the current raw slices with store.getSnapshot().messages
        // preserves slice identities (zero slice wakeups) while forcing errorResetSeq += 1
        // so ChatErrorBoundary recovers from transient non-data render errors.
        var slices = syncedSlices || buildAllNonMessageSlices();
        store.ingestLegacyProps(buildErrorResetLegacyProps(slices, store, fallbackMessages));
    }

    function syncDriftedScalarsToStore(store: HostChatStore, syncState: StoreSyncState, skipSlices: SliceName[] | null) {
        var skipSurface = Array.isArray(skipSlices) && skipSlices.indexOf('surface') >= 0;
        var skipComposer = Array.isArray(skipSlices) && skipSlices.indexOf('composer') >= 0;
        var skipChrome = Array.isArray(skipSlices) && skipSlices.indexOf('chrome') >= 0;

        if (!skipSurface) {
            var currentSurfaceMode = typeof I.getCurrentChatSurfaceMode === 'function'
                ? I.getCurrentChatSurfaceMode()
                : (I.state && I.state.chatSurfaceMode);
            var currentCompactState = typeof I.getCurrentCompactChatState === 'function'
                ? I.getCurrentCompactChatState()
                : (I.state && I.state.compactChatState);
            var currentCatLocal = typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive();
            var currentInputLocked = I.state && I.state.viewProps
                ? I.state.viewProps.compactInputLocked
                : undefined;
            var currentUnfoldFrom = I.compactUnfoldFrom || null;
            var currentCancelSeq = (typeof I.compactMinimizeCancelSeq === 'number'
                && Number.isFinite(I.compactMinimizeCancelSeq)
                && I.compactMinimizeCancelSeq >= 0)
                ? Math.floor(I.compactMinimizeCancelSeq)
                : 0;
            if (currentSurfaceMode !== syncState.chatSurfaceMode
                    || currentCompactState !== syncState.compactChatState
                    || currentCatLocal !== syncState.catLocalTextOnly
                    || currentInputLocked !== syncState.compactInputLocked
                    || currentUnfoldFrom !== syncState.compactUnfoldFrom
                    || currentCancelSeq !== syncState.compactMinimizeCancelSeq) {
                var surface = requireBinding(I, 'buildSurfaceSlice')();
                store.patchSurface(surface);
                recordSurfaceScalars(syncState, surface);
            }
        }

        if (!skipComposer) {
            var currentRollbackDraft = (I.state && I.state.rollbackDraft) ? I.state.rollbackDraft : '';
            var currentRollbackKey = (I.state && I.state._rollbackKey) ? I.state._rollbackKey : '';
            var currentDeactivationKey = (I.state && I.state._avatarToolDeactivationKey)
                ? I.state._avatarToolDeactivationKey
                : '';
            if (currentRollbackDraft !== syncState.rollbackDraft
                    || currentRollbackKey !== syncState.rollbackKey
                    || currentDeactivationKey !== syncState.avatarToolDeactivationKey) {
                var composer = requireBinding(I, 'buildComposerSlice')();
                store.patchComposer(composer);
                recordComposerScalars(syncState, composer);
            }
        }

        if (!skipChrome) {
            var currentUserName = typeof I.getConfiguredUserNameForStore === 'function'
                ? I.getConfiguredUserNameForStore()
                : undefined;
            var currentAssistantName = typeof I.getConfiguredAssistantNameForStore === 'function'
                ? I.getConfiguredAssistantNameForStore()
                : undefined;
            if (currentUserName !== syncState.userName || currentAssistantName !== syncState.assistantName) {
                var chrome = requireBinding(I, 'buildChromeSlice')();
                store.patchChrome(chrome);
                recordChromeScalars(syncState, chrome);
            }
        }
    }

    function applySlicePatches(store: HostChatStore, slices: SliceName[], syncState: StoreSyncState) {
        var list = Array.isArray(slices) ? slices : [];
        var seen: Partial<Record<SliceName, boolean>> = Object.create(null);
        var needsVisitView = list.indexOf('composer') >= 0 || list.indexOf('extensions') >= 0 || syncState.extensionsDirty;
        var visitView = needsVisitView
            ? (typeof I.getVisitChatView === 'function' ? I.getVisitChatView() : null)
            : null;
        for (var i = 0; i < list.length; i += 1) {
            var sliceName = list[i];
            if (!sliceName || seen[sliceName]) continue;
            seen[sliceName] = true;
            if (sliceName === 'surface') {
                var surface = requireBinding(I, 'buildSurfaceSlice')();
                store.patchSurface(surface);
                recordSurfaceScalars(syncState, surface);
            } else if (sliceName === 'composer') {
                var composer = requireBinding(I, 'buildComposerSlice')(visitView);
                store.patchComposer(composer);
                recordComposerScalars(syncState, composer);
            } else if (sliceName === 'extensions') {
                store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')(visitView));
                syncState.extensionsDirty = false;
            } else if (sliceName === 'chrome') {
                var chrome = requireBinding(I, 'buildChromeSlice')();
                store.patchChrome(chrome);
                recordChromeScalars(syncState, chrome);
            } else if (sliceName === 'handlers') {
                store.setHandlers(requireBinding(I, 'buildHandlersSlice')());
            }
        }
        if (syncState.extensionsDirty && !seen.extensions) {
            store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')(visitView));
            syncState.extensionsDirty = false;
        }
    }

    function syncChatStore(store: HostChatStore, renderHint: RenderHint | undefined) {
        var syncState = ensureStoreSyncState();
        try {
            syncChatStoreBody(store, renderHint, syncState);
        } catch (error) {
            syncState.messagesDirty = true;
            syncState.nonMessageDirty = true;
            throw error;
        }
    }

    function syncChatStoreBody(store: HostChatStore, renderHint: RenderHint | undefined, syncState: StoreSyncState) {
        requireHostFields(I, 'state');
        var errorResetSeqBefore = typeof store.getErrorResetSeq === 'function'
            ? store.getErrorResetSeq()
            : null;
        var catMessages = typeof I.getCatLocalDisplayMessages === 'function'
            ? I.getCatLocalDisplayMessages()
            : [];
        var hasCatMessages = catMessages.length > 0;
        var hostMessages = Array.isArray(I.state.messages) ? I.state.messages : [];

        if (!renderHint || typeof renderHint !== 'object') {
            var syncedSlices = syncAllNonMessageSlices(store, syncState);
            var effectiveMessages = hasCatMessages ? hostMessages.concat(catMessages) : hostMessages;
            if (syncState.messagesDirty
                    || syncState.lastHostMessagesRef !== hostMessages
                    || hasCatMessages
                    || syncState.hadCatMessages) {
                store.replaceMessages(effectiveMessages);
                syncState.hadCatMessages = hasCatMessages;
                syncState.lastHostMessagesRef = hostMessages;
                syncState.messagesDirty = false;
            }
            triggerErrorResetIfFlat(store, errorResetSeqBefore, syncedSlices, effectiveMessages);
            return;
        }

        var syncedAllNonMessage = false;
        var syncedAllSlices = null;
        if (syncState.nonMessageDirty) {
            syncedAllSlices = syncAllNonMessageSlices(store, syncState);
            syncedAllNonMessage = true;
        } else {
            syncDriftedScalarsToStore(
                store,
                syncState,
                renderHint.type === 'patchSlices' ? renderHint.slices : null
            );
        }

        if (syncState.messagesDirty) {
            var dirtyMessages = hasCatMessages ? hostMessages.concat(catMessages) : hostMessages;
            store.replaceMessages(dirtyMessages);
            syncState.hadCatMessages = hasCatMessages;
            syncState.lastHostMessagesRef = hostMessages;
            syncState.messagesDirty = false;
            if (!syncedAllNonMessage) {
                if (renderHint.type === 'patchSlices') {
                    applySlicePatches(store, renderHint.slices, syncState);
                } else if (renderHint.patchExtensions || syncState.extensionsDirty) {
                    store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')());
                    syncState.extensionsDirty = false;
                }
            }
            if (renderHint.type === 'patchSlices') {
                triggerErrorResetIfFlat(store, errorResetSeqBefore, syncedAllSlices, dirtyMessages);
            }
            return;
        }

        if (renderHint.type === 'noop') {
            if (syncState.lastHostMessagesRef !== hostMessages || hasCatMessages || syncState.hadCatMessages) {
                store.replaceMessages(hasCatMessages ? hostMessages.concat(catMessages) : hostMessages);
                syncState.hadCatMessages = hasCatMessages;
                syncState.lastHostMessagesRef = hostMessages;
            }
            if (!syncedAllNonMessage && syncState.extensionsDirty) {
                store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')());
                syncState.extensionsDirty = false;
            }
            return;
        }

        if (renderHint.type === 'appendMessage') {
            if (!hasCatMessages
                    && !syncState.hadCatMessages
                    && renderHint.appendedAtEnd === true
                    && !renderHint.hasEvictedIdCollision) {
                if (Array.isArray(renderHint.evictedIds) && renderHint.evictedIds.length > 0) {
                    store.removeMessages(renderHint.evictedIds);
                }
                store.appendMessage(renderHint.message);
            } else {
                store.replaceMessages(hasCatMessages ? hostMessages.concat(catMessages) : hostMessages);
                syncState.hadCatMessages = hasCatMessages;
            }
            syncState.lastHostMessagesRef = hostMessages;
            if (!syncedAllNonMessage && (renderHint.patchExtensions || syncState.extensionsDirty)) {
                store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')());
                syncState.extensionsDirty = false;
            }
            return;
        }

        if (renderHint.type === 'patchMessage') {
            var patchIdMatches = !!(renderHint.message
                && String(renderHint.message.id) === String(renderHint.messageId));
            if (!hasCatMessages
                    && !syncState.hadCatMessages
                    && renderHint.orderUnchanged === true
                    && patchIdMatches) {
                var patched = store.patchMessage(renderHint.messageId, renderHint.message);
                if (patched === null) {
                    store.replaceMessages(hostMessages);
                }
            } else {
                store.replaceMessages(hasCatMessages ? hostMessages.concat(catMessages) : hostMessages);
                syncState.hadCatMessages = hasCatMessages;
            }
            syncState.lastHostMessagesRef = hostMessages;
            if (!syncedAllNonMessage && syncState.extensionsDirty) {
                store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')());
                syncState.extensionsDirty = false;
            }
            return;
        }

        if (renderHint.type === 'removeMessages') {
            if (!hasCatMessages
                    && !syncState.hadCatMessages
                    && Array.isArray(renderHint.ids)
                    && renderHint.ids.length > 0
                    && !renderHint.hasRemainingIdCollision) {
                store.removeMessages(renderHint.ids);
            } else {
                store.replaceMessages(hasCatMessages ? hostMessages.concat(catMessages) : hostMessages);
                syncState.hadCatMessages = hasCatMessages;
            }
            syncState.lastHostMessagesRef = hostMessages;
            if (!syncedAllNonMessage && syncState.extensionsDirty) {
                store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')());
                syncState.extensionsDirty = false;
            }
            return;
        }

        if (renderHint.type === 'replaceMessages') {
            store.replaceMessages(hasCatMessages ? hostMessages.concat(catMessages) : hostMessages);
            syncState.hadCatMessages = hasCatMessages;
            syncState.lastHostMessagesRef = hostMessages;
            if (!syncedAllNonMessage && (renderHint.patchExtensions || syncState.extensionsDirty)) {
                store.patchExtensions(requireBinding(I, 'buildExtensionsSlice')());
                syncState.extensionsDirty = false;
            }
            return;
        }

        if (renderHint.type === 'patchSlices') {
            if (!syncedAllNonMessage) {
                applySlicePatches(store, renderHint.slices, syncState);
            }
            var patchSlicesMessages = hasCatMessages ? hostMessages.concat(catMessages) : hostMessages;
            if (syncState.lastHostMessagesRef !== hostMessages || hasCatMessages || syncState.hadCatMessages) {
                store.replaceMessages(patchSlicesMessages);
                syncState.hadCatMessages = hasCatMessages;
                syncState.lastHostMessagesRef = hostMessages;
            }
            triggerErrorResetIfFlat(store, errorResetSeqBefore, syncedAllSlices, patchSlicesMessages);
            return;
        }

        if (!syncedAllNonMessage) {
            syncAllNonMessageSlices(store, syncState);
        }
        store.replaceMessages(hasCatMessages ? hostMessages.concat(catMessages) : hostMessages);
        syncState.hadCatMessages = hasCatMessages;
        syncState.lastHostMessagesRef = hostMessages;
    }

    function mountOrSyncWithStore(root: HTMLElement, api: ChatBundle & StoreMount, renderHint: RenderHint | undefined) {
        requireHostFields(I, 'state');
        if (I.chatStore && I.chatStoreRoot === root && I.chatStoreApi === api && I.mounted) {
            syncChatStore(I.chatStore, renderHint);
            return true;
        }

        var hasLegacyFallback = !!(api && (typeof api.mount === 'function' || typeof api.mountChatWindow === 'function'));
        var preserveSameRootStoreOnFail = !hasLegacyFallback && !!(I.chatStore && I.chatStoreRoot === root);

        var store: Partial<HostChatStore> | null = null;
        try {
            store = api.createStore();
        } catch (error) {
            console.warn('[ReactChatWindow] createStore failed; falling back to legacy mount:', error);
            if (!preserveSameRootStoreOnFail) {
                I.rejectedChatStoreApi = api;
            }
            return false;
        }
        if (!isValidChatStore(store)) {
            if (!preserveSameRootStoreOnFail) {
                I.rejectedChatStoreApi = api;
            }
            if (store && typeof store.dispose === 'function') {
                try { store.dispose(); } catch (_) {}
            }
            return false;
        }

        var nextSyncState = createEmptyStoreSyncState();
        var catMessages = typeof I.getCatLocalDisplayMessages === 'function'
            ? I.getCatLocalDisplayMessages()
            : [];
        var hasCatMessages = catMessages.length > 0;
        var hostMessages = Array.isArray(I.state.messages) ? I.state.messages : [];
        var willReleaseAudioLease = !!(I.chatStore || I.mounted) && !!(I.state && I.state.audioMessageActive);
        var postSwitchAudioTarget = (willReleaseAudioLease && typeof I.state.deferredAudioMessageTarget === 'string')
            ? I.state.deferredAudioMessageTarget
            : null;
        var reachedMountWithStore = false;
        try {
            var syncedSlices = syncAllNonMessageSlices(store, nextSyncState);
            if (postSwitchAudioTarget !== null) {
                var switchedComposer = Object.assign({}, syncedSlices.composer, {
                    audioMessageTarget: typeof I.state.onComposerAudioMessage === 'function'
                        ? (postSwitchAudioTarget || undefined)
                        : undefined
                });
                store.patchComposer(switchedComposer);
                recordComposerScalars(nextSyncState, switchedComposer);
            }
            store.replaceMessages(hasCatMessages ? hostMessages.concat(catMessages) : hostMessages);
            if (I.state.compactCaption && typeof store.setCaption === 'function') {
                store.setCaption(I.state.compactCaption);
            }
            if (I.state.turnLifecycle && typeof store.setTurnLifecycle === 'function') {
                store.setTurnLifecycle(I.state.turnLifecycle);
            }
            nextSyncState.hadCatMessages = hasCatMessages;
            nextSyncState.lastHostMessagesRef = hostMessages;
            nextSyncState.messagesDirty = false;
            reachedMountWithStore = true;
            api.mountWithStore(root, store);
        } catch (error) {
            var currentSyncState = ensureStoreSyncState();
            currentSyncState.messagesDirty = true;
            currentSyncState.nonMessageDirty = true;
            if (typeof store.dispose === 'function') {
                try { store.dispose(); } catch (_) {}
            }
            if (reachedMountWithStore && !preserveSameRootStoreOnFail) {
                I.rejectedChatStoreApi = api;
            }
            console.warn('[ReactChatWindow] store mount failed; falling back to legacy mount:', error);
            return false;
        }

        if (I.chatStore) {
            teardownOwnedChatStore(true);
        } else if (I.mounted) {
            releaseAudioMessageLeaseForStoreSwitch();
            I.mounted = false;
        }

        I._chatStoreSyncState = nextSyncState;
        I.rejectedChatStoreApi = null;
        I.chatStore = store;
        I.chatStoreRoot = root;
        I.chatStoreApi = api;
        I.mounted = true;
        return true;
    }

    function normalizeHostCompactCaptionText(text: unknown) {
        return String(text || '')
            .replace(/\[play_music:[^\]]*(\]|$)/g, '')
            .replace(/\s+/g, ' ')
            .trim();
    }

    function accumulateHostCompactCaption(current: CompactCaption | null | undefined, incoming: CaptionInput | null): CompactCaption | null {
        if (!incoming || typeof incoming !== 'object') return null;
        var turnId = incoming.turnId ? String(incoming.turnId) : '';
        if (!turnId) return null;
        var explicitSegmentId = incoming.segmentId ? String(incoming.segmentId) : '';
        var isEnded = incoming.isEnded === true;

        if (Array.isArray(incoming.segments) && incoming.segments.length > 0) {
            var clonedSegments = [];
            for (var i = 0; i < incoming.segments.length; i += 1) {
                var seg = incoming.segments[i];
                if (!seg || typeof seg !== 'object') continue;
                var segText = normalizeHostCompactCaptionText(seg.text);
                if (!segText) continue;
                var segId: string = seg.segmentId ? String(seg.segmentId) : ('legacy-segment-' + clonedSegments.length);
                clonedSegments.push({ segmentId: segId, text: segText, pauses: seg.pauses });
            }
            if (clonedSegments.length === 0) return null;
            var joined = normalizeHostCompactCaptionText(clonedSegments.map(function (s) { return s.text; }).join(' '));
            if (!joined) return null;
            var tailSeg = clonedSegments[clonedSegments.length - 1];
            return {
                turnId: turnId,
                segmentId: explicitSegmentId || tailSeg.segmentId,
                lastSegmentText: incoming.lastSegmentText ? normalizeHostCompactCaptionText(incoming.lastSegmentText) : tailSeg.text,
                segments: clonedSegments,
                text: joined,
                isEnded: isEnded,
                isTurnEnded: isEnded ? Boolean(incoming.isTurnEnded || (current && current.turnId === turnId && current.isTurnEnded)) : false
            };
        }

        if (incoming.settlementOnly === true) {
            if (!current || current.turnId !== turnId) {
                return current || null;
            }
            var settledSegments = (Array.isArray(current.segments) && current.segments.length > 0)
                ? current.segments.slice()
                : [{ segmentId: current.segmentId || 'legacy-segment-0', text: current.lastSegmentText || current.text }];
            return {
                turnId: turnId,
                segmentId: current.segmentId || settledSegments[settledSegments.length - 1].segmentId,
                lastSegmentText: current.lastSegmentText || settledSegments[settledSegments.length - 1].text,
                segments: settledSegments,
                text: current.text,
                isEnded: isEnded,
                isTurnEnded: isEnded ? Boolean(incoming.isTurnEnded || current.isTurnEnded) : false
            };
        }

        var text = normalizeHostCompactCaptionText(incoming.text);
        if (!text) return null;

        if (!current || current.turnId !== turnId) {
            var initialSegmentId = explicitSegmentId || 'legacy-segment-0';
            return {
                turnId: turnId,
                segmentId: initialSegmentId,
                lastSegmentText: text,
                segments: [{ segmentId: initialSegmentId, text: text, pauses: incoming.pauses }],
                text: text,
                isEnded: isEnded,
                isTurnEnded: isEnded && incoming.isTurnEnded === true
            };
        }

        var currentSegments = (Array.isArray(current.segments) && current.segments.length > 0)
            ? current.segments.slice()
            : [{ segmentId: current.segmentId || 'legacy-segment-0', text: current.lastSegmentText || current.text }];

        var prevSegText = current.lastSegmentText || '';
        var resolvedSegId = explicitSegmentId || (
            !prevSegText
            || text === prevSegText
            || text.indexOf(prevSegText) === 0
            || prevSegText.indexOf(text) === 0
                ? (current.segmentId || 'legacy-segment-0')
                : ('legacy-segment-' + currentSegments.length)
        );
        var existingIdx = -1;
        for (var j = 0; j < currentSegments.length; j += 1) {
            if (currentSegments[j].segmentId === resolvedSegId) {
                existingIdx = j;
                break;
            }
        }
        if (existingIdx >= 0) {
            currentSegments[existingIdx] = { segmentId: resolvedSegId, text: text, pauses: incoming.pauses };
        } else {
            currentSegments.push({ segmentId: resolvedSegId, text: text, pauses: incoming.pauses });
        }
        return {
            turnId: turnId,
            segmentId: resolvedSegId,
            lastSegmentText: text,
            segments: currentSegments,
            text: normalizeHostCompactCaptionText(currentSegments.map(function (s) { return s.text; }).join(' ')),
            isEnded: isEnded,
            isTurnEnded: isEnded ? Boolean(incoming.isTurnEnded || current.isTurnEnded) : false
        };
    }

    I.setCompactCaption = function setCompactCaption(caption: CaptionInput | null) {
        requireHostFields(I, 'state');
        var incoming: CaptionInput | null = null;
        if (caption && typeof caption === 'object') {
            var turnId = caption.turnId ? String(caption.turnId) : null;
            var text = typeof caption.text === 'string' ? caption.text : '';
            var hasSegments = Array.isArray(caption.segments) && caption.segments.length > 0;
            var settlementOnly = caption.settlementOnly === true;
            if (turnId && (text || hasSegments || settlementOnly)) {
                incoming = {
                    turnId: turnId,
                    segmentId: caption.segmentId ? String(caption.segmentId) : null,
                    text: text,
                    pauses: caption.pauses,
                    isEnded: caption.isEnded === true,
                    isTurnEnded: caption.isTurnEnded === true
                };
                if (settlementOnly) {
                    incoming.settlementOnly = true;
                }
                if (hasSegments && caption.segments) {
                    incoming.segments = caption.segments.map(function (seg) {
                        return { segmentId: String(seg.segmentId || ''), text: String(seg.text || ''), pauses: seg.pauses };
                    });
                }
                if (typeof caption.lastSegmentText === 'string' && caption.lastSegmentText) {
                    incoming.lastSegmentText = caption.lastSegmentText;
                }
            }
        }
        var accumulated = accumulateHostCompactCaption(I.state.compactCaption, incoming);
        if (I.chatStore && typeof I.chatStore.setCaption === 'function') {
            I.chatStore.setCaption(incoming);
            if (typeof I.chatStore.getSnapshot === 'function') {
                var storeSnap = I.chatStore.getSnapshot();
                if (storeSnap && Object.prototype.hasOwnProperty.call(storeSnap, 'caption')) {
                    if (storeSnap.caption === null) {
                        I.state.compactCaption = null;
                        return null;
                    }
                    if (storeSnap.caption && Array.isArray(storeSnap.caption.segments) && storeSnap.caption.segments.length > 0) {
                        I.state.compactCaption = accumulateHostCompactCaption(null, storeSnap.caption);
                        return I.state.compactCaption;
                    }
                }
            }
        }
        I.state.compactCaption = accumulated;
        return I.state.compactCaption;
    };

    I.getCompactCaption = function getCompactCaption() {
        var current = null;
        if (I.chatStore && typeof I.chatStore.getSnapshot === 'function') {
            var snap = I.chatStore.getSnapshot();
            if (snap && Object.prototype.hasOwnProperty.call(snap, 'caption')) {
                current = snap.caption || null;
                return current ? accumulateHostCompactCaption(null, current) : null;
            }
        }
        current = I.state && I.state.compactCaption ? I.state.compactCaption : null;
        return current ? accumulateHostCompactCaption(null, current) : null;
    };

    I.setTurnLifecycle = function setTurnLifecycle(lifecycle: TurnLifecycle | null) {
        requireHostFields(I, 'state');
        var next: TurnLifecycle | null = null;
        if (lifecycle && typeof lifecycle === 'object') {
            var turnId = lifecycle.turnId ? String(lifecycle.turnId).trim() : '';
            if (turnId) {
                next = {
                    turnId: turnId,
                    acceptStreaming: lifecycle.acceptStreaming === true,
                    turnEnded: lifecycle.turnEnded === true
                };
                if (lifecycle.gameClosed === true) {
                    next.gameClosed = true;
                }
            }
        }
        I.state.turnLifecycle = next;
        if (I.chatStore && typeof I.chatStore.setTurnLifecycle === 'function') {
            I.chatStore.setTurnLifecycle(next);
        }
        return next;
    };

    I.mountWindow = function mountWindow(renderHint?: RenderHint) {
        var root = requireBinding(I, 'getRoot')();
        if (!root) {
            if (I.chatStore) markChatStoreDirtyFromHint(renderHint);
            return false;
        }

        var api = window.NekoChatWindow;
        if (hasReactChatStoreApi(api) && I.rejectedChatStoreApi !== api) {
            if (mountOrSyncWithStore(root, api, renderHint)) {
                return true;
            }
        }

        var mount = api && (api.mount || api.mountChatWindow);
        if (typeof mount !== 'function') {
            // Architectural invariant (issue #4958 #4): when a store-only replacement API
            // (no legacy mount() fallback) fails inside mountWithStore() over an already-mounted
            // root, I.mounted intentionally stays `true` on the same root because the existing
            // React tree remains live and continues receiving updates through the preserved
            // I.chatStore. Only a genuine root swap tears down the old store and clears I.mounted.
            if (I.chatStore) {
                if (I.chatStoreRoot !== root) {
                    teardownOwnedChatStore(true);
                } else if (I.mounted) {
                    syncChatStore(I.chatStore, renderHint);
                    return true;
                } else {
                    markChatStoreDirtyFromHint(renderHint);
                }
            }
            return false;
        }

        if (I.chatStore) {
            teardownOwnedChatStore(true);
        }

        mount(root, requireBinding(I, 'buildRenderProps')());
        I.mounted = true;
        return true;
    }

    I.renderWindow = function renderWindow(renderHint?: RenderHint) {
        if (window.nekoChatHistory) window.nekoChatHistory.publish();
        else if (typeof I.persistWebAskHistory === 'function') I.persistWebAskHistory();
        var overlay = requireBinding(I, 'getOverlay')();
        if (!overlay || overlay.hidden) {
            markChatStoreDirtyFromHint(renderHint);
            return;
        }
        if (!I.mounted && requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact') {
            requireBinding(I, 'seedCompactSurfaceAnchorForRender')();
        }
        requireBinding(I, 'mountWindow')(renderHint);
        requireBinding(I, 'scheduleMobileContentLayout')();
    }

    I.dispatchHostEvent = function dispatchHostEvent(name, detail) {
        window.dispatchEvent(new CustomEvent(I.EVENT_PREFIX + name, { detail: detail }));
    }

    I.handleMessageAction = function handleMessageAction(message: HostMessage, action: MessageAction) {
        requireHostFields(I, 'state');
        var detail = {
            message: message,
            action: action
        };

        if (typeof I.state.onMessageAction === 'function') {
            try {
                I.state.onMessageAction(message, action);
            } catch (error) {
                console.error('[ReactChatWindow] onMessageAction failed:', error);
            }
        }

        requireBinding(I, 'dispatchHostEvent')('action', detail);
    }

    function requestAutoCollapseAfterAcceptedEnter(detail: ComposerDetail) {
        if (
            !detail
            || detail.submitMethod !== 'enter'
            || !window.nekoChatWindow
            || typeof window.nekoChatWindow.requestAutoCollapseAfterEnter !== 'function'
        ) return false;
        try {
            window.nekoChatWindow.requestAutoCollapseAfterEnter({ requestId: detail.requestId });
            return true;
        } catch (error) {
            console.warn('[ReactChatWindow] request auto-collapse after Enter failed:', error);
            return false;
        }
    }

    type IcebreakerPrompt = ChoicePrompt & { seatStage?: 'question' | 'waiting' };

    // Only the composer that accepted this story may answer it. Compact and
    // full renderers also receive one another's IPC and retained replay data.
    const retiredStories = new Set<string>();
    let storyWatch: AbortController | undefined;
    // Dismiss hides the panel immediately. The pet still has to finish
    // route/end before this particular composer can submit ordinary text.
    type StoryOwner = { name: string; mode?: string };
    let storyOwner: StoryOwner | undefined;
    let closingStory: (StoryOwner & { sessionId: string; timer: number; deadline: number }) | undefined;
    function releaseClosingStory() {
        if (closingStory) window.clearTimeout(closingStory.timer);
        closingStory = undefined;
    }
    function awaitStoryEnd(sessionId: string) {
        releaseClosingStory();
        if (!storyOwner) return;
        const timeout = 2800;
        closingStory = {
            ...storyOwner, sessionId, deadline: Date.now() + timeout,
            timer: window.setTimeout(releaseClosingStory, timeout)
        };
    }
    function storyEndPending() {
        if (!closingStory) return false;
        if (Date.now() >= closingStory.deadline || I.state?.choicePrompt || I.isCatLocalChatActive?.() || I.isVisitChatActive?.()
            || I.getCurrentChatSurfaceMode?.() !== closingStory.mode || resolveCurrentLaunchCharacterName() !== closingStory.name) {
            releaseClosingStory();
            return false;
        }
        return true;
    }
    // Retain the original submit in this composer's ordinary rollback map
    // until the controller accepts it or explicitly asks to restore it.
    let icebreakerRequestId = '';
    function forgetIcebreakerDraft() {
        if (icebreakerRequestId && I.state) delete I.state.pendingRollbackDrafts[icebreakerRequestId];
        icebreakerRequestId = '';
    }
    function retireStory(sessionId: string) {
        retiredStories.add(sessionId);
        if (retiredStories.size > 32) retiredStories.delete(retiredStories.values().next().value!);
    }

    function releaseStory() {
        forgetIcebreakerDraft();
        const prompt = I.state?.choicePrompt;
        if (prompt?.story) retireStory(prompt.sessionId);
        storyWatch?.abort();
        storyWatch = undefined;
        storyOwner = undefined;
    }

    function visibleStorySurface() {
        const mode = I.getCurrentChatSurfaceMode?.();
        if (document?.visibilityState === 'hidden' || I.getOverlay?.()?.hidden !== false
            || window.__NEKO_IS_ELECTRON_PET__ || (mode !== 'compact' && mode !== 'full')
            || I.pendingChatSurfaceMode?.mode === 'minimized' || I.getEffectiveComposerHidden?.()
            || I.state?.homeTutorialInteractionLocked || I.state?.homeTutorialInputLocked
            || I.state?.composerAttachments?.length || I.isVisitChatActive?.() || I.isCatLocalChatActive?.()) return false;
        const path = window.location?.pathname;
        if (path !== '/chat' && path !== '/chat_full') return true;
        if (mode !== (path === '/chat_full' ? 'full' : 'compact')
            || (mode === 'compact' && window.nekoChatWindow?.isCollapsed?.())) return false;
        const snapshot = I.surfaceProtocol?.getLatestSnapshot?.();
        return !snapshot || (snapshot.visible === true && snapshot.surfaceMode === mode
            && (mode === 'full' || snapshot.compactPresentation === 'expanded')
            && !snapshot.ownerLease && !snapshot.activeGameRoute?.active
            && !snapshot.suppressions?.some(reason => reason !== 'cat-playground-ball'
                && !(mode === 'full' && reason === 'full-selected')));
    }

    function dismissStory() {
        const prompt = I.state?.choicePrompt;
        if (!prompt?.story) return;
        requireBinding(I, 'handleChoiceSelect')({
            choice: 'dismiss', label: '', sessionId: prompt.sessionId, storyNode: prompt.story.node,
            ...(prompt.story.turn !== undefined ? { storyTurn: prompt.story.turn } : {})
        }, 'new_user_icebreaker');
    }

    function watchStory() {
        if (storyWatch) return;
        // The switch-complete event may already expose the next character.
        // Only the owner at mount time can be waiting for this route to end.
        storyOwner = { name: resolveCurrentLaunchCharacterName(), mode: I.getCurrentChatSurfaceMode?.() };
        storyWatch = new AbortController();
        const options = { signal: storyWatch.signal };
        const verify = () => { if (!visibleStorySurface()) dismissStory(); };
        for (const name of ['pagehide', 'react-chat-window:closed', 'react-chat-window:messages-cleared',
            'react-chat-window:chat-surface-mode-change', 'neko-character-switch-settled', 'neko:theater-before-draft']) {
            window.addEventListener(name, dismissStory, options);
        }
        document.addEventListener('visibilitychange', verify, options);
        window.addEventListener('neko:chat-surface-state-snapshot', verify, options);
        window.addEventListener('neko:yui15-story-mounted', event => {
            const detail = (event as CustomEvent).detail;
            const prompt: IcebreakerPrompt | null | undefined = I.state?.choicePrompt;
            // React has the live draft, IME and hit-test state. The controller
            // receives the failure too and owns route cleanup. Don't emit X twice.
            if (prompt?.story && prompt.seatStage !== 'waiting' && detail?.ok === false
                && detail.sessionId === prompt.sessionId && detail.storyNode === prompt.story.node
                && (detail.turn === undefined || prompt.story.turn === undefined || detail.turn === prompt.story.turn)) {
                requireBinding(I, 'clearIcebreakerChoicePrompt')(prompt.sessionId);
            }
        }, options);
    }

    function acceptStory(payload: IcebreakerPrompt, sessionId: string, waiting: boolean) {
        const story = payload.story;
        if (!story || payload.gameType !== 'new_user_icebreaker'
            || !Number.isInteger(story.day) || story.day < 1 || story.day > 15
            || (story.turn !== undefined && (!Number.isSafeInteger(story.turn) || story.turn < 1))
            || !sessionId.startsWith('icebreaker-yui15-' + story.day + '-')
            || !['root', 'A', 'B', 'AA', 'AB', 'BA', 'BB'].includes(story.node)
            || !['open', 'one', 'fold'].includes(story.mode) || typeof story.line !== 'string') return false;
        const current: IcebreakerPrompt | null | undefined = I.state?.choicePrompt;
        if (current && (!current.story || current.sessionId !== sessionId)) return false;
        // A free reply can revisit the same node. In that case the path
        // alone cannot distinguish a delayed replay from the new question.
        const priorTurn = current?.story?.turn;
        if (priorTurn !== undefined && story.turn !== undefined && story.turn <= priorTurn) return false;
        if (!visibleStorySurface()) {
            if (current?.story) dismissStory();
            else retireStory(sessionId);
            return false;
        }
        if (story.ending !== undefined && typeof story.ending !== 'boolean') return false;
        if (current?.story?.ending) return false;
        if (story.ending) {
            // Only the answered question can present its closing line. There
            // is no new turn to claim and no option left to click.
            return waiting && current?.seatStage === 'waiting' && current.story?.node === story.node
                && story.mode === 'open' && !!story.line.trim();
        }
        if (current?.story) {
            const node = current.story.node;
            if (story.node === node) {
                // A free reply can add a new line and reopen the same pair.
                // Identical retained IPC must not unlock the old submitted pair.
                return waiting ? current.seatStage !== 'waiting'
                    : current.seatStage === 'waiting' && (story.line !== current.story.line
                        || (priorTurn !== undefined && story.turn !== undefined));
            }
            // A repeated prompt must not reopen a consumed step or roll the story back.
            const prefix = node === 'root' ? '' : node;
            if (waiting || !story.node.startsWith(prefix) || story.node.length !== prefix.length + 1) return false;
        } else if (waiting || story.node !== 'root') return false;
        return true;
    }

    // Keep the gap closed locally as well, before the pet has received the
    // answer over IPC. Only a new question or a clear can enable submission.
    function consumeIcebreakerPrompt(prompt: IcebreakerPrompt): IcebreakerPrompt | null {
        if (prompt.seatStage !== 'question' && !prompt.story) return null;
        return {
            source: 'new_user_icebreaker', gameType: prompt.gameType, sessionId: prompt.sessionId,
            ...(prompt.story ? { story: prompt.story } : {}),
            seatStage: 'waiting', options: []
        };
    }

    // 返回值交回 React：false（或兑现为 false 的 Promise）表示没发出去，紧凑条据此不再等她回复
    I.handleComposerSubmit = function handleComposerSubmit(payload) {
        requireHostFields(I, 'state');
        if (payload?.storyEnding === true) {
            // React keeps this exact draft and returns focus to the ordinary
            // editor. Don't race a regular send against the pet's route/end.
            const prompt = I.state.choicePrompt;
            if (prompt?.story?.ending && payload.sessionId === prompt.sessionId
                && (payload.storyTurn === undefined || prompt.story.turn === undefined || payload.storyTurn === prompt.story.turn)
                && payload.storyNode === prompt.story.node) dismissStory();
            return false;
        }
        const locked = I.state.homeTutorialInteractionLocked || I.state.homeTutorialInputLocked
            || requireBinding(I, 'isHomeTutorialInteractionLocked')() || requireBinding(I, 'getEffectiveComposerHidden')();
        const waitingForEnd = storyEndPending();
        const selected: IcebreakerPrompt | null = I.state.choicePrompt;
        // A seat answer cannot reach its owner while this window is switching.
        // Use the same deferred draft restore as a late story submission.
        const switchingSeat = selected?.source === 'new_user_icebreaker' && !selected.story
            && selected.seatStage === 'question' && guideHost.appState?.isSwitchingCatgirl === true;
        if (locked && !switchingSeat && !waitingForEnd && !selected?.story && payload?.storyNode === undefined) return false;
        var requestId = payload && typeof payload.requestId === 'string' && payload.requestId
            ? payload.requestId
            : ('req-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8));
        var detail: ComposerDetail = {
            text: payload && typeof payload.text === 'string' ? payload.text : '',
            requestId: requestId,
            submitMethod: payload && (payload.submitMethod === 'enter' || payload.submitMethod === 'button')
                ? payload.submitMethod
                : 'button'
        };

        const lostSurface = selected?.story && (locked || !visibleStorySurface());
        if (lostSurface) dismissStory();
        if (locked || switchingSeat || waitingForEnd || (payload?.storyNode !== undefined && (lostSurface || !selected?.story
            || payload.sessionId !== selected.sessionId || payload.storyNode !== selected.story.node
            || (payload.storyTurn !== undefined && selected.story.turn !== undefined && payload.storyTurn !== selected.story.turn)))) {
            // React can still be submitting the previous paint after a clear
            // or node change. Never redirect that draft to a different owner.
            if (detail.text) {
                I.state.pendingRollbackDrafts[detail.requestId] = detail.text;
                window.setTimeout(() => requireBinding(I, 'rollbackLastDraft')(detail.requestId), 0);
            }
            return false;
        }
        if (typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive()) {
            if (!detail.text.trim()) return;
            if (typeof I.submitCatLocalChatText === 'function') {
                if (I.submitCatLocalChatText(detail)) {
                    requestAutoCollapseAfterAcceptedEnter(detail);
                }
            }
            return;
        }

        var hasAttachments = I.state.composerAttachments && I.state.composerAttachments.length > 0;
        const hasText = !!detail.text.trim();
        // Icebreakers only accept text. An attachment can enable Send even
        // when no answer would reach the controller. Keep the question live.
        if (!hasText && selected?.source === 'new_user_icebreaker') return false;
        if (!hasText && !hasAttachments) return;

        // Clear stale GalGame options as soon as the user sends anything; the
        // next turn-end will trigger a fresh fetch if the mode is still on.
        // invalidatePendingGalgameRequest unconditionally bumps the seq + aborts
        // the in-flight fetch (so a still-pending wait callback or response
        // can't land into the new turn context); we only re-render when the
        // visible state actually changed.
        if (requireBinding(I, 'invalidatePendingGalgameRequest')()) {
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        }

        // Store last submitted text for rollback on RESPONSE_TOO_LONG
        // Preserve original whitespace so rollback restores exactly what the user typed
        if (hasText) {
            I.state.pendingRollbackDrafts[detail.requestId] = detail.text;
        } else {
            delete I.state.pendingRollbackDrafts[detail.requestId];
        }
        // Clear any stale rollback so it won't overwrite this new draft
        if (I.state.rollbackDraft) {
            console.log('[ROLLBACK] handleComposerSubmit: clearing rollbackDraft length=' + I.state.rollbackDraft.length + ' key=' + I.state._rollbackKey);
        }
        I.state.rollbackDraft = '';

        // 串门接管了输入框（visit-chat.js）：按阶段先拦、带收件人发出；被拦下时文字留在输入框
        if (typeof I.isVisitChatActive === 'function' && I.isVisitChatActive()) {
            // 过了阶段检查返回的是「真正发没发出去」的 Promise<boolean>，原样交回 React
            var visitResult = typeof I.submitVisitChatText === 'function' ? I.submitVisitChatText(detail) : false;
            if (visitResult) {
                requestAutoCollapseAfterAcceptedEnter(detail);
                return visitResult;
            }
            return false;
        }

        if (I.state.choicePrompt && I.state.choicePrompt.source === 'new_user_icebreaker') {
            var prompt: IcebreakerPrompt = I.state.choicePrompt;
            if (prompt.seatStage === 'waiting') {
                if (!prompt.story) forgetIcebreakerDraft();
                // React clears its draft even on a rejected submit. Restore it
                // after that render, without queueing or sending on their behalf.
                window.setTimeout(() => requireBinding(I, 'rollbackLastDraft')(detail.requestId), 0);
                return false;
            }
            var icebreakerDetail = {
                sessionId: prompt.sessionId || '',
                ...(prompt.story ? { storyNode: prompt.story.node } : {}),
                ...(prompt.story?.turn !== undefined ? { storyTurn: prompt.story.turn } : {}),
                text: detail.text,
                requestId: detail.requestId
            };
            I.state.choicePrompt = consumeIcebreakerPrompt(prompt);
            if (prompt.story || prompt.seatStage === 'question') icebreakerRequestId = detail.requestId;
            else delete I.state.pendingRollbackDrafts[detail.requestId];
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['composer', 'extensions'] });
            window.dispatchEvent(new CustomEvent('neko:icebreaker-free-text-submitted', { detail: icebreakerDetail }));
            requireBinding(I, 'dispatchHostEvent')('icebreaker-free-text-submit', icebreakerDetail);
            try {
                var interpage = window.appInterpage;
                if (interpage && typeof interpage.postIcebreakerFreeTextSubmitted === 'function') {
                    interpage.postIcebreakerFreeTextSubmitted(icebreakerDetail);
                }
            } catch (error) {
                console.warn('[NewUserIcebreaker] free text broadcast failed:', error);
            }
            if (!prompt.story) requestAutoCollapseAfterAcceptedEnter(detail);
            return;
        }

        var submitResult: false | void | ReturnType<NonNullable<HostState['onComposerSubmit']>>;
        if (typeof I.state.onComposerSubmit === 'function') {
            try {
                submitResult = I.state.onComposerSubmit(detail);
            } catch (error) {
                console.error('[ReactChatWindow] onComposerSubmit failed:', error);
                submitResult = false;
            }
        } else if (window.appButtons && typeof window.appButtons.sendTextPayload === 'function') {
            submitResult = window.appButtons.sendTextPayload(detail.text, {
                source: 'react-chat-window',
                requestId: detail.requestId,
                submitMethod: detail.submitMethod
            });
        } else {
            var input = requireBinding(I, '$')('textInputBox') as HTMLInputElement | null;
            var sendButton = requireBinding(I, '$')('textSendButton');
            if (input && sendButton) {
                input.value = detail.text;
                sendButton.click();
            } else {
                console.warn('[ReactChatWindow] no composer submit handler available');
            }
        }

        requireBinding(I, 'dispatchHostEvent')('submit', detail);
        return submitResult;
    }

    I.prepareCompactHistoryDropSubmit = function prepareCompactHistoryDropSubmit(payload: HistoryDrop) {
        requireHostFields(I, 'state');
        var detail = payload || {};
        var text = typeof detail.text === 'string' ? detail.text.trim() : '';
        var images = Array.isArray(detail.images) ? detail.images : [];
        if (!text && images.length === 0) return false;

        if (requireBinding(I, 'invalidatePendingGalgameRequest')()) {
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        }

        var requestId = typeof detail.requestId === 'string' ? detail.requestId : '';
        if (requestId) {
            if (text) {
                I.state.pendingRollbackDrafts[requestId] = text;
            } else {
                delete I.state.pendingRollbackDrafts[requestId];
            }
        }
        if (I.state.rollbackDraft) {
            console.log('[ROLLBACK] prepareCompactHistoryDropSubmit: clearing rollbackDraft length=' + I.state.rollbackDraft.length + ' key=' + I.state._rollbackKey);
        }
        I.state.rollbackDraft = '';
        return true;
    }

    I.queuePendingAvatarInteraction = function queuePendingAvatarInteraction(detail: AvatarInteraction) {
        requireHostFields(I, 'state');
        var interactionId = String(
            detail && (detail.interactionId || detail.interaction_id) || ''
        ).trim();
        if (interactionId && I.state.pendingAvatarInteractions.some(function (pending) {
            return String(pending && (pending.interactionId || pending.interaction_id) || '').trim() === interactionId;
        })) {
            return;
        }
        I.state.pendingAvatarInteractions.push(detail);
        if (I.state.pendingAvatarInteractions.length > 8) {
            I.state.pendingAvatarInteractions.shift();
        }
    };

    I.handleTheaterSuggestedInputSelect = function handleTheaterSuggestedInputSelect(text: string) {
        requireHostFields(I, 'state');
        if (typeof I.state.onTheaterSuggestedInputSelect === 'function') {
            I.state.onTheaterSuggestedInputSelect(String(text || ''));
        }
    };

    I.handleTheaterSubmit = function handleTheaterSubmit(text: string) {
        requireHostFields(I, 'state');
        if (typeof I.state.onTheaterSubmit === 'function') {
            I.state.onTheaterSubmit(String(text || ''));
        }
    };

    I.handleTheaterEnd = function handleTheaterEnd() {
        requireHostFields(I, 'state');
        if (typeof I.state.onTheaterEnd === 'function') I.state.onTheaterEnd();
    };

    I.handleAvatarInteraction = function handleAvatarInteraction(payload: AvatarInteraction) {
        requireHostFields(I, 'state');
        var detail = payload || {};

        if (typeof I.state.onAvatarInteraction === 'function') {
            try {
                I.state.onAvatarInteraction(detail);
            } catch (error) {
                console.error('[ReactChatWindow] onAvatarInteraction failed:', error);
            }
        } else {
            // React can become interactive before app-buttons binds the
            // authoritative Host callback. Preserve the committed interaction;
            // the auxiliary DOM event is not a delivery acknowledgement.
            requireBinding(I, 'queuePendingAvatarInteraction')(detail);
            console.warn('[ReactChatWindow] avatar interaction handler not ready; queued for host binding');
        }

        requireBinding(I, 'dispatchHostEvent')('avatar-interaction', detail);
    }

    I.handleAvatarToolStateChange = function handleAvatarToolStateChange(payload: AvatarToolState) {
        requireHostFields(I, 'state');
        var detail = payload || {};

        if (typeof I.state.onAvatarToolStateChange === 'function') {
            try {
                I.state.onAvatarToolStateChange(detail);
            } catch (error) {
                console.error('[ReactChatWindow] onAvatarToolStateChange failed:', error);
            }
        }

        requireBinding(I, 'dispatchHostEvent')('avatar-tool-state', detail);
    }

    I.handleComposerImportImage = function handleComposerImportImage() {
        requireHostFields(I, 'state');
        if (typeof I.state.onComposerImportImage === 'function') {
            try {
                I.state.onComposerImportImage();
            } catch (error) {
                console.error('[ReactChatWindow] onComposerImportImage failed:', error);
            }
        } else if (window.appButtons && typeof window.appButtons.openImageImportPicker === 'function') {
            window.appButtons.openImageImportPicker();
        } else {
            console.warn('[ReactChatWindow] no import image handler available');
        }

        requireBinding(I, 'dispatchHostEvent')('import-image', {});
    }

    // 语音消息：聊天窗等待这个 Promise；拒绝时 Error.name 为 AudioMessageRejected，
    // message 为 'busy' 表示会话忙，其余视为一般失败（草稿保留，可用同一 requestId 重试）
    I.handleComposerAudioMessage = function handleComposerAudioMessage(payload: AudioMessage) {
        requireHostFields(I, 'state');
        const handler = I.state.onComposerAudioMessage;
        if (typeof handler !== 'function') {
            var unavailable = new Error('unavailable');
            unavailable.name = 'AudioMessageRejected';
            return Promise.reject(unavailable);
        }
        return Promise.resolve().then(function () {
            return handler(payload);
        });
    };

    I.handleAudioMessageActiveChange = function handleAudioMessageActiveChange(active: boolean, phase?: HostState['audioMessagePhase']) {
        requireHostFields(I, 'state');
        I.state.audioMessageActive = active === true;
        I.state.audioMessagePhase = typeof phase === 'string' ? phase : (active === true ? 'active' : 'idle');
        if (I.shellStateMachine && typeof I.shellStateMachine.syncAudioMessageLease === 'function') {
            I.shellStateMachine.syncAudioMessageLease(I.state.audioMessageActive, I.state.audioMessagePhase);
        }
        if (!I.state.audioMessageActive && typeof I.state.deferredAudioMessageTarget === 'string') {
            // 草稿刚结束：被推迟的收起马上生效，不留可以再点麦克风的空档
            I.state.audioMessageTarget = I.state.deferredAudioMessageTarget;
            I.state.deferredAudioMessageTarget = null;
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['composer'] });
        }
    };

    I.handleComposerScreenshot = function handleComposerScreenshot() {
        requireHostFields(I, 'state');
        var handled = false;
        if (typeof I.state.onComposerScreenshot === 'function') {
            try {
                I.state.onComposerScreenshot();
                handled = true;
            } catch (error) {
                console.error('[ReactChatWindow] onComposerScreenshot failed:', error);
                handled = false;
            }
        } else if (window.appButtons && typeof window.appButtons.captureScreenshotToPendingList === 'function') {
            try {
                window.appButtons.captureScreenshotToPendingList();
                handled = true;
            } catch (error) {
                console.error('[ReactChatWindow] captureScreenshotToPendingList failed:', error);
                handled = false;
            }
        } else {
            console.warn('[ReactChatWindow] no screenshot handler available');
        }

        requireBinding(I, 'dispatchHostEvent')('screenshot', { handled: handled });
        return handled;
    }

    I.handleComposerRemoveAttachment = function handleComposerRemoveAttachment(attachmentId: string) {
        requireHostFields(I, 'state');
        if (typeof I.state.onComposerRemoveAttachment === 'function') {
            try {
                I.state.onComposerRemoveAttachment(String(attachmentId || ''));
            } catch (error) {
                console.error('[ReactChatWindow] onComposerRemoveAttachment failed:', error);
            }
        } else if (window.appButtons && typeof window.appButtons.removePendingAttachmentById === 'function') {
            window.appButtons.removePendingAttachmentById(String(attachmentId || ''));
        } else {
            console.warn('[ReactChatWindow] no remove attachment handler available');
        }

        requireBinding(I, 'dispatchHostEvent')('remove-attachment', { attachmentId: attachmentId });
    }

    /**
     * Rollback last submitted text to the React composer input.
     * Called when backend discards response due to RESPONSE_TOO_LONG.
     */
    I.rollbackLastDraft = function rollbackLastDraft(requestId: string) {
        requireHostFields(I, 'state');
        var rollbackText = (requestId && Object.prototype.hasOwnProperty.call(I.state.pendingRollbackDrafts, requestId))
            ? I.state.pendingRollbackDrafts[requestId]
            : '';
        if (!rollbackText) return;
        // Use a unique key each time so React useEffect can distinguish invocations
        I.state.rollbackDraft = rollbackText;
        I.state._rollbackKey = 'rb-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6);
        delete I.state.pendingRollbackDrafts[requestId];
        console.log('[ROLLBACK] rollbackLastDraft: rollbackDraftPresent=true length=' + I.state.rollbackDraft.length + ' key=' + I.state._rollbackKey);
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['composer'] });
    }

    I.clearPendingRollbackDraft = function clearPendingRollbackDraft(requestId: string) {
        requireHostFields(I, 'state');
        if (!requestId) return;
        delete I.state.pendingRollbackDrafts[requestId];
    }

    I.handleJukeboxClick = function handleJukeboxClick() {
        try {
            if (typeof window.__nekoJukeboxToggle === 'function') {
                // Electron 多窗口模式：通过 IPC 打开独立 Jukebox 窗口
                window.__nekoJukeboxToggle();
            } else if (typeof window.Jukebox !== 'undefined' && typeof window.Jukebox.toggle === 'function') {
                window.Jukebox.toggle();
            } else {
                console.warn('[ReactChatWindow] Jukebox not available');
            }
        } finally {
            requireBinding(I, 'dispatchHostEvent')('jukebox-click', {});
        }
    }

    var TOOLBAR_MINI_GAME_URLS: Record<string, string> = {
        soccer: '/soccer_demo',
        badminton: '/badminton_demo',
        air_basketball: '/air_basketball',
        drawing_guess: '/drawing_guess_demo',
    };
    var TOOLBAR_LAUNCH_DEDUPE_MS = 600;
    var WATCH_TOGETHER_LAUNCH_PREFIX = 'neko.watchTogether.launch.';
    var WATCH_TOGETHER_LAUNCH_TTL_MS = 60000;
    var lastToolbarLaunchAt = 0;
    var lastToolbarLaunchKey = '';

    function resolveCurrentLaunchCharacterName() {
        try {
            // 优先读 window.appState.lanlan_name：切换角色时它先更新，window.lanlan_config 可能滞后
            var name = (window.appState && window.appState.lanlan_name)
                || (window.lanlan_config && window.lanlan_config.lanlan_name)
                || '';
            return typeof name === 'string' ? name.trim() : '';
        } catch (_) {
            return '';
        }
    }

    function createLaunchSessionId() {
        try {
            if (window.crypto && typeof window.crypto.randomUUID === 'function') {
                return window.crypto.randomUUID();
            }
            if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
                var bytes = new Uint8Array(16);
                window.crypto.getRandomValues(bytes);
                return Array.prototype.map.call(bytes, function (b) {
                    return b.toString(16).padStart(2, '0');
                }).join('');
            }
        } catch (_) {}
        return 'tb_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 10);
    }

    function createWatchTogetherLaunchToken() {
        try {
            if (window.crypto && typeof window.crypto.randomUUID === 'function') {
                return window.crypto.randomUUID();
            }
            if (window.crypto && typeof window.crypto.getRandomValues === 'function') {
                var bytes = new Uint8Array(16);
                window.crypto.getRandomValues(bytes);
                return Array.prototype.map.call(bytes, function (b) {
                    return b.toString(16).padStart(2, '0');
                }).join('');
            }
        } catch (_) {}
        return '';
    }

    function storeWatchTogetherLaunchIntent(intent: LaunchIntent) {
        var token = createWatchTogetherLaunchToken();
        if (!token) return null;
        try {
            var storage = window.localStorage;
            if (!storage) return null;
            var now = Date.now();
            // 顺手清理过期的一次性启动凭证，避免 localStorage 残留
            for (var i = storage.length - 1; i >= 0; i -= 1) {
                var k = storage.key(i);
                if (!k || k.indexOf(WATCH_TOGETHER_LAUNCH_PREFIX) !== 0) continue;
                try {
                    var existing = JSON.parse(storage.getItem(k) || 'null');
                    if (!existing || typeof existing.expires_at !== 'number' || existing.expires_at < now) {
                        storage.removeItem(k);
                    }
                } catch (_) {
                    storage.removeItem(k);
                }
            }
            var storageKey = WATCH_TOGETHER_LAUNCH_PREFIX + token;
            storage.setItem(storageKey, JSON.stringify({
                token: token,
                session_id: intent.sessionId,
                lanlan_name: intent.lanlanName || '',
                mode: intent.mode,
                prepare_url: intent.prepareUrl || '',
                topic: intent.topic || '',
                expires_at: now + WATCH_TOGETHER_LAUNCH_TTL_MS,
            }));
            return {
                token: token,
                cleanup: function () {
                    try { storage.removeItem(storageKey); } catch (_) {}
                },
            };
        } catch (_) {
            return null;
        }
    }

    function openToolbarActivityWindow(pathname: string, extraParams?: Record<string, string> | null, dedupeKey?: string, beforeOpen?: PreparePopup | null) {
        if (requireBinding(I, 'isHomeTutorialInteractionLocked')()) return;
        var now = Date.now();
        var key = dedupeKey || pathname;
        if (key === lastToolbarLaunchKey && (now - lastToolbarLaunchAt) < TOOLBAR_LAUNCH_DEDUPE_MS) {
            return;
        }
        lastToolbarLaunchAt = now;
        lastToolbarLaunchKey = key;

        var params = new URLSearchParams();
        var characterName = resolveCurrentLaunchCharacterName();
        var sessionId = createLaunchSessionId();
        if (characterName) params.set('lanlan_name', characterName);
        params.set('session_id', sessionId);
        if (extraParams && typeof extraParams === 'object') {
            Object.keys(extraParams).forEach(function (k) {
                var val = extraParams[k];
                if (typeof val === 'string' && val.trim()) {
                    params.set(k, val.trim());
                }
            });
        }
        var cleanupOnBlock = null;
        if (typeof beforeOpen === 'function') {
            cleanupOnBlock = beforeOpen(params, sessionId, characterName) || null;
        }
        var targetUrl = pathname + '?' + params.toString();
        // 在用户点击的同步调用栈里开窗，避免异步后被浏览器弹窗拦截
        var popup = null;
        try {
            popup = window.open(targetUrl, '_blank');
        } catch (_) {
            popup = null;
        }
        if (!popup) {
            if (typeof cleanupOnBlock === 'function') {
                cleanupOnBlock();
            }
            requireBinding(I, 'showToast')(
                requireBinding(I, 'getI18nText')('chat.toolbarPopupBlocked', '浏览器拦截了新窗口，请允许弹出窗口后再试'),
                3500
            );
        }
    }

    I.handleMiniGameLaunch = function handleMiniGameLaunch(gameType: string) {
        var pathname = TOOLBAR_MINI_GAME_URLS[gameType];
        if (!pathname) return;
        openToolbarActivityWindow(pathname, null, 'game:' + gameType);
    }

    I.handleStickerOptimisticUpdate = function handleStickerOptimisticUpdate(detail: StickerDetail) {
        if (!detail || !detail.messageId || !Array.isArray(detail.items) || detail.items.length === 0) return;
        if (detail.visitMode && typeof I.upsertVisitStickerBubble === 'function') {
            I.upsertVisitStickerBubble(detail);
            return;
        }
        if (window.appChat && typeof window.appChat.upsertReactUserStickerMessage === 'function') {
            window.appChat.upsertReactUserStickerMessage(detail);
        }
    };

    I.handleStickerOptimisticDiscard = function handleStickerOptimisticDiscard(messageId: string) {
        if (!messageId) return;
        if (typeof I.discardVisitStickerBubble === 'function') {
            I.discardVisitStickerBubble(String(messageId));
            return;
        }
        if (window.reactChatWindowHost && typeof window.reactChatWindowHost.removeMessage === 'function') {
            window.reactChatWindowHost.removeMessage(String(messageId));
        }
    };

    I.handleStickerBatchSubmit = function handleStickerBatchSubmit(detail: StickerDetail) {
        if (!detail || !Array.isArray(detail.items) || detail.items.length === 0) return false;
        if (detail.visitMode && typeof I.submitVisitStickers === 'function') {
            return I.submitVisitStickers(detail);
        }
        if (window.appButtons && typeof window.appButtons.sendStickerBatchPayload === 'function') {
            return window.appButtons.sendStickerBatchPayload(detail);
        }
        if (detail.messageId) {
            requireBinding(I, 'handleStickerOptimisticDiscard')(String(detail.messageId));
        }
        return false;
    };

    I.handleWatchTogetherLaunch = function handleWatchTogetherLaunch(request?: WatchLaunch) {
        var payload: WatchLaunch = request && typeof request === 'object' ? request : { mode: 'open' };
        var mode: WatchLaunch['mode'] = payload.mode === 'prepare' || payload.mode === 'discover' ? payload.mode : 'open';
        var prepareUrl = mode === 'prepare' && typeof payload.url === 'string' ? payload.url.trim() : '';
        var topic = mode === 'discover' && typeof payload.topic === 'string' ? payload.topic.trim() : '';
        if (mode === 'prepare' && !prepareUrl) {
            mode = 'open';
        }
        // 自动准备/发现只通过同源短时一次性、绑定 session_id 的 launch_token 交接，
        // 绝不信任外部通过 URL query 直接传入的 prepare_url / discover=1。
        var beforeOpen = mode === 'open' ? null : function (params: URLSearchParams, sessionId: string, characterName: string) {
            var stored = storeWatchTogetherLaunchIntent({
                sessionId: sessionId,
                lanlanName: characterName,
                mode: mode,
                prepareUrl: prepareUrl,
                topic: topic,
            });
            if (!stored) return null;
            params.set('launch_token', stored.token);
            return stored.cleanup;
        };
        openToolbarActivityWindow('/watch_together', null, 'watch:' + mode, beforeOpen);
    }

    function captureAvatarDirect() {
        if (!window.avatarPortrait || typeof window.avatarPortrait.capture !== 'function') {
            // Electron 多窗口模式：通过 IPC 请求 Pet 窗口截取头像
            if (window.__NEKO_MULTI_WINDOW__ && typeof window.__nekoRequestAvatarPreview === 'function') {
                // Model preview broadcasts must never contain a custom display image.
                if (window.appChatAvatar && typeof window.appChatAvatar.getModelAvatarDataUrl === 'function') {
                    var cached = window.appChatAvatar.getModelAvatarDataUrl();
                    if (cached) {
                        window.dispatchEvent(new CustomEvent('chat-avatar-preview-updated', {
                            detail: { dataUrl: cached, source: 'cached' }
                        }));
                        requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewReady', '头像已更新'), 2500);
                        return;
                    }
                }
                requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewGenerating', '正在生成当前头像...'), 2000);
                var finished = false;
                var timerId: ReturnType<typeof setTimeout> | null = null;
                var finish = function (success: boolean) {
                    if (finished) return;
                    finished = true;
                    window.removeEventListener('neko:avatar-preview-ipc-result', onResult);
                    if (timerId) { clearTimeout(timerId); timerId = null; }
                    if (success) {
                        requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewReady', '头像已更新'), 2500);
                    } else {
                        requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewFailed', '生成头像失败'), 3000);
                    }
                };
                var onResult = function (e: DetailEvent<{ dataUrl?: string }>) {
                    finish(!!(e.detail && e.detail.dataUrl));
                };
                window.addEventListener('neko:avatar-preview-ipc-result', onResult);
                timerId = setTimeout(function () { finish(false); }, 10000);
                try {
                    window.__nekoRequestAvatarPreview();
                } catch (err) {
                    console.error('[ReactChatWindow] __nekoRequestAvatarPreview threw:', err);
                    finish(false);
                }
                return;
            }
            requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewUnavailable', '头像预览功能尚未就绪。'), 3000);
            return;
        }

        requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewGenerating', '正在生成当前头像...'), 2000);

        window.avatarPortrait.capture({
            width: 320, height: 320, padding: 0.035,
            shape: 'rounded', radius: 40,
            background: 'rgba(255, 255, 255, 0.96)',
            includeDataUrl: true
        }).then(function (result) {
            if (result && result.dataUrl) {
                // Dispatch the same event that app-chat-adapter.js already listens to
                window.dispatchEvent(new CustomEvent('chat-avatar-preview-updated', {
                    detail: {
                        dataUrl: result.dataUrl,
                        modelType: result.modelType || '',
                        source: 'react-chat-window'
                    }
                }));
                requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewReady', '头像已更新'), 2500);
            } else {
                console.warn('[ReactChatWindow] Avatar capture completed without dataUrl');
                requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewFailed', '生成头像失败'), 3000);
            }
        }).catch(function (error: unknown) {
            console.error('[ReactChatWindow] Avatar capture failed:', error);
            requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.avatarPreviewFailed', '生成头像失败'), 3000);
        });
    }

    I.handleAvatarGeneratorClick = function handleAvatarGeneratorClick() {
        try {
            // 统一走独立头像预览弹窗；弹窗模块自行处理缓存与 IPC 回退。
            if (window.appChatAvatar && typeof window.appChatAvatar.showPopup === 'function') {
                var anchor = document.getElementById('avatarPreviewHeaderButton')
                    || document.getElementById('avatarPreviewButton')
                    || null;
                window.appChatAvatar.showPopup(anchor);
                return;
            }
            // 极端兜底：弹窗模块加载失败时仍保持原有直采逻辑。
            captureAvatarDirect();
        } finally {
            requireBinding(I, 'dispatchHostEvent')('avatar-generator-click', {});
        }
    }

    I.handleExportConversationClick = function handleExportConversationClick() {
        try {
            if (window.appChatExport && typeof window.appChatExport.open === 'function') {
                window.appChatExport.open();
                return;
            }
            var exportButton = document.getElementById('exportConversationButton');
            if (exportButton && typeof exportButton.click === 'function') {
                exportButton.click();
                return;
            }
            requireBinding(I, 'showToast')(requireBinding(I, 'getI18nText')('chat.exportPreviewFailed', '导出预览生成失败'), 3000);
        } finally {
            requireBinding(I, 'dispatchHostEvent')('chat-export-click', {});
        }
    }

    function syncSubtitleWindowFromTranslateToggle(enabled: boolean) {
        var subtitleWindow = window.nekoSubtitleWindow;
        if (!subtitleWindow) return;
        try {
            if (typeof subtitleWindow.setEnabled === 'function') {
                subtitleWindow.setEnabled(!!enabled);
            } else if (enabled && typeof subtitleWindow.show === 'function') {
                subtitleWindow.show();
            } else if (!enabled && typeof subtitleWindow.hide === 'function') {
                subtitleWindow.hide();
            }
        } catch (error) {
            console.warn('[ReactChatWindow] subtitle window visibility sync failed:', error);
        }
    }

    I.setTranslateEnabled = function setTranslateEnabled(enabled, options) {
        requireHostFields(I, 'state');
        var requestOptions = options || {};
        var next = !!enabled;
        var shouldPersist = requestOptions.persist !== false;
        var syncSource = requestOptions.source || 'react-chat-host-set-enabled';
        if (requestOptions.syncBridge !== false) {
            try {
                var bridge = window.subtitleBridge;
                if (bridge && typeof bridge.setSubtitleEnabled === 'function') {
                    bridge.setSubtitleEnabled(next, {
                        persist: shouldPersist,
                        source: syncSource
                    });
                } else {
                    throw new Error('subtitleBridge.setSubtitleEnabled unavailable');
                }
            } catch (err) {
                console.warn('[ReactChatWindow] bridge set enabled failed, using fallback:', err);
                var appSt = window.appState;
                var subtitleStore = window.nekoSubtitleShared;
                if (appSt) appSt.subtitleEnabled = next;
                var synced = false;
                if (subtitleStore && typeof subtitleStore.updateSettings === 'function') {
                    try {
                        subtitleStore.updateSettings({
                            subtitleEnabled: next
                        }, {
                            persist: shouldPersist,
                            source: syncSource
                        });
                        synced = true;
                    } catch (storeErr) {
                        console.warn('[ReactChatWindow] subtitle shared update failed:', storeErr);
                    }
                }
                if (!synced && shouldPersist) {
                    try {
                        localStorage.setItem('subtitleEnabled', String(next));
                    } catch (storageErr) {
                        console.warn('[ReactChatWindow] localStorage subtitleEnabled persist failed:', storageErr);
                    }
                }
            }
        }

        if (shouldPersist
            && window.appSettings
            && typeof window.appSettings.saveSettings === 'function') {
            try {
                window.appSettings.saveSettings();
            } catch (saveErr) {
                console.warn('[ReactChatWindow] appSettings.saveSettings failed:', saveErr);
            }
        }

        I.state.viewProps = Object.assign({}, requireBinding(I, 'ensureViewProps')(), { translateEnabled: next });
        syncSubtitleWindowFromTranslateToggle(next);
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });

        if (requestOptions.suppressHostEvent !== true) {
            requireBinding(I, 'dispatchHostEvent')('translate-toggle', { enabled: next });
        }
        return next;
    }

    I.handleTranslateToggle = function handleTranslateToggle() {
        requireHostFields(I, 'state');
        var bridge = window.subtitleBridge;
        var next;

        try {
            if (bridge && typeof bridge.toggle === 'function') {
                // Use full toggle with runtime side effects (hide/show subtitle, clear timers, re-translate)
                next = bridge.toggle();
            } else {
                throw new Error('subtitleBridge.toggle unavailable');
            }
        } catch (err) {
            console.warn('[ReactChatWindow] bridge.toggle failed, using fallback:', err);
            // Fallback: flip flag manually if bridge not loaded or threw
            var appSt = window.appState;
            var subtitleStore = window.nekoSubtitleShared;
            var subtitleState = subtitleStore && typeof subtitleStore.getSettings === 'function'
                ? subtitleStore.getSettings()
                : null;
            var viewProps = requireBinding(I, 'ensureViewProps')();
            var current = (viewProps && typeof viewProps.translateEnabled !== 'undefined')
                ? !!viewProps.translateEnabled
                : (
                    appSt && typeof appSt.subtitleEnabled !== 'undefined'
                        ? !!appSt.subtitleEnabled
                        : (subtitleState ? !!subtitleState.subtitleEnabled : (localStorage.getItem('subtitleEnabled') === 'true'))
                );
            next = !current;
            if (appSt) appSt.subtitleEnabled = next;
            if (subtitleStore && typeof subtitleStore.updateSettings === 'function') {
                subtitleStore.updateSettings({
                    subtitleEnabled: next
                }, {
                    source: 'react-chat-fallback-toggle'
                });
            } else {
                localStorage.setItem('subtitleEnabled', String(next));
            }
            if (window.appSettings && typeof window.appSettings.saveSettings === 'function') {
                window.appSettings.saveSettings();
            }
        }

        // Update React prop to reflect new state
        I.state.viewProps = Object.assign({}, requireBinding(I, 'ensureViewProps')(), { translateEnabled: next });
        syncSubtitleWindowFromTranslateToggle(next);
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });

        requireBinding(I, 'dispatchHostEvent')('translate-toggle', { enabled: next });
    }

    function syncTranslateEnabledFromSubtitleState(enabled: boolean) {
        requireHostFields(I, 'state');
        var next = !!enabled;
        var props = requireBinding(I, 'ensureViewProps')();
        if (props.translateEnabled === next) {
            return;
        }
        I.state.viewProps = Object.assign({}, props, { translateEnabled: next });
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
    }

    function handleSubtitleSettingsChange(event: DetailEvent<SubtitleChange> | { detail: SubtitleChange }) {
        var detail = event && event.detail ? event.detail : {};
        var changedKeys = Array.isArray(detail.changedKeys) ? detail.changedKeys : [];
        if (changedKeys.length && changedKeys.indexOf('subtitleEnabled') === -1) {
            return;
        }
        if (!detail.state || typeof detail.state.subtitleEnabled === 'undefined') {
            return;
        }
        syncTranslateEnabledFromSubtitleState(detail.state.subtitleEnabled);
    }

    I.bindSubtitleSettingsSync = function bindSubtitleSettingsSync() {
        var subtitleStore = window.nekoSubtitleShared;
        if (subtitleStore && typeof subtitleStore.subscribeSettings === 'function') {
            subtitleStore.subscribeSettings(function(stateValue, detail) {
                var syncDetail = detail || {};
                if (!syncDetail.state) {
                    syncDetail = Object.assign({}, syncDetail, { state: stateValue });
                }
                handleSubtitleSettingsChange({ detail: syncDetail });
            });
            return;
        }
        window.addEventListener('neko-subtitle-settings-change', handleSubtitleSettingsChange);
    }

    // ============================ GalGame mode ============================
    function isGalgameModeTemporarilyDisabled() {
        requireHostFields(I, 'state');
        return !!I.state.galgameTemporarilyDisabled;
    }

    I.isHomeTutorialRunning = function isHomeTutorialRunning() {
        var manager = window.universalTutorialManager;
        return !!(
            manager
            && manager.currentPage === 'home'
            && manager.isTutorialRunning
        );
    }

    I.isHomeTutorialInteractionLocked = function isHomeTutorialInteractionLocked() {
        requireHostFields(I, 'state');
        if (I.state.homeTutorialInteractionLocked || requireBinding(I, 'isHomeTutorialRunning')()) {
            return true;
        }
        try {
            return typeof window.isNekoHomeTutorialInteractionLocked === 'function'
                && window.isNekoHomeTutorialInteractionLocked() === true;
        } catch (_) {
            return false;
        }
    }

    I.setGalgameModeTemporarilyDisabled = function setGalgameModeTemporarilyDisabled(disabled, options) {
        requireHostFields(I, 'state');
        var requestOptions = options || {};
        var next = !!disabled;
        var changed = I.state.galgameTemporarilyDisabled !== next;
        I.state.galgameTemporarilyDisabled = next;

        if (next) {
            requireBinding(I, 'setGalgameModeEnabled')(false, {
                persist: false,
                skipRender: requestOptions.skipRender === true
            });
        } else if (changed) {
            requireBinding(I, 'setGalgameModeEnabled')(requireBinding(I, 'readGalgameModePreference')(), {
                persist: false,
                suppressRefetch: true,
                skipRender: requestOptions.skipRender === true
            });
        }
    }

    function syncTutorialGalgameSuppression() {
        requireHostFields(I, 'state');
        requireBinding(I, 'setGalgameModeTemporarilyDisabled')(
            I.state.homeTutorialInputLocked || requireBinding(I, 'isHomeTutorialInteractionLocked')(),
            { skipRender: true }
        );
    }

    I.setGalgameModeEnabled = function setGalgameModeEnabled(enabled, options) {
        requireHostFields(I, 'state');
        var requestOptions = options || {};
        var next = !!enabled;
        if (next && !requestOptions.force && (isGalgameModeTemporarilyDisabled() || requireBinding(I, 'isHomeTutorialInteractionLocked')())) {
            next = false;
        }
        var changed = I.state.galgameModeEnabled !== next;
        I.state.galgameModeEnabled = next;
        if (!next) {
            I.state.galgameOptions = [];
            I.state.galgameOptionsLoading = false;
            I.state._galgameRequestSeq += 1;
            // Toggling off mid-fetch must also kill the in-flight request so
            // the summary-tier inference doesn't keep running uselessly until
            // the 30s timeout (or finishes and is silently discarded).
            abortPendingGalgameFetch();
        }
        requireBinding(I, 'applyGalgameBodyClass')();
        if ((!requestOptions || requestOptions.persist !== false) && !isGalgameModeTemporarilyDisabled()) {
            requireBinding(I, 'persistGalgameModePreference')(next);
        }
        if (!requestOptions.skipRender) {
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        } else {
            ensureStoreSyncState().extensionsDirty = true;
        }
        if (changed) {
            // 派发 effective 值（与 body class 一致）：composer 隐藏期间即使
            // setGalgameModeEnabled(true) 也广播 enabled=false，避免监听器
            // (chat.html syncWindowToGalgameMin 等) 与 body class 状态分歧。
            requireBinding(I, 'dispatchHostEvent')('galgame-mode-change', { enabled: requireBinding(I, 'getEffectiveGalgameEnabled')() });
            // OFF→ON: if the chat overlay is currently visible, refetch the
            // latest turn's options so the user sees A/B/C immediately rather
            // than waiting for the next turn-end. Gating on overlay visibility
            // avoids wasting a summary-tier call during init() (where the
            // window is still hidden) and respects the same skip rule the
            // turn-end handler uses for voice-only / proactive paths.
            if (next && !requestOptions.suppressRefetch) {
                var overlay = requireBinding(I, 'getOverlay')();
                if (overlay && !overlay.hidden) {
                    requireBinding(I, 'fetchPendingIcebreakerGalgameHandoffOrLatest')();
                }
            }
        }
    }

    function scheduleHostTimeout(fn: () => void, delay: number) {
        if (typeof window !== 'undefined' && typeof window.setTimeout === 'function') {
            return window.setTimeout(fn, delay);
        }
        return setTimeout(fn, delay);
    }

    function clearHostTimeout(id: HostTimer) {
        if (id === null || id === undefined) return;
        if (typeof window !== 'undefined' && typeof window.clearTimeout === 'function') {
            window.clearTimeout(id);
            return;
        }
        clearTimeout(id);
    }

    I.handleCancelledGalgameBubbleWait = function handleCancelledGalgameBubbleWait(seqAtSchedule: number) {
        if (typeof seqAtSchedule !== 'number'
                || !I.state
                || I.state._galgameRequestSeq !== seqAtSchedule
                || typeof I.invalidatePendingGalgameRequest !== 'function') {
            return false;
        }
        if (I.invalidatePendingGalgameRequest() && typeof I.renderWindow === 'function') {
            try {
                I.renderWindow({ type: 'patchSlices', slices: ['extensions'] });
            } catch (error) {
                console.warn('[ReactChatWindow] renderWindow failed during cancelled galgame wait:', error);
            }
        }
        return true;
    };

    I.waitForAssistantBubblesFlushed = function waitForAssistantBubblesFlushed(maxWaitMs?: number, turnId?: string | null) {
        // Pure wait utility backed by AssistantTurnPipeline.whenDrained() (zero polling).
        // Cancels the underlying waiter immediately on timeout so _drainWaiters never leaks;
        // business callers explicitly consume `{ drained, cancelled }` rather than relying
        // on implicit GalGame side effects here.
        var waitMs = (typeof maxWaitMs === 'number' && Number.isFinite(maxWaitMs))
            ? Math.max(0, maxWaitMs)
            : 4000;
        var pipeline = window.AssistantTurnPipeline;

        if (pipeline && typeof pipeline.whenDrained === 'function') {
            var abortController = typeof AbortController === 'function' ? new AbortController() : null;
            var drainOptions = abortController ? { signal: abortController.signal } : undefined;
            let pendingDrain: DrainPromise | null = null;
            try {
                pendingDrain = arguments.length >= 2
                    ? (drainOptions ? pipeline.whenDrained(turnId, drainOptions) : pipeline.whenDrained(turnId))
                    : (drainOptions ? pipeline.whenDrained(undefined, drainOptions) : pipeline.whenDrained());
            } catch (_) {
                pendingDrain = null;
            }
            if (pendingDrain && typeof pendingDrain.then === 'function') {
                const drainPromise = pendingDrain;
                return new Promise<BubbleWait>(function (resolve) {
                    var settled = false;
                    var timeoutId: HostTimer | null = null;

                    function cancelUnderlyingWaiter() {
                        if (abortController) {
                            try { abortController.abort(); } catch (_) {}
                        }
                        if (typeof drainPromise.cancel === 'function') {
                            try { drainPromise.cancel(); } catch (_) {}
                        }
                    }

                    function finish(result: BubbleWait, shouldCancelWaiter: boolean) {
                        if (settled) return;
                        settled = true;
                        if (timeoutId !== null) {
                            clearHostTimeout(timeoutId);
                            timeoutId = null;
                        }
                        if (shouldCancelWaiter) {
                            cancelUnderlyingWaiter();
                        }
                        resolve(result);
                    }

                    if (waitMs > 0) {
                        timeoutId = scheduleHostTimeout(function () {
                            timeoutId = null;
                            finish({ drained: false, cancelled: false, timedOut: true }, true);
                        }, waitMs);
                    }

                    drainPromise.then(function (status) {
                        var cancelled = !!(status && status.cancelled === true);
                        var drained = status && typeof status.drained === 'boolean'
                            ? status.drained
                            : !cancelled;
                        if (cancelled) finish({ drained: false, cancelled: true }, false);
                        else if (drained) finish({ drained: true, cancelled: false }, false);
                        else finish({ drained: false, cancelled: false }, false);
                    }, function () {
                        finish({ drained: false, cancelled: true }, false);
                    });

                    if (waitMs === 0) {
                        Promise.resolve().then(function () {
                            finish({ drained: false, cancelled: false, timedOut: true }, true);
                        });
                    }
                });
            }
        }

        return new Promise<BubbleWait>(function (resolve) {
            function isDrained() {
                var q = window._assistantReplyQueue;
                var processing = !!window._isProcessingRealisticQueue;
                var queueEmpty = !Array.isArray(q) || q.length === 0;
                return queueEmpty && !processing;
            }
            if (isDrained()) {
                resolve({ drained: true, cancelled: false });
                return;
            }
            if (waitMs === 0) {
                resolve({ drained: false, cancelled: false, timedOut: true });
                return;
            }
            var settled = false;
            var timeoutId: HostTimer | null = null;
            function finish(result: BubbleWait) {
                if (settled) return;
                settled = true;
                if (timeoutId !== null) {
                    clearHostTimeout(timeoutId);
                    timeoutId = null;
                }
                if (typeof window.removeEventListener === 'function') {
                    window.removeEventListener('neko-realistic-queue-idle', onIdle);
                }
                resolve(result);
            }
            function onIdle() {
                if (isDrained()) {
                    finish({ drained: true, cancelled: false });
                }
            }
            if (typeof window.addEventListener === 'function') {
                window.addEventListener('neko-realistic-queue-idle', onIdle);
            }
            timeoutId = scheduleHostTimeout(function () {
                timeoutId = null;
                var drainedNow = isDrained();
                finish(drainedNow
                    ? { drained: true, cancelled: false, timedOut: false }
                    : { drained: false, cancelled: false, timedOut: true });
            }, waitMs);
        });
    }

    function isNewUserIcebreakerChatMessage(message: HostMessage) {
        if (!message) return false;
        var messageId = typeof message.id === 'string' ? message.id : '';
        if (messageId.indexOf('icebreaker-user-') === 0
                || messageId.indexOf('icebreaker-assistant-') === 0) {
            return true;
        }
        if (message.source === 'new_user_icebreaker') return true;
        var icebreaker = message.icebreaker && typeof message.icebreaker === 'object'
            ? message.icebreaker
            : {};
        return icebreaker.source === 'new_user_icebreaker';
    }

    function getRecentGalgameMessageHistory(options?: GalgameHandoff): HistoryRow[] {
        requireHostFields(I, 'state', 'GALGAME_HISTORY_LIMIT');
        var requestOptions = options && typeof options === 'object' ? options : {};
        var icebreakerHandoffMessageId = String(requestOptions.icebreakerHandoffMessageId || '');
        var msgs = Array.isArray(I.state.messages) ? I.state.messages : [];
        var collected: HistoryRow[] = [];
        for (var i = msgs.length - 1; i >= 0 && collected.length < I.GALGAME_HISTORY_LIMIT; i--) {
            var m = msgs[i];
            if (!m) continue;
            if (isYuiGuideChatMessage(m)) continue;
            if (m.role !== 'assistant' && m.role !== 'user') continue;
            var isApprovedCompletedHandoff = false;
            if (isNewUserIcebreakerChatMessage(m)) {
                isApprovedCompletedHandoff = !!(
                    icebreakerHandoffMessageId
                    && String(m.id || '') === icebreakerHandoffMessageId
                    && m.role === 'assistant'
                );
                // While the latest conversation turn belongs to the scripted
                // icebreaker, do not fall back to an older ordinary assistant
                // turn and generate unrelated GalGame choices for it. The sole
                // exception is the final handoff line explicitly released by the
                // completed icebreaker session; that one line seeds GalGame once.
                if (!isApprovedCompletedHandoff) {
                    if (!collected.length) return [];
                    continue;
                }
            }
            // A delayed handoff is valid only while its final bubble is still
            // the latest conversation turn. Never let its one-shot approval
            // reach past newer ordinary user/assistant activity.
            if (icebreakerHandoffMessageId && !collected.length && !isApprovedCompletedHandoff) {
                return [];
            }
            var text = '';
            if (Array.isArray(m.blocks)) {
                for (var j = 0; j < m.blocks.length; j++) {
                    var block = m.blocks[j];
                    if (block && block.type === 'text' && typeof block.text === 'string') {
                        text += (text ? '\n' : '') + block.text;
                    }
                }
            }
            text = text.replace(/\[play_music:[^\]]*(\]|$)/g, '').trim();
            if (!text) continue;
            collected.push({ role: m.role, text: text });
            // The completed icebreaker handoff intentionally seeds GalGame
            // from its final assistant line alone. Older scripted or ordinary
            // history belongs to the conversation before this boundary.
            if (isApprovedCompletedHandoff) break;
        }
        return collected.reverse();
    }

    function pickAcceptLanguage() {
        // GalGame option copy is part of the visible UI, so its template locale
        // follows the interface instead of the active character's conversation
        // language preference.
        try {
            if (typeof window.getCurrentLocale === 'function') {
                var loc = window.getCurrentLocale();
                if (loc) return String(loc);
            }
        } catch (_) {}
        if (window.i18next && typeof window.i18next.language === 'string') return window.i18next.language;
        if (typeof navigator !== 'undefined' && typeof navigator.language === 'string') return navigator.language;
        return '';
    }

    var GALGAME_FETCH_TIMEOUT_MS = 30000;
    var _galgameAbortController: AbortController | null = null;
    let currentGalgameRequest: { messageId?: string; body: string } | null = null;

    function abortPendingGalgameFetch() {
        currentGalgameRequest = null;
        if (_galgameAbortController) {
            try { _galgameAbortController.abort(); } catch (_) {}
            _galgameAbortController = null;
        }
    }

    function isTheaterPresentationActive(viewProps: ViewProps | null) {
        return !!(viewProps && viewProps.theaterPresentation && viewProps.theaterPresentation.active === true);
    }

    I.isTheaterPresentationActive = function () {
        requireHostFields(I, 'state');
        return isTheaterPresentationActive(I.state.viewProps);
    };

    I.fetchGalgameOptionsForLatestTurn = function fetchGalgameOptionsForLatestTurn(options) {
        requireHostFields(I, 'state');
        var requestOptions = options && typeof options === 'object' ? options : {};
        if (isGalgameModeTemporarilyDisabled()) return;
        if (!I.state.galgameModeEnabled) return;
        // Re-verify terminal control at submit time: a terminal that lost control
        // while waiting for bubbles to flush must not submit /api/galgame/options.
        if (window.nekoTerminalControl && typeof window.nekoTerminalControl.isReadonly === 'function'
                && window.nekoTerminalControl.isReadonly()) {
            return;
        }
        // 小剧场演绎期间选项槽由剧场推荐输入占用；普通聊天的 A/B/C 既不显示也不应再花一次 summary 模型调用。
        if (isTheaterPresentationActive(I.state.viewProps)) return;
        // icebreaker 脚本选项激活期间不抢选项槽——含揭示延迟内 prompt 已就位、按钮尚未
        // 露出（choicePrompt 非 null 但 getRevealedChoicePrompt 返回 null）的那段。否则
        // icebreaker 台词的 turn-end 会触发 galgame A/B/C，在脚本选项露出前挤进同一槽位
        // （Codex P2）。icebreaker 运行在 home tutorial 之外，galgameTemporarilyDisabled
        // 此时并不覆盖它，故须单独按 choicePrompt 拦。
        if (I.state.choicePrompt && I.state.choicePrompt.source === 'new_user_icebreaker') return;
        var history = getRecentGalgameMessageHistory(requestOptions);
        if (!history.length) return;
        if (history[history.length - 1].role !== 'assistant') return;

        var payload: GalgamePayload = {
            messages: history,
            language: pickAcceptLanguage()
        };
        try {
            if (window.appState && typeof window.appState.lanlan_name === 'string' && window.appState.lanlan_name) {
                payload.lanlan_name = window.appState.lanlan_name;
            }
        } catch (_) {}
        try {
            // getCurrentUserName() returns the literal English placeholder 'You'
            // when no real user name can be resolved. Sending that overrides the
            // backend's localized GALGAME_DEFAULT_MASTER_PLACEHOLDER fallback,
            // so we only forward a name when it's a genuine user-set value.
            var currentUserName = requireBinding(I, 'getCurrentUserName')();
            if (typeof currentUserName === 'string' && currentUserName && currentUserName !== 'You') {
                payload.master_name = currentUserName;
            }
        } catch (_) {}

        // F8 and restoring the minimized chat can reopen the same turn many times.
        // Compare before aborting so a pending fetch can finish. The body also
        // covers edits, locale and name changes without a new message ID.
        const body = JSON.stringify(payload);
        const messageId = findLatestDialogueMessage(I.state.messages)?.id;
        if (requestOptions.reuseExisting && currentGalgameRequest?.body === body
                && currentGalgameRequest.messageId === messageId
                && (I.state.galgameOptionsLoading || I.state.galgameOptions.length > 0)) {
            return;
        }

        // Cancel any prior in-flight request — keeps summary-tier load down
        // when turns arrive faster than the model can answer, and ensures a
        // hung server side isn't held open while the panel is no longer
        // listening for it.
        abortPendingGalgameFetch();
        currentGalgameRequest = { messageId, body };
        var controller = (typeof AbortController === 'function') ? new AbortController() : null;
        _galgameAbortController = controller;
        var requestSeq = ++I.state._galgameRequestSeq;
        I.state.galgameOptions = [];
        I.state.galgameOptionsLoading = true;
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });

        // 30s timeout cleanup: clears loading state in addition to aborting,
        // so the catch's blanket AbortError swallow doesn't leave the panel
        // stuck. Aborts triggered by invalidation paths instead bump the seq
        // *and* clear state up front, so the catch's seq-mismatch return is
        // still the right thing for those.
        var timeoutId = controller ? setTimeout(function () {
            timeoutId = null;
            if (_galgameAbortController === controller) {
                _galgameAbortController = null;
            }
            try { if (controller) controller.abort(); } catch (_) {}
            if (requestSeq !== I.state._galgameRequestSeq) return;
            currentGalgameRequest = null;
            I.state.galgameOptions = [];
            I.state.galgameOptionsLoading = false;
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        }, GALGAME_FETCH_TIMEOUT_MS) : null;

        function clearTimer() {
            if (timeoutId !== null) {
                clearTimeout(timeoutId);
                timeoutId = null;
            }
            if (_galgameAbortController === controller) {
                _galgameAbortController = null;
            }
        }

        fetch('/api/galgame/options', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body,
            signal: controller ? controller.signal : undefined
        }).then(function (resp) {
            if (!resp || !resp.ok) throw new Error('HTTP ' + (resp && resp.status));
            return resp.json();
        }).then(function (data: { options?: GalgameOption[]; fallback?: boolean }) {
            clearTimer();
            if (requestSeq !== I.state._galgameRequestSeq) return;
            var opts = (data && Array.isArray(data.options)) ? data.options.slice(0, 3) : [];
            opts = opts.filter(function (o: Partial<GalgameOption>) {
                return o && typeof o.label === 'string' && typeof o.text === 'string';
            }).map(function (o: GalgameOption) {
                return { label: String(o.label).slice(0, 4), text: String(o.text) };
            });
            // Show fallback choices now, but let the next restore retry generation.
            if (!opts.length || data.fallback === true) currentGalgameRequest = null;
            I.state.galgameOptions = opts;
            I.state.galgameOptionsLoading = false;
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        }).catch(function (err) {
            clearTimer();
            if (requestSeq !== I.state._galgameRequestSeq) return;
            // A local abort already cleared the panel. Other network failures
            // must release the pending request so the next open can retry.
            if (controller?.signal.aborted) return;
            currentGalgameRequest = null;
            console.warn('[ReactChatWindow] galgame options fetch failed:', err);
            I.state.galgameOptions = [];
            I.state.galgameOptionsLoading = false;
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        });
    }

    I.rememberIcebreakerGalgameHandoff = function rememberIcebreakerGalgameHandoff(messageId: string) {
        requireHostFields(I, 'state');
        var normalizedMessageId = String(messageId || '');
        if (!normalizedMessageId) return false;
        I.state.pendingIcebreakerGalgameHandoffMessageId = normalizedMessageId;
        return true;
    };

    I.fetchPendingIcebreakerGalgameHandoffOrLatest = function fetchPendingIcebreakerGalgameHandoffOrLatest() {
        requireHostFields(I, 'state');
        var messageId = String(I.state.pendingIcebreakerGalgameHandoffMessageId || '');
        var handoffOptions = messageId ? {
            icebreakerHandoffMessageId: messageId
        } : null;
        // A hidden window may remain closed while the conversation advances.
        // In that case discard the stale scoped approval, then use the normal
        // latest-turn path instead of suppressing valid newer GalGame options.
        if (handoffOptions && !getRecentGalgameMessageHistory(handoffOptions).length) {
            I.state.pendingIcebreakerGalgameHandoffMessageId = '';
            handoffOptions = null;
        }
        requireBinding(I, 'fetchGalgameOptionsForLatestTurn')({ ...handoffOptions, reuseExisting: true });
    };

    I.handleGalgameModeToggle = function handleGalgameModeToggle() {
        requireHostFields(I, 'state');
        if (requireBinding(I, 'isHomeTutorialInteractionLocked')()) {
            requireBinding(I, 'setGalgameModeEnabled')(false, { persist: false });
            return;
        }
        if (isGalgameModeTemporarilyDisabled()) {
            requireBinding(I, 'setGalgameModeEnabled')(false, { persist: false });
            return;
        }
        // setGalgameModeEnabled handles the OFF→ON refetch internally.
        requireBinding(I, 'setGalgameModeEnabled')(!I.state.galgameModeEnabled);
    }

    // 和 handleComposerSubmit 一样把发送结果交回 React（false 或兑现为 false 的 Promise 表示没发出去）
    I.handleGalgameOptionSelect = function handleGalgameOptionSelect(option) {
        requireHostFields(I, 'state');
        if (requireBinding(I, 'isHomeTutorialInteractionLocked')() || requireBinding(I, 'getEffectiveComposerHidden')()) return false;
        if (!option || typeof option.text !== 'string') return false;
        var text = option.text.trim();
        if (!text) return false;
        // Clear options immediately so the panel doesn't keep stale entries while
        // the next turn streams in.
        requireBinding(I, 'invalidatePendingGalgameRequest')();
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });

        var detail: HostEventMap['galgame-option-select'] = {
            text: text,
            requestId: 'galgame-' + Date.now() + '-' + Math.random().toString(36).slice(2, 8),
            source: 'galgame-option',
            label: option.label
        };
        var submitResult = requireBinding(I, 'handleComposerSubmit')(detail);
        requireBinding(I, 'dispatchHostEvent')('galgame-option-select', detail);
        return submitResult;
    }

    // ---- 通用 ChoicePrompt：mini-game invite / new-user icebreaker ----
    // React 组件 onChoice 回调把 option + source 一起传上来。source==='galgame'
    // 走旧路径（dummy fallback，正常不会到这里——galgame 仍然走 onGalgameOptionSelect
    // 直接 callback；这里只是 BC 兜底）。

    I.handleChoiceSelect = function handleChoiceSelect(option, source) {
        requireHostFields(I, 'state');
        if (!option || typeof option.choice !== 'string') return;
        if (source === 'new_user_icebreaker') {
            var prompt: IcebreakerPrompt | null = I.state.choicePrompt;
            if (!prompt || prompt.source !== 'new_user_icebreaker') return;
            const dismiss = option.choice === 'dismiss';
            if (prompt.story) {
                if (option.sessionId !== undefined && option.sessionId !== prompt.sessionId) return;
                if (option.storyNode !== undefined && option.storyNode !== prompt.story.node) return;
                if (option.storyTurn !== undefined && prompt.story.turn !== undefined && option.storyTurn !== prompt.story.turn) return;
                if (!dismiss && !visibleStorySurface()) return dismissStory();
                if (!dismiss && (!option.sessionId || !option.storyNode
                    || !prompt.options.some(o => o.choice === option.choice))) return;
            } else if (dismiss || option.storyNode !== undefined) return;
            if (!dismiss && prompt.seatStage === 'waiting') return;
            var detail = {
                sessionId: option.sessionId || prompt.sessionId || '',
                ...(prompt.story ? { storyNode: prompt.story.node } : {}),
                ...(prompt.story?.turn !== undefined ? { storyTurn: prompt.story.turn } : {}),
                gameType: prompt.gameType || 'new_user_icebreaker',
                choice: option.choice,
                label: option.label || '',
                option: option
            };
            if (dismiss) awaitStoryEnd(prompt.sessionId);
            if (dismiss) releaseStory();
            I.state.choicePrompt = dismiss ? null : consumeIcebreakerPrompt(prompt);
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
            window.dispatchEvent(new CustomEvent('neko:icebreaker-choice-selected', {
                detail: detail
            }));
            requireBinding(I, 'dispatchHostEvent')('icebreaker-choice-selected', detail);
            try {
                var interpage = window.appInterpage;
                if (interpage && typeof interpage.postIcebreakerChoiceSelected === 'function') {
                    interpage.postIcebreakerChoiceSelected(detail);
                }
            } catch (error) {
                console.warn('[NewUserIcebreaker] choice broadcast failed:', error);
            }
            return;
        }
        if (requireBinding(I, 'isHomeTutorialInteractionLocked')() || requireBinding(I, 'getEffectiveComposerHidden')()) return;
        if (source === 'galgame') {
            // Forward to legacy galgame handler if it shows up here
            if (typeof option.text === 'string') {
                requireBinding(I, 'handleGalgameOptionSelect')(option);
            }
            return;
        }
        if (source === 'mini_game_invite') {
            handleMiniGameInviteChoice(option);
            return;
        }
    }

    I.handleCompactChatStateChange = function handleCompactChatStateChange(nextCompactChatState) {
        requireHostFields(I, 'state');
        var normalized = requireBinding(I, 'normalizeCompactChatState')(nextCompactChatState);
        if (normalized === 'input' && (I.state.homeTutorialInputLocked || requireBinding(I, 'isHomeTutorialInteractionLocked')())) {
            return;
        }
        if (typeof I.isCatLocalChatActive === 'function'
            && I.isCatLocalChatActive()
            && normalized !== 'input') {
            return;
        }
        requireBinding(I, 'setCompactChatState')(normalized);
    }

    // 聊天条左边的毛线球点下去以后，React 自己把条收成小球（拉线头，compactYarnFold.ts）；收到头时调这里，
    // 宿主在同一帧把聊天窗换成小球（球心落在条里那颗球的球心，样子和条收好的那一刻一模一样）。
    // 收到一半再点会掉头，那一路宿主不参与；所以这里没有要等的动画，也没有要取消的定时器。
    // 最小化控制权在宿主：走 setChatSurfaceMode('minimized')（setMinimized、位置持久化、chat-surface-mode-change 派发都在其中）。
    I.compactMinimizeCancelSeq = 0; // 关窗序号（closeWindow 里递增），传给 React：重开时条丢掉收了一半的样子
    I.compactMinimizeBallTargetAnchor = null;
    // 形态变更、关窗时清掉记下的球心（收起时 setChatSurfaceMode 会重新量一次）。
    I.clearCompactMinimizePressTimer = function clearCompactMinimizePressTimer() {
        I.compactMinimizeBallTargetAnchor = null;
    }
    I.handleCompactMinimizeRequest = function handleCompactMinimizeRequest() {
        if (I.isMinimizeTransitioning) return false;
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'compact') return false;
        requireBinding(I, 'rememberCompactMinimizeBallTargetAnchor')();
        var desktopHandoff = window.__nekoDesktopCompactBallHandoff;
        if (requireBinding(I, 'isElectronChatWindow')()
            && desktopHandoff
            && typeof desktopHandoff.requestCollapseHandoff === 'function') {
            var cancelSeq = I.compactMinimizeCancelSeq;
            var currentDraft = I.shellStateMachine?.captureAudioHandoff?.();
            var handled = false;
            try {
                handled = desktopHandoff.requestCollapseHandoff({
                    commit: function (options?: { fallbackToLegacy?: boolean; awaitResult?: boolean }) {
                        if (I.compactMinimizeCancelSeq !== cancelSeq || (currentDraft && !currentDraft.isCurrent())) return false;
                        var mode = requireBinding(I, 'getCurrentChatSurfaceMode')();
                        if (mode !== 'compact' && mode !== 'minimized') return false;
                        // The desktop can broadcast its minimized carrier before
                        // commit. Still send the button override for this draft.
                        if (mode === 'minimized' && !currentDraft?.commit) return;
                        if (options?.awaitResult === true && currentDraft?.commit) return currentDraft.commit();
                        var takenOver = !(options && options.fallbackToLegacy === true);
                        requireBinding(I, 'setChatSurfaceMode')('minimized', {
                            skipShellCollapseAnimation: true,
                            fromCompactMinimizeButton: true,
                            desktopBallAlreadyTakenOver: takenOver
                        });
                    }
                }) === true;
            } catch (err) {
                if (typeof console !== 'undefined' && console.warn) {
                    console.warn('[ReactChat] requestCollapseHandoff failed, falling back to legacy minimize:', err);
                }
                handled = false;
            }
            if (handled) return true;
        }
        requireBinding(I, 'setChatSurfaceMode')('minimized', { skipShellCollapseAnimation: true, fromCompactMinimizeButton: true });
        return true;
    }

    function handleMiniGameInviteChoice(option: PromptOption) {
        requireHostFields(I, 'state');
        if (requireBinding(I, 'isHomeTutorialInteractionLocked')()) return;
        var prompt = I.state.choicePrompt;
        if (!prompt || prompt.source !== 'mini_game_invite') return;
        var sessionId = prompt.sessionId || '';
        // 暂存原 prompt 用于失败回滚——网络异常时让用户能再点一次（CodeRabbit
        // Major 指出原版 fetch fail 仅 console.warn，用户看着空 UI 不知道发生
        // 啥）。立即清 prompt 防连点；fail catch 里恢复。
        var rollbackPrompt = prompt;
        I.state.choicePrompt = null;
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });

        var characterName = '';
        try {
            // 优先读 window.appState.lanlan_name —— 角色切换时 appState 先更新，
            // window.lanlan_config 可能滞后；用旧 lanlan_name 调 endpoint 会被
            // 后端按错误角色查 pending invite 直接 expired。同 GalGame 请求路径
            // 保持一致（CodeRabbit Major 指出）。
            characterName = (window.appState && window.appState.lanlan_name)
                || (window.lanlan_config && window.lanlan_config.lanlan_name)
                || '';
        } catch (_) {}

        var requestBody = {
            lanlan_name: characterName,
            choice: option.choice,
            session_id: sessionId
        };

        // accept 路径预开 popup（**仍在用户点击的同步上下文**）保留 user-gesture
        // 上下文。后续 fetch resolve 后再 window.open 会被浏览器 popup blocker
        // 识别为非手势触发拦截——pre-open 后 .location.href 注入 URL 不会被拦
        // （codex P2 指出原版 fetch 后 window.open 失败时 state 已 responded
        // 用户失去重试入口）。decline / later 路径不开窗口，无此处理。
        var preOpenedWindow: Window | null = null;
        // theater 复用具名窗口（桌面壳靠窗口名识别窗控），所以 window.open 可能返回
        // 用户上一次邀约或「更多剧本」留下的旧选剧窗口。只有本次新建的空白窗口才归
        // 我们写占位和关闭——接管旧窗口会擦掉用户正在浏览的页面。
        var preOpenedIsFresh = false;
        if (option.choice === 'accept') {
            try {
                preOpenedWindow = window.open('', prompt.gameType === 'theater' ? 'neko_theater_market' : '_blank');
                if (preOpenedWindow) {
                    // 已有同源窗口不是 about:blank；跨域读取抛异常则按「非新建」处理。
                    try {
                        preOpenedIsFresh = preOpenedWindow.location.href === 'about:blank';
                    } catch (_) {
                        preOpenedIsFresh = false;
                    }
                    // 给个临时占位文本免得用户看到 about:blank 一闪
                    try {
                        if (preOpenedIsFresh) preOpenedWindow.document.write(
                            '<title>Loading mini-game…</title><body style="background:#111;color:#888;font:14px sans-serif;padding:20px">Loading mini-game…</body>'
                        );
                    } catch (_) {}
                }
            } catch (_) {
                preOpenedWindow = null;
            }
        }
        // 只关本次新建的占位窗口；旧选剧窗口只聚焦，别替用户关掉它。
        var closePreOpened = function () {
            if (!preOpenedWindow || preOpenedWindow.closed) return;
            try {
                if (preOpenedIsFresh) preOpenedWindow.close();
                else preOpenedWindow.focus();
            } catch (_) {}
        };

        // 必须带 CSRF token：后端 endpoint 用 _validate_local_mutation_request
        // 拒绝缺 token 的请求，否则所有合法点击都会被 403 reject、prompt 已清掉
        // 但 invite state 没更新 —— codex P1 指出。沿用 nekoLocalMutationSecurity
        // 共享 helper（其它 prompt endpoint 同款），含 token 缺失时 refresh + 重
        // 试一次的协议。
        var bodyJson = JSON.stringify(requestBody);
        var doFetch = function (headers: Record<string, string>) {
            return fetch('/api/mini_game/invite/respond', {
                method: 'POST',
                headers: Object.assign({ 'Content-Type': 'application/json' }, headers || {}),
                body: bodyJson
            });
        };
        const sec = window.nekoLocalMutationSecurity;
        var firstHeadersPromise = sec && typeof sec.getMutationHeaders === 'function'
            ? sec.getMutationHeaders()
            : Promise.resolve({});
        firstHeadersPromise.then(doFetch).then(function (resp: Response) {
            // 403 + csrf_validation_failed → refresh token 重试一次（与 prompt
            // endpoint 同协议）
            if (resp.status === 403 && sec && typeof sec.refreshToken === 'function') {
                return resp.clone().json().catch(function () { return null; }).then(function (errBody: { error_code?: string } | null) {
                    var code = errBody && errBody.error_code;
                    if (code === 'csrf_validation_failed') {
                        return sec.refreshToken().then(function () {
                            return sec.getMutationHeaders();
                        }).then(doFetch);
                    }
                    return resp;
                });
            }
            return resp;
        }).then(function (resp: Response) {
            return resp.ok ? resp.json() : Promise.reject(new Error('HTTP ' + resp.status));
        }).then(function (data: { action?: string; game_type?: string; game_url?: string }) {
            if (!data || data.action !== 'open_game' || !data.game_url) {
                // 非 accept outcome（cooldown / suppress / expired）→ 关掉占位 popup
                closePreOpened();
                return;
            }
            // accept：优先注入 URL 进 pre-opened popup（保留用户手势上下文，
            // 浏览器 popup blocker 不拦）；pre-open 失败时 fallback 调
            // launchMiniGameInternal（可能被拦但留个 console.warn 兜底）。
            if (preOpenedWindow && !preOpenedWindow.closed) {
                try {
                    preOpenedWindow.location.href = data.game_url;
                    if (sessionId) {
                        I.state._launchedMiniGameSessionIds[sessionId] = true;
                    }
                    return;
                } catch (err) {
                    console.warn('[MiniGameInvite] pre-opened window navigation failed:', err);
                    closePreOpened();
                }
            }
            // pre-open 失败 fallback：直接 window.open（有被 popup blocker 拦
            // 的风险，但 accept-path-via-pre-open 已是主路径，到此处罕见）。
            launchMiniGameInternal({
                sessionId: sessionId,
                gameType: data.game_type || rollbackPrompt.gameType || '',
                url: data.game_url,
                source: 'button'
            });
        }).catch(function (err: unknown) {
            console.warn('[MiniGameInvite] respond endpoint failed:', err);
            closePreOpened();
            // 网络/服务异常 → 回滚 prompt 让用户能再试。但只在当前 prompt 仍是
            // null（即用户没在 fetch 期间触发新 prompt）且会话仍未被 launch 过的
            // 情况下回滚——否则强复活旧 UI 可能撞新邀请。
            if (I.state.choicePrompt === null
                    && sessionId
                    && !I.state._launchedMiniGameSessionIds[sessionId]) {
                I.state.choicePrompt = rollbackPrompt;
                requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
            }
        });
    }

    I.setMiniGameInvitePrompt = function setMiniGameInvitePrompt(payload) {
        requireHostFields(I, 'state');
        if (!payload) return;
        var sessionId = String(payload.sessionId || '');
        if (!sessionId) return;
        // 已经为该 session 开过游戏了 → 忽略 stale options（罕见：邀请 push 比
        // 用户键盘/按钮路径慢，但为了对偶仍 guard 一下）
        if (I.state._launchedMiniGameSessionIds[sessionId]) return;
        var rawOptions = Array.isArray(payload.options) ? payload.options : [];
        if (!rawOptions.length) return;
        // map → filter，再 recheck 长度——后端数据异常导致全部 filter 掉时不
        // 渲染空按钮 prompt（CodeRabbit Minor 指出原版只检 raw 长度漏了这条）。
        var cleanedOptions = rawOptions.map(function (o) {
            return {
                choice: String((o && o.choice) || ''),
                label: String((o && o.label) || '')
            };
        }).filter(function (o) { return o.choice && o.label; });
        if (!cleanedOptions.length) {
            console.warn('[MiniGameInvite] all options filtered out, skipping render', payload);
            return;
        }
        dismissStory();
        releaseClosingStory();
        I.state.choicePrompt = {
            source: 'mini_game_invite',
            sessionId: sessionId,
            gameType: String(payload.gameType || ''),
            options: cleanedOptions
        };
        // mini-game invite 占用 composer 底部 slot 视觉位 → galgame options
        // 让位（App.tsx 已把 galgame slot 在 choicePromptHasOptions 下不挂树）。
        // 这里同步 abort 任何 in-flight / pending wait 的 galgame fetch + 清掉
        // 残留 loading/options state：
        //   1) 不再浪费 summary tier 推理（proactive invite 文本基本是
        //      sudden-context，galgame option 生成大概率 timeout / unparseable
        //      → 全是 fallback，纯浪费）
        //   2) 防止 fetch 在 invite 解决前才返回，写回 state.galgameOptions
        //      让 invite dismiss 后老结果突然冒出来（A/B/C 选项是基于 invite
        //      文本生成的，与后续对话无关）
        requireBinding(I, 'invalidatePendingGalgameRequest')();
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
    }

    var choicePromptRevealTimer: number | null = null;

    // icebreaker choicePrompt 的「视觉揭示」延迟：state.choicePrompt 一旦设置就立刻生效
    // （handleComposerSubmit 据此把间隙内的自由文本判为 icebreaker free-text 而非普通
    // 聊天），但带 revealAt 时，按钮要等到该时刻才传给 React 组件（见 getRevealedChoicePrompt
    // + buildRenderProps）。延迟只藏按钮、不扣状态，这样既保留「选项晚于台词露出」的观感，
    // 又不会重新打开间隙内输入落到普通聊天的窗口。
    function scheduleChoicePromptReveal() {
        requireHostFields(I, 'state');
        if (choicePromptRevealTimer) {
            window.clearTimeout(choicePromptRevealTimer);
            choicePromptRevealTimer = null;
        }
        const prompt = I.state.choicePrompt;
        if (!prompt || !prompt.revealAt) return;
        var remaining = prompt.revealAt - Date.now();
        if (remaining <= 0) {
            prompt.revealAt = 0;
            return;
        }
        choicePromptRevealTimer = window.setTimeout(function () {
            choicePromptRevealTimer = null;
            // 仅当同一个 prompt 仍在台上才揭示——期间被新 prompt 覆盖或清空则什么都不做。
            if (I.state.choicePrompt === prompt) {
                prompt.revealAt = 0;
                requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
            }
        }, remaining);
    }

    // 渲染层取用的 choicePrompt：揭示时刻未到的 icebreaker prompt 先把按钮藏起来（返回
    // null，视觉等同于尚未下发），其他 source 或已到点的照常返回。
    I.getRevealedChoicePrompt = function getRevealedChoicePrompt() {
        requireHostFields(I, 'state');
        var prompt: IcebreakerPrompt | null = I.state.choicePrompt;
        if (!prompt || (prompt.seatStage === 'waiting' && !prompt.story?.ending)) return null;
        // 串门接管输入框期间不出选项按钮（小游戏邀请等：点了会让正在接待客人的她去开普通活动）
        if (typeof I.isVisitChatActive === 'function' && I.isVisitChatActive()) return null;
        if (prompt.revealAt && Date.now() < prompt.revealAt) return null;
        return prompt;
    }

    I.setNewUserIcebreakerPrompt = function setNewUserIcebreakerPrompt(payload: IcebreakerPrompt) {
        requireHostFields(I, 'state');
        if (!payload) return;
        var sessionId = String(payload.sessionId || '');
        if (!sessionId || retiredStories.has(sessionId)) return;
        var rawOptions = Array.isArray(payload.options) ? payload.options : [];
        var seatStage = payload.gameType === 'new_user_icebreaker' ? payload.seatStage : undefined;
        var waiting = seatStage === 'waiting' && Array.isArray(payload.options) && !rawOptions.length;
        if (!rawOptions.length && !waiting) return;
        if ((payload.story || sessionId.startsWith('icebreaker-yui15-'))
            && !acceptStory(payload, sessionId, waiting)) return;
        const story = payload.story;
        var cleanedOptions = rawOptions.map(function (o) {
            return {
                choice: String((o && o.choice) || ''),
                label: String((o && o.label) || ''),
                ...(story ? { storyNode: story.node } : {}),
                ...(story?.turn !== undefined ? { storyTurn: story.turn } : {}),
                sessionId: sessionId
            };
        }).filter(function (o) { return o.choice && o.label; });
        if (!cleanedOptions.length && !waiting) {
            console.warn('[NewUserIcebreaker] all options filtered out, skipping render', payload);
            return;
        }
        let retryRequestId: string | undefined;
        if (story) {
            if (!waiting && (cleanedOptions.length !== 2
                || !cleanedOptions.some(o => o.choice === 'A') || !cleanedOptions.some(o => o.choice === 'B'))) return;
            if (!waiting || story.ending) forgetIcebreakerDraft();
            watchStory();
        } else {
            dismissStory();
            // A standalone chat may have submitted before learning the pet
            // was switching. Only that same unanswered draft can be restored.
            const current: IcebreakerPrompt | null = I.state.choicePrompt;
            if (seatStage === 'question' && current?.sessionId === sessionId && !current.story
                && current.seatStage === 'waiting' && icebreakerRequestId && payload.retryRequestId === icebreakerRequestId
                && !I.state.rollbackDraft) {
                requireBinding(I, 'rollbackLastDraft')(icebreakerRequestId);
            }
            // Playback can reveal the same options again while this renderer
            // is still restoring. Do not carry a retry into a different question.
            if (seatStage === 'question') {
                if (!current) retryRequestId = payload.retryRequestId;
                else if (!current.story && current.sessionId === sessionId && current.seatStage === 'question'
                    && current.options.length === cleanedOptions.length && current.options.every((option, i) =>
                        option.choice === cleanedOptions[i].choice && option.label === cleanedOptions[i].label)) {
                    retryRequestId = payload.retryRequestId ?? current.retryRequestId;
                }
            }
            // A waiting echo from the pet acknowledges a normal submission.
            forgetIcebreakerDraft();
        }
        releaseClosingStory();
        var revealDelayMs = Number(payload.revealDelayMs) || 0;
        I.state.choicePrompt = {
            source: 'new_user_icebreaker',
            ...(story ? { story: {
                day: story.day, node: story.node, mode: story.mode, line: story.line,
                ...(story.turn !== undefined ? { turn: story.turn } : {}),
                ...(story.ending !== undefined ? { ending: story.ending } : {})
            } } : {}),
            sessionId: sessionId,
            gameType: String(payload.gameType || 'new_user_icebreaker'),
            ...(waiting || seatStage === 'question' ? { seatStage } : {}),
            ...(retryRequestId ? { retryRequestId } : {}),
            ...(payload.day1SeatHint === 'seat' || payload.day1SeatHint === 'reply' || payload.day1SeatHint === 'hide'
                ? { day1SeatHint: payload.day1SeatHint } : {}),
            options: cleanedOptions,
            revealAt: revealDelayMs > 0 ? Date.now() + revealDelayMs : 0
        };
        requireBinding(I, 'invalidatePendingGalgameRequest')();
        scheduleChoicePromptReveal();
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
    }

    I.setChoicePrompt = function setChoicePrompt(payload) {
        if (!payload || typeof payload !== 'object') return;
        var source = String(payload.source || '');
        if (source === 'new_user_icebreaker') {
            requireBinding(I, 'setNewUserIcebreakerPrompt')(payload);
            return;
        }
        if (source === 'mini_game_invite') {
            requireBinding(I, 'setMiniGameInvitePrompt')(payload);
        }
    }

    I.setIcebreakerChoicePrompt = function setIcebreakerChoicePrompt(payload) {
        requireBinding(I, 'setNewUserIcebreakerPrompt')(payload);
    }

    I.clearChoicePromptBySource = function clearChoicePromptBySource(source, reason) {
        requireHostFields(I, 'state');
        var normalizedSource = String(source || '');
        if (!normalizedSource) return false;
        if (normalizedSource !== 'new_user_icebreaker') return false;
        releaseClosingStory();
        var hasMatchingPrompt = !!(
            I.state.choicePrompt
            && I.state.choicePrompt.source === normalizedSource
        );
        var hasPendingHandoff = !!I.state.pendingIcebreakerGalgameHandoffMessageId;
        if (!hasMatchingPrompt && !hasPendingHandoff) return false;
        if (window.console && typeof window.console.debug === 'function') {
            window.console.debug('[NewUserIcebreaker] clearChoicePromptBySource:', normalizedSource, reason || '');
        }
        if (hasMatchingPrompt) {
            releaseStory();
            I.state.choicePrompt = null;
        }
        I.state.pendingIcebreakerGalgameHandoffMessageId = '';
        if (choicePromptRevealTimer) {
            window.clearTimeout(choicePromptRevealTimer);
            choicePromptRevealTimer = null;
        }
        requireBinding(I, 'invalidatePendingGalgameRequest')();
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        return true;
    }

    I.clearIcebreakerChoicePrompt = function clearIcebreakerChoicePrompt(sessionId, options) {
        requireHostFields(I, 'state');
        // The character switch may have cleared the live prompt while its
        // rollback snapshot still holds this seat. Remember the exact exit.
        if (sessionId?.startsWith('icebreaker-day1-candy-') && !options?.retryRequestId) retireStory(sessionId);
        if (closingStory && closingStory.sessionId === sessionId) {
            releaseClosingStory();
            return true;
        }
        const prompt: IcebreakerPrompt | null = I.state.choicePrompt;
        if (!prompt || prompt.source !== 'new_user_icebreaker') return false;
        if (sessionId && prompt.sessionId !== String(sessionId)) return false;
        if (options?.retryRequestId) {
            if (!prompt.story || sessionId !== prompt.sessionId || prompt.seatStage !== 'waiting'
                || icebreakerRequestId !== options.retryRequestId) return false;
            // An early second Enter may already have restored a newer draft.
            // React additionally checks live edits before applying a rollback.
            if (!I.state.rollbackDraft && visibleStorySurface()) requireBinding(I, 'rollbackLastDraft')(icebreakerRequestId);
        }
        releaseStory();
        I.state.choicePrompt = null;
        if (choicePromptRevealTimer) {
            window.clearTimeout(choicePromptRevealTimer);
            choicePromptRevealTimer = null;
        }
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        return true;
    }

    function dismissChoicePromptIfMatches(sessionId: string) {
        requireHostFields(I, 'state');
        if (!sessionId) return;
        if (I.state.choicePrompt
                && I.state.choicePrompt.source === 'mini_game_invite'
                && I.state.choicePrompt.sessionId === sessionId) {
            I.state.choicePrompt = null;
            requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });
        }
    }

    I.handleMiniGameInviteResolved = function handleMiniGameInviteResolved(payload: GameResolution) {
        if (!payload) return;
        var sessionId = String(payload.sessionId || '');
        // 任一 outcome（open_game / cooldown / suppress）都 dismiss 当前 prompt——
        // 跨窗口一致性。即便本 page 不是触发方，也保持 UI 同步。
        dismissChoicePromptIfMatches(sessionId);
        // launch path（keyword 触发与斜杠快捷指令会带 game_url，button path backend
        // 已不推 game_url）：多窗口 Electron 模式下 backend 通过 RAW_MESSAGE IPC 把
        // event 转给所有 page (pet + chat.html mirrors)，每个 page 都执行此函数。
        // 不分 ownership 直接 window.open 会让所有 page 各自开一个 game 窗口
        // （codex P2 指出，per-page _launchedMiniGameSessionIds 跨 page 不 dedupe）。
        // 约定：only **non-follower** owner page (pet / 单窗口) 处理 WS-trigger
        // launch；chat 窗口 follower 仅 dismiss UI。Button path 不走这条 WS launch
        // （HTTP 响应里 chat.html 自己 launch），所以不会双开。
        // 注意 Electron 的 pet 窗口 preload 同样注入 __NEKO_MULTI_WINDOW__ = true，
        // 只看这个标记会把 pet 也当成 follower，两边都不开窗；必须再按路径区分。
        if (payload.action === 'open_game' && payload.url) {
            if (window.__NEKO_MULTI_WINDOW__ === true
                    && /^\/chat(?:_full)?(?:\/|$)/.test(window.location.pathname || '')) {
                return;  // chat 窗口 follower：let pet leader 处理 launch
            }
            launchMiniGameInternal({
                sessionId: sessionId,
                gameType: String(payload.gameType || ''),
                url: payload.url,
                source: 'ws'
            });
        }
    }

    function launchMiniGameInternal(payload: GameLaunch) {
        requireHostFields(I, 'state');
        if (!payload || !payload.url) return;
        var sessionId = String(payload.sessionId || '');
        // 同一 session 只 open 一次：按钮 endpoint 直接 open 后，backend 还会 push
        // mini_game_invite_resolved（cross-window 一致性广播）；不 dedupe 会双开。
        if (sessionId && I.state._launchedMiniGameSessionIds[sessionId]) return;
        // window.open 在 Electron 模式下被主进程 setWindowOpenHandler 拦截开独立
        // BrowserWindow；普通浏览器是新 tab。'_blank' target 让浏览器治理一致。
        // dedupe flag 只在成功后设——popup blocker / throw 时让用户能再触发一次
        // (codex P2 + CodeRabbit Major 指出原版 set-before-open 会让失败的 session
        // 永远被 dedupe 锁死，prompt 已清掉用户彻底失去入口)。
        var opened = false;
        try {
            var w = window.open(payload.url, '_blank');
            if (!w) {
                console.warn('[MiniGameInvite] window.open returned null (popup blocked?)');
            } else {
                opened = true;
            }
        } catch (err) {
            console.warn('[MiniGameInvite] window.open failed:', err);
        }
        if (opened && sessionId) {
            I.state._launchedMiniGameSessionIds[sessionId] = true;
        }
    }

    var VIEW_PROP_SLICE_BY_KEY: Record<string, SliceName> = {
        chatSurfaceMode: 'surface',
        compactChatState: 'surface',
        compactMinimizeCancelSeq: 'surface',
        compactUnfoldFrom: 'surface',
        compactInputLocked: 'surface',
        catLocalTextOnly: 'surface',
        composerHidden: 'composer',
        goodbyeComposerHidden: 'composer',
        composerDisabled: 'composer',
        composerAttachments: 'composer',
        inputPlaceholder: 'composer',
        inputHint: 'composer',
        audioMessageTarget: 'composer',
        rollbackDraft: 'composer',
        _rollbackKey: 'composer',
        _avatarToolDeactivationKey: 'composer',
        translateEnabled: 'extensions',
        galgameModeEnabled: 'extensions',
        galgameOptions: 'extensions',
        galgameOptionsLoading: 'extensions',
        choicePrompt: 'extensions',
        theaterPresentation: 'extensions',
        visitBar: 'extensions',
        avatarToolMenuOpenRequest: 'extensions',
        compactToolDrawerOpenRequest: 'extensions',
        compactHistoryOpenRequest: 'extensions',
        title: 'chrome',
        iconSrc: 'chrome',
        userName: 'chrome',
        assistantName: 'chrome',
        sendButtonLabel: 'chrome',
        chatWindowAriaLabel: 'chrome',
        messageListAriaLabel: 'chrome',
        composerToolsAriaLabel: 'chrome',
        composerAttachmentsAriaLabel: 'chrome',
        importImageButtonLabel: 'chrome',
        screenshotButtonLabel: 'chrome',
        importImageButtonAriaLabel: 'chrome',
        screenshotButtonAriaLabel: 'chrome',
        removeAttachmentButtonAriaLabel: 'chrome',
        failedStatusLabel: 'chrome',
        jukeboxButtonLabel: 'chrome',
        jukeboxButtonAriaLabel: 'chrome',
        avatarGeneratorButtonLabel: 'chrome',
        avatarGeneratorButtonAriaLabel: 'chrome',
        exportConversationButtonLabel: 'chrome',
        exportConversationButtonAriaLabel: 'chrome',
        translateButtonLabel: 'chrome',
        translateButtonAriaLabel: 'chrome',
        galgameToggleButtonLabel: 'chrome',
        galgameToggleButtonAriaLabel: 'chrome',
        galgameLoadingLabel: 'chrome',
        onOpenPowerDetail: 'handlers'
    };

    function classifyViewPropsSlices(nextProps: ViewProps, surfaceModeChanged: boolean): SliceName[] {
        var keys = nextProps && typeof nextProps === 'object' ? Object.keys(nextProps) : [];
        if (keys.length === 0) {
            return surfaceModeChanged
                ? ['surface']
                : ['surface', 'composer', 'extensions', 'chrome', 'handlers'];
        }
        var slices: SliceName[] = [];
        var seen: Partial<Record<SliceName, boolean>> = Object.create(null);
        function add(name: SliceName) {
            if (!seen[name]) {
                seen[name] = true;
                slices.push(name);
            }
        }
        if (surfaceModeChanged) {
            add('surface');
        }
        for (var i = 0; i < keys.length; i += 1) {
            var sliceName = VIEW_PROP_SLICE_BY_KEY[keys[i]];
            if (!sliceName) {
                return ['surface', 'composer', 'extensions', 'chrome', 'handlers'];
            }
            add(sliceName);
        }
        return slices;
    }

    I.setViewProps = function setViewProps(nextViewProps) {
        requireHostFields(I, 'state');
        var nextProps = nextViewProps || {};
        // Older desktop preloads still send the fan prop through set-view-props.
        // Normalize each patch before merging so a previous drawer request cannot win.
        if (Object.prototype.hasOwnProperty.call(nextProps, 'compactToolFanOpenRequest')) {
            const { compactToolFanOpenRequest, ...normalized } = nextProps;
            nextProps = { compactToolDrawerOpenRequest: compactToolFanOpenRequest, ...normalized };
        }
        var surfaceModeChanged = false;
        var restorableModeToPersist = null;
        if (Object.prototype.hasOwnProperty.call(nextProps, 'chatSurfaceMode')) {
            var normalizedChatSurfaceMode;
            var coercedRequestedMode = requireBinding(I, 'coerceChatSurfaceModeForHost')(nextProps.chatSurfaceMode);
            if (
                coercedRequestedMode === 'minimized'
                && typeof I.setChatSurfaceMode === 'function'
            ) {
                // Route minimize transitions through setChatSurfaceMode so lease checks
                // (e.g. audio-message) and shell collapse run before minimized state commits.
                var modeBeforeMinimize = requireBinding(I, 'getCurrentChatSurfaceMode')();
                I.setChatSurfaceMode('minimized', { source: 'set-view-props' });
                normalizedChatSurfaceMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
                surfaceModeChanged = normalizedChatSurfaceMode !== modeBeforeMinimize;
            } else if (I.shellStateMachine && typeof I.shellStateMachine.applyViewPropsSurfaceMode === 'function') {
                var sameWindowHost = typeof I.isSameWindowChatHost === 'function' && I.isSameWindowChatHost();
                var pageBallMinimized = typeof I.usesPageMinimizedBall === 'function'
                    && I.usesPageMinimizedBall()
                    && typeof I.isShellMinimized === 'function'
                    && I.isShellMinimized();
                var viewModeResult = I.shellStateMachine.applyViewPropsSurfaceMode(nextProps.chatSurfaceMode, {
                    isSameWindowHost: sameWindowHost,
                    preserveMinimizedShell: sameWindowHost || pageBallMinimized
                });
                normalizedChatSurfaceMode = viewModeResult.mode;
                surfaceModeChanged = viewModeResult.surfaceModeChanged === true;
                if (viewModeResult.restorableModeChanged === true && viewModeResult.restorableMode) {
                    restorableModeToPersist = viewModeResult.restorableMode;
                }
                if (surfaceModeChanged
                    && !Object.prototype.hasOwnProperty.call(nextProps, 'compactChatState')) {
                    requireBinding(I, 'resetCompactChatState')();
                }
            } else {
                normalizedChatSurfaceMode = requireBinding(I, 'coerceChatSurfaceModeForHost')(nextProps.chatSurfaceMode);
                var previousChatSurfaceMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
                surfaceModeChanged = normalizedChatSurfaceMode !== previousChatSurfaceMode;
                if (surfaceModeChanged
                    && !Object.prototype.hasOwnProperty.call(nextProps, 'compactChatState')) {
                    requireBinding(I, 'resetCompactChatState')();
                }
                if (normalizedChatSurfaceMode !== 'minimized') {
                    I.lastRestorableChatSurfaceMode = normalizedChatSurfaceMode;
                } else if (previousChatSurfaceMode !== 'minimized') {
                    I.lastRestorableChatSurfaceMode = previousChatSurfaceMode;
                }
                I.state.chatSurfaceMode = normalizedChatSurfaceMode;
            }
            if (
                coercedRequestedMode !== 'minimized'
                && normalizedChatSurfaceMode !== 'minimized'
                && I.isMinimizeTransitioning
                && !(I.shellStateMachine && typeof I.shellStateMachine.isAuthoritativeSnapshotDriven === 'function' && I.shellStateMachine.isAuthoritativeSnapshotDriven())
                && typeof I.applyMinimizedShellState === 'function'
            ) {
                I.applyMinimizedShellState(false);
            }
            if (surfaceModeChanged) {
                // 同 setChatSurfaceMode：mode 经此公开入口变更时取消挂起的延时折叠，防 full→compact
                // hop 内陈旧折叠回调误折叠刚恢复的表面（Codex P2）。timer 已=0 时为 no-op。
                requireBinding(I, 'clearCompactMinimizePressTimer')();
                // setViewProps is a public entry point (exposed + the
                // `set-view-props` event), so it can land a real surface change —
                // e.g. an external `{chatSurfaceMode:'full'}`. Mirror
                // setChatSurfaceMode and persist the restorable preference, else
                // the switch is lost on reload (readChatSurfaceModePreference
                // returns the stale value). persistChatSurfaceModePreference
                // no-ops for minimized, which still restores via lastRestorable.
                // A theater presentation forces compact as a temporary override
                // (entering render included, before viewProps is merged), never
                // as the user's preference.
                if (!isTheaterPresentationActive(Object.assign({}, I.state.viewProps, nextProps))) {
                    requireBinding(I, 'persistChatSurfaceModePreference')(normalizedChatSurfaceMode);
                }
            } else if (
                restorableModeToPersist
                && !isTheaterPresentationActive(Object.assign({}, I.state.viewProps, nextProps))
            ) {
                requireBinding(I, 'persistChatSurfaceModePreference')(restorableModeToPersist);
            }
        }
        if (Object.prototype.hasOwnProperty.call(nextProps, 'compactChatState')) {
            I.state.compactChatState = requireBinding(I, 'normalizeCompactChatState')(nextProps.compactChatState);
        }
        var theaterWasActive = isTheaterPresentationActive(I.state.viewProps);
        I.state.viewProps = Object.assign({}, requireBinding(I, 'ensureViewProps')(), nextProps, {
            chatSurfaceMode: requireBinding(I, 'getCurrentChatSurfaceMode')(),
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')()
        });
        if (!theaterWasActive && isTheaterPresentationActive(I.state.viewProps)) {
            // 进入小剧场时丢弃普通聊天仍在进行的 Galgame 请求，避免迟到的 A/B/C 写进剧场选项槽。
            requireBinding(I, 'invalidatePendingGalgameRequest')();
        }
        requireBinding(I, 'renderWindow')({
            type: 'patchSlices',
            slices: classifyViewPropsSlices(nextProps, surfaceModeChanged)
        });
        // setViewProps can now land a real surface change (e.g. compact -> the
        // revived `full`) because normalizeChatSurfaceMode preserves all three
        // modes. renderWindow only updates the React tree; the host shell's
        // data-chat-surface-mode attribute — which the compact CSS rules key off —
        // is owned by syncChatSurfaceModeUI, so sync it here too or the shell keeps
        // the stale mode and compact chrome leaks onto the new surface. (Minimize
        // transitions still route through setChatSurfaceMode/setMinimized.)
        if (surfaceModeChanged) {
            requireBinding(I, 'syncChatSurfaceModeUI')();
        }
        return I.state.viewProps;
    }

    I.invalidatePendingGalgameRequest = function invalidatePendingGalgameRequest() {
        requireHostFields(I, 'state');
        // Conversation advanced / switched / cleared — drop any in-flight
        // options fetch (or pending wait callback that hasn't fired yet) so
        // its response can't render stale A/B/C into the new context.
        // The seq bump must be UNCONDITIONAL: callers like
        // waitForAssistantBubblesFlushed snapshot _galgameRequestSeq before
        // their fetch goes out, so even when the panel is idle (loading
        // false, options empty) we still need to advance the seq to invalidate
        // those pending callbacks. The fetch itself is also aborted.
        I.state._galgameRequestSeq += 1;
        abortPendingGalgameFetch();
        var hadVisibleState = I.state.galgameOptionsLoading
            || (I.state.galgameOptions && I.state.galgameOptions.length > 0);
        if (hadVisibleState) {
            I.state.galgameOptions = [];
            I.state.galgameOptionsLoading = false;
            ensureStoreSyncState().extensionsDirty = true;
        }
        return hadVisibleState;
    }

    function retainIncomingMessage(message: HostMessage | null): boolean {
        if (!message) return false;
        if (message.status === 'sending' || message.status === 'streaming'
                || message.blocks.length > 0 || message.actions?.length) return true;
        console.warn('[ReactChatWindow] Dropped empty message', { id: message.id, role: message.role });
        return false;
    }

    function replaceMessages(messages: IncomingMessage[] | undefined, restoredMessageCount?: number | null, keepClearedScreen?: boolean) {
        requireHostFields(I, 'state', '_sortKeySeq');
        cancelMessageReactions();
        var historyRestore = restoredMessageCount !== null;
        var restoredReplyKeys: string[] | undefined = historyRestore ? [] : undefined;
        // Compute fallback start past any explicit sortKey in incoming batch
        var maxIncomingSortKey = Array.isArray(messages)
            ? messages.reduce(function (max, message) {
                var key = message && typeof message.sortKey === 'number' && Number.isFinite(message.sortKey)
                    ? message.sortKey : null;
                return (key !== null && key > max) ? key : max;
            }, -1)
            : -1;
        var nextSortKey = Math.max(I._sortKeySeq, maxIncomingSortKey + 1);
        var normalized = Array.isArray(messages)
            ? messages.map(function (message, index) {
                var row = requireBinding(I, 'normalizeMessage')(message, nextSortKey++);
                if (!row || !retainIncomingMessage(row)) return null;
                if (restoredReplyKeys && index < (restoredMessageCount ?? 0) && row.role === 'assistant') {
                    restoredReplyKeys.push(row.turnId ? 'turn:' + row.turnId : 'message:' + row.id);
                }
                return row;
            }).filter((row): row is HostMessage => row !== null)
            : [];
        I.state.messages = requireBinding(I, 'sortMessages')(normalized);
        if (I.state.pendingIcebreakerGalgameHandoffMessageId
                && !I.state.messages.some(function (message) {
                    return String(message.id || '') === I.state.pendingIcebreakerGalgameHandoffMessageId;
                })) {
            I.state.pendingIcebreakerGalgameHandoffMessageId = '';
        }
        I._sortKeySeq = nextSortKey;
        if (I.state.messages.length > MAX_MESSAGES) {
            I.state.messages = I.state.messages.slice(-MAX_MESSAGES);
        }
        var galgameChanged = !!requireBinding(I, 'invalidatePendingGalgameRequest')();
        var streamingTurnIds = historyRestore ? I.state.messages.filter(function (message) {
            return message.role === 'assistant' && message.status === 'streaming' && message.turnId;
        }).map(function (message) { return message.turnId; }) : undefined;
        if (I.state.compactCaption) {
            var keepCompactCaption = !!(
                historyRestore
                && I.state.messages.length > 0
                && !I.state.compactCaption.isEnded
                && streamingTurnIds
                && streamingTurnIds.indexOf(I.state.compactCaption.turnId) >= 0
            );
            if (!keepCompactCaption) {
                requireBinding(I, 'setCompactCaption')(null);
            }
        }
        if (I.state.messages.length === 0 && typeof I.setTurnLifecycle === 'function') {
            I.setTurnLifecycle(null);
        }
        window.dispatchEvent(new CustomEvent('react-chat-window:messages-replaced', {
            detail: {
                conversationReset: I.state.messages.length === 0,
                keepClearedScreen: keepClearedScreen === true,
                historyRestore: historyRestore,
                restoredReplyKeys: restoredReplyKeys,
                streamingTurnIds: streamingTurnIds
            }
        }));
        requireBinding(I, 'renderWindow')({ type: 'replaceMessages', patchExtensions: galgameChanged });
        return I.state.messages;
    }

    I.setMessages = function setMessages(messages?: IncomingMessage[], options?: { keepClearedScreen?: boolean }) {
        return replaceMessages(messages, null, !!(options && options.keepClearedScreen));
    };

    function mergeChatHistoryReplyBlocks(savedBlocks: MessageBlock[], liveBlocks: MessageBlock[], pendingMusicCommand?: string): MessageBlock[] {
        savedBlocks = Array.isArray(savedBlocks) ? savedBlocks : [];
        const savedText = savedBlocks[0];
        var liveText = liveBlocks[0];
        if (liveText?.type !== 'text' || typeof liveText.text !== 'string') return liveBlocks.length ? liveBlocks : savedBlocks;
        const hasSavedText = savedText?.type === 'text' && typeof savedText.text === 'string';
        var prefix = liveText.text;
        if (pendingMusicCommand && prefix.endsWith(pendingMusicCommand)) {
            prefix = prefix.slice(0, -pendingMusicCommand.length).trimEnd();
        }
        var keepSavedText = hasSavedText && savedText.text.startsWith(prefix)
            && (prefix === liveText.text || savedText.text.length > prefix.length);
        var text = keepSavedText ? savedText : liveText;
        var extras = liveBlocks.length > 1 ? liveBlocks.slice(1) : savedBlocks.slice(hasSavedText ? 1 : 0);
        return [text].concat(extras);
    }

    I.restoreChatHistory = function restoreChatHistory(snapshot: HistorySnapshot) {
        requireHostFields(I, 'state');
        if (!Array.isArray(snapshot?.messages) || !Number.isFinite(snapshot.updatedAt)) return;
        var resetAt = typeof snapshot.resetAt === 'number' && Number.isFinite(snapshot.resetAt) ? snapshot.resetAt
            : (snapshot.messages.length ? 0 : snapshot.updatedAt);
        function clearedByReset(message: HostMessage) {
            return resetAt > 0 && message.createdAt !== undefined && message.createdAt <= resetAt;
        }
        var currentBubbles = new Map<string, LiveBubble>();
        var trackedBubbles = (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.getTurnBubbles === 'function')
            ? window.AssistantTurnPipeline.getTurnBubbles()
            : (window.currentTurnAssistantBubbles || []);
        trackedBubbles.forEach(function (bubble) {
            var id = bubble?.dataset?.reactChatMessageId;
            if (id) currentBubbles.set(id, bubble);
        });
        // Preserve the destination adapter's references to bubbles it is still streaming.
        var liveMessages = I.state.messages.filter(function (message) {
            return !clearedByReset(message) && currentBubbles.has(message.id);
        });
        var liveById = new Map(liveMessages.map(function (message) { return [message.id, message]; }));
        var snapshotIds = new Set(snapshot.messages.map(function (message) { return message.id; }));
        var unmatchedLive = liveMessages.filter(function (message) { return !snapshotIds.has(message.id); });
        var unmatchedSaved = snapshot.messages.filter(function (message) { return !liveById.has(message.id); });
        var mergeMessages = window.mergeMessagesEnabled ?? window.appState?.mergeMessagesEnabled;

        function hasMatchingReplyPrefix(saved: HostMessage, live: HostMessage) {
            if (saved.role !== 'assistant' || live.role !== 'assistant'
                    || saved.status !== 'streaming' || live.status !== 'streaming'
                    || !saved.turnId || saved.turnId !== live.turnId) return false;
            var savedText = saved.blocks?.length === 1 && 'text' in saved.blocks[0] && saved.blocks[0].text;
            var liveText = live.blocks.length === 1 && 'text' in live.blocks[0] && live.blocks[0].text;
            return typeof savedText === 'string' && savedText.length > 0
                && typeof liveText === 'string' && liveText.length > 0
                && (savedText === liveText || (mergeMessages
                    && (liveText.startsWith(savedText) || savedText.startsWith(liveText))));
        }

        var messages = snapshot.messages.map(function (saved) {
            var live: HostMessage | undefined = liveById.get(saved.id);
            if (!live) {
                var candidates = unmatchedLive.filter(function (message) { return hasMatchingReplyPrefix(saved, message); });
                if (candidates.length === 1 && unmatchedSaved.filter(function (message) {
                    return hasMatchingReplyPrefix(message, candidates[0]);
                }).length === 1) {
                    live = candidates[0];
                }
            }
            if (live) {
                var blocks = mergeChatHistoryReplyBlocks(saved.blocks, live.blocks);
                // The adapter may still be catching up with the restored text on its own socket.
                var currentBubble = currentBubbles.get(live.id);
                if (live.status === 'streaming' && currentBubble) currentBubble.restoredHistoryBlocks = blocks;
                return Object.assign({}, live, {
                    blocks: blocks,
                    sortKey: saved.sortKey
                });
            }
            if (saved.status === 'streaming') return Object.assign({}, saved, { status: 'sent' });
            return saved;
        });
        var savedIds = new Set(messages.map(function (message) { return message.id; }));
        var isHandoff = Number.isFinite(snapshot.handoffStartedAt);
        replaceMessages(messages.concat(I.state.messages.filter(function (message) {
            if (savedIds.has(message.id) || clearedByReset(message)) return false;
            var liveReply = message.role === 'assistant' && message.status === 'streaming' && liveById.has(message.id);
            return (message.createdAt !== undefined && (message.createdAt > snapshot.updatedAt
                || (isHandoff && snapshot.handoffStartedAt !== undefined && message.createdAt >= snapshot.handoffStartedAt)))
                || (liveReply && (isHandoff || snapshot.messages.length > 0));
        })), messages.length);
    };

    var WEB_ASK_HISTORY_KEY = 'neko:web_ask_history:v1';
    var WEB_ASK_HISTORY_MAX_CARDS = 20;
    var WEB_ASK_HISTORY_MAX_CHARS = 8;
    var restoredWebAskChars: Record<string, boolean> = Object.create(null);

    function webAskCharKey(explicitName?: string) {
        var name = typeof explicitName === 'string' && explicitName.trim()
            ? explicitName.trim()
            : ((window.lanlan_config && typeof window.lanlan_config.lanlan_name === 'string'
                ? window.lanlan_config.lanlan_name.trim() : '') || '__default__');
        return name;
    }

    function safeWebAskStorage() {
        try {
            return typeof window.sessionStorage !== 'undefined' ? window.sessionStorage : null;
        } catch (_) {
            return null;
        }
    }

    function readWebAskStore(): Record<string, HostMessage[]> {
        try {
            var storage = safeWebAskStorage();
            if (!storage) return {};
            var raw = storage.getItem(WEB_ASK_HISTORY_KEY);
            if (!raw) return {};
            var parsed = JSON.parse(raw);
            return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
        } catch (_) {
            return {};
        }
    }

    I.persistWebAskHistory = function persistWebAskHistory(explicitName?: string) {
        requireHostFields(I, 'state');
        if (window.nekoChatHistory) return;
        try {
            var storage = safeWebAskStorage();
            if (!storage) return;
            var terminal = I.state.messages.filter(function (message) {
                if (!message || !Array.isArray(message.blocks) || !message.blocks.length) return false;
                var b = message.blocks[0];
                return b && b.type === 'nekopower_ask' && (b.state === 'answered' || b.state === 'closed');
            }).slice(-WEB_ASK_HISTORY_MAX_CARDS);
            if (!terminal.length) return;
            var store = readWebAskStore();
            var charKey = webAskCharKey(explicitName);
            var existing = Array.isArray(store[charKey]) ? store[charKey] : [];
            var byId = new Map<string, HostMessage>();
            existing.concat(terminal).forEach(function (message) {
                if (!message || !message.id || !Array.isArray(message.blocks) || !message.blocks.length) return;
                byId.delete(message.id);
                byId.set(message.id, message);
            });
            store[charKey] = Array.from(byId.values()).slice(-WEB_ASK_HISTORY_MAX_CARDS);
            var keys = Object.keys(store);
            while (keys.length > WEB_ASK_HISTORY_MAX_CHARS) {
                var oldestKey = keys.shift();
                if (oldestKey !== undefined) delete store[oldestKey];
            }
            storage.setItem(WEB_ASK_HISTORY_KEY, JSON.stringify(store));
        } catch (_) {
            /* ignore quota or privacy storage failures */
        }
    };

    I.restoreWebAskHistory = function restoreWebAskHistory(explicitName?: string) {
        requireHostFields(I, 'state');
        if (window.nekoChatHistory) return false;
        if (!safeWebAskStorage()) return false;
        var charKey = webAskCharKey(explicitName);
        if (restoredWebAskChars[charKey]) return false;
        restoredWebAskChars[charKey] = true;
        var store = readWebAskStore();
        var saved = Array.isArray(store[charKey]) ? store[charKey].filter(function (message) {
            if (!message || !message.id || !Array.isArray(message.blocks) || !message.blocks.length) return false;
            var b = message.blocks[0];
            return b && b.type === 'nekopower_ask' && (b.state === 'answered' || b.state === 'closed');
        }).slice(-WEB_ASK_HISTORY_MAX_CARDS) : [];
        if (!saved.length) return false;
        var existingIds = new Set(I.state.messages.map(function (message) { return message && message.id; }));
        var missing = saved.filter(function (message) { return !existingIds.has(message.id); });
        if (!missing.length) return false;
        requireBinding(I, 'restoreChatHistory')({
            messages: missing.concat(I.state.messages),
            updatedAt: Date.now()
        });
        return true;
    };

    I.setComposerHidden = function setComposerHidden(hidden) {
        requireHostFields(I, 'state');
        var next = !!hidden;
        var wasEffectiveHidden = requireBinding(I, 'getEffectiveComposerHidden')();
        var previousAttachmentsVisible = requireBinding(I, 'getEffectiveComposerAttachmentsVisible')();
        I.state.composerHidden = next;
        if (next) dismissStory();
        var effectiveChanged = wasEffectiveHidden !== requireBinding(I, 'getEffectiveComposerHidden')();
        if (effectiveChanged) {
            requireBinding(I, 'syncComposerAttachmentsVisibility')(previousAttachmentsVisible);
            // composer 隐藏/显示切换会改变 effective galgame body class（参见
            // applyGalgameBodyClass），同步刷新一次；否则在 galgame ON 期间
            // 触发请她离开，body 仍带 galgame-mode-enabled，min-height:385px 撑住
            // 窗口底部一片空白，被用户感知为"输入框没隐藏"。
            requireBinding(I, 'applyGalgameBodyClass')();
            // 复用现有 change 事件通知 chat.html 的 syncWindowToGalgameMin 等监听器
            // 重新评估窗口最小高度；effective OFF 时它会跳过撑高（b.height >= minH 兜底）。
            requireBinding(I, 'dispatchHostEvent')('galgame-mode-change', { enabled: requireBinding(I, 'getEffectiveGalgameEnabled')() });
        }
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['composer'] });
    }

    I.setGoodbyeComposerHidden = function setGoodbyeComposerHidden(hidden, reason) {
        requireHostFields(I, 'state');
        var next = !!hidden;
        var wasEffectiveHidden = requireBinding(I, 'getEffectiveComposerHidden')();
        var previousAttachmentsVisible = requireBinding(I, 'getEffectiveComposerAttachmentsVisible')();
        try {
            window.__nekoGoodbyeChatComposerHidden = {
                hidden: next,
                reason: reason || (next ? 'goodbye' : 'return'),
                timestamp: Date.now()
            };
        } catch (_) {}
        if (I.state.goodbyeComposerHidden === next) {
            if (wasEffectiveHidden !== requireBinding(I, 'getEffectiveComposerHidden')()) {
                requireBinding(I, 'syncComposerAttachmentsVisibility')(previousAttachmentsVisible);
                requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['composer'] });
            }
            return;
        }
        I.state.goodbyeComposerHidden = next;
        if (next) dismissStory();
        var isEffectiveHidden = requireBinding(I, 'getEffectiveComposerHidden')();
        var restoredEffectiveComposer = wasEffectiveHidden && !isEffectiveHidden;
        requireBinding(I, 'syncComposerAttachmentsVisibility')(previousAttachmentsVisible);
        if (next) {
            if (typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive()) {
                requireBinding(I, 'setCompactChatState')('input');
            } else {
                requireBinding(I, 'resetCompactChatState')();
            }
            requireBinding(I, 'invalidatePendingGalgameRequest')();
        }
        if (wasEffectiveHidden !== isEffectiveHidden) {
            requireBinding(I, 'applyGalgameBodyClass')();
            requireBinding(I, 'dispatchHostEvent')('galgame-mode-change', { enabled: requireBinding(I, 'getEffectiveGalgameEnabled')() });
            if (restoredEffectiveComposer && requireBinding(I, 'getEffectiveGalgameEnabled')()) {
                var overlay = requireBinding(I, 'getOverlay')();
                if (overlay && !overlay.hidden) {
                    requireBinding(I, 'fetchGalgameOptionsForLatestTurn')();
                }
            }
        }
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['surface', 'composer', 'extensions'] });
    }

    I.syncGoodbyeComposerHidden = function syncGoodbyeComposerHidden(reason: string, options: { localOnly?: boolean }) {
        if (options && options.localOnly && !requireBinding(I, 'hasLocalGoodbyeModeSource')()) {
            return;
        }
        requireBinding(I, 'setGoodbyeComposerHidden')(requireBinding(I, 'getNekoGoodbyeModeActive')(), reason || 'sync');
    }

    I.requestGoodbyeComposerHiddenState = function requestGoodbyeComposerHiddenState(reason) {
        var resolvedReason = reason || 'react-chat-window';
        try {
            if (typeof window.requestGoodbyeChatComposerHiddenState === 'function') {
                if (window.requestGoodbyeChatComposerHiddenState(resolvedReason)) {
                    return true;
                }
            }
        } catch (_) {}
        try {
            window.dispatchEvent(new CustomEvent('neko:request-goodbye-chat-composer-hidden-state', {
                detail: {
                    reason: resolvedReason,
                    timestamp: Date.now()
                }
            }));
            return true;
        } catch (_) {
            return false;
        }
    }

    // The 15-day guide briefly takes the startup lock before its own local
    // composer opens. Keep only the owner of a visible, already open input.
    const guideHost = window as MessageWindow & {
        NekoYui15Schedule?: { readonly active: boolean };
        appState?: { isSwitchingCatgirl?: boolean };
    };
    let pendingPractice: { inputOwner?: string } | null = null;
    function visibleCompactOwner() {
        requireHostFields(I, 'state');
        if (guideHost.appState?.isSwitchingCatgirl || I.state.homeTutorialInputLocked
            || isTheaterPresentationActive(I.state.viewProps)
            || I.getCurrentChatSurfaceMode?.() !== 'compact' || I.getOverlay?.()?.hidden !== false) return '';
        return resolveCurrentLaunchCharacterName();
    }

    I.setHomeTutorialInteractionLocked = function setHomeTutorialInteractionLocked(locked, reason) {
        requireHostFields(I, 'state');
        var next = !!locked;
        if (I.state.homeTutorialInteractionLocked === next) {
            return;
        }
        if (next) {
            pendingPractice = reason === 'tutorial-pending' && guideHost.NekoYui15Schedule?.active ? {} : null;
        }
        if (next && requireBinding(I, 'getCurrentCompactChatState')() === 'input') {
            if (pendingPractice && I.homeTutorialCompactChatStateSnapshot === null) {
                const owner = visibleCompactOwner();
                if (owner) {
                    requireBinding(I, 'captureHomeTutorialCompactChatState')();
                    pendingPractice.inputOwner = owner;
                }
            }
            requireBinding(I, 'resetCompactChatState')();
        }
        if (!next && pendingPractice?.inputOwner && pendingPractice.inputOwner !== visibleCompactOwner()) {
            I.homeTutorialCompactChatStateSnapshot = null;
        }
        I.state.homeTutorialInteractionLocked = next;
        if (next) dismissStory();
        if (!next && !I.state.homeTutorialInputLocked) {
            requireBinding(I, 'restoreHomeTutorialCompactChatState')(true);
        }
        I.state.viewProps = Object.assign({}, requireBinding(I, 'ensureViewProps')(), {
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')(),
            composerDisabled: !!next
        });
        // The practice surface supplies local choices. Disabling the ordinary
        // mode here would discard the live options and abort its pending fetch.
        if (!pendingPractice || I.state.homeTutorialInputLocked) syncTutorialGalgameSuppression();
        if (!next) pendingPractice = null;
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['surface', 'composer', 'extensions'] });
    }

    I.setHomeTutorialInputLocked = function setHomeTutorialInputLocked(locked, reason) {
        requireHostFields(I, 'state');
        void reason;
        var next = locked === true;
        if (I.state.homeTutorialInputLocked === next) {
            return;
        }
        var previousAttachmentsVisible = requireBinding(I, 'getEffectiveComposerAttachmentsVisible')();
        if (next && requireBinding(I, 'getCurrentCompactChatState')() === 'input') {
            requireBinding(I, 'resetCompactChatState')();
        }
        I.state.homeTutorialInputLocked = next;
        if (next) dismissStory();
        if (!next && !I.state.homeTutorialInteractionLocked) {
            requireBinding(I, 'restoreHomeTutorialCompactChatState')(true);
        }
        I.state.viewProps = Object.assign({}, requireBinding(I, 'ensureViewProps')(), {
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')(),
            compactInputLocked: next,
            composerDisabled: !!I.state.homeTutorialInteractionLocked
        });
        requireBinding(I, 'syncComposerAttachmentsVisibility')(previousAttachmentsVisible);
        syncTutorialGalgameSuppression();
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['surface', 'composer', 'extensions'] });
    }

    I.setCompactHistoryOpen = function setCompactHistoryOpen(open, reason) {
        return requireBinding(I, 'setTutorialChatRequest')('compactHistoryOpenRequest', {
            open: open === true,
            reason: typeof reason === 'string' ? reason : ''
        });
    }

    I.deactivateAvatarTool = function deactivateAvatarTool() {
        requireHostFields(I, 'state');
        I.state._avatarToolDeactivationKey = 'atd-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6);
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['composer'] });
    }

    I.setComposerAttachments = function setComposerAttachments(attachments) {
        requireHostFields(I, 'state');
        var previousVisible = requireBinding(I, 'getEffectiveComposerAttachmentsVisible')();
        I.state.composerAttachments = Array.isArray(attachments)
            ? attachments.map(function (attachment, index) {
                if (!attachment || typeof attachment !== 'object' || !attachment.url) return null;
                return {
                    id: String(attachment.id || ('attachment-' + index)),
                    url: String(attachment.url),
                    alt: attachment.alt ? String(attachment.alt) : ''
                };
            }).filter(attachment => attachment !== null)
            : [];
        // The story route only accepts text. Keep any new attachment in the
        // ordinary composer instead of turning it into a blank story answer.
        if (I.state.composerAttachments.length) dismissStory();
        requireBinding(I, 'syncComposerAttachmentsVisibility')(previousVisible);
        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['composer'] });
        return I.state.composerAttachments;
    }

    var reactionGeneration = 0;
    var reactionCandidates = new Map<string, ReactionTarget>();
    var reactionAttempts = new Set<string>();
    // Any one emoji (owner decision D20): one grapheme matched whole as an emoji
    // sequence (keycap, flag, tag flag, or pictographs with emoji presentation or
    // the variation selector, skin tones and joiners). Plain text, letters, digits,
    // text-style symbols and emoji carrying other marks are refused.
    var REACTION_EMOJI_SEQUENCE = /^(?:[0-9#*]\u{FE0F}?\u{20E3}|\p{Regional_Indicator}\p{Regional_Indicator}|\u{1F3F4}[\u{E0020}-\u{E007E}]+\u{E007F}|(?:(?:\p{Emoji_Presentation}\u{FE0F}?|\p{Extended_Pictographic}\u{FE0F})\p{Emoji_Modifier}?|\p{Extended_Pictographic}\p{Emoji_Modifier})(?:\u{200D}\p{Extended_Pictographic}\u{FE0F}?\p{Emoji_Modifier}?)*)$/u;
    var IntlAny = typeof Intl !== 'undefined' ? Intl : null;
    var reactionGraphemes = (IntlAny && typeof IntlAny.Segmenter === 'function')
        ? new IntlAny.Segmenter(undefined, { granularity: 'grapheme' }) : null;
    function isSingleReactionEmoji(value: unknown) {
        if (typeof value !== 'string' || !value || value !== value.trim() || !REACTION_EMOJI_SEQUENCE.test(value)) return false;
        if (reactionGraphemes) return Array.from(reactionGraphemes.segment(value)).length === 1;
        return Array.from(value).length <= 8;
    }

    function getReactionCharacterName() {
        return (window.appState && window.appState.lanlan_name)
            || (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
    }
    function getReactionMessageText(message: HostMessage) {
        return (message.blocks || []).filter(function (block): block is Extract<MessageBlock, { type: 'text' }> {
            return block && block.type === 'text' && typeof block.text === 'string';
        }).map(function (block) { return block.text; }).join('\n').trim();
    }
    function cancelMessageReactions() {
        reactionGeneration++;
        reactionAttempts.clear();
        reactionCandidates.clear();
    }
    function pruneMessageReactions() {
        requireHostFields(I, 'state');
        var ids = new Set(I.state.messages.map(function (m) { return m.id; }));
        reactionAttempts.forEach(function (id) { if (!ids.has(id)) reactionAttempts.delete(id); });
        reactionCandidates.forEach(function (target, id) {
            if (!I.state.messages.some(function (m) { return m === target.message; })) reactionCandidates.delete(id);
        });
    }
    function scheduleMessageReaction(message: HostMessage | null) {
        // Capture identity when the optimistic message is created, before a
        // later send can replace the shared submission ID during async work.
        if (!message || message.role !== 'user' || ['sending', 'sent'].indexOf(message.status || '') < 0 || message.reaction || reactionAttempts.has(message.id)
                || isYuiGuideChatMessage(message) || isNewUserIcebreakerChatMessage(message)
                || (typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive())) return;
        var text = getReactionMessageText(message);
        var name = getReactionCharacterName();
        var previous = reactionCandidates.get(message.id);
        if (text && name) reactionCandidates.set(message.id, { message: message, text: text, name: name,
            generation: reactionGeneration, requestId: previous ? previous.requestId : (window._lastSubmittedRequestId || null) });
    }
    window.captureMessageReactionTarget = function (requestId: string) {
        // Transcripts without turn identity can arrive after reply start. Never
        // guess which user message belongs to such a reply from arrival order.
        if (!requestId) return null;
        var targets = Array.from(reactionCandidates.values());
        var target = targets.find(function (item) {
            return item.requestId === requestId && item.message.status === 'sent';
        });
        if (!target) return null;
        reactionCandidates.delete(target.message.id);
        reactionAttempts.add(target.message.id);
        return target;
    };
    window.applyMessageReactionFromEmotion = function (target: ReactionTarget | null, result: Partial<Emotion> | null) {
        requireHostFields(I, 'state');
        if (!target || target.generation !== reactionGeneration || getReactionCharacterName() !== target.name
                || !result || result.error || !result.reaction
                || result.reaction.author !== target.name || !isSingleReactionEmoji(result.reaction.emoji)
                || (typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive())) return;
        var current = I.state.messages.find(function (m) { return m.id === target.message.id; });
        if (current !== target.message || current.role !== 'user' || current.status !== 'sent'
                || current.reaction || getReactionMessageText(current) !== target.text) return;
        requireBinding(I, 'updateMessage')(current.id, { reaction: { emoji: result.reaction.emoji, author: target.name } });
        if (window.appChatExport && typeof window.appChatExport.refreshMessageReaction === 'function') {
            window.appChatExport.refreshMessageReaction(current.id);
        }
    };

    var MAX_MESSAGES = 50;
    window.reactChatWindowHost.maxMessages = MAX_MESSAGES;

    function getNextAppendSortKey() {
        requireHostFields(I, 'state', '_sortKeySeq');
        var maxExistingSortKey = Array.isArray(I.state.messages)
            ? I.state.messages.reduce(function (max, message) {
                var key = message && typeof message.sortKey === 'number' && Number.isFinite(message.sortKey)
                    ? message.sortKey : null;
                return (key !== null && key > max) ? key : max;
            }, -1)
            : -1;
        var nextSortKey = Math.max(I._sortKeySeq, maxExistingSortKey + 1, Date.now());
        I._sortKeySeq = nextSortKey + 1;
        return nextSortKey;
    }

    // Normalized history deliberately omits icebreaker metadata. Keep just
    // the owner of an accepted answer, local to the lifetime of that message.
    const seatAnswerOwners = new WeakMap<HostMessage, string>();
    I.appendMessage = function appendMessage(message) {
        requireHostFields(I, 'state');
        var normalized = requireBinding(I, 'normalizeMessage')(message, getNextAppendSortKey());
        if (!normalized || !retainIncomingMessage(normalized)) return null;
        // A rebuilt pet can retry a recording already displayed in a surviving
        // chat window. Acknowledge it without adding a second history entry.
        if (normalized.role === 'assistant' && message?.icebreaker?.source === 'new_user_icebreaker'
            && message.icebreaker.seatSessionId && message.id) {
            const id = normalized.id;
            const existing = I.state.messages.find(row => row.id === id && row.role === 'assistant');
            if (existing) return existing;
        }
        if (normalized.role === 'user' && normalized.status !== 'failed'
            && message?.icebreaker?.source === 'new_user_icebreaker' && message.icebreaker.seatSessionId) {
            seatAnswerOwners.set(normalized, message.icebreaker.seatSessionId);
        }

        var sortedMessages = requireBinding(I, 'sortMessages')(I.state.messages.concat([normalized]));
        var evictedIds = [];
        var hasEvictedIdCollision = false;
        if (sortedMessages.length > MAX_MESSAGES) {
            var evicted = sortedMessages.slice(0, sortedMessages.length - MAX_MESSAGES);
            I.state.messages = sortedMessages.slice(-MAX_MESSAGES);
            var keptIds: Record<string, boolean> = Object.create(null);
            for (var ki = 0; ki < I.state.messages.length; ki += 1) {
                if (I.state.messages[ki] && I.state.messages[ki].id !== undefined && I.state.messages[ki].id !== null) {
                    keptIds[String(I.state.messages[ki].id)] = true;
                }
            }
            for (var ei = 0; ei < evicted.length; ei += 1) {
                if (evicted[ei] && evicted[ei].id !== undefined && evicted[ei].id !== null) {
                    var evictedId = String(evicted[ei].id);
                    if (keptIds[evictedId]) {
                        hasEvictedIdCollision = true;
                    } else {
                        evictedIds.push(evictedId);
                    }
                }
            }
        } else {
            I.state.messages = sortedMessages;
        }
        var appendedAtEnd = I.state.messages.length > 0
            && I.state.messages[I.state.messages.length - 1] === normalized;
        var clearedIcebreakerHandoff = false;
        if ((normalized.role === 'assistant' || normalized.role === 'user')
                && !isYuiGuideChatMessage(normalized)
                && I.state.pendingIcebreakerGalgameHandoffMessageId
                && String(normalized.id || '') !== I.state.pendingIcebreakerGalgameHandoffMessageId) {
            I.state.pendingIcebreakerGalgameHandoffMessageId = '';
            clearedIcebreakerHandoff = true;
        }
        // A new user-role message means the conversation has advanced — even
        // when the message came in via voice / proactive / sendTextPayload
        // rather than the React composer. Invalidate any pending GalGame fetch
        // so its response can't render against the old turn context.
        var galgameChanged = false;
        if (normalized.role === 'user' || isNewUserIcebreakerChatMessage(normalized)
                || clearedIcebreakerHandoff) {
            galgameChanged = !!requireBinding(I, 'invalidatePendingGalgameRequest')();
        }
        requireBinding(I, 'renderWindow')({
            type: 'appendMessage',
            message: normalized,
            appendedAtEnd: appendedAtEnd,
            evictedIds: evictedIds,
            hasEvictedIdCollision: hasEvictedIdCollision,
            patchExtensions: galgameChanged
        });
        pruneMessageReactions();
        scheduleMessageReaction(normalized);
        return normalized;
    }

    I.updateMessage = function updateMessage(messageId, patch, options) {
        requireHostFields(I, 'state');
        var updatedMessage = null as HostMessage | null;
        var targetId = String(messageId);
        var beforeIndex = -1;
        var matchCount = 0;
        for (var i = 0; i < I.state.messages.length; i += 1) {
            if (I.state.messages[i] && String(I.state.messages[i].id) === targetId) {
                beforeIndex = i;
                matchCount += 1;
            }
        }
        var bubble = (window.AssistantTurnPipeline && typeof window.AssistantTurnPipeline.getActiveBubble === 'function')
            ? window.AssistantTurnPipeline.getActiveBubble()
            : window.currentAssistantMessage;
        if (patch?.status === 'streaming' && Array.isArray(patch.blocks)
                && bubble?.dataset?.reactChatMessageId === targetId && bubble.restoredHistoryBlocks) {
            // Text-only stream chunks leave attachments intact. An explicit block array replaces them.
            var blocks = options?.streamText
                ? mergeChatHistoryReplyBlocks(bubble.restoredHistoryBlocks, patch.blocks, options.pendingMusicCommand) : patch.blocks;
            bubble.restoredHistoryBlocks = blocks;
            patch = Object.assign({}, patch, { blocks: blocks });
        }

        var removedOnReject: HostMessage[] = [];
        I.state.messages = I.state.messages.map(function (message, index) {
            if (String(message.id) !== targetId) return message;
            var nextMessage = requireBinding(I, 'normalizeMessage')(Object.assign({}, message, patch || {}), index);
            updatedMessage = nextMessage;
            if (nextMessage) {
                removedOnReject.push(nextMessage);
                return nextMessage;
            }
            removedOnReject.push(message);
            return message;
        });

        if (updatedMessage && !retainIncomingMessage(updatedMessage)) {
            if (String(updatedMessage.id) === targetId) {
                requireBinding(I, 'removeMessage')(messageId);
            } else {
                I.state.messages = I.state.messages.filter(function (message) {
                    return removedOnReject.indexOf(message) < 0 && (!message || String(message.id) !== targetId);
                });
                pruneMessageReactions();
                requireBinding(I, 'renderWindow')({ type: 'replaceMessages' });
            }
            return null;
        }

        I.state.messages = requireBinding(I, 'sortMessages')(I.state.messages);
        var afterIndex = updatedMessage ? I.state.messages.indexOf(updatedMessage) : -1;
        var idUnchanged = !!(updatedMessage && String(updatedMessage.id) === targetId);
        var orderUnchanged = !!(idUnchanged && matchCount === 1 && beforeIndex >= 0 && beforeIndex === afterIndex);
        requireBinding(I, 'renderWindow')(updatedMessage ? {
            type: 'patchMessage',
            messageId: targetId,
            message: updatedMessage,
            orderUnchanged: orderUnchanged
        } : { type: 'noop' });
        scheduleMessageReaction(updatedMessage);
        return updatedMessage;
    }

    I.removeMessage = function removeMessage(messageId?: string) {
        requireHostFields(I, 'state');
        var targetId = String(messageId);
        var beforeLength = I.state.messages.length;
        I.state.messages = I.state.messages.filter(function (message) {
            return String(message.id) !== targetId;
        });
        pruneMessageReactions();
        var changed = I.state.messages.length !== beforeLength;
        if (changed) {
            requireBinding(I, 'renderWindow')({
                type: 'removeMessages',
                ids: [targetId],
                hasRemainingIdCollision: false
            });
        }
        return changed;
    }

    function isYuiGuideChatMessage(message: HostMessage) {
        if (!message) return false;
        if (typeof message.id === 'string' && message.id.indexOf('yui-guide-') === 0) return true;
        var source = typeof message.source === 'string' ? message.source : '';
        return source === 'yui_guide' || source === 'yui-guide-director';
    }

    I.clearGuideMessages = function clearGuideMessages() {
        requireHostFields(I, 'state');
        var beforeLength = I.state.messages.length;
        var removedIds: string[] = [];
        I.state.messages.forEach(function (message) {
            if (isYuiGuideChatMessage(message) && message && message.id !== undefined && message.id !== null) {
                removedIds.push(String(message.id));
            }
        });
        I.state.messages = I.state.messages.filter(function (message) {
            return !isYuiGuideChatMessage(message);
        });
        var changed = I.state.messages.length !== beforeLength;
        if (changed) {
            var remainingIds: Record<string, boolean> = Object.create(null);
            for (var ri = 0; ri < I.state.messages.length; ri += 1) {
                if (I.state.messages[ri] && I.state.messages[ri].id !== undefined && I.state.messages[ri].id !== null) {
                    remainingIds[String(I.state.messages[ri].id)] = true;
                }
            }
            var hasRemainingIdCollision = removedIds.some(function (id) { return !!remainingIds[id]; });
            requireBinding(I, 'renderWindow')({
                type: 'removeMessages',
                ids: removedIds,
                hasRemainingIdCollision: hasRemainingIdCollision
            });
        }
        return changed;
    }

    I.clearMessages = function clearMessages() {
        requireHostFields(I, 'state');
        cancelMessageReactions();
        I.state.messages = [];
        requireBinding(I, 'setCompactCaption')(null);
        if (typeof I.setTurnLifecycle === 'function') {
            I.setTurnLifecycle(null);
        }
        window.dispatchEvent(new CustomEvent('react-chat-window:messages-cleared'));
        I.state.pendingIcebreakerGalgameHandoffMessageId = '';
        I._sortKeySeq = 0;
        requireBinding(I, 'invalidatePendingGalgameRequest')();
        // 角色切换 / cloud reload 等触发 clearMessages 的路径也必须清掉 mini-game
        // invite prompt——否则旧角色的按钮残留在新 context 里，用户点了 endpoint
        // 会按新 lanlan_name 查旧 session_id 直接 expired。dedupe set 也清，防止
        // 上一会话的 launched 标记错误地阻断新会话同 session_id 的 launch（虽然
        // session_id 是 uuid 实际撞概率几乎 0，对偶清理更干净）。codex P2 指出。
        forgetIcebreakerDraft();
        I.state.choicePrompt = null;
        releaseClosingStory();
        I.state._launchedMiniGameSessionIds = Object.create(null);
        // 角色切换或清空聊天后允许再次按角色从 sessionStorage 恢复 Web 端已终态的使魔询问卡片。
        Object.keys(restoredWebAskChars).forEach(function (key) {
            delete restoredWebAskChars[key];
        });
        requireBinding(I, 'renderWindow')({ type: 'replaceMessages', patchExtensions: true });
    }

    function cloneChoicePrompt(prompt: ChoicePrompt | null) {
        if (!prompt || typeof prompt !== 'object') return null;
        return Object.assign({}, prompt, {
            ...(prompt.story ? { story: { ...prompt.story } } : {}),
            options: Array.isArray(prompt.options)
                ? prompt.options.map(function (opt) {
                    return opt && typeof opt === 'object' ? Object.assign({}, opt) : opt;
                })
                : []
        });
    }

    function findLatestDialogueMessage(messages: HostMessage[]) {
        var list = Array.isArray(messages) ? messages : [];
        for (var i = list.length - 1; i >= 0; i -= 1) {
            var m = list[i];
            if (!m) continue;
            if (isYuiGuideChatMessage(m)) continue;
            if (m.role !== 'assistant' && m.role !== 'user') continue;
            return m;
        }
        return null;
    }

    function isLiveAssistantTurnInProgress() {
        requireHostFields(I, 'state');
        var tl = I.state.turnLifecycle;
        if (tl && typeof tl === 'object' && tl.acceptStreaming === true && tl.turnEnded !== true) {
            return true;
        }
        var pipeline = window.AssistantTurnPipeline;
        if (pipeline && typeof pipeline.getSnapshot === 'function') {
            try {
                var snap = pipeline.getSnapshot();
                if (snap && snap.turnId && !snap.endSealed) {
                    return true;
                }
            } catch (_) {}
        }
        var latestMsg = findLatestDialogueMessage(I.state.messages);
        if (latestMsg && latestMsg.role === 'assistant' && latestMsg.status === 'streaming') {
            return true;
        }
        return false;
    }
    I.isLiveAssistantTurnInProgress = isLiveAssistantTurnInProgress;

    function isLiveAssistantTurnComplete() {
        requireHostFields(I, 'state');
        if (isLiveAssistantTurnInProgress()) return false;
        var latestMsg = findLatestDialogueMessage(I.state.messages);
        return Boolean(latestMsg && latestMsg.role === 'assistant');
    }
    I.isLiveAssistantTurnComplete = isLiveAssistantTurnComplete;

    // Keep unaccepted text local to this renderer and out of serialized
    // snapshots. A successful switch drops the snapshot without a restore.
    const seatSwitchDrafts = new WeakMap<SwitchSnapshot, { sessionId: string; requestId: string; text: string }>();

    I.captureSwitchSnapshot = function captureSwitchSnapshot() {
        requireHostFields(I, 'state');
        var pipelineForSnap = window.AssistantTurnPipeline;
        var pipeSnapAtCapture = null;
        if (pipelineForSnap && typeof pipelineForSnap.getSnapshot === 'function') {
            try {
                pipeSnapAtCapture = pipelineForSnap.getSnapshot();
            } catch (_) {}
        }
        var pipelineTurnUnsealedAtCapture = Boolean(
            pipeSnapAtCapture && pipeSnapAtCapture.turnId && !pipeSnapAtCapture.endSealed
        );
        var lifecycleTurnActiveAtCapture = Boolean(
            I.state.turnLifecycle
            && typeof I.state.turnLifecycle === 'object'
            && I.state.turnLifecycle.acceptStreaming === true
            && I.state.turnLifecycle.turnEnded !== true
        );
        var latestDialogueMsg = findLatestDialogueMessage(I.state.messages);
        var latestAssistantStillStreaming = Boolean(
            latestDialogueMsg
            && latestDialogueMsg.role === 'assistant'
            && latestDialogueMsg.status === 'streaming'
        );
        var hadIncompleteAssistantTurn = Boolean(
            latestAssistantStillStreaming
            || pipelineTurnUnsealedAtCapture
            || lifecycleTurnActiveAtCapture
        );
        const snapshot: SwitchSnapshot = {
            messages: I.state.messages.map<HostMessage>(requireBinding(I, 'cloneMessage')),
            choicePrompt: cloneChoicePrompt(I.state.choicePrompt),
            launchedMiniGameSessionIds: Object.keys(I.state._launchedMiniGameSessionIds || {}),
            pendingIcebreakerGalgameHandoffMessageId: String(I.state.pendingIcebreakerGalgameHandoffMessageId || ''),
            turnLifecycle: (I.state.turnLifecycle && typeof I.state.turnLifecycle === 'object')
                ? Object.assign({}, I.state.turnLifecycle)
                : null,
            galgameOptionsLoading: !!I.state.galgameOptionsLoading,
            hadGalgameOptions: Array.isArray(I.state.galgameOptions) && I.state.galgameOptions.length > 0,
            hadAssistantTurnInMessages: I.state.messages.some(function (msg) {
                return Boolean(msg && msg.role === 'assistant');
            }),
            hadCompletedAssistantTurnInMessages: Boolean(
                latestDialogueMsg
                && latestDialogueMsg.role === 'assistant'
                && !hadIncompleteAssistantTurn
            ),
            hadIncompleteAssistantTurn: hadIncompleteAssistantTurn
        };
        const prompt: IcebreakerPrompt | null = snapshot.choicePrompt;
        if (prompt?.source === 'new_user_icebreaker' && !prompt.story && prompt.seatStage === 'waiting'
            && icebreakerRequestId) {
            const text = I.state.pendingRollbackDrafts[icebreakerRequestId];
            if (text) seatSwitchDrafts.set(snapshot, { sessionId: prompt.sessionId, requestId: icebreakerRequestId, text });
        }
        return snapshot;
    }

    I.restoreSwitchSnapshot = function restoreSwitchSnapshot(snapshot: SwitchSnapshot, options?: SwitchOptions) {
        requireHostFields(I, 'state');
        if (!snapshot || typeof snapshot !== 'object') return;
        var opts = options && typeof options === 'object' ? options : {};
        var liveTurnLifecycle = (I.state.turnLifecycle && typeof I.state.turnLifecycle === 'object')
            ? Object.assign({}, I.state.turnLifecycle)
            : null;
        var liveMessages = Array.isArray(I.state.messages) ? I.state.messages : [];
        var snapshotMessages = Array.isArray(snapshot.messages)
            ? snapshot.messages.map<HostMessage>(requireBinding(I, 'cloneMessage')).filter(Boolean)
            : [];
        var seenIds: Record<string, boolean> = Object.create(null);
        var maxSnapshotSortKey = -1;
        snapshotMessages.forEach(function (msg, idx) {
            if (msg.id !== undefined && msg.id !== null && msg.id !== '') {
                seenIds[String(msg.id)] = true;
            }
            if (typeof msg.sortKey !== 'number' || !Number.isFinite(msg.sortKey)) {
                msg.sortKey = idx;
            }
            if (msg.sortKey > maxSnapshotSortKey) {
                maxSnapshotSortKey = msg.sortKey;
            }
        });
        var nextPostClearSortKey = maxSnapshotSortKey + 1;
        const seatDraft = seatSwitchDrafts.get(snapshot);
        seatSwitchDrafts.delete(snapshot);
        let seatAnswerAccepted = false;
        var postClearMessages: HostMessage[] = [];
        liveMessages.forEach(function (msg) {
            if (!msg) return;
            var msgId = (msg.id !== undefined && msg.id !== null && msg.id !== '') ? String(msg.id) : '';
            if (msgId && seenIds[msgId]) return;
            if (msgId) seenIds[msgId] = true;
            var cloned = requireBinding(I, 'cloneMessage')(msg);
            if (!cloned) return;
            if (seatDraft && seatAnswerOwners.get(msg) === seatDraft.sessionId) seatAnswerAccepted = true;
            cloned.sortKey = nextPostClearSortKey++;
            postClearMessages.push(cloned);
        });
        var hasLivePostClearMessages = postClearMessages.some(function (msg) {
            return Boolean(msg && !(msg.role === 'user' && msg.status === 'failed'));
        });
        var settleStreamingSnapshotMessages = opts.restoreTurnLifecycle === false
            || Boolean(liveTurnLifecycle)
            || hasLivePostClearMessages;
        if (settleStreamingSnapshotMessages) {
            // When the active turn pipeline is not being restored (e.g. old WS closed
            // or dropped a terminal turn_end while retired, or a newer turn took over),
            // settle orphaned snapshot streaming bubbles to 'sent' so live-turn guards
            // and Markdown rendering never stay stuck in streaming state.
            snapshotMessages.forEach(function (msg) {
                if (msg && msg.role === 'assistant' && msg.status === 'streaming') {
                    msg.status = 'sent';
                }
            });
        }
        requireBinding(I, 'setMessages')(snapshotMessages.concat(postClearMessages));
        if (typeof I.setTurnLifecycle === 'function') {
            if (liveTurnLifecycle) {
                I.setTurnLifecycle(liveTurnLifecycle);
            } else if (opts.restoreTurnLifecycle !== false
                    && !hasLivePostClearMessages
                    && snapshot.turnLifecycle
                    && typeof snapshot.turnLifecycle === 'object') {
                I.setTurnLifecycle(Object.assign({}, snapshot.turnLifecycle));
            }
        }

        const hadLivePrompt = !!I.state.choicePrompt;
        // Story prompts belong to a live renderer. A character-switch rollback
        // may restore history, but cannot resurrect an already dismissed route.
        if (!I.state.choicePrompt && snapshot.choicePrompt && !retiredStories.has(snapshot.choicePrompt.sessionId)
            && (!snapshot.choicePrompt.story || (storyWatch && visibleStorySurface()))) {
            I.state.choicePrompt = cloneChoicePrompt(snapshot.choicePrompt);
            // Restoring a draft can bring back the options, not the first-use hint.
            if (I.state.choicePrompt) delete I.state.choicePrompt.day1SeatHint;
            scheduleChoicePromptReveal();
        }

        const prompt: IcebreakerPrompt | null = I.state.choicePrompt;
        if (seatDraft && prompt?.sessionId === seatDraft.sessionId && prompt.source === 'new_user_icebreaker'
            && !prompt.story && !retiredStories.has(prompt.sessionId) && !seatAnswerAccepted
            && !icebreakerRequestId && !I.state.rollbackDraft && !I.state.pendingRollbackDrafts[seatDraft.requestId]) {
            // A waiting echo from the pet means acceptance. Only a restored
            // wait or a matching retry may recover the original submission.
            const retry = prompt.seatStage === 'question' && prompt.retryRequestId === seatDraft.requestId;
            if (retry || (!hadLivePrompt && prompt.seatStage === 'waiting')) {
                I.state.pendingRollbackDrafts[seatDraft.requestId] = seatDraft.text;
                if (retry) requireBinding(I, 'rollbackLastDraft')(seatDraft.requestId);
                else icebreakerRequestId = seatDraft.requestId;
            }
        }

        if (Array.isArray(snapshot.launchedMiniGameSessionIds) && snapshot.launchedMiniGameSessionIds.length > 0) {
            if (!I.state._launchedMiniGameSessionIds || typeof I.state._launchedMiniGameSessionIds !== 'object') {
                I.state._launchedMiniGameSessionIds = Object.create(null);
            }
            snapshot.launchedMiniGameSessionIds.forEach(function (sessionId) {
                var normalizedId = String(sessionId || '');
                if (normalizedId) {
                    I.state._launchedMiniGameSessionIds[normalizedId] = true;
                }
            });
        }

        var restoredHandoffId = String(snapshot.pendingIcebreakerGalgameHandoffMessageId || '');
        if (!I.state.pendingIcebreakerGalgameHandoffMessageId
                && restoredHandoffId
                && I.state.messages.some(function (msg) { return String(msg.id || '') === restoredHandoffId; })) {
            I.state.pendingIcebreakerGalgameHandoffMessageId = restoredHandoffId;
        }

        requireBinding(I, 'renderWindow')({ type: 'patchSlices', slices: ['extensions'] });

        // Failed character-switch rollback (issue #4958 #3): clearMessages() and
        // pipeline reset invalidated any in-flight or rendered GalGame options for
        // the original conversation. When rolling back onto a completed assistant
        // turn in the original session without newer post-clear messages, reschedule
        // a fresh options fetch so the panel does not stay permanently blank. Never
        // submit /api/galgame/options for an unsealed/streaming assistant bubble.
        var restoredAssistantTurnComplete = snapshot.hadIncompleteAssistantTurn !== true
            && isLiveAssistantTurnComplete();
        var shouldRescheduleGalgame = opts.rescheduleGalgame !== false
            && postClearMessages.length === 0
            && restoredAssistantTurnComplete
            && !!I.state.galgameModeEnabled
            && !I.state.galgameOptionsLoading
            && (!Array.isArray(I.state.galgameOptions) || I.state.galgameOptions.length === 0)
            && !(window.nekoTerminalControl && window.nekoTerminalControl.isReadonly())
            && Boolean(
                snapshot.galgameOptionsLoading
                || snapshot.hadGalgameOptions
                || restoredHandoffId
                || (opts.rescheduleGalgame === true
                    && (snapshot.hadCompletedAssistantTurnInMessages === true
                        || (snapshot.hadCompletedAssistantTurnInMessages === undefined
                            && snapshot.hadAssistantTurnInMessages)))
            );
        if (shouldRescheduleGalgame) {
            var overlay = requireBinding(I, 'getOverlay')();
            if (overlay && !overlay.hidden) {
                if (typeof I.refetchGalgameOptionsAfterOpen === 'function') {
                    I.refetchGalgameOptionsAfterOpen();
                } else {
                    var seqAtRollback = I.state._galgameRequestSeq;
                    requireBinding(I, 'waitForAssistantBubblesFlushed')(2000).then(function (drainResult) {
                        if (drainResult && drainResult.cancelled === true) {
                            requireBinding(I, 'handleCancelledGalgameBubbleWait')(seqAtRollback);
                            return;
                        }
                        if (!I.state.galgameModeEnabled) return;
                        if (I.state._galgameRequestSeq !== seqAtRollback) return;
                        if (window.nekoTerminalControl && typeof window.nekoTerminalControl.isReadonly === 'function'
                                && window.nekoTerminalControl.isReadonly()) {
                            return;
                        }
                        if (!isLiveAssistantTurnComplete()) return;
                        var overlayNow = requireBinding(I, 'getOverlay')();
                        if (!overlayNow || overlayNow.hidden) return;
                        if (typeof I.fetchPendingIcebreakerGalgameHandoffOrLatest === 'function') {
                            I.fetchPendingIcebreakerGalgameHandoffOrLatest();
                        }
                    });
                }
            }
        }
    }

    I.getStateSnapshot = function getStateSnapshot() {
        requireHostFields(I, 'state', 'mounted');
        var currentSurfaceMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
        return {
            mounted: I.mounted,
            minimized: typeof I.isSurfaceMinimized === 'function'
                ? I.isSurfaceMinimized()
                : currentSurfaceMode === 'minimized',
            chatSurfaceMode: currentSurfaceMode,
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')(),
            viewProps: Object.assign({}, requireBinding(I, 'ensureViewProps')()),
            messages: I.state.messages.map<HostMessage>(requireBinding(I, 'cloneMessage')),
            composerAttachments: I.state.composerAttachments.slice(),
            composerHidden: requireBinding(I, 'getEffectiveComposerHidden')(),
            composerHiddenRequested: I.state.composerHidden,
            goodbyeComposerHidden: I.state.goodbyeComposerHidden,
            // External input locks (home tutorial) the theater must compose with
            // instead of overwriting composerDisabled.
            composerExternallyLocked: !!(I.state.homeTutorialInteractionLocked || I.state.homeTutorialInputLocked)
        };
    }

}
