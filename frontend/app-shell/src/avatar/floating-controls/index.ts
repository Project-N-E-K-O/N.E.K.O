/**
 * frontend/app-shell/src/avatar/floating-controls/index.ts
 * Domain orchestrator & registry wiring for `avatar-ui-buttons-base`.
 *
 * Strictly zero top-level side effects: all runtime state, resource-derived
 * constants, event listeners, AvatarButtonMixin methods, and backward-compatible
 * `window.*` exports are installed only when `initAvatarUiButtonsBaseDomain()`
 * executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { AppShellRegistry } from '@neko/shared-contracts';
import {
    CAT_RESOURCE_REGISTRY_DOMAIN,
    initCatResourceRegistry,
} from '../cat-resource-registry';
import {
    _NEKO_CAT_MIND_ACTION_IDS,
    _NEKO_GOODBYE_IDLE_APPEARANCE_CAT,
    _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
    _NEKO_IDLE_RETURN_DRAG_PENDING_CLASS,
    _NEKO_IDLE_RETURN_TRANSITION_MS,
    _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL,
    _NEKO_IDLE_TIER_CAT1,
} from './constants';
import { avatarBaseState } from './state';
import { initMethodsSetup } from './methods-setup';
import { initMethodsButtons } from './methods-buttons';
import { initMethodsReturn } from './methods-return';
import { initMethodsStateAndCleanup } from './methods-state-and-cleanup';
import {
    _clearNekoIdleThoughtBubble,
    _getNekoIdleCat1EatActionAssetUrl,
    _getNekoIdleCat1EatActionState,
    _getNekoIdleCat1PlayActionState,
    _getNekoIdleCat1StretchActionState,
    _getNekoIdleCat1VisualActionAssetUrl,
    _getNekoIdleCat1VisualActionProfile,
    _getNekoIdleCat1VisualActionState,
    _getNekoIdleVisualActionTier,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1VisualActionActive,
} from '../cat-playground/actions/action-state';
import {
    _getNekoIdleAnimationDurationMs,
    _getNekoIdleReturnCurrentArtUrl,
    _isNekoIdleAnimationRestartUrlForSource,
} from '../cat-playground/drag/animation';
import { _cancelNekoIdleCat1Journey, _getNekoIdleCat1Journey } from '../cat-playground/drag/journey-state';
import {
    _getNekoIdleReturnContainerFromButton,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCompactSurfaceDragging,
    _isNekoIdleReturnDragActionActive,
} from '../cat-playground/drag/return-controls';
import {
    _cancelNekoIdleCat1VisualAction,
    _playNekoIdleCat1AmbientSound,
    _playNekoIdleCat1EatAction,
    _playNekoIdleCat1PlayAction,
    _playNekoIdleCat1SoundReaction,
    _playNekoIdleCat1StretchAction,
    _playNekoIdleCat1VisualAction,
    _playNekoIdleSleepSound,
    _requestNekoIdleCat1HissStretchPresentation,
    _showNekoIdleThoughtBubbleForSound,
    _stopNekoIdleCat1AmbientSound,
    _syncNekoIdleCat1PlaygroundBasicPresentation,
    initIdleActionsAndAudio,
} from '../cat-playground/idle-actions-and-audio';
import {
    _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick,
    _playNekoCatMindIdleRandomVisualAction,
    _playNekoCatMindVisualAction,
    initIdleAssetsAndQuestion,
} from '../cat-playground/idle-assets-and-question';
import { initIdleCatMindObservations } from '../cat-playground/idle-cat-mind-observations';
import { _clearNekoIdleCat1EdgePeek, initIdleDragAndSubactions } from '../cat-playground/idle-drag-and-subactions';
import {
    _dispatchNekoIdleReturnBallManualMove,
    _recordNekoDesktopCatWalkStep,
    _settleNekoDesktopCatWalk,
} from '../cat-playground/idle-journey-and-presentation';
import {
    _releaseAllNekoIdleCat1PlaygroundDropLifecycles,
    _startNekoIdleCat1PlaygroundDrop,
    _switchNekoIdleCat1PlaygroundToVisitMode,
    initIdlePlayground,
} from '../cat-playground/idle-playground';
import {
    _getNekoCatMindActionResultEventName,
    _isAnyNekoIdleReturnDragActionBlocking,
    _isAnyNekoIdleReturnPending,
    _isNekoIdlePresentationTransitionActive,
    _isNekoIdleReturnDragActionBlocking,
    _isNekoIdleReturnPending,
} from '../cat-playground/interaction/action-events';
import {
    _getNekoGoodbyeIdleAppearance,
    _getNekoIdleCat1StretchAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrlForSlot,
    _getNekoIdleCat1WalkingAssetUrl,
    _getNekoIdleReturnAssetUrl,
    _getNekoIdleReturnClickAssetUrl,
    _getNekoIdleThoughtBubbleItemAssetUrl,
    _normalizeNekoIdleReturnTier,
    _playNekoIdleSound,
} from '../cat-playground/interaction/assets-and-sound';
import { _storeNekoIdleCat1PlaygroundQuestionBlockClone } from '../cat-playground/interaction/question-mark';
import {
    _getActiveNekoIdleReturnTier,
    _isAnyNekoIdleCat1IndependentActionActive,
    _isNekoCatMindResting,
    _isNekoIdleCat1PositionPresentationBusy,
} from '../cat-playground/interaction/runtime-gates';
import {
    _setNekoIdleCat1ContainerPosition,
    _setNekoIdleReturnArtSource,
} from '../cat-playground/journey/appearance';
import {
    _applyNekoIdleReturnPresentation,
    initIdleJourneyAndPresentation,
} from '../cat-playground/journey/presentation-bridge';
import {
    _finishNekoIdleCat1Walk,
    _playNekoIdleHoverArt,
    _startNekoIdleCat1PairMove,
    _syncNekoIdleCat1Journey,
    _syncNekoIdleCat1PlaygroundJourney,
    bindJourneyActions,
} from '../cat-playground/journey/walk';
import {
    _applyNekoIdleCat1PlaygroundWorkArea,
    _createNekoIdleCat1PlaygroundPhysicsBody,
    _getNekoIdleCat1PlaygroundViewportBottomPx,
    _getNekoIdleCat1PlaygroundViewportLeftPx,
    _getNekoIdleCat1PlaygroundViewportRightPx,
    _getNekoIdleCat1PlaygroundViewportTopPx,
    _setNekoIdleCat1PlaygroundBodyPosition,
    _syncNekoIdleCat1PlaygroundCatVisibleInsets,
    _updateNekoIdleCat1PlaygroundBodyBounds,
} from '../cat-playground/playground/physics';
import {
    _attachNekoIdleCat1PlaygroundYarnBody,
    _handleNekoIdleCat1PlaygroundCatClick,
    _registerNekoIdleCat1PlaygroundPhysicsBodies,
    _releaseNekoIdleCat1PlaygroundDropLifecycle,
    _removeNekoIdleCat1PlaygroundYarnBody,
    _stepNekoIdleCat1PlaygroundPhysics,
} from '../cat-playground/playground/runtime';
import {
    _createNekoIdleCat1PlaygroundQuestionBlockClone,
    _createNekoIdleDragSampleSession,
    _getNekoIdleCat1PlaygroundMoveTarget,
    _getNekoIdleCat1PlaygroundPairMoveTarget,
    _getNekoIdleCat1PlaygroundYarnTarget,
    _getNekoIdleDragReleaseVelocity,
    _isAnyNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundCatPresentationStable,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleReturnCatDragMovement,
    _reclampActiveNekoIdleCat1PlaygroundBodies,
    _recordNekoIdleDragSample,
    _startNekoIdleCat1PlaygroundPhysics,
    bindPlaygroundHandlers,
} from '../cat-playground/playground/scene';
import {
    _getNekoCatAppearanceUrls,
    _getNekoCatVoiceUrl,
    _nekoIdleCat1AmbientSoundState,
    _nekoIdleCat1QuestionMarkKeyboardState,
    _nekoIdleSleepSoundState,
} from './cat-resources';
import {
    AvatarButtonMixin,
    _cleanupFloatingButtonsEntrance,
    _removeFloatingButtonsElement,
    getNekoYuiGuideLockIconMaxTop,
    initCore,
    isNekoYuiGuideFloatingToolbarSuppressed,
    isNekoYuiGuideLockSpotlightSafeAreaActive,
    setNekoIdleCatAudioEnabled,
} from './core';
import {
    _getNekoDesktopVirtualElementRect,
    _getNekoDesktopVirtualRect,
    _getNekoDesktopVirtualViewportSize,
} from './viewport';

export const AVATAR_UI_BUTTONS_BASE_DOMAIN = 'avatar-ui-buttons-base' as const;
export const AVATAR_UI_BUTTONS_BASE_REQUIRED_GLOBALS: readonly string[] = Object.freeze([]);

const initializedWindows = new WeakSet<object>();

function ensureCatResourceRegistryReady(): void {
    const win: any = typeof window !== 'undefined' ? window : globalThis;
    const shellRegistry = win && win.__NEKO_APP_SHELL__;
    if (
        shellRegistry
        && typeof shellRegistry.hasDomain === 'function'
        && typeof shellRegistry.initDomain === 'function'
        && shellRegistry.hasDomain(CAT_RESOURCE_REGISTRY_DOMAIN)
    ) {
        shellRegistry.initDomain(CAT_RESOURCE_REGISTRY_DOMAIN);
        return;
    }
    initCatResourceRegistry(win);
}

function publishAvatarUiButtonsBaseGlobals(win: any): void {
    // Public AvatarButtonMixin and floating-control helpers
    win.AvatarButtonMixin = AvatarButtonMixin;
    win.isNekoYuiGuideFloatingToolbarSuppressed = isNekoYuiGuideFloatingToolbarSuppressed;
    win.isNekoYuiGuideLockSpotlightSafeAreaActive = isNekoYuiGuideLockSpotlightSafeAreaActive;
    win.getNekoYuiGuideLockIconMaxTop = getNekoYuiGuideLockIconMaxTop;
    win._removeNekoFloatingButtonsElement = _removeFloatingButtonsElement;
    win._cleanupNekoFloatingButtonsEntrance = _cleanupFloatingButtonsEntrance;

    // Cross-domain & external consumer contracts (consumed by home-extras,
    // desktop-window, ui, vrm-ui-buttons, visit, minimize-and-idle-dock)
    win._NEKO_GOODBYE_IDLE_APPEARANCE_CAT = _NEKO_GOODBYE_IDLE_APPEARANCE_CAT;
    win._NEKO_IDLE_TIER_CAT1 = _NEKO_IDLE_TIER_CAT1;
    win._getActiveNekoIdleReturnTier = _getActiveNekoIdleReturnTier;
    win._getNekoDesktopVirtualElementRect = _getNekoDesktopVirtualElementRect;
    win._getNekoDesktopVirtualRect = _getNekoDesktopVirtualRect;
    win._getNekoDesktopVirtualViewportSize = _getNekoDesktopVirtualViewportSize;
    win._getNekoGoodbyeIdleAppearance = _getNekoGoodbyeIdleAppearance;
    win._getNekoIdleCat1WalkingAssetUrl = _getNekoIdleCat1WalkingAssetUrl;
    win._isAnyNekoIdleReturnDragActionBlocking = _isAnyNekoIdleReturnDragActionBlocking;
    win._isAnyNekoIdleReturnPending = _isAnyNekoIdleReturnPending;
    win._isNekoIdleCat1PositionPresentationBusy = _isNekoIdleCat1PositionPresentationBusy;
    win._isNekoIdlePresentationTransitionActive = _isNekoIdlePresentationTransitionActive;
    win._isNekoIdleReturnDragActionBlocking = _isNekoIdleReturnDragActionBlocking;
    win._isNekoIdleReturnPending = _isNekoIdleReturnPending;
    win._normalizeNekoIdleReturnTier = _normalizeNekoIdleReturnTier;
    win._createNekoIdleDragSampleSession = _createNekoIdleDragSampleSession;
    win._getNekoIdleCat1PlaygroundViewportBottomPx = _getNekoIdleCat1PlaygroundViewportBottomPx;
    win._getNekoIdleCat1PlaygroundViewportLeftPx = _getNekoIdleCat1PlaygroundViewportLeftPx;
    win._getNekoIdleCat1PlaygroundViewportRightPx = _getNekoIdleCat1PlaygroundViewportRightPx;
    win._getNekoIdleCat1PlaygroundViewportTopPx = _getNekoIdleCat1PlaygroundViewportTopPx;
    win._getNekoIdleDragReleaseVelocity = _getNekoIdleDragReleaseVelocity;
    win._isAnyNekoIdleCat1PlaygroundDropActive = _isAnyNekoIdleCat1PlaygroundDropActive;
    win._isNekoIdleCat1PlaygroundEntryOrDropActive = _isNekoIdleCat1PlaygroundEntryOrDropActive;
    win._isNekoIdleReturnCatDragMovement = _isNekoIdleReturnCatDragMovement;
    win._recordNekoIdleDragSample = _recordNekoIdleDragSample;
    win._setNekoIdleCat1PlaygroundBodyPosition = _setNekoIdleCat1PlaygroundBodyPosition;
    win._startNekoIdleCat1PlaygroundPhysics = _startNekoIdleCat1PlaygroundPhysics;
    win._syncNekoIdleCat1PlaygroundCatVisibleInsets = _syncNekoIdleCat1PlaygroundCatVisibleInsets;
    win._isAnyNekoIdleCat1IndependentActionActive = _isAnyNekoIdleCat1IndependentActionActive;
    win._clearNekoIdleCat1EdgePeek = _clearNekoIdleCat1EdgePeek;
    win._getNekoIdleReturnContainerFromButton = _getNekoIdleReturnContainerFromButton;
    win._getNekoIdleReturnCurrentArtUrl = _getNekoIdleReturnCurrentArtUrl;
    win._isNekoIdleCat1EdgePeekActive = _isNekoIdleCat1EdgePeekActive;
    win._isNekoIdleCompactSurfaceDragging = _isNekoIdleCompactSurfaceDragging;
    win._dispatchNekoIdleReturnBallManualMove = _dispatchNekoIdleReturnBallManualMove;
    win._recordNekoDesktopCatWalkStep = _recordNekoDesktopCatWalkStep;
    win._setNekoIdleCat1ContainerPosition = _setNekoIdleCat1ContainerPosition;
    win._setNekoIdleReturnArtSource = _setNekoIdleReturnArtSource;
    win._settleNekoDesktopCatWalk = _settleNekoDesktopCatWalk;
}

/**
 * Opt-in white-box bridge for Chromium browser tests. Never populated in
 * production (strictly gated on `win.__NEKO_ENABLE_AVATAR_BASE_TEST_BRIDGE__ === true`).
 */
