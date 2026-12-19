/** Plan and advance walks, paired movement and hover recovery. */

import { _getNekoCatAppearanceDurationMs } from '../../floating-controls/cat-resources';
import {
    _NEKO_CAT_IDLE_OBSERVATION_TYPES,
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_CAT_MIND_ACTION_RESULTS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE,
    _NEKO_IDLE_CAT1_WALK_FINISH_PLAY_PROBABILITY,
    _NEKO_IDLE_RETURN_TRANSITION_MS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_NONE,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import { _getNekoDesktopVirtualElementRect } from '../../floating-controls/viewport';
import { _isNekoIdleCat1StretchActionActive } from '../actions/action-state';
import {
    _cleanupNekoIdleArtTransition,
    _clearNekoIdleGifPlaybackSource,
    _clearNekoIdleHoverPlayback,
    _getNekoIdleAnimationDurationMs,
    _getNekoIdleCat1ArtSource,
    _getNekoIdleReturnCurrentArtUrl,
} from '../drag/animation';
import {
    _cancelNekoIdleCat1Journey,
    _cancelNekoIdleCat1PairMove,
    _getNekoIdleCat1Journey,
    _getNekoIdleReturnSubactionState,
    _reclampNekoIdleCat1EdgePeekToViewport,
} from '../drag/journey-state';
import {
    _cancelNekoIdleCat1Frame,
    _cancelNekoIdleReturnPendingWalk,
    _getNekoIdleReturnSubactionProfile,
    _invalidateNekoIdleCat1CompactTopEdgeSettle,
    _rememberNekoIdleCat1CompactFollowAnchor,
    _rememberNekoIdleCat1CompactFollowSurface,
    _resetNekoIdleCat1WalkFinishResolution,
    _resetNekoIdleCat1WalkSpeed,
    _setNekoIdleCat1Classes,
} from '../drag/presentation';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _getNekoIdleNowMs,
    _getNekoIdleReturnButtonFromArt,
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCat1MovementAnchored,
    _isNekoIdleCompactSurfaceDragging,
    _isNekoIdleReturnDragActionActive,
} from '../drag/return-controls';
import {
    _appendNekoIdleCat1PlaygroundMoveActivityPoint,
    _appendNekoIdleCat1WalkActivityPoint,
    _beginNekoIdleCat1PairMoveActivity,
    _beginNekoIdleCat1WalkActivity,
    _canNekoIdleCat1MoveSoloWithExpandedChat,
    _clampNekoIdleCat1MoveVector,
    _clearNekoIdleCat1PlaygroundJourneyEntry,
    _clearNekoIdleCat1PlaygroundJourneyLoad,
    _clearNekoIdleCat1WalkApproachSide,
    _completeNekoIdleCat1WalkActivity,
    _dispatchNekoIdleCat1MotionInputRegionState,
    _dispatchNekoIdleDesktopChatPairMoveBounds,
    _easeNekoIdleCat1PairMove,
    _getNekoIdleCat1PairMoveActivityFacts,
    _getNekoIdleCat1PairMoveChatTarget,
    _getNekoIdleCat1PlaygroundJourneyTargetFact,
    _getNekoIdleCat1Target,
    _getNekoIdleChatCompactSurfaceRect,
    _getNekoIdleChatMinimizedRect,
    _getNekoIdleDesktopChatMinimizedRect,
    _getNekoIdleReactChatMinimizedShell,
    _getNekoIdleRectCenterDistancePx,
    _hasNekoIdleCat1MoveVectorSpace,
    _isNekoIdleCat1PlaygroundMovePlanCurrent,
    _pickNekoIdleReturnSubactionStartDelayMs,
    _rebaseNekoIdleCat1WalkActivity,
    _resolveNekoIdleCat1FinalTargetFacing,
    _resolveNekoIdleCat1TargetFacing,
    _setNekoIdleCat1PairMoveChatPosition,
    _setNekoIdleCat1PlaygroundMoveFacing,
    _syncNekoIdleCat1PlaygroundMovementPause,
    _tryStartNekoIdleCat1DoorWalk,
} from '../idle-journey-and-presentation';
import {
    _beginNekoCatMindStateAction,
    _dispatchNekoCatIdleObservationSource,
    _isAnyNekoCatMindReturnPending,
    _isAnyNekoIdleReturnDragActionBlocking,
    _isNekoCatActionResourceAvailable,
    _isNekoCatMindTransitionActive,
    _isNekoIdleReturnPending,
    _notifyNekoCatMindRunnerAccepted,
    _notifyNekoCatMindRunnerStarted,
    _reportNekoCatMindStateActionResult,
} from '../interaction/action-events';
import {
    _getNekoIdleReturnClickAssetUrl,
    _isNekoDesktopLinuxRuntime,
    _normalizeNekoIdleReturnTier,
} from '../interaction/assets-and-sound';
import { _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt } from '../interaction/question-mark';
import { _isNekoIdleCat1IndependentActionActive } from '../interaction/runtime-gates';
import { _syncNekoIdleCat1PlaygroundCatGeometry } from '../playground/physics';
import {
    _applyNekoIdleCat1PlaygroundPairMovePosition,
    _getNekoIdleCat1PlaygroundMoveTarget,
    _getNekoIdleCat1PlaygroundPairMoveTarget,
    _getNekoIdleCat1PlaygroundYarnContext,
    _getNekoIdleCat1PlaygroundYarnTarget,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _startNekoIdleCat1PlaygroundPhysics,
} from '../playground/scene';
import {
    _cancelNekoIdleCat1PlaygroundJourney,
    _setNekoIdleCat1ActionArtForPlayback,
    _setNekoIdleCat1ContainerPosition,
    _setNekoIdleReturnArtSource,
    _syncNekoIdleReturnCurrentArt,
} from './appearance';

interface ArrivalOptions {
    onTerminal(result: string, detail?: unknown): void;
}

interface JourneyActions {
    playYarn(button: HTMLButtonElement, options: ArrivalOptions & { source: 'cat1-journey-local' }): boolean;
    stretch(button: HTMLButtonElement, options: ArrivalOptions): boolean;
    syncPlayground(button: HTMLButtonElement): void;
}

// The action runners can in turn suspend and resume a walk. Bind the three
// callbacks once during domain activation, before any listeners are installed.
let journeyActions: JourneyActions;

export function bindJourneyActions(actions: JourneyActions): void {
    journeyActions = actions;
}

export function _isNekoIdleCat1Walking(button?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    return !!(state &&
        state.profile &&
        state.substate === state.profile.walkingSubstate &&
        !state.pairMovePlan &&
        !state.pairMoveFrame);
}

export function _pauseNekoIdleCat1JourneyForGravity(button?: any) {
    if (window.NekoDesktopWindowGravity?.canWalk?.(button) !== false) return false;
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const moving = state && (state.substate === state.profile?.walkingSubstate
        || state.pairMovePlan || state.pairMoveFrame);
    if (moving || (state && (state.pendingWalkTimer || state.pendingWalkReady))) {
        _cancelNekoIdleCat1Journey(button, {
            resetArt: !!moving, preserveObservers: true, reason: 'window-gravity-moving',
        });
    }
    return true;
}

export function _getNekoIdleCat1JourneyDoorContinuation(button?: any, state?: any) {
    const ownedTarget = state && state.target;
    const ownedSurface = _getNekoIdleChatMinimizedRect();
    function ownsWalk() {
        const current = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
        return !!(current === state && state.target === ownedTarget
            && state.profile && !state.paused
            && state.substate === state.profile.walkingSubstate);
    }
    function sameSurface(left?: any, right?: any) {
        return !!(left && right
            && left.left === right.left && left.top === right.top
            && left.width === right.width && left.height === right.height);
    }
    return {
        isCurrent() {
            if (!ownsWalk()) return false;
            return sameSurface(ownedSurface, _getNekoIdleChatMinimizedRect());
        },
        canResume() {
            return ownsWalk();
        },
        recordPosition(left?: any, top?: any) {
            _appendNekoIdleCat1WalkActivityPoint(state, left, top);
        },
        rebasePosition(left?: any, top?: any) {
            _rebaseNekoIdleCat1WalkActivity(state, left, top);
        },
        resume() {
            if (ownsWalk()) _scheduleNekoIdleCat1JourneySync(button);
        }
    };
}

export function _pickNekoIdleCat1MoveVector(catRect?: any, chatRect?: any, distance?: any, minUsableDistance?: any, playgroundButton?: any, paired: any = false) {
    const attempts = 10;
    const fallbackAngles = [0, Math.PI, Math.PI / 2, -Math.PI / 2, Math.PI / 4, -Math.PI / 4, Math.PI * 3 / 4, -Math.PI * 3 / 4];
    for (let i = 0; i < attempts + fallbackAngles.length; i += 1) {
        const angle = i < attempts ? Math.random() * Math.PI * 2 : fallbackAngles[i - attempts];
        const desiredDx = Math.cos(angle) * distance;
        const desiredDy = Math.sin(angle) * distance;
        const target = playgroundButton &&
            (paired ? _getNekoIdleCat1PlaygroundPairMoveTarget : _getNekoIdleCat1PlaygroundMoveTarget)(playgroundButton, {
            left: catRect.left + desiredDx, top: catRect.top + desiredDy
        });
        const vector = playgroundButton
            ? target && { dx: target.left - catRect.left, dy: target.top - catRect.top, distance: target.distance }
            : _clampNekoIdleCat1MoveVector(catRect, chatRect, desiredDx, desiredDy);
        if (!vector) continue;
        if (vector.distance >= minUsableDistance) return vector;
    }
    return null;
}

export function _hasNekoIdleCat1PlaygroundMoveSpace(button?: any, distance?: any, minUsableDistance?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    const body = playground && playground.active && !playground.released && playground.bodies.get('cat');
    if (!body) return false;
    const yarnTarget = _getNekoIdleCat1PlaygroundYarnTarget(button);
    const paired = yarnTarget && yarnTarget.distance <= _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW.target.exitDistancePx;
    return [-1, 1].some((direction?: any) => {
        const target = (paired ? _getNekoIdleCat1PlaygroundPairMoveTarget : _getNekoIdleCat1PlaygroundMoveTarget)(button, {
            left: body.x + direction * distance, top: body.y
        });
        return !!(target && target.distance >= minUsableDistance);
    });
}

