/** Coordinate the playground scene, yarn ownership, hit testing and frame scheduling. */

import {
    _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE,
    _NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL,
    _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX,
    _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX,
    _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import {
    _getNekoIdleCat1EatActionAssetUrl,
    _getNekoIdleCat1VisualActionAssetUrl,
    _isNekoIdleCat1EatActionActive,
    _isNekoIdleCat1PlayActionActive,
    _isNekoIdleCat1PlaygroundMoveActive,
    _isNekoIdleCat1StretchActionActive,
    _isNekoIdleCat1VisualActionActive,
} from '../actions/action-state';
import { _isNekoIdleAnimationRestartUrlForSource } from '../drag/animation';
import {
    _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW,
    _forEachNekoIdleReturnButton,
    _getNekoIdleReturnButtonFromContainer,
    _getNekoIdleReturnContainerFromButton,
} from '../drag/return-controls';
import {
    _appendNekoIdleCat1PlaygroundMoveActivityPoint,
    _dispatchNekoIdleReturnBallManualMove,
    _getNekoIdleVisibleElementRect,
    _isNekoIdleCat1PlaygroundMovePlanCurrent,
    _makeNekoIdleCat1SideTarget,
} from '../idle-journey-and-presentation';
import { _isNekoIdlePresentationTransitionActive, _isNekoIdleReturnPending } from '../interaction/action-events';
import {
    _getNekoIdleCat1QuestionMarkAssetUrl,
    _getNekoIdleCat1StretchAssetUrl,
    _getNekoIdleReturnAssetVersionSuffix,
} from '../interaction/assets-and-sound';
import {
    _applyNekoIdleCat1PlaygroundWorkArea,
    _clearNekoIdleCat1PlaygroundWorkArea,
    _getNekoIdleCat1PlaygroundViewportBottomPx,
    _getNekoIdleCat1PlaygroundViewportLeftPx,
    _getNekoIdleCat1PlaygroundViewportRightPx,
    _isNekoIdleCat1PlaygroundBodyRotating,
    _isNekoIdleCat1PlaygroundBodySettlingRotation,
    _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios,
    _readNekoIdleCat1PlaygroundWorkArea,
    _reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange,
    _setNekoIdleCat1PlaygroundBodyPosition,
    _syncNekoIdleCat1PlaygroundCatGeometry,
} from './physics';

interface PlaygroundHandlers {
    stepPhysics(button: HTMLButtonElement, timestamp: number): void;
    onQuestionBlockClick(button: HTMLButtonElement, clone: HTMLButtonElement, event: MouseEvent): void;
}

// The scene schedules frames and creates DOM nodes. Its owner handles the next
// frame and user input after the avatar domain has been assembled.
let playgroundHandlers: PlaygroundHandlers;

export function bindPlaygroundHandlers(handlers: PlaygroundHandlers): void {
    playgroundHandlers = handlers;
}

export const _NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES: any = Object.freeze({
    'playground-physics': true,
    'playground-drag': true,
    'cat-click-exit': true,
    'release-cleanup': true,
    'hover': 'settled',
    'idle-feedback': 'settled',
    'thought-bubble': 'settled',
    'cat1-state-switch': false,
    'return-art-source': false,
    'return-container-position': false,
    'question-mark-keyboard': false,
    'question-mark-entry': false,
    'ordinary-drag': false,
    'return-ball-drag': false,
    'random-actions': 'settled',
    'small-move': 'settled',
    'journey': 'settled',
    'pair-move': 'settled',
    'eat': 'settled',
    'stretch': 'settled',
    'visual-actions': 'settled',
    'play': 'settled',
    'edge-peek': false,
    'compact-follow': false,
    'dock-return-goodbye': false
});

export function _dispatchNekoIdleCat1PlaygroundState(button?: any, active?: any, reason?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    const detail: any = {
        active: !!active,
        reason: reason || (active ? 'active' : 'inactive'),
        source: 'cat1-playground',
        yarnEnabled: !!(state && state.yarnEnabled),
        restoreChatOnExit: Object.prototype.hasOwnProperty.call(options, 'restoreChatOnExit')
            ? options.restoreChatOnExit === true
            : !!(state && state.restoreChatOnExit),
        timestamp: Date.now()
    };
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-state', {
            detail
        }));
    } catch (_: any) {}
}

export function _clearNekoIdleCat1PlaygroundInteraction(state?: any) {
    state.yarnGesture = null;
    state.pendingOffer = null;
    state.userImpulse = null;
    state.userImpulsePending = false;
}

export function _disposeNekoIdleCat1PlaygroundBody(state?: any, body?: any) {
    if (!body) return false;
    if (state?.yarnGesture?.body === body) state.yarnGesture = null;
    if (state?.pendingOffer?.body === body) state.pendingOffer = null;
    if (state?.userImpulse === body) state.userImpulse = null;
    if (typeof body.collisionDeformationCleanup === 'function') {
        body.collisionDeformationCleanup();
        body.collisionDeformationCleanup = null;
    }
    if (typeof body.visualCleanup === 'function') {
        body.visualCleanup();
        body.visualCleanup = null;
    }
    if (body.desktop && body.element && body.element.parentNode) {
        try { body.element.parentNode.removeChild(body.element); } catch (_: any) {}
    }
    if (state && state.bodies && state.bodies.get(body.id) === body) {
        state.bodies.delete(body.id);
    }
    if (state && state.bodyCollisionContacts) {
        const bodyId = String(body.id || '');
        state.bodyCollisionContacts.forEach((contactKey?: any) => {
            if (String(contactKey).split('\u0000').includes(bodyId)) {
                state.bodyCollisionContacts.delete(contactKey);
            }
        });
    }
    if (state && state.pendingDragSweepContacts) {
        const bodyId = String(body.id || '');
        state.pendingDragSweepContacts.forEach((_confirmedAt?: any, contactKey?: any) => {
            if (String(contactKey).split('\u0000').includes(bodyId)) {
                state.pendingDragSweepContacts.delete(contactKey);
            }
        });
    }
    return true;
}

