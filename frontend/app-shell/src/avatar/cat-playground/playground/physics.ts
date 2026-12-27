/** Compute work areas, collision shapes, physical motion and deformation. */

import {
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_MIN_VELOCITY_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_SPEED_FACTOR,
    _NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_MAX_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_MIN_BODY_MASS,
    _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE,
    _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD,
    _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC,
    _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC,
} from '../../floating-controls/constants';
import { avatarBaseState } from '../../floating-controls/state';
import {
    _dispatchNekoIdleDesktopChatPairMoveBounds,
    _setNekoIdleCat1PairMoveChatPosition,
} from '../idle-journey-and-presentation';

const _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER = 'idle-cat1-playground';

const _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_TARGET_CLASS = 'neko-playground-collision-deformation-target';

export function _getNekoIdleCat1PlaygroundBodyRectFromElement(element?: any) {
    if (!element || typeof element.getBoundingClientRect !== 'function') return null;
    const rect = element.getBoundingClientRect();
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    return rect;
}

export function _normalizeNekoIdleCat1PlaygroundBodyMass(mass?: any) {
    const normalized = Number(mass);
    if (!Number.isFinite(normalized) || normalized <= 0) {
        return _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_BODY_MASS;
    }
    return Math.max(
        _NEKO_IDLE_CAT1_PLAYGROUND_MIN_BODY_MASS,
        Math.min(normalized, _NEKO_IDLE_CAT1_PLAYGROUND_MAX_BODY_MASS)
    );
}

export function _normalizeNekoIdleCat1PlaygroundInsetRatio(ratio?: any) {
    const normalized = Number(ratio);
    if (!Number.isFinite(normalized)) return 0;
    // Wide action art can extend beyond the button's layout box.
    return Math.max(-1, Math.min(normalized, 0.45));
}

export function _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(ratios?: any) {
    return {
        left: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.left),
        top: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.top),
        right: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.right),
        bottom: _normalizeNekoIdleCat1PlaygroundInsetRatio(ratios && ratios.bottom)
    };
}

export function _syncNekoIdleCat1PlaygroundCatVisibleInsets(body?: any, button: any = null) {
    if (!body || body.id !== 'cat') return;
    const registry = window.NekoCatResourceRegistry;
    if (!registry || typeof registry.getAppearanceVisibleInsets !== 'function') return;
    button = button || body.element?.querySelector?.('.neko-idle-return-btn');
    const art = button?.querySelector('.neko-idle-return-art');
    if (!art) return;
    const state = button.__nekoIdleCat1PlaygroundDropState;
    // Keep the held support geometry until release can anchor the new art.
    // Real dragging still updates its own hull immediately.
    if (body.dragging && state && state.pointerBodyId === 'cat' && state.draggingBodyId !== 'cat') return;
    const visual = button.__nekoIdleCat1VisualActionState;
    const source = (visual?.active && visual.geometryAssetUrl) ||
        art.__nekoIdleGifPlaybackBaseSrc || art.getAttribute('src');
    // Hover is anchored by the displayed image, just like a normal wag.
    const geometrySrc = art.__nekoIdleHoverSrc === source ? source :
        registry.getStatePoseBaseUrl?.(source) || source;
    const ratios = registry.getAppearanceVisibleInsets(geometrySrc, {
        facingRight: button.classList.contains('is-cat1-facing-right')
    });
    if (!ratios || ratios === body.visibleInsetRatios) return;
    const previous = body.visibleInsetRatios;
    body.visibleInsetRatios = ratios;
    if (previous && body.grounded && !body.dragging && body.width > 0 && body.height > 0) {
        // An art change keeps its support and velocity; it is not a new fall.
        body.y += body.height * (ratios.bottom - previous.bottom);
        if (Math.abs(body.x - body.wallLeft) <= 0.5) {
            body.x += body.width * (previous.left - ratios.left);
        } else if (Math.abs(body.x - body.wallRight) <= 0.5) {
            body.x += body.width * (ratios.right - previous.right);
        }
        if (!window.NekoDesktopWindowGravity?.isActive(button)) {
            _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y);
        }
    }
}

export function _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body?: any, insetRatios: any = null) {
    _syncNekoIdleCat1PlaygroundCatVisibleInsets(body);
    const ratios = _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(
        insetRatios || (body && body.visibleInsetRatios)
    );
    const width = Number(body && body.width);
    const height = Number(body && body.height);
    return {
        left: Number.isFinite(width) && width > 0 ? width * ratios.left : 0,
        top: Number.isFinite(height) && height > 0 ? height * ratios.top : 0,
        right: Number.isFinite(width) && width > 0 ? width * ratios.right : 0,
        bottom: Number.isFinite(height) && height > 0 ? height * ratios.bottom : 0
    };
}

export function _getNekoIdleCat1PlaygroundBodyCollisionRect(body?: any) {
    if (!body) return null;
    const insets = _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(
        body, body.bodyCollisionInsetRatios
    );
    const left = body.x + insets.left;
    const top = body.y + insets.top;
    const right = body.x + body.width - insets.right;
    const bottom = body.y + body.height - insets.bottom;
    if (right <= left || bottom <= top) {
        return {
            left: body.x,
            top: body.y,
            right: body.x + body.width,
            bottom: body.y + body.height,
            width: body.width,
            height: body.height
        };
    }
    return {
        left: left,
        top: top,
        right: right,
        bottom: bottom,
        width: right - left,
        height: bottom - top
    };
}

export function _getNekoIdleCat1PlaygroundWindowBottomPx() {
    const windowBottom = Number(window.innerHeight);
    return Number.isFinite(windowBottom) && windowBottom > 0 ? windowBottom : 0;
}

export function _getNekoIdleCat1PlaygroundViewportBottomPx() {
    const windowBottom = _getNekoIdleCat1PlaygroundWindowBottomPx();
    const cachedBottom = Number(avatarBaseState.playgroundViewportBottomPx);
    if (Number.isFinite(cachedBottom) && cachedBottom > 0) {
        return Math.min(windowBottom, cachedBottom);
    }
    return windowBottom;
}

