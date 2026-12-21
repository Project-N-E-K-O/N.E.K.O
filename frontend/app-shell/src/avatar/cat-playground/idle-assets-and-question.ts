/** Connect Cat Mind requests to action runners and handle question-block completion. */

import {
    _nekoIdleCat1AmbientSoundState,
    _nekoIdleSleepSoundState,
    isNekoIdleCatAudioEnabled,
} from '../floating-controls/cat-resources';
import {
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_CAT_MIND_ACTION_RESULTS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_CAT2,
    _NEKO_IDLE_TIER_CAT3,
} from '../floating-controls/constants';
import {
    _getNekoIdleCat1VisualActionProfile,
    _getNekoIdleVisualActionTier,
    _pickNekoIdleRandomVisualActionKey,
} from './actions/action-state';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCat1SettledOnMinimizedSide,
    _isNekoIdleCompactSurfaceDragging,
} from './drag/return-controls';
import {
    _cancelNekoIdleCat1VisualAction,
    _playNekoIdleCat1AmbientSound,
    _playNekoIdleCat1EatAction,
    _playNekoIdleCat1PlayAction,
    _playNekoIdleCat1VisualAction,
    _playNekoIdleSleepSound,
    _syncNekoIdleCat1AmbientSoundForTier,
    _syncNekoIdleSleepSoundForTier,
} from './idle-actions-and-audio';
import {
    _canNekoIdleCat1MoveSoloWithExpandedChat,
    _getNekoIdleCat1PairMoveChatTarget,
    _getNekoIdleDesktopChatMinimizedRect,
    _getNekoIdleReactChatMinimizedShell,
    _hasNekoIdleCat1MoveVectorSpace,
} from './idle-journey-and-presentation';
import {
    _dispatchNekoCatMindActionResult,
    _getNekoCatActionResourceCapability,
    _getNekoCatMindActionRequestEventName,
    _isAnyNekoCatMindReturnPending,
    _isAnyNekoIdleReturnDragActionBlocking,
    _isNekoCatMindReturnPending,
    _isNekoCatMindTransitionActive,
    _isNekoIdleReturnDragActionBlocking,
    _makeNekoCatMindProviderDecision,
    _nextNekoCatMindActionRunId,
    _notifyNekoCatMindRunnerAccepted,
    _notifyNekoCatMindRunnerStarted,
} from './interaction/action-events';
import {
    _dispatchNekoIdleCat1PlaygroundQuestionBlockClick,
    _restoreNekoIdleCat1PlaygroundStartPositions,
} from './interaction/question-mark';
import {
    _findNekoCatMindVisibleButtonForTier,
    _getActiveNekoIdleReturnTier,
    _getNekoCatMindRuntimeGateSnapshot,
    _isAnyNekoIdleCat1IndependentActionActive,
    _isNekoCatMindAudioActionActive,
    _isNekoCatMindButtonContainerVisible,
    _isNekoCatMindCat1PositionBusy,
    _isNekoCatMindResting,
    _isNekoIdleCat1IndependentActionActive,
    _watchNekoCatMindRest,
} from './interaction/runtime-gates';
import { _syncNekoIdleReturnCurrentArt } from './journey/appearance';
import {
    _canScheduleNekoIdleCat1PairMove,
    _hasNekoIdleCat1PlaygroundMoveSpace,
    _startNekoIdleCat1PairMove,
} from './journey/walk';
import { _releaseNekoIdleCat1PlaygroundDropLifecycle } from './playground/runtime';
import {
    _clearNekoIdleCat1PlaygroundPointerListeners,
    _getNekoIdleCat1PlaygroundYarnTarget,
    _isNekoIdleCat1PlaygroundCatPresentationStable,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _stopNekoIdleCat1PlaygroundPhysics,
} from './playground/scene';

export function _getNekoCatMindActionTier(actionId?: any) {
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM) return _NEKO_IDLE_TIER_CAT2;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) return _NEKO_IDLE_TIER_CAT3;
    return _NEKO_IDLE_TIER_CAT1;
}