export function _getNekoIdleCat1PairMovePlan(button?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const config = profile.pairMove || {};
    const container = _getNekoIdleReturnContainerFromButton(button);
    const playgroundState = button && button.__nekoIdleCat1PlaygroundDropState;
    const playground = playgroundState && playgroundState.active && !playgroundState.released
        ? playgroundState : null;
    const body = playground && playground.bodies.get('cat');
    if (playground && (!body || _isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'small-move'))) return null;
    const chatTarget = playground ? null : _getNekoIdleCat1PairMoveChatTarget();
    if (chatTarget && chatTarget.mode === 'desktop' && _isNekoDesktopLinuxRuntime()) return null;
    const canMoveSolo = playground ? true : chatTarget ? false : _canNekoIdleCat1MoveSoloWithExpandedChat();
    if (!container || (!chatTarget && !canMoveSolo)) return null;
    if (container.getAttribute('data-dragging') === 'true') return null;
    if (_isNekoIdleReturnDragActionActive(button)) return null;
    const catRect = playground
        ? { left: body.x, top: body.y, width: body.width, height: body.height }
        : _getNekoDesktopVirtualElementRect(container);
    const chatRect = chatTarget ? chatTarget.rect : null;
    if (!catRect || catRect.width <= 0 || catRect.height <= 0) {
        return null;
    }
    if (chatTarget) {
        if (!chatRect || chatRect.width <= 0 || chatRect.height <= 0) return null;
        const target = _getNekoIdleCat1Target(container, chatRect, {
            compactTopEdgeBlocked: !!(state && state.compactTopEdgeRearmRequired)
        });
        if (!target || target.distance > profile.target.exitDistancePx) return null;
    }

    const minDistance = Math.max(1, Number(config.minDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX);
    const maxDistance = Math.max(minDistance, Number(config.maxDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX);
    const minUsableDistance = Math.max(1, Number(config.minUsableDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX);
    const desiredDistance = minDistance + Math.random() * (maxDistance - minDistance);
    const yarnTarget = playground && _getNekoIdleCat1PlaygroundYarnTarget(button);
    const playgroundYarn = yarnTarget && yarnTarget.distance <= profile.target.exitDistancePx ? yarnTarget.yarnBody : null;
    const moveVector = _pickNekoIdleCat1MoveVector(
        catRect, chatTarget ? chatRect : null, desiredDistance, minUsableDistance,
        playground ? button : null, !!playgroundYarn
    );
    if (!moveVector) return null;
    const speed = Math.max(1, Number(config.speedPxPerSec) || _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC);
    const minDuration = Math.max(1, Number(config.minDurationMs) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS);
    const maxDuration = Math.max(minDuration, Number(config.maxDurationMs) || _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS);
    const durationMs = Math.max(minDuration, Math.min(maxDuration, Math.round(moveVector.distance / speed * 1000)));
    const plan: any = {
        chatMode: chatTarget ? chatTarget.mode : 'solo',
        shell: chatTarget ? chatTarget.shell : null,
        container: container,
        catStartLeft: catRect.left,
        catStartTop: catRect.top,
        chatStartLeft: chatTarget && chatTarget.localRect ? chatTarget.localRect.left : (chatRect ? chatRect.left : null),
        chatStartTop: chatTarget && chatTarget.localRect ? chatTarget.localRect.top : (chatRect ? chatRect.top : null),
        chatStartScreenLeft: chatTarget && chatTarget.screenRect ? chatTarget.screenRect.left : null,
        chatStartScreenTop: chatTarget && chatTarget.screenRect ? chatTarget.screenRect.top : null,
        chatWidth: chatRect ? chatRect.width : null,
        chatHeight: chatRect ? chatRect.height : null,
        dx: moveVector.dx,
        dy: moveVector.dy,
        durationMs: durationMs
    };
    if (playground) {
        Object.assign(plan, {
            button,
            playgroundState: playground,
            playgroundToken: playground.token,
            playgroundBody: body,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            pauseStartedAt: null,
            pausedDurationMs: 0,
            playbackStarted: false,
            committingPosition: false
        });
        if (playgroundYarn) {
            plan.chatMode = 'playground';
            plan.playgroundYarnBody = playgroundYarn;
            plan.yarnStartLeft = playgroundYarn.x;
            plan.yarnStartTop = playgroundYarn.y;
        }
    }
    return plan;
}

export function _syncNekoIdleCat1PlaygroundSmallMove(button?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const plan = state && state.pairMovePlan;
    if (!plan || !plan.playgroundState) return false;
    const playground = plan.playgroundState;
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan) || state.paused || tier !== _NEKO_IDLE_TIER_CAT1 ||
        _isNekoIdleReturnDragActionActive(button) ||
        _isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'small-move', {
            allowPending: true, allowOwnedMovement: true
        }) || (playground.pointerBodyId !== 'cat' &&
            window.NekoDesktopWindowGravity?.canWalk?.(button) === false)) {
        const reason = playground.released ? playground.releaseReason || 'playground-exit'
            : tier !== _NEKO_IDLE_TIER_CAT1 ? 'tier-change'
            : playground.draggingBodyId === 'cat' || _isNekoIdleReturnDragActionActive(button)
                ? 'return-ball-drag-active'
                : _isNekoIdleReturnPending(button) ? 'return-pending' : 'playground-small-move-unavailable';
        _cancelNekoIdleCat1PairMove(state, { reason });
        return false;
    }
    if (plan.playbackStarted && !plan.committingPosition && Math.hypot(
        plan.playgroundBody.x - plan.catStartLeft - plan.activityLastOffsetX,
        plan.playgroundBody.y - plan.catStartTop - plan.activityLastOffsetY
    ) > 0.5) {
        // A window or collision moved the body; retain only committed walk facts.
        _cancelNekoIdleCat1PairMove(state, { reason: 'playground-small-move-external-motion' });
        return false;
    }
    if (plan.playgroundYarnBody) {
        const yarn = plan.playgroundYarnBody;
        const held = playground.pointerBodyId === 'cat' || playground.pointerBodyId === yarn.id;
        const target = held
            ? _getNekoIdleCat1PlaygroundYarnContext(button, { allowPending: true, allowOwnedMovement: true })
            : _getNekoIdleCat1PlaygroundPairMoveTarget(button, {
                left: plan.playgroundBody.x, top: plan.playgroundBody.y
            }, { allowOwnedMovement: true });
        if (!target || target.yarnBody !== yarn || (plan.playbackStarted && !plan.committingPosition && Math.hypot(
            yarn.x - plan.yarnStartLeft - plan.activityLastOffsetX,
            yarn.y - plan.yarnStartTop - plan.activityLastOffsetY
        ) > 0.5)) {
            _cancelNekoIdleCat1PairMove(state, { reason: 'playground-pair-move-yarn-unavailable' });
            return false;
        }
    }
    _syncNekoIdleCat1PlaygroundMovementPause(plan, playground.pointerBodyId === 'cat' ||
        !!(plan.playgroundYarnBody && playground.pointerBodyId === plan.playgroundYarnBody.id));
    return true;
}

export function _continueNekoIdleCat1PlaygroundSmallMove(button?: any, state?: any, plan?: any) {
    if (!state || state.pairMovePlan !== plan) return false;
    const currentState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (currentState !== state) {
        _cancelNekoIdleCat1PairMove(state, { reason: 'tier-change', restoreArt: false });
        return false;
    }
    return _syncNekoIdleCat1PlaygroundSmallMove(button);
}

export function _applyNekoIdleCat1PairMovePlan(plan?: any, progress?: any) {
    if (!plan || !plan.container) return;
    const eased = _easeNekoIdleCat1PairMove(progress);
    const offsetX = plan.dx * eased;
    const offsetY = plan.dy * eased;
    if (plan.playgroundState) {
        if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(plan.button, plan)) return false;
        plan.committingPosition = true;
        const applied = plan.playgroundYarnBody
            ? _applyNekoIdleCat1PlaygroundPairMovePosition(plan.button, plan,
                plan.catStartLeft + offsetX, plan.catStartTop + offsetY)
            : _setNekoIdleCat1ContainerPosition(plan.container,
                plan.catStartLeft + offsetX, plan.catStartTop + offsetY);
        plan.committingPosition = false;
        if (applied !== true) return false;
        _appendNekoIdleCat1PlaygroundMoveActivityPoint(plan);
        return Math.hypot(
            plan.playgroundBody.x - (plan.catStartLeft + offsetX),
            plan.playgroundBody.y - (plan.catStartTop + offsetY)
        ) <= 0.5;
    }
    if (Number.isFinite(Number(plan.activityLastOffsetX)) &&
        Number.isFinite(Number(plan.activityLastOffsetY))) {
        const previousOffsetX = Number(plan.activityLastOffsetX);
        const previousOffsetY = Number(plan.activityLastOffsetY);
        plan.activityPathDistancePx = Math.max(0, Number(plan.activityPathDistancePx) || 0) +
            Math.hypot(offsetX - previousOffsetX, offsetY - previousOffsetY);
    }
    plan.activityLastOffsetX = offsetX;
    plan.activityLastOffsetY = offsetY;
    _setNekoIdleCat1ContainerPosition(plan.container, plan.catStartLeft + offsetX, plan.catStartTop + offsetY);
    if (plan.chatMode === 'desktop') {
        _dispatchNekoIdleDesktopChatPairMoveBounds({
            left: plan.chatStartScreenLeft + offsetX,
            top: plan.chatStartScreenTop + offsetY,
            width: plan.chatWidth,
            height: plan.chatHeight
        }, {
            force: progress >= 1
        });
    } else if (plan.chatMode === 'dom') {
        _setNekoIdleCat1PairMoveChatPosition(plan.shell, plan.chatStartLeft + offsetX, plan.chatStartTop + offsetY);
    }
}

export function _continueNekoIdleCat1PlaygroundJourney(button?: any, state?: any, context?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    const current = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!context || state.playgroundJourney !== context) return null;
    const held = state.paused || playground?.pointerBodyId === 'cat' ||
        playground?.pointerBodyId === context.yarnBody.id;
    const art = button && button.querySelector('.neko-idle-return-art');
    const hoverPaused = !!(state.paused && art?.__nekoIdleHoverSrc && art.__nekoIdleHoverPausedJourney);
    const target = current === state && playground === context.playgroundState &&
        playground.active && !playground.released && playground.token === context.playgroundToken &&
        playground.bodies.get('cat') === context.catBody && playground.bodies.get(context.yarnBody.id) === context.yarnBody &&
        _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1 &&
        !_isNekoIdleReturnDragActionActive(button) &&
        (held ? _getNekoIdleCat1PlaygroundYarnContext(button, {
            allowPending: true, allowOwnedMovement: true, allowOwnedHoverTransition: hoverPaused
        })
            : _getNekoIdleCat1PlaygroundYarnTarget(button, { allowOwnedMovement: true }));
    const expectedTop = hoverPaused
        ? context.lastFoot - context.catBody.height * (1 - (context.catBody.visibleInsetRatios?.bottom || 0))
        : context.lastTop;
    if (!target || target.yarnBody !== context.yarnBody || (context.playbackStarted && !context.committingPosition &&
        Math.hypot(context.catBody.x - context.lastLeft, context.catBody.y - expectedTop) > 0.5)) {
        _cancelNekoIdleCat1PlaygroundJourney(button, state, { reason: 'playground-journey-unavailable' });
        return null;
    }
    _syncNekoIdleCat1PlaygroundMovementPause(state.walkActivity, held);
    return held ? { ...state.target, ...target } : target;
}