export function _getNekoIdleCat1PlaygroundViewportTopPx() {
    const cachedTop = Number(avatarBaseState.playgroundViewportTopPx);
    return Number.isFinite(cachedTop) ? Math.max(0, cachedTop) : 0;
}

export function _getNekoIdleCat1PlaygroundViewportLeftPx() {
    const cachedLeft = Number(avatarBaseState.playgroundViewportLeftPx);
    return Number.isFinite(cachedLeft) ? cachedLeft : 0;
}

export function _getNekoIdleCat1PlaygroundViewportRightPx() {
    const windowRight = Number(window.innerWidth);
    const fallback = Number.isFinite(windowRight) && windowRight > 0 ? windowRight : 0;
    const cachedRight = Number(avatarBaseState.playgroundViewportRightPx);
    if (Number.isFinite(cachedRight) && cachedRight > 0) {
        return Math.min(fallback, cachedRight);
    }
    return fallback;
}

export function _clearNekoIdleCat1PlaygroundWorkArea() {
    avatarBaseState.playgroundViewportBottomPx = null;
    avatarBaseState.playgroundViewportTopPx = null;
    avatarBaseState.playgroundViewportLeftPx = null;
    avatarBaseState.playgroundViewportRightPx = null;
}

export function _readNekoIdleCat1PlaygroundWorkArea(snapshot?: any) {
    const workArea = snapshot && snapshot.display && snapshot.display.workArea;
    const origin = snapshot && snapshot.renderer && snapshot.renderer.screenOrigin;
    const areaX = Number(workArea && workArea.x);
    const areaY = Number(workArea && workArea.y);
    const areaWidth = Number(workArea && workArea.width);
    const areaHeight = Number(workArea && workArea.height);
    if (![areaX, areaY, areaWidth, areaHeight].every(Number.isFinite) || areaWidth <= 0 || areaHeight <= 0) {
        return null;
    }
    const originX = Number(origin?.x);
    const originY = Number(origin?.y);
    const screenX = Number.isFinite(originX) ? originX : (Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0);
    const screenY = Number.isFinite(originY) ? originY : (Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0);
    return {
        left: areaX - screenX,
        right: areaX + areaWidth - screenX,
        top: areaY - screenY,
        bottom: areaY + areaHeight - screenY
    };
}

export function _applyNekoIdleCat1PlaygroundWorkArea(workArea?: any) {
    const windowBottom = _getNekoIdleCat1PlaygroundWindowBottomPx();
    const windowRight = Math.max(0, Number(window.innerWidth) || 0);
    if (!workArea) {
        _clearNekoIdleCat1PlaygroundWorkArea();
        return _getNekoIdleCat1PlaygroundViewportBottomPx();
    }
    const bottom = Math.min(windowBottom, workArea.bottom);
    const appliedBottom = bottom > 0 ? bottom : windowBottom;
    let top = Number.isFinite(workArea.top) ? Math.max(0, workArea.top) : 0;
    let left = Number.isFinite(workArea.left) ? Math.max(0, workArea.left) : 0;
    let right = Number.isFinite(workArea.right) ? Math.min(windowRight, workArea.right) : windowRight;
    if (!(right > left)) {
        left = 0;
        right = windowRight;
    }
    if (!(appliedBottom > top)) top = 0;
    avatarBaseState.playgroundViewportBottomPx = appliedBottom;
    avatarBaseState.playgroundViewportTopPx = top;
    avatarBaseState.playgroundViewportLeftPx = left;
    avatarBaseState.playgroundViewportRightPx = right;
    return avatarBaseState.playgroundViewportBottomPx;
}

export function _normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile(profile?: any) {
    if (!profile || typeof profile !== 'object') return null;
    const strength = Number(profile.strength);
    if (!Number.isFinite(strength) || strength <= 0) return null;
    return Object.freeze({
        strength: Math.max(0, Math.min(1, strength)),
        renderMode: profile.renderMode === 'legacy-child' ? 'legacy-child' : 'self'
    });
}

