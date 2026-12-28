/** Run the physics loop and own pointer capture, drop sessions and their cleanup. */

import {
    _NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SPEED_DECAY_AT_60HZ,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SWEEP_STEP_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_GRAVITY_PX_PER_SECOND2,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_MAX_DELTA_MS,
    _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_VISIBLE_INSET_RATIOS,
    _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS,
    _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX,
    _NEKO_IDLE_TIER_CAT1,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import { _getNekoDesktopVirtualElementRect } from '../../floating-controls/viewport';
import { _clearNekoIdleThoughtBubble, _getNekoIdleCat1ActiveVisualActionProfile } from '../actions/action-state';
import { _clearNekoIdleHoverPlayback } from '../drag/animation';
import { _cancelNekoIdleCat1Journey } from '../drag/journey-state';
import {
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleCat1EdgePeekActive,
} from '../drag/return-controls';
import {
    _cancelNekoIdleCat1EatAction,
    _cancelNekoIdleCat1PlayAction,
    _cancelNekoIdleCat1StretchAction,
    _cancelNekoIdleCat1VisualAction,
    _fadeOutNekoIdleCat1DragSound,
    _stopNekoIdleCat1AmbientSound,
    _syncNekoIdleCat1PlaygroundBasicPresentation,
} from '../idle-actions-and-audio';
import {
    _finishNekoIdleReturnDragAction,
    _restoreNekoIdleCat1EdgePeekBeforeDrag,
} from '../idle-drag-and-subactions';
import {
    _getNekoIdleCat1PairMoveChatTarget,
    _getNekoIdleCurrentCharacterName,
    _syncNekoIdleCat1PlaygroundPointerMovementPause,
} from '../idle-journey-and-presentation';
import {
    _getNekoGoodbyeIdleAppearance,
    _isNekoGoodbyeIdleBallButton,
    _isNekoIdleThoughtBubbleEventHit,
    _normalizeNekoIdleReturnTier,
} from '../interaction/assets-and-sound';
import {
    _clearNekoIdleCat1QuestionMark,
    _consumeNekoIdleCat1PlaygroundQuestionBlockClone,
    _setNekoIdleCat1QuestionMarkKeyboardTarget,
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton,
} from '../interaction/question-mark';
import {
    _clearNekoCatReaction,
    _consumeNekoCatReaction,
    _discardNekoCatReaction,
    _syncNekoIdleReturnCurrentArt,
} from '../journey/appearance';
import {
    _activateNekoIdleCat1PlaygroundBodyCollisionDeformation,
    _beginNekoIdleCat1PlaygroundCollisionDeformation,
    _createNekoIdleCat1PlaygroundPhysicsBody,
    _getNekoIdleCat1PlaygroundBodyCollisionRect,
    _getNekoIdleCat1PlaygroundDragResolveOptions,
    _getNekoIdleCat1PlaygroundPointerEventTime,
    _getNekoIdleCat1PlaygroundThrowAngularVelocity,
    _isNekoIdleCat1PlaygroundBodyRestRotationPending,
    _isNekoIdleCat1PlaygroundBodyRotating,
    _isNekoIdleCat1PlaygroundBodySettlingRotation,
    _normalizeNekoIdleCat1PlaygroundBodyMass,
    _reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange,
    _renderNekoIdleCat1PlaygroundCollisionDeformations,
    _resolveNekoIdleCat1PlaygroundBodyCollisions,
    _setNekoIdleCat1PlaygroundBodyPosition,
    _shouldNekoIdleCat1PlaygroundBodySettleRotation,
    _stepNekoIdleCat1PlaygroundBodyRestRotation,
    _stepNekoIdleCat1PlaygroundBodyRotation,
    _updateNekoIdleCat1PlaygroundBodyBounds,
} from './physics';
import {
    _NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES,
    _cancelNekoIdleCat1PlaygroundYarnSync,
    _captureNekoIdleCat1PlaygroundStartPositions,
    _clearNekoIdleCat1PlaygroundInteraction,
    _clearNekoIdleCat1PlaygroundPointerListeners,
    _createNekoIdleCat1PlaygroundDesktopYarnMirror,
    _createNekoIdleDragSampleSession,
    _dispatchNekoIdleCat1PlaygroundCatDragFact,
    _dispatchNekoIdleCat1PlaygroundDragState,
    _dispatchNekoIdleCat1PlaygroundState,
    _disposeNekoIdleCat1PlaygroundBody,
    _finishNekoIdleCat1PlaygroundBubblePointer,
    _getNekoIdleCat1PlaygroundActiveDesktopBody,
    _getNekoIdleCat1PlaygroundBodyForEvent,
    _getNekoIdleCat1PlaygroundPointerVelocity,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleReturnCatDragMovement,
    _prepareNekoIdleCat1PlaygroundDomYarnVisual,
    _recordNekoIdleCat1PlaygroundPointerSample,
    _refreshNekoIdleCat1PlaygroundViewportBottom,
    _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold,
    _resolveNekoIdleCat1PlaygroundPointerClient,
    _settleNekoIdleCat1PlaygroundYarnOffer,
    _startNekoIdleCat1PlaygroundPhysics,
    _stopNekoIdleCat1PlaygroundPhysics,
    _suppressNekoIdleCat1PlaygroundClick,
    _suppressNekoIdleCat1PlaygroundNonCatNativeEvent,
} from './scene';

export const _NEKO_IDLE_CAT1_GRAVITY_CAT_STORAGE_KEY = 'neko.gravityCat.enabled';

// User-tunable yarn ball mass (cat settings panel). Missing or invalid stored
// values fall back to _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS, so users who
// never touch the slider keep the original physics.
const _NEKO_IDLE_CAT1_YARN_MASS_STORAGE_KEY = 'neko.gravityCat.yarnMass';

const _NEKO_IDLE_CAT1_YARN_MASS_SETTING_MIN = 0.2;

const _NEKO_IDLE_CAT1_YARN_MASS_SETTING_MAX = 5;

let _nekoIdleCat1PlaygroundActivationSequence = 0;

let _nekoIdleCat1GravityCurrentActive = false;

let _nekoIdleCat1GravityCurrentAppearance = '';

let _nekoIdleCat1GravityCurrentTier = '';

export function _isNekoIdleCat1GravityCatEnabled() {
    try {
        return window.localStorage.getItem(_NEKO_IDLE_CAT1_GRAVITY_CAT_STORAGE_KEY) === 'true';
    } catch (_: any) {
        return false;
    }
}

export function _isNekoIdleCat1PlaygroundActiveAnywhere() {
    return _forEachNekoIdleReturnButton
        ? (() => {
            let active = false;
            _forEachNekoIdleReturnButton((button?: any) => {
                active = active || _isNekoIdleCat1PlaygroundDropActive(button);
            });
            return active;
        })()
        : false;
}

export function _requestNekoIdleCat1GravityEntry(source?: any) {
    const button = _getNekoIdleCat1PlaygroundEntryButton();
    if (!button || _isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return false;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-entry-request', {
            detail: {
                source: source || 'gravity-cat-setting',
                trigger: 'gravity-cat-setting',
                timestamp: Date.now()
            }
        }));
        return true;
    } catch (_: any) {
        return false;
    }
}

export function _handleNekoIdleCat1GravityCatActiveChange(event?: any) {
    const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
    _nekoIdleCat1GravityCurrentActive = detail.active === true;
    _nekoIdleCat1GravityCurrentAppearance = typeof detail.appearance === 'string' ? detail.appearance : '';
    _nekoIdleCat1GravityCurrentTier = typeof detail.tier === 'string' ? detail.tier : '';
    if (detail.active !== true || detail.appearance !== 'cat'
        || detail.tier !== _NEKO_IDLE_TIER_CAT1
        || !_isNekoIdleCat1GravityCatEnabled()) return;
    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const schedule = (pacing && typeof pacing.requestPacedFrame === 'function')
        ? (callback?: any) => pacing.requestPacedFrame(callback)
        : (typeof window.requestAnimationFrame === 'function'
            ? window.requestAnimationFrame
            : (callback?: any) => window.setTimeout(callback, 0));
    schedule(() => {
        if (_isNekoIdleCat1GravityCatEnabled()
            && _nekoIdleCat1GravityCurrentActive
            && _nekoIdleCat1GravityCurrentAppearance === 'cat'
            && _nekoIdleCat1GravityCurrentTier === _NEKO_IDLE_TIER_CAT1) {
            _requestNekoIdleCat1GravityEntry('gravity-cat-auto-entry');
        }
    });
}

export function _scheduleNekoIdleCat1GravityEntryRecheck() {
    // The visual-tier listener in this file runs before the presentation
    // bridge writes data-neko-idle-tier. Recheck on the next frame so a
    // return from sleep sees the restored CAT1 button.
    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const schedule = (pacing && typeof pacing.requestPacedFrame === 'function')
        ? (callback?: any) => pacing.requestPacedFrame(callback)
        : (typeof window.requestAnimationFrame === 'function'
            ? window.requestAnimationFrame
            : (callback?: any) => window.setTimeout(callback, 0));
    schedule(() => {
        if (!_isNekoIdleCat1GravityCatEnabled()) return;
        if (_getNekoGoodbyeIdleAppearance() !== 'cat') return;
        _requestNekoIdleCat1GravityEntry('gravity-cat-auto-entry');
    });
}

export function _handleNekoIdleCat1GravityCatTierChange(event?: any) {
    const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
    if (detail.type !== 'visual-tier') return;
    const tier = typeof detail.tier === 'string' ? detail.tier : '';
    if (tier) _nekoIdleCat1GravityCurrentTier = tier;
    if (tier !== _NEKO_IDLE_TIER_CAT1 || !_isNekoIdleCat1GravityCatEnabled()) return;
    _scheduleNekoIdleCat1GravityEntryRecheck();
}

