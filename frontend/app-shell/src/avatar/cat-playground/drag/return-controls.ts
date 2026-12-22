/** Return button lookup, drag and edge state, and compact surface snapshots. */

import {
    _NEKO_IDLE_CAT1_CHAT_GAP_PX,
    _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES,
    _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_SUBSTATE_IDLE,
    _NEKO_IDLE_CAT1_SUBSTATE_WALKING,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE,
    _NEKO_IDLE_CAT1_WALK_DISTANCE_GROWTH_FOR_MAX_RATE_PX,
    _NEKO_IDLE_CAT1_WALK_DISTANCE_INCREASE_THRESHOLD_PX,
    _NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_WALK_MAX_SPEED_RATE,
    _NEKO_IDLE_CAT1_WALK_MAX_STEP_MS,
    _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_WALK_MIN_STEP_MS,
    _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_WALK_SPEED_PX_PER_SEC,
    _NEKO_IDLE_RETURN_BUTTON_SELECTOR,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_NONE,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import {
    _getNekoIdleCat1InteractiveAssetUrl,
    _getNekoIdleCat1WalkingAssetUrl,
    _getNekoIdleReturnAssetUrl,
} from '../interaction/assets-and-sound';

export const _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW: any = Object.freeze({
    id: 'cat1-chat-follow',
    tier: _NEKO_IDLE_TIER_CAT1,
    idleSubstate: _NEKO_IDLE_CAT1_SUBSTATE_IDLE,
    walkingSubstate: _NEKO_IDLE_CAT1_SUBSTATE_WALKING,
    classNames: Object.freeze({
        walking: 'is-cat1-walking',
        facingRight: 'is-cat1-facing-right',
        paused: 'is-cat1-hover-paused',
        compactTopEdge: 'is-cat1-on-compact-top-edge'
    }),
    dataAttributes: Object.freeze({
        substate: 'data-neko-cat1-substate',
        facing: 'data-neko-cat1-facing',
        targetKind: 'data-neko-cat1-target'
    }),
    assets: Object.freeze({
        idle: (button: any) => _getNekoIdleReturnAssetUrl(_NEKO_IDLE_TIER_CAT1, button),
        walking: (...args: any[]) => (_getNekoIdleCat1WalkingAssetUrl as any)(...args),
        interactive: (...args: any[]) => (_getNekoIdleCat1InteractiveAssetUrl as any)(...args)
    }),
    target: Object.freeze({
        gapPx: _NEKO_IDLE_CAT1_CHAT_GAP_PX,
        enterDistancePx: _NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX,
        exitDistancePx: _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
        speedPxPerSec: _NEKO_IDLE_CAT1_WALK_SPEED_PX_PER_SEC,
        maxSpeedRate: _NEKO_IDLE_CAT1_WALK_MAX_SPEED_RATE,
        distanceIncreaseThresholdPx: _NEKO_IDLE_CAT1_WALK_DISTANCE_INCREASE_THRESHOLD_PX,
        distanceGrowthForMaxRatePx: _NEKO_IDLE_CAT1_WALK_DISTANCE_GROWTH_FOR_MAX_RATE_PX,
        minStepMs: _NEKO_IDLE_CAT1_WALK_MIN_STEP_MS,
        maxStepMs: _NEKO_IDLE_CAT1_WALK_MAX_STEP_MS
    }),
    startDelay: Object.freeze({
        choices: Object.freeze([
            Object.freeze({ weight: 68, minMs: 0, maxMs: 0 }),
            Object.freeze({ weight: 22, minMs: _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MAX_MS }),
            Object.freeze({ weight: 8, minMs: _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MAX_MS }),
            Object.freeze({ weight: 2, minMs: _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MAX_MS })
        ])
    }),
    pairMove: Object.freeze({
        minDistancePx: _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX,
        maxDistancePx: _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX,
        minUsableDistancePx: _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX,
        speedPxPerSec: _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC,
        minDurationMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS,
        maxDurationMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS,
        intervalChoices: Object.freeze([
            Object.freeze({ weight: 58, minMs: _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MAX_MS }),
            Object.freeze({ weight: 34, minMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MAX_MS }),
            Object.freeze({ weight: 8, minMs: _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MAX_MS })
        ])
    })
});

export const _NEKO_IDLE_RETURN_SUBACTION_PROFILES: any = Object.freeze({
    [_NEKO_IDLE_TIER_CAT1]: _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW
});

export function _getNekoIdleDesktopStateSourceUpdatedAt(detail?: any, fallbackUpdatedAt?: any) {
    const timestamp = Number(detail && detail.timestamp);
    if (Number.isFinite(timestamp) && timestamp > 0) return timestamp;
    const fallback = Number(fallbackUpdatedAt);
    if (Number.isFinite(fallback) && fallback > 0) return fallback;
    return Date.now();
}

export function _getNekoIdleDesktopStateLifecycleSequence(detail?: any) {
    const sequence = Number(detail && detail.lifecycleSequence);
    return Number.isSafeInteger(sequence) && sequence > 0 ? sequence : 0;
}

export function _compareNekoIdleDesktopStateOrder(sourceUpdatedAt?: any, lifecycleSequence?: any, state?: any) {
    const incomingSourceUpdatedAt = Number(sourceUpdatedAt);
    const currentSourceUpdatedAt = Number(state && state.sourceUpdatedAt);
    if (!Number.isFinite(incomingSourceUpdatedAt) || incomingSourceUpdatedAt <= 0) return 0;
    if (!Number.isFinite(currentSourceUpdatedAt) || currentSourceUpdatedAt <= 0) return 1;
    if (incomingSourceUpdatedAt !== currentSourceUpdatedAt) {
        return incomingSourceUpdatedAt < currentSourceUpdatedAt ? -1 : 1;
    }
    const incomingSequence = Number(lifecycleSequence);
    const currentSequence = Number(state && state.lifecycleSequence);
    if (Number.isSafeInteger(incomingSequence) && incomingSequence > 0 &&
        Number.isSafeInteger(currentSequence) && currentSequence > 0 &&
        incomingSequence !== currentSequence) {
        return incomingSequence < currentSequence ? -1 : 1;
    }
    return 0;
}

export function _isNekoIdleDesktopStateStaleAgainst(sourceUpdatedAt?: any, lifecycleSequence?: any, lifecycleTerminal?: any, state?: any) {
    const order = _compareNekoIdleDesktopStateOrder(sourceUpdatedAt, lifecycleSequence, state);
    if (order !== 0) return order < 0;
    // Legacy/native producers may not carry a sequence. At equal timestamps,
    // an accepted terminal remains authoritative until an explicitly newer
    // sequence (or a later timestamp) proves that the target reopened.
    return !!(state && state.lifecycleTerminal && lifecycleTerminal !== true);
}

export function _isNekoIdleDesktopStateNewerThan(sourceUpdatedAt?: any, lifecycleSequence?: any, state?: any) {
    return _compareNekoIdleDesktopStateOrder(sourceUpdatedAt, lifecycleSequence, state) >= 0;
}

export function _makeNekoIdleDesktopChatMinimizedState(
    minimized?: any,
    screenRect?: any,
    updatedAt?: any,
    sourceUpdatedAt?: any,
    expandedRecent?: any,
    lifecycleSequence: any = 0,
    lifecycleTerminal: any = false
) {
    const active = !!(minimized && screenRect);
    return {
        minimized: active,
        screenRect: active ? screenRect : null,
        updatedAt: updatedAt,
        sourceUpdatedAt: sourceUpdatedAt,
        lifecycleSequence: lifecycleSequence,
        lifecycleTerminal: lifecycleTerminal === true,
        expandedRecent: !active && !!expandedRecent
    };
}

export function _makeNekoIdleDesktopCompactSurfaceState(
    visible?: any,
    screenRect?: any,
    updatedAt?: any,
    sourceUpdatedAt?: any,
    lifecycleSequence: any = 0,
    lifecycleTerminal: any = false
) {
    const active = !!(visible && screenRect);
    return {
        visible: active,
        screenRect: active ? screenRect : null,
        updatedAt: updatedAt,
        sourceUpdatedAt: sourceUpdatedAt,
        lifecycleSequence: lifecycleSequence,
        lifecycleTerminal: lifecycleTerminal === true
    };
}

export function _shouldReduceNekoIdleMotion() {
    try {
        return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (_: any) {}
    return false;
}

export function _getNekoIdleReturnButtonFromArt(art?: any) {
    return art && typeof art.closest === 'function'
        ? art.closest('.neko-idle-return-btn')
        : null;
}

export function _getNekoIdleReturnContainerFromButton(button?: any) {
    return button && typeof button.closest === 'function'
        ? button.closest('[id$="-return-button-container"]')
        : null;
}

export function _getNekoIdleReturnButtonFromContainer(container?: any) {
    return container && typeof container.querySelector === 'function'
        ? container.querySelector('.neko-idle-return-btn')
        : null;
}

export function _getNekoIdleReturnDragActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleReturnDragActionState) {
        button.__nekoIdleReturnDragActionState = {
            active: false,
            token: 0,
            tier: _NEKO_IDLE_TIER_NONE,
            rapidActive: false,
            rapidTimer: 0,
            rapidToken: 0,
            rapidMotion: null,
            activityId: '',
            rapidObservationReported: false
        };
    }
    return button.__nekoIdleReturnDragActionState;
}

