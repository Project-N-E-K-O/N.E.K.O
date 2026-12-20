/** Project journey state to the compact mirror and settle motion activity. */

import { _isNekoCatAppearanceWideArtUrl } from '../../floating-controls/cat-resources';
import {
    _NEKO_CAT_IDLE_OBSERVATION_TYPES,
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_IDLE_CAT1_COMPACT_MIRROR_SETTLE_HIDE_DELAY_MS,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_REARM_DISTANCE_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX,
    _NEKO_IDLE_CAT1_LAYER_FOLLOW_REASSERT_MS,
    _NEKO_IDLE_CAT1_LAYER_RELEASE_DELAY_MS,
    _NEKO_IDLE_CAT1_LAYER_REQUEST_HEARTBEAT_MS,
    _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_ATTR,
    _NEKO_IDLE_CAT1_NATIVE_YARN_VISUAL_ANCHOR_ATTR,
    _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE,
    _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX,
    _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
    _NEKO_IDLE_TIER_CAT1,
} from '../../floating-controls/constants';
import {
    _getNekoDesktopVirtualElementRect,
    _getNekoDesktopVirtualViewportOrigin,
} from '../../floating-controls/viewport';
import {
    _completeNekoIdleCat1WalkActivity,
    _dispatchNekoIdleCat1MotionInputRegionState,
    _getNekoIdleCat1CompactTopEdgeTarget,
    _getNekoIdleCat1NativeYarnSide,
    _getNekoIdleCat1PairMoveActivityFacts,
    _getNekoIdleChatCompactSurfaceRect,
    _getNekoIdleChatMinimizedRect,
    _getNekoIdleCurrentCharacterName,
    _normalizeNekoIdleScreenRect,
    _usesNekoIdleCat1NativeYarnVisualAnchor,
} from '../idle-journey-and-presentation';
import {
    _clearNekoCatMindStateAction,
    _dispatchNekoCatIdleObservationSource,
    _dispatchNekoCatMindActionResult,
    _getNekoCatMindCancelResult,
    _reportNekoCatMindStateActionResult,
} from '../interaction/action-events';
import { _getNekoIdleReturnAssetUrl, _normalizeNekoIdleReturnTier } from '../interaction/assets-and-sound';
import { _applyNekoIdleGifPlaybackRate, _clearNekoIdleGifPlaybackSource } from './animation';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _NEKO_IDLE_RETURN_SUBACTION_PROFILES,
    _forEachNekoIdleReturnButton,
    _getNekoIdleNowMs,
    _getNekoIdleReturnButtonFromContainer,
    _getNekoIdleReturnContainerFromButton,
} from './return-controls';

export function _getNekoIdleReturnSubactionProfile(tier?: any) {
    return _NEKO_IDLE_RETURN_SUBACTION_PROFILES[_normalizeNekoIdleReturnTier(tier)] || null;
}

export function _getNekoIdleReturnSubactionProfileForButton(button?: any) {
    return _getNekoIdleReturnSubactionProfile(button && button.getAttribute('data-neko-idle-tier'));
}

export function _formatNekoIdleCat1WalkSpeedRate(rate?: any) {
    const value = Number(rate);
    if (!Number.isFinite(value) || value <= 0) return '1';
    return Math.round(value * 1000) / 1000 + '';
}

export function _dispatchNekoIdleCat1LayerRequest(container?: any, active?: any, reason?: any, options: any = {}) {
    if (!container) return;
    const nextActive = !!active;
    const now = Date.now();
    const previousActive = !!container.__nekoIdleCat1LayerRequestActive;
    const previousAt = Number(container.__nekoIdleCat1LayerRequestAt) || 0;
    if (!options.force &&
        previousActive === nextActive &&
        (!nextActive || now - previousAt < _NEKO_IDLE_CAT1_LAYER_REQUEST_HEARTBEAT_MS)) {
        return;
    }
    container.__nekoIdleCat1LayerRequestActive = nextActive;
    container.__nekoIdleCat1LayerRequestAt = now;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-layer-request', {
            detail: {
                active: nextActive,
                reason: reason || (nextActive ? 'compact-top-edge' : 'default-layer'),
                targetKind: nextActive ? _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE : '',
                containerId: container.id || '',
                timestamp: now
            }
        }));
    } catch (_: any) {}
}

