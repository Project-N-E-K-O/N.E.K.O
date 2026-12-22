/**
 * frontend/app-shell/src/avatar/cat-playground/idle-cat-mind-observations.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/idle-cat-mind-observations.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initIdleCatMindObservations()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import {
    _NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT,
    _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX,
    _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_TIER_CAT1,
} from '../floating-controls/constants';
import { _getNekoIdleReturnContainerFromButton } from './drag/return-controls';
import { _canNekoCatMindControlPlayYarn, _isNekoCatMindCat1NearChat } from './idle-assets-and-question';
import { _normalizeNekoIdleScreenRect } from './idle-journey-and-presentation';
import { _findNekoCatMindVisibleButtonForTier } from './interaction/runtime-gates';

/**
 * Cat Mind observation adapter for avatar-side interaction facts.
 *
 * This layer may combine renderer geometry and a complete user gesture into a
 * structured observation. It never scores an action, changes journey state,
 * or starts a runner. Cat Mind remains the only layer that interprets these
 * facts as short-lived intent evidence.
 */

const _NEKO_CAT_MIND_YARN_DRAG_EVENT = 'neko:chat-yarn-user-drag';

const _NEKO_CAT_MIND_COMPACT_SURFACE_EVENT = 'neko:idle-chat-compact-surface-state';

const _NEKO_CAT_MIND_YARN_DRAG_COMPLETED = 'chat_yarn_drag_completed';

const _NEKO_CAT_MIND_YARN_DRAG_STALE_MS = 8 * 1000;

const _NEKO_CAT_MIND_YARN_SETTLE_FALLBACK_MS = 250;

const _NEKO_CAT_MIND_YARN_TERMINAL_DUPLICATE_MS = 700;

let _nekoCatMindYarnDragSequence = 0;

let _nekoCatMindYarnSettleSequence = 0;

let _nekoCatMindYarnDragSession: any = null;

let _nekoCatMindYarnDragStaleTimer = 0;

let _nekoCatMindYarnSettleTimer = 0;

let _nekoCatMindYarnDragActive = false;

let _nekoCatMindYarnSettling = false;

let _nekoCatMindYarnSettlingSessionId = '';

let _nekoCatMindLatestYarnLifecycleSourceAt = 0;

let _nekoCatMindLatestYarnLifecycleSequence = 0;

let _nekoCatMindLatestYarnLifecycleTerminal = false;

let _nekoCatMindLatestYarnTerminalSourceAt = 0;

let _nekoCatMindLatestYarnTerminalSequence = 0;

let _nekoCatMindLatestYarnDragSourceAt = 0;

let _nekoCatMindLatestYarnDragSequence = 0;

let _nekoCatMindStableYarnRectBySpace: any = Object.create(null);

let _nekoCatMindLastYarnTerminalSignature = '';

let _nekoCatMindLastYarnTerminalAt = 0;


export function _getNekoCatMindYarnObservationEventName() {
    const contract = window.NekoCatMindContract;
    const name = contract && contract.EVENT_NAMES && contract.EVENT_NAMES.OBSERVATION;
    return typeof name === 'string' && name ? name : _NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT;
}


export function _getNekoCatMindYarnDragPhase(detail?: any) {
    const explicitPhase = detail && typeof detail.phase === 'string'
        ? detail.phase.trim().toLowerCase()
        : '';
    if (explicitPhase === 'start' || explicitPhase === 'move' || explicitPhase === 'end') {
        return explicitPhase;
    }
    if (explicitPhase === 'cancel' || explicitPhase === 'blur') return 'cancel';

    const reason = detail && typeof detail.reason === 'string'
        ? detail.reason.trim().toLowerCase()
        : '';
    if (reason === 'ball-drag-start') return 'start';
    if (reason === 'ball-drag-move' ||
        reason === 'self-ball-drag-move' ||
        reason === 'self-ball-wayland-virtual-drag-move') {
        return 'move';
    }
    if (reason === 'ball-drag-end' ||
        reason === 'self-ball-drag-stop' ||
        reason === 'self-ball-wayland-drag-stop' ||
        reason === 'self-ball-wayland-virtual-drag-stop' ||
        reason === 'self-ball-force-release') {
        return 'end';
    }
    if (reason === 'ball-drag-cancel' ||
        reason === 'self-ball-wayland-virtual-drag-cancel' ||
        reason === 'self-ball-wayland-virtual-drag-blur') {
        return 'cancel';
    }
    return '';
}