export function _getNekoCatMindActionPresentationCapability(actionId?: any) {
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) return 'idle-feedback';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK) return 'eat';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE) return 'small-move';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) return 'play';
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) return 'visual-actions';
    return undefined;
}

export function _attachNekoCatMindProviderDiagnostics(actionId?: any, decision?: any, context: any = {}) {
    const result = decision && typeof decision === 'object' ? decision : _makeNekoCatMindProviderDecision(false, 'provider_rejected');
    const tier = _getNekoCatMindActionTier(actionId);
    const button = context.button || _findNekoCatMindVisibleButtonForTier(tier);
    const container = _getNekoIdleReturnContainerFromButton(button);
    const journey = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const profile = journey && journey.profile ? journey.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const playgroundMove = actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE &&
        _isNekoIdleCat1PlaygroundDropActive(button);
    const playgroundYarnAction = _isNekoIdleCat1PlaygroundDropActive(button) &&
        (playgroundMove || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN);
    let chatTarget: any = null;
    if (playgroundYarnAction) {
        const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
        if (target && target.distance <= profile.target.exitDistancePx) {
            const yarn = target.yarnBody;
            chatTarget = { mode: 'playground', rect: { left: yarn.x, top: yarn.y,
                width: yarn.width, height: yarn.height } };
        }
    } else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) {
        try { chatTarget = _getNekoIdleCat1PairMoveChatTarget(); } catch (_: any) { chatTarget = null; }
    }
    const body = playgroundMove && button.__nekoIdleCat1PlaygroundDropState.bodies.get('cat');
    const catRect = playgroundMove
        ? (body ? { left: body.x, top: body.y, width: body.width, height: body.height } : null)
        : (container && container.getBoundingClientRect ? container.getBoundingClientRect() : null);
    const chatRect = chatTarget && chatTarget.rect;
    const pairMove = profile.pairMove || {};
    const minUsableDistancePx = Math.max(1, Number(pairMove.minUsableDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX);
    const maxDistancePx = Math.max(1, Number(pairMove.maxDistancePx) || _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX);
    let smallMoveSoloAvailable = false;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE && !chatTarget) {
        try { smallMoveSoloAvailable = playgroundMove ? !!body : _canNekoIdleCat1MoveSoloWithExpandedChat(); } catch (_: any) { smallMoveSoloAvailable = false; }
    }
    const catGeometryKnown = !!(catRect && catRect.width > 0 && catRect.height > 0);
    const chatGeometryKnown = !!(chatRect && chatRect.width > 0 && chatRect.height > 0);
    const geometryKnown = catGeometryKnown && (chatTarget ? chatGeometryKnown : smallMoveSoloAvailable);
    const art = button && button.querySelector ? button.querySelector('.neko-idle-return-art') : null;
    let playYarnCapability = false;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) {
        try { playYarnCapability = _canNekoCatMindControlPlayYarn(button); } catch (_: any) { playYarnCapability = false; }
    }
    const facts: any = {
        tier: _getActiveNekoIdleReturnTier(), buttonFound: !!button, returnBallVisible: _isNekoCatMindButtonContainerVisible(button),
        hasArt: !!art,
        returnBallDragBlocking: _isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking(),
        edgePeekActive: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EdgePeekActive(button),
        returnPending: _isNekoCatMindReturnPending(button) || _isAnyNekoCatMindReturnPending(),
        transitionActive: _isNekoCatMindTransitionActive(button), compactSurfaceDragging: _isNekoIdleCompactSurfaceDragging(),
        cat1PositionPresentationBusy: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button),
        independentActionActive: _isAnyNekoIdleCat1IndependentActionActive(_getNekoCatMindActionPresentationCapability(actionId)) || _isNekoCatMindAudioActionActive(),
        audioEnabled: isNekoIdleCatAudioEnabled(), ambientAudioActive: !!_nekoIdleCat1AmbientSoundState.active,
        playYarnCapability,
        sleepTierMatches: actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK
            ? _nekoIdleSleepSoundState.tier === tier : null,
        nearChat: actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN
            ? _isNekoCatMindCat1NearChat(button) : null,
        smallMove: actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE ? {
            mode: chatTarget ? (chatTarget.mode || '') : (smallMoveSoloAvailable ? 'solo' : ''),
            chatTargetAvailable: !!chatTarget, soloAvailable: smallMoveSoloAvailable, geometryKnown,
            vectorSpaceAvailable: geometryKnown && (playgroundMove
                ? _hasNekoIdleCat1PlaygroundMoveSpace(button, maxDistancePx, minUsableDistancePx)
                : _hasNekoIdleCat1MoveVectorSpace(catRect, chatTarget ? chatRect : null, maxDistancePx, minUsableDistancePx)),
            minUsableDistancePx, maxDistancePx
        } : null,
        journey: journey ? { exists: true, paused: !!journey.paused, substate: journey.substate || '',
            idleSubstate: profile.idleSubstate || '', actionSettled: !!journey.actionSettled,
            targetKind: journey.targetKind || '', pairMoveActive: !!(journey.pairMovePlan || journey.pairMoveFrame),
            pendingWalk: !!(journey.pendingWalkTimer || journey.pendingWalkReady || journey.frame) } : { exists: false }
    };
    const checks = [
        { id: 'known_action', passed: Object.values(_NEKO_CAT_MIND_ACTION_IDS).includes(actionId) },
        { id: 'return_ball_drag_free', passed: !facts.returnBallDragBlocking }, { id: 'return_not_pending', passed: !facts.returnPending },
        { id: 'edge_peek_inactive', passed: !facts.edgePeekActive },
        { id: 'transition_idle', passed: !facts.transitionActive }, { id: 'no_independent_action', passed: !facts.independentActionActive },
        { id: 'compact_surface_idle', passed: !facts.compactSurfaceDragging }, { id: 'return_ball_visible', passed: facts.returnBallVisible }
    ];
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) {
        checks.push({ id: 'return_art_ready', passed: facts.hasArt });
    }
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING) {
        checks.push({ id: 'audio_enabled', passed: facts.audioEnabled }, { id: 'ambient_audio_active', passed: facts.ambientAudioActive });
    }
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) {
        checks.push({ id: 'near_chat', passed: facts.nearChat === true }, { id: 'play_yarn_capability', passed: facts.playYarnCapability });
    }
    if (facts.smallMove) {
        const moveJourney = facts.journey || {};
        checks.push({ id: 'journey_settled_idle', passed: playgroundMove
                ? _isNekoIdleCat1PlaygroundCatPresentationStable(button) && !moveJourney.pairMoveActive
                : moveJourney.exists && !moveJourney.paused && !moveJourney.pairMoveActive && !moveJourney.pendingWalk && moveJourney.substate === moveJourney.idleSubstate && moveJourney.actionSettled },
            { id: 'not_compact_top_edge', passed: playgroundMove || moveJourney.targetKind !== _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE },
            { id: 'move_surface_available', passed: facts.smallMove.chatTargetAvailable || facts.smallMove.soloAvailable },
            { id: 'near_chat_or_solo', passed: facts.smallMove.soloAvailable || facts.nearChat === true },
            { id: 'small_move_geometry_known', passed: facts.smallMove.geometryKnown }, { id: 'move_vector_space', passed: facts.smallMove.vectorSpaceAvailable });
    }
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) {
        checks.push({ id: 'audio_enabled', passed: facts.audioEnabled }, { id: 'sleep_tier_matches', passed: facts.tier === tier }, { id: 'sleep_audio_active', passed: facts.sleepTierMatches === true });
    }
    const resourceCapability = context.resourceCapability || _getNekoCatActionResourceCapability(actionId);
    return _makeNekoCatMindProviderDecision(result.allowed === true, result.reason, Object.assign({}, result.detail || {}, {
        actionId, facts, checks, resourceCapability,
        failedCheck: result.allowed ? '' : result.reason || 'provider_rejected'
    }));
}