export function _isNekoIdleCat1PlaygroundDropActive(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    return !!(state && state.active && !state.released);
}

export function _isNekoIdleCat1PlaygroundEntryPending(button?: any) {
    return !!(button && button.__nekoIdleCat1PlaygroundPendingEntry);
}

export function _isNekoIdleCat1PlaygroundEntryOrDropActive(button?: any, capability?: any, options: any = {}) {
    return _isNekoIdleCat1PlaygroundEntryPending(button) ||
        _isNekoIdleCat1PlaygroundCapabilityBlocked(button, capability, options);
}

export function _isAnyNekoIdleCat1PlaygroundDropActive(capability?: any, options: any = {}) {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1PlaygroundEntryOrDropActive(button, capability, options);
    });
    return active;
}

export function _isAnyNekoIdleCat1PlaygroundDropLifecycleActive() {
    let active = false;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (active) return;
        active = _isNekoIdleCat1PlaygroundDropActive(button);
    });
    return active;
}

export function _isNekoIdleCat1PlaygroundPairMoveFeedback(detail?: any) {
    if (!detail || typeof detail !== 'object') return false;
    return detail.reason === _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE ||
        detail.source === _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE;
}

export function _isNekoIdleCat1PlaygroundCatPresentationStable(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released) return false;
    const container = _getNekoIdleReturnContainerFromButton(button);
    if (!container || button.isConnected === false || container.isConnected === false ||
        container.getAttribute('data-neko-return-visible') === 'false' ||
        !_getNekoIdleVisibleElementRect(container)) return false;
    const body = state.bodies.get('cat');
    if (!body || !body.grounded || state.draggingBodyId === 'cat') return false;
    if (options.allowPending !== true && state.pointerBodyId === 'cat') return false;
    // Match the existing physics-loop rest cutoff, independently of other bodies.
    if (Math.abs(body.vx) > 0.5 || Math.abs(body.vy) > 0.5) return false;
    if (window.NekoCollisionDeformation?.isCollisionDeformationActive?.(body.collisionDeformationElement)) return false;
    if (_isNekoIdlePresentationTransitionActive(button) || _isNekoIdleReturnPending(button)) return false;
    const art = button.querySelector('.neko-idle-return-art');
    if (!art || !art.__nekoIdleTransitionTo) return true;
    if (options.allowOwnedHoverTransition === true && art.__nekoIdleHoverSrc &&
        _isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, art.__nekoIdleHoverSrc)) return true;
    if (options.allowOwnedActionTransition !== true) return false;
    const actionSrc = _isNekoIdleCat1EatActionActive(button)
        ? _getNekoIdleCat1EatActionAssetUrl(button)
        : _isNekoIdleCat1VisualActionActive(button)
            ? _getNekoIdleCat1VisualActionAssetUrl(button)
            : _isNekoIdleCat1StretchActionActive(button) ? _getNekoIdleCat1StretchAssetUrl()
                : _isNekoIdleCat1PlayActionActive(button)
                    ? (button.__nekoIdleCat1PlayActionState?.assetUrl || avatarBaseState.playAssetUrl)
                    : '';
    return !!actionSrc && _isNekoIdleAnimationRestartUrlForSource(art.__nekoIdleTransitionTo, actionSrc);
}

export function _isNekoIdleCat1PlaygroundCapabilityBlocked(button?: any, capability?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active) return false;
    // Terminal callbacks must wait for the current owner to finish teardown.
    if (state.released) return true;
    if (!capability) return true;
    const requirement = _NEKO_IDLE_CAT1_PLAYGROUND_CAPABILITIES[capability];
    if (requirement === 'settled' && capability !== 'hover' && options.allowOwnedMovement !== true &&
        _isNekoIdleCat1PlaygroundMoveActive(button)) return true;
    return state.disabledCapabilities.has(capability) ||
        (requirement !== true && (requirement !== 'settled' ||
            !_isNekoIdleCat1PlaygroundCatPresentationStable(button, options)));
}

export function _cancelNekoIdleCat1PlaygroundPendingEntry(button?: any, options: any = {}) {
    const pending = button && button.__nekoIdleCat1PlaygroundPendingEntry;
    if (!pending) return false;
    if (pending.frame) {
        if (typeof pending.frame === 'function') {
            try { pending.frame(); } catch (_: any) {}
        } else {
            try { window.cancelAnimationFrame(pending.frame); } catch (_: any) {}
        }
    }
    if (pending.timer) {
        clearTimeout(pending.timer);
    }
    button.__nekoIdleCat1PlaygroundPendingEntry = null;
    if (pending.restoreChatOnExit && options.transferToVisit !== true) {
        _dispatchNekoIdleCat1PlaygroundState(button, false, 'entry-cancel', {
            restoreChatOnExit: true
        });
    }
    return true;
}

export function _cancelNekoIdleCat1PlaygroundYarnSync(state?: any) {
    if (!state) return false;
    state.yarnSyncToken = (Number(state.yarnSyncToken) || 0) + 1;
    if (state.yarnSyncFrame) {
        if (typeof state.yarnSyncFrame === 'function') {
            try { state.yarnSyncFrame(); } catch (_: any) {}
        } else {
            try { window.cancelAnimationFrame(state.yarnSyncFrame); } catch (_: any) {}
        }
        state.yarnSyncFrame = 0;
    }
    if (state.yarnSyncTimer) {
        clearTimeout(state.yarnSyncTimer);
        state.yarnSyncTimer = 0;
    }
    return true;
}