export function _getNekoIdleCat1PlaygroundDropState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1PlaygroundDropState) {
        button.__nekoIdleCat1PlaygroundDropState = {
            active: false,
            released: true,
            phase: 'inactive',
            token: 0,
            frame: 0,
            button: button,
            container: null,
            targetMode: 'none',
            targetElement: null,
            targetScreenRect: null,
            start: null,
            end: null,
            lastTickAt: 0,
            bodies: new Map(),
            bodyCollisionContacts: new Set(),
            pendingDragSweepContacts: new Map(),
            draggingBodyId: '',
            lastPointerSamples: [],
            pointerSampleSession: null,
            catDragActivity: null,
            catDragActivitySequence: 0,
            yarnGesture: null,
            pendingOffer: null,
            userImpulse: null,
            userImpulsePending: false,
            entryMovedBodies: null,
            pendingYarnActivationId: '',
            pendingYarnActivationTimer: 0,
            pendingYarnActivationGeneration: 0,
            yarnGeneration: 0,
            yarnEnabled: false,
            yarnSyncToken: 0,
            yarnSyncFrame: 0,
            yarnSyncTimer: 0,
            yarnSurfaceLifecycleSequence: 0,
            yarnSurfaceUpdatedAt: 0,
            restoreChatOnExit: false,
            entryChatMinimizedObserved: false,
            gravityPxPerSecond2: _NEKO_IDLE_CAT1_PLAYGROUND_GRAVITY_PX_PER_SECOND2,
            floorY: 0,
            wallLeft: 0,
            wallRight: 0,
            maxDeltaMs: _NEKO_IDLE_CAT1_PLAYGROUND_MAX_DELTA_MS,
            disabledCapabilities: new Set(),
            restoreSnapshot: {},
            releaseReason: '',
            previousArt: '',
            entryQuestionBlockElement: null,
            pointerHandlers: [],
            pointerBodyId: '',
            pointerId: null,
            pointerOffsetX: 0,
            pointerOffsetY: 0,
            pointerStartX: 0,
            pointerStartY: 0,
            pointerMoved: false,
            thoughtBubblePointerIds: new Set(),
            suppressClickBodyId: '',
            suppressClickTimer: 0
        };
    }
    return button.__nekoIdleCat1PlaygroundDropState;
}

export function _acquireNekoIdleCat1PlaygroundDropLifecycle(button?: any, entryDetail?: any) {
    const state = _getNekoIdleCat1PlaygroundDropState(button);
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!state || !button || !container) return null;

    if (state.active) {
        _clearNekoIdleCat1QuestionMark(button);
        return state;
    }
    if (typeof _discardNekoCatReaction === 'function') _discardNekoCatReaction(button);
    state.active = true;
    state.released = false;
    state.phase = 'dropping';
    state.entryFall = true;
    // Props the user has actually moved during this entry fall.
    state.entryMovedBodies = new Set();
    _clearNekoIdleCat1PlaygroundInteraction(state);
    state.token += 1;
    state.button = button;
    state.container = container;
    state.releaseReason = '';
    state.lastTickAt = 0;
    state.start = null;
    state.end = null;
    state.bodies = new Map();
    state.bodyCollisionContacts = new Set();
    state.pendingDragSweepContacts = new Map();
    state.draggingBodyId = '';
    state.pendingYarnActivationId = '';
    state.pendingYarnActivationGeneration = 0;
    state.yarnEnabled = entryDetail && entryDetail.catOnly === true ? false : true;
    state.yarnSyncToken += 1;
    state.yarnSurfaceLifecycleSequence = 0;
    state.yarnSurfaceUpdatedAt = 0;
    state.restoreChatOnExit = !!(entryDetail && entryDetail.restoreChatOnExit);
    state.entryChatMinimizedObserved = state.restoreChatOnExit && !!_getNekoIdleCat1PairMoveChatTarget();
    if (state.pendingYarnActivationTimer) {
        clearTimeout(state.pendingYarnActivationTimer);
        state.pendingYarnActivationTimer = 0;
    }
    state.lastPointerSamples = [];
    state.pointerSampleSession = null;
    state.entryQuestionBlockElement = _consumeNekoIdleCat1PlaygroundQuestionBlockClone(button);
    state.pointerHandlers = [];
    state.disabledCapabilities = new Set(Object.keys(_NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES)
        .filter((capability?: any) => _NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES[capability] === false));
    state.restoreSnapshot = {
        entryDetail: entryDetail || null
    };

    _clearNekoIdleCat1QuestionMark(button);
    _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
    _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
    _cancelNekoIdleCat1EatAction(button, { restoreArt: false });
    _cancelNekoIdleCat1VisualAction(button, { restoreArt: false, reason: 'playground-entry' });
    _cancelNekoIdleCat1StretchAction(button, { restoreArt: false });
    _cancelNekoIdleCat1PlayAction(button, { restoreArt: false });
    _finishNekoIdleReturnDragAction(button, { restoreArt: false });
    _stopNekoIdleCat1AmbientSound();
    _fadeOutNekoIdleCat1DragSound();
    _clearNekoIdleHoverPlayback(button.querySelector('.neko-idle-return-art'));
    _clearNekoIdleThoughtBubble(button);

    // Release the screen-edge pose and hover lock before physics measures the cat.
    if (_isNekoIdleCat1EdgePeekActive(button)) {
        _restoreNekoIdleCat1EdgePeekBeforeDrag(container);
    }
    container.classList.add('is-cat1-playground-drop');
    _dispatchNekoIdleCat1PlaygroundState(button, true, 'acquire');
    return state;
}

export function _releaseNekoIdleCat1PlaygroundDropLifecycle(button?: any, reason?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state) return false;
    if (state.released) {
        if (options.preserveThoughtBubbleInput !== true) {
            state.thoughtBubblePointerIds.clear();
            if (state.suppressClickBodyId === 'thought-bubble') {
                if (state.suppressClickTimer) clearTimeout(state.suppressClickTimer);
                state.suppressClickBodyId = '';
                state.suppressClickTimer = 0;
            }
        }
        return false;
    }
    state.released = true;
    state.releaseReason = reason || 'unknown';
    if (_getNekoIdleCat1ActiveVisualActionProfile(button)?.interaction) {
        _cancelNekoIdleCat1VisualAction(button, { restoreArt: false, reason: 'playground-release' });
    }
    _clearNekoIdleCat1PlaygroundInteraction(state);
    state.entryFall = false;
    state.entryMovedBodies = null;
    _dispatchNekoIdleCat1PlaygroundCatDragFact(button, 'return-ball-drag-cancel', null, { restoreArt: false });
    if (typeof _discardNekoCatReaction === 'function') _discardNekoCatReaction(button);
    _syncNekoIdleCat1PlaygroundBasicPresentation(button);
    _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state, { notify: !state.draggingBodyId });
    if (state.draggingBodyId) _dispatchNekoIdleCat1PlaygroundDragState(false, state.draggingBodyId);
    const pointerBody = state.bodies.get(state.pointerBodyId);
    if (pointerBody && pointerBody.element && state.pointerId !== null) {
        try { pointerBody.element.releasePointerCapture(state.pointerId); } catch (_: any) {}
    }
    _stopNekoIdleCat1PlaygroundPhysics(button);
    _cancelNekoIdleCat1PlaygroundYarnSync(state);
    _clearNekoIdleCat1PlaygroundPointerListeners(button);
    if (state.container) {
        state.container.classList.remove('is-cat1-playground-drop');
        state.container.removeAttribute('data-neko-cat1-playground-dragging');
    }
    state.active = false;
    state.phase = 'inactive';
    state.token += 1;
    state.draggingBodyId = '';
    state.pointerBodyId = '';
    state.pointerId = null;
    state.pendingYarnActivationId = '';
    state.pendingYarnActivationGeneration = 0;
    if (state.pendingYarnActivationTimer) {
        clearTimeout(state.pendingYarnActivationTimer);
        state.pendingYarnActivationTimer = 0;
    }
    state.lastPointerSamples = [];
    state.pointerSampleSession = null;
    if (options.preserveThoughtBubbleInput !== true) state.thoughtBubblePointerIds.clear();
    state.start = null;
    state.end = null;
    state.entryQuestionBlockElement = null;
    state.suppressClickBodyId = '';
    if (state.suppressClickTimer) {
        clearTimeout(state.suppressClickTimer);
        state.suppressClickTimer = 0;
    }
    state.bodies.forEach((body?: any) => {
        _disposeNekoIdleCat1PlaygroundBody(state, body);
    });
    state.bodies.clear();
    if (state.bodyCollisionContacts) state.bodyCollisionContacts.clear();
    if (state.pendingDragSweepContacts) state.pendingDragSweepContacts.clear();
    state.disabledCapabilities.clear();
    // Playground owns the only render loop for free-desktop collisions too.
    // Its final teardown must clear whichever source started the visible effect.
    window.NekoCollisionDeformation?.clearCollisionDeformation(button);
    _dispatchNekoIdleCat1PlaygroundState(button, false, reason || 'release');
    state.yarnEnabled = false;
    state.restoreChatOnExit = false;
    state.entryChatMinimizedObserved = false;
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
    return true;
}

export function _removeNekoIdleCat1PlaygroundYarnBody(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !state.bodies) return false;
    const token = state.token;
    const bodies = ['yarn', 'desktop-yarn'].map((id?: any) => state.bodies.get(id)).filter(Boolean);
    let removed = false;
    bodies.forEach((body?: any) => {
        const bodyId = body.id;
        if (button.__nekoIdleCat1PlaygroundDropState !== state || !state.active || state.released ||
            state.token !== token || state.bodies.get(bodyId) !== body) return;
        if (body.actionControl) {
            _cancelNekoIdleCat1PlayAction(button, { reason: 'playground-yarn-removed', animate: false });
            if (button.__nekoIdleCat1PlaygroundDropState !== state || !state.active || state.released ||
                state.token !== token || state.bodies.get(bodyId) !== body) return;
        }
        if (state.pointerBodyId === bodyId) {
            _handleNekoIdleCat1PlaygroundPointerUp(button, {
                type: 'pointercancel',
                pointerId: state.pointerId
            });
        }
        _disposeNekoIdleCat1PlaygroundBody(state, body);
        removed = true;
    });
    if (!removed) return false;
    if (button.__nekoIdleCat1PlaygroundDropState !== state || !state.active || state.released ||
        state.token !== token || state.bodies.has('yarn') || state.bodies.has('desktop-yarn')) return true;
    state.targetMode = 'none';
    state.targetElement = null;
    state.targetScreenRect = null;
    _clearNekoIdleCat1PlaygroundPointerListeners(button);
    _installNekoIdleCat1PlaygroundPointerListeners(button);
    _startNekoIdleCat1PlaygroundPhysics(button);
    return true;
}

