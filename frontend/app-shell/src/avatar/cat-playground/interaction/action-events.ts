/** Track Cat Mind requests and emit completion and observation events. */

import {
    _NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT,
    _NEKO_CAT_MIND_ACTION_REQUEST_EVENT,
    _NEKO_CAT_MIND_ACTION_RESULTS,
    _NEKO_CAT_MIND_ACTION_RESULT_EVENT,
    _NEKO_IDLE_TIER_NONE,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import {
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleReturnDragActionActive,
} from '../drag/return-controls';
import { _normalizeNekoIdleReturnTier } from './assets-and-sound';

// Cat Mind owns scheduling; this file remains the capability/read-only provider
// and the sole adapter from an accepted request to the existing runners.
export function _getNekoCatMindActionRequestEventName() {
    try {
        const name = window.NekoCatMindContract && window.NekoCatMindContract.EVENT_NAMES && window.NekoCatMindContract.EVENT_NAMES.ACTION_REQUEST;
        if (typeof name === 'string' && name) return name;
    } catch (_: any) {}
    return _NEKO_CAT_MIND_ACTION_REQUEST_EVENT;
}

export function _getNekoCatMindActionResultEventName() {
    try {
        const name = window.NekoCatMindContract && window.NekoCatMindContract.EVENT_NAMES && window.NekoCatMindContract.EVENT_NAMES.ACTION_RESULT;
        if (typeof name === 'string' && name) return name;
    } catch (_: any) {}
    return _NEKO_CAT_MIND_ACTION_RESULT_EVENT;
}

export function _nextNekoCatMindActionRunId(actionId?: any) {
    avatarBaseState.catMindActionRunSequence += 1;
    return `${actionId || 'action'}:${avatarBaseState.catMindActionRunSequence}`;
}

export function _beginNekoCatMindStateAction(state?: any, actionId?: any, tier?: any, detail: any = {}) {
    if (!state || !actionId) return null;
    state.catMindActionId = actionId;
    state.catMindRunId = _nextNekoCatMindActionRunId(actionId);
    state.catMindStartedAt = Number.isFinite(Number(detail.timestamp)) ? Number(detail.timestamp) : Date.now();
    state.catMindSource = detail.source || 'avatar-ui-buttons';
    state.catMindRequestId = detail.requestId || '';
    state.catMindTier = _normalizeNekoIdleReturnTier(tier);
    state.catMindResultReported = false;
    return { actionId: state.catMindActionId, runId: state.catMindRunId, requestId: state.catMindRequestId,
        startedAt: state.catMindStartedAt, source: state.catMindSource, tier: state.catMindTier };
}

export function _clearNekoCatMindStateAction(state?: any) {
    if (!state) return;
    state.catMindActionId = '';
    state.catMindRunId = '';
    state.catMindStartedAt = 0;
    state.catMindSource = '';
    state.catMindRequestId = '';
    state.catMindTier = _NEKO_IDLE_TIER_NONE;
    state.catMindResultReported = false;
}

export function _dispatchNekoCatMindActionResult(actionId?: any, result?: any, detail: any = {}) {
    if (!actionId || !result || typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return false;
    const endedAt = Number.isFinite(Number(detail.timestamp)) ? Number(detail.timestamp) : Date.now();
    const startedAt = Number(detail.startedAt);
    const durationMs = Number.isFinite(detail.durationMs) && detail.durationMs >= 0
        ? detail.durationMs
        : Number.isFinite(startedAt) && startedAt > 0 ? Math.max(0, endedAt - startedAt) : 0;
    const payload: any = {
        actionId, result, source: detail.source || 'avatar-ui-buttons',
        tier: _normalizeNekoIdleReturnTier(detail.tier), timestamp: endedAt,
        reason: detail.reason || result,
        detail: _sanitizeNekoCatIdleObservationDetail(Object.assign({}, detail.detail || {}, {
            runId: detail.runId || '', requestId: detail.requestId || '',
            durationMs
        }))
    };
    try {
        window.dispatchEvent(new CustomEvent(_getNekoCatMindActionResultEventName(), { detail: payload }));
        return true;
    } catch (_: any) { return false; }
}

export function _reportNekoCatMindStateActionResult(state?: any, result?: any, detail: any = {}) {
    if (!state || !state.catMindActionId || state.catMindResultReported) return false;
    const runId = state.catMindRunId;
    state.catMindResultReported = true;
    const reported = _dispatchNekoCatMindActionResult(state.catMindActionId, result, Object.assign({}, detail, {
        source: detail.source || state.catMindSource, tier: detail.tier || state.catMindTier,
        runId: detail.runId || state.catMindRunId, requestId: detail.requestId || state.catMindRequestId,
        startedAt: detail.startedAt || state.catMindStartedAt
    }));
    if (state.catMindRunId === runId) _clearNekoCatMindStateAction(state);
    return reported;
}

export function _isNekoCatMindStateActionRunCurrent(state?: any, run?: any, audio: any = null) {
    return !!(state && run && run.actionId && run.runId && state.catMindActionId === run.actionId &&
        state.catMindRunId === run.runId && (!audio || !state.audio || state.audio === audio));
}

export function _reportNekoCatMindStateActionRunResult(state?: any, run?: any, audio?: any, result?: any, detail: any = {}) {
    if (!_isNekoCatMindStateActionRunCurrent(state, run, audio)) return false;
    return _reportNekoCatMindStateActionResult(state, result, Object.assign({
        source: run.source, tier: run.tier, runId: run.runId, requestId: run.requestId, startedAt: run.startedAt
    }, detail));
}

export function _notifyNekoCatMindRunnerAccepted(options?: any, run?: any) {
    try { if (options && typeof options.onAccepted === 'function' && run && run.runId) options.onAccepted(run); } catch (_: any) {}
}

export function _notifyNekoCatMindRunnerStarted(options?: any, run?: any) {
    try { if (options && typeof options.onStarted === 'function' && run && run.runId) return options.onStarted(run); } catch (_: any) {}
}

export function _getNekoCatMindCancelResult(reason?: any, finishedReason?: any) {
    if (finishedReason && reason === finishedReason) return _NEKO_CAT_MIND_ACTION_RESULTS.DONE;
    return /drag|return|tier|container|cat-to-model/.test(String(reason || ''))
        ? _NEKO_CAT_MIND_ACTION_RESULTS.INTERRUPTED : _NEKO_CAT_MIND_ACTION_RESULTS.CANCELLED;
}

export function _makeNekoCatMindProviderDecision(allowed?: any, reason?: any, detail: any = {}) {
    return { allowed: allowed === true, reason: reason || (allowed ? 'allowed' : 'rejected'), detail };
}

// The registry is the single source of action-resource dependencies.  Keep this
// read-only and side-effect free so Cat Mind, manual actions, and local actions
// can share the same preflight without changing runner lifecycle state.
export function _getNekoCatActionResourceCapability(actionId?: any) {
    let registry: any = null;
    try {
        registry = typeof window !== 'undefined' ? window.NekoCatResourceRegistry : null;
    } catch (_: any) {}
    if (!registry || typeof registry.getActionCapabilities !== 'function') {
        return { available: false, reason: 'resource_registry_unavailable', actionId, capability: null };
    }
    let capability: any = null;
    try {
        capability = registry.getActionCapabilities(actionId);
    } catch (_: any) {
        return { available: false, reason: 'resource_registry_error', actionId, capability: null };
    }
    if (!capability || capability.available !== true) {
        return {
            available: false,
            reason: capability && capability.reason ? capability.reason : 'resource_unavailable',
            actionId,
            capability: capability || null
        };
    }
    return { available: true, reason: 'allowed', actionId, capability };
}

export function _isNekoCatActionResourceAvailable(actionId?: any) {
    return _getNekoCatActionResourceCapability(actionId).available === true;
}

export function _isNekoIdleReturnPending(button?: any, releasedButton: any = null) {
    const container = button && _getNekoIdleReturnContainerFromButton(button);
    return !!(container && ((button !== releasedButton && container.getAttribute('data-neko-return-click-suppressed') === 'true') ||
        container.getAttribute('data-neko-model-cat-transitioning') === 'cat-to-model'));
}

export function _isAnyNekoIdleReturnPending(releasedButton: any = null) {
    let pending = false;
    // Ignore only this release's synthetic click guard, never a return transition.
    _forEachNekoIdleReturnButton((button?: any) => { pending ||= _isNekoIdleReturnPending(button, releasedButton); });
    return pending;
}

export function _isNekoCatMindReturnPending(button?: any) {
    return _isNekoIdleReturnPending(button);
}

export function _isAnyNekoCatMindReturnPending() {
    return _isAnyNekoIdleReturnPending();
}

export function _isNekoIdleReturnDragActionBlocking(button?: any) {
    const container = button && _getNekoIdleReturnContainerFromButton(button);
    const dragging = container && container.getAttribute('data-dragging');
    return dragging === 'pending' || dragging === 'true' || _isNekoIdleReturnDragActionActive(button);
}

export function _isAnyNekoIdleReturnDragActionBlocking() {
    let blocking = false;
    _forEachNekoIdleReturnButton((button?: any) => { blocking = blocking || _isNekoIdleReturnDragActionBlocking(button); });
    return blocking;
}

export function _isNekoIdlePresentationTransitionActive(button?: any) {
    if (window.NekoCatArtInput?.isLifting?.(button)) return true;
    const container = button && _getNekoIdleReturnContainerFromButton(button);
    const shell = typeof document !== 'undefined' && typeof document.getElementById === 'function'
        ? document.getElementById('react-chat-window-shell') : null;
    return !!((container && container.getAttribute('data-neko-model-cat-transitioning') &&
        container.getAttribute('data-neko-model-cat-transitioning') !== 'false') ||
        (typeof window.isNekoModelCatTransitionActive === 'function' && window.isNekoModelCatTransitionActive()) ||
        (shell && (shell.classList.contains('is-collapsing') || shell.classList.contains('is-expanding'))));
}

export function _isNekoCatMindTransitionActive(button?: any) {
    return _isNekoIdlePresentationTransitionActive(button);
}

export function _sanitizeNekoCatIdleObservationDetail(detail: any = {}) {
    const result: any = {};
    Object.keys(detail || {}).forEach((key?: any) => {
        if (key === 'button' || key === 'container' || key === 'target' || key === 'originalEvent') return;
        const value = detail[key];
        if (value === null || value === undefined || typeof value === 'string' || typeof value === 'boolean') result[key] = value;
        else if (typeof value === 'number') result[key] = Number.isFinite(value) ? value : null;
    });
    return result;
}

export function _dispatchNekoCatIdleObservationSource(type?: any, detail: any = {}) {
    if (!type || typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return false;
    try {
        window.dispatchEvent(new CustomEvent(_NEKO_CAT_IDLE_OBSERVATION_SOURCE_EVENT, { detail: {
            type, source: detail.source || 'avatar-ui-buttons', tier: _normalizeNekoIdleReturnTier(detail.tier),
            timestamp: Number.isFinite(Number(detail.timestamp)) ? Number(detail.timestamp) : Date.now(),
            detail: _sanitizeNekoCatIdleObservationDetail(detail)
        }}));
        return true;
    } catch (_: any) { return false; }
}
