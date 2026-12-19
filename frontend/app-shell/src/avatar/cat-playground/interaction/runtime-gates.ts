/** Read presentation, movement, audio and resting state for provider decisions. */

import { _nekoIdleCat1AmbientSoundState, _nekoIdleSleepSoundState } from '../../floating-controls/cat-resources';
import {
    _NEKO_GOODBYE_IDLE_APPEARANCE_BALL,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_NONE,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import {
    _clearNekoIdleThoughtBubble,
    _isAnyNekoIdleCat1EatActionActive,
    _isAnyNekoIdleCat1PlayActionActive,
    _isAnyNekoIdleCat1StretchActionActive,
    _isAnyNekoIdleCat1VisualActionActive,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1VisualActionActive,
    _isNekoIdleDesktopWindowInteractionActionActive,
} from '../actions/action-state';
import {
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnContainerFromButton,
    _isAnyNekoIdleReturnDragActionActive,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCompactSurfaceDragging,
} from '../drag/return-controls';
import { _getNekoIdleVisibleElementRect, _readNekoAutoGoodbyeVisualTier } from '../idle-journey-and-presentation';
import {
    _isAnyNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundCatPresentationStable,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
} from '../playground/scene';
import {
    _isAnyNekoCatMindReturnPending,
    _isAnyNekoIdleReturnDragActionBlocking,
    _isNekoCatMindTransitionActive,
    _isNekoIdlePresentationTransitionActive,
    _isNekoIdleReturnDragActionBlocking,
    _isNekoIdleReturnPending,
} from './action-events';
import { _getNekoGoodbyeIdleAppearance, _normalizeNekoIdleReturnTier } from './assets-and-sound';

export function _isNekoIdleCat1IndependentActionActive(button?: any, capability?: any, options: any = {}) {
    return _isNekoIdleCat1EatActionActive(button) ||
        _isNekoIdleCat1VisualActionActive(button) ||
        _isNekoIdleCat1StretchActionActive(button) ||
        _isNekoIdleCat1PlayActionActive(button) ||
        _isNekoIdleCat1PlaygroundEntryOrDropActive(button, capability, options) ||
        _isNekoIdleDesktopWindowInteractionActionActive(button);
}

export function _isAnyNekoIdleCat1IndependentActionActive(capability?: any, options: any = {}) {
    return _isAnyNekoIdleCat1EatActionActive() ||
        _isAnyNekoIdleCat1VisualActionActive(options.exceptVisualButton) ||
        _isAnyNekoIdleCat1StretchActionActive() ||
        _isAnyNekoIdleCat1PlayActionActive() ||
        _isAnyNekoIdleCat1PlaygroundDropActive(capability, options) ||
        _isNekoIdleDesktopWindowInteractionActionActive();
}

export function _isNekoCatMindButtonContainerVisible(button?: any) {
    const container = _getNekoIdleReturnContainerFromButton(button);
    return !!(container && container.style.display !== 'none');
}

export function _findNekoCatMindVisibleButtonForTier(tier?: any) {
    let found: any = null;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (!found && _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) === _normalizeNekoIdleReturnTier(tier) &&
            _isNekoCatMindButtonContainerVisible(button)) found = button;
    });
    return found;
}

export function _isNekoCatMindAudioActionActive() {
    return !!(_nekoIdleCat1AmbientSoundState.catMindActionId || _nekoIdleSleepSoundState.catMindActionId);
}

export function _getNekoCatMindYarnRuntimeGateSnapshot() {
    try {
        const adapter = typeof window !== 'undefined' ? window.NekoCatMindYarnObservationAdapter : null;
        const snapshot = adapter && typeof adapter.getGateSnapshot === 'function'
            ? adapter.getGateSnapshot()
            : null;
        return {
            yarnDragActive: !!(snapshot && snapshot.yarnDragActive),
            yarnSettling: !!(snapshot && snapshot.yarnSettling),
        };
    } catch (_: any) {
        return { yarnDragActive: false, yarnSettling: false };
    }
}

