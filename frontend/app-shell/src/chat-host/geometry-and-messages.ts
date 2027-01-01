/**
 * frontend/app-shell/src/chat-host/geometry-and-messages.ts
 * Host-side controller for the exported React chat window.
 *
 * Contract copied from the original entrypoint:
 * - Dynamically loads the React bundle if needed
 * - Owns window open/close/minimize/drag state
 * - Owns chat view props + messages state
 * - Exposes a stable bridge for host code / IPC adapters
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { HostMessage, IncomingMessage } from './host-contracts';
import { getChatHostContext, requireBinding, requireHostFields } from './context';

function getDefaultWindow(): any {
    if (typeof window !== 'undefined') return window;
    return globalThis as any;
}

function getDefaultDocument(targetWindow: any): any {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
}

export function initGeometryAndMessages(targetWindow?: any, targetDocument?: any): void {
    const window: any = targetWindow || getDefaultWindow();
    const document: any = targetDocument || getDefaultDocument(window);
    window.reactChatWindowHost = window.reactChatWindowHost || {};
    const I = getChatHostContext(window);
    function getCompactSurfaceDesktopWindowY() {
        var windowBounds = requireBinding(I, 'getCompactSurfaceDesktopWindowBounds')();
        var y = Number(windowBounds && windowBounds.y);
        return Number.isFinite(y) ? y : 0;
    }

    function getCompactSurfaceDesktopScreenRect() {
        var layoutOverride = requireBinding(I, 'getElectronCompactLayoutOverride')();
        return layoutOverride && layoutOverride.surfaceScreenRect
            ? layoutOverride.surfaceScreenRect
            : null;
    }

    function getCompactDesktopWorkAreaEdge(workArea: any, edge: any) {
        if (!workArea) return NaN;
        var explicit = Number(workArea[edge]);
        if (Number.isFinite(explicit)) return explicit;
        var x = Number(workArea.x);
        var y = Number(workArea.y);
        var width = Number(workArea.width);
        var height = Number(workArea.height);
        if (edge === 'left' && Number.isFinite(x)) return x;
        if (edge === 'top' && Number.isFinite(y)) return y;
        if (edge === 'right' && Number.isFinite(x) && Number.isFinite(width)) return x + width;
        if (edge === 'bottom' && Number.isFinite(y) && Number.isFinite(height)) return y + height;
        return NaN;
    }

    function clampCompactSurfaceResizeWidthForSide(side: any, desiredWidth: any, currentRect: any) {
        requireHostFields(I, 'COMPACT_SURFACE_VIEWPORT_PAD_X');
        var width = Number(desiredWidth);
        if (!Number.isFinite(width) || width <= 0) {
            width = currentRect && currentRect.width ? currentRect.width : I.COMPACT_SURFACE_MAX_WIDTH;
        }
        var layoutOverride = requireBinding(I, 'getElectronCompactLayoutOverride')();
        var sideMax;
        if (layoutOverride && layoutOverride.windowBounds && layoutOverride.workArea) {
            var windowBounds = layoutOverride.windowBounds;
            var workArea = layoutOverride.workArea;
            var anchorLeftScreen = I.compactSurfaceResizeSession
                ? I.compactSurfaceResizeSession.anchorLeftScreen
                : currentRect.left + windowBounds.x;
            var anchorRightScreen = I.compactSurfaceResizeSession
                ? I.compactSurfaceResizeSession.anchorRightScreen
                : currentRect.left + currentRect.width + windowBounds.x;
            var workAreaLeft = getCompactDesktopWorkAreaEdge(workArea, 'left');
            var workAreaRight = getCompactDesktopWorkAreaEdge(workArea, 'right');
            sideMax = side === 'left'
                ? anchorRightScreen - (workAreaLeft + I.COMPACT_SURFACE_VIEWPORT_PAD_X)
                : (workAreaRight - I.COMPACT_SURFACE_VIEWPORT_PAD_X) - anchorLeftScreen;
            if (!Number.isFinite(sideMax) || sideMax <= 0) {
                sideMax = currentRect && currentRect.width ? currentRect.width : I.COMPACT_SURFACE_MAX_WIDTH;
            }
        } else {
            var minLeft = requireBinding(I, 'isMobileWidth')() ? 8 : I.COMPACT_SURFACE_VIEWPORT_PAD_X;
            var maxRight = window.innerWidth - minLeft;
            sideMax = side === 'left'
                ? (currentRect.left + currentRect.width) - minLeft
                : maxRight - currentRect.left;
        }
        var minWidth = requireBinding(I, 'isMobileWidth')()
            ? requireBinding(I, 'getCompactSurfaceMobileWidthBounds')().minWidth
            : requireBinding(I, 'COMPACT_SURFACE_DESKTOP_MIN_WIDTH');
        var maxWidth = Math.max(
            minWidth,
            Math.min(requireBinding(I, 'getCompactSurfaceResizeMaxWidth')(), sideMax)
        );
        return Math.round(Math.max(minWidth, Math.min(width, maxWidth)));
    }

    I.applyCompactSurfaceResizeRequest = function applyCompactSurfaceResizeRequest(detail: any) {
        if (!requireBinding(I, 'isHomeCompactSurfaceRoute')() && !requireBinding(I, 'isDesktopHomeCompactSurfaceRoute')()) return;
        const side = detail && detail.side === 'left' ? 'left' : 'right';
        var phase = detail && detail.phase;
        if (requireBinding(I, 'isElectronChatWindow')() && detail && detail.screenRect) {
            I.compactSurfaceDesktopResizeActive = phase !== 'end';
            if (phase === 'end') {
                I.compactSurfaceResizeSession = null;
            }
            window.dispatchEvent(new CustomEvent('neko:compact-surface-layout-change', {
                detail: {
                    screenRect: detail.screenRect,
                    resizeActive: phase !== 'end',
                    dragging: false,
                    reason: phase === 'end' ? 'resize-end' : 'resize'
                }
            }));
            return;
        }
        var currentRect = requireBinding(I, 'getCurrentCompactSurfaceRect')();
        if (!currentRect) return;
        var windowX = requireBinding(I, 'getCompactSurfaceDesktopWindowX')();
        var desktopSurfaceRect = getCompactSurfaceDesktopScreenRect();
        if (phase === 'start' || !I.compactSurfaceResizeSession || I.compactSurfaceResizeSession.side !== side) {
            I.compactSurfaceResizeSession = {
                side: side,
                anchorLeftScreen: desktopSurfaceRect
                    ? desktopSurfaceRect.left
                    : currentRect.left + windowX,
                anchorRightScreen: desktopSurfaceRect
                    ? desktopSurfaceRect.right
                    : currentRect.left + currentRect.width + windowX,
                anchorTopScreen: desktopSurfaceRect
                    ? desktopSurfaceRect.top
                    : currentRect.top + getCompactSurfaceDesktopWindowY()
            };
        }
        var width = clampCompactSurfaceResizeWidthForSide(side, detail && detail.width, currentRect);
        var left = side === 'left'
            ? I.compactSurfaceResizeSession.anchorRightScreen - windowX - width
            : I.compactSurfaceResizeSession.anchorLeftScreen - windowX;
        var appliedRect = requireBinding(I, 'applyCompactSurfaceRect')(left, currentRect.top, width, currentRect.height, {
            persist: phase === 'end',
            preserveBottom: I.compactSurfaceAnchorLocked
        });
        if (appliedRect && detail && typeof detail === 'object') {
            try {
                detail.screenRect = requireBinding(I, 'getCompactSurfaceResizeScreenRect')(appliedRect);
            } catch (_) {}
        }
        if (phase === 'end' && requireBinding(I, 'isElectronChatWindow')()) {
            requireBinding(I, 'saveCompactSurfaceWidth')(width);
        }
        if (phase === 'end') {
            I.compactSurfaceResizeSession = null;
        }
    }

    I.getCompactSurfaceTarget = function getCompactSurfaceTarget(layoutOverride) {
        requireHostFields(I, 'COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM', 'COMPACT_SURFACE_VIEWPORT_PAD_TOP', 'COMPACT_SURFACE_VIEWPORT_PAD_X', 'COMPACT_SURFACE_AVATAR_VERTICAL_RATIO', 'COMPACT_SURFACE_SINGLE_LINE_HEIGHT');
        layoutOverride = layoutOverride || requireBinding(I, 'getElectronCompactLayoutOverride')();
        if (layoutOverride && layoutOverride.surface) {
            var surface = layoutOverride.surface;
            var overrideMetrics = requireBinding(I, 'getCompactSurfaceMetrics')();
            return {
                width: surface.width,
                height: overrideMetrics.height,
                left: surface.left,
                top: surface.top + surface.height - overrideMetrics.height
            };
        }

        var metrics = requireBinding(I, 'getCompactSurfaceMetrics')();
        var viewportWidth = window.innerWidth;
        var viewportHeight = window.innerHeight;
        requireHostFields(I, 'COMPACT_SURFACE_ELECTRON_DEFAULT_BOTTOM_GAP');
        var fallbackBottomGap = requireBinding(I, 'isCompactOnlyElectronRuntimeChatHost')()
            ? Math.max(I.COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM, I.COMPACT_SURFACE_ELECTRON_DEFAULT_BOTTOM_GAP)
            : I.COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM;
        var fallbackTop = Math.max(
            I.COMPACT_SURFACE_VIEWPORT_PAD_TOP,
            viewportHeight - metrics.height - fallbackBottomGap
        );

        if (requireBinding(I, 'isElectronChatWindow')()) {
            return {
                width: metrics.width,
                height: metrics.height,
                left: Math.max(
                    I.COMPACT_SURFACE_VIEWPORT_PAD_X,
                    Math.min(
                        Math.round((viewportWidth - metrics.width) / 2),
                        viewportWidth - metrics.width - I.COMPACT_SURFACE_VIEWPORT_PAD_X
                    )
                ),
                top: fallbackTop
            };
        }

        var storedPosition = requireBinding(I, 'loadCompactSurfacePosition')(metrics);
        if (storedPosition) {
            return {
                width: metrics.width,
                height: metrics.height,
                left: storedPosition.left,
                top: storedPosition.top
            };
        }

        var avatarBounds = requireBinding(I, 'getCompactMinimizeBallAvatarBounds')();
        if (!requireBinding(I, 'isMobileWidth')() && avatarBounds) {
            var avatarLeft = avatarBounds.left + avatarBounds.width / 2 - metrics.width / 2;
            var avatarBottom = avatarBounds.top + avatarBounds.height * I.COMPACT_SURFACE_AVATAR_VERTICAL_RATIO
                + I.COMPACT_SURFACE_SINGLE_LINE_HEIGHT / 2;
            var avatarClamped = requireBinding(I, 'clampCompactSurfacePosition')(
                Math.round(avatarLeft),
                Math.round(avatarBottom - metrics.height),
                metrics
            );
            return {
                width: metrics.width,
                height: metrics.height,
                left: avatarClamped.left,
                top: avatarClamped.top
            };
        }

        if (requireBinding(I, 'isMobileWidth')()) {
            return {
                width: metrics.width,
                height: metrics.height,
                left: 8,
                top: fallbackTop
            };
        }

        return {
            width: metrics.width,
            height: metrics.height,
            left: Math.max(
                I.COMPACT_SURFACE_VIEWPORT_PAD_X,
                Math.min(
                    Math.round((viewportWidth - metrics.width) / 2),
                    viewportWidth - metrics.width - I.COMPACT_SURFACE_VIEWPORT_PAD_X
                )
            ),
            top: fallbackTop
        };
    }

    I.normalizeCompactDomRect = function normalizeCompactDomRect(rect: any) {
        if (!rect) return null;
        var left = Number(rect.left);
        var top = Number(rect.top);
        var width = Number(rect.width);
        var height = Number(rect.height);
        if (!Number.isFinite(left) || !Number.isFinite(top) || !Number.isFinite(width) || !Number.isFinite(height)) {
            return null;
        }
        if (width <= 0 || height <= 0) return null;
        return {
            left: left,
            top: top,
            width: width,
            height: height,
            right: Number.isFinite(Number(rect.right)) ? Number(rect.right) : left + width,
            bottom: Number.isFinite(Number(rect.bottom)) ? Number(rect.bottom) : top + height
        };
    }

    I.getCompactSurfaceBaseRect = function getCompactSurfaceBaseRect() {
        var root = requireBinding(I, 'getRoot')();
        var compactSurfaceShell = root ? root.querySelector('.compact-chat-surface-shell') : null;
        if (compactSurfaceShell && shouldIncludeCompactGeometryElement(compactSurfaceShell)) {
            var shellRect = requireBinding(I, 'normalizeCompactDomRect')(compactSurfaceShell.getBoundingClientRect());
            if (shellRect) return shellRect;
        }
        var candidates = [
            '[data-compact-geometry-owner="surface"][data-compact-geometry-item="input"]',
            '[data-compact-geometry-owner="surface"][data-compact-geometry-item="capsule"]'
        ];
        for (var i = 0; i < candidates.length; i += 1) {
            var element = document.querySelector(candidates[i]);
            if (!element || (root && !root.contains(element))) continue;
            if (!shouldIncludeCompactGeometryElement(element)) continue;
            var rect = requireBinding(I, 'normalizeCompactDomRect')(element.getBoundingClientRect());
            if (rect) return rect;
        }
        return null;
    }

    function unionCompactRects(rects: any) {
        var valid = (rects || []).filter(Boolean);
        if (!valid.length) return null;
        var left = valid.reduce(function (min: any, rect: any) { return Math.min(min, rect.left); }, valid[0].left);
        var top = valid.reduce(function (min: any, rect: any) { return Math.min(min, rect.top); }, valid[0].top);
        var right = valid.reduce(function (max: any, rect: any) { return Math.max(max, rect.right); }, valid[0].right);
        var bottom = valid.reduce(function (max: any, rect: any) { return Math.max(max, rect.bottom); }, valid[0].bottom);
        return {
            left: left,
            top: top,
            width: right - left,
            height: bottom - top,
            right: right,
            bottom: bottom
        };
    }

    function getIdleCat1CompactMirrorNativeReserveRect(mirrorRect: any, surfaceRect: any) {
        var mirror = requireBinding(I, 'normalizeCompactDomRect')(mirrorRect);
        var surface = requireBinding(I, 'normalizeCompactDomRect')(surfaceRect);
        if (!mirror) return null;
        if (!surface) return mirror;
        var horizontalPad = Math.ceil(mirror.width / 2);
        var left = Math.round(surface.left - horizontalPad);
        var right = Math.round(surface.right + horizontalPad);
        var top = Math.round(Math.min(mirror.top, surface.top));
        var bottom = Math.round(Math.max(mirror.bottom, surface.top));
        return requireBinding(I, 'normalizeCompactDomRect')({
            left: left,
            top: top,
            width: Math.max(1, right - left),
            height: Math.max(1, bottom - top)
        });
    }

    function intersectCompactRects(a: any, b: any) {
        var leftRect = requireBinding(I, 'normalizeCompactDomRect')(a);
        var rightRect = requireBinding(I, 'normalizeCompactDomRect')(b);
        if (!leftRect || !rightRect) return null;
        var left = Math.max(leftRect.left, rightRect.left);
        var top = Math.max(leftRect.top, rightRect.top);
        var right = Math.min(leftRect.right, rightRect.right);
        var bottom = Math.min(leftRect.bottom, rightRect.bottom);
        if (right <= left || bottom <= top) return null;
        return {
            left: left,
            top: top,
            width: right - left,
            height: bottom - top,
            right: right,
            bottom: bottom
        };
    }

    function shouldIncludeCompactGeometryElement(element: any) {
        if (!element || typeof element.getBoundingClientRect !== 'function') return false;
        var item = element.getAttribute('data-compact-geometry-item') || '';
        if (item === 'choice' && element.getAttribute('data-choice-layer-open') !== 'true') return false;
        if (item === 'visit' && element.getAttribute('data-visit-layer-open') !== 'true') return false;
        if (element.getAttribute('aria-hidden') === 'true' && item !== 'resizeHandle' && item !== 'cat1Mirror') return false;
        var style = window.getComputedStyle ? window.getComputedStyle(element) : null;
        if (style && (style.display === 'none' || style.visibility === 'hidden')) return false;
        return true;
    }

    function getCompactGeometryElementRect(element: any) {
        if (!element || typeof element.getBoundingClientRect !== 'function') return null;
        var item = element.getAttribute('data-compact-geometry-item') || '';
        if (item === 'choice') {
            var choiceRects = Array.prototype.slice.call(element.querySelectorAll('.composer-galgame-option'))
                .concat(Array.prototype.slice.call(element.querySelectorAll('.mini-game-invite')))
                .concat(Array.prototype.slice.call(element.querySelectorAll('.icebreaker-reply-hint')))
                .map(function (child) {
                    var style = window.getComputedStyle ? window.getComputedStyle(child) : null;
                    if (style && (style.display === 'none' || style.visibility === 'hidden')) return null;
                    return requireBinding(I, 'normalizeCompactDomRect')(child.getBoundingClientRect());
                })
                .filter(Boolean);
            return unionCompactRects(choiceRects);
        }
        var ownRect = requireBinding(I, 'normalizeCompactDomRect')(element.getBoundingClientRect());
        if (ownRect) return ownRect;

        var childRects = Array.prototype.slice.call(element.querySelectorAll('button'))
            .map(function (child) {
                var style = window.getComputedStyle ? window.getComputedStyle(child) : null;
                if (style && (style.display === 'none' || style.visibility === 'hidden')) return null;
                return requireBinding(I, 'normalizeCompactDomRect')(child.getBoundingClientRect());
            })
            .filter(Boolean);
        return unionCompactRects(childRects);
    }

    function getCompactHistoryScrollbarRect(element: any, parentRect: any) {
        if (!element || !parentRect) return null;
        var scrollNode = element.querySelector('.compact-export-history-scroll');
        if (!scrollNode || typeof scrollNode.getBoundingClientRect !== 'function') return null;
        if (scrollNode.scrollHeight <= scrollNode.clientHeight + 1) return null;
        if (scrollNode.getAttribute('data-compact-scrollbar-visible') !== 'true') return null;
        var style = window.getComputedStyle ? window.getComputedStyle(scrollNode) : null;
        if (style && (style.display === 'none' || style.visibility === 'hidden')) return null;
        var scrollbarHit = element.querySelector('.compact-export-history-scrollbar-hit');
        if (scrollbarHit && typeof scrollbarHit.getBoundingClientRect === 'function') {
            var hitStyle = window.getComputedStyle ? window.getComputedStyle(scrollbarHit) : null;
            if (hitStyle && hitStyle.pointerEvents === 'none') return null;
            if (!hitStyle || (
                hitStyle.display !== 'none'
                && hitStyle.visibility !== 'hidden'
                && hitStyle.pointerEvents !== 'none'
            )) {
                var hitRect = intersectCompactRects(scrollbarHit.getBoundingClientRect(), parentRect);
                if (hitRect) return hitRect;
            }
        }
        var scrollRect = intersectCompactRects(scrollNode.getBoundingClientRect(), parentRect);
        if (!scrollRect) return null;
        var gutterWidth = Math.min(Math.max(Number(scrollNode.offsetWidth - scrollNode.clientWidth) || 0, 8), 14);
        return {
            left: scrollRect.right - gutterWidth,
            top: scrollRect.top,
            width: gutterWidth,
            height: scrollRect.height,
            right: scrollRect.right,
            bottom: scrollRect.bottom
        };
    }

    function isCompactSurfaceBaseAnchorKind(kind: any) {
        return kind === 'surfaceShell' || kind === 'capsule' || kind === 'input';
    }

    function isCompactSurfaceBaseHitKind(kind: any) {
        return kind === 'inputControl';
    }

    function getCompactSurfaceGeometryRole(kind: any) {
        if (isCompactSurfaceBaseAnchorKind(kind)) return 'baseAnchor';
        if (isCompactSurfaceBaseHitKind(kind)) return 'baseHit';
        return 'extraIsland';
    }

    function assignCompactSurfaceGeometryRole(item: any) {
        if (!item) return item;
        item.geometryRole = getCompactSurfaceGeometryRole(item.kind);
        return item;
    }

    function getCompactGeometryItemBoundsRects(item: any) {
        if (!item) return [];
        var rects = [];
        if (item.visualRect) rects.push(item.visualRect);
        if (item.nativeRect) rects.push(item.nativeRect);
        return rects;
    }

    function collectCompactInputSurfaceGeometryItems(element: any) {
        var parentRect = getCompactGeometryElementRect(element);
        var inputSurfaceIsDragSurface = element.getAttribute('data-compact-drag-surface') === 'true';
        var items: any[] = [];
        if (parentRect) {
            items.push({
                id: element.id || 'input:surface',
                owner: 'surface',
                kind: 'input',
                visualRect: parentRect,
                hitRect: inputSurfaceIsDragSurface ? parentRect : null,
                nativeRect: inputSurfaceIsDragSurface ? parentRect : null,
                interactive: inputSurfaceIsDragSurface
            });
        }
        var hitRegionElements = [];
        if (element.getAttribute('data-compact-hit-region') === 'true') {
            hitRegionElements.push(element);
        }
        hitRegionElements = hitRegionElements.concat(
            Array.prototype.slice.call(element.querySelectorAll('[data-compact-hit-region="true"]'))
        );
        return items.concat(hitRegionElements
            .map(function (child, index) {
                var style = window.getComputedStyle ? window.getComputedStyle(child) : null;
                if (style && (style.display === 'none' || style.visibility === 'hidden')) return null;
                if (style && Number(style.opacity) <= 0.01) return null;
                if (style && style.pointerEvents === 'none') return null;
                var rect = requireBinding(I, 'normalizeCompactDomRect')(child.getBoundingClientRect());
                if (!rect) return null;
                var clippedRect = parentRect ? intersectCompactRects(rect, parentRect) : rect;
                if (!clippedRect) return null;
                return {
                    id: child.getAttribute('data-compact-hit-region-id') || ('input:hit:' + index),
                    owner: 'surface',
                    kind: 'inputControl',
                    visualRect: clippedRect,
                    hitRect: clippedRect,
                    nativeRect: clippedRect,
                    interactive: true,
                    hitRegionKind: child.getAttribute('data-compact-hit-region-kind') || null
                };
            })
            .filter(Boolean));
    }

    function collectCompactVisitGeometryItems(element: any) {
        var visualRect = requireBinding(I, 'normalizeCompactDomRect')(element.getBoundingClientRect());
        var items: any[] = [];
        if (visualRect) {
            items.push({
                id: 'visit:visual',
                owner: 'surface',
                kind: 'visit',
                visualRect: visualRect,
                hitRect: null,
                nativeRect: null,
                interactive: false
            });
        }
        return items.concat(Array.prototype.slice.call(element.querySelectorAll('.composer-visit-bar-action'))
            .map(function (child, index) {
                var style = window.getComputedStyle ? window.getComputedStyle(child) : null;
                if (style && (style.display === 'none' || style.visibility === 'hidden')) return null;
                if (style && Number(style.opacity) <= 0.01) return null;
                if (style && style.pointerEvents === 'none') return null;
                var rect = requireBinding(I, 'normalizeCompactDomRect')(child.getBoundingClientRect());
                if (!rect) return null;
                return {
                    id: child.getAttribute('data-visit-bar-action') || ('visit:action:' + index),
                    owner: 'surface',
                    kind: 'visit',
                    visualRect: rect,
                    hitRect: rect,
                    nativeRect: rect,
                    interactive: true
                };
            })
            .filter(Boolean));
    }

    function collectCompactCompositeGeometryItems(element: any, kind: any) {
        var parentRect = getCompactGeometryElementRect(element);
        var items: any[] = [];
        if (parentRect) {
            items.push({
                id: kind + ':native',
                owner: 'surface',
                kind: kind || 'unknown',
                visualRect: parentRect,
                hitRect: null,
                nativeRect: parentRect,
                interactive: false
            });
            if (kind === 'history') {
                var scrollbarRect = getCompactHistoryScrollbarRect(element, parentRect);
                if (scrollbarRect) {
                    items.push({
                        id: 'history:scrollbar',
                        owner: 'surface',
                        kind: kind || 'unknown',
                        visualRect: scrollbarRect,
                        hitRect: scrollbarRect,
                        nativeRect: scrollbarRect,
                        interactive: true,
                        hitRegionKind: 'scrollbar'
                    });
                }
            }
        }
        return items.concat(Array.prototype.slice.call(element.querySelectorAll('[data-compact-hit-region="true"]'))
            .map(function (child, index) {
                var style = window.getComputedStyle ? window.getComputedStyle(child) : null;
                if (style && (style.display === 'none' || style.visibility === 'hidden')) return null;
                if (style && Number(style.opacity) <= 0.01) return null;
                var rect = requireBinding(I, 'normalizeCompactDomRect')(child.getBoundingClientRect());
                if (!rect) return null;
                var clippedRect = kind === 'musicPlayer'
                    ? rect
                    : (parentRect ? intersectCompactRects(rect, parentRect) : rect);
                if (!clippedRect) return null;
                var interactive = style ? style.pointerEvents !== 'none' : true;
                if (!interactive) return null;
                var hitRegionKind = child.getAttribute('data-compact-hit-region-kind') || null;
                return {
                    id: child.getAttribute('data-compact-hit-region-id') || (kind + ':hit:' + index),
                    owner: 'surface',
                    kind: kind || 'unknown',
                    visualRect: clippedRect,
                    hitRect: clippedRect,
                    nativeRect: clippedRect,
                    interactive: true,
                    hitRegionKind: hitRegionKind
                };
            })
            .filter(Boolean));
    }

    function collectCompactSurfaceGeometryItems() {
        const root = requireBinding(I, 'getRoot')();
        if (!root) return [];
        var compactSurfaceShell = root.querySelector('.compact-chat-surface-shell');
        var shellRect = compactSurfaceShell
            ? requireBinding(I, 'normalizeCompactDomRect')(compactSurfaceShell.getBoundingClientRect())
            : null;
        var elements = Array.prototype.slice.call(document.querySelectorAll('[data-compact-geometry-owner="surface"]'));
        var initialItems = [];
        if (shellRect) {
            initialItems.push({
                id: 'surface:shell',
                owner: 'surface',
                kind: 'surfaceShell',
                visualRect: shellRect,
                hitRect: null,
                nativeRect: null,
                interactive: false
            });
        }
        return elements.reduce(function (items, element) {
            if (element.classList.contains('avatar-tool-manager-dialog')) {
                var dialogRect = getCompactGeometryElementRect(element);
                if (dialogRect) {
                    items.push({
                        id: 'avatarToolManagerDialog',
                        owner: 'surface',
                        kind: 'avatarToolManager',
                        visualRect: dialogRect,
                        hitRect: dialogRect,
                        nativeRect: dialogRect,
                        interactive: true
                    });
                }
                return items;
            }
            if (
                !root.contains(element)
                && !element.classList.contains('compact-chat-choice-anchor')
                && !element.classList.contains('compact-chat-visit-anchor')
                && !element.classList.contains('neko-idle-cat1-compact-mirror')
                && !element.classList.contains('modal-dialog-theater')
                && !element.classList.contains('visit-dialog')
                && !(element.open && element.getAttribute('data-compact-geometry-item') === 'browserPairing')
                && !element.classList.contains('neko-terminal-queue-card')
            ) return items;
            if (!shouldIncludeCompactGeometryElement(element)) return items;
            // 聊天条外面挂着的按钮、候选面板用 group，不用 item：桌面壳给触屏画输入区域时，会把带 item 的元素整块算进去，
            // 圆钮之间的空隙就点不穿了。这里两种一样收：整块只用来撑窗口大小，能点的是里面带 hit-region 的那些
            var compactGeometryItem = element.getAttribute('data-compact-geometry-item')
                || element.getAttribute('data-compact-geometry-group');
            if (compactGeometryItem === 'input') {
                return items.concat(collectCompactInputSurfaceGeometryItems(element));
            }
            if (compactGeometryItem === 'visit') {
                return items.concat(collectCompactVisitGeometryItems(element));
            }
            if (compactGeometryItem === 'cat1Mirror') {
                var mirrorRect = getCompactGeometryElementRect(element);
                var mirrorNativeRect = getIdleCat1CompactMirrorNativeReserveRect(mirrorRect, shellRect);
                if (mirrorRect) {
                    items.push({
                        id: 'cat1Mirror:native',
                        owner: 'surface',
                        kind: 'cat1Mirror',
                        visualRect: mirrorRect,
                        hitRect: null,
                        nativeRect: mirrorNativeRect || mirrorRect,
                        interactive: false
                    });
                }
                return items;
            }
            if (element.getAttribute('data-compact-geometry-hit-scope') === 'children') {
                return items.concat(collectCompactCompositeGeometryItems(element, compactGeometryItem));
            }
            var rect = getCompactGeometryElementRect(element);
            if (!rect) return items;
            // 展开时先给选项留出窗口空间，等 React 移除 inert 后才接收点击。
            var interactive = compactGeometryItem !== 'choice' || !element.hasAttribute('inert');
            items.push({
                id: element.id || compactGeometryItem || element.className || 'compact-item',
                owner: 'surface',
                kind: compactGeometryItem || 'unknown',
                visualRect: rect,
                hitRect: interactive ? rect : null,
                nativeRect: rect,
                interactive: interactive
            });
            return items;
        }, initialItems).map(assignCompactSurfaceGeometryRole);
    }

    function getCompactInteractionGeometrySnapshot() {
        if (!requireBinding(I, 'isHomeCompactMinimizeBallRoute')()) return null;
        var layoutOverride = requireBinding(I, 'getElectronCompactLayoutOverride')();
        var surfaceItems = requireBinding(I, 'isCompactHomeMinimizeBallEnabled')() ? collectCompactSurfaceGeometryItems() : [];
        var baseSurfaceItems = surfaceItems.filter(function (item: any) {
            return item && item.geometryRole === 'baseAnchor';
        });
        var extraIslandItems = surfaceItems.filter(function (item: any) {
            return item && item.geometryRole === 'extraIsland';
        });
        var baseSurfaceNativeItems = surfaceItems.filter(function (item: any) {
            return item && (item.geometryRole === 'baseAnchor' || item.geometryRole === 'baseHit');
        });
        var surfaceRects = surfaceItems.reduce(function (rects: any, item: any) {
            return rects.concat(getCompactGeometryItemBoundsRects(item));
        }, []);
        var baseSurfaceRects = baseSurfaceItems.reduce(function (rects: any, item: any) {
            return rects.concat(getCompactGeometryItemBoundsRects(item));
        }, []);
        // compact 态不再渲染模型旁的悬浮最小化球，故不再上报其 hit/native 区域，
        // 避免 Electron 桌面壳为一个不可见的球保留点击区域（externalBall 仍走桌面外部球）。
        var ballRect = null;
        return {
            mode: requireBinding(I, 'getCurrentChatSurfaceMode')(),
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')(),
            viewport: {
                width: window.innerWidth,
                height: window.innerHeight
            },
            surfaceItems: surfaceItems,
            surfaceUnion: unionCompactRects(surfaceRects),
            baseSurfaceItems: baseSurfaceItems,
            baseSurfaceRect: unionCompactRects(baseSurfaceRects),
            baseSurfaceNativeRects: baseSurfaceNativeItems.map(function (item: any) { return item.nativeRect; }).filter(Boolean),
            baseSurfaceHitRects: baseSurfaceNativeItems
                .map(function (item: any) { return item.hitRect; })
                .filter(Boolean),
            extraIslandItems: extraIslandItems,
            extraIslandNativeRects: extraIslandItems.map(function (item: any) { return item.nativeRect; }).filter(Boolean),
            extraIslandHitRects: extraIslandItems.map(function (item: any) { return item.hitRect; }).filter(Boolean),
            surfaceHitRects: surfaceItems.map(function (item: any) { return item.hitRect; }).filter(Boolean),
            surfaceNativeRects: surfaceItems.map(function (item: any) { return item.nativeRect; }).filter(Boolean),
            compactChoicePlacement: layoutOverride ? layoutOverride.compactChoicePlacement : null,
            ballRect: ballRect,
            externalBall: requireBinding(I, 'isElectronCompactExternalBallEnabled')()
                ? (layoutOverride && layoutOverride.ball) || requireBinding(I, 'normalizeCompactDomRect')(window.__nekoDesktopCompactBallScreenRect)
                : null
        };
    }

    I.syncCompactInteractionGeometry = function syncCompactInteractionGeometry() {
        var activeFoldShell = document.querySelector(
            '.compact-chat-surface-shell[data-compact-yarn-phase], '
            + '.compact-chat-surface-shell[data-compact-yarn-handoff]'
        );
        if (activeFoldShell) return;
        var snapshot = getCompactInteractionGeometrySnapshot();
        var serialized = snapshot ? JSON.stringify(snapshot) : '';
        if (serialized === I.compactInteractionGeometrySnapshot) return;
        I.compactInteractionGeometrySnapshot = serialized;
        window.__nekoCompactInteractionGeometry = snapshot;
        window.__nekoGetCompactInteractionGeometry = getCompactInteractionGeometrySnapshot;
        window.dispatchEvent(new CustomEvent('neko:compact-interaction-geometry-change', {
            detail: snapshot
        }));
    }

    function clearCompactSurfaceAnchor() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;
        shell.style.removeProperty('--compact-surface-left');
        shell.style.removeProperty('--compact-surface-top');
        shell.style.removeProperty('--compact-surface-width');
        shell.style.removeProperty('--compact-surface-height');
        shell.style.removeProperty('--desktop-compact-surface-left');
        shell.style.removeProperty('--desktop-compact-surface-top');
        shell.style.removeProperty('--desktop-compact-surface-width');
        shell.style.removeProperty('--desktop-compact-surface-height');
        shell.removeAttribute('data-compact-surface-anchor-ready');
        document.documentElement.style.removeProperty('--compact-surface-left');
        document.documentElement.style.removeProperty('--compact-surface-top');
        document.documentElement.style.removeProperty('--compact-surface-width');
        document.documentElement.style.removeProperty('--compact-surface-height');
        document.documentElement.style.removeProperty('--desktop-compact-surface-left');
        document.documentElement.style.removeProperty('--desktop-compact-surface-top');
        document.documentElement.style.removeProperty('--desktop-compact-surface-width');
        document.documentElement.style.removeProperty('--desktop-compact-surface-height');
        document.documentElement.style.removeProperty('--compact-desktop-workarea-width');
        document.documentElement.style.removeProperty('--compact-desktop-workarea-height');
        I.compactSurfaceAnchorSnapshot = '';
        I.compactSurfaceAnchorLocked = false;
        I.compactSurfaceBottom = null;
        I.compactSurfaceLegacyBottom = null;
        requireBinding(I, 'dispatchCompactSurfaceLayoutChange')(null);
        requireBinding(I, 'syncCompactInteractionGeometry')();
    }

    I.syncCompactSurfaceAnchor = function syncCompactSurfaceAnchor() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;
        if (!requireBinding(I, 'isCompactHomeMinimizeBallEnabled')()) {
            clearCompactSurfaceAnchor();
            return;
        }
        if (I.compactSurfaceAnchorLocked) {
            return;
        }
        if (I.compactSurfaceDesktopResizeActive && requireBinding(I, 'isElectronChatWindow')()) {
            return;
        }
        if (I.compactSurfaceResizeSession && !requireBinding(I, 'isElectronChatWindow')()) {
            return;
        }

        var layoutOverride = requireBinding(I, 'getElectronCompactLayoutOverride')();
        var target = requireBinding(I, 'getCompactSurfaceTarget')(layoutOverride);
        if (!target) {
            clearCompactSurfaceAnchor();
            return;
        }
        var snapshot = [
            Math.round(target.left),
            Math.round(target.top),
            Math.round(target.width),
            Math.round(target.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT')),
            (!!(I.dragState && I.dragState.compactSurface) || I.compactSurfaceDesktopDragActive) ? 'dragging' : 'idle'
        ].join(':');
        if (snapshot === I.compactSurfaceAnchorSnapshot) {
            return;
        }

        I.compactSurfaceAnchorSnapshot = snapshot;
        shell.style.setProperty('--compact-surface-left', Math.round(target.left) + 'px');
        shell.style.setProperty('--compact-surface-top', Math.round(target.top) + 'px');
        shell.style.setProperty('--compact-surface-width', Math.round(target.width) + 'px');
        shell.style.setProperty('--compact-surface-height', Math.round(target.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT')) + 'px');
        document.documentElement.style.setProperty('--compact-surface-left', Math.round(target.left) + 'px');
        document.documentElement.style.setProperty('--compact-surface-top', Math.round(target.top) + 'px');
        document.documentElement.style.setProperty('--compact-surface-width', Math.round(target.width) + 'px');
        document.documentElement.style.setProperty('--compact-surface-height', Math.round(target.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT')) + 'px');
        // 桌面聊天窗里 --desktop-compact-surface-* 这一组也跟着更新，条件和 seedCompactSurfaceAnchorForRender 一样。
        // 那边在没有壳给的布局时也会写这一组（开头那一次）；这里要是只在有壳的布局时才写，聊天条之后长高、
        // 变矮，这一组就停在开头的值上，样式里它又排在 --compact-surface-* 前面，按它摆的东西（历史把手等）就留在原处
        if (requireBinding(I, 'isElectronChatWindow')() || (layoutOverride && layoutOverride.surface)) {
            shell.style.setProperty('--desktop-compact-surface-left', Math.round(target.left) + 'px');
            shell.style.setProperty('--desktop-compact-surface-top', Math.round(target.top) + 'px');
            shell.style.setProperty('--desktop-compact-surface-width', Math.round(target.width) + 'px');
            shell.style.setProperty('--desktop-compact-surface-height', Math.round(target.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT')) + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-left', Math.round(target.left) + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-top', Math.round(target.top) + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-width', Math.round(target.width) + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-height', Math.round(target.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT')) + 'px');
        }
        if (layoutOverride && layoutOverride.workArea) {
            document.documentElement.style.setProperty('--compact-desktop-workarea-width', Math.round(layoutOverride.workArea.width) + 'px');
            document.documentElement.style.setProperty('--compact-desktop-workarea-height', Math.round(layoutOverride.workArea.height) + 'px');
        } else {
            document.documentElement.style.removeProperty('--compact-desktop-workarea-width');
            document.documentElement.style.removeProperty('--compact-desktop-workarea-height');
        }
        shell.setAttribute('data-compact-surface-anchor-ready', 'true');
        requireBinding(I, 'dispatchCompactSurfaceLayoutChange')({
            left: Math.round(target.left),
            top: Math.round(target.top),
            width: Math.round(target.width),
            height: Math.round(target.height || requireBinding(I, 'COMPACT_SURFACE_DEFAULT_HEIGHT'))
        });
        requireBinding(I, 'syncCompactInteractionGeometry')();
    }

    I.republishCompactSurfaceLayoutChange = function republishCompactSurfaceLayoutChange(reason: any) {
        if (!requireBinding(I, 'isCompactHomeMinimizeBallEnabled')()) return false;
        var currentRect = requireBinding(I, 'getCurrentCompactSurfaceRect')();
        if (!currentRect) return false;
        requireBinding(I, 'dispatchCompactSurfaceLayoutChange')(Object.assign({}, currentRect, {
            reason: reason || 'lifecycle-visible'
        }));
        return true;
    }

    I.stopCompactMinimizeBallTracking = function stopCompactMinimizeBallTracking() {
        if (I.compactMinimizeBallFrame) {
            window.cancelAnimationFrame(I.compactMinimizeBallFrame);
            I.compactMinimizeBallFrame = 0;
        }
        I.compactSurfaceTrackingSettleFramesRemaining = 0;
        I.compactSurfacePendingModelOpen = false;
        clearCompactSurfaceAnchor();
    }

    function isCompactSurfaceTrackingActive() {
        return !!(
            (I.dragState && I.dragState.compactSurface) ||
            I.compactSurfaceDesktopDragActive ||
            I.compactSurfaceResizeSession ||
            I.compactSurfaceDesktopResizeActive
        );
    }

    I.scheduleCompactMinimizeBallTracking = function scheduleCompactMinimizeBallTracking() {
        if (!requireBinding(I, 'isCompactHomeMinimizeBallEnabled')()) {
            requireBinding(I, 'stopCompactMinimizeBallTracking')();
            return;
        }
        I.compactSurfaceTrackingSettleFramesRemaining = I.COMPACT_SURFACE_IDLE_SETTLE_FRAME_COUNT;
        if (I.compactMinimizeBallFrame) {
            return;
        }

        var loop = function () {
            I.compactMinimizeBallFrame = 0;
            if (!requireBinding(I, 'isCompactHomeMinimizeBallEnabled')()) {
                requireBinding(I, 'stopCompactMinimizeBallTracking')();
                return;
            }
            var trackingActive = isCompactSurfaceTrackingActive();
            if (!trackingActive && requireBinding(I, 'compactSurfaceTrackingSettleFramesRemaining') <= 0) {
                return;
            }
            requireBinding(I, 'syncCompactSurfaceAnchor')();
            requireBinding(I, 'syncCompactInteractionGeometry')();
            if (trackingActive) {
                I.compactSurfaceTrackingSettleFramesRemaining = I.COMPACT_SURFACE_IDLE_SETTLE_FRAME_COUNT;
            } else {
                requireHostFields(I, 'compactSurfaceTrackingSettleFramesRemaining');
                I.compactSurfaceTrackingSettleFramesRemaining -= 1;
            }
            I.compactMinimizeBallFrame = window.requestAnimationFrame(loop);
        };

        requireBinding(I, 'syncCompactSurfaceAnchor')();
        requireBinding(I, 'syncCompactInteractionGeometry')();
        I.compactMinimizeBallFrame = window.requestAnimationFrame(loop);
    }

    I.revealPendingCompactSurfaceOpen = function revealPendingCompactSurfaceOpen() {
        requireHostFields(I, 'state');
        if (!I.compactSurfacePendingModelOpen) return false;
        if (requireBinding(I, 'shouldDelayCompactSurfaceOpenForModel')()) return false;
        var overlay = requireBinding(I, 'getOverlay')();
        if (!overlay) return false;
        I.compactSurfacePendingModelOpen = false;
        overlay.hidden = false;
        document.body.classList.add('react-chat-window-open');
        if (I.shellStateMachine && typeof I.shellStateMachine.setVisible === 'function') {
            I.shellStateMachine.setVisible(true);
        }
        if (I.launchCoordinator && typeof I.launchCoordinator.notifyDeferredModelReveal === 'function') {
            I.launchCoordinator.notifyDeferredModelReveal();
        }
        requireBinding(I, 'syncCompactSurfaceAnchor')();
        requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
        requireBinding(I, 'scheduleMobileContentLayout')();
        if (I.state.galgameModeEnabled) {
            var seqAtReveal = I.state._galgameRequestSeq;
            requireBinding(I, 'waitForAssistantBubblesFlushed')(2000).then(function (drainResult: any) {
                requireHostFields(I, 'state');
                if (drainResult && drainResult.cancelled === true) {
                    if (typeof I.handleCancelledGalgameBubbleWait === 'function') {
                        I.handleCancelledGalgameBubbleWait(seqAtReveal);
                    }
                    return;
                }
                if (!I.state.galgameModeEnabled) return;
                if (I.state._galgameRequestSeq !== seqAtReveal) return;
                var overlayNow = requireBinding(I, 'getOverlay')();
                if (!overlayNow || overlayNow.hidden) return;
                requireBinding(I, 'fetchPendingIcebreakerGalgameHandoffOrLatest')();
            });
        }
        return true;
    }

    function clearMobileExpandVisualGuard() {
        if (I.mobileExpandVisualGuardTimer) {
            window.clearTimeout(I.mobileExpandVisualGuardTimer);
            I.mobileExpandVisualGuardTimer = 0;
        }
        var shell = requireBinding(I, 'getShell')();
        if (shell) {
            shell.classList.remove('is-mobile-expand-guarding');
        }
    }

    I.armMobileExpandClickGuard = function armMobileExpandClickGuard(clientX: any, clientY: any) {
        requireHostFields(I, 'MOBILE_EXPAND_CLICK_GUARD_MS');
        if (!requireBinding(I, 'isMobileWidth')()) return;
        if (!Number.isFinite(clientX) || !Number.isFinite(clientY)) return;
        I.mobileExpandClickGuard = {
            clientX: clientX,
            clientY: clientY,
            expiresAt: Date.now() + I.MOBILE_EXPAND_CLICK_GUARD_MS
        };
        var shell = requireBinding(I, 'getShell')();
        if (shell) {
            shell.classList.add('is-mobile-expand-guarding');
        }
        if (I.mobileExpandVisualGuardTimer) {
            window.clearTimeout(I.mobileExpandVisualGuardTimer);
        }
        I.mobileExpandVisualGuardTimer = window.setTimeout(clearMobileExpandVisualGuard, I.MOBILE_EXPAND_VISUAL_GUARD_MS);
    }

    function shouldBlockMobileExpandClick(event: any) {
        requireHostFields(I, 'MOBILE_EXPAND_CLICK_GUARD_RADIUS');
        if (!I.mobileExpandClickGuard) return false;
        var guard = I.mobileExpandClickGuard;
        if (Date.now() > guard.expiresAt) {
            I.mobileExpandClickGuard = null;
            clearMobileExpandVisualGuard();
            return false;
        }
        if (!requireBinding(I, 'isMobileWidth')()) {
            I.mobileExpandClickGuard = null;
            clearMobileExpandVisualGuard();
            return false;
        }
        var dx = event.clientX - guard.clientX;
        var dy = event.clientY - guard.clientY;
        var withinGuardRadius = Math.sqrt(dx * dx + dy * dy) <= I.MOBILE_EXPAND_CLICK_GUARD_RADIUS;
        if (!withinGuardRadius) return false;

        var shell = requireBinding(I, 'getShell')();
        if (shell && !shell.contains(event.target)) return false;
        if (event.type === 'click') {
            I.mobileExpandClickGuard = null;
        }
        return true;
    }

    I.blockMobileExpandSyntheticPointerEvent = function blockMobileExpandSyntheticPointerEvent(event: any) {
        if (!shouldBlockMobileExpandClick(event)) return;
        // 手机端触摸展开后浏览器会补发同坐标鼠标事件；从 mousedown 起吞掉，避免按钮出现按压反馈。
        event.preventDefault();
        event.stopPropagation();
        if (typeof event.stopImmediatePropagation === 'function') {
            event.stopImmediatePropagation();
        }
    }

    // Web 宿主下用鼠标拖拽 surface 本体后，浏览器仍会在 mouseup 落点补发一次
    // click（mousedown 的 preventDefault 不取消 click）。落点若是胶囊按钮会被误判为
    // 点击而展开输入框。拖拽真正移动过(moved)时 arm 此守卫，吞掉紧随其后的那一次
    // click。click 与 mouseup 同任务同步派发，setTimeout(…,0) 必在其后清旗，既兜底
    // 「落点无 click」也不会误吞之后无关的点击。touch 路径已在 touchstart
    // preventDefault 阶段抑制了合成 click，不经此守卫。
    I.armDragReleaseClickGuard = function armDragReleaseClickGuard() {
        I.suppressDragReleaseClick = true;
        window.setTimeout(function () {
            I.suppressDragReleaseClick = false;
        }, 0);
    }

    I.consumeDragReleaseClickGuard = function consumeDragReleaseClickGuard(event: any) {
        if (!I.suppressDragReleaseClick) return;
        I.suppressDragReleaseClick = false;
        event.preventDefault();
        event.stopPropagation();
        if (typeof event.stopImmediatePropagation === 'function') {
            event.stopImmediatePropagation();
        }
    }

    I.getOverlay = function getOverlay() {
        return requireBinding(I, '$')('react-chat-window-overlay');
    }

    I.getShell = function getShell() {
        return requireBinding(I, '$')('react-chat-window-shell');
    }

    I.getHeader = function getHeader() {
        return requireBinding(I, '$')('react-chat-window-drag-handle');
    }

    I.isYuiGuideDragLocked = function isYuiGuideDragLocked() {
        var body = document.body;
        if (!body) return false;
        return body.classList.contains('yui-guide-home-ui-suppressed')
            || body.classList.contains('yui-taking-over')
            || body.classList.contains('yui-guide-standalone-input-shield-active')
            || body.classList.contains('yui-guide-chat-buttons-disabled');
    }

    I.getMinimizeButton = function getMinimizeButton() {
        return requireBinding(I, '$')('reactChatWindowMinimizeButton');
    }

    I.getMinimizeIcon = function getMinimizeIcon() {
        const icon = requireBinding(I, '$')('reactChatWindowMinimizeIcon');
        return icon && typeof HTMLImageElement !== 'undefined' && icon instanceof HTMLImageElement ? icon : null;
    }

    I.getRoot = function getRoot() {
        return requireBinding(I, '$')('react-chat-window-root');
    }

    I.clearMobileContentCap = function clearMobileContentCap() {
        var shell = requireBinding(I, 'getShell')();
        if (!shell) return;

        shell.classList.remove('is-mobile-content-capped');
        if (shell.dataset.mobileAutoHeight !== undefined) {
            shell.style.removeProperty('height');
            delete shell.dataset.mobileAutoHeight;
        }
    }

    function resetMobileContentLayoutState(shell: any, topbar: any, composer: any, messageList: any) {
        [topbar, composer, messageList].forEach(function (element) {
            if (!element) return;
            element.style.removeProperty('height');
            if (element.dataset && element.dataset.mobileAutoHeight) {
                delete element.dataset.mobileAutoHeight;
            }
        });

        if (!shell) return;

        shell.classList.remove('is-mobile-content-capped');
        shell.style.removeProperty('height');
        if (shell.dataset.mobileAutoHeight) {
            delete shell.dataset.mobileAutoHeight;
        }
    }

    function syncMobileContentLayout() {
        requireHostFields(I, 'MOBILE_MESSAGE_MIN_HEIGHT');
        var overlay = requireBinding(I, 'getOverlay')();
        var shell = requireBinding(I, 'getShell')();
        var root = requireBinding(I, 'getRoot')();
        if (!overlay || overlay.hidden || !shell || !root || requireBinding(I, 'getCurrentChatSurfaceMode')() === 'minimized' || !requireBinding(I, 'isMobileWidth')()) {
            requireBinding(I, 'clearMobileContentCap')();
            return;
        }

        // 正在拖拽调整高度时不覆盖，等 stopResize() 结束后再同步
        if (I.resizeState) return;

        // 如果用户手动设置了高度，使用用户高度，不自动计算
        if (I.mobileUserHeight != null && I.mobileUserHeight > 0) {
            var h = Math.min(I.mobileUserHeight, requireBinding(I, 'getMobileMaxHeight')());
            shell.style.height = h + 'px';
            shell.dataset.mobileAutoHeight = 'false';
            shell.classList.remove('is-mobile-content-capped');
            return;
        }

        var topbar = root.querySelector('.window-topbar');
        var composer = root.querySelector('.composer-panel');
        var messageList = root.querySelector('.message-list');
        var compactStage = root.querySelector('.chat-body-compact-surface');
        var contentNode = messageList;
        if (!contentNode && requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact') {
            contentNode = compactStage || root.querySelector('.compact-chat-stage') || root.querySelector('.compact-chat-surface-shell');
        }
        if (!topbar || !composer || !contentNode) {
            resetMobileContentLayoutState(shell, topbar, composer, messageList || compactStage);
            return;
        }

        var maxHeight = requireBinding(I, 'getMobileMaxHeight')();
        if (!maxHeight) return;

        var desiredMessageHeight = requireBinding(I, 'getCurrentChatSurfaceMode')() === 'compact'
            ? Math.max(0, Math.ceil(contentNode.getBoundingClientRect().height))
            : Math.max(I.MOBILE_MESSAGE_MIN_HEIGHT, contentNode.scrollHeight);
        var desiredHeight = Math.ceil(
            topbar.getBoundingClientRect().height
            + composer.getBoundingClientRect().height
            + desiredMessageHeight
        );
        var nextHeight = Math.min(maxHeight, desiredHeight);

        shell.style.height = nextHeight + 'px';
        shell.dataset.mobileAutoHeight = 'true';
        shell.classList.toggle('is-mobile-content-capped', desiredHeight > maxHeight);
    }

    I.scheduleMobileContentLayout = function scheduleMobileContentLayout() {
        if (I.mobileLayoutFrame) return;

        I.mobileLayoutFrame = window.requestAnimationFrame(function () {
            I.mobileLayoutFrame = 0;
            syncMobileContentLayout();
        });
    }

    I.getI18nText = function getI18nText(key: any, fallback: any) {
        if (typeof window.safeT === 'function') {
            return window.safeT(key, fallback);
        }

        if (typeof window.t === 'function') {
            try {
                var translated = window.t(key, fallback);
                if (translated && translated !== key) {
                    return translated;
                }
            } catch (_) {}
        }

        return fallback;
    }

    function getTextContent(node: any) {
        return node && node.textContent ? node.textContent.trim() : '';
    }

    function sanitizeDisplayName(value: any) {
        if (value == null) return '';
        return String(value).trim();
    }

    function getConfiguredAssistantName() {
        return sanitizeDisplayName(
            window.__NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__
            || window.nekoWindowRole?.pinnedName
            || (window.appState && window.appState.lanlan_name)
            || (window.lanlan_config && window.lanlan_config.lanlan_name)
            || window._currentCatgirl
            || window.currentCatgirl
        );
    }

    function getCurrentAssistantName() {
        return getConfiguredAssistantName() || 'Neko';
    }

    I.getCurrentUserName = function getCurrentUserName() {
        var candidates = [
            window.master_display_name,
            window.lanlan_config && window.lanlan_config.master_display_name,
            window.master_nickname,
            window.lanlan_config && window.lanlan_config.master_nickname,
            window.master_name,
            window.lanlan_config && window.lanlan_config.master_name,
            window.currentUser && (window.currentUser.nickname || window.currentUser.display_name || window.currentUser.displayName || window.currentUser.username || window.currentUser.name),
            window.userProfile && (window.userProfile.nickname || window.userProfile.display_name || window.userProfile.displayName || window.userProfile.username || window.userProfile.name),
            window.appUser && (window.appUser.nickname || window.appUser.display_name || window.appUser.displayName || window.appUser.username || window.appUser.name),
            window.username,
            window.userName,
            window.displayName,
            window.nickname
        ];

        for (var i = 0; i < candidates.length; i += 1) {
            var resolved = sanitizeDisplayName(candidates[i]);
            if (resolved) return resolved;
        }

        try {
            var storageKeys = ['nickname', 'displayName', 'userName', 'username'];
            for (var j = 0; j < storageKeys.length; j += 1) {
                var stored = sanitizeDisplayName(localStorage.getItem(storageKeys[j]));
                if (stored) return stored;
            }
        } catch (_) {}

        return 'You';
    }

    function getConfiguredUserName() {
        var currentUserName = requireBinding(I, 'getCurrentUserName')();
        return currentUserName && currentUserName !== 'You' ? currentUserName : '';
    }

    function getDefaultAuthorByRole(role: any) {
        return role === 'user' ? requireBinding(I, 'getCurrentUserName')() : getCurrentAssistantName();
    }

    I.createBaseViewProps = function createBaseViewProps() {
        requireHostFields(I, 'state');
        var titleNode = requireBinding(I, '$')('chat-title');
        var textSendButton = requireBinding(I, '$')('textSendButton');
        var sendButtonLabelNode = textSendButton ? textSendButton.querySelector('[data-i18n="chat.send"]') : null;
        var title = getTextContent(titleNode)
            || requireBinding(I, 'getI18nText')('chat.title', '对话')
            || '对话';
        var inputPlaceholder = requireBinding(I, 'getI18nText')('chat.textInputPlaceholderCompact', '')
            || requireBinding(I, 'getI18nText')('chat.textInputPlaceholderShort', '')
            || requireBinding(I, 'getI18nText')('chat.textInputPlaceholder', '')
            || '输入消息...';
        var sendButtonLabel = getTextContent(sendButtonLabelNode)
            || requireBinding(I, 'getI18nText')('chat.send', '发送')
            || '发送';

        return {
            title: title,
            iconSrc: '/static/icons/chat_icon.png',
            userName: getConfiguredUserName() || undefined,
            assistantName: getConfiguredAssistantName() || undefined,
            inputPlaceholder: inputPlaceholder,
            sendButtonLabel: sendButtonLabel,
            emptyText: requireBinding(I, 'getI18nText')('chat.emptyState', '聊天内容接入后会显示在这里。'),
            chatWindowAriaLabel: requireBinding(I, 'getI18nText')('chat.reactWindowAriaLabel', 'Neko chat window'),
            messageListAriaLabel: requireBinding(I, 'getI18nText')('chat.messageListAriaLabel', 'Chat messages'),
            composerToolsAriaLabel: requireBinding(I, 'getI18nText')('chat.composerToolsAriaLabel', 'Composer tools'),
            composerAttachmentsAriaLabel: requireBinding(I, 'getI18nText')('chat.pendingImagesAriaLabel', 'Pending attachments'),
            importImageButtonLabel: requireBinding(I, 'getI18nText')('chat.importImage', '导入图片'),
            screenshotButtonLabel: requireBinding(I, 'isMobileWidth')()
                ? requireBinding(I, 'getI18nText')('chat.takePhoto', '拍照')
                : requireBinding(I, 'getI18nText')('chat.screenshot', '截图'),
            importImageButtonAriaLabel: requireBinding(I, 'getI18nText')('chat.importImageAriaLabel', '导入图片'),
            screenshotButtonAriaLabel: requireBinding(I, 'isMobileWidth')()
                ? requireBinding(I, 'getI18nText')('chat.takePhotoAriaLabel', '拍照')
                : requireBinding(I, 'getI18nText')('chat.screenshotAriaLabel', '截图'),
            removeAttachmentButtonAriaLabel: requireBinding(I, 'getI18nText')('chat.removePendingImage', '移除图片'),
            failedStatusLabel: requireBinding(I, 'getI18nText')('chat.messageFailed', '发送失败'),
            inputHint: requireBinding(I, 'getI18nText')('chat.reactWindowInputHint', 'Enter 发送，Shift + Enter 换行'),
            jukeboxButtonLabel: requireBinding(I, 'getI18nText')('chat.jukeboxLabel', '点歌台'),
            jukeboxButtonAriaLabel: requireBinding(I, 'getI18nText')('chat.jukebox', '点歌台'),
            avatarGeneratorButtonLabel: requireBinding(I, 'getI18nText')('chat.avatarPreviewLabel', '头像'),
            avatarGeneratorButtonAriaLabel: requireBinding(I, 'getI18nText')('chat.avatarPreview', '生成头像'),
            exportConversationButtonLabel: requireBinding(I, 'getI18nText')('chat.exportConversation', '导出对话'),
            exportConversationButtonAriaLabel: requireBinding(I, 'getI18nText')('chat.exportConversation', '导出对话'),
            chatSurfaceMode: requireBinding(I, 'getCurrentChatSurfaceMode')(),
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')(),
            translateEnabled: (window.appState && typeof window.appState.subtitleEnabled !== 'undefined')
                ? !!window.appState.subtitleEnabled
                : localStorage.getItem('subtitleEnabled') === 'true',
            translateButtonLabel: requireBinding(I, 'getI18nText')('subtitle.enable', '字幕翻译'),
            translateButtonAriaLabel: requireBinding(I, 'getI18nText')('subtitle.enableAriaLabel', '字幕翻译开关'),
            galgameToggleButtonLabel: requireBinding(I, 'getI18nText')('chat.galgameToggle', 'GalGame 模式'),
            galgameToggleButtonAriaLabel: requireBinding(I, 'getI18nText')('chat.galgameToggleAriaLabel', '切换 GalGame 选项模式'),
            galgameLoadingLabel: requireBinding(I, 'getI18nText')('chat.galgameLoading', '生成回复选项中…'),
            composerDisabled: !!I.state.homeTutorialInteractionLocked,
            compactInputLocked: !!I.state.homeTutorialInputLocked
        };
    }

    I.ensureViewProps = function ensureViewProps() {
        requireHostFields(I, 'state');
        if (!I.state.viewProps) {
            I.state.viewProps = requireBinding(I, 'createBaseViewProps')();
        }
        return I.state.viewProps;
    }

    function createTutorialChatRequest(payload: any) {
        requireHostFields(I, 'tutorialChatRequestSeq');
        I.tutorialChatRequestSeq += 1;
        return Object.assign({
            id: 'tutorial-chat-' + Date.now() + '-' + I.tutorialChatRequestSeq
        }, payload || {});
    }

    var AVATAR_TOOL_REQUEST_PROP_NAMES = {
        avatarToolMenuOpenRequest: true,
        compactToolDrawerOpenRequest: true,
        compactHistoryOpenRequest: true
    };

    I.setTutorialChatRequest = function setTutorialChatRequest(propName: any, payload: any) {
        requireHostFields(I, 'state');
        I.state.viewProps = Object.assign({}, requireBinding(I, 'ensureViewProps')(), {
            [propName]: createTutorialChatRequest(payload)
        });
        requireBinding(I, 'renderWindow')(
            Object.prototype.hasOwnProperty.call(AVATAR_TOOL_REQUEST_PROP_NAMES, propName)
                ? { type: 'patchSlices', slices: ['extensions'] }
                : undefined
        );
        return true;
    }

    function cloneMessage(message: HostMessage): HostMessage;
    function cloneMessage(message?: IncomingMessage): IncomingMessage | null;
    function cloneMessage(message?: IncomingMessage): IncomingMessage | null {
        if (!message || typeof message !== 'object') return null;
        return {
            id: message.id,
            role: message.role,
            author: message.author,
            time: message.time,
            createdAt: message.createdAt,
            turnId: message.turnId,
            avatarLabel: message.avatarLabel,
            baseAvatarUrl: message.baseAvatarUrl || message.avatarUrl,
            avatarUrl: message.avatarUrl,
            blocks: Array.isArray(message.blocks) ? message.blocks.map(function (block: any) {
                if (!block || typeof block !== 'object') return null;
                if (block.type === 'buttons' && Array.isArray(block.buttons)) {
                    return {
                        type: 'buttons',
                        buttons: block.buttons.map(function (button: any) {
                            if (!button || typeof button !== 'object') return null;
                            return {
                                id: button.id,
                                label: button.label,
                                action: button.action,
                                variant: button.variant,
                                disabled: !!button.disabled,
                                payload: button.payload || undefined
                            };
                        }).filter(Boolean)
                    };
                }
                return Object.assign({}, block);
            }).filter(Boolean) : [],
            actions: Array.isArray(message.actions) ? message.actions.map(function (action: any) {
                if (!action || typeof action !== 'object') return null;
                return {
                    id: action.id,
                    label: action.label,
                    action: action.action,
                    variant: action.variant,
                    disabled: !!action.disabled,
                    payload: action.payload || undefined
                };
            }).filter(action => action !== null) : undefined,
            reaction: message.reaction ? Object.assign({}, message.reaction) : undefined,
            spokenStreamText: typeof message.spokenStreamText === 'string' ? message.spokenStreamText : undefined,
            status: message.status,
            sortKey: message.sortKey
        };
    }

    I.cloneMessage = cloneMessage;

    I.normalizeMessage = function normalizeMessage(rawMessage: any, fallbackSortKey: any) {
        var message = requireBinding(I, 'cloneMessage')(rawMessage);
        if (!message || !message.id) return null;

        var now = Date.now();
        var createdAt = typeof message.createdAt === 'number' ? message.createdAt : now;
        var time = message.time;
        if (!time) {
            try {
                time = new Date(createdAt).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
            } catch (_) {
                time = '';
            }
        }

        var baseAvatarUrl = message.baseAvatarUrl || message.avatarUrl;
        baseAvatarUrl = fallbackAvatarUrl(message.role || 'assistant', baseAvatarUrl);
        return {
            id: String(message.id),
            role: message.role || 'assistant',
            author: sanitizeDisplayName(message.author) || getDefaultAuthorByRole(message.role || 'assistant'),
            time: time,
            createdAt: createdAt,
            turnId: message.turnId ? String(message.turnId) : undefined,
            avatarLabel: message.avatarLabel,
            baseAvatarUrl: baseAvatarUrl,
            avatarUrl: message.role === 'user'
                ? resolveCurrentUserAvatarUrl(baseAvatarUrl)
                : resolveCurrentAssistantAvatarUrl(message.role, baseAvatarUrl),
            blocks: Array.isArray(message.blocks) ? message.blocks : [],
            actions: Array.isArray(message.actions) ? message.actions : undefined,
            reaction: message.reaction ? Object.assign({}, message.reaction) : undefined,
            spokenStreamText: typeof message.spokenStreamText === 'string' ? message.spokenStreamText : undefined,
            status: message.status,
            sortKey: typeof message.sortKey === 'number' ? message.sortKey : fallbackSortKey
        };
    }

    // A persisted custom avatar can be restored away, so it never stays behind as a message's
    // fallback; the model avatar takes its place.
    function fallbackAvatarUrl(role: any, url: any) {
        if (role !== 'assistant') return url;
        try {
            var state = window.appChatAvatarState;
            if (url && state && typeof state.isCustomDataUrl === 'function' && state.isCustomDataUrl(url)) {
                var avatar = window.appChatAvatar;
                return (avatar && typeof avatar.getModelAvatarDataUrl === 'function' && avatar.getModelAvatarDataUrl()) || '';
            }
        } catch (_) {}
        return url;
    }

    function resolveCurrentAssistantAvatarUrl(role: any, baseAvatarUrl: any) {
        if (role !== 'assistant') return baseAvatarUrl || undefined;
        try {
            if (window.appChatAvatar && typeof window.appChatAvatar.getCurrentAvatarDataUrl === 'function') {
                return window.appChatAvatar.getCurrentAvatarDataUrl() || baseAvatarUrl || undefined;
            }
        } catch (_) {}
        return baseAvatarUrl || undefined;
    }

    // Only the user's own lines carry the role "user" (a visiting household speaks as "tool"), so all of
    // them show the same picture. Until it has been read once, a message keeps the one it came with.
    function resolveCurrentUserAvatarUrl(baseAvatarUrl: any) {
        var current = window.appUserAvatar ? window.appUserAvatar.getUrl() : null;
        return (current === null ? baseAvatarUrl : current) || undefined;
    }

    I.refreshUserAvatarUrls = function refreshUserAvatarUrls(_event?: any) {
        requireHostFields(I, 'state');
        var changed = false;
        I.state.messages = I.state.messages.map(function (message: any) {
            if (!message || message.role !== 'user') return message;
            var avatarUrl = resolveCurrentUserAvatarUrl(message.baseAvatarUrl);
            if (message.avatarUrl === avatarUrl) return message;
            changed = true;
            return Object.assign({}, message, { avatarUrl: avatarUrl });
        });
        // Lines of the local cat chat live outside state.messages and are rebuilt by a render.
        if (!changed && typeof I.getCatLocalDisplayMessages === 'function') {
            changed = I.getCatLocalDisplayMessages().length > 0;
        }
        if (changed) requireBinding(I, 'renderWindow')({ type: 'replaceMessages' });
    }

    I.refreshAssistantAvatarUrls = function refreshAssistantAvatarUrls(_event?: any) {
        requireHostFields(I, 'state');
        var changed = false;
        I.state.messages = I.state.messages.map(function (message: any) {
            if (!message || message.role !== 'assistant') return message;
            var baseAvatarUrl = fallbackAvatarUrl('assistant', message.baseAvatarUrl || message.avatarUrl || '');
            var avatarUrl = resolveCurrentAssistantAvatarUrl('assistant', baseAvatarUrl);
            if (message.avatarUrl === avatarUrl && message.baseAvatarUrl === baseAvatarUrl) return message;
            changed = true;
            return Object.assign({}, message, {
                baseAvatarUrl: baseAvatarUrl,
                avatarUrl: avatarUrl
            });
        });
        if (changed) requireBinding(I, 'renderWindow')({ type: 'replaceMessages' });
    }

    I.sortMessages = function sortMessages(messages: any) {
        return messages.slice().sort(function (a: any, b: any) {
            var sortA = typeof a.sortKey === 'number' ? a.sortKey : (typeof a.createdAt === 'number' ? a.createdAt : 0);
            var sortB = typeof b.sortKey === 'number' ? b.sortKey : (typeof b.createdAt === 'number' ? b.createdAt : 0);
            if (sortA !== sortB) return sortA - sortB;
            return String(a.id).localeCompare(String(b.id));
        });
    }

    // React host callback (Zod validates void return value — never return a Window handle).
    I.handleOpenPowerDetail = function handleOpenPowerDetail(ref: any) {
        if (!ref || typeof ref !== 'object') return;
        if (typeof window.openReactPowerDetail === 'function') {
            window.openReactPowerDetail(ref);
        } else if (window.AgentHUD && typeof window.AgentHUD.openPowerWindow === 'function') {
            window.AgentHUD.openPowerWindow(ref);
        }
    };

    I.buildRenderProps = function buildRenderProps() {
        requireHostFields(I, 'state');
        if (I.state.rollbackDraft) {
            console.log('[ROLLBACK] buildRenderProps: rollbackDraftPresent=true length=' + I.state.rollbackDraft.length + ' key=' + I.state._rollbackKey);
        }
        var catLocalTextOnly = typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive();
        var catMessages = catLocalTextOnly && typeof I.getCatLocalChatDisplayMessages === 'function'
            ? I.getCatLocalChatDisplayMessages()
            : [];
        // 串门（visit-chat.js）：工具条、输入框禁用与占位文字；没在串门时为 null，不覆盖任何既有值
        var visitView = typeof I.getVisitChatView === 'function' ? I.getVisitChatView() : null;
        var visitOverrides: Record<string, any> = {};
        if (visitView && visitView.composerDisabled) visitOverrides.composerDisabled = true;
        if (visitView && visitView.inputPlaceholder) visitOverrides.inputPlaceholder = visitView.inputPlaceholder;
        // 串门接管输入框时不出 GalGame 选项：那是给普通聊天生成的，点了会被当成串门台词发给客人
        var visitOwnsComposer = typeof I.isVisitChatActive === 'function' && I.isVisitChatActive();
        return Object.assign({}, requireBinding(I, 'ensureViewProps')(), visitOverrides, {
            messages: I.state.messages.concat(catMessages),
            userName: getConfiguredUserName() || undefined,
            assistantName: getConfiguredAssistantName() || undefined,
            composerAttachments: I.state.composerAttachments,
            rollbackDraft: I.state.rollbackDraft || undefined,
            _rollbackKey: I.state._rollbackKey || undefined,
            _avatarToolDeactivationKey: I.state._avatarToolDeactivationKey || undefined,
            composerHidden: requireBinding(I, 'getEffectiveComposerHidden')(),
            goodbyeComposerHidden: I.state.goodbyeComposerHidden,
            catLocalTextOnly: catLocalTextOnly,
            chatSurfaceMode: requireBinding(I, 'getCurrentChatSurfaceMode')(),
            compactMinimizeCancelSeq: I.compactMinimizeCancelSeq,
            compactChatState: requireBinding(I, 'getCurrentCompactChatState')(),
            galgameModeEnabled: !!I.state.galgameModeEnabled,
            galgameOptions: !visitOwnsComposer && Array.isArray(I.state.galgameOptions) ? I.state.galgameOptions : [],
            galgameOptionsLoading: !visitOwnsComposer && !!I.state.galgameOptionsLoading,
            choicePrompt: requireBinding(I, 'getRevealedChoicePrompt')(),
            onMessageAction: I.handleMessageAction,
            onComposerImportImage: I.handleComposerImportImage,
            onComposerScreenshot: I.handleComposerScreenshot,
            onComposerRemoveAttachment: I.handleComposerRemoveAttachment,
            onComposerSubmit: I.handleComposerSubmit,
            // 两者都有时聊天窗才显示语音消息按钮。串门接管输入框时照常提供：宿主把转写文本
            // 当作亲人句走串门链路（visit-chat.js 的 submitVisitAudioTranscript）
            audioMessageTarget: typeof I.state.onComposerAudioMessage === 'function'
                ? (I.state.audioMessageTarget || undefined) : undefined,
            onComposerAudioMessage: typeof I.state.onComposerAudioMessage === 'function'
                ? I.handleComposerAudioMessage : undefined,
            onAudioMessageActiveChange: I.handleAudioMessageActiveChange,
            // 喵能力有没有问话在等回话：小球态据此挂角标（minimize-and-idle-dock.js）
            onNekoPowerAskWaitingChange: I.handleNekoPowerAskWaitingChange,
            onOpenPowerDetail: (I.state.viewProps && typeof I.state.viewProps.onOpenPowerDetail === 'function')
                ? I.state.viewProps.onOpenPowerDetail
                : I.handleOpenPowerDetail,
            onMinimizedChatMessageChange: I.handleMinimizedChatMessageChange,
            onTheaterSubmit: typeof I.state.onTheaterSubmit === 'function'
                ? I.handleTheaterSubmit : undefined,
            onAvatarInteraction: I.handleAvatarInteraction,
            onAvatarToolStateChange: I.handleAvatarToolStateChange,
            onJukeboxClick: I.handleJukeboxClick,
            onMiniGameLaunch: I.handleMiniGameLaunch,
            onWatchTogetherLaunch: I.handleWatchTogetherLaunch,
            onStickerOptimisticUpdate: I.handleStickerOptimisticUpdate,
            onStickerOptimisticDiscard: I.handleStickerOptimisticDiscard,
            onStickerBatchSubmit: I.handleStickerBatchSubmit,
            onAvatarGeneratorClick: I.handleAvatarGeneratorClick,
            onExportConversationClick: I.handleExportConversationClick,
            onTranslateToggle: I.handleTranslateToggle,
            onGalgameModeToggle: I.handleGalgameModeToggle,
            onGalgameOptionSelect: I.handleGalgameOptionSelect,
            onTheaterSuggestedInputSelect: typeof I.state.onTheaterSuggestedInputSelect === 'function'
                ? I.handleTheaterSuggestedInputSelect : undefined,
            onTheaterEnd: I.handleTheaterEnd,
            onChoiceSelect: I.handleChoiceSelect,
            visitBar: visitView ? visitView.bar : null,
            onVisitBarAction: I.handleVisitBarAction,
            onCompactChatStateChange: I.handleCompactChatStateChange,
            onCompactMinimizeRequest: I.handleCompactMinimizeRequest,
            compactUnfoldFrom: I.compactUnfoldFrom || null,
            onCompactUnfoldPainted: I.handleCompactUnfoldPainted,
            avatarToolMenuOpenRequest: I.state.viewProps?.avatarToolMenuOpenRequest || null,
            compactToolDrawerOpenRequest: I.state.viewProps?.compactToolDrawerOpenRequest || null,
            // A cached React IIFE may still read the former prop.
            compactToolFanOpenRequest: I.state.viewProps?.compactToolDrawerOpenRequest || null,
            compactHistoryOpenRequest: I.state.viewProps?.compactHistoryOpenRequest || null
        });
    }

    I.showToast = function showToast(message: any, duration: any) {
        if (typeof window.showStatusToast === 'function') {
            window.showStatusToast(message, duration || 3000);
        }
    }

    // Slice builders for NekoChatWindow.createStore / mountWithStore incremental path.
    // Kept separate from I.buildRenderProps (which remains the legacy mount() fallback).
    I.getConfiguredUserNameForStore = function getConfiguredUserNameForStore() {
        return getConfiguredUserName() || undefined;
    };

    I.getConfiguredAssistantNameForStore = function getConfiguredAssistantNameForStore() {
        return getConfiguredAssistantName() || undefined;
    };

    I.getCatLocalDisplayMessages = function getCatLocalDisplayMessages() {
        var catLocalTextOnly = typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive();
        if (!catLocalTextOnly || typeof I.getCatLocalChatDisplayMessages !== 'function') {
            return [];
        }
        var catMessages = I.getCatLocalChatDisplayMessages();
        return Array.isArray(catMessages) ? catMessages : [];
    };

    I.buildSurfaceSlice = function buildSurfaceSlice() {
        requireHostFields(I, 'state');
        var viewProps = requireBinding(I, 'ensureViewProps')();
        var cancelSeq = (typeof I.compactMinimizeCancelSeq === 'number'
            && Number.isFinite(I.compactMinimizeCancelSeq)
            && I.compactMinimizeCancelSeq >= 0)
            ? Math.floor(I.compactMinimizeCancelSeq)
            : 0;
        return {
            chatSurfaceMode: typeof I.getCurrentChatSurfaceMode === 'function'
                ? I.getCurrentChatSurfaceMode()
                : (I.state && I.state.chatSurfaceMode),
            compactChatState: typeof I.getCurrentCompactChatState === 'function'
                ? I.getCurrentCompactChatState()
                : (I.state && I.state.compactChatState),
            compactMinimizeCancelSeq: cancelSeq,
            compactUnfoldFrom: I.compactUnfoldFrom || null,
            compactInputLocked: viewProps.compactInputLocked,
            catLocalTextOnly: typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive()
        };
    };

    I.buildComposerSlice = function buildComposerSlice(visitViewArg: any) {
        requireHostFields(I, 'state');
        var viewProps = requireBinding(I, 'ensureViewProps')();
        var visitView = visitViewArg !== undefined
            ? visitViewArg
            : (typeof I.getVisitChatView === 'function' ? I.getVisitChatView() : null);
        return {
            composerHidden: typeof I.getEffectiveComposerHidden === 'function'
                ? I.getEffectiveComposerHidden()
                : !!(I.state && (I.state.composerHidden || I.state.goodbyeComposerHidden)),
            goodbyeComposerHidden: typeof I.state.goodbyeComposerHidden === 'boolean'
                ? I.state.goodbyeComposerHidden
                : undefined,
            composerDisabled: (visitView && visitView.composerDisabled)
                ? true
                : viewProps.composerDisabled,
            composerAttachments: Array.isArray(I.state.composerAttachments)
                ? I.state.composerAttachments
                : undefined,
            inputPlaceholder: (visitView && visitView.inputPlaceholder)
                ? visitView.inputPlaceholder
                : viewProps.inputPlaceholder,
            inputHint: viewProps.inputHint,
            audioMessageTarget: typeof I.state.onComposerAudioMessage === 'function'
                ? (I.state.audioMessageTarget || undefined)
                : undefined,
            rollbackDraft: I.state.rollbackDraft || undefined,
            _rollbackKey: I.state._rollbackKey || undefined,
            _avatarToolDeactivationKey: I.state._avatarToolDeactivationKey || undefined
        };
    };

    I.buildExtensionsSlice = function buildExtensionsSlice(visitViewArg: any) {
        requireHostFields(I, 'state');
        var viewProps = requireBinding(I, 'ensureViewProps')();
        var visitView = visitViewArg !== undefined
            ? visitViewArg
            : (typeof I.getVisitChatView === 'function' ? I.getVisitChatView() : null);
        var visitOwnsComposer = typeof I.isVisitChatActive === 'function' && I.isVisitChatActive();
        return {
            translateEnabled: viewProps.translateEnabled,
            galgameModeEnabled: !!I.state.galgameModeEnabled,
            galgameOptions: !visitOwnsComposer && Array.isArray(I.state.galgameOptions)
                ? I.state.galgameOptions
                : [],
            galgameOptionsLoading: !visitOwnsComposer && !!I.state.galgameOptionsLoading,
            choicePrompt: typeof I.getRevealedChoicePrompt === 'function'
                ? I.getRevealedChoicePrompt()
                : null,
            theaterPresentation: viewProps.theaterPresentation,
            visitBar: visitView ? visitView.bar : null,
            avatarToolRequests: {
                avatarToolMenuOpenRequest: viewProps.avatarToolMenuOpenRequest || null,
                compactToolDrawerOpenRequest: viewProps.compactToolDrawerOpenRequest || null,
                compactToolFanOpenRequest: viewProps.compactToolDrawerOpenRequest || null,
                compactHistoryOpenRequest: viewProps.compactHistoryOpenRequest || null
            }
        };
    };

    I.buildChromeSlice = function buildChromeSlice() {
        var viewProps = requireBinding(I, 'ensureViewProps')();
        return {
            title: viewProps.title,
            iconSrc: viewProps.iconSrc,
            userName: getConfiguredUserName() || undefined,
            assistantName: getConfiguredAssistantName() || undefined,
            sendButtonLabel: viewProps.sendButtonLabel,
            chatWindowAriaLabel: viewProps.chatWindowAriaLabel,
            messageListAriaLabel: viewProps.messageListAriaLabel,
            composerToolsAriaLabel: viewProps.composerToolsAriaLabel,
            composerAttachmentsAriaLabel: viewProps.composerAttachmentsAriaLabel,
            importImageButtonLabel: viewProps.importImageButtonLabel,
            screenshotButtonLabel: viewProps.screenshotButtonLabel,
            importImageButtonAriaLabel: viewProps.importImageButtonAriaLabel,
            screenshotButtonAriaLabel: viewProps.screenshotButtonAriaLabel,
            removeAttachmentButtonAriaLabel: viewProps.removeAttachmentButtonAriaLabel,
            failedStatusLabel: viewProps.failedStatusLabel,
            jukeboxButtonLabel: viewProps.jukeboxButtonLabel,
            jukeboxButtonAriaLabel: viewProps.jukeboxButtonAriaLabel,
            avatarGeneratorButtonLabel: viewProps.avatarGeneratorButtonLabel,
            avatarGeneratorButtonAriaLabel: viewProps.avatarGeneratorButtonAriaLabel,
            exportConversationButtonLabel: viewProps.exportConversationButtonLabel,
            exportConversationButtonAriaLabel: viewProps.exportConversationButtonAriaLabel,
            translateButtonLabel: viewProps.translateButtonLabel,
            translateButtonAriaLabel: viewProps.translateButtonAriaLabel,
            galgameToggleButtonLabel: viewProps.galgameToggleButtonLabel,
            galgameToggleButtonAriaLabel: viewProps.galgameToggleButtonAriaLabel,
            galgameLoadingLabel: viewProps.galgameLoadingLabel
        };
    };

    I.buildHandlersSlice = function buildHandlersSlice() {
        requireHostFields(I, 'state');
        var viewProps = requireBinding(I, 'ensureViewProps')();
        return {
            onComposerAudioMessage: typeof I.state.onComposerAudioMessage === 'function'
                ? I.handleComposerAudioMessage
                : undefined,
            onAudioMessageActiveChange: I.handleAudioMessageActiveChange,
            onNekoPowerAskWaitingChange: I.handleNekoPowerAskWaitingChange,
            onMinimizedChatMessageChange: I.handleMinimizedChatMessageChange,
            onCompactChatStateChange: I.handleCompactChatStateChange,
            onCompactMinimizeRequest: I.handleCompactMinimizeRequest,
            onCompactUnfoldPainted: I.handleCompactUnfoldPainted,
            onMessageAction: I.handleMessageAction,
            onComposerImportImage: I.handleComposerImportImage,
            onComposerScreenshot: I.handleComposerScreenshot,
            onComposerRemoveAttachment: I.handleComposerRemoveAttachment,
            onComposerSubmit: I.handleComposerSubmit,
            onAvatarInteraction: I.handleAvatarInteraction,
            onAvatarToolStateChange: I.handleAvatarToolStateChange,
            onJukeboxClick: I.handleJukeboxClick,
            onAvatarGeneratorClick: I.handleAvatarGeneratorClick,
            onExportConversationClick: I.handleExportConversationClick,
            onTranslateToggle: I.handleTranslateToggle,
            onGalgameModeToggle: I.handleGalgameModeToggle,
            onGalgameOptionSelect: I.handleGalgameOptionSelect,
            onTheaterSubmit: typeof I.state.onTheaterSubmit === 'function'
                ? I.handleTheaterSubmit
                : undefined,
            onTheaterSuggestedInputSelect: typeof I.state.onTheaterSuggestedInputSelect === 'function'
                ? I.handleTheaterSuggestedInputSelect
                : undefined,
            onTheaterEnd: I.handleTheaterEnd,
            onVisitBarAction: I.handleVisitBarAction,
            onChoiceSelect: I.handleChoiceSelect,
            onOpenPowerDetail: (viewProps && typeof viewProps.onOpenPowerDetail === 'function')
                ? viewProps.onOpenPowerDetail
                : I.handleOpenPowerDetail,
            onMiniGameLaunch: I.handleMiniGameLaunch,
            onWatchTogetherLaunch: I.handleWatchTogetherLaunch,
            onStickerOptimisticUpdate: I.handleStickerOptimisticUpdate,
            onStickerOptimisticDiscard: I.handleStickerOptimisticDiscard,
            onStickerBatchSubmit: I.handleStickerBatchSubmit
        };
    };

}