export function _createNekoIdleCat1PlaygroundPhysicsBody(id?: any, element?: any, options: any = {}) {
    const rect = options.rect || _getNekoIdleCat1PlaygroundBodyRectFromElement(element);
    if (!rect || rect.width <= 0 || rect.height <= 0) return null;
    const width = Number(rect.width);
    const height = Number(rect.height);
    const mass = _normalizeNekoIdleCat1PlaygroundBodyMass(options.mass);
    const collisionDeformationProfile = _normalizeNekoIdleCat1PlaygroundCollisionDeformationProfile(
        options.collisionDeformationProfile
    );
    const steppedRest = options.rotationBehaviors && options.rotationBehaviors.steppedRest;
    const circularRolling = options.rotationBehaviors && options.rotationBehaviors.circularRolling;
    const rotationBehaviors: any = {
        steppedRest: steppedRest && Number(steppedRest.stepRad) > 0
            ? {
                stepRad: Math.abs(Number(steppedRest.stepRad)),
                offsetRad: Number(steppedRest.offsetRad) || 0
            }
            : null,
        circularRolling: circularRolling
            ? { radiusScale: Math.max(0.01, Number(circularRolling.radiusScale) || 1) }
            : null
    };
    const body: any = {
        id: id,
        element: element || null,
        desktop: !!options.desktop,
        mass: mass,
        inverseMass: 1 / mass,
        visibleInsetRatios: _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(options.visibleInsetRatios),
        bodyCollisionInsetRatios: options.bodyCollisionInsetRatios
            ? _normalizeNekoIdleCat1PlaygroundVisibleInsetRatios(options.bodyCollisionInsetRatios)
            : null,
        x: Number(rect.left) || 0,
        y: Number(rect.top) || 0,
        width: width,
        height: height,
        vx: Number(options.vx) || 0,
        vy: Number(options.vy) || 0,
        rotationEnabled: !!options.rotationEnabled,
        rotationElement: Object.prototype.hasOwnProperty.call(options, 'rotationElement')
            ? options.rotationElement
            : (element || null),
        rotationBehaviors: rotationBehaviors,
        rotationBehaviorState: {
            lastPositionX: Number(rect.left) || 0,
            circularRollingContact: false
        },
        rotation: Number(options.rotation) || 0,
        angularVelocity: Number(options.angularVelocity) || 0,
        angularDamping: Number(options.angularDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING,
        angularGroundDamping: Number(options.angularGroundDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING,
        groundHorizontalDampingAt60Hz: options.groundHorizontalDampingAt60Hz != null
            && Number.isFinite(Number(options.groundHorizontalDampingAt60Hz))
            ? Math.max(0, Math.min(1, Number(options.groundHorizontalDampingAt60Hz)))
            : null,
        collisionDeformationProfile: collisionDeformationProfile,
        collisionDeformationElement: options.collisionDeformationElement || null,
        collisionDeformationCleanup: null,
        rotationSettling: false,
        rotationSettleTarget: Number(options.rotationSettleTarget) || 0,
        rotationSettleSpeed: Number(options.rotationSettleSpeed) || _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC,
        dragging: false,
        grounded: false,
        floorY: Math.max(0, _getNekoIdleCat1PlaygroundViewportBottomPx() - height),
        ceilingY: _getNekoIdleCat1PlaygroundViewportTopPx(),
        wallLeft: 0,
        wallRight: Math.max(0, window.innerWidth - width),
        screenOffsetX: Number.isFinite(Number(window.screenX)) ? Number(window.screenX) : 0,
        screenOffsetY: Number.isFinite(Number(window.screenY)) ? Number(window.screenY) : 0
    };
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    return body;
}

export function _activateNekoIdleCat1PlaygroundBodyCollisionDeformation(button?: any, body?: any) {
    const profile = body && body.collisionDeformationProfile;
    const element = body && body.collisionDeformationElement;
    if (!button || !body || !profile || !element) return false;
    if (profile.renderMode === 'self' && element.classList) {
        element.classList.add(_NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_TARGET_CLASS);
    }
    let cleaned = false;
    body.collisionDeformationCleanup = () => {
        if (cleaned) return;
        cleaned = true;
        _clearNekoIdleCat1PlaygroundBodyCollisionDeformation(body);
        if (profile.renderMode === 'self' && element.classList) {
            element.classList.remove(_NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_TARGET_CLASS);
        }
    };
    return true;
}

export function _clearNekoIdleCat1PlaygroundBodyCollisionDeformation(body?: any) {
    if (!body || !body.collisionDeformationElement) return false;
    return !!window.NekoCollisionDeformation?.clearCollisionDeformation(
        body.collisionDeformationElement,
        _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER
    );
}

export function _setNekoIdleCat1PlaygroundBodyPosition(body?: any, left?: any, top?: any, options: any = {}) {
    if (!body) return;
    _stepNekoIdleCat1PlaygroundCircularRollingPosition(body, Number(left) || 0);
    body.x = Number(left) || 0;
    body.y = Number(top) || 0;
    if (body.id === 'cat') {
        if (!window.NekoDesktopWindowGravity?.syncBody(body)) {
            _setNekoIdleCat1PlaygroundFixedBodyPosition(body.element, body.x, body.y);
            if (body.element) body.element.style.transform = 'none';
        }
    } else if (body.desktop) {
        if (body.element) {
            _setNekoIdleCat1PairMoveChatPosition(body.element, body.x, body.y);
        }
        _dispatchNekoIdleDesktopChatPairMoveBounds({
            left: body.screenOffsetX + body.x,
            top: body.screenOffsetY + body.y,
            width: body.width,
            height: body.height
        }, {
            force: !!options.force,
            reason: _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE,
            source: _NEKO_IDLE_CAT1_PLAYGROUND_PAIR_MOVE_SOURCE
        });
    } else if (body.id === 'yarn') {
        _setNekoIdleCat1PairMoveChatPosition(body.element, body.x, body.y);
    } else {
        _setNekoIdleCat1PlaygroundFixedBodyPosition(body.element, body.x, body.y);
    }
    _applyNekoIdleCat1PlaygroundBodyRotation(body);
}

export function _setNekoIdleCat1PlaygroundFixedBodyPosition(element?: any, left?: any, top?: any) {
    if (!element) return;
    element.style.left = `${Math.round(left)}px`;
    element.style.top = `${Math.round(top)}px`;
    element.style.right = '';
    element.style.bottom = '';
}

export function _applyNekoIdleCat1PlaygroundBodyRotation(body?: any) {
    const element = body && body.rotationElement;
    if (!body || !body.rotationEnabled || !element) return;
    element.style.transformOrigin = 'center center';
    element.style.transform = `rotate(${Number(body.rotation) || 0}rad)`;
}

export function _updateNekoIdleCat1PlaygroundBodyBounds(body?: any) {
    if (!body) return;
    const insets = _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
    body.floorY = Math.max(0, _getNekoIdleCat1PlaygroundViewportBottomPx() - body.height + insets.bottom);
    body.ceilingY = _getNekoIdleCat1PlaygroundViewportTopPx() - (Number(insets.top) || 0);
    body.wallLeft = _getNekoIdleCat1PlaygroundViewportLeftPx() - insets.left;
    body.wallRight = Math.max(body.wallLeft, _getNekoIdleCat1PlaygroundViewportRightPx() - body.width + insets.right);
    const windowBounds = body.id === 'cat' && !body.dragging
        && window.NekoDesktopWindowGravity?.getBounds(body.element);
    if (windowBounds) {
        body.floorY = windowBounds.bottom;
        body.wallLeft = windowBounds.left;
        body.wallRight = windowBounds.right;
        if (Number.isFinite(windowBounds.top)) body.ceilingY = windowBounds.top;
    }
}

export function _clampNekoIdleCat1PlaygroundBodyToBounds(body?: any) {
    if (!body) return;
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    body.x = Math.max(body.wallLeft, Math.min(body.x, body.wallRight));
    body.y = Math.max(body.ceilingY, Math.min(body.y, body.floorY));
    body.grounded = body.y >= body.floorY - 0.5;
}

export function _reclampNekoIdleCat1PlaygroundBodyAfterBoundsChange(body?: any) {
    if (!body) return;
    const wasGrounded = !!body.grounded;
    const previousFloor = Number(body.floorY);
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    const previousX = body.x;
    body.x = Math.max(body.wallLeft, Math.min(body.x, body.wallRight));
    const shiftedLaterally = Math.abs(body.x - previousX) > 0.5;
    if (Number.isFinite(body.ceilingY) && body.y < body.ceilingY) {
        body.y = body.ceilingY;
        body.vy = 0;
        if (body.y < body.floorY - 0.5) body.grounded = false;
    }
    if (body.y > body.floorY) {
        body.y = body.floorY;
        body.vy = 0;
        body.grounded = true;
    } else if (wasGrounded && Number.isFinite(previousFloor)
        && Math.abs(body.y - previousFloor) <= 0.5
        && body.floorY > previousFloor + 0.5) {
        body.grounded = false;
    } else if (!wasGrounded) {
        body.grounded = body.y >= body.floorY - 0.5;
    }
    const supported = body.id === 'cat' ? window.NekoDesktopWindowGravity?.isDesktopSupported?.(body) : null;
    if (shiftedLaterally && wasGrounded && body.y < body.floorY - 0.5 && supported === false) {
        body.grounded = false;
    }
    _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: body.desktop });
}

