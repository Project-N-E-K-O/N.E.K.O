/** Apply mood, hover and action artwork and keep the current pose synchronized. */

import { _getNekoCatAppearanceUrl } from '../../floating-controls/cat-resources';
import {
    _NEKO_CAT_IDLE_OBSERVATION_TYPES,
    _NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR,
    _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE,
    _NEKO_IDLE_RETURN_TRANSITION_MS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_NONE,
} from '../../floating-controls/constants';
import {
    _getNekoIdleCat1ActiveVisualActionProfile,
    _getNekoIdleVisualActionTier,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
} from '../actions/action-state';
import {
    _buildNekoIdleAnimationRestartUrl,
    _cleanupNekoIdleArtTransition,
    _clearNekoIdleGifPlaybackSource,
    _clearNekoIdleHoverPlayback,
    _getNekoIdleReturnCurrentArtUrl,
    _isNekoIdleAnimationRestartUrlForSource,
} from '../drag/animation';
import {
    _cancelNekoIdleCat1Frame,
    _cancelNekoIdleCat1SyncFrame,
    _cancelNekoIdleReturnPendingWalk,
    _resetNekoIdleCat1WalkFinishResolution,
    _resetNekoIdleCat1WalkSpeed,
    _setNekoIdleCat1Classes,
} from '../drag/presentation';
import {
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnButtonFromContainer,
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleReturnDragActionActive,
    _shouldReduceNekoIdleMotion,
} from '../drag/return-controls';
import {
    _clearNekoIdleCat1PlaygroundJourneyEntry,
    _completeNekoIdleCat1WalkActivity,
    _getNekoIdleCat1PlaygroundJourneyTargetFact,
    _getNekoIdleVisibleElementRect,
} from '../idle-journey-and-presentation';
import {
    _dispatchNekoCatIdleObservationSource,
    _isNekoIdlePresentationTransitionActive,
    _isNekoIdleReturnDragActionBlocking,
    _isNekoIdleReturnPending,
} from '../interaction/action-events';
import {
    _getNekoIdleReturnAssetUrl,
    _getNekoIdleReturnAssetVersionSuffix,
    _normalizeNekoIdleReturnTier,
} from '../interaction/assets-and-sound';
import { _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt } from '../interaction/question-mark';
import { _isNekoIdleCat1IndependentActionActive } from '../interaction/runtime-gates';
import { _syncNekoIdleCat1PlaygroundCatGeometry } from '../playground/physics';
import {
    _applyNekoIdleCat1PlaygroundMovePosition,
    _isNekoIdleCat1PlaygroundCatPresentationStable,
    _isNekoIdleCat1PlaygroundDropActive,
    _startNekoIdleCat1PlaygroundPhysics,
} from '../playground/scene';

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

export function _setNekoIdleCat1ContainerPosition(container?: any, left?: any, top?: any) {
    if (!container) return false;
    const playgroundResult = _applyNekoIdleCat1PlaygroundMovePosition(container, left, top);
    if (playgroundResult !== null) return playgroundResult;
    const gravity = window.NekoDesktopWindowGravity;
    if (gravity?.applyPosition(container, left, top)) return true;
    const button = _getNekoIdleReturnButtonFromContainer(container);
    if (button && gravity?.isActive(button)) return false;
    container.style.left = `${Math.round(left)}px`;
    container.style.top = `${Math.round(top)}px`;
    container.style.right = '';
    container.style.bottom = '';
    container.style.transform = 'none';
    return true;
}