export function _applyNekoIdleCat1PlaygroundWalkPosition(button?: any, state?: any, context?: any, left?: any, top?: any) {
    if (!_continueNekoIdleCat1PlaygroundJourney(button, state, context)) return false;
    context.committingPosition = true;
    const applied = _setNekoIdleCat1ContainerPosition(_getNekoIdleReturnContainerFromButton(button), left, top);
    context.committingPosition = false;
    if (state.playgroundJourney !== context) return false;
    context.lastLeft = context.catBody.x;
    context.lastTop = context.catBody.y;
    context.lastFoot = context.catBody.y + context.catBody.height * (1 - (context.catBody.visibleInsetRatios?.bottom || 0));
    _appendNekoIdleCat1WalkActivityPoint(state, context.lastLeft, context.lastTop);
    if (applied !== true || Math.hypot(context.lastLeft - left, context.lastTop - top) > 0.5) {
        _cancelNekoIdleCat1PlaygroundJourney(button, state, { reason: 'playground-journey-position-rejected' });
        return false;
    }
    return !!_continueNekoIdleCat1PlaygroundJourney(button, state, context);
}

export function _syncNekoIdleCat1PlaygroundJourney(button?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!playground || !playground.active) return;
    let state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1) {
        if (state?.playgroundJourney) _cancelNekoIdleCat1PlaygroundJourney(button, state, { reason: 'tier-change' });
        if (state) state.playgroundJourneyBlockedTarget = null;
        return;
    }
    const context = state && state.playgroundJourney;
    if (context) {
        const target = _continueNekoIdleCat1PlaygroundJourney(button, state, context);
        if (!target) return;
        state.target = target;
        if (state.paused || context.loading) return;
        if (state.substate === state.profile.walkingSubstate) {
            if (!context.playbackStarted) {
                _startNekoIdleCat1Walk(button, target);
                return;
            }
            if (context.playbackStarted && !state.frame) {
                const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                const stepWalk = (next?: any) => _stepNekoIdleCat1Walk(button, next, context);
                state.frame = (pacing && typeof pacing.requestPacedFrame === 'function')
                    ? pacing.requestPacedFrame(stepWalk)
                    : window.requestAnimationFrame(stepWalk);
            }
            return;
        }
        _scheduleNekoIdleCat1WalkStart(button, target);
        return;
    }
    if (playground.released || (state && (state.pairMovePlan || state.pairMoveFrame)) ||
        _isNekoIdleCat1IndependentActionActive(button, 'journey') ||
        _isNekoIdleCompactSurfaceDragging()) return;
    const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
    if (!target) return;
    if (state?.playgroundJourneyBlockedTarget) {
        const previous = state.playgroundJourneyBlockedTarget;
        const next: any = _getNekoIdleCat1PlaygroundJourneyTargetFact(target);
        if (Object.keys(next).every((key: any) => previous[key] === next[key])) return;
        state.playgroundJourneyBlockedTarget = null;
    }
    const art = button.querySelector('.neko-idle-return-art');
    if (!art || art.__nekoIdleHoverSrc) return;
    const centerDistance = Math.hypot(
        target.catBody.x + target.catBody.width / 2 - target.yarnBody.x - target.yarnBody.width / 2,
        target.catBody.y + target.catBody.height / 2 - target.yarnBody.y - target.yarnBody.height / 2
    );
    if (centerDistance < _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW.target.enterDistancePx) return;
    state = _getNekoIdleCat1Journey(button);
    state.playgroundJourney = Object.assign({ button, loading: false, playbackStarted: false,
        entryTimer: 0, sourceLoadCleanup: null, committingPosition: false }, target);
    state.target = target;
    state.targetKind = target.kind;
    state.actionSettled = false;
    _scheduleNekoIdleCat1WalkStart(button, target);
}

export function _setNekoIdleCat1Substate(button?: any, substate?: any, options: any = {}) {
    const state = _getNekoIdleCat1Journey(button);
    if (!state) return;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    if (substate === profile.walkingSubstate) {
        _cancelNekoIdleReturnPendingWalk(state);
        state.actionSettled = false;
    }
    state.substate = substate;
    if (Object.prototype.hasOwnProperty.call(options, 'facingRight')) {
        state.facingRight = !!options.facingRight;
    }
    _setNekoIdleCat1Classes(button, state);
    if (state.paused) return;
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(
            art,
            _getNekoIdleCat1ArtSource(button),
            profile.tier,
            { animate: options.animate !== false }
        );
    }
}

export function _completeNekoIdleCat1JourneyStretch(button?: any, targetKind?: any, result?: any, detail: any = {}) {
    if (result !== _NEKO_CAT_MIND_ACTION_RESULTS.DONE) return;
    const state = _getNekoIdleCat1Journey(button);
    if (!state) return;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    state.actionSettled = true;
    _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_STRETCH_DONE_NEAR_CHAT, {
        source: 'cat1-journey',
        tier: profile.tier,
        reason: 'stretch-settled',
        activityId: detail.activityId,
        targetKind: targetKind || ''
    });

    if ((_getNekoIdleChatMinimizedRect() || _getNekoIdleChatCompactSurfaceRect())) {
        _scheduleNekoIdleCat1JourneySync(button);
    }

    setTimeout(() => {
        const latestState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!latestState ||
            latestState.substate !== profile.idleSubstate ||
            !latestState.actionSettled) {
            return;
        }
        latestState.facingRight = false;
        _setNekoIdleCat1Classes(button, latestState);
        if (latestState.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) {
            _cancelNekoIdleCat1PairMove(latestState);
        }
    }, _NEKO_IDLE_RETURN_TRANSITION_MS);
}

export function _finishNekoIdleCat1Walk(button?: any) {
    const state = _getNekoIdleCat1Journey(button);
    if (!state) return;
    if (_isNekoIdleCat1StretchActionActive(button)) return;
    const playgroundApproach = state.playgroundJourney;
    if (playgroundApproach && !_continueNekoIdleCat1PlaygroundJourney(button, state, playgroundApproach)) return;
    const targetKind = state.targetKind || (state.target && state.target.kind) || '';
    // A delayed frame / observer sync can arrive after this approach has
    // already resolved. Do not re-roll the local probability or run the
    // opposite tail; a later walk start is the only reset point.
    if (targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE && state.walkFinishResolution) {
        return;
    }
    const walkActivityFacts = typeof _completeNekoIdleCat1WalkActivity === 'function'
        ? _completeNekoIdleCat1WalkActivity(state)
        : null;
    if (playgroundApproach) _clearNekoIdleCat1PlaygroundJourneyEntry(state);
    _cancelNekoIdleCat1Frame(state);
    _clearNekoIdleCat1WalkApproachSide(_getNekoIdleReturnContainerFromButton(button));
    _dispatchNekoIdleCat1MotionInputRegionState(state, false, 'cat1-walk-finish');
    state.target = null;
    state.lastStepAt = 0;
    state.actionSettled = false;
    _resetNekoIdleCat1WalkSpeed(state);
    if (targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE) {
        const walkFinishResolution = Math.random() < _NEKO_IDLE_CAT1_WALK_FINISH_PLAY_PROBABILITY
            ? 'play'
            : 'stretch';
        state.walkFinishResolution = walkFinishResolution;
        _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_WALK_DONE_NEAR_CHAT, Object.assign({
            tier: _NEKO_IDLE_TIER_CAT1,
            source: 'cat1-walk-finish',
            timestamp: Date.now()
        }, walkActivityFacts || {}));
        if (playgroundApproach && ((button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey) !== state ||
            state.playgroundJourney || state.pairMovePlan ||
            button.__nekoIdleCat1PlaygroundDropState !== playgroundApproach.playgroundState ||
            playgroundApproach.playgroundState.token !== playgroundApproach.playgroundToken ||
            !playgroundApproach.playgroundState.active || playgroundApproach.playgroundState.released)) return;
        const localPlayStarted = walkFinishResolution === 'play' && journeyActions.playYarn(button, {
            source: 'cat1-journey-local',
            onTerminal(result?: any, detail: any = {}) {
                const type = result === _NEKO_CAT_MIND_ACTION_RESULTS.DONE
                    ? _NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_LOCAL_PLAY_DONE
                    : _NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_LOCAL_PLAY_CANCELLED;
                _dispatchNekoCatIdleObservationSource(type, {
                    tier: _NEKO_IDLE_TIER_CAT1,
                    source: 'cat1-journey-local',
                    activityId: detail.activityId,
                    playbackProgress: detail.playbackProgress,
                    timestamp: Date.now(),
                    reason: detail.reason || result
                });
            }
        });
        if (localPlayStarted) {
            state.substate = state.profile.idleSubstate;
            state.targetKind = targetKind;
            state.actionSettled = true;
            _setNekoIdleCat1Classes(button, state);
            return;
        }
        // The visual runner can still reject because the local presentation
        // changed meanwhile. Resolve that same approach deterministically to
        // stretch instead of retrying the random branch on a later callback.
        state.walkFinishResolution = 'stretch';
    }
    state.substate = state.profile.idleSubstate;
    state.targetKind = targetKind;
    state.actionSettled = true;
    _setNekoIdleCat1Classes(button, state);
    const localStretchStarted = journeyActions.stretch(button, {
        onTerminal(result?: any, detail?: any) {
            _completeNekoIdleCat1JourneyStretch(button, targetKind, result, detail);
        }
    });
    if (localStretchStarted) return;
    _scheduleNekoIdleCat1JourneySync(button);
}