export function _reclampActiveNekoIdleCat1PlaygroundBodies() {
    if (typeof _forEachNekoIdleReturnButton !== 'function') return;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (!_isNekoIdleCat1PlaygroundDropActive(button)) return;
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (state && state.bodies) {
            state.bodies.forEach(_reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange);
        }
        _startNekoIdleCat1PlaygroundPhysics(button);
    });
}

export function _refreshNekoIdleCat1PlaygroundViewportBottom() {
    return _requestNekoIdleCat1PlaygroundViewportBottom(0);
}

export function _requestNekoIdleCat1PlaygroundViewportBottom(attempt?: any) {
    const electronScreen = window.electronScreen;
    if (!electronScreen || typeof electronScreen.getDesktopCoordinateSnapshot !== 'function') {
        _clearNekoIdleCat1PlaygroundWorkArea();
        _reclampActiveNekoIdleCat1PlaygroundBodies();
        return Promise.resolve(_getNekoIdleCat1PlaygroundViewportBottomPx());
    }
    const seq = ++avatarBaseState.playgroundViewportBottomRefreshSeq;
    return Promise.resolve()
        .then(() => electronScreen.getDesktopCoordinateSnapshot())
        .then((snapshot?: any) => {
            if (seq !== avatarBaseState.playgroundViewportBottomRefreshSeq) {
                return _getNekoIdleCat1PlaygroundViewportBottomPx();
            }
            if (Number(snapshot && snapshot.version) !== 2) {
                _clearNekoIdleCat1PlaygroundWorkArea();
                _reclampActiveNekoIdleCat1PlaygroundBodies();
                return _getNekoIdleCat1PlaygroundViewportBottomPx();
            }
            if (snapshot.window && snapshot.window.settled === false && attempt < 8) {
                return new Promise((resolve?: any) => {
                    setTimeout(() => {
                        resolve(_requestNekoIdleCat1PlaygroundViewportBottom(attempt + 1));
                    }, 50);
                });
            }
            if (snapshot.window && snapshot.window.settled === false) {
                return _getNekoIdleCat1PlaygroundViewportBottomPx();
            }
            const viewportBottom = _applyNekoIdleCat1PlaygroundWorkArea(_readNekoIdleCat1PlaygroundWorkArea(snapshot));
            _reclampActiveNekoIdleCat1PlaygroundBodies();
            return viewportBottom;
        })
        .catch(() => _getNekoIdleCat1PlaygroundViewportBottomPx());
}

export function _prepareNekoIdleCat1PlaygroundDomYarnVisual(shell?: any) {
    if (!shell || typeof shell.querySelector !== 'function') return null;
    const image = shell.querySelector('.react-chat-minimized-icon');
    if (!image) return null;
    const snapshot: any = {
        transform: image.style.transform,
        transformOrigin: image.style.transformOrigin,
        willChange: image.style.willChange
    };
    let restored = false;
    image.style.willChange = 'transform';
    return {
        rotationElement: image,
        cleanup() {
            if (restored) return;
            restored = true;
            image.style.transform = snapshot.transform;
            image.style.transformOrigin = snapshot.transformOrigin;
            image.style.willChange = snapshot.willChange;
        }
    };
}

export function _appendNekoIdleCat1PlaygroundRealImage(host?: any, src?: any) {
    if (!host || typeof document === 'undefined') return null;
    const image = document.createElement('img');
    image.alt = '';
    image.draggable = false;
    image.src = src;
    Object.assign(image.style, {
        width: '100%',
        height: '100%',
        display: 'block',
        objectFit: 'contain',
        pointerEvents: 'none',
        userSelect: 'none'
    });
    host.appendChild(image);
    return image;
}

export function _createNekoIdleCat1PlaygroundDesktopYarnMirror(rect?: any) {
    if (!rect || typeof document === 'undefined' || !document.body) return null;
    const width = Math.max(1, Math.round(Number(rect.width) || 0));
    const height = Math.max(1, Math.round(Number(rect.height) || 0));
    if (!width || !height) return null;
    const mirror = document.createElement('button');
    mirror.type = 'button';
    mirror.className = 'neko-idle-cat1-playground-desktop-yarn-mirror';
    mirror.setAttribute('aria-label', '最小化聊天框');
    Object.assign(mirror.style, {
        position: 'fixed',
        left: `${Math.round(Number(rect.left) || 0)}px`,
        top: `${Math.round(Number(rect.top) || 0)}px`,
        width: `${width}px`,
        height: `${height}px`,
        padding: '0',
        border: '0',
        borderRadius: '0',
        backgroundColor: 'transparent',
        backgroundImage: 'none',
        boxShadow: 'none',
        cursor: 'grab',
        pointerEvents: 'auto',
        touchAction: 'none',
        userSelect: 'none',
        webkitUserSelect: 'none',
        zIndex: _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX
    });
    const image = _appendNekoIdleCat1PlaygroundRealImage(
        mirror,
        `${_NEKO_IDLE_CAT1_PLAYGROUND_YARN_ASSET_URL}${_getNekoIdleReturnAssetVersionSuffix()}`
    );
    if (image) image.style.willChange = 'transform';
    document.body.appendChild(mirror);
    return { element: mirror, rotationElement: image };
}