export function _isNekoIdleCat1PositionStateMoving(state?: any, allowUnsettledIdle: any = false) {
    if (state.paused || state.frame || state.pendingWalkTimer || state.pendingWalkReady ||
        state.pairMovePlan || state.pairMoveFrame) return true;
    if (!state.profile) return true;
    return state.substate !== state.profile.idleSubstate || (!allowUnsettledIdle && state.actionSettled !== true);
}

export function _isNekoIdleCat1PositionPresentationBusy(button?: any) {
    if (_isNekoIdleCat1PlaygroundDropActive(button)) return _isNekoIdleCat1PlaygroundMoveActive(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button);
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state) return false;
    if (state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) return true;
    return _isNekoIdleCat1PositionStateMoving(state);
}

// Cat Mind only yields while the cat is moving or unsettled. A settled compact
// top-edge perch is a resting spot that the social-ping reaction is built for;
// desktop-window interactions still treat that perch as occupied (see above).
export function _isNekoCatMindCat1PositionBusy(button?: any) {
    if (_isNekoIdleCat1PlaygroundDropActive(button)) return _isNekoIdleCat1PlaygroundMoveActive(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button);
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state) return false;
    return _isNekoIdleCat1PositionStateMoving(state);
}

let _nekoCatMindRestSuspended = false;

export function _isNekoCatMindResting(tier?: any) {
    if (_nekoCatMindRestSuspended || document.hidden) return false;
    const button = _findNekoCatMindVisibleButtonForTier(tier);
    if (!button || button.isConnected === false) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || container.isConnected === false || container.getAttribute('data-neko-return-visible') === 'false' ||
        !_getNekoIdleVisibleElementRect(container) || _isNekoIdleReturnPending(button) ||
        _isNekoIdleReturnDragActionBlocking(button) || _isNekoIdlePresentationTransitionActive(button) ||
        _isNekoIdleCat1EatActionActive(button) || _isNekoIdleCat1PlayActionActive(button) ||
        _isNekoIdleCat1StretchActionActive(button) || _isNekoIdleCat1VisualActionActive(button)) return false;
    const gravity = window.NekoDesktopWindowGravity;
    if (gravity?.isMoving?.(button) || (gravity?.isActive?.(button) && gravity.getState().pointerHeld)) return false;
    const journey = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    if (journey && (journey.pairMovePlan || journey.walkActivity || journey.playgroundJourney ||
        journey.compactTopEdgeDropAnimationTimer || (journey.profile && journey.substate === journey.profile.walkingSubstate))) return false;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        return _isNekoIdleCat1PlaygroundCatPresentationStable(button, { allowOwnedHoverTransition: true });
    }
    if (window.NekoDesktopWindowTopEdgePerch?.isActive?.(button)) {
        return window.NekoDesktopWindowTopEdgePerch.getState().phase === 'perched';
    }
    return !_isNekoIdleDesktopWindowInteractionActionActive(button) && !_isNekoIdleCat1EdgePeekActive(button);
}

