/**
 * resize-drag-and-api.ts
 * Host-side controller for the exported React chat window.
 *
 * Contract copied from the original entrypoint:
 * - Dynamically loads the React bundle if needed
 * - Owns window open/close/minimize/drag state
 * - Owns chat view props + messages state
 * - Exposes a stable bridge for host code / IPC adapters
 */
import { getChatHostContext, requireBinding, requireHostFields } from './context';
import { bindSeatCaptions } from './seat-caption';
import type { ChatSurfaceSnapshot } from '@neko/shared-contracts/chat-surface-protocol';
import type { GameWindowDetail, ReactMessageHost, TurnStartDetail } from '../chat/adapter-contracts';
import type { ChatHost, DetailEvent } from '../media/app-buttons-contracts';
import type {
    CompactDragTarget, PointerPosition, DragStart, DragStop, DragState, SameWindowChatApi, DragProtocol,
    ViewShift, DesktopCompactLayout, CompactResize, IdleChange, IdleBall, PairMove, ComposerVisibility,
    TutorialEvent, CaptionUpdate, TurnEnd, BubbleWait, HostMessage, IncomingMessage, Attachments,
    ViewProps, AvatarInteraction, HostCallbacks, AudioTargetOptions, GalgameOptions, TranslateOptions,
    LeaseInput, LeaseRelease, HistorySnapshot,
} from './host-contracts';

declare const window: Pick<Window, 'addEventListener' | 'dispatchEvent' | 'innerWidth' | 'innerHeight'> & {
    reactChatWindowHost?: Partial<ChatHost & ReactMessageHost>;
    __nekoIdleChatLifecycleSequence?: number;
    nekoChatSurfaceProtocol?: DragProtocol;
    nekoTerminalControl?: { isReadonly(): boolean };
    _chatAdapterActive?: boolean;
    __nekoDesktopCompactLayout?: DesktopCompactLayout;
    shouldKeepVoiceComposerHidden?(): boolean;
    appState?: { isRecording?: boolean; voiceChatActive?: boolean; voiceStartPending?: boolean };
    isMicStarting?: boolean;
    __nekoGoodbyeChatComposerHidden?: ComposerVisibility;
    waitForStorageLocationStartupBarrier?(): Promise<unknown>;
    __nekoStorageLocationStartupBarrier?: Promise<unknown>;
    __NEKO_IS_ELECTRON_PET__?: boolean;
    nekoChatHistory?: { connect(host: { getMessages(): HostMessage[]; restore(snapshot: HistorySnapshot): void }): void };
};

function hasBoundsSync(bridge: unknown): boolean {
    return !!bridge && typeof bridge === 'object' && 'syncBounds' in bridge && typeof bridge.syncBounds === 'function';
}

