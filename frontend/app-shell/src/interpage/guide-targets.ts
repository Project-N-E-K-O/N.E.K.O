/**
 * frontend/app-shell/src/interpage/guide-targets.ts
 * Yui guide external chat target lookup, spotlight tracking, virtual cursor
 * motion/drag relay, avatar-tool button click helper, and PC overlay teardown.
 *
 * Strictly zero top-level side effects.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { guideTargetCenter, measureGuideTarget, spotlightBounds } from '@neko/shared-yui-guide/geometry';
import type {
    InterpagePoint,
    InterpageRuntime,
    InterpageScreenRect,
} from './bootstrap-resources-and-model-reload';

const YUI_GUIDE_CHAT_CAPSULE_TEXT_ALIGNMENT_RATIO = 0.6;

export function initGuideTargets(rt: InterpageRuntime): void {
    function isYuiGuidePcCursorOnlyMode(): boolean {
        return rt.isYuiGuidePcOverlayAvailable();
    }

    function createYuiGuideTargetGeometryRegistry(): any {
        if (
            window.YuiGuideCommon
            && typeof window.YuiGuideCommon.createTutorialTargetGeometryRegistry === 'function'
        ) {
            return window.YuiGuideCommon.createTutorialTargetGeometryRegistry();
        }
        return null;
    }

    function getYuiGuideTargetGeometryRegistry(): any {
        if (!rt.yuiGuideTargetGeometryRegistry) {
            rt.yuiGuideTargetGeometryRegistry = createYuiGuideTargetGeometryRegistry();
        }
        return rt.yuiGuideTargetGeometryRegistry;
    }

    function getYuiGuideChatTargetRegistryEntryByExternalKind(kind?: string): any {
        const registry = getYuiGuideTargetGeometryRegistry();
        if (!registry || typeof registry.getByExternalKind !== 'function') {
            return null;
        }
        return registry.getByExternalKind(kind);
    }

    function getYuiGuideChatTargetShape(kind?: string): string {
        if (
            kind === 'avatar-tools'
            || kind === 'galgame'
            || kind === 'tool-toggle'
            || kind === 'avatar-tool-items'
            || kind === 'avatar-tools-and-items'
            || kind === 'mini-game-choices'
        ) {
            return 'circle';
        }
        const entry = getYuiGuideChatTargetRegistryEntryByExternalKind(kind);
        return entry && entry.shape ? entry.shape : 'rounded-rect';
    }

    function shouldAlignYuiGuideChatSpotlightToCapsuleText(
        kind: string,
        variant: string,
        metrics: Record<string, any> | null | undefined,
    ): boolean {
        if (kind === 'input' && variant === 'plain-capsule') {
            return true;
        }
        return kind === 'capsule-input'
            && !!metrics
            && metrics.waylandWorkAreaCarrier === true
            && metrics.niriWaylandRuntime !== true;
    }

    function getYuiGuideChatSpotlightTarget(kind: string): Element | null {
        if (!kind || typeof document === 'undefined') {
            return null;
        }

        const entry = getYuiGuideChatTargetRegistryEntryByExternalKind(kind);
        if (entry && Array.isArray(entry.localSelectors)) {
            let registryTarget: Element | null = null;
            entry.localSelectors.some(function (selector: string) {
                registryTarget = getYuiGuideChatVisibleElement(selector);
                return !!registryTarget;
            });
            if (registryTarget) {
                return registryTarget;
            }
        }

        if (kind === 'input') {
            return document.querySelector('#react-chat-window-root [data-compact-geometry-owner="surface"][data-compact-geometry-item="input"]')
                || document.querySelector('#react-chat-window-root [data-compact-geometry-owner="surface"][data-compact-geometry-item="capsule"]')
                || document.querySelector('#react-chat-window-root .compact-chat-surface-frame')
                || document.querySelector('#react-chat-window-root .compact-chat-surface-shell')
                || document.querySelector('#react-chat-window-root .composer-panel')
                || document.querySelector('#react-chat-window-root .composer-input-shell')
                || document.getElementById('text-input-area');
        }

        if (kind === 'window') {
            return document.getElementById('react-chat-window-shell');
        }

        const itemTargets = getYuiGuideChatSpotlightItemTargets(kind);
        if (itemTargets.length > 0) {
            return itemTargets[0];
        }

        return null;
    }

    function getYuiGuideChatCapsuleTextAnchor(): { element: Element; rect: DOMRect } | null {
        const anchor = getYuiGuideChatVisibleElement('#react-chat-window-root [data-compact-hit-region-id="capsule:text"]')
            || getYuiGuideChatVisibleElement('#react-chat-window-root .compact-chat-capsule-button');
        const rect = measureGuideTarget(anchor);
        if (!anchor || !rect) {
            return null;
        }
        return {
            element: anchor,
            rect: rect
        };
    }

    function getYuiGuideChatSpotlightSourceRect(
        kind: string,
        variant: string,
        rect: { left: number; top: number; width: number; height: number },
        metrics: Record<string, any> | null | undefined,
    ): { rect: { left: number; top: number; width: number; height: number } } {
        const sourceRect = {
            left: rect.left,
            top: rect.top,
            width: rect.width,
            height: rect.height
        };
        if (shouldAlignYuiGuideChatSpotlightToCapsuleText(kind, variant, metrics)) {
            const anchor = getYuiGuideChatCapsuleTextAnchor();
            const anchorRect = anchor && anchor.rect;
            if (
                anchorRect
                && anchorRect.left > rect.left
                && anchorRect.left < rect.left + rect.width
            ) {
                const anchorOffsetX = anchorRect.left - rect.left;
                sourceRect.left = rect.left + anchorOffsetX * YUI_GUIDE_CHAT_CAPSULE_TEXT_ALIGNMENT_RATIO;
            }
        }
        return { rect: sourceRect };
    }

    function getYuiGuideChatVisibleElement(selector: string, root?: ParentNode | null): Element | null {
        const scope: ParentNode = root || document;
        const elements = Array.prototype.slice.call(scope.querySelectorAll(selector)) as Element[];
        for (let index = 0; index < elements.length; index += 1) {
            const element = elements[index];
            if (measureGuideTarget(element)) {
                return element;
            }
        }
        return null;
    }

    function getYuiGuideChatVisibleElements(selector: string, root?: ParentNode | null): Element[] {
        const scope: ParentNode = root || document;
        return (Array.prototype.slice.call(scope.querySelectorAll(selector)) as Element[]).filter(function (element, index, array) {
            return array.indexOf(element) === index && !!measureGuideTarget(element);
        });
    }

    function getYuiGuideChatVisibleElementsFromSelectors(selectors: string[]): Element[] {
        const results: Element[] = [];
        (Array.isArray(selectors) ? selectors : []).forEach(function (selector) {
            getYuiGuideChatVisibleElements(selector).forEach(function (element) {
                if (results.indexOf(element) < 0) {
                    results.push(element);
                }
            });
        });
        return results;
    }

    function getYuiGuideChatSpotlightItemTargets(kind: string): Element[] {
        if (kind === 'tool-toggle') {
            return [getYuiGuideChatVisibleElement('.compact-input-tool-toggle')].filter(Boolean) as Element[];
        }
        if (kind === 'history') {
            return [
                getYuiGuideChatVisibleElement('.compact-export-history-anchor')
            ].filter(Boolean) as Element[];
        }
        if (kind === 'avatar-tools') {
            return [
                getYuiGuideChatVisibleElement('.compact-input-tool-item-avatar[data-avatar-tool-id="fist"]'),
                getYuiGuideChatVisibleElement('.compact-input-tool-item-avatar')
            ].filter(Boolean) as Element[];
        }
        if (kind === 'avatar-tool-items') {
            return getYuiGuideChatVisibleElements('.compact-input-tool-item-avatar[data-avatar-tool-id]')
                .concat(getYuiGuideChatVisibleElements('.composer-icon-button[data-avatar-tool-id]'))
                .filter(function (element, index, array) {
                    return array.indexOf(element) === index;
                });
        }
        if (kind === 'galgame') {
            return [
                getYuiGuideChatVisibleElement('.compact-input-tool-item-galgame'),
                getYuiGuideChatVisibleElement('.composer-galgame-btn')
            ].filter(Boolean) as Element[];
        }
        return [];
    }

    function isYuiGuideButtonDisabled(button: HTMLElement): boolean {
        if ((button as HTMLButtonElement).disabled === true) {
            return true;
        }
        if (typeof button.getAttribute === 'function') {
            if (button.getAttribute('aria-disabled') === 'true') {
                return true;
            }
            const disabledAttr = button.getAttribute('disabled');
            if (disabledAttr !== null && disabledAttr !== undefined) {
                return true;
            }
        }
        return false;
    }

    function isYuiGuideAvatarToolInEditMode(button: HTMLElement): boolean {
        if (typeof button.closest === 'function') {
            return Boolean(button.closest('[data-hang-editing="true"], [data-compact-tool-editing="true"]'));
        }
        return false;
    }

    function isYuiGuideButtonHidden(button: HTMLElement): boolean {
        if ((button as { isConnected?: boolean }).isConnected === false) {
            return true;
        }
        if ((button as HTMLElement).hidden === true) {
            return true;
        }
        if (typeof button.getAttribute === 'function') {
            if (button.getAttribute('aria-hidden') === 'true') {
                return true;
            }
            const hiddenAttr = button.getAttribute('hidden');
            if (hiddenAttr !== null && hiddenAttr !== undefined) {
                return true;
            }
        }
        if (typeof button.closest === 'function') {
            if (button.closest('[hidden], [aria-hidden="true"]')) {
                return true;
            }
        }
        return false;
    }

    function clickYuiGuideAvatarToolButton(_reason?: string): boolean {
        const target = getYuiGuideChatSpotlightTarget('avatar-tools');
        let button: HTMLElement | null = null;
        if (target) {
            if (target.tagName === 'BUTTON' || target.getAttribute('role') === 'button') {
                button = target as HTMLElement;
            } else {
                button = (target.querySelector('button, [role="button"]') || target) as HTMLElement;
            }
        } else if (typeof document !== 'undefined') {
            button = (
                getYuiGuideChatVisibleElement('#react-chat-window-root .compact-input-tool-item-avatar button')
                || getYuiGuideChatVisibleElement('.compact-input-tool-item-avatar button')
                || document.querySelector('#react-chat-window-root .compact-input-tool-item-avatar button')
            ) as HTMLElement | null;
        }
        if (
            !button
            || typeof button.click !== 'function'
            || isYuiGuideButtonHidden(button)
            || isYuiGuideButtonDisabled(button)
            || isYuiGuideAvatarToolInEditMode(button)
        ) {
            return false;
        }
        button.click();
        return true;
    }

    function getYuiGuideChatCursorTarget(kind: string, options?: Record<string, any>): Element | null {
        const normalizedOptions = options || {};
        const targetIndex = Number.isFinite(Number(normalizedOptions.targetIndex))
            ? Math.max(0, Math.floor(Number(normalizedOptions.targetIndex)))
            : 0;
        const entry = getYuiGuideChatTargetRegistryEntryByExternalKind(kind);
        const targets = entry && Array.isArray(entry.localSelectors)
            ? getYuiGuideChatVisibleElementsFromSelectors(entry.localSelectors)
            : getYuiGuideChatSpotlightItemTargets(kind);
        if (targets.length > 0) {
            return targets[Math.min(targetIndex, targets.length - 1)];
        }
        return getYuiGuideChatSpotlightTarget(kind);
    }

    function getYuiGuideChatCursorTargetPoint(kind: string, options?: Record<string, any>): InterpagePoint | null {
        const target = getYuiGuideChatCursorTarget(kind, options);
        const rect = measureGuideTarget(target);
        return rect ? guideTargetCenter(rect) : null;
    }

    function ensureYuiGuideChatCursorElement(): HTMLElement | null {
        let cursor = document.getElementById('yui-guide-chat-cursor');
        if (cursor) return cursor;
        if (!document.body) return null;
        cursor = document.createElement('div');
        cursor.id = 'yui-guide-chat-cursor';
        cursor.setAttribute('aria-hidden', 'true');
        cursor.style.position = 'fixed';
        cursor.style.left = '0';
        cursor.style.top = '0';
        cursor.style.width = '18px';
        cursor.style.height = '18px';
        cursor.style.borderRadius = '999px';
        cursor.style.background = 'rgba(80, 140, 255, 0.78)';
        cursor.style.boxShadow = '0 0 0 4px rgba(80, 140, 255, 0.22), 0 8px 18px rgba(0, 0, 0, 0.24)';
        cursor.style.pointerEvents = 'none';
        cursor.style.zIndex = '2147483600';
        cursor.style.opacity = '0';
        cursor.style.transform = 'translate3d(-9999px, -9999px, 0)';
        cursor.style.transitionProperty = 'transform, opacity, box-shadow, background-color';
        cursor.style.transitionTimingFunction = 'cubic-bezier(0.22, 1, 0.36, 1)';
        document.body.appendChild(cursor);
        return cursor;
    }

    function hideYuiGuideChatCursorElement(): void {
        const cursor = document.getElementById('yui-guide-chat-cursor');
        if (!cursor) return;
        cursor.style.opacity = '0';
        cursor.hidden = true;
    }

    function reportYuiGuideChatCursorAnchor(
        screenPoint: InterpagePoint | null,
        kind: string,
        effect: unknown,
        effectDurationMs: unknown,
        options?: { settled?: boolean },
    ): void {
        if (!screenPoint) {
            return;
        }
        const message = {
            x: screenPoint.x,
            y: screenPoint.y,
            kind: kind || '',
            effect: typeof effect === 'string' ? effect : '',
            effectDurationMs: Math.max(0, Math.floor(Number(effectDurationMs) || 0)),
            source: 'external-chat',
            settled: !!(options && options.settled),
            timestamp: Date.now(),
            bypassDedup: true
        };
        rt.postYuiGuideMessageToPet('yui_guide_chat_cursor_anchor', message);
    }

    function publishYuiGuideChatCursorAnchor(
        kind: string,
        point: InterpagePoint | null,
        options: Record<string, any> | undefined,
        settled: boolean,
    ): void {
        if (!point) {
            return;
        }
        reportYuiGuideChatCursorAnchor(point, kind, options && options.effect, options && options.effectDurationMs, {
            settled: settled === true
        });
    }

    function moveYuiGuideChatCursor(
        kind: string,
        point: InterpagePoint | null,
        options?: Record<string, any>,
    ): boolean {
        if (!point) return false;
        const normalizedOptions = options || {};
        const duration = normalizedOptions && Number.isFinite(Number(normalizedOptions.durationMs))
            ? Math.max(0, Math.floor(Number(normalizedOptions.durationMs)))
            : 240;
        if (isYuiGuidePcCursorOnlyMode()) {
            const screenPoint = rt.toYuiGuideScreenPoint(point.x, point.y);
            rt.yuiGuideChatCursorPoint = { x: point.x, y: point.y };
            rt.sendYuiGuidePcOverlayPatch({
                cursor: {
                    visible: true,
                    x: screenPoint.x,
                    y: screenPoint.y,
                    durationMs: duration,
                    effect: normalizedOptions.effect || '',
                    effectDurationMs: Math.max(0, Math.floor(Number(normalizedOptions.effectDurationMs) || 0))
                }
            }, false, {
                tutorialRunId: normalizedOptions.pcOverlayRunId
            });
            publishYuiGuideChatCursorAnchor(kind, screenPoint, normalizedOptions, duration === 0);
            if (duration > 0) {
                const anchorToken = rt.yuiGuideChatCursorRequestToken;
                window.setTimeout(function () {
                    if (anchorToken !== rt.yuiGuideChatCursorRequestToken) {
                        return;
                    }
                    publishYuiGuideChatCursorAnchor(kind, screenPoint, normalizedOptions, true);
                }, duration);
            }
            return true;
        }
        const cursor = ensureYuiGuideChatCursorElement();
        if (!cursor) return false;
        cursor.style.transitionDuration = duration + 'ms, 120ms, 120ms, 120ms';
        cursor.hidden = false;
        cursor.style.opacity = '1';
        cursor.style.transform = 'translate3d(' + Math.round(point.x - 9) + 'px, ' + Math.round(point.y - 9) + 'px, 0)';
        rt.yuiGuideChatCursorPoint = { x: point.x, y: point.y };
        return true;
    }

    // A home handoff is a single starting point, not a standing request to
    // animate. Hiding the cursor clears its local position but must not make
    // the same handoff eligible again. Other windows still need the shared key.
    let lastPcCursorPlacementAt = 0;
    const handoffsThisTick = new Set<string>();

    function consumePcCursorHandoff(point: InterpagePoint, options: Record<string, unknown>): number {
        const previousPlacement = lastPcCursorPlacementAt;
        const now = Date.now();
        lastPcCursorPlacementAt = now;
        try {
            // The director can publish another point in the same millisecond.
            // Consume the actual snapshot even when an explicit duration wins.
            const raw = window.localStorage.getItem(rt.YUI_GUIDE_EXTERNAL_CHAT_CURSOR_SCREEN_POINT_KEY);
            // Test the previous tick before rotating it. The cursor may have
            // been hidden immediately after a placement on the anchor tick.
            const alreadyPlaced = raw !== null && handoffsThisTick.has(raw);
            if (now !== previousPlacement) handoffsThisTick.clear();
            if (!raw || alreadyPlaced) return 0;
            handoffsThisTick.add(raw);
            if (options.durationMs !== null || rt.yuiGuideChatCursorPoint || options.freezePoint
                || (options.effect !== 'move' && options.effect !== 'wobble')) return 0;
            if (window.matchMedia?.('(prefers-reduced-motion: reduce)').matches
                || window.nekoTerminalControl?.isReadonly?.()) return 0;
            const anchor = JSON.parse(raw);
            if (!anchor || anchor.source !== 'home-director-handoff'
                || !Number.isFinite(anchor.x) || !Number.isFinite(anchor.y) || !Number.isFinite(anchor.at)
                || anchor.at < previousPlacement || anchor.at > now || now - anchor.at > 30_000
                || (typeof options.timestamp === 'number' && anchor.at > options.timestamp)
                || (anchor.lanlan_name && anchor.lanlan_name !== rt.getCurrentCharacterName())
                || window.nekoTerminalControl?.fromOtherTerminal?.(anchor)) return 0;

            const run = rt.getYuiGuidePcOverlayLifecycleRunId();
            // An older, unscoped producer can only seed an unbound first run.
            if (anchor.tutorialRunId) {
                if (anchor.tutorialRunId !== (run || options.pcOverlayRunId)) return 0;
            } else if (run || rt.getYuiGuidePcOverlayLifecycleInvalidationEpoch() > 0) {
                return 0;
            }
            // Keep the original cross-window timing curve and the PC overlay's 2px dead zone.
            const distance = Math.hypot(point.x - anchor.x, point.y - anchor.y);
            if (!Number.isFinite(distance) || distance < 2) return 0;
            return Math.max(900, Math.min(1600, Math.round(distance * 0.86)));
        } catch {
            return 0;
        }
    }

    function applyYuiGuideChatCursor(kind: string, options?: Record<string, any>): boolean {
        const normalizedOptions = options || {};
        const freezePoint = normalizedOptions.freezePoint === true;
        if (freezePoint) {
            rt.yuiGuideChatCursorRequestToken += 1;
        } else {
            rt.yuiGuideChatCursorRequestToken = rt.yuiGuideChatCursorRequestToken + 1;
        }
        if (!kind) {
            if (isYuiGuidePcCursorOnlyMode() && normalizedOptions.preservePcOverlayCursor !== true) {
                rt.sendYuiGuidePcOverlayPatch({
                    cursor: { visible: false }
                }, false, {
                    tutorialRunId: normalizedOptions.pcOverlayRunId,
                    allowCreateRun: !(normalizedOptions.allowCreatePcOverlayRun === false),
                    skipBegin: normalizedOptions.skipPcOverlayBegin === true
                });
            } else if (isYuiGuidePcCursorOnlyMode()) {
                rt.yuiGuidePcOverlayCursor = null;
            }
            hideYuiGuideChatCursorElement();
            rt.yuiGuideChatCursorPoint = null;
            return true;
        }
        if (isYuiGuidePcCursorOnlyMode()) {
            const targetPoint = getYuiGuideChatCursorTargetPoint(kind, normalizedOptions);
            const freezeKey = kind + ':' + (normalizedOptions.timestamp || '');
            const frozenScreenPoint = freezePoint ? rt.yuiGuideChatCursorFrozenScreenPoints[freezeKey] : null;
            if (!targetPoint && !frozenScreenPoint) return false;
            let screenPoint = frozenScreenPoint || rt.toYuiGuideScreenPoint(targetPoint!.x, targetPoint!.y);
            if (freezePoint && rt.yuiGuideChatCursorFrozenScreenPoints[freezeKey]) {
                screenPoint = rt.yuiGuideChatCursorFrozenScreenPoints[freezeKey];
            } else if (freezePoint) {
                rt.yuiGuideChatCursorFrozenScreenPoints[freezeKey] = screenPoint;
            }
            // The relay uses null for omitted durations. Never override an explicit zero.
            const handoffDuration = consumePcCursorHandoff(screenPoint, normalizedOptions);
            const duration = normalizedOptions.durationMs === null
                ? handoffDuration
                : Number.isFinite(Number(normalizedOptions.durationMs))
                    ? Math.max(0, Math.floor(Number(normalizedOptions.durationMs)))
                    : 240;
            if (targetPoint) {
                rt.yuiGuideChatCursorPoint = { x: targetPoint.x, y: targetPoint.y };
            }
            rt.sendYuiGuidePcOverlayPatch({
                cursor: {
                    visible: true,
                    x: screenPoint.x,
                    y: screenPoint.y,
                    durationMs: duration,
                    effect: normalizedOptions.effect || '',
                    effectDurationMs: Math.max(0, Math.floor(Number(normalizedOptions.effectDurationMs) || 0))
                }
            }, false, {
                tutorialRunId: normalizedOptions.pcOverlayRunId
            });
            publishYuiGuideChatCursorAnchor(kind, screenPoint, normalizedOptions, duration === 0);
            if (duration > 0) {
                const anchorToken = rt.yuiGuideChatCursorRequestToken;
                window.setTimeout(function () {
                    if (anchorToken !== rt.yuiGuideChatCursorRequestToken) {
                        return;
                    }
                    publishYuiGuideChatCursorAnchor(kind, screenPoint, normalizedOptions, true);
                }, duration);
            }
            return true;
        }
        return moveYuiGuideChatCursor(kind, getYuiGuideChatCursorTargetPoint(kind, normalizedOptions), normalizedOptions);
    }

    function applyYuiGuideChatCursorDrag(kind: string, options?: Record<string, any>): boolean {
        rt.yuiGuideChatCursorRequestToken = rt.yuiGuideChatCursorRequestToken + 1;
        const start = rt.yuiGuideChatCursorPoint || getYuiGuideChatCursorTargetPoint(kind, options || {});
        if (!start) return false;
        return moveYuiGuideChatCursor(kind, {
            x: start.x + (Number.isFinite(Number(options && options.deltaX)) ? Number(options!.deltaX) : 0),
            y: start.y + (Number.isFinite(Number(options && options.deltaY)) ? Number(options!.deltaY) : 0)
        }, options || {});
    }

    function clearYuiGuideChatSpotlightTracking(): void {
        if (rt.yuiGuideChatSpotlightTimer) {
            rt.yuiGuideChatSpotlightResources.clearInterval(rt.yuiGuideChatSpotlightTimer);
            rt.yuiGuideChatSpotlightTimer = 0;
        }
        rt.yuiGuideChatSpotlightResources.destroy();
        rt.yuiGuideChatSpotlightResources = rt.createAppInterpageScopedResources();
    }

    function rememberYuiGuideChatPcSpotlightRects(
        kind: string,
        rects: InterpageScreenRect[],
        variant: string,
    ): void {
        rt.yuiGuideChatSpotlightLastPcKind = kind || '';
        rt.yuiGuideChatSpotlightLastPcVariant = typeof variant === 'string' ? variant : '';
        rt.yuiGuideChatSpotlightLastPcRects = Array.isArray(rects)
            ? rects.map(function (rect) {
                return Object.assign({}, rect);
            })
            : [];
    }

    function clearYuiGuideChatPcSpotlightRects(): void {
        rt.yuiGuideChatSpotlightLastPcKind = '';
        rt.yuiGuideChatSpotlightLastPcVariant = '';
        rt.yuiGuideChatSpotlightLastPcRects = [];
    }

    function cloneYuiGuideChatPcSpotlightRects(): InterpageScreenRect[] {
        return rt.yuiGuideChatSpotlightLastPcRects.map(function (pcRect) {
            return Object.assign({}, pcRect);
        });
    }

    function preserveYuiGuideChatSpotlightDuringResistance(kind: string, pcOverlayRunId: string): boolean {
        if (
            rt.yuiGuideChatSpotlightLastPcKind === kind
            && rt.yuiGuideChatSpotlightLastPcVariant === rt.yuiGuideChatSpotlightVariant
            && rt.yuiGuideChatSpotlightLastPcRects.length > 0
        ) {
            rt.sendYuiGuidePcOverlayPatch({
                spotlights: cloneYuiGuideChatPcSpotlightRects()
            }, false, {
                tutorialRunId: pcOverlayRunId || rt.yuiGuideChatSpotlightPcOverlayRunId
            });
            return true;
        }
        updateYuiGuideChatSpotlight(kind, pcOverlayRunId || rt.yuiGuideChatSpotlightPcOverlayRunId);
        return true;
    }

    function isYuiGuideChatInputSpotlightKind(kind: string): boolean {
        return kind === 'input' || kind === 'capsule-input';
    }

    function scheduleYuiGuideChatInputSpotlightRetry(kind?: string, pcOverlayRunId?: string): void {
        const retryKind = typeof kind === 'string' && kind ? kind : rt.yuiGuideChatSpotlightKind;
        const retryRunId = typeof pcOverlayRunId === 'string' && pcOverlayRunId
            ? pcOverlayRunId
            : rt.yuiGuideChatSpotlightPcOverlayRunId;
        if (!isYuiGuideChatInputSpotlightKind(retryKind)) {
            return;
        }

        [80, 180, 360, 720, 1200].forEach(function (delayMs) {
            rt.yuiGuideChatSpotlightResources.setTimeout(function () {
                if (rt.yuiGuideChatSpotlightKind === retryKind) {
                    updateYuiGuideChatSpotlight(retryKind, retryRunId);
                }
            }, delayMs);
        });
    }

    function ensureYuiGuideChatSpotlightTracking(pcOverlayRunId: string): void {
        if (typeof pcOverlayRunId === 'string' && pcOverlayRunId) {
            rt.yuiGuideChatSpotlightPcOverlayRunId = pcOverlayRunId;
        }
        if (!rt.yuiGuideChatSpotlightKind || rt.yuiGuideChatSpotlightTimer) {
            return;
        }
        rt.yuiGuideChatSpotlightTimer = rt.yuiGuideChatSpotlightResources.setInterval(function () {
            updateYuiGuideChatSpotlight(rt.yuiGuideChatSpotlightKind, rt.yuiGuideChatSpotlightPcOverlayRunId);
        }, 120);
    }

    function updateYuiGuideChatSpotlight(kind: string, pcOverlayRunId: string): void {
        const pcOverlayAvailable = rt.isYuiGuidePcOverlayAvailable();
        const pcWindowMetrics = pcOverlayAvailable && typeof rt.getYuiGuideWindowMetrics === 'function'
            ? rt.getYuiGuideWindowMetrics()
            : null;
        const spotlight = rt.getYuiGuideChatSpotlightElement(!pcOverlayAvailable);
        const patchOptions = {
            tutorialRunId: pcOverlayRunId || rt.yuiGuideChatSpotlightPcOverlayRunId
        };

        const target = getYuiGuideChatSpotlightTarget(kind);
        const rect = target && typeof target.getBoundingClientRect === 'function'
            ? target.getBoundingClientRect()
            : null;
        const sourceRectInfo = rect
            ? getYuiGuideChatSpotlightSourceRect(kind, rt.yuiGuideChatSpotlightVariant, rect, pcWindowMetrics)
            : null;
        const sourceRect = sourceRectInfo ? sourceRectInfo.rect : rect;

        if (!sourceRect || sourceRect.width <= 0 || sourceRect.height <= 0) {
            if (pcOverlayAvailable) {
                if (
                    kind
                    && rt.yuiGuideChatSpotlightLastPcKind === kind
                    && rt.yuiGuideChatSpotlightLastPcVariant === rt.yuiGuideChatSpotlightVariant
                    && rt.yuiGuideChatSpotlightLastPcRects.length > 0
                ) {
                    rt.sendYuiGuidePcOverlayPatch({
                        spotlights: rt.yuiGuideChatSpotlightLastPcRects.map(function (pcRect) {
                            return Object.assign({}, pcRect);
                        })
                    }, false, patchOptions);
                }
            }
            if (spotlight) {
                spotlight.hidden = true;
                spotlight.classList.remove('is-visible', 'is-window', 'is-input');
            }
            return;
        }

        const padding = kind === 'window' ? 10 : 8;
        const radius = kind === 'window' ? 26 : Math.min(34, Math.max(18, Math.round((sourceRect.height + padding * 2) / 2)));
        const bounds = spotlightBounds(sourceRect, padding);
        if (pcOverlayAvailable) {
            const pcRects = [rt.toYuiGuideScreenRect(bounds, kind, rt.yuiGuideChatSpotlightVariant, pcWindowMetrics)]
                .filter(Boolean) as InterpageScreenRect[];
            rememberYuiGuideChatPcSpotlightRects(kind, pcRects, rt.yuiGuideChatSpotlightVariant);
            rt.sendYuiGuidePcOverlayPatch({ spotlights: pcRects }, false, patchOptions);
            if (spotlight) {
                spotlight.hidden = true;
                spotlight.classList.remove('is-visible', 'is-window', 'is-input');
            }
            return;
        }
        if (!spotlight) {
            return;
        }
        spotlight.hidden = false;
        spotlight.classList.remove('is-window', 'is-input');
        spotlight.classList.add(kind === 'window' ? 'is-window' : 'is-input');
        spotlight.classList.add('is-visible');
        spotlight.style.left = Math.round(bounds.left) + 'px';
        spotlight.style.top = Math.round(bounds.top) + 'px';
        spotlight.style.width = Math.round(bounds.width) + 'px';
        spotlight.style.height = Math.round(bounds.height) + 'px';
        spotlight.style.borderRadius = radius + 'px';
    }

    function applyYuiGuideChatSpotlight(kind: string, options?: Record<string, any>): void {
        const normalizedKind = typeof kind === 'string' ? kind : '';
        const pcOverlayRunId = options && typeof options.pcOverlayRunId === 'string'
            ? options.pcOverlayRunId
            : '';
        const hasVariantOption = options && Object.prototype.hasOwnProperty.call(options, 'variant');
        const normalizedVariant = hasVariantOption && typeof options!.variant === 'string'
            ? options!.variant.trim()
            : (normalizedKind && normalizedKind === rt.yuiGuideChatSpotlightKind ? rt.yuiGuideChatSpotlightVariant : '');
        if (pcOverlayRunId) {
            rt.yuiGuideChatSpotlightPcOverlayRunId = pcOverlayRunId;
        }
        if (normalizedKind && options && options.preserveDuringResistance === true) {
            if (rt.yuiGuideChatSpotlightKind && rt.yuiGuideChatSpotlightKind !== normalizedKind) {
                clearYuiGuideChatSpotlightTracking();
            }
            rt.yuiGuideChatSpotlightKind = normalizedKind;
            rt.yuiGuideChatSpotlightVariant = normalizedVariant;
            preserveYuiGuideChatSpotlightDuringResistance(normalizedKind, pcOverlayRunId);
            scheduleYuiGuideChatInputSpotlightRetry(normalizedKind, pcOverlayRunId);
            ensureYuiGuideChatSpotlightTracking(pcOverlayRunId);
            return;
        }
        if (
            !normalizedKind
            && options
            && options.preserveDuringResistance === true
            && rt.yuiGuideChatSpotlightKind
            && rt.yuiGuideChatSpotlightLastPcKind === rt.yuiGuideChatSpotlightKind
            && rt.yuiGuideChatSpotlightLastPcVariant === rt.yuiGuideChatSpotlightVariant
            && rt.yuiGuideChatSpotlightLastPcRects.length > 0
        ) {
            updateYuiGuideChatSpotlight(rt.yuiGuideChatSpotlightKind, pcOverlayRunId);
            ensureYuiGuideChatSpotlightTracking(pcOverlayRunId);
            return;
        }
        rt.yuiGuideChatSpotlightKind = normalizedKind;
        rt.yuiGuideChatSpotlightVariant = normalizedKind ? normalizedVariant : '';
        clearYuiGuideChatSpotlightTracking();

        if (!rt.yuiGuideChatSpotlightKind) {
            const clearSpotlightRunId = pcOverlayRunId || rt.yuiGuideChatSpotlightPcOverlayRunId;
            clearYuiGuideChatPcSpotlightRects();
            rt.yuiGuideChatSpotlightPcOverlayRunId = '';
            rt.yuiGuideChatSpotlightVariant = '';
            rt.sendYuiGuidePcOverlayPatch({ spotlights: [] }, false, {
                tutorialRunId: clearSpotlightRunId,
                allowCreateRun: !(options && options.allowCreatePcOverlayRun === false),
                skipBegin: options && options.skipPcOverlayBegin === true
            });
            const spotlight = rt.getYuiGuideChatSpotlightElement(false);
            if (spotlight) {
                spotlight.hidden = true;
                spotlight.classList.remove('is-visible', 'is-window', 'is-input');
            }
            return;
        }

        updateYuiGuideChatSpotlight(rt.yuiGuideChatSpotlightKind, pcOverlayRunId);
        ensureYuiGuideChatSpotlightTracking(pcOverlayRunId);
    }

    function applyYuiGuideChatCursorRelay(message: Record<string, any> | null | undefined): boolean {
        if (!message || typeof message !== 'object' || !rt.isStandaloneChatPage() || !document.body) return false;
        if (rt.yuiGuidePcOverlayLifecycleClosed) {
            return false;
        }
        if (rt.isYuiGuidePcOverlayRunEnded(message.tutorialRunId)) {
            return false;
        }
        const action = message.action;
        // Resolving a cursor run writes shared storage. A lifecycle end must
        // never replace the next run's ID before its own handler checks it.
        if (action !== 'yui_guide_drag_chat_cursor' && action !== 'yui_guide_set_chat_cursor') {
            return false;
        }
        if (!rt.isYuiGuideMessageForCurrentLifecycle(message)) {
            return false;
        }
        const cursorOptions = Object.assign({}, message, {
            pcOverlayRunId: message.pcOverlayRunId || rt.getYuiGuidePcOverlayRunIdFromMessage(message)
        });
        if (action === 'yui_guide_drag_chat_cursor') {
            return applyYuiGuideChatCursorDrag(message.kind || '', cursorOptions);
        }
        return applyYuiGuideChatCursor(message.kind || '', cursorOptions);
    }

    rt.yuiGuideInterpageResources.addEventListener(window, 'neko:tutorial-overlay-relay', function (event: any) {
        applyYuiGuideChatCursorRelay(event && event.detail);
    });

    rt.yuiGuideInterpageResources.addEventListener(window, 'message', function (event: any) {
        if (event.origin !== window.location.origin) return;
        const data = event.data || {};
        if (!data || data.action !== '__nekoTutorialOverlayRelay') return;
        applyYuiGuideChatCursorRelay(Object.assign({}, data.detail || {}, {
            freezePoint: event.data.freezePoint === true || (data.detail && data.detail.freezePoint === true)
        }));
    });

    function clearYuiGuidePcOverlayBridgeState(reason?: string, tutorialRunId?: string): void {
        const rawReason = typeof reason === 'string' && reason ? reason : 'lifecycle-ended';
        // Shared storage may already name the next window's run.
        const endedRunId = typeof tutorialRunId === 'string' && tutorialRunId
            ? tutorialRunId
            : rt.yuiGuidePcOverlayRunIdOverride;
        if (endedRunId) {
            rt.yuiGuidePcOverlayEndedRunId = endedRunId;
        }
        rt.closeYuiGuidePcOverlayLifecycle();
        rt.yuiGuidePcOverlayActive = false;
        rt.yuiGuidePcOverlayReady = false;
        rt.yuiGuidePcOverlayRunIdOverride = '';
        rt.yuiGuidePcOverlaySpotlights = [];
        rt.yuiGuidePcOverlayCursor = null;
        rt.yuiGuidePcOverlaySkipControl = null;
        clearYuiGuideChatPcSpotlightRects();
        try {
            if (endedRunId && window.localStorage.getItem('yuiGuidePcOverlayRunId') === endedRunId) {
                window.localStorage.removeItem('yuiGuidePcOverlayRunId');
            }
        } catch (_) {}
        rt.yuiGuideChatCursorRequestToken += 1;
        applyYuiGuideChatSpotlight('', {
            pcOverlayRunId: endedRunId,
            allowCreatePcOverlayRun: false,
            skipPcOverlayBegin: true
        });
        applyYuiGuideChatCursor('', {
            pcOverlayRunId: endedRunId,
            allowCreatePcOverlayRun: false,
            skipPcOverlayBegin: true
        });
        rt.applyYuiGuideChatLockState(false);
        rt.applyYuiGuideChatInputLocked(false, rawReason);
        rt.applyYuiGuideCompactChatFixedLayout(false);
        rt.applyYuiGuideAvatarToolMenuOpen(false, rawReason);
        rt.applyYuiGuideCompactHistoryOpen(false, rawReason);
        rt.applyYuiGuideCompactToolDrawerOpen(false, rawReason);
        rt.clearYuiGuideChatMessages();
        if (
            window.nekoTutorialOverlay
            && typeof window.nekoTutorialOverlay.clear === 'function'
        ) {
            try {
                const clear = () => window.nekoTutorialOverlay?.clear?.({
                    reason: rawReason,
                    tutorialRunId: endedRunId
                });
                const retry = () => endedRunId ? clear() : undefined;
                Promise.resolve(clear()).then((result: any) => {
                    if (result?.ok === false && !result.stale) return retry();
                }, retry).catch(() => {});
            } catch (_) {}
        }
    }

    rt.getYuiGuideChatTargetShape = getYuiGuideChatTargetShape;
    rt.clickYuiGuideAvatarToolButton = clickYuiGuideAvatarToolButton;
    rt.applyYuiGuideChatCursor = applyYuiGuideChatCursor;
    rt.applyYuiGuideChatCursorDrag = applyYuiGuideChatCursorDrag;
    rt.clearYuiGuideChatSpotlightTracking = clearYuiGuideChatSpotlightTracking;
    rt.scheduleYuiGuideChatInputSpotlightRetry = scheduleYuiGuideChatInputSpotlightRetry;
    rt.applyYuiGuideChatSpotlight = applyYuiGuideChatSpotlight;
    rt.clearYuiGuidePcOverlayBridgeState = clearYuiGuidePcOverlayBridgeState;
}