export function _hasNekoCatMindYarnSessionMismatch(detail?: any) {
    const incomingSessionId = detail && typeof detail.sessionId === 'string'
        ? detail.sessionId
        : '';
    const activeSessionId = _nekoCatMindYarnDragSession && _nekoCatMindYarnDragSession.sessionId;
    return !!(incomingSessionId && activeSessionId && incomingSessionId !== activeSessionId);
}


export function _getNekoCatMindYarnCoordinateSpace(detail?: any, fallback: any = 'screen') {
    return detail && detail.coordinateSpace === 'viewport' ? 'viewport' : fallback;
}


export function _getNekoCatMindYarnRect(detail?: any) {
    return _normalizeNekoIdleScreenRect(detail && detail.screenRect);
}


export function _getNekoCatMindYarnRectCenterDistance(previousRect?: any, nextRect?: any) {
    const previous = _normalizeNekoIdleScreenRect(previousRect);
    const next = _normalizeNekoIdleScreenRect(nextRect);
    if (!previous || !next) return 0;
    const previousX = previous.left + previous.width / 2;
    const previousY = previous.top + previous.height / 2;
    const nextX = next.left + next.width / 2;
    const nextY = next.top + next.height / 2;
    return Math.hypot(nextX - previousX, nextY - previousY);
}


export function _getNekoCatMindYarnLocalRect(rect?: any, coordinateSpace?: any) {
    const normalized = _normalizeNekoIdleScreenRect(rect);
    if (!normalized) return null;
    if (coordinateSpace !== 'screen') return normalized;
    const screenLeft = Number.isFinite(Number(window.screenX))
        ? Number(window.screenX)
        : Number(window.screenLeft) || 0;
    const screenTop = Number.isFinite(Number(window.screenY))
        ? Number(window.screenY)
        : Number(window.screenTop) || 0;
    return _normalizeNekoIdleScreenRect({
        left: normalized.left - screenLeft,
        top: normalized.top - screenTop,
        width: normalized.width,
        height: normalized.height
    });
}


export function _getNekoCatMindRectGap(firstRect?: any, secondRect?: any) {
    const first = _normalizeNekoIdleScreenRect(firstRect);
    const second = _normalizeNekoIdleScreenRect(secondRect);
    if (!first || !second) return null;
    const firstRight = first.left + first.width;
    const firstBottom = first.top + first.height;
    const secondRight = second.left + second.width;
    const secondBottom = second.top + second.height;
    const horizontalGap = Math.max(0, first.left - secondRight, second.left - firstRight);
    const verticalGap = Math.max(0, first.top - secondBottom, second.top - firstBottom);
    return Math.hypot(horizontalGap, verticalGap);
}


export function _getNekoCatMindYarnCatGeometry(rect?: any, coordinateSpace?: any) {
    const button = _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
    const container = button && _getNekoIdleReturnContainerFromButton(button);
    const localYarnRect = _getNekoCatMindYarnLocalRect(rect, coordinateSpace);
    const localCatRect = container && typeof container.getBoundingClientRect === 'function'
        ? _normalizeNekoIdleScreenRect(container.getBoundingClientRect())
        : null;
    if (!localCatRect || !localYarnRect || localCatRect.width <= 0 || localCatRect.height <= 0) return null;
    const rectGap = _getNekoCatMindRectGap(localCatRect, localYarnRect);
    if (rectGap === null || !Number.isFinite(rectGap)) return null;
    return {
        // Thresholds intentionally use the established journey constants, but
        // geometry remains a read-only rectangle measurement. In particular,
        // do not call _getNekoIdleCat1Target: it commits journey approach side.
        distancePx: Math.max(0, rectGap),
        centerDistancePx: _getNekoCatMindYarnRectCenterDistance(localCatRect, localYarnRect),
        nearThresholdPx: Math.max(1, Number(_NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX) || 180),
        settledThresholdPx: Math.max(0, Number(_NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX) || 14),
        movementThresholdPx: Math.max(1, Number(_NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX) || 24)
    };
}


