/** Read chat surface geometry, select destinations and publish walk activity. */

import {
    _NEKO_IDLE_CAT1_ASSET_SIZE_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_FOLLOW_DISTANCE_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX,
    _NEKO_IDLE_CAT1_DESKTOP_PAIR_MOVE_SYNC_MIN_MS,
    _NEKO_IDLE_CAT1_IDLE_VISIBLE_LEFT_PX,
    _NEKO_IDLE_CAT1_IDLE_VISIBLE_RIGHT_PX,
    _NEKO_IDLE_CAT1_MINIMIZED_BACKWARD_RETREAT_TOLERANCE_PX,
    _NEKO_IDLE_CAT1_MINIMIZED_RIGHT_TO_LEFT_APPROACH_PX,
    _NEKO_IDLE_CAT1_NATIVE_YARN_ASSET_SIZE_PX,
    _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_LEFT_PX,
    _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_RIGHT_PX,
    _NEKO_IDLE_CAT1_NATIVE_YARN_LEFT_SIDE_CONTACT_CORRECTION_PX,
    _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_LEFT,
    _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_RIGHT,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE,
    _NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP,
    _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX,
    _NEKO_IDLE_DESKTOP_CHAT_RECT_STALE_MS,
    _NEKO_IDLE_DESKTOP_COMPACT_SURFACE_RECT_STALE_MS,
    _NEKO_IDLE_TIER_NONE,
} from '../floating-controls/constants';
import { avatarBaseState } from '../floating-controls/state';
import {
    _getNekoDesktopVirtualElementRect,
    _getNekoDesktopVirtualRect,
    _getNekoDesktopVirtualViewportOrigin,
    _getNekoDesktopVirtualViewportSize,
} from '../floating-controls/viewport';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _getNekoIdleNowMs,
    _getNekoIdleReturnButtonFromContainer,
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleDesktopStateNewerThan,
    _makeNekoIdleDesktopChatMinimizedState,
    _makeNekoIdleDesktopCompactSurfaceState,
} from './drag/return-controls';
import {
    _isNekoDesktopLinuxRuntime,
    _isNekoIdleCat1NativeWaylandSelfBallRuntime,
    _logNekoIdleReturnDragDebug,
    _normalizeNekoIdleReturnTier,
} from './interaction/assets-and-sound';

export function _getNekoIdleCurrentCharacterName() {
    return (window.lanlan_config && window.lanlan_config.lanlan_name) || '';
}

export function _dispatchNekoIdleReturnBallManualMove(container?: any, reason?: any, extraDetail: any = {}) {
    _logNekoIdleReturnDragDebug('dispatch', {
        reason: reason,
        containerId: container && container.id,
        dragging: container && container.getAttribute && container.getAttribute('data-dragging'),
        movedDistancePx: extraDetail.movedDistancePx
    });
    const detail: any = { reason, container, ...extraDetail };
    if (reason === 'return-ball-drag-active') {
        // Capture the owner before any listener can cancel it, regardless of script load order.
        const button = _getNekoIdleReturnButtonFromContainer(container);
        const owner = button?.__nekoIdleReturnSubactionState || button?.__nekoIdleCat1Journey;
        detail.interruptedYarn = !!(button?.__nekoIdleCat1PlayActionState?.active ||
            owner?.playgroundJourney || (owner?.walkActivity &&
                owner.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE));
    }
    window.dispatchEvent(new CustomEvent('neko:return-ball-manual-move', { detail }));
}

export function _getNekoIdleReactChatMinimizedRect() {
    // Electron 多窗口中 Pet 页里的 React Chat 只是隐藏兼容 DOM；真实毛球位于 Chat 窗口。
    if (window.__NEKO_MULTI_WINDOW__ === true) return null;
    const overlay = document.getElementById('react-chat-window-overlay');
    if (overlay && overlay.hidden) return null;
    const shell = document.getElementById('react-chat-window-shell');
    if (!shell || !shell.classList || !shell.classList.contains('is-minimized')) return null;
    if (shell.classList.contains('is-collapsing') || shell.classList.contains('is-expanding')) return null;
    if (typeof shell.querySelector !== 'function') return null;
    const icon = shell.querySelector('.react-chat-minimized-icon');
    const iconRect = _getNekoIdleVisibleElementRect(icon);
    if (iconRect) return iconRect;
    if (typeof shell.getBoundingClientRect !== 'function') return null;
    const shellRect = _normalizeNekoIdleScreenRect(shell.getBoundingClientRect());
    if (!shellRect) return null;
    const left = shellRect.left + Math.max(0, (shellRect.width - _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX) / 2);
    const top = shellRect.top + Math.max(0, (shellRect.height - _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX) / 2);
    return {
        left: left,
        top: top,
        width: _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX,
        height: _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX,
        right: left + _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX,
        bottom: top + _NEKO_IDLE_CHAT_MINIMIZED_SIZE_PX
    };
}

export function _getNekoIdleReactChatMinimizedShell() {
    if (window.__NEKO_MULTI_WINDOW__ === true) return null;
    const overlay = document.getElementById('react-chat-window-overlay');
    if (overlay && overlay.hidden) return null;
    const shell = document.getElementById('react-chat-window-shell');
    if (!shell || !shell.classList || !shell.classList.contains('is-minimized')) return null;
    if (shell.classList.contains('is-collapsing') ||
        shell.classList.contains('is-expanding') ||
        shell.classList.contains('is-dragging') ||
        shell.classList.contains('is-idle-docked')) {
        return null;
    }
    if (!_getNekoIdleReactChatMinimizedRect()) return null;
    return shell;
}

export function _getNekoIdleReactChatExpandedShell() {
    if (window.__NEKO_MULTI_WINDOW__ === true) return null;
    const overlay = document.getElementById('react-chat-window-overlay');
    if (overlay && overlay.hidden) return null;
    const shell = document.getElementById('react-chat-window-shell');
    if (!shell || !shell.classList || shell.classList.contains('is-minimized')) return null;
    if (shell.classList.contains('is-collapsing') ||
        shell.classList.contains('is-expanding') ||
        shell.classList.contains('is-dragging') ||
        shell.classList.contains('is-idle-docked')) {
        return null;
    }
    if (typeof shell.getBoundingClientRect !== 'function') return null;
    const rect = shell.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return shell;
}