export function _resolveNekoIdleCat1PlaygroundBodyCollisionPair(state?: any, first?: any, second?: any, contacts: any = null, options: any = {}) {
    if (!state || !first || !second || first === second) return false;
    const resolveOptions = options && typeof options === 'object' ? options : {};
    const publish = resolveOptions.publish !== false;
    const touchedBodies = resolveOptions.touchedBodies || null;
    const firstRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(first);
    const secondRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(second);
    if (!firstRect || !secondRect) return false;
    const overlapX = Math.min(firstRect.right, secondRect.right) - Math.max(firstRect.left, secondRect.left);
    const overlapY = Math.min(firstRect.bottom, secondRect.bottom) - Math.max(firstRect.top, secondRect.top);
    if (overlapX <= 0 || overlapY <= 0) return false;

    const contactKey = [String(first.id || ''), String(second.id || '')].sort().join('\u0000');
    const isNewContact = !state.bodyCollisionContacts || !state.bodyCollisionContacts.has(contactKey);
    if (contacts) contacts.add(contactKey);

    const cat = first.id === 'cat' ? first : second.id === 'cat' ? second : null;
    const other = cat === first ? second : first;
    const userImpulse = cat && state.userImpulse === other;
    // Contact with a prop the user actually moved ends the entry exemption.
    // A press without displacement, or another prop's gesture, does not.
    if (cat && state.entryFall && state.entryMovedBodies?.has(other)) state.entryFall = false;
    const recordImpact = (axis?: any, direction?: any, beforeFirst?: any, beforeSecond?: any) => {
        if (!cat || cat.dragging || state.entryFall) return;
        // Positional corrections of separating bodies are not new impacts.
        if (!other.dragging && direction * (beforeFirst - beforeSecond) >= 0) return;
        const impacts = resolveOptions.catImpacts;
        if (!isNewContact && !userImpulse && !impacts?.has(contactKey)) return;
        const change = Math.abs(cat[axis] - (cat === first ? beforeFirst : beforeSecond));
        if (!change) return;
        if (userImpulse) state.userImpulse = null;
        if (impacts) impacts.set(contactKey, Math.max(change, impacts.get(contactKey) || 0));
        else window.nekoCatMind?.recordCatImpact?.(change);
    };
    const firstCanMove = !first.dragging;
    const secondCanMove = !second.dragging;
    if (!firstCanMove && !secondCanMove) return false;

    const firstInverseMass = firstCanMove ? (Number(first.inverseMass) || 1) : 0;
    const secondInverseMass = secondCanMove ? (Number(second.inverseMass) || 1) : 0;
    const totalInverseMass = firstInverseMass + secondInverseMass;
    if (totalInverseMass <= 0) return false;
    const firstMass = _normalizeNekoIdleCat1PlaygroundBodyMass(first.mass);
    const secondMass = _normalizeNekoIdleCat1PlaygroundBodyMass(second.mass);
    const totalMass = firstMass + secondMass;
    const getDraggedPushRatio = (pusherMass?: any, pushedMass?: any) => {
        const draggedPushRatio = Math.min(1, pusherMass / pushedMass);
        return Number.isFinite(draggedPushRatio) && draggedPushRatio > 0 ? draggedPushRatio : 1;
    };
    const firstShare = firstCanMove && secondCanMove
        ? firstInverseMass / totalInverseMass
        : (firstCanMove ? getDraggedPushRatio(secondMass, firstMass) : 0);
    const secondShare = firstCanMove && secondCanMove
        ? secondInverseMass / totalInverseMass
        : (secondCanMove ? getDraggedPushRatio(firstMass, secondMass) : 0);
    const firstCenterX = firstRect.left + firstRect.width / 2;
    const secondCenterX = secondRect.left + secondRect.width / 2;
    const firstCenterY = firstRect.top + firstRect.height / 2;
    const secondCenterY = secondRect.top + secondRect.height / 2;
    // Dragged-vs-free contacts only (exactly one side can move): callers that
    // know the drag speed pass a scaled push velocity and an eject cap, see
    // _getNekoIdleCat1PlaygroundDragResolveOptions. Free-vs-free contacts keep
    // the elastic exchange untouched.
    const dragPushOverride = Number.isFinite(resolveOptions.dragPushVelocityPxPerSec) &&
        resolveOptions.dragPushVelocityPxPerSec >= 0;
    const dragPushVelocity = dragPushOverride
        ? resolveOptions.dragPushVelocityPxPerSec
        : _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC;
    const getDragPushSpeed = (pushedBody?: any, pusherMass?: any, pushedMass?: any) => dragPushVelocity *
        pushedBody.inverseMass *
        getDraggedPushRatio(pusherMass, pushedMass);
    const dragEjectMaxPx = Number.isFinite(resolveOptions.dragEjectMaxPx) && resolveOptions.dragEjectMaxPx > 0
        ? resolveOptions.dragEjectMaxPx
        : Infinity;
    // The desktop mirror body follows the in-game body's window position, so
    // capping its correction would make the two drift apart until next sync.
    const getEjectDistance = (movingBody?: any, distance?: any) => (firstCanMove && secondCanMove) || movingBody.desktop
        ? distance
        : Math.min(distance, dragEjectMaxPx);

    let support = null;
    if (overlapX <= overlapY) {
        const direction = firstCenterX <= secondCenterX ? -1 : 1;
        if (firstCanMove) first.x += direction * getEjectDistance(first, overlapX * firstShare);
        if (secondCanMove) second.x -= direction * getEjectDistance(second, overlapX * secondShare);
        const firstVx = first.vx;
        const secondVx = second.vx;
        if (firstCanMove && secondCanMove) {
            first.vx = ((firstMass * firstVx + secondMass * secondVx) -
                secondMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVx - secondVx)) / totalMass;
            second.vx = ((firstMass * firstVx + secondMass * secondVx) +
                firstMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVx - secondVx)) / totalMass;
        } else if (firstCanMove) {
            first.vx = direction * getDragPushSpeed(first, secondMass, firstMass);
        } else if (secondCanMove) {
            second.vx = -direction * getDragPushSpeed(second, firstMass, secondMass);
        }
        recordImpact('vx', direction, firstVx, secondVx);
        const impactAt = Number.isFinite(resolveOptions.impactAt)
            ? resolveOptions.impactAt
            : (Number.isFinite(state.lastTickAt) && state.lastTickAt > 0
                ? state.lastTickAt
                : performance.now());
        if (isNewContact && firstCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, first, direction < 0 ? 'right' : 'left',
                Math.abs(first.vx - firstVx), impactAt
            );
        }
        if (isNewContact && secondCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, second, direction < 0 ? 'left' : 'right',
                Math.abs(second.vx - secondVx), impactAt
            );
        }
    } else {
        const direction = firstCenterY <= secondCenterY ? -1 : 1;
        const upper = direction < 0 ? first : second;
        const lower = direction < 0 ? second : first;
        if (lower === cat && state.draggingBodyId !== 'cat' && cat.grounded && cat.vy === 0 &&
            (upper.id === 'yarn' || upper.id === 'desktop-yarn')) {
            // Keep the feet on the supporting surface even while the pointer
            // presses the ball down. Only correct the ball once it is free.
            // A cat that is pressed but not yet dragged still stands there.
            support = cat;
            if (!upper.dragging) upper.y -= overlapY;
        } else {
            if (firstCanMove) first.y += direction * getEjectDistance(first, overlapY * firstShare);
            if (secondCanMove) second.y -= direction * getEjectDistance(second, overlapY * secondShare);
        }
        const firstVy = first.vy;
        const secondVy = second.vy;
        const upperVy = upper.vy;
        const landsOnSupport = !!support && !upper.dragging;
        // A throw away from the head only needs positional correction.
        if (firstCanMove && secondCanMove && (!support || upperVy > 0)) {
            first.vy = ((firstMass * firstVy + secondMass * secondVy) -
                secondMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVy - secondVy)) / totalMass;
            second.vy = ((firstMass * firstVy + secondMass * secondVy) +
                firstMass * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION * (firstVy - secondVy)) / totalMass;
        } else if (firstCanMove && !landsOnSupport) {
            first.vy = direction * getDragPushSpeed(first, secondMass, firstMass);
        } else if (secondCanMove && !landsOnSupport) {
            second.vy = -direction * getDragPushSpeed(second, firstMass, secondMass);
        }
        if (landsOnSupport && upperVy > 0) {
            // The cat's impact still depends on mass, but its support
            // absorbs the downward impulse. Reflect the incoming speed
            // and ignore rebounds too small to rise over one slow frame.
            const rebound = upperVy * _NEKO_IDLE_CAT1_PLAYGROUND_BODY_RESTITUTION;
            const restSpeed = Math.max(_NEKO_IDLE_CAT1_PLAYGROUND_FLOOR_REST_SPEED_PX_PER_SEC,
                0.5 * state.gravityPxPerSecond2 * (state.maxDeltaMs / 1000));
            upper.vy = rebound > restSpeed ? -rebound : 0;
        }
        recordImpact('vy', direction, firstVy, secondVy);
        const impactAt = Number.isFinite(resolveOptions.impactAt)
            ? resolveOptions.impactAt
            : (Number.isFinite(state.lastTickAt) && state.lastTickAt > 0
                ? state.lastTickAt
                : performance.now());
        if (isNewContact && firstCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, first, direction < 0 ? 'down' : 'up',
                Math.abs(first.vy - firstVy), impactAt
            );
        }
        if (isNewContact && secondCanMove) {
            _beginNekoIdleCat1PlaygroundCollisionDeformation(
                state.button, second, direction < 0 ? 'up' : 'down',
                Math.abs(second.vy - secondVy), impactAt
            );
        }
        // Report the mass-based impact before the floor absorbs it.
        if (support) support.vy = 0;
    }

    [first, second].forEach((body?: any) => {
        if (body.dragging || body === support) return;
        const resolvedY = body.y;
        _clampNekoIdleCat1PlaygroundBodyToBounds(body);
        if (support && body.y > resolvedY + 0.5) {
            // The ceiling blocked vertical separation. Clear the whole head
            // on the nearest open side, even when the ball spans both edges.
            const head = support === first ? firstRect : secondRect;
            const ball = _getNekoIdleCat1PlaygroundBodyCollisionRect(body);
            if (!ball) return;
            const left = body.x + head.left - ball.right;
            const right = body.x + head.right - ball.left;
            if (left >= body.wallLeft && (right > body.wallRight || body.x - left <= right - body.x)) {
                body.x = left;
            } else if (right <= body.wallRight) {
                body.x = right;
            } else {
                // A very narrow work area can leave only the space below.
                body.y = Math.min(body.floorY, body.y + head.bottom - ball.top);
            }
            body.grounded = false;
        } else if (support && body.vy === 0) {
            body.grounded = true;
            if (Math.abs(body.vx) <= _NEKO_IDLE_CAT1_PLAYGROUND_GROUND_STOP_VELOCITY_PX_PER_SEC) body.vx = 0;
        }
        if (publish) {
            _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: body.desktop });
        } else if (touchedBodies) {
            touchedBodies.add(body);
        }
    });
    return true;
}