export function _getNekoCatMindYarnTerminalSignature(phase?: any, detail?: any, rect?: any, coordinateSpace?: any) {
    return [
        phase,
        coordinateSpace,
        detail && typeof detail.reason === 'string' ? detail.reason : '',
        detail && typeof detail.sessionId === 'string' ? detail.sessionId : '',
        rect && rect.left,
        rect && rect.top,
        rect && rect.width,
        rect && rect.height
    ].join(':');
}


export function _isNekoCatMindDuplicateYarnTerminal(signature?: any, timestamp?: any) {
    const now = Number(timestamp) || Date.now();
    if (signature && signature === _nekoCatMindLastYarnTerminalSignature &&
        now - _nekoCatMindLastYarnTerminalAt <= _NEKO_CAT_MIND_YARN_TERMINAL_DUPLICATE_MS) {
        return true;
    }
    _nekoCatMindLastYarnTerminalSignature = signature;
    _nekoCatMindLastYarnTerminalAt = now;
    return false;
}


export function _clearNekoCatMindYarnDragStaleTimer() {
    if (!_nekoCatMindYarnDragStaleTimer) return;
    window.clearTimeout(_nekoCatMindYarnDragStaleTimer);
    _nekoCatMindYarnDragStaleTimer = 0;
}


export function _clearNekoCatMindYarnSettleTimer() {
    if (!_nekoCatMindYarnSettleTimer) return;
    window.clearTimeout(_nekoCatMindYarnSettleTimer);
    _nekoCatMindYarnSettleTimer = 0;
}


export function _releaseNekoCatMindYarnGate() {
    _clearNekoCatMindYarnDragStaleTimer();
    _clearNekoCatMindYarnSettleTimer();
    _nekoCatMindYarnDragSession = null;
    _nekoCatMindYarnDragActive = false;
    _nekoCatMindYarnSettling = false;
    _nekoCatMindYarnSettlingSessionId = '';
}


// A drag belongs to one cat session and one surface. Invalidate both the
// delayed RAF and the timeout before accepting samples from the next owner.
export function _resetNekoCatMindYarnSession(timestamp?: any) {
    _nekoCatMindYarnSettleSequence += 1;
    _releaseNekoCatMindYarnGate();
    _nekoCatMindStableYarnRectBySpace = Object.create(null);
    _nekoCatMindLastYarnTerminalSignature = '';
    _nekoCatMindLastYarnTerminalAt = 0;
    _nekoCatMindLatestYarnDragSourceAt = Math.max(_nekoCatMindLatestYarnDragSourceAt, Number(timestamp) || 0);
}


export function _armNekoCatMindYarnDragStaleTimer(session?: any) {
    _clearNekoCatMindYarnDragStaleTimer();
    _nekoCatMindYarnDragStaleTimer = window.setTimeout(() => {
        _nekoCatMindYarnDragStaleTimer = 0;
        if (_nekoCatMindYarnDragSession !== session) return;
        // Lost pointer-up / cross-window terminal events must never leave the
        // provider gate closed indefinitely. A stale release is not intent.
        _nekoCatMindYarnSettleSequence += 1;
        _releaseNekoCatMindYarnGate();
    }, _NEKO_CAT_MIND_YARN_DRAG_STALE_MS);
}