export function _normalizeNekoIdleScreenRect(rect?: any) {
    if (!rect || typeof rect !== 'object') return null;
    const left = Number.isFinite(Number(rect.left)) ? Number(rect.left) : Number(rect.x);
    const top = Number.isFinite(Number(rect.top)) ? Number(rect.top) : Number(rect.y);
    const width = Number(rect.width);
    const height = Number(rect.height);
    if (!Number.isFinite(left) || !Number.isFinite(top) ||
        !Number.isFinite(width) || !Number.isFinite(height) ||
        width <= 0 || height <= 0) {
        return null;
    }
    return {
        left: left,
        top: top,
        width: width,
        height: height,
        right: left + width,
        bottom: top + height
    };
}

export function _getNekoIdleVisibleElementRect(element?: any) {
    if (!element || element.hidden || typeof element.getBoundingClientRect !== 'function') return null;
    try {
        const style = typeof window.getComputedStyle === 'function'
            ? window.getComputedStyle(element)
            : null;
        if (style && (style.display === 'none' || style.visibility === 'hidden' || Number(style.opacity) <= 0.01)) {
            return null;
        }
    } catch (_: any) {}
    return _normalizeNekoIdleScreenRect(element.getBoundingClientRect());
}

export function _getNekoIdleReactChatCompactSurfaceRect() {
    const overlay = document.getElementById('react-chat-window-overlay');
    if (overlay && overlay.hidden) return null;
    const shell = document.getElementById('react-chat-window-shell');
    if (!shell || !shell.classList) return null;
    if (shell.getAttribute('data-chat-surface-mode') !== 'compact') return null;
    if (shell.classList.contains('is-minimized') ||
        shell.classList.contains('is-collapsing') ||
        shell.classList.contains('is-expanding') ||
        shell.classList.contains('is-idle-docked')) {
        return null;
    }

    const root = document.getElementById('react-chat-window-root');
    if (!root || !shell.contains(root)) return null;
    const candidates: any = [];
    const surfaceShell = root.querySelector('.compact-chat-surface-shell');
    if (surfaceShell) candidates.push(surfaceShell);
    root.querySelectorAll(
        '[data-compact-geometry-owner="surface"][data-compact-geometry-item="input"], ' +
        '[data-compact-geometry-owner="surface"][data-compact-geometry-item="capsule"]'
    ).forEach((element?: any) => {
        candidates.push(element);
    });

    for (let i = 0; i < candidates.length; i += 1) {
        const rect = _getNekoIdleVisibleElementRect(candidates[i]);
        if (rect) return _getNekoDesktopVirtualRect(rect);
    }
    return null;
}

export function _getNekoIdleDesktopCompactSurfaceRect() {
    const state = avatarBaseState.desktopCompactSurfaceState;
    if (!state || !state.visible || !state.screenRect) return null;
    if (avatarBaseState.desktopChatMinimizedState &&
        avatarBaseState.desktopChatMinimizedState.minimized &&
        _isNekoIdleDesktopStateNewerThan(
            avatarBaseState.desktopChatMinimizedState.sourceUpdatedAt,
            avatarBaseState.desktopChatMinimizedState.lifecycleSequence,
            state
        )) {
        return null;
    }
    if (Date.now() - (state.updatedAt || 0) > _NEKO_IDLE_DESKTOP_COMPACT_SURFACE_RECT_STALE_MS) return null;
    const screenRect = _normalizeNekoIdleScreenRect(state.screenRect);
    if (!screenRect) return null;
    const virtualOrigin = _getNekoDesktopVirtualViewportOrigin();
    const screenLeft = virtualOrigin.x;
    const screenTop = virtualOrigin.y;
    return {
        left: screenRect.left - screenLeft,
        top: screenRect.top - screenTop,
        width: screenRect.width,
        height: screenRect.height,
        right: screenRect.right - screenLeft,
        bottom: screenRect.bottom - screenTop,
        screenLeft: screenRect.left,
        screenTop: screenRect.top,
        screenRight: screenRect.right,
        screenBottom: screenRect.bottom
    };
}

export function _getNekoIdleChatCompactSurfaceRect() {
    return _getNekoIdleReactChatCompactSurfaceRect()
        || _getNekoIdleDesktopCompactSurfaceRect();
}

export function _getNekoIdleDesktopChatMinimizedRect() {
    const state = avatarBaseState.desktopChatMinimizedState;
    if (!state || !state.minimized || !state.screenRect) return null;
    if (avatarBaseState.desktopCompactSurfaceState &&
        avatarBaseState.desktopCompactSurfaceState.visible &&
        _isNekoIdleDesktopStateNewerThan(
            avatarBaseState.desktopCompactSurfaceState.sourceUpdatedAt,
            avatarBaseState.desktopCompactSurfaceState.lifecycleSequence,
            state
        )) {
        return null;
    }
    if (Date.now() - (state.updatedAt || 0) > _NEKO_IDLE_DESKTOP_CHAT_RECT_STALE_MS) return null;
    const screenRect = _normalizeNekoIdleScreenRect(state.screenRect);
    if (!screenRect) return null;
    const virtualOrigin = _getNekoDesktopVirtualViewportOrigin();
    const screenLeft = virtualOrigin.x;
    const screenTop = virtualOrigin.y;
    return {
        left: screenRect.left - screenLeft,
        top: screenRect.top - screenTop,
        width: screenRect.width,
        height: screenRect.height,
        right: screenRect.right - screenLeft,
        bottom: screenRect.bottom - screenTop,
        screenLeft: screenRect.left,
        screenTop: screenRect.top,
        screenRight: screenRect.right,
        screenBottom: screenRect.bottom
    };
}

export function _isNekoIdleDesktopChatExpandedRecent() {
    const state = avatarBaseState.desktopChatMinimizedState;
    if (!state || state.minimized) return false;
    if (state.expandedRecent === false) return false;
    return Date.now() - (state.updatedAt || 0) <= _NEKO_IDLE_DESKTOP_CHAT_RECT_STALE_MS;
}

export function _canNekoIdleCat1MoveSoloWithExpandedChat() {
    return !!(
        _getNekoIdleReactChatExpandedShell() ||
        _getNekoIdleDesktopCompactSurfaceRect() ||
        _isNekoIdleDesktopChatExpandedRecent()
    );
}

export function _getNekoIdleChatMinimizedRect() {
    const reactRect = _getNekoIdleReactChatMinimizedRect();
    return (reactRect ? _getNekoDesktopVirtualRect(reactRect) : null)
        || _getNekoIdleDesktopChatMinimizedRect();
}

export function _clampNekoIdleCat1Position(left?: any, top?: any, width?: any, height?: any) {
    const virtualViewport = _getNekoDesktopVirtualViewportSize();
    return {
        left: Math.round(Math.max(0, Math.min(left, Math.max(0, virtualViewport.width - width)))),
        top: Math.round(Math.max(0, Math.min(top, Math.max(0, virtualViewport.height - height))))
    };
}

