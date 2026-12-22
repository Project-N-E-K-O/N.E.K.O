/** Handle drag, edge peeking and compact-window movement. */

import {
    _NEKO_CAT_IDLE_OBSERVATION_TYPES,
    _NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_ANIMATION_MS,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_STEP_PX,
    _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES,
    _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO,
    _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO,
    _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_DISTANCE_PX,
    _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS,
    _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS,
    _NEKO_IDLE_CAT1_RAPID_DRAG_REQUIRED_REVERSALS,
    _NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD,
    _NEKO_IDLE_CAT1_RAPID_DRAG_WINDOW_MS,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_RETURN_DRAG_ACTION_CLASS,
    _NEKO_IDLE_RETURN_DRAG_PENDING_CLASS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_NONE,
} from '../floating-controls/constants';
import { avatarBaseState } from '../floating-controls/state';
import {
    _getNekoDesktopVirtualElementRect,
    _getNekoDesktopVirtualViewportSize,
} from '../floating-controls/viewport';
import { _getNekoIdleReturnCurrentArtUrl, _getNekoIdleReturnDragActionAssetUrl } from './drag/animation';
import {
    _cancelNekoIdleCat1Journey,
    _cancelNekoIdleCat1PairMove,
    _isNekoIdleCat1EdgePeekEligible,
} from './drag/journey-state';
import {
    _cancelNekoIdleCat1Frame,
    _cancelNekoIdleReturnPendingWalk,
    _clearNekoIdleCat1CompactTopEdgeDropTimers,
    _deactivateNekoIdleCat1CompactMirrors,
    _getNekoIdleCat1CompactFollowSpeed,
    _getNekoIdleCompactSurfaceFollowRect,
    _invalidateNekoIdleCat1CompactTopEdgeSettle,
    _reassertNekoIdleCat1LayerForFollow,
    _rememberNekoIdleCat1CompactFollowAnchor,
    _rememberNekoIdleCat1CompactFollowSurface,
    _resetNekoIdleCat1CompactFollowState,
    _resetNekoIdleCat1WalkSpeed,
    _setNekoIdleCat1Classes,
    _setNekoIdleCat1CompactMirrorActive,
} from './drag/presentation';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _clampNekoIdleCat1EdgePeekCoordinate,
    _forEachNekoIdleReturnButton,
    _getNekoIdleCat1EdgePeekActiveEdge,
    _getNekoIdleCat1EdgePeekButton,
    _getNekoIdleNowMs,
    _getNekoIdleReturnButtonFromContainer,
    _getNekoIdleReturnContainerFromButton,
    _getNekoIdleReturnDragActionState,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCat1SettledOnCompactTopEdge,
    _isNekoIdleCompactSurfaceDragging,
} from './drag/return-controls';
import {
    _cancelNekoIdleCat1EatAction,
    _cancelNekoIdleCat1PlayAction,
    _cancelNekoIdleCat1StretchAction,
    _cancelNekoIdleCat1VisualAction,
    _fadeOutNekoIdleCat1DragSound,
    _playNekoIdleCat1DragSound,
    _playNekoIdleCat1RapidDragSound,
    _syncNekoIdleCat1AmbientSoundForTier,
} from './idle-actions-and-audio';
import { _clampNekoIdleCat1Position, _getNekoIdleCat1CompactTopEdgeTarget } from './idle-journey-and-presentation';
import { _dispatchNekoCatIdleObservationSource } from './interaction/action-events';
import {
    _logNekoIdleReturnDragDebug,
    _normalizeNekoIdleReturnTier,
    _pickNekoIdleReturnDragAssetUrl,
} from './interaction/assets-and-sound';
import { _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton } from './interaction/question-mark';
import {
    _setNekoIdleCat1ContainerPosition,
    _setNekoIdleReturnArtSource,
    _syncNekoIdleReturnCurrentArt,
} from './journey/appearance';
import { _scheduleNekoIdleCat1JourneySync } from './journey/walk';
import { _isNekoIdleCat1PlaygroundDropActive } from './playground/scene';