export function _clearNekoIdleCat1LayerReleaseTimer(container?: any) {
    if (!container || !container.__nekoIdleCat1LayerReleaseTimer) return;
    clearTimeout(container.__nekoIdleCat1LayerReleaseTimer);
    container.__nekoIdleCat1LayerReleaseTimer = 0;
}

export function _stopNekoIdleCat1LayerHeartbeat(container?: any) {
    if (!container || !container.__nekoIdleCat1LayerHeartbeatTimer) return;
    clearInterval(container.__nekoIdleCat1LayerHeartbeatTimer);
    container.__nekoIdleCat1LayerHeartbeatTimer = 0;
}

export function _startNekoIdleCat1LayerHeartbeat(container?: any) {
    if (!container || container.__nekoIdleCat1LayerHeartbeatTimer) return;
    container.__nekoIdleCat1LayerHeartbeatTimer = setInterval(() => {
        if (!container.isConnected ||
            container.style.display === 'none' ||
            !container.__nekoIdleCat1LayerRequestActive) {
            _stopNekoIdleCat1LayerHeartbeat(container);
            _clearNekoIdleCat1LayerReleaseTimer(container);
            _dispatchNekoIdleCat1LayerRequest(container, false, 'layer-heartbeat-ended', { force: true });
            return;
        }
        _dispatchNekoIdleCat1LayerRequest(container, true, 'compact-top-edge-heartbeat', { force: true });
    }, _NEKO_IDLE_CAT1_LAYER_REQUEST_HEARTBEAT_MS);
}

export function _syncNekoIdleCat1LayerRequest(container?: any, active?: any, reason?: any) {
    if (!container) return;
    if (active) {
        _clearNekoIdleCat1LayerReleaseTimer(container);
        _startNekoIdleCat1LayerHeartbeat(container);
        _dispatchNekoIdleCat1LayerRequest(container, true, reason || 'compact-top-edge');
        return;
    }

    if (!container.__nekoIdleCat1LayerRequestActive) return;
    if (container.__nekoIdleCat1LayerReleaseTimer) return;
    container.__nekoIdleCat1LayerReleaseTimer = setTimeout(() => {
        container.__nekoIdleCat1LayerReleaseTimer = 0;
        if (!container.isConnected) return;
        _stopNekoIdleCat1LayerHeartbeat(container);
        _dispatchNekoIdleCat1LayerRequest(container, false, reason || 'default-layer', { force: true });
    }, _NEKO_IDLE_CAT1_LAYER_RELEASE_DELAY_MS);
}

export function _reassertNekoIdleCat1LayerForFollow(container?: any) {
    if (!container) return;
    const now = Date.now();
    const previousAt = Number(container.__nekoIdleCat1LayerFollowReassertAt) || 0;
    if (now - previousAt < _NEKO_IDLE_CAT1_LAYER_FOLLOW_REASSERT_MS) return;
    container.__nekoIdleCat1LayerFollowReassertAt = now;
    _dispatchNekoIdleCat1LayerRequest(container, true, 'compact-top-edge-follow', { force: true });
}

export function _getNekoIdleScreenRectFromCompactSurfaceRect(rect?: any) {
    const normalized = _normalizeNekoIdleScreenRect(rect);
    if (!normalized) return null;
    const virtualOrigin = _getNekoDesktopVirtualViewportOrigin();
    const explicitLeft = Number(rect && rect.screenLeft);
    const explicitTop = Number(rect && rect.screenTop);
    const left = Number.isFinite(explicitLeft)
        ? explicitLeft
        : virtualOrigin.x + normalized.left;
    const top = Number.isFinite(explicitTop)
        ? explicitTop
        : virtualOrigin.y + normalized.top;
    return {
        left: Math.round(left),
        top: Math.round(top),
        width: Math.round(normalized.width),
        height: Math.round(normalized.height)
    };
}