export function _cancelNekoIdleCat1PlaygroundJourney(button?: any, state?: any, options: any = {}) {
    const context = state && state.playgroundJourney;
    if (!context) return;
    const facts = _completeNekoIdleCat1WalkActivity(state);
    const playground = context.playgroundState;
    const gesture = playground?.yarnGesture || playground?.pendingOffer;
    if (gesture?.walk === context && gesture.distance > 0 && gesture.generation === context.yarnBody.yarnGeneration &&
        playground.bodies.get(context.yarnBody.id) === context.yarnBody && !playground.released) {
        gesture.interrupted = true;
    }
    _clearNekoIdleCat1PlaygroundJourneyEntry(state);
    _cancelNekoIdleCat1Frame(state);
    _cancelNekoIdleCat1SyncFrame(state);
    _cancelNekoIdleReturnPendingWalk(state);
    state.substate = state.profile.idleSubstate;
    state.target = null;
    state.targetKind = '';
    state.paused = false;
    state.lastStepAt = 0;
    state.facingRight = false;
    state.actionSettled = false;
    _resetNekoIdleCat1WalkSpeed(state);
    _resetNekoIdleCat1WalkFinishResolution(state);
    const ownsState = button && (button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey) === state;
    if (ownsState) {
        _setNekoIdleCat1Classes(button, state);
        if (options.resetArt !== false && _isNekoIdleCat1PlaygroundDropActive(button)) {
            _syncNekoIdleReturnCurrentArt(button);
            _syncNekoIdleCat1PlaygroundCatGeometry(button);
            _startNekoIdleCat1PlaygroundPhysics(button);
        }
    }
    state.playgroundJourneyBlockedTarget = options.reason === 'playground-journey-unavailable'
        ? null : _getNekoIdleCat1PlaygroundJourneyTargetFact(context);
    if (facts && facts.pathDistancePx > 0) {
        _dispatchNekoCatIdleObservationSource(_NEKO_CAT_IDLE_OBSERVATION_TYPES.CAT1_WALK_DONE_NEAR_CHAT,
            Object.assign({ source: 'cat1-journey', tier: state.profile.tier, timestamp: Date.now(),
                reason: options.reason || 'playground-journey-cancelled',
                targetKind: _NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE, completed: false, cancelled: true }, facts));
    }
}

// Behaviour reactions use a separate, non-interactive image. The original art,
// physics hull, action clock and rest eligibility stay with their existing owner.
export function _clearNekoCatReaction(button?: any) {
    const reaction = button?.__nekoCatReaction;
    if (!reaction) return;
    button.__nekoCatReaction = null;
    reaction.art.__nekoEndReaction = null;
    clearTimeout(reaction.timer);
    reaction.image.onload = reaction.image.onerror = null;
    if (reaction.image.parentNode) {
        reaction.image.parentNode.removeChild(reaction.image);
        reaction.art.style.opacity = reaction.opacity;
    }
}

export function _canShowNekoCatReaction(button?: any, art?: any) {
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!art || !button.isConnected || !container || container.getAttribute('data-neko-return-visible') === 'false' ||
        !_getNekoIdleVisibleElementRect(container) || button.getAttribute('data-neko-idle-tier') !== 'cat1' ||
        art.__nekoIdleHoverSrc || art.__nekoIdleTransitionTo || _isNekoIdleReturnPending(button) ||
        _isNekoIdlePresentationTransitionActive(button) || _isNekoIdleReturnDragActionBlocking(button) ||
        _isNekoIdleCat1IndependentActionActive(button, 'idle-feedback') || _isNekoIdleCat1EdgePeekActive(container)) return false;
    return _isNekoIdleAnimationRestartUrlForSource(art.getAttribute('src'), _getNekoIdleReturnAssetUrl('cat1', button));
}