// Push velocity a dragged body hands to what it touches, from the drag speed
// the pointer events measured. A non-finite or negative speed counts as a
// still hold, so the result is always a finite value within the bounds.
export function _getNekoIdleCat1PlaygroundDragPushVelocity(dragSpeedPxPerSec?: any) {
    const speed = Number(dragSpeedPxPerSec);
    const safeSpeed = Number.isFinite(speed) && speed > 0 ? speed : 0;
    return Math.max(
        _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_MIN_VELOCITY_PX_PER_SEC,
        Math.min(
            _NEKO_IDLE_CAT1_PLAYGROUND_BODY_PUSH_VELOCITY_PX_PER_SEC,
            safeSpeed * _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_PUSH_SPEED_FACTOR
        )
    );
}

// Resolver options for passes that run while a body is being dragged; empty
// (original resolver behaviour) when nothing is dragged.
// Pointer event time for drag-speed sampling. DOM events expose `timeStamp`;
// desktop-forwarded events carry a lowercase `timestamp`.
export function _getNekoIdleCat1PlaygroundPointerEventTime(event?: any, fallback: any = performance.now()) {
    const eventTime = event && Number.isFinite(event.timeStamp)
        ? event.timeStamp
        : Number(event && event.timestamp);
    return Number.isFinite(eventTime) && eventTime > 0 ? eventTime : fallback;
}