export function _isNekoCatMindChatTransitionActive() {
    return _isNekoCatMindTransitionActive(null);
}

export function _isNekoCatMindCat1NearChat(button?: any) {
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
        return !!(target && target.distance <= _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX);
    }
    const journey = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!journey) return false;
    const profile = journey.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    return _isNekoIdleCat1SettledOnMinimizedSide(journey, profile);
}

export function _canNekoCatMindControlPlayYarn(button?: any) {
    const currentButton = button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
    if (_isNekoIdleCat1PlaygroundDropActive(currentButton)) {
        const target = _getNekoIdleCat1PlaygroundYarnTarget(currentButton);
        return !!(target && target.distance <= _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX);
    }
    return !!(_getNekoIdleReactChatMinimizedShell() || (_getNekoIdleDesktopChatMinimizedRect() && typeof window.dispatchEvent === 'function'));
}

export function _evaluateNekoCatMindActionProvider(actionId?: any, context: any = {}) {
    if (actionId && typeof actionId === 'object') { context = actionId; actionId = context.actionId; }
    const tier = _getNekoCatMindActionTier(actionId);
    const button = context.button || _findNekoCatMindVisibleButtonForTier(tier);
    const facts: any = { tier: _getActiveNekoIdleReturnTier(), buttonFound: !!button,
        returnBallVisible: _isNekoCatMindButtonContainerVisible(button), returnPending: _isAnyNekoCatMindReturnPending(),
        transitionActive: _isNekoCatMindTransitionActive(button), compactSurfaceDragging: _isNekoIdleCompactSurfaceDragging(),
        cat1PositionPresentationBusy: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button),
        independentActionActive: _isAnyNekoIdleCat1IndependentActionActive(_getNekoCatMindActionPresentationCapability(actionId)) || _isNekoCatMindAudioActionActive(),
        edgePeekActive: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EdgePeekActive(button),
        audioEnabled: isNekoIdleCatAudioEnabled(),
        nearChat: _isNekoCatMindCat1NearChat(button) };
    let reason = '';
    if (!button) reason = 'missing_button';
    else if (facts.tier !== tier) reason = 'tier_mismatch';
    else if (_isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking()) reason = 'return_ball_drag_active';
    else if (facts.compactSurfaceDragging) reason = 'compact_surface_dragging';
    else if (facts.returnPending) reason = 'return_pending';
    else if (facts.transitionActive) reason = 'transition_active';
    else if (facts.cat1PositionPresentationBusy) reason = 'cat1_position_presentation_busy';
    else if (facts.independentActionActive) reason = 'active_independent_action';
    else if (!facts.returnBallVisible) reason = 'return_ball_not_visible';
    else if (facts.edgePeekActive) reason = 'edge_peek_active';
    else if ((actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) &&
        !button.querySelector('.neko-idle-return-art')) reason = 'missing_art';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN && !facts.nearChat) reason = 'near_chat_unavailable';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN && !_canNekoCatMindControlPlayYarn(button)) reason = 'play_yarn_unavailable';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE &&
        ((!_isNekoIdleCat1PlaygroundDropActive(button) && !button.__nekoIdleCat1Journey) ||
            !_canScheduleNekoIdleCat1PairMove(button, button.__nekoIdleCat1Journey))) reason = 'small_move_unavailable';
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING && (!facts.audioEnabled || !_nekoIdleCat1AmbientSoundState.active)) reason = facts.audioEnabled ? 'ambient_inactive' : 'audio_disabled';
    else if ((actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) &&
        (!facts.audioEnabled || _nekoIdleSleepSoundState.tier !== tier)) reason = facts.audioEnabled ? 'sleep_feedback_inactive' : 'audio_disabled';
    else if (!Object.values(_NEKO_CAT_MIND_ACTION_IDS).includes(actionId)) reason = 'unknown_action';
    return _makeNekoCatMindProviderDecision(!reason, reason || 'allowed', { actionId, facts });
}

