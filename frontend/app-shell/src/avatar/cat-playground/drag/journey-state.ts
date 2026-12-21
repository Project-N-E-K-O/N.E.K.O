/** Acquire, cancel and retire a return journey and its pending moves. */

import { _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO, _NEKO_IDLE_TIER_CAT1 } from '../../floating-controls/constants';
import {
    _getNekoDesktopVirtualElementRect,
    _getNekoDesktopVirtualViewportSize,
} from '../../floating-controls/viewport';
import {
    _appendNekoIdleCat1PlaygroundMoveActivityPoint,
    _clearNekoIdleCat1WalkApproachSide,
    _dispatchNekoIdleCat1MotionInputRegionState,
    _setNekoIdleCat1PlaygroundMoveFacing,
} from '../idle-journey-and-presentation';
import { _normalizeNekoIdleReturnTier } from '../interaction/assets-and-sound';
import {
    _cancelNekoIdleCat1PlaygroundJourney,
    _setNekoIdleReturnArtSource,
    _syncNekoIdleReturnCurrentArt,
} from '../journey/appearance';
import { _syncNekoIdleCat1PlaygroundCatGeometry } from '../playground/physics';
import { _startNekoIdleCat1PlaygroundPhysics } from '../playground/scene';
import {
    _cancelNekoIdleCat1Frame,
    _cancelNekoIdleCat1SyncFrame,
    _cancelNekoIdleReturnPendingWalk,
    _clearNekoIdleCat1CompactTopEdgeDropTimers,
    _disconnectNekoIdleCat1Observer,
    _invalidateNekoIdleCat1CompactTopEdgeSettle,
    _queueNekoCatMindSmallMoveCancelledResult,
    _resetNekoIdleCat1CompactFollowState,
    _resetNekoIdleCat1WalkFinishResolution,
    _resetNekoIdleCat1WalkSpeed,
    _setNekoIdleCat1Classes,
    _settleNekoIdleCat1CancelledWalkActivity,
} from './presentation';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _clampNekoIdleCat1EdgePeekCoordinate,
    _getNekoIdleCat1EdgePeekActiveEdge,
    _getNekoIdleCat1EdgePeekButton,
    _getNekoIdleReturnContainerFromButton,
} from './return-controls';