export function _postNekoIdleCat1CompactMirrorState(payload?: any) {
    const message = Object.assign({
        action: 'idle_cat1_compact_mirror_state',
        source: 'pet-window',
        lanlan_name: _getNekoIdleCurrentCharacterName(),
        timestamp: Date.now()
    }, payload || {});
    let dispatchedLocal = false;
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-compact-mirror-state', {
            detail: Object.assign({
                via: 'local'
            }, message)
        }));
        dispatchedLocal = true;
    } catch (_: any) {}

    const channel = window.appInterpage && window.appInterpage.nekoBroadcastChannel;
    if (!channel || typeof channel.postMessage !== 'function') return dispatchedLocal;
    try {
        channel.postMessage(message);
        return true;
    } catch (error: any) {
        if (typeof console !== 'undefined' && console.warn) {
            console.warn('[NekoIdleCat1] compact mirror postMessage failed:', error && error.message ? error.message : error);
        }
        return dispatchedLocal;
    }
}

export function _setNekoIdleCat1CompactMirrorActive(button?: any, container?: any, active?: any, options: any = {}) {
    if (!container) return false;
    const nextActive = !!active;
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (nextActive && container.__nekoIdleCat1CompactMirrorSettleTimer) {
        clearTimeout(container.__nekoIdleCat1CompactMirrorSettleTimer);
        container.__nekoIdleCat1CompactMirrorSettleTimer = 0;
    }
    if (!nextActive) {
        const inactiveReason = options.reason || 'inactive';
        if (
            inactiveReason === 'compact-surface-settled' &&
            !options.forceImmediate &&
            container.__nekoIdleCat1CompactMirrorActive
        ) {
            if (!container.__nekoIdleCat1CompactMirrorSettleTimer) {
                container.__nekoIdleCat1CompactMirrorSettleTimer = setTimeout(() => {
                    container.__nekoIdleCat1CompactMirrorSettleTimer = 0;
                    _setNekoIdleCat1CompactMirrorActive(button, container, false, {
                        reason: inactiveReason,
                        forceImmediate: true
                    });
                }, _NEKO_IDLE_CAT1_COMPACT_MIRROR_SETTLE_HIDE_DELAY_MS);
            }
            return true;
        }
        if (container.__nekoIdleCat1CompactMirrorSettleTimer) {
            clearTimeout(container.__nekoIdleCat1CompactMirrorSettleTimer);
            container.__nekoIdleCat1CompactMirrorSettleTimer = 0;
        }
        if (!container.__nekoIdleCat1CompactMirrorActive) return true;
        container.__nekoIdleCat1CompactMirrorActive = false;
        container.classList.remove('is-cat1-compact-mirror-active');
        _postNekoIdleCat1CompactMirrorState({
            active: false,
            reason: options.reason || 'inactive',
            containerId: container.id || ''
        });
        return true;
    }

    const surfaceScreenRect = _getNekoIdleScreenRectFromCompactSurfaceRect(options.surfaceRect);
    const catRect = _getNekoDesktopVirtualElementRect(container);
    if (!surfaceScreenRect || !catRect || catRect.width <= 0 || catRect.height <= 0) return false;
    const activeArt = button && typeof button.querySelector === 'function'
        ? button.querySelector('.neko-idle-return-art')
        : null;
    const currentArtUrl = activeArt && typeof activeArt.getAttribute === 'function'
        ? activeArt.getAttribute('src') || ''
        : '';
    const assetUrl = options.assetUrl || currentArtUrl || _getNekoIdleReturnAssetUrl(_NEKO_IDLE_TIER_CAT1);
    const buttonArtLayout = button && typeof button.getAttribute === 'function'
        ? button.getAttribute('data-neko-cat1-visual-layout') || ''
        : '';
    const requestedArtLayout = options.artLayout || buttonArtLayout;
    const artLayout = requestedArtLayout === 'wide-centered' || requestedArtLayout === 'tall-bottom'
        ? requestedArtLayout
        : '';
    const target = options.target || null;
    const anchorRatio = target && Number.isFinite(Number(target.anchorRatio))
        ? Math.max(0, Math.min(1, Number(target.anchorRatio)))
        : (state && Number.isFinite(Number(state.compactFollowAnchorRatio))
            ? Math.max(0, Math.min(1, Number(state.compactFollowAnchorRatio)))
            : 0.5);
    const posted = _postNekoIdleCat1CompactMirrorState({
        active: true,
        reason: options.reason || 'compact-follow',
        containerId: container.id || '',
        surfaceScreenRect: surfaceScreenRect,
        anchorRatio: anchorRatio,
        catRect: {
            width: Math.round(catRect.width),
            height: Math.round(catRect.height)
        },
        overlapPx: _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX,
        sidePaddingPx: _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX,
        assetUrl,
        artLayout,
        wideArt: artLayout === 'wide-centered' ||
            _isNekoCatAppearanceWideArtUrl('action.cat1.play_yarn', assetUrl),
        facingRight: !!(state && state.facingRight)
    });
    if (!posted) return false;
    container.__nekoIdleCat1CompactMirrorActive = true;
    container.classList.add('is-cat1-compact-mirror-active');
    return true;
}