export function _finishNekoIdleCat1CompactTopEdgeWalk(button?: any) {
    const state = _getNekoIdleCat1Journey(button);
    if (!state) return;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const settledSurfaceRect = _getNekoIdleChatCompactSurfaceRect();
    const settledTarget = state.target;
    const walkActivityFacts = typeof _completeNekoIdleCat1WalkActivity === 'function'
        ? _completeNekoIdleCat1WalkActivity(state)
        : null;
    _cancelNekoIdleCat1Frame(state);
    _dispatchNekoIdleCat1MotionInputRegionState(state, false, 'cat1-compact-top-edge-walk-finish');
    _invalidateNekoIdleCat1CompactTopEdgeSettle(state);
    _cancelNekoIdleReturnPendingWalk(state);
    _cancelNekoIdleCat1PairMove(state);
    const compactSettleToken = state.compactTopEdgeSettleToken || 0;
    state.substate = profile.idleSubstate;
    state.target = null;
    state.lastStepAt = 0;
    state.targetKind = _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE;
    state.actionSettled = true;
    state.compactTopEdgeRearmRequired = false;
    _resetNekoIdleCat1WalkSpeed(state);
    _rememberNekoIdleCat1CompactFollowAnchor(state, settledSurfaceRect, settledTarget);
    _rememberNekoIdleCat1CompactFollowSurface(state, settledSurfaceRect, _getNekoIdleNowMs());
    _setNekoIdleCat1Classes(button, state);
    _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_COMPACT_TOP_EDGE_DONE, Object.assign({
        source: 'cat1-journey',
        tier: _NEKO_IDLE_TIER_CAT1,
        reason: 'compact-top-edge-walk-finish',
        targetKind: state.targetKind
    }, walkActivityFacts || {}));

    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(
            art,
            profile.assets.idle(button),
            profile.tier,
            { animate: true, idlePose: true }
        );
    }
    setTimeout(() => {
        const latestState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!latestState ||
            latestState.compactTopEdgeSettleToken !== compactSettleToken ||
            latestState.substate !== profile.idleSubstate ||
            latestState.targetKind !== _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE ||
            !latestState.actionSettled) {
            return;
        }
        latestState.facingRight = false;
        _setNekoIdleCat1Classes(button, latestState);
        _cancelNekoIdleCat1PairMove(latestState);
    }, _NEKO_IDLE_RETURN_TRANSITION_MS);
}

export function _updateNekoIdleCat1WalkSpeedRate(button?: any, state?: any, distance?: any) {
    if (!state) return 1;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const targetConfig = profile.target || {};
    const maxRate = Math.max(1, Number(targetConfig.maxSpeedRate) || 1);
    const previousDistance = Number(state.walkPreviousDistance) || 0;
    const currentDistance = Math.max(0, Number(distance) || 0);
    const threshold = Math.max(0, Number(targetConfig.distanceIncreaseThresholdPx) || 0);
    const growthForMaxRate = Math.max(1, Number(targetConfig.distanceGrowthForMaxRatePx) || 1);

    if (previousDistance > 0) {
        if (currentDistance > previousDistance + threshold) {
            // 落后了（毛球被移远）：累计落后量，提升追赶倍率
            state.walkDistanceGrowthPx = Math.max(
                0,
                (Number(state.walkDistanceGrowthPx) || 0) + (currentDistance - previousDistance)
            );
        } else if (currentDistance < previousDistance) {
            // 正在收敛：回落累计落后量，避免一次瞬时变远把倍率永久钉死在 maxRate
            state.walkDistanceGrowthPx = Math.max(
                0,
                (Number(state.walkDistanceGrowthPx) || 0) - (previousDistance - currentDistance)
            );
        }
        const progress = Math.min(1, (Number(state.walkDistanceGrowthPx) || 0) / growthForMaxRate);
        const nextRate = Math.min(maxRate, 1 + (maxRate - 1) * progress);
        if (nextRate !== state.walkSpeedRate) {
            state.walkSpeedRate = nextRate;
            _setNekoIdleCat1Classes(button, state);
        }
    }

    state.walkPreviousDistance = currentDistance;
    return Math.max(1, Number(state.walkSpeedRate) || 1);
}

export function _stepNekoIdleCat1Walk(button?: any, timestamp?: any, ..._extraArgs: any[]) {
    const ownedPlaygroundWalk = arguments[2] || null;
    const currentState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if ((ownedPlaygroundWalk || currentState?.playgroundJourney) &&
        currentState?.playgroundJourney !== ownedPlaygroundWalk) return;
    if (!currentState?.playgroundJourney && _pauseNekoIdleCat1JourneyForGravity(button)) return;
    const state = _getNekoIdleCat1Journey(button);
    const playgroundWalk = state && state.playgroundJourney;
    const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!state || !container || state.paused || state.substate !== profile.walkingSubstate) {
        if (state) state.frame = 0;
        return;
    }
    if (playgroundWalk && !_continueNekoIdleCat1PlaygroundJourney(button, state, playgroundWalk)) return;
    if (playgroundWalk && (playgroundWalk.playgroundState.pointerBodyId === 'cat' ||
        playgroundWalk.playgroundState.pointerBodyId === playgroundWalk.yarnBody.id)) {
        state.lastStepAt = timestamp;
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        const stepWalk = (next?: any) => _stepNekoIdleCat1Walk(button, next, playgroundWalk);
        state.frame = (pacing && typeof pacing.requestPacedFrame === 'function')
            ? pacing.requestPacedFrame(stepWalk)
            : window.requestAnimationFrame(stepWalk);
        return;
    }

    const chatRect = _getNekoIdleChatMinimizedRect();
    const rawCompactAnchorRatio = state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE
        ? state.compactFollowAnchorRatio
        : null;
    const compactAnchorRatio = rawCompactAnchorRatio === null || rawCompactAnchorRatio === undefined
        ? NaN
        : Number(rawCompactAnchorRatio);
    const target = playgroundWalk ? _continueNekoIdleCat1PlaygroundJourney(button, state, playgroundWalk)
        : _getNekoIdleCat1Target(container, chatRect, {
        anchorRatio: Number.isFinite(compactAnchorRatio) ? compactAnchorRatio : null,
        compactTopEdgeBlocked: !!state.compactTopEdgeRearmRequired
    });
    if (!target) {
        _cancelNekoIdleCat1Journey(button, { resetArt: true, preserveObservers: true });
        return;
    }

    state.target = target;
    state.targetKind = target.kind || '';
    const rect = playgroundWalk
        ? { left: playgroundWalk.catBody.x, top: playgroundWalk.catBody.y,
            width: playgroundWalk.catBody.width, height: playgroundWalk.catBody.height }
        : _getNekoDesktopVirtualElementRect(container);
    if (!rect) {
        _cancelNekoIdleCat1Journey(button, { resetArt: true, preserveObservers: true });
        return;
    }
    state.facingRight = _resolveNekoIdleCat1TargetFacing(rect, target);
    if (playgroundWalk) _setNekoIdleCat1PlaygroundMoveFacing(button, state, state.facingRight);
    else _setNekoIdleCat1Classes(button, state);
    if (!playgroundWalk && _tryStartNekoIdleCat1DoorWalk(
        button,
        target,
        _getNekoIdleCat1JourneyDoorContinuation(button, state)
    )) {
        if (state.frame) {
            if (typeof state.frame === 'function') {
                try { state.frame(); } catch (_: any) {}
            } else {
                window.cancelAnimationFrame(state.frame);
            }
        }
        state.frame = 0;
        return;
    }
    const speedRate = _updateNekoIdleCat1WalkSpeedRate(button, state, target.distance);
    if (target.distance <= profile.target.exitDistancePx) {
        if (playgroundWalk) {
            if (!_applyNekoIdleCat1PlaygroundWalkPosition(button, state, playgroundWalk, target.left, target.top)) return;
            state.facingRight = _resolveNekoIdleCat1FinalTargetFacing(target);
            _finishNekoIdleCat1Walk(button);
            return;
        }
        _appendNekoIdleCat1WalkActivityPoint(state, target.left, target.top);
        _setNekoIdleCat1ContainerPosition(container, target.left, target.top);
        if (_pauseNekoIdleCat1JourneyForGravity(button)) return;
        if (target.kind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) {
            _finishNekoIdleCat1CompactTopEdgeWalk(button);
        } else {
            state.facingRight = _resolveNekoIdleCat1FinalTargetFacing(target);
            _finishNekoIdleCat1Walk(button);
        }
        return;
    }

    const lastStepAt = state.lastStepAt || timestamp;
    const elapsedMs = Math.max(
        profile.target.minStepMs,
        Math.min(timestamp - lastStepAt, profile.target.maxStepMs)
    );
    state.lastStepAt = timestamp;
    const stepDistance = (profile.target.speedPxPerSec * speedRate * elapsedMs) / 1000;
    const ratio = target.distance > 0 ? Math.min(1, stepDistance / target.distance) : 1;
    const nextLeft = rect.left + (target.left - rect.left) * ratio;
    const nextTop = rect.top + (target.top - rect.top) * ratio;
    if (playgroundWalk) {
        if (!_applyNekoIdleCat1PlaygroundWalkPosition(button, state, playgroundWalk, nextLeft, nextTop)) return;
    } else {
        _appendNekoIdleCat1WalkActivityPoint(state, nextLeft, nextTop);
        _setNekoIdleCat1ContainerPosition(container, nextLeft, nextTop);
    }
    // A wall collision can synchronously interrupt this walk through gravity's
    // state event. Do not re-arm the cancelled frame after returning from it.
    if (!playgroundWalk && _pauseNekoIdleCat1JourneyForGravity(button)) return;

    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const stepNextWalk = (nextTimestamp?: any) => {
        _stepNekoIdleCat1Walk(button, nextTimestamp, playgroundWalk);
    };
    state.frame = (pacing && typeof pacing.requestPacedFrame === 'function')
        ? pacing.requestPacedFrame(stepNextWalk)
        : window.requestAnimationFrame(stepNextWalk);
}