export function _getNekoIdleCat1MinimizedSideApproachOffsetPx(facingRight?: any, chatRect?: any) {
    // The yarn ball's right side has trailing string space, so right-to-left approaches need an inward visual anchor.
    if (facingRight) return 0;
    const width = Number(chatRect && chatRect.width);
    if (!Number.isFinite(width) || width <= 0) return 0;
    const configuredOffset = _usesNekoIdleCat1NativeYarnVisualAnchor(chatRect)
        ? width * (_NEKO_IDLE_CAT1_NATIVE_YARN_ASSET_SIZE_PX -
            _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_RIGHT_PX) /
            _NEKO_IDLE_CAT1_NATIVE_YARN_ASSET_SIZE_PX
        : _NEKO_IDLE_CAT1_MINIMIZED_RIGHT_TO_LEFT_APPROACH_PX;
    return Math.max(0, Math.min(width, configuredOffset));
}

export function _usesNekoIdleCat1NativeYarnVisualAnchor(chatRect?: any) {
    const width = Number(chatRect && chatRect.width);
    return _isNekoIdleCat1NativeWaylandSelfBallRuntime() &&
        Number.isFinite(width) && width > 0 && width <= 60;
}

export function _getNekoIdleCat1NativeYarnSide(container?: any, chatRect?: any) {
    if (!_usesNekoIdleCat1NativeYarnVisualAnchor(chatRect) ||
        !container || typeof container.getBoundingClientRect !== 'function') {
        return '';
    }
    const catRect = _getNekoDesktopVirtualElementRect(container);
    const catLeft = Number(catRect && catRect.left);
    const catWidth = Number(catRect && catRect.width);
    const yarnLeft = Number(chatRect.left);
    const yarnWidth = Number(chatRect.width);
    if (!Number.isFinite(catLeft) || !Number.isFinite(catWidth) || catWidth <= 0 ||
        !Number.isFinite(yarnLeft) || !Number.isFinite(yarnWidth) || yarnWidth <= 0) {
        return '';
    }
    const catCenterX = catLeft + catWidth / 2;
    const yarnCenterX = yarnLeft + yarnWidth / 2;
    return catCenterX <= yarnCenterX
        ? _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_LEFT
        : _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_RIGHT;
}

export function _getNekoIdleCat1NativeYarnVisualTargetLeft(rect?: any, chatRect?: any, facingRight?: any) {
    if (!_usesNekoIdleCat1NativeYarnVisualAnchor(chatRect)) return NaN;
    const yarnContactRatio = facingRight
        ? _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_LEFT_PX / _NEKO_IDLE_CAT1_NATIVE_YARN_ASSET_SIZE_PX
        : _NEKO_IDLE_CAT1_NATIVE_YARN_BODY_RIGHT_PX / _NEKO_IDLE_CAT1_NATIVE_YARN_ASSET_SIZE_PX;
    const catContactRatio = facingRight
        ? _NEKO_IDLE_CAT1_IDLE_VISIBLE_RIGHT_PX / _NEKO_IDLE_CAT1_ASSET_SIZE_PX
        : _NEKO_IDLE_CAT1_IDLE_VISIBLE_LEFT_PX / _NEKO_IDLE_CAT1_ASSET_SIZE_PX;
    const leftSideCorrection = facingRight
        ? _NEKO_IDLE_CAT1_NATIVE_YARN_LEFT_SIDE_CONTACT_CORRECTION_PX
        : 0;
    return chatRect.left + chatRect.width * yarnContactRatio -
        rect.width * catContactRatio + leftSideCorrection;
}

export function _getNekoIdleCat1TargetMoveDirection(rect?: any, targetLeft?: any) {
    if (!rect || !Number.isFinite(Number(targetLeft))) return null;
    const dx = Number(targetLeft) - rect.left;
    if (Math.abs(dx) <= _NEKO_IDLE_CAT1_MINIMIZED_BACKWARD_RETREAT_TOLERANCE_PX) return null;
    return dx > 0;
}

export function _getNekoIdleCat1YarnLookX(chatRect?: any) {
    const left = Number(chatRect && chatRect.left);
    const width = Number(chatRect && chatRect.width);
    if (!Number.isFinite(left) || !Number.isFinite(width) || width <= 0) return NaN;
    const trailingStringPx = _getNekoIdleCat1MinimizedSideApproachOffsetPx(false, chatRect);
    return left + Math.max(1, width - trailingStringPx) / 2;
}

export function _resolveNekoIdleCat1StretchFacing(rect?: any, chatRect?: any, fallbackFacingRight?: any) {
    const rectLeft = Number(rect && rect.left);
    const rectWidth = Number(rect && rect.width);
    const yarnLookX = _getNekoIdleCat1YarnLookX(chatRect);
    if (Number.isFinite(rectLeft) && Number.isFinite(rectWidth) && rectWidth > 0 && Number.isFinite(yarnLookX)) {
        const rectCenterX = rectLeft + rectWidth / 2;
        if (Math.abs(yarnLookX - rectCenterX) > _NEKO_IDLE_CAT1_MINIMIZED_BACKWARD_RETREAT_TOLERANCE_PX) {
            return yarnLookX > rectCenterX;
        }
    }
    return !!fallbackFacingRight;
}

export function _resolveNekoIdleCat1TargetFacing(rect?: any, target?: any) {
    if (!target) return false;
    const moveFacingRight = _getNekoIdleCat1TargetMoveDirection(rect, target.left);
    if (moveFacingRight !== null) return moveFacingRight;
    if (Object.prototype.hasOwnProperty.call(target, 'lookFacingRight')) {
        return !!target.lookFacingRight;
    }
    return !!target.facingRight;
}

export function _resolveNekoIdleCat1FinalTargetFacing(target?: any) {
    if (!target) return false;
    if (Object.prototype.hasOwnProperty.call(target, 'stretchFacingRight')) {
        return !!target.stretchFacingRight;
    }
    if (Object.prototype.hasOwnProperty.call(target, 'lookFacingRight')) {
        return !!target.lookFacingRight;
    }
    return !!target.facingRight;
}