export function _createNekoIdleCat1PlaygroundQuestionBlockClone(rect?: any, button?: any) {
    if (!rect || typeof document === 'undefined' || !document.body) return null;
    const width = Math.max(1, Math.round(Number(rect.width) || 0));
    const height = Math.max(1, Math.round(Number(rect.height) || 0));
    if (!width || !height) return null;
    const clone = document.createElement('button');
    clone.type = 'button';
    clone.className = 'neko-idle-cat1-playground-question-block';
    clone.setAttribute('aria-label', '问号方块');
    Object.assign(clone.style, {
        position: 'fixed',
        left: `${Math.round(Number(rect.left) || 0)}px`,
        top: `${Math.round(Number(rect.top) || 0)}px`,
        width: `${width}px`,
        height: `${height}px`,
        padding: '0',
        border: '0',
        borderRadius: '0',
        backgroundColor: 'transparent',
        backgroundImage: 'none',
        boxShadow: 'none',
        cursor: 'grab',
        pointerEvents: 'auto',
        touchAction: 'none',
        userSelect: 'none',
        webkitUserSelect: 'none',
        zIndex: _NEKO_IDLE_RETURN_COMPACT_SURFACE_Z_INDEX
    });
    _appendNekoIdleCat1PlaygroundRealImage(clone, _getNekoIdleCat1QuestionMarkAssetUrl());
    clone.addEventListener('click', (event?: any) => {
        playgroundHandlers.onQuestionBlockClick(button, clone, event);
    }, { capture: true });
    document.body.appendChild(clone);
    return clone;
}

export function _captureNekoIdleCat1PlaygroundStartPositions(state?: any) {
    const snapshot: any = { bodies: {} };
    if (!state || !state.bodies || typeof state.bodies.forEach !== 'function') return snapshot;
    state.bodies.forEach((body?: any) => {
        if (!body || !['cat', 'yarn', 'desktop-yarn'].includes(body.id)) return;
        snapshot.bodies[body.id] = {
            x: Number(body.x) || 0,
            y: Number(body.y) || 0
        };
    });
    return snapshot;
}

export function _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(body?: any) {
    const hull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(
        body.bodyCollisionInsetRatios || body.visibleInsetRatios
    );
    return {
        left: body.x + body.width * hull.left,
        right: body.x + body.width * (1 - hull.right),
        top: body.y + body.height * hull.top,
        bottom: body.y + body.height * (1 - hull.bottom)
    };
}

export function _getNekoIdleCat1PlaygroundMoveTarget(button?: any, target?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !target ||
        _isNekoIdleCat1PlaygroundEntryPending(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button, options)) return null;
    const body = state.bodies.get('cat');
    const left = Number(target.left);
    const top = Number(target.top);
    if (!body || body.dragging || ![left, top, body.x, body.y, body.width, body.height].every(Number.isFinite) ||
        body.width <= 0 || body.height <= 0) return null;
    const hull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(body.visibleInsetRatios);
    const minLeft = _getNekoIdleCat1PlaygroundViewportLeftPx() - body.width * hull.left;
    const maxLeft = _getNekoIdleCat1PlaygroundViewportRightPx() - body.width * (1 - hull.right);
    const floor = _getNekoIdleCat1PlaygroundViewportBottomPx() - body.height * (1 - hull.bottom);
    if (maxLeft < minLeft) return null;
    let constrained: any = { left: Math.max(minLeft, Math.min(maxLeft, left)), top: body.y };
    const gravity = window.NekoDesktopWindowGravity;
    if (gravity && typeof gravity.constrainTarget === 'function') {
        constrained = gravity.constrainTarget(body.element, constrained);
        if (!constrained) return null;
    } else if (Math.abs(body.y - floor) > 0.5) {
        // Without native scene facts only the work-area floor proves support.
        return null;
    }
    const catRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(body);
    let targetLeft = constrained.left;
    for (const other of state.bodies.values()) {
        if (!other || other === body || other === options.ignoreBody || other.actionControl ||
            ![other.x, other.y, other.width, other.height].every(Number.isFinite)) continue;
        const otherRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(other);
        if (Math.min(catRect.bottom, otherRect.bottom) <= Math.max(catRect.top, otherRect.top)) continue;
        if (Math.min(catRect.right, otherRect.right) > Math.max(catRect.left, otherRect.left)) return null;
        if (targetLeft > body.x && otherRect.left >= catRect.right) {
            targetLeft = Math.min(targetLeft, otherRect.left - (catRect.right - body.x));
        } else if (targetLeft < body.x && otherRect.right <= catRect.left) {
            targetLeft = Math.max(targetLeft, otherRect.right - (catRect.left - body.x));
        }
    }
    return { ...target, left: targetLeft, top: body.y, distance: Math.abs(targetLeft - body.x) };
}