export function _getNekoIdleCat1PlaygroundDragResolveOptions(state?: any) {
    const dragged = state && state.draggingBodyId && state.bodies
        ? state.bodies.get(state.draggingBodyId)
        : null;
    if (!dragged || !dragged.dragging) return {};
    return {
        dragPushVelocityPxPerSec: _getNekoIdleCat1PlaygroundDragPushVelocity(state.dragSpeedPxPerSec),
        dragEjectMaxPx: _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX
    };
}

export function _resolveNekoIdleCat1PlaygroundBodyCollisions(state?: any, options: any = {}) {
    if (!state || !state.bodies) return false;
    const resolveOptions = options && typeof options === 'object' ? options : {};
    const preserveContacts = resolveOptions.preserveContacts === true;
    if (state.bodies.size < 2) {
        if (!preserveContacts) {
            state.bodyCollisionContacts = new Set();
            if (state.pendingDragSweepContacts) state.pendingDragSweepContacts.clear();
        }
        return false;
    }
    const bodies = Array.from(state.bodies.values()).filter((body?: any) => !!body && !body.actionControl);
    const contacts = resolveOptions.contacts || new Set();
    let resolved = false;
    for (let i = 0; i < bodies.length; i += 1) {
        for (let j = i + 1; j < bodies.length; j += 1) {
            resolved = _resolveNekoIdleCat1PlaygroundBodyCollisionPair(
                state, bodies[i], bodies[j], contacts, resolveOptions
            ) || resolved;
        }
    }
    if (preserveContacts) {
        if (!state.bodyCollisionContacts) state.bodyCollisionContacts = new Set();
        contacts.forEach((contactKey?: any) => state.bodyCollisionContacts.add(contactKey));
    } else {
        if (state.pendingDragSweepContacts instanceof Map && state.pendingDragSweepContacts.size > 0) {
            const currentNow = Number.isFinite(resolveOptions.impactAt)
                ? resolveOptions.impactAt
                : (Number.isFinite(state.lastTickAt) && state.lastTickAt > 0
                    ? state.lastTickAt
                    : performance.now());
            state.pendingDragSweepContacts.forEach((confirmedAt?: any, contactKey?: any) => {
                const ids = String(contactKey || '').split('\u0000');
                const first = ids.length === 2 ? state.bodies.get(ids[0]) : null;
                const second = ids.length === 2 ? state.bodies.get(ids[1]) : null;
                if (!first || !second || first.actionControl || second.actionControl ||
                    (!first.dragging && !second.dragging)) {
                    state.pendingDragSweepContacts.delete(contactKey);
                    return;
                }
                const firstRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(first);
                const secondRect = _getNekoIdleCat1PlaygroundBodyCollisionRect(second);
                if (!firstRect || !secondRect) {
                    state.pendingDragSweepContacts.delete(contactKey);
                    return;
                }
                const overlapX = Math.min(firstRect.right, secondRect.right) - Math.max(firstRect.left, secondRect.left);
                const overlapY = Math.min(firstRect.bottom, secondRect.bottom) - Math.max(firstRect.top, secondRect.top);
                const stillTouching = overlapX >= -1 && overlapY >= -1;
                const withinRetainGap = overlapX >= -_NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX &&
                    overlapY >= -_NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_GAP_PX;
                const withinRetainWindow = Number.isFinite(confirmedAt) &&
                    (currentNow - confirmedAt) <= _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_CONTACT_RETAIN_MS;
                if (stillTouching || (withinRetainGap && withinRetainWindow)) {
                    contacts.add(contactKey);
                } else {
                    state.pendingDragSweepContacts.delete(contactKey);
                }
            });
        }
        state.bodyCollisionContacts = contacts;
    }
    return resolved;
}