export function _beginNekoCatMindYarnDragSession(detail?: any, rect?: any, coordinateSpace?: any, geometry?: any) {
    _nekoCatMindYarnSettleSequence += 1;
    _clearNekoCatMindYarnSettleTimer();
    _nekoCatMindYarnDragSequence += 1;
    const timestamp = Number(detail && detail.timestamp) || Date.now();
    const previousRect = _nekoCatMindStableYarnRectBySpace[coordinateSpace];
    const startRect = rect || previousRect || null;
    const startGeometry = geometry || _getNekoCatMindYarnCatGeometry(startRect, coordinateSpace);
    _nekoCatMindYarnSettling = false;
    _nekoCatMindYarnSettlingSessionId = '';
    _nekoCatMindYarnDragActive = true;
    const button = _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
    const journey = button?.__nekoIdleReturnSubactionState || button?.__nekoIdleCat1Journey;
    const play = button?.__nekoIdleCat1PlayActionState;
    _nekoCatMindYarnDragSession = {
        // This adapter owns the normal chat ball. Playground has its own
        // versioned body and cannot receive a second reward from a mirror.
        button,
        walk: journey?.targetKind === 'minimized-side' ? journey.walkActivity : null,
        play: play?.active ? play.playbackActivity : null,
        sessionId: typeof detail.sessionId === 'string' && detail.sessionId
            ? detail.sessionId
            : `yarn-drag:${timestamp}:${_nekoCatMindYarnDragSequence}`,
        source: typeof detail.source === 'string' && detail.source ? detail.source : 'chat-yarn',
        coordinateSpace: coordinateSpace,
        startedAt: timestamp,
        startRect: startRect,
        lastRect: startRect,
        endRect: startRect,
        startDistanceToCatPx: startGeometry ? startGeometry.distancePx : null,
        startCenterDistanceToCatPx: startGeometry ? startGeometry.centerDistancePx : null,
        minDistanceToCatPx: startGeometry ? startGeometry.distancePx : null,
        maxDistanceToCatPx: startGeometry ? startGeometry.distancePx : null,
        nearThresholdPx: startGeometry ? startGeometry.nearThresholdPx : null,
        settledThresholdPx: startGeometry ? startGeometry.settledThresholdPx : null,
        movementThresholdPx: startGeometry
            ? startGeometry.movementThresholdPx
            : Math.max(1, Number(_NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX) || 24),
        pathDistancePx: 0,
        sampleCount: startRect ? 1 : 0
    };
    _armNekoCatMindYarnDragStaleTimer(_nekoCatMindYarnDragSession);
    return _nekoCatMindYarnDragSession;
}


export function _sampleNekoCatMindYarnDragSession(session?: any, rect?: any, geometry?: any) {
    if (!session || !rect) return;
    session.pathDistancePx += _getNekoCatMindYarnRectCenterDistance(session.lastRect, rect);
    session.lastRect = rect;
    session.endRect = rect;
    session.sampleCount += 1;
    if (!geometry) return;
    const distance = Math.max(0, Number(geometry.distancePx));
    session.minDistanceToCatPx = Number.isFinite(Number(session.minDistanceToCatPx))
        ? Math.min(Number(session.minDistanceToCatPx), distance)
        : distance;
    session.maxDistanceToCatPx = Number.isFinite(Number(session.maxDistanceToCatPx))
        ? Math.max(Number(session.maxDistanceToCatPx), distance)
        : distance;
    session.nearThresholdPx = geometry.nearThresholdPx;
    session.settledThresholdPx = geometry.settledThresholdPx;
    session.movementThresholdPx = geometry.movementThresholdPx;
}


export function _makeNekoCatMindYarnDragCompletedObservation(session?: any, detail?: any, geometry?: any) {
    if (!session || !geometry) return null;
    const startDistance = Number(session.startDistanceToCatPx);
    const endDistance = Math.max(0, Number(geometry.distancePx));
    const maxDistance = Number.isFinite(Number(session.maxDistanceToCatPx))
        ? Math.max(Number(session.maxDistanceToCatPx), endDistance)
        : endDistance;
    const directApproachDistance = Number.isFinite(startDistance)
        ? startDistance - endDistance
        : 0;
    const maxApproachDistance = Math.max(0, maxDistance - endDistance);
    const movementThreshold = Math.max(
        1,
        Number(session.movementThresholdPx) || Number(_NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX) || 24
    );
    const meaningfulMovement = Math.max(
        Math.abs(directApproachDistance),
        maxApproachDistance,
        Number(session.pathDistancePx) || 0
    );
    if (meaningfulMovement < movementThreshold) return null;
    const timestamp = Number(detail && detail.timestamp) || Date.now();
    const round = (value?: any) => Math.round(Number(value) * 100) / 100;
    return {
        type: _NEKO_CAT_MIND_YARN_DRAG_COMPLETED,
        source: 'cat-yarn-observation-adapter',
        tier: _NEKO_IDLE_TIER_CAT1,
        timestamp: timestamp,
        detail: {
            sessionId: session.sessionId,
            originSource: session.source,
            userInitiated: true,
            // Cat Mind retains the first 24 fields. Reserve the settlement
            // flags here and keep optional geometry diagnostics last.
            interruptedYarn: false,
            playable: false,
            coordinateSpace: session.coordinateSpace,
            startedAt: session.startedAt,
            durationMs: Math.max(0, timestamp - session.startedAt),
            startRect: session.startRect,
            endRect: session.endRect,
            pathDistancePx: round(session.pathDistancePx),
            startDistanceToCatPx: Number.isFinite(startDistance) ? round(startDistance) : null,
            maxDistanceToCatPx: round(maxDistance),
            endDistanceToCatPx: round(endDistance),
            // The direct start-to-end change is the primary offer signal.
            // Maximum excursion and path length remain auxiliary evidence for
            // repeated near-to-near offering, never a far-to-near substitute.
            directApproachDistancePx: round(directApproachDistance),
            approachDistancePx: round(Math.max(0, directApproachDistance)),
            maxApproachDistancePx: round(maxApproachDistance),
            nearThresholdPx: geometry.nearThresholdPx,
            settledThresholdPx: geometry.settledThresholdPx,
            movementThresholdPx: movementThreshold,
            startedFarFromCat: Number.isFinite(startDistance) && startDistance >= geometry.nearThresholdPx,
            movedFarFromCatDuringDrag: maxDistance >= geometry.nearThresholdPx,
            endedNearCat: endDistance < geometry.nearThresholdPx,
            endedSettledNearCat: endDistance <= geometry.settledThresholdPx,
            startCenterDistanceToCatPx: Number.isFinite(Number(session.startCenterDistanceToCatPx))
                ? round(session.startCenterDistanceToCatPx)
                : null,
            endCenterDistanceToCatPx: round(geometry.centerDistancePx)
        }
    };
}