// These queries describe the current physics objects, never the hidden native
// chat icon or an old DOM target. They do not update bounds or create a journey.
export function _getNekoIdleCat1PlaygroundYarnContext(button?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || !state.yarnEnabled ||
        state.pendingYarnActivationId || _isNekoIdleCat1PlaygroundEntryPending(button) ||
        !_isNekoIdleCat1PlaygroundCatPresentationStable(button, options)) return null;
    const catBody = state.bodies.get('cat');
    const yarnBody = state.bodies.get('yarn') || state.bodies.get('desktop-yarn');
    if (!catBody || !yarnBody || !yarnBody.element || yarnBody.element.isConnected === false ||
        ![yarnBody.x, yarnBody.y, yarnBody.width, yarnBody.height].every(Number.isFinite) ||
        yarnBody.width <= 0 || yarnBody.height <= 0 || !yarnBody.grounded ||
        (yarnBody.dragging && !(options.allowPending === true && state.pointerBodyId === yarnBody.id &&
            state.draggingBodyId !== yarnBody.id)) ||
        (state.pointerBodyId === yarnBody.id && options.allowPending !== true) ||
        Math.abs(yarnBody.vx) > 0.5 || Math.abs(yarnBody.vy) > 0.5 ||
        _isNekoIdleCat1PlaygroundBodyRotating(yarnBody) ||
        _isNekoIdleCat1PlaygroundBodySettlingRotation(yarnBody) ||
        (!options.control && !_getNekoIdleVisibleElementRect(yarnBody.element)) ||
        (yarnBody.actionControl && yarnBody.actionControl !== options.control) ||
        window.NekoCollisionDeformation?.isCollisionDeformationActive?.(yarnBody.collisionDeformationElement)) return null;
    const catHull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(catBody.visibleInsetRatios);
    const yarnHull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(yarnBody.visibleInsetRatios);
    const catFoot = catBody.y + catBody.height * (1 - catHull.bottom);
    const yarnFoot = yarnBody.y + yarnBody.height * (1 - yarnHull.bottom);
    // Yarn physics currently proves support at the work-area floor. A nearby
    // cat on a higher window edge cannot walk through the gap to reach it.
    if (Math.abs(catFoot - yarnFoot) > 0.5 ||
        Math.abs(yarnFoot - _getNekoIdleCat1PlaygroundViewportBottomPx()) > 0.5) return null;
    return { playgroundState: state, playgroundToken: state.token, catBody, yarnBody };
}

export function _getNekoIdleCat1PlaygroundYarnTarget(button?: any, options: any = {}) {
    const context = _getNekoIdleCat1PlaygroundYarnContext(button, options);
    if (!context) return null;
    const { catBody, yarnBody } = context;
    const catRect: any = { left: catBody.x, top: catBody.y, width: catBody.width, height: catBody.height };
    const yarnRect: any = { left: yarnBody.x, top: yarnBody.y, right: yarnBody.x + yarnBody.width,
        bottom: yarnBody.y + yarnBody.height, width: yarnBody.width, height: yarnBody.height };
    const facingRight = catBody.x + catBody.width / 2 <= yarnBody.x + yarnBody.width / 2;
    // Playground owns a tail-free physical ball, not the ordinary native chat
    // image. Reuse side-target bookkeeping without its platform image offsets.
    const gap = _NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW.target.gapPx;
    const side = _makeNekoIdleCat1SideTarget(catRect, yarnRect, {
        facingRight,
        rawLeft: facingRight ? yarnRect.left - catRect.width - gap : yarnRect.right + gap
    });
    if (!side) return null;
    const target = _getNekoIdleCat1PlaygroundMoveTarget(button,
        { left: side.left, top: catBody.y }, options);
    if (!target || Math.abs(target.left - side.left) > 0.5) return null;
    return { ...side, ...context, left: target.left, top: target.top,
        distance: target.distance, moveFacingRight: target.left === catBody.x ? null : target.left > catBody.x };
}

export function _getNekoIdleCat1PlaygroundPairMoveTarget(button?: any, target?: any, options: any = {}) {
    if (_isNekoIdleCat1PlaygroundEntryOrDropActive(button, 'pair-move', options)) return null;
    const context = _getNekoIdleCat1PlaygroundYarnTarget(button, options);
    if (!context || context.distance > _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX) return null;
    const { playgroundState: state, catBody, yarnBody } = context;
    const catTarget = _getNekoIdleCat1PlaygroundMoveTarget(button, target, { ...options, ignoreBody: yarnBody });
    if (!catTarget) return null;
    const hull = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(yarnBody.visibleInsetRatios);
    const left = _getNekoIdleCat1PlaygroundViewportLeftPx() - yarnBody.width * hull.left;
    const right = _getNekoIdleCat1PlaygroundViewportRightPx() - yarnBody.width * (1 - hull.right);
    let dx = catTarget.left - catBody.x;
    const desiredDx = dx;
    dx = Math.max(left - yarnBody.x, Math.min(dx, right - yarnBody.x));
    const yarnRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(yarnBody);
    for (const other of state.bodies.values()) {
        if (!other || other === catBody || other === yarnBody || other.actionControl) continue;
        const otherRect = _getNekoIdleCat1PlaygroundBodyCollisionRectForQuery(other);
        if (Math.min(yarnRect.bottom, otherRect.bottom) <= Math.max(yarnRect.top, otherRect.top)) continue;
        if (Math.min(yarnRect.right, otherRect.right) > Math.max(yarnRect.left, otherRect.left)) return null;
        if (dx > 0 && otherRect.left >= yarnRect.right) dx = Math.min(dx, otherRect.left - yarnRect.right);
        else if (dx < 0 && otherRect.right <= yarnRect.left) dx = Math.max(dx, otherRect.right - yarnRect.left);
    }
    if (dx * desiredDx < 0) return null;
    const final = _getNekoIdleCat1PlaygroundMoveTarget(button,
        { left: catBody.x + dx, top: catBody.y }, { ...options, ignoreBody: yarnBody });
    if (!final || Math.abs(final.left - catBody.x - dx) > 0.5) return null;
    return { ...final, yarnLeft: yarnBody.x + dx, yarnTop: yarnBody.y, yarnBody };
}