function publishAvatarUiButtonsBaseTestBridge(win: any): void {
    if (!win || win.__NEKO_ENABLE_AVATAR_BASE_TEST_BRIDGE__ !== true) {
        return;
    }
    const bridge: Record<string, unknown> = {
        avatarBaseState,
        // floating-controls/constants.ts
        _NEKO_CAT_MIND_ACTION_IDS,
        _NEKO_IDLE_RETURN_TRANSITION_MS,
        _NEKO_IDLE_CAT1_TARGET_KIND_COMPACT_TOP_EDGE,
        _NEKO_IDLE_RETURN_DRAG_PENDING_CLASS,
        _NEKO_IDLE_THOUGHT_BUBBLE_CATNIP_POUCH_URL,
        _NEKO_IDLE_THOUGHT_BUBBLE_FISH_COOKIE_URL,
        // Floating controls and shared resources
        _removeFloatingButtonsElement,
        _getNekoCatVoiceUrl,
        _getNekoCatAppearanceUrls,
        _nekoIdleSleepSoundState,
        _nekoIdleCat1AmbientSoundState,
        _nekoIdleCat1QuestionMarkKeyboardState,
        setNekoIdleCatAudioEnabled,
        // cat-playground/idle-actions-and-audio.ts
        _getNekoIdleCat1EatActionState,
        _getNekoIdleCat1EatActionAssetUrl,
        _isNekoIdleCat1EatActionActive,
        _playNekoIdleCat1EatAction,
        _getNekoIdleCat1VisualActionProfile,
        _getNekoIdleVisualActionTier,
        _getNekoIdleCat1VisualActionState,
        _isNekoIdleCat1VisualActionActive,
        _getNekoIdleCat1VisualActionAssetUrl,
        _cancelNekoIdleCat1VisualAction,
        _playNekoIdleCat1VisualAction,
        _getNekoIdleCat1StretchActionState,
        _isNekoIdleCat1StretchActionActive,
        _playNekoIdleCat1StretchAction,
        _requestNekoIdleCat1HissStretchPresentation,
        _getNekoIdleCat1PlayActionState,
        _isNekoIdleCat1PlayActionActive,
        _isNekoIdleCat1PlaygroundMoveActive,
        _playNekoIdleCat1PlayAction,
        _clearNekoIdleThoughtBubble,
        _showNekoIdleThoughtBubbleForSound,
        _playNekoIdleSleepSound,
        _playNekoIdleCat1AmbientSound,
        _stopNekoIdleCat1AmbientSound,
        _playNekoIdleCat1SoundReaction,
        // cat-playground/idle-assets-and-question.ts
        _getNekoIdleReturnAssetUrl,
        _getNekoIdleReturnClickAssetUrl,
        _getNekoIdleCat1StretchAssetUrl,
        _getNekoIdleCat1VisualActionAssetUrlForSlot,
        _getNekoIdleThoughtBubbleItemAssetUrl,
        _playNekoIdleSound,
        _getNekoCatMindActionResultEventName,
        _playNekoCatMindVisualAction,
        _playNekoCatMindIdleRandomVisualAction,
        _isNekoCatMindResting,
        _storeNekoIdleCat1PlaygroundQuestionBlockClone,
        // cat-playground/idle-drag-and-subactions.ts
        _getNekoIdleAnimationDurationMs,
        _isNekoIdleAnimationRestartUrlForSource,
        _isNekoIdleReturnDragActionActive,
        _getNekoIdleCat1Journey,
        _cancelNekoIdleCat1Journey,
        // cat-playground/idle-journey-and-presentation.ts
        _syncNekoIdleCat1PlaygroundJourney,
        _finishNekoIdleCat1Walk,
        _startNekoIdleCat1PairMove,
        _syncNekoIdleCat1Journey,
        _playNekoIdleHoverArt,
        _applyNekoIdleReturnPresentation,
        // cat-playground/idle-playground.ts
        _releaseNekoIdleCat1PlaygroundDropLifecycle,
        _removeNekoIdleCat1PlaygroundYarnBody,
        _switchNekoIdleCat1PlaygroundToVisitMode,
        _releaseAllNekoIdleCat1PlaygroundDropLifecycles,
        _isNekoIdleCat1PlaygroundCatPresentationStable,
        _applyNekoIdleCat1PlaygroundWorkArea,
        _reclampActiveNekoIdleCat1PlaygroundBodies,
        _createNekoIdleCat1PlaygroundPhysicsBody,
        _createNekoIdleCat1PlaygroundQuestionBlockClone,
        _attachNekoIdleCat1PlaygroundYarnBody,
        _registerNekoIdleCat1PlaygroundPhysicsBodies,
        _getNekoIdleCat1PlaygroundMoveTarget,
        _getNekoIdleCat1PlaygroundYarnTarget,
        _getNekoIdleCat1PlaygroundPairMoveTarget,
        _updateNekoIdleCat1PlaygroundBodyBounds,
        _handleNekoIdleCat1PlaygroundCatClick,
        _startNekoIdleCat1PlaygroundDrop,
    };
    Object.defineProperties(bridge, {
        _nekoIdleCompactSurfaceDragging: {
            enumerable: true,
            configurable: true,
            get: () => avatarBaseState.compactSurfaceDragging,
            set: (value: boolean) => {
                avatarBaseState.compactSurfaceDragging = Boolean(value);
            },
        },
        _NEKO_IDLE_CAT1_PLAY_ASSET_URL: {
            enumerable: true,
            configurable: true,
            get: () => avatarBaseState.playAssetUrl,
        },
    });
    win.__NEKO_AVATAR_BASE_TEST_INTERNALS__ = bridge;
}