export function _makeNekoIdleCat1SideTarget(rect?: any, chatRect?: any, options?: any) {
    const facingRight = !!(options && options.facingRight);
    const rawLeft = Number(options && options.rawLeft);
    const approachOffsetPx = Number(options && options.approachOffsetPx) || 0;
    if (!Number.isFinite(rawLeft)) return null;
    const rawTop = chatRect.top + (chatRect.height - rect.height) / 2;
    const clamped = _clampNekoIdleCat1Position(rawLeft, rawTop, rect.width, rect.height);
    const targetCenterX = clamped.left + rect.width / 2;
    const targetCenterY = clamped.top + rect.height / 2;
    const currentCenterX = rect.left + rect.width / 2;
    const currentCenterY = rect.top + rect.height / 2;
    const dx = targetCenterX - currentCenterX;
    const dy = targetCenterY - currentCenterY;
    const moveFacingRight = _getNekoIdleCat1TargetMoveDirection(rect, clamped.left);
    const stretchFacingRight = _resolveNekoIdleCat1StretchFacing({
        left: clamped.left,
        top: clamped.top,
        width: rect.width,
        height: rect.height
    }, chatRect, facingRight);
    return {
        left: clamped.left,
        top: clamped.top,
        distance: Math.hypot(dx, dy),
        facingRight: facingRight,
        lookFacingRight: facingRight,
        stretchFacingRight: stretchFacingRight,
        moveFacingRight: moveFacingRight,
        approachOffsetPx: approachOffsetPx,
        kind: _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE
    };
}

export function _computeNekoIdleCat1SideTargetForLook(rect?: any, chatRect?: any, lookFacingRight?: any) {
    const profile = _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const approachOffsetPx = _getNekoIdleCat1MinimizedSideApproachOffsetPx(lookFacingRight, chatRect);
    const nativeVisualTargetLeft = _getNekoIdleCat1NativeYarnVisualTargetLeft(
        rect,
        chatRect,
        lookFacingRight
    );
    let rawLeft: any;
    if (Number.isFinite(nativeVisualTargetLeft)) {
        rawLeft = nativeVisualTargetLeft;
    } else if (lookFacingRight) {
        rawLeft = chatRect.left - rect.width - profile.target.gapPx;
    } else {
        rawLeft = chatRect.right + profile.target.gapPx - approachOffsetPx;
    }
    return _makeNekoIdleCat1SideTarget(rect, chatRect, {
        facingRight: lookFacingRight,
        rawLeft: rawLeft,
        approachOffsetPx: approachOffsetPx
    });
}

// #1749 的本意：在毛球两侧站位点里挑“朝毛球前进即可到达”的那个，避免明显倒退。
// 仅用于本次走路“首次”决定接近侧；之后由提交侧 + 滞回保持，避免每帧重判导致横跳。
export function _pickNekoIdleCat1ForwardSideTarget(rect?: any, chatRect?: any) {
    const catCenterX = rect.left + rect.width / 2;
    const chatCenterX = chatRect.left + chatRect.width / 2;
    const lookFacingRight = chatCenterX > catCenterX;
    const sideTarget = _computeNekoIdleCat1SideTargetForLook(rect, chatRect, lookFacingRight);
    if (!sideTarget || sideTarget.moveFacingRight === null || sideTarget.moveFacingRight === lookFacingRight) {
        return sideTarget;
    }
    const alternateTarget = _computeNekoIdleCat1SideTargetForLook(rect, chatRect, !lookFacingRight);
    if (alternateTarget &&
        (alternateTarget.moveFacingRight === null || alternateTarget.moveFacingRight === lookFacingRight)) {
        return alternateTarget;
    }
    return sideTarget;
}

export function _clearNekoIdleCat1WalkApproachSide(container?: any) {
    if (container && _NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP in container) {
        delete container[_NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP];
    }
}

// #1754：判定毛球中心是否已落进猫体 rect（猫已贴上球），贴球后据此避免再朝倒退方向取侧而前后蹭动。
export function _isNekoIdleRectCenterInsideRect(innerRect?: any, outerRect?: any) {
    if (!innerRect || !outerRect) return false;
    const innerLeft = Number(innerRect.left);
    const innerTop = Number(innerRect.top);
    const innerWidth = Number(innerRect.width);
    const innerHeight = Number(innerRect.height);
    const outerLeft = Number(outerRect.left);
    const outerTop = Number(outerRect.top);
    const outerWidth = Number(outerRect.width);
    const outerHeight = Number(outerRect.height);
    if (!Number.isFinite(innerLeft) || !Number.isFinite(innerTop) ||
        !Number.isFinite(innerWidth) || !Number.isFinite(innerHeight) ||
        !Number.isFinite(outerLeft) || !Number.isFinite(outerTop) ||
        !Number.isFinite(outerWidth) || !Number.isFinite(outerHeight) ||
        innerWidth <= 0 || innerHeight <= 0 || outerWidth <= 0 || outerHeight <= 0) {
        return false;
    }
    const outerRight = Number.isFinite(Number(outerRect.right)) ? Number(outerRect.right) : outerLeft + outerWidth;
    const outerBottom = Number.isFinite(Number(outerRect.bottom)) ? Number(outerRect.bottom) : outerTop + outerHeight;
    const innerCenterX = innerLeft + innerWidth / 2;
    const innerCenterY = innerTop + innerHeight / 2;
    return innerCenterX >= outerLeft && innerCenterX <= outerRight &&
        innerCenterY >= outerTop && innerCenterY <= outerBottom;
}

export function _getNekoIdleRectCenterDistancePx(firstRect?: any, secondRect?: any) {
    if (!firstRect || !secondRect) return NaN;
    const dx = Number(secondRect.left) + Number(secondRect.width) / 2 -
        (Number(firstRect.left) + Number(firstRect.width) / 2);
    const dy = Number(secondRect.top) + Number(secondRect.height) / 2 -
        (Number(firstRect.top) + Number(firstRect.height) / 2);
    return Number.isFinite(dx) && Number.isFinite(dy) ? Math.hypot(dx, dy) : NaN;
}

// #1754：贴球后“原地以当前朝向站住”的侧目标（distance 0、moveFacingRight null，不再走动）。
export function _makeNekoIdleCat1CurrentSideTarget(rect?: any, chatRect?: any, options?: any) {
    const facingRight = !!(options && options.facingRight);
    return {
        left: rect.left,
        top: rect.top,
        distance: 0,
        facingRight: facingRight,
        lookFacingRight: facingRight,
        stretchFacingRight: _resolveNekoIdleCat1StretchFacing(rect, chatRect, facingRight),
        moveFacingRight: null,
        approachOffsetPx: _getNekoIdleCat1MinimizedSideApproachOffsetPx(facingRight, chatRect),
        kind: _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE
    };
}