export function _dispatchNekoCatMindYarnDragCompleted(observation?: any) {
    if (!observation) return false;
    try {
        window.dispatchEvent(new CustomEvent(_getNekoCatMindYarnObservationEventName(), {
            detail: observation
        }));
        return true;
    } catch (_: any) {
        return false;
    }
}


export function _afterNekoCatMindYarnJourneyFrame(callback?: any) {
    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    if (pacing && typeof pacing.requestPacedFrame === 'function') {
        pacing.requestPacedFrame(() => {
            pacing.requestPacedFrame(callback);
        });
        return;
    }
    if (typeof window.requestAnimationFrame === 'function') {
        // The journey listener is registered before this adapter and queues its
        // own RAF from the same minimized-state event. A second RAF ensures its
        // geometry/state synchronization has run before the gate can reopen.
        window.requestAnimationFrame(() => {
            window.requestAnimationFrame(callback);
        });
        return;
    }
    window.setTimeout(callback, 0);
}


export function _settleNekoCatMindYarnDragSession(session?: any, detail?: any, geometry?: any, shouldDispatch?: any) {
    _clearNekoCatMindYarnDragStaleTimer();
    _nekoCatMindYarnDragSession = null;
    _nekoCatMindYarnDragActive = false;
    _nekoCatMindYarnSettling = true;
    _nekoCatMindYarnSettlingSessionId = session ? session.sessionId : '';
    const settleSequence = ++_nekoCatMindYarnSettleSequence;
    const observation = shouldDispatch
        ? _makeNekoCatMindYarnDragCompletedObservation(session, detail, geometry)
        : null;
    // A real drag can take the ball away before it reaches the offer threshold.
    const shortDrag = !observation && shouldDispatch && geometry &&
        session.pathDistancePx > _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX;
    const endedAt = Number(detail.timestamp) || Date.now();
    let finalized = false;
    const finalize = () => {
        if (finalized) return;
        if (settleSequence !== _nekoCatMindYarnSettleSequence || _nekoCatMindYarnDragActive) return;
        finalized = true;
        _clearNekoCatMindYarnSettleTimer();
        _nekoCatMindYarnSettling = false;
        _nekoCatMindYarnSettlingSessionId = '';
        if (observation || shortDrag) {
            const button = _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
            if (button && button === session.button && !button.__nekoIdleCat1PlaygroundDropState?.active) {
                const interrupted = !!(session.walk?.cancelled || session.play?.cancelled);
                if (shortDrag) {
                    // Only report the interruption. No new intent or scheduler observation.
                    if (interrupted) window.nekoCatMind?.recordYarnInteraction?.(true, endedAt);
                    return;
                }
                if (observation) {
                    observation.detail.interruptedYarn = interrupted;
                    observation.detail.playable = typeof _isNekoCatMindCat1NearChat === 'function' &&
                        _isNekoCatMindCat1NearChat(button) && _canNekoCatMindControlPlayYarn(button);
                }
            }
        }
        _dispatchNekoCatMindYarnDragCompleted(observation);
    };
    // Hidden/background pages may pause RAF. Let the normal two-frame journey
    // ordering win, but never leave the selector gate closed indefinitely.
    _nekoCatMindYarnSettleTimer = window.setTimeout(
        finalize,
        _NEKO_CAT_MIND_YARN_SETTLE_FALLBACK_MS
    );
    _afterNekoCatMindYarnJourneyFrame(finalize);
}


