/**
 * frontend/app-shell/src/avatar/cat-playground/idle-actions-and-audio.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/idle-actions-and-audio.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initIdleActionsAndAudio()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { avatarBaseState } from '../floating-controls/state';
import {
    _beginNekoCatMindStateAction,
    _clearNekoIdleThoughtBubbleForTier,
    _fadeOutNekoIdleSoundAudio,
    _findNekoCatMindVisibleButtonForTier,
    _getNekoCatMindCancelResult,
    _getNekoCatMindRuntimeGateSnapshot,
    _getNekoCatMindYarnRuntimeGateSnapshot,
    _getNekoIdleCat1StretchAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrlForSlot,
    _getNekoIdleSleepSoundConfig,
    _getNekoIdleThoughtBubbleBgAssetUrl,
    _getNekoIdleThoughtBubbleItemAssetUrl,
    _isAnyNekoCatMindReturnPending,
    _isAnyNekoIdleReturnDragActionBlocking,
    _isAnyNekoIdleReturnPending,
    _isNekoCatActionResourceAvailable,
    _isNekoCatMindAudioActionActive,
    _isNekoCatMindButtonContainerVisible,
    _isNekoCatMindCat1PositionBusy,
    _isNekoCatMindReturnPending,
    _isNekoCatMindStateActionRunCurrent,
    _isNekoCatMindTransitionActive,
    _isNekoIdleCat1NativeWaylandSelfBallRuntime,
    _isNekoIdleCat1PositionStateMoving,
    _isNekoIdleReturnDragActionBlocking,
    _normalizeNekoIdleReturnTier,
    _notifyNekoCatMindRunnerAccepted,
    _notifyNekoCatMindRunnerStarted,
    _pickNekoIdleThoughtBubbleBgAsset,
    _pickNekoIdleThoughtBubbleItemAssetUrl,
    _playNekoIdleSound,
    _preloadNekoIdleThoughtBubblePopAsset,
    _prepareNekoIdleSound,
    _reportNekoCatMindStateActionResult,
    _reportNekoCatMindStateActionRunResult,
    _resolveNekoCatMoodAsset,
    _runAfterNekoIdleSoundStarted,
    _setNekoIdleThoughtBubbleFocusable,
    _startNekoIdleSound,
    _stopNekoIdleSoundAudio,
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton,
} from './idle-assets-and-question';
import {
    _cleanupNekoIdleArtTransition,
    _clearNekoIdleGifPlaybackSource,
    _clearNekoIdleHoverPlayback,
    _forEachNekoIdleReturnButton,
    _getNekoIdleAnimationDurationMs,
    _getNekoIdleReturnContainerFromButton,
    _getNekoIdleReturnCurrentArtUrl,
    _isAnyNekoIdleReturnDragActionActive,
    _isNekoIdleAnimationRestartUrlForSource,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCompactSurfaceDragging,
    _isNekoIdleReturnDragActionActive,
    _setNekoIdleCat1CompactMirrorActive,
} from './idle-drag-and-subactions';
import {
    _finishNekoIdleHoverArtAfterPlayback,
    _getNekoIdleChatCompactSurfaceRect,
    _getNekoIdleCurrentLanlanName,
    _getNekoIdleReactChatMinimizedShell,
    _pauseNekoIdleCat1Journey,
    _playNekoIdleHoverArt,
    _resumeNekoIdleCat1Journey,
    _scheduleNekoIdleCat1JourneySync,
    _setNekoIdleReturnArtSource,
    _syncNekoIdleCat1PlaygroundJourney,
    _syncNekoIdleCat1PlaygroundSmallMove,
    _syncNekoIdleReturnCurrentArt,
} from './idle-journey-and-presentation';
import {
    _acquireNekoIdleCat1PlaygroundYarnControl,
    _getNekoIdleCat1PlaygroundYarnTarget,
    _isAnyNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleCat1PlaygroundYarnControlCurrent,
    _releaseNekoIdleCat1PlaygroundYarnControl,
    _startNekoIdleCat1PlaygroundPhysics,
    _syncNekoIdleCat1PlaygroundCatGeometry,
} from './idle-playground';
import {
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_CAT_MIND_ACTION_RESULTS,
    _NEKO_IDLE_CAT1_AMBIENT_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_CHAT_HISS_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS,
    _NEKO_IDLE_CAT1_DRAG_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_EAT_ASSET_SLOTS,
    _NEKO_IDLE_CAT1_EAT_SOUND_FALLBACK_MS,
    _NEKO_IDLE_CAT1_EAT_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_NATIVE_YARN_VISIBLE_SIZE_PX,
    _NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR,
    _NEKO_IDLE_CAT1_PLAY_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_PLAY_YARN_RELEASE_SIZE_PX,
    _NEKO_IDLE_CAT1_STRETCH_FINAL_HOLD_MS,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_RETURN_TRANSITION_MS,
    _NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS,
    _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS,
    _NEKO_IDLE_THOUGHT_BUBBLE_TOY_MOUSE_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_CAT2,
    _NEKO_IDLE_TIER_CAT3,
    _NEKO_IDLE_TIER_NONE,
} from '../floating-controls/constants';
import {
    _getNekoCatAppearanceDurationMs,
    _getNekoCatAppearanceUrl,
    _getNekoCatVoiceUrl,
    _nekoIdleCat1AmbientSoundState,
    _nekoIdleCat1DragSoundState,
    _nekoIdleCat1RapidDragSoundState,
    _nekoIdleSleepSoundState,
    isNekoIdleCatAudioEnabled,
} from '../floating-controls/core';
export function _pickNekoIdleCat1EatActionAssetUrl() {
    const slotIndex = Math.floor(Math.random() * _NEKO_IDLE_CAT1_EAT_ASSET_SLOTS.length);
    return _getNekoCatAppearanceUrl(_NEKO_IDLE_CAT1_EAT_ASSET_SLOTS[slotIndex], { random: false });
}


export function _getNekoIdleCat1EatActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1EatActionState) {
        button.__nekoIdleCat1EatActionState = {
            active: false,
            token: 0,
            timer: 0,
            audioTimer: 0,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            audio: null,
            fadeFrame: 0,
            fadeToken: 0,
            assetUrl: '',
            resumeJourney: false,
            catMindActionId: '',
            catMindRunId: '',
            catMindStartedAt: 0,
            catMindSource: '',
            catMindRequestId: '',
            catMindTier: _NEKO_IDLE_TIER_NONE,
            catMindResultReported: false
        };
    }
    return button.__nekoIdleCat1EatActionState;
}


export function _getNekoIdleCat1EatActionAssetUrl(button?: any) {
    const state = button && button.__nekoIdleCat1EatActionState;
    return state && state.active ? state.assetUrl : '';
}


export function _isNekoIdleCat1EatActionActive(button?: any) {
    const state = button && button.__nekoIdleCat1EatActionState;
    return !!(state && state.active);
}


export function _isAnyNekoIdleCat1EatActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1EatActionActive(button);
    });
    return active;
}


export function _clearNekoIdleCat1EatActionTimers(state?: any) {
    if (!state) return;
    if (state.sourceLoadCleanup) {
        state.sourceLoadCleanup();
        state.sourceLoadCleanup = null;
    }
    if (state.entryTimer) {
        clearTimeout(state.entryTimer);
        state.entryTimer = 0;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    if (state.audioTimer) {
        clearTimeout(state.audioTimer);
        state.audioTimer = 0;
    }
}


export function _setNekoIdleCat1ActionArtForPlayback(art?: any, source?: any, state?: any, options?: any) {
    // Entry readiness shares the visual actions' bounded image-load contract;
    // the action itself retains its existing duration and completion clock.
    state.entryPlaybackToken = (state.entryPlaybackToken % 2) + 1;
    const playbackToken = state.entryPlaybackToken;
    let started = false;
    let entryActive = true;
    const clearEntry = () => {
        if (state.sourceLoadCleanup) {
            state.sourceLoadCleanup();
            state.sourceLoadCleanup = null;
        }
        if (state.entryTimer) {
            clearTimeout(state.entryTimer);
            state.entryTimer = 0;
        }
    };
    const ownsSource = () => _isNekoIdleAnimationRestartUrlForSource(
        art.getAttribute('src') || '', source, playbackToken
    );
    const onError = () => {
        if (!entryActive || !options.canContinue()) return;
        clearEntry();
        options.onError();
    };
    const onLoad = () => {
        if (!entryActive || started || !options.canContinue() || !ownsSource() || art.__nekoIdleTransitionTo) return;
        started = true;
        clearEntry();
        options.onReady();
    };
    const onTransitionEnd = () => {
        if (!entryActive || !options.canContinue() || !ownsSource()) return;
        if (art.complete) {
            if (art.naturalWidth > 0) onLoad();
            else onError();
        }
    };
    art.addEventListener('load', onLoad);
    art.addEventListener('error', onError);
    state.sourceLoadCleanup = () => {
        entryActive = false;
        art.removeEventListener('load', onLoad);
        art.removeEventListener('error', onError);
    };
    state.entryTimer = setTimeout(onError, Math.max(5000, _NEKO_IDLE_RETURN_TRANSITION_MS * 5));
    _setNekoIdleReturnArtSource(art, source, _NEKO_IDLE_TIER_CAT1, {
        animate: options.animate === true,
        restartAnimation: true,
        playbackToken,
        onTransitionEnd,
        onTransitionError: onError
    });
    onTransitionEnd();
}


export function _setNekoIdleCat1EatActionClass(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle('is-cat1-eating', !!active);
    if (container) {
        container.classList.toggle('is-cat1-eating', !!active);
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}


export function _restoreNekoIdleCat1EatActionArt(button?: any, state?: any, options: any = {}) {
    if (!button || options.restoreArt === false) return;
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    const playground = button.__nekoIdleCat1PlaygroundDropState;
    if (playground && playground.active && !playground.released) {
        if (_isNekoIdleReturnDragActionActive(button)) return;
        _syncNekoIdleReturnCurrentArt(button, tier);
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
        return;
    }
    if (tier !== _NEKO_IDLE_TIER_CAT1 || _isNekoIdleReturnDragActionActive(button)) return;

    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(
            art,
            _getNekoIdleReturnCurrentArtUrl(button, tier),
            tier,
            { animate: options.animate !== false }
        );
    }

    if (state && state.resumeJourney) {
        _resumeNekoIdleCat1Journey(button);
    } else {
        _scheduleNekoIdleCat1JourneySync(button);
    }

    const container = _getNekoIdleReturnContainerFromButton(button);
    _syncNekoIdleCat1CompactMirrorReaction(
        button,
        container,
        _getNekoIdleReturnCurrentArtUrl(button, tier),
        options.reason || 'cat1-eat-action-finished'
    );
}


export function _cancelNekoIdleCat1EatAction(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1EatActionState;
    if (!state) return;
    const wasActive = !!state.active;
    state.token += 1;
    state.active = false;
    _clearNekoIdleCat1EatActionTimers(state);
    _stopNekoIdleSoundAudio(state);
    _setNekoIdleCat1EatActionClass(button, false);
    _restoreNekoIdleCat1EatActionArt(button, state, options);
    state.assetUrl = '';
    state.resumeJourney = false;
    if (wasActive && options.restoreArt !== false) {
        _syncNekoIdleCat1AmbientSoundForTier(button.getAttribute('data-neko-idle-tier'));
    }
    if (wasActive) {
        _reportNekoCatMindStateActionResult(state, _getNekoCatMindCancelResult(
            options.reason || 'cat1-eat-action-cancelled', 'cat1-eat-action-finished'
        ), { reason: options.reason || 'cat1-eat-action-cancelled' });
    }
}


export function _finishNekoIdleCat1EatAction(button?: any, token?: any) {
    const state = button && button.__nekoIdleCat1EatActionState;
    if (!state || !state.active || state.token !== token) return;
    _cancelNekoIdleCat1EatAction(button, {
        animate: false,
        reason: 'cat1-eat-action-finished'
    });
}


export function _playNekoIdleCat1EatAction(button?: any, ..._extraArgs: any[]) {
    const catMindRunOptions = arguments[1] || {};
    const isCatMindRun = catMindRunOptions.source === 'cat_mind' && !!catMindRunOptions.requestId;
    if (!_isNekoCatActionResourceAvailable('cat1_eat_snack')) return false;
    if (!button) return false;
    if (_isNekoIdleDesktopWindowInteractionActionActive(button)) return false;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'eat')) return false;
    if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1) return false;
    if (_isNekoIdleReturnDragActionActive(button)) return false;
    if (_isNekoIdleCat1EatActionActive(button)) return false;
    if (_isNekoIdleCat1StretchActionActive(button) || _isNekoIdleCat1VisualActionActive(button)) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || container.style.display === 'none') return false;
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) return false;
    const playgroundState = button.__nekoIdleCat1PlaygroundDropState;
    const playground = playgroundState && playgroundState.active && !playgroundState.released
        ? playgroundState
        : null;
    if (playground && _isAnyNekoIdleCat1IndependentActionActive('eat')) return false;
    const normalAsset = _pickNekoIdleCat1EatActionAssetUrl();
    const actionAssetUrl = typeof _resolveNekoCatMoodAsset === 'function'
        ? _resolveNekoCatMoodAsset(normalAsset, 'cat1', 'eat') : normalAsset;
    if (!actionAssetUrl) return false;

    _cancelNekoIdleCat1EatAction(button, { restoreArt: false });
    _cancelNekoIdleCat1PlayAction(button, { restoreArt: false });
    const state = _getNekoIdleCat1EatActionState(button);
    const journey = !playground && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const shouldResumeJourney = !playground && _shouldResumeNekoIdleJourneyAfterActionTakeover(art, journey);
    if (shouldResumeJourney && !journey.paused) {
        _pauseNekoIdleCat1Journey(button);
    }

    if (isCatMindRun) _stopNekoIdleCat1AmbientSoundAudio();
    _fadeOutNekoIdleCat1DragSound();
    _clearNekoIdleHoverPlayback(art);
    _cleanupNekoIdleArtTransition(art);
    _clearNekoIdleGifPlaybackSource(art);

    state.active = true;
    state.token += 1;
    state.assetUrl = actionAssetUrl;
    state.resumeJourney = shouldResumeJourney;
    const run = isCatMindRun
        ? _beginNekoCatMindStateAction(state, _NEKO_CAT_MIND_ACTION_IDS.CAT1_EAT_SNACK, _NEKO_IDLE_TIER_CAT1, {
            source: catMindRunOptions.source, requestId: catMindRunOptions.requestId,
            timestamp: playground ? 0 : undefined
        })
        : null;
    const token = state.token;
    const ownsPlayback = () => {
        const currentState = button.__nekoIdleCat1EatActionState;
        return !!(currentState && currentState.active && currentState.token === token);
    };
    const canContinuePlayback = () => {
        if (!ownsPlayback()) return false;
        if (!playground) return true;
        if (button.__nekoIdleCat1PlaygroundDropState === playground &&
            playground.active && !playground.released &&
            !_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'eat', {
                allowPending: true,
                allowOwnedActionTransition: true
            })) return true;
        _cancelNekoIdleCat1EatAction(button, { reason: 'cat1-eat-action-cancelled' });
        return false;
    };
    _notifyNekoCatMindRunnerAccepted(catMindRunOptions, run);
    if (!canContinuePlayback()) return true;
    let gifDone = false;
    let audioDone = false;

    _setNekoIdleCat1EatActionClass(button, true);
    if (!canContinuePlayback()) return true;
    const finishIfReady = () => {
        if (!canContinuePlayback()) return;
        if (!gifDone || !audioDone) return;
        _finishNekoIdleCat1EatAction(button, token);
    };
    const markGifDone = () => {
        gifDone = true;
        finishIfReady();
    };
    const markAudioDone = () => {
        audioDone = true;
        finishIfReady();
    };

    const startPlayback = () => {
        if (!canContinuePlayback()) return;
        if (playground) {
            _syncNekoIdleCat1PlaygroundCatGeometry(button);
            _startNekoIdleCat1PlaygroundPhysics(button);
            if (!canContinuePlayback()) return;
        }
        const startedAt = Date.now();
        if (playground && run) {
            run.startedAt = startedAt;
            state.catMindStartedAt = startedAt;
        }
        const started = _notifyNekoCatMindRunnerStarted(catMindRunOptions, run);
        if (!canContinuePlayback()) return;
        if (playground && started === false) {
            _cancelNekoIdleCat1EatAction(button, { reason: 'playground-eat-start-rejected', animate: false });
            return;
        }
        if (!playground) {
            _setNekoIdleReturnArtSource(art, actionAssetUrl, _NEKO_IDLE_TIER_CAT1, { animate: false });
            _syncNekoIdleCat1CompactMirrorReaction(button, container, actionAssetUrl, 'cat1-eat-action');
        }
        if (!canContinuePlayback()) return;
        _getNekoIdleAnimationDurationMs(actionAssetUrl).then((durationMs?: any) => {
            if (!canContinuePlayback()) return;
            const latestState = button.__nekoIdleCat1EatActionState;
            const elapsedMs = Math.max(0, Date.now() - startedAt);
            const delayMs = Math.max(0, (Number(durationMs) || 0) - elapsedMs);
            latestState.timer = setTimeout(markGifDone, delayMs);
        });
        const audio = _playNekoIdleSound(
            state,
            _getNekoCatVoiceUrl('cat1.eat'),
            _NEKO_IDLE_CAT1_EAT_SOUND_VOLUME
        );
        if (!canContinuePlayback()) return;
        if (!audio) {
            audioDone = true;
        } else {
            const scheduleAudioFallback = () => {
                if (!canContinuePlayback()) return;
                const latestState = button.__nekoIdleCat1EatActionState;
                if (latestState.audioTimer) clearTimeout(latestState.audioTimer);
                const remainingMs = _getNekoIdleAudioRemainingMs(audio) || _NEKO_IDLE_CAT1_EAT_SOUND_FALLBACK_MS;
                latestState.audioTimer = setTimeout(markAudioDone, remainingMs + 250);
            };
            audio.addEventListener('loadedmetadata', scheduleAudioFallback, { once: true });
            audio.addEventListener('ended', markAudioDone, { once: true });
            audio.addEventListener('error', markAudioDone, { once: true });
            scheduleAudioFallback();
        }
        finishIfReady();
    };
    if (playground) {
        _setNekoIdleCat1ActionArtForPlayback(art, actionAssetUrl, state, {
            animate: false,
            canContinue: canContinuePlayback,
            onReady: startPlayback,
            onError: () => _cancelNekoIdleCat1EatAction(button, { reason: 'cat1-eat-action-cancelled' })
        });
    } else {
        startPlayback();
    }
    return true;
}


export function _shouldResumeNekoIdleJourneyAfterActionTakeover(art?: any, journey?: any) {
    return !!(journey &&
        journey.profile &&
        journey.substate === journey.profile.walkingSubstate &&
        (!journey.paused || (art && art.__nekoIdleHoverPausedJourney === true)));
}


const _NEKO_IDLE_CAT1_VISUAL_ACTION_PROFILES: any = Object.freeze({
    happy: Object.freeze({
        key: 'happy',
        slot: 'action.cat1.happy',
        capability: 'cat1_happy',
        requestName: 'requestCat1Happy',
        className: 'is-cat1-happy',
        layout: 'normal',
        startedReason: 'cat1-happy-action',
        cancelledReason: 'cat1-happy-action-cancelled',
        finishedReason: 'cat1-happy-action-finished'
    }),
    touch: Object.freeze({
        key: 'touch',
        slot: 'action.cat1.touch',
        capability: 'cat1_touch',
        requestName: 'requestCat1Touch',
        className: 'is-cat1-touching',
        layout: 'normal',
        startedReason: 'cat1-touch-action',
        cancelledReason: 'cat1-touch-action-cancelled',
        finishedReason: 'cat1-touch-action-finished'
    }),
    cosplay1: Object.freeze({
        key: 'cosplay1',
        slot: 'action.cat1.cosplay_1',
        capability: 'cat1_cosplay_1',
        requestName: 'requestCat1Cosplay1',
        className: 'is-cat1-cosplay-1',
        layout: 'normal',
        startedReason: 'cat1-cosplay-1-action',
        cancelledReason: 'cat1-cosplay-1-action-cancelled',
        finishedReason: 'cat1-cosplay-1-action-finished'
    }),
    change: Object.freeze({
        key: 'change', slot: 'action.cat1.change', capability: 'cat1_change',
        requestName: 'requestCat1Change', layout: 'normal',
        startedReason: 'cat1-change-action', cancelledReason: 'cat1-change-action-cancelled',
        finishedReason: 'cat1-change-action-finished'
    }),
    cosplay2: Object.freeze({
        key: 'cosplay2', slot: 'action.cat1.cosplay_2', capability: 'cat1_cosplay_2',
        requestName: 'requestCat1Cosplay2', layout: 'normal',
        startedReason: 'cat1-cosplay-2-action', cancelledReason: 'cat1-cosplay-2-action-cancelled',
        finishedReason: 'cat1-cosplay-2-action-finished'
    }),
    eat2: Object.freeze({
        key: 'eat2', slot: 'action.cat1.eat_2', capability: 'cat1_eat_2',
        requestName: 'requestCat1Eat2', layout: 'normal',
        startedReason: 'cat1-eat-2-action', cancelledReason: 'cat1-eat-2-action-cancelled',
        finishedReason: 'cat1-eat-2-action-finished'
    }),
    eat3: Object.freeze({
        key: 'eat3', slot: 'action.cat1.eat_3', capability: 'cat1_eat_3',
        requestName: 'requestCat1Eat3', layout: 'normal',
        startedReason: 'cat1-eat-3-action', cancelledReason: 'cat1-eat-3-action-cancelled',
        finishedReason: 'cat1-eat-3-action-finished'
    }),
    laugh: Object.freeze({
        key: 'laugh', slot: 'action.cat1.laugh', capability: 'cat1_laugh',
        requestName: 'requestCat1Laugh', layout: 'normal',
        startedReason: 'cat1-laugh-action', cancelledReason: 'cat1-laugh-action-cancelled',
        finishedReason: 'cat1-laugh-action-finished'
    }),
    lionDance: Object.freeze({
        key: 'lionDance', slot: 'action.cat1.lion_dance', capability: 'cat1_lion_dance',
        requestName: 'requestCat1LionDance', layout: 'tall-bottom',
        startedReason: 'cat1-lion-dance-action', cancelledReason: 'cat1-lion-dance-action-cancelled',
        finishedReason: 'cat1-lion-dance-action-finished'
    }),
    love1: Object.freeze({
        key: 'love1', slot: 'action.cat1.love_1', capability: 'cat1_love_1',
        requestName: 'requestCat1Love1', layout: 'normal',
        startedReason: 'cat1-love-1-action', cancelledReason: 'cat1-love-1-action-cancelled',
        finishedReason: 'cat1-love-1-action-finished'
    }),
    mouse: Object.freeze({
        key: 'mouse', slot: 'action.cat1.mouse', capability: 'cat1_mouse',
        requestName: 'requestCat1Mouse', layout: 'wide-centered',
        startedReason: 'cat1-mouse-action', cancelledReason: 'cat1-mouse-action-cancelled',
        finishedReason: 'cat1-mouse-action-finished'
    }),
    banana: Object.freeze({
        key: 'banana', slot: 'action.cat1.banana', capability: 'cat1_banana',
        requestName: 'requestCat1Banana', layout: 'wide-centered', waitForArt: true,
        startedReason: 'cat1-banana-action', cancelledReason: 'cat1-banana-action-cancelled',
        finishedReason: 'cat1-banana-action-finished'
    }),
    catnip1: Object.freeze({
        key: 'catnip1', slot: 'action.cat1.catnip_1', capability: 'cat1_catnip_1',
        requestName: 'requestCat1Catnip1', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-catnip-1-action', cancelledReason: 'cat1-catnip-1-action-cancelled',
        finishedReason: 'cat1-catnip-1-action-finished'
    }),
    catnip2: Object.freeze({
        key: 'catnip2', slot: 'action.cat1.catnip_2', capability: 'cat1_catnip_2',
        requestName: 'requestCat1Catnip2', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-catnip-2-action', cancelledReason: 'cat1-catnip-2-action-cancelled',
        finishedReason: 'cat1-catnip-2-action-finished'
    }),
    cry: Object.freeze({
        key: 'cry', slot: 'action.cat1.cry', capability: 'cat1_cry',
        requestName: 'requestCat1Cry', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-cry-action', cancelledReason: 'cat1-cry-action-cancelled',
        finishedReason: 'cat1-cry-action-finished'
    }),
    ninjutsu: Object.freeze({
        key: 'ninjutsu', slot: 'action.cat1.ninjutsu', capability: 'cat1_ninjutsu',
        requestName: 'requestCat1Ninjutsu', layout: 'wide-centered', waitForArt: true,
        startedReason: 'cat1-ninjutsu-action', cancelledReason: 'cat1-ninjutsu-action-cancelled',
        finishedReason: 'cat1-ninjutsu-action-finished'
    }),
    wag1: Object.freeze({
        key: 'wag1', slot: 'action.cat1.wag_1', capability: 'cat1_wag_1',
        requestName: 'requestCat1Wag1', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-wag-1-action', cancelledReason: 'cat1-wag-1-action-cancelled',
        finishedReason: 'cat1-wag-1-action-finished'
    }),
    wag2: Object.freeze({
        key: 'wag2', slot: 'action.cat1.wag_2', capability: 'cat1_wag_2',
        requestName: 'requestCat1Wag2', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-wag-2-action', cancelledReason: 'cat1-wag-2-action-cancelled',
        finishedReason: 'cat1-wag-2-action-finished'
    }),
    oiia: Object.freeze({
        key: 'oiia', slot: 'action.cat1.oiia', capability: 'cat1_oiia',
        requestName: 'requestCat1Oiia', layout: 'normal', repeatCount: 3,
        sound: Object.freeze({ slot: 'cat1.oiia', volume: 0.12, startDelayMs: 510 }),
        startedReason: 'cat1-oiia-action', cancelledReason: 'cat1-oiia-action-cancelled',
        finishedReason: 'cat1-oiia-action-finished'
    }),
    wave: Object.freeze({
        key: 'wave', slot: 'action.cat1.wave', capability: 'cat1_wave',
        requestName: 'requestCat1Wave', layout: 'normal',
        startedReason: 'cat1-wave-action', cancelledReason: 'cat1-wave-action-cancelled',
        finishedReason: 'cat1-wave-action-finished'
    }),
    sad: Object.freeze({
        key: 'sad', slot: 'action.cat1.sad', capability: 'cat1_sad',
        requestName: 'requestCat1Sad', layout: 'normal',
        startedReason: 'cat1-sad-action', cancelledReason: 'cat1-sad-action-cancelled',
        finishedReason: 'cat1-sad-action-finished'
    }),
    hiss: Object.freeze({
        key: 'hiss', slot: 'action.cat1.hiss', capability: 'cat1_hiss',
        requestName: 'requestCat1Hiss', layout: 'normal', startedOnPlayback: true,
        interaction: Object.freeze({
            replaceMenuReason: 'cat1-hiss-preempt',
            onPlaybackStarted: () => window.nekoCatMind?.confirmCatHissPlayback?.()
        }),
        sound: Object.freeze({ slot: 'cat1.hiss', volume: 0.12, startDelayMs: 0 }),
        startedReason: 'cat1-hiss-action', cancelledReason: 'cat1-hiss-action-cancelled',
        finishedReason: 'cat1-hiss-action-finished'
    }),
    sad2: Object.freeze({
        key: 'sad2', slot: 'action.cat1.sad_2', capability: 'cat1_sad_2',
        requestName: 'requestCat1Sad2', layout: 'normal', waitForArt: true,
        startedReason: 'cat1-sad-2-action', cancelledReason: 'cat1-sad-2-action-cancelled',
        finishedReason: 'cat1-sad-2-action-finished'
    }),
    scared: Object.freeze({
        key: 'scared', slot: 'action.cat1.scared', capability: 'cat1_scared',
        requestName: 'requestCat1Scared', layout: 'normal',
        startedReason: 'cat1-scared-action', cancelledReason: 'cat1-scared-action-cancelled',
        finishedReason: 'cat1-scared-action-finished'
    }),
    stroke: Object.freeze({
        key: 'stroke', slot: 'action.cat1.stroke', capability: 'cat1_stroke',
        requestName: 'requestCat1Stroke', layout: 'normal',
        startedReason: 'cat1-stroke-action', cancelledReason: 'cat1-stroke-action-cancelled',
        finishedReason: 'cat1-stroke-action-finished'
    }),
    wagging: Object.freeze({
        key: 'wagging', slot: 'action.cat1.wagging', capability: 'cat1_wagging',
        requestName: 'requestCat1Wagging', layout: 'normal',
        startedReason: 'cat1-wagging-action', cancelledReason: 'cat1-wagging-action-cancelled',
        finishedReason: 'cat1-wagging-action-finished'
    })
});


const _NEKO_IDLE_SLEEP_VISUAL_ACTION_PROFILES: any = Object.freeze({
    cat2Back1_1: Object.freeze({
        key: 'cat2Back1_1', slot: 'action.cat2.back1_1', capability: 'cat2_back1_1',
        requestName: 'requestCat2Back1_1', tier: 'cat2', terminalTier: 'cat1',
        layout: 'wide-125-centered',
        startedReason: 'cat2-back1-1-action', cancelledReason: 'cat2-back1-1-action-cancelled',
        finishedReason: 'cat2-back1-1-action-finished'
    }),
    cat2Turn1: Object.freeze({
        key: 'cat2Turn1', slot: 'action.cat2.turn_1', capability: 'cat2_turn_1',
        requestName: 'requestCat2Turn1', tier: 'cat2',
        layout: 'wide-centered',
        startedReason: 'cat2-turn-1-action', cancelledReason: 'cat2-turn-1-action-cancelled',
        finishedReason: 'cat2-turn-1-action-finished'
    }),
    cat3Turn2: Object.freeze({
        key: 'cat3Turn2', slot: 'action.cat3.turn_2', capability: 'cat3_turn_2',
        requestName: 'requestCat3Turn2', tier: 'cat3',
        layout: 'normal',
        startedReason: 'cat3-turn-2-action', cancelledReason: 'cat3-turn-2-action-cancelled',
        finishedReason: 'cat3-turn-2-action-finished'
    }),
    cat3Back1_1: Object.freeze({
        key: 'cat3Back1_1', slot: 'action.cat3.back1_1', capability: 'cat3_back1_1',
        requestName: 'requestCat3Back1_1', tier: 'cat3', terminalTier: 'cat1',
        layout: 'normal',
        startedReason: 'cat3-back1-1-action', cancelledReason: 'cat3-back1-1-action-cancelled',
        finishedReason: 'cat3-back1-1-action-finished'
    }),
    cat3Back1_2: Object.freeze({
        key: 'cat3Back1_2', slot: 'action.cat3.back1_2', capability: 'cat3_back1_2',
        requestName: 'requestCat3Back1_2', tier: 'cat3', terminalTier: 'cat1',
        layout: 'normal',
        startedReason: 'cat3-back1-2-action', cancelledReason: 'cat3-back1-2-action-cancelled',
        finishedReason: 'cat3-back1-2-action-finished'
    })
});


const _NEKO_IDLE_VISUAL_ACTION_PROFILES: any = Object.freeze({
    ..._NEKO_IDLE_CAT1_VISUAL_ACTION_PROFILES,
    ..._NEKO_IDLE_SLEEP_VISUAL_ACTION_PROFILES
});


const _NEKO_IDLE_CAT1_RANDOM_VISUAL_ACTION_KEYS = Object.freeze([
    'happy',
    'touch',
    'laugh',
    'love1',
    'wagging',
    'banana',
    'ninjutsu',
    'oiia'
]);

export function _pickNekoIdleRandomVisualActionKey(tier?: any) {
    const roll = Math.max(0, Math.min(0.999999999999, Number(Math.random()) || 0));
    if (tier === _NEKO_IDLE_TIER_CAT2) return roll < 0.8 ? 'cat2Turn1' : 'cat2Back1_1';
    if (tier === _NEKO_IDLE_TIER_CAT3) {
        if (roll < 0.8) return 'cat3Turn2';
        return roll < 0.9 ? 'cat3Back1_1' : 'cat3Back1_2';
    }
    if (tier !== _NEKO_IDLE_TIER_CAT1) return '';
    const index = Math.floor(roll * _NEKO_IDLE_CAT1_RANDOM_VISUAL_ACTION_KEYS.length);
    return _NEKO_IDLE_CAT1_RANDOM_VISUAL_ACTION_KEYS[index] || '';
}


export function _getNekoIdleCat1VisualActionProfile(actionKey?: any) {
    return _NEKO_IDLE_VISUAL_ACTION_PROFILES[actionKey] || null;
}


// Explicit previews have no interaction source or gameplay effects.
export function _getNekoIdleVisualActionInteraction(profile?: any, options?: any) {
    return options.interaction === 'contextmenu' || options.interaction === 'recovery'
        ? profile.interaction : null;
}


export function _getNekoIdleVisualActionTier(profile?: any) {
    return profile && profile.tier ? profile.tier : _NEKO_IDLE_TIER_CAT1;
}


export function _getNekoIdleVisualActionTerminalTier(profile?: any) {
    return profile && profile.terminalTier
        ? profile.terminalTier
        : _getNekoIdleVisualActionTier(profile);
}


export function _getNekoIdleCat1VisualActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1VisualActionState) {
        button.__nekoIdleCat1VisualActionState = {
            active: false,
            actionKey: '',
            token: 0,
            timer: 0,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            audio: null,
            audioStartTimer: 0,
            resumeJourney: false,
            presentationOnTerminal: null
        };
    }
    // Keep the original happy state handle stable for callers that started using
    // the first visual action before the shared single-cycle runner existed.
    button.__nekoIdleCat1HappyActionState = button.__nekoIdleCat1VisualActionState;
    return button.__nekoIdleCat1VisualActionState;
}


export function _getNekoIdleCat1ActiveVisualActionProfile(button?: any) {
    const state = button && button.__nekoIdleCat1VisualActionState;
    return state && state.active
        ? _getNekoIdleCat1VisualActionProfile(state.actionKey)
        : null;
}


export function _isNekoIdleCat1VisualActionActive(button?: any, actionKey: any = '') {
    const state = button && button.__nekoIdleCat1VisualActionState;
    return !!(state && state.active && (!actionKey || state.actionKey === actionKey));
}


export function _isAnyNekoIdleCat1VisualActionActive(exceptButton: any = null) {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = button !== exceptButton && _isNekoIdleCat1VisualActionActive(button);
    });
    return active;
}


export function _getNekoIdleCat1VisualActionAssetUrl(button?: any) {
    const profile = _getNekoIdleCat1ActiveVisualActionProfile(button);
    if (!profile) return '';
    return button.__nekoIdleCat1VisualActionState.assetUrl || _getNekoIdleCat1VisualActionAssetUrlForSlot(profile.slot);
}


export function _setNekoIdleCat1VisualActionClass(button?: any, activeProfile: any = null) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    const active = !!activeProfile;
    button.classList.toggle('is-cat1-visual-action', active);
    if (container) {
        container.classList.toggle('is-cat1-visual-action', active);
    }
    Object.values(_NEKO_IDLE_VISUAL_ACTION_PROFILES).forEach((profile?: any) => {
        if (!profile.className) return;
        const profileActive = active && activeProfile.key === profile.key;
        button.classList.toggle(profile.className, profileActive);
        if (container) {
            container.classList.toggle(profile.className, profileActive);
        }
    });
    if (activeProfile) {
        button.setAttribute('data-neko-cat1-visual-action', activeProfile.key);
        if (activeProfile.layout && activeProfile.layout !== 'normal') {
            button.setAttribute('data-neko-cat1-visual-layout', activeProfile.layout);
        } else {
            button.removeAttribute('data-neko-cat1-visual-layout');
        }
    } else {
        button.removeAttribute('data-neko-cat1-visual-action');
        button.removeAttribute('data-neko-cat1-visual-layout');
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}


export function _restoreNekoIdleCat1VisualActionArt(button?: any, state?: any, options: any = {}) {
    if (!button || options.restoreArt === false) return;
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    const profile = options.profile || null;
    if ((profile && tier !== _getNekoIdleVisualActionTier(profile)) ||
        _isNekoIdleReturnDragActionActive(button)) return;

    if (_isNekoIdleCat1PlaygroundDropActive(button)) {
        _syncNekoIdleReturnCurrentArt(button, tier);
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
        return;
    }

    const art = button.querySelector('.neko-idle-return-art');
    const idleSrc = _getNekoIdleReturnCurrentArtUrl(button, tier);
    if (art) {
        _setNekoIdleReturnArtSource(art, idleSrc, tier, { animate: options.animate === true });
    }

    if (tier === _NEKO_IDLE_TIER_CAT1) {
        if (state && state.resumeJourney) {
            _resumeNekoIdleCat1Journey(button);
        } else {
            _scheduleNekoIdleCat1JourneySync(button);
        }

        _syncNekoIdleCat1CompactMirrorReaction(
            button,
            _getNekoIdleReturnContainerFromButton(button),
            idleSrc,
            options.reason || 'cat1-visual-action-finished'
        );
    }
}


export function _finishNekoIdleVisualActionTierTransition(profile?: any) {
    if (!profile ||
        _getNekoIdleVisualActionTerminalTier(profile) === _getNekoIdleVisualActionTier(profile)) {
        return true;
    }
    const autoGoodbye = typeof window !== 'undefined' ? window.nekoAutoGoodbye : null;
    if (_getNekoIdleVisualActionTerminalTier(profile) !== _NEKO_IDLE_TIER_CAT1 ||
        !autoGoodbye || typeof autoGoodbye.demoteVisualTierToCat1 !== 'function') {
        return false;
    }
    // The cat woke up on its own: the chat window must not treat this demotion
    // as the user coming back, so it gets its own source.
    return autoGoodbye.demoteVisualTierToCat1(
        'cat-sleep-wake-demotion',
        profile.finishedReason
    ) === true;
}


export function _cancelNekoIdleCat1VisualAction(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1VisualActionState;
    if (!state || !state.active) return;
    const profile = _getNekoIdleCat1ActiveVisualActionProfile(button);
    if (!profile) return;
    const presentationOnTerminal = typeof state.presentationOnTerminal === 'function'
        ? state.presentationOnTerminal
        : null;
    state.presentationOnTerminal = null;
    state.token += 1;
    state.active = false;
    state.actionKey = '';
    state.contextMenu = false;
    const source = state.assetUrl || _getNekoIdleCat1VisualActionAssetUrlForSlot(profile.slot);
    state.assetUrl = '';
    state.geometryAssetUrl = '';
    if (button.__nekoIdleCat1PlaygroundDropState?.active) {
        const art = button.querySelector('.neko-idle-return-art');
        if (art?.__nekoIdleTransitionTo && _isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, source)) {
            _cleanupNekoIdleArtTransition(art);
        }
    }
    if (state.audioStartTimer) {
        clearTimeout(state.audioStartTimer);
        state.audioStartTimer = 0;
    }
    const requestedReason = options.reason || profile.cancelledReason;
    if (state.audio) {
        const shouldFadeOutHissOnDrag = profile.key === 'hiss' &&
            requestedReason === 'return-ball-drag-active' &&
            !state.audioRetryCleanup &&
            !state.audio.paused &&
            !state.audio.ended &&
            typeof _fadeOutNekoIdleSoundAudio === 'function';
        if (shouldFadeOutHissOnDrag) {
            _fadeOutNekoIdleSoundAudio(state, 200);
        } else {
            _stopNekoIdleSoundAudio(state);
        }
    }
    if (state.sourceLoadCleanup) {
        state.sourceLoadCleanup();
        state.sourceLoadCleanup = null;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    if (state.entryTimer) {
        clearTimeout(state.entryTimer);
        state.entryTimer = 0;
    }
    _setNekoIdleCat1VisualActionClass(button, null);
    const isFinished = requestedReason === profile.finishedReason;
    const tierTransitionRequired = isFinished &&
        _getNekoIdleVisualActionTerminalTier(profile) !== _getNekoIdleVisualActionTier(profile);
    const tierTransitionFinished = !tierTransitionRequired ||
        _finishNekoIdleVisualActionTierTransition(profile);
    const reason = tierTransitionFinished ? requestedReason : profile.cancelledReason;
    if (!tierTransitionRequired || !tierTransitionFinished) {
        _restoreNekoIdleCat1VisualActionArt(button, state, { ...options, profile, reason });
    }
    state.resumeJourney = false;
    if (presentationOnTerminal) {
        const result = _getNekoCatMindCancelResult(reason, profile.finishedReason);
        try {
            presentationOnTerminal(result, { reason });
        } catch (_: any) {}
    }
}


export function _finishNekoIdleCat1VisualAction(button?: any, actionKey?: any, token?: any) {
    const state = button && button.__nekoIdleCat1VisualActionState;
    const profile = _getNekoIdleCat1VisualActionProfile(actionKey);
    if (!profile || !state || !state.active || state.actionKey !== actionKey || state.token !== token) return;
    _cancelNekoIdleCat1VisualAction(button, {
        animate: false,
        reason: profile.finishedReason
    });
}


export function _startNekoIdleCat1VisualActionSoundCycle(state?: any, sound?: any) {
    const src = _getNekoCatVoiceUrl(sound.slot);
    if (!src) return false;
    const audio = _prepareNekoIdleSound(state, src, sound.volume);
    if (!audio || state.audio !== audio) return false;
    if (isNekoIdleCatAudioEnabled()) {
        _startNekoIdleSound(state, audio, { retryOnNotAllowed: true });
    } else {
        _stopNekoIdleSoundAudio(state);
    }
    return true;
}


export function _scheduleNekoIdleCat1VisualActionSound(state?: any, sound?: any, token?: any, startedAt?: any, cycleMs?: any, repeatCount?: any, canContinue?: any, initialCycle: any = 0) {
    if (initialCycle >= repeatCount) return;
    const { slot, volume, startDelayMs } = sound;
    const src = _getNekoCatVoiceUrl(slot);
    if (!src) return;

    const scheduleAt = (time?: any, callback?: any) => {
        const delayMs = Math.max(0, time - Date.now());
        if (delayMs <= 0) {
            if (!state.active || state.token !== token) return;
            if (canContinue && !canContinue()) return;
            callback();
            return;
        }
        state.audioStartTimer = setTimeout(() => {
            if (!state.active || state.token !== token) return;
            if (canContinue && !canContinue()) return;
            state.audioStartTimer = 0;
            callback();
        }, delayMs);
    };
    const prepareCycle = (cycle?: any) => {
        // The image loops on its own, so keep every cue anchored to its first load.
        const cycleStart = startedAt + cycle * cycleMs;
        const audio = _prepareNekoIdleSound(state, src, volume);
        scheduleAt(cycleStart + startDelayMs, () => {
            if (audio && state.audio === audio) {
                if (isNekoIdleCatAudioEnabled()) {
                    _startNekoIdleSound(state, audio);
                } else {
                    _stopNekoIdleSoundAudio(state);
                }
            }
            if (cycle + 1 < repeatCount) {
                scheduleAt(cycleStart + cycleMs, () => prepareCycle(cycle + 1));
            }
        });
    };
    if (initialCycle > 0) {
        scheduleAt(startedAt + initialCycle * cycleMs, () => prepareCycle(initialCycle));
    } else {
        prepareCycle(0);
    }
}


export function _playNekoIdleCat1VisualAction(button?: any, actionKey?: any, options: any = {}) {
    options = options && typeof options === 'object' ? options : {};
    const profile = _getNekoIdleCat1VisualActionProfile(actionKey);
    if (!profile || !_isNekoCatActionResourceAvailable(profile.capability)) return false;
    if (!button) return false;
    if (_isNekoIdleDesktopWindowInteractionActionActive(button)) return false;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'visual-actions')) return false;
    const currentTier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    const sourceTier = profile.tier || _NEKO_IDLE_TIER_CAT1;
    const prepareCat1 = currentTier !== _NEKO_IDLE_TIER_CAT1 && actionKey === 'scared' &&
        typeof options.prepareCat1 === 'function' ? options.prepareCat1 : null;
    if (currentTier !== sourceTier && !prepareCat1) return false;
    if (_isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking()) return false;
    if (_isNekoIdleCompactSurfaceDragging()) return false;
    const interaction = _getNekoIdleVisualActionInteraction(profile, options);
    // An interaction may run inside its own release click guard, never during a return.
    if (interaction
        ? _isAnyNekoIdleReturnPending(button)
        : _isNekoCatMindReturnPending(button) || _isAnyNekoCatMindReturnPending()) return false;
    if (_isNekoCatMindTransitionActive(button)) return false;
    if (_isNekoIdleCat1EdgePeekActive(button)) return false;
    const replaceMenu = interaction?.replaceMenuReason && options.interaction === 'contextmenu' &&
        button.__nekoIdleCat1VisualActionState?.contextMenu === true;
    if ((!replaceMenu && _isNekoIdleCat1VisualActionActive(button)) ||
        _isAnyNekoIdleCat1IndependentActionActive('visual-actions', { exceptVisualButton: replaceMenu ? button : null }) ||
        (typeof _isNekoCatMindAudioActionActive === 'function' && _isNekoCatMindAudioActionActive())) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || container.style.display === 'none') return false;
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) return false;
    const actionSrc = _getNekoIdleCat1VisualActionAssetUrlForSlot(profile.slot);
    if (!actionSrc) return false;
    // Only the previous right-click presentation may yield, after all gates.
    if (replaceMenu) _cancelNekoIdleCat1VisualAction(button, { reason: interaction.replaceMenuReason });
    if (prepareCat1) {
        if (prepareCat1() !== true) return false;
        if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1) return false;
        if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'visual-actions')) return false;
    }

    const playground = _isNekoIdleCat1PlaygroundDropActive(button)
        ? button.__nekoIdleCat1PlaygroundDropState
        : null;
    const state = _getNekoIdleCat1VisualActionState(button);
    const journey = !playground && sourceTier === _NEKO_IDLE_TIER_CAT1
        ? button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey
        : null;
    const shouldResumeJourney = !playground && sourceTier === _NEKO_IDLE_TIER_CAT1 &&
        _shouldResumeNekoIdleJourneyAfterActionTakeover(art, journey);
    if (shouldResumeJourney && !journey.paused) {
        _pauseNekoIdleCat1Journey(button);
    }

    _clearNekoIdleHoverPlayback(art);
    _cleanupNekoIdleArtTransition(art);
    _clearNekoIdleGifPlaybackSource(art);

    state.active = true;
    state.actionKey = actionKey;
    state.contextMenu = options.contextMenu === true;
    state.assetUrl = actionSrc;
    state.geometryAssetUrl = actionSrc;
    state.token += 1;
    state.resumeJourney = shouldResumeJourney;
    state.presentationOnTerminal = typeof options.onTerminal === 'function'
        ? options.onTerminal
        : null;
    const token = state.token;

    _setNekoIdleCat1VisualActionClass(button, profile);
    const ownsPlayback = () => {
        const currentState = button.__nekoIdleCat1VisualActionState;
        return !!(currentState && currentState.active && currentState.actionKey === actionKey &&
            currentState.token === token);
    };
    const canContinuePlayback = () => {
        if (!ownsPlayback()) return false;
        if (!playground) return true;
        if (button.__nekoIdleCat1PlaygroundDropState === playground &&
            playground.active && !playground.released &&
            !_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'visual-actions', {
                allowPending: true,
                allowOwnedActionTransition: true
            })) return true;
        _cancelNekoIdleCat1VisualAction(button, { reason: profile.cancelledReason });
        return false;
    };
    const syncPlaygroundGeometry = () => {
        if (!playground || !ownsPlayback()) return;
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
    };
    let finishSchedulingStarted = false;
    const scheduleActionFinish = () => {
        if (finishSchedulingStarted) return;
        if (!canContinuePlayback()) return;
        syncPlaygroundGeometry();
        if (!canContinuePlayback()) return;
        const currentState = button.__nekoIdleCat1VisualActionState;
        finishSchedulingStarted = true;
        if (currentState.entryTimer) {
            clearTimeout(currentState.entryTimer);
            currentState.entryTimer = 0;
        }
        const startedAt = Date.now();
        interaction?.onPlaybackStarted?.();
        if ((playground || profile.startedOnPlayback === true) &&
            typeof options.onPlaybackStarted === 'function') {
            options.onPlaybackStarted();
            if (!canContinuePlayback()) return;
        }
        const repeatCount = profile.repeatCount || 1;
        // Start zero-delay sounds immediately on the first frame so they stay
        // close to the triggering gesture and cannot lose a 0ms timer race.
        const startImmediateSound = !!(profile.sound && !(Number(profile.sound.startDelayMs) > 0));
        if (startImmediateSound) {
            _startNekoIdleCat1VisualActionSoundCycle(currentState, profile.sound);
        }
        _getNekoIdleAnimationDurationMs(actionSrc).then((durationMs?: any) => {
            if (!canContinuePlayback()) return;
            const latestState = button.__nekoIdleCat1VisualActionState;
            const cycleMs = Number(durationMs) || 0;
            const elapsedMs = Math.max(0, Date.now() - startedAt);
            const delayMs = Math.max(0, cycleMs * repeatCount - elapsedMs);
            if (profile.sound && cycleMs > 0) {
                if (startImmediateSound) {
                    if (repeatCount > 1) {
                        _scheduleNekoIdleCat1VisualActionSound(
                            latestState, profile.sound, token, startedAt, cycleMs, repeatCount,
                            playground ? canContinuePlayback : null, 1
                        );
                    }
                } else {
                    _scheduleNekoIdleCat1VisualActionSound(
                        latestState, profile.sound, token, startedAt, cycleMs, repeatCount,
                        playground ? canContinuePlayback : null, 0
                    );
                }
            }
            latestState.timer = setTimeout(() => {
                if (!canContinuePlayback()) return;
                latestState.timer = 0;
                _finishNekoIdleCat1VisualAction(button, actionKey, token);
            }, delayMs);
        });
    };
    const animateEntry = options.animateEntry === true ||
        (options.animateEntry !== false && profile.animateEntry === true);
    if (animateEntry) {
        // Chromium shares an animated-image timeline across elements using the
        // same URL. Alternate two bounded URLs so the post-fade main art starts
        // at frame zero without growing the decoded-image cache indefinitely.
        state.entryPlaybackToken = (state.entryPlaybackToken % 2) + 1;
        const entryPlaybackToken = state.entryPlaybackToken;
        const cancelFailedEntry = (restoreArt?: any) => {
            const currentState = button.__nekoIdleCat1VisualActionState;
            if (!currentState || !currentState.active ||
                currentState.actionKey !== actionKey || currentState.token !== token) return;
            _cancelNekoIdleCat1VisualAction(button, {
                restoreArt: restoreArt === true,
                reason: profile.cancelledReason
            });
        };
        const ownsEntrySource = () => _isNekoIdleAnimationRestartUrlForSource(
            art.getAttribute('src') || '', actionSrc, entryPlaybackToken
        );
        const finishEntry = () => {
            if (!playground) {
                scheduleActionFinish();
                return;
            }
            if (!canContinuePlayback() || !ownsEntrySource() || art.__nekoIdleTransitionTo || !art.complete) return;
            if (art.naturalWidth <= 0) {
                cancelFailedEntry(true);
                return;
            }
            if (state.sourceLoadCleanup) {
                state.sourceLoadCleanup();
                state.sourceLoadCleanup = null;
            }
            scheduleActionFinish();
        };
        if (playground) {
            const failEntry = () => {
                if (!ownsPlayback() || !ownsEntrySource()) return;
                cancelFailedEntry(true);
            };
            art.addEventListener('load', finishEntry);
            art.addEventListener('error', failEntry);
            state.sourceLoadCleanup = () => {
                art.removeEventListener('load', finishEntry);
                art.removeEventListener('error', failEntry);
            };
        }
        _setNekoIdleReturnArtSource(art, actionSrc, sourceTier, {
            animate: true,
            restartAnimation: true,
            playbackToken: entryPlaybackToken,
            onTransitionEnd: finishEntry,
            onTransitionError: () => cancelFailedEntry(true)
        });
        if (!finishSchedulingStarted) {
            const entryTransition = art.__nekoIdleTransitionNext;
            const entryDeadlineAt = Date.now() + Math.max(5000, _NEKO_IDLE_RETURN_TRANSITION_MS * 5);
            const verifyEntry = () => {
                if (!canContinuePlayback()) return;
                const currentState = button.__nekoIdleCat1VisualActionState;
                const currentSrc = art.getAttribute('src') || '';
                if (art.__nekoIdleTransitionNext === entryTransition &&
                    art.__nekoIdleTransitionTo === actionSrc) {
                    if (Date.now() >= entryDeadlineAt) {
                        _cleanupNekoIdleArtTransition(art);
                        cancelFailedEntry(true);
                        return;
                    } else {
                        currentState.entryTimer = setTimeout(verifyEntry, 50);
                        return;
                    }
                }
                if (!_isNekoIdleAnimationRestartUrlForSource(
                    currentSrc,
                    actionSrc,
                    entryPlaybackToken
                )) {
                    cancelFailedEntry(false);
                    return;
                }
                if (playground && !art.complete) {
                    if (Date.now() >= entryDeadlineAt) {
                        cancelFailedEntry(true);
                    } else {
                        currentState.entryTimer = setTimeout(verifyEntry, 50);
                    }
                    return;
                }
                finishEntry();
            };
            state.entryTimer = setTimeout(verifyEntry, _NEKO_IDLE_RETURN_TRANSITION_MS);
        }
    } else {
        let onLoad: any = null;
        let onError: any = null;
        const waitForArt = !!playground || sourceTier !== _NEKO_IDLE_TIER_CAT1 || profile.waitForArt === true || !!profile.sound ||
            /\.gif(?:[?#]|$)/i.test(actionSrc);
        if (waitForArt) {
            onLoad = () => {
                if (!canContinuePlayback()) return;
                if (!_isNekoIdleAnimationRestartUrlForSource(art.getAttribute('src') || '', actionSrc)) return;
                if (state.sourceLoadCleanup) {
                    state.sourceLoadCleanup();
                    state.sourceLoadCleanup = null;
                }
                scheduleActionFinish();
            };
            onError = () => {
                if (!ownsPlayback()) return;
                if (!_isNekoIdleAnimationRestartUrlForSource(art.getAttribute('src') || '', actionSrc)) return;
                _cancelNekoIdleCat1VisualAction(button, { reason: profile.cancelledReason });
            };
            art.addEventListener('load', onLoad);
            art.addEventListener('error', onError);
            state.sourceLoadCleanup = () => {
                art.removeEventListener('load', onLoad);
                art.removeEventListener('error', onError);
            };
            state.entryTimer = setTimeout(
                onError,
                Math.max(5000, _NEKO_IDLE_RETURN_TRANSITION_MS * 5)
            );
        }
        _setNekoIdleReturnArtSource(art, actionSrc, sourceTier, { animate: false });
        syncPlaygroundGeometry();
        if (!canContinuePlayback()) return false;
        if (!waitForArt) {
            scheduleActionFinish();
        } else if (art.complete) {
            if (art.naturalWidth > 0) {
                onLoad();
            } else {
                // A synchronous image failure rejects the request before it has started.
                state.presentationOnTerminal = null;
                onError();
                return false;
            }
        }
    }
    if (!playground && sourceTier === _NEKO_IDLE_TIER_CAT1 && state.active && state.token === token) {
        _syncNekoIdleCat1CompactMirrorReaction(
            button,
            container,
            actionSrc,
            profile.startedReason,
            profile.layout
        );
    }

    return true;
}


export function _getNekoIdleCat1HappyActionState(button?: any) {
    return _getNekoIdleCat1VisualActionState(button);
}


export function _isNekoIdleCat1HappyActionActive(button?: any) {
    return _isNekoIdleCat1VisualActionActive(button, 'happy');
}


export function _isAnyNekoIdleCat1HappyActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1HappyActionActive(button);
    });
    return active;
}


export function _cancelNekoIdleCat1HappyAction(button?: any, options: any = {}) {
    if (_isNekoIdleCat1HappyActionActive(button)) {
        _cancelNekoIdleCat1VisualAction(button, options);
    }
}


export function _playNekoIdleCat1HappyAction(button?: any, options: any = {}) {
    return _playNekoIdleCat1VisualAction(button, 'happy', options);
}


export function _getNekoIdleCat1TouchActionState(button?: any) {
    return _getNekoIdleCat1VisualActionState(button);
}


export function _isNekoIdleCat1TouchActionActive(button?: any) {
    return _isNekoIdleCat1VisualActionActive(button, 'touch');
}


export function _cancelNekoIdleCat1TouchAction(button?: any, options: any = {}) {
    if (_isNekoIdleCat1TouchActionActive(button)) {
        _cancelNekoIdleCat1VisualAction(button, options);
    }
}


export function _playNekoIdleCat1TouchAction(button?: any, options: any = {}) {
    return _playNekoIdleCat1VisualAction(button, 'touch', options);
}


export function _getNekoIdleCat1Cosplay1ActionState(button?: any) {
    return _getNekoIdleCat1VisualActionState(button);
}


export function _isNekoIdleCat1Cosplay1ActionActive(button?: any) {
    return _isNekoIdleCat1VisualActionActive(button, 'cosplay1');
}


export function _cancelNekoIdleCat1Cosplay1Action(button?: any, options: any = {}) {
    if (_isNekoIdleCat1Cosplay1ActionActive(button)) {
        _cancelNekoIdleCat1VisualAction(button, options);
    }
}


export function _playNekoIdleCat1Cosplay1Action(button?: any, options: any = {}) {
    return _playNekoIdleCat1VisualAction(button, 'cosplay1', options);
}


export function _getNekoIdleCat1StretchActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1StretchActionState) {
        button.__nekoIdleCat1StretchActionState = {
            active: false,
            token: 0,
            timer: 0,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            audio: null,
            fadeFrame: 0,
            fadeToken: 0,
            resumeJourney: false,
            presentationOnTerminal: null
        };
    }
    return button.__nekoIdleCat1StretchActionState;
}


export function _isNekoIdleCat1StretchActionActive(button?: any) {
    const state = button && button.__nekoIdleCat1StretchActionState;
    return !!(state && state.active);
}


export function _isAnyNekoIdleCat1StretchActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1StretchActionActive(button);
    });
    return active;
}


export function _setNekoIdleCat1StretchActionClass(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle('is-cat1-stretching', !!active);
    if (container) {
        container.classList.toggle('is-cat1-stretching', !!active);
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}


export function _restoreNekoIdleCat1StretchActionArt(button?: any, state?: any, options: any = {}) {
    if (!button || options.restoreArt === false) return;
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    const playground = button.__nekoIdleCat1PlaygroundDropState;
    if (playground && playground.active && !playground.released) {
        if (_isNekoIdleReturnDragActionActive(button)) return;
        _syncNekoIdleReturnCurrentArt(button, tier);
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
        return;
    }
    if (tier !== _NEKO_IDLE_TIER_CAT1 || _isNekoIdleReturnDragActionActive(button)) return;

    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(
            art,
            _getNekoIdleReturnCurrentArtUrl(button, tier),
            tier,
            { animate: options.animate !== false }
        );
    }

    if (state && state.resumeJourney) {
        _resumeNekoIdleCat1Journey(button);
    } else {
        _scheduleNekoIdleCat1JourneySync(button);
    }
}


// Reuse the runner's actual playback boundary and duration. Loading and
// the stretch final hold do not add work, and cancellation consumes it once.
let _nekoCatPlaybackSequence = 0;

export function _beginNekoCatMindPlaybackActivity(state?: any, src?: any, startedAt?: any) {
    state.playbackActivity = {
        startedAt,
        activityId: state.catMindRunId || `cat1-playback:${startedAt}:${++_nekoCatPlaybackSequence}`,
        durationMs: typeof _getNekoCatAppearanceDurationMs === 'function' ? _getNekoCatAppearanceDurationMs(src) : 0
    };
}


export function _takeNekoCatMindPlaybackActivity(state?: any) {
    const activity = state.playbackActivity;
    state.playbackActivity = null;
    if (!activity) return { playbackProgress: 0 };
    const elapsed = Math.max(0, Date.now() - activity.startedAt);
    return {
        activityId: activity.activityId,
        startedAt: activity.startedAt,
        playbackProgress: activity.durationMs > 0 ? Math.min(1, elapsed / activity.durationMs) : 0
    };
}


export function _cancelNekoIdleCat1StretchAction(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1StretchActionState;
    if (!state) return;
    const wasActive = !!state.active;
    const activity = _takeNekoCatMindPlaybackActivity(state);
    const presentationOnTerminal = typeof state.presentationOnTerminal === 'function'
        ? state.presentationOnTerminal
        : null;
    state.presentationOnTerminal = null;
    state.token += 1;
    state.active = false;
    if (button.__nekoIdleCat1PlaygroundDropState?.active) {
        const art = button.querySelector('.neko-idle-return-art');
        if (art?.__nekoIdleTransitionTo && _isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, _getNekoIdleCat1StretchAssetUrl())) {
            _cleanupNekoIdleArtTransition(art);
        }
    }
    if (state.sourceLoadCleanup) {
        state.sourceLoadCleanup();
        state.sourceLoadCleanup = null;
    }
    if (state.entryTimer) {
        clearTimeout(state.entryTimer);
        state.entryTimer = 0;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    _stopNekoIdleSoundAudio(state);
    _setNekoIdleCat1StretchActionClass(button, false);
    _restoreNekoIdleCat1StretchActionArt(button, state, options);
    state.resumeJourney = false;
    if (wasActive) {
        const reason = options.reason || 'cat1-stretch-action-cancelled';
        const result = _getNekoCatMindCancelResult(reason, 'cat1-stretch-action-finished');
        if (activity.activityId) {
            window.nekoCatMind?.settleBodyActivity?.({
                ...activity, kind: 'stretch', completed: result === _NEKO_CAT_MIND_ACTION_RESULTS.DONE
            });
        }
        if (presentationOnTerminal) {
            try { presentationOnTerminal(result, { reason, ...activity }); } catch (_: any) {}
        }
    }
}


export function _finishNekoIdleCat1StretchAction(button?: any, token?: any) {
    const state = button && button.__nekoIdleCat1StretchActionState;
    if (!state || !state.active || state.token !== token) return;
    _cancelNekoIdleCat1StretchAction(button, {
        animate: true,
        reason: 'cat1-stretch-action-finished'
    });
}


export function _playNekoIdleCat1StretchAction(button?: any, options: any = {}) {
    if (typeof _getNekoCatAppearanceUrl !== 'function' ||
        !_getNekoCatAppearanceUrl('movement.cat1.stretch', { random: false })) return false;
    if (!button) return false;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'stretch')) return false;
    if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1) return false;
    if (_isNekoIdleReturnDragActionBlocking(button) || _isAnyNekoIdleReturnDragActionBlocking()) return false;
    if (_isNekoIdleCompactSurfaceDragging()) return false;
    if (_isNekoCatMindReturnPending(button) || _isAnyNekoCatMindReturnPending()) return false;
    if (_isNekoCatMindTransitionActive(button)) return false;
    if (_isNekoIdleCat1EdgePeekActive(button)) return false;
    if (_isNekoIdleCat1StretchActionActive(button) ||
        _isNekoIdleCat1EatActionActive(button) ||
        _isNekoIdleCat1PlayActionActive(button) ||
        _isAnyNekoIdleCat1IndependentActionActive('stretch')) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || container.style.display === 'none') return false;
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) return false;

    const playgroundState = button.__nekoIdleCat1PlaygroundDropState;
    const playground = playgroundState && playgroundState.active && !playgroundState.released
        ? playgroundState
        : null;
    const state = _getNekoIdleCat1StretchActionState(button);
    const journey = !playground && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const shouldResumeJourney = !playground && _shouldResumeNekoIdleJourneyAfterActionTakeover(art, journey);
    if (shouldResumeJourney && !journey.paused) {
        _pauseNekoIdleCat1Journey(button);
    }

    _clearNekoIdleHoverPlayback(art);
    _cleanupNekoIdleArtTransition(art);
    _clearNekoIdleGifPlaybackSource(art);

    state.active = true;
    state.token += 1;
    state.resumeJourney = shouldResumeJourney;
    state.presentationOnTerminal = typeof options.onTerminal === 'function'
        ? options.onTerminal
        : null;
    const token = state.token;
    const stretchSrc = _getNekoIdleCat1StretchAssetUrl();
    const ownsPlayback = () => {
        const currentState = button.__nekoIdleCat1StretchActionState;
        return !!(currentState && currentState.active && currentState.token === token);
    };
    const canContinuePlayback = () => {
        if (!ownsPlayback()) return false;
        if (!playground) return true;
        if (button.__nekoIdleCat1PlaygroundDropState === playground &&
            playground.active && !playground.released &&
            !_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'stretch', {
                allowPending: true,
                allowOwnedActionTransition: true
            })) return true;
        _cancelNekoIdleCat1StretchAction(button, { reason: 'cat1-stretch-action-cancelled' });
        return false;
    };
    const startPlayback = () => {
        if (!canContinuePlayback()) return;
        if (playground) {
            _syncNekoIdleCat1PlaygroundCatGeometry(button);
            _startNekoIdleCat1PlaygroundPhysics(button);
            if (!canContinuePlayback()) return;
        }
        const startedAt = Date.now();
        _beginNekoCatMindPlaybackActivity(state, stretchSrc, startedAt);
        if (!playground) {
            _setNekoIdleReturnArtSource(art, stretchSrc, _NEKO_IDLE_TIER_CAT1, { animate: true });
        }
        if (typeof options.onPlaybackStarted === 'function') {
            options.onPlaybackStarted();
            if (!canContinuePlayback()) return;
        }
        _getNekoIdleAnimationDurationMs(stretchSrc).then((durationMs?: any) => {
            if (!canContinuePlayback()) return;
            const latestState = button.__nekoIdleCat1StretchActionState;
            latestState.playbackActivity.durationMs = durationMs;
            const elapsedMs = Math.max(0, Date.now() - startedAt);
            const delayMs = Math.max(0, (Number(durationMs) || 0) - elapsedMs) +
                _NEKO_IDLE_CAT1_STRETCH_FINAL_HOLD_MS;
            latestState.timer = setTimeout(() => {
                if (!canContinuePlayback()) return;
                latestState.timer = 0;
                _finishNekoIdleCat1StretchAction(button, token);
            }, delayMs);
        });
    };
    _setNekoIdleCat1StretchActionClass(button, true);
    if (!canContinuePlayback()) return true;
    if (playground) {
        _setNekoIdleCat1ActionArtForPlayback(art, stretchSrc, state, {
            animate: true,
            canContinue: canContinuePlayback,
            onReady: startPlayback,
            onError: () => _cancelNekoIdleCat1StretchAction(button, { reason: 'cat1-stretch-action-cancelled' })
        });
    } else {
        startPlayback();
    }
    return true;
}


export function _findNekoIdleCat1PresentationButton() {
    const gate = _getNekoCatMindRuntimeGateSnapshot();
    if (!gate ||
        !gate.validCatRuntime ||
        gate.tier !== _NEKO_IDLE_TIER_CAT1 ||
        gate.returnPending ||
        gate.dragPending ||
        gate.dragging ||
        gate.edgePeekActive ||
        gate.transitionActive ||
        gate.activeIndependentAction ||
        !gate.returnBallVisible ||
        gate.chatSurfaceDragging ||
        gate.yarnDragActive ||
        gate.yarnSettling) return null;

    const button = _findNekoCatMindVisibleButtonForTier(_NEKO_IDLE_TIER_CAT1);
    const journey = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (journey && (journey.pairMovePlan || journey.pairMoveFrame)) return null;
    return button || null;
}


export function _canNekoIdleCat1PresentInteraction(button?: any) {
    if (!button || !_isNekoCatMindButtonContainerVisible(button) || button.isConnected === false ||
        _getNekoIdleReturnContainerFromButton(button).getAttribute('data-neko-return-visible') === 'false') return false;
    const yarn = _getNekoCatMindYarnRuntimeGateSnapshot();
    if (yarn.yarnDragActive || yarn.yarnSettling) return false;
    // Drag teardown leaves an idle journey unsettled until its next sync.
    // Only actual movement owns the position during that gap.
    const journey = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    return _isNekoIdleCat1PlaygroundDropActive(button) || !journey ||
        !_isNekoIdleCat1PositionStateMoving(journey, true);
}


export function _requestNekoIdleCat1HissStretchPresentation() {
    if (!_isNekoCatActionResourceAvailable('cat1_hiss_stretch')) return false;
    const button = _findNekoIdleCat1PresentationButton();
    if (!button) return false;
    const playHiss = () => _playNekoIdleSound(
        _getNekoIdleCat1StretchActionState(button),
        _getNekoCatVoiceUrl('cat1.hiss'),
        _NEKO_IDLE_CAT1_CHAT_HISS_SOUND_VOLUME
    );
    const playground = button.__nekoIdleCat1PlaygroundDropState;
    if (playground && playground.active && !playground.released) {
        return _playNekoIdleCat1StretchAction(button, { onPlaybackStarted: playHiss });
    }
    if (!_playNekoIdleCat1StretchAction(button)) return false;
    playHiss();
    return true;
}


export function _requestNekoIdleCat1VisualActionPresentation(actionKey?: any, options: any = {}) {
    const profile = _getNekoIdleCat1VisualActionProfile(actionKey);
    if (!profile || !_isNekoCatActionResourceAvailable(profile.capability)) return false;
    const interaction = _getNekoIdleVisualActionInteraction(profile, options);
    if (interaction && !_canNekoIdleCat1PresentInteraction(options.button)) return false;
    const userButton = !interaction && options.userInitiated === true ? options.button : null;
    if (userButton && _isNekoCatMindAudioActionActive()) {
        const userTier = _normalizeNekoIdleReturnTier(
            userButton.getAttribute('data-neko-idle-tier')
        );
        if (userTier === _NEKO_IDLE_TIER_CAT1) {
            _stopNekoIdleCat1AmbientSoundAudio({ reason: 'user-visual-action' });
        } else if (userTier === _NEKO_IDLE_TIER_CAT2 || userTier === _NEKO_IDLE_TIER_CAT3) {
            _stopNekoIdleSleepSoundAudio({ reason: 'user-visual-action' });
        }
    }
    const preparedButton = interaction || (actionKey === 'scared' && typeof options.prepareCat1 === 'function')
        ? options.button
        : null;
    const sourceTier = profile.tier || _NEKO_IDLE_TIER_CAT1;
    const gate = sourceTier === _NEKO_IDLE_TIER_CAT1 ? null : _getNekoCatMindRuntimeGateSnapshot();
    if (gate && (!gate.validCatRuntime || gate.tier !== sourceTier || gate.returnPending ||
        gate.dragPending || gate.dragging || gate.edgePeekActive || gate.transitionActive ||
        gate.activeIndependentAction || !gate.returnBallVisible || gate.chatSurfaceDragging ||
        gate.yarnDragActive || gate.yarnSettling)) return false;
    const button = preparedButton || (sourceTier === _NEKO_IDLE_TIER_CAT1
        ? _findNekoIdleCat1PresentationButton()
        : _findNekoCatMindVisibleButtonForTier(sourceTier));
    return !!(button && _playNekoIdleCat1VisualAction(button, actionKey, options));
}


export function _requestNekoIdleCat1HappyPresentation(options: any = {}) {
    return _requestNekoIdleCat1VisualActionPresentation('happy', options);
}


export function _requestNekoIdleCat1TouchPresentation(options: any = {}) {
    return _requestNekoIdleCat1VisualActionPresentation('touch', options);
}


export function _requestNekoIdleCat1Cosplay1Presentation(options: any = {}) {
    return _requestNekoIdleCat1VisualActionPresentation('cosplay1', options);
}


export function _getNekoIdleCat1PlayActionState(button?: any) {
    if (!button) return null;
    if (!button.__nekoIdleCat1PlayActionState) {
        button.__nekoIdleCat1PlayActionState = {
            active: false,
            token: 0,
            timer: 0,
            audioTimer: 0,
            audio: null,
            fadeFrame: 0,
            fadeToken: 0,
            resumeJourney: false,
            yarnShell: null,
            yarnHidden: false,
            entryTimer: 0,
            entryPlaybackToken: 0,
            sourceLoadCleanup: null,
            playgroundYarnControl: null,
            playbackStarted: false,
            presentationOnTerminal: null,
            catMindActionId: '',
            catMindRunId: '',
            catMindStartedAt: 0,
            catMindSource: '',
            catMindRequestId: '',
            catMindTier: _NEKO_IDLE_TIER_NONE,
            catMindResultReported: false
        };
    }
    return button.__nekoIdleCat1PlayActionState;
}


export function _isNekoIdleCat1PlayActionActive(button?: any) {
    const state = button && button.__nekoIdleCat1PlayActionState;
    return !!(state && state.active);
}


export function _isAnyNekoIdleCat1PlayActionActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1PlayActionActive(button);
    });
    return active;
}


export function _isNekoIdleDesktopWindowTopEdgeActionActive(button?: any) {
    const desktopTopEdge = typeof window !== 'undefined'
        ? window.NekoDesktopWindowTopEdgePerch
        : null;
    return !!(desktopTopEdge
        && typeof desktopTopEdge.isActive === 'function'
        && desktopTopEdge.isActive(button));
}


export function _isNekoIdleDesktopWindowEdgePeekActionActive(button?: any) {
    const desktopEdgePeek = typeof window !== 'undefined'
        ? window.NekoDesktopWindowEdgePeek
        : null;
    return !!(desktopEdgePeek
        && typeof desktopEdgePeek.isActive === 'function'
        && desktopEdgePeek.isActive(button));
}


export function _isNekoIdleDesktopWindowDoorWalkActionActive(button?: any) {
    const desktopDoorWalk = typeof window !== 'undefined'
        ? window.NekoDesktopWindowDoorWalk
        : null;
    return !!(desktopDoorWalk
        && typeof desktopDoorWalk.isActive === 'function'
        && desktopDoorWalk.isActive(button));
}


export function _isNekoIdleDesktopWindowInteractionActionActive(button?: any) {
    const desktopInteractions = typeof window !== 'undefined'
        ? window.NekoDesktopWindowInteractions
        : null;
    const presentationActive = desktopInteractions
        && typeof desktopInteractions.isActive === 'function'
        ? desktopInteractions.isActive(button)
        : (_isNekoIdleDesktopWindowTopEdgeActionActive(button)
            || _isNekoIdleDesktopWindowEdgePeekActionActive(button));
    return presentationActive
        || _isNekoIdleDesktopWindowDoorWalkActionActive(button);
}


export function _isNekoIdleCat1PlaygroundMoveActive(button?: any) {
    const playground = button && button.__nekoIdleCat1PlaygroundDropState;
    const journey = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const plan = journey && journey.pairMovePlan;
    const approach = journey && journey.playgroundJourney;
    return !!(playground && playground.active &&
        ((plan && plan.playgroundState === playground && plan.playgroundToken === playground.token) ||
            (approach && approach.playgroundState === playground && approach.playgroundToken === playground.token)));
}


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


export function _clearNekoIdleCat1PlayActionTimers(state?: any) {
    if (!state) return;
    if (state.sourceLoadCleanup) {
        state.sourceLoadCleanup();
        state.sourceLoadCleanup = null;
    }
    if (state.entryTimer) {
        clearTimeout(state.entryTimer);
        state.entryTimer = 0;
    }
    if (state.timer) {
        clearTimeout(state.timer);
        state.timer = 0;
    }
    if (state.audioTimer) {
        clearTimeout(state.audioTimer);
        state.audioTimer = 0;
    }
}


export function _setNekoIdleCat1PlayActionClass(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle('is-cat1-playing', !!active);
    if (container) {
        container.classList.toggle('is-cat1-playing', !!active);
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
}


export function _normalizeNekoIdleRectForMessage(rect?: any) {
    if (!rect) return null;
    const left = Math.round(Number(rect.left));
    const top = Math.round(Number(rect.top));
    const width = Math.round(Number(rect.width));
    const height = Math.round(Number(rect.height));
    if (![left, top, width, height].every(Number.isFinite) || width <= 0 || height <= 0) return null;
    return {
        left,
        top,
        width,
        height,
        right: Math.round(Number.isFinite(Number(rect.right)) ? Number(rect.right) : left + width),
        bottom: Math.round(Number.isFinite(Number(rect.bottom)) ? Number(rect.bottom) : top + height)
    };
}


export function _getNekoIdleScreenOffset() {
    const x = Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : Number(window.screenLeft);
    const y = Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : Number(window.screenTop);
    if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
    return { x, y };
}


export function _getNekoIdleCat1PlayYarnReleasePayload(button?: any, state?: any, reason?: any) {
    const payload: any = {
        releaseDrag: true,
        releaseReason: reason || 'cat1-play-action-finished'
    };
    const container = _getNekoIdleReturnContainerFromButton(button);
    const rect = container && typeof container.getBoundingClientRect === 'function'
        ? container.getBoundingClientRect()
        : null;
    if (!rect || rect.width <= 0 || rect.height <= 0) return payload;

    // 原生 Wayland bridge 接收 58px 可见矩形，并在 Chat preload 中转换回
    // 88px 输入锚点；继续发送最终目标，避免只解除隐藏却留在上一次 pair-move 位置。
    const ballSize = _isNekoIdleCat1NativeWaylandSelfBallRuntime()
        ? _NEKO_IDLE_CAT1_NATIVE_YARN_VISIBLE_SIZE_PX
        : _NEKO_IDLE_CAT1_PLAY_YARN_RELEASE_SIZE_PX;
    const gap = 12;
    const facingRight = state && typeof state.releaseFacingRight === 'boolean'
        ? state.releaseFacingRight
        : !!(button && button.classList && button.classList.contains('is-cat1-facing-right'));
    const left = facingRight ? rect.right + gap : rect.left - ballSize - gap;
    const top = rect.top + rect.height * 0.58 - ballSize / 2;
    const maxLeft = Math.max(0, window.innerWidth - ballSize);
    const maxTop = Math.max(0, window.innerHeight - ballSize);
    const targetRect = _normalizeNekoIdleRectForMessage({
        left: Math.max(0, Math.min(left, maxLeft)),
        top: Math.max(0, Math.min(top, maxTop)),
        width: ballSize,
        height: ballSize
    });
    if (!targetRect) return payload;
    payload.targetRect = targetRect;

    const screenOffset = _getNekoIdleScreenOffset();
    if (screenOffset) {
        payload.targetScreenRect = _normalizeNekoIdleRectForMessage({
            left: targetRect.left + screenOffset.x,
            top: targetRect.top + screenOffset.y,
            width: targetRect.width,
            height: targetRect.height
        });
    }
    return payload;
}


export function _postNekoIdleCat1PlayYarnVisibilityState(hidden?: any, detail: any = {}) {
    const message = Object.assign({}, detail && typeof detail === 'object' ? detail : {}, {
        action: 'idle_cat1_play_yarn_visibility',
        source: 'pet-window',
        lanlan_name: _getNekoIdleCurrentLanlanName(),
        hidden: !!hidden,
        timestamp: Date.now()
    });
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-play-yarn-visibility', {
            detail: Object.assign({ via: 'local' }, message)
        }));
    } catch (_: any) {}
    const channel = window.appInterpage && window.appInterpage.nekoBroadcastChannel;
    if (!channel || typeof channel.postMessage !== 'function') return;
    try {
        channel.postMessage(message);
    } catch (error: any) {
        if (typeof console !== 'undefined' && console.warn) {
            console.warn('[NekoIdleCat1] play yarn visibility postMessage failed:', error && error.message ? error.message : error);
        }
    }
}


export function _setNekoIdleCat1PlayYarnHidden(state?: any, hidden?: any, detail: any = {}) {
    if (!state) return;
    if (hidden) {
        if (state.yarnHidden) return;
        const shell = _getNekoIdleReactChatMinimizedShell();
        if (shell) {
            shell.setAttribute('data-neko-cat1-play-hidden', 'true');
            state.yarnShell = shell;
        }
        state.yarnHidden = true;
        _postNekoIdleCat1PlayYarnVisibilityState(true);
        return;
    }
    const shell = state.yarnShell;
    state.yarnShell = null;
    const wasHidden = state.yarnHidden;
    state.yarnHidden = false;
    if (shell && shell.isConnected) {
        shell.removeAttribute('data-neko-cat1-play-hidden');
    }
    if (wasHidden) {
        _postNekoIdleCat1PlayYarnVisibilityState(false, detail);
    }
}


export function _restoreNekoIdleCat1PlayActionArt(button?: any, state?: any, options: any = {}) {
    if (!button || options.restoreArt === false) return;
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    const playground = button.__nekoIdleCat1PlaygroundDropState;
    if (playground && playground.active && !playground.released) {
        if (_isNekoIdleReturnDragActionActive(button)) return;
        _syncNekoIdleReturnCurrentArt(button, tier);
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
        return;
    }
    if (tier !== _NEKO_IDLE_TIER_CAT1 || _isNekoIdleReturnDragActionActive(button)) return;

    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        _setNekoIdleReturnArtSource(
            art,
            _getNekoIdleReturnCurrentArtUrl(button, tier),
            tier,
            { animate: options.animate !== false }
        );
    }

    if (state && state.resumeJourney) {
        _resumeNekoIdleCat1Journey(button);
    } else {
        _scheduleNekoIdleCat1JourneySync(button);
    }

    const container = _getNekoIdleReturnContainerFromButton(button);
    _syncNekoIdleCat1CompactMirrorReaction(
        button,
        container,
        _getNekoIdleReturnCurrentArtUrl(button, tier),
        options.reason || 'cat1-play-action-finished'
    );
}


export function _cancelNekoIdleCat1PlayAction(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlayActionState;
    if (!state) return;
    const wasActive = !!state.active;
    const playgroundControl = state.playgroundYarnControl;
    if (wasActive && state.playbackActivity) {
        state.playbackActivity.cancelled = options.reason !== 'cat1-play-action-finished';
    }
    const playbackStarted = state.playbackStarted;
    const activity = _takeNekoCatMindPlaybackActivity(state);
    const presentationOnTerminal = typeof state.presentationOnTerminal === 'function'
        ? state.presentationOnTerminal
        : null;
    state.presentationOnTerminal = null;
    state.token += 1;
    state.active = false;
    _clearNekoIdleCat1PlayActionTimers(state);
    _stopNekoIdleSoundAudio(state);
    _setNekoIdleCat1PlayActionClass(button, false);
    state.playgroundYarnControl = null;
    state.playbackStarted = false;
    if (playgroundControl) {
        _releaseNekoIdleCat1PlaygroundYarnControl(button, playgroundControl);
    } else {
        _setNekoIdleCat1PlayYarnHidden(
            state,
            false,
            _getNekoIdleCat1PlayYarnReleasePayload(button, state, options.reason || 'cat1-play-action-cancelled')
        );
    }
    _restoreNekoIdleCat1PlayActionArt(button, state, options);
    state.resumeJourney = false;
    if (wasActive && options.restoreArt !== false) {
        _syncNekoIdleCat1AmbientSoundForTier(button.getAttribute('data-neko-idle-tier'));
    }
    if (wasActive) {
        const result = _getNekoCatMindCancelResult(
            options.reason || 'cat1-play-action-cancelled', 'cat1-play-action-finished'
        );
        _reportNekoCatMindStateActionResult(state, result, {
            reason: options.reason || 'cat1-play-action-cancelled',
            detail: activity,
            durationMs: playgroundControl && !playbackStarted ? 0 : undefined
        });
        if (presentationOnTerminal) {
            try {
                presentationOnTerminal(result, {
                    ...activity, reason: options.reason || 'cat1-play-action-cancelled'
                });
            } catch (_: any) {}
        }
    }
}


export function _finishNekoIdleCat1PlayAction(button?: any, token?: any) {
    const state = button && button.__nekoIdleCat1PlayActionState;
    if (!state || !state.active || state.token !== token) return;
    const art = button.querySelector('.neko-idle-return-art');
    if (art) {
        art.setAttribute(_NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR, 'true');
    }
    _cancelNekoIdleCat1PlayAction(button, {
        animate: true,
        reason: 'cat1-play-action-finished'
    });
}


export function _canNekoIdleCat1PlaygroundPlayActionContinue(button?: any, state?: any) {
    const control = state && state.playgroundYarnControl;
    return !!(control &&
        _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) === _NEKO_IDLE_TIER_CAT1 &&
        _isNekoIdleCat1PlaygroundYarnControlCurrent(button, control, {
            allowPending: true,
            allowOwnedActionTransition: true
        }) && !_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'play', {
            allowPending: true,
            allowOwnedActionTransition: true
        }));
}


export function _playNekoIdleCat1PlayAction(button?: any, ..._extraArgs: any[]) {
    const catMindRunOptions = arguments[1] || {};
    const isCatMindRun = catMindRunOptions.source === 'cat_mind';
    if (!_isNekoCatActionResourceAvailable('cat1_play_yarn')) return false;
    if (!button) return false;
    if (_isNekoIdleDesktopWindowInteractionActionActive(button)) return false;
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'play')) return false;
    if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1) return false;
    if (_isNekoIdleReturnDragActionActive(button)) return false;
    if (_isNekoIdleCat1PlayActionActive(button)) return false;
    if (_isNekoIdleCat1StretchActionActive(button) || _isNekoIdleCat1VisualActionActive(button)) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || container.style.display === 'none') return false;
    const art = button.querySelector('.neko-idle-return-art');
    if (!art) return false;
    const playgroundState = button.__nekoIdleCat1PlaygroundDropState;
    const playground = playgroundState && playgroundState.active && !playgroundState.released
        ? playgroundState : null;
    const playgroundTarget = playground && _getNekoIdleCat1PlaygroundYarnTarget(button);
    if (playground && (_isAnyNekoIdleCat1IndependentActionActive('play') || !playgroundTarget ||
        playgroundTarget.distance > _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX)) return false;
    const preparationState = playground && _getNekoIdleCat1PlayActionState(button);
    const preparationSessionToken = playground && playground.token;
    const preparationYarnGeneration = playgroundTarget && playgroundTarget.yarnBody.yarnGeneration;
    let preparationToken = preparationState && preparationState.token;
    const ownsPreparation = () => !playground ||
        (button.__nekoIdleCat1PlayActionState === preparationState && !preparationState.active &&
            preparationState.token === preparationToken && button.__nekoIdleCat1PlaygroundDropState === playground &&
            playground.active && !playground.released && playground.token === preparationSessionToken &&
            playground.bodies.get('cat') === playgroundTarget.catBody &&
            playground.bodies.get(playgroundTarget.yarnBody.id) === playgroundTarget.yarnBody &&
            playgroundTarget.yarnBody.yarnGeneration === preparationYarnGeneration &&
            !playgroundTarget.yarnBody.actionControl && !_isAnyNekoIdleCat1IndependentActionActive('play'));

    _cancelNekoIdleCat1EatAction(button, { restoreArt: false });
    if (!ownsPreparation()) return false;
    if (playground) preparationToken += 1;
    _cancelNekoIdleCat1PlayAction(button, { restoreArt: false });
    if (!ownsPreparation()) return false;
    const state = _getNekoIdleCat1PlayActionState(button);
    const journey = !playground && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    const shouldResumeJourney = !playground && _shouldResumeNekoIdleJourneyAfterActionTakeover(art, journey);
    if (shouldResumeJourney && !journey.paused) {
        _pauseNekoIdleCat1Journey(button);
    }

    _stopNekoIdleCat1AmbientSoundAudio();
    // Cancelling an audio result can synchronously install a new presentation
    // or hand this same state/DOM to another owner before play has a lease.
    if (!ownsPreparation() || (playground && _nekoIdleCat1AmbientSoundState.audio)) return false;
    _fadeOutNekoIdleCat1DragSound();
    if (!ownsPreparation()) return false;
    _clearNekoIdleHoverPlayback(art);
    _cleanupNekoIdleArtTransition(art);
    if (!ownsPreparation()) return false;
    _clearNekoIdleGifPlaybackSource(art);

    state.active = true;
    state.token += 1;
    state.playbackStarted = false;
    state.resumeJourney = shouldResumeJourney;
    state.presentationOnTerminal = !isCatMindRun && typeof catMindRunOptions.onTerminal === 'function'
        ? catMindRunOptions.onTerminal
        : null;
    if (playground) {
        state.playgroundYarnControl = _acquireNekoIdleCat1PlaygroundYarnControl(button, state);
        if (!state.playgroundYarnControl) {
            state.active = false;
            state.presentationOnTerminal = null;
            return false;
        }
    }
    const playSrc = typeof _resolveNekoCatMoodAsset === 'function'
        ? _resolveNekoCatMoodAsset(avatarBaseState.playAssetUrl, 'cat1', 'play_yarn') : avatarBaseState.playAssetUrl;
    state.assetUrl = playSrc;
    const run = isCatMindRun
        ? _beginNekoCatMindStateAction(state, _NEKO_CAT_MIND_ACTION_IDS.CAT1_PLAY_YARN, _NEKO_IDLE_TIER_CAT1, {
            source: catMindRunOptions.source, requestId: catMindRunOptions.requestId
        })
        : null;
    const token = state.token;
    const ownsPlayback = () => state.active && state.token === token && button.__nekoIdleCat1PlayActionState === state;
    const canContinuePlayback = () => {
        if (!ownsPlayback()) return false;
        if (!playground) return true;
        if (_canNekoIdleCat1PlaygroundPlayActionContinue(button, state)) return true;
        _cancelNekoIdleCat1PlayAction(button, { reason: 'playground-play-unavailable', animate: false });
        return false;
    };
    _notifyNekoCatMindRunnerAccepted(catMindRunOptions, run);
    if (playground && !canContinuePlayback()) return true;
    state.releaseFacingRight = journey && typeof journey.facingRight === 'boolean'
        ? journey.facingRight
        : !!(button.classList && button.classList.contains('is-cat1-facing-right'));
    let gifDone = false;

    _setNekoIdleCat1PlayActionClass(button, true);
    const finishIfReady = () => {
        if (!canContinuePlayback()) return;
        if (!gifDone) return;
        _finishNekoIdleCat1PlayAction(button, token);
    };
    const markGifDone = () => {
        gifDone = true;
        finishIfReady();
    };

    const startPlayback = () => {
        if (playground && !canContinuePlayback()) return;
        if (playground) {
            _syncNekoIdleCat1PlaygroundCatGeometry(button);
            _startNekoIdleCat1PlaygroundPhysics(button);
            if (!canContinuePlayback()) return;
        }
        const startedAt = Date.now();
        state.playbackStarted = true;
        _beginNekoCatMindPlaybackActivity(state, playSrc, startedAt);
        if (playground && run) {
            run.startedAt = startedAt;
            state.catMindStartedAt = startedAt;
        }
        const started = _notifyNekoCatMindRunnerStarted(catMindRunOptions, run);
        if (playground) {
            if (!canContinuePlayback()) return;
            if (started === false) {
                _cancelNekoIdleCat1PlayAction(button, { reason: 'playground-play-start-rejected', animate: false });
                return;
            }
        } else {
            _setNekoIdleCat1PlayYarnHidden(state, true);
            _setNekoIdleReturnArtSource(art, playSrc, _NEKO_IDLE_TIER_CAT1, { animate: false });
            _syncNekoIdleCat1CompactMirrorReaction(button, container, playSrc, 'cat1-play-action');
        }
        _getNekoIdleAnimationDurationMs(playSrc).then((durationMs?: any) => {
            if (!canContinuePlayback()) return;
            const latestState = button.__nekoIdleCat1PlayActionState;
            latestState.playbackActivity.durationMs = durationMs;
            const elapsedMs = Math.max(0, Date.now() - startedAt);
            const delayMs = Math.max(0, (Number(durationMs) || 0) - elapsedMs);
            latestState.timer = setTimeout(markGifDone, delayMs);
        });
        _playNekoIdleSound(state, _getNekoCatVoiceUrl('cat1.play_yarn'), _NEKO_IDLE_CAT1_PLAY_SOUND_VOLUME);
        finishIfReady();
    };
    if (playground) {
        if (!canContinuePlayback()) return true;
        _setNekoIdleCat1ActionArtForPlayback(art, playSrc, state, {
            animate: false,
            canContinue: canContinuePlayback,
            onReady: startPlayback,
            onError: () => _cancelNekoIdleCat1PlayAction(button, { reason: 'playground-play-art-failed', animate: false })
        });
    } else {
        startPlayback();
    }
    return true;
}


export function _takeNekoIdleThoughtBubblePop(button?: any) {
    const pop = button.__nekoIdleThoughtBubblePop;
    button.__nekoIdleThoughtBubblePop = null;
    return pop;
}


export function _clearNekoIdleThoughtBubble(button?: any) {
    if (!button) return;
    _takeNekoIdleThoughtBubblePop(button)?.cancelFade?.();
    if (button.__nekoIdleThoughtBubbleTimer) {
        clearTimeout(button.__nekoIdleThoughtBubbleTimer);
        button.__nekoIdleThoughtBubbleTimer = 0;
    }
    button.__nekoIdleThoughtBubbleTimerToken = (button.__nekoIdleThoughtBubbleTimerToken || 0) + 1;
    button.__nekoIdleThoughtBubbleTier = '';
    button.__nekoIdleThoughtBubbleDebugKey = '';
    button.__nekoIdleThoughtBubbleAudio = null;
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS);
    _setNekoIdleThoughtBubbleFocusable(button, false);
}


export function _getNekoIdleAudioRemainingMs(audio?: any) {
    if (!audio) return 0;
    const durationMs = Number(audio.duration) * 1000;
    if (!Number.isFinite(durationMs) || durationMs <= 0) return 0;
    const currentMs = Math.max(0, Number(audio.currentTime) * 1000 || 0);
    return Math.max(0, Math.round(durationMs - currentMs));
}


export function _getNekoIdleThoughtBubbleVisibleMs(bubbleConfig?: any, audio?: any) {
    if (!bubbleConfig || !bubbleConfig.sleeping) {
        return Math.max(0, Number(bubbleConfig && bubbleConfig.visibleMs) || _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS);
    }
    if (audio) return _getNekoIdleAudioRemainingMs(audio) || _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS;
    return _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_FALLBACK_VISIBLE_MS;
}


export function _scheduleNekoIdleThoughtBubbleHide(button?: any, token?: any, visibleMs?: any) {
    if (!button || button.__nekoIdleThoughtBubbleTimerToken !== token) return;
    const normalizedVisibleMs = Number(visibleMs);
    if (!Number.isFinite(normalizedVisibleMs) || normalizedVisibleMs <= 0) return;
    if (button.__nekoIdleThoughtBubbleTimer) {
        clearTimeout(button.__nekoIdleThoughtBubbleTimer);
    }
    button.__nekoIdleThoughtBubbleTimer = window.setTimeout(() => {
        _hideNekoIdleThoughtBubble(button, token);
    }, normalizedVisibleMs);
}


export function _hideNekoIdleThoughtBubble(button?: any, token?: any) {
    if (!button) return;
    if (token != null && button.__nekoIdleThoughtBubbleTimerToken !== token) return;
    if (button.__nekoIdleThoughtBubbleTimer) {
        clearTimeout(button.__nekoIdleThoughtBubbleTimer);
        button.__nekoIdleThoughtBubbleTimer = 0;
    }
    button.__nekoIdleThoughtBubbleTier = '';
    button.__nekoIdleThoughtBubbleAudio = null;
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);
    _setNekoIdleThoughtBubbleFocusable(button, false);
    const pop = button.__nekoIdleThoughtBubblePop;
    if (pop) _finishNekoIdleThoughtBubblePop(button, pop);
}


export function _restartNekoIdleThoughtBubbleArt(button?: any, tier?: any) {
    if (!button) {
        return {
            assetUrl: _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL,
            visibleMs: _NEKO_IDLE_THOUGHT_BUBBLE_VISIBLE_MS,
            sleeping: false
        };
    }
    _takeNekoIdleThoughtBubblePop(button)?.cancelFade?.();
    const bubbleConfig = _pickNekoIdleThoughtBubbleBgAsset(tier);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);
    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS);
    _setNekoIdleThoughtBubbleFocusable(button, false);
    button.classList.toggle(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS, !!bubbleConfig.sleeping);
    // cache-bust 用有界的 1/2 交替：相邻两次 URL 不同足以让浏览器重载、重启 GIF 动画从头播，
    // 同时把唯一 URL 总数钉死在每个 asset 最多 2 个。此前用单调递增 token（…?restart=N，N 永增）
    // 会让每次待机气泡的图都是全新 URL，Chromium 按 URL 缓存解码位图（~2MB/张，mapped 共享内存、
    // 不计入进程私有提交），猫咪待机数日后累积到 10G+ committed —— 「挂机久了已提交内存暴涨」的根因。
    button.__nekoIdleThoughtBubbleRestartToken = ((button.__nekoIdleThoughtBubbleRestartToken || 0) % 2) + 1;
    const bg = button.querySelector('.neko-idle-thought-bubble-bg');
    if (bg) {
        bg.src = _getNekoIdleThoughtBubbleBgAssetUrl(bubbleConfig.assetUrl, button.__nekoIdleThoughtBubbleRestartToken);
    }
    const item = button.querySelector('.neko-idle-thought-bubble-item');
    if (item) {
        const itemAssetUrl = _pickNekoIdleThoughtBubbleItemAssetUrl(button.__nekoIdleThoughtBubbleItemAssetUrl);
        button.__nekoIdleThoughtBubbleItemAssetUrl = itemAssetUrl;
        item.src = _getNekoIdleThoughtBubbleItemAssetUrl(itemAssetUrl);
    }
    try {
        void button.offsetWidth;
    } catch (_: any) {}
    return bubbleConfig;
}


export function _dispatchNekoIdleThoughtBubblePop(button?: any, detail: any = {}) {
    if (!button || typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    window.dispatchEvent(new CustomEvent('neko:thought-bubble-pop', {
        detail: {
            button,
            container,
            tier: _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')),
            previousTier: button.__nekoIdleThoughtBubbleTier || '',
            source: detail.source || 'click',
            originalEvent: detail.originalEvent || null
        }
    }));
}


export function _popNekoIdleThoughtBubble(button?: any, detail: any = {}) {
    if (!button || !button.classList.contains(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS)) return false;
    if (button.classList.contains(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS)) return false;
    _preloadNekoIdleThoughtBubblePopAsset();

    if (button.__nekoIdleThoughtBubbleTimer) {
        clearTimeout(button.__nekoIdleThoughtBubbleTimer);
        button.__nekoIdleThoughtBubbleTimer = 0;
    }
    const audio = button.__nekoIdleThoughtBubbleAudio;
    const tier = button.__nekoIdleThoughtBubbleTier;
    const soundState = tier === _NEKO_IDLE_TIER_CAT1 ? _nekoIdleCat1AmbientSoundState : _nekoIdleSleepSoundState;
    const itemAssetUrl = tier === _NEKO_IDLE_TIER_CAT1 &&
        !button.classList.contains(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS)
        ? button.__nekoIdleThoughtBubbleItemAssetUrl : '';
    button.__nekoIdleThoughtBubbleAudio = null;
    button.__nekoIdleThoughtBubbleTimerToken = (button.__nekoIdleThoughtBubbleTimerToken || 0) + 1;
    // cache-bust 用有界的 1/2 交替：相邻两次 URL 不同足以让浏览器重载、重启 GIF 动画从头播，
    // 同时把唯一 URL 总数钉死在每个 asset 最多 2 个。此前用单调递增 token（…?restart=N，N 永增）
    // 会让每次待机气泡的图都是全新 URL，Chromium 按 URL 缓存解码位图（~2MB/张，mapped 共享内存、
    // 不计入进程私有提交），猫咪待机数日后累积到 10G+ committed —— 「挂机久了已提交内存暴涨」的根因。
    button.__nekoIdleThoughtBubbleRestartToken = ((button.__nekoIdleThoughtBubbleRestartToken || 0) % 2) + 1;
    const timerToken = button.__nekoIdleThoughtBubbleTimerToken;

    button.classList.remove(_NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS);
    button.classList.add(_NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS);
    _setNekoIdleThoughtBubbleFocusable(button, false);
    const bg = button.querySelector('.neko-idle-thought-bubble-bg');
    if (bg) {
        bg.src = _getNekoIdleThoughtBubbleBgAssetUrl(
            _NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL,
            button.__nekoIdleThoughtBubbleRestartToken
        );
    }
    if (audio && audio === soundState.audio) {
        const remainingMs = _getNekoIdleAudioRemainingMs(audio) || _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS;
        const fadeMs = Math.min(remainingMs, _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS);
        button.__nekoIdleThoughtBubblePop = {
            tier, itemAssetUrl, audio, soundState, runId: soundState.catMindRunId,
            cancelFade: _fadeOutNekoIdleSoundAudio(soundState, fadeMs, { stopAtEnd: false })
        };
    }
    _dispatchNekoIdleThoughtBubblePop(button, detail);
    _scheduleNekoIdleThoughtBubbleHide(button, timerToken, _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS);
    return true;
}


export function _finishNekoIdleThoughtBubblePop(button?: any, pop?: any) {
    const { tier, audio, soundState, runId, itemAssetUrl } = pop;
    const ownsSound = soundState.audio === audio && soundState.catMindRunId === runId;
    if (ownsSound) {
        audio.volume = 0;
        const options: any = { reason: 'thought-bubble-pop', poppingAudio: audio };
        if (tier === _NEKO_IDLE_TIER_CAT1) {
            _stopNekoIdleCat1AmbientSoundAudio(options);
        } else {
            _stopNekoIdleSleepSoundAudio(options);
        }
    } else {
        pop.cancelFade?.();
    }
    if (button.__nekoIdleThoughtBubblePop !== pop) return;
    _takeNekoIdleThoughtBubblePop(button);
    if (!ownsSound && !audio.ended) return;
    if (itemAssetUrl) {
        _playNekoIdleCat1ThoughtBubbleFollowUp(button, itemAssetUrl);
    }
}


export function _playNekoIdleCat1ThoughtBubbleFollowUp(button?: any, itemAssetUrl?: any) {
    if (_findNekoIdleCat1PresentationButton() !== button ||
        _isNekoCatMindCat1PositionBusy(button)) return;

    if (itemAssetUrl === _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL) {
        _playNekoIdleCat1EatAction(button);
    } else if (itemAssetUrl === _NEKO_IDLE_THOUGHT_BUBBLE_TOY_MOUSE_URL) {
        _playNekoIdleCat1VisualAction(button, 'mouse');
    } else if (itemAssetUrl === _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL) {
        _playNekoIdleCat1VisualAction(button, Math.random() < 0.5 ? 'catnip1' : 'catnip2');
    }
}


export function _handleNekoIdleThoughtBubbleClick(button?: any, event?: any) {
    if (event) {
        event.preventDefault();
        event.stopPropagation();
    }
    const now = Date.now();
    if (button && now - (Number(button.__nekoIdleThoughtBubbleClickHandledAt) || 0) < 800) {
        return;
    }
    if (button) {
        button.__nekoIdleThoughtBubbleClickHandledAt = now;
    }
    return _popNekoIdleThoughtBubble(button, {
        source: event && event.type === 'keydown' ? 'keyboard' : 'click',
        originalEvent: event || null
    });
}


export function _showNekoIdleThoughtBubbleForSound(tier?: any, audio: any = null) {
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    if (normalizedTier === _NEKO_IDLE_TIER_NONE) return;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== normalizedTier) return;
        const container = _getNekoIdleReturnContainerFromButton(button);
        if (!container || container.style.display === 'none') return;
        if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'thought-bubble', { allowPending: true })) return;
        const bubbleConfig = _restartNekoIdleThoughtBubbleArt(button, normalizedTier);
        _preloadNekoIdleThoughtBubblePopAsset();
        button.classList.add(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS);
        _setNekoIdleThoughtBubbleFocusable(button, true);
        button.__nekoIdleThoughtBubbleTier = normalizedTier;
        if (button.__nekoIdleThoughtBubbleTimer) {
            clearTimeout(button.__nekoIdleThoughtBubbleTimer);
        }
        button.__nekoIdleThoughtBubbleTimerToken = (button.__nekoIdleThoughtBubbleTimerToken || 0) + 1;
        const timerToken = button.__nekoIdleThoughtBubbleTimerToken;
        const visibleMs = _getNekoIdleThoughtBubbleVisibleMs(bubbleConfig, audio);
        button.__nekoIdleThoughtBubbleAudio = audio;
        _scheduleNekoIdleThoughtBubbleHide(button, timerToken, visibleMs);
        if (bubbleConfig.sleeping && audio && typeof audio.addEventListener === 'function') {
            audio.addEventListener('loadedmetadata', () => {
                if (button.__nekoIdleThoughtBubbleAudio === audio) {
                    _scheduleNekoIdleThoughtBubbleHide(
                        button,
                        timerToken,
                        _getNekoIdleThoughtBubbleVisibleMs(bubbleConfig, audio)
                    );
                }
            }, { once: true });
            audio.addEventListener('ended', () => {
                if (button.__nekoIdleThoughtBubbleAudio === audio) {
                    _hideNekoIdleThoughtBubble(button, timerToken);
                }
            }, { once: true });
            audio.addEventListener('error', () => {
                if (button.__nekoIdleThoughtBubbleAudio === audio) {
                    _hideNekoIdleThoughtBubble(button, timerToken);
                }
            }, { once: true });
        }
    });
}


export function _clearNekoIdleSleepSoundTimer() {
    if (_nekoIdleSleepSoundState.timer) {
        clearTimeout(_nekoIdleSleepSoundState.timer);
        _nekoIdleSleepSoundState.timer = 0;
    }
}


export function _stopNekoIdleSleepSoundAudio(options: any = {}) {
    const reason = options.reason || 'sleep-feedback-audio-stopped';
    const tier = _nekoIdleSleepSoundState.catMindTier || _nekoIdleSleepSoundState.tier;
    _stopNekoIdleSoundAudio(_nekoIdleSleepSoundState);
    _clearNekoIdleThoughtBubbleForTier(tier, options.poppingAudio);
    _reportNekoCatMindStateActionResult(_nekoIdleSleepSoundState, _getNekoCatMindCancelResult(reason, ''), { reason, tier });
}


export function _stopNekoIdleSleepSound(options: any = {}) {
    const reason = options.reason || 'sleep-feedback-stopped';
    _nekoIdleSleepSoundState.tier = _NEKO_IDLE_TIER_NONE;
    _nekoIdleSleepSoundState.token += 1;
    _stopNekoIdleSleepSoundAudio({ reason });
}


export function _playNekoIdleSleepSound(tier?: any, token?: any, ..._extraArgs: any[]) {
    const catMindRunOptions = arguments[2] || {};
    const config = _getNekoIdleSleepSoundConfig(tier);
    if (!config || token !== _nekoIdleSleepSoundState.token || _nekoIdleSleepSoundState.tier !== tier) {
        return false;
    }
    if (_isAnyNekoIdleCat1PlaygroundDropActive('idle-feedback')) return false;

    const actionId = tier === _NEKO_IDLE_TIER_CAT3
        ? _NEKO_CAT_MIND_ACTION_IDS.CAT3_SLEEP_FEEDBACK
        : _NEKO_CAT_MIND_ACTION_IDS.CAT2_NAP_FEEDBACK;
    if (!_isNekoCatActionResourceAvailable(actionId)) return false;

    const playgroundRun = _isAnyNekoIdleCat1PlaygroundDropActive();
    const run = _beginNekoCatMindStateAction(_nekoIdleSleepSoundState, actionId, tier, {
        source: catMindRunOptions.source || 'sleep-feedback-runner', requestId: catMindRunOptions.requestId
    });
    _notifyNekoCatMindRunnerAccepted(catMindRunOptions, run);

    const sleepSlot = tier === _NEKO_IDLE_TIER_CAT3 ? 'cat3.sleep' : 'cat2.sleep';
    if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleSleepSoundState, run) ||
        token !== _nekoIdleSleepSoundState.token || _nekoIdleSleepSoundState.tier !== tier) return false;
    if (_isAnyNekoIdleCat1PlaygroundDropActive('idle-feedback')) {
        _stopNekoIdleSleepSound({ reason: 'playground-unstable' });
        return false;
    }
    const audio = _playNekoIdleSound(
        _nekoIdleSleepSoundState,
        _getNekoCatVoiceUrl(sleepSlot),
        config.volume
    );
    if (!audio) {
        _reportNekoCatMindStateActionRunResult(_nekoIdleSleepSoundState, run, null, _NEKO_CAT_MIND_ACTION_RESULTS.FAILED, { reason: 'audio_not_started' });
        return false;
    }
    audio.addEventListener('ended', () => {
        if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleSleepSoundState, run, audio)) return;
        _clearNekoIdleThoughtBubbleForTier(tier, audio);
        _reportNekoCatMindStateActionRunResult(_nekoIdleSleepSoundState, run, audio, _NEKO_CAT_MIND_ACTION_RESULTS.DONE, { reason: 'audio_ended' });
    }, { once: true });
    audio.addEventListener('error', () => {
        if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleSleepSoundState, run, audio)) return;
        _clearNekoIdleThoughtBubbleForTier(tier);
        _reportNekoCatMindStateActionRunResult(_nekoIdleSleepSoundState, run, audio, _NEKO_CAT_MIND_ACTION_RESULTS.FAILED, { reason: 'audio_error' });
    }, { once: true });
    _runAfterNekoIdleSoundStarted(_nekoIdleSleepSoundState, audio, () => {
        if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleSleepSoundState, run, audio)) return;
        if (token !== _nekoIdleSleepSoundState.token || _nekoIdleSleepSoundState.tier !== tier) return;
        if (_isAnyNekoIdleCat1PlaygroundDropActive('idle-feedback')) {
            _stopNekoIdleSleepSound({ reason: 'playground-unstable' });
            return;
        }
        const started = _notifyNekoCatMindRunnerStarted(catMindRunOptions, run);
        if (_nekoIdleSleepSoundState.audio !== audio ||
            !_isNekoCatMindStateActionRunCurrent(_nekoIdleSleepSoundState, run, audio)) return;
        if (playgroundRun && started === false) {
            _stopNekoIdleSleepSoundAudio({ reason: 'playground-sleep-start-rejected' });
            return;
        }
        _showNekoIdleThoughtBubbleForSound(tier, audio);
    });
    return true;
}


export function _syncNekoIdleSleepSoundForTier(tier?: any) {
    if (!isNekoIdleCatAudioEnabled()) {
        _stopNekoIdleSleepSound({ reason: 'audio-disabled' });
        return;
    }

    if (_isAnyNekoIdleCat1PlaygroundDropActive('idle-feedback', { allowPending: true })) {
        if (_nekoIdleSleepSoundState.tier !== _NEKO_IDLE_TIER_NONE ||
            _nekoIdleSleepSoundState.audio || _nekoIdleSleepSoundState.catMindActionId) {
            _stopNekoIdleSleepSound({ reason: 'playground-unstable' });
        }
        return;
    }

    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    const config = _getNekoIdleSleepSoundConfig(normalizedTier);
    if (!config) {
        _stopNekoIdleSleepSound({ reason: 'tier-change' });
        return;
    }

    if (_nekoIdleSleepSoundState.tier === normalizedTier) return;

    _nekoIdleSleepSoundState.tier = normalizedTier;
    _nekoIdleSleepSoundState.token += 1;
    _stopNekoIdleSleepSoundAudio({ reason: 'tier-change' });
}


export function _clearNekoIdleCat1AmbientSoundTimer() {
    if (_nekoIdleCat1AmbientSoundState.timer) {
        clearTimeout(_nekoIdleCat1AmbientSoundState.timer);
        _nekoIdleCat1AmbientSoundState.timer = 0;
    }
}


export function _stopNekoIdleCat1AmbientSoundAudio(options: any = {}) {
    const reason = options.reason || 'cat1-social-ping-audio-stopped';
    _stopNekoIdleSoundAudio(_nekoIdleCat1AmbientSoundState);
    _clearNekoIdleThoughtBubbleForTier(_NEKO_IDLE_TIER_CAT1, options.poppingAudio);
    _reportNekoCatMindStateActionResult(_nekoIdleCat1AmbientSoundState, _getNekoCatMindCancelResult(reason, ''), {
        reason, tier: _NEKO_IDLE_TIER_CAT1
    });
}


export function _pickNekoIdleCat1AmbientSoundUrl() {
    return _getNekoCatVoiceUrl('cat1.ambient');
}


export function _playNekoIdleCat1AmbientSound(token?: any, ..._extraArgs: any[]) {
    const catMindRunOptions = arguments[1] || {};
    if (!_nekoIdleCat1AmbientSoundState.active ||
        token !== _nekoIdleCat1AmbientSoundState.token ||
        _isAnyNekoIdleCat1IndependentActionActive('idle-feedback') ||
        _isAnyNekoIdleReturnDragActionActive()) {
        return false;
    }

    if (!_isNekoCatActionResourceAvailable(_NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING)) return false;

    const playgroundRun = _isAnyNekoIdleCat1PlaygroundDropActive();
    const run = _beginNekoCatMindStateAction(_nekoIdleCat1AmbientSoundState, _NEKO_CAT_MIND_ACTION_IDS.CAT1_SOCIAL_PING, _NEKO_IDLE_TIER_CAT1, {
        source: catMindRunOptions.source || 'cat1-social-ping-runner', requestId: catMindRunOptions.requestId
    });
    _notifyNekoCatMindRunnerAccepted(catMindRunOptions, run);

    if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleCat1AmbientSoundState, run) ||
        !_nekoIdleCat1AmbientSoundState.active || token !== _nekoIdleCat1AmbientSoundState.token) return false;
    if (_isAnyNekoIdleCat1IndependentActionActive('idle-feedback') ||
        _isAnyNekoIdleReturnDragActionActive()) {
        _stopNekoIdleCat1AmbientSound({ reason: 'idle-feedback-unavailable' });
        return false;
    }
    const audio = _playNekoIdleSound(
        _nekoIdleCat1AmbientSoundState,
        _pickNekoIdleCat1AmbientSoundUrl(),
        _NEKO_IDLE_CAT1_AMBIENT_SOUND_VOLUME
    );
    if (!audio) {
        _reportNekoCatMindStateActionRunResult(_nekoIdleCat1AmbientSoundState, run, null, _NEKO_CAT_MIND_ACTION_RESULTS.FAILED, { reason: 'audio_not_started' });
        return false;
    }
    audio.addEventListener('ended', () => {
        if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleCat1AmbientSoundState, run, audio)) return;
        _clearNekoIdleThoughtBubbleForTier(_NEKO_IDLE_TIER_CAT1, audio);
        _reportNekoCatMindStateActionRunResult(_nekoIdleCat1AmbientSoundState, run, audio, _NEKO_CAT_MIND_ACTION_RESULTS.DONE, { reason: 'audio_ended' });
    }, { once: true });
    audio.addEventListener('error', () => {
        if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleCat1AmbientSoundState, run, audio)) return;
        _clearNekoIdleThoughtBubbleForTier(_NEKO_IDLE_TIER_CAT1);
        _reportNekoCatMindStateActionRunResult(_nekoIdleCat1AmbientSoundState, run, audio, _NEKO_CAT_MIND_ACTION_RESULTS.FAILED, { reason: 'audio_error' });
    }, { once: true });
    _runAfterNekoIdleSoundStarted(_nekoIdleCat1AmbientSoundState, audio, () => {
        if (!_isNekoCatMindStateActionRunCurrent(_nekoIdleCat1AmbientSoundState, run, audio)) return;
        if (_isAnyNekoIdleCat1PlaygroundDropActive('idle-feedback')) {
            _stopNekoIdleCat1AmbientSound({ reason: 'playground-unstable' });
            return;
        }
        if (!_nekoIdleCat1AmbientSoundState.active ||
            token !== _nekoIdleCat1AmbientSoundState.token ||
            _isAnyNekoIdleCat1IndependentActionActive('idle-feedback', { allowPending: true }) ||
            _isAnyNekoIdleReturnDragActionActive()) {
            return;
        }
        const started = _notifyNekoCatMindRunnerStarted(catMindRunOptions, run);
        if (_nekoIdleCat1AmbientSoundState.audio !== audio ||
            !_isNekoCatMindStateActionRunCurrent(_nekoIdleCat1AmbientSoundState, run, audio)) return;
        if (playgroundRun && started === false) {
            _stopNekoIdleCat1AmbientSoundAudio({ reason: 'playground-ambient-start-rejected' });
            return;
        }
        _showNekoIdleThoughtBubbleForSound(_NEKO_IDLE_TIER_CAT1, audio);
        _playNekoIdleCat1SoundReaction();
    });
    return true;
}


export function _stopNekoIdleCat1AmbientSound(options: any = {}) {
    const reason = options.reason || 'cat1-social-ping-stopped';
    _nekoIdleCat1AmbientSoundState.active = false;
    _nekoIdleCat1AmbientSoundState.token += 1;
    _stopNekoIdleCat1AmbientSoundAudio({ reason });
}


export function _syncNekoIdleCat1AmbientSoundForTier(tier?: any) {
    if (!isNekoIdleCatAudioEnabled()) {
        _stopNekoIdleCat1AmbientSound({ reason: 'audio-disabled' });
        return;
    }

    if (_isAnyNekoIdleCat1PlaygroundDropActive('idle-feedback', { allowPending: true })) {
        if (_nekoIdleCat1AmbientSoundState.active || _nekoIdleCat1AmbientSoundState.audio ||
            _nekoIdleCat1AmbientSoundState.catMindActionId) {
            _stopNekoIdleCat1AmbientSound({ reason: 'playground-unstable' });
        }
        return;
    }

    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    if (normalizedTier !== _NEKO_IDLE_TIER_CAT1 || _isAnyNekoIdleReturnDragActionActive()) {
        _stopNekoIdleCat1AmbientSound({ reason: normalizedTier !== _NEKO_IDLE_TIER_CAT1 ? 'tier-change' : 'return-ball-drag-active' });
        return;
    }

    if (_nekoIdleCat1AmbientSoundState.active) return;

    _nekoIdleCat1AmbientSoundState.active = true;
    _nekoIdleCat1AmbientSoundState.token += 1;
    _stopNekoIdleCat1AmbientSoundAudio({ reason: 'cat1-social-ping-rescheduled' });
}


export function _syncNekoIdleCat1PlaygroundStationaryActions(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active) return;
    const token = state.token;
    const reason = state.draggingBodyId === 'cat' ? 'return-ball-drag-active'
        : state.released ? state.releaseReason : 'playground-unstable';
    const options: any = { allowPending: true, allowOwnedActionTransition: true };
    const actions: Array<[string, (button?: any) => any, (button?: any, options?: any) => any]> = [
        ['eat', _isNekoIdleCat1EatActionActive, _cancelNekoIdleCat1EatAction],
        ['stretch', _isNekoIdleCat1StretchActionActive, _cancelNekoIdleCat1StretchAction],
        ['visual-actions', _isNekoIdleCat1VisualActionActive, _cancelNekoIdleCat1VisualAction],
        ['play', _isNekoIdleCat1PlayActionActive, _cancelNekoIdleCat1PlayAction]
    ];
    for (const [capability, isActive, cancel] of actions) {
        if (state.token !== token || button.__nekoIdleCat1PlaygroundDropState !== state) return;
        if (!isActive(button)) continue;
        if (!state.released && !_isNekoIdleCat1PlaygroundEntryOrDropActive(button, capability, options) &&
            (capability !== 'play' || _canNekoIdleCat1PlaygroundPlayActionContinue(button, button.__nekoIdleCat1PlayActionState))) continue;
        cancel(button, { restoreArt: !state.released, animate: false, reason });
    }
}


export function _syncNekoIdleCat1PlaygroundBasicPresentation(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active) return;
    const token = state.token;
    _syncNekoIdleCat1PlaygroundJourney(button);
    if (!state.active || state.token !== token || button.__nekoIdleCat1PlaygroundDropState !== state) return;
    _syncNekoIdleCat1PlaygroundSmallMove(button);
    if (!state.active || state.token !== token || button.__nekoIdleCat1PlaygroundDropState !== state) return;
    _syncNekoIdleCat1PlaygroundStationaryActions(button);
    if (!state.active || state.token !== token || button.__nekoIdleCat1PlaygroundDropState !== state) return;
    const art = button.querySelector('.neko-idle-return-art');
    if (!state.released && art && art.__nekoIdleHoverSrc) {
        _syncNekoIdleReturnCurrentArt(button);
    }
    const options: any = { allowPending: true };
    const audioEnabled = isNekoIdleCatAudioEnabled();
    const hoverBlocked = state.released ||
        _isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'hover', {
            allowPending: true, allowOwnedHoverTransition: true
        });
    const feedbackBlocked = state.released || !audioEnabled ||
        _isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'idle-feedback', options);
    const bubbleBlocked = state.released || !audioEnabled ||
        _isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'thought-bubble', options);
    if (hoverBlocked && art && art.__nekoIdleHoverSrc) {
        _clearNekoIdleHoverPlayback(art);
        if (!state.released) _syncNekoIdleReturnCurrentArt(button);
    }
    if (feedbackBlocked) {
        const reason = state.draggingBodyId === 'cat' ? 'return-ball-drag-active'
            : state.released ? state.releaseReason : 'playground-unstable';
        if (_nekoIdleCat1AmbientSoundState.active || _nekoIdleCat1AmbientSoundState.audio ||
            _nekoIdleCat1AmbientSoundState.catMindActionId) {
            _stopNekoIdleCat1AmbientSound({ reason });
        }
        if (_nekoIdleSleepSoundState.tier !== _NEKO_IDLE_TIER_NONE ||
            _nekoIdleSleepSoundState.audio || _nekoIdleSleepSoundState.catMindActionId) {
            _stopNekoIdleSleepSound({ reason });
        }
    } else {
        const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
        if (tier === _NEKO_IDLE_TIER_CAT2 || tier === _NEKO_IDLE_TIER_CAT3 ||
            _nekoIdleSleepSoundState.tier !== _NEKO_IDLE_TIER_NONE ||
            _nekoIdleSleepSoundState.audio || _nekoIdleSleepSoundState.catMindActionId) {
            _syncNekoIdleSleepSoundForTier(tier);
        }
        if (tier === _NEKO_IDLE_TIER_CAT1 || _nekoIdleCat1AmbientSoundState.active ||
            _nekoIdleCat1AmbientSoundState.audio || _nekoIdleCat1AmbientSoundState.catMindActionId) {
            _syncNekoIdleCat1AmbientSoundForTier(tier);
        }
    }
    if (bubbleBlocked && (button.__nekoIdleThoughtBubbleTier || button.__nekoIdleThoughtBubblePop ||
        button.classList.contains(_NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS))) {
        _clearNekoIdleThoughtBubble(button);
    }
}


export function _playNekoIdleCat1DragSound(tier?: any, options: any = {}) {
    if (_normalizeNekoIdleReturnTier(tier) !== _NEKO_IDLE_TIER_CAT1) return;
    _stopNekoIdleCat1AmbientSound({ reason: options.reason || 'return-ball-drag-active' });
    _stopNekoIdleSoundAudio(_nekoIdleCat1RapidDragSoundState);
    _playNekoIdleSound(
        _nekoIdleCat1DragSoundState,
        _getNekoCatVoiceUrl('cat1.drag'),
        _NEKO_IDLE_CAT1_DRAG_SOUND_VOLUME
    );
}


export function _playNekoIdleCat1RapidDragSound(tier?: any, options: any = {}) {
    if (_normalizeNekoIdleReturnTier(tier) !== _NEKO_IDLE_TIER_CAT1) return;
    _stopNekoIdleCat1AmbientSound({ reason: options.reason || 'return-ball-drag-active' });
    _stopNekoIdleSoundAudio(_nekoIdleCat1DragSoundState);
    _playNekoIdleSound(
        _nekoIdleCat1RapidDragSoundState,
        _getNekoCatVoiceUrl('cat1.rapid_drag'),
        _NEKO_IDLE_CAT1_DRAG_SOUND_VOLUME
    );
}


export function _fadeOutNekoIdleCat1DragSound() {
    _fadeOutNekoIdleSoundAudio(_nekoIdleCat1DragSoundState, _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS);
    _fadeOutNekoIdleSoundAudio(_nekoIdleCat1RapidDragSoundState, _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS);
}


export function _stopNekoGoodbyeIdleBallCatSounds() {
    _syncNekoIdleSleepSoundForTier(_NEKO_IDLE_TIER_NONE);
    _stopNekoIdleCat1AmbientSound();
    _stopNekoIdleSoundAudio(_nekoIdleCat1DragSoundState);
    _stopNekoIdleSoundAudio(_nekoIdleCat1RapidDragSoundState);
}


export function _syncNekoIdleCat1CompactMirrorReaction(button?: any, container?: any, assetUrl?: any, reason?: any, artLayout: any = '') {
    const state = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey);
    if (!state ||
        !container ||
        !container.__nekoIdleCat1CompactMirrorActive ||
        state.targetKind !== _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) {
        return;
    }

    const surfaceRect = _getNekoIdleChatCompactSurfaceRect();
    if (!surfaceRect) return;
    _setNekoIdleCat1CompactMirrorActive(button, container, true, {
        reason: reason || 'cat1-sound-reaction',
        surfaceRect: surfaceRect,
        target: {
            anchorRatio: state.compactFollowAnchorRatio
        },
        assetUrl: assetUrl,
        artLayout: artLayout
    });
}


export function _playNekoIdleCat1SoundReaction() {
    _forEachNekoIdleReturnButton((button?: any) => {
        if (_normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier')) !== _NEKO_IDLE_TIER_CAT1) return;
        if (_isNekoIdleReturnDragActionActive(button)) return;
        const container = _getNekoIdleReturnContainerFromButton(button);
        if (!container || container.style.display === 'none') return;
        const state = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
        if (!state || state.targetKind !== _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE) return;
        const art = button.querySelector('.neko-idle-return-art');
        if (!art) return;

        _playNekoIdleHoverArt(art, _NEKO_IDLE_TIER_CAT1);
        const reactionSrc = art.__nekoIdleHoverSrc;
        if (!reactionSrc) return;
        const reactionStartedAt = Math.max(0, Number(art.__nekoIdleHoverStartedAt) || Date.now());
        const hoverToken = art.__nekoIdleHoverToken || 0;
        const mirrorToken = (art.__nekoIdleCat1CompactMirrorReactionToken || 0) + 1;
        art.__nekoIdleCat1CompactMirrorReactionToken = mirrorToken;
        _finishNekoIdleHoverArtAfterPlayback(art, _NEKO_IDLE_TIER_CAT1);
        _syncNekoIdleCat1CompactMirrorReaction(button, container, reactionSrc, 'cat1-sound-reaction');

        _getNekoIdleAnimationDurationMs(reactionSrc).then((durationMs?: any) => {
            if ((art.__nekoIdleCat1CompactMirrorReactionToken || 0) !== mirrorToken) return;
            const elapsedMs = Math.max(0, Date.now() - reactionStartedAt);
            const remainingMs = Math.max(0, (Number(durationMs) || 0) - elapsedMs);
            window.setTimeout(() => {
                if ((art.__nekoIdleCat1CompactMirrorReactionToken || 0) !== mirrorToken) return;
                const latestHoverToken = art.__nekoIdleHoverToken || 0;
                const hoverStillPlaying = latestHoverToken === hoverToken;
                const hoverFinishedThisReaction = latestHoverToken === hoverToken + 1 && !art.__nekoIdleHoverSrc;
                if (!hoverStillPlaying && !hoverFinishedThisReaction) return;
                const latestState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
                const latestContainer = _getNekoIdleReturnContainerFromButton(button);
                if (!latestState ||
                    latestState.targetKind !== _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE ||
                    !latestContainer ||
                    !latestContainer.__nekoIdleCat1CompactMirrorActive) {
                    return;
                }
                _syncNekoIdleCat1CompactMirrorReaction(
                    button,
                    latestContainer,
                    _getNekoIdleReturnCurrentArtUrl(button, _NEKO_IDLE_TIER_CAT1),
                    'cat1-sound-reaction-finished'
                );
            }, remainingMs);
        });
    });
}

export function initIdleActionsAndAudio(): void {
    if (typeof window !== 'undefined') {
        const presentationApi: any = {
            requestCat1HissStretch: _requestNekoIdleCat1HissStretchPresentation,
            requestCat1Happy: _requestNekoIdleCat1HappyPresentation,
            requestCat1Touch: _requestNekoIdleCat1TouchPresentation,
            requestCat1Cosplay1: _requestNekoIdleCat1Cosplay1Presentation
        };
        Object.values(_NEKO_IDLE_VISUAL_ACTION_PROFILES).forEach((profile?: any) => {
            if (presentationApi[profile.requestName]) return;
            presentationApi[profile.requestName] = (options: any = {}) => (
                _requestNekoIdleCat1VisualActionPresentation(profile.key, options)
            );
        });
        window.NekoCatIdlePresentation = Object.freeze(presentationApi);
    }
}