export function _handleNekoIdleCat1PlaygroundYarnActivationAck(event?: any) {
    const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
    const activationId = typeof detail.activationId === 'string' ? detail.activationId : '';
    if (!activationId) return false;
    let handled = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (!state || state.released || state.pendingYarnActivationId !== activationId) return;
        const activationGeneration = state.pendingYarnActivationGeneration;
        state.pendingYarnActivationId = '';
        state.pendingYarnActivationGeneration = 0;
        if (state.pendingYarnActivationTimer) {
            clearTimeout(state.pendingYarnActivationTimer);
            state.pendingYarnActivationTimer = 0;
        }
        handled = true;
        if (detail.confirmed === true) {
            state.restoreChatOnExit = false;
            state.entryChatMinimizedObserved = false;
        }
        const currentBody = state.bodies.get('yarn') || state.bodies.get('desktop-yarn');
        if (detail.confirmed === true && currentBody &&
            currentBody.yarnGeneration === activationGeneration) {
            _removeNekoIdleCat1PlaygroundYarnBody(button);
        }
    });
    return handled;
}

export function _getNekoIdleCat1PlaygroundEntryButton() {
    let selected: any = null;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (selected) return;
        const container = _getNekoIdleReturnContainerFromButton(button);
        if (!container || button.isConnected === false || container.isConnected === false
            || container.style.display === 'none' || container.style.visibility === 'hidden'
            || container.getAttribute('data-neko-return-visible') === 'false') return;
        if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1) {
            selected = button;
        }
    });
    return selected;
}

export function _requestNekoIdleCat1PlaygroundYarnTarget(detail?: any) {
    if (_getNekoIdleCat1PairMoveChatTarget()) return false;
    const timestamp = Date.now();
    const requestDetail: any = {
        reason: 'cat1-playground-entry',
        source: detail && detail.source ? detail.source : 'cat1-playground',
        trigger: detail && detail.trigger ? detail.trigger : 'cat1-question-mark',
        timestamp
    };
    let dispatched = false;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-yarn-request', {
            detail: requestDetail
        }));
        dispatched = true;
    } catch (_: any) {
        // Keep the desktop broadcast path available even if a local listener fails.
    }
    const channel = window.appInterpage && window.appInterpage.nekoBroadcastChannel;
    if (channel && typeof channel.postMessage === 'function') {
        try {
            channel.postMessage(Object.assign({
                action: 'idle_cat1_playground_yarn_request',
                lanlan_name: _getNekoIdleCurrentCharacterName()
            }, requestDetail));
            dispatched = true;
        } catch (error: any) {
            try {
                console.warn('[NekoIdleCat1] playground yarn request postMessage failed:', error && error.message ? error.message : error);
            } catch (_: any) {}
        }
    }
    return dispatched;
}

export function _dispatchNekoIdleCat1PlaygroundYarnActivate(detail?: any) {
    const activationId = `${Date.now().toString(36)}-${(++_nekoIdleCat1PlaygroundActivationSequence).toString(36)}`;
    const activateDetail: any = {
        activationId,
        reason: detail && detail.reason ? detail.reason : 'cat1-playground-yarn-click',
        source: detail && detail.source ? detail.source : 'cat1-playground',
        trigger: 'yarn-click',
        timestamp: Date.now()
    };
    let dispatched = false;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-yarn-activate', {
            detail: activateDetail
        }));
        dispatched = true;
    } catch (_: any) {}
    const channel = window.appInterpage && window.appInterpage.nekoBroadcastChannel;
    if (channel && typeof channel.postMessage === 'function') {
        try {
            channel.postMessage(Object.assign({
                action: 'idle_cat1_playground_yarn_activate',
                lanlan_name: _getNekoIdleCurrentCharacterName()
            }, activateDetail));
            dispatched = true;
        } catch (error: any) {
            try {
                console.warn('[NekoIdleCat1] playground yarn activate postMessage failed:',
                    error && error.message ? error.message : error);
            } catch (_: any) {}
        }
    }
    // Dispatch only means that a transport accepted the request. Both Web and
    // desktop must acknowledge the actual surface transition before this
    // cycle's physics body is consumed.
    return dispatched ? activationId : false;
}

export function _scheduleNekoIdleCat1PlaygroundYarnSync(button?: any, minimized?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !state.yarnEnabled) return false;
    _cancelNekoIdleCat1PlaygroundYarnSync(state);
    if (!minimized) {
        _removeNekoIdleCat1PlaygroundYarnBody(button);
        return true;
    }
    const token = state.yarnSyncToken;
    const startedAt = performance.now();
    const scheduleNext = () => {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        if (pacing && typeof pacing.requestPacedFrame === 'function') {
            state.yarnSyncFrame = pacing.requestPacedFrame(sync);
        } else if (typeof window.requestAnimationFrame === 'function') {
            state.yarnSyncFrame = window.requestAnimationFrame(sync);
        } else {
            state.yarnSyncTimer = setTimeout(sync, 20);
        }
    };
    const sync = (timestamp?: any) => {
        state.yarnSyncFrame = 0;
        state.yarnSyncTimer = 0;
        if (!state.active || state.released || !state.yarnEnabled || state.yarnSyncToken !== token) return;
        const target = _getNekoIdleCat1PairMoveChatTarget();
        if (target && _attachNekoIdleCat1PlaygroundYarnBody(button, target)) return;
        const now = Number.isFinite(timestamp) ? timestamp : performance.now();
        if (now - startedAt >= _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS) return;
        scheduleNext();
    };
    scheduleNext();
    return true;
}

export function _acceptNekoIdleCat1PlaygroundYarnSurfaceFact(state?: any, detail?: any) {
    if (!state || !detail || typeof detail !== 'object') return true;
    const sequence = Number(detail.lifecycleSequence);
    const updatedAt = Number(detail.timestamp);
    const hasSequence = Number.isFinite(sequence) && sequence > 0;
    const hasUpdatedAt = Number.isFinite(updatedAt) && updatedAt > 0;
    const previousSequence = Number(state.yarnSurfaceLifecycleSequence) || 0;
    const previousUpdatedAt = Number(state.yarnSurfaceUpdatedAt) || 0;
    if (hasUpdatedAt && previousUpdatedAt > 0) {
        if (updatedAt < previousUpdatedAt) return false;
        if (updatedAt === previousUpdatedAt && hasSequence && sequence < previousSequence) return false;
    } else if (!hasUpdatedAt && hasSequence && sequence < previousSequence) {
        return false;
    }
    if (hasSequence) state.yarnSurfaceLifecycleSequence = sequence;
    if (hasUpdatedAt) state.yarnSurfaceUpdatedAt = updatedAt;
    return true;
}

export function _isNekoIdleCat1PlaygroundTemporaryTargetUnavailability(detail?: any) {
    if (!detail || detail.available !== false) return false;
    const reason = typeof detail.reason === 'string' ? detail.reason : '';
    return reason.includes('temporary-hidden') || reason.includes('hide-all') ||
        reason.includes('model-manager');
}

export function _observeNekoIdleCat1PlaygroundChatSurface(state?: any, minimized?: any) {
    if (!state || !state.active || !state.restoreChatOnExit) return;
    if (minimized) {
        state.entryChatMinimizedObserved = true;
    } else if (state.entryChatMinimizedObserved) {
        state.restoreChatOnExit = false;
        state.entryChatMinimizedObserved = false;
    }
}

export function _handleNekoIdleCat1PlaygroundChatSurfaceModeChange(event?: any) {
    const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
    const minimized = detail.mode === 'minimized';
    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (!_acceptNekoIdleCat1PlaygroundYarnSurfaceFact(state, detail)) return;
        if (detail.mode === 'full' || detail.mode === 'compact' || minimized) {
            _observeNekoIdleCat1PlaygroundChatSurface(state, minimized);
        }
        _scheduleNekoIdleCat1PlaygroundYarnSync(button, minimized);
    });
}

export function _handleNekoIdleCat1PlaygroundChatMinimizedState(event?: any) {
    const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
    if (_isNekoIdleCat1PlaygroundTemporaryTargetUnavailability(detail)) return false;
    const minimized = detail.available !== false && detail.minimized === true;
    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (!_acceptNekoIdleCat1PlaygroundYarnSurfaceFact(state, detail)) return;
        if (detail.available === true) {
            _observeNekoIdleCat1PlaygroundChatSurface(state, minimized);
        }
        _scheduleNekoIdleCat1PlaygroundYarnSync(button, minimized);
    });
    return true;
}

