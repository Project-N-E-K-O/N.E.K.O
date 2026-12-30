import type { ChatSurfaceMode } from '@neko/shared-contracts';
/**
 * frontend/app-shell/src/chat-host/minimize-and-idle-dock.ts
 * Host-side controller for the exported React chat window.
 *
 * Contract copied from the original entrypoint:
 * - Dynamically loads the React bundle if needed
 * - Owns window open/close/minimize/drag state
 * - Owns chat view props + messages state
 * - Exposes a stable bridge for host code / IPC adapters
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { getChatHostContext, requireBinding, requireHostFields } from './context';

declare const _isAnyNekoIdleCat1PlaygroundDropActive: (() => boolean) | undefined;

function getDefaultWindow(): any {
    if (typeof window !== 'undefined') return window;
    return globalThis as any;
}

function getDefaultDocument(targetWindow: any): any {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
}

export function initMinimizeAndIdleDock(targetWindow?: any, targetDocument?: any): void {
    const window: any = targetWindow || getDefaultWindow();
    const document: any = targetDocument || getDefaultDocument(window);
    window.reactChatWindowHost = window.reactChatWindowHost || {};
    const I = getChatHostContext(window);
    // 网页/手机：毛线球直径 51；同窗的桌面聊天页和条里那颗一样大（58，不再按屏幕缩放）。
    I.MINIMIZED_SIZE = (typeof I.isSameWindowChatHost === 'function' && I.isSameWindowChatHost()) ? 58 : 51;
    var ELECTRON_CHAT_MINIMIZED_FALLBACK_WINDOW_SIZE = 83; // chat.html BALL fallback: 51px visible ball + transparent carrier
    I.MINIMIZED_DOWN_OFFSET = 24;     // 放大后整体下移，更贴近猫 GIF
    I.isMinimizeTransitioning = false;
    var activeAnimationCleanup: any = null; // 当前进行中动画的清理函数
    // 同窗的桌面聊天页（bootstrap-state-and-geometry.js）；没有这两个判断的老宿主按原来的桌面判断走。
    function isSameWindowHost() {
        return typeof I.isSameWindowChatHost === 'function' && I.isSameWindowChatHost();
    }
    function usesPageBall() {
        if (typeof I.usesPageMinimizedBall === 'function') return I.usesPageMinimizedBall();
        return !(typeof I.isElectronChatWindow === 'function' && I.isElectronChatWindow());
    }
    I.pendingChatSurfaceMode = null;
    var pendingMinimizedSurfaceCommit: any = null;
    var shellMinimizedApplied = false;

    function isSurfaceMinimized() {
        if (I.shellStateMachine && typeof I.shellStateMachine.isMinimized === 'function') {
            return I.shellStateMachine.isMinimized();
        }
        if (typeof I.isSurfaceMinimized === 'function') {
            return I.isSurfaceMinimized();
        }
        if (typeof I.getCurrentChatSurfaceMode === 'function' && I.getCurrentChatSurfaceMode() === 'minimized') {
            return true;
        }
        return !!I.minimized;
    }

    function commitSurfaceMode(mode: any, options: any) {
        if (I.shellStateMachine && typeof I.shellStateMachine.commitLocalSurfaceMode === 'function') {
            return I.shellStateMachine.commitLocalSurfaceMode(mode, options);
        }
        if (I.state) I.state.chatSurfaceMode = mode;
        I.minimized = mode === 'minimized';
        return { accepted: true, mode: mode };
    }
    // A user request queued first must never grant Playground chat-restore ownership.
    var playgroundEntryMinimizeRejected = false;
    // 从小球回到条：等条画出第一帧（onCompactUnfoldPainted）再放开形态锁；没等到就按这个时长兜底。
    var COMPACT_UNFOLD_TAKEOVER_FALLBACK_MS = 400;
    var compactUnfoldSeq = 0;
    var finishCompactUnfoldTakeover: any = null;
    I.compactUnfoldFrom = null;
    I.handleCompactUnfoldPainted = function handleCompactUnfoldPainted() {
        if (typeof I.releaseMinimizedYarnGhost === 'function') I.releaseMinimizedYarnGhost();
        I.compactUnfoldFrom = null;
        if (finishCompactUnfoldTakeover) finishCompactUnfoldTakeover();
    };
    var electronIdleDockPlaygroundGeneration = 0;

    // ── Idle-dock: independent orchestration (Phase 4) ──────────
    // Positions the minimized ball next to CAT2/CAT3 return-ball.
    // Completely separated from setMinimized() — only reads minimized
    // state and calls setMinimized(true/false) externally when needed.

    I.isIdleDockTierActive = function isIdleDockTierActive() {
        return I.idleDockTier === I.IDLE_DOCK_TIER_CAT2 || I.idleDockTier === I.IDLE_DOCK_TIER_CAT3;
    }

    I.isIdleDockPlaygroundBlocked = function isIdleDockPlaygroundBlocked() {
        if (typeof _isAnyNekoIdleCat1PlaygroundDropActive === 'function'
            && _isAnyNekoIdleCat1PlaygroundDropActive()) return true;
        if (I.idleCatPlaygroundActive || I.idleCatPlaygroundYarnSkinActive) return true;
        var bridge = window.nekoChatWindow;
        if (bridge && typeof bridge.isCatPlaygroundActive === 'function' && bridge.isCatPlaygroundActive()) return true;
        var buttons = typeof document.querySelectorAll === 'function'
            ? document.querySelectorAll('.neko-idle-return-btn') : [];
        for (var index = 0; index < buttons.length; index += 1) {
            var state = buttons[index].__nekoIdleCat1PlaygroundDropState;
            if ((state && state.active) || buttons[index].__nekoIdleCat1PlaygroundPendingEntry) return true;
        }
        return false;
    }

    I.suspendIdleDockForPlayground = function suspendIdleDockForPlayground() {
        // Playground owns the current surface transaction. Discard only the
        // old dock's observers and restore coordinates, without moving or
        // expanding the chat or cancelling the shared minimize transition.
        var wasActive = I.idleDockActive;
        requireBinding(I, 'clearIdleDockState')();
        I.idleDockParkedRestore = null;
        if (requireBinding(I, 'isElectronChatWindow')()) {
            clearElectronIdleDockState();
            I.electronIdleDockParkedRestoreBounds = null;
            // Discard this collapse's rollback even if its promise completes
            // after Playground has already exited.
            electronIdleDockPlaygroundGeneration = requireBinding(I, 'electronIdleDockGeneration');
        }
        if (!wasActive) return;
        var shell = requireBinding(I, 'getShell')();
        if (shell) shell.classList.remove('is-idle-docked');
    }

    I.isGoodbyeIdleBallAppearanceActive = function isGoodbyeIdleBallAppearanceActive() {
        // 球形态下返回控件不是猫，最小化球不该去贴靠；外观状态由 app-ui 维护
        try {
            if (typeof window.getNekoGoodbyeIdleAppearance === 'function') {
                return window.getNekoGoodbyeIdleAppearance() === 'ball';
            }
        } catch (_) {}
        return window.__nekoGoodbyeIdleAppearance === 'ball';
    }

    I.readAutoGoodbyeVisualTier = function readAutoGoodbyeVisualTier() {
        try {
            if (window.nekoAutoGoodbye && typeof window.nekoAutoGoodbye.getState === 'function') {
                var state = window.nekoAutoGoodbye.getState();
                var tier = state && state.visualTier;
                if (tier === 'cat1' || tier === 'cat2' || tier === 'cat3') return tier;
            }
        } catch (_) {}
        return I.IDLE_DOCK_TIER_NONE ?? 'none';
    }

    function getVisibleReturnButtonContainer() {
        if (requireBinding(I, 'isElectronChatWindow')()) return null;
        return document.querySelector('[id$="-return-button-container"][data-neko-return-visible="true"]');
    }

    function getIdleDockTarget() {
        // The revived legacy full never docks its minimized orb to the idle cat —
        // it collapses in place and stays put (pre-deletion behavior). Compact's
        // CAT2/CAT3 return-cat dock is untouched.
        requireHostFields(I, 'MINIMIZED_SIZE', 'HOME_IDLE_DOCK_GAP');
        if (isLegacyFullMinimizedBall()) return null;
        if (!I.idleDockActive || !requireBinding(I, 'isIdleDockTierActive')() || requireBinding(I, 'isIdleDockPlaygroundBlocked')()) return null;
        var container = getVisibleReturnButtonContainer();
        if (!container || typeof container.getBoundingClientRect !== 'function') return null;
        var rect = container.getBoundingClientRect();
        if (!rect || rect.width <= 0 || rect.height <= 0) return null;
        var left = Math.round(rect.left - I.MINIMIZED_SIZE - I.HOME_IDLE_DOCK_GAP);
        var top = Math.round(rect.top + ((rect.height - I.MINIMIZED_SIZE) / 2) + I.MINIMIZED_DOWN_OFFSET);
        return {
            left: Math.max(0, Math.min(left, window.innerWidth - I.MINIMIZED_SIZE)),
            top: Math.max(0, Math.min(top, window.innerHeight - I.MINIMIZED_SIZE))
        };
    }

    function stopIdleDockMinimizeObserver() {
        if (I.idleDockMinimizeObserver) {
            try { I.idleDockMinimizeObserver.disconnect(); } catch (_) {}
            I.idleDockMinimizeObserver = null;
        }
    }

    I.clearIdleDockState = function clearIdleDockState() {
        stopIdleDockMinimizeObserver();
        I.idleDockActive = false;
        I.idleDockSavedPosition = null;
        I.idleDockTriggeredMinimize = false;
    }

    I.hasIdleDockPendingOrActive = function hasIdleDockPendingOrActive() {
        return !!(I.idleDockActive || I.idleDockTriggeredMinimize || I.idleDockMinimizeObserver);
    }

    function applyIdleDockPosition() {
        if (!isSurfaceMinimized() || requireBinding(I, 'isElectronChatWindow')()) return;
        var shell = requireBinding(I, 'getShell')();
        var target = getIdleDockTarget();
        if (!shell || !target) return;
        shell.style.left = target.left + 'px';
        shell.style.top = target.top + 'px';
        shell.classList.add('is-idle-docked');
    }

    // A voice message in progress keeps the chat surface open. Only the
    // compact minimize button may fold it; recording continues while folded.
    function isAudioMessageActive() {
        // 以聊天窗报告的状态为准：迷你窗折叠后录音控件已卸载，但草稿仍在
        if (I.state && I.state.audioMessageActive) return true;
        var shell = requireBinding(I, 'getShell')();
        return !!(shell && shell.querySelector('.audio-message-composer[data-audio-message-active="true"]'));
    }
    I.isAudioMessageActive = isAudioMessageActive;

    function finishIdleDockMinimize(shell: any) {
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return;
        }
        if (!shell || !requireBinding(I, 'isIdleDockTierActive')() || I.idleDockActive) return;
        stopIdleDockMinimizeObserver();
        var rect = shell.getBoundingClientRect();
        I.idleDockSavedPosition = { left: rect.left, top: rect.top };
        I.idleDockActive = true;
        applyIdleDockPosition();
    }

    function scheduleIdleDockMinimizeFallback(shell: any) {
        if (!shell) return;
        var observer = I.idleDockMinimizeObserver;
        window.setTimeout(function () {
            if (I.idleDockMinimizeObserver !== observer) return;
            if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
                requireBinding(I, 'suspendIdleDockForPlayground')();
                return;
            }
            if (!I.idleDockTriggeredMinimize || I.idleDockActive || !requireBinding(I, 'isIdleDockTierActive')()) return;
            var latestShell = requireBinding(I, 'getShell')();
            if (!latestShell) return;
            if (I.isMinimizeTransitioning) {
                var pendingSurfaceMode = I.pendingChatSurfaceMode;
                var pendingSurfaceCommit = pendingMinimizedSurfaceCommit;
                cancelActiveAnimation();
                I.pendingChatSurfaceMode = pendingSurfaceMode;
                pendingMinimizedSurfaceCommit = pendingSurfaceCommit;
            }
            var prevWidth = latestShell.style.width;
            var prevHeight = latestShell.style.height;
            var prevRight = latestShell.style.right;
            var prevBottom = latestShell.style.bottom;
            shellMinimizedApplied = true;
            latestShell.classList.remove('is-collapsing', 'is-expanding');
            latestShell.style.transform = 'none';
            latestShell.style.removeProperty('width');
            latestShell.style.removeProperty('height');
            latestShell.style.removeProperty('right');
            latestShell.style.removeProperty('bottom');
            latestShell.classList.add('is-minimized');
            requireBinding(I, 'syncChatSurfaceModeUI')();
            commitPendingMinimizedSurfaceMode();
            flushPendingChatSurfaceModeIfNeeded();
            commitPendingMinimizedSurfaceMode();
            if (!isSurfaceMinimized() || requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'minimized') {
                shellMinimizedApplied = false;
                latestShell.classList.remove('is-minimized');
                if (prevWidth) latestShell.style.width = prevWidth;
                if (prevHeight) latestShell.style.height = prevHeight;
                if (prevRight) latestShell.style.right = prevRight;
                if (prevBottom) latestShell.style.bottom = prevBottom;
                if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact' && typeof I.syncCompactSurfaceAnchor === 'function') {
                    I.syncCompactSurfaceAnchor();
                } else if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'full' && typeof I.restoreFullPosition === 'function') {
                    I.restoreFullPosition();
                }
                requireBinding(I, 'syncChatSurfaceModeUI')();
                requireBinding(I, 'clearIdleDockState')();
                return;
            }
            finishIdleDockMinimize(latestShell);
        }, 460);
    }

    function getElectronIdleDockBridge() {
        if (!requireBinding(I, 'isElectronChatWindow')()) return null;
        var bridge = window.nekoChatWindow;
        if (!bridge || typeof bridge.getBounds !== 'function' || typeof bridge.setBounds !== 'function') {
            return null;
        }
        return bridge;
    }

    function normalizeElectronRect(rect: any) {
        if (!rect || typeof rect !== 'object') return null;
        var left = Number(rect.left);
        var top = Number(rect.top);
        var width = Number(rect.width);
        var height = Number(rect.height);
        if (!Number.isFinite(left) || !Number.isFinite(top) ||
            !Number.isFinite(width) || !Number.isFinite(height) ||
            width <= 0 || height <= 0) {
            return null;
        }
        return { left: left, top: top, width: width, height: height };
    }

    function normalizeElectronWindowBoundsRect(bounds: any) {
        if (!bounds || typeof bounds !== 'object') return null;
        var left = Number.isFinite(Number(bounds.left)) ? Number(bounds.left) : Number(bounds.x);
        var top = Number.isFinite(Number(bounds.top)) ? Number(bounds.top) : Number(bounds.y);
        var width = Number(bounds.width);
        var height = Number(bounds.height);
        if (!Number.isFinite(left) || !Number.isFinite(top) ||
            !Number.isFinite(width) || !Number.isFinite(height) ||
            width <= 0 || height <= 0) {
            return null;
        }
        left = Math.round(left);
        top = Math.round(top);
        width = Math.round(width);
        height = Math.round(height);
        return {
            left: left,
            top: top,
            width: width,
            height: height,
            right: left + width,
            bottom: top + height
        };
    }

    function rememberElectronIdleDockBounds(bounds: any) {
        var rect = normalizeElectronWindowBoundsRect(bounds);
        if (!rect) return null;
        I.electronIdleDockCurrentBounds = {
            x: rect.left,
            y: rect.top,
            width: rect.width,
            height: rect.height
        };
        return I.electronIdleDockCurrentBounds;
    }

    function isElectronChatWindowCollapsed(bridge: any) {
        if (!bridge || typeof bridge.isCollapsed !== 'function') return false;
        try {
            return !!bridge.isCollapsed();
        } catch (_) {
            return false;
        }
    }

    var IDLE_TARGET_HARD_SUPPRESSIONS = [
        'user-closed',
        'hide-all',
        'auto-show-suppressed',
        'auto-show',
        'drawing-guess',
        'storage-gate',
        'full-selected'
    ];

    function isElectronChatIdleTargetAvailable(bridge: any) {
        var proto = I.surfaceProtocol || window.nekoChatSurfaceProtocol || null;
        if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
            var snap = typeof proto.getLatestSnapshot === 'function' ? proto.getLatestSnapshot() : null;
            if (snap && typeof snap === 'object') {
                var suppressions = Array.isArray(snap.suppressions) ? snap.suppressions : [];
                for (var i = 0; i < IDLE_TARGET_HARD_SUPPRESSIONS.length; i += 1) {
                    if (suppressions.indexOf(IDLE_TARGET_HARD_SUPPRESSIONS[i]) >= 0) {
                        return false;
                    }
                }
                // Match desktop `computeIdleTargetAvailable`: `cat-playground-ball` hides the page ball
                // (`snap.visible === false`) while intentionally keeping the idle target available so the
                // CAT1 playground yarn ball is not torn down mid-play.
                if (snap.visible === false && suppressions.indexOf('cat-playground-ball') >= 0) {
                    if (bridge && typeof bridge.isIdleTargetAvailable === 'function') {
                        try {
                            return bridge.isIdleTargetAvailable() !== false;
                        } catch (_) {
                            return true;
                        }
                    }
                    return true;
                }
                if (typeof snap.visible === 'boolean') {
                    return snap.visible === true;
                }
            }
        }
        if (bridge && typeof bridge.isIdleTargetAvailable === 'function') {
            try {
                return bridge.isIdleTargetAvailable() === true;
            } catch (_) {
                return false;
            }
        }
        return !document.hidden;
    }

    function readAuthoritativeSurfaceGeometry() {
        var proto = I.surfaceProtocol || window.nekoChatSurfaceProtocol || null;
        if (!proto || typeof proto.isSnapshotDriven !== 'function' || !proto.isSnapshotDriven()) {
            return null;
        }
        return typeof I.getSurfaceGeometry === 'function' ? I.getSurfaceGeometry() : null;
    }

    function isHostDragActive() {
        return typeof I.isHostDragActive === 'function' && I.isHostDragActive();
    }

    function noteElectronChatIdleTargetAvailability(available: any, forceNewEpoch: any) {
        var nextAvailable = available === true;
        if (forceNewEpoch || I.electronChatIdleTargetAvailable !== nextAvailable) {
            I.electronChatIdleTargetAvailabilityEpoch =
                (Number(I.electronChatIdleTargetAvailabilityEpoch) || 0) + 1;
        }
        I.electronChatIdleTargetAvailable = nextAvailable;
        return nextAvailable;
    }

    function getElectronChatIdleTargetAvailabilityEpoch(bridge: any) {
        var bridgeEpoch = 0;
        if (bridge && typeof bridge.getIdleTargetAvailabilityEpoch === 'function') {
            try {
                var reportedEpoch = Number(bridge.getIdleTargetAvailabilityEpoch());
                if (Number.isFinite(reportedEpoch) && reportedEpoch >= 0) {
                    bridgeEpoch = Math.floor(reportedEpoch);
                }
            } catch (_) {}
        }
        return [
            Number(I.electronChatIdleTargetAvailabilityEpoch) || 0,
            bridgeEpoch
        ].join(':');
    }

    function getElectronChatMinimizedStateSignature(minimizedState: any, rect: any) {
        if (!minimizedState || !rect) return '0';
        return [
            '1',
            rect.left,
            rect.top,
            rect.width,
            rect.height
        ].join(':');
    }

    function nextIdleChatLifecycleSequence() {
        var sequence = Number(window.__nekoIdleChatLifecycleSequence);
        if (!Number.isSafeInteger(sequence) || sequence < 0 || sequence >= Number.MAX_SAFE_INTEGER) {
            sequence = 0;
        }
        sequence += 1;
        window.__nekoIdleChatLifecycleSequence = sequence;
        return sequence;
    }

    function dispatchElectronChatIdleTargetUnavailable(reason: any) {
        if (I.electronChatMinimizedStateSignature === 'unavailable') return;
        var now = Date.now();
        I.electronChatMinimizedStateSignature = 'unavailable';
        I.electronChatMinimizedStatePublishedAt = now;
        window.dispatchEvent(new CustomEvent('neko:idle-chat-minimized-state', {
            detail: {
                action: 'idle_chat_minimized_state',
                source: 'chat-window',
                reason: reason || 'window-hidden',
                available: false,
                minimized: false,
                screenRect: null,
                timestamp: now,
                lifecycleSequence: nextIdleChatLifecycleSequence()
            }
        }));
    }

    function getElectronChatMinimizedScreenRect(windowRect: any) {
        // GNOME Wayland 的 Chat 是工作区大小的透明载体；真实毛球位置由 preload 发布。
        requireHostFields(I, 'MINIMIZED_SIZE');
        var renderedBallRect = normalizeElectronWindowBoundsRect(
            window.__nekoMinimizedChatBallScreenRect
        );
        if (renderedBallRect) return renderedBallRect;

        if (!windowRect) return null;
        var left = Math.round(windowRect.left + Math.max(0, (windowRect.width - I.MINIMIZED_SIZE) / 2));
        var top = Math.round(windowRect.top + Math.max(0, (windowRect.height - I.MINIMIZED_SIZE) / 2));
        return {
            left: left,
            top: top,
            width: I.MINIMIZED_SIZE,
            height: I.MINIMIZED_SIZE,
            right: left + I.MINIMIZED_SIZE,
            bottom: top + I.MINIMIZED_SIZE
        };
    }

    function dispatchElectronChatMinimizedState(reason: any) {
        requireHostFields(I, 'ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS');
        if (!requireBinding(I, 'isElectronChatWindow')()) return;
        var bridge = window.nekoChatWindow;
        if (!bridge || typeof bridge.getBounds !== 'function') return;

        // BrowserWindow.hide() 不销毁 renderer，后台 timer 仍会运行。隐藏后的旧
        // isCollapsed()/getBounds() 只能描述 carrier 的最后位置，不能继续作为追逐目标。
        if (!noteElectronChatIdleTargetAvailability(isElectronChatIdleTargetAvailable(bridge), false)) {
            dispatchElectronChatIdleTargetUnavailable(reason || 'window-hidden');
            return;
        }

        var now = Date.now();
        var collapsed = isElectronChatWindowCollapsed(bridge);
        if (!collapsed) {
            // The user opened the window themselves; nothing is owed on return.
            I.electronIdleDockParkedRestoreBounds = null;
        }

        // preload 已发布真实毛球矩形（GNOME Wayland 等平台）时，
        // getElectronChatMinimizedScreenRect 会直接用它、无视 getBounds 结果——
        // 此时每 500ms 的 getBounds IPC 纯属浪费，直接走同步路径。
        if (collapsed && normalizeElectronWindowBoundsRect(window.__nekoMinimizedChatBallScreenRect)) {
            var directRect = getElectronChatMinimizedScreenRect(null);
            if (directRect) {
                var directSig = getElectronChatMinimizedStateSignature(true, directRect);
                if (directSig === I.electronChatMinimizedStateSignature &&
                    reason === 'poll' &&
                    now - requireBinding(I, 'electronChatMinimizedStatePublishedAt') < I.ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS) {
                    return;
                }
                I.electronChatMinimizedStateSignature = directSig;
                I.electronChatMinimizedStatePublishedAt = now;
                window.dispatchEvent(new CustomEvent('neko:idle-chat-minimized-state', {
                    detail: {
                        action: 'idle_chat_minimized_state',
                        source: 'chat-window',
                        reason: reason || 'sync',
                        available: true,
                        minimized: true,
                        screenRect: directRect,
                        timestamp: now,
                        lifecycleSequence: nextIdleChatLifecycleSequence()
                    }
                }));
                return;
            }
        }
        if (!collapsed) {
            if (I.electronChatMinimizedStateSignature === '0' &&
                reason === 'poll' &&
                now - requireBinding(I, 'electronChatMinimizedStatePublishedAt') < I.ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS) {
                return;
            }
            I.electronChatMinimizedStateSignature = '0';
            I.electronChatMinimizedStatePublishedAt = now;
            window.dispatchEvent(new CustomEvent('neko:idle-chat-minimized-state', {
                detail: {
                    action: 'idle_chat_minimized_state',
                    source: 'chat-window',
                    reason: reason || 'sync',
                    available: true,
                    minimized: false,
                    screenRect: null,
                    timestamp: now,
                    lifecycleSequence: nextIdleChatLifecycleSequence()
                }
            }));
            return;
        }

        var authGeo = readAuthoritativeSurfaceGeometry();
        var authWindowRect = authGeo && authGeo.bounds
            ? normalizeElectronWindowBoundsRect(authGeo.bounds)
            : null;
        if (authWindowRect) {
            var authYarnRect = getElectronChatMinimizedScreenRect(authWindowRect);
            if (authYarnRect) {
                var authSig = getElectronChatMinimizedStateSignature(true, authYarnRect);
                if (authSig === I.electronChatMinimizedStateSignature &&
                    reason === 'poll' &&
                    now - requireBinding(I, 'electronChatMinimizedStatePublishedAt') < I.ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS) {
                    return;
                }
                I.electronChatMinimizedStateSignature = authSig;
                I.electronChatMinimizedStatePublishedAt = now;
                window.dispatchEvent(new CustomEvent('neko:idle-chat-minimized-state', {
                    detail: {
                        action: 'idle_chat_minimized_state',
                        source: 'chat-window',
                        reason: reason || 'sync',
                        available: true,
                        minimized: true,
                        screenRect: authYarnRect,
                        timestamp: now,
                        lifecycleSequence: nextIdleChatLifecycleSequence()
                    }
                }));
                return;
            }
        }

        var requestAvailabilityEpoch = getElectronChatIdleTargetAvailabilityEpoch(bridge);
        bridge.getBounds().then(function (bounds: any) {
            // getBounds 是异步 IPC。托盘关闭或展开可能发生在请求与回调之间；
            // 回调必须复核实时状态，否则这条迟到消息会用更新的 timestamp 复活旧毛线球。
            requireHostFields(I, 'ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS');
            if (!noteElectronChatIdleTargetAvailability(isElectronChatIdleTargetAvailable(bridge), false)) {
                dispatchElectronChatIdleTargetUnavailable(reason || 'bounds-window-hidden');
                return;
            }
            if (requestAvailabilityEpoch !== getElectronChatIdleTargetAvailabilityEpoch(bridge)) {
                // 即使当前已重新可用，旧请求仍属于关闭前的生命周期，不能给旧矩形换上新时间戳。
                scheduleElectronChatMinimizedState('bounds-availability-changed');
                return;
            }
            if (!isElectronChatWindowCollapsed(bridge)) {
                dispatchElectronChatMinimizedState(reason || 'bounds-state-changed');
                return;
            }
            var windowRect = normalizeElectronWindowBoundsRect(bounds);
            if (!windowRect) return;
            var yarnRect = getElectronChatMinimizedScreenRect(windowRect);
            if (!yarnRect) return;
            var now = Date.now();
            var signature = getElectronChatMinimizedStateSignature(true, yarnRect);
            if (signature === I.electronChatMinimizedStateSignature &&
                reason === 'poll' &&
                now - requireBinding(I, 'electronChatMinimizedStatePublishedAt') < I.ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS) {
                return;
            }
            I.electronChatMinimizedStateSignature = signature;
            I.electronChatMinimizedStatePublishedAt = now;
            window.dispatchEvent(new CustomEvent('neko:idle-chat-minimized-state', {
                detail: {
                    action: 'idle_chat_minimized_state',
                    source: 'chat-window',
                    reason: reason || 'sync',
                    available: true,
                    minimized: true,
                    screenRect: yarnRect,
                    timestamp: now,
                    lifecycleSequence: nextIdleChatLifecycleSequence()
                }
            }));
        }).catch(function () {});
    }

    function scheduleElectronChatMinimizedState(reason: any) {
        if (!requireBinding(I, 'isElectronChatWindow')()) return;
        // 非 poll 触发（pointer/resize/init/sync）说明状态可能真的在变：
        // 接下来 ~3s 保持 500ms 满频轮询，覆盖拖拽后主进程 snap 动画收尾。
        // 必须在 pending 帧早退之前设置——否则恰逢 poll 帧待发时，真实触发
        // 会被整体吞掉、满频窗口也不会打开。
        if (reason && reason !== 'poll') {
            I.electronChatMinimizedStateFullRateUntil = Date.now() + 3000;
        }
        if (I.electronChatMinimizedStateFrame) return;
        I.electronChatMinimizedStateFrame = window.requestAnimationFrame(function () {
            I.electronChatMinimizedStateFrame = 0;
            dispatchElectronChatMinimizedState(reason || 'sync');
        });
    }

    I.ensureElectronChatMinimizedStateBridge = function ensureElectronChatMinimizedStateBridge() {
        if (!requireBinding(I, 'isElectronChatWindow')() || I.electronChatMinimizedStateTimer) return;
        scheduleElectronChatMinimizedState('init');
        I.electronChatMinimizedStatePollTick = 0;
        I.electronChatMinimizedStateTimer = window.setInterval(function () {
            // 空闲退避：状态签名稳定且 3s 内无 pointer/resize 等真实触发时，
            // 每 3 跳才做一次带 getBounds IPC 的轮询（500ms→1.5s）。
            // 上限不能再放：宠物侧消费方 _NEKO_IDLE_DESKTOP_CHAT_RECT_STALE_MS=2500
            // 会把超过 2.5s 未刷新的毛球矩形当过期，心跳间隔必须留出安全余量。
            // 毛球位置的用户拖拽走 mousemove/mouseup 监听（非 poll 路径），不受影响。
            I.electronChatMinimizedStatePollTick = (I.electronChatMinimizedStatePollTick || 0) + 1;
            var fullRate = Date.now() < (I.electronChatMinimizedStateFullRateUntil || 0);
            if (!fullRate && I.electronChatMinimizedStatePollTick % 3 !== 0) return;
            scheduleElectronChatMinimizedState('poll');
        }, 500);
        window.addEventListener('resize', function () {
            scheduleElectronChatMinimizedState('resize');
        });
        window.addEventListener('mousemove', function () {
            scheduleElectronChatMinimizedState('pointer');
        }, { passive: true });
        window.addEventListener('mouseup', function () {
            scheduleElectronChatMinimizedState('pointer');
        }, { passive: true });
        document.addEventListener('visibilitychange', function () {
            var bridge = window.nekoChatWindow;
            var available = noteElectronChatIdleTargetAvailability(
                isElectronChatIdleTargetAvailable(bridge),
                true
            );
            if (!available) {
                // requestAnimationFrame 在隐藏文档中可能暂停；失效通知必须同步发出。
                I.electronChatMinimizedStateFullRateUntil = 0;
                dispatchElectronChatIdleTargetUnavailable('visibility-hidden');
                return;
            }
            scheduleElectronChatMinimizedState('visibility-visible');
        });
    }

    function clampElectronDockBounds(bounds: any, workArea: any) {
        if (!bounds) return null;
        var area = workArea && Number.isFinite(Number(workArea.x)) && Number.isFinite(Number(workArea.y))
            ? workArea
            : { x: 0, y: 0, width: window.screen && window.screen.availWidth || 0, height: window.screen && window.screen.availHeight || 0 };
        var maxX = Number(area.x) + Math.max(0, Number(area.width) - bounds.width);
        var maxY = Number(area.y) + Math.max(0, Number(area.height) - bounds.height);
        return {
            x: Math.round(Math.max(Number(area.x), Math.min(bounds.x, maxX))),
            y: Math.round(Math.max(Number(area.y), Math.min(bounds.y, maxY))),
            width: Math.round(bounds.width),
            height: Math.round(bounds.height)
        };
    }

    function electronVisibleYarnRectToWindowBounds(rect: any, carrierRect: any) {
        if (!rect || typeof rect !== 'object') return null;
        var normalized = normalizeElectronRect({
            left: Number.isFinite(Number(rect.left)) ? rect.left : rect.x,
            top: Number.isFinite(Number(rect.top)) ? rect.top : rect.y,
            width: rect.width,
            height: rect.height
        });
        if (!normalized) return null;
        var carrier = normalizeElectronWindowBoundsRect(carrierRect);
        var carrierWidth = carrier && carrier.width > normalized.width
            ? carrier.width
            : Math.max(ELECTRON_CHAT_MINIMIZED_FALLBACK_WINDOW_SIZE, Math.round(normalized.width));
        var carrierHeight = carrier && carrier.height > normalized.height
            ? carrier.height
            : Math.max(ELECTRON_CHAT_MINIMIZED_FALLBACK_WINDOW_SIZE, Math.round(normalized.height));
        var insetX = Math.max(0, (carrierWidth - normalized.width) / 2);
        var insetY = Math.max(0, (carrierHeight - normalized.height) / 2);
        return {
            x: Math.round(normalized.left - insetX),
            y: Math.round(normalized.top - insetY),
            width: Math.round(carrierWidth),
            height: Math.round(carrierHeight)
        };
    }

    async function applyElectronCat1PairMoveBounds(bounds: any, options: any) {
        var force = !!(options && options.force);
        var reason = options && typeof options.reason === 'string' && options.reason
            ? options.reason
            : 'cat1-pair-move';
        if (isHostDragActive()) return;
        if (requireBinding(I, 'isElectronLinuxRuntime')() && !force) return;
        var bridge = getElectronIdleDockBridge();
        if (!bridge || !isElectronChatWindowCollapsed(bridge)) return;
        if (requireBinding(I, 'hasElectronIdleDockPendingOrActive')()) return;
        var authGeo = readAuthoritativeSurfaceGeometry();
        var carrierBounds = authGeo && authGeo.bounds ? authGeo.bounds : null;
        if (!carrierBounds) {
            try {
                carrierBounds = await bridge.getBounds();
            } catch (_) {}
            if (isHostDragActive() || !isElectronChatWindowCollapsed(bridge) || requireBinding(I, 'hasElectronIdleDockPendingOrActive')()) {
                return;
            }
        }
        var targetBounds = electronVisibleYarnRectToWindowBounds(bounds, carrierBounds);
        if (!targetBounds || isHostDragActive()) return;
        try {
            if (typeof bridge.idleDockCommitCollapsedBounds === 'function') {
                await bridge.idleDockCommitCollapsedBounds(targetBounds);
            } else {
                bridge.setBounds(targetBounds.x, targetBounds.y, targetBounds.width, targetBounds.height);
            }
            scheduleElectronChatMinimizedState(reason);
        } catch (_) {
            // A transient desktop move failure should not break the CAT1 animation loop.
        }
    }

    I.scheduleElectronCat1PairMoveBounds = function scheduleElectronCat1PairMoveBounds(bounds: any, options: any) {
        var force = !!(options && options.force);
        var reason = options && typeof options.reason === 'string' && options.reason
            ? options.reason
            : (options && typeof options.source === 'string' && options.source ? options.source : 'cat1-pair-move');
        if (!requireBinding(I, 'isElectronChatWindow')()) return;
        if (requireBinding(I, 'isElectronLinuxRuntime')() && !force) return;
        I.electronCat1PairMovePendingBounds = normalizeElectronRect({
            left: bounds && Number.isFinite(Number(bounds.left)) ? bounds.left : bounds && bounds.x,
            top: bounds && Number.isFinite(Number(bounds.top)) ? bounds.top : bounds && bounds.y,
            width: bounds && bounds.width,
            height: bounds && bounds.height
        });
        I.electronCat1PairMovePendingForce = I.electronCat1PairMovePendingForce || force;
        I.electronCat1PairMovePendingReason = reason;
        if (!I.electronCat1PairMovePendingBounds || I.electronCat1PairMoveBoundsFrame) return;
        I.electronCat1PairMoveBoundsFrame = window.requestAnimationFrame(function () {
            var pendingBounds = I.electronCat1PairMovePendingBounds;
            var pendingForce = I.electronCat1PairMovePendingForce;
            var pendingReason = I.electronCat1PairMovePendingReason || 'cat1-pair-move';
            I.electronCat1PairMovePendingBounds = null;
            I.electronCat1PairMovePendingForce = false;
            I.electronCat1PairMovePendingReason = '';
            I.electronCat1PairMoveBoundsFrame = 0;
            applyElectronCat1PairMoveBounds(pendingBounds, {
                force: pendingForce,
                reason: pendingReason
            });
        });
    }

    function isElectronIdleDockCurrent(generation: any) {
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return false;
        }
        return I.electronIdleDockDesired && generation === I.electronIdleDockGeneration;
    }

    function clearElectronIdleDockState() {
        I.electronIdleDockDesired = false;
        I.electronIdleDockGeneration = (I.electronIdleDockGeneration ?? 0) + 1;
        I.electronIdleDockActive = false;
        I.electronIdleDockTriggeredCollapse = false;
        I.electronIdleDockSavedBounds = null;
        I.electronIdleDockLastScreenRect = null;
        I.electronIdleDockEntering = false;
        I.electronIdleDockCurrentBounds = null;
        I.electronIdleDockWorkArea = null;
        I.electronIdleDockDeferredByHostDrag = false;
        clearElectronIdleDockRetry();
        clearElectronIdleDockPositionFrame();
        I.electronIdleDockPositionSeq = (I.electronIdleDockPositionSeq ?? 0) + 1;
    }

    function isElectronIdleDockPositionCurrent(positionSeq: any) {
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return false;
        }
        return positionSeq === I.electronIdleDockPositionSeq && I.electronIdleDockActive && I.electronIdleDockDesired;
    }

    function isElectronIdleDockExitCurrent(generation: any) {
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return false;
        }
        return generation === I.electronIdleDockGeneration && !I.electronIdleDockDesired;
    }

    function clearElectronIdleDockPositionFrame() {
        if (I.electronIdleDockPositionFrame) {
            window.cancelAnimationFrame(I.electronIdleDockPositionFrame);
            I.electronIdleDockPositionFrame = 0;
        }
    }

    function setElectronIdleDockTargetRect(targetRect: any) {
        I.electronIdleDockLastScreenRect = targetRect;
        I.electronIdleDockPositionSeq = (I.electronIdleDockPositionSeq ?? 0) + 1;
    }

    function scheduleElectronIdleDockPosition() {
        if (!I.electronIdleDockActive || !I.electronIdleDockDesired || I.electronIdleDockPositionFrame) return;
        I.electronIdleDockPositionFrame = window.requestAnimationFrame(function () {
            I.electronIdleDockPositionFrame = 0;
            applyElectronIdleDockPosition();
        });
    }

    async function applyElectronIdleDockPosition() {
        requireHostFields(I, 'HOME_IDLE_DOCK_GAP');
        var bridge = getElectronIdleDockBridge();
        var targetRect = normalizeElectronRect(I.electronIdleDockLastScreenRect);
        var positionSeq = I.electronIdleDockPositionSeq;
        if (!bridge || !targetRect || !isElectronIdleDockPositionCurrent(positionSeq)) return;
        if (isHostDragActive()) {
            I.electronIdleDockDeferredByHostDrag = true;
            return;
        }

        var authGeo = readAuthoritativeSurfaceGeometry();
        var bounds = I.electronIdleDockCurrentBounds;
        if (!bounds && authGeo && authGeo.bounds) {
            bounds = rememberElectronIdleDockBounds(authGeo.bounds);
        }
        if (!bounds) {
            try {
                bounds = await bridge.getBounds();
            } catch (_) {
                bounds = null;
            }
            if (!isElectronIdleDockPositionCurrent(positionSeq)) return;
            if (isHostDragActive()) {
                I.electronIdleDockDeferredByHostDrag = true;
                return;
            }
            bounds = rememberElectronIdleDockBounds(bounds);
        }
        if (!bounds || !Number.isFinite(Number(bounds.width)) || !Number.isFinite(Number(bounds.height))) {
            return;
        }

        var width = Math.max(1, Math.round(Number(bounds.width)));
        var height = Math.max(1, Math.round(Number(bounds.height)));
        var nextBounds: any = {
            x: Math.round(targetRect.left - width - I.HOME_IDLE_DOCK_GAP),
            y: Math.round(targetRect.top + (targetRect.height - height) / 2),
            width: width,
            height: height
        };

        if (!I.electronIdleDockWorkArea && authGeo && authGeo.workArea) {
            I.electronIdleDockWorkArea = authGeo.workArea;
        }
        if (!I.electronIdleDockWorkArea && typeof bridge.getWorkArea === 'function') {
            try {
                var workArea = await bridge.getWorkArea();
            } catch (_) {
                workArea = null;
            }
            if (!isElectronIdleDockPositionCurrent(positionSeq)) return;
            if (isHostDragActive()) {
                I.electronIdleDockDeferredByHostDrag = true;
                return;
            }
            I.electronIdleDockWorkArea = workArea;
        }
        nextBounds = clampElectronDockBounds(nextBounds, I.electronIdleDockWorkArea);
        if (!isElectronIdleDockPositionCurrent(positionSeq)) return;
        if (isHostDragActive()) {
            I.electronIdleDockDeferredByHostDrag = true;
            return;
        }

        if (typeof bridge.idleDockCommitCollapsedBounds === 'function') {
            var committedBounds = null;
            try {
                committedBounds = await bridge.idleDockCommitCollapsedBounds(nextBounds);
            } catch (_) {
                committedBounds = null;
            }
            if (!isElectronIdleDockPositionCurrent(positionSeq)) return;
            if (isHostDragActive()) {
                I.electronIdleDockDeferredByHostDrag = true;
                return;
            }
            if (committedBounds !== false && committedBounds !== null && committedBounds !== undefined) {
                I.electronIdleDockDeferredByHostDrag = false;
                rememberElectronIdleDockBounds(committedBounds);
                return;
            }
        }
        I.electronIdleDockDeferredByHostDrag = false;
        bridge.setBounds(nextBounds.x, nextBounds.y, nextBounds.width, nextBounds.height);
        rememberElectronIdleDockBounds(nextBounds);
    }

    function clearElectronIdleDockRetry() {
        if (I.electronIdleDockRetryTimer) {
            window.clearTimeout(I.electronIdleDockRetryTimer);
            I.electronIdleDockRetryTimer = 0;
        }
    }

    function scheduleElectronIdleDockRetry(generation: any) {
        if (I.electronIdleDockRetryTimer || !I.electronIdleDockLastScreenRect || !isElectronIdleDockCurrent(generation)) return;
        I.electronIdleDockRetryTimer = window.setTimeout(function () {
            I.electronIdleDockRetryTimer = 0;
            if (I.electronIdleDockLastScreenRect && !I.electronIdleDockActive && isElectronIdleDockCurrent(generation)) {
                enterElectronIdleDock(I.electronIdleDockLastScreenRect);
            }
        }, 120);
    }

    I.hasElectronIdleDockPendingOrActive = function hasElectronIdleDockPendingOrActive() {
        return !!(I.electronIdleDockActive || I.electronIdleDockEntering || I.electronIdleDockDesired || I.electronIdleDockRetryTimer);
    }

    function shouldIgnoreElectronIdleDockInactiveViewportResize(detail: any, activeTier: any) {
        return !!(detail && detail.reason === 'viewport-resize' && !activeTier);
    }

    function shouldIgnoreElectronIdleDockTransientDragHide(detail: any) {
        if (!detail || detail.visible) return false;
        return detail.reason === 'return-ball-drag-start'
            || detail.reason === 'return-ball-drag-active'
            || detail.reason === 'return-ball-dragging';
    }

    function waitElectronIdleDockCommitRetry(delayMs: any) {
        return new Promise(function (resolve) {
            setTimeout(resolve, Math.max(0, delayMs || 0));
        });
    }

    async function commitElectronIdleDockCollapsedBounds(bridge: any, bounds: any, generation: any) {
        if (!bridge || !bounds || !isElectronIdleDockExitCurrent(generation)) return false;
        if (typeof bridge.idleDockCommitCollapsedBounds === 'function') {
            for (var attempt = 0; attempt < 4; attempt += 1) {
                var result = null;
                try {
                    result = await bridge.idleDockCommitCollapsedBounds(bounds);
                } catch (_) {
                    result = null;
                }
                if (!isElectronIdleDockExitCurrent(generation)) return false;
                if (result !== false && result !== null && result !== undefined) {
                    rememberElectronIdleDockBounds(result);
                    return true;
                }
                if (attempt >= 3) break;
                await waitElectronIdleDockCommitRetry(80);
                if (!isElectronIdleDockExitCurrent(generation)) return false;
            }
        }
        if (typeof bridge.setBounds === 'function') {
            bridge.setBounds(bounds.x, bounds.y, bounds.width, bounds.height);
            rememberElectronIdleDockBounds(bounds);
            return true;
        }
        return false;
    }

    async function enterElectronIdleDock(screenRect: any) {
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return;
        }
        if (typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive()) return;
        // full 独立窗口（Electron part B）完全避开 idle-dock —— 与 web 路径 enterIdleDock 的
        // full 守卫对偶：CAT2/CAT3 idle tier 不应把展开的 full 窗口自动折叠/贴猫。full 用旧版
        // 独立窗口折叠机制（preload 物理缩窗），不参与 idle-dock。
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'full' || isLegacyFullMinimizedBall()) return;
        // 隐藏的聊天窗口不 idle-dock：full 激活时 compact 窗口被 .hide()（document.hidden=true）
        // 仍会收到 idle 事件，若不挡会在后台折叠并 spawn 出与当前可见 surface 无关的毛线球。
        // 正常 minimized 态用 dimReactChatForMinimize(setOpacity 0) 而非 hide，document.hidden
        // 仍为 false，故此守卫不影响 minimized 态的 idle-dock 跟随。
        if (typeof document !== 'undefined' && document.hidden) return;
        var bridge = getElectronIdleDockBridge();
        var targetRect = normalizeElectronRect(screenRect);
        if (!bridge || !targetRect) return;
        if (!I.electronIdleDockDesired) {
            I.electronIdleDockDesired = true;
            I.electronIdleDockGeneration = (I.electronIdleDockGeneration ?? 0) + 1;
        }
        var generation = requireBinding(I, 'electronIdleDockGeneration');
        setElectronIdleDockTargetRect(targetRect);

        if (I.electronIdleDockActive) {
            scheduleElectronIdleDockPosition();
            return;
        }

        if (I.electronIdleDockEntering) {
            return;
        }

        I.electronIdleDockEntering = true;
        var entryAuthGeo = readAuthoritativeSurfaceGeometry();
        var entrySavedBounds = entryAuthGeo && entryAuthGeo.bounds ? entryAuthGeo.bounds : null;
        if (!entrySavedBounds) {
            try {
                entrySavedBounds = await bridge.getBounds();
            } catch (_) {
                entrySavedBounds = null;
            }
        }
        if (!isElectronIdleDockCurrent(generation)) return;
        I.electronIdleDockSavedBounds = entrySavedBounds;

        var alreadyCollapsed = false;
        try {
            alreadyCollapsed = typeof bridge.isCollapsed === 'function' && bridge.isCollapsed();
        } catch (_) {
            alreadyCollapsed = false;
        }
        var shouldCollapseForIdleDock = !alreadyCollapsed;
        // Still collapsed from an earlier idle-dock the cat woke out of on its
        // own: this dock inherits the duty to reopen the window on return.
        var parkedRestoreBounds = alreadyCollapsed ? I.electronIdleDockParkedRestoreBounds : null;
        if (alreadyCollapsed) {
            rememberElectronIdleDockBounds(entrySavedBounds);
        }
        if (!alreadyCollapsed && typeof bridge.idleDockCollapse !== 'function') {
            I.electronIdleDockEntering = false;
            scheduleElectronIdleDockRetry(generation);
            return;
        }

        if (shouldCollapseForIdleDock) {
            var collapsedResult = null;
            try {
                collapsedResult = await bridge.idleDockCollapse();
            } catch (_) {
                collapsedResult = null;
            }
            try {
                alreadyCollapsed = typeof bridge.isCollapsed === 'function' && bridge.isCollapsed();
            } catch (_) {
                alreadyCollapsed = false;
            }
            if (!isElectronIdleDockCurrent(generation)) {
                try {
                    if (generation >= electronIdleDockPlaygroundGeneration && collapsedResult && alreadyCollapsed &&
                        entrySavedBounds && typeof bridge.idleDockExpand === 'function') {
                        await bridge.idleDockExpand(entrySavedBounds);
                    }
                } catch (_) {
                    // Best effort rollback; the newer generation owns the next visible state.
                }
                return;
            }
            if (!collapsedResult || !alreadyCollapsed) {
                I.electronIdleDockEntering = false;
                scheduleElectronIdleDockRetry(generation);
                return;
            }
            rememberElectronIdleDockBounds(collapsedResult);
        }

        if (!isElectronIdleDockCurrent(generation)) return;
        var postCollapseAuthGeo = readAuthoritativeSurfaceGeometry();
        if (!I.electronIdleDockWorkArea && postCollapseAuthGeo && postCollapseAuthGeo.workArea) {
            I.electronIdleDockWorkArea = postCollapseAuthGeo.workArea;
        }
        if (!I.electronIdleDockWorkArea && typeof bridge.getWorkArea === 'function') {
            try {
                var workArea = await bridge.getWorkArea();
            } catch (_) {
                workArea = null;
            }
            if (!isElectronIdleDockCurrent(generation)) return;
            I.electronIdleDockWorkArea = workArea;
        }
        if (!isElectronIdleDockCurrent(generation)) return;
        I.electronIdleDockTriggeredCollapse = shouldCollapseForIdleDock || !!parkedRestoreBounds;
        if (parkedRestoreBounds) {
            I.electronIdleDockSavedBounds = parkedRestoreBounds;
        }
        I.electronIdleDockParkedRestoreBounds = null;
        I.electronIdleDockActive = true;
        I.electronIdleDockEntering = false;
        clearElectronIdleDockRetry();
        scheduleElectronIdleDockPosition();
        scheduleElectronChatMinimizedState('idle-dock-enter');
    }

    I.exitElectronIdleDock = async function exitElectronIdleDock(options: any) {
        requireHostFields(I, 'HOME_IDLE_DOCK_GAP');
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return;
        }
        var preserveCurrentPosition = !!(options && options.preserveCurrentPosition);
        var preserveScreenRect = normalizeElectronRect(options && options.preserveScreenRect);
        var parkRestoreForReturn = !!(options && options.parkRestoreForReturn);
        var parkedRestoreBounds = I.electronIdleDockParkedRestoreBounds;
        var bridge = getElectronIdleDockBridge();
        var wasActive = I.electronIdleDockActive;
        var triggeredCollapse = I.electronIdleDockTriggeredCollapse;
        var savedBounds = I.electronIdleDockSavedBounds;
        var currentBounds = I.electronIdleDockCurrentBounds;
        var workArea = I.electronIdleDockWorkArea;

        clearElectronIdleDockState();
        var exitGeneration = I.electronIdleDockGeneration;
        // A wake-up only ever hands the reopen on: it takes over this dock's duty,
        // or keeps the one already owed (e.g. a re-dock that had not finished yet).
        I.electronIdleDockParkedRestoreBounds = !parkRestoreForReturn
            ? null
            : (wasActive && triggeredCollapse && savedBounds) || parkedRestoreBounds || null;

        if (!bridge) return;
        if (!wasActive) {
            // Only reopen a window that is still collapsed: the user may have
            // opened it between two minimized-state polls.
            if (parkedRestoreBounds && !preserveCurrentPosition && isElectronChatWindowCollapsed(bridge)) {
                await restoreElectronIdleDockSavedBounds(bridge, parkedRestoreBounds, true, exitGeneration);
            }
            return;
        }

        if (preserveCurrentPosition) {
            var preserveBounds = null;
            if (preserveScreenRect) {
                var exitAuthGeo = readAuthoritativeSurfaceGeometry();
                var basisBounds = currentBounds || savedBounds || (exitAuthGeo && exitAuthGeo.bounds ? exitAuthGeo.bounds : null);
                if (!basisBounds && typeof bridge.getBounds === 'function') {
                    try {
                        basisBounds = await bridge.getBounds();
                    } catch (_) {
                        basisBounds = null;
                    }
                }
                if (!isElectronIdleDockExitCurrent(exitGeneration)) return;
                if (basisBounds &&
                    Number.isFinite(Number(basisBounds.width)) &&
                    Number.isFinite(Number(basisBounds.height))) {
                    preserveBounds = {
                        x: Math.round(preserveScreenRect.left - Math.max(1, Math.round(Number(basisBounds.width))) - I.HOME_IDLE_DOCK_GAP),
                        y: Math.round(preserveScreenRect.top + (preserveScreenRect.height - Math.max(1, Math.round(Number(basisBounds.height)))) / 2),
                        width: Math.max(1, Math.round(Number(basisBounds.width))),
                        height: Math.max(1, Math.round(Number(basisBounds.height)))
                    };
                    if (!workArea && exitAuthGeo && exitAuthGeo.workArea) {
                        workArea = exitAuthGeo.workArea;
                    }
                    if (!workArea && typeof bridge.getWorkArea === 'function') {
                        try {
                            workArea = await bridge.getWorkArea();
                        } catch (_) {
                            workArea = null;
                        }
                    }
                    if (!isElectronIdleDockExitCurrent(exitGeneration)) return;
                    preserveBounds = clampElectronDockBounds(preserveBounds, workArea);
                }
            }
            await commitElectronIdleDockCollapsedBounds(bridge, preserveBounds, exitGeneration);
            if (!isElectronIdleDockExitCurrent(exitGeneration)) return;
            scheduleElectronChatMinimizedState('idle-dock-exit-preserve');
            return;
        }

        if (!savedBounds) return;

        await restoreElectronIdleDockSavedBounds(bridge, savedBounds, triggeredCollapse, exitGeneration);
    }

    async function restoreElectronIdleDockSavedBounds(bridge: any, savedBounds: any, triggeredCollapse: any, exitGeneration: any) {
        if (!isElectronIdleDockExitCurrent(exitGeneration)) return;
        if (triggeredCollapse && typeof bridge.idleDockExpand === 'function') {
            try {
                await bridge.idleDockExpand(savedBounds);
                if (!isElectronIdleDockExitCurrent(exitGeneration)) return;
                scheduleElectronChatMinimizedState('idle-dock-exit');
                return;
            } catch (_) {}
        }
        if (!isElectronIdleDockExitCurrent(exitGeneration)) return;
        bridge.setBounds(savedBounds.x, savedBounds.y, savedBounds.width, savedBounds.height);
        scheduleElectronChatMinimizedState('idle-dock-exit');
    }

    I.handleElectronIdleReturnBallState = function handleElectronIdleReturnBallState(detail: any) {
        if (!requireBinding(I, 'isElectronChatWindow')()) return;
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return;
        }
        var tier = detail && detail.tier;
        var activeTier = tier === I.IDLE_DOCK_TIER_CAT2 || tier === I.IDLE_DOCK_TIER_CAT3;
        if (detail && detail.visible && activeTier && detail.screenRect) {
            if (!requireBinding(I, 'hasElectronIdleDockPendingOrActive')()) {
                enterElectronIdleDock(detail.screenRect);
            }
            return;
        }
        if (!requireBinding(I, 'hasElectronIdleDockPendingOrActive')()) {
            // The cat woke up on its own earlier and the window stayed collapsed.
            // Only the return ball going away (the user brought her back) reopens it.
            if (I.electronIdleDockParkedRestoreBounds && detail && !detail.visible &&
                !shouldIgnoreElectronIdleDockTransientDragHide(detail) &&
                !shouldIgnoreElectronIdleDockInactiveViewportResize(detail, activeTier)) {
                requireBinding(I, 'exitElectronIdleDock')({});
            }
            return;
        }
        if (detail && detail.reason === 'cat-sleep-wake-demotion') {
            // Waking up is not the user coming back: leave the yarn ball collapsed
            // where it is, and keep the reopen for the real return.
            requireBinding(I, 'exitElectronIdleDock')({
                preserveCurrentPosition: true,
                parkRestoreForReturn: true,
            });
            return;
        }
        // Pet 在把 return-ball 交给原生拖动窗口时会暂时把 DOM 容器设为不可见；
        // 这是拖动中的中间帧，不是 idle-dock 退出信号，不能在这里恢复旧 bounds。
        if (shouldIgnoreElectronIdleDockTransientDragHide(detail)) {
            return;
        }
        if (shouldIgnoreElectronIdleDockInactiveViewportResize(detail, activeTier)) {
            return;
        }
        // CAT2 拖动结束会先降级成 CAT1；此时 activeTier 已为 false。是否保留落点
        // 必须由终止事件语义决定，不能再依赖降级后的最终 tier。
        var shouldPreserveCurrentPosition = detail && !!detail.screenRect && (
            detail.reason === 'return-ball-drag-demotion'
            || detail.reason === 'return-ball-drag-end'
        );
        requireBinding(I, 'exitElectronIdleDock')({
            preserveCurrentPosition: shouldPreserveCurrentPosition,
            preserveScreenRect: shouldPreserveCurrentPosition ? detail.screenRect : null,
        });
    }

    // Enter idle-dock: minimize if needed, then position next to return-ball.
    // Enters through chatSurfaceMode so compact/full/minimized state stays in sync.
    I.enterIdleDock = function enterIdleDock() {
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return;
        }
        if (typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive()) return;
        if (requireBinding(I, 'isElectronChatWindow')()) return;
        // full 完全避开 idle-dock：CAT2/CAT3 视觉层级不应把展开的 full 窗口自动
        // 最小化成球。这个检查必须在触发最小化之前，而不只在算 dock 位置时
        // （getIdleDockTarget 的 isLegacyFullMinimizedBall 守卫只能阻止 dock 定位，
        // 阻止不了 setChatSurfaceMode('minimized') 本身）。
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'full' || isLegacyFullMinimizedBall()) return;
        // setChatSurfaceMode would reject this minimize, but the fallback below
        // would still force the shell into its minimized look.
        if (!isSurfaceMinimized() && (I.shellStateMachine && typeof I.shellStateMachine.canOwnerCollapse === 'function'
            ? !I.shellStateMachine.canOwnerCollapse('idle-dock')
            : isAudioMessageActive())) return;

        var parkedRestore = I.idleDockParkedRestore;
        I.idleDockParkedRestore = null;
        if (isSurfaceMinimized()) {
            // Already minimized — save current position and dock immediately.
            var shell = requireBinding(I, 'getShell')();
            if (shell) {
                var rect = shell.getBoundingClientRect();
                I.idleDockSavedPosition = { left: rect.left, top: rect.top };
            }
            I.idleDockActive = true;
            // Still minimized from an earlier idle-dock the cat woke out of on its
            // own: this dock inherits the duty to reopen the chat on return.
            I.idleDockTriggeredMinimize = !!parkedRestore;
            if (parkedRestore && parkedRestore.position) {
                I.idleDockSavedPosition = parkedRestore.position;
            }
            applyIdleDockPosition();
        } else {
            // Not minimized — trigger normal minimize, observe for completion.
            I.idleDockTriggeredMinimize = true;
            stopIdleDockMinimizeObserver();
            const shell = requireBinding(I, 'getShell')();
            if (!shell) return;

            var observer = new MutationObserver(function () {
                if (I.idleDockMinimizeObserver !== observer) return;
                if (shell.classList.contains('is-minimized') && !shell.classList.contains('is-collapsing')) {
                    finishIdleDockMinimize(shell);
                }
            });
            I.idleDockMinimizeObserver = observer;
            I.idleDockMinimizeObserver.observe(shell, { attributes: true, attributeFilter: ['class'] });

            requireHostFields(I, 'setChatSurfaceMode');
            I.setChatSurfaceMode('minimized', { owner: 'idle-dock' });
            scheduleIdleDockMinimizeFallback(shell);
        }
    }

    // Exit idle-dock: restore position and un-minimize if idle-dock triggered it.
    I.exitIdleDock = function exitIdleDock(options: any) {
        if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
            requireBinding(I, 'suspendIdleDockForPlayground')();
            return;
        }
        var preserveCurrentPosition = !!(options && options.preserveCurrentPosition);
        var parkRestoreForReturn = !!(options && options.parkRestoreForReturn);
        var parkedRestore = I.idleDockParkedRestore;
        var wasActive = I.idleDockActive;
        var triggered = I.idleDockTriggeredMinimize;
        var wasTransitioning = I.isMinimizeTransitioning;
        var saved = I.idleDockSavedPosition;
        var shell = requireBinding(I, 'getShell')();

        requireBinding(I, 'clearIdleDockState')();
        // A wake-up only ever hands the reopen on: it keeps the one already owed
        // here, and takes over an active dock's duty further down.
        I.idleDockParkedRestore = parkRestoreForReturn && !wasActive ? parkedRestore : null;

        if (!wasActive && parkedRestore) {
            // The cat already woke up and left the chat minimized; this is the
            // return it was waiting for.
            if (!preserveCurrentPosition && isSurfaceMinimized()) {
                if (shell && parkedRestore.position) {
                    shell.style.left = parkedRestore.position.left + 'px';
                    shell.style.top = parkedRestore.position.top + 'px';
                }
                requireHostFields(I, 'setChatSurfaceMode');
                I.setChatSurfaceMode(requireBinding(I, 'coerceChatSurfaceModeForHost')(I.lastRestorableChatSurfaceMode));
            }
            return;
        }

        if (shell) {
            shell.classList.remove('is-idle-docked');
            if (wasActive && saved && !preserveCurrentPosition) {
                shell.style.left = saved.left + 'px';
                shell.style.top = saved.top + 'px';
            }
        }

        if (triggered && !wasActive && wasTransitioning) {
            cancelActiveAnimation();
            shellMinimizedApplied = false;
            if (shell) {
                shell.classList.remove('is-minimized', 'is-collapsing', 'is-idle-docked');
                shell.style.transform = 'none';
                if (I.savedShellSize) {
                    if (I.savedShellSize.width) shell.style.width = I.savedShellSize.width;
                    if (I.savedShellSize.height) shell.style.height = I.savedShellSize.height;
                }
                if (I.savedShellPosition) {
                    shell.style.left = I.savedShellPosition.left + 'px';
                    shell.style.top = I.savedShellPosition.top + 'px';
                }
            }
            I.savedShellSize = null;
            I.savedShellPosition = null;
            commitSurfaceMode(requireBinding(I, 'coerceChatSurfaceModeForHost')(I.lastRestorableChatSurfaceMode), {
                source: 'idle-dock-cancel',
                preserveRestorable: true
            });
            requireBinding(I, 'renderWindow')();
            syncMinimizeUI();
            requireBinding(I, 'syncChatSurfaceModeUI')();
            return;
        }

        if (wasActive && triggered && isSurfaceMinimized() && preserveCurrentPosition) {
            if (parkRestoreForReturn) {
                I.idleDockParkedRestore = { position: saved || null };
            }
            requireBinding(I, 'syncChatSurfaceModeUI')();
            return;
        }

        if (wasActive && triggered && isSurfaceMinimized()) {
            requireHostFields(I, 'setChatSurfaceMode');
            I.setChatSurfaceMode(requireBinding(I, 'coerceChatSurfaceModeForHost')(I.lastRestorableChatSurfaceMode));
        }
    }

    // ── End idle-dock ────────────────────────────────────────────

    function getCompactMinimizeBallTargetRect() {
        requireHostFields(I, 'MINIMIZED_SIZE');
        var root = requireBinding(I, 'getRoot')();
        if (!root || typeof root.querySelector !== 'function') return null;
        var button = root.querySelector('.compact-chat-minimize-ball');
        if (!button || typeof button.getBoundingClientRect !== 'function') return null;
        var buttonRect = requireBinding(I, 'normalizeCompactDomRect')(button.getBoundingClientRect());
        if (!buttonRect) return null;
        return {
            width: I.MINIMIZED_SIZE,
            height: I.MINIMIZED_SIZE,
            left: buttonRect.left + buttonRect.width / 2 - I.MINIMIZED_SIZE / 2,
            top: buttonRect.top + buttonRect.height / 2 - I.MINIMIZED_SIZE / 2
        };
    }

    // 聊天藏着时也可能被收成球（游戏自动收起），这时整层不参与排版，量不到按钮。
    // 在同一个任务里放开、量完、藏回去，中间不会画出来。
    function measureCompactMinimizeBallTargetRect() {
        var overlay = requireBinding(I, 'getOverlay')();
        if (!overlay || !overlay.hidden) return getCompactMinimizeBallTargetRect();
        overlay.hidden = false;
        try {
            return getCompactMinimizeBallTargetRect();
        } finally {
            overlay.hidden = true;
        }
    }

    I.rememberCompactMinimizeBallTargetAnchor = function rememberCompactMinimizeBallTargetAnchor() {
        I.compactMinimizeBallTargetAnchor = null;
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'compact') return null;
        I.compactMinimizeBallTargetAnchor = getCompactMinimizeBallTargetRect();
        return I.compactMinimizeBallTargetAnchor;
    }

    function consumeCompactMinimizeBallTargetAnchor() {
        var targetRect = requireBinding(I, 'normalizeCompactDomRect')(I.compactMinimizeBallTargetAnchor);
        I.compactMinimizeBallTargetAnchor = null;
        return targetRect;
    }

    function getMinimizedTargetFromCompactAnchor(anchorRect: any) {
        requireHostFields(I, 'MINIMIZED_SIZE');
        anchorRect = requireBinding(I, 'normalizeCompactDomRect')(anchorRect);
        if (!anchorRect) return null;
        return {
            width: I.MINIMIZED_SIZE,
            height: I.MINIMIZED_SIZE,
            left: Math.max(
                0,
                Math.min(
                    Math.round(anchorRect.left),
                    window.innerWidth - I.MINIMIZED_SIZE
                )
            ),
            top: Math.max(
                0,
                Math.min(
                    Math.round(anchorRect.top),
                    window.innerHeight - I.MINIMIZED_SIZE
                )
            )
        };
    }

    // 返回最小化后 shell 应达到的像素几何。
    // compact 折叠时，优先锚定到 React frame 内的毛线球按钮中心；React 在切到 minimized
    // 后会卸载 compact surface，所以点击入口要先记录 target rect。拿不到 target rect 时才退回
    // shell 左下角 fallback。
    function getMinimizedTarget(rect: any) {
        // 同窗页面重载后按状态直接画球：落点由 openWindow 指定（视图正中）。
        requireHostFields(I, 'MINIMIZED_SIZE');
        var sameWindowTarget = I.sameWindowMinimizedTargetOverride;
        I.sameWindowMinimizedTargetOverride = null;
        if (sameWindowTarget) return sameWindowTarget;
        var compactTarget = isLegacyFullMinimizedBall()
            ? null
            : getMinimizedTargetFromCompactAnchor(consumeCompactMinimizeBallTargetAnchor());
        if (compactTarget) return compactTarget;

        // Fallback: collapse to the surface's own bottom-left corner. This keeps
        // legacy full behavior and covers compact cases where the inline yarn
        // icon was not measurable.
        return {
            width: I.MINIMIZED_SIZE,
            height: I.MINIMIZED_SIZE,
            left: Math.max(0, Math.min(rect.left, window.innerWidth - I.MINIMIZED_SIZE)),
            top: Math.max(0, Math.min(rect.bottom - I.MINIMIZED_SIZE, window.innerHeight - I.MINIMIZED_SIZE))
        };
    }

    function getExpandedTargetFromSavedState() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return null;
        if (requireBinding(I, 'isMobileWidth')()) return null;

        var width = I.savedShellSize ? parseFloat(I.savedShellSize.width) : NaN;
        var height = I.savedShellSize ? parseFloat(I.savedShellSize.height) : NaN;
        if (!Number.isFinite(width) || width <= 0 || !Number.isFinite(height) || height <= 0) {
            var rect = shell.getBoundingClientRect();
            width = rect.width;
            height = rect.height;
        }

        if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact') {
            var compactTarget = requireBinding(I, 'getCompactSurfaceTarget')();
            if (compactTarget) {
                return {
                    width: width,
                    height: height,
                    left: compactTarget.left,
                    top: compactTarget.top
                };
            }
        }

        if (isLegacyFullMinimizedBall()) {
            // Legacy full expands FROM the ball: the orb may have been dragged
            // while minimized, so the inline expand logic recomputes the dialog
            // from ballLeft/ballBottom (球的左下角 = 对话框的左下角). Opt out of any
            // saved-window-position pin here by returning null. (#1506 三态重构前的
            // 老 full 行为。) Window-position memory across refresh is handled
            // separately by restoreFullPosition() on open.
            return null;
        }

        var expandedTargetPosition = I.savedExpandedShellPosition
            || requireBinding(I, 'getStoredPosition')()
            || (I.savedShellPosition
                ? {
                    left: I.savedShellPosition.left,
                    top: I.savedShellPosition.top
                }
                : null);

        return {
            width: width,
            height: height,
            left: expandedTargetPosition ? expandedTargetPosition.left : 0,
            top: expandedTargetPosition ? expandedTargetPosition.top : 0
        };
    }

    function cancelActiveAnimation() {
        if (activeAnimationCleanup) {
            activeAnimationCleanup();
            activeAnimationCleanup = null;
        }
        I.isMinimizeTransitioning = false;
        // 取消进行中的折叠/展开时一并清掉挂起的「按下挤压→瞬时折叠」延时（closeWindow
        // 也走这里），避免该回调在窗口关闭/重开后幽灵触发 setChatSurfaceMode('minimized')。
        requireBinding(I, 'clearCompactMinimizePressTimer')();
        I.pendingChatSurfaceMode = null;
        pendingMinimizedSurfaceCommit = null;
    }

    // 最小化球皮肤跟随可恢复形态；紧凑 Electron 宿主会把历史 full 规整回 compact。
    function isLegacyFullMinimizedBall() {
        return requireBinding(I, 'coerceChatSurfaceModeForHost')(I.lastRestorableChatSurfaceMode) === 'full';
    }

    I.applyMinimizedBallSkin = function applyMinimizedBallSkin(ballIcon: any) {
        var legacyFull = isLegacyFullMinimizedBall();
        if (ballIcon) {
            if (I.idleCatPlaygroundYarnSkinActive) {
                ballIcon.src = I.CHAT_MINIMIZED_BALL_PLAYGROUND_ICON_SRC;
                ballIcon.srcset = '';
            } else {
                ballIcon.src = legacyFull
                    ? I.CHAT_MINIMIZED_BALL_LEGACY_FULL_ICON_SRC
                    : I.CHAT_MINIMIZED_BALL_ICON_SRC;
                ballIcon.srcset = legacyFull ? '' : I.CHAT_MINIMIZED_BALL_ICON_SRCSET;
            }
        }
        var shell = requireBinding(I, 'getShell')();
        if (shell) {
            // Glow only renders together with .is-minimized (see
            // full-chat-minimize.css); harmless while full is expanded.
            shell.classList.toggle('is-legacy-full-ball', legacyFull);
            // yarn: body + vector tail (chat-yarn-ball.css); playground: centred tail-less ball the physics turns.
            shell.setAttribute('data-neko-yarn-skin', legacyFull ? 'legacy'
                : (I.idleCatPlaygroundYarnSkinActive ? 'playground' : 'yarn'));
        }
        if (typeof I.syncMinimizedYarnBall === 'function') I.syncMinimizedYarnBall();
    }

    function ensureMinimizedBallIcon() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return null;
        let icon = shell.querySelector<HTMLImageElement>('.react-chat-minimized-icon');
        if (!icon) {
            requireHostFields(I, 'CHAT_MINIMIZED_BALL_PLAYGROUND_ICON_SRC', 'CHAT_MINIMIZED_BALL_LEGACY_FULL_ICON_SRC',
                'CHAT_MINIMIZED_BALL_ICON_SRC', 'CHAT_MINIMIZED_BALL_ICON_SRCSET');
            const image: HTMLImageElement = document.createElement('img');
            icon = image;
            icon.className = 'react-chat-minimized-icon';
            var legacyFullIcon = isLegacyFullMinimizedBall();
            icon.src = I.idleCatPlaygroundYarnSkinActive
                ? I.CHAT_MINIMIZED_BALL_PLAYGROUND_ICON_SRC
                : (legacyFullIcon
                    ? I.CHAT_MINIMIZED_BALL_LEGACY_FULL_ICON_SRC
                    : I.CHAT_MINIMIZED_BALL_ICON_SRC);
            icon.srcset = I.idleCatPlaygroundYarnSkinActive || legacyFullIcon
                ? '' : I.CHAT_MINIMIZED_BALL_ICON_SRCSET;
            icon.alt = '';
            icon.draggable = false;
            var handle = requireBinding(I, 'getHeader')();
            if (handle) {
                handle.appendChild(icon);
            } else {
                shell.appendChild(icon);
            }
        }
        if (typeof I.ensureMinimizedYarnParts === 'function') I.ensureMinimizedYarnParts(icon);
        return icon;
    }

    // ── 喵能力毛线球 14px 4 色单字符角标聚合器（决策 2A/2B/3A）──────────
    // 聚合 agent_task_update（含 task.sub_questions.length）与 React 上报的 onNekoPowerAskWaitingChange，
    // 按严格单优先级 P1(waiting #E8962A) > P2(failed #DC3545) > P3(running #2A7BC4) > P4(done #1FA866)
    // 计算唯一 mode、唯一单字符 badge_text、counts 与 tasks_preview[<=3]；
    // 派发 react-chat-window:nekopower-ask-waiting-change 保持顶层 waiting / label 向后兼容旧桌面壳。
    I.nekoPowerAskWaiting = false;
    var NEKOPOWER_ASK_BADGE_CLASS = 'react-chat-minimized-ask-badge';
    var BALL_RECENT_DONE_TTL_MS = 30000;
    var BALL_PREVIEW_MAX_ITEMS = 3;
    var ballTrackedTasks: any = [];
    var ballReadFailedKeys = Object.create(null);
    var ballClearedDoneKeys = Object.create(null);
    var ballRecentDoneTimes = Object.create(null);
    var ballRecentDoneTimer: any = null;
    var lastDispatchedBallBadgeSignature = '';
    var lastNotifiedPreviewSignature = '';

    function interpolateBadgeText(template: any, vars: any) {
        var result = String(template || '');
        Object.keys(vars || {}).forEach(function (name) {
            result = result
                .split('{{' + name + '}}').join(String(vars[name]))
                .split('{' + name + '}').join(String(vars[name]));
        });
        return result;
    }

    function nekoPowerAskWaitingLabel() {
        return requireBinding(I, 'getI18nText')('chat.nekoPowerAskWaitingBadge', '喵能力在等你回话');
    }

    function truncateBadgeLine(raw: any, maxLen: any) {
        if (typeof raw !== 'string') return '';
        var clean = raw.replace(/\s+/g, ' ').trim();
        if (!clean) return '';
        return clean.length > maxLen ? clean.slice(0, maxLen - 1) + '…' : clean;
    }

    function resolvePreviewDetailRef(task: any, subItem: any) {
        var target = subItem || task;
        if (!target || typeof target !== 'object') return null;
        if (target.commission_ref && typeof target.commission_ref === 'object' && target.commission_ref.page) {
            return target.commission_ref;
        }
        var id = target.id != null ? String(target.id).trim() : '';
        if (!id) return null;
        if (subItem) {
            var subQ = subItem.question && typeof subItem.question === 'object' ? subItem.question : null;
            return {
                page: 'commission',
                commission: id,
                tab: (subQ && (subQ.plan_approval === true || Boolean(subQ.plan_text))) ? 'plan' : 'overview'
            };
        }
        var rawType = task.type || task.source || '';
        if (rawType !== 'task_agent' && !task.familiar && !task.has_plan && !task.has_artifacts) {
            return null;
        }
        var ref: Record<string, any> = {
            page: 'commission',
            commission: id,
            tab: (task.has_plan === true || (task.question && task.question.plan_approval === true)) ? 'plan' : 'overview'
        };
        if (task.familiar && typeof task.familiar.session_id === 'string' && task.familiar.session_id.trim()) {
            ref.familiar = task.familiar.session_id.trim();
        }
        return ref;
    }

    function resolvePreviewFamiliarTitle(task: any, subItem: any) {
        if (subItem) {
            var subName = typeof subItem.name === 'string' ? subItem.name.trim() : '';
            if (subName) return truncateBadgeLine(subName, 24);
        }
        if (task && task.familiar && typeof task.familiar === 'object') {
            var famTitle = typeof task.familiar.title === 'string' ? task.familiar.title.trim() : '';
            if (famTitle) return truncateBadgeLine(famTitle, 24);
            var preset = typeof task.familiar.preset === 'string' ? task.familiar.preset.trim() : '';
            if (preset && /^[a-z_]+$/.test(preset)) {
                var roleLabel = requireBinding(I, 'getI18nText')('agent.taskHud.roles.' + preset, '');
                if (roleLabel) return truncateBadgeLine(roleLabel, 24);
            }
        }
        var rawType = (task && (task.type || task.source)) || '';
        if (rawType === 'user_plugin' || rawType === 'plugin_direct') {
            var params = task.params || {};
            return truncateBadgeLine(params.plugin_name || params.plugin_id || requireBinding(I, 'getI18nText')('agent.taskHud.typeUserPlugin', '用户插件'), 24);
        }
        return truncateBadgeLine(requireBinding(I, 'getI18nText')('agent.taskHud.typeTaskAgent', '使魔'), 24);
    }

    function resolveTaskOutcomeBrief(task: any) {
        if (!task || typeof task !== 'object') return '';
        if (window.AgentHUD && typeof window.AgentHUD._resolveTaskOutcomeText === 'function') {
            var resolved = window.AgentHUD._resolveTaskOutcomeText(task);
            if (resolved && resolved.text) return resolved.text;
        }
        var rawBrief = typeof task.outcome_brief === 'string' ? task.outcome_brief.trim() : '';
        if (task.ui_notice && typeof task.ui_notice === 'object') {
            var hadPrefix = Boolean(
                task.ui_notice.has_prefix === true
                || (typeof task.ui_notice.prefix_text === 'string' && task.ui_notice.prefix_text.trim())
            );
            var rendered = '';
            if (window.AgentHUD && typeof window.AgentHUD._renderUiNotice === 'function') {
                rendered = window.AgentHUD._renderUiNotice(task.ui_notice, { excludePrefix: true });
            } else if (typeof window.translateUiNotice === 'function') {
                try {
                    var arg = Object.prototype.hasOwnProperty.call(task.ui_notice, 'prefix_text')
                        ? Object.assign({}, task.ui_notice, { prefix_text: '' })
                        : task.ui_notice;
                    var ext = window.translateUiNotice(arg);
                    if (typeof ext === 'string' && ext.trim()) rendered = ext.trim();
                } catch (_) { /* fall through */ }
            }
            if (rendered) {
                var isFailureLike = task.status === 'failed' || task.status === 'blocked';
                if (!hadPrefix || isFailureLike) return rendered;
                return rawBrief || rendered;
            }
        }
        return rawBrief;
    }

    function extractQuestionPreviewLine(question: any) {
        if (!question || typeof question !== 'object') return '';
        if (window.NekoPowerAsk && typeof window.NekoPowerAsk.view === 'function') {
            try {
                var shown = window.NekoPowerAsk.view(question);
                if (shown.planApproval && shown.planSummary) return truncateBadgeLine(shown.planSummary, 60);
                if (shown.line) return truncateBadgeLine(shown.line, 60);
            } catch (_) { /* fall through */ }
        }
        return truncateBadgeLine(question.line || question.question || question.plan_summary || '', 60);
    }

    function readActiveCharacterFilter() {
        return (window.lanlan_config && typeof window.lanlan_config.lanlan_name === 'string')
            ? window.lanlan_config.lanlan_name.trim()
            : '';
    }

    function failKeyOf(task: any) {
        return String(task.id || '') + ':' + String(task.terminal_at || task.end_time || task.status || '');
    }

    function doneKeyOf(task: any) {
        return String(task.id || '') + ':' + String(task.terminal_at || task.end_time || 'completed');
    }

    function terminalSeenKeyOf(task: any) {
        if (!task || typeof task !== 'object' || !task.id) return '';
        if (task.status === 'failed' || task.status === 'blocked') {
            return 'fail:' + failKeyOf(task);
        }
        if (task.status === 'completed') {
            return 'done:' + doneKeyOf(task);
        }
        return '';
    }

    function attachTerminalSeenKey(item: any, seenKey: any) {
        if (!item || !seenKey) return item;
        try {
            Object.defineProperty(item, '_terminalSeenKey', {
                value: seenKey,
                enumerable: false,
                configurable: true
            });
        } catch (_) {
            item._terminalSeenKey = seenKey;
        }
        return item;
    }

    function scheduleRecentDoneExpiry(earliestRemainingMs: any) {
        if (ballRecentDoneTimer) {
            window.clearTimeout(ballRecentDoneTimer);
            ballRecentDoneTimer = null;
        }
        if (earliestRemainingMs > 0 && Number.isFinite(earliestRemainingMs)) {
            ballRecentDoneTimer = window.setTimeout(function () {
                ballRecentDoneTimer = null;
                refreshBallBadgeAndNotify(false);
            }, Math.max(50, earliestRemainingMs + 20));
        }
    }

    function computeBallBadgeState(nowMs?: any) {
        var now = typeof nowMs === 'number' ? nowMs : Date.now();
        var curCharacter = readActiveCharacterFilter();
        var tasks = Array.isArray(ballTrackedTasks) ? ballTrackedTasks : [];
        var waitingCount = 0;
        var failedUnreadCount = 0;
        var runningCount = 0;
        var recentDoneCount = 0;
        var earliestDoneRemaining = Infinity;
        var previewCandidates: any = [];

        tasks.forEach(function (task) {
            if (!task || typeof task !== 'object' || !task.id) return;
            if (curCharacter && task.lanlan_name && task.lanlan_name !== curCharacter) return;
            var status = String(task.status || '');
            var params = task.params && typeof task.params === 'object' ? task.params : {};
            var taskTitle = truncateBadgeLine(params.description || params.instruction || task.title || '', 40);
            var famTitle = resolvePreviewFamiliarTitle(task, null);
            var underWay = status === 'running' || status === 'queued' || status === 'waiting_user';

            if (status === 'waiting_user') {
                waitingCount += 1;
                previewCandidates.push({
                    priority: 0,
                    item: {
                        id: String(task.id),
                        status: 'waiting_user',
                        familiar_title: famTitle,
                        title: taskTitle || famTitle,
                        line: extractQuestionPreviewLine(task.question) || truncateBadgeLine(task.doing || '', 60),
                        detail_ref: resolvePreviewDetailRef(task, null)
                    }
                });
            } else if (status === 'failed' || status === 'blocked') {
                var fKey = failKeyOf(task);
                var isFailedUnread = !ballReadFailedKeys[fKey];
                if (isFailedUnread) {
                    failedUnreadCount += 1;
                }
                previewCandidates.push({
                    priority: isFailedUnread ? 1 : 4,
                    item: attachTerminalSeenKey({
                        id: String(task.id),
                        status: status,
                        familiar_title: famTitle,
                        title: taskTitle || famTitle,
                        line: truncateBadgeLine(resolveTaskOutcomeBrief(task) || task.error || task.reason || '', 60),
                        detail_ref: resolvePreviewDetailRef(task, null)
                    }, 'fail:' + fKey)
                });
            } else if (status === 'running' || status === 'queued') {
                runningCount += 1;
                previewCandidates.push({
                    priority: 2,
                    item: {
                        id: String(task.id),
                        status: status,
                        familiar_title: famTitle,
                        title: taskTitle || famTitle,
                        line: truncateBadgeLine(task.doing || '', 60),
                        detail_ref: resolvePreviewDetailRef(task, null)
                    }
                });
            } else if (status === 'completed') {
                var dKey = doneKeyOf(task);
                if (!ballClearedDoneKeys[dKey]) {
                    var recorded = ballRecentDoneTimes[dKey];
                    if (typeof recorded !== 'number') {
                        recorded = Number(task.terminal_at) || now;
                        ballRecentDoneTimes[dKey] = recorded;
                    }
                    var remaining = BALL_RECENT_DONE_TTL_MS - (now - recorded);
                    if (remaining > 0) {
                        recentDoneCount += 1;
                        if (remaining < earliestDoneRemaining) earliestDoneRemaining = remaining;
                        previewCandidates.push({
                            priority: 3,
                            item: attachTerminalSeenKey({
                                id: String(task.id),
                                status: 'completed',
                                familiar_title: famTitle,
                                title: taskTitle || famTitle,
                                line: truncateBadgeLine(resolveTaskOutcomeBrief(task) || '', 60),
                                detail_ref: resolvePreviewDetailRef(task, null)
                            }, 'done:' + dKey)
                        });
                    }
                }
            }

            if (underWay && Array.isArray(task.sub_questions)) {
                task.sub_questions.forEach(function (sub: any) {
                    if (!sub || typeof sub !== 'object' || !sub.id || !sub.question || typeof sub.question !== 'object') return;
                    waitingCount += 1;
                    var subFam = resolvePreviewFamiliarTitle(task, sub);
                    var subTitle = truncateBadgeLine(sub.title || sub.name || taskTitle || subFam, 40);
                    previewCandidates.push({
                        priority: 0,
                        item: {
                            id: String(sub.id),
                            status: 'waiting_user',
                            familiar_title: subFam,
                            title: subTitle,
                            line: extractQuestionPreviewLine(sub.question),
                            detail_ref: resolvePreviewDetailRef(task, sub)
                        }
                    });
                });
            }
        });

        var hasTaskSignals = waitingCount > 0 || failedUnreadCount > 0 || runningCount > 0 || recentDoneCount > 0;
        if (waitingCount === 0 && I.nekoPowerAskWaiting === true) {
            waitingCount = 1;
        }

        scheduleRecentDoneExpiry(recentDoneCount > 0 ? earliestDoneRemaining : 0);

        var mode = 'none';
        var badgeText = '';
        if (waitingCount > 0) {
            mode = 'waiting';
            badgeText = waitingCount >= 10 ? '+' : String(waitingCount);
        } else if (failedUnreadCount > 0) {
            mode = 'failed';
            badgeText = '!';
        } else if (runningCount > 0) {
            mode = 'running';
            badgeText = runningCount >= 10 ? '+' : String(runningCount);
        } else if (recentDoneCount > 0) {
            mode = 'done';
            badgeText = '✓';
        }

        previewCandidates.sort(function (a: any, b: any) { return a.priority - b.priority; });
        var tasksPreview = previewCandidates.slice(0, BALL_PREVIEW_MAX_ITEMS).map(function (entry: any) { return entry.item; });

        var label = '';
        if (mode !== 'none') {
            if (!hasTaskSignals && I.nekoPowerAskWaiting === true) {
                label = nekoPowerAskWaitingLabel();
            } else {
                var parts = [];
                if (waitingCount > 0) {
                    parts.push(interpolateBadgeText(
                        requireBinding(I, 'getI18nText')('chat.ballBadgeWaitingCount', '{{count}} 件等你回话'),
                        { count: waitingCount }
                    ));
                }
                if (failedUnreadCount > 0) {
                    parts.push(interpolateBadgeText(
                        requireBinding(I, 'getI18nText')('chat.ballBadgeFailedCount', '{{count}} 件执行出错'),
                        { count: failedUnreadCount }
                    ));
                }
                if (runningCount > 0) {
                    parts.push(interpolateBadgeText(
                        requireBinding(I, 'getI18nText')('chat.ballBadgeRunningCount', '{{count}} 只使魔进行中'),
                        { count: runningCount }
                    ));
                }
                if (recentDoneCount > 0) {
                    parts.push(interpolateBadgeText(
                        requireBinding(I, 'getI18nText')('chat.ballBadgeDoneCount', '{{count}} 件任务已完成'),
                        { count: recentDoneCount }
                    ));
                }
                var sep = requireBinding(I, 'getI18nText')('chat.ballBadgeSeparator', '，');
                label = parts.join(sep);
            }
        }

        return {
            waiting: waitingCount > 0,
            label: label,
            mode: mode,
            badge_text: badgeText,
            counts: {
                waiting: waitingCount,
                failed_unread: failedUnreadCount,
                running: runningCount,
                recent_done: recentDoneCount
            },
            tasks_preview: tasksPreview
        };
    }

    function ensureNekoPowerAskBadge(shell: any) {
        var badge = shell.querySelector('.' + NEKOPOWER_ASK_BADGE_CLASS);
        if (badge) return badge;
        badge = document.createElement('span');
        badge.className = NEKOPOWER_ASK_BADGE_CLASS;
        badge.setAttribute('aria-hidden', 'true');
        var handle = requireBinding(I, 'getHeader')();
        (handle || shell).appendChild(badge);
        return badge;
    }

    // 小球头顶的记号：和任务悬浮窗定稿的头顶记号同一套（static/agent-hud/agent-hud-view.js 的 MARKS、
    // static/css/agent-task-hud.css 的 .nkh-mark）。等你回话 = 点亮的问号，出错 = 淡红圈里的感叹号，
    // 办完 = 点亮的圆里一个猫爪；在办的使魔不挂记号（悬浮窗里也不挂）。几件事、什么事写在预览气泡最上面，
    // 记号本身不再弹悬停提示（以前那条提示会压在气泡上）。桌面壳的小球照旧收 badge_text。
    var BALL_MARK_OF_MODE: Record<string, string> = { waiting: 'ask', failed: 'failed', done: 'done' };
    // 问号、感叹号走图标登记表（question、exclaim：不带圈的字形，圈和底色是记号自己的）；
    // 有底色的小记号里线要粗，加 nk-icon--bold。办完的猫爪由样式表画
    var BALL_MARK_ICON: Record<string, string> = { ask: 'question', failed: 'exclaim' };
    function fillBallMark(badge: any, kind: string) {
        badge.innerHTML = '';
        var name = BALL_MARK_ICON[kind];
        if (name && window.NekoIcons && typeof window.NekoIcons.create === 'function') {
            badge.appendChild(window.NekoIcons.create(name, { className: 'nk-icon--bold' }));
        }
    }

    function applyBallBadgeDom(state: any) {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;
        var kind = BALL_MARK_OF_MODE[state.mode] || '';
        if (state.mode !== 'none') {
            var badge = ensureNekoPowerAskBadge(shell);
            // 记号里该有图标却还空着的也重画：图标登记表可能比这段脚本晚加载（chat.html 里就是），
            // 那时只写上了 data-kind、没画出字形；不补这一条，同一种状态之后的刷新都会被跳过，记号一直是空圈
            if (badge.getAttribute('data-kind') !== kind || (BALL_MARK_ICON[kind] && !badge.firstElementChild)) {
                badge.setAttribute('data-kind', kind);
                fillBallMark(badge, kind);
            }
            shell.setAttribute('data-neko-ball-badge-mode', state.mode);
        } else {
            shell.removeAttribute('data-neko-ball-badge-mode');
            var existingBadge = shell.querySelector('.' + NEKOPOWER_ASK_BADGE_CLASS);
            if (existingBadge) {
                existingBadge.setAttribute('data-kind', '');
                existingBadge.innerHTML = '';
            }
        }
        if (state.waiting) {
            shell.setAttribute('data-nekopower-ask-waiting', 'true');
        } else {
            shell.removeAttribute('data-nekopower-ask-waiting');
        }
    }

    function markBallBadgeSeenInternal(seenTerminalKeys?: any) {
        var mutated = false;
        var curCharacter = readActiveCharacterFilter();
        var allowedKeys: any = null;
        if (Array.isArray(seenTerminalKeys)) {
            allowedKeys = Object.create(null);
            seenTerminalKeys.forEach(function (key) {
                if (typeof key === 'string' && key) allowedKeys[key] = true;
            });
        }
        (Array.isArray(ballTrackedTasks) ? ballTrackedTasks : []).forEach(function (task) {
            if (!task || typeof task !== 'object' || !task.id) return;
            if (curCharacter && task.lanlan_name && task.lanlan_name !== curCharacter) return;
            var seenKey = terminalSeenKeyOf(task);
            if (!seenKey) return;
            if (allowedKeys && !allowedKeys[seenKey]) return;
            if (task.status === 'failed' || task.status === 'blocked') {
                var fKey = failKeyOf(task);
                if (!ballReadFailedKeys[fKey]) {
                    ballReadFailedKeys[fKey] = true;
                    mutated = true;
                }
            } else if (task.status === 'completed') {
                var dKey = doneKeyOf(task);
                if (!ballClearedDoneKeys[dKey]) {
                    ballClearedDoneKeys[dKey] = true;
                    delete ballRecentDoneTimes[dKey];
                    mutated = true;
                }
            }
        });
        return mutated;
    }

    function refreshBallBadgeAndNotify(forceEmit: any) {
        var state = computeBallBadgeState();
        I.ballBadgeState = state;
        applyBallBadgeDom(state);
        var signature = JSON.stringify(state);
        var changed = signature !== lastDispatchedBallBadgeSignature;
        if (forceEmit || changed) {
            if (lastDispatchedBallBadgeSignature || state.mode !== 'none' || forceEmit) {
                lastDispatchedBallBadgeSignature = signature;
                requireBinding(I, 'dispatchHostEvent')('nekopower-ask-waiting-change', state);
            }
        }
        syncPreviewIfItsTasksChanged();
    }

    // 气泡里的使魔动态变了就让预览跟着刷新（比的是气泡实际看到的条目，含只有「喵能力在等你回话」时补的那条）
    function syncPreviewIfItsTasksChanged() {
        var previewSig = JSON.stringify(requireBinding(I, 'getBallTasksPreview')());
        if (previewSig === lastNotifiedPreviewSignature) return;
        lastNotifiedPreviewSignature = previewSig;
        if (typeof I.syncMinimizedChatMessage === 'function') {
            I.syncMinimizedChatMessage();
        }
    }

    I.ballBadgeState = computeBallBadgeState();

    I.getBallTasksPreview = function getBallTasksPreview() {
        var state = I.ballBadgeState;
        var list = (state && Array.isArray(state.tasks_preview)) ? state.tasks_preview : [];
        // 网页上只有「喵能力在等你回话」、没有具体任务时：问号的说明写进气泡第一行（记号本身不弹提示），
        // 一条「等你回话」，带「回复」（打开聊天窗）。桌面壳的小球自己显示 label，不走这里
        if (!list.length && state && state.mode === 'waiting' && I.nekoPowerAskWaiting === true
            && usesPageBall()) {
            return [{
                id: 'nekopower-ask',
                status: 'waiting_user',
                familiar_title: '',
                title: state.label || nekoPowerAskWaitingLabel(),
                line: ''
            }];
        }
        return list;
    };

    I.markBallBadgeSeen = function markBallBadgeSeen(seenTerminalKeys: any) {
        if (markBallBadgeSeenInternal(seenTerminalKeys)) {
            refreshBallBadgeAndNotify(false);
        }
    };

    I.syncAgentTaskBadge = function syncAgentTaskBadge(tasks: any) {
        if (Array.isArray(tasks)) {
            ballTrackedTasks = tasks.slice();
        } else if (window._agentTaskMap && typeof window._agentTaskMap.values === 'function') {
            ballTrackedTasks = Array.from(window._agentTaskMap.values());
        } else {
            ballTrackedTasks = [];
        }
        refreshBallBadgeAndNotify(false);
    };

    I.syncNekoPowerAskBadge = function syncNekoPowerAskBadge() {
        if (!isSurfaceMinimized()) {
            markBallBadgeSeenInternal();
        }
        var state = computeBallBadgeState();
        I.ballBadgeState = state;
        applyBallBadgeDom(state);
        var signature = JSON.stringify(state);
        if (lastDispatchedBallBadgeSignature && signature !== lastDispatchedBallBadgeSignature) {
            lastDispatchedBallBadgeSignature = signature;
            requireBinding(I, 'dispatchHostEvent')('nekopower-ask-waiting-change', state);
        }
    };

    // 作为 React 的宿主回调（z.function 校验返回值为 void），不能有返回值。
    I.handleNekoPowerAskWaitingChange = function handleNekoPowerAskWaitingChange(waiting: any) {
        var next = waiting === true;
        var changed = next !== I.nekoPowerAskWaiting;
        I.nekoPowerAskWaiting = next;
        var state = computeBallBadgeState();
        I.ballBadgeState = state;
        applyBallBadgeDom(state);
        if (!changed) return;
        syncPreviewIfItsTasksChanged();
        var signature = JSON.stringify(state);
        if (signature !== lastDispatchedBallBadgeSignature) {
            lastDispatchedBallBadgeSignature = signature;
            requireBinding(I, 'dispatchHostEvent')('nekopower-ask-waiting-change', state);
        }
    };

    window.addEventListener('neko:agent-tasks-updated', function (event: any) {
        var detail = event && event.detail ? event.detail : null;
        requireBinding(I, 'syncAgentTaskBadge')(detail && Array.isArray(detail.tasks) ? detail.tasks : null);
    });

    // 换了界面语言：按新语言重算角标悬停文案并通知桌面壳（空闲态不发空事件）。
    window.addEventListener('localechange', function () {
        if (!I.ballBadgeState || I.ballBadgeState.mode === 'none') return;
        refreshBallBadgeAndNotify(true);
    });

    I.setCompactChatState = function setCompactChatState(nextCompactChatState: any) {
        requireHostFields(I, 'state');
        var normalized = requireBinding(I, 'normalizeCompactChatState')(nextCompactChatState);
        if (normalized === 'input' && (I.state.homeTutorialInputLocked || requireBinding(I, 'isHomeTutorialInteractionLocked')())) {
            return requireBinding(I, 'getCurrentCompactChatState')();
        }
        if (I.state.compactChatState === normalized) {
            return normalized;
        }
        I.state.compactChatState = normalized;
        requireBinding(I, 'renderWindow')();
        requireBinding(I, 'syncChatSurfaceModeUI')();
        requireBinding(I, 'dispatchHostEvent')('compact-chat-state-change', {
            state: normalized
        });
        return normalized;
    }

    function nextTutorialChatRequestId(prefix: any) {
        requireHostFields(I, 'tutorialChatRequestSeq');
        I.tutorialChatRequestSeq += 1;
        return prefix + '-' + Date.now() + '-' + I.tutorialChatRequestSeq;
    }

    function isHomeTutorialCompactOverrideActive() {
        requireHostFields(I, 'state');
        return !!(I.state.homeTutorialInputLocked || I.state.homeTutorialInteractionLocked);
    }

    I.captureHomeTutorialCompactChatState = function captureHomeTutorialCompactChatState() {
        if (I.homeTutorialCompactChatStateSnapshot === null) {
            I.homeTutorialCompactChatStateSnapshot = requireBinding(I, 'getCurrentCompactChatState')();
        }
    };

    I.restoreHomeTutorialCompactChatState = function restoreHomeTutorialCompactChatState(releaseSnapshot: any) {
        requireHostFields(I, 'state');
        if (I.homeTutorialCompactChatStateSnapshot === null) {
            return false;
        }
        I.state.compactChatState = requireBinding(I, 'normalizeCompactChatState')(I.homeTutorialCompactChatStateSnapshot);
        if (releaseSnapshot === true) {
            I.homeTutorialCompactChatStateSnapshot = null;
        }
        return true;
    };

    function restoreHomeTutorialCompactStateAfterToolClose(closingTool: any) {
        if (!isHomeTutorialCompactOverrideActive()) {
            return false;
        }
        var props = requireBinding(I, 'ensureViewProps')();
        var avatarMenuOpen = closingTool !== 'avatar-menu'
            && props.avatarToolMenuOpenRequest
            && props.avatarToolMenuOpenRequest.open === true;
        var compactDrawerOpen = closingTool !== 'compact-drawer'
            && props.compactToolDrawerOpenRequest
            && props.compactToolDrawerOpenRequest.open === true;
        if (avatarMenuOpen || compactDrawerOpen) {
            return false;
        }
        return requireBinding(I, 'restoreHomeTutorialCompactChatState')(false);
    }

    I.setAvatarToolMenuOpen = function setAvatarToolMenuOpen(open: any, reason: any) {
        requireHostFields(I, 'state');
        if (open === true && requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact') {
            if (isHomeTutorialCompactOverrideActive()) {
                requireBinding(I, 'captureHomeTutorialCompactChatState')();
            }
            I.state.compactChatState = 'input';
        } else if (open !== true) {
            restoreHomeTutorialCompactStateAfterToolClose('avatar-menu');
        }
        requireBinding(I, 'setViewProps')({
            avatarToolMenuOpenRequest: {
                id: nextTutorialChatRequestId('avatar-tool-menu'),
                open: open === true,
                reason: typeof reason === 'string' ? reason : ''
            }
        });
        return true;
    }

    I.setCompactToolDrawerOpen = function setCompactToolDrawerOpen(open: boolean, reason?: string) {
        requireHostFields(I, 'state');
        if (open === true && requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact') {
            if (isHomeTutorialCompactOverrideActive()) {
                requireBinding(I, 'captureHomeTutorialCompactChatState')();
            }
            I.state.compactChatState = 'input';
        } else if (open !== true) {
            restoreHomeTutorialCompactStateAfterToolClose('compact-drawer');
        }
        requireBinding(I, 'setViewProps')({
            compactToolDrawerOpenRequest: {
                id: nextTutorialChatRequestId('compact-tool-drawer'),
                open: open === true,
                reason: typeof reason === 'string' ? reason : ''
            }
        });
        return true;
    }

    function commitPendingMinimizedSurfaceMode() {
        if (!pendingMinimizedSurfaceCommit) return false;

        var commit = pendingMinimizedSurfaceCommit;
        pendingMinimizedSurfaceCommit = null;
        commitSurfaceMode(commit.mode, {
            source: 'commit-pending-minimized',
            owner: commit.owner,
            roundKey: commit.roundKey,
            userAction: commit.userAction,
            preserveRestorable: true
        });
        requireBinding(I, 'resetCompactChatState')();
        requireBinding(I, 'renderWindow')();
        requireBinding(I, 'syncChatSurfaceModeUI')();
        requireBinding(I, 'dispatchHostEvent')('chat-surface-mode-change', {
            mode: commit.mode,
            previousMode: commit.previousMode
        });
        return true;
    }

    // 球还画着的时候调：同窗先让桌面端把视图同步撑回原来那条的大小（球被拖过就跟着球挪，
    // 球在屏幕上的位置不变，视图原点变了由 view-shift 事件把页面元素挪回去），再把球钉在原地，
    // 条从这颗球开始放线。
    function prepareCompactExpandFromBall() {
        I.compactUnfoldFrom = null;
        if (isSameWindowHost()) {
            var sameWindowApi = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
            if (sameWindowApi && typeof sameWindowApi.prepareExpand === 'function') {
                try { sameWindowApi.prepareExpand(); } catch (_) {}
            }
        }
        if (usesPageBall() && !window.__NEKO_IS_ELECTRON_PET__
            && typeof I.pinMinimizedYarnGhost === 'function') {
            var pinnedBall = I.pinMinimizedYarnGhost();
            if (pinnedBall) {
                compactUnfoldSeq += 1;
                I.compactUnfoldFrom = { x: pinnedBall.x, y: pinnedBall.y, seq: compactUnfoldSeq };
            }
        }
    }

    I.setChatSurfaceMode = function setChatSurfaceMode(nextMode: any) {
        var options = arguments.length > 1 ? arguments[1] : null;
        var transitionOptions = options && typeof options === 'object' ? options : {};
        var normalized = requireBinding(I, 'coerceChatSurfaceModeForHost')(nextMode);
        var previousMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
        var nextMinimized = normalized === 'minimized';
        var previousMinimized = previousMode === 'minimized';

        if (I.shellStateMachine && typeof I.shellStateMachine.isAuthoritativeSnapshotDriven === 'function'
                && I.shellStateMachine.isAuthoritativeSnapshotDriven()) {
            I.shellStateMachine.requestSurfaceMode(normalized, transitionOptions);
            return previousMode;
        }

        if (nextMinimized && !previousMinimized) {
            var collapseBlocked = I.shellStateMachine && typeof I.shellStateMachine.canOwnerCollapse === 'function'
                ? !I.shellStateMachine.canOwnerCollapse(transitionOptions.owner, transitionOptions)
                : (transitionOptions.fromCompactMinimizeButton !== true && isAudioMessageActive());
            if (collapseBlocked) {
                return previousMode;
            }
        }
        var effectiveCurrentMode = (I.isMinimizeTransitioning && pendingMinimizedSurfaceCommit)
            ? pendingMinimizedSurfaceCommit.mode
            : previousMode;
        if (effectiveCurrentMode === normalized) {
            if (I.isMinimizeTransitioning) {
                I.pendingChatSurfaceMode = null;
            }
            requireBinding(I, 'syncChatSurfaceModeUI')();
            return normalized;
        }

        if (I.isMinimizeTransitioning) {
            I.pendingChatSurfaceMode = {
                mode: normalized,
                transitionOptions: transitionOptions
            };
            return previousMode;
        }
        I.pendingChatSurfaceMode = null;
        // The owed reopen only holds while the chat has stayed minimized since the
        // cat woke up. Any real surface change ends that, including a later manual
        // minimize after the chat was opened some other way (e.g. the theater).
        I.idleDockParkedRestore = null;

        // 任何真实的 surface mode 变更都取消挂起的「按下挤压→延时折叠」：否则 full→compact 之类
        // 快速跳变会让 280ms 内的陈旧折叠回调在 mode 又回到 compact 时误折叠刚恢复的表面（Codex P2，
        // 仅靠回调里 getCurrentChatSurfaceMode()==='compact' 守卫挡不住这种 hop）。timer 自身的
        // minimize 调用此时 timer 已=0，clear 为 no-op，不影响正常折叠。
        requireBinding(I, 'clearCompactMinimizePressTimer')();

        if (!previousMinimized && nextMinimized && previousMode === 'compact') {
            requireBinding(I, 'rememberCompactMinimizeBallTargetAnchor')();
        }

        if (normalized !== 'minimized') {
            I.lastRestorableChatSurfaceMode = normalized;
        } else if (previousMode !== 'minimized') {
            I.lastRestorableChatSurfaceMode = previousMode;
        }

        // 同窗：收着期间小剧场可能已经要求了输入态（setViewProps），放出条时照它来。其他时候展开都是默认态。
        var explicitDesiredCompactState = transitionOptions.desiredCompactState
            ? requireBinding(I, 'normalizeCompactChatState')(transitionOptions.desiredCompactState)
            : null;
        var requestedCompactState = explicitDesiredCompactState
            || (previousMinimized && isSameWindowHost() && requireBinding(I, 'isTheaterPresentationActive')()
                ? requireBinding(I, 'getCurrentCompactChatState')()
                : 'default');
        requireBinding(I, 'resetCompactChatState')();
        requireBinding(I, 'syncGoodbyeComposerHidden')('chat-surface-mode-change', { localOnly: true });
        requireBinding(I, 'requestGoodbyeComposerHiddenState')('chat-surface-mode-change');

        if (!previousMinimized && nextMinimized && previousMode === 'full' && !requireBinding(I, 'isElectronChatWindow')() && requireBinding(I, 'getShell')()) {
            pendingMinimizedSurfaceCommit = {
                mode: normalized,
                previousMode: previousMode,
                owner: transitionOptions.owner,
                roundKey: transitionOptions.roundKey,
                userAction: transitionOptions.userAction
            };
            setMinimized(true);
            return normalized;
        }

        pendingMinimizedSurfaceCommit = null;
        // 网页上从小球回到条：小球先钉在原地，条从这颗球开始放线（球被拖开过的话先滚回来）；
        // 条画好第一帧后回调 handleCompactUnfoldPainted 拿掉它。桌面端小球是壳的另一个窗口，不走这里。
        I.compactUnfoldFrom = null;
        var pageMinimizedBall = usesPageBall() && !window.__NEKO_IS_ELECTRON_PET__;
        if (previousMinimized && normalized === 'compact') {
            prepareCompactExpandFromBall();
        }
        commitSurfaceMode(normalized, {
            source: transitionOptions.source || 'set-chat-surface-mode',
            owner: transitionOptions.owner,
            roundKey: transitionOptions.roundKey,
            userAction: transitionOptions.userAction,
            preserveRestorable: true
        });
        requireBinding(I, 'persistChatSurfaceModePreference')(normalized);
        if (normalized === 'compact') {
            requireBinding(I, 'seedCompactSurfaceAnchorForRender')();
            if (typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive()) {
                requireBinding(I, 'setCompactChatState')('input');
            } else if (requestedCompactState !== 'default') {
                requireBinding(I, 'setCompactChatState')(requestedCompactState);
            }
        }
        requireBinding(I, 'renderWindow')();

        if (nextMinimized !== previousMinimized) {
            // compact 按钮路径已在 React surface 内完成毛线球按压与右→左擦除；这里只落到最终球态。
            // idle dock、公开 API 和 full surface 等其他入口继续走既有调用及整窗缩放路径。
            // 同窗：收起一律直接落到球（条自己的收线动画已经播过，或是程序收起；
            // 球的出现动作由 minimized-yarn-ball.js 在页面里播），不再整窗缩放。
            if (nextMinimized
                && previousMode === 'compact'
                && pageMinimizedBall
                && (transitionOptions.skipShellCollapseAnimation === true || isSameWindowHost())) {
                setMinimized(nextMinimized, { skipShellCollapseAnimation: true });
            } else if (nextMinimized && transitionOptions.desktopBallAlreadyTakenOver === true) {
                setMinimized(nextMinimized, { desktopBallAlreadyTakenOver: true });
            } else if (previousMinimized
                && normalized === 'compact'
                && pageMinimizedBall) {
                // React compact surface 自带 minimized→compact 展开擦除；Web 不再叠加 full shell
                // 的从球放大动画，否则会先按通用左下锚点向上展开、随后再回到 compact 锚点。
                setMinimized(nextMinimized, { skipShellExpandAnimation: true });
            } else {
                setMinimized(nextMinimized);
            }
        } else {
            requireBinding(I, 'syncChatSurfaceModeUI')();
        }

        requireBinding(I, 'dispatchHostEvent')('chat-surface-mode-change', {
            mode: normalized,
            previousMode: previousMode,
            desktopBallAlreadyTakenOver: transitionOptions.desktopBallAlreadyTakenOver === true
        });
        return normalized;
    }

    I._handleIdleCat1PlaygroundYarnRequest = function _handleIdleCat1PlaygroundYarnRequest(event: any) {
        // The desktop Pet already sends this request through main to the compact
        // preload, which waits for the native transition to unlock.
        var detail = event && event.detail;
        if (window.__NEKO_DESKTOP_RUNTIME__ && detail?.via === 'broadcast-channel') return;
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'minimized') return;
        if (I.isMinimizeTransitioning && I.pendingChatSurfaceMode
            && I.pendingChatSurfaceMode.mode === 'minimized'
            && I.pendingChatSurfaceMode.playgroundEntry !== true) {
            playgroundEntryMinimizeRejected = true;
            return;
        }
        playgroundEntryMinimizeRejected = false;
        requireHostFields(I, 'setChatSurfaceMode');
        I.setChatSurfaceMode('minimized');
        if (I.isMinimizeTransitioning && I.pendingChatSurfaceMode
            && I.pendingChatSurfaceMode.mode === 'minimized') {
            I.pendingChatSurfaceMode.playgroundEntry = true;
        }
    }

    I._handleIdleCat1PlaygroundYarnActivate = function _handleIdleCat1PlaygroundYarnActivate(event: any) {
        var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
        // Desktop owns this activation through the trusted Pet → main → chat
        // IPC path. The BroadcastChannel copy is still needed by Web, but if
        // it toggles the desktop renderer first the later IPC is deduped and
        // RESTORE_COMPLETE/ACK never closes the native handoff.
        if (window.__NEKO_DESKTOP_RUNTIME__ && detail.via === 'broadcast-channel') return false;
        var activationId = typeof detail.activationId === 'string' ? detail.activationId : '';
        var acknowledge = function (confirmed: any) {
            if (!activationId || window.__NEKO_DESKTOP_RUNTIME__) return;
            setTimeout(function () {
                window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-yarn-activation-ack', {
                    detail: { activationId: activationId, confirmed: confirmed === true }
                }));
            }, 0);
        };
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'minimized' || I.isMinimizeTransitioning) {
            acknowledge(false);
            return false;
        }
        if (activationId && window.__NEKO_IDLE_CAT1_PLAYGROUND_YARN_ACTIVATION_ID === activationId) return false;
        var toggled = requireBinding(I, 'toggleMinimized')();
        if (toggled !== true) {
            acknowledge(false);
            return false;
        }
        if (activationId) {
            window.__NEKO_IDLE_CAT1_PLAYGROUND_YARN_ACTIVATION_ID = activationId;
        }
        acknowledge(true);
        return true;
    }

    I._handleIdleCat1PlaygroundState = function _handleIdleCat1PlaygroundState(event: any) {
        var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
        var wasYarnSkinActive = I.idleCatPlaygroundYarnSkinActive;
        I.idleCatPlaygroundActive = detail.active === true;
        I.idleCatPlaygroundYarnSkinActive = detail.active === true && detail.yarnEnabled === true;
        if (detail.active === true) requireBinding(I, 'suspendIdleDockForPlayground')();
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'minimized') {
            requireBinding(I, 'applyMinimizedBallSkin')(ensureMinimizedBallIcon());
            if (wasYarnSkinActive && !I.idleCatPlaygroundYarnSkinActive && !requireBinding(I, 'isElectronChatWindow')()) {
                var shell = requireBinding(I, 'getShell')();
                var rect = shell && shell.getBoundingClientRect();
                if (rect && rect.width > 0 && rect.height > 0) requireBinding(I, 'applyPosition')(rect.left, rect.top);
            }
        }
        if (detail.active === true) return;
        if (playgroundEntryMinimizeRejected) {
            return;
        }
        if (detail.restoreChatOnExit !== true) return;
        var restoreMode = requireBinding(I, 'getNextChatSurfaceMode')('minimized');
        if (I.isMinimizeTransitioning) {
            if (I.pendingChatSurfaceMode && I.pendingChatSurfaceMode.playgroundEntry !== true) return;
            I.pendingChatSurfaceMode = {
                mode: restoreMode,
                transitionOptions: {}
            };
            return;
        }
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'minimized') {
            requireHostFields(I, 'setChatSurfaceMode');
            I.setChatSurfaceMode(restoreMode);
        }
    }

    I.cycleChatSurfaceMode = function cycleChatSurfaceMode() {
        requireHostFields(I, 'setChatSurfaceMode');
        return I.setChatSurfaceMode(requireBinding(I, 'getNextChatSurfaceMode')(requireBinding(I, 'getCurrentChatSurfaceMode')()));
    }

    function flushPendingChatSurfaceModeIfNeeded() {
        if (I.isMinimizeTransitioning || !I.pendingChatSurfaceMode) return;

        var pendingSurfaceMode = I.pendingChatSurfaceMode;
        I.pendingChatSurfaceMode = null;
        var targetMode = pendingSurfaceMode.mode;
        if (targetMode === requireBinding(I, 'getCurrentChatSurfaceMode')()) {
            return;
        }
        requireHostFields(I, 'setChatSurfaceMode');
        I.setChatSurfaceMode(targetMode, pendingSurfaceMode.transitionOptions);
    }

    function setMinimized(nextMinimized: any, ...args: any[]): void;
    function setMinimized(nextMinimized: any) {
        var options = arguments.length > 1 ? arguments[1] : null;
        var transitionOptions = options && typeof options === 'object' ? options : {};
        const shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        var wasMinimized = shellMinimizedApplied;
        var willMinimize = !!nextMinimized;
        if (wasMinimized === willMinimize) return;
        if (I.isMinimizeTransitioning) return; // 防止动画期间重复触发
        I.isMinimizeTransitioning = true;

        shellMinimizedApplied = willMinimize;

        if (requireBinding(I, 'isElectronChatWindow')() && !isSameWindowHost()) {
            shell.classList.remove('is-collapsing', 'is-expanding', 'is-minimized');
            shell.style.removeProperty('transform');
            shell.style.removeProperty('transform-origin');
            // 独立毛线球已接管时，保留桌面端的隐藏设置，避免缩窗前闪出完整聊天框。
            if (transitionOptions.desktopBallAlreadyTakenOver !== true) {
                shell.style.removeProperty('opacity');
            }
            I.isMinimizeTransitioning = false;
            requireBinding(I, 'syncChatSurfaceModeUI')();
            return;
        }

        if (!willMinimize && transitionOptions.skipShellExpandAnimation === true) {
            // minimized class 仍在时先隐藏并恢复最终 compact 几何；同一任务末尾再显示，
            // 避免 React 重建 compact surface 与宿主位置校正之间出现一帧错误位置。
            var previousCompactRestoreVisibility = shell.style.visibility;
            shell.style.visibility = 'hidden';
            shell.classList.remove('is-collapsing', 'is-expanding');
            shell.style.transform = 'none';
            shell.style.removeProperty('transform-origin');
            shell.style.removeProperty('width');
            shell.style.removeProperty('height');
            shell.style.removeProperty('left');
            shell.style.removeProperty('top');
            shell.style.removeProperty('right');
            shell.style.removeProperty('bottom');
            shell.classList.remove('is-mobile-content-capped', 'is-minimized');
            I.savedShellSize = null;
            I.savedShellPosition = null;
            requireBinding(I, 'syncCompactSurfaceAnchor')();
            requireBinding(I, 'scheduleMobileContentLayout')();
            requireBinding(I, 'syncChatSurfaceModeUI')();
            if (previousCompactRestoreVisibility) {
                shell.style.visibility = previousCompactRestoreVisibility;
            } else {
                shell.style.removeProperty('visibility');
            }

            var compactExpandHandled = false;
            var compactExpandTimer: any = null;
            var finishCompactExpand = function () {
                if (compactExpandHandled) return;
                compactExpandHandled = true;
                clearTimeout(compactExpandTimer);
                finishCompactUnfoldTakeover = null;
                activeAnimationCleanup = null;
                I.isMinimizeTransitioning = false;
                flushPendingChatSurfaceModeIfNeeded();
            };
            // React 的条从这一刻起自己放线（compactYarnFold.ts）；它画出第一帧就放开锁，之后再点球是它自己的事（掉头收回）。
            finishCompactUnfoldTakeover = finishCompactExpand;
            compactExpandTimer = window.setTimeout(function () {
                if (typeof I.releaseMinimizedYarnGhost === 'function') I.releaseMinimizedYarnGhost();
                finishCompactExpand();
            }, COMPACT_UNFOLD_TAKEOVER_FALLBACK_MS);
            activeAnimationCleanup = function () {
                clearTimeout(compactExpandTimer);
                compactExpandHandled = true;
                finishCompactUnfoldTakeover = null;
            };
            return;
        }

        if (willMinimize) {
            // ---- 折叠动画：向对话框左下角缩放 ----
            var rect = shell.getBoundingClientRect();

            // 1. 保存当前位置和尺寸，展开时用
            //    如果没有内联宽高（如 chat.html 全屏模式），
            //    使用计算后的像素值，确保展开时能正确恢复
            I.savedShellSize = {
                width: shell.style.width || (rect.width + 'px'),
                height: shell.style.height || (rect.height + 'px')
            };
            I.savedShellPosition = {
                left: rect.left,
                top: rect.top
            };

            // 1b. 锁定当前像素几何到内联样式，防止切类后尺寸跳变
            //     （chat.html 全屏规则退出后 shell 会回落到默认尺寸）
            shell.style.width = rect.width + 'px';
            shell.style.height = rect.height + 'px';
            shell.style.left = rect.left + 'px';
            shell.style.top = rect.top + 'px';

            // 2. 最小化后的目标几何：桌面=50px 圆球 / 手机=全宽底部胶囊
            var target = getMinimizedTarget(rect);
            var targetLeft = target.left;
            var targetTop = target.top;

            if (transitionOptions.skipShellCollapseAnimation === true) {
                // compact surface 已经播完自己的擦除动画。直接切换最终几何，避免再播放
                // full surface 专用的整窗 scale transition（窄屏下尤其明显）。
                shell.classList.remove('is-collapsing', 'is-expanding');
                shell.style.transform = 'none';
                shell.style.removeProperty('transform-origin');
                shell.style.removeProperty('width');
                shell.style.removeProperty('height');
                shell.classList.remove('is-mobile-content-capped');
                shell.style.removeProperty('right');
                shell.style.removeProperty('bottom');
                shell.style.left = targetLeft + 'px';
                shell.style.top = targetTop + 'px';
                shell.classList.add('is-minimized');
                requireBinding(I, 'applyMinimizedBallSkin')(ensureMinimizedBallIcon());
                I.isMinimizeTransitioning = false;
                requireBinding(I, 'syncChatSurfaceModeUI')();
                flushPendingChatSurfaceModeIfNeeded();
                return;
            }

            // 3. 计算缩放比，并反推 transform-origin，使缩放后的 shell
            //    视觉终点落在 target 上。fallback 的 shell 左下角目标会自然得到
            //    0px 100% 等价原点；compact 的毛线球槽位目标则不会再从左下角跳过去。
            var sx = rect.width > 0 ? target.width / rect.width : 1;
            var sy = rect.height > 0 ? target.height / rect.height : 1;
            var originX = 0;
            var originY = rect.height;
            var originDenomX = 1 - sx;
            var originDenomY = 1 - sy;
            if (Math.abs(originDenomX) > 0.0001) {
                originX = (targetLeft - rect.left) / originDenomX;
            }
            if (Math.abs(originDenomY) > 0.0001) {
                originY = (targetTop - rect.top) / originDenomY;
            }
            if (!Number.isFinite(originX)) originX = 0;
            if (!Number.isFinite(originY)) originY = rect.height;

            // 4. 初始 transform = identity，添加过渡类
            shell.style.transform = 'scale(1, 1)';
            shell.style.transformOrigin = originX + 'px ' + originY + 'px';
            shell.classList.add('is-collapsing');
            void shell.offsetHeight; // 强制 reflow

            var handled = false;
            var collapseTimer: any = null;
            var collapseScaleFrame = 0;
            var collapseScaleInnerFrame = 0;
            function cancelCollapseScaleFrames() {
                if (collapseScaleFrame) {
                    window.cancelAnimationFrame(collapseScaleFrame);
                    collapseScaleFrame = 0;
                }
                if (collapseScaleInnerFrame) {
                    window.cancelAnimationFrame(collapseScaleInnerFrame);
                    collapseScaleInnerFrame = 0;
                }
            }

            // 5. 设置目标 transform，触发动画
            //    动画期间 left/top 不动，只通过动态 origin 缩放到 target。
            collapseScaleFrame = requestAnimationFrame(function () {
                collapseScaleFrame = 0;
                if (handled || !shell.classList.contains('is-collapsing') || shell.classList.contains('is-minimized')) return;
                collapseScaleInnerFrame = requestAnimationFrame(function () {
                    collapseScaleInnerFrame = 0;
                    if (handled || !shell.classList.contains('is-collapsing') || shell.classList.contains('is-minimized')) return;
                    shell.style.transform = 'scale(' + sx + ', ' + sy + ')';
                });
            });

            // 6. 过渡结束后切换到最终的 minimized 状态
            var finishCollapse = function () {
                if (handled) return;
                handled = true;
                cancelCollapseScaleFrames();
                clearTimeout(collapseTimer);
                shell.removeEventListener('transitionend', onEnd);
                activeAnimationCleanup = null;
                shell.classList.remove('is-collapsing');
                shell.style.transform = 'none';
                shell.style.removeProperty('transform-origin');
                // 清除内联尺寸，让 .is-minimized 的 CSS 生效
                shell.style.removeProperty('width');
                shell.style.removeProperty('height');
                shell.classList.remove('is-mobile-content-capped');
                shell.style.removeProperty('right');
                shell.style.removeProperty('bottom');
                // 将位置设为对话框左下角
                shell.style.left = targetLeft + 'px';
                shell.style.top = targetTop + 'px';
                shell.classList.add('is-minimized');
                // The ball icon is created once at init (when the restorable
                // surface is usually compact); re-apply the skin now so a
                // minimize from the revived legacy full shows its breathing-light
                // orb instead of the stale compact yarn ball.
                requireBinding(I, 'applyMinimizedBallSkin')(ensureMinimizedBallIcon());
                commitPendingMinimizedSurfaceMode();
                I.isMinimizeTransitioning = false;
                flushPendingChatSurfaceModeIfNeeded();
            };
            var onEnd = function (e: any) {
                if (e.target !== shell || e.propertyName !== 'transform') return;
                finishCollapse();
            };
            shell.addEventListener('transitionend', onEnd);
            collapseTimer = setTimeout(finishCollapse, 420); // 兜底

            // 注册清理句柄，供 closeWindow / 下次动画调用
            activeAnimationCleanup = function () {
                cancelCollapseScaleFrames();
                clearTimeout(collapseTimer);
                shell.removeEventListener('transitionend', onEnd);
                shell.classList.remove('is-collapsing');
                shell.style.transform = 'none';
                shell.style.removeProperty('transform-origin');
                pendingMinimizedSurfaceCommit = null;
                if (!handled && !shell.classList.contains('is-minimized')) {
                    shellMinimizedApplied = false;
                }
                handled = true;
            };

        } else {
            // ---- 展开动画：从最小化态（桌面圆球 / 手机底部胶囊）展开 ----
            var curRect = shell.getBoundingClientRect();
            var ballLeft = curRect.left;
            var collapsedTop = curRect.top;
            // 桌面圆球的 height≈50，手机胶囊的 height≈48；curRect 直接反映真实值
            var ballBottom = curRect.top + (curRect.height || requireBinding(I, 'MINIMIZED_SIZE'));

            // 恢复保存的尺寸
            var previousSetupVisibility = shell.style.visibility;
            var setupVisibilityHidden = true;
            var restoreSetupVisibility = function () {
                if (!setupVisibilityHidden) return;
                setupVisibilityHidden = false;
                if (previousSetupVisibility) {
                    shell.style.visibility = previousSetupVisibility;
                } else {
                    shell.style.removeProperty('visibility');
                }
            };
            // Removing .is-minimized makes the full React surface visible again.
            // Keep it hidden while we restore/measure geometry so the browser
            // cannot paint one frame at the measurement position before the
            // scale-from-ball transform is ready.
            shell.style.visibility = 'hidden';
            shell.classList.remove('is-minimized');
            shell.style.removeProperty('right');
            shell.style.removeProperty('bottom');
            if (requireBinding(I, 'isMobileWidth')()) {
                // 手机端：宽度由 CSS calc(100vw - 12px) 控制，清除内联宽度
                shell.style.removeProperty('width');
                // 高度：优先使用用户手动设置的高度，否则自动计算上限 85vh
                var mobileMaxH = requireBinding(I, 'getMobileMaxHeight')();
                var savedHeightPx = I.savedShellSize ? parseFloat(I.savedShellSize.height) : NaN;
                var restoreHeight;
                if (I.mobileUserHeight != null && I.mobileUserHeight > 0) {
                    restoreHeight = Math.min(I.mobileUserHeight, mobileMaxH);
                } else if (isFinite(savedHeightPx) && savedHeightPx > 0) {
                    restoreHeight = Math.min(savedHeightPx, mobileMaxH);
                } else {
                    restoreHeight = mobileMaxH;
                }
                if (restoreHeight > 0) shell.style.height = restoreHeight + 'px';
            } else if (I.savedShellSize) {
                if (I.savedShellSize.width) shell.style.width = I.savedShellSize.width;
                if (I.savedShellSize.height) shell.style.height = I.savedShellSize.height;
            }

            // 以球的位置为展开后对话框的左下角来计算展开位置
            // 先落到最终目标位置获取真实尺寸，避免 (0,0) 测量态被绘制出来。
            var expandedTarget = getExpandedTargetFromSavedState();
            if (expandedTarget) {
                shell.style.left = expandedTarget.left + 'px';
                shell.style.top = expandedTarget.top + 'px';
            }
            shell.style.transform = 'none';
            void shell.offsetHeight;
            var expandedRect = shell.getBoundingClientRect();

            // 尺寸无效时（overlay 仍隐藏等边界情况）跳过动画，直接恢复
            if (!expandedRect.width || !expandedRect.height) {
                shell.style.transform = 'none';
                // 尝试恢复到保存的位置
                if (I.savedShellPosition) {
                    shell.style.left = I.savedShellPosition.left + 'px';
                    shell.style.top = I.savedShellPosition.top + 'px';
                } else if (!requireBinding(I, 'isMobileWidth')()) {
                    requireBinding(I, 'restorePosition')();
                }
                I.savedShellSize = null;
                I.savedShellPosition = null;
                I.isMinimizeTransitioning = false;
                flushPendingChatSurfaceModeIfNeeded();
                restoreSetupVisibility();
                requestAnimationFrame(function () {
                    var r = shell.getBoundingClientRect();
                    var clamped = requireBinding(I, 'clampPosition')(r.left, r.top);
                    if (clamped.left !== r.left || clamped.top !== r.top) {
                        requireBinding(I, 'applyPosition')(clamped.left, clamped.top);
                    }
                });
            } else {

            // 球的左下角 = 展开后对话框的左下角
            var expandedLeft = ballLeft;
            var expandedTop = ballBottom - expandedRect.height;
            if (expandedTarget) {
                expandedLeft = expandedTarget.left;
                expandedTop = expandedTarget.top;
            }

            // 先不 clamp，让动画从球位置自然展开，动画结束后再 clamp
            shell.style.left = ballLeft + 'px';
            shell.style.top = collapsedTop + 'px';
            shell.style.transform = 'none';
            void shell.offsetHeight;

            // 重新获取展开后的真实 rect（位置可能已改变）
            expandedRect = shell.getBoundingClientRect();

            // 计算初始缩放：transform-origin 为左下角 (0% 100%)
            // 从当前最小化态的真实尺寸缩回（桌面 50x50 / 手机 full-width x 48），
            // 视觉上的左下角保持不变。
            var sx2 = curRect.width > 0 ? curRect.width / expandedRect.width : 1;
            var sy2 = curRect.height > 0 ? curRect.height / expandedRect.height : 1;

            // 设置初始 transform（看起来还是左下角的小圆）
            shell.style.transform = 'scale(' + sx2 + ', ' + sy2 + ')';
            shell.classList.add('is-expanding');
            void shell.offsetHeight; // 强制 reflow
            restoreSetupVisibility();

            // 动画到 identity（展开到完整尺寸）
            requestAnimationFrame(function () {
                requestAnimationFrame(function () {
                    shell.style.left = expandedLeft + 'px';
                    shell.style.top = expandedTop + 'px';
                    shell.style.transform = 'scale(1, 1)';
                });
            });

            // 动画结束后清理
            var expandHandled = false;
            var expandTimer: any = null;
            var finishExpand = function () {
                if (expandHandled) return;
                expandHandled = true;
                clearTimeout(expandTimer);
                shell.removeEventListener('transitionend', onExpandEnd);
                activeAnimationCleanup = null;
                shell.classList.remove('is-expanding');
                shell.style.transform = 'none';
                var surfaceModeAfterExpand = requireBinding(I, 'getCurrentChatSurfaceMode')();
                I.savedShellSize = null;
                I.savedShellPosition = null;
                I.isMinimizeTransitioning = false;
                flushPendingChatSurfaceModeIfNeeded();
                requireBinding(I, 'scheduleMobileContentLayout')();
                // 确保位置不溢出；全屏模式（/chat）不持久化，
                // 否则 (0,0) 会覆盖 index.html 中用户保存的窗口位置
                requestAnimationFrame(function () {
                    if (requireBinding(I, 'isMobileWidth')()) {
                        requireBinding(I, 'restorePosition')();
                        return;
                    }
                    if (surfaceModeAfterExpand === 'minimized') {
                        return;
                    }
                    if (surfaceModeAfterExpand === 'full') {
                        // full 从球展开后 expandedTop = ballBottom - height，球被拖到
                        // 视口顶部时这会是负值，full 大半跑出屏幕、标题栏够不着。
                        // syncCompactSurfaceAnchor 只管 compact，对 full 是 no-op，
                        // 所以这里显式 clamp 进视口（clampPosition 保留标题栏可达）。
                        var fullShell = requireBinding(I, 'getShell')();
                        if (fullShell) {
                            var fullRect = fullShell.getBoundingClientRect();
                            var clampedFull = requireBinding(I, 'clampPosition')(fullRect.left, fullRect.top);
                            if (clampedFull.left !== fullRect.left || clampedFull.top !== fullRect.top) {
                                requireBinding(I, 'applyPosition')(clampedFull.left, clampedFull.top);
                            }
                        }
                        return;
                    }
                    requireBinding(I, 'syncCompactSurfaceAnchor')();
                });
            };
            var onExpandEnd = function (e: any) {
                if (e.target !== shell || e.propertyName !== 'transform') return;
                finishExpand();
            };
            shell.addEventListener('transitionend', onExpandEnd);
            expandTimer = setTimeout(finishExpand, 420); // 兜底

            // 注册清理句柄
            activeAnimationCleanup = function () {
                clearTimeout(expandTimer);
                shell.removeEventListener('transitionend', onExpandEnd);
                shell.classList.remove('is-expanding');
                shell.style.transform = 'none';
                restoreSetupVisibility();
                expandHandled = true;
            };

            } // end of else (valid dimensions)
        }

        // 更新按钮图标和 aria
        requireBinding(I, 'syncChatSurfaceModeUI')();
    }

    function syncMinimizeUI() {
        var button = requireBinding(I, 'getMinimizeButton')();
        var btnIcon = requireBinding(I, 'getMinimizeIcon')();
        var ballIcon = ensureMinimizedBallIcon();
        var minimizedNow = isSurfaceMinimized();
        if (button) {
            button.setAttribute('aria-label', minimizedNow ? requireBinding(I, 'getI18nText')('chat.reactWindowRestore', '恢复聊天框') : requireBinding(I, 'getI18nText')('chat.reactWindowMinimize', '最小化聊天框'));
            button.title = minimizedNow ? requireBinding(I, 'getI18nText')('chat.reactWindowRestoreShort', '恢复') : requireBinding(I, 'getI18nText')('chat.reactWindowMinimizeShort', '最小化');
        }
        if (btnIcon) {
            btnIcon.src = minimizedNow ? '/static/icons/expand_icon_on.png' : '/static/icons/expand_icon_off.png';
            btnIcon.alt = minimizedNow ? requireBinding(I, 'getI18nText')('chat.reactWindowRestore', '恢复聊天框') : requireBinding(I, 'getI18nText')('chat.reactWindowMinimize', '最小化聊天框');
        }
        // 重置悬浮球图标到默认态（清除可能残留的 hover 图标），并按 restorable 形态
        // 选皮肤：compact=毛线球 / full=呼吸灯旧球。
        requireBinding(I, 'applyMinimizedBallSkin')(ballIcon);
    }

    I.isShellMinimized = function isShellMinimized() {
        var shell = requireBinding(I, 'getShell')();
        return !!(
            shellMinimizedApplied
            || pendingMinimizedSurfaceCommit
            || (shell && shell.classList && typeof shell.classList.contains === 'function' && shell.classList.contains('is-minimized'))
        );
    };

    I.applyMinimizedShellState = function applyMinimizedShellState(nextMinimized: any, options: any) {
        var opts = options && typeof options === 'object' ? options : null;
        if (opts && opts.forceReconcile === true) {
            cancelActiveAnimation();
            I.isMinimizeTransitioning = false;
            // 球落在条上毛线球按钮的位置。cancelActiveAnimation 会清掉记下的球位，所以要在它之后量；
            // 量早了落球时拿不到，会退回外壳左下角，球就往上跳一截。
            if (nextMinimized && !shellMinimizedApplied && usesPageBall()) {
                I.compactMinimizeBallTargetAnchor = measureCompactMinimizeBallTargetRect();
            }
        } else if (!nextMinimized && I.isMinimizeTransitioning && pendingMinimizedSurfaceCommit) {
            var shell = requireBinding(I, 'getShell')();
            cancelActiveAnimation();
            I.isMinimizeTransitioning = false;
            I.pendingChatSurfaceMode = null;
            if (shell && !shell.classList.contains('is-minimized')) {
                if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact') {
                    shell.style.removeProperty('width');
                    shell.style.removeProperty('height');
                    shell.style.removeProperty('left');
                    shell.style.removeProperty('top');
                    shell.style.removeProperty('right');
                    shell.style.removeProperty('bottom');
                    shell.classList.remove('is-mobile-content-capped');
                    I.savedShellSize = null;
                    I.savedShellPosition = null;
                    requireBinding(I, 'syncCompactSurfaceAnchor')();
                    requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
                } else {
                    if (requireBinding(I, 'isMobileWidth')()) {
                        shell.style.removeProperty('width');
                        var mobileMaxH = requireBinding(I, 'getMobileMaxHeight')();
                        var savedHeightPx = I.savedShellSize ? parseFloat(I.savedShellSize.height) : NaN;
                        var restoreHeight;
                        if (I.mobileUserHeight != null && I.mobileUserHeight > 0) {
                            restoreHeight = Math.min(I.mobileUserHeight, mobileMaxH);
                        } else if (isFinite(savedHeightPx) && savedHeightPx > 0) {
                            restoreHeight = Math.min(savedHeightPx, mobileMaxH);
                        } else {
                            restoreHeight = mobileMaxH;
                        }
                        if (restoreHeight > 0) shell.style.height = restoreHeight + 'px';
                    } else if (I.savedShellSize) {
                        if (I.savedShellSize.width) shell.style.width = I.savedShellSize.width;
                        if (I.savedShellSize.height) shell.style.height = I.savedShellSize.height;
                    }
                    if (I.savedShellPosition) {
                        shell.style.left = I.savedShellPosition.left + 'px';
                        shell.style.top = I.savedShellPosition.top + 'px';
                    }
                    shell.style.removeProperty('right');
                    shell.style.removeProperty('bottom');
                    I.savedShellSize = null;
                    I.savedShellPosition = null;
                }
                requireBinding(I, 'syncChatSurfaceModeUI')();
                return;
            }
        }
        setMinimized(nextMinimized, opts);
    };

    I.syncChatSurfaceModeUI = function syncChatSurfaceModeUI() {
        var shell = requireBinding(I, 'getShell')();
        var button = requireBinding(I, 'getMinimizeButton')();
        var btnIcon = requireBinding(I, 'getMinimizeIcon')();
        var ballIcon = ensureMinimizedBallIcon();
        var surfaceMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
        var minimizedNow = surfaceMode === 'minimized';
        // full 与 compact 点头部按钮的真实动作都是「最小化」（getNextChatSurfaceMode
        // 对二者都返回 'minimized'），所以 full 态也用最小化文案，别再写「切换到紧凑」。
        var ariaLabel = minimizedNow
            ? requireBinding(I, 'getI18nText')('chat.reactWindowRestore', '恢复聊天框')
            : requireBinding(I, 'getI18nText')('chat.reactWindowMinimize', '最小化聊天框');
        var shortLabel = minimizedNow
            ? requireBinding(I, 'getI18nText')('chat.reactWindowRestoreShort', '恢复')
            : requireBinding(I, 'getI18nText')('chat.reactWindowMinimizeShort', '最小化');
        if (button) {
            button.setAttribute('aria-label', ariaLabel);
            button.title = shortLabel;
        }
        if (btnIcon) {
            btnIcon.src = minimizedNow ? '/static/icons/expand_icon_on.png' : '/static/icons/expand_icon_off.png';
            btnIcon.alt = ariaLabel;
        }
        requireBinding(I, 'applyMinimizedBallSkin')(ballIcon);
        if (shell) {
            shell.setAttribute('data-chat-surface-mode', surfaceMode);
            shell.setAttribute('data-compact-chat-state', requireBinding(I, 'getCurrentCompactChatState')());
        }
        requireBinding(I, 'syncNekoPowerAskBadge')();
        // Surface-mode chrome sync (including authoritative STATE_SNAPSHOT reconcile)
        // must not re-layout an already-open preview, otherwise syncBounds -> snapshot
        // reply -> reconcile -> syncMinimizedChatMessage causes a preview-room/update loop.
        I.syncMinimizedChatMessage?.({ relayout: false });
        requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
    }

    I.toggleMinimized = function toggleMinimized() {
        if (I.isMinimizeTransitioning) return false;
        var wasMinimized = isSurfaceMinimized() || shellMinimizedApplied;
        if (wasMinimized && I.idleDockActive && I.idleDockSavedPosition) {
            var shell = requireBinding(I, 'getShell')();
            if (shell) {
                shell.style.left = I.idleDockSavedPosition.left + 'px';
                shell.style.top = I.idleDockSavedPosition.top + 'px';
                shell.classList.remove('is-idle-docked');
            }
            I.idleDockActive = false;
            I.idleDockSavedPosition = null;
            I.idleDockTier = I.IDLE_DOCK_TIER_NONE;
            stopIdleDockMinimizeObserver();
        }
        if (wasMinimized && !isSurfaceMinimized() && shellMinimizedApplied) {
            var compactSplitRestore = requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact';
            if (compactSplitRestore && typeof I.seedCompactSurfaceAnchorForRender === 'function') {
                I.seedCompactSurfaceAnchorForRender();
            }
            requireBinding(I, 'applyMinimizedShellState')(false, compactSplitRestore ? { skipShellExpandAnimation: true } : null);
            if (typeof I.renderWindow === 'function') I.renderWindow();
            requireBinding(I, 'syncChatSurfaceModeUI')();
            return true;
        }
        if (wasMinimized && I.shellStateMachine?.isAuthoritativeSnapshotDriven()) {
            // The drag guard and the header button both resolve a real ball click here.
            requireBinding(I, 'setChatSurfaceMode')(requireBinding(I, 'getNextChatSurfaceMode')('minimized'), {
                source: 'user-ball-click',
            });
        } else {
            requireBinding(I, 'cycleChatSurfaceMode')();
        }
        return wasMinimized !== isSurfaceMinimized() || I.isMinimizeTransitioning || !!I.pendingChatSurfaceMode;
    }

    I.prewarmUserDisplayName = function prewarmUserDisplayName() {
        if (!window.appChat || typeof window.appChat.ensureUserDisplayName !== 'function') return;
        Promise.resolve(window.appChat.ensureUserDisplayName()).catch(function (error) {
            console.warn('[ReactChatWindow] preload user display name failed:', error);
        });
    }

    // closeWindow / hidden-state turn-end both invalidate the
    // GalGame option list, so reopening must re-fetch for the
    // latest assistant turn or the user would see a permanently
    // empty panel until the next reply arrives.
    // Wait for app-chat-adapter's realistic queue to drain before
    // building the request — same race the turn-end handler
    // protects against, just with a shorter cap because by the
    // time the user reopens the window the queue has usually
    // already finished.
    function refetchGalgameOptionsAfterOpen() {
        // The host can reopen before a root is mounted, or enter local
        // practice while the last assistant bubbles are draining.
        const practicing = () => I.getRoot?.()?.hasAttribute?.('data-yui15-practice');
        requireHostFields(I, 'state');
        if (!I.state.galgameModeEnabled || practicing()) return;
        var seqAtOpen = I.state._galgameRequestSeq;
        requireBinding(I, 'waitForAssistantBubblesFlushed')(2000).then(function (drainResult: any) {
            requireHostFields(I, 'state');
            if (drainResult && drainResult.cancelled === true) {
                if (typeof I.handleCancelledGalgameBubbleWait === 'function') {
                    I.handleCancelledGalgameBubbleWait(seqAtOpen);
                }
                return;
            }
            if (!I.state.galgameModeEnabled || practicing()) return;
            if (I.state._galgameRequestSeq !== seqAtOpen) return;
            if (typeof I.isLiveAssistantTurnInProgress === 'function' && I.isLiveAssistantTurnInProgress()) return;
            var overlayNow = requireBinding(I, 'getOverlay')();
            if (!overlayNow || overlayNow.hidden) return;
            requireBinding(I, 'fetchPendingIcebreakerGalgameHandoffOrLatest')();
        });
    }
    I.refetchGalgameOptionsAfterOpen = refetchGalgameOptionsAfterOpen;

    // 全部 6+ 路并发打开统一经 ChatWindowLaunchCoordinator (bootstrap-03-launch-coordinator.js)
    // 裁决合并与首帧闭包，不再在本地维护孤立的首启折叠消费标记。
    I.openWindow = function openWindow(options: any) {
        if (I.launchCoordinator && typeof I.launchCoordinator.openWindow === 'function') {
            return I.launchCoordinator.openWindow(options);
        }
        return Promise.resolve({ opened: false, reason: 'missing-launch-coordinator' });
    }

    I.closeWindow = function closeWindow() {
        var overlay = requireBinding(I, 'getOverlay')();
        if (!overlay) return;
        var closeOptions = arguments.length > 0 && arguments[0] && typeof arguments[0] === 'object'
            ? arguments[0]
            : null;
        const closeReason = closeOptions && closeOptions.reason === 'programmatic' ? 'programmatic' : 'user';
        var authoritative = !!(
            I.shellStateMachine
            && typeof I.shellStateMachine.isAuthoritativeSnapshotDriven === 'function'
            && I.shellStateMachine.isAuthoritativeSnapshotDriven()
        );
        if (I.launchCoordinator && typeof I.launchCoordinator.notifyClosed === 'function') {
            I.launchCoordinator.notifyClosed(closeReason);
        }
        // Under Electron authoritative snapshots, wait for host confirmation
        // (`visible: false` snapshot) before hiding overlay or dispatching
        // irreversible `react-chat-window:closed` teardown (e.g. AudioMessageComposer
        // recording cancellation).
        if (authoritative) {
            return;
        }
        // Closing the overlay should also abort any in-flight GalGame fetch
        // (parity with setGalgameModeEnabled(false) / setMessages /
        // clearMessages). Without this, a request that lands after close
        // still passes the seq guard and writes options into hidden state,
        // surfacing stale A/B/C the next time the user opens the window.
        requireBinding(I, 'invalidatePendingGalgameRequest')();
        cancelActiveAnimation(); // 清理进行中的折叠/展开回调
        // 关窗只藏起聊天窗、不卸 React：让条在重开时丢掉收了一半的样子（React 也听 react-chat-window:closed）
        requireHostFields(I, 'compactMinimizeCancelSeq');
        I.compactMinimizeCancelSeq += 1;
        if (typeof I.releaseMinimizedYarnGhost === 'function') I.releaseMinimizedYarnGhost();
        I.pendingChatSurfaceMode = null;
        requireBinding(I, 'clearIdleDockState')();
        I.idleDockParkedRestore = null;
        I.electronIdleDockParkedRestoreBounds = null;
        requireBinding(I, 'deactivateAvatarTool')();
        requireBinding(I, 'hideIdleCat1CompactMirror')('close-window');
        authoritativeCloseTeardownOwed = false;

        // 如果当前处于最小化状态，恢复 shell 到正常态
        if (isSurfaceMinimized() || shellMinimizedApplied) {
            var shell = requireBinding(I, 'getShell')();
            if (shell) {
                shell.classList.remove('is-minimized');
                if (I.savedShellSize) {
                    if (I.savedShellSize.width) shell.style.width = I.savedShellSize.width;
                    if (I.savedShellSize.height) shell.style.height = I.savedShellSize.height;
                }
                if (I.savedShellPosition) {
                    shell.style.left = I.savedShellPosition.left + 'px';
                    shell.style.top = I.savedShellPosition.top + 'px';
                }
                shell.style.removeProperty('right');
                shell.style.removeProperty('bottom');
                // 关窗会重置 minimized，重开时不会再经过 setMinimized(false) 清除毛线球接管时的隐藏样式。
                if (requireBinding(I, 'isElectronChatWindow')() && shell.style.opacity === '0') {
                    shell.style.removeProperty('opacity');
                }
                shell.style.transform = 'none';
            }
            shellMinimizedApplied = false;
            commitSurfaceMode(requireBinding(I, 'coerceChatSurfaceModeForHost')(I.lastRestorableChatSurfaceMode), {
                source: 'close-window',
                preserveRestorable: true
            });
            requireBinding(I, 'resetCompactChatState')();
            I.savedShellSize = null;
            I.savedShellPosition = null;
            requireBinding(I, 'syncChatSurfaceModeUI')();
        }

        overlay.hidden = true;
        window.dispatchEvent(new Event('react-chat-window:closed'));
        requireBinding(I, 'resetCompactChatState')();
        document.body.classList.remove('react-chat-window-open');
        requireBinding(I, 'stopCompactMinimizeBallTracking')();
        requireBinding(I, 'clearMobileContentCap')();
        requireBinding(I, 'handleAvatarToolStateChange')({
            active: false,
            toolId: null,
            tool: null,
            timestamp: Date.now()
        });
    }

    window.addEventListener('neko:main-ui-hidden-by-model-manager-changed', function (event: any) {
        var hidden = !!(event && event.detail && event.detail.hidden);
        if (I.launchCoordinator && typeof I.launchCoordinator.handleModelManagerHiddenChange === 'function') {
            I.launchCoordinator.handleModelManagerHiddenChange(hidden);
        }
    });

    var authoritativeMountPending = false;
    // 上一次照快照画出来给人看的是哪种模式。
    var authoritativeDrawnMode: ChatSurfaceMode = 'compact';
    var authoritativeCloseTeardownOwed = false;
    I.authoritativeDomReady = false;
    I.isAuthoritativeCloseTeardownOwed = function isAuthoritativeCloseTeardownOwed() {
        return authoritativeCloseTeardownOwed;
    };

    function performAuthoritativeHideTeardown(overlay: any) {
        if (I.launchCoordinator && typeof I.launchCoordinator.notifyAuthoritativeHideTeardown === 'function') {
            I.launchCoordinator.notifyAuthoritativeHideTeardown();
        } else if (I.launchCoordinator && typeof I.launchCoordinator.notifyClosed === 'function') {
            I.launchCoordinator.notifyClosed('programmatic', { skipHostCommand: true });
        }
        if (typeof I.invalidatePendingGalgameRequest === 'function') {
            I.invalidatePendingGalgameRequest();
        }
        requireHostFields(I, 'compactMinimizeCancelSeq');
        I.compactMinimizeCancelSeq += 1;
        if (typeof I.releaseMinimizedYarnGhost === 'function') I.releaseMinimizedYarnGhost();
        I.pendingChatSurfaceMode = null;
        if (typeof I.clearIdleDockState === 'function') I.clearIdleDockState();
        I.idleDockParkedRestore = null;
        I.electronIdleDockParkedRestoreBounds = null;
        if (typeof I.deactivateAvatarTool === 'function') I.deactivateAvatarTool();
        if (typeof I.hideIdleCat1CompactMirror === 'function') I.hideIdleCat1CompactMirror('authoritative-hide');
        if (overlay) overlay.hidden = true;
        window.dispatchEvent(new Event('react-chat-window:closed'));
        if (typeof I.resetCompactChatState === 'function') I.resetCompactChatState();
        if (document.body && document.body.classList) {
            document.body.classList.remove('react-chat-window-open');
        }
        if (typeof I.stopCompactMinimizeBallTracking === 'function') I.stopCompactMinimizeBallTracking();
        if (typeof I.clearMobileContentCap === 'function') I.clearMobileContentCap();
        if (typeof I.handleAvatarToolStateChange === 'function') {
            I.handleAvatarToolStateChange({
                active: false,
                toolId: null,
                tool: null,
                timestamp: Date.now()
            });
        }
    }

    function reconcileAuthoritativeSnapshotToDom(change: any) {
        if (!change || change.kind !== 'authoritative-snapshot') return;
        // Keep minimized ball diameter synced to authoritative hostKind (58 for same-window, 51 otherwise).
        I.MINIMIZED_SIZE = isSameWindowHost() ? 58 : 51;
        // Defer DOM mount/reveal until initAfterStorageBarrier() finishes restoring
        // font presets, tutorial locks, and initial viewProps.
        if (!I.authoritativeDomReady) return;
        var overlay = requireBinding(I, 'getOverlay')();
        var nextVisible = change.visible === true;
        var nextMode = change.mode;
        var nextMinimized = nextMode === 'minimized';
        var wasOverlayHidden = overlay ? !!overlay.hidden : true;

        if (!nextVisible) {
            cancelActiveAnimation();
            I.isMinimizeTransitioning = false;
            if (shellMinimizedApplied !== nextMinimized) {
                requireBinding(I, 'applyMinimizedShellState')(nextMinimized, {
                    forceReconcile: true,
                    skipShellCollapseAnimation: true,
                    skipShellExpandAnimation: true
                });
            }
            var suppressions = change.state && Array.isArray(change.state.suppressions)
                ? change.state.suppressions
                : [];
            var isTemporarySuppressionOnly = suppressions.length > 0 && suppressions.indexOf('user-closed') < 0;
            if (isTemporarySuppressionOnly) {
                if (!wasOverlayHidden) {
                    authoritativeCloseTeardownOwed = true;
                }
                if (overlay) overlay.hidden = true;
                if (document.body && document.body.classList) {
                    document.body.classList.remove('react-chat-window-open');
                }
            } else if (!wasOverlayHidden || authoritativeCloseTeardownOwed) {
                authoritativeCloseTeardownOwed = false;
                performAuthoritativeHideTeardown(overlay);
            } else {
                if (overlay) overlay.hidden = true;
                if (document.body && document.body.classList) {
                    document.body.classList.remove('react-chat-window-open');
                }
            }
            if (typeof I.syncChatSurfaceModeUI === 'function') I.syncChatSurfaceModeUI();
            return;
        }

        if (!I.mounted && typeof I.mountWindow === 'function') {
            if (nextMode === 'compact' && typeof I.seedCompactSurfaceAnchorForRender === 'function') {
                I.seedCompactSurfaceAnchorForRender();
            }
            if (!I.mountWindow() && !I.mounted) {
                if (!authoritativeMountPending && typeof I.ensureBundleLoaded === 'function') {
                    authoritativeMountPending = true;
                    Promise.resolve(I.ensureBundleLoaded()).then(function () {
                        authoritativeMountPending = false;
                        var latest = I.shellStateMachine ? I.shellStateMachine.getState() : null;
                        if (latest && latest.authoritativeSnapshotActive && latest.lastSnapshotSeq >= 0) {
                            reconcileAuthoritativeSnapshotToDom({
                                kind: 'authoritative-snapshot',
                                previousVisible: false,
                                visible: latest.visible,
                                mode: latest.surfaceMode,
                                state: latest
                            });
                        }
                    }).catch(function () {
                        authoritativeMountPending = false;
                    });
                }
                return;
            }
        }
        authoritativeCloseTeardownOwed = false;
        if (overlay) overlay.hidden = false;
        if (document.body && document.body.classList) {
            document.body.classList.add('react-chat-window-open');
        }
        // 收起还是展开由主进程定，这里照着画，但和本地切换一样要做前后的事：展开前先把视图撑回去，
        // 收起时球落在条上毛线球按钮的位置（applyMinimizedShellState 里量）。
        if (shellMinimizedApplied && nextMode === 'compact') {
            prepareCompactExpandFromBall();
        }
        if (shellMinimizedApplied !== nextMinimized || I.isMinimizeTransitioning) {
            requireBinding(I, 'applyMinimizedShellState')(nextMinimized, {
                forceReconcile: true,
                skipShellCollapseAnimation: true,
                skipShellExpandAnimation: true
            });
        }
        if (nextMode === 'compact') {
            if (typeof I.seedCompactSurfaceAnchorForRender === 'function') I.seedCompactSurfaceAnchorForRender();
            if (typeof I.syncCompactSurfaceAnchor === 'function') I.syncCompactSurfaceAnchor();
            if (typeof I.scheduleCompactMinimizeBallTracking === 'function') I.scheduleCompactMinimizeBallTracking();
        } else if (nextMode === 'full') {
            if (typeof I.restoreFullPosition === 'function') I.restoreFullPosition();
        }
        if (typeof I.renderWindow === 'function') I.renderWindow();
        if (typeof I.syncChatSurfaceModeUI === 'function') I.syncChatSurfaceModeUI();
        if (typeof I.scheduleMobileContentLayout === 'function') I.scheduleMobileContentLayout();

        // 桌面端的桥和别的模块靠这条通知知道收起、展开了。不发的话桥以为条还开着：视图停在条那么大，
        // 在球上按下会被它当成拖条截走，球拖不动也点不开。
        var previousDrawnMode = authoritativeDrawnMode;
        authoritativeDrawnMode = nextMode;
        if ((previousDrawnMode === 'minimized') !== nextMinimized) {
            requireBinding(I, 'dispatchHostEvent')('chat-surface-mode-change', {
                mode: nextMode,
                previousMode: previousDrawnMode,
                desktopBallAlreadyTakenOver: false
            });
        }

        if (wasOverlayHidden) {
            if (I.launchCoordinator && typeof I.launchCoordinator.notifyAuthoritativeVisibleOpened === 'function') {
                I.launchCoordinator.notifyAuthoritativeVisibleOpened(true);
            } else {
                window.dispatchEvent(new Event('react-chat-window:opened'));
                refetchGalgameOptionsAfterOpen();
            }
        }
    }

    I.flushPendingAuthoritativeSnapshotReconcile = function flushPendingAuthoritativeSnapshotReconcile() {
        I.authoritativeDomReady = true;
        if (!I.shellStateMachine || typeof I.shellStateMachine.getState !== 'function') return false;
        var bootShellState = I.shellStateMachine.getState();
        if (bootShellState && bootShellState.authoritativeSnapshotActive && bootShellState.lastSnapshotSeq >= 0) {
            reconcileAuthoritativeSnapshotToDom({
                kind: 'authoritative-snapshot',
                previousVisible: false,
                visible: bootShellState.visible,
                mode: bootShellState.surfaceMode,
                state: bootShellState
            });
            return true;
        }
        return false;
    };

    I.resumeDeferredElectronIdleDockPosition = function resumeDeferredElectronIdleDockPosition() {
        if (!I.electronIdleDockDeferredByHostDrag) return false;
        if (!I.electronIdleDockActive || !I.electronIdleDockDesired) {
            I.electronIdleDockDeferredByHostDrag = false;
            return false;
        }
        if (isHostDragActive()) return false;
        I.electronIdleDockDeferredByHostDrag = false;
        scheduleElectronIdleDockPosition();
        return true;
    };

    // Subscribe after all part methods are assigned; DOM replay waits for
    // resize-drag-and-api.js:initAfterStorageBarrier() to call flushPendingAuthoritativeSnapshotReconcile().
    if (I.shellStateMachine && typeof I.shellStateMachine.subscribe === 'function') {
        I.shellStateMachine.subscribe(reconcileAuthoritativeSnapshotToDom);
    }
    var idleDockSurfaceProto = I.surfaceProtocol || (typeof window !== 'undefined' && window.nekoChatSurfaceProtocol) || null;
    if (idleDockSurfaceProto && typeof idleDockSurfaceProto.subscribe === 'function') {
        idleDockSurfaceProto.subscribe(function (snapshot: any) {
            if (snapshot && snapshot.hostDragActive === false) {
                requireBinding(I, 'resumeDeferredElectronIdleDockPosition')();
            }
        });
    } else if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.addEventListener('neko:chat-surface-state-snapshot', function (event: any) {
            if (event && event.detail && event.detail.hostDragActive === false) {
                requireBinding(I, 'resumeDeferredElectronIdleDockPosition')();
            }
        });
    }

}