export function _isNekoIdleReturnDragActionActive(button?: any) {
    const state = button && button.__nekoIdleReturnDragActionState;
    return !!(state && state.active);
}

export function _isAnyNekoIdleReturnDragActionActive() {
    let active = false;
    document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach((button?: any) => {
        if (active) return;
        active = _isNekoIdleReturnDragActionActive(button);
    });
    return active;
}

export function _clampNekoIdleCat1EdgePeekCoordinate(value?: any, minValue?: any, maxValue?: any) {
    const normalized = Number(value);
    const min = Number(minValue);
    const max = Number(maxValue);
    if (!Number.isFinite(normalized)) return Number.isFinite(min) ? min : 0;
    if (!Number.isFinite(min) || !Number.isFinite(max) || max < min) return normalized;
    return Math.max(min, Math.min(normalized, max));
}

export function _getNekoIdleCat1EdgePeekButton(containerOrButton?: any) {
    if (!containerOrButton) return null;
    if (containerOrButton.classList && containerOrButton.classList.contains('neko-idle-return-btn')) {
        return containerOrButton;
    }
    return _getNekoIdleReturnButtonFromContainer(containerOrButton);
}

export function _isNekoIdleCat1EdgePeekActive(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    return !!(button && _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.some((className?: any) => {
        return button.classList.contains(className);
    }));
}