export function _clearNekoIdleCat1EdgePeek(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    if (!button) return;
    // Keep the unified edge controller in sync with the legacy visual classes.
    // Clearing the classes without clearing controller state leaves the drag
    // guard out of sync and can either block a later drag or allow stale lock
    // state to survive a cancelled edge peek.
    if (window.NekoEdgePeekController && typeof window.NekoEdgePeekController.clear === 'function') {
        window.NekoEdgePeekController.clear(button);
    }
    _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.forEach((className?: any) => {
        button.classList.remove(className);
    });
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        art.style.removeProperty('--neko-idle-return-edge-visual-shift-y');
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}

export function _dispatchNekoIdleCat1EdgePeekAfterDragObservation(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    const edge = _getNekoIdleCat1EdgePeekActiveEdge(button);
    if (!button || !edge) return false;
    _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.EDGE_PEEK_AFTER_DRAG, {
        source: 'return-ball',
        tier: button.getAttribute('data-neko-idle-tier'),
        reason: 'drag-edge-peek',
        edge: edge
    });
    return true;
}

export function _getNekoIdleCat1EdgePeekPlacement(left?: any, top?: any, width?: any, height?: any, viewportWidth?: any, viewportHeight?: any) {
    const w = Math.max(1, Number(width) || 0);
    const h = Math.max(1, Number(height) || 0);
    const viewportW = Math.max(w, Number(viewportWidth) || 0);
    const viewportH = Math.max(h, Number(viewportHeight) || 0);
    const currentLeft = Number(left);
    const currentTop = Number(top);
    if (!Number.isFinite(currentLeft) || !Number.isFinite(currentTop)) return null;

    const horizontalThreshold = w * _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
    const verticalThreshold = h * _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
    const nearLeft = currentLeft <= horizontalThreshold;
    const nearRight = viewportW - (currentLeft + w) <= horizontalThreshold;
    const nearTop = currentTop <= verticalThreshold;
    const nearBottom = viewportH - (currentTop + h) <= verticalThreshold;
    if (!nearLeft && !nearRight && !nearTop && !nearBottom) return null;

    let edge = '';
    const centerX = currentLeft + w / 2;
    if (nearTop) {
        if (nearLeft || centerX <= w) edge = 'top-left';
        else if (nearRight || centerX >= viewportW - w) edge = 'top-right';
        else edge = 'top';
    } else if (nearBottom) {
        if (nearLeft || centerX <= w) edge = 'bottom-left';
        else if (nearRight || centerX >= viewportW - w) edge = 'bottom-right';
        else edge = 'bottom';
    } else if (nearLeft) {
        edge = 'left';
    } else if (nearRight) {
        edge = 'right';
    }

    const hiddenX = w * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
    const hiddenY = h * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
    let nextLeft = currentLeft;
    let nextTop = currentTop;
    if (edge === 'left' || edge === 'top-left' || edge === 'bottom-left') {
        nextLeft = -hiddenX;
    } else if (edge === 'right' || edge === 'top-right' || edge === 'bottom-right') {
        nextLeft = viewportW - w + hiddenX;
    } else {
        nextLeft = _clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w);
    }

    if (edge === 'top' || edge === 'top-left' || edge === 'top-right') {
        nextTop = -hiddenY;
    } else if (edge === 'bottom' || edge === 'bottom-left' || edge === 'bottom-right') {
        nextTop = viewportH - h + hiddenY;
    } else {
        nextTop = _clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h);
    }

    return {
        edge,
        left: Math.round(nextLeft),
        top: Math.round(nextTop)
    };
}