export function _isNekoIdleCat1EdgePeekEligible(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    return _normalizeNekoIdleReturnTier(button && button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1;
}

export function _reclampNekoIdleCat1EdgePeekToViewport(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    const container = _getNekoIdleReturnContainerFromButton(button);
    const edge = _getNekoIdleCat1EdgePeekActiveEdge(button);
    if (!container || !button || !edge || !_isNekoIdleCat1EdgePeekEligible(button)) return false;

    const w = container.offsetWidth || 64;
    const h = container.offsetHeight || 64;
    const virtualViewport = _getNekoDesktopVirtualViewportSize();
    const viewportW = Math.max(w, virtualViewport.width || 0);
    const viewportH = Math.max(h, virtualViewport.height || 0);
    const hiddenX = w * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
    const hiddenY = h * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
    const rawLeft = parseFloat(container.style.left);
    const rawTop = parseFloat(container.style.top);
    const rect = _getNekoDesktopVirtualElementRect(container);
    const currentLeft = Number.isFinite(rawLeft) ? rawLeft : (rect ? rect.left : 0);
    const currentTop = Number.isFinite(rawTop) ? rawTop : (rect ? rect.top : 0);

    const nextLeft = edge.includes('left')
        ? -hiddenX
        : (edge.includes('right')
            ? viewportW - w + hiddenX
            : _clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w));
    const nextTop = edge.includes('top')
        ? -hiddenY
        : (edge.includes('bottom')
            ? viewportH - h + hiddenY
            : _clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h));

    container.style.left = `${Math.round(nextLeft)}px`;
    container.style.top = `${Math.round(nextTop)}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
    return true;
}

export function _getNekoIdleReturnSubactionState(button?: any, profile?: any) {
    if (!button || !profile) return null;
    const currentState = button.__nekoIdleReturnSubactionState;
    if (currentState && currentState.profile === profile) {
        return currentState;
    }
    if (currentState) {
        _cancelNekoIdleReturnSubactionState(currentState);
    }
    button.__nekoIdleReturnSubactionState = {
        profile: profile,
        substate: profile.idleSubstate,
        target: null,
        frame: 0,
        syncFrame: 0,
        observer: null,
        containerObserver: null,
        paused: false,
        lastStepAt: 0,
        facingRight: false,
        targetKind: '',
        compactTopEdgeSettleToken: 0,
        pendingWalkTimer: 0,
        pendingWalkToken: 0,
        pendingWalkDelayMs: 0,
        pendingWalkReady: false,
        walkSpeedRate: 1,
        walkPreviousDistance: 0,
        walkDistanceGrowthPx: 0,
        // One minimized-side approach has one local tail only: play or stretch.
        // Keep the resolution until a later, genuinely new walk starts so a
        // duplicated finish callback cannot re-roll or append the other tail.
        walkFinishResolution: '',
        actionSettled: false,
        pairMoveTimer: 0,
        pairMoveToken: 0,
        pairMoveFrame: 0,
        pairMovePlan: null,
        inputRegionMotionSuppressed: false,
        compactFollowLastSurfaceRect: null,
        compactFollowLastAt: 0,
        compactFollowAnchorRatio: null,
        compactTopEdgeDropUntil: 0,
        compactTopEdgeRearmRequired: false,
        compactTopEdgeDropAnimationTimer: 0,
        compactTopEdgeDropCooldownTimer: 0,
        compactTopEdgeFastMoveCount: 0
    };
    button.__nekoIdleCat1Journey = button.__nekoIdleReturnSubactionState;
    return button.__nekoIdleReturnSubactionState;
}

export function _getNekoIdleCat1Journey(button?: any) {
    return _getNekoIdleReturnSubactionState(button, _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW);
}

export function _cancelNekoIdleCat1PairMove(state?: any, options: any = {}) {
    if (!state) return;
    const activePlan = state.pairMovePlan;
    if (activePlan && activePlan.playgroundState) {
        if (activePlan.committingPosition && !activePlan.playgroundYarnBody) {
            _appendNekoIdleCat1PlaygroundMoveActivityPoint(activePlan);
        }
        if (activePlan.sourceLoadCleanup) {
            activePlan.sourceLoadCleanup();
            activePlan.sourceLoadCleanup = null;
        }
        if (activePlan.entryTimer) {
            clearTimeout(activePlan.entryTimer);
            activePlan.entryTimer = 0;
        }
    }
    if (activePlan) {
        _dispatchNekoIdleCat1MotionInputRegionState(state, false, 'cat1-pair-move-cancel', activePlan);
    }
    if (state.pairMoveTimer) {
        clearTimeout(state.pairMoveTimer);
        state.pairMoveTimer = 0;
    }
    if (state.pairMoveFrame) {
        if (typeof state.pairMoveFrame === 'function') {
            try { state.pairMoveFrame(); } catch (_: any) {}
        } else {
            window.cancelAnimationFrame(state.pairMoveFrame);
        }
        state.pairMoveFrame = 0;
    }
    state.pairMoveToken = (state.pairMoveToken || 0) + 1;
    state.pairMovePlan = null;
    if (activePlan) {
        if (activePlan.playgroundState) {
            _queueNekoCatMindSmallMoveCancelledResult(state, activePlan, options.reason || 'cat1-small-move-cancelled');
            const button = activePlan.button;
            const ownsPresentation = button &&
                (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey) === state;
            if (ownsPresentation) _setNekoIdleCat1PlaygroundMoveFacing(button, state, false);
            const playground = button && button.__nekoIdleCat1PlaygroundDropState;
            if (ownsPresentation && options.restoreArt !== false && playground && playground.active && !playground.released) {
                _syncNekoIdleReturnCurrentArt(button);
                _syncNekoIdleCat1PlaygroundCatGeometry(button);
                _startNekoIdleCat1PlaygroundPhysics(button);
            }
        } else {
            _queueNekoCatMindSmallMoveCancelledResult(state, activePlan, options.reason || 'cat1-small-move-cancelled');
        }
    }
}

export function _cancelNekoIdleReturnSubactionState(state?: any, options: any = {}) {
    if (state && state.playgroundJourney) {
        _cancelNekoIdleCat1PlaygroundJourney(state.playgroundJourney.button, state, options);
        return;
    }
    _clearNekoIdleCat1CompactTopEdgeDropTimers(state);
    _cancelNekoIdleCat1Frame(state);
    _settleNekoIdleCat1CancelledWalkActivity(state, options.reason);
    _cancelNekoIdleCat1SyncFrame(state);
    _invalidateNekoIdleCat1CompactTopEdgeSettle(state);
    _cancelNekoIdleReturnPendingWalk(state);
    _cancelNekoIdleCat1PairMove(state, { reason: options.reason });
    _resetNekoIdleCat1WalkSpeed(state);
    _resetNekoIdleCat1CompactFollowState(state);
    if (!options.preserveObservers) {
        _disconnectNekoIdleCat1Observer(state);
    }
}

export function _cancelNekoIdleCat1Journey(button?: any, options: any = {}) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state) return;
    if (state.playgroundJourney) {
        _cancelNekoIdleCat1PlaygroundJourney(button, state, options);
        return;
    }
    if (state.pairMovePlan && state.pairMovePlan.playgroundState) {
        _cancelNekoIdleCat1PairMove(state, {
            reason: options.reason,
            restoreArt: options.resetArt !== false
        });
        return;
    }
    const doorWalk = typeof window !== 'undefined' ? window.NekoDesktopWindowDoorWalk : null;
    if (doorWalk && typeof doorWalk.cancel === 'function') {
        doorWalk.cancel(button, { recover: false });
    }
    _cancelNekoIdleReturnSubactionState(state, {
        preserveObservers: options.preserveObservers === true,
        reason: options.reason
    });
    _clearNekoIdleCat1WalkApproachSide(_getNekoIdleReturnContainerFromButton(button));
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    state.substate = profile.idleSubstate;
    state.target = null;
    state.paused = false;
    state.lastStepAt = 0;
    state.facingRight = false;
    state.targetKind = '';
    state.actionSettled = false;
    _resetNekoIdleCat1WalkSpeed(state);
    _resetNekoIdleCat1WalkFinishResolution(state);
    _resetNekoIdleCat1CompactFollowState(state);
    _setNekoIdleCat1Classes(button, state);
    if (options.resetArt) {
        const art = button.querySelector('.neko-idle-return-art');
        if (art) {
            _setNekoIdleReturnArtSource(
                art,
                profile.assets.idle(button),
                profile.tier,
                { animate: false }
            );
        }
    }
}