export function _getNekoIdleCat1EdgePeekActiveEdge(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    if (!button) return '';
    const activeClass = _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.find((className?: any) => {
        return button.classList.contains(className);
    });
    return activeClass ? activeClass.replace('is-cat1-edge-peek-', '') : '';
}

export function _isNekoIdleCat1TransferredPeekAnchorActive(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    const container = button
        ? _getNekoIdleReturnContainerFromButton(button)
        : containerOrButton;
    return !!(container && typeof container.getAttribute === 'function' &&
        container.getAttribute('data-neko-live2d-peek-anchor'));
}

export function _isNekoIdleCat1MovementAnchored(containerOrButton?: any) {
    return _isNekoIdleCat1EdgePeekActive(containerOrButton) ||
        _isNekoIdleCat1TransferredPeekAnchorActive(containerOrButton);
}

export function _getNekoIdleNowMs() {
    return (typeof performance !== 'undefined' && typeof performance.now === 'function')
        ? performance.now()
        : Date.now();
}

export function _forEachNekoIdleReturnButton(callback?: any) {
    if (typeof callback !== 'function') return;
    document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach(callback);
}

export function _isNekoIdleCompactSurfaceDragging() {
    const body = document && document.body;
    return !!(avatarBaseState.compactSurfaceDragging ||
        (body && body.classList && body.classList.contains('react-chat-window-dragging')));
}

export function _isNekoIdleCat1SettledOnCompactTopEdge(state?: any, profile?: any) {
    return !!(state &&
        profile &&
        state.substate === profile.idleSubstate &&
        state.actionSettled &&
        state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE);
}

export function _isNekoIdleCat1SettledOnMinimizedSide(state?: any, profile?: any) {
    return !!(state &&
        profile &&
        state.substate === profile.idleSubstate &&
        state.actionSettled &&
        state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE);
}