export function _dryRunNekoCatMindCat1ButtonProvider(actionId?: any, button?: any) {
    if (!button) return _makeNekoCatMindProviderDecision(false, 'missing_button');
    if (_isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking()) return _makeNekoCatMindProviderDecision(false, 'return_ball_drag_active');
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    if (_isNekoCatMindReturnPending(button) || _isAnyNekoCatMindReturnPending()) return _makeNekoCatMindProviderDecision(false, 'return_pending');
    if (_isNekoCatMindTransitionActive(button)) return _makeNekoCatMindProviderDecision(false, 'transition_active');
    const capability = _getNekoCatMindActionPresentationCapability(actionId);
    if (_isNekoIdleCat1IndependentActionActive(button, capability) || _isAnyNekoIdleCat1IndependentActionActive(capability) || _isNekoCatMindAudioActionActive()) return _makeNekoCatMindProviderDecision(false, 'active_independent_action');
    return _evaluateNekoCatMindActionProvider(actionId, { button });
}

export function _dryRunNekoCatMindSocialPingProvider(context: any = {}) {
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    const decision = _dryRunNekoCatMindCat1ButtonProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING, context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1));
    return decision.allowed ? _evaluateNekoCatMindActionProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING, context) : decision;
}

export function _dryRunNekoCatMindPlayYarnProvider(context: any = {}) {
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    if (_isNekoCatMindChatTransitionActive()) return _makeNekoCatMindProviderDecision(false, 'transition_active');
    const button = context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
    const decision = _dryRunNekoCatMindCat1ButtonProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN, button);
    if (!decision.allowed) return decision;
    if (!_isNekoCatMindCat1NearChat(button)) return _makeNekoCatMindProviderDecision(false, 'near_chat_unavailable');
    if (!_canNekoCatMindControlPlayYarn(button)) return _makeNekoCatMindProviderDecision(false, 'play_yarn_unavailable');
    return _evaluateNekoCatMindActionProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN, context);
}