export function _getNekoIdleCat1SideTarget(container?: any, chatRect?: any) {
    if (!container || !chatRect || typeof container.getBoundingClientRect !== 'function') return null;
    const rect = _getNekoDesktopVirtualElementRect(container);
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;

    // 提交本次走路的接近侧，且只在“猫已整体越到毛球另一侧”时才重选。
    // 若像旧实现那样每帧用 catCenter vs chatCenter 重判接近侧：两侧站位点都落在毛球“对侧”，
    // 猫一旦进入两站位点之间的区间，每帧目标都被指到对面 → 跨过球心就翻面、永不收敛，
    // 表现为返回猫贴着毛球一直抽搐（#1749 残留）。提交侧 + 滞回即可根除该横跳。
    const catCenterX = rect.left + rect.width / 2;
    const committed = container[_NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP];
    const hasCommitted = committed === true || committed === false;
    let lookFacingRight: any = null;
    if (hasCommitted) {
        if (catCenterX >= chatRect.left && catCenterX <= chatRect.right) {
            lookFacingRight = committed; // 仍在毛球水平跨度内：保持提交侧，不在球心附近翻面
        } else if (committed === true && catCenterX > chatRect.right) {
            lookFacingRight = false; // 已整体越到毛球右侧 → 重选接近侧
        } else if (committed === false && catCenterX < chatRect.left) {
            lookFacingRight = true; // 已整体越到毛球左侧 → 重选接近侧
        } else {
            lookFacingRight = committed; // 在毛球外、且就处于提交侧 → 保持
        }
    }

    const target = lookFacingRight === null
        ? _pickNekoIdleCat1ForwardSideTarget(rect, chatRect)
        : _computeNekoIdleCat1SideTargetForLook(rect, chatRect, lookFacingRight);

    // #1754：毛球中心已落进猫体 rect（猫已贴上球），且到该侧位点仍需倒退（moveFacingRight 与朝向
    // 相反）时就别再走过去——原地以当前朝向站住，避免贴球时反复前后蹭动抽搐。提交侧随之钉在当前朝向。
    if (target &&
        !_usesNekoIdleCat1NativeYarnVisualAnchor(chatRect) &&
        _isNekoIdleRectCenterInsideRect(chatRect, rect) &&
        target.moveFacingRight !== null &&
        target.moveFacingRight !== target.lookFacingRight) {
        const currentSideTarget = _makeNekoIdleCat1CurrentSideTarget(rect, chatRect, {
            facingRight: target.lookFacingRight
        });
        if (currentSideTarget) {
            container[_NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP] = !!currentSideTarget.lookFacingRight;
            return currentSideTarget;
        }
    }

    if (target) {
        container[_NEKO_IDLE_CAT1_WALK_SIDE_COMMIT_PROP] = !!target.lookFacingRight;
    }
    return target;
}

export function _getNekoIdleCat1CompactTopEdgeBounds(surfaceRect?: any) {
    if (!surfaceRect) return null;
    const capInset = Math.max(
        _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX,
        surfaceRect.height / 2 + _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX
    );
    const edgePadding = Math.min(capInset, Math.max(0, surfaceRect.width / 2));
    const minEdgeCenterX = surfaceRect.left + edgePadding;
    const maxEdgeCenterX = surfaceRect.right - edgePadding;
    return {
        minEdgeCenterX: minEdgeCenterX,
        maxEdgeCenterX: maxEdgeCenterX,
        fallbackCenterX: surfaceRect.left + surfaceRect.width / 2
    };
}

export function _getNekoIdleCat1CompactTopEdgeAnchorRatio(surfaceRect?: any, targetEdgeCenterX?: any) {
    const bounds = _getNekoIdleCat1CompactTopEdgeBounds(surfaceRect);
    if (!bounds) return null;
    const span = bounds.maxEdgeCenterX - bounds.minEdgeCenterX;
    if (span <= 0) return 0.5;
    const ratio = (Number(targetEdgeCenterX) - bounds.minEdgeCenterX) / span;
    if (!Number.isFinite(ratio)) return null;
    return Math.max(0, Math.min(1, ratio));
}

export function _getNekoIdleCat1CompactTopEdgeCenterFromAnchor(surfaceRect?: any, anchorRatio?: any) {
    const bounds = _getNekoIdleCat1CompactTopEdgeBounds(surfaceRect);
    if (!bounds) return null;
    if (anchorRatio === null || anchorRatio === undefined || anchorRatio === '') return null;
    const ratio = Number(anchorRatio);
    if (!Number.isFinite(ratio)) return null;
    const span = bounds.maxEdgeCenterX - bounds.minEdgeCenterX;
    if (span <= 0) return bounds.fallbackCenterX;
    return bounds.minEdgeCenterX + Math.max(0, Math.min(1, ratio)) * span;
}

export function _getNekoIdleCat1CompactTopEdgeTarget(container?: any, surfaceRect?: any, options: any = {}) {
    if (!container || !surfaceRect || typeof container.getBoundingClientRect !== 'function') return null;
    const rect = _getNekoDesktopVirtualElementRect(container);
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;

    const catCenterX = rect.left + rect.width / 2;
    const bounds = _getNekoIdleCat1CompactTopEdgeBounds(surfaceRect);
    if (!bounds) return null;
    const anchoredCenterX = _getNekoIdleCat1CompactTopEdgeCenterFromAnchor(surfaceRect, options.anchorRatio);
    const targetEdgeCenterX = Number.isFinite(anchoredCenterX)
        ? anchoredCenterX
        : (bounds.maxEdgeCenterX >= bounds.minEdgeCenterX
            ? Math.max(bounds.minEdgeCenterX, Math.min(catCenterX, bounds.maxEdgeCenterX))
            : bounds.fallbackCenterX);
    const anchorRatio = _getNekoIdleCat1CompactTopEdgeAnchorRatio(surfaceRect, targetEdgeCenterX);
    const rawLeft = targetEdgeCenterX - rect.width / 2;

    const rawTop = surfaceRect.top - rect.height + _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX;
    const clamped = _clampNekoIdleCat1Position(rawLeft, rawTop, rect.width, rect.height);
    const targetCenterX = clamped.left + rect.width / 2;
    const targetCenterY = clamped.top + rect.height / 2;
    const currentCenterX = rect.left + rect.width / 2;
    const currentCenterY = rect.top + rect.height / 2;
    const dx = targetCenterX - currentCenterX;
    const dy = targetCenterY - currentCenterY;
    return {
        left: clamped.left,
        top: clamped.top,
        distance: Math.hypot(dx, dy),
        facingRight: targetEdgeCenterX > catCenterX,
        anchorRatio: anchorRatio,
        kind: _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE
    };
}