export function _applyNekoIdleCat1EdgePeek(container?: any, placement?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(container);
    if (!container || !button || !placement || !placement.edge) return false;
    _clearNekoIdleCat1EdgePeek(button);
    button.classList.add(`is-cat1-edge-peek-${placement.edge}`);
    if (window.NekoEdgePeekController) window.NekoEdgePeekController.begin({ button: button, container: container, mode: 'drag-edge', edge: placement.edge, phase: 'peeking', sourceRunner: 'idle-drag-and-subactions' });
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
    _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
    container.style.left = `${placement.left}px`;
    container.style.top = `${placement.top}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
    return true;
}

export function _applyNekoIdleCat1EdgePeekAfterDrag(container?: any, left?: any, top?: any, viewportWidth?: any, viewportHeight?: any) {
    if (!container || !_isNekoIdleCat1EdgePeekEligible(container)) return false;
    const w = container.offsetWidth || 64;
    const h = container.offsetHeight || 64;
    const placement = _getNekoIdleCat1EdgePeekPlacement(left, top, w, h, viewportWidth, viewportHeight);
    return _applyNekoIdleCat1EdgePeek(container, placement);
}

export function _restoreNekoIdleCat1EdgePeekBeforeDrag(container?: any) {
    // Window-edge runners release their own anchor when the corresponding drag event arrives.
    if (!container || window.NekoEdgePeekController?.isCatOnWindowEdge?.(container)) return;
    _clearNekoIdleCat1EdgePeek(container);
    if (!_isNekoIdleCat1EdgePeekEligible(container)) return;
    const w = container.offsetWidth || 64;
    const h = container.offsetHeight || 64;
    const virtualViewport = _getNekoDesktopVirtualViewportSize();
    const viewportW = Math.max(w, virtualViewport.width || 0);
    const viewportH = Math.max(h, virtualViewport.height || 0);
    const rawLeft = parseFloat(container.style.left);
    const rawTop = parseFloat(container.style.top);
    const rect = _getNekoDesktopVirtualElementRect(container);
    const currentLeft = Number.isFinite(rawLeft) ? rawLeft : (rect ? rect.left : 0);
    const currentTop = Number.isFinite(rawTop) ? rawTop : (rect ? rect.top : 0);
    container.style.left = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w))}px`;
    container.style.top = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h))}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
}