export function _dryRunNekoCatMindSmallMoveProvider(context: any = {}) {
    return _evaluateNekoCatMindActionProvider(_NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE, context);
}

export function _dryRunNekoCatMindSleepFeedbackProvider(actionId?: any, context: any = {}) {
    if (_isNekoIdleCompactSurfaceDragging()) return _makeNekoCatMindProviderDecision(false, 'compact_surface_dragging');
    if (_isNekoCatMindAudioActionActive()) return _makeNekoCatMindProviderDecision(false, 'active_independent_action');
    if (_isAnyNekoCatMindReturnPending()) return _makeNekoCatMindProviderDecision(false, 'return_pending');
    if (_isNekoCatMindTransitionActive()) return _makeNekoCatMindProviderDecision(false, 'transition_active');
    return _evaluateNekoCatMindActionProvider(actionId, context);
}

export function _dryRunNekoCatMindActionProvider(actionId?: any, context: any = {}) {
    if (actionId && typeof actionId === 'object') { context = actionId; actionId = context.actionId; }
    const normalizedActionId = typeof actionId === 'string' ? actionId : '';
    if ((normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING
        || normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK
        || normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK)
        && window.nekoActions && !window.nekoActions.capture('ambient').allowed()) {
        return _makeNekoCatMindProviderDecision(false, 'ambient_audio_unavailable');
    }
    const resourceCapability = _getNekoCatActionResourceCapability(normalizedActionId);
    if (!resourceCapability.available) {
        return _attachNekoCatMindProviderDiagnostics(normalizedActionId,
            _makeNekoCatMindProviderDecision(false, resourceCapability.reason, {
                actionId: normalizedActionId, resourceCapability
            }), Object.assign({}, context, { resourceCapability }));
    }
    context = Object.assign({}, context, { resourceCapability });
    let decision: any;
    if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK) decision = _dryRunNekoCatMindCat1ButtonProvider(normalizedActionId, context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1));
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM) decision = _dryRunNekoCatMindCat1ButtonProvider(normalizedActionId, context.button || _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1));
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) decision = _evaluateNekoCatMindActionProvider(normalizedActionId, context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING) decision = _dryRunNekoCatMindSocialPingProvider(context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) decision = _dryRunNekoCatMindPlayYarnProvider(context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE) decision = _dryRunNekoCatMindSmallMoveProvider(context);
    else if (normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || normalizedActionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) decision = _dryRunNekoCatMindSleepFeedbackProvider(normalizedActionId, context);
    else decision = _makeNekoCatMindProviderDecision(false, 'unknown_action', { actionId: normalizedActionId });
    return _attachNekoCatMindProviderDiagnostics(normalizedActionId, decision, context);
}