export function _getNekoCatMindYarnSourceUpdatedAt(detail?: any) {
    const timestamp = Number(detail && detail.timestamp);
    return Number.isFinite(timestamp) && timestamp > 0 ? timestamp : Date.now();
}


export function _getNekoCatMindYarnLifecycleSequence(detail?: any) {
    const lifecycleSequenceValue = Number(detail && detail.lifecycleSequence);
    return Number.isSafeInteger(lifecycleSequenceValue) && lifecycleSequenceValue > 0
        ? lifecycleSequenceValue
        : 0;
}


export function _compareNekoCatMindYarnOrder(sourceUpdatedAt?: any, lifecycleSequence?: any, currentSourceAt?: any, currentSequence?: any) {
    if (!(currentSourceAt > 0)) return 1;
    if (sourceUpdatedAt !== currentSourceAt) return sourceUpdatedAt < currentSourceAt ? -1 : 1;
    if (lifecycleSequence > 0 && currentSequence > 0 && lifecycleSequence !== currentSequence) {
        return lifecycleSequence < currentSequence ? -1 : 1;
    }
    return 0;
}


export function _rememberNekoCatMindYarnOrder(sourceUpdatedAt?: any, lifecycleSequence?: any, currentSourceAt?: any, currentSequence?: any) {
    const order = _compareNekoCatMindYarnOrder(
        sourceUpdatedAt,
        lifecycleSequence,
        currentSourceAt,
        currentSequence
    );
    if (order > 0) {
        return { sourceUpdatedAt, lifecycleSequence };
    }
    if (order === 0 && lifecycleSequence > 0 &&
        (currentSequence <= 0 || lifecycleSequence >= currentSequence)) {
        return { sourceUpdatedAt: currentSourceAt, lifecycleSequence };
    }
    return { sourceUpdatedAt: currentSourceAt, lifecycleSequence: currentSequence };
}


export function _acceptNekoCatMindYarnLifecycleUpdate(detail?: any, sourceUpdatedAt?: any) {
    const lifecycleSequence = _getNekoCatMindYarnLifecycleSequence(detail);
    const lifecycleTerminal = !!(detail && detail.available === false);
    const order = _compareNekoCatMindYarnOrder(
        sourceUpdatedAt,
        lifecycleSequence,
        _nekoCatMindLatestYarnLifecycleSourceAt,
        _nekoCatMindLatestYarnLifecycleSequence
    );
    if (order < 0 || (order === 0 && _nekoCatMindLatestYarnLifecycleTerminal && !lifecycleTerminal)) {
        return false;
    }
    if (order > 0) {
        _nekoCatMindLatestYarnLifecycleSourceAt = sourceUpdatedAt;
        _nekoCatMindLatestYarnLifecycleSequence = lifecycleSequence;
    } else if (lifecycleSequence > 0 &&
        (_nekoCatMindLatestYarnLifecycleSequence <= 0 ||
            lifecycleSequence >= _nekoCatMindLatestYarnLifecycleSequence)) {
        _nekoCatMindLatestYarnLifecycleSequence = lifecycleSequence;
    }
    _nekoCatMindLatestYarnLifecycleTerminal = lifecycleTerminal;
    if (lifecycleTerminal) {
        const terminalOrder = _rememberNekoCatMindYarnOrder(
            sourceUpdatedAt,
            lifecycleSequence,
            _nekoCatMindLatestYarnTerminalSourceAt,
            _nekoCatMindLatestYarnTerminalSequence
        );
        _nekoCatMindLatestYarnTerminalSourceAt = terminalOrder.sourceUpdatedAt;
        _nekoCatMindLatestYarnTerminalSequence = terminalOrder.lifecycleSequence;
    }
    return true;
}