export function _watchNekoCatMindRest(changed?: any) {
    avatarBaseState.catMindRestChanged = changed;
    _nekoCatMindRestSuspended = false;
    const suspend = () => { _nekoCatMindRestSuspended = true; changed(); };
    const resume = () => { _nekoCatMindRestSuspended = false; changed(); };
    const listeners = [
        [document, 'visibilitychange', changed], [document, 'freeze', suspend], [document, 'resume', resume],
        [window, 'pagehide', suspend], [window, 'pageshow', resume],
        [window, 'neko:desktop-window-gravity-motion', changed],
        [window, 'neko:idle-cat1-playground-state', changed],
        [window, 'neko:return-ball-manual-move', changed]
    ];
    listeners.forEach(([target, name, listener]: any) => target.addEventListener?.(name, listener));
    // A container may be hidden by inline styles. Ignore per-frame position
    // writes without consulting layout or opening an extra decision tick.
    const visibleStyles: any = new WeakMap();
    const styleChanged = (element: any) => {
        const { display, visibility, opacity } = element.style;
        const visible = display !== 'none' && visibility !== 'hidden' && (!opacity || Number(opacity) > 0.01);
        if (visibleStyles.get(element) === visible) return false;
        visibleStyles.set(element, visible);
        return true;
    };
    const observer = typeof MutationObserver === 'function' ? new MutationObserver((records: any) => {
        if (records.some((record: any) => record.attributeName !== 'style' || styleChanged(record.target))) changed();
    }) : null;
    if (observer) _forEachNekoIdleReturnButton((button?: any) => {
        const container = _getNekoIdleReturnContainerFromButton(button);
        observer.observe(button, { attributeFilter: ['class', 'data-neko-idle-tier'] });
        if (!container) return;
        styleChanged(container);
        observer.observe(container, { attributeFilter: [
            'class', 'style', 'hidden', 'data-dragging', 'data-neko-return-visible',
            'data-neko-return-click-suppressed', 'data-neko-model-cat-transitioning'
        ] });
    });
    return () => {
        observer?.disconnect();
        listeners.forEach(([target, name, listener]: any) => target.removeEventListener?.(name, listener));
        avatarBaseState.catMindRestChanged = null;
    };
}

export function _getNekoCatMindRuntimeGateSnapshot() {
    const tier = _getActiveNekoIdleReturnTier(); const button = _findNekoCatMindVisibleButtonForTier(tier);
    const yarnGate = _getNekoCatMindYarnRuntimeGateSnapshot();
    return Object.freeze({ returnPending: _isAnyNekoCatMindReturnPending(), dragPending: _isAnyNekoIdleReturnDragActionBlocking(), dragging: _isAnyNekoIdleReturnDragActionActive(),
        edgePeekActive: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EdgePeekActive(button),
        transitionActive: _isNekoCatMindTransitionActive(button), activeIndependentAction: _isAnyNekoIdleCat1IndependentActionActive('idle-feedback') || _isNekoCatMindAudioActionActive(),
        cat1PositionPresentationBusy: tier === _NEKO_IDLE_TIER_CAT1 && _isNekoCatMindCat1PositionBusy(button),
        returnBallVisible: !!button, validCatRuntime: tier !== _NEKO_IDLE_TIER_NONE, chatSurfaceDragging: _isNekoIdleCompactSurfaceDragging(),
        yarnDragActive: yarnGate.yarnDragActive, yarnSettling: yarnGate.yarnSettling, tier });
}

export function _clearNekoIdleThoughtBubbleForTier(tier?: any, poppingAudio: any = null) {
    _forEachNekoIdleReturnButton((button?: any) => {
        if (poppingAudio && button.__nekoIdleThoughtBubblePop?.audio === poppingAudio) return;
        if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) === _normalizeNekoIdleReturnTier(tier)) {
            _clearNekoIdleThoughtBubble(button);
        }
    });
}

export function _getActiveNekoIdleReturnTier() {
    // 球形态下按钮 tier 被强制为 none，此处不能再 fallback 到 visualTier，
    // 否则重新打开猫音频开关会在呼吸球上排猫叫/睡觉声
    if (_getNekoGoodbyeIdleAppearance() === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
        return _NEKO_IDLE_TIER_NONE;
    }
    let activeTier = _NEKO_IDLE_TIER_NONE;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (activeTier !== _NEKO_IDLE_TIER_NONE) return;
        activeTier = _normalizeNekoIdleReturnTier(button && button.getAttribute('data-neko-idle-tier'));
    });
    return activeTier !== _NEKO_IDLE_TIER_NONE ? activeTier : _readNekoAutoGoodbyeVisualTier();
}