export function initAvatarUiButtonsBaseDomain(): void {
    const win: any = typeof window !== 'undefined' ? window : globalThis;
    if (win && typeof win === 'object' && initializedWindows.has(win)) {
        return;
    }

    ensureCatResourceRegistryReady();
    bindPlaygroundHandlers({
        stepPhysics: _stepNekoIdleCat1PlaygroundPhysics,
        onQuestionBlockClick: _handleNekoIdleCat1PlaygroundQuestionBlockCloneClick,
    });
    bindJourneyActions({
        playYarn: _playNekoIdleCat1PlayAction,
        stretch: _playNekoIdleCat1StretchAction,
        syncPlayground: _syncNekoIdleCat1PlaygroundBasicPresentation,
    });
    initCore();
    initIdleAssetsAndQuestion();
    initIdlePlayground();
    initIdleActionsAndAudio();
    initIdleDragAndSubactions();
    initIdleJourneyAndPresentation();
    initIdleCatMindObservations();
    initMethodsSetup();
    initMethodsButtons();
    initMethodsReturn();
    initMethodsStateAndCleanup();
    publishAvatarUiButtonsBaseGlobals(win);
    publishAvatarUiButtonsBaseTestBridge(win);

    if (win && typeof win === 'object') {
        initializedWindows.add(win);
    }
}

export function registerAvatarUiButtonsBaseDomain(registry: AppShellRegistry): void {
    registry.registerDomain(AVATAR_UI_BUTTONS_BASE_DOMAIN, {
        requiresGlobals: AVATAR_UI_BUTTONS_BASE_REQUIRED_GLOBALS,
        init: initAvatarUiButtonsBaseDomain,
    });
}

export {
    AvatarButtonMixin,
    initCore,
    initIdleAssetsAndQuestion,
    initIdlePlayground,
    initIdleActionsAndAudio,
    initIdleDragAndSubactions,
    initIdleJourneyAndPresentation,
    initIdleCatMindObservations,
    initMethodsSetup,
    initMethodsButtons,
    initMethodsReturn,
    initMethodsStateAndCleanup,
};
