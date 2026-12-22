/** Apply tier transitions and install presentation listeners after domain activation. */

import {
    _NEKO_GOODBYE_IDLE_APPEARANCE_BALL,
    _NEKO_GOODBYE_IDLE_APPEARANCE_CAT,
    _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX,
    _NEKO_IDLE_RETURN_BUTTON_SELECTOR,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_NONE,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import {
    _clearNekoIdleThoughtBubble,
    _getNekoIdleCat1ActiveVisualActionProfile,
    _getNekoIdleCat1EatActionAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrl,
    _getNekoIdleVisualActionTier,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1VisualActionActive,
} from '../actions/action-state';
import { _isNekoIdleAnimationRestartUrlForSource } from '../drag/animation';
import { _cancelNekoIdleCat1Journey } from '../drag/journey-state';
import {
    _getNekoIdleRectCenterMoveDistance,
    _shouldRecheckNekoIdleCat1AfterManualMove,
    _updateNekoIdleCat1CompactTopEdgeRearmAfterManualMove,
} from '../drag/presentation';
import {
    _forEachNekoIdleReturnButton,
    _getNekoIdleDesktopStateLifecycleSequence,
    _getNekoIdleDesktopStateSourceUpdatedAt,
    _getNekoIdleReturnButtonFromContainer,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCat1SettledOnMinimizedSide,
    _isNekoIdleDesktopStateStaleAgainst,
    _isNekoIdleReturnDragActionActive,
    _makeNekoIdleDesktopChatMinimizedState,
    _makeNekoIdleDesktopCompactSurfaceState,
} from '../drag/return-controls';
import {
    _cancelNekoIdleCat1EatAction,
    _cancelNekoIdleCat1PlayAction,
    _cancelNekoIdleCat1StretchAction,
    _cancelNekoIdleCat1VisualAction,
    _fadeOutNekoIdleCat1DragSound,
    _stopNekoGoodbyeIdleBallCatSounds,
    _syncNekoIdleCat1AmbientSoundForTier,
    _syncNekoIdleCat1PlaygroundBasicPresentation,
    _syncNekoIdleSleepSoundForTier,
} from '../idle-actions-and-audio';
import {
    _cancelNekoIdleCat1JourneyForContainer,
    _clearNekoIdleCat1EdgePeekForTierExit,
    _clearNekoIdleCat1RapidDragReaction,
    _dispatchNekoIdleCat1EdgePeekAfterDragObservation,
    _finishNekoIdleReturnDragAction,
    _finishNekoIdleReturnDragActionForContainer,
    _handleNekoIdleCat1RapidDragMotionForContainer,
    _handleNekoIdleCompactSurfaceMoveState,
    _interruptNekoIdleCat1PairMoveForRetarget,
    _prepareNekoIdleReturnDragActionForContainer,
    _scheduleNekoIdleCat1JourneySyncForContainer,
    _setNekoIdleReturnDragActionArt,
    _startNekoIdleReturnDragActionForContainer,
} from '../idle-drag-and-subactions';
import {
    _getNekoIdleDesktopCompactSurfaceRect,
    _normalizeNekoIdleScreenRect,
    _readNekoAutoGoodbyeVisualTier,
    observeIdleChatSurfaces,
} from '../idle-journey-and-presentation';
import {
    _getNekoGoodbyeIdleAppearance,
    _getNekoIdleReturnAssetUrl,
    _isNekoGoodbyeIdleBallButton,
    _normalizeNekoGoodbyeIdleAppearance,
    _normalizeNekoIdleReturnTier,
    _setNekoGoodbyeIdleAppearanceForButton,
} from '../interaction/assets-and-sound';
import {
    _clearNekoIdleCat1PlaygroundQuestionBlockClone,
    _clearNekoIdleCat1QuestionMark,
    _setNekoIdleCat1QuestionMarkKeyboardTarget,
} from '../interaction/question-mark';
import { _syncNekoIdleCat1PlaygroundCatGeometry } from '../playground/physics';
import { _releaseNekoIdleCat1PlaygroundDropLifecycle } from '../playground/runtime';
import {
    _cancelNekoIdleCat1PlaygroundPendingEntry,
    _finishNekoIdleCat1PlaygroundBubblePointer,
    _isAnyNekoIdleCat1PlaygroundDropLifecycleActive,
    _isNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleCat1PlaygroundEntryPending,
    _isNekoIdleCat1PlaygroundPairMoveFeedback,
    _startNekoIdleCat1PlaygroundPhysics,
} from '../playground/scene';
import {
    _discardNekoCatReaction,
    _handleNekoCatEmotionFeedback,
    _refreshNekoCat1IdleMood,
    _setNekoIdleReturnArtSource,
    _syncNekoIdleReturnCurrentArt,
} from './appearance';
import {
    _isNekoIdleCat1Walking,
    _pauseNekoIdleCat1JourneyForGravity,
    _scheduleNekoIdleCat1JourneySync,
} from './walk';

export function _applyNekoIdleReturnPresentation(button?: any, tier?: any) {
    if (!button) return;
    const normalizedTier = _normalizeNekoIdleReturnTier(tier);
    if ((button.__nekoCatReaction || button.__nekoCatReactionCauses) &&
        (normalizedTier !== 'cat1' || _isNekoGoodbyeIdleBallButton(button))) _discardNekoCatReaction(button);
    if (_isNekoGoodbyeIdleBallButton(button)) {
        _setNekoGoodbyeIdleAppearanceForButton(button, _NEKO_GOODBYE_IDLE_APPEARANCE_BALL);
        button.setAttribute('data-neko-idle-tier', _NEKO_IDLE_TIER_NONE);
        _clearNekoIdleThoughtBubble(button);
        _clearNekoIdleCat1QuestionMark(button);
        _setNekoIdleCat1QuestionMarkKeyboardTarget(null);
        _stopNekoGoodbyeIdleBallCatSounds();
        const ballArt = button.querySelector('.neko-idle-return-art');
        if (ballArt && !ballArt.dataset.nekoGoodbyeIdleCatSrc && normalizedTier !== _NEKO_IDLE_TIER_NONE) {
            // 先于 app-ui 存下该 tier 的规范待机图快照：此刻 DOM src 可能是
            // hover/进食/玩耍的一次性 GIF，且下方 cancel 会抹掉瞬态标记，
            // app-ui 侧无法再分辨；带 tier 标签供恢复猫形态时校验
            ballArt.dataset.nekoGoodbyeIdleCatSrc = _getNekoIdleReturnAssetUrl(normalizedTier, button);
            ballArt.dataset.nekoGoodbyeIdleCatSrcTier = normalizedTier;
        }
        if (_isNekoIdleCat1PlaygroundEntryPending(button)) {
            _cancelNekoIdleCat1PlaygroundPendingEntry(button);
            _clearNekoIdleCat1PlaygroundQuestionBlockClone(button);
        }
        if (_isNekoIdleCat1PlaygroundDropActive(button)) {
            _releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'tier-change');
        }
        _cancelNekoIdleCat1EatAction(button, { restoreArt: false });
        _cancelNekoIdleCat1VisualAction(button, { restoreArt: false, reason: 'tier-change' });
        _cancelNekoIdleCat1StretchAction(button, { restoreArt: false });
        _cancelNekoIdleCat1PlayAction(button, { restoreArt: false });
        _cancelNekoIdleCat1Journey(button);
        const container = button.closest('[id$="-return-button-container"]');
        if (container) {
            container.setAttribute('data-neko-idle-tier', _NEKO_IDLE_TIER_NONE);
            _clearNekoIdleCat1EdgePeekForTierExit(container);
        }
        return;
    }
    _setNekoGoodbyeIdleAppearanceForButton(button, _NEKO_GOODBYE_IDLE_APPEARANCE_CAT);
    if (_isNekoIdleCat1PlaygroundEntryPending(button) && normalizedTier !== _NEKO_IDLE_TIER_CAT1) {
        _cancelNekoIdleCat1PlaygroundPendingEntry(button);
        _clearNekoIdleCat1PlaygroundQuestionBlockClone(button);
    }
    if (_isNekoIdleCat1PlaygroundDropActive(button) && normalizedTier === _NEKO_IDLE_TIER_NONE) {
        _releaseNekoIdleCat1PlaygroundDropLifecycle(button, 'tier-change');
    }
    const playgroundActive = _isNekoIdleCat1PlaygroundDropActive(button);
    const previousTier = playgroundActive
        ? _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'))
        : normalizedTier;
    if (button.__nekoIdleThoughtBubbleTier && button.__nekoIdleThoughtBubbleTier !== normalizedTier) {
        _clearNekoIdleThoughtBubble(button);
    }
    const dragState = button.__nekoIdleReturnDragActionState;
    const dragActive = _isNekoIdleReturnDragActionActive(button);
    let activeVisualProfile = _getNekoIdleCat1ActiveVisualActionProfile(button);
    let visualActionMatchesTier = !!(activeVisualProfile &&
        _getNekoIdleVisualActionTier(activeVisualProfile) === normalizedTier);
    if (activeVisualProfile && !visualActionMatchesTier) {
        _cancelNekoIdleCat1VisualAction(button, { restoreArt: false, reason: 'tier-change' });
        activeVisualProfile = null;
        visualActionMatchesTier = false;
    }
    if (!playgroundActive || previousTier !== normalizedTier) {
        _syncNekoIdleSleepSoundForTier(normalizedTier);
        _syncNekoIdleCat1AmbientSoundForTier(normalizedTier);
    }
    if (normalizedTier !== _NEKO_IDLE_TIER_CAT1 && (!playgroundActive || previousTier !== normalizedTier)) {
        _clearNekoIdleCat1QuestionMark(button);
        _cancelNekoIdleCat1EatAction(button, { restoreArt: false });
        _cancelNekoIdleCat1StretchAction(button, { restoreArt: false });
        _cancelNekoIdleCat1PlayAction(button, { restoreArt: false });
        _cancelNekoIdleCat1Journey(button);
    }
    if (dragActive && normalizedTier !== _NEKO_IDLE_TIER_CAT1) {
        const wasCat1Drag = dragState && dragState.tier === _NEKO_IDLE_TIER_CAT1;
        _clearNekoIdleCat1RapidDragReaction(button);
        if (wasCat1Drag) _fadeOutNekoIdleCat1DragSound();
    }
    button.setAttribute('data-neko-idle-tier', normalizedTier);

    const container = button.closest('[id$="-return-button-container"]');
    if (container) {
        container.setAttribute('data-neko-idle-tier', normalizedTier);
        if (normalizedTier !== _NEKO_IDLE_TIER_CAT1) {
            _clearNekoIdleCat1EdgePeekForTierExit(container);
        }
    }

    const art = button.querySelector('.neko-idle-return-art');
    const eatActionActive = _isNekoIdleCat1EatActionActive(button);
    const playActionActive = _isNekoIdleCat1PlayActionActive(button);
    const visualActionActive = _isNekoIdleCat1VisualActionActive(button);
    if (art) {
        if (playgroundActive) {
            _syncNekoIdleReturnCurrentArt(button, normalizedTier);
        } else if (dragActive && normalizedTier !== _NEKO_IDLE_TIER_NONE) {
            _setNekoIdleReturnDragActionArt(button, normalizedTier);
        } else if (visualActionActive && visualActionMatchesTier) {
            const visualActionSrc = _getNekoIdleCat1VisualActionAssetUrl(button);
            if (!_isNekoIdleAnimationRestartUrlForSource(
                art.getAttribute('src') || '',
                visualActionSrc
            )) {
                _setNekoIdleReturnArtSource(
                    art,
                    visualActionSrc,
                    normalizedTier,
                    { animate: false }
                );
            }
        } else if (playActionActive && normalizedTier === _NEKO_IDLE_TIER_CAT1) {
            _setNekoIdleReturnArtSource(
                art,
                button.__nekoIdleCat1PlayActionState.assetUrl || avatarBaseState.playAssetUrl,
                normalizedTier,
                { animate: false }
            );
        } else if (eatActionActive && normalizedTier === _NEKO_IDLE_TIER_CAT1) {
            _setNekoIdleReturnArtSource(
                art,
                _getNekoIdleCat1EatActionAssetUrl(button),
                normalizedTier,
                { animate: false }
            );
        } else {
            if (normalizedTier === _NEKO_IDLE_TIER_NONE) {
                _finishNekoIdleReturnDragAction(button, { restoreArt: false });
            }
            _setNekoIdleReturnArtSource(art, _getNekoIdleReturnAssetUrl(normalizedTier, button), normalizedTier,
                { idlePose: normalizedTier === _NEKO_IDLE_TIER_CAT1 });
        }
    }
    if (playgroundActive && previousTier !== normalizedTier) {
        _syncNekoIdleCat1PlaygroundCatGeometry(button);
        _startNekoIdleCat1PlaygroundPhysics(button);
    }
    if (playgroundActive) _syncNekoIdleCat1PlaygroundBasicPresentation(button);
    if (normalizedTier === _NEKO_IDLE_TIER_CAT1 &&
        !playgroundActive && !dragActive && !eatActionActive && !playActionActive && !visualActionActive) {
        _scheduleNekoIdleCat1JourneySync(button);
    }
}