export function _isNekoIdleCat1PlaygroundBodyRotating(body?: any) {
    return !!(body && body.rotationEnabled &&
        Math.abs(Number(body.angularVelocity) || 0) > _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC);
}

export function _isNekoIdleCat1PlaygroundBodySettlingRotation(body?: any) {
    return !!(body && body.rotationEnabled && body.rotationSettling);
}

export function _isNekoIdleCat1PlaygroundBodyRestRotationPending(body?: any) {
    if (!_shouldNekoIdleCat1PlaygroundBodySettleRotation(body)) return false;
    if (body.rotationSettling) return true;
    const target = _getNekoIdleCat1PlaygroundNearestRestRotation(body);
    return Math.abs((Number(body.rotation) || 0) - target) > _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD ||
        Math.abs(Number(body.angularVelocity) || 0) > _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC;
}

export function _clampNekoIdleCat1PlaygroundAngularVelocity(value?: any) {
    const velocity = Number(value) || 0;
    return Math.max(
        -_NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC,
        Math.min(velocity, _NEKO_IDLE_CAT1_PLAYGROUND_MAX_ANGULAR_VELOCITY_RAD_PER_SEC)
    );
}

export function _getNekoIdleCat1PlaygroundThrowAngularVelocity(body?: any, velocity?: any, state?: any) {
    if (!body || !body.rotationEnabled || !velocity || !state) return 0;
    const width = Math.max(1, Number(body.width) || 1);
    const height = Math.max(1, Number(body.height) || 1);
    const pointerOffsetX = Number(state.pointerOffsetX);
    const pointerOffsetY = Number(state.pointerOffsetY);
    const rx = (Number.isFinite(pointerOffsetX) ? pointerOffsetX : width / 2) - width / 2;
    const ry = (Number.isFinite(pointerOffsetY) ? pointerOffsetY : height / 2) - height / 2;
    const radiusSquared = (rx * rx) + (ry * ry);
    const safeRadiusSquared = Math.max(radiusSquared, Math.pow(Math.max(width, height), 2) * 0.16);
    let angularVelocity = ((rx * velocity.vy) - (ry * velocity.vx)) / safeRadiusSquared;
    if (Math.abs(angularVelocity) < 0.25) {
        angularVelocity = velocity.vx / Math.max(width, height) * 0.65;
    }
    return _clampNekoIdleCat1PlaygroundAngularVelocity(angularVelocity);
}

export function _getNekoIdleCat1PlaygroundCircularRollingBehavior(body?: any) {
    return body && body.rotationBehaviors && body.rotationBehaviors.circularRolling || null;
}

export function _getNekoIdleCat1PlaygroundCircularRollingRadius(body?: any) {
    const behavior = _getNekoIdleCat1PlaygroundCircularRollingBehavior(body);
    if (!behavior) return 0;
    const insets = _getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(body);
    const visibleWidth = Math.max(1, (Number(body.width) || 1) - insets.left - insets.right);
    const visibleHeight = Math.max(1, (Number(body.height) || 1) - insets.top - insets.bottom);
    return Math.max(1, Math.min(visibleWidth, visibleHeight) * 0.5 * behavior.radiusScale);
}

export function _isNekoIdleCat1PlaygroundCircularRollingContact(body?: any) {
    return !!(_getNekoIdleCat1PlaygroundCircularRollingBehavior(body) &&
        body.rotationBehaviorState && body.rotationBehaviorState.circularRollingContact &&
        (body.grounded || body.dragging));
}

export function _stepNekoIdleCat1PlaygroundCircularRollingPosition(body?: any, nextX?: any) {
    if (!body || !body.rotationBehaviorState) return false;
    const behavior = _getNekoIdleCat1PlaygroundCircularRollingBehavior(body);
    const state = body.rotationBehaviorState;
    const previousX = Number(state.lastPositionX);
    state.lastPositionX = Number(nextX) || 0;
    if (!body.rotationEnabled || !behavior || (!body.grounded && !body.dragging)) {
        state.circularRollingContact = false;
        return false;
    }
    if (!state.circularRollingContact || !Number.isFinite(previousX)) {
        state.circularRollingContact = true;
        return false;
    }
    const deltaX = state.lastPositionX - previousX;
    const radius = _getNekoIdleCat1PlaygroundCircularRollingRadius(body);
    if (Math.abs(deltaX) <= 0.0001 || radius <= 0) return false;
    body.rotation = (Number(body.rotation) || 0) + deltaX / radius;
    return true;
}

export function _getNekoIdleCat1PlaygroundSteppedRestBehavior(body?: any) {
    return body && body.rotationBehaviors && body.rotationBehaviors.steppedRest || null;
}

export function _getNekoIdleCat1PlaygroundNearestRestRotation(body?: any) {
    const rotation = Number(body && body.rotation) || 0;
    const behavior = _getNekoIdleCat1PlaygroundSteppedRestBehavior(body);
    const step = Math.abs(Number(behavior && behavior.stepRad) || 0);
    if (step <= 0) return rotation;
    const offset = Number(behavior && behavior.offsetRad) || 0;
    return Math.round((rotation - offset) / step) * step + offset;
}

export function _shouldNekoIdleCat1PlaygroundBodySettleRotation(body?: any) {
    const behavior = _getNekoIdleCat1PlaygroundSteppedRestBehavior(body);
    return !!(body && body.rotationEnabled &&
        behavior && Math.abs(Number(behavior.stepRad) || 0) > 0 &&
        body.grounded &&
        !body.dragging);
}