export function _clearNekoIdleCat1EdgePeekForTierExit(container?: any) {
    if (!container) return;
    const wasEdgePeekActive = _isNekoIdleCat1EdgePeekActive(container);
    _clearNekoIdleCat1EdgePeek(container);
    if (!wasEdgePeekActive) return;

    const w = container.offsetWidth || 64;
    const h = container.offsetHeight || 64;
    const virtualViewport = _getNekoDesktopVirtualViewportSize();
    const viewportW = Math.max(w, virtualViewport.width || 0);
    const viewportH = Math.max(h, virtualViewport.height || 0);
    const rawLeft = parseFloat(container.style.left);
    const rawTop = parseFloat(container.style.top);
    const rect = _getNekoDesktopVirtualElementRect(container);
    const currentLeft = Number.isFinite(rawLeft) ? rawLeft : (rect ? rect.left : 0);
    const currentTop = Number.isFinite(rawTop) ? rawTop : (rect ? rect.top : 0);
    container.style.left = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w))}px`;
    container.style.top = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h))}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
}

export function _isNekoIdleCat1RapidDragCurrentTier(button?: any) {
    return _normalizeNekoIdleReturnTier(button && button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1;
}

export function _resetNekoIdleCat1RapidDragMotion(button?: any) {
    const state = _getNekoIdleReturnDragActionState(button);
    if (!state) return;
    state.rapidMotion = {
        lastX: null,
        lastY: null,
        lastAt: 0,
        lastVector: null,
        reversals: []
    };
}

export function _restoreNekoIdleCat1NormalDragArt(button?: any) {
    if (!button) return;
    const state = button.__nekoIdleReturnDragActionState;
    if (!state || !state.active) return;
    const currentTier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (currentTier !== _NEKO_IDLE_TIER_CAT1 || state.tier !== _NEKO_IDLE_TIER_CAT1) return;
    _setNekoIdleReturnDragActionArt(button, currentTier);
    _playNekoIdleCat1DragSound(currentTier);
}

export function _clearNekoIdleCat1RapidDragReaction(button?: any) {
    const state = button && button.__nekoIdleReturnDragActionState;
    if (!state) return;
    if (state.rapidTimer) {
        clearTimeout(state.rapidTimer);
        state.rapidTimer = 0;
    }
    state.rapidActive = false;
    state.rapidToken += 1;
    _resetNekoIdleCat1RapidDragMotion(button);
}

export function _activateNekoIdleCat1RapidDragReaction(button?: any, tier?: any) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    if (!button || normalizedTier !== _NEKO_IDLE_TIER_CAT1) return false;
    if (!_isNekoIdleCat1RapidDragCurrentTier(button)) return false;
    const state = _getNekoIdleReturnDragActionState(button);
    if (!state || !state.active) return false;
    if (state.rapidActive) return true;

    if (state.rapidTimer) {
        clearTimeout(state.rapidTimer);
        state.rapidTimer = 0;
    }
    state.rapidActive = true;
    state.rapidToken += 1;
    const rapidToken = state.rapidToken;
    _setNekoIdleReturnDragActionArt(button, normalizedTier);
    _playNekoIdleCat1RapidDragSound(normalizedTier);
    // One gesture may play several reactions, but contributes feedback only once.
    if (!state.rapidObservationReported) {
        state.rapidObservationReported = true;
        _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.RAPID_DRAG, {
            source: 'return-ball',
            tier: normalizedTier,
            timestamp: Date.now(),
            reason: 'rapid-drag-detected',
            activityId: state.activityId || ''
        });
    }
    if (!state.active || state.rapidToken !== rapidToken) return true;
    state.rapidTimer = setTimeout(() => {
        if (state.rapidToken !== rapidToken || !state.active || state.tier !== _NEKO_IDLE_TIER_CAT1) return;
        const currentTier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
        state.rapidTimer = 0;
        state.rapidActive = false;
        _resetNekoIdleCat1RapidDragMotion(button);
        if (currentTier !== _NEKO_IDLE_TIER_CAT1) return;
        _restoreNekoIdleCat1NormalDragArt(button);
    }, _NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS);
    return true;
}

export function _getNekoIdleDragMotionPoint(detail?: any) {
    const screenX = Number(detail && detail.screenX);
    const screenY = Number(detail && detail.screenY);
    const clientX = Number(detail && detail.clientX);
    const clientY = Number(detail && detail.clientY);
    const hasScreenPoint = Number.isFinite(screenX) && Number.isFinite(screenY);
    const rawX = hasScreenPoint ? screenX : clientX;
    const rawY = hasScreenPoint ? screenY : clientY;
    if (!Number.isFinite(rawX) || !Number.isFinite(rawY)) return null;
    const rawAt = Number(detail && detail.timestamp);
    return {
        x: rawX,
        y: rawY,
        at: Number.isFinite(rawAt) && rawAt > 0 ? rawAt : Date.now()
    };
}

export function _isNekoIdleCat1RapidDragWindowReady(reversals?: any) {
    if (!Array.isArray(reversals) ||
        reversals.length < _NEKO_IDLE_CAT1_RAPID_DRAG_REQUIRED_REVERSALS) {
        return false;
    }
    const first = reversals[0];
    const last = reversals[reversals.length - 1];
    const spanMs = Math.max(0, Number(last && last.at) - Number(first && first.at));
    if (spanMs < _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS) return false;
    const totalDistance = reversals.reduce((sum?: any, item?: any) => {
        return sum + Math.max(0, Number(item && item.distance) || 0);
    }, 0);
    const sustainedSpeed = totalDistance / (spanMs / 1000);
    return sustainedSpeed >= _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC;
}

export function _getNekoIdleCat1RapidDragVector(point?: any, motion?: any) {
    if (!point || !motion || motion.lastX === null || motion.lastY === null) return null;
    const dx = point.x - motion.lastX;
    const dy = point.y - motion.lastY;
    return {
        dx,
        dy,
        distance: Math.hypot(dx, dy)
    };
}

export function _isNekoIdleCat1RapidDragReversal(previousVector?: any, currentVector?: any) {
    if (!previousVector || !currentVector) return false;
    const previousLength = Math.hypot(previousVector.dx, previousVector.dy);
    const currentLength = Math.hypot(currentVector.dx, currentVector.dy);
    if (previousLength <= 0 || currentLength <= 0) return false;
    const dot = previousVector.dx * currentVector.dx + previousVector.dy * currentVector.dy;
    const cosine = dot / (previousLength * currentLength);
    return cosine <= _NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD;
}

export function _handleNekoIdleCat1RapidDragMotionForContainer(container?: any, detail?: any) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (!button) return false;
    const state = _getNekoIdleReturnDragActionState(button);
    const tier = _normalizeNekoIdleReturnTier(state && state.tier);
    if (!state || !state.active || tier !== _NEKO_IDLE_TIER_CAT1 || state.rapidActive) return false;
    if (!_isNekoIdleCat1RapidDragCurrentTier(button)) return false;

    const point = _getNekoIdleDragMotionPoint(detail);
    if (!point) return false;
    if (!state.rapidMotion) _resetNekoIdleCat1RapidDragMotion(button);
    const motion = state.rapidMotion;
    if (motion.lastX === null || motion.lastY === null || !motion.lastAt) {
        motion.lastX = point.x;
        motion.lastY = point.y;
        motion.lastAt = point.at;
        return false;
    }

    const currentVector = _getNekoIdleCat1RapidDragVector(point, motion);
    if (!currentVector || currentVector.distance < _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_DISTANCE_PX) {
        return false;
    }
    const distance = currentVector.distance;
    const elapsedMs = Math.max(1, point.at - motion.lastAt);

    if (_isNekoIdleCat1RapidDragReversal(motion.lastVector, currentVector) && elapsedMs > 0) {
        const cutoff = point.at - _NEKO_IDLE_CAT1_RAPID_DRAG_WINDOW_MS;
        motion.reversals = motion.reversals.filter((item?: any) => item && item.at >= cutoff);
        motion.reversals.push({
            at: point.at,
            distance: distance
        });
        if (_isNekoIdleCat1RapidDragWindowReady(motion.reversals)) {
            motion.lastX = point.x;
            motion.lastY = point.y;
            motion.lastAt = point.at;
            motion.lastVector = currentVector;
            return _activateNekoIdleCat1RapidDragReaction(button, tier);
        }
    }

    motion.lastX = point.x;
    motion.lastY = point.y;
    motion.lastAt = point.at;
    motion.lastVector = currentVector;
    return false;
}

export function _setNekoIdleReturnDragActionClasses(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle(_NEKO_IDLE_RETURN_DRAG_ACTION_CLASS, !!active);
    if (container) {
        container.classList.toggle(_NEKO_IDLE_RETURN_DRAG_ACTION_CLASS, !!active);
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}

export function _setNekoIdleReturnDragPendingClasses(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle(_NEKO_IDLE_RETURN_DRAG_PENDING_CLASS, !!active);
    if (container) {
        container.classList.toggle(_NEKO_IDLE_RETURN_DRAG_PENDING_CLASS, !!active);
    }
}

export function _setNekoIdleReturnDragActionArt(button?: any, tier?: any) {
    if (!button) return;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _syncNekoIdleReturnCurrentArt(button, tier);
        return;
    }
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) return;
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const dragSrc = _getNekoIdleReturnDragActionAssetUrl(button, normalizedTier);
    if (!dragSrc) return;
    _setNekoIdleReturnArtSource(
        art,
        dragSrc,
        normalizedTier,
        { animate: false }
    );
}

export function _prepareNekoIdleReturnDragActionForContainer(container?: any, options: any = {}) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (!button) return;
    const currentState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    if (options.source !== 'cat1-playground' && currentState &&
        currentState.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) {
        currentState.compactTopEdgeRearmRequired = true;
    }
    _logNekoIdleReturnDragDebug('prepare', {
        containerId: container && container.id,
        tier: button.getAttribute('data-neko-idle-tier')
    });
    _setNekoIdleReturnDragPendingClasses(button, true);
}

export function _startNekoIdleReturnDragActionForContainer(container?: any, options: any = {}) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (!button) return;
    _cancelNekoIdleCat1EatAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    _cancelNekoIdleCat1VisualAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    _cancelNekoIdleCat1StretchAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    _cancelNekoIdleCat1PlayAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (tier === _NEKO_IDLE_TIER_NONE) return;
    const state = _getNekoIdleReturnDragActionState(button);
    state.active = true;
    state.token += 1;
    state.tier = tier;
    state.activityId = typeof options.activityId === 'string' ? options.activityId : '';
    state.rapidObservationReported = false;
    _resetNekoIdleCat1RapidDragMotion(button);
    button.__nekoIdleReturnDragAssetTier = tier;
    button.__nekoIdleReturnDragAssetUrl = _pickNekoIdleReturnDragAssetUrl(tier);
    if (options.source !== 'cat1-playground') {
        _cancelNekoIdleCat1Journey(button, {
            resetArt: false,
            preserveObservers: true,
            reason: 'return-ball-drag-active'
        });
    }
    _setNekoIdleReturnDragPendingClasses(button, false);
    _setNekoIdleReturnDragActionClasses(button, true);
    _setNekoIdleReturnDragActionArt(button, tier);
    _playNekoIdleCat1DragSound(tier, { reason: 'return-ball-drag-active' });
    _logNekoIdleReturnDragDebug('active', {
        containerId: container && container.id,
        tier: tier,
        src: button.__nekoIdleReturnDragAssetUrl
    });
}

export function _finishNekoIdleReturnDragAction(button?: any, options: any = {}) {
    if (!button) return;
    _setNekoIdleReturnDragPendingClasses(button, false);
    const state = button.__nekoIdleReturnDragActionState;
    if (!state) return;
    _logNekoIdleReturnDragDebug('finish', {
        buttonId: button.id,
        restoreArt: options.restoreArt !== false,
        tier: button.getAttribute('data-neko-idle-tier')
    });
    _clearNekoIdleCat1RapidDragReaction(button);
    button.__nekoIdleReturnDragAssetUrl = '';
    button.__nekoIdleReturnDragAssetTier = _NEKO_IDLE_TIER_NONE;
    state.active = false;
    state.activityId = '';
    state.rapidObservationReported = false;
    state.token += 1;
    state.tier = _NEKO_IDLE_TIER_NONE;
    _setNekoIdleReturnDragActionClasses(button, false);
    _fadeOutNekoIdleCat1DragSound();

    if (options.restoreArt === false) return;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _syncNekoIdleReturnCurrentArt(button);
        return;
    }
    _syncNekoIdleCat1AmbientSoundForTier(button.getAttribute('data-neko-idle-tier'));
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (tier === _NEKO_IDLE_TIER_NONE) return;
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(
            art,
            _getNekoIdleReturnCurrentArtUrl(button, tier),
            tier,
            { animate: false }
        );
    }
}

export function _finishNekoIdleReturnDragActionForContainer(container?: any, options: any = {}) {
    _finishNekoIdleReturnDragAction(_getNekoIdleReturnButtonFromContainer(container), options);
}

export function _interruptNekoIdleCat1PairMoveForRetarget(button?: any, state?: any) {
    if (!button || !state || (!state.pairMovePlan && !state.pairMoveFrame)) return false;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    _cancelNekoIdleCat1PairMove(state);
    if (state.substate === profile.idleSubstate) {
        state.target = null;
        state.targetKind = '';
        state.actionSettled = false;
        _resetNekoIdleCat1WalkSpeed(state);
        _setNekoIdleCat1Classes(button, state);
        const art = button.querySelector('.neko-idle-return-art');
        if (art) {
            _setNekoIdleReturnArtSource(art, profile.assets.idle(button), profile.tier, { animate: false });
        }
    }
    return true;
}

export function _cancelNekoIdleCat1JourneyForContainer(container?: any, options: any = {}) {
    _cancelNekoIdleCat1Journey(_getNekoIdleReturnButtonFromContainer(container), {
        resetArt: options.resetArt !== false,
        preserveObservers: options.preserveObservers === true,
        reason: options.reason
    });
}

export function _scheduleNekoIdleCat1JourneySyncForContainer(container?: any) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (button) {
        _scheduleNekoIdleCat1JourneySync(button);
    }
}

export function _interruptNekoIdleCat1PairMovesForRetarget(options: any = {}) {
    const scheduleSync = options.scheduleSync !== false;
    let interrupted = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!_interruptNekoIdleCat1PairMoveForRetarget(button, state)) return;
        interrupted = true;
        if (scheduleSync) {
            _scheduleNekoIdleCat1JourneySync(button);
        }
    });
    return interrupted;
}

export function _scheduleNekoIdleCompactSurfaceSettledSync(delayMs?: any) {
    if (avatarBaseState.compactSurfaceSettleTimer) {
        clearTimeout(avatarBaseState.compactSurfaceSettleTimer);
        avatarBaseState.compactSurfaceSettleTimer = 0;
    }

    const waitMs = Math.max(0, Number(delayMs) || _NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS);
    avatarBaseState.compactSurfaceSettleTimer = setTimeout(() => {
        avatarBaseState.compactSurfaceSettleTimer = 0;
        if (_isNekoIdleCompactSurfaceDragging()) {
            return;
        }
        _forEachNekoIdleReturnButton((button?: any) => {
            _scheduleNekoIdleCat1JourneySync(button);
        });
    }, waitMs);
}

export function _handleNekoIdleCompactSurfaceMoveState(detail?: any) {
    const dragging = !!(detail && detail.dragging);
    const resizeActive = !!(detail && detail.resizeActive);
    const activeSurfaceAdjustment = dragging || resizeActive;
    const heartbeat = !!(detail && detail.heartbeat);
    avatarBaseState.compactSurfaceDragging = activeSurfaceAdjustment;
    const followedCompactSurface = _syncNekoIdleCat1CompactTopEdgeSurfaceFollow(detail);
    if (!heartbeat) {
        _interruptNekoIdleCat1PairMovesForRetarget({ scheduleSync: !activeSurfaceAdjustment });
    }
    if (heartbeat) return;
    if (activeSurfaceAdjustment) {
        if (avatarBaseState.compactSurfaceSettleTimer) {
            clearTimeout(avatarBaseState.compactSurfaceSettleTimer);
            avatarBaseState.compactSurfaceSettleTimer = 0;
        }
        return;
    }
    if (!followedCompactSurface) {
        _deactivateNekoIdleCat1CompactMirrors('compact-surface-idle');
    }
    if (followedCompactSurface) return;
    _scheduleNekoIdleCompactSurfaceSettledSync(_NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS);
}

export function _finishNekoIdleCat1CompactTopEdgeDrop(button?: any, state?: any) {
    const latestState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!latestState || latestState !== state) return;
    _scheduleNekoIdleCat1JourneySync(button);
}

export function _dropNekoIdleCat1FromCompactTopEdge(button?: any, target?: any, nowMs?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!state || !container) return;

    _clearNekoIdleCat1CompactTopEdgeDropTimers(state);
    _cancelNekoIdleCat1Frame(state);
    _invalidateNekoIdleCat1CompactTopEdgeSettle(state);
    _cancelNekoIdleReturnPendingWalk(state);
    _cancelNekoIdleCat1PairMove(state);
    state.substate = profile.idleSubstate;
    state.target = null;
    state.lastStepAt = 0;
    state.targetKind = '';
    state.actionSettled = true;
    state.facingRight = !!(target && target.facingRight);
    state.compactTopEdgeDropUntil = (Number(nowMs) || _getNekoIdleNowMs()) + _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS;
    state.compactTopEdgeRearmRequired = true;
    _resetNekoIdleCat1WalkSpeed(state);
    _resetNekoIdleCat1CompactFollowState(state, { keepDropCooldown: true });

    const rect = _getNekoDesktopVirtualElementRect(container);
    if (rect && rect.width > 0 && rect.height > 0) {
        const nextPosition = _clampNekoIdleCat1Position(
            rect.left,
            rect.top + _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_PX,
            rect.width,
            rect.height
        );
        _setNekoIdleCat1ContainerPosition(container, nextPosition.left, nextPosition.top);
    }

    container.classList.add('is-cat1-dropping-from-compact-top-edge');
    state.compactTopEdgeDropAnimationTimer = setTimeout(() => {
        const latestState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
        if (latestState !== state || !state.compactTopEdgeDropAnimationTimer) return;
        state.compactTopEdgeDropAnimationTimer = 0;
        if (!container.isConnected) return;
        container.classList.remove('is-cat1-dropping-from-compact-top-edge');
    }, _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_ANIMATION_MS);

    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(art, profile.assets.idle(button), profile.tier, { animate: false });
    }
    _setNekoIdleCat1Classes(button, state);
    _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_COMPACT_TOP_EDGE_DROP, {
        source: 'cat1-journey',
        tier: profile.tier,
        reason: 'drop-from-compact-top-edge',
        targetKind: _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE
    });
    state.compactTopEdgeDropCooldownTimer = setTimeout(() => {
        const latestState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
        if (latestState !== state || !state.compactTopEdgeDropCooldownTimer) return;
        state.compactTopEdgeDropCooldownTimer = 0;
        _finishNekoIdleCat1CompactTopEdgeDrop(button, state);
    }, _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS);
}

export function _syncNekoIdleCat1CompactTopEdgeSurfaceFollow(detail?: any) {
    const surfaceRect = _getNekoIdleCompactSurfaceFollowRect(detail);
    if (!surfaceRect) return false;
    const nowMs = _getNekoIdleNowMs();
    const dragging = !!(detail && detail.dragging);
    const resizeActive = !!(detail && detail.resizeActive);
    const activeSurfaceAdjustment = dragging || resizeActive;
    let handled = false;

    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
        if (!_isNekoIdleCat1SettledOnCompactTopEdge(state, profile)) return;
        if (state.compactTopEdgeDropUntil && nowMs < state.compactTopEdgeDropUntil) return;

        const container = _getNekoIdleReturnContainerFromButton(button);
        if (!container || container.style.display === 'none' || container.getAttribute('data-dragging') === 'true') return;
        const rawAnchorRatio = state.compactFollowAnchorRatio;
        const anchorRatio = rawAnchorRatio === null || rawAnchorRatio === undefined
            ? NaN
            : Number(rawAnchorRatio);
        const target = _getNekoIdleCat1CompactTopEdgeTarget(container, surfaceRect, {
            anchorRatio: Number.isFinite(anchorRatio) ? anchorRatio : null
        });
        if (!target) return;
        if (!Number.isFinite(anchorRatio)) {
            _rememberNekoIdleCat1CompactFollowAnchor(state, surfaceRect, target);
        }

        const motion = _getNekoIdleCat1CompactFollowSpeed(state, surfaceRect, nowMs);
        const fastMove = !resizeActive && motion.hasPrevious && (
            motion.speedPxPerSec > _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_SPEED_PX_PER_SEC ||
            (motion.elapsedMs !== undefined && motion.elapsedMs <= 240 && motion.distancePx > _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_STEP_PX)
        );
        state.compactTopEdgeFastMoveCount = fastMove
            ? Math.min(
                _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT,
                (Number(state.compactTopEdgeFastMoveCount) || 0) + 1
            )
            : 0;
        const tooFast = state.compactTopEdgeFastMoveCount >= _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT;
        if (tooFast) {
            _setNekoIdleCat1CompactMirrorActive(button, container, false, { reason: 'drop-from-compact-top-edge' });
            _dropNekoIdleCat1FromCompactTopEdge(button, target, nowMs);
            handled = true;
            return;
        }

        _cancelNekoIdleReturnPendingWalk(state);
        _cancelNekoIdleCat1PairMove(state);
        state.target = null;
        state.actionSettled = true;
        state.targetKind = _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE;
        state.compactTopEdgeRearmRequired = false;
        _resetNekoIdleCat1WalkSpeed(state);
        _setNekoIdleCat1ContainerPosition(container, target.left, target.top);
        _setNekoIdleCat1Classes(button, state);
        _reassertNekoIdleCat1LayerForFollow(container);
        if (activeSurfaceAdjustment) {
            _setNekoIdleCat1CompactMirrorActive(button, container, true, {
                reason: resizeActive ? 'compact-surface-resize' : 'compact-surface-drag',
                surfaceRect: surfaceRect,
                target: target
            });
        } else {
            _setNekoIdleCat1CompactMirrorActive(button, container, false, { reason: 'compact-surface-settled' });
        }
        _rememberNekoIdleCat1CompactFollowSurface(state, surfaceRect, nowMs);
        handled = true;
    });

    return handled;
}

export function initIdleDragAndSubactions(): void {
    // No side-effectful startup statements in idle-drag-and-subactions.js.
}
