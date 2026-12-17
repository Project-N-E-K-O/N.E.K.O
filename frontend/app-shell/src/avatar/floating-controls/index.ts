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
    _NEKO_GOODBYE_IDLE_APPEARANCE_CAT,
    _NEKO_IDLE_TIER_CAT1,
} from './constants';
import {
    AvatarButtonMixin,
    _cleanupFloatingButtonsEntrance,
    _getActiveNekoIdleReturnTier,
    _getNekoDesktopVirtualElementRect,
    _getNekoDesktopVirtualRect,
    _getNekoDesktopVirtualViewportSize,
    _removeFloatingButtonsElement,
    getNekoYuiGuideLockIconMaxTop,
    initCore,
    isNekoYuiGuideFloatingToolbarSuppressed,
    isNekoYuiGuideLockSpotlightSafeAreaActive,
} from './core';
import {
    _getNekoGoodbyeIdleAppearance,
    _getNekoIdleCat1WalkingAssetUrl,
    _isAnyNekoIdleReturnDragActionBlocking,
    _isAnyNekoIdleReturnPending,
    _isNekoIdleCat1PositionPresentationBusy,
    _isNekoIdlePresentationTransitionActive,
    _isNekoIdleReturnDragActionBlocking,
    _isNekoIdleReturnPending,
    _normalizeNekoIdleReturnTier,
    initIdleAssetsAndQuestion,
} from '../cat-playground/idle-assets-and-question';
import {
    _createNekoIdleDragSampleSession,
    _getNekoIdleCat1PlaygroundViewportBottomPx,
    _getNekoIdleCat1PlaygroundViewportLeftPx,
    _getNekoIdleCat1PlaygroundViewportRightPx,
    _getNekoIdleCat1PlaygroundViewportTopPx,
    _getNekoIdleDragReleaseVelocity,
    _isAnyNekoIdleCat1PlaygroundDropActive,
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleReturnCatDragMovement,
    _recordNekoIdleDragSample,
    _setNekoIdleCat1PlaygroundBodyPosition,
    _startNekoIdleCat1PlaygroundPhysics,
    _syncNekoIdleCat1PlaygroundCatVisibleInsets,
    initIdlePlayground,
} from '../cat-playground/idle-playground';
import {
    _isAnyNekoIdleCat1IndependentActionActive,
    initIdleActionsAndAudio,
} from '../cat-playground/idle-actions-and-audio';
import {
    _clearNekoIdleCat1EdgePeek,
    _getNekoIdleReturnContainerFromButton,
    _getNekoIdleReturnCurrentArtUrl,
    _isNekoIdleCat1EdgePeekActive,
    _isNekoIdleCompactSurfaceDragging,
    initIdleDragAndSubactions,
} from '../cat-playground/idle-drag-and-subactions';
import {
    _dispatchNekoIdleReturnBallManualMove,
    _recordNekoDesktopCatWalkStep,
    _setNekoIdleCat1ContainerPosition,
    _setNekoIdleReturnArtSource,
    _settleNekoDesktopCatWalk,
    initIdleJourneyAndPresentation,
} from '../cat-playground/idle-journey-and-presentation';
import { initIdleCatMindObservations } from '../cat-playground/idle-cat-mind-observations';
import { initMethodsSetup } from './methods-setup';
import { initMethodsButtons } from './methods-buttons';
import { initMethodsReturn } from './methods-return';
import { initMethodsStateAndCleanup } from './methods-state-and-cleanup';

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

export function initAvatarUiButtonsBaseDomain(): void {
    const win: any = typeof window !== 'undefined' ? window : globalThis;
    if (win && typeof win === 'object' && initializedWindows.has(win)) {
        return;
    }

    ensureCatResourceRegistryReady();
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