export function _acknowledgeNekoCatMindActionRequest(request?: any, status?: any, detail: any = {}) {
    try {
        return !!(window.nekoCatMind && typeof window.nekoCatMind.acknowledgeActionRequest === 'function' &&
            window.nekoCatMind.acknowledgeActionRequest({ requestId: request.requestId, actionId: request.actionId,
                status, reason: detail.reason || status, runId: detail.runId || '', timestamp: Date.now() }) === true);
    } catch (_: any) { return false; }
}

export function _playNekoCatMindVisualAction(button?: any, actionId?: any, actionKey?: any, defaultSource?: any, options: any = {}) {
    const profile = _getNekoIdleCat1VisualActionProfile(actionKey);
    const tier = _getNekoIdleVisualActionTier(profile);
    if (!button || !profile || tier !== _getNekoCatMindActionTier(actionId) ||
        (tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button))) return false;
    const startedAt = Date.now();
    const run: any = {
        actionId,
        runId: _nextNekoCatMindActionRunId(actionId),
        requestId: options.requestId || '',
        startedAt,
        source: options.source || defaultSource,
        tier
    };
    let resultReported = false;
    const playgroundRun = _isNekoIdleCat1PlaygroundDropActive(button);
    let acceptedReported = !playgroundRun;
    let playbackStarted = false;
    let startedReported = false;
    let pendingTerminal: any = null;
    const reportTerminal = (result?: any, detail: any = {}) => {
        if (resultReported) return;
        if (!acceptedReported) {
            if (!pendingTerminal) pendingTerminal = { result, detail };
            return;
        }
        resultReported = true;
        _dispatchNekoCatMindActionResult(run.actionId, result, {
            source: run.source,
            tier: run.tier,
            runId: run.runId,
            requestId: run.requestId,
            startedAt: run.startedAt,
            durationMs: playgroundRun && !playbackStarted ? 0 : undefined,
            reason: detail.reason || result,
            detail: { actionKey }
        });
    };
    const reportPlaybackStarted = () => {
        if (!acceptedReported || !playbackStarted || startedReported || resultReported) return;
        if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'visual-actions', {
            allowPending: true, allowOwnedActionTransition: true
        })) {
            _cancelNekoIdleCat1VisualAction(button, { reason: 'playground-unstable' });
            return;
        }
        startedReported = true;
        if (_notifyNekoCatMindRunnerStarted(options, run) === false && !resultReported) {
            _cancelNekoIdleCat1VisualAction(button, { reason: 'playground-visual-start-rejected', animate: false });
        }
    };
    const accepted = _playNekoIdleCat1VisualAction(button, actionKey, {
        onPlaybackStarted: playgroundRun ? () => {
            if (playbackStarted) return;
            playbackStarted = true;
            run.startedAt = Date.now();
            reportPlaybackStarted();
        } : undefined,
        onTerminal: reportTerminal
    });
    if (!accepted) return false;
    _notifyNekoCatMindRunnerAccepted(options, run);
    if (playgroundRun) {
        acceptedReported = true;
        if (pendingTerminal) reportTerminal(pendingTerminal.result, pendingTerminal.detail);
        else reportPlaybackStarted();
    } else {
        _notifyNekoCatMindRunnerStarted(options, run);
    }
    return true;
}