export function _deactivateNekoIdleCat1CompactMirrors(reason?: any) {
    _forEachNekoIdleReturnButton((button?: any) => {
        const container = _getNekoIdleReturnContainerFromButton(button);
        if (container) {
            _setNekoIdleCat1CompactMirrorActive(button, container, false, { reason: reason || 'inactive' });
        }
    });
}

export function _setNekoIdleCat1Classes(button?: any, state?: any) {
    if (!button) return;
    const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const container = _getNekoIdleReturnContainerFromButton(button);
    const substate = state ? state.substate : profile.idleSubstate;
    const paused = !!(state && state.paused);
    const facingRight = !!(state && state.facingRight);
    const targetKind = state && state.targetKind ? state.targetKind : '';
    const onCompactTopEdge = targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE;
    button.classList.toggle(profile.classNames.walking, substate === profile.walkingSubstate);
    button.classList.toggle(profile.classNames.facingRight, facingRight);
    button.classList.toggle(profile.classNames.paused, paused);
    button.classList.toggle(profile.classNames.compactTopEdge, onCompactTopEdge);
    button.setAttribute(profile.dataAttributes.substate, substate);
    if (targetKind) {
        button.setAttribute(profile.dataAttributes.targetKind, targetKind);
    } else {
        button.removeAttribute(profile.dataAttributes.targetKind);
    }
    // Playground side targets come from the physical yarn body, so the CSS
    // image offsets paired with the ordinary native chat ball must not apply.
    const playgroundState = button.__nekoIdleCat1PlaygroundDropState;
    const playgroundOwned = !!(playgroundState && playgroundState.active);
    const nativeYarnRect = targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE && !playgroundOwned
        ? _getNekoIdleChatMinimizedRect()
        : null;
    const nativeYarnVisualAnchor = _usesNekoIdleCat1NativeYarnVisualAnchor(nativeYarnRect);
    const nativeYarnSide = nativeYarnVisualAnchor
        ? _getNekoIdleCat1NativeYarnSide(container, nativeYarnRect)
        : '';
    if (nativeYarnVisualAnchor) {
        button.setAttribute(_NEKO_IDLE_CAT1_NATIVE_YARN_VISUAL_ANCHOR_ATTR, 'true');
    } else {
        button.removeAttribute(_NEKO_IDLE_CAT1_NATIVE_YARN_VISUAL_ANCHOR_ATTR);
    }
    if (nativeYarnSide) {
        button.setAttribute(_NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_ATTR, nativeYarnSide);
    } else {
        button.removeAttribute(_NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_ATTR);
    }
    const speedRate = substate === profile.walkingSubstate
        ? _formatNekoIdleCat1WalkSpeedRate(state && state.walkSpeedRate)
        : '';
    if (speedRate) {
        button.setAttribute('data-neko-cat1-walk-speed-rate', speedRate);
        button.style.setProperty('--neko-idle-cat1-walk-speed-rate', speedRate);
    } else {
        button.removeAttribute('data-neko-cat1-walk-speed-rate');
        button.style.removeProperty('--neko-idle-cat1-walk-speed-rate');
    }
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        if (speedRate) {
            art.setAttribute('data-neko-gif-playback-rate', speedRate);
            art.style.setProperty('--neko-idle-gif-playback-rate', speedRate);
            if (substate === profile.walkingSubstate) {
                _applyNekoIdleGifPlaybackRate(art, profile.assets.walking(), state && state.walkSpeedRate);
            }
        } else {
            art.removeAttribute('data-neko-gif-playback-rate');
            art.style.removeProperty('--neko-idle-gif-playback-rate');
            _clearNekoIdleGifPlaybackSource(art);
        }
    }
    if (container) {
        container.setAttribute(profile.dataAttributes.substate, substate);
        container.setAttribute(profile.dataAttributes.facing, facingRight ? 'right' : 'left');
        if (targetKind) {
            container.setAttribute(profile.dataAttributes.targetKind, targetKind);
        } else {
            container.removeAttribute(profile.dataAttributes.targetKind);
        }
        container.classList.toggle(profile.classNames.walking, substate === profile.walkingSubstate);
        container.classList.toggle(profile.classNames.paused, paused);
        container.classList.toggle(profile.classNames.compactTopEdge, onCompactTopEdge);
        container.style.setProperty(
            'z-index',
            onCompactTopEdge ? _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX : _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
            onCompactTopEdge ? 'important' : ''
        );
        _syncNekoIdleCat1LayerRequest(
            container,
            onCompactTopEdge,
            onCompactTopEdge ? 'compact-top-edge' : 'default-layer'
        );
        if (!onCompactTopEdge) {
            _setNekoIdleCat1CompactMirrorActive(button, container, false, { reason: 'default-layer' });
        }
        if (speedRate) {
            container.setAttribute('data-neko-cat1-walk-speed-rate', speedRate);
            container.style.setProperty('--neko-idle-cat1-walk-speed-rate', speedRate);
        } else {
            container.removeAttribute('data-neko-cat1-walk-speed-rate');
            container.style.removeProperty('--neko-idle-cat1-walk-speed-rate');
        }
    }
}

