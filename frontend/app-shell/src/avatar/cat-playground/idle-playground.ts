/** Activate the playground, load gravity settings and own its window listeners. */

import {
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_TARGET_WAIT_MS,
    _NEKO_IDLE_TIER_CAT1,
} from '../floating-controls/constants';
import { _forEachNekoIdleReturnButton } from './drag/return-controls';
import {
    _cancelNekoIdleCat1PlayAction,
    _syncNekoIdleCat1AmbientSoundForTier,
    _syncNekoIdleSleepSoundForTier,
} from './idle-actions-and-audio';
import { _getNekoIdleCat1PairMoveChatTarget } from './idle-journey-and-presentation';
import { _getNekoGoodbyeIdleAppearance, _normalizeNekoIdleReturnTier } from './interaction/assets-and-sound';
import {
    _clearNekoIdleCat1PlaygroundQuestionBlockClone,
    _clearNekoIdleCat1QuestionMark,
    _createNekoIdleCat1PlaygroundQuestionBlockCloneFromScreenRect,
    _setNekoIdleCat1QuestionMarkKeyboardTarget,
    _storeNekoIdleCat1PlaygroundQuestionBlockClone,
} from './interaction/question-mark';
import { _syncNekoIdleReturnCurrentArt } from './journey/appearance';
import { _applyNekoIdleReturnPresentation } from './journey/presentation-bridge';
import {
    _NEKO_IDLE_CAT1_GRAVITY_CAT_STORAGE_KEY,
    _acquireNekoIdleCat1PlaygroundDropLifecycle,
    _getNekoIdleCat1PlaygroundEntryButton,
    _handleNekoIdleCat1GravityCatActiveChange,
    _handleNekoIdleCat1GravityCatTierChange,
    _handleNekoIdleCat1PlaygroundChatMinimizedState,
    _handleNekoIdleCat1PlaygroundChatSurfaceModeChange,
    _handleNekoIdleCat1PlaygroundDesktopPointerEvent,
    _handleNekoIdleCat1PlaygroundPointerUp,
    _handleNekoIdleCat1PlaygroundYarnActivationAck,
    _handleNekoIdleCat1PlaygroundYarnMassStorage,
    _installNekoIdleCat1PlaygroundPointerListeners,
    _isNekoIdleCat1GravityCatEnabled,
    _isNekoIdleCat1PlaygroundActiveAnywhere,
    _readNekoIdleCat1PlaygroundYarnMass,
    _registerNekoIdleCat1PlaygroundPhysicsBodies,
    _releaseNekoIdleCat1PlaygroundDropLifecycle,
    _requestNekoIdleCat1GravityEntry,
    _requestNekoIdleCat1PlaygroundYarnTarget,
    _setNekoIdleCat1PlaygroundYarnMass,
} from './playground/runtime';
import {
    _cancelNekoIdleCat1PlaygroundPendingEntry,
    _cancelNekoIdleCat1PlaygroundYarnSync,
    _clearNekoIdleCat1PlaygroundInteraction,
    _clearNekoIdleCat1PlaygroundPointerListeners,
    _dispatchNekoIdleCat1PlaygroundState,
    _disposeNekoIdleCat1PlaygroundBody,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleCat1PlaygroundEntryPending,
    _refreshNekoIdleCat1PlaygroundViewportBottom,
    _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold,
    _startNekoIdleCat1PlaygroundPhysics,
    _stopNekoIdleCat1PlaygroundPhysics,
} from './playground/scene';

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