export function _playNekoCatMindIdleRandomVisualAction(button?: any, options: any = {}) {
    const tier = options.tier || _NEKO_IDLE_TIER_CAT1;
    if (!button || (tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button))) return false;
    const actionKey = _pickNekoIdleRandomVisualActionKey(tier);
    const actionId = tier === _NEKO_IDLE_TIER_CAT2 ? _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM :
        tier === _NEKO_IDLE_TIER_CAT3 ? _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM :
            _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM;
    return _playNekoCatMindVisualAction(
        button,
        actionId,
        actionKey,
        tier + '-idle-random-runner',
        options
    );
}

export function _runNekoCatMindActionRequest(request?: any) {
    if (!request || request.source !== 'cat_mind' || !request.requestId || !request.actionId || !request.tier) return;
    const actionId = request.actionId;
    const expectedTier = _getNekoCatMindActionTier(actionId);
    if (request.tier !== expectedTier) { _acknowledgeNekoCatMindActionRequest(request, 'rejected', { reason: 'request_tier_mismatch' }); return; }
    const provider = _dryRunNekoCatMindActionProvider(actionId, { source: 'cat-mind-action-adapter' });
    if (!provider.allowed) { _acknowledgeNekoCatMindActionRequest(request, 'rejected', { reason: provider.reason }); return; }
    let bound = false;
    const options: any = { source: 'cat_mind', requestId: request.requestId,
        onAccepted(run?: any) { bound = _acknowledgeNekoCatMindActionRequest(request, 'accepted', { reason: 'runner_accepted', runId: run && run.runId }) || bound; },
        onStarted(run?: any) { return _acknowledgeNekoCatMindActionRequest(request, 'started', { reason: 'runner_started', runId: run && run.runId }); } };
    const button = _findNekoCatMindVisibleButtonForTier(expectedTier);
    let accepted = false;
    if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK) accepted = _playNekoIdleCat1EatAction(button, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_IDLE_RANDOM ||
        actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_IDLE_RANDOM) accepted = _playNekoCatMindIdleRandomVisualAction(button, { ...options, tier: expectedTier });
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE) accepted = _startNekoIdleCat1PairMove(button, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN) accepted = _playNekoIdleCat1PlayAction(button, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING) accepted = _playNekoIdleCat1AmbientSound(_nekoIdleCat1AmbientSoundState.token, options);
    else if (actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK || actionId === _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK) accepted = _playNekoIdleSleepSound(expectedTier, _nekoIdleSleepSoundState.token, options);
    if (!accepted && !bound) _acknowledgeNekoCatMindActionRequest(request, 'rejected', { reason: 'runner_not_started' });
}

export function _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick(button?: any, element?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (event) {
        try { event.preventDefault(); } catch (_: any) {}
        try { event.stopPropagation(); } catch (_: any) {}
    }
    if (state && (state.draggingBodyId || state.suppressClickBodyId === 'question-block')) return true;
    _dispatchNekoIdleCat1PlaygroundQuestionBlockClick(element);
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _stopNekoIdleCat1PlaygroundPhysics(button);
        _clearNekoIdleCat1PlaygroundPointerListeners(button);
        _restoreNekoIdleCat1PlaygroundStartPositions(button);
        _releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'question-block-click', {
            preserveThoughtBubbleInput: true
        });
        _syncNekoIdleReturnCurrentArt(button);
        const tier = button.getAttribute('data-neko-idle-tier');
        _syncNekoIdleSleepSoundForTier(tier);
        _syncNekoIdleCat1AmbientSoundForTier(tier);
    }
    return true;
}

export function initIdleAssetsAndQuestion(): void {
    if (typeof window !== 'undefined') {
        window.NekoCatMindActionProviders = Object.freeze({ ACTION_IDS: _NEKO_CAT_MIND_ACTION_IDS, RESULTS: _NEKO_CAT_MIND_ACTION_RESULTS,
            isResting: _isNekoCatMindResting, watchRest: _watchNekoCatMindRest,
            dryRun: _dryRunNekoCatMindActionProvider, getRuntimeGateSnapshot: _getNekoCatMindRuntimeGateSnapshot });
        window.addEventListener(_getNekoCatMindActionRequestEventName(), function (event?: any) {
            _runNekoCatMindActionRequest(event && event.detail);
        });
    }
}
