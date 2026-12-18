/**
 * frontend/app-shell/src/avatar/cat-playground/idle-playground.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/idle-playground.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initIdlePlayground()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { avatarBaseState } from '../floating-controls/state';
import {
    _cancelNekoIdleCat1EatAction,
    _cancelNekoIdleCat1PlayAction,
    _cancelNekoIdleCat1StretchAction,
    _cancelNekoIdleCat1VisualAction,
    _clearNekoIdleThoughtBubble,
    _fadeOutNekoIdleCat1DragSound,
    _getNekoIdleCat1ActiveVisualActionProfile,
    _getNekoIdleCat1EatActionAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrl,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1VisualActionActive,
    _stopNekoIdleCat1AmbientSound,
    _syncNekoIdleCat1AmbientSoundForTier,
    _syncNekoIdleCat1PlaygroundBasicPresentation,
    _syncNekoIdleSleepSoundForTier,
} from './idle-actions-and-audio';
import {
    _clearNekoIdleCat1PlaygroundQuestionBlockClone,
    _clearNekoIdleCat1QuestionMark,
    _consumeNekoIdleCat1PlaygroundQuestionBlockClone,
    _createNekoIdleCat1PlaygroundQuestionBlockCloneFromScreenRect,
    _getNekoGoodbyeIdleAppearance,
    _getNekoIdleCat1QuestionMarkAssetUrl,
    _getNekoIdleCat1StretchAssetUrl,
    _getNekoIdleReturnAssetVersionSuffix,
    _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick,
    _isNekoGoodbyeIdleBallButton,
    _isNekoIdlePresentationTransitionActive,
    _isNekoIdleReturnPending,
    _isNekoIdleThoughtBubbleEventHit,
    _normalizeNekoIdleReturnTier,
    _setNekoIdleCat1QuestionMarkKeyboardTarget,
    _storeNekoIdleCat1PlaygroundQuestionBlockClone,
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton,
} from './idle-assets-and-question';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _cancelNekoIdleCat1Journey,
    _clearNekoIdleHoverPlayback,
    _finishNekoIdleReturnDragAction,
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnButtonFromContainer,
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleAnimationRestartUrlForSource,
    _isNekoIdleCat1EdgePeekActive,
    _restoreNekoIdleCat1EdgePeekBeforeDrag,
} from './idle-drag-and-subactions';
import {
    _appendNekoIdleCat1PlaygroundMoveActivityPoint,
    _applyNekoIdleReturnPresentation,
    _clearNekoCatReaction,
    _consumeNekoCatReaction,
    _discardNekoCatReaction,
    _dispatchNekoIdleDesktopChatPairMoveBounds,
    _dispatchNekoIdleReturnBallManualMove,
    _getNekoIdleCat1PairMoveChatTarget,
    _getNekoIdleCurrentLanlanName,
    _getNekoIdleVisibleElementRect,
    _isNekoIdleCat1PlaygroundMovePlanCurrent,
    _makeNekoIdleCat1SideTarget,
    _setNekoIdleCat1PairMoveChatPosition,
    _syncNekoIdleCat1PlaygroundPointerMovementPause,
    _syncNekoIdleReturnCurrentArt,
} from './idle-journey-and-presentation';
import {
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION,
    _NEKO_IDLE_CAT1_PLAYGROUND_CAT_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_CAT_VISIBLE_INSET_RATIOS,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_MIN_VELOCITY_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_SPEED_FACTOR,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SPEED_DECAY_AT_60HZ,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_SWEEP_STEP_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_RESTITUTION,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_GRAVITY_PX_PER_SECOND2,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_HORIZONTAL_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_MAX_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_MAX_DELTA_MS,
    _NEKO_IDLE_CAT1_PLAYGROUND_MIN_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_MIN_CLICK_DRAG_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE,
    _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_QUESTION_BLOCK_VISIBLE_INSET_RATIOS,
    _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD,
    _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_WALL_RESTITUTION,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_COLLISION_INSET_RATIOS,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_GROUND_DAMPING_AT_60HZ,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_VISIBLE_INSET_RATIOS,
    _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX,
    _NEKO_IDLE_TIER_CAT1,
} from '../floating-controls/constants';
import { _getNekoDesktopVirtualElementRect } from '../floating-controls/core';
const _NEKO_IDLE_CAT1_GRAVITY_CAT_STORAGE_KEY = 'neko.gravityCat.enabled';

// User-tunable yarn ball mass (cat settings panel). Missing or invalid stored
// values fall back to _NEKO_IDLE_CAT1_PLAYGROUND_YARN_BODY_MASS, so users who
// never touch the slider keep the original physics.
const _NEKO_IDLE_CAT1_YARN_MASS_STORAGE_KEY = 'neko.gravityCat.yarnMass';

const _NEKO_IDLE_CAT1_YARN_MASS_SETTING_MIN = 0.2;

const _NEKO_IDLE_CAT1_YARN_MASS_SETTING_MAX = 5;

const _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER = 'idle-cat1-playground';

const _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_TARGET_CLASS = 'neko-playground-collision-deformation-target';

let _nekoIdleCat1PlaygroundActivationSequence = 0;

let _nekoIdleCat1GravityCurrentActive = false;

let _nekoIdleCat1GravityCurrentAppearance = '';

let _nekoIdleCat1GravityCurrentTier = '';

const _NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES: any = Object.freeze({
    'playground-physics': true,
    'playground-drag': true,
    'cat-click-exit': true,
    'release-cleanup': true,
    'hover': 'settled',
    'idle-feedback': 'settled',
    'thought-bubble': 'settled',
    'cat1-state-switch': false,
    'return-art-source': false,
    'return-container-position': false,
    'question-mark-keyboard': false,
    'question-mark-entry': false,
    'ordinary-drag': false,
    'return-ball-drag': false,
    'random-actions': 'settled',
    'small-move': 'settled',
    'journey': 'settled',
    'pair-move': 'settled',
    'eat': 'settled',
    'stretch': 'settled',
    'visual-actions': 'settled',
    'play': 'settled',
    'edge-peek': false,
    'compact-follow': false,
    'dock-return-goodbye': false
});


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


export function _setNekoIdleCat1GravityCatEnabled(enabled?: any) {
    const next = enabled === true;
    try {
        window.localStorage.setItem(_NEKO_IDLE_CAT1_GRAVITY_CAT_STORAGE_KEY, next ? 'true' : 'false');
    } catch (_: any) {}
    if (next) {
        // Read the visible CAT1 at click time; cached lifecycle events may have
        // fired before this panel opened, and appearance alone is a preference.
        const button = _getNekoIdleCat1PlaygroundEntryButton();
        if (button && _getNekoGoodbyeIdleAppearance() === 'cat') {
            _requestNekoIdleCat1GravityEntry('gravity-cat-setting');
        }
    } else {
        _releaseAllNekoIdleCat1PlaygroundDropLifecycles('gravity-cat-disabled', { restorePresentation: true });
    }
    try {
        window.dispatchEvent(new CustomEvent('neko:gravity-cat-setting-changed', {
            detail: { enabled: next, timestamp: Date.now() }
        }));
    } catch (_: any) {}
    return next;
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


export function _dispatchNekoIdleCat1PlaygroundState(button?: any, active?: any, reason?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    const detail: any = {
        active: !!active,
        reason: reason || (active ? 'active' : 'inactive'),
        source: 'cat1-playground',
        yarnEnabled: !!(state && state.yarnEnabled),
        restoreChatOnExit: Object.prototype.hasOwnProperty.call(options, 'restoreChatOnExit')
            ? options.restoreChatOnExit === true
            : !!(state && state.restoreChatOnExit),
        timestamp: Date.now()
    };
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-state', {
            detail
        }));
    } catch (_: any) {}
}


export function _clearNekoIdleCat1PlaygroundInteraction(state?: any) {
    state.yarnGesture = null;
    state.pendingOffer = null;
    state.userImpulse = null;
    state.userImpulsePending = false;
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


export function _disposeNekoIdleCat1PlaygroundBody(state?: any, body?: any) {
    if (!body) return false;
    if (state?.yarnGesture?.body === body) state.yarnGesture = null;
    if (state?.pendingOffer?.body === body) state.pendingOffer = null;
    if (state?.userImpulse === body) state.userImpulse = null;
    if (typeof body.collisionDeformationCleanup === 'function') {
        body.collisionDeformationCleanup();
        body.collisionDeformationCleanup = null;
    }
    if (typeof body.visualCleanup === 'function') {
        body.visualCleanup();
        body.visualCleanup = null;
    }
    if (body.desktop && body.element && body.element.parentNode) {
        try { body.element.parentNode.removeChild(body.element); } catch (_: any) {}
    }
    if (state && state.bodies && state.bodies.get(body.id) === body) {
        state.bodies.delete(body.id);
    }
    if (state && state.bodyCollisionContacts) {
        const bodyId = String(body.id || '');
        state.bodyCollisionContacts.forEach((contactKey?: any) => {
            if (String(contactKey).split('\u0000').includes(bodyId)) {
                state.bodyCollisionContacts.delete(contactKey);
            }
        });
    }
    if (state && state.pendingDragSweepContacts) {
        const bodyId = String(body.id || '');
        state.pendingDragSweepContacts.forEach((_confirmedAt?: any, contactKey?: any) => {
            if (String(contactKey).split('\u0000').includes(bodyId)) {
                state.pendingDragSweepContacts.delete(contactKey);
            }
        });
    }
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


export function _switchNekoIdleCat1PlaygroundToVisitMode() {
    let button: any = null;
    _forEachNekoIdleReturnButton((candidate?: any) => {
        if (!button && (_isNekoIdleCat1PlaygroundEntryPending(candidate) ||
            _isNekoIdleCat1PlaygroundDropActive(candidate))) button = candidate;
    });
    if (!button) button = _getNekoIdleCat1PlaygroundEntryButton();
    if (!button) return false;
    const pending = button.__nekoIdleCat1PlaygroundPendingEntry;
    if (pending) {
        const detail = pending.detail && typeof pending.detail === 'object' ? pending.detail : {};
        _cancelNekoIdleCat1PlaygroundPendingEntry(button, { transferToVisit: true });
        _clearNekoIdleCat1QuestionMark(button);
        _clearNekoIdleCat1PlaygroundQuestionBlockClone(button);
        return _startNekoIdleCat1PlaygroundDrop(button, detail, { catOnly: true });
    }
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !state.bodies || !state.bodies.has('cat')) return false;
    if (state.pointerBodyId && state.pointerBodyId !== 'cat') {
        _handleNekoIdleCat1PlaygroundPointerUp(button, {
            type: 'pointercancel', pointerId: state.pointerId
        });
    }
    _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state);
    _stopNekoIdleCat1PlaygroundPhysics(button);
    _cancelNekoIdleCat1PlaygroundYarnSync(state);
    state.yarnEnabled = false;
    const token = state.token;
    if ([...state.bodies.values()].some((body?: any) => body.actionControl)) {
        // Return persistent DOM styles while the old ball still belongs to this
        // session. Disabling yarn first prevents a terminal callback reacquiring it.
        _cancelNekoIdleCat1PlayAction(button, { reason: 'visit-cat-mode', animate: false });
        if (button.__nekoIdleCat1PlaygroundDropState !== state || !state.active || state.released ||
            state.token !== token) return false;
    }
    state.bodies.forEach((body?: any, bodyId?: any) => {
        if (bodyId === 'cat') return;
        _disposeNekoIdleCat1PlaygroundBody(state, body);
    });
    state.targetMode = 'none';
    state.targetElement = null;
    state.targetScreenRect = null;
    state.entryQuestionBlockElement = null;
    _clearNekoIdleCat1QuestionMark(button);
    _clearNekoIdleCat1PlaygroundQuestionBlockClone(button);
    _clearNekoIdleCat1PlaygroundPointerListeners(button);
    _installNekoIdleCat1PlaygroundPointerListeners(button);
    _startNekoIdleCat1PlaygroundPhysics(button);
    _dispatchNekoIdleCat1PlaygroundState(button, true, 'visit-cat-mode');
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


export function _releaseAllNekoIdleCat1PlaygroundDropLifecycles(reason?: any, options: any = {}) {
    _forEachNekoIdleReturnButton((button?: any) => {
        const restorePresentation = options.restorePresentation === true &&
            _isNekoIdleCat1PlaygroundDropActive(button);
        const pendingCancelled = _cancelNekoIdleCat1PlaygroundPendingEntry(button);
        _clearNekoIdleCat1PlaygroundQuestionBlockClone(button);
        _releaseNekoIdleCat1PlaygroundDropLifecycle(button, reason || 'page-destroy', {
            preserveThoughtBubbleInput: options.restorePresentation === true
        });
        if (restorePresentation) {
            _applyNekoIdleReturnPresentation(button, button.getAttribute('data-neko-idle-tier'));
        } else if (options.restorePresentation === true && pendingCancelled) {
            // Pending entry never acquired art/position; preserve their original cycle.
            const tier = button.getAttribute('data-neko-idle-tier');
            _syncNekoIdleSleepSoundForTier(tier);
            _syncNekoIdleCat1AmbientSoundForTier(tier);
        }
    });
}


export function _isNekoIdleCat1PlaygroundDropActive(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    return !!(state && state.active && !state.released);
}


export function _isNekoIdleCat1PlaygroundEntryPending(button?: any) {
    return !!(button && button.__nekoIdleCat1PlaygroundPendingEntry);
}


export function _isNekoIdleCat1PlaygroundEntryOrDropActive(button?: any, capability?: any, options: any = {}) {
    return _isNekoIdleCat1PlaygroundEntryPending(button) ||
        _isNekoIdleCat1PlaygroundCapabilityBlocked(button, capability, options);
}


export function _isAnyNekoIdleCat1PlaygroundDropActive(capability?: any, options: any = {}) {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1PlaygroundEntryOrDropActive(button, capability, options);
    });
    return active;
}


export function _isAnyNekoIdleCat1PlaygroundDropLifecycleActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1PlaygroundDropActive(button);
    });
    return active;
}


export function _isNekoIdleCat1PlaygroundPairMoveFeedback(detail?: any) {
    if (!detail || typeof detail !== 'object') return false;
    return detail.reason === _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE ||
        detail.source === _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE;
}


export function _isNekoIdleCat1PlaygroundCatPresentationStable(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || button.isConnected === false || container.isConnected === false ||
        container.getAttribute('data-neko-return-visible') === 'false' ||
        !_getNekoIdleVisibleElementRect(container)) return false;
    const body = state.bodies.get('cat');
    if (!body || !body.grounded || state.draggingBodyId === 'cat') return false;
    if (options.allowPending !== true && state.pointerBodyId === 'cat') return false;
    // Match the existing physics-loop rest cutoff, independently of other bodies.
    if (Math.abs(body.vx) > 0.5 || Math.abs(body.vy) > 0.5) return false;
    if (window.NekoCollisionDeformation?.isCollisionDeformationActive?.(body.collisionDeformationElement)) return false;
    if (_isNekoIdlePresentationTransitionActive(button) || _isNekoIdleReturnPending(button)) return false;
    const art = button.querySelector('.neko-idle-return-art');
    if (!art || !art.__nekoIdleTransitionTo) return true;
    if (options.allowOwnedHoverTransition === true && art.__nekoIdleHoverSrc &&
        _isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, art.__nekoIdleHoverSrc)) return true;
    if (options.allowOwnedActionTransition !== true) return false;
    const actionSrc = _isNekoIdleCat1EatActionActive(button)
        ? _getNekoIdleCat1EatActionAssetUrl(button)
        : _isNekoIdleCat1VisualActionActive(button)
            ? _getNekoIdleCat1VisualActionAssetUrl(button)
            : _isNekoIdleCat1StretchActionActive(button) ? _getNekoIdleCat1StretchAssetUrl()
                : _isNekoIdleCat1PlayActionActive(button)
                    ? (button.__nekoIdleCat1PlayActionState?.assetUrl || avatarBaseState.playAssetUrl)
                    : '';
    return !!actionSrc && _isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, actionSrc);
}


export function _isNekoIdleCat1PlaygroundCapabilityBlocked(button?: any, capability?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active) return false;
    // Terminal callbacks must wait for the current owner to finish teardown.
    if (state.released) return true;
    if (!capability) return true;
    const requirement = _NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES[capability];
    if (requirement === 'settled' && capability !== 'hover' && options.allowOwnedMovement !== true &&
        _isNekoIdleCat1PlaygroundMoveActive(button)) return true;
    return state.disabledCapabilities.has(capability) ||
        (requirement !== true && (requirement !== 'settled' ||
            !_isNekoIdleCat1PlaygroundCatPresentationStable(button, options)));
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
                lanlan_name: _getNekoIdleCurrentLanlanName()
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
                lanlan_name: _getNekoIdleCurrentLanlanName()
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


export function _cancelNekoIdleCat1PlaygroundPendingEntry(button?: any, options: any = {}) {
    const pending = button && button.__nekoIdleCat1PlaygroundPendingEntry;
    if (!pending) return false;
    if (pending.frame) {
        if (typeof pending.frame === 'function') {
            try { pending.frame(); } catch (_: any) {}
        } else {
            try { window.cancelAnimationFrame(pending.frame); } catch (_: any) {}
        }
    }
    if (pending.timer) {
        clearTimeout(pending.timer);
    }
    button.__nekoIdleCat1PlaygroundPendingEntry = null;
    if (pending.restoreChatOnExit && options.transferToVisit !== true) {
        _dispatchNekoIdleCat1PlaygroundState(button, false, 'entry-cancel', {
            restoreChatOnExit: true
        });
    }
    return true;
}


export function _cancelNekoIdleCat1PlaygroundYarnSync(state?: any) {
    if (!state) return false;
    state.yarnSyncToken = (Number(state.yarnSyncToken) || 0) + 1;
    if (state.yarnSyncFrame) {
        if (typeof state.yarnSyncFrame === 'function') {
            try { state.yarnSyncFrame(); } catch (_: any) {}
        } else {
            try { window.cancelAnimationFrame(state.yarnSyncFrame); } catch (_: any) {}
        }
        state.yarnSyncFrame = 0;
    }
    if (state.yarnSyncTimer) {
        clearTimeout(state.yarnSyncTimer);
        state.yarnSyncTimer = 0;
    }
    return true;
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


export function _getNekoIdleCat1PlaygroundBodyRectFromElement(element?: any) {
    if (!element || typeof element.getBoundingClientRect !== 'function') return null;
    const rect = element.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return rect;
}


export function _normalizeNekoIdleCat1PlaygroundBodyMass(mass?: any) {
    const normalized = Number(mass);
    if (!Number.isFinite(normalized) || normalized <= 0) {
        return _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_BODY_MASS;
    }
    return Math.max(
        _NEKO_IDLE_CAT1_PLAYGROUND_MIN_BODY_MASS,
        Math.min(normalized, _NEKO_IDLE_CAT1_PLAYGROUND_MAX_BODY_MASS)
    );
}


export function _normalizeNekoIdleCat1PlaygroundInsetRatio(ratio?: any) {
    const normalized = Number(ratio);
    if (!Number.isFinite(normalized)) return 0;
    // Wide action art can extend beyond the button's layout box.
    return Math.max(-1, Math.min(normalized, 0.45));
}


export function _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(ratios?: any) {
    return {
        left: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.left),
        top: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.top),
        right: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.right),
        bottom: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.bottom)
    };
}


export function _syncNekoIdleCat1PlaygroundCatVisibleInsets(body?: any, button: any = null) {
    if (!body || body.id !== 'cat') return;
    const registry = window.NekoCatResourceRegistry;
    if (!registry || typeof registry.getAppearanceVisibleInsets !== 'function') return;
    button = button || body.element?.querySelector?.('.neko-idle-return-btn');
    const art = button?.querySelector('.neko-idle-return-art');
    if (!art) return;
    const state = button.__nekoIdleCat1PlaygroundDropState;
    // Keep the held support geometry until release can anchor the new art.
    // Real dragging still updates its own hull immediately.
    if (body.dragging && state && state.pointerBodyId === 'cat' && state.draggingBodyId !== 'cat') return;
    const visual = button.__nekoIdleCat1VisualActionState;
    const source = (visual?.active && visual.geometryAssetUrl) ||
        art.__nekoIdleGifPlaybackBaseSrc || art.getAttribute('src');
    // Hover is anchored by the displayed image, just like a normal wag.
    const geometrySrc = art.__nekoIdleHoverSrc === source ? source :
        registry.getStatePoseBaseUrl?.(source) || source;
    const ratios = registry.getAppearanceVisibleInsets(geometrySrc, {
        facingRight: button.classList.contains('is-cat1-facing-right')
    });
    if (!ratios || ratios === body.visibleInsetRatios) return;
    const previous = body.visibleInsetRatios;
    body.visibleInsetRatios = ratios;
    if (previous && body.grounded && !body.dragging && body.width > 0 && body.height > 0) {
        // An art change keeps its support and velocity; it is not a new fall.
        body.y += body.height * (ratios.bottom - previous.bottom);
        if (Math.abs(body.x - body.wallLeft) <= 0.5) {
            body.x += body.width * (previous.left - ratios.left);
        } else if (Math.abs(body.x - body.wallRight) <= 0.5) {
            body.x += body.width * (ratios.right - previous.right);
        }
        if (!window.NekoDesktopWindowGravity?.isActive(button)) {
            _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y);
        }
    }
}


export function _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body?: any, insetRatios: any = null) {
    _syncNekoIdleCat1PlaygroundCatVisibleInsets(body);
    const ratios = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(
        insetRatios || (body && body.visibleInsetRatios)
    );
    const width = Number(body && body.width);
    const height = Number(body && body.height);
    return {
        left: Number.isFinite(width) && width > 0 ? width * ratios.left : 0,
        top: Number.isFinite(height) && height > 0 ? height * ratios.top : 0,
        right: Number.isFinite(width) && width > 0 ? width * ratios.right : 0,
        bottom: Number.isFinite(height) && height > 0 ? height * ratios.bottom : 0
    };
}


export function _getNekoIdleCat1PlaygroundBodyCollisionRect(body?: any) {
    if (!body) return null;
    const insets = _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(
        body, body.bodyCollisionInsetRatios
    );
    const left = body.x + insets.left;
    const top = body.y + insets.top;
    const right = body.x + body.width - insets.right;
    const bottom = body.y + body.height - insets.bottom;
    if (right <= left || bottom <= top) {
        return {
            left: body.x,
            top: body.y,
            right: body.x + body.width,
            bottom: body.y + body.height,
            width: body.width,
            height: body.height
        };
    }
    return {
        left: left,
        top: top,
        right: right,
        bottom: bottom,
        width: right - left,
        height: bottom - top
    };
}


export function _getNekoIdleCat1PlaygroundWindowBottomPx() {
    const windowBottom = Number(window.innerHeight);
    return Number.isFinite(windowBottom) && windowBottom > 0 ? windowBottom : 0;
}


export function _getNekoIdleCat1PlaygroundViewportBottomPx() {
    const windowBottom = _getNekoIdleCat1PlaygroundWindowBottomPx();
    const cachedBottom = Number(avatarBaseState.playgroundViewportBottomPx);
    if (Number.isFinite(cachedBottom) && cachedBottom > 0) {
        return Math.min(windowBottom, cachedBottom);
    }
    return windowBottom;
}


export function _getNekoIdleCat1PlaygroundViewportTopPx() {
    const cachedTop = Number(avatarBaseState.playgroundViewportTopPx);
    return Number.isFinite(cachedTop) ? Math.max(0, cachedTop) : 0;
}


export function _getNekoIdleCat1PlaygroundViewportLeftPx() {
    const cachedLeft = Number(avatarBaseState.playgroundViewportLeftPx);
    return Number.isFinite(cachedLeft) ? cachedLeft : 0;
}


export function _getNekoIdleCat1PlaygroundViewportRightPx() {
    const windowRight = Number(window.innerWidth);
    const fallback = Number.isFinite(windowRight) && windowRight > 0 ? windowRight : 0;
    const cachedRight = Number(avatarBaseState.playgroundViewportRightPx);
    if (Number.isFinite(cachedRight) && cachedRight > 0) {
        return Math.min(fallback, cachedRight);
    }
    return fallback;
}


export function _clearNekoIdleCat1PlaygroundWorkArea() {
    avatarBaseState.playgroundViewportBottomPx = null;
    avatarBaseState.playgroundViewportTopPx = null;
    avatarBaseState.playgroundViewportLeftPx = null;
    avatarBaseState.playgroundViewportRightPx = null;
}


export function _readNekoIdleCat1PlaygroundWorkArea(snapshot?: any) {
    const workArea = snapshot && snapshot.display && snapshot.display.workArea;
    const origin = snapshot && snapshot.renderer && snapshot.renderer.screenOrigin;
    const areaX = Number(workArea && workArea.x);
    const areaY = Number(workArea && workArea.y);
    const areaWidth = Number(workArea && workArea.width);
    const areaHeight = Number(workArea && workArea.height);
    if (![areaX, areaY, areaWidth, areaHeight].every(Number.isFinite) || areaWidth <= 0 || areaHeight <= 0) {
        return null;
    }
    const originX = Number(origin?.x);
    const originY = Number(origin?.y);
    const screenX = Number.isFinite(originX) ? originX : (Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0);
    const screenY = Number.isFinite(originY) ? originY : (Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0);
    return {
        left: areaX - screenX,
        right: areaX + areaWidth - screenX,
        top: areaY - screenY,
        bottom: areaY + areaHeight - screenY
    };
}


export function _applyNekoIdleCat1PlaygroundWorkArea(workArea?: any) {
    const windowBottom = _getNekoIdleCat1PlaygroundWindowBottomPx();
    const windowRight = Math.max(0, Number(window.innerWidth) || 0);
    if (!workArea) {
        _clearNekoIdleCat1PlaygroundWorkArea();
        return _getNekoIdleCat1PlaygroundViewportBottomPx();
    }
    const bottom = Math.min(windowBottom, workArea.bottom);
    const appliedBottom = bottom > 0 ? bottom : windowBottom;
    let top = Number.isFinite(workArea.top) ? Math.max(0, workArea.top) : 0;
    let left = Number.isFinite(workArea.left) ? Math.max(0, workArea.left) : 0;
    let right = Number.isFinite(workArea.right) ? Math.min(windowRight, workArea.right) : windowRight;
    if (!(right > left)) {
        left = 0;
        right = windowRight;
    }
    if (!(appliedBottom > top)) top = 0;
    avatarBaseState.playgroundViewportBottomPx = appliedBottom;
    avatarBaseState.playgroundViewportTopPx = top;
    avatarBaseState.playgroundViewportLeftPx = left;
    avatarBaseState.playgroundViewportRightPx = right;
    return avatarBaseState.playgroundViewportBottomPx;
}


export function _reclampActiveNekoIdleCat1PlaygroundBodies() {
    if (typeof _forEachNekoIdleReturnButton !== 'function') return;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (!_isNekoIdleCat1PlaygroundDropActive(button)) return;
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (state && state.bodies) {
            state.bodies.forEach(_reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange);
        }
        _startNekoIdleCat1PlaygroundPhysics(button);
    });
}


export function _refreshNekoIdleCat1PlaygroundViewportBottom() {
    return _requestNekoIdleCat1PlaygroundViewportBottom(0);
}


export function _requestNekoIdleCat1PlaygroundViewportBottom(attempt?: any) {
    const electronScreen = window.electronScreen;
    if (!electronScreen || typeof electronScreen.getDesktopCoordinateSnapshot !== 'function') {
        _clearNekoIdleCat1PlaygroundWorkArea();
        _reclampActiveNekoIdleCat1PlaygroundBodies();
        return Promise.resolve(_getNekoIdleCat1PlaygroundViewportBottomPx());
    }
    const seq = ++avatarBaseState.playgroundViewportBottomRefreshSeq;
    return Promise.resolve()
        .then(() => electronScreen.getDesktopCoordinateSnapshot())
        .then((snapshot?: any) => {
            if (seq !== avatarBaseState.playgroundViewportBottomRefreshSeq) {
                return _getNekoIdleCat1PlaygroundViewportBottomPx();
            }
            if (Number(snapshot && snapshot.version) !== 2) {
                _clearNekoIdleCat1PlaygroundWorkArea();
                _reclampActiveNekoIdleCat1PlaygroundBodies();
                return _getNekoIdleCat1PlaygroundViewportBottomPx();
            }
            if (snapshot.window && snapshot.window.settled === false && attempt < 8) {
                return new Promise((resolve?: any) => {
                    setTimeout(() => {
                        resolve(_requestNekoIdleCat1PlaygroundViewportBottom(attempt + 1));
                    }, 50);
                });
            }
            if (snapshot.window && snapshot.window.settled === false) {
                return _getNekoIdleCat1PlaygroundViewportBottomPx();
            }
            const viewportBottom = _applyNekoIdleCat1PlaygroundWorkArea(_readNekoIdleCat1PlaygroundWorkArea(snapshot));
            _reclampActiveNekoIdleCat1PlaygroundBodies();
            return viewportBottom;
        })
        .catch(() => _getNekoIdleCat1PlaygroundViewportBottomPx());
}


export function _normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile(profile?: any) {
    if (!profile || typeof profile !== 'object') return null;
    const strength = Number(profile.strength);
    if (!Number.isFinite(strength) || strength <= 0) return null;
    return Object.freeze({
        strength: Math.max(0, Math.min(1, strength)),
        renderMode: profile.renderMode === 'legacy-child' ? 'legacy-child' : 'self'
    });
}


export function _createNekoIdleCat1PlaygroundPhysicsBody(id?: any, element?: any, options: any = {}) {
    const rect = options.rect || _getNekoIdleCat1PlaygroundBodyRectFromElement(element);
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    const width = Number(rect.width);
    const height = Number(rect.height);
    const mass = _normalizeNekoIdleCat1PlaygroundBodyMass(options.mass);
    const collisionDeformationProfile = _normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile(
        options.collisionDeformationProfile
    );
    const steppedRest = options.rotationBehaviors && options.rotationBehaviors.steppedRest;
    const circularRolling = options.rotationBehaviors && options.rotationBehaviors.circularRolling;
    const rotationBehaviors: any = {
        steppedRest: steppedRest && Number(steppedRest.stepRad) > 0
            ? {
                stepRad: Math.abs(Number(steppedRest.stepRad)),
                offsetRad: Number(steppedRest.offsetRad) || 0
            }
            : null,
        circularRolling: circularRolling
            ? { radiusScale: Math.max(0.01, Number(circularRolling.radiusScale) || 1) }
            : null
    };
    const body: any = {
        id: id,
        element: element || null,
        desktop: !!options.desktop,
        mass: mass,
        inverseMass: 1 / mass,
        visibleInsetRatios: _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(options.visibleInsetRatios),
        bodyCollisionInsetRatios: options.bodyCollisionInsetRatios
            ? _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(options.bodyCollisionInsetRatios)
            : null,
        x: Number(rect.left) || 0,
        y: Number(rect.top) || 0,
        width: width,
        height: height,
        vx: Number(options.vx) || 0,
        vy: Number(options.vy) || 0,
        rotationEnabled: !!options.rotationEnabled,
        rotationElement: Object.prototype.hasOwnProperty.call(options, 'rotationElement')
            ? options.rotationElement
            : (element || null),
        rotationBehaviors: rotationBehaviors,
        rotationBehaviorState: {
            lastPositionX: Number(rect.left) || 0,
            circularRollingContact: false
        },
        rotation: Number(options.rotation) || 0,
        angularVelocity: Number(options.angularVelocity) || 0,
        angularDamping: Number(options.angularDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING,
        angularGroundDamping: Number(options.angularGroundDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING,
        groundHorizontalDampingAt60Hz: options.groundHorizontalDampingAt60Hz != null
            && Number.isFinite(Number(options.groundHorizontalDampingAt60Hz))
            ? Math.max(0, Math.min(1, Number(options.groundHorizontalDampingAt60Hz)))
            : null,
        collisionDeformationProfile: collisionDeformationProfile,
        collisionDeformationElement: options.collisionDeformationElement || null,
        collisionDeformationCleanup: null,
        rotationSettling: false,
        rotationSettleTarget: Number(options.rotationSettleTarget) || 0,
        rotationSettleSpeed: Number(options.rotationSettleSpeed) || _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC,
        dragging: false,
        grounded: false,
        floorY: Math.max(0, _getNekoIdleCat1PlaygroundViewportBottomPx() - height),
        ceilingY: _getNekoIdleCat1PlaygroundViewportTopPx(),
        wallLeft: 0,
        wallRight: Math.max(0, window.innerWidth - width),
        screenOffsetX: Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0,
        screenOffsetY: Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0
    };
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    return body;
}


export function _activateNekoIdleCat1PlaygroundBodyCollisionDeformation(button?: any, body?: any) {
    const profile = body && body.collisionDeformationProfile;
    const element = body && body.collisionDeformationElement;
    if (!button || !body || !profile || !element) return false;
    if (profile.renderMode === 'self' && element.classList) {
        element.classList.add(_NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_TARGET_CLASS);
    }
    let cleaned = false;
    body.collisionDeformationCleanup = () => {
        if (cleaned) return;
        cleaned = true;
        _clearNekoIdleCat1PlaygroundBodyCollisionDeformation(body);
        if (profile.renderMode === 'self' && element.classList) {
            element.classList.remove(_NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_TARGET_CLASS);
        }
    };
    return true;
}


export function _clearNekoIdleCat1PlaygroundBodyCollisionDeformation(body?: any) {
    if (!body || !body.collisionDeformationElement) return false;
    return !!window.NekoCollisionDeformation?.clearCollisionDeformation(
        body.collisionDeformationElement,
        _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER
    );
}


export function _prepareNekoIdleCat1PlaygroundDomYarnVisual(shell?: any) {
    if (!shell || typeof shell.querySelector !== 'function') return null;
    const image = shell.querySelector('.react-chat-minimized-icon');
    if (!image) return null;
    const snapshot: any = {
        transform: image.style.transform,
        transformOrigin: image.style.transformOrigin,
        willChange: image.style.willChange
    };
    let restored = false;
    image.style.willChange = 'transform';
    return {
        rotationElement: image,
        cleanup() {
            if (restored) return;
            restored = true;
            image.style.transform = snapshot.transform;
            image.style.transformOrigin = snapshot.transformOrigin;
            image.style.willChange = snapshot.willChange;
        }
    };
}


export function _appendNekoIdleCat1PlaygroundRealImage(host?: any, src?: any) {
    if (!host || typeof document === 'undefined') return null;
    const image = document.createElement('img');
    image.alt = '';
    image.draggable = false;
    image.src = src;
    Object.assign(image.style, {
        width: '100%',
        height: '100%',
        display: 'block',
        objectFit: 'contain',
        pointerEvents: 'none',
        userSelect: 'none'
    });
    host.appendChild(image);
    return image;
}


export function _createNekoIdleCat1PlaygroundDesktopYarnMirror(rect?: any) {
    if (!rect || typeof document === 'undefined' || !document.body) return null;
    const width = Math.max(1, Math.round(Number(rect.width) || 0));
    const height = Math.max(1, Math.round(Number(rect.height) || 0));
    if (!width || !height) return null;
    const mirror = document.createElement('button');
    mirror.type = 'button';
    mirror.className = 'neko-idle-cat1-playground-desktop-yarn-mirror';
    mirror.setAttribute('aria-label', '最小化聊天框');
    Object.assign(mirror.style, {
        position: 'fixed',
        left: `${Math.round(Number(rect.left) || 0)}px`,
        top: `${Math.round(Number(rect.top) || 0)}px`,
        width: `${width}px`,
        height: `${height}px`,
        padding: '0',
        border: '0',
        borderRadius: '0',
        backgroundColor: 'transparent',
        backgroundImage: 'none',
        boxShadow: 'none',
        cursor: 'grab',
        pointerEvents: 'auto',
        touchAction: 'none',
        userSelect: 'none',
        webkitUserSelect: 'none',
        zIndex: _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX
    });
    const image = _appendNekoIdleCat1PlaygroundRealImage(
        mirror,
        `${_NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL}${_getNekoIdleReturnAssetVersionSuffix()}`
    );
    if (image) image.style.willChange = 'transform';
    document.body.appendChild(mirror);
    return { element: mirror, rotationElement: image };
}


export function _createNekoIdleCat1PlaygroundQuestionBlockClone(rect?: any, button?: any) {
    if (!rect || typeof document === 'undefined' || !document.body) return null;
    const width = Math.max(1, Math.round(Number(rect.width) || 0));
    const height = Math.max(1, Math.round(Number(rect.height) || 0));
    if (!width || !height) return null;
    const clone = document.createElement('button');
    clone.type = 'button';
    clone.className = 'neko-idle-cat1-playground-question-block';
    clone.setAttribute('aria-label', '问号方块');
    Object.assign(clone.style, {
        position: 'fixed',
        left: `${Math.round(Number(rect.left) || 0)}px`,
        top: `${Math.round(Number(rect.top) || 0)}px`,
        width: `${width}px`,
        height: `${height}px`,
        padding: '0',
        border: '0',
        borderRadius: '0',
        backgroundColor: 'transparent',
        backgroundImage: 'none',
        boxShadow: 'none',
        cursor: 'grab',
        pointerEvents: 'auto',
        touchAction: 'none',
        userSelect: 'none',
        webkitUserSelect: 'none',
        zIndex: _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX
    });
    _appendNekoIdleCat1PlaygroundRealImage(clone, _getNekoIdleCat1QuestionMarkAssetUrl());
    clone.addEventListener('click', (event?: any) => {
        _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick(button, clone, event);
    }, { capture: true });
    document.body.appendChild(clone);
    return clone;
}


export function _captureNekoIdleCat1PlaygroundStartPositions(state?: any) {
    const snapshot: any = { bodies: {} };
    if (!state || !state.bodies || typeof state.bodies.forEach !== 'function') return snapshot;
    state.bodies.forEach((body?: any) => {
        if (!body || !['cat', 'yarn', 'desktop-yarn'].includes(body.id)) return;
        snapshot.bodies[body.id] = {
            x: Number(body.x) || 0,
            y: Number(body.y) || 0
        };
    });
    return snapshot;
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


export function _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(body?: any) {
    const hull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(
        body.bodyCollisionInsetRatios || body.visibleInsetRatios
    );
    return {
        left: body.x + body.width * hull.left,
        right: body.x + body.width * (1 - hull.right),
        top: body.y + body.height * hull.top,
        bottom: body.y + body.height * (1 - hull.bottom)
    };
}


export function _getNekoIdleCat1PlaygroundMoveTarget(button?: any, target?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !target ||
        _isNekoIdleCat1PlaygroundEntryPending(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button, options)) return null;
    const body = state.bodies.get('cat');
    const left = Number(target.left);
    const top = Number(target.top);
    if (!body || body.dragging || ![left, top, body.x, body.y, body.width, body.height].every(Number.isFinite) ||
        body.width <= 0 || body.height <= 0) return null;
    const hull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(body.visibleInsetRatios);
    const minLeft = _getNekoIdleCat1PlaygroundViewportLeftPx() - body.width * hull.left;
    const maxLeft = _getNekoIdleCat1PlaygroundViewportRightPx() - body.width * (1 - hull.right);
    const floor = _getNekoIdleCat1PlaygroundViewportBottomPx() - body.height * (1 - hull.bottom);
    if (maxLeft < minLeft) return null;
    let constrained: any = { left: Math.max(minLeft, Math.min(maxLeft, left)), top: body.y };
    const gravity = window.NekoDesktopWindowGravity;
    if (gravity && typeof gravity.constrainTarget === 'function') {
        constrained = gravity.constrainTarget(body.element, constrained);
        if (!constrained) return null;
    } else if (Math.abs(body.y - floor) > 0.5) {
        // Without native scene facts only the work-area floor proves support.
        return null;
    }
    const catRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(body);
    let targetLeft = constrained.left;
    for (const other of state.bodies.values()) {
        if (!other || other === body || other === options.ignoreBody || other.actionControl ||
            ![other.x, other.y, other.width, other.height].every(Number.isFinite)) continue;
        const otherRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(other);
        if (Math.min(catRect.bottom, otherRect.bottom) <= Math.max(catRect.top, otherRect.top)) continue;
        if (Math.min(catRect.right, otherRect.right) > Math.max(catRect.left, otherRect.left)) return null;
        if (targetLeft > body.x && otherRect.left >= catRect.right) {
            targetLeft = Math.min(targetLeft, otherRect.left - (catRect.right - body.x));
        } else if (targetLeft < body.x && otherRect.right <= catRect.left) {
            targetLeft = Math.max(targetLeft, otherRect.right - (catRect.left - body.x));
        }
    }
    return { ...target, left: targetLeft, top: body.y, distance: Math.abs(targetLeft - body.x) };
}


// These queries describe the current physics objects, never the hidden native
// chat icon or an old DOM target. They do not update bounds or create a journey.
export function _getNekoIdleCat1PlaygroundYarnContext(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !state.yarnEnabled ||
        state.pendingYarnActivationId || _isNekoIdleCat1PlaygroundEntryPending(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button, options)) return null;
    const catBody = state.bodies.get('cat');
    const yarnBody = state.bodies.get('yarn') || state.bodies.get('desktop-yarn');
    if (!catBody || !yarnBody || !yarnBody.element || yarnBody.element.isConnected === false ||
        ![yarnBody.x, yarnBody.y, yarnBody.width, yarnBody.height].every(Number.isFinite) ||
        yarnBody.width <= 0 || yarnBody.height <= 0 || !yarnBody.grounded ||
        (yarnBody.dragging && !(options.allowPending === true && state.pointerBodyId === yarnBody.id &&
            state.draggingBodyId !== yarnBody.id)) ||
        (state.pointerBodyId === yarnBody.id && options.allowPending !== true) ||
        Math.abs(yarnBody.vx) > 0.5 || Math.abs(yarnBody.vy) > 0.5 ||
        _isNekoIdleCat1PlaygroundBodyRotating(yarnBody) ||
        _isNekoIdleCat1PlaygroundBodySettlingRotation(yarnBody) ||
        (!options.control && !_getNekoIdleVisibleElementRect(yarnBody.element)) ||
        (yarnBody.actionControl && yarnBody.actionControl !== options.control) ||
        window.NekoCollisionDeformation?.isCollisionDeformationActive?.(yarnBody.collisionDeformationElement)) return null;
    const catHull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(catBody.visibleInsetRatios);
    const yarnHull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(yarnBody.visibleInsetRatios);
    const catFoot = catBody.y + catBody.height * (1 - catHull.bottom);
    const yarnFoot = yarnBody.y + yarnBody.height * (1 - yarnHull.bottom);
    // Yarn physics currently proves support at the work-area floor. A nearby
    // cat on a higher window edge cannot walk through the gap to reach it.
    if (Math.abs(catFoot - yarnFoot) > 0.5 ||
        Math.abs(yarnFoot - _getNekoIdleCat1PlaygroundViewportBottomPx()) > 0.5) return null;
    return { playgroundState: state, playgroundToken: state.token, catBody, yarnBody };
}


export function _getNekoIdleCat1PlaygroundYarnTarget(button?: any, options: any = {}) {
    const context = _getNekoIdleCat1PlaygroundYarnContext(button, options);
    if (!context) return null;
    const { catBody, yarnBody } = context;
    const catRect: any = { left: catBody.x, top: catBody.y, width: catBody.width, height: catBody.height };
    const yarnRect: any = { left: yarnBody.x, top: yarnBody.y, right: yarnBody.x + yarnBody.width,
        bottom: yarnBody.y + yarnBody.height, width: yarnBody.width, height: yarnBody.height };
    const facingRight = catBody.x + catBody.width / 2 <= yarnBody.x + yarnBody.width / 2;
    // Playground owns a tail-free physical ball, not the ordinary native chat
    // image. Reuse side-target bookkeeping without its platform image offsets.
    const gap = _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW.target.gapPx;
    const side = _makeNekoIdleCat1SideTarget(catRect, yarnRect, {
        facingRight,
        rawLeft: facingRight ? yarnRect.left - catRect.width - gap : yarnRect.right + gap
    });
    if (!side) return null;
    const target = _getNekoIdleCat1PlaygroundMoveTarget(button,
        { left: side.left, top: catBody.y }, options);
    if (!target || Math.abs(target.left - side.left) > 0.5) return null;
    return { ...side, ...context, left: target.left, top: target.top,
        distance: target.distance, moveFacingRight: target.left === catBody.x ? null : target.left > catBody.x };
}


export function _getNekoIdleCat1PlaygroundPairMoveTarget(button?: any, target?: any, options: any = {}) {
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'pair-move', options)) return null;
    const context = _getNekoIdleCat1PlaygroundYarnTarget(button, options);
    if (!context || context.distance > _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX) return null;
    const { playgroundState: state, catBody, yarnBody } = context;
    const catTarget = _getNekoIdleCat1PlaygroundMoveTarget(button, target, { ...options, ignoreBody: yarnBody });
    if (!catTarget) return null;
    const hull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(yarnBody.visibleInsetRatios);
    const left = _getNekoIdleCat1PlaygroundViewportLeftPx() - yarnBody.width * hull.left;
    const right = _getNekoIdleCat1PlaygroundViewportRightPx() - yarnBody.width * (1 - hull.right);
    let dx = catTarget.left - catBody.x;
    const desiredDx = dx;
    dx = Math.max(left - yarnBody.x, Math.min(dx, right - yarnBody.x));
    const yarnRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(yarnBody);
    for (const other of state.bodies.values()) {
        if (!other || other === catBody || other === yarnBody || other.actionControl) continue;
        const otherRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(other);
        if (Math.min(yarnRect.bottom, otherRect.bottom) <= Math.max(yarnRect.top, otherRect.top)) continue;
        if (Math.min(yarnRect.right, otherRect.right) > Math.max(yarnRect.left, otherRect.left)) return null;
        if (dx > 0 && otherRect.left >= yarnRect.right) dx = Math.min(dx, otherRect.left - yarnRect.right);
        else if (dx < 0 && otherRect.right <= yarnRect.left) dx = Math.max(dx, otherRect.right - yarnRect.left);
    }
    if (dx * desiredDx < 0) return null;
    const final = _getNekoIdleCat1PlaygroundMoveTarget(button,
        { left: catBody.x + dx, top: catBody.y }, { ...options, ignoreBody: yarnBody });
    if (!final || Math.abs(final.left - catBody.x - dx) > 0.5) return null;
    return { ...final, yarnLeft: yarnBody.x + dx, yarnTop: yarnBody.y, yarnBody };
}


export function _applyNekoIdleCat1PlaygroundPairMovePosition(button?: any, plan?: any, left?: any, top?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!plan || state !== plan.playgroundState || !state.active || state.released ||
        state.token !== plan.playgroundToken || state.bodies.get('cat') !== plan.playgroundBody ||
        (state.bodies.get('yarn') || state.bodies.get('desktop-yarn')) !== plan.playgroundYarnBody) return false;
    if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    _syncNekoIdleCat1PlaygroundCatGeometry(button);
    const target = _getNekoIdleCat1PlaygroundPairMoveTarget(button, { left, top }, { allowOwnedMovement: true });
    if (!target || target.yarnBody !== plan.playgroundYarnBody || Math.abs(target.left - left) > 0.5 ||
        Math.abs(target.top - top) > 0.5 || !_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    const cat = plan.playgroundBody, yarn = plan.playgroundYarnBody;
    // Commit both positions before either rendering callback can inspect the pair.
    cat.x = target.left; cat.y = target.top; cat.vx = cat.vy = 0;
    yarn.x = target.yarnLeft; yarn.y = target.yarnTop; yarn.vx = yarn.vy = 0;
    _appendNekoIdleCat1PlaygroundMoveActivityPoint(plan);
    _setNekoIdleCat1PlaygroundBodyPosition(yarn, yarn.x, yarn.y, { force: true });
    if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    _setNekoIdleCat1PlaygroundBodyPosition(cat, cat.x, cat.y, { force: true });
    if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    _startNekoIdleCat1PlaygroundPhysics(button);
    return state.active && !state.released && state.bodies.get('cat') === cat &&
        state.bodies.get(yarn.id) === yarn && Math.abs(cat.x - target.left) <= 0.5 &&
        Math.abs(cat.y - target.top) <= 0.5 && Math.abs(yarn.x - target.yarnLeft) <= 0.5;
}


export function _acquireNekoIdleCat1PlaygroundYarnControl(button?: any, owner?: any) {
    const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
    if (!target || target.distance > _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX) return null;
    const { yarnBody } = target;
    const lease: any = { ...target, owner, ownerToken: owner.token, yarnGeneration: yarnBody.yarnGeneration,
        visibility: yarnBody.element.style.visibility, pointerEvents: yarnBody.element.style.pointerEvents };
    yarnBody.actionControl = lease;
    yarnBody.element.style.visibility = 'hidden';
    yarnBody.element.style.pointerEvents = 'none';
    return lease;
}


export function _isNekoIdleCat1PlaygroundYarnControlCurrent(button?: any, lease?: any, options: any = {}) {
    if (!lease || !lease.owner.active || lease.owner.token !== lease.ownerToken ||
        button.__nekoIdleCat1PlaygroundDropState !== lease.playgroundState ||
        lease.playgroundState.token !== lease.playgroundToken ||
        lease.playgroundState.bodies.get(lease.yarnBody.id) !== lease.yarnBody ||
        lease.yarnBody.actionControl !== lease || lease.yarnBody.yarnGeneration !== lease.yarnGeneration) return false;
    return !!_getNekoIdleCat1PlaygroundYarnContext(button, { ...options, control: lease });
}


export function _releaseNekoIdleCat1PlaygroundYarnControl(button?: any, lease?: any) {
    if (!lease || lease.yarnBody.actionControl !== lease) return false;
    const body = lease.yarnBody;
    body.actionControl = null;
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (state !== lease.playgroundState || !state.active ||
        state.token !== lease.playgroundToken || state.bodies.get(body.id) !== body ||
        body.yarnGeneration !== lease.yarnGeneration) return false;
    body.element.style.visibility = lease.visibility || '';
    body.element.style.pointerEvents = lease.pointerEvents || '';
    if (!state.released) _startNekoIdleCat1PlaygroundPhysics(button);
    return true;
}


export function _applyNekoIdleCat1PlaygroundMovePosition(container?: any, left?: any, top?: any) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active) return null;
    if (state.released || !state.bodies.get('cat')) return false;
    const token = state.token;
    const body = state.bodies.get('cat');
    if (!_getNekoIdleCat1PlaygroundMoveTarget(button, { left, top })) return false;
    // A real commit refreshes the art hull; dry-run target queries never do.
    _syncNekoIdleCat1PlaygroundCatGeometry(button);
    if (!state.active || state.released || state.token !== token ||
        button.__nekoIdleCat1PlaygroundDropState !== state || state.bodies.get('cat') !== body) return false;
    const target = _getNekoIdleCat1PlaygroundMoveTarget(button, { left, top });
    if (!target) return false;
    body.vx = 0;
    body.vy = 0;
    _setNekoIdleCat1PlaygroundBodyPosition(body, target.left, target.top, { force: true });
    if (!state.active || state.released || state.token !== token || state.bodies.get('cat') !== body) return false;
    _startNekoIdleCat1PlaygroundPhysics(button);
    return true;
}


export function _setNekoIdleCat1PlaygroundBodyPosition(body?: any, left?: any, top?: any, options: any = {}) {
    if (!body) return;
    _stepNekoIdleCat1PlaygroundCircularRollingPosition(body, Number(left) || 0);
    body.x = Number(left) || 0;
    body.y = Number(top) || 0;
    if (body.id === 'cat') {
        if (!window.NekoDesktopWindowGravity?.syncBody(body)) {
            _setNekoIdleCat1PlaygroundFixedBodyPosition(body.element, body.x, body.y);
            if (body.element) body.element.style.transform = 'none';
        }
    } else if (body.desktop) {
        if (body.element) {
            _setNekoIdleCat1PairMoveChatPosition(body.element, body.x, body.y);
        }
        _dispatchNekoIdleDesktopChatPairMoveBounds({
            left: body.screenOffsetX + body.x,
            top: body.screenOffsetY + body.y,
            width: body.width,
            height: body.height
        }, {
            force: !!options.force,
            reason: _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE,
            source: _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE
        });
    } else if (body.id === 'yarn') {
        _setNekoIdleCat1PairMoveChatPosition(body.element, body.x, body.y);
    } else {
        _setNekoIdleCat1PlaygroundFixedBodyPosition(body.element, body.x, body.y);
    }
    _applyNekoIdleCat1PlaygroundBodyRotation(body);
}


export function _setNekoIdleCat1PlaygroundFixedBodyPosition(element?: any, left?: any, top?: any) {
    if (!element) return;
    element.style.left = `${Math.round(left)}px`;
    element.style.top = `${Math.round(top)}px`;
    element.style.right = '';
    element.style.bottom = '';
}


export function _applyNekoIdleCat1PlaygroundBodyRotation(body?: any) {
    const element = body && body.rotationElement;
    if (!body || !body.rotationEnabled || !element) return;
    element.style.transformOrigin = 'center center';
    element.style.transform = `rotate(${Number(body.rotation) || 0}rad)`;
}


export function _updateNekoIdleCat1PlaygroundBodyBounds(body?: any) {
    if (!body) return;
    const insets = _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
    body.floorY = Math.max(0, _getNekoIdleCat1PlaygroundViewportBottomPx() - body.height + insets.bottom);
    body.ceilingY = _getNekoIdleCat1PlaygroundViewportTopPx() - (Number(insets.top) || 0);
    body.wallLeft = _getNekoIdleCat1PlaygroundViewportLeftPx() - insets.left;
    body.wallRight = Math.max(body.wallLeft, _getNekoIdleCat1PlaygroundViewportRightPx() - body.width + insets.right);
    const windowBounds = body.id === 'cat' && !body.dragging
        && window.NekoDesktopWindowGravity?.getBounds(body.element);
    if (windowBounds) {
        body.floorY = windowBounds.bottom;
        body.wallLeft = windowBounds.left;
        body.wallRight = windowBounds.right;
        if (Number.isFinite(windowBounds.top)) body.ceilingY = windowBounds.top;
    }
}


export function _clampNekoIdleCat1PlaygroundBodyToBounds(body?: any) {
    if (!body) return;
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    body.x = Math.max(body.wallLeft, Math.min(body.x, body.wallRight));
    body.y = Math.max(body.ceilingY, Math.min(body.y, body.floorY));
    body.grounded = body.y >= body.floorY - 0.5;
}


export function _reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange(body?: any) {
    if (!body) return;
    const wasGrounded = !!body.grounded;
    const previousFloor = Number(body.floorY);
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    const previousX = body.x;
    body.x = Math.max(body.wallLeft, Math.min(body.x, body.wallRight));
    const shiftedLaterally = Math.abs(body.x - previousX) > 0.5;
    if (Number.isFinite(body.ceilingY) && body.y < body.ceilingY) {
        body.y = body.ceilingY;
        body.vy = 0;
        if (body.y < body.floorY - 0.5) body.grounded = false;
    }
    if (body.y > body.floorY) {
        body.y = body.floorY;
        body.vy = 0;
        body.grounded = true;
    } else if (wasGrounded && Number.isFinite(previousFloor)
        && Math.abs(body.y - previousFloor) <= 0.5
        && body.floorY > previousFloor + 0.5) {
        body.grounded = false;
    } else if (!wasGrounded) {
        body.grounded = body.y >= body.floorY - 0.5;
    }
    const supported = body.id === 'cat' ? window.NekoDesktopWindowGravity?.isDesktopSupported?.(body) : null;
    if (shiftedLaterally && wasGrounded && body.y < body.floorY - 0.5 && supported === false) {
        body.grounded = false;
    }
    _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: body.desktop });
}


export function _resolveNekoIdleCat1PlaygroundBodyCollisionPair(state?: any, first?: any, second?: any, contacts: any = null, options: any = {}) {
    if (!state || !first || !second || first === second) return false;
    const resolveOptions = options && typeof options === 'object' ? options : {};
    const publish = resolveOptions.publish !== false;
    const touchedBodies = resolveOptions.touchedBodies || null;
    const firstRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(first);
    const secondRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(second);
    if (!firstRect || !secondRect) return false;
    const overlapX = Math.min(firstRect.right, secondRect.right) - Math.max(firstRect.left, secondRect.left);
    const overlapY = Math.min(firstRect.bottom, secondRect.bottom) - Math.max(firstRect.top, secondRect.top);
    if (overlapX <= 0 || overlapY <= 0) return false;

    const contactKey = [String(first.id || ''), String(second.id || '')].sort().join('\u0000');
    const isNewContact = !state.bodyCollisionContacts || !state.bodyCollisionContacts.has(contactKey);
    if (contacts) contacts.add(contactKey);

    const cat = first.id === 'cat' ? first : second.id === 'cat' ? second : null;
    const other = cat === first ? second : first;
    const userImpulse = cat && state.userImpulse === other;
    // Contact with a prop the user actually moved ends the entry exemption.
    // A press without displacement, or another prop's gesture, does not.
    if (cat && state.entryFall && state.entryMovedBodies?.has(other)) state.entryFall = false;
    const recordImpact = (axis?: any, direction?: any, beforeFirst?: any, beforeSecond?: any) => {
        if (!cat || cat.dragging || state.entryFall) return;
        // Positional corrections of separating bodies are not new impacts.
        if (!other.dragging && direction * (beforeFirst - beforeSecond) >= 0) return;
        const impacts = resolveOptions.catImpacts;
        if (!isNewContact && !userImpulse && !impacts?.has(contactKey)) return;
        const change = Math.abs(cat[axis] - (cat === first ? beforeFirst : beforeSecond));
        if (!change) return;
        if (userImpulse) state.userImpulse = null;
        if (impacts) impacts.set(contactKey, Math.max(change, impacts.get(contactKey) || 0));
        else window.nekoCatMind?.recordCatImpact?.(change);
    };
    const firstCanMove = !first.dragging;
    const secondCanMove = !second.dragging;
    if (!firstCanMove && !secondCanMove) return false;

    const firstInverseMass = firstCanMove ? (Number(first.inverseMass) || 1) : 0;
    const secondInverseMass = secondCanMove ? (Number(second.inverseMass) || 1) : 0;
    const totalInverseMass = firstInverseMass + secondInverseMass;
    if (totalInverseMass <= 0) return false;
    const firstMass = _normalizeNekoIdleCat1PlaygroundBodyMass(first.mass);
    const secondMass = _normalizeNekoIdleCat1PlaygroundBodyMass(second.mass);
    const totalMass = firstMass + secondMass;
    const getDraggedPushRatio = (pusherMass?: any, pushedMass?: any) => {
        const draggedPushRatio = Math.min(1, pusherMass / pushedMass);
        return Number.isFinite(draggedPushRatio) && draggedPushRatio > 0 ? draggedPushRatio : 1;
    };
    const firstShare = firstCanMove && secondCanMove
        ? firstInverseMass / totalInverseMass
        : (firstCanMove ? getDraggedPushRatio(secondMass, firstMass) : 0);
    const secondShare = firstCanMove && secondCanMove
        ? secondInverseMass / totalInverseMass
        : (secondCanMove ? getDraggedPushRatio(firstMass, secondMass) : 0);
    const firstCenterX = firstRect.left + firstRect.width / 2;
    const secondCenterX = secondRect.left + secondRect.width / 2;
    const firstCenterY = firstRect.top + firstRect.height / 2;
    const secondCenterY = secondRect.top + secondRect.height / 2;
    // Dragged-vs-free contacts only (exactly one side can move): callers that
    // know the drag speed pass a scaled push velocity and an eject cap, see
    // _getNekoIdleCat1PlaygroundDragResolveOptions. Free-vs-free contacts keep
    // the elastic exchange untouched.
    const dragPushOverride = Number.isFinite(resolveOptions.dragPushVelocityPxPerSec) &&
        resolveOptions.dragPushVelocityPxPerSec >= 0;
    const dragPushVelocity = dragPushOverride
        ? resolveOptions.dragPushVelocityPxPerSec
        : _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC;
    const getDragPushSpeed = (pushedBody?: any, pusherMass?: any, pushedMass?: any) => dragPushVelocity *
        pushedBody.inverseMass *
        getDraggedPushRatio(pusherMass, pushedMass);
    const dragEjectMaxPx = Number.isFinite(resolveOptions.dragEjectMaxPx) && resolveOptions.dragEjectMaxPx > 0
        ? resolveOptions.dragEjectMaxPx
        : Infinity;
    // The desktop mirror body follows the in-game body's window position, so
    // capping its correction would make the two drift apart until next sync.
    const getEjectDistance = (movingBody?: any, distance?: any) => (firstCanMove && secondCanMove) || movingBody.desktop
        ? distance
        : Math.min(distance, dragEjectMaxPx);

    if (overlapX <= overlapY) {
        const direction = firstCenterX <= secondCenterX ? -1 : 1;
        if (firstCanMove) first.x += direction * getEjectDistance(first, overlapX * firstShare);
        if (secondCanMove) second.x -= direction * getEjectDistance(second, overlapX * secondShare);
        const firstVx = first.vx;
        const secondVx = second.vx;
        if (firstCanMove && secondCanMove) {
            first.vx = ((firstMass * firstVx + secondMass * secondVx) -
                secondMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVx - secondVx)) / totalMass;
            second.vx = ((firstMass * firstVx + secondMass * secondVx) +
                firstMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVx - secondVx)) / totalMass;
        } else if (firstCanMove) {
            first.vx = direction * getDragPushSpeed(first, secondMass, firstMass);
        } else if (secondCanMove) {
            second.vx = -direction * getDragPushSpeed(second, firstMass, secondMass);
        }
        recordImpact('vx', direction, firstVx, secondVx);
        const impactAt = Number.isFinite(resolveOptions.impactAt)
            ? resolveOptions.impactAt
            : (Number.isFinite(state.lastTickAt) && state.lastTickAt > 0
                ? state.lastTickAt
                : performance.now());
        if (isNewContact && firstCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, first, direction < 0 ? 'right' : 'left',
                Math.abs(first.vx - firstVx), impactAt
            );
        }
        if (isNewContact && secondCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, second, direction < 0 ? 'left' : 'right',
                Math.abs(second.vx - secondVx), impactAt
            );
        }
    } else {
        const direction = firstCenterY <= secondCenterY ? -1 : 1;
        if (firstCanMove) first.y += direction * getEjectDistance(first, overlapY * firstShare);
        if (secondCanMove) second.y -= direction * getEjectDistance(second, overlapY * secondShare);
        const firstVy = first.vy;
        const secondVy = second.vy;
        if (firstCanMove && secondCanMove) {
            first.vy = ((firstMass * firstVy + secondMass * secondVy) -
                secondMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVy - secondVy)) / totalMass;
            second.vy = ((firstMass * firstVy + secondMass * secondVy) +
                firstMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVy - secondVy)) / totalMass;
        } else if (firstCanMove) {
            first.vy = direction * getDragPushSpeed(first, secondMass, firstMass);
        } else if (secondCanMove) {
            second.vy = -direction * getDragPushSpeed(second, firstMass, secondMass);
        }
        recordImpact('vy', direction, firstVy, secondVy);
        const impactAt = Number.isFinite(resolveOptions.impactAt)
            ? resolveOptions.impactAt
            : (Number.isFinite(state.lastTickAt) && state.lastTickAt > 0
                ? state.lastTickAt
                : performance.now());
        if (isNewContact && firstCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, first, direction < 0 ? 'down' : 'up',
                Math.abs(first.vy - firstVy), impactAt
            );
        }
        if (isNewContact && secondCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, second, direction < 0 ? 'up' : 'down',
                Math.abs(second.vy - secondVy), impactAt
            );
        }
    }

    [first, second].forEach((body?: any) => {
        if (body.dragging) return;
        _clampNekoIdleCat1PlaygroundBodyToBounds(body);
        if (publish) {
            _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: body.desktop });
        } else if (touchedBodies) {
            touchedBodies.add(body);
        }
    });
    return true;
}


// Push velocity a dragged body hands to what it touches, from the drag speed
// the pointer events measured. A non-finite or negative speed counts as a
// still hold, so the result is always a finite value within the bounds.
export function _getNekoIdleCat1PlaygroundDragPushVelocity(dragSpeedPxPerSec?: any) {
    const speed = Number(dragSpeedPxPerSec);
    const safeSpeed = Number.isFinite(speed) && speed > 0 ? speed : 0;
    return Math.max(
        _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_MIN_VELOCITY_PX_PER_SEC,
        Math.min(
            _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC,
            safeSpeed * _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_SPEED_FACTOR
        )
    );
}


// Resolver options for passes that run while a body is being dragged; empty
// (original resolver behaviour) when nothing is dragged.
// Pointer event time for drag-speed sampling. DOM events expose `timeStamp`;
// desktop-forwarded events carry a lowercase `timestamp`.
export function _getNekoIdleCat1PlaygroundPointerEventTime(event?: any, fallback: any = performance.now()) {
    const eventTime = event && Number.isFinite(event.timeStamp)
        ? event.timeStamp
        : Number(event && event.timestamp);
    return Number.isFinite(eventTime) && eventTime > 0 ? eventTime : fallback;
}


export function _getNekoIdleCat1PlaygroundDragResolveOptions(state?: any) {
    const dragged = state && state.draggingBodyId && state.bodies
        ? state.bodies.get(state.draggingBodyId)
        : null;
    if (!dragged || !dragged.dragging) return {};
    return {
        dragPushVelocityPxPerSec: _getNekoIdleCat1PlaygroundDragPushVelocity(state.dragSpeedPxPerSec),
        dragEjectMaxPx: _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX
    };
}


export function _resolveNekoIdleCat1PlaygroundBodyCollisions(state?: any, options: any = {}) {
    if (!state || !state.bodies) return false;
    const resolveOptions = options && typeof options === 'object' ? options : {};
    const preserveContacts = resolveOptions.preserveContacts === true;
    if (state.bodies.size < 2) {
        if (!preserveContacts) {
            state.bodyCollisionContacts = new Set();
            if (state.pendingDragSweepContacts) state.pendingDragSweepContacts.clear();
        }
        return false;
    }
    const bodies = Array.from(state.bodies.values()).filter((body?: any) => !!body && !body.actionControl);
    const contacts = resolveOptions.contacts || new Set();
    let resolved = false;
    for (let i = 0; i < bodies.length; i += 1) {
        for (let j = i + 1; j < bodies.length; j += 1) {
            resolved = _resolveNekoIdleCat1PlaygroundBodyCollisionPair(
                state, bodies[i], bodies[j], contacts, resolveOptions
            ) || resolved;
        }
    }
    if (preserveContacts) {
        if (!state.bodyCollisionContacts) state.bodyCollisionContacts = new Set();
        contacts.forEach((contactKey?: any) => state.bodyCollisionContacts.add(contactKey));
    } else {
        if (state.pendingDragSweepContacts instanceof Map && state.pendingDragSweepContacts.size > 0) {
            const currentNow = Number.isFinite(resolveOptions.impactAt)
                ? resolveOptions.impactAt
                : (Number.isFinite(state.lastTickAt) && state.lastTickAt > 0
                    ? state.lastTickAt
                    : performance.now());
            state.pendingDragSweepContacts.forEach((confirmedAt?: any, contactKey?: any) => {
                const ids = String(contactKey || '').split('\u0000');
                const first = ids.length === 2 ? state.bodies.get(ids[0]) : null;
                const second = ids.length === 2 ? state.bodies.get(ids[1]) : null;
                if (!first || !second || first.actionControl || second.actionControl ||
                    (!first.dragging && !second.dragging)) {
                    state.pendingDragSweepContacts.delete(contactKey);
                    return;
                }
                const firstRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(first);
                const secondRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(second);
                if (!firstRect || !secondRect) {
                    state.pendingDragSweepContacts.delete(contactKey);
                    return;
                }
                const overlapX = Math.min(firstRect.right, secondRect.right) - Math.max(firstRect.left, secondRect.left);
                const overlapY = Math.min(firstRect.bottom, secondRect.bottom) - Math.max(firstRect.top, secondRect.top);
                const stillTouching = overlapX >= -1 && overlapY >= -1;
                const withinRetainGap = overlapX >= -_NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX &&
                    overlapY >= -_NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX;
                const withinRetainWindow = Number.isFinite(confirmedAt) &&
                    (currentNow - confirmedAt) <= _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS;
                if (stillTouching || (withinRetainGap && withinRetainWindow)) {
                    contacts.add(contactKey);
                } else {
                    state.pendingDragSweepContacts.delete(contactKey);
                }
            });
        }
        state.bodyCollisionContacts = contacts;
    }
    return resolved;
}


export function _isNekoIdleCat1PlaygroundBodyRotating(body?: any) {
    return !!(body && body.rotationEnabled &&
        Math.abs(Number(body.angularVelocity) || 0) > _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC);
}


export function _isNekoIdleCat1PlaygroundBodySettlingRotation(body?: any) {
    return !!(body && body.rotationEnabled && body.rotationSettling);
}


export function _isNekoIdleCat1PlaygroundBodyRestRotationPending(body?: any) {
    if (!_shouldNekoIdleCat1PlaygroundBodySettleRotation(body)) return false;
    if (body.rotationSettling) return true;
    const target = _getNekoIdleCat1PlaygroundNearestRestRotation(body);
    return Math.abs((Number(body.rotation) || 0) - target) > _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD ||
        Math.abs(Number(body.angularVelocity) || 0) > _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC;
}


export function _clampNekoIdleCat1PlaygroundAngularVelocity(value?: any) {
    const velocity = Number(value) || 0;
    return Math.max(
        -_NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC,
        Math.min(velocity, _NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC)
    );
}


export function _getNekoIdleCat1PlaygroundThrowAngularVelocity(body?: any, velocity?: any, state?: any) {
    if (!body || !body.rotationEnabled || !velocity || !state) return 0;
    const width = Math.max(1, Number(body.width) || 1);
    const height = Math.max(1, Number(body.height) || 1);
    const pointerOffsetX = Number(state.pointerOffsetX);
    const pointerOffsetY = Number(state.pointerOffsetY);
    const rx = (Number.isFinite(pointerOffsetX) ? pointerOffsetX : width / 2) - width / 2;
    const ry = (Number.isFinite(pointerOffsetY) ? pointerOffsetY : height / 2) - height / 2;
    const radiusSquared = (rx * rx) + (ry * ry);
    const safeRadiusSquared = Math.max(radiusSquared, Math.pow(Math.max(width, height), 2) * 0.16);
    let angularVelocity = ((rx * velocity.vy) - (ry * velocity.vx)) / safeRadiusSquared;
    if (Math.abs(angularVelocity) < 0.25) {
        angularVelocity = velocity.vx / Math.max(width, height) * 0.65;
    }
    return _clampNekoIdleCat1PlaygroundAngularVelocity(angularVelocity);
}


export function _getNekoIdleCat1PlaygroundCircularRollingBehavior(body?: any) {
    return body && body.rotationBehaviors && body.rotationBehaviors.circularRolling || null;
}


export function _getNekoIdleCat1PlaygroundCircularRollingRadius(body?: any) {
    const behavior = _getNekoIdleCat1PlaygroundCircularRollingBehavior(body);
    if (!behavior) return 0;
    const insets = _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
    const visibleWidth = Math.max(1, (Number(body.width) || 1) - insets.left - insets.right);
    const visibleHeight = Math.max(1, (Number(body.height) || 1) - insets.top - insets.bottom);
    return Math.max(1, Math.min(visibleWidth, visibleHeight) * 0.5 * behavior.radiusScale);
}


export function _isNekoIdleCat1PlaygroundCircularRollingContact(body?: any) {
    return !!(_getNekoIdleCat1PlaygroundCircularRollingBehavior(body) &&
        body.rotationBehaviorState && body.rotationBehaviorState.circularRollingContact &&
        (body.grounded || body.dragging));
}


export function _stepNekoIdleCat1PlaygroundCircularRollingPosition(body?: any, nextX?: any) {
    if (!body || !body.rotationBehaviorState) return false;
    const behavior = _getNekoIdleCat1PlaygroundCircularRollingBehavior(body);
    const state = body.rotationBehaviorState;
    const previousX = Number(state.lastPositionX);
    state.lastPositionX = Number(nextX) || 0;
    if (!body.rotationEnabled || !behavior || (!body.grounded && !body.dragging)) {
        state.circularRollingContact = false;
        return false;
    }
    if (!state.circularRollingContact || !Number.isFinite(previousX)) {
        state.circularRollingContact = true;
        return false;
    }
    const deltaX = state.lastPositionX - previousX;
    const radius = _getNekoIdleCat1PlaygroundCircularRollingRadius(body);
    if (Math.abs(deltaX) <= 0.0001 || radius <= 0) return false;
    body.rotation = (Number(body.rotation) || 0) + deltaX / radius;
    return true;
}


export function _getNekoIdleCat1PlaygroundSteppedRestBehavior(body?: any) {
    return body && body.rotationBehaviors && body.rotationBehaviors.steppedRest || null;
}


export function _getNekoIdleCat1PlaygroundNearestRestRotation(body?: any) {
    const rotation = Number(body && body.rotation) || 0;
    const behavior = _getNekoIdleCat1PlaygroundSteppedRestBehavior(body);
    const step = Math.abs(Number(behavior && behavior.stepRad) || 0);
    if (step <= 0) return rotation;
    const offset = Number(behavior && behavior.offsetRad) || 0;
    return Math.round((rotation - offset) / step) * step + offset;
}


export function _shouldNekoIdleCat1PlaygroundBodySettleRotation(body?: any) {
    const behavior = _getNekoIdleCat1PlaygroundSteppedRestBehavior(body);
    return !!(body && body.rotationEnabled &&
        behavior && Math.abs(Number(behavior.stepRad) || 0) > 0 &&
        body.grounded &&
        !body.dragging);
}


export function _stepNekoIdleCat1PlaygroundBodyRestRotation(body?: any, dt?: any) {
    if (!body || !body.rotationEnabled) return false;
    const shouldSettle = _shouldNekoIdleCat1PlaygroundBodySettleRotation(body);
    if (!shouldSettle) {
        if (body.rotationSettling && (!body.grounded || body.dragging)) {
            body.rotationSettling = false;
        }
        return false;
    }
    if (!body.rotationSettling) {
        body.rotationSettleTarget = _getNekoIdleCat1PlaygroundNearestRestRotation(body);
        if (Math.abs((Number(body.rotation) || 0) - body.rotationSettleTarget) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD &&
            Math.abs(Number(body.angularVelocity) || 0) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC) {
            body.rotation = body.rotationSettleTarget;
            body.angularVelocity = 0;
            _applyNekoIdleCat1PlaygroundBodyRotation(body);
            return false;
        }
        body.rotationSettling = true;
    }

    const current = Number(body.rotation) || 0;
    const target = Number(body.rotationSettleTarget) || 0;
    const delta = target - current;
    const settleSpeed = Math.max(0.001, Number(body.rotationSettleSpeed) ||
        _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC);
    const damping = Math.exp(-settleSpeed * 0.9 * Math.max(0, dt));
    body.angularVelocity = _clampNekoIdleCat1PlaygroundAngularVelocity(
        ((Number(body.angularVelocity) || 0) + (delta * settleSpeed * settleSpeed * dt)) * damping
    );
    body.rotation = current + ((Number(body.angularVelocity) || 0) * dt);

    if (Math.abs(delta) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD &&
        Math.abs(Number(body.angularVelocity) || 0) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC) {
        body.rotation = target;
        body.angularVelocity = 0;
        body.rotationSettling = false;
        _applyNekoIdleCat1PlaygroundBodyRotation(body);
        return false;
    }
    _applyNekoIdleCat1PlaygroundBodyRotation(body);
    return true;
}


export function _stepNekoIdleCat1PlaygroundBodyRotation(body?: any, dt?: any) {
    if (!body || !body.rotationEnabled) return false;
    if (body.rotationSettling) return false;
    if (_isNekoIdleCat1PlaygroundCircularRollingContact(body)) {
        const radius = _getNekoIdleCat1PlaygroundCircularRollingRadius(body);
        body.angularVelocity = radius > 0
            ? _clampNekoIdleCat1PlaygroundAngularVelocity((Number(body.vx) || 0) / radius)
            : 0;
        if (!_isNekoIdleCat1PlaygroundBodyRotating(body)) body.angularVelocity = 0;
        return false;
    }
    if (!_isNekoIdleCat1PlaygroundBodyRotating(body)) {
        body.angularVelocity = 0;
        return false;
    }
    body.rotation = (Number(body.rotation) || 0) + ((Number(body.angularVelocity) || 0) * dt);
    const baseDamping = Number(body.angularDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING;
    const groundDamping = Number(body.angularGroundDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING;
    const damping = body.grounded
        ? Math.min(baseDamping, groundDamping)
        : baseDamping;
    body.angularVelocity *= Math.pow(damping, Math.max(1, dt * 60));
    if (!_isNekoIdleCat1PlaygroundBodyRotating(body)) {
        body.angularVelocity = 0;
    }
    _applyNekoIdleCat1PlaygroundBodyRotation(body);
    return true;
}


export function _syncNekoIdleCat1PlaygroundCatGeometry(button?: any) {
    const state = button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released) return;
    const body = state.bodies.get('cat');
    if (!body) return;
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    if (!body.dragging) {
        _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: true });
    }
}


export function _beginNekoIdleCat1PlaygroundCollisionDeformation(button?: any, body?: any, direction?: any, impactVelocityChange?: any, timestamp?: any) {
    const profile = body && body.collisionDeformationProfile;
    const element = body && body.collisionDeformationElement;
    if (!button || !body || !profile || !element || body.dragging) return false;
    const reduceMotion = !!(window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    return !!window.NekoCollisionDeformation?.beginCollisionDeformation(element, {
        owner: _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER,
        direction,
        impactVelocityChange,
        startedAt: timestamp,
        reducedMotion: reduceMotion,
        strength: profile.strength,
        visibleInsetRatios: body.visibleInsetRatios,
    });
}


export function _renderNekoIdleCat1PlaygroundBodyCollisionDeformation(body?: any, timestamp?: any, reducedMotion?: any) {
    if (!body || !body.collisionDeformationProfile || !body.collisionDeformationElement) return false;
    return !!window.NekoCollisionDeformation?.renderCollisionDeformation(
        body.collisionDeformationElement,
        timestamp,
        reducedMotion,
        body.visibleInsetRatios
    );
}


export function _renderNekoIdleCat1PlaygroundCollisionDeformations(state?: any, timestamp?: any, reducedMotion?: any) {
    if (!state || !state.bodies) return false;
    let active = false;
    state.bodies.forEach((body?: any) => {
        active = _renderNekoIdleCat1PlaygroundBodyCollisionDeformation(
            body,
            timestamp,
            reducedMotion
        ) || active;
    });
    return active;
}


// A delayed interruption takes priority over an offer. A settled ball must
// still belong to this session and be reachable before granting relief.
export function _settleNekoIdleCat1PlaygroundYarnOffer(button?: any, state?: any) {
    const offer = state.pendingOffer;
    const yarn = offer.body;
    if (state.bodies.get(yarn.id) !== yarn || yarn.yarnGeneration !== offer.generation || yarn.dragging) {
        state.pendingOffer = null;
        return;
    }
    if (offer.interrupted) {
        state.pendingOffer = null;
        window.nekoCatMind?.recordYarnInteraction?.(true, Date.now());
        return;
    }
    if (!yarn.grounded || Math.abs(yarn.vx) > 0.5 || Math.abs(yarn.vy) > 0.5 ||
        _isNekoIdleCat1PlaygroundBodyRotating(yarn) || _isNekoIdleCat1PlaygroundBodySettlingRotation(yarn) ||
        window.NekoCollisionDeformation?.isCollisionDeformationActive?.(yarn.collisionDeformationElement)) return;
    state.pendingOffer = null;
    const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
    if (offer.distance >= _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX &&
        target && target.yarnBody === yarn && target.distance <= _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX) {
        window.nekoCatMind?.recordYarnInteraction?.(false, Date.now());
    }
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
        if (!_shouldNekoIdleCat1PlaygroundBodySettleRotation(body)) {
            _stepNekoIdleCat1PlaygroundBodyRotation(body, dt);
        }
        const linearActive = !body.grounded || Math.abs(body.vx) > 0.05 || Math.abs(body.vy) > 0.05;
        const windowPhysics = body.id === 'cat' && window.NekoDesktopWindowGravity?.stepBody(button, body, now);
        if (linearActive && !windowPhysics) {
            const previous: any = { x: body.x, y: body.y };
            // A desktop cat can be grounded above the floor on a window edge.
            // Integrating gravity during a slide would turn resting contact into
            // a bounce and switch to a taller airborne hull inside the window.
            const slidingOnWindow = body.id === 'cat' && body.grounded && body.vy === 0 &&
                body.y < body.floorY - 0.5 && window.NekoDesktopWindowGravity?.isDesktopSupported?.(body);
            if (body.grounded &&
                Math.abs(body.vx) <= _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC &&
                (slidingOnWindow || body.y >= body.floorY - 0.5)) {
                body.vx = 0;
                body.vy = 0;
                if (!slidingOnWindow) body.y = body.floorY;
            } else {
                if (!slidingOnWindow) body.vy += state.gravityPxPerSecond2 * dt;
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
                    body.grounded = false;
                }
            }
            if (body.id === 'cat') {
                window.NekoDesktopWindowGravity?.collideDesktopBody?.(button, body, dt, previous);
                if (slidingOnWindow && body.vy === 0) {
                    body.grounded = window.NekoDesktopWindowGravity.isDesktopSupported(body);
                    if (!body.grounded && body.visibleInsetRatios && body.x !== previous.x) {
                        // Pair collisions can reverse vx before the airborne pose is applied.
                        slideExit = { hull: body.visibleInsetRatios, direction: Math.sign(body.x - previous.x) };
                    }
                }
            }
            _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: body.grounded || body.desktop });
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


export function _startNekoIdleCat1PlaygroundPhysics(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || state.frame) return;
    state.lastTickAt = 0;
    const token = state.token;
    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const stepPhysics = (timestamp?: any) => {
        if (token !== state.token) return;
        _stepNekoIdleCat1PlaygroundPhysics(button, timestamp);
    };
    state.frame = (pacing && typeof pacing.requestPacedFrame === 'function')
        ? pacing.requestPacedFrame(stepPhysics)
        : window.requestAnimationFrame(stepPhysics);
}


export function _stopNekoIdleCat1PlaygroundPhysics(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.frame) return;
    if (typeof state.frame === 'function') {
        try { state.frame(); } catch (_: any) {}
    } else {
        window.cancelAnimationFrame(state.frame);
    }
    state.frame = 0;
}


export function _getNekoIdleCat1PlaygroundScreenPoint(event?: any) {
    const screenX = Number(event && event.screenX);
    const screenY = Number(event && event.screenY);
    return Number.isFinite(screenX) && Number.isFinite(screenY)
        ? { x: screenX, y: screenY }
        : null;
}


export function _isNekoIdleReturnCatDragMovement(deltaX?: any, deltaY?: any) {
    return Math.abs(deltaX) > 5 || Math.abs(deltaY) > 5;
}


export function _dispatchNekoIdleCat1PlaygroundCatDragFact(button?: any, reason?: any, pointer?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    const activity = state && state.catDragActivity;
    if (!activity || activity.terminalReported) return;
    const body = state.bodies.get('cat');
    if (reason === 'return-ball-drag-motion' && body) {
        activity.pathDistancePx += Math.hypot(body.x - activity.lastX, body.y - activity.lastY);
        activity.lastX = body.x;
        activity.lastY = body.y;
    }
    const terminal = reason === 'return-ball-drag-end' || reason === 'return-ball-drag-cancel';
    if (terminal) {
        activity.terminalReported = true;
        state.catDragActivity = null;
    }
    const point = pointer || { x: activity.lastX + state.pointerOffsetX, y: activity.lastY + state.pointerOffsetY };
    _dispatchNekoIdleReturnBallManualMove(state.container, reason, {
        source: 'cat1-playground',
        activityId: activity.activityId,
        dragSessionId: activity.dragSessionId,
        tier: button.getAttribute('data-neko-idle-tier'),
        clientX: point.x,
        clientY: point.y,
        screenX: point.x + (Number(window.screenX) || 0),
        screenY: point.y + (Number(window.screenY) || 0),
        timestamp: Date.now(),
        pathDistancePx: activity.pathDistancePx,
        displacementPx: Math.hypot(activity.lastX - activity.startX, activity.lastY - activity.startY),
        durationMs: Math.max(0, Date.now() - activity.startedAt),
        dragCancelled: reason === 'return-ball-drag-cancel',
        restoreArt: options.restoreArt !== false
    });
}


// All DOM/carrier/Playground releases use this one screen-coordinate sampler.
export function _createNekoIdleDragSampleSession() {
    return { samples: [], moved: false };
}


export function _recordNekoIdleDragSample(session?: any, detail?: any) {
    if (!session || !detail) return;
    const x = Number(detail.screenX ?? detail.x);
    const y = Number(detail.screenY ?? detail.y);
    const timestamp = Number.isFinite(detail.timestamp) ? detail.timestamp : Date.now();
    if (![x, y, timestamp].every(Number.isFinite)) return;
    const last = session.samples[session.samples.length - 1];
    if (last && timestamp < last.timestamp) return;
    const point: any = { x, y, timestamp };
    if (last && timestamp === last.timestamp) session.samples[session.samples.length - 1] = point;
    else session.samples.push(point);
    while (session.samples.length > 2 && (session.samples.length > 32
        || session.samples[0].timestamp < timestamp - 120)) session.samples.shift();
}


export function _getNekoIdleDragReleaseVelocity(session?: any, releasedAt?: any, cancelled: any = false) {
    if (!session || cancelled || !session.moved) return null;
    const releaseTime = Number.isFinite(releasedAt) ? releasedAt : Date.now();
    const samples = session.samples.filter((point: any) => point.timestamp >= releaseTime - 120
        && point.timestamp <= releaseTime);
    if (samples.length < 2 || releaseTime > Date.now()) return null;
    const first = samples[0], last = samples[samples.length - 1];
    if (releaseTime - last.timestamp > 100) return null;
    const dt = Math.max(8, releaseTime - first.timestamp) / 1000;
    const clamp = (value: any) => Math.max(-1800, Math.min(1800, value));
    return { vx: clamp((last.x - first.x) / dt), vy: clamp((last.y - first.y) / dt) };
}


export function _recordNekoIdleCat1PlaygroundPointerSample(state?: any, event?: any, fallback?: any) {
    if (!state || !state.pointerSampleSession) return;
    const point = _getNekoIdleCat1PlaygroundScreenPoint(event) || fallback;
    if (!point) return;
    _recordNekoIdleDragSample(state.pointerSampleSession, {
        screenX: point.x,
        screenY: point.y,
        timestamp: event && Number.isFinite(event.timestamp) ? event.timestamp : Date.now()
    });
}


export function _dispatchNekoIdleCat1PlaygroundDragState(active?: any, bodyId?: any) {
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-drag-state', {
            detail: { active: active === true, bodyId: bodyId || '', timestamp: Date.now() }
        }));
    } catch (_: any) {}
}


export function _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state?: any, options?: any) {
    if (!state || !state.container || typeof state.container.getAttribute !== 'function') return false;
    const held = state.container.getAttribute('data-neko-cat1-playground-pointer');
    if (held !== 'question-block' && held !== 'desktop-yarn') return false;
    state.container.removeAttribute('data-neko-cat1-playground-pointer');
    if (!options || options.notify !== false) {
        _dispatchNekoIdleCat1PlaygroundDragState(false, held);
    }
    return true;
}


export function _getNekoIdleCat1PlaygroundPointerVelocity(state?: any, cancelled: any = false, releasedAt: any = Date.now()) {
    return _getNekoIdleDragReleaseVelocity(state && state.pointerSampleSession, releasedAt, cancelled)
        || { vx: 0, vy: 0 };
}


export function _resolveNekoIdleCat1PlaygroundPointerClient(state?: any, body?: any, event?: any) {
    const rawClientX = Number(event && event.clientX);
    const rawClientY = Number(event && event.clientY);
    const fallback: any = {
        x: Number.isFinite(rawClientX) ? rawClientX : 0,
        y: Number.isFinite(rawClientY) ? rawClientY : 0
    };
    if (!state || !body || !event) return fallback;

    const screenX = Number(event.screenX);
    const screenY = Number(event.screenY);
    const windowScreenX = Number(window.screenX);
    const windowScreenY = Number(window.screenY);
    if (![screenX, screenY, windowScreenX, windowScreenY].every(Number.isFinite)) {
        return fallback;
    }

    const screenClient: any = {
        x: screenX - windowScreenX,
        y: screenY - windowScreenY
    };
    if (![screenClient.x, screenClient.y].every(Number.isFinite)) return fallback;

    const clientNextX = fallback.x - state.pointerOffsetX;
    const clientNextY = fallback.y - state.pointerOffsetY;
    const screenNextX = screenClient.x - state.pointerOffsetX;
    const screenNextY = screenClient.y - state.pointerOffsetY;
    const clientDistance = Math.hypot(clientNextX - body.x, clientNextY - body.y);
    const screenDistance = Math.hypot(screenNextX - body.x, screenNextY - body.y);

    return screenDistance + 1 < clientDistance ? screenClient : fallback;
}


export function _getNekoIdleCat1PlaygroundBodyForEvent(state?: any, event?: any) {
    if (!state || !event) return null;
    const target = event.target;
    let matched: any = null;
    state.bodies.forEach((body?: any) => {
        if (matched || !body || !body.element) return;
        if (body.element === target || (typeof body.element.contains === 'function' && body.element.contains(target))) {
            matched = body;
        }
    });
    return matched;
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


export function _getNekoIdleCat1PlaygroundActiveDesktopBody() {
    let matchedButton: any = null;
    let matchedBody: any = null;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (matchedBody || !_isNekoIdleCat1PlaygroundDropActive(button)) return;
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (!state || !state.bodies) return;
        state.bodies.forEach((body?: any) => {
            if (matchedBody || !body || !body.desktop) return;
            matchedButton = button;
            matchedBody = body;
        });
    });
    return matchedButton && matchedBody ? { button: matchedButton, body: matchedBody } : null;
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


export function _suppressNekoIdleCat1PlaygroundClick(button?: any, bodyId?: any) {
    const state = button.__nekoIdleCat1PlaygroundDropState;
    state.suppressClickBodyId = bodyId;
    if (state.suppressClickTimer) clearTimeout(state.suppressClickTimer);
    state.suppressClickTimer = setTimeout(() => {
        if (button.__nekoIdleCat1PlaygroundDropState === state) {
            state.pointerMoved = false;
            state.suppressClickBodyId = '';
            state.suppressClickTimer = 0;
        }
    }, 80);
}


export function _prepareNekoIdleCat1PlaygroundBubbleInputHandoff(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || _isNekoIdleCat1PlaygroundDropActive(button)) return;
    state.thoughtBubblePointerIds.delete(event.pointerId);
    if (state.suppressClickBodyId !== 'thought-bubble') return;
    if (state.suppressClickTimer) clearTimeout(state.suppressClickTimer);
    state.suppressClickBodyId = '';
    state.suppressClickTimer = 0;
}


export function _finishNekoIdleCat1PlaygroundBubblePointer(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.thoughtBubblePointerIds.delete(event && event.pointerId)) return false;
    _suppressNekoIdleCat1PlaygroundClick(button, 'thought-bubble');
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


export function _suppressNekoIdleCat1PlaygroundNonCatNativeEvent(event?: any) {
    if (!event) return;
    try { event.preventDefault(); } catch (_: any) {}
    try { event.stopPropagation(); } catch (_: any) {}
    try { event.stopImmediatePropagation(); } catch (_: any) {}
}


export function _clearNekoIdleCat1PlaygroundPointerListeners(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.pointerHandlers) return;
    state.pointerHandlers.forEach((binding?: any) => {
        if (!binding || !binding.element) return;
        binding.element.removeEventListener(binding.type, binding.handler, binding.options || false);
    });
    state.pointerHandlers = [];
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


export function _startNekoIdleCat1PlaygroundDropAfterYarnTargetReady(button?: any, detail?: any) {
    if (!button) return false;
    _cancelNekoIdleCat1PlaygroundPendingEntry(button);
    _clearNekoIdleCat1QuestionMark(button);
    _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
    if (_getNekoIdleCat1PairMoveChatTarget()) {
        return _startNekoIdleCat1PlaygroundDrop(button, Object.assign({}, detail || {}, {
            restoreChatOnExit: false
        }));
    }

    _requestNekoIdleCat1PlaygroundYarnTarget(detail);
    const startedAt = Date.now();
    const pending: any = {
        frame: 0,
        timer: 0,
        token: startedAt,
        detail: Object.assign({}, detail && typeof detail === 'object' ? detail : {}, {
            restoreChatOnExit: true
        }),
        restoreChatOnExit: true
    };
    button.__nekoIdleCat1PlaygroundPendingEntry = pending;

    const finish = () => {
        if (!button || button.__nekoIdleCat1PlaygroundPendingEntry !== pending) return false;
        button.__nekoIdleCat1PlaygroundPendingEntry = null;
        _startNekoIdleCat1PlaygroundDrop(button, pending.detail);
        return true;
    };
    const schedulePoll = () => {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        if (pacing && typeof pacing.requestPacedFrame === 'function') {
            pending.frame = pacing.requestPacedFrame(poll);
        } else if (typeof window.requestAnimationFrame === 'function') {
            pending.frame = window.requestAnimationFrame(poll);
        } else {
            pending.timer = setTimeout(poll, 40);
        }
    };
    const poll = () => {
        if (!button || button.__nekoIdleCat1PlaygroundPendingEntry !== pending) return;
        pending.frame = 0;
        if (_getNekoIdleCat1PairMoveChatTarget() ||
            Date.now() - startedAt >= _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS) {
            finish();
            return;
        }
        schedulePoll();
    };

    schedulePoll();
    return true;
}


export function _startNekoIdleCat1PlaygroundDrop(button?: any, detail?: any, options: any = {}) {
    if (!button) return false;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) return true;
    if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1) return false;
    const entryDetail = Object.assign({}, detail || {}, { catOnly: !!options.catOnly });
    const state = _acquireNekoIdleCat1PlaygroundDropLifecycle(button, entryDetail);
    if (!state) return false;
    _syncNekoIdleReturnCurrentArt(button);
    if (!_registerNekoIdleCat1PlaygroundPhysicsBodies(button, {
        catOnly: !!options.catOnly
    })) {
        _releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'no-bodies');
        _applyNekoIdleReturnPresentation(button, button.getAttribute('data-neko-idle-tier'));
        return false;
    }
    _installNekoIdleCat1PlaygroundPointerListeners(button);
    _refreshNekoIdleCat1PlaygroundViewportBottom();
    _startNekoIdleCat1PlaygroundPhysics(button);
    return true;
}


export function _handleNekoIdleCat1PlaygroundEntryRequest(event?: any) {
    const visitCatScene = window.nekoVisitCatScene;
    if (visitCatScene && typeof visitCatScene.isActive === 'function' && visitCatScene.isActive()) {
        const button = _getNekoIdleCat1PlaygroundEntryButton();
        if (!button) return false;
        const detail = event && event.detail ? event.detail : {};
        if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return false;
        _clearNekoIdleCat1QuestionMark(button);
        _clearNekoIdleCat1PlaygroundQuestionBlockClone(button);
        return _startNekoIdleCat1PlaygroundDrop(button, detail, { catOnly: true });
    }
    const button = _getNekoIdleCat1PlaygroundEntryButton();
    if (!button) return false;
    const detail = event && event.detail ? event.detail : null;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) {
        _clearNekoIdleCat1QuestionMark(button);
        _clearNekoIdleCat1PlaygroundQuestionBlockClone(button);
        return false;
    }
    if (detail && detail.questionBlockScreenRect &&
        !_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'question-mark-entry')) {
        _storeNekoIdleCat1PlaygroundQuestionBlockClone(
            button,
            _createNekoIdleCat1PlaygroundQuestionBlockCloneFromScreenRect(detail.questionBlockScreenRect, button)
        );
    }
    return _startNekoIdleCat1PlaygroundDropAfterYarnTargetReady(button, detail);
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

export function initIdlePlayground(): void {
    if (typeof window !== 'undefined') {
        window.nekoIdleCat1Playground = Object.freeze({
            isGravityCatEnabled: _isNekoIdleCat1GravityCatEnabled,
            setGravityCatEnabled: _setNekoIdleCat1GravityCatEnabled,
            requestGravityEntry: () => _requestNekoIdleCat1GravityEntry('gravity-cat-setting'),
            isActive: _isNekoIdleCat1PlaygroundActiveAnywhere,
            getYarnMass: _readNekoIdleCat1PlaygroundYarnMass,
            setYarnMass: _setNekoIdleCat1PlaygroundYarnMass,
            enterVisitMode: _switchNekoIdleCat1PlaygroundToVisitMode,
        });
        window.addEventListener('neko:idle-cat1-playground-entry-request', _handleNekoIdleCat1PlaygroundEntryRequest);
        window.addEventListener('storage', _handleNekoIdleCat1PlaygroundYarnMassStorage);
        window.addEventListener('neko:cat-local-active-change', _handleNekoIdleCat1GravityCatActiveChange);
        window.addEventListener('neko:cat-mind:interaction-reset', () => {
            // Tier changes keep the physics world and pointer capture alive.
            _forEachNekoIdleReturnButton((button: any) => {
                const state = button.__nekoIdleCat1PlaygroundDropState;
                if (state?.active) _clearNekoIdleCat1PlaygroundInteraction(state);
            });
        });
        window.addEventListener('neko:auto-goodbye:state-change', _handleNekoIdleCat1GravityCatTierChange);
        window.addEventListener('neko:idle-cat1-playground-desktop-pointer', _handleNekoIdleCat1PlaygroundDesktopPointerEvent);
        window.addEventListener('neko:idle-cat1-playground-yarn-activation-ack', _handleNekoIdleCat1PlaygroundYarnActivationAck);
        window.addEventListener('react-chat-window:chat-surface-mode-change', _handleNekoIdleCat1PlaygroundChatSurfaceModeChange);
        window.addEventListener('neko:idle-chat-minimized-state', _handleNekoIdleCat1PlaygroundChatMinimizedState);
        window.addEventListener('electron-display-changed', () => {
            _refreshNekoIdleCat1PlaygroundViewportBottom();
        });
        window.addEventListener('pagehide', () => {
            _releaseAllNekoIdleCat1PlaygroundDropLifecycles('pagehide');
        });
        window.addEventListener('beforeunload', () => {
            _releaseAllNekoIdleCat1PlaygroundDropLifecycles('beforeunload');
        });
    }
}