export function _applyNekoIdleCat1PlaygroundPairMovePosition(button?: any, plan?: any, left?: any, top?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!plan || state !== plan.playgroundState || !state.active || state.released ||
        state.token !== plan.playgroundToken || state.bodies.get('cat') !== plan.playgroundBody ||
        (state.bodies.get('yarn') || state.bodies.get('desktop-yarn')) !== plan.playgroundYarnBody) return false;
    if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    _syncNekoIdleCat1PlaygroundCatGeometry(button);
    const target = _getNekoIdleCat1PlaygroundPairMoveTarget(button, { left, top }, { allowOwnedMovement: true });
    if (!target || target.yarnBody !== plan.playgroundYarnBody || Math.abs(target.left - left) > 0.5 ||
        Math.abs(target.top - top) > 0.5 || !_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    const cat = plan.playgroundBody, yarn = plan.playgroundYarnBody;
    // Commit both positions before either rendering callback can inspect the pair.
    cat.x = target.left; cat.y = target.top; cat.vx = cat.vy = 0;
    yarn.x = target.yarnLeft; yarn.y = target.yarnTop; yarn.vx = yarn.vy = 0;
    _appendNekoIdleCat1PlaygroundMoveActivityPoint(plan);
    _setNekoIdleCat1PlaygroundBodyPosition(yarn, yarn.x, yarn.y, { force: true });
    if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    _setNekoIdleCat1PlaygroundBodyPosition(cat, cat.x, cat.y, { force: true });
    if (!_isNekoIdleCat1PlaygroundMovePlanCurrent(button, plan)) return false;
    _startNekoIdleCat1PlaygroundPhysics(button);
    return state.active && !state.released && state.bodies.get('cat') === cat &&
        state.bodies.get(yarn.id) === yarn && Math.abs(cat.x - target.left) <= 0.5 &&
        Math.abs(cat.y - target.top) <= 0.5 && Math.abs(yarn.x - target.yarnLeft) <= 0.5;
}

export function _acquireNekoIdleCat1PlaygroundYarnControl(button?: any, owner?: any) {
    const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
    if (!target || target.distance > _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX) return null;
    const { yarnBody } = target;
    const lease: any = { ...target, owner, ownerToken: owner.token, yarnGeneration: yarnBody.yarnGeneration,
        visibility: yarnBody.element.style.visibility, pointerEvents: yarnBody.element.style.pointerEvents };
    yarnBody.actionControl = lease;
    yarnBody.element.style.visibility = 'hidden';
    yarnBody.element.style.pointerEvents = 'none';
    return lease;
}

export function _isNekoIdleCat1PlaygroundYarnControlCurrent(button?: any, lease?: any, options: any = {}) {
    if (!lease || !lease.owner.active || lease.owner.token !== lease.ownerToken ||
        button.__nekoIdleCat1PlaygroundDropState !== lease.playgroundState ||
        lease.playgroundState.token !== lease.playgroundToken ||
        lease.playgroundState.bodies.get(lease.yarnBody.id) !== lease.yarnBody ||
        lease.yarnBody.actionControl !== lease || lease.yarnBody.yarnGeneration !== lease.yarnGeneration) return false;
    return !!_getNekoIdleCat1PlaygroundYarnContext(button, { ...options, control: lease });
}

export function _releaseNekoIdleCat1PlaygroundYarnControl(button?: any, lease?: any) {
    if (!lease || lease.yarnBody.actionControl !== lease) return false;
    const body = lease.yarnBody;
    body.actionControl = null;
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (state !== lease.playgroundState || !state.active ||
        state.token !== lease.playgroundToken || state.bodies.get(body.id) !== body ||
        body.yarnGeneration !== lease.yarnGeneration) return false;
    body.element.style.visibility = lease.visibility || '';
    body.element.style.pointerEvents = lease.pointerEvents || '';
    if (!state.released) _startNekoIdleCat1PlaygroundPhysics(button);
    return true;
}

export function _applyNekoIdleCat1PlaygroundMovePosition(container?: any, left?: any, top?: any) {
    const button = _getNekoIdleReturnButtonFromContainer(container);
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active) return null;
    if (state.released || !state.bodies.get('cat')) return false;
    const token = state.token;
    const body = state.bodies.get('cat');
    if (!_getNekoIdleCat1PlaygroundMoveTarget(button, { left, top })) return false;
    // A real commit refreshes the art hull; dry-run target queries never do.
    _syncNekoIdleCat1PlaygroundCatGeometry(button);
    if (!state.active || state.released || state.token !== token ||
        button.__nekoIdleCat1PlaygroundDropState !== state || state.bodies.get('cat') !== body) return false;
    const target = _getNekoIdleCat1PlaygroundMoveTarget(button, { left, top });
    if (!target) return false;
    body.vx = 0;
    body.vy = 0;
    _setNekoIdleCat1PlaygroundBodyPosition(body, target.left, target.top, { force: true });
    if (!state.active || state.released || state.token !== token || state.bodies.get('cat') !== body) return false;
    _startNekoIdleCat1PlaygroundPhysics(button);
    return true;
}

// A delayed interruption takes priority over an offer. A settled ball must
// still belong to this session and be reachable before granting relief.
export function _settleNekoIdleCat1PlaygroundYarnOffer(button?: any, state?: any) {
    const offer = state.pendingOffer;
    const yarn = offer.body;
    if (state.bodies.get(yarn.id) !== yarn || yarn.yarnGeneration !== offer.generation || yarn.dragging) {
        state.pendingOffer = null;
        return;
    }
    if (offer.interrupted) {
        state.pendingOffer = null;
        window.nekoCatMind?.recordYarnInteraction?.(true, Date.now());
        return;
    }
    if (!yarn.grounded || Math.abs(yarn.vx) > 0.5 || Math.abs(yarn.vy) > 0.5 ||
        _isNekoIdleCat1PlaygroundBodyRotating(yarn) || _isNekoIdleCat1PlaygroundBodySettlingRotation(yarn) ||
        window.NekoCollisionDeformation?.isCollisionDeformationActive?.(yarn.collisionDeformationElement)) return;
    state.pendingOffer = null;
    const target = _getNekoIdleCat1PlaygroundYarnTarget(button);
    if (offer.distance >= _NEKO_IDLE_CAT1_RECHECK_MOVE_DISTANCE_PX &&
        target && target.yarnBody === yarn && target.distance <= _NEKO_IDLE_CAT1_WALK_EXIT_DISTANCE_PX) {
        window.nekoCatMind?.recordYarnInteraction?.(false, Date.now());
    }
}