export function _cancelNekoIdleCat1Frame(state?: any) {
    if (state && state.frame) {
        if (typeof state.frame === 'function') {
            try { state.frame(); } catch (_: any) {}
        } else {
            window.cancelAnimationFrame(state.frame);
        }
        state.frame = 0;
    }
    if (state && state.inputRegionMotionSuppressed) {
        _dispatchNekoIdleCat1MotionInputRegionState(state, false, 'cat1-motion-cancel');
    }
}

export function _cancelNekoIdleCat1SyncFrame(state?: any) {
    if (state && state.syncFrame) {
        if (typeof state.syncFrame === 'function') {
            try { state.syncFrame(); } catch (_: any) {}
        } else {
            window.cancelAnimationFrame(state.syncFrame);
        }
        state.syncFrame = 0;
    }
}

export function _disconnectNekoIdleCat1Observer(state?: any) {
    if (state && state.observer) {
        try { state.observer.disconnect(); } catch (_: any) {}
        state.observer = null;
    }
    if (state && state.containerObserver) {
        try { state.containerObserver.disconnect(); } catch (_: any) {}
        state.containerObserver = null;
    }
}

export function _invalidateNekoIdleCat1CompactTopEdgeSettle(state?: any) {
    if (!state) return;
    state.compactTopEdgeSettleToken = (state.compactTopEdgeSettleToken || 0) + 1;
}

export function _cancelNekoIdleReturnPendingWalk(state?: any) {
    if (!state) return;
    if (state.pendingWalkTimer) {
        clearTimeout(state.pendingWalkTimer);
        state.pendingWalkTimer = 0;
    }
    state.pendingWalkToken = (state.pendingWalkToken || 0) + 1;
    state.pendingWalkDelayMs = 0;
    state.pendingWalkReady = false;
}

export function _settleNekoIdleCat1CancelledWalkActivity(state?: any, reason?: any) {
    if (!state || typeof _completeNekoIdleCat1WalkActivity !== 'function') return null;
    const targetKind = state.targetKind || (state.target && state.target.kind) || '';
    if (state.walkActivity) state.walkActivity.cancelled = true;
    const activityFacts = _completeNekoIdleCat1WalkActivity(state);
    if (!activityFacts) return null;
    // CAT1_WALK_DONE_NEAR_CHAT is the existing physical-walk observation. A
    // cancellation marker keeps the presentation terminal distinct while the
    // already travelled path is still settled exactly once by Cat Mind.
    if (Math.max(0, Number(activityFacts.pathDistancePx) || 0) > 0) {
        _dispatchNekoCatIdleObservationSource(
            _NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_WALK_DONE_NEAR_CHAT,
            Object.assign({
                source: 'cat1-journey',
                tier: state.profile && state.profile.tier,
                timestamp: Date.now(),
                reason: reason || 'cat1-walk-cancelled',
                targetKind: targetKind,
                completed: false,
                cancelled: true
            }, activityFacts)
        );
    }
    return activityFacts;
}

