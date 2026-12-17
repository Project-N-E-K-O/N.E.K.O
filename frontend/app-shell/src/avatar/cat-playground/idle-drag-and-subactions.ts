/**
 * frontend/app-shell/src/avatar/cat-playground/idle-drag-and-subactions.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/idle-drag-and-subactions.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initIdleDragAndSubactions()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { avatarBaseState } from '../floating-controls/state';
import {
    _cancelNekoIdleCat1EatAction,
    _cancelNekoIdleCat1PlayAction,
    _cancelNekoIdleCat1StretchAction,
    _cancelNekoIdleCat1VisualAction,
    _fadeOutNekoIdleCat1DragSound,
    _getNekoIdleCat1ActiveVisualActionProfile,
    _getNekoIdleCat1EatActionAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrl,
    _getNekoIdleVisualActionTier,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1VisualActionActive,
    _playNekoIdleCat1DragSound,
    _playNekoIdleCat1RapidDragSound,
    _syncNekoIdleCat1AmbientSoundForTier,
} from './idle-actions-and-audio';
import {
    _clearNekoCatMindStateAction,
    _dispatchNekoCatIdleObservationSource,
    _dispatchNekoCatMindActionResult,
    _getNekoCatMindCancelResult,
    _getNekoIdleCat1InteractiveAssetUrl,
    _getNekoIdleCat1StretchAssetUrl,
    _getNekoIdleCat1WalkingAssetUrl,
    _getNekoIdleReturnAssetUrl,
    _getNekoIdleReturnAssetVersionSuffix,
    _logNekoIdleReturnDragDebug,
    _normalizeNekoIdleReturnTier,
    _pickNekoIdleReturnDragAssetUrl,
    _reportNekoCatMindStateActionResult,
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton,
} from './idle-assets-and-question';
import {
    _appendNekoIdleCat1PlaygroundMoveActivityPoint,
    _cancelNekoIdleCat1PlaygroundJourney,
    _clampNekoIdleCat1Position,
    _clearNekoIdleCat1WalkApproachSide,
    _completeNekoIdleCat1WalkActivity,
    _dispatchNekoIdleCat1MotionInputRegionState,
    _getNekoIdleCat1CompactTopEdgeTarget,
    _getNekoIdleCat1NativeYarnSide,
    _getNekoIdleCat1PairMoveActivityFacts,
    _getNekoIdleChatCompactSurfaceRect,
    _getNekoIdleChatMinimizedRect,
    _getNekoIdleCurrentLanlanName,
    _normalizeNekoIdleScreenRect,
    _scheduleNekoIdleCat1JourneySync,
    _setNekoIdleCat1ContainerPosition,
    _setNekoIdleCat1PlaygroundMoveFacing,
    _setNekoIdleReturnArtSource,
    _syncNekoIdleReturnCurrentArt,
    _usesNekoIdleCat1NativeYarnVisualAnchor,
} from './idle-journey-and-presentation';
import { _isNekoIdleCat1PlaygroundDropActive, _startNekoIdleCat1PlaygroundPhysics, _syncNekoIdleCat1PlaygroundCatGeometry } from './idle-playground';
import {
    _NEKO_CAT_IDLE_OBSERVATION_TYPES,
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_IDLE_CAT1_CHAT_GAP_PX,
    _NEKO_IDLE_CAT1_COMPACT_MIRROR_SETTLE_HIDE_DELAY_MS,
    _NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_ANIMATION_MS,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_OVERLAP_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_REARM_DISTANCE_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_SIDE_PADDING_PX,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_STEP_PX,
    _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES,
    _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO,
    _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO,
    _NEKO_IDLE_CAT1_LAYER_FOLLOW_REASSERT_MS,
    _NEKO_IDLE_CAT1_LAYER_RELEASE_DELAY_MS,
    _NEKO_IDLE_CAT1_LAYER_REQUEST_HEARTBEAT_MS,
    _NEKO_IDLE_CAT1_NATIVE_YARN_SIDE_ATTR,
    _NEKO_IDLE_CAT1_NATIVE_YARN_VISUAL_ANCHOR_ATTR,
    _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_DISTANCE_PX,
    _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS,
    _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS,
    _NEKO_IDLE_CAT1_RAPID_DRAG_REQUIRED_REVERSALS,
    _NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD,
    _NEKO_IDLE_CAT1_RAPID_DRAG_WINDOW_MS,
    _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_SUBSTATE_IDLE,
    _NEKO_IDLE_CAT1_SUBSTATE_WALKING,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE,
    _NEKO_IDLE_CAT1_WALK_DISTANCE_GROWTH_FOR_MAX_RATE_PX,
    _NEKO_IDLE_CAT1_WALK_DISTANCE_INCREASE_THRESHOLD_PX,
    _NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_WALK_MAX_SPEED_RATE,
    _NEKO_IDLE_CAT1_WALK_MAX_STEP_MS,
    _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_WALK_MIN_STEP_MS,
    _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MAX_MS,
    _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MIN_MS,
    _NEKO_IDLE_CAT1_WALK_SPEED_PX_PER_SEC,
    _NEKO_IDLE_RETURN_BUTTON_SELECTOR,
    _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX,
    _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
    _NEKO_IDLE_RETURN_DRAG_ACTION_CLASS,
    _NEKO_IDLE_RETURN_DRAG_PENDING_CLASS,
    _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_NONE,
} from '../floating-controls/constants';
import {
    _NEKO_IDLE_RETURN_GIF_DURATION_CACHE,
    _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE,
    _getNekoCatAppearanceDurationMs,
    _getNekoCatAppearanceUrl,
    _getNekoDesktopVirtualElementRect,
    _getNekoDesktopVirtualViewportOrigin,
    _getNekoDesktopVirtualViewportSize,
    _isNekoCatAppearanceWideArtUrl,
} from '../floating-controls/core';
export const _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW: any = Object.freeze({
    id: 'cat1-chat-follow',
    tier: _NEKO_IDLE_TIER_CAT1,
    idleSubstate: _NEKO_IDLE_CAT1_SUBSTATE_IDLE,
    walkingSubstate: _NEKO_IDLE_CAT1_SUBSTATE_WALKING,
    classNames: Object.freeze({
        walking: 'is-cat1-walking',
        facingRight: 'is-cat1-facing-right',
        paused: 'is-cat1-hover-paused',
        compactTopEdge: 'is-cat1-on-compact-top-edge'
    }),
    dataAttributes: Object.freeze({
        substate: 'data-neko-cat1-substate',
        facing: 'data-neko-cat1-facing',
        targetKind: 'data-neko-cat1-target'
    }),
    assets: Object.freeze({
        idle: (button: any) => _getNekoIdleReturnAssetUrl(_NEKO_IDLE_TIER_CAT1, button),
        walking: (...args: any[]) => (_getNekoIdleCat1WalkingAssetUrl as any)(...args),
        interactive: (...args: any[]) => (_getNekoIdleCat1InteractiveAssetUrl as any)(...args)
    }),
    target: Object.freeze({
        gapPx: _NEKO_IDLE_CAT1_CHAT_GAP_PX,
        enterDistancePx: _NEKO_IDLE_CAT1_WALK_ENTER_DISTANCE_PX,
        exitDistancePx: _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
        speedPxPerSec: _NEKO_IDLE_CAT1_WALK_SPEED_PX_PER_SEC,
        maxSpeedRate: _NEKO_IDLE_CAT1_WALK_MAX_SPEED_RATE,
        distanceIncreaseThresholdPx: _NEKO_IDLE_CAT1_WALK_DISTANCE_INCREASE_THRESHOLD_PX,
        distanceGrowthForMaxRatePx: _NEKO_IDLE_CAT1_WALK_DISTANCE_GROWTH_FOR_MAX_RATE_PX,
        minStepMs: _NEKO_IDLE_CAT1_WALK_MIN_STEP_MS,
        maxStepMs: _NEKO_IDLE_CAT1_WALK_MAX_STEP_MS
    }),
    startDelay: Object.freeze({
        choices: Object.freeze([
            Object.freeze({ weight: 68, minMs: 0, maxMs: 0 }),
            Object.freeze({ weight: 22, minMs: _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_WALK_SHORT_DELAY_MAX_MS }),
            Object.freeze({ weight: 8, minMs: _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_WALK_MEDIUM_DELAY_MAX_MS }),
            Object.freeze({ weight: 2, minMs: _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_WALK_LONG_DELAY_MAX_MS })
        ])
    }),
    pairMove: Object.freeze({
        minDistancePx: _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DISTANCE_PX,
        maxDistancePx: _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DISTANCE_PX,
        minUsableDistancePx: _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_USABLE_DISTANCE_PX,
        speedPxPerSec: _NEKO_IDLE_CAT1_PAIR_MOVE_SPEED_PX_PER_SEC,
        minDurationMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MIN_DURATION_MS,
        maxDurationMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MAX_DURATION_MS,
        intervalChoices: Object.freeze([
            Object.freeze({ weight: 58, minMs: _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_PAIR_MOVE_SHORT_DELAY_MAX_MS }),
            Object.freeze({ weight: 34, minMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_PAIR_MOVE_MEDIUM_DELAY_MAX_MS }),
            Object.freeze({ weight: 8, minMs: _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MIN_MS, maxMs: _NEKO_IDLE_CAT1_PAIR_MOVE_LONG_DELAY_MAX_MS })
        ])
    })
});


const _NEKO_IDLE_RETURN_SUBACTION_PROFILES: any = Object.freeze({
    [_NEKO_IDLE_TIER_CAT1]: _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW
});

export function _getNekoIdleDesktopStateSourceUpdatedAt(detail?: any, fallbackUpdatedAt?: any) {
    const timestamp = Number(detail && detail.timestamp);
    if (Number.isFinite(timestamp) && timestamp > 0) return timestamp;
    const fallback = Number(fallbackUpdatedAt);
    if (Number.isFinite(fallback) && fallback > 0) return fallback;
    return Date.now();
}


export function _getNekoIdleDesktopStateLifecycleSequence(detail?: any) {
    const sequence = Number(detail && detail.lifecycleSequence);
    return Number.isSafeInteger(sequence) && sequence > 0 ? sequence : 0;
}


export function _compareNekoIdleDesktopStateOrder(sourceUpdatedAt?: any, lifecycleSequence?: any, state?: any) {
    const incomingSourceUpdatedAt = Number(sourceUpdatedAt);
    const currentSourceUpdatedAt = Number(state && state.sourceUpdatedAt);
    if (!Number.isFinite(incomingSourceUpdatedAt) || incomingSourceUpdatedAt <= 0) return 0;
    if (!Number.isFinite(currentSourceUpdatedAt) || currentSourceUpdatedAt <= 0) return 1;
    if (incomingSourceUpdatedAt !== currentSourceUpdatedAt) {
        return incomingSourceUpdatedAt < currentSourceUpdatedAt ? -1 : 1;
    }
    const incomingSequence = Number(lifecycleSequence);
    const currentSequence = Number(state && state.lifecycleSequence);
    if (Number.isSafeInteger(incomingSequence) && incomingSequence > 0 &&
        Number.isSafeInteger(currentSequence) && currentSequence > 0 &&
        incomingSequence !== currentSequence) {
        return incomingSequence < currentSequence ? -1 : 1;
    }
    return 0;
}


export function _isNekoIdleDesktopStateStaleAgainst(sourceUpdatedAt?: any, lifecycleSequence?: any, lifecycleTerminal?: any, state?: any) {
    const order = _compareNekoIdleDesktopStateOrder(sourceUpdatedAt, lifecycleSequence, state);
    if (order !== 0) return order < 0;
    // Legacy/native producers may not carry a sequence. At equal timestamps,
    // an accepted terminal remains authoritative until an explicitly newer
    // sequence (or a later timestamp) proves that the target reopened.
    return !!(state && state.lifecycleTerminal && lifecycleTerminal !== true);
}


export function _isNekoIdleDesktopStateNewerThan(sourceUpdatedAt?: any, lifecycleSequence?: any, state?: any) {
    return _compareNekoIdleDesktopStateOrder(sourceUpdatedAt, lifecycleSequence, state) >= 0;
}


export function _makeNekoIdleDesktopChatMinimizedState(
    minimized?: any,
    screenRect?: any,
    updatedAt?: any,
    sourceUpdatedAt?: any,
    expandedRecent?: any,
    lifecycleSequence: any = 0,
    lifecycleTerminal: any = false
) {
    const active = !!(minimized && screenRect);
    return {
        minimized: active,
        screenRect: active ? screenRect : null,
        updatedAt: updatedAt,
        sourceUpdatedAt: sourceUpdatedAt,
        lifecycleSequence: lifecycleSequence,
        lifecycleTerminal: lifecycleTerminal === true,
        expandedRecent: !active && !!expandedRecent
    };
}


export function _makeNekoIdleDesktopCompactSurfaceState(
    visible?: any,
    screenRect?: any,
    updatedAt?: any,
    sourceUpdatedAt?: any,
    lifecycleSequence: any = 0,
    lifecycleTerminal: any = false
) {
    const active = !!(visible && screenRect);
    return {
        visible: active,
        screenRect: active ? screenRect : null,
        updatedAt: updatedAt,
        sourceUpdatedAt: sourceUpdatedAt,
        lifecycleSequence: lifecycleSequence,
        lifecycleTerminal: lifecycleTerminal === true
    };
}


export function _shouldReduceNekoIdleMotion() {
    try {
        return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (_: any) {}
    return false;
}


export function _readUint16LittleEndian(bytes?: any, offset?: any) {
    if (!bytes || offset < 0 || offset + 1 >= bytes.length) return 0;
    return bytes[offset] | (bytes[offset + 1] << 8);
}


export function _writeUint16LittleEndian(bytes?: any, offset?: any, value?: any) {
    if (!bytes || offset < 0 || offset + 1 >= bytes.length) return;
    const normalized = Math.max(0, Math.min(0xffff, Math.round(Number(value) || 0)));
    bytes[offset] = normalized & 0xff;
    bytes[offset + 1] = (normalized >> 8) & 0xff;
}


export function _parseGifDurationMs(bytes?: any) {
    if (!bytes || bytes.length < 14) return 0;
    const isGif = bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46;
    if (!isGif) return 0;

    let offset = 13;
    const packed = bytes[10];
    if (packed & 0x80) {
        offset += 3 * (1 << ((packed & 0x07) + 1));
    }

    let totalMs = 0;
    let frameCount = 0;
    let pendingDelayCs = 0;

    while (offset < bytes.length) {
        const blockId = bytes[offset++];
        if (blockId === 0x3b) break;

        if (blockId === 0x21) {
            const label = bytes[offset++];
            if (label === 0xf9 && bytes[offset] === 0x04) {
                pendingDelayCs = _readUint16LittleEndian(bytes, offset + 2);
                offset += 6;
                continue;
            }

            while (offset < bytes.length) {
                const size = bytes[offset++];
                if (size === 0) break;
                offset += size;
            }
            continue;
        }

        if (blockId === 0x2c) {
            if (offset + 8 >= bytes.length) break;
            const imagePacked = bytes[offset + 8];
            offset += 9;
            if (imagePacked & 0x80) {
                offset += 3 * (1 << ((imagePacked & 0x07) + 1));
            }
            offset += 1; // LZW minimum code size
            while (offset < bytes.length) {
                const size = bytes[offset++];
                if (size === 0) break;
                offset += size;
            }
            frameCount += 1;
            totalMs += Math.max(20, pendingDelayCs * 10);
            pendingDelayCs = 0;
            continue;
        }

        break;
    }

    return frameCount > 0 ? totalMs : 0;
}


export function _patchGifDelayRate(bytes?: any, rate?: any) {
    if (!bytes || bytes.length < 14) return null;
    const isGif = bytes[0] === 0x47 && bytes[1] === 0x49 && bytes[2] === 0x46;
    if (!isGif) return null;

    const playbackRate = Math.max(1, Number(rate) || 1);
    const patched = new Uint8Array(bytes);
    let offset = 13;
    const packed = patched[10];
    if (packed & 0x80) {
        offset += 3 * (1 << ((packed & 0x07) + 1));
    }

    let changed = false;
    while (offset < patched.length) {
        const blockId = patched[offset++];
        if (blockId === 0x3b) break;

        if (blockId === 0x21) {
            const label = patched[offset++];
            if (label === 0xf9 && patched[offset] === 0x04) {
                const delayOffset = offset + 2;
                const originalDelayCs = _readUint16LittleEndian(patched, delayOffset);
                if (originalDelayCs > 0) {
                    const nextDelayCs = Math.max(2, Math.round(originalDelayCs / playbackRate));
                    if (nextDelayCs !== originalDelayCs) {
                        _writeUint16LittleEndian(patched, delayOffset, nextDelayCs);
                        changed = true;
                    }
                }
                offset += 6;
                continue;
            }

            while (offset < patched.length) {
                const size = patched[offset++];
                if (size === 0) break;
                offset += size;
            }
            continue;
        }

        if (blockId === 0x2c) {
            if (offset + 8 >= patched.length) break;
            const imagePacked = patched[offset + 8];
            offset += 9;
            if (imagePacked & 0x80) {
                offset += 3 * (1 << ((imagePacked & 0x07) + 1));
            }
            offset += 1;
            while (offset < patched.length) {
                const size = patched[offset++];
                if (size === 0) break;
                offset += size;
            }
            continue;
        }

        break;
    }
    return changed ? patched : null;
}


export function _normalizeNekoIdleGifPlaybackRate(rate?: any) {
    const value = Number(rate);
    if (!Number.isFinite(value) || value <= 1.02) return 1;
    return Math.max(1, Math.min(1.5, Math.round(value * 10) / 10));
}


export function _getNekoIdleGifPlaybackSource(src?: any, rate?: any) {
    const playbackRate = _normalizeNekoIdleGifPlaybackRate(rate);
    if (!src || playbackRate <= 1) return Promise.resolve(src || '');
    const cacheKey = `${src}@@${playbackRate}`;
    if (_NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE.has(cacheKey)) {
        return _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE.get(cacheKey);
    }

    const sourcePromise = (async () => {
        try {
            if (typeof fetch !== 'function' || typeof Blob === 'undefined' || typeof URL === 'undefined') {
                return src;
            }
            const response = await fetch(src, { cache: 'force-cache' });
            if (!response || !response.ok) return src;
            const buffer = await response.arrayBuffer();
            const patched = _patchGifDelayRate(new Uint8Array(buffer), playbackRate);
            if (!patched) return src;
            return URL.createObjectURL(new Blob([patched], { type: 'image/gif' }));
        } catch (_: any) {
            return src;
        }
    })();

    _NEKO_IDLE_RETURN_GIF_PLAYBACK_SOURCE_CACHE.set(cacheKey, sourcePromise);
    return sourcePromise;
}


export function _getNekoIdleGifDurationMs(src?: any) {
    if (!src || typeof fetch !== 'function') return Promise.resolve(_NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS);
    if (_NEKO_IDLE_RETURN_GIF_DURATION_CACHE.has(src)) {
        return _NEKO_IDLE_RETURN_GIF_DURATION_CACHE.get(src);
    }

    let durationPromise: any = null;
    const clearFailedCache = () => {
        if (_NEKO_IDLE_RETURN_GIF_DURATION_CACHE.get(src) === durationPromise) {
            _NEKO_IDLE_RETURN_GIF_DURATION_CACHE.delete(src);
        }
    };
    durationPromise = (async () => {
        try {
            const response = await fetch(src, { cache: 'force-cache' });
            if (!response || !response.ok) {
                clearFailedCache();
                return _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS;
            }
            const buffer = await response.arrayBuffer();
            const durationMs = _parseGifDurationMs(new Uint8Array(buffer));
            if (durationMs > 0) return durationMs;
            clearFailedCache();
            return _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS;
        } catch (_: any) {
            clearFailedCache();
            return _NEKO_IDLE_RETURN_GIF_DURATION_FALLBACK_MS;
        }
    })();

    _NEKO_IDLE_RETURN_GIF_DURATION_CACHE.set(src, durationPromise);
    return durationPromise;
}


export function _getNekoIdleAnimationDurationMs(src?: any) {
    const registeredDurationMs = typeof _getNekoCatAppearanceDurationMs === 'function'
        ? _getNekoCatAppearanceDurationMs(src)
        : 0;
    return registeredDurationMs > 0
        ? Promise.resolve(registeredDurationMs)
        : _getNekoIdleGifDurationMs(src);
}


export function _buildNekoIdleAnimationRestartUrl(src?: any, playbackToken?: any) {
    if (!src || !playbackToken) return src || '';
    try {
        const url = new URL(src, window.location.href);
        if (!/\/static\/assets\/cat-resources\/appearance\/.+\.(?:gif|webp)$/i.test(url.pathname)) {
            return src;
        }
        url.searchParams.set('entry', String(playbackToken));
        return url.href;
    } catch (_: any) {
        return src;
    }
}


export function _isNekoIdleAnimationRestartUrlForSource(candidateSrc?: any, baseSrc?: any, playbackToken: any = null) {
    if (!candidateSrc || !baseSrc) return false;
    try {
        const candidate = new URL(candidateSrc, window.location.href);
        const base = new URL(baseSrc, window.location.href);
        if (playbackToken !== null && playbackToken !== undefined &&
            candidate.searchParams.get('entry') !== String(playbackToken)) {
            return false;
        }
        candidate.searchParams.delete('entry');
        base.searchParams.delete('entry');
        return candidate.href === base.href;
    } catch (_: any) {
        return playbackToken === null || playbackToken === undefined
            ? candidateSrc === baseSrc
            : candidateSrc === _buildNekoIdleAnimationRestartUrl(baseSrc, playbackToken);
    }
}


export function _cleanupNekoIdleArtTransition(art?: any) {
    if (!art) return;
    if (art.__nekoIdleTransitionTimer) {
        clearTimeout(art.__nekoIdleTransitionTimer);
        art.__nekoIdleTransitionTimer = 0;
    }
    if (typeof art.__nekoIdleTransitionPreloadCancel === 'function') {
        try { art.__nekoIdleTransitionPreloadCancel(); } catch (_: any) {}
    }
    art.__nekoIdleTransitionPreloadCancel = null;
    if (art.__nekoIdleTransitionPreload) {
        art.__nekoIdleTransitionPreload.onload = null;
        art.__nekoIdleTransitionPreload.onerror = null;
        try { art.__nekoIdleTransitionPreload.removeAttribute('src'); } catch (_: any) {}
    }
    art.__nekoIdleTransitionPreload = null;
    if (art.__nekoIdleTransitionNext) {
        // 丢弃过渡临时 <img> 前先清空 src，让 Blink 立即释放动画资源的解码帧缓存
        // （MEM_MAPPED 共享内存）。否则每次 idle 美术过渡都 createElement 一个新 <img>
        // 播 cat-idle 动画时，removeChild 后解码缓冲不及时回收，长期累积撑高 committed。
        try { art.__nekoIdleTransitionNext.removeAttribute('src'); } catch (_: any) {}
        if (art.__nekoIdleTransitionNext.parentNode) {
            art.__nekoIdleTransitionNext.parentNode.removeChild(art.__nekoIdleTransitionNext);
        }
    }
    art.__nekoIdleTransitionNext = null;
    art.__nekoIdleTransitionTo = '';

    const button = art.closest('.neko-idle-return-btn');
    if (button) {
        button.classList.remove('is-tier-transitioning');
    }
}


export function _clearNekoIdleGifPlaybackSource(art?: any) {
    if (!art) return;
    art.__nekoIdleGifPlaybackToken = (art.__nekoIdleGifPlaybackToken || 0) + 1;
    art.__nekoIdleGifPlaybackBaseSrc = '';
    art.__nekoIdleGifPlaybackRate = 1;
}


export function _clearNekoIdleHoverPlayback(art?: any) {
    if (!art) return;
    if (art.__nekoIdleHoverTimer) {
        clearTimeout(art.__nekoIdleHoverTimer);
        art.__nekoIdleHoverTimer = 0;
    }
    art.__nekoIdleHoverToken = (art.__nekoIdleHoverToken || 0) + 1;
    art.__nekoIdleHoverSrc = '';
    art.__nekoIdleHoverFallback = null;
    art.__nekoIdleHoverTier = '';
    art.__nekoIdleHoverStartedAt = 0;
    art.__nekoIdleHoverPausedJourney = false;
}


export function _applyNekoIdleGifPlaybackRate(art?: any, baseSrc?: any, rate?: any) {
    if (!art || !baseSrc) return;
    const playbackRate = _normalizeNekoIdleGifPlaybackRate(rate);
    if (playbackRate <= 1) {
        _clearNekoIdleGifPlaybackSource(art);
        if ((art.getAttribute('src') || '') !== baseSrc) {
            art.src = baseSrc;
        }
        return;
    }

    if (art.__nekoIdleGifPlaybackBaseSrc === baseSrc &&
        art.__nekoIdleGifPlaybackRate === playbackRate) {
        return;
    }

    const token = (art.__nekoIdleGifPlaybackToken || 0) + 1;
    art.__nekoIdleGifPlaybackToken = token;
    art.__nekoIdleGifPlaybackBaseSrc = baseSrc;
    art.__nekoIdleGifPlaybackRate = playbackRate;
    _getNekoIdleGifPlaybackSource(baseSrc, playbackRate).then((nextSrc?: any) => {
        if ((art.__nekoIdleGifPlaybackToken || 0) !== token) return;
        if (art.__nekoIdleGifPlaybackBaseSrc !== baseSrc) return;
        if (art.__nekoIdleGifPlaybackRate !== playbackRate) return;
        if (!nextSrc || (art.getAttribute('src') || '') === nextSrc) return;
        art.src = nextSrc;
    });
}


export function _getNekoIdleReturnCurrentArtUrl(button?: any, tier?: any) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier || (button && button.getAttribute('data-neko-idle-tier')));
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    const playgroundActive = !!(playground && playground.active && !playground.released);
    if (playgroundActive && playground.draggingBodyId === 'cat') {
        return _getNekoIdleReturnDragActionAssetUrl(button, normalizedTier);
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1PlayActionActive(button)) {
        return button.__nekoIdleCat1PlayActionState.assetUrl || avatarBaseState.playAssetUrl;
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1EatActionActive(button)) {
        return _getNekoIdleCat1EatActionAssetUrl(button);
    }
    if (_isNekoIdleCat1VisualActionActive(button)) {
        const visualProfile = _getNekoIdleCat1ActiveVisualActionProfile(button);
        if (visualProfile && _getNekoIdleVisualActionTier(visualProfile) === normalizedTier) {
            return _getNekoIdleCat1VisualActionAssetUrl(button);
        }
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && _isNekoIdleCat1StretchActionActive(button)) {
        return _getNekoIdleCat1StretchAssetUrl();
    }
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 && playgroundActive &&
        _isNekoIdleCat1PlaygroundMoveActive(button)) {
        const state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!state.playgroundJourney || state.substate === state.profile.walkingSubstate) {
            return state.profile.assets.walking();
        }
    }
    if (playgroundActive) {
        const body = playground.bodies.get('cat');
        const airborne = body ? !body.grounded : playground.phase === 'dropping';
        if (airborne) {
            return _getNekoCatAppearanceUrl(`playground.${normalizedTier}.air`, { random: false }) ||
                _getNekoIdleReturnAssetUrl(normalizedTier, button);
        }
        return _getNekoIdleReturnAssetUrl(normalizedTier, button);
    }
    return normalizedTier === _NEKO_IDLE_TIER_CAT1
        ? _getNekoIdleCat1ArtSource(button)
        : _getNekoIdleReturnAssetUrl(normalizedTier, button);
}


export function _getNekoIdleReturnButtonFromArt(art?: any) {
    return art && typeof art.closest === 'function'
        ? art.closest('.neko-idle-return-btn')
        : null;
}


export function _getNekoIdleReturnContainerFromButton(button?: any) {
    return button && typeof button.closest === 'function'
        ? button.closest('[id$="-return-button-container"]')
        : null;
}


export function _getNekoIdleReturnButtonFromContainer(container?: any) {
    return container && typeof container.querySelector === 'function'
        ? container.querySelector('.neko-idle-return-btn')
        : null;
}


export function _getNekoIdleReturnDragActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleReturnDragActionState) {
        button.__nekoIdleReturnDragActionState = {
            active: false,
            token: 0,
            tier: _NEKO_IDLE_TIER_NONE,
            rapidActive: false,
            rapidTimer: 0,
            rapidToken: 0,
            rapidMotion: null,
            activityId: '',
            rapidObservationReported: false
        };
    }
    return button.__nekoIdleReturnDragActionState;
}


export function _isNekoIdleReturnDragActionActive(button?: any) {
    const state = button && button.__nekoIdleReturnDragActionState;
    return !!(state && state.active);
}


export function _isAnyNekoIdleReturnDragActionActive() {
    let active = false;
    document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach((button?: any) => {
        if (active) return;
        active = _isNekoIdleReturnDragActionActive(button);
    });
    return active;
}


export function _clampNekoIdleCat1EdgePeekCoordinate(value?: any, minValue?: any, maxValue?: any) {
    const normalized = Number(value);
    const min = Number(minValue);
    const max = Number(maxValue);
    if (!Number.isFinite(normalized)) return Number.isFinite(min) ? min : 0;
    if (!Number.isFinite(min) || !Number.isFinite(max) || max < min) return normalized;
    return Math.max(min, Math.min(normalized, max));
}


export function _getNekoIdleCat1EdgePeekButton(containerOrButton?: any) {
    if (!containerOrButton) return null;
    if (containerOrButton.classList && containerOrButton.classList.contains('neko-idle-return-btn')) {
        return containerOrButton;
    }
    return _getNekoIdleReturnButtonFromContainer(containerOrButton);
}


export function _clearNekoIdleCat1EdgePeek(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    if (!button) return;
    // Keep the unified edge controller in sync with the legacy visual classes.
    // Clearing the classes without clearing controller state leaves the drag
    // guard out of sync and can either block a later drag or allow stale lock
    // state to survive a cancelled edge peek.
    if (window.NekoEdgePeekController && typeof window.NekoEdgePeekController.clear === 'function') {
        window.NekoEdgePeekController.clear(button);
    }
    _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.forEach((className?: any) => {
        button.classList.remove(className);
    });
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        art.style.removeProperty('--neko-idle-return-edge-visual-shift-y');
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}


export function _isNekoIdleCat1EdgePeekActive(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    return !!(button && _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.some((className?: any) => {
        return button.classList.contains(className);
    }));
}


export function _getNekoIdleCat1EdgePeekActiveEdge(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    if (!button) return '';
    const activeClass = _NEKO_IDLE_CAT1_EDGE_PEEK_CLASSES.find((className?: any) => {
        return button.classList.contains(className);
    });
    return activeClass ? activeClass.replace('is-cat1-edge-peek-', '') : '';
}


export function _isNekoIdleCat1TransferredPeekAnchorActive(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    const container = button
        ? _getNekoIdleReturnContainerFromButton(button)
        : containerOrButton;
    return !!(container && typeof container.getAttribute === 'function' &&
        container.getAttribute('data-neko-live2d-peek-anchor'));
}


export function _isNekoIdleCat1MovementAnchored(containerOrButton?: any) {
    return _isNekoIdleCat1EdgePeekActive(containerOrButton) ||
        _isNekoIdleCat1TransferredPeekAnchorActive(containerOrButton);
}


export function _dispatchNekoIdleCat1EdgePeekAfterDragObservation(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    const edge = _getNekoIdleCat1EdgePeekActiveEdge(button);
    if (!button || !edge) return false;
    _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.EDGE_PEEK_AFTER_DRAG, {
        source: 'return-ball',
        tier: button.getAttribute('data-neko-idle-tier'),
        reason: 'drag-edge-peek',
        edge: edge
    });
    return true;
}


export function _isNekoIdleCat1EdgePeekEligible(containerOrButton?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(containerOrButton);
    return _normalizeNekoIdleReturnTier(button && button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1;
}


export function _getNekoIdleCat1EdgePeekPlacement(left?: any, top?: any, width?: any, height?: any, viewportWidth?: any, viewportHeight?: any) {
    const w = Math.max(1, Number(width) || 0);
    const h = Math.max(1, Number(height) || 0);
    const viewportW = Math.max(w, Number(viewportWidth) || 0);
    const viewportH = Math.max(h, Number(viewportHeight) || 0);
    const currentLeft = Number(left);
    const currentTop = Number(top);
    if (!Number.isFinite(currentLeft) || !Number.isFinite(currentTop)) return null;

    const horizontalThreshold = w * _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
    const verticalThreshold = h * _NEKO_IDLE_CAT1_EDGE_PEEK_TRIGGER_RATIO;
    const nearLeft = currentLeft <= horizontalThreshold;
    const nearRight = viewportW - (currentLeft + w) <= horizontalThreshold;
    const nearTop = currentTop <= verticalThreshold;
    const nearBottom = viewportH - (currentTop + h) <= verticalThreshold;
    if (!nearLeft && !nearRight && !nearTop && !nearBottom) return null;

    let edge = '';
    const centerX = currentLeft + w / 2;
    if (nearTop) {
        if (nearLeft || centerX <= w) edge = 'top-left';
        else if (nearRight || centerX >= viewportW - w) edge = 'top-right';
        else edge = 'top';
    } else if (nearBottom) {
        if (nearLeft || centerX <= w) edge = 'bottom-left';
        else if (nearRight || centerX >= viewportW - w) edge = 'bottom-right';
        else edge = 'bottom';
    } else if (nearLeft) {
        edge = 'left';
    } else if (nearRight) {
        edge = 'right';
    }

    const hiddenX = w * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
    const hiddenY = h * _NEKO_IDLE_CAT1_EDGE_PEEK_HIDDEN_RATIO;
    let nextLeft = currentLeft;
    let nextTop = currentTop;
    if (edge === 'left' || edge === 'top-left' || edge === 'bottom-left') {
        nextLeft = -hiddenX;
    } else if (edge === 'right' || edge === 'top-right' || edge === 'bottom-right') {
        nextLeft = viewportW - w + hiddenX;
    } else {
        nextLeft = _clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w);
    }

    if (edge === 'top' || edge === 'top-left' || edge === 'top-right') {
        nextTop = -hiddenY;
    } else if (edge === 'bottom' || edge === 'bottom-left' || edge === 'bottom-right') {
        nextTop = viewportH - h + hiddenY;
    } else {
        nextTop = _clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h);
    }

    return {
        edge,
        left: Math.round(nextLeft),
        top: Math.round(nextTop)
    };
}


export function _applyNekoIdleCat1EdgePeek(container?: any, placement?: any) {
    const button = _getNekoIdleCat1EdgePeekButton(container);
    if (!container || !button || !placement || !placement.edge) return false;
    _clearNekoIdleCat1EdgePeek(button);
    button.classList.add(`is-cat1-edge-peek-${placement.edge}`);
    if (window.NekoEdgePeekController) window.NekoEdgePeekController.begin({ button: button, container: container, mode: 'drag-edge', edge: placement.edge, phase: 'peeking', sourceRunner: 'idle-drag-and-subactions' });
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
    _cancelNekoIdleCat1Journey(button, { resetArt: false, preserveObservers: true });
    container.style.left = `${placement.left}px`;
    container.style.top = `${placement.top}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
    return true;
}


export function _applyNekoIdleCat1EdgePeekAfterDrag(container?: any, left?: any, top?: any, viewportWidth?: any, viewportHeight?: any) {
    if (!container || !_isNekoIdleCat1EdgePeekEligible(container)) return false;
    const w = container.offsetWidth || 64;
    const h = container.offsetHeight || 64;
    const placement = _getNekoIdleCat1EdgePeekPlacement(left, top, w, h, viewportWidth, viewportHeight);
    return _applyNekoIdleCat1EdgePeek(container, placement);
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


export function _restoreNekoIdleCat1EdgePeekBeforeDrag(container?: any) {
    // Window-edge runners release their own anchor when the corresponding drag event arrives.
    if (!container || window.NekoEdgePeekController?.isCatOnWindowEdge?.(container)) return;
    _clearNekoIdleCat1EdgePeek(container);
    if (!_isNekoIdleCat1EdgePeekEligible(container)) return;
    const w = container.offsetWidth || 64;
    const h = container.offsetHeight || 64;
    const virtualViewport = _getNekoDesktopVirtualViewportSize();
    const viewportW = Math.max(w, virtualViewport.width || 0);
    const viewportH = Math.max(h, virtualViewport.height || 0);
    const rawLeft = parseFloat(container.style.left);
    const rawTop = parseFloat(container.style.top);
    const rect = _getNekoDesktopVirtualElementRect(container);
    const currentLeft = Number.isFinite(rawLeft) ? rawLeft : (rect ? rect.left : 0);
    const currentTop = Number.isFinite(rawTop) ? rawTop : (rect ? rect.top : 0);
    container.style.left = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w))}px`;
    container.style.top = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h))}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
}


export function _clearNekoIdleCat1EdgePeekForTierExit(container?: any) {
    if (!container) return;
    const wasEdgePeekActive = _isNekoIdleCat1EdgePeekActive(container);
    _clearNekoIdleCat1EdgePeek(container);
    if (!wasEdgePeekActive) return;

    const w = container.offsetWidth || 64;
    const h = container.offsetHeight || 64;
    const virtualViewport = _getNekoDesktopVirtualViewportSize();
    const viewportW = Math.max(w, virtualViewport.width || 0);
    const viewportH = Math.max(h, virtualViewport.height || 0);
    const rawLeft = parseFloat(container.style.left);
    const rawTop = parseFloat(container.style.top);
    const rect = _getNekoDesktopVirtualElementRect(container);
    const currentLeft = Number.isFinite(rawLeft) ? rawLeft : (rect ? rect.left : 0);
    const currentTop = Number.isFinite(rawTop) ? rawTop : (rect ? rect.top : 0);
    container.style.left = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentLeft, 0, viewportW - w))}px`;
    container.style.top = `${Math.round(_clampNekoIdleCat1EdgePeekCoordinate(currentTop, 0, viewportH - h))}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
}


export function _getNekoIdleCat1RapidDragAssetUrl(button?: any, tier?: any) {
    if (_normalizeNekoIdleReturnTier(tier) !== _NEKO_IDLE_TIER_CAT1) return '';
    const state = button && button.__nekoIdleReturnDragActionState;
    if (!state || !state.active || !state.rapidActive || !avatarBaseState.rapidDragAssetUrl) return '';
    return `${avatarBaseState.rapidDragAssetUrl}${_getNekoIdleReturnAssetVersionSuffix()}`;
}


export function _isNekoIdleCat1RapidDragCurrentTier(button?: any) {
    return _normalizeNekoIdleReturnTier(button && button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1;
}


export function _resetNekoIdleCat1RapidDragMotion(button?: any) {
    const state = _getNekoIdleReturnDragActionState(button);
    if (!state) return;
    state.rapidMotion = {
        lastX: null,
        lastY: null,
        lastAt: 0,
        lastVector: null,
        reversals: []
    };
}


export function _restoreNekoIdleCat1NormalDragArt(button?: any) {
    if (!button) return;
    const state = button.__nekoIdleReturnDragActionState;
    if (!state || !state.active) return;
    const currentTier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (currentTier !== _NEKO_IDLE_TIER_CAT1 || state.tier !== _NEKO_IDLE_TIER_CAT1) return;
    _setNekoIdleReturnDragActionArt(button, currentTier);
    _playNekoIdleCat1DragSound(currentTier);
}


export function _clearNekoIdleCat1RapidDragReaction(button?: any) {
    const state = button && button.__nekoIdleReturnDragActionState;
    if (!state) return;
    if (state.rapidTimer) {
        clearTimeout(state.rapidTimer);
        state.rapidTimer = 0;
    }
    state.rapidActive = false;
    state.rapidToken += 1;
    _resetNekoIdleCat1RapidDragMotion(button);
}


export function _activateNekoIdleCat1RapidDragReaction(button?: any, tier?: any) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    if (!button || normalizedTier !== _NEKO_IDLE_TIER_CAT1) return false;
    if (!_isNekoIdleCat1RapidDragCurrentTier(button)) return false;
    const state = _getNekoIdleReturnDragActionState(button);
    if (!state || !state.active) return false;
    if (state.rapidActive) return true;

    if (state.rapidTimer) {
        clearTimeout(state.rapidTimer);
        state.rapidTimer = 0;
    }
    state.rapidActive = true;
    state.rapidToken += 1;
    const rapidToken = state.rapidToken;
    _setNekoIdleReturnDragActionArt(button, normalizedTier);
    _playNekoIdleCat1RapidDragSound(normalizedTier);
    // One gesture may play several reactions, but contributes feedback only once.
    if (!state.rapidObservationReported) {
        state.rapidObservationReported = true;
        _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.RAPID_DRAG, {
            source: 'return-ball',
            tier: normalizedTier,
            timestamp: Date.now(),
            reason: 'rapid-drag-detected',
            activityId: state.activityId || ''
        });
    }
    if (!state.active || state.rapidToken !== rapidToken) return true;
    state.rapidTimer = setTimeout(() => {
        if (state.rapidToken !== rapidToken || !state.active || state.tier !== _NEKO_IDLE_TIER_CAT1) return;
        const currentTier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
        state.rapidTimer = 0;
        state.rapidActive = false;
        _resetNekoIdleCat1RapidDragMotion(button);
        if (currentTier !== _NEKO_IDLE_TIER_CAT1) return;
        _restoreNekoIdleCat1NormalDragArt(button);
    }, _NEKO_IDLE_CAT1_RAPID_DRAG_REACTION_MS);
    return true;
}


export function _getNekoIdleDragMotionPoint(detail?: any) {
    const screenX = Number(detail && detail.screenX);
    const screenY = Number(detail && detail.screenY);
    const clientX = Number(detail && detail.clientX);
    const clientY = Number(detail && detail.clientY);
    const hasScreenPoint = Number.isFinite(screenX) && Number.isFinite(screenY);
    const rawX = hasScreenPoint ? screenX : clientX;
    const rawY = hasScreenPoint ? screenY : clientY;
    if (!Number.isFinite(rawX) || !Number.isFinite(rawY)) return null;
    const rawAt = Number(detail && detail.timestamp);
    return {
        x: rawX,
        y: rawY,
        at: Number.isFinite(rawAt) && rawAt > 0 ? rawAt : Date.now()
    };
}


export function _isNekoIdleCat1RapidDragWindowReady(reversals?: any) {
    if (!Array.isArray(reversals) ||
        reversals.length < _NEKO_IDLE_CAT1_RAPID_DRAG_REQUIRED_REVERSALS) {
        return false;
    }
    const first = reversals[0];
    const last = reversals[reversals.length - 1];
    const spanMs = Math.max(0, Number(last && last.at) - Number(first && first.at));
    if (spanMs < _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SPAN_MS) return false;
    const totalDistance = reversals.reduce((sum?: any, item?: any) => {
        return sum + Math.max(0, Number(item && item.distance) || 0);
    }, 0);
    const sustainedSpeed = totalDistance / (spanMs / 1000);
    return sustainedSpeed >= _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_SUSTAINED_SPEED_PX_PER_SEC;
}


export function _getNekoIdleCat1RapidDragVector(point?: any, motion?: any) {
    if (!point || !motion || motion.lastX === null || motion.lastY === null) return null;
    const dx = point.x - motion.lastX;
    const dy = point.y - motion.lastY;
    return {
        dx,
        dy,
        distance: Math.hypot(dx, dy)
    };
}


export function _isNekoIdleCat1RapidDragReversal(previousVector?: any, currentVector?: any) {
    if (!previousVector || !currentVector) return false;
    const previousLength = Math.hypot(previousVector.dx, previousVector.dy);
    const currentLength = Math.hypot(currentVector.dx, currentVector.dy);
    if (previousLength <= 0 || currentLength <= 0) return false;
    const dot = previousVector.dx * currentVector.dx + previousVector.dy * currentVector.dy;
    const cosine = dot / (previousLength * currentLength);
    return cosine <= _NEKO_IDLE_CAT1_RAPID_DRAG_REVERSE_DOT_THRESHOLD;
}


export function _handleNekoIdleCat1RapidDragMotionForContainer(container?: any, detail?: any) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (!button) return false;
    const state = _getNekoIdleReturnDragActionState(button);
    const tier = _normalizeNekoIdleReturnTier(state && state.tier);
    if (!state || !state.active || tier !== _NEKO_IDLE_TIER_CAT1 || state.rapidActive) return false;
    if (!_isNekoIdleCat1RapidDragCurrentTier(button)) return false;

    const point = _getNekoIdleDragMotionPoint(detail);
    if (!point) return false;
    if (!state.rapidMotion) _resetNekoIdleCat1RapidDragMotion(button);
    const motion = state.rapidMotion;
    if (motion.lastX === null || motion.lastY === null || !motion.lastAt) {
        motion.lastX = point.x;
        motion.lastY = point.y;
        motion.lastAt = point.at;
        return false;
    }

    const currentVector = _getNekoIdleCat1RapidDragVector(point, motion);
    if (!currentVector || currentVector.distance < _NEKO_IDLE_CAT1_RAPID_DRAG_MIN_DISTANCE_PX) {
        return false;
    }
    const distance = currentVector.distance;
    const elapsedMs = Math.max(1, point.at - motion.lastAt);

    if (_isNekoIdleCat1RapidDragReversal(motion.lastVector, currentVector) && elapsedMs > 0) {
        const cutoff = point.at - _NEKO_IDLE_CAT1_RAPID_DRAG_WINDOW_MS;
        motion.reversals = motion.reversals.filter((item?: any) => item && item.at >= cutoff);
        motion.reversals.push({
            at: point.at,
            distance: distance
        });
        if (_isNekoIdleCat1RapidDragWindowReady(motion.reversals)) {
            motion.lastX = point.x;
            motion.lastY = point.y;
            motion.lastAt = point.at;
            motion.lastVector = currentVector;
            return _activateNekoIdleCat1RapidDragReaction(button, tier);
        }
    }

    motion.lastX = point.x;
    motion.lastY = point.y;
    motion.lastAt = point.at;
    motion.lastVector = currentVector;
    return false;
}


export function _setNekoIdleReturnDragActionClasses(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle(_NEKO_IDLE_RETURN_DRAG_ACTION_CLASS, !!active);
    if (container) {
        container.classList.toggle(_NEKO_IDLE_RETURN_DRAG_ACTION_CLASS, !!active);
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}


export function _setNekoIdleReturnDragPendingClasses(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle(_NEKO_IDLE_RETURN_DRAG_PENDING_CLASS, !!active);
    if (container) {
        container.classList.toggle(_NEKO_IDLE_RETURN_DRAG_PENDING_CLASS, !!active);
    }
}


export function _getNekoIdleReturnDragActionAssetUrl(button?: any, tier?: any) {
    if (!button) return '';
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const rapidSrc = _getNekoIdleCat1RapidDragAssetUrl(button, normalizedTier);
    const cachedDragSrc = button.__nekoIdleReturnDragAssetTier === normalizedTier
        ? button.__nekoIdleReturnDragAssetUrl
        : '';
    const dragSrc = rapidSrc || cachedDragSrc || _pickNekoIdleReturnDragAssetUrl(normalizedTier);
    if (!dragSrc) return '';
    if (!rapidSrc) {
        button.__nekoIdleReturnDragAssetUrl = dragSrc;
        button.__nekoIdleReturnDragAssetTier = normalizedTier;
    }
    return dragSrc;
}


export function _setNekoIdleReturnDragActionArt(button?: any, tier?: any) {
    if (!button) return;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _syncNekoIdleReturnCurrentArt(button, tier);
        return;
    }
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) return;
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const dragSrc = _getNekoIdleReturnDragActionAssetUrl(button, normalizedTier);
    if (!dragSrc) return;
    _setNekoIdleReturnArtSource(
        art,
        dragSrc,
        normalizedTier,
        { animate: false }
    );
}


export function _prepareNekoIdleReturnDragActionForContainer(container?: any, options: any = {}) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (!button) return;
    const currentState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    if (options.source !== 'cat1-playground' && currentState &&
        currentState.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) {
        currentState.compactTopEdgeRearmRequired = true;
    }
    _logNekoIdleReturnDragDebug('prepare', {
        containerId: container && container.id,
        tier: button.getAttribute('data-neko-idle-tier')
    });
    _setNekoIdleReturnDragPendingClasses(button, true);
}


export function _startNekoIdleReturnDragActionForContainer(container?: any, options: any = {}) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (!button) return;
    _cancelNekoIdleCat1EatAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    _cancelNekoIdleCat1VisualAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    _cancelNekoIdleCat1StretchAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    _cancelNekoIdleCat1PlayAction(button, {
        restoreArt: false,
        reason: 'return-ball-drag-active'
    });
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (tier === _NEKO_IDLE_TIER_NONE) return;
    const state = _getNekoIdleReturnDragActionState(button);
    state.active = true;
    state.token += 1;
    state.tier = tier;
    state.activityId = typeof options.activityId === 'string' ? options.activityId : '';
    state.rapidObservationReported = false;
    _resetNekoIdleCat1RapidDragMotion(button);
    button.__nekoIdleReturnDragAssetTier = tier;
    button.__nekoIdleReturnDragAssetUrl = _pickNekoIdleReturnDragAssetUrl(tier);
    if (options.source !== 'cat1-playground') {
        _cancelNekoIdleCat1Journey(button, {
            resetArt: false,
            preserveObservers: true,
            reason: 'return-ball-drag-active'
        });
    }
    _setNekoIdleReturnDragPendingClasses(button, false);
    _setNekoIdleReturnDragActionClasses(button, true);
    _setNekoIdleReturnDragActionArt(button, tier);
    _playNekoIdleCat1DragSound(tier, { reason: 'return-ball-drag-active' });
    _logNekoIdleReturnDragDebug('active', {
        containerId: container && container.id,
        tier: tier,
        src: button.__nekoIdleReturnDragAssetUrl
    });
}


export function _finishNekoIdleReturnDragAction(button?: any, options: any = {}) {
    if (!button) return;
    _setNekoIdleReturnDragPendingClasses(button, false);
    const state = button.__nekoIdleReturnDragActionState;
    if (!state) return;
    _logNekoIdleReturnDragDebug('finish', {
        buttonId: button.id,
        restoreArt: options.restoreArt !== false,
        tier: button.getAttribute('data-neko-idle-tier')
    });
    _clearNekoIdleCat1RapidDragReaction(button);
    button.__nekoIdleReturnDragAssetUrl = '';
    button.__nekoIdleReturnDragAssetTier = _NEKO_IDLE_TIER_NONE;
    state.active = false;
    state.activityId = '';
    state.rapidObservationReported = false;
    state.token += 1;
    state.tier = _NEKO_IDLE_TIER_NONE;
    _setNekoIdleReturnDragActionClasses(button, false);
    _fadeOutNekoIdleCat1DragSound();

    if (options.restoreArt === false) return;
    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _syncNekoIdleReturnCurrentArt(button);
        return;
    }
    _syncNekoIdleCat1AmbientSoundForTier(button.getAttribute('data-neko-idle-tier'));
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (tier === _NEKO_IDLE_TIER_NONE) return;
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(
            art,
            _getNekoIdleReturnCurrentArtUrl(button, tier),
            tier,
            { animate: false }
        );
    }
}


export function _finishNekoIdleReturnDragActionForContainer(container?: any, options: any = {}) {
    _finishNekoIdleReturnDragAction(_getNekoIdleReturnButtonFromContainer(container), options);
}


export function _getNekoIdleReturnSubactionProfile(tier?: any) {
    return _NEKO_IDLE_RETURN_SUBACTION_PROFILES[_normalizeNekoIdleReturnTier(tier)] || null;
}


export function _getNekoIdleReturnSubactionProfileForButton(button?: any) {
    return _getNekoIdleReturnSubactionProfile(button && button.getAttribute('data-neko-idle-tier'));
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


export function _getNekoIdleCat1ArtSource(button?: any) {
    const profile = _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    if (_isNekoIdleCat1VisualActionActive(button)) {
        return _getNekoIdleCat1VisualActionAssetUrl(button);
    }
    if (_isNekoIdleCat1StretchActionActive(button)) {
        return _getNekoIdleCat1StretchAssetUrl();
    }
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state) return profile.assets.idle(button);
    if (state.substate === profile.walkingSubstate) {
        return profile.assets.walking();
    }
    return profile.assets.idle(button);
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
        lanlan_name: _getNekoIdleCurrentLanlanName(),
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


export function _interruptNekoIdleCat1PairMoveForRetarget(button?: any, state?: any) {
    if (!button || !state || (!state.pairMovePlan && !state.pairMoveFrame)) return false;
    const profile = state.profile || _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    _cancelNekoIdleCat1PairMove(state);
    if (state.substate === profile.idleSubstate) {
        state.target = null;
        state.targetKind = '';
        state.actionSettled = false;
        _resetNekoIdleCat1WalkSpeed(state);
        _setNekoIdleCat1Classes(button, state);
        const art = button.querySelector('.neko-idle-return-art');
        if (art) {
            _setNekoIdleReturnArtSource(art, profile.assets.idle(button), profile.tier, { animate: false });
        }
    }
    return true;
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


export function _getNekoIdleNowMs() {
    return (typeof performance !== 'undefined' && typeof performance.now === 'function')
        ? performance.now()
        : Date.now();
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


export function _cancelNekoIdleCat1JourneyForContainer(container?: any, options: any = {}) {
    _cancelNekoIdleCat1Journey(_getNekoIdleReturnButtonFromContainer(container), {
        resetArt: options.resetArt !== false,
        preserveObservers: options.preserveObservers === true,
        reason: options.reason
    });
}


export function _scheduleNekoIdleCat1JourneySyncForContainer(container?: any) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (button) {
        _scheduleNekoIdleCat1JourneySync(button);
    }
}


export function _forEachNekoIdleReturnButton(callback?: any) {
    if (typeof callback !== 'function') return;
    document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach(callback);
}


export function _interruptNekoIdleCat1PairMovesForRetarget(options: any = {}) {
    const scheduleSync = options.scheduleSync !== false;
    let interrupted = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!_interruptNekoIdleCat1PairMoveForRetarget(button, state)) return;
        interrupted = true;
        if (scheduleSync) {
            _scheduleNekoIdleCat1JourneySync(button);
        }
    });
    return interrupted;
}


export function _isNekoIdleCompactSurfaceDragging() {
    const body = document && document.body;
    return !!(avatarBaseState.compactSurfaceDragging ||
        (body && body.classList && body.classList.contains('react-chat-window-dragging')));
}


export function _scheduleNekoIdleCompactSurfaceSettledSync(delayMs?: any) {
    if (avatarBaseState.compactSurfaceSettleTimer) {
        clearTimeout(avatarBaseState.compactSurfaceSettleTimer);
        avatarBaseState.compactSurfaceSettleTimer = 0;
    }

    const waitMs = Math.max(0, Number(delayMs) || _NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS);
    avatarBaseState.compactSurfaceSettleTimer = setTimeout(() => {
        avatarBaseState.compactSurfaceSettleTimer = 0;
        if (_isNekoIdleCompactSurfaceDragging()) {
            return;
        }
        _forEachNekoIdleReturnButton((button?: any) => {
            _scheduleNekoIdleCat1JourneySync(button);
        });
    }, waitMs);
}


export function _handleNekoIdleCompactSurfaceMoveState(detail?: any) {
    const dragging = !!(detail && detail.dragging);
    const resizeActive = !!(detail && detail.resizeActive);
    const activeSurfaceAdjustment = dragging || resizeActive;
    const heartbeat = !!(detail && detail.heartbeat);
    avatarBaseState.compactSurfaceDragging = activeSurfaceAdjustment;
    const followedCompactSurface = _syncNekoIdleCat1CompactTopEdgeSurfaceFollow(detail);
    if (!heartbeat) {
        _interruptNekoIdleCat1PairMovesForRetarget({ scheduleSync: !activeSurfaceAdjustment });
    }
    if (heartbeat) return;
    if (activeSurfaceAdjustment) {
        if (avatarBaseState.compactSurfaceSettleTimer) {
            clearTimeout(avatarBaseState.compactSurfaceSettleTimer);
            avatarBaseState.compactSurfaceSettleTimer = 0;
        }
        return;
    }
    if (!followedCompactSurface) {
        _deactivateNekoIdleCat1CompactMirrors('compact-surface-idle');
    }
    if (followedCompactSurface) return;
    _scheduleNekoIdleCompactSurfaceSettledSync(_NEKO_IDLE_CAT1_COMPACT_SURFACE_SETTLE_SYNC_MS);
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


export function _isNekoIdleCat1SettledOnCompactTopEdge(state?: any, profile?: any) {
    return !!(state &&
        profile &&
        state.substate === profile.idleSubstate &&
        state.actionSettled &&
        state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE);
}


export function _isNekoIdleCat1SettledOnMinimizedSide(state?: any, profile?: any) {
    return !!(state &&
        profile &&
        state.substate === profile.idleSubstate &&
        state.actionSettled &&
        state.targetKind === _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE);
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


export function _finishNekoIdleCat1CompactTopEdgeDrop(button?: any, state?: any) {
    const latestState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!latestState || latestState !== state) return;
    _scheduleNekoIdleCat1JourneySync(button);
}


export function _dropNekoIdleCat1FromCompactTopEdge(button?: any, target?: any, nowMs?: any) {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!state || !container) return;

    _clearNekoIdleCat1CompactTopEdgeDropTimers(state);
    _cancelNekoIdleCat1Frame(state);
    _invalidateNekoIdleCat1CompactTopEdgeSettle(state);
    _cancelNekoIdleReturnPendingWalk(state);
    _cancelNekoIdleCat1PairMove(state);
    state.substate = profile.idleSubstate;
    state.target = null;
    state.lastStepAt = 0;
    state.targetKind = '';
    state.actionSettled = true;
    state.facingRight = !!(target && target.facingRight);
    state.compactTopEdgeDropUntil = (Number(nowMs) || _getNekoIdleNowMs()) + _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS;
    state.compactTopEdgeRearmRequired = true;
    _resetNekoIdleCat1WalkSpeed(state);
    _resetNekoIdleCat1CompactFollowState(state, { keepDropCooldown: true });

    const rect = _getNekoDesktopVirtualElementRect(container);
    if (rect && rect.width > 0 && rect.height > 0) {
        const nextPosition = _clampNekoIdleCat1Position(
            rect.left,
            rect.top + _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_PX,
            rect.width,
            rect.height
        );
        _setNekoIdleCat1ContainerPosition(container, nextPosition.left, nextPosition.top);
    }

    container.classList.add('is-cat1-dropping-from-compact-top-edge');
    state.compactTopEdgeDropAnimationTimer = setTimeout(() => {
        const latestState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
        if (latestState !== state || !state.compactTopEdgeDropAnimationTimer) return;
        state.compactTopEdgeDropAnimationTimer = 0;
        if (!container.isConnected) return;
        container.classList.remove('is-cat1-dropping-from-compact-top-edge');
    }, _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_ANIMATION_MS);

    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(art, profile.assets.idle(button), profile.tier, { animate: false });
    }
    _setNekoIdleCat1Classes(button, state);
    _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_COMPACT_TOP_EDGE_DROP, {
        source: 'cat1-journey',
        tier: profile.tier,
        reason: 'drop-from-compact-top-edge',
        targetKind: _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE
    });
    state.compactTopEdgeDropCooldownTimer = setTimeout(() => {
        const latestState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
        if (latestState !== state || !state.compactTopEdgeDropCooldownTimer) return;
        state.compactTopEdgeDropCooldownTimer = 0;
        _finishNekoIdleCat1CompactTopEdgeDrop(button, state);
    }, _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_COOLDOWN_MS);
}


export function _syncNekoIdleCat1CompactTopEdgeSurfaceFollow(detail?: any) {
    const surfaceRect = _getNekoIdleCompactSurfaceFollowRect(detail);
    if (!surfaceRect) return false;
    const nowMs = _getNekoIdleNowMs();
    const dragging = !!(detail && detail.dragging);
    const resizeActive = !!(detail && detail.resizeActive);
    const activeSurfaceAdjustment = dragging || resizeActive;
    let handled = false;

    _forEachNekoIdleReturnButton((button?: any) => {
        const state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        const profile = state && state.profile ? state.profile : _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW;
        if (!_isNekoIdleCat1SettledOnCompactTopEdge(state, profile)) return;
        if (state.compactTopEdgeDropUntil && nowMs < state.compactTopEdgeDropUntil) return;

        const container = _getNekoIdleReturnContainerFromButton(button);
        if (!container || container.style.display === 'none' || container.getAttribute('data-dragging') === 'true') return;
        const rawAnchorRatio = state.compactFollowAnchorRatio;
        const anchorRatio = rawAnchorRatio === null || rawAnchorRatio === undefined
            ? NaN
            : Number(rawAnchorRatio);
        const target = _getNekoIdleCat1CompactTopEdgeTarget(container, surfaceRect, {
            anchorRatio: Number.isFinite(anchorRatio) ? anchorRatio : null
        });
        if (!target) return;
        if (!Number.isFinite(anchorRatio)) {
            _rememberNekoIdleCat1CompactFollowAnchor(state, surfaceRect, target);
        }

        const motion = _getNekoIdleCat1CompactFollowSpeed(state, surfaceRect, nowMs);
        const fastMove = !resizeActive && motion.hasPrevious && (
            motion.speedPxPerSec > _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_SPEED_PX_PER_SEC ||
            (motion.elapsedMs !== undefined && motion.elapsedMs <= 240 && motion.distancePx > _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_STICK_MAX_STEP_PX)
        );
        state.compactTopEdgeFastMoveCount = fastMove
            ? Math.min(
                _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT,
                (Number(state.compactTopEdgeFastMoveCount) || 0) + 1
            )
            : 0;
        const tooFast = state.compactTopEdgeFastMoveCount >= _NEKO_IDLE_CAT1_COMPACT_TOP_EDGE_DROP_FAST_MOVE_COUNT;
        if (tooFast) {
            _setNekoIdleCat1CompactMirrorActive(button, container, false, { reason: 'drop-from-compact-top-edge' });
            _dropNekoIdleCat1FromCompactTopEdge(button, target, nowMs);
            handled = true;
            return;
        }

        _cancelNekoIdleReturnPendingWalk(state);
        _cancelNekoIdleCat1PairMove(state);
        state.target = null;
        state.actionSettled = true;
        state.targetKind = _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE;
        state.compactTopEdgeRearmRequired = false;
        _resetNekoIdleCat1WalkSpeed(state);
        _setNekoIdleCat1ContainerPosition(container, target.left, target.top);
        _setNekoIdleCat1Classes(button, state);
        _reassertNekoIdleCat1LayerForFollow(container);
        if (activeSurfaceAdjustment) {
            _setNekoIdleCat1CompactMirrorActive(button, container, true, {
                reason: resizeActive ? 'compact-surface-resize' : 'compact-surface-drag',
                surfaceRect: surfaceRect,
                target: target
            });
        } else {
            _setNekoIdleCat1CompactMirrorActive(button, container, false, { reason: 'compact-surface-settled' });
        }
        _rememberNekoIdleCat1CompactFollowSurface(state, surfaceRect, nowMs);
        handled = true;
    });

    return handled;
}

export function initIdleDragAndSubactions(): void {
    // No side-effectful startup statements in idle-drag-and-subactions.js.
}
