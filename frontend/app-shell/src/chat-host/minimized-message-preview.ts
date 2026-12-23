/**
 * frontend/app-shell/src/chat-host/minimized-message-preview.ts
 * Migrated from `static/app/app-react-chat-window/minimized-message-preview.js`.
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { getChatHostContext, requireBinding } from './context';

function getDefaultWindow(): any {
    if (typeof window !== 'undefined') return window;
    return globalThis as any;
}

function getDefaultDocument(targetWindow: any): any {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
}

export function initMinimizedMessagePreview(targetWindow?: any, targetDocument?: any): void {
    const window: any = targetWindow || getDefaultWindow();
    const document: any = targetDocument || getDefaultDocument(window);
    const I = getChatHostContext(window);
    const LONG_PRESS_MS = 500;
    const MOVE_TOLERANCE = 8;
    // 球和玻璃之间隔着一截毛线，鼠标斜着移过去会有一小会儿两边都不在。
    const HOVER_EXIT_MS = 160;
    const READ_KEY_LIMIT = 20;
    // 气泡最大的外框（static/css/minimized-chat-message.css 的 --message-bubble-max-inline-size 和
    // --message-max-block-size，再加两边影子）；同窗时打开前先按这么大给它腾地方。
    const SAME_WINDOW_PREVIEW_MAX_WIDTH = 352 + 28;
    const SAME_WINDOW_PREVIEW_MAX_HEIGHT = 440 + 28;
    // 同窗：视图改大小是同步的，本页视口异步跟上。进入等待后由 ResizeObserver +
    // visualViewport.resize + window.resize 事件驱动就绪，配单一 150ms 安全兜底。
    const SAME_WINDOW_VIEWPORT_FALLBACK_MS = 150;
    const SAME_WINDOW_VIEWPORT_TOLERANCE_PX = 2;
    const SAME_WINDOW_VIEW_PAD_PX = 15;
    const SAME_WINDOW_INPUT_PAD_PX = 2;
    let pendingViewportWait: any = null;
    let lastCommittedViewportRevision = -1;
    let lastCommittedHostSession: any = null;
    let legacyHiddenWatchCancel: any = null;
    let syncingSameWindowBounds = false;
    let pendingDragShrinkCleanup = false;
    // 上次摆气泡时它有多宽，以及内容想要多高（上下放不下时，摆出来的比想要的矮）。
    let placedPanelWidth = 0;
    let placedPreferredHeight = 0;
    // 每次发起打开加一；关闭动画放完时若已经又发起了打开，旧的关闭回调不再藏面板。
    let previewOpenGeneration = 0;
    let message: any = null;
    // Recent read reply keys, so an older reply stays read when a newer one is withdrawn.
    const readKeys = new Set();
    let restoredReplyKeys: any = null;
    let published: any = null;
    let handle: any;
    let panel: any;
    let view: any;
    let dismissTimer: any;
    let touch: any;
    let suppressTouchEnd = false;
    let hovering = false;
    let desktopRequested = false;
    let desktopPinned = false;
    const previewShownTerminalKeys = new Set<string>();
    // 她正在头边说这一轮的话（static/avatar/avatar-speech-words.js）：球上的未读小星先不亮，等她说完、那颗星落到球上再亮。
    // 那一页隔一两秒报一次；报信断了（页面关了、换了角色）到点就照平常亮。
    const HEAD_WORDS_STALE_MS = 8000;
    let headWordsTurnId: string | null = null;
    let headWordsTimer: any = 0;

    function setHeadWords(turnId: string | null) {
        window.clearTimeout(headWordsTimer);
        headWordsTimer = turnId === null ? 0 : window.setTimeout(() => setHeadWords(null), HEAD_WORDS_STALE_MS);
        if (turnId === headWordsTurnId) return;
        headWordsTurnId = turnId;
        // 只有球上的未读标记变了，气泡的内容和大小没变，不用重摆。
        requireBinding(I, 'syncMinimizedChatMessage')({ relayout: false });
    }

    function handleHeadWords(detail: any) {
        if (!detail || typeof detail !== 'object') return;
        const turnId = detail.turnId ? String(detail.turnId) : '';
        if (detail.phase === 'speaking') setHeadWords(turnId);
        else if (detail.phase === 'end' && (headWordsTurnId === null || turnId === headWordsTurnId)) setHeadWords(null);
    }

    function recordPreviewShownTasks(list: any) {
        if (!Array.isArray(list)) return;
        list.forEach(item => {
            if (item && typeof item._terminalSeenKey === 'string' && item._terminalSeenKey) {
                previewShownTerminalKeys.add(item._terminalSeenKey);
            }
        });
    }

    function flushPreviewShownTasksSeen() {
        if (!previewShownTerminalKeys.size) return;
        const seenKeys = Array.from(previewShownTerminalKeys);
        previewShownTerminalKeys.clear();
        if (typeof I.markBallBadgeSeen === 'function') {
            I.markBallBadgeSeen(seenKeys);
        }
    }

    function getSurfaceProtocol() {
        return I.surfaceProtocol || window.nekoChatSurfaceProtocol || null;
    }

    function isSameWindowHost() {
        if (typeof I.isSameWindowChatHost === 'function') {
            return !!I.isSameWindowChatHost();
        }
        const proto = getSurfaceProtocol();
        if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
            return typeof proto.isSameWindowHost === 'function' && proto.isSameWindowHost();
        }
        return !!(typeof I.getSameWindowChatApi === 'function' && I.getSameWindowChatApi());
    }

    function isHostDragActive() {
        if (typeof I.isHostDragActive === 'function') {
            return !!I.isHostDragActive();
        }
        const proto = getSurfaceProtocol();
        if (proto && typeof proto.getLatestSnapshot === 'function') {
            try {
                const snap = proto.getLatestSnapshot();
                if (snap && snap.hostDragActive === true) return true;
            } catch (_) {}
        }
        return !!(I.dragState && I.dragState.hostDrag === true);
    }

    function normalizeZoomFactor(raw: any) {
        const z = Number(raw);
        return Number.isFinite(z) && z > 0 ? Math.max(0.25, Math.min(5, z)) : 1;
    }

    function normalizeViewportRevision(raw: any) {
        if (raw === null || raw === undefined || raw === '') return null;
        const n = Number(raw);
        return Number.isFinite(n) && n >= 0 ? Math.floor(n) : null;
    }

    function normalizeRect(raw: any) {
        if (!raw || typeof raw !== 'object') return null;
        const x = Number(raw.x !== undefined ? raw.x : raw.left);
        const y = Number(raw.y !== undefined ? raw.y : raw.top);
        const width = Number(raw.width);
        const height = Number(raw.height);
        if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0) return null;
        return { x, y, width, height };
    }

    function normalizePageRect(raw: any) {
        if (!raw || typeof raw !== 'object') return null;
        const left = Number(raw.left !== undefined ? raw.left : raw.x);
        const top = Number(raw.top !== undefined ? raw.top : raw.y);
        const width = Number(raw.width !== undefined ? raw.width : (Number(raw.right) - left));
        const height = Number(raw.height !== undefined ? raw.height : (Number(raw.bottom) - top));
        if (![left, top, width, height].every(Number.isFinite) || width <= 0 || height <= 0) return null;
        return { left, top, width, height };
    }

    function getSurfaceGeometry() {
        if (typeof I.getSurfaceGeometry === 'function') {
            const g = I.getSurfaceGeometry();
            if (g) return g;
        }
        const proto = getSurfaceProtocol();
        if (proto && typeof proto.getGeometry === 'function') {
            try {
                const raw = proto.getGeometry();
                if (raw && typeof raw === 'object') {
                    const bounds = normalizeRect(raw.bounds);
                    const workArea = normalizeRect(raw.workArea);
                    if (bounds || workArea) {
                        return {
                            bounds,
                            workArea,
                            hostBounds: normalizeRect(raw.hostBounds),
                            hostKind: typeof raw.hostKind === 'string' ? raw.hostKind : null,
                            zoomFactor: normalizeZoomFactor(raw.zoomFactor),
                            viewportRevision: normalizeViewportRevision(raw.viewportRevision),
                        };
                    }
                }
            } catch (_) {}
        }
        const api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        if (api) {
            if (typeof api.getGeometry === 'function') {
                try {
                    const apiGeo = api.getGeometry();
                    if (apiGeo && typeof apiGeo === 'object') {
                        const bounds = normalizeRect(apiGeo.bounds);
                        const workArea = normalizeRect(apiGeo.workArea);
                        if (bounds || workArea) {
                            return {
                                bounds,
                                workArea,
                                hostBounds: normalizeRect(apiGeo.hostBounds),
                                hostKind: typeof apiGeo.hostKind === 'string' ? apiGeo.hostKind : null,
                                zoomFactor: normalizeZoomFactor(apiGeo.zoomFactor),
                                viewportRevision: normalizeViewportRevision(apiGeo.viewportRevision),
                            };
                        }
                    }
                } catch (_) {}
            }
            const bounds = typeof api.getBounds === 'function' ? normalizeRect(api.getBounds()) : null;
            const workArea = typeof api.getWorkArea === 'function' ? normalizeRect(api.getWorkArea()) : null;
            if (bounds || workArea) {
                return {
                    bounds,
                    workArea,
                    hostBounds: typeof api.getHostBounds === 'function' ? normalizeRect(api.getHostBounds()) : null,
                    hostKind: null,
                    zoomFactor: 1,
                    viewportRevision: null,
                };
            }
        }
        return null;
    }

    function hasSyncBoundsTransport() {
        const proto = getSurfaceProtocol();
        if (proto && typeof proto.getDesktopChatSurface === 'function') {
            try {
                const surface = proto.getDesktopChatSurface();
                if (surface && typeof surface.syncBounds === 'function') return true;
            } catch (_) {}
        }
        const api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        return !!(api && typeof api.syncBounds === 'function');
    }

    function isYarnBall() {
        return I.minimized && !requireBinding(I, 'getShell')()?.classList.contains('is-legacy-full-ball');
    }

    function isAuthoritativeSurfaceHidden() {
        if (document.hidden === true) return true;
        const proto = getSurfaceProtocol();
        if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
            if (typeof proto.getLatestSnapshot === 'function') {
                try {
                    const snap = proto.getLatestSnapshot();
                    if (snap && snap.visible === false) return true;
                } catch (_) {}
            }
        }
        return false;
    }

    function canPreview() {
        return isYarnBall()
            && !isHostDragActive()
            && !isAuthoritativeSurfaceHidden()
            && !requireBinding(I, 'getOverlay')()?.hidden
            && requireBinding(I, 'getShell')()?.dataset.nekoCat1PlayHidden !== 'true'
            && !requireBinding(I, 'isYuiGuideDragLocked')();
    }

    function getTasksPreview() {
        return typeof I.getBallTasksPreview === 'function' ? I.getBallTasksPreview() : [];
    }

    function hasPreviewContent() {
        return Boolean(message) || getTasksPreview().length > 0;
    }

    // 小球和气泡由本页画：网页，以及同窗的桌面聊天页（老的宿主没有这个判断时按原来的桌面判断）。
    function usesPageBall() {
        if (typeof I.usesPageMinimizedBall === 'function') return I.usesPageMinimizedBall();
        return !(typeof I.isElectronChatWindow === 'function' && I.isElectronChatWindow());
    }

    function getPreviewLabels() {
        return {
            chatLabel: requireBinding(I, 'getI18nText')('chat.title', 'Chat'),
            closeLabel: requireBinding(I, 'getI18nText')('common.close', 'Close'),
            replyLabel: requireBinding(I, 'getI18nText')('chat.minimizedTaskReply', '回复'),
            detailLabel: requireBinding(I, 'getI18nText')('agent.taskHud.openDetailShort', '详文'),
            tasksLabel: requireBinding(I, 'getI18nText')('chat.minimizedTasksHeading', '使魔动态'),
            statusLabels: {
                waiting_user: requireBinding(I, 'getI18nText')('agent.taskHud.statusWaitingUser', '等你回话'),
                running: requireBinding(I, 'getI18nText')('agent.taskHud.statusRunning', '运行中'),
                queued: requireBinding(I, 'getI18nText')('agent.taskHud.statusQueued', '队列中'),
                completed: requireBinding(I, 'getI18nText')('agent.taskHud.statusCompleted', '已完成'),
                failed: requireBinding(I, 'getI18nText')('agent.taskHud.statusFailed', '失败'),
                blocked: requireBinding(I, 'getI18nText')('agent.taskHud.statusBlocked', '卡住了'),
                cancelled: requireBinding(I, 'getI18nText')('agent.taskHud.statusCancelled', '已取消'),
            },
        };
    }

    function buildWebPreviewPayload() {
        const base = message ? { ...message } : { key: '', text: '' };
        return {
            ...base,
            ...getPreviewLabels(),
            tasks_preview: getTasksPreview(),
        };
    }

    function handlePreviewAction(action: any) {
        if (!action || typeof action !== 'object') return;
        hovering = false;
        closePreview();
        if (action.kind === 'focus_chat') {
            if (typeof I.openWindow === 'function') I.openWindow({ source: 'user' });
            else if (typeof I.toggleMinimized === 'function' && I.minimized) I.toggleMinimized();
        } else if (action.kind === 'open_power_detail' && action.detailRef) {
            if (window.AgentHUD && typeof window.AgentHUD.openPowerWindow === 'function') {
                window.AgentHUD.openPowerWindow(action.detailRef);
            }
        }
    }

    function sendGesture(gesture: any) {
        const rect = window.__nekoMinimizedChatBallScreenRect;
        requireBinding(I, 'dispatchHostEvent')('minimized-message-preview-gesture', { gesture, anchor: rect });
    }

    // 气泡在显示：已经打开，或者同窗时正等视口跟上要打开。
    function isPreviewShowing() {
        return Boolean(view?.isOpen() || pendingViewportWait?.open);
    }

    function stopLegacyHiddenWatch() {
        if (typeof legacyHiddenWatchCancel === 'function') {
            const cancel = legacyHiddenWatchCancel;
            legacyHiddenWatchCancel = null;
            try { cancel(); } catch (_) {}
        }
    }

    function startLegacyHiddenWatchIfNeeded() {
        stopLegacyHiddenWatch();
        if (!isSameWindowHost()) return;
        const proto = getSurfaceProtocol();
        if (proto && typeof proto.isSnapshotDriven === 'function' && proto.isSnapshotDriven()) return;
        const shim = I.legacyDesktopShim || window.nekoLegacyDesktopShim || null;
        if (shim && typeof shim.watchSameWindowPreviewHidden === 'function') {
            legacyHiddenWatchCancel = shim.watchSameWindowPreviewHidden(() => {
                hovering = false;
                closePreview();
            });
        }
    }

    function cancelPendingViewportWait() {
        const wait = pendingViewportWait;
        if (!wait) return null;
        pendingViewportWait = null;
        if (wait.fallbackTimer) {
            window.clearTimeout(wait.fallbackTimer);
            wait.fallbackTimer = 0;
        }
        if (wait.abortController && typeof wait.abortController.abort === 'function') {
            try { wait.abortController.abort(); } catch (_) {}
        }
        if (typeof wait.cleanupListeners === 'function') {
            try { wait.cleanupListeners(); } catch (_) {}
        }
        if (wait.resizeObserver && typeof wait.resizeObserver.disconnect === 'function') {
            try { wait.resizeObserver.disconnect(); } catch (_) {}
        }
        return wait;
    }

    function deriveSnapshotEffectiveMode(snapshot: any) {
        if (!snapshot || typeof snapshot !== 'object') return null;
        if (
            snapshot.effectiveSurfaceMode === 'compact'
            || snapshot.effectiveSurfaceMode === 'full'
            || snapshot.effectiveSurfaceMode === 'minimized'
        ) {
            return snapshot.effectiveSurfaceMode;
        }
        if (
            snapshot.compactPresentation === 'minimized-self-ball'
            || snapshot.compactPresentation === 'minimized-external-ball'
            || snapshot.compactPresentation === 'minimizing'
        ) {
            return 'minimized';
        }
        if (
            snapshot.surfaceMode === 'compact'
            || snapshot.surfaceMode === 'full'
            || snapshot.surfaceMode === 'minimized'
        ) {
            return snapshot.surfaceMode;
        }
        return null;
    }

    function isHostDragRejectedResult(result: any) {
        if (isHostDragActive()) return true;
        const reason = result && typeof result.rejectedReason === 'string' ? result.rejectedReason : '';
        return reason === 'host-drag-active' || reason === 'host_drag_active';
    }

    function requestPreviewClosedShrink() {
        if (!isSameWindowHost() || !I.minimized) {
            pendingDragShrinkCleanup = false;
            return false;
        }
        if (isHostDragActive()) {
            pendingDragShrinkCleanup = true;
            return false;
        }
        pendingDragShrinkCleanup = false;
        const result = fitSameWindowView('preview-closed');
        if (!result.applied
            && (isHostDragRejectedResult(result) || isAuthoritativeSurfaceHidden())
            && isSameWindowHost()
            && I.minimized
            && !isPreviewShowing()) {
            pendingDragShrinkCleanup = true;
            return false;
        }
        return result.applied;
    }

    I.resumeDeferredMinimizedPreviewShrink = function resumeDeferredMinimizedPreviewShrink() {
        if (!pendingDragShrinkCleanup || syncingSameWindowBounds) return false;
        if (!isSameWindowHost() || !I.minimized || isPreviewShowing()) {
            pendingDragShrinkCleanup = false;
            return false;
        }
        if (panel && !panel.hidden) {
            return false;
        }
        if (isHostDragActive() || isAuthoritativeSurfaceHidden()) {
            return false;
        }
        pendingDragShrinkCleanup = false;
        const result = fitSameWindowView('preview-closed');
        if (!result.applied
            && (isHostDragRejectedResult(result) || isAuthoritativeSurfaceHidden())
            && isSameWindowHost()
            && I.minimized
            && !isPreviewShowing()) {
            pendingDragShrinkCleanup = true;
            return false;
        }
        return result.applied;
    };

    function closePreview() {
        window.clearTimeout(dismissTimer);
        stopLegacyHiddenWatch();
        if (pendingViewportWait) {
            // 还在等视口跟上就关了：不再打开，视图缩回只包着球。
            const waited = cancelPendingViewportWait();
            const waitedToOpen = Boolean(waited && waited.open && !view?.isOpen());
            if (waitedToOpen && panel) {
                panel.hidden = true;
                requestPreviewClosedShrink();
            }
        }
        const wasOpen = Boolean(view?.isOpen() || desktopRequested);
        if (view?.isOpen()) {
            const closingGeneration = previewOpenGeneration;
            // 收到一半被重摆打断也算收完了（动作停在收好的样子）；只有又打开了才不收尾。
            void view.setOpen(false).then(() => {
                if (view.isOpen() || closingGeneration !== previewOpenGeneration) return;
                panel.hidden = true;
                // 同窗：气泡收完，视图缩回只包着球。
                requestPreviewClosedShrink();
            });
        }
        if (desktopRequested) {
            desktopRequested = false;
            desktopPinned = false;
            sendGesture('dismiss');
        }
        if (wasOpen) {
            flushPreviewShownTasksSeen();
        } else {
            previewShownTerminalKeys.clear();
        }
    }

    function scheduleClose() {
        if (desktopRequested) {
            // The desktop shell owns the pinned state and ignores `leave` while pinned.
            // Keep the request alive while pinned so an outside press still sends `dismiss`.
            sendGesture('leave');
            if (!desktopPinned) {
                desktopRequested = false;
                flushPreviewShownTasksSeen();
            }
            return;
        }
        if (!usesPageBall()) return;
        window.clearTimeout(dismissTimer);
        dismissTimer = window.setTimeout(closePreview, HOVER_EXIT_MS);
    }

    function rememberRead(key: any) {
        if (!key) return;
        readKeys.delete(key);
        readKeys.add(key);
        if (readKeys.size > READ_KEY_LIMIT) readKeys.delete(readKeys.values().next().value);
    }

    function markRead(key: any) {
        if (message?.key !== key || readKeys.has(key)) return;
        rememberRead(key);
        // 只有球上的未读标记变了，气泡的内容和大小没变，不用重摆。
        requireBinding(I, 'syncMinimizedChatMessage')({ relayout: false });
    }

    function collectMinimizedCssRects(api: any, extraRects: any) {
        const rects = [];
        if (api && typeof api.collectMinimizedPageRects === 'function') {
            try {
                const collected = api.collectMinimizedPageRects({ hiddenBallToo: true });
                if (Array.isArray(collected)) {
                    for (const item of collected) {
                        const r = normalizePageRect(item);
                        if (r) rects.push(r);
                    }
                }
            } catch (_) {}
        }
        if (!rects.length) {
            const shell = typeof I.getShell === 'function' ? I.getShell() : null;
            const ballEl = handle || shell;
            if (ballEl && typeof ballEl.getBoundingClientRect === 'function') {
                const ballRect = normalizePageRect(ballEl.getBoundingClientRect());
                if (ballRect) {
                    rects.push({
                        left: ballRect.left - SAME_WINDOW_INPUT_PAD_PX,
                        top: ballRect.top - SAME_WINDOW_INPUT_PAD_PX,
                        width: ballRect.width + SAME_WINDOW_INPUT_PAD_PX * 2,
                        height: ballRect.height + SAME_WINDOW_INPUT_PAD_PX * 2,
                    });
                }
            }
            if (panel && !panel.hidden) {
                const left = parseFloat(panel.style.left);
                const top = parseFloat(panel.style.top);
                let panelRect = null;
                if (Number.isFinite(left) && Number.isFinite(top) && panel.offsetWidth > 0 && panel.offsetHeight > 0) {
                    panelRect = { left, top, width: panel.offsetWidth, height: panel.offsetHeight };
                } else if (typeof panel.getBoundingClientRect === 'function') {
                    panelRect = normalizePageRect(panel.getBoundingClientRect());
                }
                if (panelRect) {
                    rects.push({
                        left: panelRect.left - SAME_WINDOW_INPUT_PAD_PX,
                        top: panelRect.top - SAME_WINDOW_INPUT_PAD_PX,
                        width: panelRect.width + SAME_WINDOW_INPUT_PAD_PX * 2,
                        height: panelRect.height + SAME_WINDOW_INPUT_PAD_PX * 2,
                    });
                }
            }
        }
        if (Array.isArray(extraRects)) {
            for (const extra of extraRects) {
                const r = normalizePageRect(extra);
                if (r) rects.push(r);
            }
        }
        return rects;
    }

    // 同窗：本页叠在宿主窗上，视图只贴着球。气泡打开前先把视图撑到够放（球上方或下方，
    // 按工作区里哪边放得下），放好、打开以后再收紧到球加气泡；元素在屏幕上的位置不变。
    function fitSameWindowView(reason: any, extraRects?: any) {
        const emptyResult = {
            applied: false,
            viewportChanged: false,
            bounds: null,
            workArea: null,
            zoomFactor: 1,
            viewportRevision: null,
            snapshot: null,
            rejectedReason: null,
        };
        if (!isSameWindowHost() || !I.minimized || isHostDragActive()) return emptyResult;
        const api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        const proto = getSurfaceProtocol();
        const geoBefore = getSurfaceGeometry();
        const viewBefore = geoBefore?.bounds || null;
        const zoomBefore = normalizeZoomFactor(geoBefore?.zoomFactor ?? 1);

        if (hasSyncBoundsTransport() && viewBefore) {
            const rects = collectMinimizedCssRects(api, extraRects);
            if (!rects.length) return emptyResult;
            let minLeft = Infinity;
            let minTop = Infinity;
            let maxRight = -Infinity;
            let maxBottom = -Infinity;
            for (const r of rects) {
                if (r.left < minLeft) minLeft = r.left;
                if (r.top < minTop) minTop = r.top;
                if (r.left + r.width > maxRight) maxRight = r.left + r.width;
                if (r.top + r.height > maxBottom) maxBottom = r.top + r.height;
            }
            const targetBounds = {
                x: Math.floor(viewBefore.x + (minLeft - SAME_WINDOW_VIEW_PAD_PX) * zoomBefore),
                y: Math.floor(viewBefore.y + (minTop - SAME_WINDOW_VIEW_PAD_PX) * zoomBefore),
                width: Math.max(1, Math.ceil((maxRight - minLeft + SAME_WINDOW_VIEW_PAD_PX * 2) * zoomBefore)),
                height: Math.max(1, Math.ceil((maxBottom - minTop + SAME_WINDOW_VIEW_PAD_PX * 2) * zoomBefore)),
            };
            let reply = null;
            syncingSameWindowBounds = true;
            try {
                if (proto && typeof proto.syncBounds === 'function') {
                    reply = proto.syncBounds({ bounds: targetBounds, reason }, { reason });
                } else if (api && typeof api.syncBounds === 'function') {
                    reply = api.syncBounds({ bounds: targetBounds, reason }, { reason });
                }
            } catch (_) {
                reply = null;
            } finally {
                syncingSameWindowBounds = false;
            }
            const isObjectReply = Boolean(reply && typeof reply === 'object');
            const explicitlyRejected = reply === false
                || (isObjectReply && (reply.ok === false || reply.accepted === false));
            if (isObjectReply && !explicitlyRejected) {
                if (reason !== 'preview-room') {
                    pendingDragShrinkCleanup = false;
                }
                if (api && typeof api.refreshMinimizedInputRects === 'function') {
                    try { api.refreshMinimizedInputRects(reason); } catch (_) {}
                }
                const geoAfter = getSurfaceGeometry();
                const afterBounds = normalizeRect(reply.snapshot?.bounds)
                    || normalizeRect(reply.bounds)
                    || geoAfter?.bounds
                    || null;
                const afterWorkArea = normalizeRect(reply.snapshot?.workArea)
                    || geoAfter?.workArea
                    || null;
                const afterZoom = normalizeZoomFactor(
                    reply.snapshot?.zoomFactor ?? geoAfter?.zoomFactor ?? zoomBefore
                );
                const rawRev = reply.snapshot?.viewportRevision ?? reply.viewportRevision ?? geoAfter?.viewportRevision;
                const viewportRevision = normalizeViewportRevision(rawRev);
                const sizeChanged = Boolean(
                    afterBounds
                    && (afterBounds.width !== viewBefore.width || afterBounds.height !== viewBefore.height)
                );
                const zoomChanged = Math.abs(afterZoom - zoomBefore) > 1e-4;
                const viewportChanged = reply.viewportChanged === true || sizeChanged || zoomChanged;
                return {
                    applied: true,
                    viewportChanged,
                    bounds: afterBounds,
                    workArea: afterWorkArea,
                    zoomFactor: afterZoom,
                    viewportRevision,
                    snapshot: reply.snapshot || null,
                };
            }
            if (explicitlyRejected || isHostDragActive() || !I.minimized || isAuthoritativeSurfaceHidden()) {
                const rejectedReason = isObjectReply && typeof reply.reason === 'string' ? reply.reason : null;
                return rejectedReason ? { ...emptyResult, rejectedReason } : emptyResult;
            }
        }

        if (!api || typeof api.fitMinimized !== 'function') return emptyResult;
        syncingSameWindowBounds = true;
        try {
            const legacyReply = api.fitMinimized({ reason, extraRects });
            if (legacyReply === false) return emptyResult;
        } catch (_) {
            return emptyResult;
        } finally {
            syncingSameWindowBounds = false;
        }
        if (reason !== 'preview-room') {
            pendingDragShrinkCleanup = false;
        }
        const geoAfter = getSurfaceGeometry();
        const afterBounds = geoAfter?.bounds || null;
        const sizeChanged = Boolean(
            viewBefore && afterBounds
            && (afterBounds.width !== viewBefore.width || afterBounds.height !== viewBefore.height)
        );
        const afterZoom = normalizeZoomFactor(geoAfter?.zoomFactor ?? zoomBefore);
        const zoomChanged = Math.abs(afterZoom - zoomBefore) > 1e-4;
        return {
            applied: true,
            viewportChanged: sizeChanged || zoomChanged,
            bounds: afterBounds,
            workArea: geoAfter?.workArea || null,
            zoomFactor: afterZoom,
            viewportRevision: geoAfter?.viewportRevision ?? null,
            snapshot: null,
        };
    }

    // 现在的内容有多高。还没打开时面板是藏着的，先放出来排一次版再藏回去，都在这一拍里，不会画到屏幕上。
    function measureContentHeight() {
        if (!panel || !view) return SAME_WINDOW_PREVIEW_MAX_HEIGHT;
        const wasHidden = panel.hidden;
        if (wasHidden) {
            panel.style.setProperty('--message-available-inline-size', SAME_WINDOW_PREVIEW_MAX_WIDTH + 'px');
            // 上一条收成的宽度不算数：按它折行会多折几行，量高了。摆的时候会重新收（fitWidth）。
            panel.style.removeProperty('--message-fit-inline-size');
            panel.hidden = false;
        }
        const height = view.preferredHeight();
        if (wasHidden) panel.hidden = true;
        return Number.isFinite(height) && height > 0 ? height : SAME_WINDOW_PREVIEW_MAX_HEIGHT;
    }

    // 返回同窗腾地方后的几何与视口变化状态（含 DIP bounds / zoomFactor / viewportRevision）。
    function reserveSameWindowPreviewRoom() {
        if (!isSameWindowHost() || !handle || !I.minimized) {
            return {
                applied: false,
                viewportChanged: false,
                bounds: null,
                workArea: null,
                zoomFactor: 1,
                viewportRevision: null,
                snapshot: null,
            };
        }
        const gap = 8;
        const ball = typeof I.getMinimizedBallAnchorRect === 'function'
            ? I.getMinimizedBallAnchorRect(handle)
            : handle.getBoundingClientRect();
        const width = SAME_WINDOW_PREVIEW_MAX_WIDTH + 2 * gap;
        const height = SAME_WINDOW_PREVIEW_MAX_HEIGHT + 2 * gap;
        const geo = getSurfaceGeometry();
        const workArea = geo?.workArea || null;
        const viewBounds = geo?.bounds || null;
        const zoomFactor = normalizeZoomFactor(geo?.zoomFactor ?? 1);
        // 工作区在球上方、下方各剩多少（DIP -> CSS px）。和 placePreview 一样挑：上方够就放上方，不够就放宽敞的那边。
        const above = workArea && viewBounds
            ? ball.top - (workArea.y - viewBounds.y) / zoomFactor
            : Infinity;
        const below = workArea && viewBounds
            ? (workArea.y + workArea.height - viewBounds.y) / zoomFactor - ball.bottom
            : 0;
        // 内容没有最大的样子那么高时，上方放得下它就放上方。和 placePreview 同一个算法，不然腾的是下方，摆的时候也只能摆下方。
        const showAbove = above - 2 * gap >= Math.min(height - 2 * gap, measureContentHeight()) || above >= below;
        const ballCenter = (ball.left + ball.right) / 2;
        // 这一边没有最大的样子那么高时，只要到工作区边上为止（最少留多少和 placePreview 一样）。
        const roomHeight = Math.min(height, Math.max(80, showAbove ? above : below));
        const room = {
            left: ballCenter - width / 2,
            top: showAbove ? ball.top - roomHeight : ball.bottom,
            width,
            height: roomHeight,
        };
        return fitSameWindowView('preview-room', [room]);
    }

    function readViewportSize() {
        const viewport = window.visualViewport;
        return {
            width: viewport?.width ?? document.documentElement.clientWidth,
            height: viewport?.height ?? document.documentElement.clientHeight,
        };
    }

    // 本页 CSS 视口是否已匹配目标 DIP bounds / zoomFactor（容差 2px）。
    function isViewportMatched(bounds: any, zoomFactor: any) {
        if (!bounds) return true;
        const z = normalizeZoomFactor(zoomFactor);
        const expectedW = bounds.width / z;
        const expectedH = bounds.height / z;
        const { width, height } = readViewportSize();
        return Math.abs(width - expectedW) <= SAME_WINDOW_VIEWPORT_TOLERANCE_PX
            && Math.abs(height - expectedH) <= SAME_WINDOW_VIEWPORT_TOLERANCE_PX;
    }

    function extractHostSessionKey(snapshot: any) {
        if (!snapshot || typeof snapshot !== 'object') return null;
        const raw = snapshot.hostSession !== undefined && snapshot.hostSession !== null
            ? String(snapshot.hostSession).trim()
            : (snapshot.epoch !== undefined && snapshot.epoch !== null ? String(snapshot.epoch).trim() : '');
        return raw || null;
    }

    function readCurrentHostSessionKey() {
        const proto = getSurfaceProtocol();
        if (!proto || typeof proto.getLatestSnapshot !== 'function') return null;
        return extractHostSessionKey(proto.getLatestSnapshot());
    }

    function closeStaleHostSessionPreviewLocally({ resetHover = true } = {}) {
        window.clearTimeout(dismissTimer);
        if (resetHover) hovering = false;
        stopLegacyHiddenWatch();
        previewOpenGeneration += 1;
        const wasOpen = Boolean(view?.isOpen());
        if (wasOpen) {
            void view.setOpen(false);
        }
        if (panel) {
            panel.hidden = true;
        }
        if (wasOpen) {
            flushPreviewShownTasksSeen();
        } else {
            previewShownTerminalKeys.clear();
        }
    }

    function syncCommittedHostSession(sessionKey: any) {
        if (!sessionKey) return false;
        const changed = lastCommittedHostSession !== sessionKey;
        if (changed) {
            lastCommittedViewportRevision = -1;
            pendingDragShrinkCleanup = false;
        }
        lastCommittedHostSession = sessionKey;
        return changed;
    }

    function reportViewportCommitted(viewportRevision: any) {
        if (!Number.isFinite(viewportRevision) || viewportRevision < 0) return;
        const sessionAtSend = readCurrentHostSessionKey();
        syncCommittedHostSession(sessionAtSend);
        const normalizedRevision = Math.floor(viewportRevision);
        const proto = getSurfaceProtocol();
        if (!proto || typeof proto.dispatchCommand !== 'function') return;
        if (typeof proto.isSnapshotDriven === 'function' && !proto.isSnapshotDriven()) return;
        const { width, height } = readViewportSize();
        const actualCssWidth = Number.isFinite(width) && width >= 0 ? Math.round(width) : 0;
        const actualCssHeight = Number.isFinite(height) && height >= 0 ? Math.round(height) : 0;
        const recordAcceptedCommit = (reply: any) => {
            const accepted = reply === true
                || Boolean(reply && typeof reply === 'object'
                    && (reply.accepted === true || (reply.accepted === undefined && reply.ok === true)));
            if (!accepted) return;
            const currentSession = readCurrentHostSessionKey();
            syncCommittedHostSession(currentSession);
            if (currentSession !== sessionAtSend) return;
            lastCommittedViewportRevision = Math.max(lastCommittedViewportRevision, normalizedRevision);
        };
        try {
            const result = proto.dispatchCommand({
                kind: 'report-viewport-committed',
                viewportRevision: normalizedRevision,
                actualCssWidth,
                actualCssHeight,
            });
            if (result && typeof result.then === 'function') {
                void result.then(recordAcceptedCommit, () => {});
            } else {
                recordAcceptedCommit(result);
            }
        } catch (_) {}
    }

    // A5.1 严格 fast-path 门控：仅当无挂起等待、本次未改尺寸、viewportRevision 已提交且当前视口已匹配，
    // 才允许同步排版打开；否则走事件驱动等待 + 150ms 安全兜底。
    function canUseSyncFastPath(syncResult: any) {
        if (pendingViewportWait) return false;
        if (!syncResult || syncResult.viewportChanged) return false;
        syncCommittedHostSession(readCurrentHostSessionKey());
        const geo = getSurfaceGeometry();
        const targetBounds = syncResult.bounds || geo?.bounds || null;
        const targetZoom = normalizeZoomFactor(syncResult.zoomFactor ?? geo?.zoomFactor ?? 1);
        const rawRev = syncResult.viewportRevision ?? geo?.viewportRevision;
        const targetRevision = normalizeViewportRevision(rawRev);
        if (targetRevision !== null && targetRevision !== lastCommittedViewportRevision) {
            return false;
        }
        return isViewportMatched(targetBounds, targetZoom);
    }

    function cancelStaleHostSessionViewportWait(sessionKey: any, { resetHover = true } = {}) {
        if (!pendingViewportWait || !sessionKey) return false;
        if (pendingViewportWait.hostSession === sessionKey) return false;
        cancelPendingViewportWait();
        closeStaleHostSessionPreviewLocally({ resetHover });
        return true;
    }

    // 视口就绪（或 150ms 安全兜底到期）：按权威几何排版一次、打开一次、收紧视图。
    function settlePendingViewportWait(matched: any) {
        const wait = cancelPendingViewportWait();
        if (!wait) return;
        const currentSession = readCurrentHostSessionKey();
        if (currentSession && currentSession !== wait.hostSession) {
            closeStaleHostSessionPreviewLocally();
            return;
        }
        if (matched && wait.targetRevision !== null) {
            reportViewportCommitted(wait.targetRevision);
        }
        if (!panel || !canPreview() || !hasPreviewContent() || (panel.hidden && !wait.open)) {
            if (wait.open && !view?.isOpen()) {
                hovering = false;
                stopLegacyHiddenWatch();
                if (panel) panel.hidden = true;
                if (I.minimized) {
                    requestPreviewClosedShrink();
                }
            } else if (view?.isOpen() && (!canPreview() || !hasPreviewContent())) {
                hovering = false;
                closePreview();
            }
            return;
        }
        panel.hidden = false;
        placePreview();
        if (wait.open) void view.setOpen(true);
        fitSameWindowView(wait.reason);
        // 推迟打开的气泡到这时才真的显示出来：当时的任务和回复到这时才算看过。
        if (wait.open && view.isOpen()) {
            recordPreviewShownTasks(getTasksPreview());
            if (message?.key) markRead(message.key);
        }
    }

    function armPendingViewportFallbackTimer(wait: any) {
        if (!wait) return;
        if (wait.fallbackTimer) {
            window.clearTimeout(wait.fallbackTimer);
            wait.fallbackTimer = 0;
        }
        wait.fallbackTimer = window.setTimeout(() => {
            if (pendingViewportWait !== wait) return;
            const latestGeo = getSurfaceGeometry();
            const boundsToCheck = latestGeo?.bounds || wait.targetBounds;
            const zoomToCheck = normalizeZoomFactor(latestGeo?.zoomFactor ?? wait.targetZoom);
            const matchedAtFallback = isViewportMatched(boundsToCheck, zoomToCheck);
            if (matchedAtFallback) {
                const latestRev = normalizeViewportRevision(latestGeo?.viewportRevision);
                if (latestRev !== null) {
                    wait.targetRevision = latestRev;
                }
            }
            settlePendingViewportWait(matchedAtFallback);
        }, SAME_WINDOW_VIEWPORT_FALLBACK_MS);
    }

    function waitForSameWindowViewport(reason: any, open: any, syncResult: any) {
        const currentSession = readCurrentHostSessionKey();
        syncCommittedHostSession(currentSession);
        cancelStaleHostSessionViewportWait(currentSession);
        const geo = getSurfaceGeometry();
        const targetBounds = syncResult?.bounds || geo?.bounds || null;
        const targetZoom = normalizeZoomFactor(syncResult?.zoomFactor ?? geo?.zoomFactor ?? 1);
        const rawRev = syncResult?.viewportRevision ?? geo?.viewportRevision;
        const targetRevision = normalizeViewportRevision(rawRev);

        if (pendingViewportWait) {
            const activeWait = pendingViewportWait;
            const boundsChanged = Boolean(
                targetBounds && activeWait.targetBounds
                && (targetBounds.width !== activeWait.targetBounds.width
                    || targetBounds.height !== activeWait.targetBounds.height)
            );
            const revChanged = targetRevision !== null && targetRevision !== activeWait.targetRevision;
            activeWait.reason = reason;
            activeWait.open = activeWait.open || open;
            if (targetBounds) activeWait.targetBounds = targetBounds;
            activeWait.targetZoom = targetZoom;
            if (targetRevision !== null) activeWait.targetRevision = targetRevision;
            if (syncResult?.viewportChanged) activeWait.viewportChanged = true;
            if (syncResult?.viewportChanged || boundsChanged || revChanged) {
                armPendingViewportFallbackTimer(activeWait);
            }
            if (!activeWait.viewportChanged && isViewportMatched(activeWait.targetBounds, activeWait.targetZoom)) {
                settlePendingViewportWait(true);
            }
            return;
        }

        const initialViewport = readViewportSize();
        const wait: any = {
            reason,
            open,
            hostSession: currentSession,
            targetBounds,
            targetZoom,
            targetRevision,
            viewportChanged: Boolean(syncResult?.viewportChanged),
            initialViewport,
            fallbackTimer: 0,
            abortController: null,
            cleanupListeners: null,
            resizeObserver: null,
        };
        pendingViewportWait = wait;

        // B7.2 同步复检：尺寸未变且当前 CSS 视口已匹配目标尺寸（如首次打开时 revision 未提交，
        // 不会触发 ResizeObserver/resize）时立刻同步就绪并上报 report-viewport-committed；
        // 若 viewportChanged === true，不在此短路，避免误把收紧前的旧大视口当作新尺寸。
        if (!wait.viewportChanged && isViewportMatched(wait.targetBounds, wait.targetZoom)) {
            settlePendingViewportWait(true);
            return;
        }

        const checkMatched = () => {
            if (pendingViewportWait !== wait) return;
            const latestGeo = getSurfaceGeometry();
            const boundsToCheck = latestGeo?.bounds || wait.targetBounds;
            const zoomToCheck = normalizeZoomFactor(latestGeo?.zoomFactor ?? wait.targetZoom);
            if (isViewportMatched(boundsToCheck, zoomToCheck)) {
                const latestRev = normalizeViewportRevision(latestGeo?.viewportRevision);
                if (latestRev !== null) {
                    wait.targetRevision = latestRev;
                }
                settlePendingViewportWait(true);
            }
        };

        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        wait.abortController = controller;
        const listenerOpts = controller ? { signal: controller.signal } : undefined;
        if (typeof window.addEventListener === 'function') {
            window.addEventListener('resize', checkMatched, listenerOpts);
        }
        const vv = window.visualViewport;
        if (vv && typeof vv.addEventListener === 'function') {
            vv.addEventListener('resize', checkMatched, listenerOpts);
        }
        wait.cleanupListeners = () => {
            if (typeof window.removeEventListener === 'function') {
                window.removeEventListener('resize', checkMatched);
            }
            if (vv && typeof vv.removeEventListener === 'function') {
                vv.removeEventListener('resize', checkMatched);
            }
        };

        if (typeof ResizeObserver === 'function' && document.documentElement) {
            try {
                let sawInitialResizeObservation = false;
                const onResizeObserver = () => {
                    if (pendingViewportWait !== wait) return;
                    if (!sawInitialResizeObservation) {
                        sawInitialResizeObservation = true;
                        if (wait.viewportChanged) {
                            const current = readViewportSize();
                            const sameAsInitial = Math.abs(current.width - wait.initialViewport.width) <= 0.5
                                && Math.abs(current.height - wait.initialViewport.height) <= 0.5;
                            if (sameAsInitial) {
                                return;
                            }
                        }
                    }
                    checkMatched();
                };
                const observer = new ResizeObserver(onResizeObserver);
                observer.observe(document.documentElement);
                wait.resizeObserver = observer;
            } catch (_) {}
        }

        armPendingViewportFallbackTimer(wait);
    }

    // 开着的气泡内容变了（新回复更长、多了任务）：同窗时先按最大的样子腾地方再摆，摆好再收紧，
    // 免得按已经收紧的视图把气泡压窄压矮。
    function replaceOpenPreview(reason: any) {
        if (!isSameWindowHost()) {
            placePreview();
            return true;
        }
        // 已经在等视口时一并等：地方已经按最大的腾好了，尺寸没变也不代表视口跟上了上一次的变化。
        const currentSession = readCurrentHostSessionKey();
        const sessionChanged = syncCommittedHostSession(currentSession);
        if (cancelStaleHostSessionViewportWait(currentSession)) {
            return false;
        }
        if (sessionChanged && (view?.isOpen() || (panel && !panel.hidden))) {
            closeStaleHostSessionPreviewLocally();
            return false;
        }
        if (pendingViewportWait) {
            waitForSameWindowViewport(reason, false, null);
            return Boolean(view.isOpen() || pendingViewportWait);
        }
        const sessionBeforeRoom = readCurrentHostSessionKey();
        const syncResult = reserveSameWindowPreviewRoom();
        const sessionAfterRoom = readCurrentHostSessionKey();
        const sessionChangedDuringRoom = Boolean(
            sessionAfterRoom && sessionAfterRoom !== sessionBeforeRoom
        );
        if (sessionChangedDuringRoom) {
            syncCommittedHostSession(sessionAfterRoom);
            closeStaleHostSessionPreviewLocally();
            return false;
        }
        if (!canPreview() || !hasPreviewContent()) {
            hovering = false;
            closePreview();
            return false;
        }
        if (!view.isOpen()) {
            hovering = false;
            if (panel) panel.hidden = true;
            if (syncResult.applied && syncResult.viewportChanged) {
                requestPreviewClosedShrink();
            }
            return false;
        }
        if (!syncResult.applied) {
            hovering = false;
            closePreview();
            return false;
        }
        if (canUseSyncFastPath(syncResult)) {
            placePreview();
            fitSameWindowView(reason);
            return view.isOpen();
        }
        waitForSameWindowViewport(reason, false, syncResult);
        return Boolean(view.isOpen() || pendingViewportWait);
    }

    function handleAuthoritativeSnapshot(snapshot: any) {
        if (!snapshot || typeof snapshot !== 'object') return;
        const incomingSession = extractHostSessionKey(snapshot);
        const sessionChanged = syncCommittedHostSession(incomingSession);
        const canceledStaleWait = cancelStaleHostSessionViewportWait(incomingSession);
        if (sessionChanged && !canceledStaleWait && (view?.isOpen() || (panel && !panel.hidden))) {
            closeStaleHostSessionPreviewLocally();
        }
        const effectiveMode = deriveSnapshotEffectiveMode(snapshot);
        if (effectiveMode && effectiveMode !== 'minimized') {
            pendingDragShrinkCleanup = false;
        }
        if (snapshot.visible === false || snapshot.hostDragActive === true) {
            if (isPreviewShowing() || desktopRequested) {
                hovering = false;
                closePreview();
            }
            return;
        }
        requireBinding(I, 'resumeDeferredMinimizedPreviewShrink')();
    }

    // 气泡里的内容自己变了大小（字体晚到、换行变了）。
    function onPreviewContentResize() {
        if (!view.isOpen()) return;
        if (!isSameWindowHost()) {
            placePreview();
            return;
        }
        // 同窗：视图已经收紧到气泡那么大，变高了要先腾地方再摆，直接摆会被裁掉。
        // 只变宽（一行字换了字体）也要重摆，气泡和尾巴是按宽度对准毛线球的。
        // 宽高都没变就不动，免得刚打开时白白多撑一次。
        if (pendingViewportWait) return;
        if (Math.abs(view.preferredHeight() - placedPreferredHeight) > 1
            || Math.abs(panel.offsetWidth - placedPanelWidth) > 1) {
            replaceOpenPreview('preview-layout');
        } else {
            // 大小不变，但字可能刚好超出或不再超出气泡，末尾的渐隐要跟着变。
            view.syncCopyOverflow();
        }
    }

    function placePreview() {
        const gap = 8;
        const ball = typeof I.getMinimizedBallAnchorRect === 'function'
            ? I.getMinimizedBallAnchorRect(handle)
            : handle.getBoundingClientRect();
        let left = 0;
        let topEdge = 0;
        let width;
        let height;
        const sameWindow = isSameWindowHost();
        const geo = sameWindow ? getSurfaceGeometry() : null;
        if (sameWindow && geo && geo.bounds) {
            // 同窗：从权威 DIP bounds + workArea 按 zoomFactor 换算 CSS 可用区域，彻底脱离陈旧 visualViewport。
            const z = normalizeZoomFactor(geo.zoomFactor);
            const viewW = geo.bounds.width / z;
            const viewH = geo.bounds.height / z;
            let availLeft = 0;
            let availTop = 0;
            let availRight = viewW;
            let availBottom = viewH;
            if (geo.workArea) {
                const waLeft = (geo.workArea.x - geo.bounds.x) / z;
                const waTop = (geo.workArea.y - geo.bounds.y) / z;
                const waRight = (geo.workArea.x + geo.workArea.width - geo.bounds.x) / z;
                const waBottom = (geo.workArea.y + geo.workArea.height - geo.bounds.y) / z;
                const interLeft = Math.max(0, waLeft);
                const interTop = Math.max(0, waTop);
                const interRight = Math.min(viewW, waRight);
                const interBottom = Math.min(viewH, waBottom);
                if (interRight - interLeft > 1 && interBottom - interTop > 1) {
                    availLeft = interLeft;
                    availTop = interTop;
                    availRight = interRight;
                    availBottom = interBottom;
                }
            }
            left = availLeft;
            topEdge = availTop;
            width = availRight - availLeft;
            height = availBottom - availTop;
        } else {
            const viewport = window.visualViewport;
            left = viewport?.offsetLeft ?? 0;
            topEdge = viewport?.offsetTop ?? 0;
            const size = readViewportSize();
            width = size.width;
            height = size.height;
        }
        const above = ball.top - topEdge - 2 * gap;
        const below = topEdge + height - ball.bottom - 2 * gap;
        panel.style.setProperty('--message-available-inline-size', Math.max(1, width - 2 * gap) + 'px');
        view.fitWidth();
        placedPreferredHeight = view.preferredHeight();
        const naturalHeight = Math.min(Math.max(1, height - 2 * gap), placedPreferredHeight);
        const showAbove = above >= naturalHeight || above >= below;
        panel.style.height = Math.min(naturalHeight, Math.max(80, showAbove ? above : below)) + 'px';
        const panelWidth = panel.offsetWidth;
        placedPanelWidth = panelWidth;
        const panelHeight = panel.offsetHeight;
        const ballCenter = (ball.left + ball.right) / 2;
        const x = Math.max(left + gap, Math.min(ballCenter - panelWidth / 2, left + width - panelWidth - gap));
        const top = showAbove ? ball.top - panelHeight - gap : ball.bottom + gap;
        panel.style.left = x + 'px';
        panel.style.top = Math.max(topEdge + gap, Math.min(top, topEdge + height - panelHeight - gap)) + 'px';
        const panelTop = parseFloat(panel.style.top);
        view.setPlacement(showAbove ? 'above' : 'below', ballCenter - x, {
            ballX: ballCenter - x,
            ballY: (ball.top + ball.bottom) / 2 - panelTop,
            ballRadius: (ball.right - ball.left) / 2,
        });
        view.syncCopyOverflow();
    }

    function showPreview(gesture: any) {
        if (!canPreview() || !hasPreviewContent()) return false;
        if (!usesPageBall()) {
            if (!desktopRequested || gesture === 'pin') desktopPinned = gesture === 'pin';
            desktopRequested = true;
            recordPreviewShownTasks(getTasksPreview());
            sendGesture(gesture);
            return true;
        }
        if (!view) {
            view = window.createNekoMinimizedMessageView({
                onGesture: (action: any) => {
                    if (action === 'dismiss') {
                        // An explicit close (Esc / close button) holds until the pointer re-enters the ball.
                        hovering = false;
                        closePreview();
                    }
                    else if (action === 'hover') window.clearTimeout(dismissTimer);
                    else if (action === 'leave' && view.isOpen() && panel.dataset.pinned !== 'true' && !hovering) scheduleClose();
                },
                onAction: handlePreviewAction,
                // 球由本页画：开合时球跟着转一圈放线、收线；没看过的小星就是飞出去的那一颗；有记号时线从另一边出来。
                getBall: () => {
                    const shell = requireBinding(I, 'getShell')();
                    const yarnBall = shell?.getAttribute?.('data-neko-yarn-skin') === 'yarn';
                    return {
                        picture: yarnBall ? shell.querySelector('.react-chat-minimized-icon') : null,
                        unread: yarnBall && shell.hasAttribute('data-minimized-message-unread'),
                        marked: Boolean(shell?.getAttribute?.('data-neko-ball-badge-mode')),
                    };
                },
            });
            panel = view.frame;
            // 摆好之前先藏着：等视口期间桌面端重量视图时，不把还没摆的气泡算进去。
            panel.hidden = true;
            panel.setAttribute('data-neko-capture-mask', 'history');
            requireBinding(I, 'getOverlay')()?.appendChild(panel);
            view.observeLayout(onPreviewContentResize);
        }
        window.clearTimeout(dismissTimer);
        const sameWindow = isSameWindowHost();
        if (sameWindow) {
            const currentSession = readCurrentHostSessionKey();
            const sessionChanged = syncCommittedHostSession(currentSession);
            const canceledStaleWait = cancelStaleHostSessionViewportWait(currentSession, { resetHover: false });
            if (sessionChanged && !canceledStaleWait && (view.isOpen() || !panel.hidden)) {
                closeStaleHostSessionPreviewLocally({ resetHover: false });
            }
        }
        if (!view.isOpen() || gesture === 'pin') {
            panel.dataset.pinned = String(gesture === 'pin');
        }
        // 同窗：已经开着就不重摆。视图已经收紧，按它重摆文字会换一种折行；内容变了走 syncMinimizedChatMessage。
        if (view.isOpen() && sameWindow) return true;
        const webPayload = buildWebPreviewPayload();
        view.update(webPayload);
        previewOpenGeneration += 1;
        if (sameWindow) {
            if (pendingViewportWait) {
                pendingDragShrinkCleanup = false;
                waitForSameWindowViewport('preview-open', true, null);
                if (!view.isOpen() && !pendingViewportWait) {
                    return false;
                }
                startLegacyHiddenWatchIfNeeded();
                return true;
            }
            const wasClosingPanel = Boolean(panel && !panel.hidden && !view.isOpen());
            const snapBeforeRoom = getSurfaceProtocol()?.getLatestSnapshot?.() || null;
            const sessionBeforeRoom = extractHostSessionKey(snapBeforeRoom);
            const hadPriorSessionContext = Boolean(snapBeforeRoom || wasClosingPanel);
            const syncResult = reserveSameWindowPreviewRoom();
            const sessionAfterRoom = readCurrentHostSessionKey();
            const sessionChangedDuringRoom = Boolean(
                hadPriorSessionContext && sessionAfterRoom && sessionAfterRoom !== sessionBeforeRoom
            );
            if (sessionChangedDuringRoom) {
                syncCommittedHostSession(sessionAfterRoom);
                closeStaleHostSessionPreviewLocally();
                return false;
            }
            // syncBounds 同步回包可能已携带 visible:false / hostDragActive:true 等状态，必须立即复核。
            if (!canPreview() || !hasPreviewContent()) {
                hovering = false;
                stopLegacyHiddenWatch();
                if (panel) panel.hidden = true;
                if (I.minimized && (
                    pendingDragShrinkCleanup
                    || wasClosingPanel
                    || (syncResult.applied && syncResult.viewportChanged)
                )) {
                    requestPreviewClosedShrink();
                }
                return false;
            }
            if (!syncResult.applied) {
                stopLegacyHiddenWatch();
                if (panel) panel.hidden = true;
                if (I.minimized && wasClosingPanel) {
                    requestPreviewClosedShrink();
                }
                return false;
            }
            pendingDragShrinkCleanup = false;
            if (!canUseSyncFastPath(syncResult)) {
                // 视口尚未匹配或 revision 未提交：走事件驱动等待（ResizeObserver + resize + 150ms 安全兜底）。
                waitForSameWindowViewport('preview-open', true, syncResult);
                if (!view.isOpen() && !pendingViewportWait) {
                    return false;
                }
            } else {
                panel.hidden = false;
                placePreview();
                void view.setOpen(true);
                fitSameWindowView('preview-open');
                if (!view.isOpen()) {
                    return false;
                }
                recordPreviewShownTasks(webPayload.tasks_preview);
                if (message?.key) markRead(message.key);
            }
            startLegacyHiddenWatchIfNeeded();
            return true;
        }
        panel.hidden = false;
        placePreview();
        void view.setOpen(true);
        recordPreviewShownTasks(webPayload.tasks_preview);
        if (message?.key) markRead(message.key);
        return true;
    }

    function clearTouch() {
        if (touch) window.clearTimeout(touch.timer);
        touch = null;
    }

    function bindBall(nextHandle: any) {
        if (!nextHandle || handle === nextHandle) return;
        handle = nextHandle;
        handle.addEventListener('pointerenter', (event: any) => {
            if (event.pointerType !== 'mouse' || event.buttons) return;
            hovering = true;
            showPreview('hover');
        });
        handle.addEventListener('pointerleave', (event: any) => {
            if (event.pointerType !== 'mouse') return;
            hovering = false;
            if (!usesPageBall() || panel?.dataset.pinned !== 'true') scheduleClose();
        });
        handle.addEventListener('focus', () => {
            if (handle.matches(':focus-visible')) showPreview('pin');
        });
        handle.addEventListener('keydown', (event: any) => {
            if (!canPreview() || !['Enter', ' '].includes(event.key)) return;
            event.preventDefault();
            requireBinding(I, 'toggleMinimized')();
        });
    }

    window.addEventListener('pointerdown', (event: any) => {
        if (!(event.target instanceof Node)) return;
        if (panel?.contains(event.target)) return;
        if (event.pointerType === 'mouse' && event.button === 0 && handle?.contains(event.target)) hovering = false;
        closePreview();
        clearTouch();
        suppressTouchEnd = false;
        if (event.pointerType !== 'touch' || !event.isPrimary || !handle?.contains(event.target) || !canPreview() || !hasPreviewContent()) return;
        touch = { id: event.pointerId, x: event.clientX, y: event.clientY };
        touch.timer = window.setTimeout(() => {
            clearTouch();
            if (!showPreview('pin')) return;
            suppressTouchEnd = true;
            // End the page-side drag without a click so releasing the long press does not restore the window.
            I.stopDrag?.({ suppressClick: true });
        }, LONG_PRESS_MS);
    }, true);
    window.addEventListener('pointermove', (event: any) => {
        if (touch?.id === event.pointerId && Math.hypot(event.clientX - touch.x, event.clientY - touch.y) >= MOVE_TOLERANCE) clearTouch();
    }, true);
    window.addEventListener('pointerup', clearTouch, true);
    window.addEventListener('pointercancel', () => {
        clearTouch();
        suppressTouchEnd = false;
    }, true);
    window.addEventListener('touchend', (event: any) => {
        if (!suppressTouchEnd) return;
        suppressTouchEnd = false;
        event.preventDefault();
    }, { capture: true, passive: false });
    window.addEventListener('contextmenu', (event: any) => {
        if ((touch || suppressTouchEnd) && handle?.contains(event.target)) event.preventDefault();
    }, true);
    window.addEventListener('keydown', (event: any) => {
        if (event.key !== 'Escape') return;
        if (pendingViewportWait?.open && !view?.isOpen()) {
            // 同窗时还在等视口跟上、没打开：Esc 直接取消这次打开。
            hovering = false;
            closePreview();
            return;
        }
        if (view?.isOpen()) view.escape();
    });
    function onViewportResize() {
        // 同窗：由 pendingViewportWait 专属的 ResizeObserver + AbortController 监听驱动，
        // 不再在空闲态按收紧后的视口重摆气泡，也无 placedTooEarly 补摆。
        // 150ms 兜底早排的几何不变式：最小化球仅用内联 left/top 定位且 syncBounds 返回前已同步触发
        // view-shift；气泡为 position:fixed + width:max-content，且 placePreview 显式写入权威 DIP
        // 换算的 --message-available-inline-size（不依赖 100vw），若内容后续仍变尺寸则由 observeLayout 补摆。
        if (isSameWindowHost()) return;
        if (view?.isOpen()) placePreview();
    }
    window.addEventListener('resize', onViewportResize);
    window.visualViewport?.addEventListener('resize', onViewportResize);
    const initialProto = getSurfaceProtocol();
    if (initialProto && typeof initialProto.subscribe === 'function') {
        initialProto.subscribe(handleAuthoritativeSnapshot);
    } else {
        window.addEventListener('neko:chat-surface-state-snapshot', (event: any) => {
            if (event && event.detail && typeof event.detail === 'object') {
                handleAuthoritativeSnapshot(event.detail);
            }
        });
    }
    syncCommittedHostSession(readCurrentHostSessionKey());
    if (typeof document.addEventListener === 'function') {
        document.addEventListener('visibilitychange', () => {
            if (document.hidden && (isPreviewShowing() || desktopRequested)) {
                hovering = false;
                closePreview();
            } else if (!document.hidden) {
                requireBinding(I, 'resumeDeferredMinimizedPreviewShrink')();
            }
        });
    }
    window.addEventListener('react-chat-window:closed', closePreview);
    window.addEventListener('react-chat-window:minimized-message-preview-read', (event: any) => markRead(event.detail?.key));
    window.addEventListener('react-chat-window:messages-replaced', (event: any) => {
        restoredReplyKeys = event.detail?.historyRestore === true
            ? new Set(event.detail.restoredReplyKeys)
            : null;
        if (event.detail?.conversationReset === true) readKeys.clear();
        // A snapshot can include the reply already shown as unread.
        if (message) restoredReplyKeys?.delete(message.key);
    });
    window.addEventListener('react-chat-window:messages-cleared', () => {
        restoredReplyKeys = null;
        readKeys.clear();
    });
    // 网页里她和聊天在同一页；桌面端她在另一页，走广播。
    window.addEventListener('neko-head-words', (event: any) => handleHeadWords(event.detail));
    if (window.__NEKO_MULTI_WINDOW__ === true && typeof window.BroadcastChannel === 'function') {
        try {
            const channel = new window.BroadcastChannel('neko_head_words');
            channel.onmessage = (event: any) => handleHeadWords(event.data);
        } catch (_) { /* 没有广播就照平常亮 */ }
    }
    window.addEventListener('localechange', () => requireBinding(I, 'syncMinimizedChatMessage')());
    window.addEventListener('neko-theme-changed', () => requireBinding(I, 'syncMinimizedChatMessage')());

    I.reopenMinimizedMessageAfterDrag = function (clientX: any, clientY: any) {
        hovering = handle?.contains(document.elementFromPoint(clientX, clientY)) === true;
        if (hovering) showPreview('hover');
    };

    // relayout：气泡的内容可能变了，开着的要重摆。
    I.syncMinimizedChatMessage = function ({ relayout = true } = {}) {
        const shell = requireBinding(I, 'getShell')();
        if (!shell) return;
        const minimized = isYarnBall();
        if (!minimized) {
            pendingDragShrinkCleanup = false;
            rememberRead(message?.key);
            if (desktopRequested || isPreviewShowing()) closePreview();
            hovering = false;
            clearTouch();
        } else {
            bindBall(requireBinding(I, 'getHeader')());
        }
        const tasksPreview = getTasksPreview();
        const hasContent = Boolean(message) || tasksPreview.length > 0;
        // 只压住正在头边说的这一轮：上一条没看过的、没有轮次的，照平常亮（键的写法见 MinimizedChatMessageReport.tsx）
        const beingSaid = headWordsTurnId !== null && message?.key === 'turn:' + headWordsTurnId;
        const unread = minimized && !!message && !readKeys.has(message.key) && !beingSaid;
        shell.toggleAttribute('data-minimized-message-unread', unread);
        shell.toggleAttribute('data-minimized-message-available', minimized && hasContent);
        if (handle) {
            if (minimized) {
                handle.removeAttribute('aria-hidden');
                handle.tabIndex = 0;
                handle.setAttribute('role', 'button');
                const restore = requireBinding(I, 'getI18nText')('chat.reactWindowRestore', 'Restore chat window');
                const newMessage = requireBinding(I, 'getI18nText')('chat.minimizedNewMessage', 'New message');
                handle.setAttribute('aria-label', unread ? newMessage + '. ' + restore : restore);
            } else {
                handle.setAttribute('aria-hidden', 'true');
                ['role', 'tabindex', 'aria-label'].forEach(attribute => handle.removeAttribute(attribute));
            }
        }
        if (usesPageBall()) {
            if (relayout && !syncingSameWindowBounds && isPreviewShowing()) {
                if (hasContent) {
                    const updatedPayload = buildWebPreviewPayload();
                    view.update(updatedPayload);
                    const replaced = replaceOpenPreview('preview-update');
                    // 还在等着打开（没显示过）或预留失败关闭时不记，打开时按当时的内容记。
                    if (replaced && view.isOpen()) recordPreviewShownTasks(updatedPayload.tasks_preview);
                } else {
                    closePreview();
                }
            }
            return;
        }
        if (desktopRequested && minimized && hasContent) {
            recordPreviewShownTasks(tasksPreview);
        }
        const next = minimized && hasContent ? {
            ...(message || { key: '', text: '' }),
            ...getPreviewLabels(),
            tasks_preview: tasksPreview,
            unread,
            newMessageLabel: requireBinding(I, 'getI18nText')('chat.minimizedNewMessage', 'New message'),
            dark: document.documentElement.dataset.theme === 'dark',
        } : null;
        if (!next && !published) return;
        if (next && published && JSON.stringify(next) === JSON.stringify(published)) return;
        published = next;
        requireBinding(I, 'dispatchHostEvent')('minimized-message-preview-change', { message: next });
    };

    I.handleMinimizedChatMessageChange = function (next) {
        message = next;
        if (message && restoredReplyKeys?.has(message.key)) {
            rememberRead(message.key);
            // Keep the other restored keys: a withdrawn reply can bring an older restored one back.
            restoredReplyKeys.delete(message.key);
        }
        requireBinding(I, 'syncMinimizedChatMessage')();
        if (!hasPreviewContent()) {
            if (desktopRequested || isPreviewShowing()) closePreview();
        } else if (isPreviewShowing()) {
            // 上面已经按新内容重摆过。还在等着打开（没显示过）时不算读过，打开时再标。
            if (message?.key && view?.isOpen()) markRead(message.key);
        } else if (hovering && !desktopRequested) {
            showPreview('hover');
        }
    };
}