export function _getNekoIdleCat1Target(container?: any, chatRect?: any, options: any = {}) {
    const minimizedSideTarget = _getNekoIdleCat1SideTarget(container, chatRect);
    if (minimizedSideTarget) {
        return window.NekoDesktopWindowGravity?.constrainTarget(container, minimizedSideTarget) || minimizedSideTarget;
    }

    const compactSurfaceRect = _getNekoIdleChatCompactSurfaceRect();
    const compactTarget = _getNekoIdleCat1CompactTopEdgeTarget(container, compactSurfaceRect, {
        anchorRatio: options.anchorRatio
    });
    const compactBlocked = !!(options && options.compactTopEdgeBlocked);
    if (!compactBlocked &&
        compactTarget &&
        compactTarget.distance <= _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_FOLLOW_DISTANCE_PX) {
        return window.NekoDesktopWindowGravity?.constrainTarget(container, compactTarget) || compactTarget;
    }
    return null;
}

let _nekoIdleCat1WalkActivitySequence = 0;

export function _beginNekoIdleCat1WalkActivity(state?: any, rect?: any) {
    if (!state || !rect) return;
    const left = Number(rect.left);
    const top = Number(rect.top);
    if (!Number.isFinite(left) || !Number.isFinite(top)) return;
    const startedAt = Date.now();
    _nekoIdleCat1WalkActivitySequence += 1;
    state.walkActivity = {
        activityId: `cat1-walk:${startedAt}:${_nekoIdleCat1WalkActivitySequence}`,
        startedAt: startedAt,
        startX: left,
        startY: top,
        lastX: left,
        lastY: top,
        pathDistancePx: 0
    };
}

// Desktop perches/peeks have their own position owner. Measure only committed
// walk steps, never a moving window's passive offset or the drop/leave motion.
export function _recordNekoDesktopCatWalkStep(state?: any, previous?: any) {
    const next = state.container.getBoundingClientRect();
    if (!state.walkActivity) _beginNekoIdleCat1WalkActivity(state, previous);
    else _rebaseNekoIdleCat1WalkActivity(state, previous.left, previous.top);
    _appendNekoIdleCat1WalkActivityPoint(state, next.left, next.top);
}

export function _settleNekoDesktopCatWalk(state?: any) {
    if (!state.walkActivity) return;
    const startedAt = state.walkActivity.startedAt;
    const facts = _completeNekoIdleCat1WalkActivity(state);
    window.nekoCatMind?.settleBodyActivity?.({ ...facts, kind: 'walk', startedAt });
}

export function _appendNekoIdleCat1WalkActivityPoint(state?: any, left?: any, top?: any) {
    const activity = state && state.walkActivity;
    const nextX = Number(left);
    const nextY = Number(top);
    if (!activity || !Number.isFinite(nextX) || !Number.isFinite(nextY)) return;
    activity.pathDistancePx += Math.hypot(nextX - activity.lastX, nextY - activity.lastY);
    activity.lastX = nextX;
    activity.lastY = nextY;
}

export function _rebaseNekoIdleCat1WalkActivity(state?: any, left?: any, top?: any) {
    const activity = state && state.walkActivity;
    const nextX = Number(left);
    const nextY = Number(top);
    if (!activity || !Number.isFinite(nextX) || !Number.isFinite(nextY)) return;
    activity.lastX = nextX;
    activity.lastY = nextY;
}

export function _tryStartNekoIdleCat1DoorWalk(button?: any, target?: any, continuation?: any) {
    if (!target || target.kind !== _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE) return false;
    const doorWalk = typeof window !== 'undefined' ? window.NekoDesktopWindowDoorWalk : null;
    return !!(doorWalk
        && typeof doorWalk.tryStartWalk === 'function'
        && doorWalk.tryStartWalk(button, target, continuation));
}

export function _completeNekoIdleCat1WalkActivity(state?: any) {
    const activity = state && state.walkActivity;
    if (state) state.walkActivity = null;
    if (!activity) return null;
    const heldMs = activity.pauseStartedAt == null ? 0 : Math.max(0, _getNekoIdleNowMs() - activity.pauseStartedAt);
    return {
        activityId: activity.activityId,
        pathDistancePx: Math.max(0, activity.pathDistancePx),
        displacementPx: Math.hypot(activity.lastX - activity.startX, activity.lastY - activity.startY),
        durationMs: Math.max(0, Date.now() - activity.startedAt - (activity.pausedDurationMs || 0) - heldMs)
    };
}

export function _setNekoIdleCat1PairMoveChatPosition(shell?: any, left?: any, top?: any) {
    if (!shell) return;
    shell.style.left = `${Math.round(left)}px`;
    shell.style.top = `${Math.round(top)}px`;
    shell.style.right = '';
    shell.style.bottom = '';
    shell.style.transform = 'none';
}

export function _rememberNekoIdleDesktopChatPairMoveRect(screenRect?: any) {
    const normalized = _normalizeNekoIdleScreenRect(screenRect);
    if (!normalized) return null;
    const updatedAt = Date.now();
    avatarBaseState.desktopChatMinimizedState = _makeNekoIdleDesktopChatMinimizedState(
        true,
        normalized,
        updatedAt,
        updatedAt,
        false
    );
    avatarBaseState.desktopCompactSurfaceState = _makeNekoIdleDesktopCompactSurfaceState(
        false,
        null,
        updatedAt,
        updatedAt
    );
    return normalized;
}

export function _getNekoIdleDesktopChatPairMoveSignature(screenRect?: any) {
    const normalized = _normalizeNekoIdleScreenRect(screenRect);
    if (!normalized) return '';
    return [
        normalized.left,
        normalized.top,
        normalized.width,
        normalized.height
    ].join(':');
}

export function _dispatchNekoIdleDesktopChatPairMoveBounds(screenRect?: any, options: any = {}) {
    const force = !!(options && options.force);
    if (_isNekoDesktopLinuxRuntime() && !force) return false;
    const normalized = _rememberNekoIdleDesktopChatPairMoveRect(screenRect);
    if (!normalized) return false;
    const now = Date.now();
    const signature = _getNekoIdleDesktopChatPairMoveSignature(normalized);
    if (!force) {
        if (signature && signature === avatarBaseState.desktopChatPairMoveLastDispatchSignature) return false;
        if (now - avatarBaseState.desktopChatPairMoveLastDispatchAt < _NEKO_IDLE_CAT1_DESKTOP_PAIR_MOVE_SYNC_MIN_MS) return false;
    }
    avatarBaseState.desktopChatPairMoveLastDispatchAt = now;
    avatarBaseState.desktopChatPairMoveLastDispatchSignature = signature;
    const source = typeof options.source === 'string' && options.source ? options.source : 'cat1-pair-move';
    const reason = typeof options.reason === 'string' && options.reason ? options.reason : source;
    const message: any = {
        action: 'idle_chat_pair_move_bounds',
        source: source,
        reason: reason,
        lanlan_name: _getNekoIdleCurrentCharacterName(),
        screenRect: {
            left: normalized.left,
            top: normalized.top,
            width: normalized.width,
            height: normalized.height
        },
        force: force,
        timestamp: now
    };
    let dispatched = false;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-chat-pair-move-bounds', {
            detail: message
        }));
        dispatched = true;
    } catch (_: any) {}
    const channel = window.appInterpage && window.appInterpage.nekoBroadcastChannel;
    if (channel && typeof channel.postMessage === 'function') {
        try {
            channel.postMessage(message);
            dispatched = true;
        } catch (_: any) {}
    }
    return dispatched;
}