export function _attachNekoIdleCat1PlaygroundYarnBody(button?: any, target?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !state.yarnEnabled || !target) return false;
    const existing = state.bodies.get('yarn') || state.bodies.get('desktop-yarn');
    if (existing) {
        const sameTarget = target.mode === state.targetMode &&
            (target.mode !== 'dom' || target.shell === state.targetElement);
        if (sameTarget) return true;
        _removeNekoIdleCat1PlaygroundYarnBody(button);
    }

    let body: any = null;
    if (target.mode === 'dom' && target.shell) {
        const visual = _prepareNekoIdleCat1PlaygroundDomYarnVisual(target.shell);
        body = _createNekoIdleCat1PlaygroundPhysicsBody('yarn', target.shell, {
            id: 'yarn',
            rect: target.rect,
            mass: _readNekoIdleCat1PlaygroundYarnMass(),
            groundHorizontalDampingAt60Hz: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ,
            rotationEnabled: true,
            rotationElement: visual && visual.rotationElement,
            rotationBehaviors: { circularRolling: { radiusScale: 1 } },
            collisionDeformationProfile: { strength: 0.5 },
            collisionDeformationElement: visual && visual.rotationElement,
            visibleInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS,
            bodyCollisionInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS
        });
        if (body) {
            body.visualCleanup = visual && visual.cleanup;
            state.targetMode = 'dom';
            state.targetElement = target.shell;
        } else if (visual && visual.cleanup) {
            visual.cleanup();
        }
    } else if (target.mode === 'desktop') {
        const visual = _createNekoIdleCat1PlaygroundDesktopYarnMirror(target.rect);
        const mirror = visual && visual.element;
        body = _createNekoIdleCat1PlaygroundPhysicsBody('desktop-yarn', mirror, {
            id: 'desktop-yarn',
            rect: target.rect,
            desktop: true,
            mass: _readNekoIdleCat1PlaygroundYarnMass(),
            groundHorizontalDampingAt60Hz: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ,
            rotationEnabled: true,
            rotationElement: visual && visual.rotationElement,
            rotationBehaviors: { circularRolling: { radiusScale: 1 } },
            collisionDeformationProfile: { strength: 0.5 },
            collisionDeformationElement: visual && visual.rotationElement,
            visibleInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS,
            bodyCollisionInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS
        });
        if (body) {
            let removed = false;
            body.visualCleanup = () => {
                if (removed) return;
                removed = true;
                if (mirror && mirror.parentNode) {
                    try { mirror.parentNode.removeChild(mirror); } catch (_: any) {}
                }
            };
            state.targetMode = 'desktop';
            state.targetElement = mirror;
            state.targetScreenRect = target.screenRect;
        } else if (mirror && mirror.parentNode) {
            try { mirror.parentNode.removeChild(mirror); } catch (_: any) {}
        }
    }
    if (!body) return false;
    state.yarnGeneration = (Number(state.yarnGeneration) || 0) + 1;
    body.yarnGeneration = state.yarnGeneration;
    _activateNekoIdleCat1PlaygroundBodyCollisionDeformation(button, body);
    state.bodies.set(body.id, body);
    if (options.refresh !== false) {
        _clearNekoIdleCat1PlaygroundPointerListeners(button);
        _installNekoIdleCat1PlaygroundPointerListeners(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
    }
    return true;
}

export function _registerNekoIdleCat1PlaygroundPhysicsBodies(button?: any, options: any = {}) {
    const state = _getNekoIdleCat1PlaygroundDropState(button);
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!state || !container) return false;
    state.bodies.clear();
    state.container = container;
    state.yarnEnabled = !options.catOnly;
    state.targetMode = 'none';
    state.targetElement = null;
    state.targetScreenRect = null;

    const body = _createNekoIdleCat1PlaygroundPhysicsBody('cat', container, {
        id: 'cat',
        mass: _NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS,
        collisionDeformationProfile: { strength: 1, renderMode: 'legacy-child' },
        collisionDeformationElement: button,
        visibleInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS
    });
    if (body) {
        _activateNekoIdleCat1PlaygroundBodyCollisionDeformation(button, body);
        state.bodies.set(body.id, body);
    }
    if (options.catOnly) {
        state.start = _captureNekoIdleCat1PlaygroundStartPositions(state);
        return state.bodies.size > 0;
    }

    _attachNekoIdleCat1PlaygroundYarnBody(
        button,
        _getNekoIdleCat1PairMoveChatTarget(),
        { refresh: false }
    );

    const questionBlockElement = state.entryQuestionBlockElement && state.entryQuestionBlockElement.isConnected
        ? state.entryQuestionBlockElement
        : null;
    if (questionBlockElement) {
        const questionBlockImage = typeof questionBlockElement.querySelector === 'function'
            ? questionBlockElement.querySelector('img')
            : null;
        const body = _createNekoIdleCat1PlaygroundPhysicsBody('question-block', questionBlockElement, {
            id: 'question-block',
            mass: _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_BODY_MASS,
            rotationEnabled: true,
            rotationElement: questionBlockImage || questionBlockElement,
            angularDamping: _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING,
            angularGroundDamping: _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING,
            rotationBehaviors: { steppedRest: { stepRad: Math.PI / 2, offsetRad: 0 } },
            collisionDeformationElement: questionBlockElement,
            visibleInsetRatios: _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_VISIBLE_INSET_RATIOS
        });
        if (body) {
            _activateNekoIdleCat1PlaygroundBodyCollisionDeformation(button, body);
            let removed = false;
            body.visualCleanup = () => {
                if (removed) return;
                removed = true;
                if (questionBlockElement && questionBlockElement.parentNode) {
                    try { questionBlockElement.parentNode.removeChild(questionBlockElement); } catch (_: any) {}
                }
            };
            state.bodies.set(body.id, body);
        } else if (questionBlockElement.parentNode) {
            try { questionBlockElement.parentNode.removeChild(questionBlockElement); } catch (_: any) {}
        }
    }
    state.start = _captureNekoIdleCat1PlaygroundStartPositions(state);
    return state.bodies.size > 0;
}