export function _showNekoCatReaction(button?: any, causes?: any) {
    const appearance = window.nekoCatMind?.getAppearanceState?.();
    const registry = window.NekoCatResourceRegistry;
    if (!appearance || !causes.has(appearance.name) || !registry?.resolveStateAppearanceUrl) return;
    const url = registry.resolveStateAppearanceUrl(appearance.name, 'cat1', 'reaction', () => '',
        { random: false, sadVariant: appearance.sadVariant });
    const duration = url && registry.getAppearanceDurationMs?.(url);
    const art = button.querySelector('.neko-idle-return-art');
    if (!duration || !_canShowNekoCatReaction(button, art)) return;
    const base = registry.getAppearanceVisibleInsets?.(art.getAttribute('src'));
    const pose = registry.getAppearanceVisibleInsets?.(url);
    if (!base || !pose) return;
    const image = document.createElement('img');
    image.className = 'neko-idle-return-art neko-cat-reaction';
    image.alt = '';
    image.draggable = false;
    // Align visible feet without moving the body or changing the support hull.
    Object.assign(image.style, { position: 'absolute', left: '0', top: (pose.bottom - base.bottom) * 100 + '%',
        pointerEvents: 'none' });
    const reaction: any = { art, image, timer: 0, opacity: '' };
    button.__nekoCatReaction = reaction;
    const finish = () => {
        if (button.__nekoCatReaction !== reaction) return;
        _clearNekoCatReaction(button);
        // Mood refreshes skipped while the reaction covered the idle loop.
        _refreshNekoCat1IdleMood(button);
    };
    // A new art owner ends the reaction itself; never refresh over its source.
    art.__nekoEndReaction = () => {
        if (button.__nekoCatReaction === reaction) _clearNekoCatReaction(button);
    };
    image.onerror = finish;
    image.onload = () => {
        if (button.__nekoCatReaction !== reaction) return;
        const current = window.nekoCatMind?.getAppearanceState?.();
        if (current?.name !== appearance.name || current.sadVariant !== appearance.sadVariant ||
            !_canShowNekoCatReaction(button, art)) return finish();
        clearTimeout(reaction.timer);
        reaction.opacity = art.style.opacity || '';
        button.appendChild(image);
        art.style.opacity = '0';
        reaction.timer = setTimeout(finish, duration);
    };
    // A late load must not replay a stale response.
    reaction.timer = setTimeout(finish, duration);
    image.src = _buildNekoIdleAnimationRestartUrl(url + _getNekoIdleReturnAssetVersionSuffix(), Date.now());
}

export function _discardNekoCatReaction(button?: any) {
    if (!button) return;
    button.__nekoCatReactionCauses = null;
    _clearNekoCatReaction(button);
}