export function _queueNekoCatMindSmallMoveCancelledResult(state?: any, plan?: any, reason?: any) {
    if (!state || state.catMindActionId !== _NEKO_CAT_MIND_ACTION_IDS.CAT1_SMALL_MOVE) return;
    if (plan && plan.playgroundState && state.catMindRunId !== plan.runId) return;
    const actionId = state.catMindActionId;
    const runId = state.catMindRunId;
    const requestId = state.catMindRequestId;
    const startedAt = state.catMindStartedAt;
    const source = state.catMindSource;
    const tier = state.catMindTier || (state.profile && state.profile.tier);
    const activityFacts = typeof _getNekoIdleCat1PairMoveActivityFacts === 'function'
        ? _getNekoIdleCat1PairMoveActivityFacts(plan, Date.now())
        : {
            activityId: plan && plan.activityId ? plan.activityId : runId,
            distancePx: 0,
            pathDistancePx: 0,
            plannedDurationMs: Math.max(0, Number(plan && plan.durationMs) || 0)
        };
    const playgroundRun = !!(plan && plan.playgroundState);
    if (playgroundRun) _clearNekoCatMindStateAction(state);
    const complete = () => {
        if (!playgroundRun && (state.catMindActionId !== actionId || state.catMindRunId !== runId)) return;
        const detail: any = {
            reason,
            source,
            tier,
            runId,
            requestId,
            startedAt,
            detail: Object.assign({
                chatMode: plan && plan.chatMode ? plan.chatMode : '',
                restored: true
            }, activityFacts)
        };
        const result = _getNekoCatMindCancelResult(reason, 'cat1-small-move-finished');
        if (playgroundRun) {
            detail.durationMs = activityFacts.durationMs;
            _dispatchNekoCatMindActionResult(actionId, result, detail);
        } else _reportNekoCatMindStateActionResult(state, result, detail);
    };
    // The journey caller synchronously restores its art/classes after cancelling
    // the plan. Queue the terminal result so that restoration is observable first.
    if (typeof window !== 'undefined' && typeof window.queueMicrotask === 'function') window.queueMicrotask(complete);
    else Promise.resolve().then(complete);
}

export function _resetNekoIdleCat1WalkSpeed(state?: any) {
    if (!state) return;
    state.walkSpeedRate = 1;
    state.walkPreviousDistance = 0;
    state.walkDistanceGrowthPx = 0;
}

export function _resetNekoIdleCat1WalkFinishResolution(state?: any) {
    if (!state) return;
    state.walkFinishResolution = '';
}

export function _resetNekoIdleCat1CompactFollowState(state?: any, options: any = {}) {
    if (!state) return;
    state.compactFollowLastSurfaceRect = null;
    state.compactFollowLastAt = 0;
    state.compactFollowAnchorRatio = null;
    state.compactTopEdgeFastMoveCount = 0;
    if (!options.keepDropCooldown) {
        state.compactTopEdgeDropUntil = 0;
    }
}

export function _clearNekoIdleCat1CompactTopEdgeDropTimers(state?: any) {
    if (!state) return;
    if (state.compactTopEdgeDropAnimationTimer) {
        clearTimeout(state.compactTopEdgeDropAnimationTimer);
        state.compactTopEdgeDropAnimationTimer = 0;
    }
    if (state.compactTopEdgeDropCooldownTimer) {
        clearTimeout(state.compactTopEdgeDropCooldownTimer);
        state.compactTopEdgeDropCooldownTimer = 0;
    }
}

export function _getNekoIdleCat1CompactTopEdgeTargetDistance(container?: any) {
    const surfaceRect = _getNekoIdleChatCompactSurfaceRect();
    const target = _getNekoIdleCat1CompactTopEdgeTarget(container, surfaceRect);
    return target && Number.isFinite(Number(target.distance)) ? Number(target.distance) : Infinity;
}

