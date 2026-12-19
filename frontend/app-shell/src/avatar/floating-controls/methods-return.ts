/**
 * frontend/app-shell/src/avatar/floating-controls/methods-return.ts
 * Migrated 1:1 from static/avatar/avatar-ui-buttons/methods-return.js (Track 1B-C4b).
 * Strictly zero top-level side effects: runtime initialization runs only when
 * `initMethodsReturn()` executes via `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-base')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import {
    _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
    _NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL,
    _NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS,
    _NEKO_IDLE_TIER_CAT1,
    _NEKO_IDLE_TIER_CAT2,
    _NEKO_IDLE_TIER_CAT3,
} from './constants';
import { _cancelNekoIdleCat1Journey } from '../cat-playground/drag/journey-state';
import {
    _getNekoIdleReturnButtonFromContainer,
    _isNekoIdleCat1EdgePeekActive,
} from '../cat-playground/drag/return-controls';
import {
    _cancelNekoIdleCat1EatAction,
    _cancelNekoIdleCat1PlayAction,
    _cancelNekoIdleCat1StretchAction,
    _cancelNekoIdleCat1VisualAction,
    _handleNekoIdleThoughtBubbleClick,
} from '../cat-playground/idle-actions-and-audio';
import {
    _applyNekoIdleCat1EdgePeekAfterDrag,
    _finishNekoIdleReturnDragAction,
    _restoreNekoIdleCat1EdgePeekBeforeDrag,
} from '../cat-playground/idle-drag-and-subactions';
import {
    _dispatchNekoIdleReturnBallManualMove,
    _readNekoAutoGoodbyeVisualTier,
} from '../cat-playground/idle-journey-and-presentation';
import { _isNekoCatMindTransitionActive } from '../cat-playground/interaction/action-events';
import {
    _getNekoIdleReturnAssetUrl,
    _getNekoIdleReturnAssetVersionSuffix,
    _getNekoIdleThoughtBubbleBgAssetUrl,
    _getNekoIdleThoughtBubbleItemAssetUrl,
    _isNekoGoodbyeIdleBallButton,
    _isNekoIdleThoughtBubbleEventHit,
    _normalizeNekoIdleReturnTier,
} from '../cat-playground/interaction/assets-and-sound';
import { _clearNekoIdleCat1QuestionMark } from '../cat-playground/interaction/question-mark';
import { _applyNekoIdleReturnPresentation } from '../cat-playground/journey/presentation-bridge';
import {
    _finishNekoIdleHoverArtAfterPlayback,
    _playNekoIdleHoverArt,
    _setNekoIdleHoverSource,
} from '../cat-playground/journey/walk';
import {
    _dispatchNekoIdleReturnClickFromButton,
    _guardNekoVisitCatReturn,
    _handleNekoIdleCat1PlaygroundCatClick,
} from '../cat-playground/playground/runtime';
import {
    _isNekoIdleCat1PlaygroundEntryOrDropActive,
    _isNekoIdleReturnCatDragMovement,
    _prepareNekoIdleCat1PlaygroundBubbleInputHandoff,
} from '../cat-playground/playground/scene';
import { AvatarButtonMixin } from './core';
import { _getNekoDesktopVirtualViewportSize } from './viewport';

export function _getNekoIdleReturnDragGrabOffset(point?: any, rect?: any, coordinateSpace: any = 'virtual') {
    const useLocalSpace = coordinateSpace === 'local';
    const pointX = Number(point && (useLocalSpace ? point.localX : point.virtualX));
    const pointY = Number(point && (useLocalSpace ? point.localY : point.virtualY));
    return {
        x: pointX - Number(rect && rect.left),
        y: pointY - Number(rect && rect.top)
    };
}


export function _getNekoIdleReturnDragGlobalScreenPoint(screenPoint?: any, cropState: any = null) {
    if (!screenPoint || typeof screenPoint !== 'object') return null;
    const readFinite = (value?: any) => (
        value !== null && value !== undefined && Number.isFinite(Number(value))
            ? Number(value)
            : NaN
    );
    const cropBounds = cropState && cropState.cropBounds ? cropState.cropBounds : null;
    const cropX = readFinite(cropBounds && cropBounds.x);
    const cropY = readFinite(cropBounds && cropBounds.y);
    const localX = readFinite(screenPoint.x);
    const localY = readFinite(screenPoint.y);
    let screenX = readFinite(screenPoint.screenX);
    let screenY = readFinite(screenPoint.screenY);
    if (!Number.isFinite(screenX) && Number.isFinite(localX)) {
        screenX = Number.isFinite(cropX) ? localX + cropX : localX;
    }
    if (!Number.isFinite(screenY) && Number.isFinite(localY)) {
        screenY = Number.isFinite(cropY) ? localY + cropY : localY;
    }
    if (!Number.isFinite(screenX) || !Number.isFinite(screenY)) return null;
    return { x: screenX, y: screenY };
}


export function _canNekoIdleReturnDragUseGlobalCursor(runtime?: any, electronScreen?: any, cropCoordinateActive?: any) {
    return !!(
        cropCoordinateActive &&
        runtime &&
        runtime.canReadGlobalCursorScreenPoint === true &&
        electronScreen &&
        typeof electronScreen.getCursorPoint === 'function'
    );
}


export function _shouldNekoIdleReturnDragIgnoreMissingMouseButtons(runtime?: any, pointerType?: any, usesGlobalCursor?: any) {
    return !!(
        pointerType === 'mouse' &&
        runtime &&
        runtime.isWayland === true &&
        !usesGlobalCursor
    );
}


export function _getNekoIdleReturnDragContinuousVirtualPoint(
    previousPoint?: any,
    absolutePoint?: any,
    movementX?: any,
    movementY?: any,
    maxMovementPerEvent: any = 160,
    reconcileTolerance: any = 12
) {
    if (!absolutePoint || typeof absolutePoint !== 'object') return absolutePoint;
    const readFinite = (value?: any) => (
        value !== null && value !== undefined && Number.isFinite(Number(value))
            ? Number(value)
            : NaN
    );
    const previousX = readFinite(previousPoint && previousPoint.virtualX);
    const previousY = readFinite(previousPoint && previousPoint.virtualY);
    const absoluteX = readFinite(absolutePoint.virtualX);
    const absoluteY = readFinite(absolutePoint.virtualY);
    if (!Number.isFinite(previousX) || !Number.isFinite(previousY)) {
        return absolutePoint;
    }

    const dx = readFinite(movementX);
    const dy = readFinite(movementY);
    const limit = Math.max(1, Number(maxMovementPerEvent) || 160);
    const tolerance = Math.max(0, Number(reconcileTolerance) || 0);
    let virtualX = previousX;
    let virtualY = previousY;
    let continuityBasis = 'hold';

    if (Number.isFinite(dx) && Number.isFinite(dy) &&
        Math.max(Math.abs(dx), Math.abs(dy)) <= limit) {
        const relativeX = previousX + dx;
        const relativeY = previousY + dy;
        const absoluteMatchesMovement = Number.isFinite(absoluteX) &&
            Number.isFinite(absoluteY) &&
            Math.max(
                Math.abs(absoluteX - relativeX),
                Math.abs(absoluteY - relativeY)
            ) <= tolerance;
        virtualX = absoluteMatchesMovement ? absoluteX : relativeX;
        virtualY = absoluteMatchesMovement ? absoluteY : relativeY;
        continuityBasis = absoluteMatchesMovement ? 'absolute-reconciled' : 'movement';
    } else if (Number.isFinite(absoluteX) && Number.isFinite(absoluteY) &&
        Math.max(
            Math.abs(absoluteX - previousX),
            Math.abs(absoluteY - previousY)
        ) <= limit) {
        virtualX = absoluteX;
        virtualY = absoluteY;
        continuityBasis = 'absolute-fallback';
    }

    return {
        ...absolutePoint,
        virtualX: virtualX,
        virtualY: virtualY,
        continuityBasis: continuityBasis
    };
}


// Formal manual context-menu adapter. These user-requested presentation-only
// actions are independent weighted samples and deliberately bypass Cat Mind's
// autonomous scoring/cooldown state.
const _NEKO_IDLE_CAT1_VISUAL_ACTION_OTHER_RANDOM_REQUESTS = Object.freeze([
    'requestCat1Cosplay1',
    'requestCat1Change',
    'requestCat1Cosplay2',
    'requestCat1LionDance',
    'requestCat1Wave'
]);

const _NEKO_IDLE_CAT1_VISUAL_ACTION_PRIMARY_REQUEST = 'requestCat1Stroke';


export function _pickNekoIdleCat1VisualActionContextMenuRequest() {
    const roll = Math.random();
    if (roll < 0.5) return _NEKO_IDLE_CAT1_VISUAL_ACTION_PRIMARY_REQUEST;
    const otherCount = _NEKO_IDLE_CAT1_VISUAL_ACTION_OTHER_RANDOM_REQUESTS.length;
    const otherIndex = Math.floor(roll * otherCount * 2) - otherCount;
    return _NEKO_IDLE_CAT1_VISUAL_ACTION_OTHER_RANDOM_REQUESTS[otherIndex];
}


export function _handleNekoIdleSleepTierScaredContextMenu(button?: any, event?: any) {
    if (!button || !event || event.button !== 2) return false;
    if (_isNekoIdleThoughtBubbleEventHit(button, event)) return false;
    if (_isNekoGoodbyeIdleBallButton(button)) return false;
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (tier !== _NEKO_IDLE_TIER_CAT2 && tier !== _NEKO_IDLE_TIER_CAT3) return false;
    if (_isNekoCatMindTransitionActive(button)) return false;

    const presentation = window.NekoCatIdlePresentation;
    const request = presentation && presentation.requestCat1Scared;
    const autoGoodbye = window.nekoAutoGoodbye;
    if (typeof request !== 'function' || !autoGoodbye ||
        typeof autoGoodbye.demoteVisualTierToCat1 !== 'function') return false;

    const started = request.call(presentation, {
        animateEntry: true,
        button,
        userInitiated: true,
        prepareCat1: () => autoGoodbye.demoteVisualTierToCat1(
            'cat-contextmenu-demotion',
            'cat1-scared-action'
        ) === true
    }) === true;
    if (!started) return false;
    event.preventDefault();
    event.stopPropagation();
    return true;
}


export function _handleNekoIdleCat1VisualActionRandomContextMenu(button?: any, event?: any) {
    if (!button || !event || event.button !== 2) return false;
    if (_isNekoIdleThoughtBubbleEventHit(button, event)) return false;
    if (_isNekoGoodbyeIdleBallButton(button)) return false;
    const tier = _normalizeNekoIdleReturnTier(button.getAttribute('data-neko-idle-tier'));
    if (tier !== _NEKO_IDLE_TIER_CAT1) return false;

    const presentation = window.NekoCatIdlePresentation;
    if (window.nekoCatMind?.recordCatBodyPoke?.() &&
        presentation?.requestCat1Hiss?.({ button, interaction: 'contextmenu' })) {
        event.preventDefault();
        event.stopPropagation();
        return true;
    }
    const requestName = _pickNekoIdleCat1VisualActionContextMenuRequest();
    const request = presentation && presentation[requestName];
    if (typeof request !== 'function') return false;

    const started = request.call(presentation, { button, userInitiated: true, contextMenu: true }) === true;
    if (!started) return false;
    event.preventDefault();
    event.stopPropagation();
    return true;
}


const _NEKO_IDLE_RETURN_ART_RETRY_DELAYS_MS = Object.freeze([500, 1500, 4000]);


// The return button art is reassigned from many places and most of them do not
// watch for load failures. One failed load (a dropped connection, a truncated
// multi-MB animation) would otherwise leave Chromium's broken-image icon with
// the alt text until some later action happens to change the source. Retry the
// same source a few times; give up as soon as anything else changes it.
export function _installNekoIdleReturnArtLoadRetry(art?: any, button?: any) {
    if (!art || typeof art.addEventListener !== 'function' || art.__nekoIdleReturnArtRetryInstalled) return;
    art.__nekoIdleReturnArtRetryInstalled = true;
    art.__nekoIdleReturnArtRetrySrc = '';
    art.__nekoIdleReturnArtRetryCount = 0;
    art.__nekoIdleReturnArtRetryTimer = 0;
    art.addEventListener('load', () => {
        // Something else may have re-assigned the failed source and it loaded
        // fine; a still-queued retry would then reload a healthy image and
        // restart its animation.
        if (art.__nekoIdleReturnArtRetryTimer) {
            clearTimeout(art.__nekoIdleReturnArtRetryTimer);
            art.__nekoIdleReturnArtRetryTimer = 0;
        }
        art.__nekoIdleReturnArtRetrySrc = '';
        art.__nekoIdleReturnArtRetryCount = 0;
    });
    art.addEventListener('error', () => {
        const failedSrc = art.getAttribute('src') || '';
        if (!failedSrc) return;
        const basePath = window.NekoCatResourceRegistry?.getStatePoseBaseUrl?.(failedSrc);
        // Owners compare full asset URLs, including the version query.
        const baseSrc = basePath ? basePath + _getNekoIdleReturnAssetVersionSuffix() : '';
        if (baseSrc) {
            if (art.__nekoIdleHoverSrc === failedSrc) {
                const fallback = art.__nekoIdleHoverFallback?.() || baseSrc;
                art.__nekoIdleHoverFallback = null;
                _setNekoIdleHoverSource(art, fallback);
                // An early mouseleave may already have scheduled the failed image's end.
                if (art.__nekoIdleHoverTimer) _finishNekoIdleHoverArtAfterPlayback(art, art.__nekoIdleHoverTier);
            } else {
                if (button) button.__nekoFailedIdleMoodSrc = failedSrc;
                art.src = baseSrc;
            }
            return;
        }
        if (art.__nekoIdleReturnArtRetrySrc !== failedSrc) {
            art.__nekoIdleReturnArtRetrySrc = failedSrc;
            art.__nekoIdleReturnArtRetryCount = 0;
        }
        const attempt = art.__nekoIdleReturnArtRetryCount;
        const maxAttempts = _NEKO_IDLE_RETURN_ART_RETRY_DELAYS_MS.length;
        if (attempt >= maxAttempts) {
            console.warn('[NekoIdle] return button art still fails to load after retries:', failedSrc);
            return;
        }
        art.__nekoIdleReturnArtRetryCount = attempt + 1;
        console.warn(`[NekoIdle] return button art failed to load, retry ${attempt + 1}/${maxAttempts}:`, failedSrc);
        if (art.__nekoIdleReturnArtRetryTimer) {
            clearTimeout(art.__nekoIdleReturnArtRetryTimer);
        }
        art.__nekoIdleReturnArtRetryTimer = setTimeout(() => {
            art.__nekoIdleReturnArtRetryTimer = 0;
            if ((art.getAttribute('src') || '') !== failedSrc) return;
            // The button was torn down meanwhile; do not download for a
            // detached image.
            if (art.isConnected === false) return;
            // The same source was re-assigned meanwhile and is still loading
            // (a broken image reports complete === true); do not interrupt that
            // download. If it fails too, its error event schedules the next try,
            // so give back the attempt this skipped retry did not use.
            if (art.complete === false) {
                art.__nekoIdleReturnArtRetryCount = Math.max(0, art.__nekoIdleReturnArtRetryCount - 1);
                return;
            }
            // Re-assigning an identical value is not guaranteed to restart the
            // fetch, so drop the attribute first.
            art.removeAttribute('src');
            art.src = failedSrc;
        }, _NEKO_IDLE_RETURN_ART_RETRY_DELAYS_MS[attempt]);
    });
}

export function initMethodsReturn(): void {
    Object.assign(AvatarButtonMixin.methods, {
        returnButton(ManagerPrototype?: any, _prefix?: any, _options?: any) {
            ManagerPrototype.createReturnButton = function(this: any) {
                const opts = this._avatarButtonOptions;
                const currentTier = _readNekoAutoGoodbyeVisualTier();

                const returnButtonContainer = document.createElement('div');
                returnButtonContainer.id = opts.returnContainerId;
                returnButtonContainer.className = 'neko-idle-return-button-container';
                Object.assign(returnButtonContainer.style, {
                    position: 'fixed',
                    top: '0',
                    left: '0',
                    transform: 'none',
                    zIndex: _NEKO_IDLE_RETURN_DEFAULT_Z_INDEX,
                    pointerEvents: 'auto',
                    display: 'none'
                });

                const returnBtn = document.createElement('div');
                returnBtn.id = opts.returnBtnId;
                returnBtn.className = `${opts.returnBtnClass} neko-idle-return-btn`;
                returnBtn.title = window.t ? window.t('buttons.return') : '请她回来';
                returnBtn.setAttribute('data-i18n-title', 'buttons.return');
                returnBtn.setAttribute('data-neko-idle-tier', currentTier);

                const returnArt = document.createElement('img');
                returnArt.className = 'neko-idle-return-art';
                _installNekoIdleReturnArtLoadRetry(returnArt, returnBtn);
                const initialReturnArtUrl = _getNekoIdleReturnAssetUrl(currentTier);
                if (initialReturnArtUrl) returnArt.src = initialReturnArtUrl;
                returnArt.alt = window.t ? window.t('buttons.return') : '请她回来';
                returnArt.draggable = false;
                Object.assign(returnArt.style, {
                    width: '100%',
                    height: '100%',
                    objectFit: 'contain',
                    pointerEvents: 'none',
                    userSelect: 'none',
                    display: 'block',
                    transition: 'transform 0.18s ease, filter 0.18s ease, opacity 0.18s ease'
                });

                Object.assign(returnBtn.style, {
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    cursor: 'pointer',
                    userSelect: 'none',
                    pointerEvents: 'auto',
                    position: 'relative'
                });

                returnBtn.addEventListener('mouseenter', (event?: any) => {
                    if (_isNekoIdleThoughtBubbleEventHit(returnBtn, event)) return;
                    const tier = returnBtn.getAttribute('data-neko-idle-tier');
                    if (tier && tier !== 'none') {
                        _playNekoIdleHoverArt(returnArt, tier, { userInitiated: true });
                    }
                });

                returnBtn.addEventListener('mouseleave', () => {
                    if (!(returnArt as any).__nekoIdleHoverSrc) return;
                    // The active thought bubble is a child of the return button. When its
                    // pop animation disables pointer events, Chromium emits the button's
                    // real mouseleave at the bubble coordinates. Reusing the bubble hit
                    // guard here would suppress the only hover-completion signal.
                    const tier = returnBtn.getAttribute('data-neko-idle-tier');
                    if (tier && tier !== 'none') {
                        _finishNekoIdleHoverArtAfterPlayback(returnArt, tier);
                    }
                });

                returnBtn.addEventListener('contextmenu', (event?: any) => {
                    if (_handleNekoIdleSleepTierScaredContextMenu(returnBtn, event)) return;
                    _handleNekoIdleCat1VisualActionRandomContextMenu(returnBtn, event);
                });

                // A bubble press can outlive a switch back to ordinary cat mode.
                // A new ordinary press must not inherit its click suppression.
                returnBtn.addEventListener('pointerdown', (event?: any) => {
                    _prepareNekoIdleCat1PlaygroundBubbleInputHandoff(returnBtn, event);
                });
                returnBtn.addEventListener('click', (e?: any) => {
                    if (_isNekoIdleThoughtBubbleEventHit(returnBtn, e)) {
                        e.preventDefault();
                        e.stopPropagation();
                        return;
                    }
                    if (_handleNekoIdleCat1PlaygroundCatClick(returnBtn, e)) {
                        return;
                    }
                    if (
                        returnButtonContainer.getAttribute('data-dragging') === 'true' ||
                        returnButtonContainer.getAttribute('data-dragging') === 'pending' ||
                        returnButtonContainer.getAttribute('data-neko-return-click-suppressed') === 'true' ||
                        returnButtonContainer.getAttribute('data-neko-model-cat-transitioning') === 'cat-to-model' ||
                        (typeof window.isNekoModelCatTransitionActive === 'function' && window.isNekoModelCatTransitionActive())
                    ) {
                        e.preventDefault();
                        e.stopPropagation();
                        return;
                    }
                    e.stopPropagation();
                    const commitReturn = () => {
                        const desktopInteractions = window.NekoDesktopWindowInteractions;
                        if (desktopInteractions && typeof desktopInteractions.cancel === 'function') {
                            desktopInteractions.cancel(returnBtn, {
                                reason: 'return-click',
                                restoreArt: false
                            });
                        } else {
                            [window.NekoDesktopWindowTopEdgePerch, window.NekoDesktopWindowEdgePeek].forEach((runner?: any) => {
                                if (runner && typeof runner.cancel === 'function') {
                                    runner.cancel(returnBtn, {
                                        reason: 'return-click',
                                        restoreArt: false
                                    });
                                }
                            });
                        }
                        window.NekoDesktopWindowGravity?.cancel(returnBtn);
                        _clearNekoIdleCat1QuestionMark(returnBtn);
                        _cancelNekoIdleCat1EatAction(returnBtn, { restoreArt: false });
                        _cancelNekoIdleCat1VisualAction(returnBtn, { restoreArt: false, reason: 'return-click' });
                        _cancelNekoIdleCat1StretchAction(returnBtn, { restoreArt: false });
                        _cancelNekoIdleCat1PlayAction(returnBtn, { restoreArt: false });
                        _finishNekoIdleReturnDragAction(returnBtn, { restoreArt: false });
                        _cancelNekoIdleCat1Journey(returnBtn);
                        _dispatchNekoIdleReturnClickFromButton(returnBtn);
                    };
                    if (!_guardNekoVisitCatReturn(commitReturn)) {
                        commitReturn();
                    }
                });

                const thoughtBubble = document.createElement('span');
                thoughtBubble.className = 'neko-idle-thought-bubble';
                thoughtBubble.setAttribute('role', 'button');
                thoughtBubble.setAttribute('tabindex', '-1');
                const thoughtBubbleAriaLabel = typeof window.t === 'function'
                    ? window.t('buttons.thoughtBubblePop')
                    : 'Pop thought bubble';
                thoughtBubble.setAttribute('aria-label', thoughtBubbleAriaLabel);
                thoughtBubble.setAttribute('data-i18n-aria', 'buttons.thoughtBubblePop');
                Object.assign(thoughtBubble.style, {
                    position: 'absolute',
                    userSelect: 'none'
                });
                const stopThoughtBubblePointerStart = (event?: any) => {
                    event.preventDefault();
                    event.stopPropagation();
                };
                thoughtBubble.addEventListener('mousedown', stopThoughtBubblePointerStart);
                thoughtBubble.addEventListener('touchstart', stopThoughtBubblePointerStart, { passive: false });
                thoughtBubble.addEventListener('touchend', (event?: any) => {
                    _handleNekoIdleThoughtBubbleClick(returnBtn, event);
                }, { passive: false });
                thoughtBubble.addEventListener('click', (event?: any) => {
                    _handleNekoIdleThoughtBubbleClick(returnBtn, event);
                });
                thoughtBubble.addEventListener('keydown', (event?: any) => {
                    if (event.key !== 'Enter' && event.key !== ' ') return;
                    _handleNekoIdleThoughtBubbleClick(returnBtn, event);
                });

                const thoughtBubbleBg = document.createElement('img');
                thoughtBubbleBg.className = 'neko-idle-thought-bubble-bg';
                thoughtBubbleBg.src = _getNekoIdleThoughtBubbleBgAssetUrl(_NEKO_IDLE_THOUGHT_BUBBLE_ASSET_URL);
                thoughtBubbleBg.alt = '';
                thoughtBubbleBg.draggable = false;

                const thoughtBubbleItem = document.createElement('img');
                thoughtBubbleItem.className = 'neko-idle-thought-bubble-item';
                thoughtBubbleItem.src = _getNekoIdleThoughtBubbleItemAssetUrl(_NEKO_IDLE_THOUGHT_BUBBLE_ITEM_ASSET_URLS[0]);
                thoughtBubbleItem.alt = '';
                thoughtBubbleItem.draggable = false;

                thoughtBubble.appendChild(thoughtBubbleBg);
                thoughtBubble.appendChild(thoughtBubbleItem);

                const hitArea = document.createElement('div');
                hitArea.className = 'neko-idle-return-hit-area';
                hitArea.setAttribute('aria-hidden', 'true');

                returnBtn.appendChild(returnArt);
                returnBtn.appendChild(hitArea);
                returnBtn.appendChild(thoughtBubble);
                returnButtonContainer.appendChild(returnBtn);
                document.body.appendChild(returnButtonContainer);
                window.NekoCatArtInput?.attach(returnBtn, hitArea);
                this._returnButtonContainer = returnButtonContainer;
                _applyNekoIdleReturnPresentation(returnBtn, currentTier);
                // Keep the DOM drag owner available on every platform. The native
                // capture listener still stops ordinary multi-window drags before
                // they reach it; cat visits deliberately release that capture so
                // only the local cat moves inside the shared Pet window.
                this._setupReturnButtonDrag(returnButtonContainer);

                return returnButtonContainer;
            };

            /**
             * 设置返回按钮拖拽功能
             */
            ManagerPrototype._setupReturnButtonDrag = function(this: any, container?: any) {
                let isDragging = false;
                let dragActiveDispatched = false;
                let dragSafetyTimer: any = 0;
                let dragSafetyToken = 0;
                let dragPointerType = '';
                let containerStartX = 0, containerStartY = 0;
                let dragStartVirtualX = 0, dragStartVirtualY = 0;
                let dragGrabOffsetX = 0, dragGrabOffsetY = 0;
                let dragVisualWidth = 64, dragVisualHeight = 64;
                let dragCursorPollFrame: any = 0;
                let dragCursorPollInFlight = false;
                let dragCursorPollStopped = true;
                let dragCursorPollToken = 0;
                let dragActivity: any = null;
                let dragCropHoldPending = false;
                let dragPendingPoint: any = null;
                let dragReleasePending = false;
                let dragReleaseTimer: any = 0;
                let dragUsesGlobalCursor = false;
                let dragContinuousVirtualPoint: any = null;
                const ACTIVE_DRAG_STALE_MS = 30000;

                const getDragCropState = () => {
                    try {
                        const cropApi = window.__nekoNiriPetPhysicalCrop;
                        return cropApi && typeof cropApi.getState === 'function'
                            ? cropApi.getState()
                            : null;
                    } catch (_: any) {
                        return null;
                    }
                };

                const getDragCropOffset = () => {
                    const state = getDragCropState();
                    let offsetX = Number(state && state.offsetX);
                    let offsetY = Number(state && state.offsetY);
                    if (!Number.isFinite(offsetX) || !Number.isFinite(offsetY)) {
                        try {
                            const rootStyle = document.documentElement && document.documentElement.style;
                            offsetX = Number.parseFloat(rootStyle && rootStyle.getPropertyValue('--neko-niri-pet-crop-offset-x'));
                            offsetY = Number.parseFloat(rootStyle && rootStyle.getPropertyValue('--neko-niri-pet-crop-offset-y'));
                        } catch (_: any) {}
                    }
                    return {
                        x: Number.isFinite(offsetX) ? offsetX : 0,
                        y: Number.isFinite(offsetY) ? offsetY : 0
                    };
                };

                const getDragVirtualOrigin = () => {
                    const state = getDragCropState();
                    const virtualBounds = state && state.virtualBounds ? state.virtualBounds : null;
                    const x = Number(virtualBounds && virtualBounds.x);
                    const y = Number(virtualBounds && virtualBounds.y);
                    return {
                        x: Number.isFinite(x) ? x : 0,
                        y: Number.isFinite(y) ? y : 0
                    };
                };

                const isDragNiriCropCoordinateActive = () => {
                    const state = getDragCropState();
                    if (state && state.enabled) return true;
                    try {
                        return !!(document.documentElement &&
                            document.documentElement.classList.contains('neko-niri-pet-physical-crop'));
                    } catch (_: any) {
                        return false;
                    }
                };

                const isNiriReturnBallFullCropReady = (
                    state?: any,
                    requireVerified: any = false,
                    expectedDragSessionId: any = 0
                ) => {
                    if (!state || state.enabled !== true) return false;
                    if (requireVerified && state.geometryVerified !== true) return false;
                    if (state.geometryVerified === false) return false;
                    const expectedSession = Math.max(0, Math.round(Number(expectedDragSessionId) || 0));
                    const stateSession = Math.max(0, Math.round(Number(state.dragSessionId) || 0));
                    if (expectedSession && stateSession !== expectedSession) return false;
                    const cropBounds = state.cropBounds;
                    const virtualBounds = state.virtualBounds;
                    if (!cropBounds || !virtualBounds) return false;
                    const close = (a?: any, b?: any) => (
                        Number.isFinite(Number(a)) &&
                        Number.isFinite(Number(b)) &&
                        Math.abs(Number(a) - Number(b)) <= 2
                    );
                    return close(cropBounds.x, virtualBounds.x) &&
                        close(cropBounds.y, virtualBounds.y) &&
                        close(cropBounds.width, virtualBounds.width) &&
                        close(cropBounds.height, virtualBounds.height);
                };

                const clearDragCropHoldPending = () => {
                    dragCropHoldPending = false;
                    dragPendingPoint = null;
                };

                const clearDragReleasePending = () => {
                    dragReleasePending = false;
                    if (dragReleaseTimer) {
                        clearTimeout(dragReleaseTimer);
                        dragReleaseTimer = 0;
                    }
                };

                const getDragPoint = (sourceEvent?: any, fallbackX?: any, fallbackY?: any) => {
                    if (!isDragNiriCropCoordinateActive()) {
                        const localX = Number(fallbackX);
                        const localY = Number(fallbackY);
                        return {
                            x: localX,
                            y: localY,
                            localX: localX,
                            localY: localY,
                            virtualX: localX,
                            virtualY: localY,
                            offsetX: 0,
                            offsetY: 0
                        };
                    }
                    const offset = getDragCropOffset();
                    let localX = Number(fallbackX);
                    let localY = Number(fallbackY);
                    let virtualX = Number.isFinite(localX) ? localX + offset.x : NaN;
                    let virtualY = Number.isFinite(localY) ? localY + offset.y : NaN;
                    try {
                        const cropApi = window.__nekoNiriPetPhysicalCrop;
                        const coords = cropApi && sourceEvent && typeof cropApi.getEventCoordinates === 'function'
                            ? cropApi.getEventCoordinates(sourceEvent)
                            : null;
                        const nextLocalX = Number(coords && coords.local && coords.local.x);
                        const nextLocalY = Number(coords && coords.local && coords.local.y);
                        const nextVirtualX = Number(coords && coords.virtual && coords.virtual.x);
                        const nextVirtualY = Number(coords && coords.virtual && coords.virtual.y);
                        if (Number.isFinite(nextLocalX) && Number.isFinite(nextLocalY)) {
                            localX = nextLocalX;
                            localY = nextLocalY;
                        }
                        if (Number.isFinite(nextVirtualX) && Number.isFinite(nextVirtualY)) {
                            virtualX = nextVirtualX;
                            virtualY = nextVirtualY;
                        }
                    } catch (_: any) {}
                    if ((!Number.isFinite(virtualX) || !Number.isFinite(virtualY)) &&
                        Number.isFinite(localX) && Number.isFinite(localY)) {
                        virtualX = localX + offset.x;
                        virtualY = localY + offset.y;
                    }
                    if ((!Number.isFinite(localX) || !Number.isFinite(localY)) &&
                        Number.isFinite(virtualX) && Number.isFinite(virtualY)) {
                        localX = virtualX - offset.x;
                        localY = virtualY - offset.y;
                    }
                    return {
                        x: localX,
                        y: localY,
                        localX: localX,
                        localY: localY,
                        virtualX: virtualX,
                        virtualY: virtualY,
                        offsetX: offset.x,
                        offsetY: offset.y
                    };
                };

                const getDragContainerVirtualRect = () => {
                    const rect = container.getBoundingClientRect && container.getBoundingClientRect();
                    if (!isDragNiriCropCoordinateActive()) {
                        if (!rect) {
                            const left = Number.parseFloat(container.style.left);
                            const top = Number.parseFloat(container.style.top);
                            return {
                                left: Number.isFinite(left) ? left : 0,
                                top: Number.isFinite(top) ? top : 0,
                                width: container.offsetWidth || 64,
                                height: container.offsetHeight || 64
                            };
                        }
                        return {
                            left: Number(rect.left),
                            top: Number(rect.top),
                            width: Number(rect.width) || container.offsetWidth || 64,
                            height: Number(rect.height) || container.offsetHeight || 64
                        };
                    }
                    const offset = getDragCropOffset();
                    if (!rect) {
                        const left = Number.parseFloat(container.style.left);
                        const top = Number.parseFloat(container.style.top);
                        return {
                            // style.left/top live in the virtual body coordinate system.
                            // Only DOMRect is local to the physically cropped viewport.
                            left: Number.isFinite(left) ? left : 0,
                            top: Number.isFinite(top) ? top : 0,
                            width: container.offsetWidth || 64,
                            height: container.offsetHeight || 64
                        };
                    }
                    return {
                        left: Number(rect.left) + offset.x,
                        top: Number(rect.top) + offset.y,
                        width: Number(rect.width) || container.offsetWidth || 64,
                        height: Number(rect.height) || container.offsetHeight || 64
                    };
                };

                const getDragScreenPointFromVirtualPoint = (virtualX?: any, virtualY?: any, sourceEvent: any = null, fallbackX: any = virtualX, fallbackY: any = virtualY) => {
                    if (!isDragNiriCropCoordinateActive()) {
                        return {
                            x: sourceEvent && Number.isFinite(sourceEvent.screenX) ? sourceEvent.screenX : Number(fallbackX),
                            y: sourceEvent && Number.isFinite(sourceEvent.screenY) ? sourceEvent.screenY : Number(fallbackY)
                        };
                    }
                    const origin = getDragVirtualOrigin();
                    return {
                        x: Number(virtualX) + origin.x,
                        y: Number(virtualY) + origin.y
                    };
                };

                const getDragPointFromScreenPoint = (screenPoint?: any) => {
                    if (!screenPoint || !isDragNiriCropCoordinateActive()) return null;
                    const cropState = getDragCropState();
                    const globalPoint = _getNekoIdleReturnDragGlobalScreenPoint(screenPoint, cropState);
                    if (!globalPoint) return null;
                    const screenX = globalPoint.x;
                    const screenY = globalPoint.y;
                    const origin = getDragVirtualOrigin();
                    const offset = getDragCropOffset();
                    const virtualX = screenX - origin.x;
                    const virtualY = screenY - origin.y;
                    return buildDragPointSnapshot(
                        virtualX - offset.x,
                        virtualY - offset.y,
                        virtualX,
                        virtualY
                    );
                };

                const canPollNiriDragCursor = () => {
                    return _canNekoIdleReturnDragUseGlobalCursor(
                        window.__NEKO_DESKTOP_RUNTIME__,
                        window.electronScreen,
                        isDragNiriCropCoordinateActive()
                    );
                };

                const shouldUseGlobalCursorForMouseDrag = () => {
                    return dragUsesGlobalCursor;
                };

                const shouldIgnoreMissingMouseButtons = () => {
                    return _shouldNekoIdleReturnDragIgnoreMissingMouseButtons(
                        window.__NEKO_DESKTOP_RUNTIME__,
                        dragPointerType,
                        shouldUseGlobalCursorForMouseDrag()
                    );
                };

                const getContinuousDomMouseDragPoint = (point?: any, sourceEvent?: any) => {
                    if (!isUsableDragPoint(point)) return point;
                    if (!shouldIgnoreMissingMouseButtons()) {
                        dragContinuousVirtualPoint = {
                            virtualX: point.virtualX,
                            virtualY: point.virtualY
                        };
                        return point;
                    }
                    const continuousPoint = _getNekoIdleReturnDragContinuousVirtualPoint(
                        dragContinuousVirtualPoint,
                        point,
                        sourceEvent && sourceEvent.movementX,
                        sourceEvent && sourceEvent.movementY
                    );
                    if (isUsableDragPoint(continuousPoint)) {
                        dragContinuousVirtualPoint = {
                            virtualX: continuousPoint.virtualX,
                            virtualY: continuousPoint.virtualY
                        };
                    }
                    return continuousPoint;
                };

                const stopDragCursorPolling = () => {
                    dragCursorPollStopped = true;
                    dragCursorPollInFlight = false;
                    dragCursorPollToken += 1;
                    if (dragCursorPollFrame) {
                        if (typeof dragCursorPollFrame === 'function') {
                            try { dragCursorPollFrame(); } catch (_: any) {}
                        } else {
                            cancelAnimationFrame(dragCursorPollFrame);
                        }
                        dragCursorPollFrame = 0;
                    }
                };

                const clearDragSafetyTimer = () => {
                    if (!dragSafetyTimer) return;
                    clearTimeout(dragSafetyTimer);
                    dragSafetyTimer = 0;
                };

                const setReturnClickSuppressed = (suppressed?: any) => {
                    if (suppressed) {
                        container.setAttribute('data-neko-return-click-suppressed', 'true');
                    } else {
                        container.removeAttribute('data-neko-return-click-suppressed');
                    }
                };

                const startDragActivity = (safetyToken?: any, left?: any, top?: any) => {
                    const startedAt = Date.now();
                    dragActivity = {
                        activityId: `return-cat-drag-dom:${startedAt}:${safetyToken}`,
                        safetyToken: safetyToken,
                        startedAt: startedAt,
                        startX: left,
                        startY: top,
                        lastX: left,
                        lastY: top,
                        lastMovedAt: startedAt,
                        pathDistancePx: 0,
                        terminalReported: false
                    };
                };

                const recordDragActivityPoint = (left?: any, top?: any) => {
                    if (!dragActivity || dragActivity.terminalReported ||
                        !Number.isFinite(left) || !Number.isFinite(top)) {
                        return;
                    }
                    if (Number.isFinite(dragActivity.lastX) && Number.isFinite(dragActivity.lastY)) {
                        dragActivity.pathDistancePx += Math.hypot(
                            left - dragActivity.lastX,
                            top - dragActivity.lastY
                        );
                    }
                    dragActivity.lastX = left;
                    dragActivity.lastY = top;
                    dragActivity.lastMovedAt = Date.now();
                };

                const finishDragActivity = (safetyToken?: any) => {
                    if (!dragActivity || dragActivity.safetyToken !== safetyToken || dragActivity.terminalReported) {
                        return null;
                    }
                    dragActivity.terminalReported = true;
                    return {
                        activityId: dragActivity.activityId,
                        pathDistancePx: Math.max(0, dragActivity.pathDistancePx),
                        displacementPx: Math.hypot(
                            dragActivity.lastX - dragActivity.startX,
                            dragActivity.lastY - dragActivity.startY
                        ),
                        durationMs: Math.max(0, Date.now() - dragActivity.startedAt)
                    };
                };

                const finishDragState = (moved?: any, safetyToken?: any, suppressClick: any = moved) => {
                    if (safetyToken !== dragSafetyToken) return;
                    dragUsesGlobalCursor = false;
                    clearDragReleasePending();
                    clearDragCropHoldPending();
                    const dragActivityFacts = finishDragActivity(safetyToken);
                    if (!dragActivityFacts) {
                        container.setAttribute('data-dragging', 'false');
                        setReturnClickSuppressed(false);
                        return;
                    }
                    if (moved) {
                        const finalLeft = parseFloat(container.style.left);
                        const finalTop = parseFloat(container.style.top);
                        const virtualViewport = _getNekoDesktopVirtualViewportSize();
                        _applyNekoIdleCat1EdgePeekAfterDrag(
                            container,
                            Number.isFinite(finalLeft) ? finalLeft : containerStartX,
                            Number.isFinite(finalTop) ? finalTop : containerStartY,
                            virtualViewport.width,
                            virtualViewport.height
                        );
                    }
                    container.setAttribute('data-dragging', 'false');
                    if (moved) {
                        const dispatchLeft = parseFloat(container.style.left);
                        const dispatchTop = parseFloat(container.style.top);
                        _dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-end', {
                            dragSessionId: safetyToken,
                            releasedAt: Number.isFinite(dragActivity.releasedAt) ? dragActivity.releasedAt : Date.now(),
                            movedDistancePx: Math.hypot(
                                (Number.isFinite(dispatchLeft) ? dispatchLeft : containerStartX) - containerStartX,
                                (Number.isFinite(dispatchTop) ? dispatchTop : containerStartY) - containerStartY
                            ),
                            ...dragActivityFacts
                        });
                    } else {
                        _dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-cancel', {
                            dragSessionId: safetyToken,
                            movedDistancePx: 0,
                            dragCancelled: true,
                            ...dragActivityFacts
                        });
                    }
                    if (suppressClick) {
                        setTimeout(() => setReturnClickSuppressed(false), 120);
                    } else {
                        setReturnClickSuppressed(false);
                    }
                };

                const resetDragStateAfterMissingEnd = (safetyToken?: any) => {
                    if (dragSafetyToken !== safetyToken || !isDragging) return;
                    const moved = container.getAttribute('data-dragging') === 'true';
                    const finishAsMoved = moved;
                    if (finishAsMoved) {
                        const lastMovedAt = Number(dragActivity && dragActivity.lastMovedAt) || Date.now();
                        const inactiveMs = Math.max(0, Date.now() - lastMovedAt);
                        if (inactiveMs < ACTIVE_DRAG_STALE_MS) {
                            dragSafetyTimer = setTimeout(() => {
                                dragSafetyTimer = 0;
                                resetDragStateAfterMissingEnd(safetyToken);
                            }, Math.max(1, ACTIVE_DRAG_STALE_MS - inactiveMs));
                            return;
                        }
                    }
                    isDragging = false;
                    dragActiveDispatched = false;
                    dragPointerType = '';
                    container.style.cursor = 'grab';
                    finishDragState(finishAsMoved, safetyToken, moved);
                };

                const cancelDragState = () => {
                    clearDragSafetyTimer();
                    stopDragCursorPolling();
                    if (!isDragging) return;
                    const safetyToken = dragSafetyToken;
                    const movedPastThreshold = container.getAttribute('data-dragging') === 'true';
                    isDragging = false;
                    dragActiveDispatched = false;
                    dragPointerType = '';
                    dragUsesGlobalCursor = false;
                    clearDragReleasePending();
                    clearDragCropHoldPending();
                    container.style.cursor = 'grab';
                    finishDragState(false, safetyToken, movedPastThreshold);
                };

                const cleanupDragState = () => {
                    // Teardown is silent: publishing drag-end/cancel here would queue
                    // the detached old container for the desktop-state bridge. The
                    // token invalidates release timers and already queued RAF finishes.
                    dragSafetyToken += 1;
                    clearDragSafetyTimer();
                    stopDragCursorPolling();
                    clearDragReleasePending();
                    clearDragCropHoldPending();
                    isDragging = false;
                    dragActiveDispatched = false;
                    dragPointerType = '';
                    dragUsesGlobalCursor = false;
                    dragContinuousVirtualPoint = null;
                    dragActivity = null;
                    container.setAttribute('data-dragging', 'false');
                    setReturnClickSuppressed(false);
                    container.style.cursor = 'grab';
                };

                const buildDragPointSnapshot = (localX?: any, localY?: any, virtualX?: any, virtualY?: any) => ({
                    x: localX,
                    y: localY,
                    localX: localX,
                    localY: localY,
                    virtualX: virtualX,
                    virtualY: virtualY
                });

                const isUsableDragPoint = (point?: any) => {
                    return !!(point &&
                        Number.isFinite(point.localX) &&
                        Number.isFinite(point.localY) &&
                        Number.isFinite(point.virtualX) &&
                        Number.isFinite(point.virtualY));
                };

                const handleMove = (clientX?: any, clientY?: any, sourceEvent: any = null, movePoint: any = null) => {
                    if (!isDragging) return;
                    const point = movePoint || getDragPoint(sourceEvent, clientX, clientY);
                    if (!isUsableDragPoint(point)) return;
                    const deltaX = point.virtualX - dragStartVirtualX;
                    const deltaY = point.virtualY - dragStartVirtualY;
                    const w = dragVisualWidth;
                    const h = dragVisualHeight;
                    const virtualViewport = _getNekoDesktopVirtualViewportSize();
                    const nextVirtualLeft = Math.max(
                        0,
                        Math.min(point.virtualX - dragGrabOffsetX, virtualViewport.width - w)
                    );
                    const nextVirtualTop = Math.max(
                        0,
                        Math.min(point.virtualY - dragGrabOffsetY, virtualViewport.height - h)
                    );
                    const movedPastThreshold = _isNekoIdleReturnCatDragMovement(deltaX, deltaY);
                    if (!movedPastThreshold) return;
                    const screenPoint = getDragScreenPointFromVirtualPoint(nextVirtualLeft + w / 2, nextVirtualTop + h / 2, sourceEvent, clientX, clientY);
                    container.setAttribute('data-dragging', 'true');
                    const activityId = dragActivity.activityId;
                    if (!dragActiveDispatched) {
                        dragActiveDispatched = true;
                        _dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-active', {
                            activityId,
                            dragSessionId: dragSafetyToken
                        });
                    }
                    _dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-motion', {
                        activityId,
                        dragSessionId: dragSafetyToken,
                        clientX: point.localX,
                        clientY: point.localY,
                        screenX: Number.isFinite(screenPoint.x) ? screenPoint.x : (sourceEvent && Number.isFinite(sourceEvent.screenX) ? sourceEvent.screenX : clientX),
                        screenY: Number.isFinite(screenPoint.y) ? screenPoint.y : (sourceEvent && Number.isFinite(sourceEvent.screenY) ? sourceEvent.screenY : clientY),
                        deltaX: deltaX,
                        deltaY: deltaY,
                        timestamp: Date.now()
                    });
                    if (isDragNiriCropCoordinateActive() &&
                        !isNiriReturnBallFullCropReady(
                            getDragCropState(),
                            true,
                            dragSafetyToken
                        )) {
                        // Niri moves and resizes the transparent carrier asynchronously.
                        // Keep only the latest virtual cursor point until the compositor
                        // confirms both operations, otherwise the old body crop offset
                        // is applied to an already-virtual kitten position.
                        dragCropHoldPending = true;
                        dragPendingPoint = buildDragPointSnapshot(
                            point.localX,
                            point.localY,
                            point.virtualX,
                            point.virtualY
                        );
                        return;
                    }
                    clearDragCropHoldPending();
                    recordDragActivityPoint(nextVirtualLeft, nextVirtualTop);
                    // The cropped body already translates virtual coordinates by
                    // -cropOffset. Subtracting the offset here would apply it twice
                    // and make the kitten jump away from the pointer.
                    container.style.left = `${nextVirtualLeft}px`;
                    container.style.top = `${nextVirtualTop}px`;
                };

                const scheduleDragCursorPollFrame = () => {
                    if (dragCursorPollStopped || dragCursorPollFrame || !isDragging) return;
                    const pollToken = dragCursorPollToken;
                    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                    const runPoll = () => {
                        dragCursorPollFrame = 0;
                        if (pollToken !== dragCursorPollToken ||
                            dragCursorPollStopped || !isDragging || !canPollNiriDragCursor()) {
                            if (!isDragging) stopDragCursorPolling();
                            return;
                        }
                        if (!dragCursorPollInFlight) {
                            dragCursorPollInFlight = true;
                            Promise.resolve()
                                .then(() => window.electronScreen.getCursorPoint())
                                .then((screenPoint?: any) => {
                                    dragCursorPollInFlight = false;
                                    if (pollToken !== dragCursorPollToken || dragCursorPollStopped || !isDragging) return;
                                    const point = getDragPointFromScreenPoint(screenPoint);
                                    if (point && isUsableDragPoint(point)) {
                                        handleMove(point.localX, point.localY, null, point);
                                    }
                                    scheduleDragCursorPollFrame();
                                })
                                .catch(() => {
                                    dragCursorPollInFlight = false;
                                    if (pollToken !== dragCursorPollToken) return;
                                    scheduleDragCursorPollFrame();
                                });
                        }
                        scheduleDragCursorPollFrame();
                    };
                    dragCursorPollFrame = (pacing && typeof pacing.requestPacedFrame === 'function')
                        ? pacing.requestPacedFrame(runPoll)
                        : requestAnimationFrame(runPoll);
                };

                const startDragCursorPolling = () => {
                    if (!canPollNiriDragCursor()) return;
                    dragCursorPollToken += 1;
                    dragCursorPollStopped = false;
                    scheduleDragCursorPollFrame();
                };

                const canBypassEdgePeekLock = (button?: any, containerNode?: any) =>
                    window.NekoEdgePeekController?.isCatOnWindowEdge?.(button)
                    || window.NekoCatArtInput?.canRedragDuringEdgeEntry?.(containerNode);

                const isEdgePeekLockedForDrag = (button?: any, containerNode: any = container) => {
                    if (canBypassEdgePeekLock(button, containerNode)) return false;
                    const controller = typeof window !== 'undefined' ? window.NekoEdgePeekController : null;
                    if (controller && typeof controller.shouldBlockReturnBallDrag === 'function' && controller.shouldBlockReturnBallDrag(button, containerNode)) return true;
                    if (containerNode && containerNode.getAttribute('data-edge-peek-locked') === 'true') return true;
                    if (typeof window !== 'undefined' && window.edgePeekLockEnabled === true) {
                        if (typeof _isNekoIdleCat1EdgePeekActive === 'function' && _isNekoIdleCat1EdgePeekActive(button)) return true;
                        const runners = [window.NekoDesktopWindowEdgePeek, window.NekoDesktopWindowTopEdgePerch];
                        if (runners.some((runner?: any) => runner && typeof runner.isLocked === 'function' && runner.isLocked())) return true;
                    }
                    return false;
                };

                const handleStart = (clientX?: any, clientY?: any, pointerType: any = 'mouse', sourceEvent: any = null, startPoint: any = null) => {
                    if (isDragging) return;
                    const button = _getNekoIdleReturnButtonFromContainer(container);
                    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;
                    if (isEdgePeekLockedForDrag(button)) return;
                    clearDragSafetyTimer();
                    stopDragCursorPolling();
                    clearDragReleasePending();
                    clearDragCropHoldPending();
                    const point = startPoint || getDragPoint(sourceEvent, clientX, clientY);
                    if (!isUsableDragPoint(point)) return;
                    setReturnClickSuppressed(true);
                    const rect = getDragContainerVirtualRect();
                    const localRect = container.getBoundingClientRect && container.getBoundingClientRect();
                    dragVisualWidth = Math.max(1, Number(container.offsetWidth) || Number(rect.width) || 64);
                    dragVisualHeight = Math.max(1, Number(container.offsetHeight) || Number(rect.height) || 64);
                    dragUsesGlobalCursor = pointerType === 'mouse' && canPollNiriDragCursor();
                    const useLocalGrabAnchor = dragUsesGlobalCursor && localRect;
                    const grabOffset = _getNekoIdleReturnDragGrabOffset(
                        point,
                        useLocalGrabAnchor ? localRect : rect,
                        useLocalGrabAnchor ? 'local' : 'virtual'
                    );
                    const safetyToken = dragSafetyToken + 1;
                    // Publish the new token before any helper/event can
                    // synchronously cancel this drag session.
                    dragSafetyToken = safetyToken;
                    startDragActivity(safetyToken, rect.left, rect.top);
                    _restoreNekoIdleCat1EdgePeekBeforeDrag(container);
                    const dragScreenPoint = getDragScreenPointFromVirtualPoint(
                        rect.left + dragVisualWidth / 2, rect.top + dragVisualHeight / 2,
                        sourceEvent, clientX, clientY
                    );
                    _dispatchNekoIdleReturnBallManualMove(container, 'return-ball-drag-start', {
                        activityId: dragActivity.activityId,
                        tier: button?.getAttribute('data-neko-idle-tier'),
                        dragSessionId: safetyToken,
                        screenX: dragScreenPoint.x,
                        screenY: dragScreenPoint.y,
                        timestamp: Date.now()
                    });
                    isDragging = true;
                    dragActiveDispatched = false;
                    dragPointerType = pointerType;
                    dragStartVirtualX = point.virtualX;
                    dragStartVirtualY = point.virtualY;
                    dragContinuousVirtualPoint = {
                        virtualX: point.virtualX,
                        virtualY: point.virtualY
                    };
                    containerStartX = rect.left;
                    containerStartY = rect.top;
                    // Keep the exact visible grab point under the cursor. The return
                    // container can be larger than the kitten artwork because it also
                    // carries transparent interaction/crop padding, so centring the
                    // whole container creates a stable but visibly wrong offset.
                    dragGrabOffsetX = grabOffset.x;
                    dragGrabOffsetY = grabOffset.y;
                    container.style.transform = 'none';
                    container.style.right = '';
                    container.style.bottom = '';
                    container.style.left = `${containerStartX}px`;
                    container.style.top = `${containerStartY}px`;
                    container.setAttribute('data-dragging', 'pending');
                    container.style.cursor = 'grabbing';
                    dragSafetyTimer = setTimeout(() => {
                        dragSafetyTimer = 0;
                        resetDragStateAfterMissingEnd(safetyToken);
                    }, 5000);
                    startDragCursorPolling();
                };

                const handleEnd = () => {
                    clearDragSafetyTimer();
                    stopDragCursorPolling();
                    if (!isDragging || dragReleasePending) return;
                    const safetyToken = dragSafetyToken;
                    if (dragActivity) dragActivity.releasedAt = Date.now();
                    const movedPastThreshold = container.getAttribute('data-dragging') === 'true';
                    if (movedPastThreshold && dragCropHoldPending) {
                        // The pointer can be released before Niri confirms the full
                        // carrier. Keep this drag session alive until the verified
                        // crop event flushes the last queued virtual point. Otherwise
                        // a real fast drag becomes a click and immediately restores
                        // the model.
                        dragReleasePending = true;
                        dragPointerType = '';
                        container.style.cursor = 'grab';
                        dragReleaseTimer = setTimeout(() => {
                            dragReleaseTimer = 0;
                            if (!dragReleasePending || safetyToken !== dragSafetyToken) return;
                            dragReleasePending = false;
                            isDragging = false;
                            dragActiveDispatched = false;
                            clearDragCropHoldPending();
                            finishDragState(true, safetyToken, true);
                        }, 600);
                        return;
                    }
                    isDragging = false;
                    dragActiveDispatched = false;
                    dragPointerType = '';
                    dragUsesGlobalCursor = false;
                    clearDragCropHoldPending();
                    container.style.cursor = 'grab';
                    if (movedPastThreshold && !window.NekoDesktopWindowGravity?.usesContinuousDrag?.(container)) {
                        // Let the final virtual position paint while the full carrier
                        // is still active. Releasing the crop hold in the same frame
                        // can make shape collection observe the previous kitten rect.
                        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                        if (!pacing || typeof pacing.requestPacedFrame !== 'function') {
                            requestAnimationFrame(() => {
                                requestAnimationFrame(() => {
                                    finishDragState(true, safetyToken);
                                });
                            });
                        } else {
                            pacing.requestPacedFrame(() => {
                                pacing.requestPacedFrame(() => {
                                    finishDragState(true, safetyToken);
                                });
                            });
                        }
                    } else {
                        finishDragState(movedPastThreshold, safetyToken);
                    }
                };

                // Pointer events are the primary input path in Chromium/Electron.
                // Guard them before the compatibility mousedown event is emitted;
                // otherwise a locked edge peek can still enter the drag pipeline.
                container.addEventListener('pointerdown', (e?: any) => {
                    const button = _getNekoIdleReturnButtonFromContainer(container);
                    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;
                    if (isEdgePeekLockedForDrag(button)) {
                        if (e.pointerType !== 'touch') e.preventDefault();
                        e.stopImmediatePropagation();
                    }
                }, true);

                container.addEventListener('mousedown', (e?: any) => {
                    if (e.button !== 0) {
                        e.preventDefault();
                        e.stopImmediatePropagation();
                        return;
                    }
                    const button = _getNekoIdleReturnButtonFromContainer(container);
                    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;
                    const edgeVisual = button && button.classList && Array.from(button.classList).some((name?: any) =>
                            name === 'is-cat1-desktop-window-edge-peek-peeking'
                            || name === 'is-cat1-desktop-window-edge-peek-walking'
                            || name === 'is-cat1-desktop-window-top-edge-active'
                            || name === 'is-cat1-desktop-window-top-edge-walking');
                    const legacyEdgePeekVisual = typeof _isNekoIdleCat1EdgePeekActive === 'function'
                        && _isNekoIdleCat1EdgePeekActive(button);
                    const edgeContainerVisual = container.classList && Array.from(container.classList).some((name?: any) =>
                            name === 'is-cat1-desktop-window-edge-peek-peeking'
                            || name === 'is-cat1-desktop-window-edge-peek-walking'
                            || name === 'is-cat1-desktop-window-top-edge-active'
                            || name === 'is-cat1-desktop-window-top-edge-walking');
                    const edgeLocked = container.getAttribute('data-edge-peek-locked') === 'true'
                        || (window.edgePeekLockEnabled === true
                            && (edgeVisual || edgeContainerVisual || legacyEdgePeekVisual));
                    if (edgeLocked && !canBypassEdgePeekLock(button, container)) {
                        e.preventDefault();
                        e.stopImmediatePropagation();
                        return;
                    }
                    if (_isNekoIdleThoughtBubbleEventHit(container.querySelector('.neko-idle-return-btn'), e)) {
                        e.preventDefault();
                        e.stopPropagation();
                        return;
                    }
                    if (container.contains(e.target)) {
                        e.preventDefault();
                        e.stopImmediatePropagation();
                        const point = getDragPoint(e, e.clientX, e.clientY);
                        handleStart(point.x, point.y, 'mouse', e, point);
                    }
                });

                this._returnButtonDragHandlers = {
                    cleanup: cleanupDragState,
                    mouseMove: (e?: any) => {
                        // document 级 handler：非拖拽期直接返回，避免全页面鼠标移动白算坐标
                        if (!isDragging) return;
                        // Only one coordinate source may move the kitten. Native
                        // Wayland cannot read a global cursor point, so DOM movement
                        // remains authoritative there. Chromium can temporarily
                        // report buttons === 0 while Niri expands the transparent
                        // carrier; the real mouseup listener owns termination.
                        if (shouldUseGlobalCursorForMouseDrag()) return;
                        if (dragPointerType === 'mouse' &&
                            e.buttons === 0 &&
                            !shouldIgnoreMissingMouseButtons()) {
                            handleEnd();
                            return;
                        }
                        const rawPoint = getDragPoint(e, e.clientX, e.clientY);
                        const point = getContinuousDomMouseDragPoint(rawPoint, e);
                        handleMove(point.x, point.y, e, point);
                    },
                    mouseUp: handleEnd,
                    touchMove: (e?: any) => {
                        if (isDragging && e.touches && e.touches[0]) {
                            e.preventDefault();
                            const point = getDragPoint(e.touches[0], e.touches[0].clientX, e.touches[0].clientY);
                            handleMove(point.x, point.y, e.touches[0]);
                        }
                    },
                    touchEnd: handleEnd,
                    touchCancel: cancelDragState,
                    windowBlur: () => {
                        // Niri can briefly blur the compact Pet window while applying
                        // the full drag carrier. Once movement crossed the threshold,
                        // keep the verified drag session alive; mouseup, visibility
                        // and the existing safety paths still provide termination.
                        if (isDragging &&
                            (dragCropHoldPending ||
                                dragReleasePending ||
                                shouldUseGlobalCursorForMouseDrag() ||
                                (dragActiveDispatched && shouldIgnoreMissingMouseButtons()))) {
                            return;
                        }
                        cancelDragState();
                    },
                    visibilityChange: () => {
                        if (document.hidden) cancelDragState();
                    },
                    cropStateApplied: (event?: any) => {
                        if (!isDragging || !dragActiveDispatched || !dragCropHoldPending) return;
                        const detail = event && event.detail;
                        if (!isNiriReturnBallFullCropReady(detail, true, dragSafetyToken)) return;
                        const expectedSafetyToken = dragSafetyToken;
                        const flushPoint = (point?: any) => {
                            if (!isDragging || expectedSafetyToken !== dragSafetyToken) return;
                            if (!isNiriReturnBallFullCropReady(getDragCropState(), true, expectedSafetyToken)) return;
                            clearDragCropHoldPending();
                            if (isUsableDragPoint(point)) {
                                handleMove(point.localX, point.localY, null, point);
                            }
                            if (dragReleasePending && !dragCropHoldPending) {
                                const safetyToken = dragSafetyToken;
                                clearDragReleasePending();
                                isDragging = false;
                                dragActiveDispatched = false;
                                dragPointerType = '';
                                dragUsesGlobalCursor = false;
                                container.style.cursor = 'grab';
                                const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
                                if (!pacing || typeof pacing.requestPacedFrame !== 'function') {
                                    requestAnimationFrame(() => {
                                        requestAnimationFrame(() => {
                                            finishDragState(true, safetyToken);
                                        });
                                    });
                                } else {
                                    pacing.requestPacedFrame(() => {
                                        pacing.requestPacedFrame(() => {
                                            finishDragState(true, safetyToken);
                                        });
                                    });
                                }
                            }
                        };
                        const fallbackPoint = dragPendingPoint;
                        if (shouldUseGlobalCursorForMouseDrag() &&
                            window.electronScreen &&
                            typeof window.electronScreen.getCursorPoint === 'function') {
                            Promise.resolve(window.electronScreen.getCursorPoint())
                                .then((screenPoint?: any) => {
                                    const point = getDragPointFromScreenPoint(screenPoint);
                                    flushPoint(isUsableDragPoint(point) ? point : fallbackPoint);
                                })
                                .catch(() => flushPoint(fallbackPoint));
                            return;
                        }
                        flushPoint(fallbackPoint);
                    }
                };

                document.addEventListener('mousemove', this._returnButtonDragHandlers.mouseMove);
                document.addEventListener('mouseup', this._returnButtonDragHandlers.mouseUp);
                container.addEventListener('touchstart', (e?: any) => {
                    const button = _getNekoIdleReturnButtonFromContainer(container);
                    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button)) return;
                    const edgeVisual = button && button.classList && Array.from(button.classList).some((name?: any) =>
                        name === 'is-cat1-desktop-window-edge-peek-peeking'
                        || name === 'is-cat1-desktop-window-edge-peek-walking'
                        || name === 'is-cat1-desktop-window-top-edge-active'
                        || name === 'is-cat1-desktop-window-top-edge-walking');
                    const legacyEdgePeekVisual = typeof _isNekoIdleCat1EdgePeekActive === 'function'
                        && _isNekoIdleCat1EdgePeekActive(button);
                    const edgeContainerVisual = container.classList && Array.from(container.classList).some((name?: any) =>
                        name === 'is-cat1-desktop-window-edge-peek-peeking'
                        || name === 'is-cat1-desktop-window-edge-peek-walking'
                        || name === 'is-cat1-desktop-window-top-edge-active'
                        || name === 'is-cat1-desktop-window-top-edge-walking');
                    const edgeLocked = container.getAttribute('data-edge-peek-locked') === 'true'
                        || (window.edgePeekLockEnabled === true
                            && (edgeVisual || edgeContainerVisual || legacyEdgePeekVisual));
                    if (edgeLocked && !canBypassEdgePeekLock(button, container)) {
                        e.stopImmediatePropagation();
                        return;
                    }
                    if (_isNekoIdleThoughtBubbleEventHit(container.querySelector('.neko-idle-return-btn'), e.touches && e.touches[0])) {
                        e.preventDefault();
                        e.stopPropagation();
                        return;
                    }
                    if (container.contains(e.target) && e.touches && e.touches[0]) {
                        const point = getDragPoint(e.touches[0], e.touches[0].clientX, e.touches[0].clientY);
                        handleStart(point.x, point.y, 'touch', e.touches[0], point);
                    }
                }, { passive: false });
                document.addEventListener('touchmove', this._returnButtonDragHandlers.touchMove, { passive: false });
                document.addEventListener('touchend', this._returnButtonDragHandlers.touchEnd);
                document.addEventListener('touchcancel', this._returnButtonDragHandlers.touchCancel);
                window.addEventListener('blur', this._returnButtonDragHandlers.windowBlur);
                window.addEventListener(
                    'neko:niri-pet-physical-crop-state-applied',
                    this._returnButtonDragHandlers.cropStateApplied
                );
                document.addEventListener('visibilitychange', this._returnButtonDragHandlers.visibilityChange);
                container.style.cursor = 'grab';
            };

            /**
             * 添加返回按钮呼吸灯动画
             */
            ManagerPrototype._addReturnButtonBreathingAnimation = function() {
                // No-op: breathing animation removed, images provide visual identity.
            };

            /**
             * 创建麦克风静音按钮（附加在麦克风按钮左侧）
             * @param {HTMLElement} btnWrapper - 麦克风按钮的包装器
             * @returns {Object|null} 静音按钮数据，包含 button, updateVisibility 等
             */
        }
    });
}
