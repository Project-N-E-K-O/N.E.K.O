/** Run independent cat actions, sound reactions and thought bubbles. */

import {
    _getNekoCatAppearanceUrl,
    _getNekoCatVoiceUrl,
    _nekoIdleCat1AmbientSoundState,
    _nekoIdleCat1DragSoundState,
    _nekoIdleCat1RapidDragSoundState,
    _nekoIdleSleepSoundState,
    isNekoIdleCatAudioEnabled,
} from '../floating-controls/cat-resources';
import {
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_CAT_MIND_ACTION_RESULTS,
    _NEKO_IDLE_CAT1_AMBIENT_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_CHAT_HISS_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_DRAG_SOUND_FADE_OUT_MS,
    _NEKO_IDLE_CAT1_DRAG_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_EAT_SOUND_FALLBACK_MS,
    _NEKO_IDLE_CAT1_EAT_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR,
    _NEKO_IDLE_CAT1_PLAY_SOUND_VOLUME,
    _NEKO_IDLE_CAT1_STRETCH_FINAL_HOLD_MS,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_RETURN_TRANSITION_MS,
    _NEKO_IDLE_THOUGHT_BUBBLE_ACTIVE_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_POPPING_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_POP_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_POP_VISIBLE_MS,
    _NEKO_IDLE_THOUGHT_BUBBLE_SLEEPING_CLASS,
    _NEKO_IDLE_THOUGHT_BUBBLE_TOY_MOUSE_URL,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_CAT2,
    _NEKO_IDLE_TIER_CAT3,
    _NEKO_IDLE_TIER_NONE,
} from '../floating-controls/constants';
import { avatarBaseState } from '../floating-controls/state';
import {
    _NEKO_IDLE_VISUAL_ACTION_PROFILES,
    _beginNekoCatMindPlaybackActivity,
    _clearNekoIdleCat1EatActionTimers,
    _clearNekoIdleCat1PlayActionTimers,
    _clearNekoIdleThoughtBubble,
    _dispatchNekoIdleThoughtBubblePop,
    _finishNekoIdleVisualActionTierTransition,
    _getNekoIdleAudioRemainingMs,
    _getNekoIdleCat1ActiveVisualActionProfile,
    _getNekoIdleCat1EatActionState,
    _getNekoIdleCat1PlayActionState,
    _getNekoIdleCat1PlayYarnReleasePayload,
    _getNekoIdleCat1StretchActionState,
    _getNekoIdleCat1VisualActionProfile,
    _getNekoIdleCat1VisualActionState,
    _getNekoIdleThoughtBubbleVisibleMs,
    _getNekoIdleVisualActionInteraction,
    _getNekoIdleVisualActionTerminalTier,
    _getNekoIdleVisualActionTier,
    _isNekoIdleCat1Cosplay1ActionActive,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1HappyActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1TouchActionActive,
    _isNekoIdleCat1VisualActionActive,
    _isNekoIdleDesktopWindowInteractionActionActive,
    _pickNekoIdleCat1EatActionAssetUrl,
    _restartNekoIdleThoughtBubbleArt,
    _scheduleNekoIdleCat1VisualActionSound,
    _setNekoIdleCat1PlayYarnHidden,
    _shouldResumeNekoIdleJourneyAfterActionTakeover,
    _startNekoIdleCat1VisualActionSoundCycle,
    _takeNekoCatMindPlaybackActivity,
    _takeNekoIdleThoughtBubblePop,
} from './actions/action-state';
import {
    _cleanupNekoIdleArtTransition,
    _clearNekoIdleGifPlaybackSource,
    _clearNekoIdleHoverPlayback,
    _getNekoIdleAnimationDurationMs,
    _getNekoIdleReturnCurrentArtUrl,
    _isNekoIdleAnimationRestartUrlForSource,
} from './drag/animation';
import { _setNekoIdleCat1CompactMirrorActive } from './drag/presentation';
import {
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnContainerFromButton,
    _isAnyNekoIdleReturnDragActionActive,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCompactSurfaceDragging,
    _isNekoIdleReturnDragActionActive,
} from './drag/return-controls';
import { _getNekoIdleChatCompactSurfaceRect } from './idle-journey-and-presentation';
import {
    _beginNekoCatMindStateAction,
    _getNekoCatMindCancelResult,
    _isAnyNekoCatMindReturnPending,
    _isAnyNekoIdleReturnDragActionBlocking,
    _isAnyNekoIdleReturnPending,
    _isNekoCatActionResourceAvailable,
    _isNekoCatMindReturnPending,
    _isNekoCatMindStateActionRunCurrent,
    _isNekoCatMindTransitionActive,
    _isNekoIdleReturnDragActionBlocking,
    _notifyNekoCatMindRunnerAccepted,
    _notifyNekoCatMindRunnerStarted,
    _reportNekoCatMindStateActionResult,
    _reportNekoCatMindStateActionRunResult,
} from './interaction/action-events';
import {
    _fadeOutNekoIdleSoundAudio,
    _getNekoIdleCat1StretchAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrlForSlot,
    _getNekoIdleSleepSoundConfig,
    _getNekoIdleThoughtBubbleBgAssetUrl,
    _normalizeNekoIdleReturnTier,
    _playNekoIdleSound,
    _preloadNekoIdleThoughtBubblePopAsset,
    _readNekoIdleSfxGain,
    _resolveNekoCatMoodAsset,
    _runAfterNekoIdleSoundStarted,
    _setNekoIdleThoughtBubbleFocusable,
    _stopNekoIdleSoundAudio,
} from './interaction/assets-and-sound';
import { _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton } from './interaction/question-mark';
import {
    _clearNekoIdleThoughtBubbleForTier,
    _findNekoCatMindVisibleButtonForTier,
    _getNekoCatMindRuntimeGateSnapshot,
    _getNekoCatMindYarnRuntimeGateSnapshot,
    _isAnyNekoIdleCat1IndependentActionActive,
    _isNekoCatMindAudioActionActive,
    _isNekoCatMindButtonContainerVisible,
    _isNekoCatMindCat1PositionBusy,
    _isNekoIdleCat1PositionStateMoving,
} from './interaction/runtime-gates';
import {
    _setNekoIdleCat1ActionArtForPlayback,
    _setNekoIdleReturnArtSource,
    _syncNekoIdleReturnCurrentArt,
} from './journey/appearance';
import {
    _finishNekoIdleHoverArtAfterPlayback,
    _pauseNekoIdleCat1Journey,
    _playNekoIdleHoverArt,
    _resumeNekoIdleCat1Journey,
    _scheduleNekoIdleCat1JourneySync,
    _syncNekoIdleCat1PlaygroundJourney,
    _syncNekoIdleCat1PlaygroundSmallMove,
} from './journey/walk';
import { _syncNekoIdleCat1PlaygroundCatGeometry } from './playground/physics';
import {
    _acquireNekoIdleCat1PlaygroundYarnControl,
    _getNekoIdleCat1PlaygroundYarnTarget,
    _isAnyNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleCat1PlaygroundYarnControlCurrent,
    _releaseNekoIdleCat1PlaygroundYarnControl,
    _startNekoIdleCat1PlaygroundPhysics,
} from './playground/scene';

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
    const sound = isCatMindRun ? window.nekoActions?.capture('ambient') : undefined;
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
        const audio = sound && !sound.allowed() ? null : _playNekoIdleSound(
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

export function _cancelNekoIdleCat1HappyAction(button?: any, options: any = {}) {
    if (_isNekoIdleCat1HappyActionActive(button)) {
        _cancelNekoIdleCat1VisualAction(button, options);
    }
}

export function _playNekoIdleCat1HappyAction(button?: any, options: any = {}) {
    return _playNekoIdleCat1VisualAction(button, 'happy', options);
}

export function _cancelNekoIdleCat1TouchAction(button?: any, options: any = {}) {
    if (_isNekoIdleCat1TouchActionActive(button)) {
        _cancelNekoIdleCat1VisualAction(button, options);
    }
}

export function _playNekoIdleCat1TouchAction(button?: any, options: any = {}) {
    return _playNekoIdleCat1VisualAction(button, 'touch', options);
}

export function _cancelNekoIdleCat1Cosplay1Action(button?: any, options: any = {}) {
    if (_isNekoIdleCat1Cosplay1ActionActive(button)) {
        _cancelNekoIdleCat1VisualAction(button, options);
    }
}

export function _playNekoIdleCat1Cosplay1Action(button?: any, options: any = {}) {
    return _playNekoIdleCat1VisualAction(button, 'cosplay1', options);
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

export function _setNekoIdleCat1PlayActionClass(button?: any, active?: any) {
    if (!button) return;
    const container = _getNekoIdleReturnContainerFromButton(button);
    button.classList.toggle('is-cat1-playing', !!active);
    if (container) {
        container.classList.toggle('is-cat1-playing', !!active);
    }
    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForButton(button);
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
    const sound = isCatMindRun ? window.nekoActions?.capture('ambient') : undefined;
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
        if (!sound || sound.allowed()) {
            _playNekoIdleSound(state, _getNekoCatVoiceUrl('cat1.play_yarn'), _NEKO_IDLE_CAT1_PLAY_SOUND_VOLUME);
        }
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
    const sound = window.nekoActions?.capture('ambient');
    if (sound && !sound.allowed()) return false;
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
    if (sound && !sound.allowed()) {
        _stopNekoIdleSleepSoundAudio({ reason: 'action-invalidated' });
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
        if (sound && !sound.allowed()) {
            _stopNekoIdleSleepSoundAudio({ reason: 'action-invalidated' });
            return;
        }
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
    const sound = window.nekoActions?.capture('ambient');
    if (sound && !sound.allowed()) return false;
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
    if (sound && !sound.allowed()) {
        _stopNekoIdleCat1AmbientSoundAudio({ reason: 'action-invalidated' });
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
        if (sound && !sound.allowed()) {
            _stopNekoIdleCat1AmbientSoundAudio({ reason: 'action-invalidated' });
            return;
        }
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

// Stop only unsolicited audio. Keep the visual runner and the manual
// drag, click and chat feedback channels independent.
function quietAmbientAudio() {
    if (!window.nekoActions) return;
    const reason = 'action-invalidated';
    if (_nekoIdleCat1AmbientSoundState.catMindActionId) _stopNekoIdleCat1AmbientSoundAudio({ reason });
    if (_nekoIdleSleepSoundState.catMindActionId) _stopNekoIdleSleepSoundAudio({ reason });
    _forEachNekoIdleReturnButton((button: any) => {
        for (const state of [button.__nekoIdleCat1EatActionState, button.__nekoIdleCat1PlayActionState]) {
            if (state?.catMindSource === 'cat_mind' && state.audio) _stopNekoIdleSoundAudio(state);
        }
    });
}

export function initIdleActionsAndAudio(): void {
    if (typeof window !== 'undefined') {
        window.addEventListener('neko:action-invalidated', event => {
            if ((event as CustomEvent).detail?.scope !== 'music') quietAmbientAudio();
        });
        window.addEventListener('neko-assistant-speech-start', quietAmbientAudio);
        window.addEventListener('neko-assistant-turn-start', quietAmbientAudio);
        window.addEventListener('neko:volume-changed', event => {
            if ((event as CustomEvent).detail?.channel === 'sfx' && _readNekoIdleSfxGain() <= 0) quietAmbientAudio();
        });
        const recheckAmbientAudio = () => {
            if (window.nekoActions && !window.nekoActions.capture('ambient').allowed()) quietAmbientAudio();
        };
        window.addEventListener('neko:action-scope-changed', recheckAmbientAudio);
        window.addEventListener('neko-music-playback-change', recheckAmbientAudio);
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