export function _acceptNekoCatMindYarnDragUpdate(detail?: any, sourceUpdatedAt?: any) {
    const lifecycleSequence = _getNekoCatMindYarnLifecycleSequence(detail);
    if (_nekoCatMindLatestYarnTerminalSourceAt > 0 &&
        _compareNekoCatMindYarnOrder(
            sourceUpdatedAt,
            lifecycleSequence,
            _nekoCatMindLatestYarnTerminalSourceAt,
            _nekoCatMindLatestYarnTerminalSequence
        ) <= 0) {
        return false;
    }
    if (_compareNekoCatMindYarnOrder(
        sourceUpdatedAt,
        lifecycleSequence,
        _nekoCatMindLatestYarnDragSourceAt,
        _nekoCatMindLatestYarnDragSequence
    ) < 0) {
        return false;
    }
    const dragOrder = _rememberNekoCatMindYarnOrder(
        sourceUpdatedAt,
        lifecycleSequence,
        _nekoCatMindLatestYarnDragSourceAt,
        _nekoCatMindLatestYarnDragSequence
    );
    _nekoCatMindLatestYarnDragSourceAt = dragOrder.sourceUpdatedAt;
    _nekoCatMindLatestYarnDragSequence = dragOrder.lifecycleSequence;
    // A real drag phase proves availability for stale-terminal rejection, but
    // a newer geometry poll must not make this older phase itself stale.
    if (_compareNekoCatMindYarnOrder(
        sourceUpdatedAt,
        lifecycleSequence,
        _nekoCatMindLatestYarnLifecycleSourceAt,
        _nekoCatMindLatestYarnLifecycleSequence
    ) > 0) {
        _nekoCatMindLatestYarnLifecycleSourceAt = sourceUpdatedAt;
        _nekoCatMindLatestYarnLifecycleSequence = lifecycleSequence;
        _nekoCatMindLatestYarnLifecycleTerminal = false;
    }
    return true;
}


export function _handleNekoCatMindYarnDragPhase(detail?: any, fallbackCoordinateSpace: any = 'screen') {
    if (!detail || typeof detail !== 'object') return;
    const phase = _getNekoCatMindYarnDragPhase(detail);
    const coordinateSpace = _getNekoCatMindYarnCoordinateSpace(detail, fallbackCoordinateSpace);
    const sourceUpdatedAt = _getNekoCatMindYarnSourceUpdatedAt(detail);
    if (phase !== 'start' && phase && _hasNekoCatMindYarnSessionMismatch(detail)) return;
    if (detail.available === false || !phase) {
        if (!_acceptNekoCatMindYarnLifecycleUpdate(detail, sourceUpdatedAt)) return;
    } else if (!_acceptNekoCatMindYarnDragUpdate(detail, sourceUpdatedAt)) {
        return;
    }
    if (detail.available === false) {
        delete _nekoCatMindStableYarnRectBySpace[coordinateSpace];
        // An unavailable surface is a terminal lifecycle fact, not a drag
        // completion. Invalidate queued RAF settlement as well as the 8s stale
        // fallback so Cat Mind can immediately select another provider.
        _nekoCatMindYarnSettleSequence += 1;
        _releaseNekoCatMindYarnGate();
        return;
    }
    const rect = _getNekoCatMindYarnRect(detail);
    if (!phase) {
        // Poll/resize/pair-move/dock messages are stable renderer facts only;
        // they never synthesize a user gesture or queue an intent observation.
        if (rect) _nekoCatMindStableYarnRectBySpace[coordinateSpace] = rect;
        return;
    }
    const timestamp = sourceUpdatedAt;
    // Explicit ids belong to the embedded Web producer. Once a newer start has
    // replaced the active gesture, delayed phases from the old gesture must not
    // sample or settle the replacement. Desktop/Wayland phases intentionally
    // omit ids and retain their existing end-only compatibility path.
    if (phase === 'end' || phase === 'cancel') {
        const signature = _getNekoCatMindYarnTerminalSignature(phase, detail, rect, coordinateSpace);
        if (_isNekoCatMindDuplicateYarnTerminal(signature, timestamp)) {
            if (rect) _nekoCatMindStableYarnRectBySpace[coordinateSpace] = rect;
            return;
        }
    }
    const geometry = _getNekoCatMindYarnCatGeometry(rect, coordinateSpace);

    if (phase === 'start') {
        _beginNekoCatMindYarnDragSession(detail, rect, coordinateSpace, geometry);
        return;
    }
    if (phase === 'move') {
        let session = _nekoCatMindYarnDragSession;
        if (!session || session.coordinateSpace !== coordinateSpace) {
            const stableRect = _nekoCatMindStableYarnRectBySpace[coordinateSpace];
            session = _beginNekoCatMindYarnDragSession(
                detail,
                stableRect || rect,
                coordinateSpace,
                _getNekoCatMindYarnCatGeometry(stableRect || rect, coordinateSpace)
            );
        }
        _sampleNekoCatMindYarnDragSession(session, rect, geometry);
        _armNekoCatMindYarnDragStaleTimer(session);
        return;
    }

    let session = _nekoCatMindYarnDragSession;
    if (!session || session.coordinateSpace !== coordinateSpace) {
        const stableRect = _nekoCatMindStableYarnRectBySpace[coordinateSpace];
        // Native Wayland may provide only a settled/end state. The last stable
        // yarn rectangle is the factual start point; the terminal rect is end.
        session = _beginNekoCatMindYarnDragSession(
            detail,
            stableRect || rect,
            coordinateSpace,
            _getNekoCatMindYarnCatGeometry(stableRect || rect, coordinateSpace)
        );
    }
    _sampleNekoCatMindYarnDragSession(session, rect, geometry);
    if (rect) _nekoCatMindStableYarnRectBySpace[coordinateSpace] = rect;
    const shouldDispatch = phase === 'end' && detail.cancelled !== true && detail.moved !== false;
    _settleNekoCatMindYarnDragSession(session, detail, geometry, shouldDispatch);
}