export function _stepNekoIdleCat1PlaygroundPhysics(button?: any, now?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released) return;
    const token = state.token;
    if (!state.lastTickAt) state.lastTickAt = now;
    const dt = Math.min(now - state.lastTickAt, state.maxDeltaMs) / 1000;
    state.lastTickAt = now;
    let needsNextFrame = false;
    let allGrounded = true;
    let slideExit: any = null;

    state.bodies.forEach((body?: any) => {
        if (body && body.actionControl) return;
        if (!body || body.dragging) {
            needsNextFrame = true;
            allGrounded = false;
            return;
        }
        _updateNekoIdleCat1PlaygroundBodyBounds(body);
        const supportedAboveFloor = body.grounded && body.vy === 0 && body.y < body.floorY - 0.5;
        const onCat = supportedAboveFloor && (body.id === 'yarn' || body.id === 'desktop-yarn');
        if (!_shouldNekoIdleCat1PlaygroundBodySettleRotation(body)) {
            _stepNekoIdleCat1PlaygroundBodyRotation(body, dt);
        }
        const linearActive = !body.grounded || Math.abs(body.vx) > 0.05 || Math.abs(body.vy) > 0.05;
        const windowPhysics = body.id === 'cat' && window.NekoDesktopWindowGravity?.stepBody(button, body, now);
        if (linearActive && !windowPhysics) {
            const previous: any = { x: body.x, y: body.y };
            // Gravity during a slide would turn resting contact into a bounce.
            const slidingOnSupport = onCat || (supportedAboveFloor && body.id === 'cat' &&
                window.NekoDesktopWindowGravity?.isDesktopSupported?.(body));
            if (body.grounded &&
                Math.abs(body.vx) <= _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC &&
                (slidingOnSupport || body.y >= body.floorY - 0.5)) {
                body.vx = 0;
                body.vy = 0;
                if (!slidingOnSupport) body.y = body.floorY;
            } else {
                if (!slidingOnSupport) body.vy += state.gravityPxPerSecond2 * dt;
                body.x += body.vx * dt;
                body.y += body.vy * dt;
                const customGroundDamping = body.grounded &&
                    Number.isFinite(body.groundHorizontalDampingAt60Hz)
                    ? Math.pow(body.groundHorizontalDampingAt60Hz, Math.max(0, dt * 60))
                    : null;
                body.vx *= body.grounded
                    ? (customGroundDamping === null
                        ? Math.pow(_NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING, Math.max(0, dt * 60))
                        : customGroundDamping)
                    : Math.pow(_NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING, Math.max(0, dt * 60));

                if (body.x <= body.wallLeft) {
                    if (body.vx < 0) {
                        const beforeVx = body.vx;
                        body.vx = Math.abs(body.vx) * _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION;
                        if (body.id === 'cat' && !state.entryFall) window.nekoCatMind?.recordCatImpact?.(Math.abs(body.vx - beforeVx));
                        _beginNekoIdleCat1PlaygroundCollisionDeformation(
                            button, body, 'left', Math.abs(body.vx - beforeVx), now
                        );
                    }
                    body.x = body.wallLeft;
                }

                if (body.x >= body.wallRight) {
                    if (body.vx > 0) {
                        const beforeVx = body.vx;
                        body.vx = -Math.abs(body.vx) * _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION;
                        if (body.id === 'cat' && !state.entryFall) window.nekoCatMind?.recordCatImpact?.(Math.abs(body.vx - beforeVx));
                        _beginNekoIdleCat1PlaygroundCollisionDeformation(
                            button, body, 'right', Math.abs(body.vx - beforeVx), now
                        );
                    }
                    body.x = body.wallRight;
                }

                if (Number.isFinite(body.ceilingY) && body.y <= body.ceilingY) {
                    if (body.vy < 0) {
                        const beforeVy = body.vy;
                        body.vy = Math.abs(body.vy) * _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION;
                        if (body.id === 'cat' && !state.entryFall) window.nekoCatMind?.recordCatImpact?.(Math.abs(body.vy - beforeVy));
                        _beginNekoIdleCat1PlaygroundCollisionDeformation(
                            button, body, 'up', Math.abs(body.vy - beforeVy), now
                        );
                    }
                    body.y = body.ceilingY;
                }

                if (body.y >= body.floorY) {
                    const beforeVy = body.vy;
                    body.y = body.floorY;
                    const reduceMotion = window.matchMedia
                        && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
                    const wasAirborne = !body.grounded;
                    const bouncedVy = -body.vy * _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION;
                    const nextRise = bouncedVy * dt + 0.5 * state.gravityPxPerSecond2 * dt * dt;
                    if (wasAirborne && !reduceMotion
                        && body.vy > _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC
                        && nextRise < 0) {
                        body.vy = bouncedVy;
                        body.grounded = false;
                    } else {
                        body.vy = 0;
                        body.grounded = true;
                        if (Math.abs(body.vx) <= _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC) {
                            body.vx = 0;
                        }
                    }
                    if (beforeVy > 0 && wasAirborne) {
                        if (body.id === 'cat' && !state.entryFall) window.nekoCatMind?.recordCatImpact?.(Math.abs(body.vy - beforeVy));
                        _beginNekoIdleCat1PlaygroundCollisionDeformation(
                            button, body, 'down', Math.abs(body.vy - beforeVy), now
                        );
                    }
                } else {
                    body.grounded = onCat;
                }
            }
            if (body.id === 'cat') {
                window.NekoDesktopWindowGravity?.collideDesktopBody?.(button, body, dt, previous);
                if (slidingOnSupport && body.vy === 0) {
                    body.grounded = window.NekoDesktopWindowGravity.isDesktopSupported(body);
                    if (!body.grounded && body.visibleInsetRatios && body.x !== previous.x) {
                        // Pair collisions can reverse vx before the airborne pose is applied.
                        slideExit = { hull: body.visibleInsetRatios, direction: Math.sign(body.x - previous.x) };
                    }
                }
            }
            _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: body.grounded || body.desktop });
        }
        if (onCat) {
            // Recheck after rolling and when a walk or pose change wakes physics.
            // Pressing the cat without dragging it leaves its head in place.
            const cat = state.bodies.get('cat');
            const head = cat?.grounded && state.draggingBodyId !== 'cat' &&
                _getNekoIdleCat1PlaygroundBodyCollisionRect(cat);
            const ball = _getNekoIdleCat1PlaygroundBodyCollisionRect(body);
            const overHead = !!head && !!ball && ball.right > head.left && ball.left < head.right;
            const gap = overHead ? head.top - ball.bottom : 0;
            // The walking pose lowers the head. A resting ball follows that
            // small change without landing again and interrupting the walk.
            if (overHead && gap > 0.5 && gap <= cat.height * 0.2) {
                _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y + gap, { force: body.desktop });
            } else {
                body.grounded = overHead && Math.abs(gap) <= 0.5;
            }
        }
        _stepNekoIdleCat1PlaygroundBodyRestRotation(body, dt);
        if (!body.grounded) allGrounded = false;
        const angularActive = _isNekoIdleCat1PlaygroundBodyRotating(body) ||
            _isNekoIdleCat1PlaygroundBodySettlingRotation(body) ||
            _isNekoIdleCat1PlaygroundBodyRestRotationPending(body);
        if (!body.grounded || Math.abs(body.vx) > 0.5 || Math.abs(body.vy) > 0.5 || angularActive) {
            needsNextFrame = true;
        }
    });

    const desktopCatBeforePairs = state.bodies.get('cat');
    const desktopBorderBeforePairs = desktopCatBeforePairs && !desktopCatBeforePairs.dragging
        ? { x: desktopCatBeforePairs.x, y: desktopCatBeforePairs.y }
        : null;

    // A held pointer reports no movement, so the measured drag speed fades
    // between pointer events instead of pushing at the last fling speed.
    if (state.draggingBodyId && Number.isFinite(state.dragSpeedPxPerSec) && dt > 0) {
        state.dragSpeedPxPerSec *= Math.pow(_NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SPEED_DECAY_AT_60HZ, dt * 60);
    }
    const resolvedBodyPairs = state.draggingBodyId
        ? _resolveNekoIdleCat1PlaygroundBodyCollisions(state, _getNekoIdleCat1PlaygroundDragResolveOptions(state))
        : _resolveNekoIdleCat1PlaygroundBodyCollisions(state);
    if (resolvedBodyPairs) {
        allGrounded = true;
        state.bodies.forEach((body?: any) => {
            if (!body) return;
            if (body.dragging) needsNextFrame = true;
            if (!body.grounded) allGrounded = false;
            if (!body.grounded || Math.abs(body.vx) > 0.5 || Math.abs(body.vy) > 0.5 ||
                _isNekoIdleCat1PlaygroundBodyRotating(body) ||
                _isNekoIdleCat1PlaygroundBodySettlingRotation(body) ||
                _isNekoIdleCat1PlaygroundBodyRestRotationPending(body)) {
                needsNextFrame = true;
            }
        });
    }

    if (desktopBorderBeforePairs && desktopCatBeforePairs && !desktopCatBeforePairs.dragging
        && (desktopCatBeforePairs.x !== desktopBorderBeforePairs.x || desktopCatBeforePairs.y !== desktopBorderBeforePairs.y)
        && window.NekoDesktopWindowGravity?.collideDesktopBody?.(
            button, desktopCatBeforePairs, dt, desktopBorderBeforePairs)) {
        _setNekoIdleCat1PlaygroundBodyPosition(
            desktopCatBeforePairs,
            desktopCatBeforePairs.x,
            desktopCatBeforePairs.y,
            { force: desktopCatBeforePairs.grounded || desktopCatBeforePairs.desktop }
        );
        needsNextFrame = true;
        if (!desktopCatBeforePairs.grounded) allGrounded = false;
    }

    const catBody = state.bodies.get('cat');
    // Support can disappear between frames, before this integrator runs.
    if (catBody && !catBody.dragging && catBody.grounded !== catBody.presentationGrounded) {
        _syncNekoIdleReturnCurrentArt(button);
        // A wider airborne pose must not reach back into a corner just cleared
        // by the sliding cat. Keep the trailing edge clear without adding speed.
        const hull = catBody.visibleInsetRatios;
        if (slideExit && hull && hull !== slideExit.hull && !catBody.grounded) {
            const trailing = slideExit.direction > 0 ? 'left' : 'right';
            const growth = (slideExit.hull[trailing] - hull[trailing]) * catBody.width;
            if (growth > 0) {
                const x = catBody.x + slideExit.direction * growth;
                _setNekoIdleCat1PlaygroundBodyPosition(catBody,
                    Math.max(catBody.wallLeft, Math.min(catBody.wallRight, x)), catBody.y);
            }
        }
        // The new hull may lose support or gain motion during geometry sync.
        if (!catBody.grounded) allGrounded = false;
        if (!catBody.grounded || Math.abs(catBody.vx) > 0.5 || Math.abs(catBody.vy) > 0.5) {
            needsNextFrame = true;
        }
    }
    const reduceMotion = !!(window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    if (_renderNekoIdleCat1PlaygroundCollisionDeformations(state, now, reduceMotion)) {
        needsNextFrame = true;
    }
    _syncNekoIdleCat1PlaygroundBasicPresentation(button);
    if (!state.active || state.released || state.token !== token) return;
    // Cancelling a hover may change the hull again before this RAF ends.
    if (catBody && !catBody.dragging) {
        if (!catBody.grounded) allGrounded = false;
        if (!catBody.grounded || Math.abs(catBody.vx) > 0.5 || Math.abs(catBody.vy) > 0.5) needsNextFrame = true;
    }
    if (allGrounded && (state.phase === 'dropping' || state.phase === 'ballistic')) {
        state.phase = 'settled';
        if (!state.pointerHandlers || !state.pointerHandlers.length) {
            _installNekoIdleCat1PlaygroundPointerListeners(button);
        }
    }

    if (catBody?.grounded && !catBody.dragging && Math.abs(catBody.vx) <= 0.5 && Math.abs(catBody.vy) <= 0.5) {
        state.entryFall = false;
    }
    if (state.pendingOffer) _settleNekoIdleCat1PlaygroundYarnOffer(button, state);
    // Only notify on a cat support/motion boundary. Other moving bodies
    // neither interrupt recovery nor create a Cat Mind decision opportunity.
    if (catBody) {
        const still = catBody.grounded && !catBody.dragging && Math.abs(catBody.vx) <= 0.5 &&
            Math.abs(catBody.vy) <= 0.5 &&
            !window.NekoCollisionDeformation?.isCollisionDeformationActive?.(catBody.collisionDeformationElement);
        if (typeof avatarBaseState.catMindRestChanged === 'function' && catBody.resting !== still) {
            catBody.resting = still;
            avatarBaseState.catMindRestChanged();
        }
        if (!still && button.__nekoCatReaction) _clearNekoCatReaction(button);
        if (still && button.__nekoCatReactionCauses) _consumeNekoCatReaction(button);
    }
    if (needsNextFrame) {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        const stepPhysics = (timestamp?: any) => {
            if (token !== state.token) return;
            _stepNekoIdleCat1PlaygroundPhysics(button, timestamp);
        };
        state.frame = (pacing && typeof pacing.requestPacedFrame === 'function')
            ? pacing.requestPacedFrame(stepPhysics)
            : window.requestAnimationFrame(stepPhysics);
    } else {
        state.frame = 0;
    }
}

export function _handleNekoIdleCat1PlaygroundPointerDown(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !event) return false;
    const body = _getNekoIdleCat1PlaygroundBodyForEvent(state, event);
    if (!body) return false;
    return _handleNekoIdleCat1PlaygroundPointerDownForBody(button, body, event);
}