export function _getNekoIdleCat1PairMoveChatTarget() {
    const shell = _getNekoIdleReactChatMinimizedShell();
    if (shell) {
        const localRect = _getNekoIdleReactChatMinimizedRect();
        const rect = _getNekoDesktopVirtualRect(localRect);
        if (rect && rect.width > 0 && rect.height > 0) {
            return {
                mode: 'dom',
                shell: shell,
                rect: rect,
                localRect: localRect
            };
        }
    }
    const desktopRect = _getNekoIdleDesktopChatMinimizedRect();
    if (desktopRect && desktopRect.width > 0 && desktopRect.height > 0) {
        return {
            mode: 'desktop',
            shell: null,
            rect: desktopRect,
            screenRect: {
                left: desktopRect.screenLeft,
                top: desktopRect.screenTop,
                width: desktopRect.width,
                height: desktopRect.height
            }
        };
    }
    return null;
}

export function _clampNekoIdleCat1MoveVector(catRect?: any, chatRect?: any, desiredDx?: any, desiredDy?: any) {
    const virtualViewport = _getNekoDesktopVirtualViewportSize();
    const minDx = chatRect ? Math.max(-catRect.left, -chatRect.left) : -catRect.left;
    const maxDx = chatRect
        ? Math.min(virtualViewport.width - catRect.right, virtualViewport.width - chatRect.right)
        : virtualViewport.width - catRect.right;
    const minDy = chatRect ? Math.max(-catRect.top, -chatRect.top) : -catRect.top;
    const maxDy = chatRect
        ? Math.min(virtualViewport.height - catRect.bottom, virtualViewport.height - chatRect.bottom)
        : virtualViewport.height - catRect.bottom;
    const dx = Math.max(minDx, Math.min(desiredDx, maxDx));
    const dy = Math.max(minDy, Math.min(desiredDy, maxDy));
    return {
        dx: dx,
        dy: dy,
        distance: Math.hypot(dx, dy)
    };
}

export function _hasNekoIdleCat1MoveVectorSpace(catRect?: any, chatRect?: any, distance?: any, minUsableDistance?: any) {
    const angles = [0, Math.PI, Math.PI / 2, -Math.PI / 2, Math.PI / 4, -Math.PI / 4, Math.PI * 3 / 4, -Math.PI * 3 / 4];
    for (let i = 0; i < angles.length; i += 1) {
        const angle = angles[i];
        const vector = _clampNekoIdleCat1MoveVector(
            catRect,
            chatRect,
            Math.cos(angle) * distance,
            Math.sin(angle) * distance
        );
        if (vector.distance >= minUsableDistance) return true;
    }
    return false;
}

export function _easeNekoIdleCat1PairMove(progress?: any) {
    const p = Math.max(0, Math.min(1, Number(progress) || 0));
    return p < 0.5
        ? 2 * p * p
        : 1 - Math.pow(-2 * p + 2, 2) / 2;
}

export function _isNekoIdleCat1PlaygroundMovePlanCurrent(button?: any, plan?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    return !!(plan && plan.playgroundState && state && state.pairMovePlan === plan &&
        state.pairMoveToken === plan.token && playground === plan.playgroundState &&
        playground.token === plan.playgroundToken && playground.active && !playground.released &&
        playground.bodies.get('cat') === plan.playgroundBody &&
        (!plan.playgroundYarnBody || playground.bodies.get(plan.playgroundYarnBody.id) === plan.playgroundYarnBody));
}

export function _setNekoIdleCat1PlaygroundMoveFacing(button?: any, state?: any, facingRight?: any) {
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    button.classList.toggle(profile.classNames.facingRight, !!facingRight);
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (container) container.setAttribute(profile.dataAttributes.facing, facingRight ? 'right' : 'left');
}

export function _syncNekoIdleCat1PlaygroundMovementPause(activity?: any, held?: any, timestamp: any = _getNekoIdleNowMs()) {
    if (!activity) return;
    if (held) {
        if (activity.pauseStartedAt == null) activity.pauseStartedAt = timestamp;
    } else if (activity.pauseStartedAt != null) {
        activity.pausedDurationMs = (activity.pausedDurationMs || 0) + Math.max(0, timestamp - activity.pauseStartedAt);
        activity.pauseStartedAt = null;
    }
}

export function _syncNekoIdleCat1PlaygroundPointerMovementPause(button?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!playground || !state) return;
    const timestamp = _getNekoIdleNowMs();
    const plan = state.pairMovePlan;
    if (plan && plan.playgroundState === playground && plan.playgroundToken === playground.token) {
        _syncNekoIdleCat1PlaygroundMovementPause(plan, playground.pointerBodyId === 'cat' ||
            !!(plan.playgroundYarnBody && playground.pointerBodyId === plan.playgroundYarnBody.id), timestamp);
    }
    const walk = state.playgroundJourney;
    if (walk && walk.playgroundState === playground && walk.playgroundToken === playground.token) {
        _syncNekoIdleCat1PlaygroundMovementPause(state.walkActivity, state.paused ||
            playground.pointerBodyId === 'cat' || playground.pointerBodyId === walk.yarnBody.id, timestamp);
    }
}

export function _appendNekoIdleCat1PlaygroundMoveActivityPoint(plan?: any) {
    const body = plan && plan.playgroundBody;
    if (!body) return;
    const offsetX = body.x - plan.catStartLeft;
    const offsetY = body.y - plan.catStartTop;
    plan.activityPathDistancePx = Math.max(0, Number(plan.activityPathDistancePx) || 0) + Math.hypot(
        offsetX - (Number(plan.activityLastOffsetX) || 0),
        offsetY - (Number(plan.activityLastOffsetY) || 0)
    );
    plan.activityLastOffsetX = offsetX;
    plan.activityLastOffsetY = offsetY;
}