export function _startNekoIdleCat1PlaygroundPhysics(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released || state.frame) return;
    state.lastTickAt = 0;
    const token = state.token;
    const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
    const stepPhysics = (timestamp?: any) => {
        if (token !== state.token) return;
        playgroundHandlers.stepPhysics(button, timestamp);
    };
    state.frame = (pacing && typeof pacing.requestPacedFrame === 'function')
        ? pacing.requestPacedFrame(stepPhysics)
        : window.requestAnimationFrame(stepPhysics);
}

export function _stopNekoIdleCat1PlaygroundPhysics(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.frame) return;
    if (typeof state.frame === 'function') {
        try { state.frame(); } catch (_: any) {}
    } else {
        window.cancelAnimationFrame(state.frame);
    }
    state.frame = 0;
}

export function _getNekoIdleCat1PlaygroundScreenPoint(event?: any) {
    const screenX = Number(event && event.screenX);
    const screenY = Number(event && event.screenY);
    return Number.isFinite(screenX) && Number.isFinite(screenY)
        ? { x: screenX, y: screenY }
        : null;
}

export function _isNekoIdleReturnCatDragMovement(deltaX?: any, deltaY?: any) {
    return Math.abs(deltaX) > 5 || Math.abs(deltaY) > 5;
}

export function _dispatchNekoIdleCat1PlaygroundCatDragFact(button?: any, reason?: any, pointer?: any, options: any = {}) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    const activity = state && state.catDragActivity;
    if (!activity || activity.terminalReported) return;
    const body = state.bodies.get('cat');
    if (reason === 'return-ball-drag-motion' && body) {
        activity.pathDistancePx += Math.hypot(body.x - activity.lastX, body.y - activity.lastY);
        activity.lastX = body.x;
        activity.lastY = body.y;
    }
    const terminal = reason === 'return-ball-drag-end' || reason === 'return-ball-drag-cancel';
    if (terminal) {
        activity.terminalReported = true;
        state.catDragActivity = null;
    }
    const point = pointer || { x: activity.lastX + state.pointerOffsetX, y: activity.lastY + state.pointerOffsetY };
    _dispatchNekoIdleReturnBallManualMove(state.container, reason, {
        source: 'cat1-playground',
        activityId: activity.activityId,
        dragSessionId: activity.dragSessionId,
        tier: button.getAttribute('data-neko-idle-tier'),
        clientX: point.x,
        clientY: point.y,
        screenX: point.x + (Number(window.screenX) || 0),
        screenY: point.y + (Number(window.screenY) || 0),
        timestamp: Date.now(),
        pathDistancePx: activity.pathDistancePx,
        displacementPx: Math.hypot(activity.lastX - activity.startX, activity.lastY - activity.startY),
        durationMs: Math.max(0, Date.now() - activity.startedAt),
        dragCancelled: reason === 'return-ball-drag-cancel',
        restoreArt: options.restoreArt !== false
    });
}

// All DOM/carrier/Playground releases use this one screen-coordinate sampler.
export function _createNekoIdleDragSampleSession() {
    return { samples: [], moved: false };
}

export function _recordNekoIdleDragSample(session?: any, detail?: any) {
    if (!session || !detail) return;
    const x = Number(detail.screenX ?? detail.x);
    const y = Number(detail.screenY ?? detail.y);
    const timestamp = Number.isFinite(detail.timestamp) ? detail.timestamp : Date.now();
    if (![x, y, timestamp].every(Number.isFinite)) return;
    const last = session.samples[session.samples.length - 1];
    if (last && timestamp < last.timestamp) return;
    const point: any = { x, y, timestamp };
    if (last && timestamp === last.timestamp) session.samples[session.samples.length - 1] = point;
    else session.samples.push(point);
    while (session.samples.length > 2 && (session.samples.length > 32
        || session.samples[0].timestamp < timestamp - 120)) session.samples.shift();
}

export function _getNekoIdleDragReleaseVelocity(session?: any, releasedAt?: any, cancelled: any = false) {
    if (!session || cancelled || !session.moved) return null;
    const releaseTime = Number.isFinite(releasedAt) ? releasedAt : Date.now();
    const samples = session.samples.filter((point: any) => point.timestamp >= releaseTime - 120
        && point.timestamp <= releaseTime);
    if (samples.length < 2 || releaseTime > Date.now()) return null;
    const first = samples[0], last = samples[samples.length - 1];
    if (releaseTime - last.timestamp > 100) return null;
    const dt = Math.max(8, releaseTime - first.timestamp) / 1000;
    const clamp = (value: any) => Math.max(-1800, Math.min(1800, value));
    return { vx: clamp((last.x - first.x) / dt), vy: clamp((last.y - first.y) / dt) };
}

export function _recordNekoIdleCat1PlaygroundPointerSample(state?: any, event?: any, fallback?: any) {
    if (!state || !state.pointerSampleSession) return;
    const point = _getNekoIdleCat1PlaygroundScreenPoint(event) || fallback;
    if (!point) return;
    _recordNekoIdleDragSample(state.pointerSampleSession, {
        screenX: point.x,
        screenY: point.y,
        timestamp: event && Number.isFinite(event.timestamp) ? event.timestamp : Date.now()
    });
}