export function _handleNekoIdleCat1PlaygroundPointerDownForBody(button?: any, body?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !body || !event) return false;
    if (event.button !== undefined && event.button !== 0) return false;
    const journey = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    const yarnGesture = body.id === 'yarn' || body.id === 'desktop-yarn' ? {
        body, generation: body.yarnGeneration, distance: 0,
        interrupted: !!body.actionControl, walk: journey?.playgroundJourney?.yarnBody === body ? journey.playgroundJourney : null
    } : null;
    if (body.actionControl) {
        _cancelNekoIdleCat1PlayAction(button, { reason: 'playground-yarn-drag', animate: false });
        if (state.released || state.bodies.get(body.id) !== body || body.actionControl) return false;
    }
    if (body.id === 'cat' && _isNekoIdleThoughtBubbleEventHit(button, event)) {
        state.thoughtBubblePointerIds.add(event.pointerId);
        return false;
    }
    if (state.pointerBodyId) return false;
    if (typeof _discardNekoCatReaction === 'function') _discardNekoCatReaction(button);
    state.thoughtBubblePointerIds.delete(event.pointerId);
    try { event.stopPropagation(); } catch (_: any) {}
    state.pointerBodyId = body.id;
    state.yarnGesture = yarnGesture;
    if (yarnGesture) state.pendingOffer = null;
    state.pointerId = event.pointerId !== undefined ? event.pointerId : null;
    state.suppressClickBodyId = '';
    if (state.suppressClickTimer) {
        clearTimeout(state.suppressClickTimer);
        state.suppressClickTimer = 0;
    }
    state.pointerMoved = false;
    const clientX = Number.isFinite(Number(event.clientX)) ? Number(event.clientX) : body.x;
    const clientY = Number.isFinite(Number(event.clientY)) ? Number(event.clientY) : body.y;
    state.pointerStartX = clientX;
    state.pointerStartY = clientY;
    // The drag speed's first sample is timed from the press, so a slow lift
    // past the drag threshold does not read as a one-frame fling.
    state.dragSpeedPxPerSec = 0;
    state.dragSpeedSampledAt = _getNekoIdleCat1PlaygroundPointerEventTime(event);
    state.dragSpeedSampledPerfAt = performance.now();
    state.pointerOffsetX = clientX - body.x;
    state.pointerOffsetY = clientY - body.y;
    body.dragging = true;
    if (body.rotationEnabled) {
        body.angularVelocity = 0;
        body.rotationSettling = false;
    }
    _syncNekoIdleCat1PlaygroundPointerMovementPause(button);
    state.lastPointerSamples = [];
    state.pointerSampleSession = _createNekoIdleDragSampleSession();
    state.lastPointerSamples = state.pointerSampleSession.samples;
    _recordNekoIdleCat1PlaygroundPointerSample(state, event, { x: clientX, y: clientY });
    // 问号方块和桌面毛线球都画在宠物页上，按下后先占住输入，和猫使用同一扇窗口。
    if ((body.id === 'question-block' || body.id === 'desktop-yarn') &&
        state.container && typeof state.container.setAttribute === 'function') {
        state.container.setAttribute('data-neko-cat1-playground-pointer', body.id);
        _dispatchNekoIdleCat1PlaygroundDragState(true, body.id);
    }
    if (body.element && typeof body.element.setPointerCapture === 'function' && event.pointerId !== undefined) {
        try { body.element.setPointerCapture(event.pointerId); } catch (_: any) {}
    }
    if (body.id === 'cat') {
        const startedAt = Date.now();
        state.catDragActivitySequence = (state.catDragActivitySequence || 0) + 1;
        state.catDragActivity = {
            activityId: `return-cat-drag-playground:${state.container.id}:${startedAt}:${state.token}:${state.catDragActivitySequence}`,
            dragSessionId: state.catDragActivitySequence,
            startedAt,
            startX: body.x,
            startY: body.y,
            lastX: body.x,
            lastY: body.y,
            pathDistancePx: 0,
            terminalReported: false
        };
        _dispatchNekoIdleCat1PlaygroundCatDragFact(button, 'return-ball-drag-start', { x: clientX, y: clientY });
    }
    return true;
}

export function _handleNekoIdleCat1PlaygroundDesktopPointerEvent(event?: any) {
    const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
    if (!detail) return false;
    const active = _getNekoIdleCat1PlaygroundActiveDesktopBody();
    if (!active || !active.body || !active.body.desktop) return false;
    const button = active.button;
    const body = active.body;
    const screenX = Number(detail.screenX);
    const screenY = Number(detail.screenY);
    if (!Number.isFinite(screenX) || !Number.isFinite(screenY)) return false;
    const pointerEvent: any = {
        type: detail.type || '',
        pointerId: detail.pointerId === null || detail.pointerId === undefined ? null : Number(detail.pointerId),
        button: Number.isFinite(Number(detail.button)) ? Number(detail.button) : 0,
        buttons: Number.isFinite(Number(detail.buttons)) ? Number(detail.buttons) : 0,
        screenX: screenX,
        screenY: screenY,
        timestamp: detail.timestamp,
        clientX: Number(detail.screenX) - (Number(window.screenX) || 0),
        clientY: Number(detail.screenY) - (Number(window.screenY) || 0),
        preventDefault() {},
        stopPropagation() {},
        stopImmediatePropagation() {}
    };
    if (pointerEvent.type === 'pointerdown') {
        return _handleNekoIdleCat1PlaygroundPointerDownForBody(button, body, pointerEvent);
    }
    if (pointerEvent.type === 'pointermove') {
        return _handleNekoIdleCat1PlaygroundPointerMove(button, pointerEvent);
    }
    if (pointerEvent.type === 'pointerup' || pointerEvent.type === 'pointercancel') {
        return _handleNekoIdleCat1PlaygroundPointerUp(button, pointerEvent);
    }
    return false;
}