export function _beginNekoIdleCat1PairMoveActivity(plan?: any, run?: any) {
    if (!plan) return;
    const startedAt = run && Number.isFinite(Number(run.startedAt))
        ? Number(run.startedAt)
        : Date.now();
    plan.activityId = run && run.runId
        ? run.runId
        : (plan.activityId || `cat1-small-move:${startedAt}`);
    plan.activityStartedAt = startedAt;
    plan.activityLastOffsetX = 0;
    plan.activityLastOffsetY = 0;
    plan.activityPathDistancePx = 0;
}

export function _getNekoIdleCat1PairMoveActivityFacts(plan?: any, endedAt?: any) {
    if (!plan) return {};
    const hasActualActivity = Number.isFinite(Number(plan.activityStartedAt)) &&
        Number.isFinite(Number(plan.activityLastOffsetX)) &&
        Number.isFinite(Number(plan.activityLastOffsetY));
    const actualOffsetX = hasActualActivity ? Number(plan.activityLastOffsetX) : 0;
    const actualOffsetY = hasActualActivity ? Number(plan.activityLastOffsetY) : 0;
    const actualDistance = Math.hypot(actualOffsetX, actualOffsetY);
    const actualPathDistance = hasActualActivity
        ? Math.max(0, Number(plan.activityPathDistancePx) || 0)
        : actualDistance;
    const facts: any = {
        activityId: plan.activityId || '',
        distancePx: actualDistance,
        pathDistancePx: actualPathDistance,
        plannedDurationMs: Math.max(0, Number(plan.durationMs) || 0)
    };
    if (hasActualActivity) {
        const finishedAt = Number.isFinite(Number(endedAt)) ? Number(endedAt) : Date.now();
        facts.displacementPx = actualDistance;
        facts.durationMs = Math.max(0, finishedAt - Number(plan.activityStartedAt));
        if (plan.playgroundState) {
            const heldMs = plan.pauseStartedAt === null ? 0 : Math.max(0, _getNekoIdleNowMs() - plan.pauseStartedAt);
            facts.durationMs = plan.playbackStarted
                ? Math.max(0, facts.durationMs - plan.pausedDurationMs - heldMs) : 0;
        }
    }
    return facts;
}

export function _dispatchNekoIdleCat1MotionInputRegionState(state?: any, active?: any, reason?: any, plan?: any) {
    if (!state || !_isNekoDesktopLinuxRuntime()) return;
    if (active) {
        const shouldSuppress = (plan && plan.chatMode === 'solo' && _canNekoIdleCat1MoveSoloWithExpandedChat()) ||
            state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE;
        if (!shouldSuppress) return;
        state.inputRegionMotionSuppressed = true;
        if (plan) plan.inputRegionSuppressed = true;
    } else if (!state.inputRegionMotionSuppressed && !(plan && plan.inputRegionSuppressed)) {
        return;
    }
    if (!active) state.inputRegionMotionSuppressed = false;
    const container = plan && plan.container ? plan.container : null;
    window.dispatchEvent(new CustomEvent('neko:idle-cat1-motion-input-region-state', {
        detail: {
            active: !!active,
            reason: reason || 'cat1-motion',
            containerId: container && container.id ? container.id : '',
            chatMode: plan && plan.chatMode ? plan.chatMode : ''
        }
    }));
}

export function _clearNekoIdleCat1PlaygroundJourneyLoad(context?: any) {
    if (context.sourceLoadCleanup) context.sourceLoadCleanup();
    if (context.entryTimer) clearTimeout(context.entryTimer);
    context.sourceLoadCleanup = null;
    context.entryTimer = 0;
}

export function _clearNekoIdleCat1PlaygroundJourneyEntry(state?: any) {
    const context = state && state.playgroundJourney;
    if (!context) return;
    state.playgroundJourney = null;
    _clearNekoIdleCat1PlaygroundJourneyLoad(context);
}

export function _getNekoIdleCat1PlaygroundJourneyTargetFact(context?: any) {
    const foot = (body: any) => body.y + body.height * (1 - (body.visibleInsetRatios?.bottom || 0));
    return { playgroundState: context.playgroundState, playgroundToken: context.playgroundToken,
        catBody: context.catBody, yarnBody: context.yarnBody,
        catLeft: context.catBody.x, catFoot: foot(context.catBody),
        yarnLeft: context.yarnBody.x, yarnFoot: foot(context.yarnBody) };
}

export function _pickNekoIdleWeightedDelayMs(choices?: any) {
    if (!choices || choices.length === 0) return 0;

    const totalWeight = choices.reduce((sum?: any, choice?: any) => {
        const weight = Number(choice && choice.weight);
        return sum + (Number.isFinite(weight) && weight > 0 ? weight : 0);
    }, 0);
    if (totalWeight <= 0) return 0;

    let cursor = Math.random() * totalWeight;
    for (const choice of choices) {
        const weight = Number(choice && choice.weight);
        if (!Number.isFinite(weight) || weight <= 0) continue;
        cursor -= weight;
        if (cursor > 0) continue;

        const minMs = Math.max(0, Math.round(Number(choice.minMs) || 0));
        const maxMs = Math.max(minMs, Math.round(Number(choice.maxMs) || minMs));
        if (maxMs <= minMs) return minMs;
        return minMs + Math.round(Math.random() * (maxMs - minMs));
    }
    return 0;
}

export function _pickNekoIdleReturnSubactionStartDelayMs(profile?: any) {
    const choices = profile && profile.startDelay && Array.isArray(profile.startDelay.choices)
        ? profile.startDelay.choices
        : null;
    return _pickNekoIdleWeightedDelayMs(choices);
}

export function _pickNekoIdleCat1PairMoveDelayMs(profile?: any) {
    const choices = profile && profile.pairMove && Array.isArray(profile.pairMove.intervalChoices)
        ? profile.pairMove.intervalChoices
        : null;
    return _pickNekoIdleWeightedDelayMs(choices);
}

export function _readNekoAutoGoodbyeVisualTier() {
    try {
        if (window.nekoAutoGoodbye && typeof window.nekoAutoGoodbye.getState === 'function') {
            const currentState = window.nekoAutoGoodbye.getState();
            return _normalizeNekoIdleReturnTier(currentState && currentState.visualTier);
        }
    } catch (_: any) {}
    return _NEKO_IDLE_TIER_NONE;
}

export function observeIdleChatSurfaces(
    onMinimized: (event: Event) => void,
    onCompactSurface: (event: Event) => void,
): void {
    window.addEventListener('neko:idle-chat-minimized-state', onMinimized);
    window.addEventListener('neko:idle-chat-compact-surface-state', onCompactSurface);
}