export function _dispatchNekoIdleCat1PlaygroundDragState(active?: any, bodyId?: any) {
    try {
        window.dispatchEvent(new CustomEvent('neko:idle-cat1-playground-drag-state', {
            detail: { active: active === true, bodyId: bodyId || '', timestamp: Date.now() }
        }));
    } catch (_: any) {}
}

export function _releaseNekoIdleCat1PlaygroundQuestionBlockPointerHold(state?: any, options?: any) {
    if (!state || !state.container || typeof state.container.getAttribute !== 'function') return false;
    const held = state.container.getAttribute('data-neko-cat1-playground-pointer');
    if (held !== 'question-block' && held !== 'desktop-yarn') return false;
    state.container.removeAttribute('data-neko-cat1-playground-pointer');
    if (!options || options.notify !== false) {
        _dispatchNekoIdleCat1PlaygroundDragState(false, held);
    }
    return true;
}

export function _getNekoIdleCat1PlaygroundPointerVelocity(state?: any, cancelled: any = false, releasedAt: any = Date.now()) {
    return _getNekoIdleDragReleaseVelocity(state && state.pointerSampleSession, releasedAt, cancelled)
        || { vx: 0, vy: 0 };
}

export function _resolveNekoIdleCat1PlaygroundPointerClient(state?: any, body?: any, event?: any) {
    const rawClientX = Number(event && event.clientX);
    const rawClientY = Number(event && event.clientY);
    const fallback: any = {
        x: Number.isFinite(rawClientX) ? rawClientX : 0,
        y: Number.isFinite(rawClientY) ? rawClientY : 0
    };
    if (!state || !body || !event) return fallback;

    const screenX = Number(event.screenX);
    const screenY = Number(event.screenY);
    const windowScreenX = Number(window.screenX);
    const windowScreenY = Number(window.screenY);
    if (![screenX, screenY, windowScreenX, windowScreenY].every(Number.isFinite)) {
        return fallback;
    }

    const screenClient: any = {
        x: screenX - windowScreenX,
        y: screenY - windowScreenY
    };
    if (![screenClient.x, screenClient.y].every(Number.isFinite)) return fallback;

    const clientNextX = fallback.x - state.pointerOffsetX;
    const clientNextY = fallback.y - state.pointerOffsetY;
    const screenNextX = screenClient.x - state.pointerOffsetX;
    const screenNextY = screenClient.y - state.pointerOffsetY;
    const clientDistance = Math.hypot(clientNextX - body.x, clientNextY - body.y);
    const screenDistance = Math.hypot(screenNextX - body.x, screenNextY - body.y);

    return screenDistance + 1 < clientDistance ? screenClient : fallback;
}

export function _getNekoIdleCat1PlaygroundBodyForEvent(state?: any, event?: any) {
    if (!state || !event) return null;
    const target = event.target;
    let matched: any = null;
    state.bodies.forEach((body?: any) => {
        if (matched || !body || !body.element) return;
        if (body.element === target || (typeof body.element.contains === 'function' && body.element.contains(target))) {
            matched = body;
        }
    });
    return matched;
}

export function _getNekoIdleCat1PlaygroundActiveDesktopBody() {
    let matchedButton: any = null;
    let matchedBody: any = null;
    _forEachNekoIdleReturnButton((button?: any) => {
        if (matchedBody || !_isNekoIdleCat1PlaygroundDropActive(button)) return;
        const state = button && button.__nekoIdleCat1PlaygroundDropState;
        if (!state || !state.bodies) return;
        state.bodies.forEach((body?: any) => {
            if (matchedBody || !body || !body.desktop) return;
            matchedButton = button;
            matchedBody = body;
        });
    });
    return matchedButton && matchedBody ? { button: matchedButton, body: matchedBody } : null;
}

export function _suppressNekoIdleCat1PlaygroundClick(button?: any, bodyId?: any) {
    const state = button.__nekoIdleCat1PlaygroundDropState;
    state.suppressClickBodyId = bodyId;
    if (state.suppressClickTimer) clearTimeout(state.suppressClickTimer);
    state.suppressClickTimer = setTimeout(() => {
        if (button.__nekoIdleCat1PlaygroundDropState === state) {
            state.pointerMoved = false;
            state.suppressClickBodyId = '';
            state.suppressClickTimer = 0;
        }
    }, 80);
}

export function _prepareNekoIdleCat1PlaygroundBubbleInputHandoff(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || _isNekoIdleCat1PlaygroundDropActive(button)) return;
    state.thoughtBubblePointerIds.delete(event.pointerId);
    if (state.suppressClickBodyId !== 'thought-bubble') return;
    if (state.suppressClickTimer) clearTimeout(state.suppressClickTimer);
    state.suppressClickBodyId = '';
    state.suppressClickTimer = 0;
}

export function _finishNekoIdleCat1PlaygroundBubblePointer(button?: any, event?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.thoughtBubblePointerIds.delete(event && event.pointerId)) return false;
    _suppressNekoIdleCat1PlaygroundClick(button, 'thought-bubble');
    return true;
}

export function _suppressNekoIdleCat1PlaygroundNonCatNativeEvent(event?: any) {
    if (!event) return;
    try { event.preventDefault(); } catch (_: any) {}
    try { event.stopPropagation(); } catch (_: any) {}
    try { event.stopImmediatePropagation(); } catch (_: any) {}
}

export function _clearNekoIdleCat1PlaygroundPointerListeners(button?: any) {
    const state = button && button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.pointerHandlers) return;
    state.pointerHandlers.forEach((binding?: any) => {
        if (!binding || !binding.element) return;
        binding.element.removeEventListener(binding.type, binding.handler, binding.options || false);
    });
    state.pointerHandlers = [];
}
