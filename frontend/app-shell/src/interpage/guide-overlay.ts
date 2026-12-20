/**
 * frontend/app-shell/src/interpage/guide-overlay.ts
 * Yui guide PC overlay lifecycle, coordinate transformation (including Niri
 * physical crop compensation), stale-sequence reconciliation, and skip control.
 *
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type {
    InterpagePoint,
    InterpageRuntime,
    InterpageScreenRect,
    InterpageSkipControl,
} from './bootstrap-resources-and-model-reload';

const YUI_GUIDE_PC_OVERLAY_SEQUENCE_KEY = 'yuiGuidePcOverlaySequence';
const YUI_GUIDE_PC_OVERLAY_SKIP_CONTROL_KEY = 'yuiGuidePcOverlaySkipControl';
const YUI_GUIDE_PC_OVERLAY_RETIRED_RUN_LIMIT = 16;
const YUI_GUIDE_PC_OVERLAY_MAX_SAME_RUN_STALE_RETRIES = 3;
const YUI_GUIDE_PC_OVERLAY_MAX_TOTAL_STALE_RETRIES = 6;
const YUI_GUIDE_PC_OVERLAY_DEFERRED_RECONCILIATION_DELAY_MS = 48;

interface NiriCropBounds {
    x: number;
    y: number;
    width: number;
    height: number;
}

interface NiriCropState {
    cropBounds: NiriCropBounds;
    virtualBounds: NiriCropBounds | null;
    offsetX: number;
    offsetY: number;
    metricsVirtualized?: boolean;
}

export function initGuideOverlay(rt: InterpageRuntime): void {
    rt.yuiGuideChatSpotlightKind = '';
    rt.yuiGuideChatSpotlightTimer = 0;
    rt.YUI_GUIDE_EXTERNAL_CHAT_CURSOR_SCREEN_POINT_KEY = 'neko_yui_guide_external_chat_cursor_screen_point_v1';
    rt.yuiGuidePcOverlayActive = false;
    rt.yuiGuidePcOverlayReady = false;
    rt.yuiGuidePcOverlayRunIdOverride = '';
    rt.yuiGuidePcOverlayEndedRunId = '';
    let yuiGuidePcOverlayLifecycleEpoch = 0;
    let yuiGuidePcOverlayLifecycleInvalidationEpoch = 0;
    rt.getYuiGuidePcOverlayLifecycleEpoch = function (): number {
        return yuiGuidePcOverlayLifecycleEpoch;
    };
    rt.getYuiGuidePcOverlayLifecycleInvalidationEpoch = function (): number {
        return yuiGuidePcOverlayLifecycleInvalidationEpoch;
    };
    rt.yuiGuidePcOverlayLifecycleClosed = false;
    let yuiGuidePcOverlayLifecycleRunId = '';
    let latestNamedRunTimestamp = 0;
    const retiredRunIds: string[] = [];
    rt.getYuiGuidePcOverlayLifecycleRunId = function (): string {
        return yuiGuidePcOverlayLifecycleRunId;
    };
    let yuiGuidePcOverlaySequence = 0;
    let yuiGuidePcOverlayDeferredReconciliationTimer = 0;
    rt.yuiGuidePcOverlaySpotlights = [];
    rt.yuiGuidePcOverlayCursor = null;
    rt.yuiGuidePcOverlaySkipControl = null;
    rt.yuiGuideChatSpotlightLastPcKind = '';
    rt.yuiGuideChatSpotlightLastPcVariant = '';
    rt.yuiGuideChatSpotlightLastPcRects = [];
    rt.yuiGuideChatSpotlightPcOverlayRunId = '';
    rt.yuiGuideChatSpotlightVariant = '';
    rt.yuiGuideChatCursorRequestToken = 0;
    rt.yuiGuideChatCursorPoint = null;
    rt.yuiGuideChatCursorFrozenScreenPoints = Object.create(null);

    function getYuiGuideChatSpotlightElement(createIfMissing?: boolean): HTMLElement | null {
        return getYuiGuideChatSpotlightElementWithCreateFlag(createIfMissing);
    }

    function getYuiGuideChatSpotlightElementWithCreateFlag(createIfMissing?: boolean): HTMLElement | null {
        const existing = document.getElementById('yui-guide-chat-spotlight');
        if (!existing && isYuiGuidePcOverlayAvailable() && createIfMissing !== true) {
            return null;
        }
        if (existing || createIfMissing === false || typeof document === 'undefined' || !document.body) {
            return existing;
        }
        const spotlight = document.createElement('div');
        spotlight.id = 'yui-guide-chat-spotlight';
        spotlight.hidden = true;
        spotlight.setAttribute('aria-hidden', 'true');
        spotlight.style.position = 'fixed';
        spotlight.style.pointerEvents = 'none';
        spotlight.style.zIndex = '2147483000';
        spotlight.style.boxSizing = 'border-box';
        spotlight.style.border = '2px solid rgba(39, 89, 228, 0.98)';
        spotlight.style.boxShadow = '0 0 0 9999px rgba(8, 12, 28, 0.18), 0 0 24px rgba(39, 89, 228, 0.38)';
        spotlight.style.transition = 'left 120ms ease, top 120ms ease, width 120ms ease, height 120ms ease';
        document.body.appendChild(spotlight);
        return spotlight;
    }

    function getYuiGuidePcOverlayHost() {
        const host = window.nekoTutorialOverlay;
        if (!host || typeof host.update !== 'function' || typeof host.getWindowMetricsSync !== 'function') {
            return null;
        }
        return host;
    }

    function isYuiGuidePcOverlayAvailable(): boolean {
        return !!getYuiGuidePcOverlayHost();
    }

    function getYuiGuidePcOverlayRunId(): string {
        const storedRunId = readStoredYuiGuidePcOverlayRunId();
        if (storedRunId) {
            if (storedRunId !== rt.yuiGuidePcOverlayRunIdOverride) {
                rt.yuiGuidePcOverlayRunIdOverride = storedRunId;
                rt.yuiGuidePcOverlayActive = false;
                rt.yuiGuidePcOverlayReady = false;
            }
            return storedRunId;
        }
        if (rt.yuiGuidePcOverlayRunIdOverride) {
            if (isYuiGuidePcOverlayRunEnded(rt.yuiGuidePcOverlayRunIdOverride)) {
                rt.yuiGuidePcOverlayRunIdOverride = '';
            } else {
                return rt.yuiGuidePcOverlayRunIdOverride;
            }
        }
        try {
            const nextRunId = 'yui-guide-chat-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
            window.localStorage.setItem('yuiGuidePcOverlayRunId', nextRunId);
            rt.yuiGuidePcOverlayRunIdOverride = nextRunId;
            return nextRunId;
        } catch (_) {
            rt.yuiGuidePcOverlayRunIdOverride = 'yui-guide-chat-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2);
            return rt.yuiGuidePcOverlayRunIdOverride;
        }
    }

    function getExistingYuiGuidePcOverlayRunId(): string {
        const storedRunId = readStoredYuiGuidePcOverlayRunId();
        if (storedRunId) {
            if (storedRunId !== rt.yuiGuidePcOverlayRunIdOverride) {
                rt.yuiGuidePcOverlayRunIdOverride = storedRunId;
                rt.yuiGuidePcOverlayActive = false;
                rt.yuiGuidePcOverlayReady = false;
            }
            return storedRunId;
        }
        if (rt.yuiGuidePcOverlayRunIdOverride) {
            if (!isYuiGuidePcOverlayRunEnded(rt.yuiGuidePcOverlayRunIdOverride)) {
                return rt.yuiGuidePcOverlayRunIdOverride;
            }
            rt.yuiGuidePcOverlayRunIdOverride = '';
        }
        return '';
    }

    function isYuiGuidePcOverlayRunEnded(runId?: string): boolean {
        return !!runId && !!rt.yuiGuidePcOverlayEndedRunId && runId === rt.yuiGuidePcOverlayEndedRunId;
    }

    function isYuiGuideChatOwnedPcOverlayRunId(runId: unknown): boolean {
        return typeof runId === 'string' && runId.indexOf('yui-guide-chat-') === 0;
    }

    function readStoredYuiGuidePcOverlayRunId(): string {
        try {
            const storedRunId = window.localStorage.getItem('yuiGuidePcOverlayRunId') || '';
            if (storedRunId && isYuiGuidePcOverlayRunEnded(storedRunId)) {
                window.localStorage.removeItem('yuiGuidePcOverlayRunId');
                return '';
            }
            return storedRunId;
        } catch (_) {
            return '';
        }
    }

    function syncYuiGuidePcOverlayRunIdFromStorage(): boolean {
        const storedRunId = readStoredYuiGuidePcOverlayRunId();
        if (!storedRunId || storedRunId === rt.yuiGuidePcOverlayRunIdOverride) {
            return false;
        }
        rt.yuiGuidePcOverlayRunIdOverride = storedRunId;
        rt.yuiGuidePcOverlayActive = false;
        rt.yuiGuidePcOverlayReady = false;
        return true;
    }

    function resolveCanonicalYuiGuideBridgeRunId(message: Record<string, any> | null | undefined): string {
        const tutorialRunId = message && typeof message.tutorialRunId === 'string' && message.tutorialRunId
            ? message.tutorialRunId
            : '';
        if (tutorialRunId) {
            return rememberYuiGuidePcOverlayRunId(tutorialRunId);
        }
        const existingRunId = getExistingYuiGuidePcOverlayRunId();
        if (existingRunId) {
            return rememberYuiGuidePcOverlayRunId(existingRunId);
        }
        const pcOverlayRunId = message && typeof message.pcOverlayRunId === 'string' && message.pcOverlayRunId
            ? message.pcOverlayRunId
            : '';
        if (pcOverlayRunId) {
            return rememberYuiGuidePcOverlayRunId(pcOverlayRunId);
        }
        return '';
    }

    function rememberYuiGuidePcOverlayRunId(runId?: string): string {
        const normalizedRunId = typeof runId === 'string' && runId ? runId : '';
        if (!normalizedRunId) {
            return '';
        }
        if (isYuiGuidePcOverlayRunEnded(normalizedRunId)) {
            if (rt.yuiGuidePcOverlayRunIdOverride === normalizedRunId) {
                rt.yuiGuidePcOverlayRunIdOverride = '';
            }
            try {
                if (window.localStorage.getItem('yuiGuidePcOverlayRunId') === normalizedRunId) {
                    window.localStorage.removeItem('yuiGuidePcOverlayRunId');
                }
            } catch (_) {}
            return '';
        }
        const storedRunId = readStoredYuiGuidePcOverlayRunId();
        if (
            storedRunId
            && storedRunId !== normalizedRunId
            && rt.yuiGuidePcOverlayRunIdOverride
            && rt.yuiGuidePcOverlayRunIdOverride !== normalizedRunId
            && !(
                isYuiGuideChatOwnedPcOverlayRunId(storedRunId)
                && !isYuiGuideChatOwnedPcOverlayRunId(normalizedRunId)
            )
        ) {
            rt.yuiGuidePcOverlayRunIdOverride = storedRunId;
            rt.yuiGuidePcOverlayActive = false;
            rt.yuiGuidePcOverlayReady = false;
            return storedRunId;
        }
        try {
            window.localStorage.setItem('yuiGuidePcOverlayRunId', normalizedRunId);
        } catch (_) {}
        rt.yuiGuidePcOverlayRunIdOverride = normalizedRunId;
        return normalizedRunId;
    }

    function getYuiGuidePcOverlayRunIdFromMessage(message: Record<string, any> | null | undefined): string {
        return resolveCanonicalYuiGuideBridgeRunId(message);
    }

    function isYuiGuideLifecycleScopedAction(action: unknown): boolean {
        switch (action) {
            // 教程准备会改写当前胶囊快照；必须和后续 fixed-layout 一样绑定当前 run，
            // 否则快速重启时迟到的旧 prepare 会覆盖新教程的恢复身份。
            case 'yui_guide_prepare_compact_chat':
            case 'yui_guide_set_chat_buttons_disabled':
            case 'yui_guide_set_chat_input_locked':
            case 'yui_guide_set_compact_chat_fixed_layout':
            case 'yui_guide_set_chat_spotlight':
            case 'yui_guide_set_chat_cursor':
            case 'yui_guide_drag_chat_cursor':
            case 'yui_guide_set_avatar_tool_menu_open':
            case 'yui_guide_click_avatar_tool_button':
            case 'yui_guide_set_compact_history_open':
            case 'yui_guide_set_compact_tool_drawer_open':
            case 'yui_guide_set_compact_tool_fan_open':
            case 'yui_guide_overlay_skip_request':
                return true;
            default:
                return false;
        }
    }

    function isYuiGuideLifecycleStartAction(action: unknown): boolean {
        return action === 'yui_guide_tutorial_lifecycle_started'
            || action === 'yui_guide_tutorial_started'
            || action === 'avatar_floating_guide_started';
    }

    function retireYuiGuidePcOverlayRun(runId: string): void {
        // Delayed starts can outlive transport deduplication and carry a later
        // timestamp than the new run. Bound the history in long-lived windows.
        if (!runId || retiredRunIds.includes(runId)) return;
        retiredRunIds.push(runId);
        if (retiredRunIds.length > YUI_GUIDE_PC_OVERLAY_RETIRED_RUN_LIMIT) retiredRunIds.shift();
    }

    function openYuiGuidePcOverlayLifecycle(message: Record<string, any> | null | undefined): boolean {
        const runId = message && typeof message.tutorialRunId === 'string'
            ? message.tutorialRunId
            : '';
        if (
            (runId && isYuiGuidePcOverlayRunEnded(runId))
            || retiredRunIds.includes(runId)
            || (rt.yuiGuidePcOverlayLifecycleClosed && !runId)
        ) {
            return false;
        }
        const wasClosed = rt.yuiGuidePcOverlayLifecycleClosed === true;
        const previousRunId = yuiGuidePcOverlayLifecycleRunId;
        if (runId) {
            // A start can arrive over both transports, even after deduplication
            // expires. A cold chat's first prepare also establishes the run.
            const sentAt = Number(message?.timestamp);
            const timestamp = Number.isFinite(sentAt) && sentAt > 0 ? sentAt : 0;
            if (runId !== previousRunId && (previousRunId || latestNamedRunTimestamp)) {
                // A freshly published ID resolves ties and clock rollback. Keep the
                // time bound for delayed starts that have no matching publication.
                if (!timestamp || (timestamp <= latestNamedRunTimestamp && readStoredYuiGuidePcOverlayRunId() !== runId)) {
                    return false;
                }
            }
            latestNamedRunTimestamp = Math.max(latestNamedRunTimestamp, timestamp);
            // Stop a duplicate relay before it can write this ID over a successor.
            if (runId === previousRunId) return false;
            retireYuiGuidePcOverlayRun(previousRunId);
        }
        if (
            yuiGuidePcOverlayLifecycleEpoch === 0
            || rt.yuiGuidePcOverlayLifecycleClosed
            || (runId && runId !== yuiGuidePcOverlayLifecycleRunId)
        ) {
            yuiGuidePcOverlayLifecycleEpoch += 1;
        }
        // Only treat reopening from closed state or replacing an already-bound
        // tutorial run as a lifecycle invalidation; cold-start 0 -> 1 binding
        // for the same run keeps queued clicks alive.
        if (
            wasClosed
            || (runId && previousRunId && runId !== previousRunId)
        ) {
            yuiGuidePcOverlayLifecycleInvalidationEpoch += 1;
            rt.releaseYuiGuideCompactChatLease();
        }
        rt.yuiGuidePcOverlayLifecycleClosed = false;
        yuiGuidePcOverlayLifecycleRunId = runId || yuiGuidePcOverlayLifecycleRunId;
        rt.yuiGuidePcOverlayEndedRunId = '';
        if (typeof rt.reconcilePendingYuiGuideAvatarToolClickOnLifecycleChange === 'function') {
            rt.reconcilePendingYuiGuideAvatarToolClickOnLifecycleChange();
        }
        return true;
    }

    function closeYuiGuidePcOverlayLifecycle(): void {
        retireYuiGuidePcOverlayRun(yuiGuidePcOverlayLifecycleRunId || rt.yuiGuidePcOverlayEndedRunId);
        clearYuiGuidePcOverlayDeferredReconciliation();
        yuiGuidePcOverlayLifecycleEpoch += 1;
        yuiGuidePcOverlayLifecycleInvalidationEpoch += 1;
        rt.yuiGuidePcOverlayLifecycleClosed = true;
        rt.releaseYuiGuideCompactChatLease();
        yuiGuidePcOverlayLifecycleRunId = '';
        if (typeof rt.cancelPendingYuiGuideAvatarToolClick === 'function') {
            rt.cancelPendingYuiGuideAvatarToolClick();
        }
    }

    function isYuiGuideMessageForCurrentLifecycle(message: Record<string, any> | null | undefined): boolean {
        if (
            !message
            || (
                message.action !== 'yui_guide_tutorial_lifecycle_ended'
                && !isYuiGuideLifecycleScopedAction(message.action)
            )
        ) {
            return true;
        }
        const runId = typeof message.tutorialRunId === 'string'
            ? message.tutorialRunId
            : '';
        // Legacy guides can end without an ID only while the receiver is
        // unbound. Never borrow the current run to authorize an old cleanup.
        return !yuiGuidePcOverlayLifecycleRunId
            || (!runId && message.action !== 'yui_guide_tutorial_lifecycle_ended')
            || runId === yuiGuidePcOverlayLifecycleRunId;
    }

    function resetYuiGuidePcOverlayRunForRetry(): void {
        rt.yuiGuidePcOverlayActive = false;
        rt.yuiGuidePcOverlayReady = false;
        rt.yuiGuidePcOverlayRunIdOverride = '';
        yuiGuidePcOverlaySequence = 0;
        try {
            window.localStorage.removeItem('yuiGuidePcOverlayRunId');
        } catch (_) {}
    }

    function clearYuiGuidePcOverlayDeferredReconciliation(): void {
        if (yuiGuidePcOverlayDeferredReconciliationTimer) {
            window.clearTimeout(yuiGuidePcOverlayDeferredReconciliationTimer);
            yuiGuidePcOverlayDeferredReconciliationTimer = 0;
        }
    }

    function readStoredYuiGuidePcOverlaySequence(): number {
        try {
            return Math.max(
                0,
                Math.floor(Number(window.localStorage.getItem(YUI_GUIDE_PC_OVERLAY_SEQUENCE_KEY)) || 0)
            );
        } catch (_) {
            return 0;
        }
    }

    function scheduleYuiGuidePcOverlayDeferredReconciliation(
        attemptedRunId: string,
        retryCount: number,
        attemptedLifecycleEpoch: number,
        attemptedSequence: number,
    ): void {
        clearYuiGuidePcOverlayDeferredReconciliation();
        yuiGuidePcOverlayDeferredReconciliationTimer = window.setTimeout(function () {
            yuiGuidePcOverlayDeferredReconciliationTimer = 0;
            if (
                rt.yuiGuidePcOverlayLifecycleClosed
                || attemptedLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch
                || readStoredYuiGuidePcOverlaySequence() > attemptedSequence
            ) {
                return;
            }
            sendYuiGuidePcOverlayPatch({}, retryCount + 1, {
                tutorialRunId: attemptedRunId
            });
        }, YUI_GUIDE_PC_OVERLAY_DEFERRED_RECONCILIATION_DELAY_MS);
    }

    function handleYuiGuidePcOverlayStaleResult(
        result: Record<string, any>,
        patch: Record<string, any> | null | undefined,
        attemptedRunId: string,
        retried: number,
        attemptedLifecycleEpoch: number,
        attemptedSequence: number,
    ): void {
        const isStaleResponse = result.stale === true;
        const retryCount = Math.max(0, Math.floor(Number(retried) || 0));
        if (
            rt.yuiGuidePcOverlayLifecycleClosed
            || attemptedLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch
            || attemptedSequence !== yuiGuidePcOverlaySequence
        ) {
            return;
        }
        const activeSequence = Math.max(0, Math.floor(Number(result.activeSequence) || 0));
        if (
            isStaleResponse
            && result.reason === 'stale-sequence'
            && result.activeTutorialRunId === attemptedRunId
            && activeSequence > attemptedSequence
        ) {
            return;
        }
        const attemptedCurrentRun = !!(attemptedRunId && attemptedRunId === rt.yuiGuidePcOverlayRunIdOverride);
        const attemptedChatOwnedRun = isYuiGuideChatOwnedPcOverlayRunId(attemptedRunId);
        const storedCanonicalRunId = readStoredYuiGuidePcOverlayRunId();
        const attemptedCanonicalRun = !!(
            storedCanonicalRunId
            && attemptedRunId
            && attemptedRunId === storedCanonicalRunId
            && !attemptedChatOwnedRun
        );
        const isSameRunSequenceStale = !!(
            isStaleResponse
            && result.reason === 'stale-sequence'
            && result.activeTutorialRunId === attemptedRunId
            && activeSequence === attemptedSequence
            && (
                attemptedCanonicalRun
                || (attemptedCurrentRun && attemptedChatOwnedRun)
            )
        );

        if (isSameRunSequenceStale) {
            if (retryCount < YUI_GUIDE_PC_OVERLAY_MAX_SAME_RUN_STALE_RETRIES) {
                yuiGuidePcOverlaySequence = nextYuiGuidePcOverlaySequence(result.activeSequence);
                sendYuiGuidePcOverlayPatch(patch || {}, retryCount + 1, {
                    tutorialRunId: attemptedRunId
                });
            } else if (retryCount < YUI_GUIDE_PC_OVERLAY_MAX_TOTAL_STALE_RETRIES) {
                scheduleYuiGuidePcOverlayDeferredReconciliation(
                    attemptedRunId,
                    retryCount,
                    attemptedLifecycleEpoch,
                    attemptedSequence
                );
            }
            return;
        }

        const attemptedOwnedRun = !!(
            attemptedCanonicalRun
            || (attemptedCurrentRun && attemptedChatOwnedRun)
        );
        const isDifferentRunStale = !!(
            isStaleResponse
            && result.activeTutorialRunId
            && result.activeTutorialRunId !== attemptedRunId
        );
        if (isDifferentRunStale && retryCount > 0) {
            if (attemptedOwnedRun && retryCount < YUI_GUIDE_PC_OVERLAY_MAX_TOTAL_STALE_RETRIES) {
                rt.yuiGuidePcOverlayActive = false;
                rt.yuiGuidePcOverlayReady = false;
                scheduleYuiGuidePcOverlayDeferredReconciliation(
                    attemptedRunId,
                    retryCount,
                    attemptedLifecycleEpoch,
                    attemptedSequence
                );
            }
            return;
        }

        if (!isStaleResponse || retryCount > 0 || !attemptedRunId) {
            return;
        }
        if (attemptedCanonicalRun) {
            if (syncYuiGuidePcOverlayRunIdFromStorage()) {
                sendYuiGuidePcOverlayPatch(patch || {}, retryCount + 1);
                return;
            }
        } else if (!attemptedCurrentRun || !attemptedChatOwnedRun) {
            return;
        }
        if (syncYuiGuidePcOverlayRunIdFromStorage()) {
            sendYuiGuidePcOverlayPatch(patch || {}, retryCount + 1);
            return;
        }
        resetYuiGuidePcOverlayRunForRetry();
        sendYuiGuidePcOverlayPatch(patch || {}, retryCount + 1);
    }

    function resolveYuiGuidePcOverlayRunIdForSend(requestedRunId?: unknown, allowCreateRun?: unknown): string {
        const normalizedRequestedRunId = typeof requestedRunId === 'string' && requestedRunId
            ? requestedRunId
            : '';
        const storedRunId = readStoredYuiGuidePcOverlayRunId();
        if (storedRunId && storedRunId !== normalizedRequestedRunId) {
            rt.yuiGuidePcOverlayRunIdOverride = storedRunId;
            rt.yuiGuidePcOverlayActive = false;
            rt.yuiGuidePcOverlayReady = false;
            return storedRunId;
        }
        if (normalizedRequestedRunId) {
            return rememberYuiGuidePcOverlayRunId(normalizedRequestedRunId);
        }
        return allowCreateRun === false
            ? getExistingYuiGuidePcOverlayRunId()
            : getYuiGuidePcOverlayRunId();
    }

    function nextYuiGuidePcOverlaySequence(minimumSequence?: unknown): number {
        const wallSequence = Date.now() * 1000;
        const sequenceFloor = Math.max(0, Math.floor(Number(minimumSequence) || 0));
        const storedSequence = readStoredYuiGuidePcOverlaySequence();

        yuiGuidePcOverlaySequence = Math.max(
            yuiGuidePcOverlaySequence + 1,
            storedSequence + 1,
            sequenceFloor + 1,
            wallSequence
        );
        try {
            window.localStorage.setItem(YUI_GUIDE_PC_OVERLAY_SEQUENCE_KEY, String(yuiGuidePcOverlaySequence));
        } catch (_) {}
        return yuiGuidePcOverlaySequence;
    }

    function getYuiGuideWindowMetrics(): Record<string, any> {
        const host = getYuiGuidePcOverlayHost();
        if (host && typeof host.getWindowMetricsSync === 'function') {
            try {
                const metrics = host.getWindowMetricsSync();
                if (metrics && (metrics.contentBounds || metrics.bounds)) {
                    return metrics;
                }
            } catch (_) {}
        }
        return {
            bounds: {
                x: Number.isFinite(window.screenX) ? window.screenX : 0,
                y: Number.isFinite(window.screenY) ? window.screenY : 0
            }
        };
    }

    function getYuiGuideScreenCoordinateBounds(metrics: Record<string, any> | null | undefined): { x?: number; y?: number } {
        if (
            metrics
            && metrics.coordinateSpace === 'screen-dip'
            && metrics.renderBounds
            && (
                metrics.renderBoundsCoordinateSpace === 'screen-dip'
                || (
                    metrics.niriPetPhysicalCrop === true
                    && metrics.originSource === 'niri-pet-physical-crop-virtual-bounds'
                )
            )
        ) {
            return metrics.renderBounds;
        }
        return metrics && (metrics.bounds || metrics.contentBounds) || { x: 0, y: 0 };
    }

    function normalizeYuiGuideNiriPetPhysicalCropBounds(bounds: any): NiriCropBounds | null {
        if (!bounds || typeof bounds !== 'object') {
            return null;
        }
        const x = Number(bounds.x);
        const y = Number(bounds.y);
        const width = Number(bounds.width);
        const height = Number(bounds.height);
        if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
            return null;
        }
        return {
            x: Math.round(x),
            y: Math.round(y),
            width: Math.max(1, Math.round(width)),
            height: Math.max(1, Math.round(height))
        };
    }

    function normalizeYuiGuideNiriPetPhysicalCropPoint(point: any): InterpagePoint | null {
        if (!point || typeof point !== 'object') {
            return null;
        }
        const x = Number(point.x);
        const y = Number(point.y);
        return Number.isFinite(x) && Number.isFinite(y) ? { x: x, y: y } : null;
    }

    function normalizeYuiGuideNiriPetPhysicalCropRect(rect: any): NiriCropBounds | null {
        if (!rect || typeof rect !== 'object') {
            return null;
        }
        const x = Number(Object.prototype.hasOwnProperty.call(rect, 'x') ? rect.x : rect.left);
        const y = Number(Object.prototype.hasOwnProperty.call(rect, 'y') ? rect.y : rect.top);
        const width = Number(rect.width);
        const height = Number(rect.height);
        if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(width) || !Number.isFinite(height) || width <= 0 || height <= 0) {
            return null;
        }
        return {
            x: x,
            y: y,
            width: width,
            height: height
        };
    }

    function getYuiGuideNiriPetPhysicalCropApi(): Record<string, any> | null {
        try {
            const api = typeof window !== 'undefined' ? window.__nekoNiriPetPhysicalCrop : null;
            if (!api || typeof api !== 'object') {
                return null;
            }
            if (
                typeof api.isActive === 'function'
                && !api.isActive()
                && typeof api.getLayoutState !== 'function'
            ) {
                return null;
            }
            return api;
        } catch (_) {
            return null;
        }
    }

    function areYuiGuideNiriPetPhysicalCropBoundsEquivalent(
        first: NiriCropBounds | null,
        second: NiriCropBounds | null,
    ): boolean {
        return !!(
            first && second
            && Math.abs(Number(first.x || 0) - Number(second.x || 0)) <= 1
            && Math.abs(Number(first.y || 0) - Number(second.y || 0)) <= 1
            && Math.abs(Number(first.width || 0) - Number(second.width || 0)) <= 1
            && Math.abs(Number(first.height || 0) - Number(second.height || 0)) <= 1
        );
    }

    function hasYuiGuideNiriPetPhysicalCropVirtualizedMetrics(metrics: Record<string, any> | null | undefined): boolean {
        if (!metrics || metrics.niriPetPhysicalCrop !== true) {
            return false;
        }
        if (metrics.niriPetPhysicalCropMetricsVirtualized === true) {
            return true;
        }
        const screenBounds = normalizeYuiGuideNiriPetPhysicalCropBounds(metrics.contentBounds || metrics.bounds);
        const virtualBounds = normalizeYuiGuideNiriPetPhysicalCropBounds(metrics.niriPetPhysicalCropVirtualBounds);
        return areYuiGuideNiriPetPhysicalCropBoundsEquivalent(screenBounds, virtualBounds);
    }

    function getYuiGuideNiriPetPhysicalCropState(metrics: Record<string, any> | null | undefined): NiriCropState | null {
        if (metrics && metrics.niriPetPhysicalCrop === true) {
            const metricCropBounds = normalizeYuiGuideNiriPetPhysicalCropBounds(
                metrics.niriPetPhysicalCropBounds || metrics.contentBounds || metrics.bounds
            );
            const metricVirtualBounds = normalizeYuiGuideNiriPetPhysicalCropBounds(metrics.niriPetPhysicalCropVirtualBounds);
            const metricLayoutOffsetX = Number(metrics.niriPetPhysicalCropLayoutOffsetX);
            const metricLayoutOffsetY = Number(metrics.niriPetPhysicalCropLayoutOffsetY);
            const metricOffsetX = Number.isFinite(metricLayoutOffsetX)
                ? metricLayoutOffsetX
                : Number(metrics.niriPetPhysicalCropOffsetX);
            const metricOffsetY = Number.isFinite(metricLayoutOffsetY)
                ? metricLayoutOffsetY
                : Number(metrics.niriPetPhysicalCropOffsetY);
            return metricCropBounds ? {
                cropBounds: metricCropBounds,
                virtualBounds: metricVirtualBounds,
                offsetX: Number.isFinite(metricOffsetX) ? Math.round(metricOffsetX) : 0,
                offsetY: Number.isFinite(metricOffsetY) ? Math.round(metricOffsetY) : 0,
                metricsVirtualized: hasYuiGuideNiriPetPhysicalCropVirtualizedMetrics(metrics)
            } : null;
        }

        try {
            const api = typeof window !== 'undefined' ? window.__nekoNiriPetPhysicalCrop : null;
            if (!api || typeof api !== 'object') {
                return null;
            }
            const layoutState = typeof api.getLayoutState === 'function' ? api.getLayoutState() : null;
            const state = layoutState || (typeof api.getState === 'function' ? api.getState() : null);
            if (!state && typeof api.isActive === 'function' && !api.isActive()) {
                return null;
            }
            const cropBounds = normalizeYuiGuideNiriPetPhysicalCropBounds(state && state.cropBounds);
            const virtualBounds = normalizeYuiGuideNiriPetPhysicalCropBounds(state && state.virtualBounds);
            if (!cropBounds) {
                return null;
            }
            let offsetX = Number(state && state.offsetX);
            let offsetY = Number(state && state.offsetY);
            if (!Number.isFinite(offsetX) && virtualBounds) {
                offsetX = cropBounds.x - virtualBounds.x;
            }
            if (!Number.isFinite(offsetY) && virtualBounds) {
                offsetY = cropBounds.y - virtualBounds.y;
            }
            return {
                cropBounds: cropBounds,
                virtualBounds: virtualBounds,
                offsetX: Number.isFinite(offsetX) ? Math.round(offsetX) : 0,
                offsetY: Number.isFinite(offsetY) ? Math.round(offsetY) : 0
            };
        } catch (_) {
            return null;
        }
    }

    function toYuiGuideNiriPetPhysicalCropVirtualPoint(x: number, y: number): InterpagePoint | null {
        const api = getYuiGuideNiriPetPhysicalCropApi();
        const converter = api && (
            typeof api.toLayoutVirtualPoint === 'function'
                ? api.toLayoutVirtualPoint
                : api.toVirtualPoint
        );
        if (typeof converter !== 'function') {
            return null;
        }
        try {
            return normalizeYuiGuideNiriPetPhysicalCropPoint(converter.call(api, {
                x: Number(x || 0),
                y: Number(y || 0)
            }));
        } catch (_) {
            return null;
        }
    }

    function toYuiGuideNiriPetPhysicalCropVirtualRect(
        rect: { left: number; top: number; width: number; height: number },
    ): { left: number; top: number; width: number; height: number } | null {
        const api = getYuiGuideNiriPetPhysicalCropApi();
        const converter = api && (
            typeof api.toLayoutVirtualRect === 'function'
                ? api.toLayoutVirtualRect
                : api.toVirtualRect
        );
        if (typeof converter !== 'function') {
            return null;
        }
        try {
            const virtualRect = normalizeYuiGuideNiriPetPhysicalCropRect(converter.call(api, {
                x: Number(rect.left || 0),
                y: Number(rect.top || 0),
                width: Number(rect.width || 0),
                height: Number(rect.height || 0)
            }));
            return virtualRect ? {
                left: virtualRect.x,
                top: virtualRect.y,
                width: virtualRect.width,
                height: virtualRect.height
            } : null;
        } catch (_) {
            return null;
        }
    }

    function toYuiGuideNiriPetPhysicalCropVirtualPointWithState(
        x: number,
        y: number,
        cropState: NiriCropState | null,
    ): InterpagePoint {
        // Virtualized window metrics describe the overlay window bounds. DOM
        // client coordinates still live in the physically cropped layout and
        // must always cross the crop offset exactly once. Prefer this captured
        // state over a second live API read so prepare/commit generations
        // cannot be mixed inside one conversion.
        if (cropState) {
            return {
                x: Number(x || 0) + Number(cropState.offsetX || 0),
                y: Number(y || 0) + Number(cropState.offsetY || 0)
            };
        }
        return toYuiGuideNiriPetPhysicalCropVirtualPoint(x, y) || {
            x: Number(x || 0),
            y: Number(y || 0)
        };
    }

    function toYuiGuideNiriPetPhysicalCropVirtualRectWithState(
        rect: { left: number; top: number; width: number; height: number },
        cropState: NiriCropState | null,
    ): { left: number; top: number; width: number; height: number } {
        // getBoundingClientRect() is crop-local even when renderer metrics
        // already expose virtual desktop bounds.
        if (cropState) {
            return {
                left: Number(rect.left || 0) + Number(cropState.offsetX || 0),
                top: Number(rect.top || 0) + Number(cropState.offsetY || 0),
                width: rect.width,
                height: rect.height
            };
        }
        return toYuiGuideNiriPetPhysicalCropVirtualRect(rect) || {
            left: Number(rect.left || 0),
            top: Number(rect.top || 0),
            width: rect.width,
            height: rect.height
        };
    }

    function shouldApplyYuiGuideVisualViewportOffset(metrics: Record<string, any> | null | undefined): boolean {
        return !getYuiGuideNiriPetPhysicalCropState(metrics);
    }

    function toYuiGuideScreenVirtualPoint(x: number, y: number, cropState: NiriCropState): InterpagePoint {
        const screenBounds = cropState.virtualBounds || cropState.cropBounds;
        return {
            x: Number(screenBounds.x || 0) + Number(x || 0),
            y: Number(screenBounds.y || 0) + Number(y || 0)
        };
    }

    function toYuiGuideScreenPoint(
        x: number,
        y: number,
        metricsOverride?: Record<string, any> | null,
    ): InterpagePoint {
        const metrics = metricsOverride || getYuiGuideWindowMetrics();
        const cropState = getYuiGuideNiriPetPhysicalCropState(metrics);
        if (cropState && cropState.cropBounds) {
            const virtualPoint = toYuiGuideNiriPetPhysicalCropVirtualPointWithState(x, y, cropState);
            return toYuiGuideScreenVirtualPoint(
                virtualPoint.x,
                virtualPoint.y,
                cropState
            );
        }
        const bounds = getYuiGuideScreenCoordinateBounds(metrics);
        const viewport = shouldApplyYuiGuideVisualViewportOffset(metrics) ? (window.visualViewport || null) : null;
        const offsetLeft = viewport && Number.isFinite(Number(viewport.offsetLeft)) ? Number(viewport.offsetLeft) : 0;
        const offsetTop = viewport && Number.isFinite(Number(viewport.offsetTop)) ? Number(viewport.offsetTop) : 0;
        return {
            x: Number(bounds.x || 0) + Number(x || 0) + offsetLeft,
            y: Number(bounds.y || 0) + Number(y || 0) + offsetTop
        };
    }

    function toYuiGuideScreenRect(
        rect: { left: number; top: number; width: number; height: number } | null | undefined,
        kind?: string,
        variant?: string,
        metricsOverride?: Record<string, any> | null,
    ): InterpageScreenRect | null {
        if (!rect || rect.width <= 0 || rect.height <= 0) {
            return null;
        }
        const metrics = metricsOverride || getYuiGuideWindowMetrics();
        const cropState = getYuiGuideNiriPetPhysicalCropState(metrics);
        const cropRect = cropState && cropState.cropBounds
            ? toYuiGuideNiriPetPhysicalCropVirtualRectWithState(rect, cropState)
            : rect;
        const point = cropState && cropState.cropBounds
            ? toYuiGuideScreenVirtualPoint(cropRect.left, cropRect.top, cropState)
            : toYuiGuideScreenPoint(rect.left, rect.top, metrics);
        const isCircle = rt.getYuiGuideChatTargetShape(kind) === 'circle';
        let radius = kind === 'window' ? 26 : Math.min(34, Math.max(18, Math.round((cropRect.height + 16) / 2)));
        if (isCircle) {
            radius = 999;
        }
        return {
            id: 'external-chat-' + (kind || 'target'),
            kind: kind || '',
            shape: isCircle ? 'circle' : 'rounded-rect',
            variant: variant || '',
            x: point.x,
            y: point.y,
            width: cropRect.width,
            height: cropRect.height,
            radius: radius
        };
    }

    function withoutTransientYuiGuideCursorEffect(cursor: Record<string, any> | null | undefined): Record<string, any> | null {
        if (!cursor) {
            return null;
        }
        const nextCursor = Object.assign({}, cursor);
        delete nextCursor.effect;
        delete nextCursor.effectDurationMs;
        return nextCursor;
    }

    function normalizeYuiGuidePcOverlaySkipControl(skipControl: any): InterpageSkipControl | null {
        return skipControl && skipControl.visible !== false
            ? {
                visible: true,
                label: String(skipControl.label || ''),
                dark: skipControl.dark === true
            }
            : null;
    }

    function readYuiGuidePcOverlaySkipControl(): InterpageSkipControl | null {
        try {
            const raw = window.localStorage.getItem(YUI_GUIDE_PC_OVERLAY_SKIP_CONTROL_KEY);
            return raw ? normalizeYuiGuidePcOverlaySkipControl(JSON.parse(raw)) : null;
        } catch (_) {
            return rt.yuiGuidePcOverlaySkipControl;
        }
    }

    function persistYuiGuidePcOverlaySkipControl(skipControl: InterpageSkipControl | null): void {
        try {
            if (skipControl) {
                window.localStorage.setItem(
                    YUI_GUIDE_PC_OVERLAY_SKIP_CONTROL_KEY,
                    JSON.stringify(skipControl)
                );
            } else {
                window.localStorage.removeItem(YUI_GUIDE_PC_OVERLAY_SKIP_CONTROL_KEY);
            }
        } catch (_) {}
    }

    function sendYuiGuidePcOverlayPatch(
        patch: Record<string, any> | null | undefined,
        retried?: number | boolean,
        options?: Record<string, any>,
    ): boolean {
        const host = getYuiGuidePcOverlayHost();
        if (!host || rt.yuiGuidePcOverlayLifecycleClosed) {
            return false;
        }
        const retryCount = Math.max(0, Math.floor(Number(retried) || 0));
        if (retryCount === 0) {
            clearYuiGuidePcOverlayDeferredReconciliation();
        }
        const sendLifecycleEpoch = yuiGuidePcOverlayLifecycleEpoch;
        const sendOptions = options || {};
        if (isYuiGuidePcOverlayRunEnded(sendOptions.tutorialRunId)) {
            return false;
        }
        if (patch && Object.prototype.hasOwnProperty.call(patch, 'spotlights')) {
            rt.yuiGuidePcOverlaySpotlights = Array.isArray(patch.spotlights) ? patch.spotlights : [];
        }
        if (patch && Object.prototype.hasOwnProperty.call(patch, 'cursor')) {
            rt.yuiGuidePcOverlayCursor = withoutTransientYuiGuideCursorEffect(patch.cursor);
        }
        if (patch && Object.prototype.hasOwnProperty.call(patch, 'skipControl')) {
            rt.yuiGuidePcOverlaySkipControl = normalizeYuiGuidePcOverlaySkipControl(patch.skipControl);
            persistYuiGuidePcOverlaySkipControl(rt.yuiGuidePcOverlaySkipControl);
        } else {
            rt.yuiGuidePcOverlaySkipControl = readYuiGuidePcOverlaySkipControl();
        }
        const payload: Record<string, any> = {
            spotlights: rt.yuiGuidePcOverlaySpotlights
        };
        if (patch && Object.prototype.hasOwnProperty.call(patch, 'cursor')) {
            payload.cursor = patch.cursor || null;
        } else if (rt.yuiGuidePcOverlayCursor) {
            payload.cursor = rt.yuiGuidePcOverlayCursor;
        }
        payload.skipControl = rt.yuiGuidePcOverlaySkipControl;
        const runId = resolveYuiGuidePcOverlayRunIdForSend(
            sendOptions.tutorialRunId,
            sendOptions.allowCreateRun
        );
        if (!runId || isYuiGuidePcOverlayRunEnded(runId)) {
            return false;
        }
        if (!rt.yuiGuidePcOverlayActive && sendOptions.skipBegin !== true && typeof host.begin === 'function') {
            try {
                Promise.resolve(host.begin({ tutorialRunId: runId })).then(function (result: any) {
                    if (
                        rt.yuiGuidePcOverlayLifecycleClosed
                        || sendLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch
                    ) {
                        return;
                    }
                    if (result && result.stale === true) {
                        // The paired update carries the state and owns stale retries.
                        return;
                    }
                    if (result && result.ok === false) {
                        rt.yuiGuidePcOverlayActive = false;
                        rt.yuiGuidePcOverlayReady = false;
                    }
                }).catch(function () {
                    if (sendLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch) {
                        return;
                    }
                    rt.yuiGuidePcOverlayActive = false;
                    rt.yuiGuidePcOverlayReady = false;
                });
                rt.yuiGuidePcOverlayActive = true;
            } catch (_) {}
        }
        yuiGuidePcOverlaySequence = nextYuiGuidePcOverlaySequence();
        const updateSequence = yuiGuidePcOverlaySequence;
        try {
            Promise.resolve(host.update!({
                tutorialRunId: runId,
                sceneId: 'external-chat',
                sequence: updateSequence,
                payload: payload
            })).then(function (result: any) {
                if (
                    rt.yuiGuidePcOverlayLifecycleClosed
                    || sendLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch
                ) {
                    return;
                }
                if (result && result.stale === true) {
                    handleYuiGuidePcOverlayStaleResult(
                        result,
                        patch,
                        runId,
                        retryCount,
                        sendLifecycleEpoch,
                        updateSequence
                    );
                    return;
                }
                if (result && result.ok === false) {
                    rt.yuiGuidePcOverlayReady = false;
                    return;
                }
                rt.yuiGuidePcOverlayReady = true;
            }).catch(function () {
                if (sendLifecycleEpoch !== yuiGuidePcOverlayLifecycleEpoch) {
                    return;
                }
                rt.yuiGuidePcOverlayReady = false;
            });
            rt.yuiGuidePcOverlayReady = true;
            return true;
        } catch (_) {
            rt.yuiGuidePcOverlayReady = false;
            return false;
        }
    }

    function setYuiGuidePcOverlaySkipControl(visible: boolean, label?: string): boolean {
        const skipControl: InterpageSkipControl | null = visible === true
            ? {
                visible: true,
                label: typeof label === 'string' && label ? label : 'Skip',
                dark: !!(
                    document.documentElement
                    && (
                        document.documentElement.getAttribute('data-theme') === 'dark'
                        || document.documentElement.classList.contains('dark')
                    )
                )
            }
            : null;
        rt.yuiGuidePcOverlaySkipControl = skipControl;
        return sendYuiGuidePcOverlayPatch({
            skipControl: skipControl
        }, false, {
            // Teardown can hide the control after the lifecycle has cleared its
            // run id. Update an existing run when present, but never create a
            // replacement overlay run just to send an empty skip state.
            allowCreateRun: visible !== false
        });
    }

    rt.getYuiGuideChatSpotlightElement = getYuiGuideChatSpotlightElement;
    rt.isYuiGuidePcOverlayAvailable = isYuiGuidePcOverlayAvailable;
    rt.getExistingYuiGuidePcOverlayRunId = getExistingYuiGuidePcOverlayRunId;
    rt.isYuiGuidePcOverlayRunEnded = isYuiGuidePcOverlayRunEnded;
    rt.resolveCanonicalYuiGuideBridgeRunId = resolveCanonicalYuiGuideBridgeRunId;
    rt.rememberYuiGuidePcOverlayRunId = rememberYuiGuidePcOverlayRunId;
    rt.getYuiGuidePcOverlayRunIdFromMessage = getYuiGuidePcOverlayRunIdFromMessage;
    rt.isYuiGuideLifecycleScopedAction = isYuiGuideLifecycleScopedAction;
    rt.isYuiGuideLifecycleStartAction = isYuiGuideLifecycleStartAction;
    rt.openYuiGuidePcOverlayLifecycle = openYuiGuidePcOverlayLifecycle;
    rt.closeYuiGuidePcOverlayLifecycle = closeYuiGuidePcOverlayLifecycle;
    rt.isYuiGuideMessageForCurrentLifecycle = isYuiGuideMessageForCurrentLifecycle;
    rt.getYuiGuideWindowMetrics = getYuiGuideWindowMetrics;
    rt.toYuiGuideScreenPoint = toYuiGuideScreenPoint;
    rt.toYuiGuideScreenRect = toYuiGuideScreenRect;
    rt.sendYuiGuidePcOverlayPatch = sendYuiGuidePcOverlayPatch;
    rt.setYuiGuidePcOverlaySkipControl = setYuiGuidePcOverlaySkipControl;
    rt.mod.setYuiGuidePcOverlaySkipControl = setYuiGuidePcOverlaySkipControl;
}