export function _getNekoCatMindYarnGateSnapshot() {
    const snapshot: any = {
        yarnDragActive: _nekoCatMindYarnDragActive === true,
        yarnSettling: _nekoCatMindYarnSettling === true
    };
    const session = _nekoCatMindYarnDragSession;
    const sessionId = session && session.sessionId
        ? session.sessionId
        : _nekoCatMindYarnSettlingSessionId;
    if (sessionId) snapshot.sessionId = sessionId;
    return snapshot;
}

export function initIdleCatMindObservations(): void {
    if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
        window.NekoCatMindYarnObservationAdapter = Object.freeze({
            getGateSnapshot: _getNekoCatMindYarnGateSnapshot
        });
        const resetYarnSession = (event: any) => _resetNekoCatMindYarnSession(event.detail?.timestamp);
        window.addEventListener('neko:cat-mind:interaction-reset', resetYarnSession);
        window.addEventListener('neko:idle-cat1-playground-state', resetYarnSession);
        window.addEventListener(_NEKO_CAT_MIND_YARN_DRAG_EVENT, (event?: any) => {
            _handleNekoCatMindYarnDragPhase(event && event.detail, 'viewport');
        });
        window.addEventListener('neko:idle-chat-minimized-state', (event?: any) => {
            _handleNekoCatMindYarnDragPhase(
                event && event.detail && typeof event.detail === 'object' ? event.detail : null,
                'screen'
            );
        });
        window.addEventListener(_NEKO_CAT_MIND_COMPACT_SURFACE_EVENT, (event?: any) => {
            const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            if (!detail) return;
            // 普通 compact surface rect 不是毛线球拖拽样本，但非心跳更新必须参与
            // lifecycle 排序，防止较旧的 unavailable 随后清掉重开后的 gate/stable rect。
            if (detail.available !== false) {
                // Heartbeats only keep presentation geometry fresh. Advancing the
                // drag watermark here would discard a delayed native/Wayland phase.
                if (detail.heartbeat) return;
                const sourceUpdatedAt = _getNekoCatMindYarnSourceUpdatedAt(detail);
                _acceptNekoCatMindYarnLifecycleUpdate(detail, sourceUpdatedAt);
                return;
            }
            _handleNekoCatMindYarnDragPhase(detail, 'screen');
        });
    }
}