export function _startNekoIdleCat1Walk(button?: any, target?: any) {
    const currentState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!currentState?.playgroundJourney && _pauseNekoIdleCat1JourneyForGravity(button)) return;
    const state = _getNekoIdleCat1Journey(button);
    if (!state) return;
    const playgroundWalk = state.playgroundJourney;
    if (playgroundWalk) {
        if (!_continueNekoIdleCat1PlaygroundJourney(button, state, playgroundWalk) || playgroundWalk.loading ||
            playgroundWalk.playbackStarted) return;
        const art = button.querySelector('.neko-idle-return-art');
        if (!art) {
            _cancelNekoIdleCat1PlaygroundJourney(button, state, { reason: 'playground-journey-art-missing' });
            return;
        }
        state.substate = state.profile.walkingSubstate;
        state.lastStepAt = 0;
        state.facingRight = _resolveNekoIdleCat1TargetFacing({ left: playgroundWalk.catBody.x }, target);
        _resetNekoIdleCat1WalkSpeed(state);
        _resetNekoIdleCat1WalkFinishResolution(state);
        state.walkPreviousDistance = target.distance;
        _cancelNekoIdleReturnPendingWalk(state);
        playgroundWalk.loading = true;
        playgroundWalk.entryPlaybackToken = state.playgroundWalkEntryPlaybackToken || 0;
        state.playgroundWalkEntryPlaybackToken = (playgroundWalk.entryPlaybackToken % 2) + 1;
        _setNekoIdleCat1Classes(button, state);
        _setNekoIdleCat1ActionArtForPlayback(art, state.profile.assets.walking(), playgroundWalk, {
            animate: false,
            canContinue: () => !!_continueNekoIdleCat1PlaygroundJourney(button, state, playgroundWalk),
            onError: () => _cancelNekoIdleCat1PlaygroundJourney(button, state, { reason: 'playground-journey-art-failed' }),
            onReady: function startPlayback() {
                if (!_continueNekoIdleCat1PlaygroundJourney(button, state, playgroundWalk)) return;
                if (playgroundWalk.playgroundState.pointerBodyId === 'cat' ||
                    playgroundWalk.playgroundState.pointerBodyId === playgroundWalk.yarnBody.id) {
                    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                    const waitPlayback = () => {
                        if (!_continueNekoIdleCat1PlaygroundJourney(button, state, playgroundWalk)) return;
                        state.frame = 0;
                        startPlayback();
                    };
                    state.frame = (pacing && typeof pacing.requestPacedFrame === 'function')
                        ? pacing.requestPacedFrame(waitPlayback)
                        : window.requestAnimationFrame(waitPlayback);
                    return;
                }
                _syncNekoIdleCat1PlaygroundCatGeometry(button);
                if (!_continueNekoIdleCat1PlaygroundJourney(button, state, playgroundWalk)) return;
                playgroundWalk.loading = false;
                playgroundWalk.playbackStarted = true;
                playgroundWalk.lastLeft = playgroundWalk.catBody.x;
                playgroundWalk.lastTop = playgroundWalk.catBody.y;
                playgroundWalk.lastFoot = playgroundWalk.catBody.y + playgroundWalk.catBody.height *
                    (1 - (playgroundWalk.catBody.visibleInsetRatios?.bottom || 0));
                _beginNekoIdleCat1WalkActivity(state, { left: playgroundWalk.lastLeft, top: playgroundWalk.lastTop });
                _startNekoIdleCat1PlaygroundPhysics(button);
                const startPacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                const stepWalk = (next?: any) => _stepNekoIdleCat1Walk(button, next, playgroundWalk);
                state.frame = (startPacing && typeof startPacing.requestPacedFrame === 'function')
                    ? startPacing.requestPacedFrame(stepWalk)
                    : window.requestAnimationFrame(stepWalk);
            }
        });
        return;
    }
    if (_isNekoIdleCat1MovementAnchored(button)) {
        _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
        return;
    }
    if (_isNekoIdleReturnDragActionActive(button)) return;
    if (_isNekoIdleCat1IndependentActionActive(button)) return;
    const walkContainer = _getNekoIdleReturnContainerFromButton(button);
    const walkDragging = walkContainer && walkContainer.getAttribute('data-dragging');
    if (walkDragging && walkDragging !== 'false') return;
    const profile = state.profile;
    const currentRect = _getNekoDesktopVirtualElementRect(walkContainer);
    if (!currentRect) {
        _cancelNekoIdleCat1Journey(button, { resetArt: true, preserveObservers: true });
        return;
    }
    state.target = target;
    state.targetKind = target && target.kind ? target.kind : '';
    state.facingRight = _resolveNekoIdleCat1TargetFacing(currentRect, target);
    if (state.substate !== profile.walkingSubstate) {
        _beginNekoIdleCat1WalkActivity(state, currentRect);
        state.lastStepAt = 0;
        _resetNekoIdleCat1WalkSpeed(state);
        _resetNekoIdleCat1WalkFinishResolution(state);
        state.walkPreviousDistance = Math.max(0, Number(target && target.distance) || 0);
        _setNekoIdleCat1Substate(button, profile.walkingSubstate, { animate: false, facingRight: state.facingRight });
    } else {
        _setNekoIdleCat1Classes(button, state);
    }
    _dispatchNekoIdleCat1MotionInputRegionState(state, true, 'cat1-walk-start');
    if (!state.frame && !state.paused) {
        const timestamp = (typeof performance !== 'undefined' && typeof performance.now === 'function')
            ? performance.now()
            : Date.now();
        _stepNekoIdleCat1Walk(button, timestamp);
    }
}

export function _scheduleNekoIdleCat1WalkStart(button?: any, target?: any) {
    const currentState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!currentState?.playgroundJourney && _pauseNekoIdleCat1JourneyForGravity(button)) return;
    const state = _getNekoIdleCat1Journey(button);
    const playgroundWalk = state && state.playgroundJourney;
    if (!state || state.paused) return;
    if (_isNekoIdleCat1IndependentActionActive(button, playgroundWalk ? 'journey' : undefined,
        playgroundWalk ? { allowOwnedMovement: true } : {})) return;
    if (_isNekoIdleCat1MovementAnchored(button)) {
        _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
        return;
    }
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    _cancelNekoIdleCat1PairMove(state);
    if (state.substate === profile.walkingSubstate) {
        _startNekoIdleCat1Walk(button, target);
        return;
    }

    state.target = target;
    state.targetKind = target && target.kind ? target.kind : '';
    const container = _getNekoIdleReturnContainerFromButton(button);
    const rect = _getNekoDesktopVirtualElementRect(container);
    state.facingRight = _resolveNekoIdleCat1TargetFacing(rect, target);
    _setNekoIdleCat1Classes(button, state);
    const art = button.querySelector('.neko-idle-return-art');
    if (art && art.__nekoIdleHoverSrc) {
        state.pendingWalkReady = true;
        state.pendingWalkDelayMs = 0;
        if (!art.__nekoIdleHoverTimer) {
            _finishNekoIdleHoverArtAfterPlayback(art, profile.tier);
        }
        return;
    }
    if (state.pendingWalkReady) {
        state.pendingWalkReady = false;
        _startNekoIdleCat1Walk(button, target);
        return;
    }
    if (state.pendingWalkTimer) return;

    const compactTopEdgeTarget = target && target.kind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE;
    const delayMs = compactTopEdgeTarget ? 0 : _pickNekoIdleReturnSubactionStartDelayMs(profile);
    state.pendingWalkDelayMs = delayMs;
    if (delayMs <= 0) {
        _startNekoIdleCat1Walk(button, target);
        return;
    }

    const token = (state.pendingWalkToken || 0) + 1;
    state.pendingWalkToken = token;
    state.pendingWalkTimer = setTimeout(() => {
        const latestState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!latestState || latestState.pendingWalkToken !== token) return;
        latestState.pendingWalkTimer = 0;
        latestState.pendingWalkDelayMs = 0;
        latestState.pendingWalkReady = true;
        _syncNekoIdleCat1Journey(button);
    }, delayMs);
}

export function _prepareNekoIdleCat1PairMoveStart(button?: any, state?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    if (playground && playground.active) {
        if (!state || state.paused || state.pairMovePlan || state.pairMoveFrame ||
            _isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'small-move') ||
            _isNekoIdleCat1IndependentActionActive(button, 'small-move')) return;
        const art = button.querySelector('.neko-idle-return-art');
        if (art && art.__nekoIdleHoverSrc && !art.__nekoIdleHoverTimer) {
            _finishNekoIdleHoverArtAfterPlayback(art, _NEKO_IDLE_TIER_CAT1);
        }
        return;
    }
    if (_pauseNekoIdleCat1JourneyForGravity(button)) return;
    if (!button || !state || state.paused || state.pairMovePlan || state.pairMoveFrame) return;
    if (_isNekoIdleCat1MovementAnchored(button)) return;
    if (_isNekoIdleCat1IndependentActionActive(button)) return;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    if (state.substate !== profile.idleSubstate || !state.actionSettled) return;
    if (state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) return;
    if (state.pendingWalkTimer || state.pendingWalkReady || state.frame) return;
    if (_isNekoIdleReturnDragActionActive(button)) return;
    const art = button.querySelector('.neko-idle-return-art');
    if (art && art.__nekoIdleHoverSrc && !art.__nekoIdleHoverTimer) {
        _finishNekoIdleHoverArtAfterPlayback(art, profile.tier);
    }
}