export function _handleNekoIdleCat1PlaygroundPointerMove(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !state.pointerBodyId || !event) return false;
    if (state.pointerId !== null && event.pointerId !== undefined && event.pointerId !== state.pointerId) return false;
    const body = state.bodies.get(state.pointerBodyId);
    if (!body) return false;
    const pointerSession = state.pointerSampleSession;
    const pointer = _resolveNekoIdleCat1PlaygroundPointerClient(state, body, event);
    const deltaX = pointer.x - state.pointerStartX;
    const deltaY = pointer.y - state.pointerStartY;
    const firstDragSample = !state.draggingBodyId;
    const movedPastThreshold = body.id === 'cat'
        ? _isNekoIdleReturnCatDragMovement(deltaX, deltaY)
        : Math.hypot(deltaX, deltaY) > _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX;
    if (!state.draggingBodyId) {
        if (!movedPastThreshold) return true;
        try { event.stopPropagation(); } catch (_: any) {}
        state.phase = 'dragging';
        state.draggingBodyId = body.id;
        state.pointerMoved = true;
        if (state.pointerSampleSession) state.pointerSampleSession.moved = true;
        body.dragging = true;
        body.grounded = false;
        if (body.id === 'cat') {
            _dispatchNekoIdleCat1PlaygroundCatDragFact(button, 'return-ball-drag-active', pointer);
            if (!state.active || state.released || state.pointerSampleSession !== pointerSession) return true;
            _syncNekoIdleCat1PlaygroundBasicPresentation(button);
        }
        const container = state.container;
        if (container) container.setAttribute('data-neko-cat1-playground-dragging', body.id);
        _dispatchNekoIdleCat1PlaygroundDragState(true, body.id);
        _startNekoIdleCat1PlaygroundPhysics(button);
    }
    try { event.preventDefault(); } catch (_: any) {}
    const nextX = pointer.x - state.pointerOffsetX;
    const nextY = pointer.y - state.pointerOffsetY;
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    body.grounded = false;
    body.vx = 0;
    body.vy = 0;
    const clampedX = Math.max(body.wallLeft, Math.min(nextX, body.wallRight));
    const clampedY = Math.max(body.ceilingY, Math.min(nextY, body.floorY));
    // Clipping fix: the dragged body follows the pointer directly, while
    // body-body separation only ran on the next animation frame — so a fast
    // drag crossed other bodies (the yarn ball) before any collision was
    // resolved, and a step landing clear of the ball registered no hit at
    // all. Sweep the move in fixed-size substeps (no step-count cap, since
    // clampedX/clampedY stay within bounds and each substep is one cheap
    // contact pass) and run the original collision pass after each one.
    // Shares, masses, restitution and the impulse formula are untouched: this
    // only closes the event gap.
    const hasOtherBodies = state.bodies.size >= 2;
    const touchedBodies: any = new Set();
    const sweepContacts: any = new Set();
    const pushedCat = body.id === 'cat' ? null : (state.bodies.get('cat') || null);
    const sweepNow = performance.now();
    // Drag speed for the contact push: distance of this pointer step over the
    // time since the previous sample. Same-timestamp samples assume one 60Hz
    // frame. Later samples bound long pauses so a restart is measured on its
    // own step; the first sample is timed from the press without that bound,
    // because its distance covers everything moved since the press. Event
    // times are preferred (batched desktop-forwarded events arrive together),
    // but an event-time gap that is negative or far beyond the local clock's
    // gap means the two samples used different clocks, so the local clock wins.
    const dragSampleAt = _getNekoIdleCat1PlaygroundPointerEventTime(event, sweepNow);
    const dragSinceLastPerfMs = sweepNow - state.dragSpeedSampledPerfAt;
    let dragSinceLastSampleMs = dragSampleAt - state.dragSpeedSampledAt;
    if (Number.isFinite(dragSinceLastPerfMs) && (!Number.isFinite(dragSinceLastSampleMs)
        || dragSinceLastSampleMs < 0 || dragSinceLastSampleMs > dragSinceLastPerfMs + 1000)) {
        dragSinceLastSampleMs = dragSinceLastPerfMs;
    }
    const dragElapsedMs = Number.isFinite(dragSinceLastSampleMs) && dragSinceLastSampleMs > 0
        ? Math.max(4, firstDragSample ? dragSinceLastSampleMs : Math.min(100, dragSinceLastSampleMs))
        : 1000 / 60;
    const dragStepDistance = Math.hypot(clampedX - body.x, clampedY - body.y);
    // The gesture's impulse source starts at its first real displacement; a
    // first sample clamped to zero by a boundary must not use up that chance.
    if (firstDragSample) state.userImpulsePending = true;
    if (dragStepDistance > 0) {
        // Moving an unrelated prop does not make the cat's entry landing user-caused.
        if (body.id === 'cat') state.entryFall = false;
        else if (state.entryFall) state.entryMovedBodies?.add(body);
        if (state.userImpulsePending) {
            state.userImpulse = body;
            state.userImpulsePending = false;
        }
        if (state.yarnGesture?.body === body) state.yarnGesture.distance += dragStepDistance;
    }
    state.dragSpeedPxPerSec = Number.isFinite(dragStepDistance)
        ? dragStepDistance / (dragElapsedMs / 1000)
        : 0;
    state.dragSpeedSampledAt = dragSampleAt;
    state.dragSpeedSampledPerfAt = sweepNow;
    const sweepResolveOptions: any = {
        publish: false,
        preserveContacts: true,
        contacts: sweepContacts,
        catImpacts: new Map(),
        touchedBodies,
        impactAt: sweepNow,
        ..._getNekoIdleCat1PlaygroundDragResolveOptions(state)
    };
    const resolveSweepPass = () => {
        const catBefore = pushedCat && !pushedCat.dragging
            ? { x: pushedCat.x, y: pushedCat.y }
            : null;
        const resolved = _resolveNekoIdleCat1PlaygroundBodyCollisions(state, sweepResolveOptions);
        // When the drag pushes the non-dragging cat (e.g. a ball ground into
        // it), replicate the RAF path's desktop window border check so the cat
        // cannot be pushed through a window border between pointer events.
        if (catBefore && pushedCat && !pushedCat.dragging
            && (pushedCat.x !== catBefore.x || pushedCat.y !== catBefore.y)
            && window.NekoDesktopWindowGravity?.collideDesktopBody?.(button, pushedCat, 0, catBefore)) {
            touchedBodies.add(pushedCat);
        }
        return resolved;
    };
    const isContactStillTouching = (contactKey?: any, maxGapPx: any = 1) => {
        const separator = String.fromCharCode(0);
        const ids = String(contactKey || '').split(separator);
        if (ids.length !== 2) return false;
        const first = state.bodies.get(ids[0]);
        const second = state.bodies.get(ids[1]);
        if (!first || !second || first.actionControl || second.actionControl) return false;
        const firstRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(first);
        const secondRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(second);
        if (!firstRect || !secondRect) return false;
        const overlapX = Math.min(firstRect.right, secondRect.right) - Math.max(firstRect.left, secondRect.left);
        const overlapY = Math.min(firstRect.bottom, secondRect.bottom) - Math.max(firstRect.top, secondRect.top);
        return overlapX >= -maxGapPx && overlapY >= -maxGapPx;
    };
    if (hasOtherBodies) {
        if (state.pendingDragSweepContacts instanceof Map && state.pendingDragSweepContacts.size > 0) {
            state.pendingDragSweepContacts.forEach((confirmedAt?: any, contactKey?: any) => {
                if (isContactStillTouching(contactKey, 1)) return;
                const expired = !Number.isFinite(confirmedAt) ||
                    (sweepNow - confirmedAt) > _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS ||
                    !isContactStillTouching(contactKey, _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX);
                if (expired) {
                    state.pendingDragSweepContacts.delete(contactKey);
                    if (state.bodyCollisionContacts) state.bodyCollisionContacts.delete(contactKey);
                }
            });
        }
        const sweepFromX = body.x;
        const sweepFromY = body.y;
        const sweepDistance = Math.hypot(clampedX - sweepFromX, clampedY - sweepFromY);
        const sweepSteps = Number.isFinite(sweepDistance) && sweepDistance > 0
            ? Math.max(1, Math.ceil(sweepDistance / _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SWEEP_STEP_PX))
            : 1;
        // Substeps only move physics coordinates; DOM, desktop mirror and
        // pair-move bounds publish once per body per pointer event.
        for (let sweepStep = 1; sweepStep <= sweepSteps; sweepStep += 1) {
            if (sweepStep === sweepSteps) {
                body.x = clampedX;
                body.y = clampedY;
            } else {
                const sweepRatio = sweepStep / sweepSteps;
                body.x = sweepFromX + (clampedX - sweepFromX) * sweepRatio;
                body.y = sweepFromY + (clampedY - sweepFromY) * sweepRatio;
            }
            resolveSweepPass();
        }
        // Run one extra pass at the final position so a 3-body cascade cannot
        // leave a pushed body inside a third one.
        resolveSweepPass();
    } else {
        body.x = clampedX;
        body.y = clampedY;
        if (state.bodyCollisionContacts && state.bodyCollisionContacts.size > 0) {
            state.bodyCollisionContacts.clear();
        }
        if (state.pendingDragSweepContacts && state.pendingDragSweepContacts.size > 0) {
            state.pendingDragSweepContacts.clear();
        }
    }
    _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: true });
    if (body.id === 'cat') window.NekoDesktopWindowGravity?.dragBody?.(button, body);
    state.pointerMoved = state.pointerMoved || movedPastThreshold;
    _recordNekoIdleCat1PlaygroundPointerSample(state, event, {
        x: clampedX + state.pointerOffsetX,
        y: clampedY + state.pointerOffsetY
    });
    if (body.id === 'cat') {
        _dispatchNekoIdleCat1PlaygroundCatDragFact(button, 'return-ball-drag-motion', {
            x: body.x + state.pointerOffsetX, y: body.y + state.pointerOffsetY
        });
        if (!state.active || state.released || state.pointerSampleSession !== pointerSession) return true;
        _syncNekoIdleReturnCurrentArt(button);
        if (state.bodies.size >= 2) {
            // The drag art swap above can change the collision hull; resolve
            // once more against the final hull before publishing touched bodies.
            resolveSweepPass();
        }
    }
    if (state.bodies.size >= 2 && (hasOtherBodies || touchedBodies.size > 0 || sweepContacts.size > 0)) {
        const nextContacts: any = new Set();
        const pendingMap = state.pendingDragSweepContacts instanceof Map
            ? state.pendingDragSweepContacts
            : (state.pendingDragSweepContacts = new Map());
        sweepContacts.forEach((contactKey?: any) => {
            if (isContactStillTouching(contactKey, _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX)) {
                nextContacts.add(contactKey);
            }
        });
        if (state.bodyCollisionContacts && state.bodyCollisionContacts.size > 0) {
            state.bodyCollisionContacts.forEach((contactKey?: any) => {
                if (nextContacts.has(contactKey)) return;
                if (isContactStillTouching(contactKey, 1)) {
                    nextContacts.add(contactKey);
                    return;
                }
                if (pendingMap.has(contactKey)) {
                    const confirmedAt = pendingMap.get(contactKey);
                    const withinWindow = Number.isFinite(confirmedAt) &&
                        (sweepNow - confirmedAt) <= _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS;
                    if (withinWindow &&
                        isContactStillTouching(contactKey, _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX)) {
                        nextContacts.add(contactKey);
                    }
                }
            });
        }
        state.bodyCollisionContacts = nextContacts;
        pendingMap.forEach((_confirmedAt?: any, contactKey?: any) => {
            if (!nextContacts.has(contactKey)) {
                pendingMap.delete(contactKey);
            } else if (isContactStillTouching(contactKey, 1)) {
                pendingMap.set(contactKey, sweepNow);
            }
        });
        sweepContacts.forEach((contactKey?: any) => {
            if (nextContacts.has(contactKey)) pendingMap.set(contactKey, sweepNow);
        });
        touchedBodies.forEach((touchedBody?: any) => {
            if (!touchedBody || touchedBody === body || touchedBody.dragging) return;
            if (state.bodies.get(touchedBody.id) !== touchedBody) return;
            _setNekoIdleCat1PlaygroundBodyPosition(touchedBody, touchedBody.x, touchedBody.y, {
                force: touchedBody.desktop
            });
        });
    }
    sweepResolveOptions.catImpacts.forEach((change: any) => window.nekoCatMind?.recordCatImpact?.(change));
    return true;
}

export function _handleNekoIdleCat1PlaygroundPointerUp(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released) return false;
    if (_finishNekoIdleCat1PlaygroundBubblePointer(button, event)) return false;
    if (!state.pointerBodyId) return false;
    if (state.pointerId !== null && event && event.pointerId !== undefined && event.pointerId !== state.pointerId) return false;
    const body = state.bodies.get(state.pointerBodyId);
    if (!body) return false;
    const cancelled = !!(event && event.type === 'pointercancel');
    if (!state.draggingBodyId) {
        if (body.element && typeof body.element.releasePointerCapture === 'function' && event && event.pointerId !== undefined) {
            try { body.element.releasePointerCapture(event.pointerId); } catch (_: any) {}
        }
        state.pointerBodyId = '';
        state.pointerId = null;
        state.lastPointerSamples = [];
        state.pointerSampleSession = null;
        state.yarnGesture = null;
        body.dragging = false;
        _syncNekoIdleCat1PlaygroundPointerMovementPause(button);
        _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state);
        if (body.id === 'cat') window.NekoDesktopWindowGravity?.releaseBody(button, body, { admit: false });
        if (body.id === 'cat') {
            _dispatchNekoIdleCat1PlaygroundCatDragFact(button, 'return-ball-drag-cancel');
            _syncNekoIdleCat1PlaygroundBasicPresentation(button);
            _syncNekoIdleReturnCurrentArt(button);
        }
        if (!cancelled && !state.pendingYarnActivationId && (body.id === 'yarn' || body.id === 'desktop-yarn')) {
            const activationResult = _dispatchNekoIdleCat1PlaygroundYarnActivate({
                reason: 'cat1-playground-yarn-click',
                source: body.id
            });
            if (typeof activationResult === 'string') {
                state.pendingYarnActivationId = activationResult;
                state.pendingYarnActivationGeneration = Number(body.yarnGeneration) || 0;
                state.pendingYarnActivationTimer = setTimeout(() => {
                    if (state.pendingYarnActivationId !== activationResult) return;
                    state.pendingYarnActivationId = '';
                    state.pendingYarnActivationGeneration = 0;
                    state.pendingYarnActivationTimer = 0;
                }, 4000);
            }
        }
        state.lastTickAt = 0;
        _startNekoIdleCat1PlaygroundPhysics(button);
        return false;
    }
    try { if (event) event.preventDefault(); } catch (_: any) {}
    if (body.element && typeof body.element.releasePointerCapture === 'function' && event && event.pointerId !== undefined) {
        try { body.element.releasePointerCapture(event.pointerId); } catch (_: any) {}
    }
    const yarnGesture = state.yarnGesture;
    state.yarnGesture = null;
    state.userImpulsePending = false;
    if (cancelled && state.userImpulse === body) state.userImpulse = null;
    if (!cancelled && yarnGesture?.body === body && yarnGesture.generation === body.yarnGeneration && yarnGesture.distance > 0) {
        if (yarnGesture.interrupted) window.nekoCatMind?.recordYarnInteraction?.(true, Date.now());
        else if (yarnGesture.walk || yarnGesture.distance >= _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX) {
            // An approach can be cancelled on the next physics frame, after a short drag ended.
            state.pendingOffer = yarnGesture;
        }
    }
    const shouldAdmitCat = body.id === 'cat' && state.pointerMoved === true && !cancelled;
    const velocity = _getNekoIdleCat1PlaygroundPointerVelocity(state, cancelled, Date.now());
    body.vx = velocity.vx;
    body.vy = velocity.vy;
    body.angularVelocity = _getNekoIdleCat1PlaygroundThrowAngularVelocity(body, velocity, state);
    body.dragging = false;
    body.grounded = false;
    state.phase = 'ballistic';
    state.draggingBodyId = '';
    state.pointerBodyId = '';
    state.pointerId = null;
    state.pointerSampleSession = null;
    if (state.pendingDragSweepContacts) state.pendingDragSweepContacts.clear();
    _syncNekoIdleCat1PlaygroundPointerMovementPause(button);
    _suppressNekoIdleCat1PlaygroundClick(button, body.id);
    const container = state.container;
    if (container) container.removeAttribute('data-neko-cat1-playground-dragging');
    _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state, { notify: false });
    _dispatchNekoIdleCat1PlaygroundDragState(false, body.id);
    if (body.id === 'cat') {
        window.NekoDesktopWindowGravity?.releaseBody(button, body, { admit: shouldAdmitCat });
        _dispatchNekoIdleCat1PlaygroundCatDragFact(button, cancelled ? 'return-ball-drag-cancel' : 'return-ball-drag-end');
        _syncNekoIdleCat1PlaygroundBasicPresentation(button);
        _syncNekoIdleReturnCurrentArt(button);
    }
    state.lastTickAt = 0;
    _startNekoIdleCat1PlaygroundPhysics(button);
    return true;
}