export function _updateNekoIdleCat1CompactTopEdgeRearmAfterManualMove(container?: any) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state || !container) {
        return {
            rearmed: false,
            shouldSync: false
        };
    }

    const compactTopEdgeRearmWasRequired = !!state.compactTopEdgeRearmRequired ||
        state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE ||
        !!(Number(state.compactTopEdgeDropUntil) || 0);
    const distance = _getNekoIdleCat1CompactTopEdgeTargetDistance(container);
    if (!Number.isFinite(distance)) {
        state.compactTopEdgeRearmRequired = false;
        state.compactTopEdgeDropUntil = 0;
        state.compactFollowAnchorRatio = null;
        return {
            rearmed: false,
            shouldSync: false
        };
    }

    const rearmed = distance <= _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_REARM_DISTANCE_PX;
    if (rearmed) {
        state.compactTopEdgeRearmRequired = false;
        state.compactTopEdgeDropUntil = 0;
        return {
            rearmed: true,
            shouldSync: true
        };
    }

    if (!compactTopEdgeRearmWasRequired) {
        return {
            rearmed: false,
            shouldSync: false
        };
    }

    state.compactTopEdgeRearmRequired = true;
    state.compactFollowAnchorRatio = null;
    state.targetKind = '';
    return {
        rearmed: false,
        shouldSync: false
    };
}

export function _shouldRecheckNekoIdleCat1AfterManualMove(detail?: any) {
    if (!detail || !Number.isFinite(Number(detail.movedDistancePx))) return true;
    return Number(detail.movedDistancePx) >= _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX;
}

export function _getNekoIdleRectCenterMoveDistance(previousRect?: any, nextRect?: any) {
    const previous = _normalizeNekoIdleScreenRect(previousRect);
    const next = _normalizeNekoIdleScreenRect(nextRect);
    if (!previous || !next) return Infinity;
    const previousX = previous.left + previous.width / 2;
    const previousY = previous.top + previous.height / 2;
    const nextX = next.left + next.width / 2;
    const nextY = next.top + next.height / 2;
    return Math.hypot(nextX - previousX, nextY - previousY);
}

export function _rememberNekoIdleCat1CompactFollowSurface(state?: any, surfaceRect?: any, nowMs?: any) {
    if (!state) return;
    const normalized = _normalizeNekoIdleScreenRect(surfaceRect);
    state.compactFollowLastSurfaceRect = normalized;
    state.compactFollowLastAt = normalized ? (Number(nowMs) || _getNekoIdleNowMs()) : 0;
}

export function _rememberNekoIdleCat1CompactFollowAnchor(state?: any, _surfaceRect?: any, target?: any) {
    if (!state) return;
    if (target &&
        target.anchorRatio !== null &&
        target.anchorRatio !== undefined &&
        Number.isFinite(Number(target.anchorRatio))) {
        state.compactFollowAnchorRatio = Math.max(0, Math.min(1, Number(target.anchorRatio)));
    }
}

export function _getNekoIdleCompactSurfaceFollowRect(detail?: any) {
    const currentRect = _getNekoIdleChatCompactSurfaceRect();
    if (currentRect) return currentRect;
    if (detail && detail.visible !== false) {
        return _normalizeNekoIdleScreenRect(detail);
    }
    return null;
}

export function _getNekoIdleCat1CompactFollowSpeed(state?: any, surfaceRect?: any, nowMs?: any) {
    const previousRect = state && state.compactFollowLastSurfaceRect;
    const previousAt = state ? Number(state.compactFollowLastAt) || 0 : 0;
    if (!previousRect || !previousAt) {
        return {
            distancePx: 0,
            speedPxPerSec: 0,
            hasPrevious: false
        };
    }
    const distancePx = _getNekoIdleRectCenterMoveDistance(previousRect, surfaceRect);
    const elapsedMs = Math.max(16, (Number(nowMs) || _getNekoIdleNowMs()) - previousAt);
    return {
        distancePx: Number.isFinite(distancePx) ? distancePx : Infinity,
        speedPxPerSec: Number.isFinite(distancePx) ? (distancePx * 1000) / elapsedMs : Infinity,
        elapsedMs: elapsedMs,
        hasPrevious: true
    };
}