export function _canScheduleNekoIdleCat1PairMove(button?: any, state?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    if (playground && playground.active) {
        if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1 ||
            _isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'small-move') ||
            window.NekoDesktopWindowGravity?.canWalk?.(button) === false ||
            _isNekoIdleCat1IndependentActionActive(button, 'small-move') ||
            _isNekoIdleCompactSurfaceDragging() || _isAnyNekoIdleReturnDragActionBlocking() ||
            _isAnyNekoCatMindReturnPending() || _isNekoCatMindTransitionActive(button)) return false;
        if (state && (state.paused || state.pairMovePlan || state.pairMoveFrame ||
            state.pendingWalkTimer || state.pendingWalkReady || state.frame)) return false;
        const art = button.querySelector('.neko-idle-return-art');
        if (!art || art.__nekoIdleHoverSrc) return false;
        const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
        const config = profile.pairMove || {};
        return _hasNekoIdleCat1PlaygroundMoveSpace(button,
            Math.max(1, Number(config.maxDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX),
            Math.max(1, Number(config.minUsableDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX));
    }
    if (window.NekoDesktopWindowGravity?.canWalk?.(button) === false) return false;
    if (!button || !state || state.paused || state.pairMovePlan || state.pairMoveFrame) return false;
    if (_isNekoIdleCat1MovementAnchored(button)) return false;
    if (_isNekoIdleCat1IndependentActionActive(button)) return false;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    if (state.substate !== profile.idleSubstate || !state.actionSettled) return false;
    if (state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) return false;
    if (state.pendingWalkTimer || state.pendingWalkReady || state.frame) return false;
    if (_isNekoIdleReturnDragActionActive(button)) return false;

    const art = button.querySelector('.neko-idle-return-art');
    if (art && art.__nekoIdleHoverSrc) return false;

    const container = _getNekoIdleReturnContainerFromButton(button);
    const chatTarget = _getNekoIdleCat1PairMoveChatTarget();
    if (chatTarget && chatTarget.mode === 'desktop' && _isNekoDesktopLinuxRuntime()) return false;
    const canMoveSolo = chatTarget ? false : _canNekoIdleCat1MoveSoloWithExpandedChat();
    if (!container || (!chatTarget && !canMoveSolo)) return false;
    if (container.style.display === 'none' || container.getAttribute('data-dragging') === 'true') return false;

    const catRect = _getNekoDesktopVirtualElementRect(container);
    const chatRect = chatTarget ? chatTarget.rect : null;
    if (!catRect || catRect.width <= 0 || catRect.height <= 0) {
        return false;
    }

    if (chatTarget) {
        if (!chatRect || chatRect.width <= 0 || chatRect.height <= 0) return false;
        const target = _getNekoIdleCat1Target(container, chatRect, {
            compactTopEdgeBlocked: !!(state && state.compactTopEdgeRearmRequired)
        });
        if (!target || target.distance > profile.target.exitDistancePx) return false;
    }

    const config = profile.pairMove || {};
    const minUsableDistance = Math.max(1, Number(config.minUsableDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX);
    const maxDistance = Math.max(1, Number(config.maxDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX);
    return _hasNekoIdleCat1MoveVectorSpace(
        catRect,
        chatTarget ? chatRect : null,
        maxDistance,
        minUsableDistance
    );
}

export function _finishNekoIdleCat1PairMove(button?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state || !state.pairMovePlan) return;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const completedPlan = state.pairMovePlan;
    if (completedPlan.playgroundState && (!_syncNekoIdleCat1PlaygroundSmallMove(button) ||
        completedPlan.pauseStartedAt !== null)) return;
    const applied = _applyNekoIdleCat1PairMovePlan(completedPlan, 1);
    if (completedPlan.playgroundState) {
        if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, completedPlan)) return;
        if (applied !== true) {
            _cancelNekoIdleCat1PairMove(state, { reason: 'playground-small-move-position-rejected' });
            return;
        }
        if (!_syncNekoIdleCat1PlaygroundSmallMove(button)) return;
        if (state.pairMoveFrame) {
            if (typeof state.pairMoveFrame === 'function') {
                try { state.pairMoveFrame(); } catch (_: any) {}
            } else {
                window.cancelAnimationFrame(state.pairMoveFrame);
            }
        }
        state.pairMoveToken += 1;
    } else if (state.pairMovePlan !== completedPlan || _pauseNekoIdleCat1JourneyForGravity(button)) return;
    _dispatchNekoIdleCat1MotionInputRegionState(state, false, 'cat1-pair-move-finish', completedPlan);
    state.pairMoveFrame = 0;
    state.pairMovePlan = null;
    const activityFacts = typeof _getNekoIdleCat1PairMoveActivityFacts === 'function'
        ? _getNekoIdleCat1PairMoveActivityFacts(completedPlan, Date.now())
        : {
            activityId: completedPlan.activityId || state.catMindRunId || '',
            distancePx: 0,
            pathDistancePx: 0,
            plannedDurationMs: completedPlan.durationMs
        };
    if (completedPlan.playgroundState) {
        _setNekoIdleCat1PlaygroundMoveFacing(button, state, false);
        _syncNekoIdleReturnCurrentArt(button);
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
    } else {
        state.substate = profile.idleSubstate;
        state.target = null;
        state.targetKind = '';
        state.actionSettled = true;
        state.facingRight = false;
        _resetNekoIdleCat1WalkSpeed(state);
        _setNekoIdleCat1Classes(button, state);
        const art = button.querySelector('.neko-idle-return-art');
        if (art) {
            _setNekoIdleReturnArtSource(art, profile.assets.idle(button), profile.tier, { animate: false });
        }
    }
    _reportNekoCatMindStateActionResult(state, _NEKO_CAT_MIND_ACTION_RESULTS.DONE, {
        reason: 'cat1-pair-move-finish',
        durationMs: completedPlan.playgroundState ? activityFacts.durationMs : undefined,
        detail: Object.assign({ restored: true }, activityFacts)
    });
}