export function _bindNekoIdleCat1PlaygroundBodyInput(button?: any, body?: any, bind?: any) {
    if (!body || !body.element || typeof bind !== 'function') return;
    body.element.style.pointerEvents = 'auto';
    bind(body.element, 'pointerdown', (event?: any) => {
        _handleNekoIdleCat1PlaygroundPointerDown(button, event);
    });
    if (body.id === 'cat') {
        bind(body.element, 'click', (event?: any) => {
            _handleNekoIdleCat1PlaygroundCatClick(button, event);
        });
        return;
    }
    bind(body.element, 'mousedown', _suppressNekoIdleCat1PlaygroundNonCatNativeEvent, true);
    bind(body.element, 'touchstart', _suppressNekoIdleCat1PlaygroundNonCatNativeEvent, { capture: true, passive: false });
    bind(body.element, 'click', _suppressNekoIdleCat1PlaygroundNonCatNativeEvent, true);
}

export function _installNekoIdleCat1PlaygroundPointerListeners(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released) return;
    _clearNekoIdleCat1PlaygroundPointerListeners(button);
    const bind = (element?: any, type?: any, handler?: any, options?: any) => {
        if (!element || typeof element.addEventListener !== 'function') return;
        element.addEventListener(type, handler, options || false);
        state.pointerHandlers.push({ element, type, handler, options: options || false });
    };
    state.bodies.forEach((body?: any) => {
        _bindNekoIdleCat1PlaygroundBodyInput(button, body, bind);
    });
    bind(document, 'pointermove', (event?: any) => {
        _handleNekoIdleCat1PlaygroundPointerMove(button, event);
    });
    bind(document, 'pointerup', (event?: any) => {
        _handleNekoIdleCat1PlaygroundPointerUp(button, event);
    });
    bind(document, 'pointercancel', (event?: any) => {
        _handleNekoIdleCat1PlaygroundPointerUp(button, event);
    });
    bind(window, 'resize', () => {
        if (!_isNekoIdleCat1PlaygroundDropActive(button)) return;
        _refreshNekoIdleCat1PlaygroundViewportBottom();
        state.bodies.forEach(_reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange);
        _startNekoIdleCat1PlaygroundPhysics(button);
    });
}

export function _dispatchNekoIdleReturnClickFromButton(button?: any) {
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!button || !container) return false;
    const commitReturn = () => {
        // Confirmation may stay open while the cat moves. Read the final
        // virtual rect only when the reliable visit exit has completed.
        const rect = _getNekoDesktopVirtualElementRect(container)
            || container.getBoundingClientRect();
        const prefix = button.id && button.id.endsWith('-btn-return')
            ? button.id.slice(0, -'-btn-return'.length)
            : 'avatar';
        const event = new CustomEvent(`${prefix}-return-click`, {
            detail: {
                returnButtonRect: {
                    left: rect.left,
                    top: rect.top,
                    width: rect.width,
                    height: rect.height
                }
            }
        });
        if (
            typeof window.playNekoModelCatTransition === 'function' &&
            !_isNekoGoodbyeIdleBallButton(button)
        ) {
            window.playNekoModelCatTransition({
                direction: 'cat-to-model',
                anchorRect: rect,
                coverRect: window._savedGoodbyeRect || null,
                container: container
            }).catch((error?: any) => {
                console.warn('[AvatarButtonMixin] model/cat return transition failed:', error);
                container.removeAttribute('data-neko-model-cat-transitioning');
            });
        }
        window.dispatchEvent(event);
        return true;
    };
    if (_guardNekoVisitCatReturn(commitReturn)) return true;
    return commitReturn();
}

export function _guardNekoVisitCatReturn(commitReturn?: any) {
    const visitCatScene = window.nekoVisitCatScene;
    if (visitCatScene && typeof visitCatScene.isActive === 'function'
        && visitCatScene.isActive()
        && typeof visitCatScene.guardModelReturn === 'function'
        && visitCatScene.guardModelReturn(commitReturn)) {
        return true;
    }
    return false;
}

export function _handleNekoIdleCat1PlaygroundCatClick(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (state && state.suppressClickBodyId === 'thought-bubble') {
        if (event) {
            try { event.preventDefault(); } catch (_: any) {}
            try { event.stopPropagation(); } catch (_: any) {}
        }
        return true;
    }
    if (!_isNekoIdleCat1PlaygroundDropActive(button)) return false;
    if (_isNekoIdleThoughtBubbleEventHit(button, event)) return false;
    if (state && (state.draggingBodyId || state.suppressClickBodyId === 'cat')) {
        if (event) {
            try { event.preventDefault(); } catch (_: any) {}
            try { event.stopPropagation(); } catch (_: any) {}
        }
        return true;
    }
    if (event) {
        try { event.preventDefault(); } catch (_: any) {}
        try { event.stopPropagation(); } catch (_: any) {}
    }
    const commitReturn = () => {
        _stopNekoIdleCat1PlaygroundPhysics(button);
        _clearNekoIdleCat1PlaygroundPointerListeners(button);
        _releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'cat-click');
        _dispatchNekoIdleReturnClickFromButton(button);
    };
    if (!_guardNekoVisitCatReturn(commitReturn)) commitReturn();
    return true;
}

export function _normalizeNekoIdleCat1PlaygroundYarnMassSetting(mass?: any) {
    const value = typeof mass === 'string' ? Number.parseFloat(mass) : Number(mass);
    if (!Number.isFinite(value)) return null;
    return Math.max(_NEKO_IDLE_CAT1_YARN_MASS_SETTING_MIN, Math.min(_NEKO_IDLE_CAT1_YARN_MASS_SETTING_MAX, value));
}

export function _readNekoIdleCat1PlaygroundYarnMass() {
    let raw: any = null;
    try {
        raw = window.localStorage.getItem(_NEKO_IDLE_CAT1_YARN_MASS_STORAGE_KEY);
    } catch (_: any) {
        raw = null;
    }
    if (raw === null || raw === undefined || raw === '') return _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS;
    const value = _normalizeNekoIdleCat1PlaygroundYarnMassSetting(raw);
    return value === null ? _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS : value;
}

// Live-apply a yarn mass to every active playground yarn body (in-page yarn
// and its desktop mirror), through the same normalizer body creation uses.
export function _applyNekoIdleCat1PlaygroundYarnMass(mass?: any) {
    const normalizedMass = _normalizeNekoIdleCat1PlaygroundBodyMass(mass);
    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (!state || !state.bodies) return;
        ['yarn', 'desktop-yarn'].forEach((bodyId?: any) => {
            const yarnBody = state.bodies.get(bodyId);
            if (!yarnBody) return;
            yarnBody.mass = normalizedMass;
            yarnBody.inverseMass = 1 / normalizedMass;
        });
    });
}

export function _setNekoIdleCat1PlaygroundYarnMass(mass?: any) {
    const normalized = _normalizeNekoIdleCat1PlaygroundYarnMassSetting(mass);
    const value = normalized === null ? _readNekoIdleCat1PlaygroundYarnMass() : normalized;
    try {
        window.localStorage.setItem(_NEKO_IDLE_CAT1_YARN_MASS_STORAGE_KEY, String(value));
    } catch (_: any) {}
    _applyNekoIdleCat1PlaygroundYarnMass(value);
    return value;
}

// Another window of the same origin (Electron multi-window) changed the
// setting: follow it here as well.
export function _handleNekoIdleCat1PlaygroundYarnMassStorage(event?: any) {
    // A null key is localStorage.clear() in another window: the setting is gone too.
    if (!event || (event.key !== null && event.key !== _NEKO_IDLE_CAT1_YARN_MASS_STORAGE_KEY)) return;
    _applyNekoIdleCat1PlaygroundYarnMass(_readNekoIdleCat1PlaygroundYarnMass());
}