export function _stepNekoIdleCat1PlaygroundBodyRestRotation(body?: any, dt?: any) {
    if (!body || !body.rotationEnabled) return false;
    const shouldSettle = _shouldNekoIdleCat1PlaygroundBodySettleRotation(body);
    if (!shouldSettle) {
        if (body.rotationSettling && (!body.grounded || body.dragging)) {
            body.rotationSettling = false;
        }
        return false;
    }
    if (!body.rotationSettling) {
        body.rotationSettleTarget = _getNekoIdleCat1PlaygroundNearestRestRotation(body);
        if (Math.abs((Number(body.rotation) || 0) - body.rotationSettleTarget) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD &&
            Math.abs(Number(body.angularVelocity) || 0) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC) {
            body.rotation = body.rotationSettleTarget;
            body.angularVelocity = 0;
            _applyNekoIdleCat1PlaygroundBodyRotation(body);
            return false;
        }
        body.rotationSettling = true;
    }

    const current = Number(body.rotation) || 0;
    const target = Number(body.rotationSettleTarget) || 0;
    const delta = target - current;
    const settleSpeed = Math.max(0.001, Number(body.rotationSettleSpeed) ||
        _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_SPEED_RAD_PER_SEC);
    const damping = Math.exp(-settleSpeed * 0.9 * Math.max(0, dt));
    body.angularVelocity = _clampNekoIdleCat1PlaygroundAngularVelocity(
        ((Number(body.angularVelocity) || 0) + (delta * settleSpeed * settleSpeed * dt)) * damping
    );
    body.rotation = current + ((Number(body.angularVelocity) || 0) * dt);

    if (Math.abs(delta) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_SETTLE_EPSILON_RAD &&
        Math.abs(Number(body.angularVelocity) || 0) <= _NEKO_IDLE_CAT1_PLAYGROUND_ROTATION_STOP_RAD_PER_SEC) {
        body.rotation = target;
        body.angularVelocity = 0;
        body.rotationSettling = false;
        _applyNekoIdleCat1PlaygroundBodyRotation(body);
        return false;
    }
    _applyNekoIdleCat1PlaygroundBodyRotation(body);
    return true;
}

export function _stepNekoIdleCat1PlaygroundBodyRotation(body?: any, dt?: any) {
    if (!body || !body.rotationEnabled) return false;
    if (body.rotationSettling) return false;
    if (_isNekoIdleCat1PlaygroundCircularRollingContact(body)) {
        const radius = _getNekoIdleCat1PlaygroundCircularRollingRadius(body);
        body.angularVelocity = radius > 0
            ? _clampNekoIdleCat1PlaygroundAngularVelocity((Number(body.vx) || 0) / radius)
            : 0;
        if (!_isNekoIdleCat1PlaygroundBodyRotating(body)) body.angularVelocity = 0;
        return false;
    }
    if (!_isNekoIdleCat1PlaygroundBodyRotating(body)) {
        body.angularVelocity = 0;
        return false;
    }
    body.rotation = (Number(body.rotation) || 0) + ((Number(body.angularVelocity) || 0) * dt);
    const baseDamping = Number(body.angularDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_ANGULAR_DAMPING;
    const groundDamping = Number(body.angularGroundDamping) || _NEKO_IDLE_CAT1_PLAYGROUND_DEFAULT_GROUND_ANGULAR_DAMPING;
    const damping = body.grounded
        ? Math.min(baseDamping, groundDamping)
        : baseDamping;
    body.angularVelocity *= Math.pow(damping, Math.max(1, dt * 60));
    if (!_isNekoIdleCat1PlaygroundBodyRotating(body)) {
        body.angularVelocity = 0;
    }
    _applyNekoIdleCat1PlaygroundBodyRotation(body);
    return true;
}

export function _syncNekoIdleCat1PlaygroundCatGeometry(button?: any) {
    const state = button.__nekoIdleCat1PlaygroundDropState;
    if (!state || !state.active || state.released) return;
    const body = state.bodies.get('cat');
    if (!body) return;
    _updateNekoIdleCat1PlaygroundBodyBounds(body);
    if (!body.dragging) {
        _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: true });
    }
}

export function _beginNekoIdleCat1PlaygroundCollisionDeformation(button?: any, body?: any, direction?: any, impactVelocityChange?: any, timestamp?: any) {
    const profile = body && body.collisionDeformationProfile;
    const element = body && body.collisionDeformationElement;
    if (!button || !body || !profile || !element || body.dragging) return false;
    const reduceMotion = !!(window.matchMedia
        && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    return !!window.NekoCollisionDeformation?.beginCollisionDeformation(element, {
        owner: _NEKO_IDLE_CAT1_PLAYGROUND_DEFORMATION_OWNER,
        direction,
        impactVelocityChange,
        startedAt: timestamp,
        reducedMotion: reduceMotion,
        strength: profile.strength,
        visibleInsetRatios: body.visibleInsetRatios,
    });
}

export function _renderNekoIdleCat1PlaygroundBodyCollisionDeformation(body?: any, timestamp?: any, reducedMotion?: any) {
    if (!body || !body.collisionDeformationProfile || !body.collisionDeformationElement) return false;
    return !!window.NekoCollisionDeformation?.renderCollisionDeformation(
        body.collisionDeformationElement,
        timestamp,
        reducedMotion,
        body.visibleInsetRatios
    );
}

export function _renderNekoIdleCat1PlaygroundCollisionDeformations(state?: any, timestamp?: any, reducedMotion?: any) {
    if (!state || !state.bodies) return false;
    let active = false;
    state.bodies.forEach((body?: any) => {
        active = _renderNekoIdleCat1PlaygroundBodyCollisionDeformation(
            body,
            timestamp,
            reducedMotion
        ) || active;
    });
    return active;
}