export function initResizeDragAndApi(): void {
    window.reactChatWindowHost = window.reactChatWindowHost || {};
    const I = getChatHostContext(window);
    var CLICK_THRESHOLD = 5; // px – 移动距离低于此值视为点击

    // Under Track 1A protocol v1 authoritative snapshots, same-window mode is
    // strictly determined by `snapshot.hostKind !== 'standalone'` (never hardcode
    // `hostKind === 'pet'`), falling back to legacy `__NEKO_SAME_WINDOW_CHAT__`
    // before the first snapshot arrives or on legacy desktop shells.
    var legacyIsSameWindowChatHost = typeof I.isSameWindowChatHost === 'function'
        ? I.isSameWindowChatHost
        : null;
    I.isSameWindowChatHost = function isSameWindowChatHost() {
        if (
            I.surfaceProtocol
            && typeof I.surfaceProtocol.hasAuthoritativeSnapshot === 'function'
            && I.surfaceProtocol.hasAuthoritativeSnapshot()
        ) {
            var hostKind = typeof I.surfaceProtocol.getHostKind === 'function'
                ? I.surfaceProtocol.getHostKind()
                : null;
            if (hostKind !== null) {
                return I.surfaceProtocol.isSameWindowHostKind(hostKind);
            }
        }
        return legacyIsSameWindowChatHost ? !!legacyIsSameWindowChatHost() : false;
    };

    function connectSurfaceProtocolAndAdapters() {
        if (I.surfaceProtocol && typeof I.surfaceProtocol.connect === 'function') {
            I.surfaceProtocol.connect();
        }
        if (I.standaloneWindowAdapter && typeof I.standaloneWindowAdapter.init === 'function') {
            I.standaloneWindowAdapter.init();
        }
        if (I.legacyDesktopShim && typeof I.legacyDesktopShim.init === 'function') {
            I.legacyDesktopShim.init();
        }
        if (I.gameLeaseBridge && typeof I.gameLeaseBridge.init === 'function') {
            I.gameLeaseBridge.init();
        }
    }

    function getCurrentIdleChatLifecycleSequence() {
        var sequence = Number(window.__nekoIdleChatLifecycleSequence);
        return Number.isSafeInteger(sequence) && sequence > 0 ? sequence : 0;
    }

    function dispatchMinimizedYarnDragPhase(phase: 'start' | 'move' | 'end' | 'cancel', dragState: DragState | null, shell: HTMLElement | null) {
        if (!dragState || !dragState.minimizedYarn || !shell || typeof window.dispatchEvent !== 'function') return;
        var rect = shell.getBoundingClientRect();
        if (!rect || rect.width <= 0 || rect.height <= 0) return;
        // 同窗：拖球挪的是整块视图，球在页面里不动；按屏幕坐标报位置，线头才会甩。
        var offsetX = 0;
        var offsetY = 0;
        var screenRect = {
            left: rect.left,
            top: rect.top,
            width: rect.width,
            height: rect.height
        };
        if (dragState.sameWindowView) {
            var geo = typeof I.getSurfaceGeometry === 'function' ? I.getSurfaceGeometry() : null;
            var api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
            if (!geo && api && typeof api.getGeometry === 'function') {
                try { geo = api.getGeometry(); } catch (_) { geo = null; }
            }
            var viewBounds = (geo && geo.bounds) || (api && typeof api.getBounds === 'function' ? api.getBounds() : null);
            var rawZoom = geo && Number(geo.zoomFactor);
            var zoom = Number.isFinite(rawZoom) && rawZoom! > 0 ? Math.max(0.25, Math.min(5, rawZoom!)) : 1;
            if (viewBounds) {
                offsetX = viewBounds.x;
                offsetY = viewBounds.y;
            }
            screenRect = {
                left: rect.left * zoom + offsetX,
                top: rect.top * zoom + offsetY,
                width: rect.width * zoom,
                height: rect.height * zoom
            };
        }
        window.dispatchEvent(new CustomEvent('neko:chat-yarn-user-drag', {
            detail: {
                phase: phase,
                sessionId: dragState.yarnSessionId,
                source: 'react-chat-window',
                coordinateSpace: dragState.sameWindowView ? 'screen' : 'viewport',
                moved: dragState.moved === true,
                lifecycleSequence: dragState.yarnLifecycleSequence,
                screenRect: screenRect,
                timestamp: Date.now()
            }
        }));
    }

    function isCompactDragSurfaceTarget(target: CompactDragTarget) {
        if (!target || typeof target.closest !== 'function') return false;
        if (target.closest('[data-compact-no-drag="true"]')) return false;
        return !!target.closest('[data-compact-drag-surface="true"]');
    }

    // A tutorial can temporarily dock the Web full panel. A press on
    // that panel owns neither its saved position nor its saved size.
    let pendingDockDrag = false, pendingDockResize = false;

    function startDrag(clientX: number, clientY: number, options?: DragStart) {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;
        if (requireBinding(I, 'isYuiGuideDragLocked')()) return;
        if (typeof I.isHostDragActive === 'function' && I.isHostDragActive()) return;
        var startProtoSnap = I.surfaceProtocol && typeof I.surfaceProtocol.getLatestSnapshot === 'function'
            ? I.surfaceProtocol.getLatestSnapshot()
            : null;
        if (startProtoSnap && startProtoSnap.hostDragActive === true) return;

        var opts = options || {};
        var surfaceMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
        var isMinimized = surfaceMode === 'minimized';
        var compactSurface = !!(opts.compactSurface && surfaceMode === 'compact');
        var rect = shell.getBoundingClientRect();
        // 同窗：收起后的球在视图里不动，拖它就是挪整块视图（按屏幕坐标算，视图在光标底下跟着走）。
        var sameWindowApi = isMinimized && typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
        var startGeo = sameWindowApi
            ? (typeof I.getSurfaceGeometry === 'function'
                ? I.getSurfaceGeometry()
                : (typeof sameWindowApi.getGeometry === 'function' ? sameWindowApi.getGeometry() : null))
            : null;
        var sameWindowView = sameWindowApi
            && Number.isFinite(opts.screenX) && Number.isFinite(opts.screenY)
            ? ((startGeo && startGeo.bounds) || (typeof sameWindowApi.getBounds === 'function' ? sameWindowApi.getBounds() : null))
            : null;
        I.dragState = {
            sameWindowView: sameWindowView,
            // 同窗：光标拖出视图所在那块屏时交给桌面端读光标挪视图（hostDrag），视图换到那块屏的宿主窗。
            hostDrag: false,
            touch: opts.touch === true,
            startScreenX: sameWindowView ? opts.screenX! : null,
            startScreenY: sameWindowView ? opts.screenY! : null,
            // 同窗：按下时抓在视图里的哪一点（页面坐标）。交给桌面端时一起给过去，桌面端按
            // 「光标减抓点」放视图，交接时视图卡在屏边的那段差值不会一直带着。
            grabClientX: clientX,
            grabClientY: clientY,
            pointerOffsetX: clientX - rect.left,
            pointerOffsetY: clientY - rect.top,
            startClientX: clientX,
            startClientY: clientY,
            compactSurface: compactSurface,
            moved: false,
            minimizedYarn: !!(isMinimized && (typeof I.usesPageMinimizedBall === 'function'
                ? I.usesPageMinimizedBall()
                : !(typeof I.isElectronChatWindow === 'function' && I.isElectronChatWindow()))),
            yarnLifecycleSequence: getCurrentIdleChatLifecycleSequence(),
            yarnSessionId: `react-yarn:${Date.now()}:${(I.yarnDragSequence = (I.yarnDragSequence || 0) + 1)}`
        };

        pendingDockDrag = surfaceMode === 'full' && shell.dataset?.yui15Dock === 'fixed';
        shell.classList.add('is-dragging');
        document.body.classList.add('react-chat-window-dragging');
        if (compactSurface) {
            requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
        }
        dispatchMinimizedYarnDragPhase('start', I.dragState, shell);
    }

    // 光标是不是已经离开视图所在那块屏的工作区（本页挪视图时桌面端就夹在这里面，出了它视图跟不上）。
    // 不看宿主窗的范围：游戏模式下宿主窗是跟着视图走的小窗，只有视图那么大。
    // 用视图的屏幕原点加页面坐标，不用事件的 screenX：它在 Windows 上实测已经含视图偏移
    // （Electron 41.2.0），在 macOS 上没测过。
    function isPointerOffSameWindowHost(api: SameWindowChatApi, clientX: number, clientY: number) {
        if (!Number.isFinite(clientX) || !Number.isFinite(clientY)) return false;
        var geo = typeof I.getSurfaceGeometry === 'function' ? I.getSurfaceGeometry() : null;
        if (!geo && typeof api.getGeometry === 'function') {
            try { geo = api.getGeometry(); } catch (_) { geo = null; }
        }
        var view = (geo && geo.bounds) || (typeof api.getBounds === 'function' ? api.getBounds() : null);
        var area = (geo && geo.workArea) || (typeof api.getWorkArea === 'function' ? api.getWorkArea() : null);
        if (!view || !area) return false;
        var rawZoom = geo && Number(geo.zoomFactor);
        var zoom = Number.isFinite(rawZoom) && rawZoom! > 0 ? Math.max(0.25, Math.min(5, rawZoom!)) : 1;
        var x = view.x + clientX * zoom;
        var y = view.y + clientY * zoom;
        return x < area.x || y < area.y || x >= area.x + area.width || y >= area.y + area.height;
    }

    function updateDrag(clientX: number, clientY: number, screenX?: number, screenY?: number) {
        if (!I.dragState) return;
        if (requireBinding(I, 'isYuiGuideDragLocked')()) {
            // 教程接管期强制中断拖拽：抑制后续 toggleMinimized，避免最小化球被误展开
            requireBinding(I, 'stopDrag')({ suppressClick: true });
            return;
        }

        var sameWindowView = I.dragState.sameWindowView;
        if (sameWindowView && Number.isFinite(screenX) && Number.isFinite(screenY)) {
            var sdx = screenX! - I.dragState.startScreenX!;
            var sdy = screenY! - I.dragState.startScreenY!;
            if (Math.abs(sdx) > CLICK_THRESHOLD || Math.abs(sdy) > CLICK_THRESHOLD) {
                I.dragState.moved = true;
            }
            if (!I.dragState.moved) return;
            var api = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
            var dragProto = I.surfaceProtocol || (typeof window !== 'undefined' && window.nekoChatSurfaceProtocol) || null;
            var latestSnap = dragProto && typeof dragProto.getLatestSnapshot === 'function'
                ? dragProto.getLatestSnapshot()
                : null;
            var hostDragOwned = I.dragState.hostDrag === true
                || (latestSnap && latestSnap.hostDragActive === true)
                || (typeof I.isHostDragActive === 'function' && I.isHostDragActive());
            // 桌面端在挪视图：暂停本页写入；仅在本次手势已成功交接宿主拖拽（dragState.hostDrag === true）
            // 时转发触点，避免未交接的本地触屏手势把坐标误发给无关的宿主拖拽。
            if (hostDragOwned) {
                if (I.dragState.hostDrag === true && I.dragState.touch && api && typeof api.moveHostDrag === 'function') {
                    api.moveHostDrag({ clientX: clientX, clientY: clientY });
                }
                dispatchMinimizedYarnDragPhase('move', I.dragState, requireBinding(I, 'getShell')());
                return;
            }
            // 同一块屏里照常由本页按屏幕坐标挪视图。光标离开视图所在那块屏（拖过屏）时才交给桌面端：
            // 视图要换到那块屏的宿主窗，换窗以后这一页不一定还收得到 mousemove，之后由桌面端读光标挪、
            // 发现松手。旧桌面端没有这个接口时一直由本页挪（拖不过屏）。
            if (api && typeof api.beginHostDrag === 'function'
                && isPointerOffSameWindowHost(api, clientX, clientY)
                && api.beginHostDrag({
                    clientX: clientX,
                    clientY: clientY,
                    touch: I.dragState.touch,
                    grabClientX: I.dragState.grabClientX,
                    grabClientY: I.dragState.grabClientY
                })) {
                I.dragState.hostDrag = true;
                dispatchMinimizedYarnDragPhase('move', I.dragState, requireBinding(I, 'getShell')());
                return;
            }
            if (api) {
                // 大小按视图现在的：拖动途中气泡收完，视图只变小、原点没动时没有通知，按起拖时的会又撑回去。
                var nowGeo = typeof I.getSurfaceGeometry === 'function'
                    ? I.getSurfaceGeometry()
                    : (typeof api.getGeometry === 'function' ? api.getGeometry() : null);
                var viewNow = (nowGeo && nowGeo.bounds) || (typeof api.getBounds === 'function' ? api.getBounds() : null);
                var nextDragBounds = {
                    x: Math.round(sameWindowView.x + sdx),
                    y: Math.round(sameWindowView.y + sdy),
                    width: (viewNow || sameWindowView).width,
                    height: (viewNow || sameWindowView).height
                };
                var canSyncDragBounds = !!(
                    dragProto
                    && typeof dragProto.isSnapshotDriven === 'function'
                    && dragProto.isSnapshotDriven()
                    && typeof dragProto.syncBounds === 'function'
                    && (
                        typeof api.syncBounds === 'function'
                        || (typeof dragProto.getDesktopChatSurface === 'function'
                            && dragProto.getDesktopChatSurface()
                            && hasBoundsSync(dragProto.getDesktopChatSurface()))
                    )
                );
                if (canSyncDragBounds) {
                    dragProto!.syncBounds({ bounds: nextDragBounds, reason: 'ball-drag' }, { shift: false, reason: 'ball-drag' });
                } else if (typeof api.setBounds === 'function') {
                    api.setBounds(nextDragBounds, { shift: false, reason: 'ball-drag' });
                }
            }
            dispatchMinimizedYarnDragPhase('move', I.dragState, requireBinding(I, 'getShell')());
            return;
        }

        var dx = clientX - I.dragState.startClientX;
        var dy = clientY - I.dragState.startClientY;
        if (Math.abs(dx) > CLICK_THRESHOLD || Math.abs(dy) > CLICK_THRESHOLD) {
            I.dragState.moved = true;
        }

        if (I.dragState.compactSurface && !I.dragState.moved) return;
        if (pendingDockDrag) {
            if (!I.dragState.moved) return;
            const shell = requireBinding(I, 'getShell')();
            if (shell?.dataset.yui15Dock !== 'fixed' || shell.dataset.chatSurfaceMode !== 'full') return;
            shell.dataset.yui15Dock = 'moved';
            pendingDockDrag = false;
        }

        var left = clientX - I.dragState.pointerOffsetX;
        var top = clientY - I.dragState.pointerOffsetY;
        if (I.dragState.compactSurface) {
            requireBinding(I, 'applyCompactSurfacePosition')(left, top);
            return;
        }
        var clamped = requireBinding(I, 'clampPosition')(left, top);
        requireBinding(I, 'applyPosition')(clamped.left, clamped.top);
        dispatchMinimizedYarnDragPhase('move', I.dragState, requireBinding(I, 'getShell')());
    }

    // 同窗：桌面端读到主键松开时收尾。只有桌面端带回了松手时光标在本页的位置，才按一次 mouseup
    // 收尾（光标在球上就照常重开悬停气泡）；没带就只收拖动，不拿球心去冒充松手点，免得光标不在球上
    // 也把悬停气泡强开、之后收不到 pointerleave 关不掉。
    function finishSameWindowHostDragRelease(detail?: Partial<PointerPosition>) {
        if (!I.dragState || !I.dragState.hostDrag) return;
        var clientX = detail ? Number(detail.clientX) : NaN;
        var clientY = detail ? Number(detail.clientY) : NaN;
        if (Number.isFinite(clientX) && Number.isFinite(clientY)) {
            requireBinding(I, 'stopDrag')({ type: 'mouseup', button: 0, clientX: clientX, clientY: clientY });
            return;
        }
        requireBinding(I, 'stopDrag')({});
    }

    I.stopDrag = function stopDrag(options?: DragStop) {
        if (!I.dragState) return;
        var opts = options || {};
        var changedTouch = opts.changedTouches && opts.changedTouches.length > 0 ? opts.changedTouches[0] : null;

        var wasMoved = I.dragState.moved;
        var wasCompactSurface = !!I.dragState.compactSurface;
        var completedDragState = I.dragState;
        if (completedDragState.hostDrag) {
            // 停掉桌面端挪视图（松手是桌面端先发现的话这里什么都不做），视图位置随之同步回来。
            var hostDragApi = typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
            if (hostDragApi && typeof hostDragApi.endHostDrag === 'function') hostDragApi.endHostDrag();
        }

        var shell = requireBinding(I, 'getShell')();
        var currentSurfaceMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
        var isMinimized = currentSurfaceMode === 'minimized';
        var isShellBall = typeof I.isShellMinimized === 'function' && I.isShellMinimized();
        var isRenderedShellBall = !!(
            shell && shell.classList && typeof shell.classList.contains === 'function'
            && shell.classList.contains('is-minimized')
        );
        if (shell) {
            shell.classList.remove('is-dragging');
            var rect = shell.getBoundingClientRect();
            // 最小化态下不持久化悬浮球坐标到展开态存储，
            // 否则 restorePosition 会把完整窗口放到悬浮球位置
            // 移动端坐标也不持久化，避免污染桌面端保存的位置
            // full 是可拖动的完整窗口：拖完记住位置，刷新/展开后回到这里（不再每次居中）。
            if (!pendingDockDrag && !isMinimized && !isShellBall && !requireBinding(I, 'isMobileWidth')() && currentSurfaceMode === 'full') {
                requireBinding(I, 'rememberExpandedShellPosition')(rect.left, rect.top);
                requireBinding(I, 'persistPosition')(rect.left, rect.top);
            }
            dispatchMinimizedYarnDragPhase(opts.suppressClick ? 'cancel' : 'end', completedDragState, shell);
        }

        I.dragState = null;
        document.body.classList.remove('react-chat-window-dragging');
        if (completedDragState.hostDrag && typeof I.resumeDeferredElectronIdleDockPosition === 'function') {
            I.resumeDeferredElectronIdleDockPosition();
        }
        if (wasCompactSurface && wasMoved) {
            var compactRect = requireBinding(I, 'getCurrentCompactSurfaceRect')();
            if (compactRect) {
                if (typeof I.noteCompactSurfaceManualDragRelease === 'function') {
                    I.noteCompactSurfaceManualDragRelease(compactRect);
                }
                requireBinding(I, 'dispatchCompactSurfaceLayoutChange')(compactRect);
            }
        }

        // 移动过的拖拽不该再变成点击：吞掉 mouseup 落点补发的那一次 click。
        if (wasMoved) {
            requireBinding(I, 'armDragReleaseClickGuard')();
            if ((isMinimized || isRenderedShellBall) && opts.type === 'mouseup' && opts.button === 0 && !opts.suppressClick) {
                I.reopenMinimizedMessageAfterDrag?.(opts.clientX, opts.clientY);
            }
        }
        if (completedDragState.hostDrag && typeof I.resumeDeferredMinimizedPreviewShrink === 'function') {
            I.resumeDeferredMinimizedPreviewShrink();
        }

        // 最小化状态下，未发生拖拽移动 → 视为点击，恢复窗口
        // 但 suppressClick=true（如教程接管强制中断）时不触发，避免误展开
        if ((isMinimized || isRenderedShellBall) && !wasMoved && !opts.suppressClick) {
            if (changedTouch && requireBinding(I, 'isMobileWidth')()) {
                requireBinding(I, 'armMobileExpandClickGuard')(changedTouch.clientX, changedTouch.clientY);
            }
            requireBinding(I, 'toggleMinimized')();
        }
    }

    function bindDragging() {
        var header = requireBinding(I, 'getHeader')();
        if (!header) return;

        header.addEventListener('mousedown', function (event: MouseEvent) {
            if (event.button !== 0) return;
            var closeButton = requireBinding(I, '$')('reactChatWindowCloseButton');
            if (closeButton && closeButton.contains(event.target as Node | null)) return;
            var minimizeButton = requireBinding(I, '$')('reactChatWindowMinimizeButton');
            if (minimizeButton && minimizeButton.contains(event.target as Node | null)) return;
            var avatarHeaderBtn = requireBinding(I, '$')('avatarPreviewHeaderButton');
            if (avatarHeaderBtn && avatarHeaderBtn.contains(event.target as Node | null)) return;
            startDrag(event.clientX, event.clientY, { screenX: event.screenX, screenY: event.screenY });
            event.preventDefault();
        });

        // touchstart 不 preventDefault：让浏览器自行决定是滚动还是点击，
        // 真正进入拖拽后由 touchmove（passive: false）阻止滚动即可。
        header.addEventListener('touchstart', function (event: TouchEvent) {
            var closeButton = requireBinding(I, '$')('reactChatWindowCloseButton');
            if (closeButton && closeButton.contains(event.target as Node | null)) return;
            var minimizeButton = requireBinding(I, '$')('reactChatWindowMinimizeButton');
            if (minimizeButton && minimizeButton.contains(event.target as Node | null)) return;
            var avatarHeaderBtn = requireBinding(I, '$')('avatarPreviewHeaderButton');
            if (avatarHeaderBtn && avatarHeaderBtn.contains(event.target as Node | null)) return;
            if (!event.touches || event.touches.length === 0) return;
            startDrag(event.touches[0].clientX, event.touches[0].clientY, {
                screenX: event.touches[0].screenX,
                screenY: event.touches[0].screenY,
                touch: true
            });
        }, { passive: true });

        document.addEventListener('mousedown', function (event) {
            if (event.button !== 0) return;
            if (requireBinding(I, 'isElectronChatWindow')()) return;
            if (!isCompactDragSurfaceTarget(event.target)) return;
            startDrag(event.clientX, event.clientY, {
                compactSurface: true
            });
            event.preventDefault();
            event.stopPropagation();
        }, true);

        document.addEventListener('touchstart', function (event) {
            if (requireBinding(I, 'isElectronChatWindow')()) return;
            if (!isCompactDragSurfaceTarget(event.target)) return;
            if (!event.touches || event.touches.length === 0) return;
            startDrag(event.touches[0].clientX, event.touches[0].clientY, {
                compactSurface: true
            });
            // Do not preventDefault on touchstart: a stationary tap on the
            // compact capsule must still synthesize click so React can enter
            // input mode. Real drags are blocked in touchmove below.
        }, { capture: true, passive: true });

        document.addEventListener('mousemove', function (event) {
            if (!I.dragState) return;
            if (I.dragState.minimizedYarn) {
                if (I.dragState.touch) return;
                // 屏幕边缘松手可能漏掉 mouseup。鼠标回来时先检查主键，避免悬停也挪动球或触发跨屏拖动。
                // 已交给桌面端的跨屏拖动由它回传松手坐标，不能被先到的悬停事件取消。
                if (!I.dragState.hostDrag && (event.buttons & 1) === 0) {
                    requireBinding(I, 'stopDrag')({ suppressClick: true });
                    return;
                }
            }
            updateDrag(event.clientX, event.clientY, event.screenX, event.screenY);
        });

        // 同窗：拖球途中视图被别的原因换了原点和大小（比如按下时开始收的气泡收完、视图缩回只包着球），
        // 球在屏幕上不动、页面里的位置被挪过。拖动的起点跟着同一个平移改，球才继续跟着光标、
        // 也不会把视图撑回按下时那么大。
        window.addEventListener('neko:same-window-chat-view-shift', function (event: DetailEvent<ViewShift>) {
            var detail = event && event.detail;
            var view = I.dragState && I.dragState.sameWindowView;
            if (!view || !detail || !detail.bounds) return;
            var dx = Number(detail.dx) || 0;
            var dy = Number(detail.dy) || 0;
            var geo = typeof I.getSurfaceGeometry === 'function' ? I.getSurfaceGeometry() : null;
            var rawZoom = detail.zoomFactor !== undefined ? Number(detail.zoomFactor) : (geo && Number(geo.zoomFactor));
            var zoom = Number.isFinite(rawZoom) && rawZoom! > 0 ? Math.max(0.25, Math.min(5, rawZoom!)) : 1;
            I.dragState!.sameWindowView = {
                x: view.x - dx,
                y: view.y - dy,
                width: Number(detail.bounds.width) || view.width,
                height: Number(detail.bounds.height) || view.height
            };
            if (Number.isFinite(I.dragState!.grabClientX)) I.dragState!.grabClientX += dx / zoom;
            if (Number.isFinite(I.dragState!.grabClientY)) I.dragState!.grabClientY += dy / zoom;
        });

        // 同窗：桌面端挪视图途中，换到别的屏以后本页可能收不到 mousemove；视图每挪一次桌面端都会
        // 同步几何，这里照样甩线头。松手由桌面端读主键发现，通知过来收尾（见 finishSameWindowHostDragRelease）。
        window.addEventListener('neko:same-window-chat-geometry', function () {
            if (!I.dragState || !I.dragState.hostDrag) return;
            // 教程接管：和 updateDrag 一样当场中断（换屏后本页可能收不到 mousemove，不能只靠那边）。
            if (requireBinding(I, 'isYuiGuideDragLocked')()) {
                requireBinding(I, 'stopDrag')({ suppressClick: true });
                return;
            }
            dispatchMinimizedYarnDragPhase('move', I.dragState, requireBinding(I, 'getShell')());
        });
        window.addEventListener('neko:same-window-chat-host-drag-release', function (event: DetailEvent<Partial<PointerPosition>>) {
            finishSameWindowHostDragRelease(event && event.detail);
        });

        document.addEventListener('touchmove', function (event) {
            if (!I.dragState || !event.touches || event.touches.length === 0) return;
            // chat.html 不走 mobile 路径，保留原 passive: true 语义，不吞原生滚动。
            if (!requireBinding(I, 'isElectronChatWindow')()) event.preventDefault();
            updateDrag(event.touches[0].clientX, event.touches[0].clientY, event.touches[0].screenX, event.touches[0].screenY);
        }, { passive: false });

        document.addEventListener('mouseup', requireBinding(I, 'stopDrag'));
        document.addEventListener('touchend', function (event) {
            requireBinding(I, 'stopDrag')({ changedTouches: event.changedTouches });
        });
        document.addEventListener('touchcancel', function (event) {
            requireBinding(I, 'stopDrag')({ changedTouches: event.changedTouches, suppressClick: true });
        });

        // React 侧工具轮盘原点「按住拖动文本框」手势：轮盘 / toggle 是 no-drag，宿主的
        // mousedown 命中判定不会自动起拖，所以由 React 检测到拖动意图后派发该事件，这里
        // 以按下点为锚启动 compact surface 拖拽，复用上面的全局 mousemove/mouseup（含落点
        // click 守卫）。Electron 下由 preload-chat-react.js 用原生窗口拖拽接管，这里早退。
        window.addEventListener('neko:compact-surface-drag-grab', function (event: DetailEvent<Partial<PointerPosition>>) {
            if (requireBinding(I, 'isElectronChatWindow')()) return;
            if (requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'compact') return;
            var detail = event && event.detail ? event.detail : {};
            if (!Number.isFinite(detail.clientX) || !Number.isFinite(detail.clientY)) return;
            startDrag(detail.clientX!, detail.clientY!, { compactSurface: true });
        });
        // 网页漏掉 mouseup 时，和 React 一起结束这次拖动，避免鼠标回来后聊天条继续跟随。
        window.addEventListener('neko:compact-surface-drag-end', function (event: DetailEvent<{ reason?: string }>) {
            if (!I.dragState?.compactSurface || I.dragState.hostDrag || requireBinding(I, 'isElectronChatWindow')()) return;
            var reason = event.detail?.reason;
            if (reason === 'window-blur' || reason === 'buttons-release') {
                requireBinding(I, 'stopDrag')({ suppressClick: true });
            }
        });
    }

    var MIN_WIDTH = 320;
    var MIN_HEIGHT = 280;
    var GALGAME_MIN_HEIGHT = 420;
    var RESIZE_DIRECTIONS = ['n', 's', 'w', 'e', 'nw', 'ne', 'sw', 'se'];

    function getDesktopMinHeight() {
        if (!requireBinding(I, 'getEffectiveGalgameEnabled')()) return MIN_HEIGHT;
        // 与 CSS 的 galgame min-height 对齐，避免拖拽时 JS 先把高度压到 280px。
        return Math.min(GALGAME_MIN_HEIGHT, Math.max(MIN_HEIGHT, window.innerHeight - 22));
    }

    function createResizeEdges() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        RESIZE_DIRECTIONS.forEach(function (dir) {
            var edge = document.createElement('div');
            edge.className = 'react-chat-resize-edge react-chat-resize-' + dir;
            edge.dataset.resizeDir = dir;
            shell!.appendChild(edge);
        });
    }

    function startResize(clientX: number, clientY: number, direction: string) {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;
        // 教程接管期禁止 resize，否则用户拉伸会让教程锚点和高亮错位
        if (requireBinding(I, 'isYuiGuideDragLocked')()) return;
        // 手机端仅允许向上拖动调整高度（北侧边缘）
        if (requireBinding(I, 'isMobileWidth')() && direction !== 'n') return;
        if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'minimized') return;

        var rect = shell.getBoundingClientRect();
        pendingDockResize = shell.dataset?.chatSurfaceMode === 'full' && !!shell.dataset.yui15Dock;
        I.resizeState = {
            dir: direction,
            startX: clientX,
            startY: clientY,
            origLeft: rect.left,
            origTop: rect.top,
            origWidth: rect.width,
            origHeight: rect.height
        };

        document.body.classList.add('react-chat-window-resizing');
    }

    function updateResize(clientX: number, clientY: number) {
        if (!I.resizeState) return;
        // 教程接管期强制中断 resize，与 updateDrag 的 lock 行为对称
        if (requireBinding(I, 'isYuiGuideDragLocked')()) {
            stopResize();
            return;
        }

        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        var dx = clientX - I.resizeState.startX;
        var dy = clientY - I.resizeState.startY;
        var dir = I.resizeState.dir;
        if (pendingDockResize) {
            const horizontal = /[ew]/.test(dir), vertical = /[ns]/.test(dir);
            if (!(horizontal && Math.abs(dx) > CLICK_THRESHOLD || vertical && Math.abs(dy) > CLICK_THRESHOLD)) return;
            if (!shell.dataset.yui15Dock || shell.dataset.chatSurfaceMode !== 'full') return;
            delete shell.dataset.yui15Dock;
            pendingDockResize = false;
            // Never save the tutorial's limit on an axis the user didn't resize.
            const real = shell.getBoundingClientRect();
            if (!horizontal) {
                I.resizeState.origWidth = real.width;
                I.resizeState.origLeft = Math.min(I.resizeState.origLeft, window.innerWidth - real.width);
            }
            if (!vertical) {
                I.resizeState.origHeight = real.height;
                I.resizeState.origTop = Math.min(I.resizeState.origTop, window.innerHeight - real.height);
            }
        }

        var newLeft = I.resizeState.origLeft;
        var newTop = I.resizeState.origTop;
        var newWidth = I.resizeState.origWidth;
        var newHeight = I.resizeState.origHeight;

        // 手机端仅处理高度变化
        var mobile = requireBinding(I, 'isMobileWidth')();

        if (!mobile && dir.indexOf('e') !== -1) {
            newWidth = Math.max(MIN_WIDTH, I.resizeState.origWidth + dx);
        }
        if (!mobile && dir.indexOf('w') !== -1) {
            var proposedWidth = I.resizeState.origWidth - dx;
            if (proposedWidth >= MIN_WIDTH) {
                newWidth = proposedWidth;
                newLeft = I.resizeState.origLeft + dx;
            } else {
                newWidth = MIN_WIDTH;
                newLeft = I.resizeState.origLeft + I.resizeState.origWidth - MIN_WIDTH;
            }
        }
        var desktopMinHeight = getDesktopMinHeight();

        if (!mobile && dir.indexOf('s') !== -1) {
            newHeight = Math.max(desktopMinHeight, I.resizeState.origHeight + dy);
        }
        if (dir.indexOf('n') !== -1) {
            var minH = mobile ? requireBinding(I, 'MOBILE_MIN_HEIGHT') : desktopMinHeight;
            var proposedHeight = I.resizeState.origHeight - dy;
            if (proposedHeight >= minH) {
                newHeight = proposedHeight;
                newTop = I.resizeState.origTop + dy;
            } else {
                newHeight = minH;
                newTop = I.resizeState.origTop + I.resizeState.origHeight - minH;
            }
        }

        // Clamp to viewport
        newLeft = Math.max(0, Math.min(newLeft, window.innerWidth - 50));
        newTop = Math.max(0, Math.min(newTop, window.innerHeight - 50));
        newWidth = Math.min(newWidth, window.innerWidth);
        newHeight = Math.min(newHeight, window.innerHeight);

        if (mobile) {
            // 手机端：更新高度和 top，保持 CSS 控制的 left/width
            var maxMobileH = requireBinding(I, 'getMobileMaxHeight')();
            var clampedH = Math.min(newHeight, maxMobileH);
            // 高度被截断时重新计算 top，保持面板底部不动
            if (clampedH < newHeight) {
                newTop = window.innerHeight - clampedH;
            }
            shell.style.height = clampedH + 'px';
            // 设置 top 并清除 bottom，使北侧拖拽正确向上扩展
            shell.style.top = newTop + 'px';
            shell.style.bottom = 'auto';
        } else {
            shell.style.width = newWidth + 'px';
            shell.style.height = newHeight + 'px';
            shell.style.left = newLeft + 'px';
            shell.style.top = newTop + 'px';
            shell.style.transform = 'none';
        }
    }

    function stopResize() {
        requireHostFields(I, 'MOBILE_HEIGHT_STORAGE_KEY');
        if (!I.resizeState) return;

        var shell = requireBinding(I, 'getShell')();
        if (shell && !pendingDockResize) {
            var rect = shell.getBoundingClientRect();
            if (requireBinding(I, 'isMobileWidth')()) {
                // 手机端：保存用户设置的高度，恢复底部锚定
                I.mobileUserHeight = Math.round(rect.height);
                shell.style.removeProperty('top');
                shell.style.removeProperty('bottom');
                try {
                    localStorage.setItem(I.MOBILE_HEIGHT_STORAGE_KEY, String(I.mobileUserHeight));
                } catch (_) {}
            } else if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'full') {
                // full 是可调整大小的完整窗口：记住尺寸与位置，刷新/展开后还原。
                requireBinding(I, 'persistPosition')(rect.left, rect.top);
                requireBinding(I, 'persistSize')(rect.width, rect.height);
                requireBinding(I, 'rememberExpandedShellPosition')(rect.left, rect.top);
            }
        }

        I.resizeState = null;
        document.body.classList.remove('react-chat-window-resizing');
    }

    function bindResizing() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        shell.addEventListener('mousedown', function (event: MouseEvent) {
            if (event.button !== 0) return;
            var target: (EventTarget & Partial<Pick<HTMLElement, 'dataset'>>) | null = event.target;
            if (!target || !target.dataset || !target.dataset.resizeDir) return;
            startResize(event.clientX, event.clientY, target.dataset.resizeDir);
            event.preventDefault();
        });

        shell.addEventListener('touchstart', function (event: TouchEvent) {
            var target: (EventTarget & Partial<Pick<HTMLElement, 'dataset'>>) | null = event.target;
            if (!target || !target.dataset || !target.dataset.resizeDir) return;
            if (!event.touches || event.touches.length === 0) return;
            startResize(event.touches[0].clientX, event.touches[0].clientY, target.dataset.resizeDir);
            // chat.html 保留原 passive 语义；只在真正进入 resize（非 chat.html）才吞事件。
            if (I.resizeState && !requireBinding(I, 'isElectronChatWindow')()) event.preventDefault();
        }, { passive: false });

        document.addEventListener('mousemove', function (event) {
            if (!I.resizeState) return;
            updateResize(event.clientX, event.clientY);
        });

        document.addEventListener('touchmove', function (event) {
            if (!I.resizeState || !event.touches || event.touches.length === 0) return;
            if (!requireBinding(I, 'isElectronChatWindow')()) event.preventDefault();
            updateResize(event.touches[0].clientX, event.touches[0].clientY);
        }, { passive: false });

        document.addEventListener('mouseup', stopResize);
        document.addEventListener('touchend', stopResize);
        document.addEventListener('touchcancel', stopResize);
    }

    function bindBridgeEvents() {
        bindSeatCaptions(I);
        window.addEventListener(I.EVENT_PREFIX + 'set-messages', function (event: DetailEvent<{ messages?: IncomingMessage[] }>) {
            requireBinding(I, 'setMessages')(event.detail && event.detail.messages);
        });

        window.addEventListener(I.EVENT_PREFIX + 'append-message', function (event: DetailEvent<{ message?: IncomingMessage }>) {
            requireBinding(I, 'appendMessage')(event.detail && event.detail.message);
        });

        window.addEventListener(I.EVENT_PREFIX + 'update-message', function (event: DetailEvent<{ messageId?: string; patch?: IncomingMessage }>) {
            var detail = event.detail || {};
            requireBinding(I, 'updateMessage')(detail.messageId, detail.patch);
        });

        window.addEventListener(I.EVENT_PREFIX + 'remove-message', function (event: DetailEvent<{ messageId?: string }>) {
            requireBinding(I, 'removeMessage')(event.detail && event.detail.messageId);
        });

        window.addEventListener(I.EVENT_PREFIX + 'clear-messages', function () {
            requireBinding(I, 'clearMessages')();
        });

        window.addEventListener('chat-avatar-display-updated', requireBinding(I, 'refreshAssistantAvatarUrls'));
        window.addEventListener('chat-avatar-preview-updated', requireBinding(I, 'refreshAssistantAvatarUrls'));
        window.addEventListener('chat-avatar-preview-cleared', requireBinding(I, 'refreshAssistantAvatarUrls'));
        window.addEventListener('neko:tutorial-chat-identity-changed', requireBinding(I, 'refreshAssistantAvatarUrls'));
        window.addEventListener('user-avatar-updated', requireBinding(I, 'refreshUserAvatarUrls'));

        window.addEventListener(I.EVENT_PREFIX + 'set-view-props', function (event: DetailEvent<{ viewProps?: ViewProps }>) {
            requireBinding(I, 'setViewProps')(event.detail && event.detail.viewProps);
        });

        window.addEventListener(I.EVENT_PREFIX + 'set-composer-attachments', function (event: DetailEvent<{ attachments?: Attachments }>) {
            requireBinding(I, 'setComposerAttachments')(event.detail && event.detail.attachments);
        });

        window.addEventListener(I.EVENT_PREFIX + 'set-composer-hidden', function (event: DetailEvent<ComposerVisibility>) {
            requireBinding(I, 'setComposerHidden')(event.detail && event.detail.hidden);
        });

        window.addEventListener(I.EVENT_PREFIX + 'set-goodbye-composer-hidden', function (event: DetailEvent<ComposerVisibility>) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
            requireBinding(I, 'setGoodbyeComposerHidden')(!!detail.hidden, detail.reason || 'bridge');
        });

        window.addEventListener(I.EVENT_PREFIX + 'set-galgame-mode', function (event: DetailEvent<{ enabled?: boolean; persist?: boolean }>) {
            var detail = event.detail || {};
            requireBinding(I, 'setGalgameModeEnabled')(!!detail.enabled, { persist: detail.persist !== false });
        });

        ['live2d-floating-buttons-ready', 'vrm-model-loaded', 'mmd-model-loaded'].forEach(function (eventName) {
            window.addEventListener(eventName, requireBinding(I, 'revealPendingCompactSurfaceOpen'));
        });

        window.addEventListener('neko:tutorial-started', function (event: TutorialEvent) {
            var detail = event && event.detail ? event.detail : {};
            if (detail.page !== 'home' || detail.yui15 === true) return;
            requireBinding(I, 'setHomeTutorialInteractionLocked')(true, 'tutorial-started');
            requireBinding(I, 'setHomeTutorialInputLocked')(true, 'tutorial-started');
            requireBinding(I, 'setGalgameModeTemporarilyDisabled')(true);
        });

        window.addEventListener('neko:tutorial-completed', function (event: TutorialEvent) {
            var detail = event && event.detail ? event.detail : {};
            if (detail.page !== 'home' || detail.yui15 === true) return;
            requireBinding(I, 'setHomeTutorialInputLocked')(false, 'tutorial-completed');
            requireBinding(I, 'setHomeTutorialInteractionLocked')(false, 'tutorial-completed');
            requireBinding(I, 'setGalgameModeTemporarilyDisabled')(false);
        });

        window.addEventListener('neko:tutorial-skipped', function (event: TutorialEvent) {
            var detail = event && event.detail ? event.detail : {};
            if (detail.page !== 'home' || detail.yui15 === true) return;
            requireBinding(I, 'setHomeTutorialInputLocked')(false, 'tutorial-skipped');
            requireBinding(I, 'setHomeTutorialInteractionLocked')(false, 'tutorial-skipped');
            requireBinding(I, 'setGalgameModeTemporarilyDisabled')(false);
        });

        window.addEventListener('neko:tutorial-ended-without-completion', function (event: TutorialEvent) {
            var detail = event && event.detail ? event.detail : {};
            if (detail.page !== 'home' || detail.yui15 === true) return;
            requireBinding(I, 'setHomeTutorialInputLocked')(false, 'tutorial-ended-without-completion');
            requireBinding(I, 'setHomeTutorialInteractionLocked')(false, 'tutorial-ended-without-completion');
            requireBinding(I, 'setGalgameModeTemporarilyDisabled')(false);
        });

        window.addEventListener('neko:new-user-icebreaker-reset', function () {
            requireBinding(I, 'clearChoicePromptBySource')('new_user_icebreaker', 'new-user-icebreaker-reset');
        });

        window.addEventListener('neko:icebreaker-galgame-handoff', function (event: DetailEvent<{ messageId?: string; sessionId?: string }>) {
            requireHostFields(I, 'state');
            var detail = event && event.detail && typeof event.detail === 'object'
                ? event.detail
                : {};
            var messageId = String(detail.messageId || '');
            if (!messageId) return;
            if (detail.sessionId) {
                requireBinding(I, 'clearIcebreakerChoicePrompt')(String(detail.sessionId));
            }
            requireBinding(I, 'rememberIcebreakerGalgameHandoff')(messageId);
            if (!I.state.galgameModeEnabled) return;
            var overlay = requireBinding(I, 'getOverlay')();
            if (!overlay || overlay.hidden) return;
            var seqAtSchedule = I.state._galgameRequestSeq;
            requireBinding(I, 'waitForAssistantBubblesFlushed')(4000).then(function (drainResult: BubbleWait) {
                requireHostFields(I, 'state');
                if (drainResult && drainResult.cancelled === true) {
                    if (typeof I.handleCancelledGalgameBubbleWait === 'function') {
                        I.handleCancelledGalgameBubbleWait(seqAtSchedule);
                    }
                    return;
                }
                if (!I.state.galgameModeEnabled) return;
                if (I.state._galgameRequestSeq !== seqAtSchedule) return;
                var overlayNow = requireBinding(I, 'getOverlay')();
                if (!overlayNow || overlayNow.hidden) return;
                if (I.state.pendingIcebreakerGalgameHandoffMessageId !== messageId) return;
                requireBinding(I, 'fetchPendingIcebreakerGalgameHandoffOrLatest')();
            });
        });

        function isNewUserIcebreakerTurnEndEvent(event: DetailEvent<TurnEnd>) {
            var detail = event && event.detail && typeof event.detail === 'object'
                ? event.detail
                : {};
            if (detail.source === 'new_user_icebreaker') return true;
            var meta = detail.meta && typeof detail.meta === 'object' ? detail.meta : {};
            if (meta.source === 'new_user_icebreaker' || meta.kind === 'new_user_icebreaker') {
                return true;
            }
            var metaEvent = meta.event && typeof meta.event === 'object' ? meta.event : {};
            return metaEvent.source === 'new_user_icebreaker';
        }

        // Bridge non-adapter compact caption events (e.g. icebreaker / cross-window relay)
        // and turn lifecycle events into the host ChatStore caption slice (#4918 B5).
        window.addEventListener('neko-compact-caption-update', function (event: DetailEvent<CaptionUpdate>) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            if (!detail || detail.__syncedToStore === true) return;
            var turnId = detail.turnId ? String(detail.turnId) : '';
            var text = typeof detail.text === 'string' ? detail.text : '';
            var rawSegmentId = detail.segmentId !== undefined ? detail.segmentId : detail.segmentIndex;
            var segmentId = rawSegmentId !== undefined && rawSegmentId !== null && rawSegmentId !== ''
                ? String(rawSegmentId)
                : null;
            if (!turnId || !text) return;
            if (typeof I.setCompactCaption === 'function') {
                var isReplay = detail.__replay === true;
                I.setCompactCaption({
                    turnId: turnId,
                    segmentId: segmentId,
                    text: text,
                    pauses: detail.pauses,
                    isEnded: isReplay ? detail.isEnded === true : false,
                    isTurnEnded: isReplay ? detail.isTurnEnded === true : false
                });
            }
        });

        window.addEventListener('neko-assistant-turn-start', function (event: DetailEvent<TurnStartDetail>) {
            requireHostFields(I, 'state');
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            var nextTurnId = detail && detail.turnId ? String(detail.turnId) : '';
            var meta = detail && detail.meta && typeof detail.meta === 'object' ? detail.meta : null;
            var mirror = meta && meta.mirror && typeof meta.mirror === 'object' ? meta.mirror : null;
            var gameRoute = meta && meta.game_route && typeof meta.game_route === 'object' ? meta.game_route : null;
            var metaSource = meta && meta.source ? String(meta.source).trim() : '';
            var isGameMirror = metaSource === 'game_route'
                || metaSource === 'game_llm'
                || metaSource === 'game-llm-result'
                || Boolean(gameRoute && gameRoute.session_id);
            var rawMirroredSessionId = (mirror && mirror.session_id)
                || (gameRoute && gameRoute.session_id)
                || '';
            var mirroredSessionId = (isGameMirror && rawMirroredSessionId)
                ? String(rawMirroredSessionId).trim()
                : '';
            if (mirroredSessionId
                    && I.state._closedCompactGameSessionIds
                    && I.state._closedCompactGameSessionIds[mirroredSessionId] === true) {
                return;
            }
            I.state._compactCaptionGameSessionId = mirroredSessionId;
            if (I.state.compactCaption && (!nextTurnId || I.state.compactCaption.turnId !== nextTurnId)) {
                if (typeof I.setCompactCaption === 'function') {
                    I.setCompactCaption(null);
                }
            }
            if (typeof I.setTurnLifecycle === 'function') {
                I.setTurnLifecycle({
                    turnId: nextTurnId || ('assistant-gap-' + Date.now()),
                    acceptStreaming: true,
                    turnEnded: false
                });
            }
        });

        window.addEventListener('neko-game-window-state-change', function (event: DetailEvent<GameWindowDetail>) {
            requireHostFields(I, 'state');
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            var sessionId = detail && detail.sessionId ? String(detail.sessionId).trim() : '';
            var gameType = detail && detail.gameType ? String(detail.gameType).trim() : '';
            if (!I.state._closedCompactGameSessionIds || typeof I.state._closedCompactGameSessionIds !== 'object') {
                I.state._closedCompactGameSessionIds = Object.create(null) as Record<string, boolean>;
            }
            if (detail && detail.action === 'opened') {
                if (sessionId && gameType) {
                    I.state._activeCompactGameSessionId = sessionId;
                    delete I.state._closedCompactGameSessionIds[sessionId];
                }
                return;
            }
            if (!detail || detail.action !== 'closed') {
                return;
            }
            var trackedSessionId = I.state._compactCaptionGameSessionId
                || I.state._activeCompactGameSessionId
                || '';
            var resolvedSessionId = (sessionId && gameType)
                ? sessionId
                : (!sessionId && !gameType ? trackedSessionId : '');
            if (!resolvedSessionId) return;
            I.state._closedCompactGameSessionIds[resolvedSessionId] = true;
            if (I.state._activeCompactGameSessionId === resolvedSessionId) {
                I.state._activeCompactGameSessionId = '';
            }
            if (I.state._compactCaptionGameSessionId !== resolvedSessionId) return;
            I.state._compactCaptionGameSessionId = '';
            if (typeof I.setCompactCaption === 'function') {
                I.setCompactCaption(null);
            }
            if (typeof I.setTurnLifecycle === 'function') {
                I.setTurnLifecycle({
                    turnId: 'game-closed:' + resolvedSessionId,
                    acceptStreaming: false,
                    turnEnded: true,
                    gameClosed: true
                });
            }
        });

        function markHostCompactCaptionEnded(event: DetailEvent<TurnEnd>, isTurnEnd: boolean) {
            requireHostFields(I, 'state');
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            var endedTurnId = detail && detail.turnId ? String(detail.turnId) : '';
            if (endedTurnId
                    && I.state.compactCaption
                    && I.state.compactCaption.turnId === endedTurnId
                    && (!I.state.compactCaption.isEnded || (isTurnEnd && !I.state.compactCaption.isTurnEnded))
                    && typeof I.setCompactCaption === 'function') {
                I.setCompactCaption(Object.assign({}, I.state.compactCaption, {
                    isEnded: true,
                    isTurnEnded: Boolean(I.state.compactCaption.isTurnEnded || isTurnEnd)
                }));
            }
            if (typeof I.setTurnLifecycle === 'function') {
                I.setTurnLifecycle({
                    turnId: endedTurnId || ('assistant-gap-ended-' + Date.now()),
                    acceptStreaming: false,
                    turnEnded: Boolean(isTurnEnd)
                });
            }
        }
        window.addEventListener('neko-assistant-turn-ending', function (event: DetailEvent<TurnEnd>) {
            markHostCompactCaptionEnded(event, false);
        });
        function clearActiveTurnLifecycleOnCancel(event: DetailEvent<TurnEnd>) {
            requireHostFields(I, 'state');
            var tl = I.state.turnLifecycle;
            if (!tl || typeof tl !== 'object') return;
            if (tl.acceptStreaming !== true || tl.turnEnded === true) return;
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            var cancelledTurnId = detail && detail.turnId ? String(detail.turnId).trim() : '';
            var activeTurnId = tl.turnId ? String(tl.turnId).trim() : '';
            if (cancelledTurnId && activeTurnId && activeTurnId !== cancelledTurnId) {
                return;
            }
            if (typeof I.setTurnLifecycle === 'function') {
                I.setTurnLifecycle(null);
            }
        }
        window.addEventListener('neko:assistant-response-cancelled', clearActiveTurnLifecycleOnCancel);
        window.addEventListener('neko:websocket-disconnected', clearActiveTurnLifecycleOnCancel);
        window.addEventListener('neko:session-ended-by-server', clearActiveTurnLifecycleOnCancel);
        window.addEventListener('neko-assistant-speech-cancel', function (event: DetailEvent<TurnEnd>) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            var source = detail && detail.source ? String(detail.source).trim() : '';
            if (source === 'user_activity' || source === 'user_activity_delayed') {
                clearActiveTurnLifecycleOnCancel(event);
            }
        });

        // Refresh option list whenever an ordinary assistant turn finishes streaming.
        window.addEventListener('neko-assistant-turn-end', function (event: DetailEvent<TurnEnd>) {
            requireHostFields(I, 'state');
            markHostCompactCaptionEnded(event, true);
            if (isNewUserIcebreakerTurnEndEvent(event)) return;
            if (!I.state.galgameModeEnabled) return;
            // Read-only terminal: the options request is an LLM call for the controller only.
            if (window.nekoTerminalControl && window.nekoTerminalControl.isReadonly()) return;
            // Skip when the chat overlay is hidden — otherwise galgame mode's
            // default-on flag would spam /api/galgame/options (and summary-tier
            // inference) on every assistant turn even for users who never
            // opened the React chat window (voice-only / proactive paths).
            var overlay = requireBinding(I, 'getOverlay')();
            if (!overlay || overlay.hidden) return;
            // app-chat-adapter's processRealisticQueue can still be sleeping
            // 1-2s between bubble flushes when turn-end fires, so the message
            // list may not yet contain the final assistant sentences. Wait
            // until the queue is drained and the lock is released before
            // building the request, with a hard cap so a stuck queue can't
            // permanently block the option fetch.
            //
            // Snapshot _galgameRequestSeq before waiting: invalidatePending…
            // (called by setMessages / clearMessages / handleComposerSubmit)
            // bumps the seq when the conversation switches or the user moves
            // on. If that happens during the wait window, we drop this fetch
            // so a stale turn-end can't render A/B/C into the new context.
            var seqAtSchedule = I.state._galgameRequestSeq;
            requireBinding(I, 'waitForAssistantBubblesFlushed')(4000).then(function (drainResult: BubbleWait) {
                requireHostFields(I, 'state');
                if (drainResult && drainResult.cancelled === true) {
                    if (typeof I.handleCancelledGalgameBubbleWait === 'function') {
                        I.handleCancelledGalgameBubbleWait(seqAtSchedule);
                    }
                    return;
                }
                if (!I.state.galgameModeEnabled) return;
                if (I.state._galgameRequestSeq !== seqAtSchedule) return;
                // The overlay may have been closed during the 4s wait — re-check
                // before firing the fetch so closing the chat mid-turn doesn't
                // still kick off a background summary-tier inference.
                var overlayNow = requireBinding(I, 'getOverlay')();
                if (!overlayNow || overlayNow.hidden) return;
                requireBinding(I, 'fetchGalgameOptionsForLatestTurn')();
            });
        });
    }

    function init() {
        // initAfterStorageBarrier() is the only caller, so the active storage
        // namespace is settled before the font preference is restored. This is
        // still before any React chat surface can mount.
        requireBinding(I, 'restoreChatFontPresetPreference')();
        var trigger = requireBinding(I, '$')('reactChatWindowButton');
        var closeButton = requireBinding(I, '$')('reactChatWindowCloseButton');
        var minimizeButton = requireBinding(I, 'getMinimizeButton')();
        var backdrop = requireBinding(I, '$')('react-chat-window-backdrop');
        var avatarHeaderButton = requireBinding(I, '$')('avatarPreviewHeaderButton');

        requireBinding(I, 'ensureViewProps')();
        var tutorialLockActive = requireBinding(I, 'isHomeTutorialRunning')();
        requireBinding(I, 'state').homeTutorialInteractionLocked = tutorialLockActive;
        requireBinding(I, 'state').homeTutorialInputLocked = false;
        var initialSurfaceMode = requireBinding(I, 'readInitialChatSurfaceMode')();
        if (I.shellStateMachine && typeof I.shellStateMachine.applyInitialSurfaceMode === 'function') {
            I.shellStateMachine.applyInitialSurfaceMode(initialSurfaceMode);
        } else {
            I.lastRestorableChatSurfaceMode = initialSurfaceMode;
            if (requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'minimized') {
                requireBinding(I, 'state').chatSurfaceMode = initialSurfaceMode;
            }
        }
        if (tutorialLockActive) {
            requireBinding(I, 'setHomeTutorialInputLocked')(true, 'tutorial-startup');
        }
        var hasConvergedAuthoritativeSnapshot = !!(
            I.shellStateMachine
            && typeof I.shellStateMachine.getState === 'function'
            && I.shellStateMachine.getState().authoritativeSnapshotActive
            && I.shellStateMachine.getState().lastSnapshotSeq >= 0
        );
        if (!hasConvergedAuthoritativeSnapshot) {
            requireBinding(I, 'resetCompactChatState')();
        }
        requireBinding(I, 'state').viewProps = Object.assign({}, requireBinding(I, 'ensureViewProps')(), {
            chatSurfaceMode: requireBinding(I, 'getCurrentChatSurfaceMode')(),
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')(),
            composerDisabled: !!(requireBinding(I, 'state').homeTutorialInteractionLocked || requireBinding(I, 'state').homeTutorialInputLocked),
            compactInputLocked: !!requireBinding(I, 'state').homeTutorialInputLocked
        });
        requireBinding(I, 'bindSubtitleSettingsSync')();
        requireBinding(I, 'syncChatSurfaceModeUI')();
        requireBinding(I, 'prewarmUserDisplayName')();
        // Resolve the persisted GalGame preference now that the storage-location
        // barrier has settled (initAfterStorageBarrier has awaited it before
        // calling init). Reading at module-eval would risk capturing the value
        // from a storage namespace the barrier is about to remap.
        // setGalgameModeEnabled idempotently syncs state + body class + fires
        // the change event when the resolved pref differs from the safe default.
        if (requireBinding(I, 'isHomeTutorialInteractionLocked')()) {
            requireBinding(I, 'setGalgameModeTemporarilyDisabled')(true);
        } else {
            requireBinding(I, 'setGalgameModeEnabled')(requireBinding(I, 'readGalgameModePreference')(), { persist: false });
        }

        if (trigger) {
            trigger.addEventListener('click', requireBinding(I, 'openWindow'));
        }
        if (closeButton) {
            closeButton.addEventListener('click', requireBinding(I, 'closeWindow'));
        }
        if (minimizeButton) {
            minimizeButton.addEventListener('click', function (event: MouseEvent) {
                event.stopPropagation();
                requireBinding(I, 'toggleMinimized')();
            });
        }
        // Note: the avatarPreviewHeaderButton click is bound by app-chat-avatar.js
        // (it owns the standalone avatar preview popup and toggling behavior).
        // We only fire the host event here for external listeners/analytics.
        if (avatarHeaderButton) {
            avatarHeaderButton.addEventListener('click', function () {
                requireBinding(I, 'dispatchHostEvent')('avatar-generator-click', {});
            });
        }
        if (backdrop) {
            // When chat adapter is active (primary mode), backdrop should not
            // block interaction with the model behind it.
            if (!window._chatAdapterActive) {
                backdrop.addEventListener('click', requireBinding(I, 'closeWindow'));
            } else {
                backdrop.style.pointerEvents = 'none';
            }
        }

        document.addEventListener('mousedown', requireBinding(I, 'blockMobileExpandSyntheticPointerEvent'), true);
        document.addEventListener('mouseup', requireBinding(I, 'blockMobileExpandSyntheticPointerEvent'), true);
        document.addEventListener('click', requireBinding(I, 'blockMobileExpandSyntheticPointerEvent'), true);
        document.addEventListener('click', requireBinding(I, 'consumeDragReleaseClickGuard'), true);
        bindDragging();
        createResizeEdges();
        bindResizing();
        bindBridgeEvents();
        setTimeout(requireBinding(I, 'refreshAssistantAvatarUrls'), 0);
        setTimeout(requireBinding(I, 'refreshAssistantAvatarUrls'), 500);
        setTimeout(requireBinding(I, 'refreshUserAvatarUrls'), 0);
        requireBinding(I, 'ensureElectronChatMinimizedStateBridge')();
        connectSurfaceProtocolAndAdapters();

        // 恢复手机端用户设置的高度
        try {
            var storedMobileHeight = localStorage.getItem(requireBinding(I, 'MOBILE_HEIGHT_STORAGE_KEY'));
            if (storedMobileHeight) {
                var parsed = Number(storedMobileHeight);
                if (Number.isFinite(parsed) && parsed >= requireBinding(I, 'MOBILE_MIN_HEIGHT')) {
                    I.mobileUserHeight = parsed;
                }
            }
        } catch (_) {}

        // 悬浮球 hover 效果（参考原版 #chat-container 实现）
        var header = requireBinding(I, 'getHeader')();
        if (header) {
            header.addEventListener('mouseenter', function () {
                if (requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'minimized') return;
                var shell = requireBinding(I, 'getShell')();
                var ico = shell && shell.querySelector('.react-chat-minimized-icon');
                requireBinding(I, 'applyMinimizedBallSkin')(ico);
            });
            header.addEventListener('mouseleave', function () {
                if (requireBinding(I, 'getCurrentChatSurfaceMode')() !== 'minimized') return;
                var shell = requireBinding(I, 'getShell')();
                var ico = shell && shell.querySelector('.react-chat-minimized-icon');
                requireBinding(I, 'applyMinimizedBallSkin')(ico);
            });
        }

        window.addEventListener('keydown', function (event) {
            if (window._chatAdapterActive) return;
            var overlay = requireBinding(I, 'getOverlay')();
            if (event.key === 'Escape' && overlay && !overlay.hidden) {
                requireBinding(I, 'closeWindow')();
            }
        });

        window.addEventListener('resize', function () {
            requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
            var overlay = requireBinding(I, 'getOverlay')();
            if (overlay && !overlay.hidden) {
                var resizeSurfaceMode = requireBinding(I, 'getCurrentChatSurfaceMode')();
                var resizeMinimized = resizeSurfaceMode === 'minimized';
                if (resizeMinimized && requireBinding(I, 'isSameWindowChatHost')()) {
                    // 同窗：视图是贴着球（和气泡）开的，球不会在外面。视口比视图晚一拍，
                    // 按旧视口夹反而把球挪离桌面端记着的位置。
                } else if (resizeMinimized) {
                    // 最小化态下，根据当前布局（桌面圆球 / 手机胶囊）重新贴到视口内。
                    // 手机胶囊宽度由 CSS !important 控制（width: calc(100vw - 12px)），
                    // 这里只需修正左上角坐标，避免旋转屏或拖窗后溢出。
                    var shell = requireBinding(I, 'getShell')();
                    if (shell) {
                        var r = shell.getBoundingClientRect();
                        var minW = r.width || requireBinding(I, 'MINIMIZED_SIZE');
                        var minH = r.height || requireBinding(I, 'MINIMIZED_SIZE');
                        var safeLeft: number, safeTop: number;
                        if (requireBinding(I, 'isMobileWidth')()) {
                            // 圆形悬浮球：保持用户拖拽位置，仅 clamp 到视口内
                            safeLeft = Math.max(0, Math.min(r.left, window.innerWidth - minW));
                            safeTop = Math.max(0, Math.min(r.top, window.innerHeight - minH));
                        } else {
                            safeLeft = Math.max(0, Math.min(r.left, window.innerWidth - minW));
                            safeTop = Math.max(0, Math.min(r.top, window.innerHeight - minH));
                        }
                        if (safeLeft !== r.left || safeTop !== r.top) {
                            shell.style.left = safeLeft + 'px';
                            shell.style.top = safeTop + 'px';
                        }
                    }
                } else {
                    // full 走 restoreFullPosition()：有记忆位置才还原、无记忆保持居中，
                    // 不能像 compact/minimized 那样走 restorePosition() → 被甩回左中。
                    if (requireBinding(I, 'getCurrentChatSurfaceMode')() === 'full') {
                        requireBinding(I, 'restoreFullPosition')();
                    } else {
                        requireBinding(I, 'restorePosition')();
                    }
                    requireBinding(I, 'syncCompactSurfaceAnchor')();
                    requireBinding(I, 'scheduleMobileContentLayout')();
                }
            }
        });

        window.addEventListener('localechange', function () {
            requireHostFields(I, 'state');
            var currentProps = requireBinding(I, 'ensureViewProps')();
            I.state.viewProps = Object.assign({}, currentProps, requireBinding(I, 'createBaseViewProps')());
            if (currentProps.theaterPresentation && currentProps.theaterPresentation.active === true) {
                // Refresh translated labels without dropping the active theater
                // projection or unlocking an evaluating/ending turn.
                I.state.viewProps.composerDisabled = currentProps.composerDisabled;
            }
            requireBinding(I, 'renderWindow')();
        });

        window.addEventListener('neko:auto-goodbye:state-change', function (event: DetailEvent<IdleChange>) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            if (!detail || detail.type !== 'visual-tier') return;

            requireBinding(I, 'setGoodbyeComposerHidden')(detail.tier !== I.IDLE_DOCK_TIER_NONE, detail.source || 'visual-tier');

            I.idleDockTier = !requireBinding(I, 'isGoodbyeIdleBallAppearanceActive')() &&
                (detail.tier === I.IDLE_DOCK_TIER_CAT2 || detail.tier === I.IDLE_DOCK_TIER_CAT3)
                ? detail.tier
                : I.IDLE_DOCK_TIER_NONE;

            if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
                requireBinding(I, 'suspendIdleDockForPlayground')();
                return;
            }

            var overlay = requireBinding(I, 'getOverlay')();
            if (!overlay || overlay.hidden || requireBinding(I, 'isElectronChatWindow')()) return;

            if (requireBinding(I, 'isIdleDockTierActive')()) {
                if (!I.idleDockActive) {
                    requireBinding(I, 'enterIdleDock')();
                }
                return;
            }

            if (requireBinding(I, 'hasIdleDockPendingOrActive')()) {
                // Waking up on her own is not the user coming back: keep the chat
                // minimized where it is and leave the reopen for the real return.
                var catWokeUpAlone = detail.source === 'cat-sleep-wake-demotion';
                requireBinding(I, 'exitIdleDock')({
                    preserveCurrentPosition: I.idleDockActive && (
                        detail.source === 'return-ball-drag-demotion' || catWokeUpAlone
                    ),
                    parkRestoreForReturn: catWokeUpAlone,
                });
                return;
            }

            if (I.idleDockParkedRestore && detail.tier === I.IDLE_DOCK_TIER_NONE) {
                requireBinding(I, 'exitIdleDock')({});
                return;
            }

            requireBinding(I, 'clearIdleDockState')();
        });
        window.addEventListener('neko:goodbye-idle-appearance', function (event: DetailEvent<{ mode?: string }>) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            var mode = detail && typeof detail.mode === 'string' ? detail.mode : '';
            if (mode === 'ball') {
                I.idleDockTier = I.IDLE_DOCK_TIER_NONE;
            } else {
                // 切回 cat 不会再有 visual-tier 事件补发，须按当前 tier 立即恢复贴靠状态
                var currentTier = requireBinding(I, 'readAutoGoodbyeVisualTier')();
                I.idleDockTier = currentTier === I.IDLE_DOCK_TIER_CAT2 || currentTier === I.IDLE_DOCK_TIER_CAT3
                    ? currentTier
                    : I.IDLE_DOCK_TIER_NONE;
            }

            if (requireBinding(I, 'isIdleDockPlaygroundBlocked')()) {
                requireBinding(I, 'suspendIdleDockForPlayground')();
                return;
            }

            var overlay = requireBinding(I, 'getOverlay')();
            if (!overlay || overlay.hidden || requireBinding(I, 'isElectronChatWindow')()) return;

            if (requireBinding(I, 'isIdleDockTierActive')()) {
                if (!I.idleDockActive) {
                    requireBinding(I, 'enterIdleDock')();
                }
                return;
            }

            if (requireBinding(I, 'hasIdleDockPendingOrActive')()) {
                requireBinding(I, 'exitIdleDock')({});
                return;
            }

            requireBinding(I, 'clearIdleDockState')();
        });
        window.addEventListener('neko:idle-return-ball-state', function (event: DetailEvent<IdleBall>) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            if (!detail) return;
            requireBinding(I, 'handleElectronIdleReturnBallState')(detail);
        });
        window.addEventListener('neko:idle-chat-pair-move-bounds', function (event: DetailEvent<PairMove>) {
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            if (!detail) return;
            requireBinding(I, 'scheduleElectronCat1PairMoveBounds')(detail.screenRect || detail.bounds, {
                force: !!detail.force,
                reason: detail.reason || detail.source || 'cat1-pair-move'
            });
        });
        window.addEventListener('neko:idle-cat1-compact-mirror-state', requireBinding(I, 'handleIdleCat1CompactMirrorState'));
        window.addEventListener('neko:idle-cat1-play-yarn-visibility', requireBinding(I, 'handleIdleCat1PlayYarnVisibility'));
        window.addEventListener('neko:idle-cat1-playground-yarn-request', requireBinding(I, '_handleIdleCat1PlaygroundYarnRequest'));
        window.addEventListener('neko:idle-cat1-playground-yarn-activate', requireBinding(I, '_handleIdleCat1PlaygroundYarnActivate'));
        window.addEventListener('neko:idle-cat1-playground-state', requireBinding(I, '_handleIdleCat1PlaygroundState'));
        window.addEventListener('live2d-goodbye-click', function () {
            requireBinding(I, 'setGoodbyeComposerHidden')(true, 'live2d-goodbye-click');
        });
        window.addEventListener('neko:cat-return-complete', function (event: DetailEvent<{ source?: string }>) {
            const source = event && event.detail ? event.detail.source : '';
            if (source !== 'live2d-return-click' && source !== 'vrm-return-click' &&
                source !== 'mmd-return-click' && source !== 'pngtuber-return-click') {
                return;
            }
            requireBinding(I, 'setGoodbyeComposerHidden')(false, 'return-complete');
            if (requireBinding(I, 'hasElectronIdleDockPendingOrActive')() || I.electronIdleDockParkedRestoreBounds) { requireBinding(I, 'exitElectronIdleDock')(); }
            if (requireBinding(I, 'hasIdleDockPendingOrActive')() || I.idleDockParkedRestore) { requireBinding(I, 'exitIdleDock')(); return; }
            requireBinding(I, 'clearIdleDockState')();
        });

        window.addEventListener('neko:desktop-compact-layout-change', function (event: DetailEvent<DesktopCompactLayout>) {
            var layout = event && event.detail ? event.detail : window.__nekoDesktopCompactLayout;
            requireBinding(I, 'handleDesktopCompactLayoutChange')(layout || null);
            requireBinding(I, 'refreshIdleCat1CompactMirrorPosition')();
        });
        if (window.__nekoDesktopCompactLayout) {
            requireBinding(I, 'handleDesktopCompactLayoutChange')(window.__nekoDesktopCompactLayout);
        }
        window.addEventListener('neko:desktop-avatar-bounds-change', function () {
            requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
        });
        window.addEventListener('neko:compact-surface-resize-request', function (event: DetailEvent<CompactResize>) {
            requireBinding(I, 'applyCompactSurfaceResizeRequest')(event.detail || {});
        }, true);
        window.addEventListener('neko:compact-surface-resize-width-change', function () {
            requireBinding(I, 'syncCompactInteractionGeometry')();
        });
        window.addEventListener('neko:compact-surface-height-change', function (event: DetailEvent<{ height?: number }>) {
            if (!requireBinding(I, 'isCompactHomeMinimizeBallEnabled')()) return;
            var height = event.detail?.height;
            if (!Number.isFinite(height) || height! <= 0) return;
            if (!requireBinding(I, 'isElectronChatWindow')() && I.compactSurfaceAnchorLocked && !I.dragState) {
                var rect = requireBinding(I, 'getCurrentCompactSurfaceRect')();
                if (rect) {
                    var bottom = I.compactSurfaceBottom ?? (rect.top + rect.height);
                    requireBinding(I, 'applyCompactSurfaceRect')(rect.left, bottom - height!, rect.width, height!, { preserveBottom: true });
                    return;
                }
            }
            requireBinding(I, 'syncCompactSurfaceAnchor')();
            requireBinding(I, 'syncCompactInteractionGeometry')();
        });
        window.addEventListener('neko:compact-interaction-geometry-refresh', function () {
            requireBinding(I, 'syncCompactInteractionGeometry')();
        });
    }

    function applyInitialComposerHiddenState() {
        // 独立 Chat 刷新时，语音态广播可能早于 React host 初始化到达。
        // 初始化完成后补读一次共享状态，避免 composer 以默认显示态首绘。
        try {
            var initialComposerShouldHide = false;
            if (typeof window.shouldKeepVoiceComposerHidden === 'function') {
                initialComposerShouldHide = window.shouldKeepVoiceComposerHidden();
            } else if (window.appState) {
                initialComposerShouldHide = !!(
                    window.appState.isRecording ||
                    window.appState.voiceChatActive ||
                    window.appState.voiceStartPending ||
                    window.isMicStarting
                );
            }
            if (initialComposerShouldHide) {
                requireBinding(I, 'setComposerHidden')(true);
            }
            if (window.__nekoGoodbyeChatComposerHidden
                && typeof window.__nekoGoodbyeChatComposerHidden === 'object') {
                requireBinding(I, 'setGoodbyeComposerHidden')(
                    !!window.__nekoGoodbyeChatComposerHidden.hidden,
                    window.__nekoGoodbyeChatComposerHidden.reason || 'initial-goodbye-cache'
                );
            } else {
                requireBinding(I, 'syncGoodbyeComposerHidden')('initial-goodbye-state');
            }
            requireBinding(I, 'requestGoodbyeComposerHiddenState')('initial-goodbye-state');
        } catch (_) {
            // 首绘兜底失败不影响后续 session_started 同步
        }
    }

    async function initAfterStorageBarrier() {
        if (typeof window.waitForStorageLocationStartupBarrier === 'function') {
            try {
                await window.waitForStorageLocationStartupBarrier();
            } catch (_) {}
        } else if (window.__nekoStorageLocationStartupBarrier
            && typeof window.__nekoStorageLocationStartupBarrier.then === 'function') {
            try {
                await window.__nekoStorageLocationStartupBarrier;
            } catch (_) {}
        }
        try {
            init();
            applyInitialComposerHiddenState();
        } finally {
            var isElectronPetWindow = !!(
                window.__NEKO_IS_ELECTRON_PET__ === true
                && !(document.body && document.body.classList && document.body.classList.contains('electron-chat-window'))
            );
            if (!isElectronPetWindow && typeof I.flushPendingAuthoritativeSnapshotReconcile === 'function') {
                I.flushPendingAuthoritativeSnapshotReconcile();
            }
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initAfterStorageBarrier);
    } else {
        initAfterStorageBarrier();
    }

    requireHostFields(I, 'appendMessage', 'updateMessage', 'removeMessage', 'getStateSnapshot');
    Object.assign(window.reactChatWindowHost, {
        ensureBundleLoaded: I.ensureBundleLoaded,
        openWindow: I.openWindow,
        closeWindow: I.closeWindow,
        setViewProps: I.setViewProps,
        setMessages: I.setMessages,
        setComposerAttachments: I.setComposerAttachments,
        setComposerHidden: I.setComposerHidden,
        setHomeTutorialInteractionLocked: I.setHomeTutorialInteractionLocked,
        setHomeTutorialInputLocked: I.setHomeTutorialInputLocked,
        setAvatarToolMenuOpen: I.setAvatarToolMenuOpen,
        setCompactToolDrawerOpen: I.setCompactToolDrawerOpen,
        // Older guide bundles still call the previous public name.
        setCompactToolFanOpen: I.setCompactToolDrawerOpen,
        setCompactHistoryOpen: I.setCompactHistoryOpen,
        deactivateAvatarTool: I.deactivateAvatarTool,
        appendMessage: I.appendMessage,
        updateMessage: I.updateMessage,
        removeMessage: I.removeMessage,
        clearGuideMessages: I.clearGuideMessages,
        clearMessages: I.clearMessages,
        captureSwitchSnapshot: I.captureSwitchSnapshot,
        restoreSwitchSnapshot: I.restoreSwitchSnapshot,
        getState: I.getStateSnapshot,
        setOnMessageAction: function (handler: HostCallbacks['onMessageAction']) {
            requireHostFields(I, 'state');
            I.state.onMessageAction = typeof handler === 'function' ? handler : null;
        },
        setOnComposerImportImage: function (handler: HostCallbacks['onComposerImportImage']) {
            requireHostFields(I, 'state');
            I.state.onComposerImportImage = typeof handler === 'function' ? handler : null;
        },
        setOnComposerScreenshot: function (handler: HostCallbacks['onComposerScreenshot']) {
            requireHostFields(I, 'state');
            I.state.onComposerScreenshot = typeof handler === 'function' ? handler : null;
        },
        triggerComposerScreenshot: I.handleComposerScreenshot,
        setOnComposerRemoveAttachment: function (handler: HostCallbacks['onComposerRemoveAttachment']) {
            requireHostFields(I, 'state');
            I.state.onComposerRemoveAttachment = typeof handler === 'function' ? handler : null;
        },
        setOnComposerSubmit: function (handler: HostCallbacks['onComposerSubmit']) {
            requireHostFields(I, 'state');
            I.state.onComposerSubmit = typeof handler === 'function' ? handler : null;
        },
        setOnComposerAudioMessage: function (handler: HostCallbacks['onComposerAudioMessage']) {
            requireHostFields(I, 'state');
            I.state.onComposerAudioMessage = typeof handler === 'function' ? handler : null;
            requireBinding(I, 'renderWindow')();
        },
        // 返回是否已生效。清空目标会让聊天窗当作换角色而丢掉草稿，所以收起麦克风时：
        // options.keepDraft（线路暂不可用、角色没变）：有录音或草稿就推迟到草稿结束；
        // options.stopCapture（实时语音要用麦克风）：只停掉正在采集的录音，试听 / 发送中的
        // 草稿保留到请求结束，失败后仍可重发
        setAudioMessageTarget: function (target?: string | null, options?: AudioTargetOptions) {
            requireHostFields(I, 'state');
            var next = typeof target === 'string' ? target.trim() : '';
            if (I.state.audioMessageTarget === next) {
                I.state.deferredAudioMessageTarget = null;
                return true;
            }
            var phase = I.state.audioMessagePhase;
            var capturing = phase === 'recording' || phase === 'starting';
            if (!next && options && (options.keepDraft || options.stopCapture)
                    && typeof I.isAudioMessageActive === 'function' && I.isAudioMessageActive()
                    && !(options.stopCapture && capturing)) {
                I.state.deferredAudioMessageTarget = next;
                return false;
            }
            I.state.deferredAudioMessageTarget = null;
            I.state.audioMessageTarget = next;
            requireBinding(I, 'renderWindow')();
            return true;
        },
        setOnTheaterSubmit: function (handler: HostCallbacks['onTheaterSubmit']) {
            requireHostFields(I, 'state');
            I.state.onTheaterSubmit = typeof handler === 'function' ? handler : null;
            requireBinding(I, 'renderWindow')();
        },
        setOnTheaterSuggestedInputSelect: function (handler: HostCallbacks['onTheaterSuggestedInputSelect']) {
            requireHostFields(I, 'state');
            I.state.onTheaterSuggestedInputSelect = typeof handler === 'function' ? handler : null;
            requireBinding(I, 'renderWindow')();
        },
        setOnTheaterEnd: function (handler: HostCallbacks['onTheaterEnd']) {
            requireHostFields(I, 'state');
            I.state.onTheaterEnd = typeof handler === 'function' ? handler : null;
        },
        prepareCompactHistoryDropSubmit: I.prepareCompactHistoryDropSubmit,
        setOnAvatarInteraction: function (handler: HostCallbacks['onAvatarInteraction']) {
            requireHostFields(I, 'state');
            I.state.onAvatarInteraction = typeof handler === 'function' ? handler : null;
            if (I.state.onAvatarInteraction && I.state.pendingAvatarInteractions.length) {
                var avatarInteractionHandler = I.state.onAvatarInteraction;
                var pendingInteractions = I.state.pendingAvatarInteractions.slice();
                I.state.pendingAvatarInteractions = [];
                pendingInteractions.forEach(function (detail: AvatarInteraction) {
                    try {
                        avatarInteractionHandler(detail);
                    } catch (error) {
                        console.error('[ReactChatWindow] queued onAvatarInteraction failed:', error);
                    }
                });
            }
        },
        setOnAvatarToolStateChange: function (handler: HostCallbacks['onAvatarToolStateChange']) {
            requireHostFields(I, 'state');
            I.state.onAvatarToolStateChange = typeof handler === 'function' ? handler : null;
        },
        rollbackLastDraft: I.rollbackLastDraft,
        clearPendingRollbackDraft: I.clearPendingRollbackDraft,
        ensureChatSurfaceVisible: I.ensureChatSurfaceVisible,
        setChatSurfaceMode: I.setChatSurfaceMode,
        cycleChatSurfaceMode: I.cycleChatSurfaceMode,
        setCompactChatState: I.setCompactChatState,
        setCompactCaption: I.setCompactCaption,
        getCompactCaption: I.getCompactCaption,
        getCompactCaptionGameSessionId: function () {
            return String((I.state && I.state._compactCaptionGameSessionId) || '');
        },
        isCompactCaptionGameSessionRevoked: function (sessionId: string) {
            var normalized = sessionId ? String(sessionId).trim() : '';
            return Boolean(normalized && I.state && I.state._closedCompactGameSessionIds && I.state._closedCompactGameSessionIds[normalized]);
        },
        setGoodbyeComposerHidden: I.setGoodbyeComposerHidden,
        syncGoodbyeComposerHidden: I.syncGoodbyeComposerHidden,
        setGalgameModeEnabled: function (enabled: boolean, options?: GalgameOptions) {
            requireBinding(I, 'setGalgameModeEnabled')(enabled, options || {});
        },
        setTranslateEnabled: function (enabled: boolean, options?: TranslateOptions) {
            return requireBinding(I, 'setTranslateEnabled')(enabled, options || {});
        },
        isGalgameModeEnabled: function () { requireHostFields(I, 'state'); return !!I.state.galgameModeEnabled; },
        getChatSurfaceMode: function () { return requireBinding(I, 'getCurrentChatSurfaceMode')(); },
        // 收放动画没放完时，新的模式请求先排着、放完才生效；没有排着的返回 null。
        getPendingChatSurfaceMode: function () { return I.pendingChatSurfaceMode ? I.pendingChatSurfaceMode.mode : null; },
        isDesktopHomeCompactSurfaceRoute: I.isDesktopHomeCompactSurfaceRoute,
        getCompactSurfaceBaseRect: I.getCompactSurfaceBaseRect,
        republishCompactSurfaceLayoutChange: I.republishCompactSurfaceLayoutChange,
        scheduleCompactMinimizeBallTracking: I.scheduleCompactMinimizeBallTracking,
        refreshGalgameOptions: I.fetchGalgameOptionsForLatestTurn,
        // Mini-game invite ChoicePrompt：app-websocket.js 收到对应 WS message 时调
        setMiniGameInvitePrompt: I.setMiniGameInvitePrompt,
        setIcebreakerChoicePrompt: I.setIcebreakerChoicePrompt,
        setChoicePrompt: I.setChoicePrompt,
        clearChoicePromptBySource: I.clearChoicePromptBySource,
        setNewUserIcebreakerPrompt: I.setNewUserIcebreakerPrompt,
        clearIcebreakerChoicePrompt: I.clearIcebreakerChoicePrompt,
        // unified resolved handler：accept 兼 launch / decline / suppress 都通过
        // 这条入口分发——前端 dismiss prompt UI + accept 时 window.open。替代了
        // 旧 launchMiniGame（accept-only）路径，让 codex P2 的 cross-window
        // dismiss 一致性能 cover decline / later 路径。
        handleMiniGameInviteResolved: I.handleMiniGameInviteResolved,
        restoreWebAskHistory: I.restoreWebAskHistory,
        getShellState: function () { return I.shellStateMachine ? I.shellStateMachine.getState() : null; },
        applyAuthoritativeSurfaceSnapshot: function (snapshot: ChatSurfaceSnapshot) {
            if (I.surfaceProtocol && typeof I.surfaceProtocol.ingestSnapshot === 'function') {
                var result = I.surfaceProtocol.ingestSnapshot(snapshot);
                if (result && result.machineResult) return result.machineResult;
                if (I.shellStateMachine && result && result.applied) {
                    return { applied: true, state: I.shellStateMachine.getState() };
                }
                return result || { applied: false };
            }
            return I.shellStateMachine ? I.shellStateMachine.applyAuthoritativeSnapshot(snapshot) : { applied: false };
        },
        acquireLease: function (leaseInput: LeaseInput) {
            return I.shellStateMachine ? I.shellStateMachine.acquireLease(leaseInput) : { accepted: false, reason: 'missing-state-machine' };
        },
        renewLease: function (owner: string, leaseId: string) {
            return I.shellStateMachine?.renewLease(owner, leaseId)
                ?? Promise.resolve({ accepted: false, reason: 'missing-state-machine' });
        },
        releaseLease: function (owner: string, options?: LeaseRelease) {
            return I.shellStateMachine ? I.shellStateMachine.releaseLease(owner, options) : { accepted: false, reason: 'missing-state-machine' };
        },
        getSurfaceProtocolCapabilities: function () {
            return I.surfaceProtocol && typeof I.surfaceProtocol.getCapabilities === 'function'
                ? I.surfaceProtocol.getCapabilities()
                : null;
        },
        getLaunchCoordinatorState: function () { return I.launchCoordinator ? I.launchCoordinator.getState() : null; },
        isMounted: function () { return I.mounted; }
    } satisfies ChatHost & ReactMessageHost & Record<string, unknown>);

    connectSurfaceProtocolAndAdapters();

    if (window.nekoChatHistory) {
        window.nekoChatHistory.connect({
            getMessages: function () { requireHostFields(I, 'state'); return I.state.messages; },
            restore: requireBinding(I, 'restoreChatHistory')
        });
    }
}