export function _stepNekoIdleCat1PairMove(button?: any, startedAt?: any, timestamp?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const activePlan = state && state.pairMovePlan;
    if (activePlan && activePlan.playgroundState) {
        if (!_syncNekoIdleCat1PlaygroundSmallMove(button)) return;
    } else if (_pauseNekoIdleCat1JourneyForGravity(button)) return;
    if (!state || !state.pairMovePlan || state.paused) {
        if (state) state.pairMoveFrame = 0;
        return;
    }
    const plan = state.pairMovePlan;
    if (plan.playgroundState && plan.pauseStartedAt !== null) {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        const stepPaused = (nextTimestamp?: any) => {
            if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
            _stepNekoIdleCat1PairMove(button, startedAt, nextTimestamp);
        };
        state.pairMoveFrame = (pacing && typeof pacing.requestPacedFrame === 'function')
            ? pacing.requestPacedFrame(stepPaused)
            : window.requestAnimationFrame(stepPaused);
        return;
    }
    const chatAvailable = plan.playgroundState ? true : plan.chatMode === 'desktop'
        ? _getNekoIdleDesktopChatMinimizedRect()
        : (plan.chatMode === 'dom'
            ? _getNekoIdleReactChatMinimizedShell()
            : _canNekoIdleCat1MoveSoloWithExpandedChat());
    if (!chatAvailable || plan.container.getAttribute('data-dragging') === 'true') {
        _cancelNekoIdleCat1Journey(button, { resetArt: true, preserveObservers: true });
        return;
    }
    const elapsedMs = Math.max(0, timestamp - startedAt - (plan.playgroundState ? plan.pausedDurationMs : 0));
    const progress = plan.durationMs > 0 ? Math.min(1, elapsedMs / plan.durationMs) : 1;
    if (progress >= 1) {
        // 末帧只由 _finishNekoIdleCat1PairMove 强制同步一次原生 bounds；
        // 若先在此处 apply(progress=1) 再 finish，会触发两次 force dispatch（绕过节流/去重）的重复同步。
        _finishNekoIdleCat1PairMove(button);
        return;
    }
    const applied = _applyNekoIdleCat1PairMovePlan(plan, progress);
    if (plan.playgroundState) {
        if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
        if (applied !== true) {
            _cancelNekoIdleCat1PairMove(state, { reason: 'playground-small-move-position-rejected' });
            return;
        }
        if (!_syncNekoIdleCat1PlaygroundSmallMove(button)) return;
    } else if (state.pairMovePlan !== plan || _pauseNekoIdleCat1JourneyForGravity(button)) return;
    const nextPacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const stepNext = (nextTimestamp?: any) => {
        if (plan.playgroundState && !_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
        _stepNekoIdleCat1PairMove(button, startedAt, nextTimestamp);
    };
    state.pairMoveFrame = (nextPacing && typeof nextPacing.requestPacedFrame === 'function')
        ? nextPacing.requestPacedFrame(stepNext)
        : window.requestAnimationFrame(stepNext);
}

export function _startNekoIdleCat1PairMove(button?: any, ..._extraArgs: any[]) {
    const catMindRunOptions = arguments[1] || {};
    const isCatMindRun = catMindRunOptions.source === 'cat_mind';
    if (!isCatMindRun) return false;
    if (!_isNekoCatActionResourceAvailable('cat1_small_move')) return false;
    const state = _getNekoIdleCat1Journey(button);
    _prepareNekoIdleCat1PairMoveStart(button, state);
    if (_isNekoIdleCat1MovementAnchored(button)) {
        _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
        return false;
    }
    if (!state || !_canScheduleNekoIdleCat1PairMove(button, state)) {
        return false;
    }
    const plan = _getNekoIdleCat1PairMovePlan(button);
    if (!plan) {
        return false;
    }
    state.pairMoveToken += 1;
    state.pairMoveTimer = 0;
    state.pairMovePlan = plan;
    if (plan.playgroundState) plan.token = state.pairMoveToken;
    const run: any = _beginNekoCatMindStateAction(state, _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE, _NEKO_IDLE_TIER_CAT1, {
        source: catMindRunOptions.source, requestId: catMindRunOptions.requestId
    });
    if (plan.playgroundState) plan.runId = run.runId;
    if (typeof _beginNekoIdleCat1PairMoveActivity === 'function') {
        _beginNekoIdleCat1PairMoveActivity(plan, run);
    } else {
        plan.activityId = run && run.runId ? run.runId : `cat1-small-move:${Date.now()}:${state.pairMoveToken}`;
    }
    _notifyNekoCatMindRunnerAccepted(catMindRunOptions, run);
    if (plan.playgroundState) {
        if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return true;
        _setNekoIdleCat1PlaygroundMoveFacing(button, state, plan.dx > 0);
        const art = button.querySelector('.neko-idle-return-art');
        if (!art) {
            _cancelNekoIdleCat1PairMove(state, { reason: 'playground-small-move-art-missing' });
            return true;
        }
        const previousEntryToken = state.pairMoveEntryPlaybackToken || 0;
        state.pairMoveEntryPlaybackToken = (previousEntryToken % 2) + 1;
        plan.entryPlaybackToken = previousEntryToken;
        _setNekoIdleCat1ActionArtForPlayback(art, state.profile.assets.walking(), plan, {
            animate: false,
            canContinue: () => _continueNekoIdleCat1PlaygroundSmallMove(button, state, plan),
            onError: () => _cancelNekoIdleCat1PairMove(state, { reason: 'playground-small-move-art-failed' }),
            onReady: function startPlayback() {
                if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
                if (plan.playgroundState.pointerBodyId === 'cat' ||
                    (plan.playgroundYarnBody && plan.playgroundState.pointerBodyId === plan.playgroundYarnBody.id)) {
                    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                    const waitPlayback = () => {
                        if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
                        state.pairMoveFrame = 0;
                        startPlayback();
                    };
                    state.pairMoveFrame = (pacing && typeof pacing.requestPacedFrame === 'function')
                        ? pacing.requestPacedFrame(waitPlayback)
                        : window.requestAnimationFrame(waitPlayback);
                    return;
                }
                _syncNekoIdleCat1PlaygroundCatGeometry(button);
                if (!_syncNekoIdleCat1PlaygroundSmallMove(button)) return;
                const body = plan.playgroundBody;
                const target = (plan.playgroundYarnBody ? _getNekoIdleCat1PlaygroundPairMoveTarget
                    : _getNekoIdleCat1PlaygroundMoveTarget)(button, { left: body.x + plan.dx, top: body.y }, {
                    allowOwnedMovement: true
                });
                const config = state.profile.pairMove || {};
                const minUsableDistance = Math.max(1, Number(config.minUsableDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX);
                if (!target || target.distance < minUsableDistance) {
                    _cancelNekoIdleCat1PairMove(state, { reason: 'playground-small-move-space-changed' });
                    return;
                }
                plan.catStartLeft = body.x;
                plan.catStartTop = body.y;
                if (plan.playgroundYarnBody) {
                    plan.yarnStartLeft = plan.playgroundYarnBody.x;
                    plan.yarnStartTop = plan.playgroundYarnBody.y;
                }
                plan.dx = target.left - body.x;
                plan.dy = target.top - body.y;
                const speed = Math.max(1, Number(config.speedPxPerSec) || _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC);
                const minDuration = Math.max(1, Number(config.minDurationMs) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS);
                const maxDuration = Math.max(minDuration, Number(config.maxDurationMs) || _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS);
                plan.durationMs = Math.max(minDuration, Math.min(maxDuration, Math.round(target.distance / speed * 1000)));
                const startedAt = _getNekoIdleNowMs();
                run.startedAt = Date.now();
                state.catMindStartedAt = run.startedAt;
                plan.playbackStarted = true;
                plan.pausedDurationMs = 0;
                plan.pauseStartedAt = plan.playgroundState.pointerBodyId === 'cat' ? startedAt : null;
                _beginNekoIdleCat1PairMoveActivity(plan, run);
                const started = _notifyNekoCatMindRunnerStarted(catMindRunOptions, run);
                if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
                if (started === false) {
                    _cancelNekoIdleCat1PairMove(state, { reason: 'playground-small-move-start-rejected' });
                    return;
                }
                _startNekoIdleCat1PlaygroundPhysics(button);
                if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
                const startPacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                const stepPairMove = (timestamp?: any) => {
                    if (!_continueNekoIdleCat1PlaygroundSmallMove(button, state, plan)) return;
                    _stepNekoIdleCat1PairMove(button, startedAt, timestamp);
                };
                state.pairMoveFrame = (startPacing && typeof startPacing.requestPacedFrame === 'function')
                    ? startPacing.requestPacedFrame(stepPairMove)
                    : window.requestAnimationFrame(stepPairMove);
            }
        });
        return true;
    }
    state.facingRight = plan.dx > 0;
    if (plan.chatMode === 'solo' && _canNekoIdleCat1MoveSoloWithExpandedChat()) {
        _dispatchNekoIdleCat1MotionInputRegionState(state, true, 'cat1-pair-move-start', plan);
    }
    _cancelNekoIdleReturnPendingWalk(state);
    _invalidateNekoIdleCat1CompactTopEdgeSettle(state);
    _resetNekoIdleCat1WalkSpeed(state);
    _setNekoIdleCat1Classes(button, state);
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(art, state.profile.assets.walking(), state.profile.tier, { animate: false });
    }
    const startedAt = (typeof performance !== 'undefined' && typeof performance.now === 'function')
        ? performance.now()
        : Date.now();
    const pairMovePacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const stepSoloPairMove = (timestamp?: any) => {
        _stepNekoIdleCat1PairMove(button, startedAt, timestamp);
    };
    state.pairMoveFrame = (pairMovePacing && typeof pairMovePacing.requestPacedFrame === 'function')
        ? pairMovePacing.requestPacedFrame(stepSoloPairMove)
        : window.requestAnimationFrame(stepSoloPairMove);
    _notifyNekoCatMindRunnerStarted(catMindRunOptions, run);
    return true;
}

export function _refreshNekoIdleCat1Observer(button?: any) {
    const state = _getNekoIdleCat1Journey(button);
    if (!state || typeof MutationObserver !== 'function') return;

    if (!state.observer) {
        const shell = document.getElementById('react-chat-window-shell');
        if (shell) {
            state.observer = new MutationObserver(() => {
                _scheduleNekoIdleCat1JourneySync(button);
            });
            state.observer.observe(shell, {
                attributes: true,
                attributeFilter: ['class', 'style']
            });
        }
    }

    if (!state.containerObserver) {
        const container = _getNekoIdleReturnContainerFromButton(button);
        if (container) {
            state.containerObserver = new MutationObserver((mutations?: any) => {
                const currentState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
                if (!currentState || currentState.paused) return;
                const transferredAnchorChanged = mutations.some((mutation?: any) =>
                    mutation && mutation.type === 'attributes' &&
                    mutation.attributeName === 'data-neko-live2d-peek-anchor');
                if (currentState.substate === currentState.profile.walkingSubstate && !transferredAnchorChanged) return;
                const observerDragging = container.getAttribute('data-dragging');
                if (observerDragging && observerDragging !== 'false') return;
                _scheduleNekoIdleCat1JourneySync(button);
            });
            state.containerObserver.observe(container, {
                attributes: true,
                attributeFilter: ['style', 'data-dragging', 'data-neko-live2d-peek-anchor']
            });
        }
    }
}

export function _syncNekoIdleCat1Journey(button?: any, tier?: any) {
    if (!button) return;
    if (window.NekoCatArtInput?.isLifting?.(button)) return;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _syncNekoIdleCat1PlaygroundJourney(button);
        return;
    }
    if (_pauseNekoIdleCat1JourneyForGravity(button)) return;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;
    if (_isNekoIdleCat1MovementAnchored(button)) {
        _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
        return;
    }
    if (_isNekoIdleCompactSurfaceDragging()) return;
    const initialContainer = _getNekoIdleReturnContainerFromButton(button);
    const initialDragging = initialContainer && initialContainer.getAttribute('data-dragging');
    if (initialDragging && initialDragging !== 'false') return;
    const normalizedTier = _normalizeNekoIdleReturnTier(tier || button.getAttribute('data-neko-idle-tier'));
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1IndependentActionActive(button)) return;
    const profile = _getNekoIdleReturnSubactionProfile(normalizedTier);
    const state = _getNekoIdleReturnSubactionState(button, profile);
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!profile || !state || !container || container.style.display === 'none') {
        _cancelNekoIdleCat1Journey(button);
        return;
    }

    _refreshNekoIdleCat1Observer(button);
    if (state.paused) return;
    if (state.pairMovePlan || state.pairMoveFrame) return;

    const chatRect = _getNekoIdleChatMinimizedRect();
    const rawCompactAnchorRatio = state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE
        ? state.compactFollowAnchorRatio
        : null;
    const compactAnchorRatio = rawCompactAnchorRatio === null || rawCompactAnchorRatio === undefined
        ? NaN
        : Number(rawCompactAnchorRatio);
    const target = _getNekoIdleCat1Target(container, chatRect, {
        anchorRatio: Number.isFinite(compactAnchorRatio) ? compactAnchorRatio : null,
        compactTopEdgeBlocked: !!state.compactTopEdgeRearmRequired
    });
    if (!target) {
        state.targetKind = '';
        _cancelNekoIdleReturnPendingWalk(state);
        if (state.substate === profile.idleSubstate) {
            state.target = null;
            state.facingRight = false;
            state.actionSettled = true;
            _resetNekoIdleCat1WalkSpeed(state);
            _setNekoIdleCat1Classes(button, state);
            return;
        }
        _cancelNekoIdleCat1PairMove(state);
        if (state.substate !== profile.idleSubstate) {
            _cancelNekoIdleCat1Journey(button, { resetArt: true, preserveObservers: true });
        }
        return;
    }

    const compactDropUntil = Number(state.compactTopEdgeDropUntil) || 0;
    if (target.kind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE &&
        compactDropUntil &&
        _getNekoIdleNowMs() < compactDropUntil) {
        state.target = null;
        state.targetKind = '';
        state.facingRight = false;
        _cancelNekoIdleReturnPendingWalk(state);
        _cancelNekoIdleCat1PairMove(state);
        _setNekoIdleCat1Classes(button, state);
        return;
    }
    if (compactDropUntil) {
        state.compactTopEdgeDropUntil = 0;
    }

    const previousTargetKind = state.targetKind || '';
    state.target = target;
    state.targetKind = target.kind || '';
    const compactTopEdgeTarget = target.kind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE;
    const switchingFromCompactTopEdgeToMinimizedSide =
        previousTargetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE &&
        target.kind === _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE;
    const containerRect = _getNekoDesktopVirtualElementRect(container);
    const centerDistancePx = _getNekoIdleRectCenterDistancePx(containerRect, chatRect);
    const walkStartDistancePx = !window.NekoDesktopWindowGravity?.isActive(button) && Number.isFinite(centerDistancePx)
        ? centerDistancePx
        : target.distance;
    if (compactTopEdgeTarget) {
        _cancelNekoIdleCat1PairMove(state);
        if (target.distance <= profile.target.exitDistancePx) {
            _cancelNekoIdleReturnPendingWalk(state);
        }
    }

    if (walkStartDistancePx < profile.target.enterDistancePx && state.substate !== profile.walkingSubstate && !compactTopEdgeTarget) {
        _cancelNekoIdleReturnPendingWalk(state);
    }

    if (state.substate === profile.walkingSubstate && target.distance > profile.target.exitDistancePx) {
        _startNekoIdleCat1Walk(button, target);
        return;
    }

    if (walkStartDistancePx >= profile.target.enterDistancePx ||
        (compactTopEdgeTarget && target.distance > profile.target.exitDistancePx) ||
        (switchingFromCompactTopEdgeToMinimizedSide && target.distance > profile.target.exitDistancePx)) {
        state.actionSettled = false;
        _cancelNekoIdleCat1PairMove(state);
        if (switchingFromCompactTopEdgeToMinimizedSide) {
            state.pendingWalkReady = true;
            state.pendingWalkDelayMs = 0;
        }
        _scheduleNekoIdleCat1WalkStart(button, target);
        return;
    }

    if (state.substate === profile.walkingSubstate) {
        _cancelNekoIdleReturnPendingWalk(state);
        if (compactTopEdgeTarget) {
            state.facingRight = _resolveNekoIdleCat1FinalTargetFacing(target);
            _appendNekoIdleCat1WalkActivityPoint(state, target.left, target.top);
            _setNekoIdleCat1ContainerPosition(container, target.left, target.top);
            _finishNekoIdleCat1CompactTopEdgeWalk(button);
        } else {
            state.facingRight = _resolveNekoIdleCat1FinalTargetFacing(target);
            _finishNekoIdleCat1Walk(button);
        }
        return;
    }

    if (state.substate === profile.idleSubstate && !state.actionSettled) {
        if (compactTopEdgeTarget && target.distance <= profile.target.exitDistancePx) {
            _setNekoIdleCat1ContainerPosition(container, target.left, target.top);
        }
        state.target = null;
        state.facingRight = _resolveNekoIdleCat1FinalTargetFacing(target);
        state.actionSettled = true;
        _resetNekoIdleCat1WalkSpeed(state);
        _setNekoIdleCat1Classes(button, state);
    }

    if (state.substate === profile.idleSubstate && state.actionSettled) {
        if (compactTopEdgeTarget) {
            _cancelNekoIdleCat1PairMove(state);
            state.compactTopEdgeRearmRequired = false;
            if (target.distance <= profile.target.exitDistancePx) {
                _setNekoIdleCat1ContainerPosition(container, target.left, target.top);
                const compactSurfaceRect = _getNekoIdleChatCompactSurfaceRect();
                _rememberNekoIdleCat1CompactFollowAnchor(state, compactSurfaceRect, target);
                _rememberNekoIdleCat1CompactFollowSurface(state, compactSurfaceRect, _getNekoIdleNowMs());
                _setNekoIdleCat1Classes(button, state);
            }
            return;
        }
    }
}