// A change of mood can happen while the idle image is already looping.
// Refresh only that pose. Hover, reactions and actions restore their own art.
export function _refreshNekoCat1IdleMood(button?: any) {
    const registry = window.NekoCatResourceRegistry;
    if (!registry?.getStatePoseBaseUrl || button.getAttribute('data-neko-idle-tier') !== 'cat1' ||
        button.__nekoCatReaction || button.__nekoCatReactionCauses) return;
    const art = button.querySelector('.neko-idle-return-art');
    if (!art || art.__nekoIdleHoverSrc || art.__nekoIdleTransitionTo) return;
    const current = art.getAttribute('src');
    const idle = _getNekoCatAppearanceUrl('idle.cat1', { random: false });
    if (!idle || (registry.getStatePoseBaseUrl(current) || (current || '').split(/[?#]/)[0]) !== idle) return;
    const next = _getNekoIdleReturnAssetUrl('cat1', button);
    if (next && current !== next && _getNekoIdleReturnCurrentArtUrl(button, 'cat1') === next) {
        _setNekoIdleReturnArtSource(art, next, 'cat1', { animate: false });
    }
}

export function _consumeNekoCatReaction(button?: any) {
    const causes = button.__nekoCatReactionCauses;
    if (!causes) return;
    button.__nekoCatReactionCauses = null;
    if (causes.has('hiss') &&
        window.NekoCatIdlePresentation?.requestCat1Hiss?.({ button, interaction: 'recovery' })) return;
    _refreshNekoCat1IdleMood(button);
    _showNekoCatReaction(button, causes);
}

export function _handleNekoCatEmotionFeedback(event?: any, cause: any = event.detail?.cause) {
    const tier = event.detail?.tier;
    _forEachNekoIdleReturnButton((button: any) => {
        if (cause === 'calm') {
            button.__nekoFailedIdleMoodSrc = '';
            // Relief ends negative reactions only. A hiss pending since the
            // gesture keeps waiting for its recovery point.
            const pending = button.__nekoCatReactionCauses;
            if (pending?.has('hiss')) {
                pending.delete('sad');
                pending.delete('angry');
                _clearNekoCatReaction(button);
            } else _discardNekoCatReaction(button);
            _refreshNekoCat1IdleMood(button);
            return;
        }
        if (tier !== 'cat1' || button.getAttribute('data-neko-idle-tier') !== tier ||
            (cause !== 'sad' && cause !== 'angry' && cause !== 'hiss')) return;
        const playground = button.__nekoIdleCat1PlaygroundDropState;
        if (playground?.active && playground.released) return;
        _clearNekoCatReaction(button);
        const causes = button.__nekoCatReactionCauses || new Set();
        causes.add(cause);
        button.__nekoCatReactionCauses = causes;
        // Physics consumes all contacts together on the first stable frame.
        // Ordinary drags finish restoring the base image in this event turn.
        if (!playground?.active) Promise.resolve().then(() => {
            if (button.__nekoCatReactionCauses === causes) _consumeNekoCatReaction(button);
        });
    });
}

export function _setNekoIdleReturnArtSource(art?: any, nextSrc?: any, tier?: any, options: any = {}) {
    if (!art || !nextSrc) return;
    art.__nekoEndReaction?.();

    const playbackSrc = options.restartAnimation === true
        ? _buildNekoIdleAnimationRestartUrl(nextSrc, options.playbackToken)
        : nextSrc;

    const notifyTransitionEnd = () => {
        if (typeof options.onTransitionEnd !== 'function') return;
        try { options.onTransitionEnd(); } catch (_: any) {}
    };
    const notifyTransitionError = () => {
        if (typeof options.onTransitionError !== 'function') return;
        try { options.onTransitionError(); } catch (_: any) {}
    };

    if (!options.keepHoverPlayback) {
        _clearNekoIdleHoverPlayback(art);
    }
    art.setAttribute('data-neko-idle-tier', tier);

    const currentSrc = art.getAttribute('src') || '';
    const shouldAnimate = options.animate !== false
        && currentSrc
        && currentSrc !== nextSrc
        && !_shouldReduceNekoIdleMotion();

    if (!shouldAnimate) {
        _cleanupNekoIdleArtTransition(art);
        _clearNekoIdleGifPlaybackSource(art);
        art.removeAttribute(_NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR);
        art.src = playbackSrc;
        _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art, tier, playbackSrc);
        notifyTransitionEnd();
        return;
    }

    _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art, tier, '');
    if (art.__nekoIdleTransitionTo === nextSrc) {
        return;
    }

    _cleanupNekoIdleArtTransition(art);

    const button = art.closest('.neko-idle-return-btn');
    if (!button) {
        art.src = playbackSrc;
        notifyTransitionEnd();
        return;
    }

    const nextArt = document.createElement('img');
    nextArt.className = 'neko-idle-return-art neko-idle-return-art-next';
    nextArt.src = nextSrc;
    nextArt.alt = art.alt || '';
    nextArt.draggable = false;
    nextArt.setAttribute('data-neko-idle-tier', tier);

    let playbackReady: any = null;
    if (playbackSrc !== nextSrc) {
        const preload = document.createElement('img');
        playbackReady = new Promise((resolve?: any) => {
            let settled = false;
            const settle = (ready?: any) => {
                if (settled) return;
                settled = true;
                resolve(ready);
            };
            preload.onload = () => settle(true);
            preload.onerror = () => settle(false);
            art.__nekoIdleTransitionPreloadCancel = () => settle(false);
        });
        art.__nekoIdleTransitionPreload = preload;
        preload.src = playbackSrc;
    }

    const ownsTransition = () => (
        art.__nekoIdleTransitionNext === nextArt &&
        art.__nekoIdleTransitionTo === nextSrc
    );
    const commit = () => {
        if (!ownsTransition()) return;
        _clearNekoIdleGifPlaybackSource(art);
        art.removeAttribute(_NEKO_IDLE_CAT1_PLAY_FINISHING_ATTR);
        // The mood timer may have expired while this idle pose was fading in.
        const committedSrc = options.idlePose ? _getNekoIdleReturnAssetUrl(tier, button) : playbackSrc;
        art.src = committedSrc;
        _cleanupNekoIdleArtTransition(art);
        _syncNekoIdleCat1QuestionMarkKeyboardAvailabilityForArt(art, tier, committedSrc);
        notifyTransitionEnd();
    };
    const finish = () => {
        if (!playbackReady) {
            commit();
            return;
        }
        playbackReady.then((ready?: any) => {
            if (!ownsTransition()) return;
            if (!ready) {
                _cleanupNekoIdleArtTransition(art);
                notifyTransitionError();
                return;
            }
            commit();
        });
    };

    art.__nekoIdleTransitionNext = nextArt;
    art.__nekoIdleTransitionTo = nextSrc;
    button.appendChild(nextArt);
    void nextArt.offsetWidth;
    button.classList.add('is-tier-transitioning');
    art.__nekoIdleTransitionTimer = setTimeout(finish, _NEKO_IDLE_RETURN_TRANSITION_MS);
}

export function _syncNekoIdleReturnCurrentArt(button?: any, tier?: any) {
    const art = button && button.querySelector('.neko-idle-return-art');
    if (!art) return false;
    const normalizedTier = _normalizeNekoIdleReturnTier(tier || button.getAttribute('data-neko-idle-tier'));
    if (normalizedTier === _NEKO_IDLE_TIER_NONE) return false;
    const playground = button.__nekoIdleCat1PlaygroundDropState;
    const playgroundActive = !!(playground && playground.active && !playground.released);
    const body = playgroundActive && playground.bodies.get('cat');
    if (body) body.presentationGrounded = body.grounded;
    const visual = _getNekoIdleCat1ActiveVisualActionProfile(button);
    const journey = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
    const hoverPausedWalk = playgroundActive && journey?.playgroundJourney && journey.paused &&
        art.__nekoIdleHoverSrc && art.__nekoIdleHoverPausedJourney;
    const actionActive = _isNekoIdleCat1PlayActionActive(button) ||
        _isNekoIdleCat1EatActionActive(button) || _isNekoIdleCat1StretchActionActive(button) ||
        (playgroundActive && _isNekoIdleCat1PlaygroundMoveActive(button) && !hoverPausedWalk) ||
        (visual && _getNekoIdleVisualActionTier(visual) === normalizedTier);
    const dragging = _isNekoIdleReturnDragActionActive(button) ||
        (playgroundActive && playground.draggingBodyId === 'cat');
    const currentSrc = art.getAttribute('src') || '';
    const hoverMatchesCurrent = art.__nekoIdleHoverSrc && art.__nekoIdleHoverTier === normalizedTier &&
        !dragging && !actionActive &&
        _isNekoIdleAnimationRestartUrlForSource(currentSrc, art.__nekoIdleHoverSrc);
    if (hoverMatchesCurrent && art.__nekoIdleTransitionTo &&
        !_isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, art.__nekoIdleHoverSrc)) {
        _cleanupNekoIdleArtTransition(art);
    }
    const hoverOwnsArt = hoverMatchesCurrent && (!playgroundActive ||
        _isNekoIdleCat1PlaygroundCatPresentationStable(button, {
            allowPending: true, allowOwnedHoverTransition: true
        }));
    const nextSrc = hoverOwnsArt
        ? art.__nekoIdleHoverSrc
        : _getNekoIdleReturnCurrentArtUrl(button, normalizedTier);
    if (nextSrc && art.__nekoIdleTransitionTo &&
        !_isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, nextSrc)) {
        _cleanupNekoIdleArtTransition(art);
    }
    art.setAttribute('data-neko-idle-tier', normalizedTier);
    if (hoverOwnsArt) return false;
    if (art.__nekoIdleHoverSrc) _clearNekoIdleHoverPlayback(art);
    if (!nextSrc || _isNekoIdleAnimationRestartUrlForSource(currentSrc, nextSrc) ||
        art.__nekoIdleGifPlaybackBaseSrc === nextSrc || art.__nekoIdleTransitionTo === nextSrc) return false;
    _setNekoIdleReturnArtSource(art, nextSrc, normalizedTier, { animate: false });
    if (playgroundActive) _syncNekoIdleCat1PlaygroundCatGeometry(button);
    return true;
}