export function _syncAllNekoIdleReturnButtons(tier?: any) {
    document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach((button?: any) => {
        _applyNekoIdleReturnPresentation(button, tier);
    });
}

export function _ensureNekoIdleReturnPresentationBridge() {
    if (window.__nekoIdleReturnPresentationBridgeBound) return;
    window.__nekoIdleReturnPresentationBridgeBound = true;
    let idleMoodTimer: any = 0;
    const syncIdleMoodTimer = (event: any) => {
        clearTimeout(idleMoodTimer);
        const until = event.detail?.idleMoodUntil;
        // The monotonic timer may wake before Date.now() reaches the end; re-arm then.
        const arm = () => {
            const remaining = until - Date.now();
            if (!(remaining > 0)) return false;
            idleMoodTimer = setTimeout(() => {
                if (!arm()) _forEachNekoIdleReturnButton((button: any) => {
                    button.__nekoFailedIdleMoodSrc = '';
                    _refreshNekoCat1IdleMood(button);
                });
            }, remaining);
            return true;
        };
        arm();
    };
    window.addEventListener('neko:cat-mind:interaction-reset', syncIdleMoodTimer);
    window.addEventListener('neko:cat-mind:emotion-feedback', (event: any) => {
        syncIdleMoodTimer(event);
        if (event.detail?.cause) _handleNekoCatEmotionFeedback(event);
        // Partial relief has no cause but can still change the winning mood.
        else _forEachNekoIdleReturnButton((button: any) => _refreshNekoCat1IdleMood(button));
    });
    window.addEventListener('neko:cat-mind:hiss', (event: any) =>
        _handleNekoCatEmotionFeedback(event, 'hiss'));
    window.addEventListener('neko:cat-mind:interaction-reset', (event: any) => _forEachNekoIdleReturnButton((button: any) => {
        _discardNekoCatReaction(button);
        if (!event.detail?.idleMoodUntil) button.__nekoFailedIdleMoodSrc = '';
        if (_getNekoIdleCat1ActiveVisualActionProfile(button)?.interaction) {
            _cancelNekoIdleCat1VisualAction(button, { restoreArt: false, reason: 'interaction-reset' });
        }
    }));

    // Finish a bubble input even when its original Playground session ended,
    // or the pointer was released outside the cat. This never takes body input.
    ['pointerup', 'pointercancel'].forEach((type?: any) => {
        document.addEventListener(type, (event?: any) => {
            _forEachNekoIdleReturnButton((button?: any) => {
                _finishNekoIdleCat1PlaygroundBubblePointer(button, event);
            });
        }, true);
    });

    window.addEventListener('neko:desktop-window-gravity-state', (event?: any) => {
        const button = event.detail && event.detail.button;
        if (!button || button.isConnected === false) return;
        if (!_pauseNekoIdleCat1JourneyForGravity(button)) {
            _scheduleNekoIdleCat1JourneySync(button);
        }
    });

    window.addEventListener('neko:auto-goodbye:state-change', (event?: any) => {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        if (!detail || detail.type !== 'visual-tier') {
            return;
        }
        if (_getNekoGoodbyeIdleAppearance() === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
            _stopNekoGoodbyeIdleBallCatSounds();
            _syncAllNekoIdleReturnButtons(detail.tier);
            return;
        }
        _syncNekoIdleSleepSoundForTier(detail.tier);
        _syncNekoIdleCat1AmbientSoundForTier(detail.tier);
        _syncAllNekoIdleReturnButtons(detail.tier);
    });

    window.addEventListener('neko:goodbye-idle-appearance', (event?: any) => {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        const appearance = _normalizeNekoGoodbyeIdleAppearance(detail && detail.mode);
        document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach((button?: any) => {
            _setNekoGoodbyeIdleAppearanceForButton(button, appearance);
        });
        if (appearance === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
            _stopNekoGoodbyeIdleBallCatSounds();
        }
        _syncAllNekoIdleReturnButtons(_readNekoAutoGoodbyeVisualTier());
    });

    window.addEventListener('resize', () => {
        document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach((button?: any) => {
            _scheduleNekoIdleCat1JourneySync(button);
        });
    });

    window.addEventListener('neko:compact-surface-layout-change', (event?: any) => {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        _handleNekoIdleCompactSurfaceMoveState(detail);
    });

    window.addEventListener('neko:return-ball-manual-move', (event?: any) => {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        if (!detail || !detail.container) return;
        const manualMoveButton = _getNekoIdleReturnButtonFromContainer(detail.container);
        if (detail.reason === 'return-ball-drag-start' &&
            (manualMoveButton?.__nekoCatReaction || manualMoveButton?.__nekoCatReactionCauses)) {
            _discardNekoCatReaction(manualMoveButton);
        }
        const playgroundGesture = detail.source === 'cat1-playground';
        if (!playgroundGesture && _isNekoIdleCat1PlaygroundEntryOrDropActive(manualMoveButton)) return;
        if (detail.reason === 'return-ball-drag-end') {
            _finishNekoIdleReturnDragActionForContainer(detail.container);
            if (playgroundGesture) return;
            if (_isNekoIdleCat1EdgePeekActive(detail.container)) {
                const dragMoved = [
                    detail.movedDistancePx,
                    detail.displacementPx,
                    detail.pathDistancePx
                ].some((distance?: any) => Number(distance) > 0);
                if (detail.dragCancelled !== true && dragMoved) {
                    _dispatchNekoIdleCat1EdgePeekAfterDragObservation(detail.container);
                }
                _cancelNekoIdleCat1JourneyForContainer(detail.container, {
                    resetArt: false,
                    preserveObservers: true
                });
                return;
            }
            const compactTopEdgeRearmState = _updateNekoIdleCat1CompactTopEdgeRearmAfterManualMove(detail.container);
            if (compactTopEdgeRearmState.shouldSync || _shouldRecheckNekoIdleCat1AfterManualMove(detail)) {
                _scheduleNekoIdleCat1JourneySyncForContainer(detail.container);
            }
            return;
        }
        if (detail.reason === 'return-ball-drag-cancel') {
            _finishNekoIdleReturnDragActionForContainer(detail.container, {
                restoreArt: playgroundGesture && detail.restoreArt !== false
            });
            if (playgroundGesture) return;
            _scheduleNekoIdleCat1JourneySyncForContainer(detail.container);
            return;
        }
        if (detail.reason === 'return-ball-drag-start') {
            _prepareNekoIdleReturnDragActionForContainer(detail.container, detail);
            return;
        }
        if (detail.reason === 'return-ball-drag-active') {
            _startNekoIdleReturnDragActionForContainer(detail.container, detail);
            return;
        }
        if (detail.reason === 'return-ball-drag-motion') {
            _handleNekoIdleCat1RapidDragMotionForContainer(detail.container, detail);
            return;
        }
        if (detail.reason === 'return-ball-edge-pull') {
            _cancelNekoIdleCat1JourneyForContainer(detail.container, { resetArt: false, preserveObservers: true });
            return;
        }
        if (!playgroundGesture) _cancelNekoIdleCat1JourneyForContainer(detail.container);
    });

    const onMinimized = (event: any) => {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        const receivedAt = Date.now();
        const sourceUpdatedAt = _getNekoIdleDesktopStateSourceUpdatedAt(detail, receivedAt);
        const lifecycleSequence = _getNekoIdleDesktopStateLifecycleSequence(detail);
        const targetAvailable = !(detail && detail.available === false);
        const lifecycleTerminal = !targetAvailable;
        if (_isNekoIdleDesktopStateStaleAgainst(
            sourceUpdatedAt,
            lifecycleSequence,
            lifecycleTerminal,
            avatarBaseState.desktopChatMinimizedState
        )) return;
        const screenRect = targetAvailable && detail && detail.minimized
            ? _normalizeNekoIdleScreenRect(detail.screenRect)
            : null;
        const nextMinimized = !!(targetAvailable && detail && detail.minimized && screenRect);
        if (_isAnyNekoIdleCat1PlaygroundDropLifecycleActive() &&
            _isNekoIdleCat1PlaygroundPairMoveFeedback(detail)) {
            return;
        }
        const compactSurfaceCurrentlyVisible = !!_getNekoIdleDesktopCompactSurfaceRect();
        if ((nextMinimized || !targetAvailable) &&
            avatarBaseState.desktopCompactSurfaceState &&
            _isNekoIdleDesktopStateStaleAgainst(
                sourceUpdatedAt,
                lifecycleSequence,
                lifecycleTerminal,
                avatarBaseState.desktopCompactSurfaceState
            )) {
            return;
        }
        const previousState = avatarBaseState.desktopChatMinimizedState;
        const previousScreenRect = previousState && previousState.minimized
            ? previousState.screenRect
            : null;
        const desktopChatMoveDistance = _getNekoIdleRectCenterMoveDistance(previousScreenRect, screenRect);
        const isSmallDesktopChatMove = !!(previousScreenRect && screenRect) &&
            desktopChatMoveDistance < _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX;
        avatarBaseState.desktopChatMinimizedState = _makeNekoIdleDesktopChatMinimizedState(
            nextMinimized,
            screenRect,
            receivedAt,
            sourceUpdatedAt,
            !!(targetAvailable && detail && !detail.minimized && !compactSurfaceCurrentlyVisible),
            lifecycleSequence,
            lifecycleTerminal
        );
        if (nextMinimized || !targetAvailable) {
            avatarBaseState.desktopCompactSurfaceState = _makeNekoIdleDesktopCompactSurfaceState(
                false,
                null,
                receivedAt,
                sourceUpdatedAt,
                lifecycleSequence,
                lifecycleTerminal
            );
            avatarBaseState.compactSurfaceDragging = false;
        }
        const pairMoveFeedback = _isNekoIdleCat1PlaygroundPairMoveFeedback(detail);
        document.querySelectorAll(_NEKO_IDLE_RETURN_BUTTON_SELECTOR).forEach((button?: any) => {
            const currentState = button.__nekoIdleReturnSubactionState || button.__nekoIdleCat1Journey;
            if (currentState && (currentState.pairMovePlan || currentState.pairMoveFrame)) {
                if (pairMoveFeedback) return;
                const interrupted = _interruptNekoIdleCat1PairMoveForRetarget(button, currentState);
                if (isSmallDesktopChatMove && !interrupted && !_isNekoIdleCat1Walking(button)) return;
                _scheduleNekoIdleCat1JourneySync(button);
                return;
            }
            const settledMinimizedSide = _isNekoIdleCat1SettledOnMinimizedSide(
                currentState,
                currentState && currentState.profile
            );
            if (isSmallDesktopChatMove && !_isNekoIdleCat1Walking(button) && !settledMinimizedSide) return;
            _scheduleNekoIdleCat1JourneySync(button);
        });
    };

    const onCompactSurface = (event: any) => {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        const receivedAt = Date.now();
        const sourceUpdatedAt = _getNekoIdleDesktopStateSourceUpdatedAt(detail, receivedAt);
        const lifecycleSequence = _getNekoIdleDesktopStateLifecycleSequence(detail);
        const targetAvailable = !(detail && detail.available === false);
        const lifecycleTerminal = !targetAvailable;
        if (_isNekoIdleDesktopStateStaleAgainst(
            sourceUpdatedAt,
            lifecycleSequence,
            lifecycleTerminal,
            avatarBaseState.desktopCompactSurfaceState
        )) return;
        const screenRect = targetAvailable && detail && detail.visible
            ? _normalizeNekoIdleScreenRect(detail.screenRect)
            : null;
        const heartbeat = !!(detail && detail.heartbeat);
        const nextVisible = !!(targetAvailable && detail && detail.visible && screenRect);
        if ((nextVisible || !targetAvailable) &&
            avatarBaseState.desktopChatMinimizedState &&
            _isNekoIdleDesktopStateStaleAgainst(
                sourceUpdatedAt,
                lifecycleSequence,
                lifecycleTerminal,
                avatarBaseState.desktopChatMinimizedState
            )) {
            return;
        }
        // heartbeat 只用于维持 compact-top-edge 贴附位置同步，不得改变可见性状态：
        // - 禁止通过 heartbeat 覆写 minimized state（聊天框最小化后心跳仍广播可见态，
        //   清掉 minimized 会导致 CAT1 在最小化后 1s 内失去毛线球步行目标）。
        // - 但 compact surface 可见时，心跳必须刷新缓存时间戳，防止 _NEKO_IDLE_DESKTOP_
        //   COMPACT_SURFACE_RECT_STALE_MS (10s) 过期后 _getNekoIdleDesktopCompactSurfaceRect
        //   返回 null，导致 CAT1 失去 compact-top-edge 目标。
        // - 心跳用 receivedAt 刷新 updatedAt 防过期，但保留原 sourceUpdatedAt 避免扰乱
        //   跨状态时间戳排序（心跳自身的新鲜时间戳会让 isStaleAgainst 永远判不出旧）。
        if (!heartbeat) {
            avatarBaseState.desktopCompactSurfaceState = _makeNekoIdleDesktopCompactSurfaceState(
                nextVisible,
                screenRect,
                receivedAt,
                sourceUpdatedAt,
                lifecycleSequence,
                lifecycleTerminal
            );
            if (nextVisible || !targetAvailable) {
                avatarBaseState.desktopChatMinimizedState = _makeNekoIdleDesktopChatMinimizedState(
                    false,
                    null,
                    receivedAt,
                    sourceUpdatedAt,
                    false,
                    lifecycleSequence,
                    lifecycleTerminal
                );
            }
        } else if (nextVisible &&
            avatarBaseState.desktopCompactSurfaceState &&
            avatarBaseState.desktopCompactSurfaceState.visible) {
            // 最小化时 compact state 已被 minimized listener 清为 visible:false，
            // 此处不会进入——心跳不会把 minimized 态的「不可见 compact」刷回可见。
            var prevCompactSourceUpdatedAt = avatarBaseState.desktopCompactSurfaceState.sourceUpdatedAt;
            avatarBaseState.desktopCompactSurfaceState = _makeNekoIdleDesktopCompactSurfaceState(
                true,
                screenRect || avatarBaseState.desktopCompactSurfaceState.screenRect,
                receivedAt,
                prevCompactSourceUpdatedAt,
                avatarBaseState.desktopCompactSurfaceState.lifecycleSequence,
                avatarBaseState.desktopCompactSurfaceState.lifecycleTerminal
            );
        } else if (nextVisible &&
            avatarBaseState.desktopChatMinimizedState &&
            !avatarBaseState.desktopChatMinimizedState.minimized) {
            // 首个 available:true 发布失败时，后续心跳可能是消费端收到的第一条
            // 恢复事实。仅此 catch-up 分支提升排序水位，避免迟到的恢复前消息
            // 再次清掉目标；普通可见心跳仍走上面的保序分支。
            avatarBaseState.desktopCompactSurfaceState = _makeNekoIdleDesktopCompactSurfaceState(
                true,
                screenRect,
                receivedAt,
                sourceUpdatedAt,
                lifecycleSequence,
                lifecycleTerminal
            );
        }
        _handleNekoIdleCompactSurfaceMoveState(detail);
    };
    observeIdleChatSurfaces(onMinimized, onCompactSurface);

    const currentTier = _readNekoAutoGoodbyeVisualTier();
    if (_getNekoGoodbyeIdleAppearance() === _NEKO_GOODBYE_IDLE_APPEARANCE_BALL) {
        _stopNekoGoodbyeIdleBallCatSounds();
        _syncAllNekoIdleReturnButtons(currentTier);
        return;
    }
    _syncNekoIdleSleepSoundForTier(currentTier);
    _syncNekoIdleCat1AmbientSoundForTier(currentTier);
}

export function initIdleJourneyAndPresentation(): void {
    _ensureNekoIdleReturnPresentationBridge();
}