export function _scheduleNekoIdleCat1JourneySync(button?: any) {
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
        if (!state) { _syncNekoIdleCat1PlaygroundJourney(button); return; }
        if (state.syncFrame) return;
        const playground = button.__nekoIdleCat1PlaygroundDropState;
        const token = playground.token;
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        let frame = 0;
        const runSync = () => {
            if (state.syncFrame !== frame) return;
            state.syncFrame = 0;
            if (button.__nekoIdleCat1PlaygroundDropState !== playground || playground.token !== token) return;
            _syncNekoIdleCat1PlaygroundJourney(button);
        };
        frame = (pacing && typeof pacing.requestPacedFrame === 'function')
            ? pacing.requestPacedFrame(runSync)
            : window.requestAnimationFrame(runSync);
        state.syncFrame = frame;
        return;
    }
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;
    if (_isNekoIdleCat1MovementAnchored(button)) {
        if (_isNekoIdleCat1EdgePeekActive(button)) {
            _reclampNekoIdleCat1EdgePeekToViewport(button);
        }
        _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
        return;
    }
    const state = _getNekoIdleCat1Journey(button);
    if (!state || state.syncFrame) return;
    if (_isNekoIdleCompactSurfaceDragging() || avatarBaseState.compactSurfaceSettleTimer) return;
    const syncPacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const runJourneySync = () => {
        state.syncFrame = 0;
        _syncNekoIdleCat1Journey(button);
    };
    state.syncFrame = (syncPacing && typeof syncPacing.requestPacedFrame === 'function')
        ? syncPacing.requestPacedFrame(runJourneySync)
        : window.requestAnimationFrame(runJourneySync);
}

export function _pauseNekoIdleCat1Journey(button?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state || state.substate !== state.profile.walkingSubstate) return;
    state.paused = true;
    if (state.playgroundJourney?.loading && !state.playgroundJourney.playbackStarted) {
        _clearNekoIdleCat1PlaygroundJourneyLoad(state.playgroundJourney);
        state.playgroundJourney.loading = false;
    }
    if (state.playgroundJourney && state.walkActivity && state.walkActivity.pauseStartedAt == null) {
        state.walkActivity.pauseStartedAt = _getNekoIdleNowMs();
    }
    _cancelNekoIdleCat1Frame(state);
    _setNekoIdleCat1Classes(button, state);
}

export function _resumeNekoIdleCat1Journey(button?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state || !state.paused) return;
    if (state.playgroundJourney && state.walkActivity && state.walkActivity.pauseStartedAt != null) {
        state.walkActivity.pausedDurationMs = (state.walkActivity.pausedDurationMs || 0) +
            Math.max(0, _getNekoIdleNowMs() - state.walkActivity.pauseStartedAt);
        state.walkActivity.pauseStartedAt = null;
    }
    state.paused = false;
    state.lastStepAt = 0;
    _setNekoIdleCat1Classes(button, state);
    _syncNekoIdleCat1Journey(button);
}

export function _playNekoIdleHoverArt(art?: any, tier?: any, options: any = {}) {
    if (!art || !tier || tier === _NEKO_IDLE_TIER_NONE) return;

    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const button = _getNekoIdleReturnButtonFromArt(art);
    if (_isNekoIdleReturnDragActionActive(button)) return;
    if (_isNekoIdleCat1IndependentActionActive(button, 'hover')) return;
    art.__nekoEndReaction?.();
    const profile = _getNekoIdleReturnSubactionProfile(normalizedTier);
    const subactionState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const useSubactionInteractive = !!(profile
        && subactionState
        && subactionState.profile === profile
        && subactionState.substate === profile.walkingSubstate);
    const previousHoverSrc = art.__nekoIdleHoverTier === normalizedTier ? art.__nekoIdleHoverSrc : '';
    // The CAT1 idle hover art can keep looping while the pointer stays over the cat.
    const previousDurationMs = previousHoverSrc && normalizedTier === _NEKO_IDLE_TIER_CAT1 && !useSubactionInteractive
        ? _getNekoCatAppearanceDurationMs(previousHoverSrc)
        : 0;
    const hoverCycleEnded = previousDurationMs > 0 && Date.now() - art.__nekoIdleHoverStartedAt >= previousDurationMs;
    const selection: any = {};
    const clickSrc = useSubactionInteractive
        ? profile.assets.interactive()
        : (!hoverCycleEnded && previousHoverSrc) || _getNekoIdleReturnClickAssetUrl(normalizedTier, options, selection);
    const dispatchHoverObservation = () => {
        // This helper is also reused by autonomous sound presentation. Only a
        // real input adapter may label the presentation as user interaction.
        if (options.userInitiated !== true) return;
        _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT_HOVER_REACTION, {
            source: 'return-ball-hover',
            tier: normalizedTier,
            reason: useSubactionInteractive ? 'subaction-interactive' : 'return-hover',
            substate: subactionState && subactionState.substate ? subactionState.substate : '',
            targetKind: subactionState && subactionState.targetKind ? subactionState.targetKind : ''
        });
    };
    if (!clickSrc) {
        // The audio/social action remains valid when its optional visual
        // reaction is unavailable.  Never assign an empty URL: that would
        // blank the cat and leave a journey paused on a missing asset.
        dispatchHoverObservation();
        return;
    }
    _cleanupNekoIdleArtTransition(art);
    if (subactionState && subactionState.profile === profile) {
        _cancelNekoIdleCat1PairMove(subactionState);
    }
    const hoverPausedJourney = !!(useSubactionInteractive && !subactionState.paused);
    if (useSubactionInteractive) {
        _pauseNekoIdleCat1Journey(button);
    }
    if (!hoverCycleEnded && previousHoverSrc === clickSrc) {
        if (art.__nekoIdleHoverTimer) {
            clearTimeout(art.__nekoIdleHoverTimer);
            art.__nekoIdleHoverTimer = 0;
        }
        art.__nekoIdleHoverToken = (art.__nekoIdleHoverToken || 0) + 1;
        _clearNekoIdleGifPlaybackSource(art);
        if ((art.getAttribute('src') || '') !== clickSrc) {
            art.src = clickSrc;
            if (_isNekoIdleCat1PlaygroundDropActive(button)) {
                _syncNekoIdleCat1PlaygroundCatGeometry(button);
                journeyActions.syncPlayground(button);
                _startNekoIdleCat1PlaygroundPhysics(button);
            }
        }
        _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art, normalizedTier, clickSrc);
        dispatchHoverObservation();
        return;
    }

    _clearNekoIdleHoverPlayback(art);
    _clearNekoIdleGifPlaybackSource(art);
    art.__nekoIdleHoverToken = (art.__nekoIdleHoverToken || 0) + 1;
    art.__nekoIdleHoverFallback = selection.fallback || null;
    art.__nekoIdleHoverTier = normalizedTier;
    art.__nekoIdleHoverStartedAt = Date.now();
    art.__nekoIdleHoverPausedJourney = hoverPausedJourney;
    _setNekoIdleHoverSource(art, clickSrc);
    dispatchHoverObservation();
}

export function _setNekoIdleHoverSource(art?: any, src?: any) {
    const button = _getNekoIdleReturnButtonFromArt(art);
    art.__nekoIdleHoverSrc = src;
    art.src = src;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        journeyActions.syncPlayground(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art, art.__nekoIdleHoverTier, src);
}

export function _finishNekoIdleHoverArtAfterPlayback(art?: any, tier?: any) {
    if (!art || !tier || tier === _NEKO_IDLE_TIER_NONE) return;

    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const button = _getNekoIdleReturnButtonFromArt(art);
    if (_isNekoIdleReturnDragActionActive(button)) return;
    if (_isNekoIdleCat1IndependentActionActive(button, 'hover', { allowPending: true })) return;
    const token = art.__nekoIdleHoverToken || 0;
    const startedAt = art.__nekoIdleHoverStartedAt || 0;
    const hoverSrc = art.__nekoIdleHoverSrc || _getNekoIdleReturnClickAssetUrl(normalizedTier);

    if (art.__nekoIdleHoverTimer) {
        clearTimeout(art.__nekoIdleHoverTimer);
        art.__nekoIdleHoverTimer = 0;
    }

    _getNekoIdleAnimationDurationMs(hoverSrc).then((durationMs?: any) => {
        if ((art.__nekoIdleHoverToken || 0) !== token) return;
        if (art.__nekoIdleHoverTier !== normalizedTier) return;

        const elapsedMs = startedAt ? Math.max(0, Date.now() - startedAt) : durationMs;
        const delayMs = Math.max(0, durationMs - elapsedMs);
        art.__nekoIdleHoverTimer = setTimeout(() => {
            if ((art.__nekoIdleHoverToken || 0) !== token) return;
            if (art.__nekoIdleHoverTier !== normalizedTier) return;
            const resumeJourney = art.__nekoIdleHoverPausedJourney === true;
            art.__nekoIdleHoverTimer = 0;
            art.__nekoIdleHoverSrc = '';
            art.__nekoIdleHoverTier = '';
            art.__nekoIdleHoverStartedAt = 0;
            _setNekoIdleReturnArtSource(
                art,
                _getNekoIdleReturnCurrentArtUrl(_getNekoIdleReturnButtonFromArt(art), normalizedTier),
                normalizedTier,
                { animate: false, keepHoverPlayback: true }
            );
            _clearNekoIdleHoverPlayback(art);
            if (_isNekoIdleCat1PlaygroundDropActive(button)) {
                _syncNekoIdleCat1PlaygroundCatGeometry(button);
                journeyActions.syncPlayground(button);
                _startNekoIdleCat1PlaygroundPhysics(button);
            }
            if (resumeJourney) {
                _resumeNekoIdleCat1Journey(_getNekoIdleReturnButtonFromArt(art));
            }
            _scheduleNekoIdleCat1JourneySync(_getNekoIdleReturnButtonFromArt(art));
        }, delayMs);
    });
}
