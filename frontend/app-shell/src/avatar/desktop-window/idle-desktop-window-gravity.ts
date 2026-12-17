/**
 * frontend/app-shell/src/avatar/desktop-window/idle-desktop-window-gravity.ts
 * Gravity shared by every cat tier and action. The window is a moving box:
 * collisions use wall-relative velocity, while the cat keeps its own inertia.
 * Non-movement actions keep their art; walks resume after settling. Physics
 * owns motion and containment. The playground delegates its cat body here.
 *
 * Strictly zero top-level side effects: initialized only when
 * `initIdleDesktopWindowGravity()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('avatar-ui-buttons-desktop-window')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

declare global {
    var _getActiveNekoIdleReturnTier: any;
    var _getNekoGoodbyeIdleAppearance: any;
    var _NEKO_GOODBYE_IDLE_APPEARANCE_CAT: any;
    var _getNekoIdleReturnContainerFromButton: any;
    var _syncNekoIdleCat1PlaygroundCatVisibleInsets: any;
    var _getNekoIdleCat1PlaygroundViewportLeftPx: any;
    var _getNekoIdleCat1PlaygroundViewportRightPx: any;
    var _getNekoIdleCat1PlaygroundViewportTopPx: any;
    var _getNekoIdleCat1PlaygroundViewportBottomPx: any;
    var _startNekoIdleCat1PlaygroundPhysics: any;
    var _setNekoIdleCat1PlaygroundBodyPosition: any;
    var _createNekoIdleDragSampleSession: any;
    var _recordNekoIdleDragSample: any;
    var _getNekoIdleDragReleaseVelocity: any;

    interface Window {
        nekoDesktopWindowSensingContext?: any;
        nekoFramePacing?: any;
        NekoDesktopWindowGravity?: any;
        nekoCatMind?: any;
    }
}

export function initIdleDesktopWindowGravity(): void {
    const sensingContext = window.nekoDesktopWindowSensingContext;
    if (!sensingContext || typeof sensingContext.subscribe !== 'function') return;

    const KIND = 'desktop-window-gravity';
    const ACTIVE_CLASS = 'is-desktop-window-gravity';
    const MANUAL_MOVE_EVENT = 'neko:return-ball-manual-move';
    const PLAYGROUND_EVENT = 'neko:idle-cat1-playground-state';
    const GRAVITY = 1440;
    const RESTITUTION = 0.52;
    const MAX_SPEED = 1800;
    const REST_SPEED = 38;
    const PINNED_WINDOW_EJECT_SPEED = 900;
    const MAX_STEP_SECONDS = 1 / 120;
    const MAX_FRAME_SECONDS = 0.05;
    const MAX_SAMPLE_SECONDS = 0.8;
    const CONTACT_EPSILON = 0.5;
    // Fallback for callers without a Playground body. Real bodies supply the
    // current asset's stable, frame-union hull through the resource registry.
    const insets = Object.freeze({ left: 89 / 512, top: 49 / 512, right: 118 / 512, bottom: 19 / 512 });
    let current: any = null;
    let latest: any = null;

    function schedulePacedFrame(callback: FrameRequestCallback): any {
        const pacing = typeof window !== 'undefined' ? window.nekoFramePacing : null;
        if (pacing && typeof pacing.requestPacedFrame === 'function') {
            return pacing.requestPacedFrame(callback);
        }
        return window.requestAnimationFrame(callback);
    }

    function cancelPacedFrame(handle: any): void {
        if (!handle) return;
        if (typeof handle === 'function') {
            try { handle(); } catch (_) {}
            return;
        }
        window.cancelAnimationFrame(handle);
    }
    let lastFreeDesktopSceneAt = 0;
    // Only an explicit pointer release may hand the cat to a window.
    // A held drag is free, while a throw and a fresh native scene must never
    // claim a stationary cat.
    let pendingAdmission: any = null;
    let sceneUnavailable = false;
    let playgroundActive = false;
    let disposed = false;
    let removalObserver: MutationObserver | null = null;
    let dragMotions = new WeakMap<object, any>();
    let cachedBorders: { key: string; borders: any[] } | null = null;
    // A stationary press sets body.dragging, so a window that disappears during
    // the press cannot drop the cat until the pointer is released.
    const lostDesktopSupport = new WeakSet<object>();

    function now(): number {
        return typeof performance !== 'undefined' && typeof performance.now === 'function'
            ? performance.now() : Date.now();
    }

    function prefersReducedMotion(): boolean {
        return !!(window.matchMedia
            && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    }

    function refreshReducedMotion(state: any): boolean {
        if (!state || !state.button) return !!(state && state.reduceMotion);
        state.reduceMotion = prefersReducedMotion();
        return state.reduceMotion;
    }

    function rect(value: any): { x: number; y: number; width: number; height: number } | null {
        if (!value) return null;
        const x = Number(value.x === undefined ? value.left : value.x);
        const y = Number(value.y === undefined ? value.top : value.y);
        const width = Number(value.width);
        const height = Number(value.height);
        if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0) return null;
        return { x, y, width, height };
    }

    function clampSpeed(value: number): number {
        return Math.max(-MAX_SPEED, Math.min(MAX_SPEED, value));
    }

    function screenOrigin(): { x: number; y: number } {
        return {
            x: Number(window.screenX ?? (window as any).screenLeft) || 0,
            y: Number(window.screenY ?? (window as any).screenTop) || 0,
        };
    }

    function boundsFor(windowRect: any, size: any, body: any = null, origin: any = null): any {
        const target = rect(windowRect);
        const viewportWidth = Number(window.innerWidth);
        const viewportHeight = Number(window.innerHeight);
        if (!target || !size || !Number.isFinite(viewportWidth) || !Number.isFinite(viewportHeight)) return null;
        const sampleOrigin = origin && Number.isFinite(origin.x) && Number.isFinite(origin.y)
            ? origin : screenOrigin();
        origin = sampleOrigin;
        const hull = body && body.visibleInsetRatios || insets;
        // The collision hull excludes transparent GIF margins. Keep its visible
        // part on screen even when the native window extends beyond the display.
        const bounds = {
            left: Math.max(0, target.x - origin.x) - size.width * hull.left,
            right: Math.min(viewportWidth, target.x - origin.x + target.width) - size.width * (1 - hull.right),
            top: Math.max(0, target.y - origin.y) - size.height * hull.top,
            bottom: Math.min(viewportHeight, target.y - origin.y + target.height) - size.height * (1 - hull.bottom),
        };
        return bounds.right - bounds.left >= 2 && bounds.bottom - bounds.top >= 2 ? bounds : null;
    }

    function isCat(button: any, container: any): boolean {
        return !!(button && container && button.isConnected !== false && container.isConnected !== false
            && container.style.display !== 'none'
            && ['cat1', 'cat2', 'cat3'].includes(button.getAttribute('data-neko-idle-tier'))
            && ['cat1', 'cat2', 'cat3'].includes(_getActiveNekoIdleReturnTier())
            && _getNekoGoodbyeIdleAppearance() === _NEKO_GOODBYE_IDLE_APPEARANCE_CAT);
    }

    function isReturning(button: any): boolean {
        const container = _getNekoIdleReturnContainerFromButton(button);
        // The general return/action guard also includes the drag click guard,
        // which remains set briefly after mouseup. That guard must not discard
        // a throw or stop its following frames; only a real return owns physics.
        return container?.getAttribute('data-neko-model-cat-transitioning') === 'cat-to-model';
    }

    function getBody(button: any, synchronize = true): any {
        const playground = button && button.__nekoIdleCat1PlaygroundDropState;
        const body = playground && playground.active && !playground.released
            && playground.bodies && playground.bodies.get('cat') || null;
        if (synchronize && body && typeof _syncNekoIdleCat1PlaygroundCatVisibleInsets === 'function') {
            _syncNekoIdleCat1PlaygroundCatVisibleInsets(body, button);
        }
        return body;
    }

    function contains(bounds: any, position: any): boolean {
        return !!(bounds && position && position.x >= bounds.left - CONTACT_EPSILON
            && position.x <= bounds.right + CONTACT_EPSILON
            && position.y >= bounds.top - CONTACT_EPSILON && position.y <= bounds.bottom + CONTACT_EPSILON);
    }

    function desktopBounds(size: any, hull: any, origin: any): any {
        const left = typeof _getNekoIdleCat1PlaygroundViewportLeftPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportLeftPx() : 0;
        const right = typeof _getNekoIdleCat1PlaygroundViewportRightPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportRightPx() : window.innerWidth;
        const top = typeof _getNekoIdleCat1PlaygroundViewportTopPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportTopPx() : 0;
        const bottom = typeof _getNekoIdleCat1PlaygroundViewportBottomPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportBottomPx() : window.innerHeight;
        return boundsFor({
            x: origin.x + left, y: origin.y + top, width: right - left, height: bottom - top,
        }, size, { visibleInsetRatios: hull }, origin);
    }

    function sceneFor(result: any): any[] {
        if (!result || result.status === 'unavailable') return [];
        // Legacy sensing has only the focused-window rect and is not a gravity
        // scene. Treating it as a synthetic container makes Playground gravity
        // depend on focus and reintroduces the old owner ambiguity.
        return Array.isArray(result.windows) ? result.windows : [];
    }

    function sceneSignature(scene: any[]): string {
        return scene.map(item => `${item.key}:${item.collisionOnly === true}:${item.rect.x},${item.rect.y},${item.rect.width},${item.rect.height}`).join('|');
    }

    function localRect(value: any, origin = screenOrigin()): { x: number; y: number; width: number; height: number } {
        return { x: value.x - origin.x, y: value.y - origin.y, width: value.width, height: value.height };
    }

    function rayInterval(position: number, direction: number, low: number, high: number): [number, number] | null {
        if (!direction) return position > low && position < high ? [-Infinity, Infinity] : null;
        const a = (low - position) / direction;
        const b = (high - position) / direction;
        return [Math.min(a, b), Math.max(a, b)];
    }

    function closestUncoveredPosition(position: any, obstacles: any[], bounds: any): { x: number; y: number } | null {
        // Between vertical edges the same windows block the column. A closest
        // point must lie at the cat's current x, a window edge, or a screen edge.
        const columns = new Set([
            Math.max(bounds.left, Math.min(bounds.right, position.x)), bounds.left, bounds.right,
        ]);
        for (const { left, right } of obstacles) {
            if (left > bounds.left && left < bounds.right) columns.add(left);
            if (right > bounds.left && right < bounds.right) columns.add(right);
        }
        const y = Math.max(bounds.top, Math.min(bounds.bottom, position.y));
        let closest: { x: number; y: number } | null = null;
        let bestDistance = Infinity;
        for (const x of columns) {
            if (Math.abs(x - position.x) >= bestDistance) continue;
            const spans: [number, number][] = obstacles.filter(r => x > r.left && x < r.right)
                .map((r): [number, number] => [r.top, r.bottom]).sort((a, b) => a[0] - b[0]);
            const covered: [number, number][] = [];
            for (const [top, bottom] of spans) {
                const last = covered[covered.length - 1];
                if (last && top < last[1]) last[1] = Math.max(last[1], bottom);
                else covered.push([top, bottom]);
            }
            const blocking = covered.find(([top, bottom]) => y > top && y < bottom);
            for (const targetY of blocking || [y]) {
                if (targetY < bounds.top || targetY > bounds.bottom) continue;
                const distance = Math.hypot(x - position.x, targetY - position.y);
                if (distance >= bestDistance) continue;
                closest = { x, y: targetY };
                bestDistance = distance;
            }
        }
        return closest;
    }

    function pinnedWindowExit(state: any, scene: any[], origin: any): any {
        const { x, y, size, hull } = state;
        const obstacles: any[] = [];
        let covered: any;
        for (const item of scene) {
            if (item.collisionOnly !== true) continue;
            const r = localRect(item.rect, origin);
            // Expand the window by the visible hull so the exit clears the entire cat.
            const obstacle = {
                left: r.x - size.width * (1 - hull.right),
                right: r.x + r.width - size.width * hull.left,
                top: r.y - size.height * (1 - hull.bottom),
                bottom: r.y + r.height - size.height * hull.top,
            };
            obstacles.push(obstacle);
            if (!covered && x > obstacle.left + CONTACT_EPSILON && x < obstacle.right - CONTACT_EPSILON
                && y > obstacle.top + CONTACT_EPSILON && y < obstacle.bottom - CONTACT_EPSILON) {
                covered = obstacle;
            }
        }
        if (!covered) return null;
        const bounds = desktopBounds(size, hull, origin);
        if (!bounds) return null;

        function exitAlong(dx: number, dy: number): any {
            const spans: [number, number][] = [];
            for (const obstacle of obstacles) {
                const horizontal = rayInterval(x, dx, obstacle.left, obstacle.right);
                const vertical = rayInterval(y, dy, obstacle.top, obstacle.bottom);
                if (!horizontal || !vertical) continue;
                const entry = Math.max(horizontal[0], vertical[0]);
                const exit = Math.min(horizontal[1], vertical[1]);
                if (exit > Math.max(entry, 0)) spans.push([entry, exit]);
            }
            spans.sort((a, b) => a[0] - b[0]);
            let distance = 0;
            for (const [entry, exit] of spans) {
                if (entry > distance + CONTACT_EPSILON) break;
                distance = Math.max(distance, exit);
            }
            // Use the first gap beyond all windows that overlap along this ray.
            const target = { x: x + dx * (distance + CONTACT_EPSILON), y: y + dy * (distance + CONTACT_EPSILON) };
            if (target.x < bounds.left || target.x > bounds.right || target.y < bounds.top || target.y > bounds.bottom) {
                return null;
            }
            return { ...target, dx, dy, bounds };
        }

        const dx = x - (covered.left + covered.right) / 2;
        const dy = y - (covered.top + covered.bottom) / 2;
        const length = Math.hypot(dx, dy);
        const outward = length > CONTACT_EPSILON && exitAlong(dx / length, dy / length);
        if (outward) return outward;
        // Overlapping windows can leave a clear corner while blocking every straight exit.
        const closest = closestUncoveredPosition(state, obstacles, bounds);
        if (!closest) return null;
        const distance = Math.hypot(closest.x - x, closest.y - y);
        return { ...closest, dx: (closest.x - x) / distance, dy: (closest.y - y) / distance, bounds };
    }

    function ejectFromPinnedWindow(
        state: any,
        scene: any[],
        exit: any = pinnedWindowExit(state, scene, screenOrigin()),
    ): boolean {
        if (!exit) return false;
        const speed = prefersReducedMotion() ? 0 : PINNED_WINDOW_EJECT_SPEED;
        Object.assign(state, {
            x: exit.x, y: exit.y, vx: exit.dx * speed, vy: exit.dy * speed, grounded: false,
        });
        const bounds = state.bounds;
        if (state.windowKey && (exit.x < bounds.left || exit.x > bounds.right
            || exit.y < bounds.top || exit.y > bounds.bottom)) {
            state.windowKey = '';
            state.bounds = exit.bounds;
            state.borders = buildBorders(scene, '');
        }
        return true;
    }

    function buildBorders(scene: any[], ownerKey: any): any[] {
        const origin = screenOrigin();
        const cacheKey = `${ownerKey == null ? '\0' : ownerKey}|${origin.x},${origin.y}|${window.innerWidth},${window.innerHeight}|${sceneSignature(scene)}`;
        if (cachedBorders && cachedBorders.key === cacheKey) return cachedBorders.borders;
        const borders: any[] = [];
        const windows = scene.map(item => ({ ...item, rect: localRect(item.rect, origin) }));
        windows.forEach((item, index) => {
            if (item.key === ownerKey) return;
            const r = item.rect;
            const sides: [string, string, number, number, number][] = [
                ['left', 'x', r.x, r.y, r.y + r.height],
                ['right', 'x', r.x + r.width, r.y, r.y + r.height],
                ['top', 'y', r.y, r.x, r.x + r.width],
                ['bottom', 'y', r.y + r.height, r.x, r.x + r.width],
            ];
            for (const [side, axis, line, low, high] of sides) {
                const axisLimit = axis === 'x' ? window.innerWidth : window.innerHeight;
                const tangentLimit = axis === 'x' ? window.innerHeight : window.innerWidth;
                if (line < 0 || line > axisLimit) continue;
                let spans: [number, number][] = [[Math.max(0, low), Math.min(tangentLimit, high)]];
                // Only painted foreground rectangles obscure a border. App
                // carriers are absent, so transparent gaps remain traversable.
                for (const foreground of windows.slice(0, index)) {
                    // Pinned surfaces stay solid in pinnedWindowExit regardless
                    // of native order. Keep their outer edges solid as well.
                    if (item.collisionOnly && !foreground.collisionOnly) continue;
                    const f = foreground.rect;
                    const min = axis === 'x' ? f.x : f.y;
                    const max = min + (axis === 'x' ? f.width : f.height);
                    if (line < min || line > max) continue;
                    const a = axis === 'x' ? f.y : f.x;
                    const b = a + (axis === 'x' ? f.height : f.width);
                    spans = spans.flatMap(([start, end]): [number, number][] => b <= start || a >= end ? [[start, end]]
                        : ([[start, Math.min(end, a)], [Math.max(start, b), end]] as [number, number][]).filter(([s, e]) => e > s));
                }
                for (const [start, end] of spans) {
                    if (end > start) borders.push({
                        key: item.key, side, axis, line, start, end, collisionOnly: item.collisionOnly === true,
                    });
                }
            }
        });
        cachedBorders = { key: cacheKey, borders };
        return borders;
    }

    function borderLine(item: any, side: string): number {
        const r = localRect(item.rect);
        return side === 'left' ? r.x : side === 'right' ? r.x + r.width
            : side === 'top' ? r.y : r.y + r.height;
    }

    function collideBorders(
        state: any,
        previous: any,
        dt: number,
        previousScene: any[] | null = null,
        moving = false,
    ): void {
        refreshReducedMotion(state);
        const hull = state.hull;
        const offsets = { left: state.size.width * hull.left, right: state.size.width * (1 - hull.right),
            top: state.size.height * hull.top, bottom: state.size.height * (1 - hull.bottom) };
        const oldWindows = previousScene && new Map(previousScene.map(item => [item.key, item]));
        // Swept body/segment crossings prevent tunnelling through thin borders,
        // including a wall moved across the entire cat between native samples.
        for (let pass = 0; pass < 4; pass++) {
            let first: any = null;
            for (const edge of state.borders) {
                const oldWindow = oldWindows && oldWindows.get(edge.key);
                const oldLine = oldWindow ? borderLine(oldWindow, edge.side) : edge.line;
                const axis = edge.axis, tangent = axis === 'x' ? 'y' : 'x';
                const low = axis === 'x' ? offsets.left : offsets.top;
                const high = axis === 'x' ? offsets.right : offsets.bottom;
                for (const direction of [1, -1]) {
                    // A solid window blocks entry through its edge and lets a cat escape.
                    if (edge.collisionOnly && direction !== (edge.side === 'left' || edge.side === 'top' ? 1 : -1)) continue;
                    const offset = direction > 0 ? high : low;
                    const before = (previous[axis] + offset - oldLine) * direction;
                    const after = (state[axis] + offset - edge.line) * direction;
                    if (before > 0.001 || after <= 0.001) continue;
                    const fraction = Math.max(0, Math.min(1, -before / (after - before)));
                    const t = previous[tangent] + (state[tangent] - previous[tangent]) * fraction;
                    const tLow = axis === 'x' ? offsets.top : offsets.left;
                    const tHigh = axis === 'x' ? offsets.bottom : offsets.right;
                    if (t + tHigh <= edge.start || t + tLow >= edge.end) continue;
                    if (!first || fraction < first.fraction) first = { edge, direction, offset, fraction, oldLine };
                }
            }
            if (!first) break;
            const { edge, direction, offset, oldLine } = first;
            const velocity = edge.axis === 'x' ? 'vx' : 'vy';
            const wallSpeed = moving && oldWindows && oldWindows.has(edge.key) && dt >= 1 / 240 && dt <= MAX_SAMPLE_SECONDS
                ? clampSpeed((edge.line - oldLine) / dt) : 0;
            const implied = dt > 0 ? (state[edge.axis] - previous[edge.axis] - edge.line + oldLine) / dt : 0;
            const speed = Math.max(0, (state[velocity] - wallSpeed) * direction, implied * direction);
            state[edge.axis] = edge.line - offset;
            const beforeVelocity = state[velocity];
            state[velocity] = clampSpeed(wallSpeed - (state.reduceMotion ? 0 : RESTITUTION) * speed * direction);
            const impactDirection = edge.axis === 'y'
                ? (direction > 0 ? 'down' : 'up')
                : (direction > 0 ? 'right' : 'left');
            impact(state, Math.abs(state[velocity] - beforeVelocity), impactDirection,
                edge.key, edge.axis, edge.line - offset, dt > 0 && (beforeVelocity - wallSpeed) * direction > 0);
            if (edge.axis === 'y' && direction > 0 && Math.abs(wallSpeed) < REST_SPEED) {
                // Match the Playground floor: at low frame rates even a tiny
                // rebound can land again next frame above the rest threshold.
                const gravity = state.impactBody && !moving
                    ? state.button?.__nekoIdleCat1PlaygroundDropState?.gravityPxPerSecond2 : 0;
                if (speed < REST_SPEED || (gravity > 0 && state.vy + 0.5 * gravity * dt >= 0)) {
                    state.vy = 0;
                    state.grounded = true;
                }
            }
        }
        // If moving windows squeeze away all clearance, the containing window
        // remains the final boundary; never push the cat outside its box.
        const b = state.bounds;
        if (state.x < b.left || state.x > b.right || state.y < b.top || state.y > b.bottom) collide(state);
    }

    function getCandidate(admission: any): any {
        if (disposed || !playgroundActive || current || !latest || !admission) return null;
        const button = admission.button;
        const container = button && _getNekoIdleReturnContainerFromButton(button);
        const art = button && button.querySelector('.neko-idle-return-art');
        if (!isCat(button, container) || !art || isReturning(button)) return null;
        const dragging = container.getAttribute('data-dragging');
        const body = getBody(button);
        if (admission.body && body !== admission.body) return null;
        if ((dragging === 'true' || dragging === 'pending' || (body && body.dragging))
            && admission.kind !== 'drag') return null;
        const measured = rect(container.getBoundingClientRect());
        if (!measured) return null;
        // A gesture sample, not a later scene refresh, determines admission.
        const size = {
            ...measured,
            x: Number.isFinite(admission.x) ? admission.x : measured.x,
            y: Number.isFinite(admission.y) ? admission.y : measured.y,
        };
        const scene = sceneFor(latest);
        const hull = body && body.visibleInsetRatios || insets;
        const candidate = {
            targetKind: KIND, sessionId: latest.sessionId, revision: latest.revision,
            scene, sceneSignature: sceneSignature(scene), button, container, size, hull,
        };
        for (const target of scene) {
            if (target.collisionOnly === true) continue;
            const bounds = boundsFor(target.rect, size, body);
            if (!contains(bounds, size)) continue;
            return {
                ...candidate, windowKey: target.key, bounds, borders: buildBorders(scene, target.key),
            };
        }
        const exit = pinnedWindowExit({ x: size.x, y: size.y, size, hull }, scene, screenOrigin());
        return exit && { ...candidate, windowKey: '', bounds: exit.bounds, borders: buildBorders(scene, ''), exit };
    }

    function render(state: any, options: Record<string, any> = {}): void {
        settleWindowImpacts(state);
        refreshReducedMotion(state);
        // Identical writes still notify MutationObservers in Chromium. Avoid
        // feeding an endless layout/journey loop after the cat has settled.
        for (const [key, value] of Object.entries({ left: `${Number(state.x.toFixed(3))}px`,
            top: `${Number(state.y.toFixed(3))}px`, right: '', bottom: '', transform: 'none' })) {
            if (state.container.style[key] !== value) state.container.style[key] = value;
        }
        state.deformationActive = !!window.NekoCollisionDeformation?.renderCollisionDeformation(
            state.button, now(), state.reduceMotion, state.hull
        );
        const body = getBody(state.button);
        if (body && !body.dragging) {
            Object.assign(body, { x: state.x, y: state.y, vx: state.vx, vy: state.vy,
                grounded: state.grounded, floorY: state.bounds.bottom,
                wallLeft: state.bounds.left, wallRight: state.bounds.right });
            if (!options.fromPlayground && (!state.grounded || state.vx !== 0)
                && typeof _startNekoIdleCat1PlaygroundPhysics === 'function') {
                _startNekoIdleCat1PlaygroundPhysics(state.button);
            }
        }
        publishMovementState(state);
    }

    function canWalk(button?: any): boolean {
        return !current || (button && current.button !== button)
            || (current.grounded && current.vx === 0 && !current.deformationActive && !paused(current));
    }

    function isMoving(button?: any): boolean {
        return !!(current && (!button || current.button === button) && !paused(current)
            && isCat(current.button, current.container) && !isReturning(current.button)
            && (!current.grounded || current.vx !== 0 || current.vy !== 0 || current.deformationActive));
    }

    function publishMotionState(state: any): void {
        const moving = isMoving(state.button);
        if (state.motionActive === moving) return;
        state.motionActive = moving;
        window.dispatchEvent(new CustomEvent('neko:desktop-window-gravity-motion', {
            detail: { button: state.button, moving },
        }));
    }

    function publishMovementState(state: any): void {
        publishMotionState(state);
        const allowed = canWalk(state.button);
        if (state.walkAllowed === allowed) return;
        state.walkAllowed = allowed;
        window.dispatchEvent(new CustomEvent('neko:desktop-window-gravity-state', {
            detail: { button: state.button, canWalk: allowed },
        }));
    }

    function usesContinuousDrag(container: any): boolean {
        // Keep the Windows carrier fixed during Playground physics. Native shrink/restore
        // hides both the DOM and BrowserWindow while awaiting IPC/resize, leaving
        // a visible gap before a throw. All avatar providers have a DOM drag path.
        if (disposed || !playgroundActive || (window as any).__NEKO_DESKTOP_RUNTIME__?.platform !== 'win32') return false;
        return [...document.querySelectorAll('.neko-idle-return-btn')].some(button =>
            _getNekoIdleReturnContainerFromButton(button) === container && isCat(button, container));
    }

    // Only committed physical owners report impacts. Position probes used by
    // providers and walks never own a contact. Keep substeps in one result.
    function settleWindowImpacts(state: any): void {
        const owner = state.impactBody || state;
        const contacts = owner.catWindowContacts;
        if (!contacts) return;
        for (const [key, contact] of contacts) {
            if (contact.pending > 0) {
                window.nekoCatMind?.recordCatImpact?.(contact.pending);
                contact.pending = 0;
            }
            if (Math.abs(state[contact.axis] - contact.position) > CONTACT_EPSILON) contacts.delete(key);
        }
    }

    function impact(
        state: any,
        impactVelocityChange: number,
        direction: string,
        windowKey: string,
        axis: string,
        position: number,
        realImpact = true,
    ): void {
        const playground = state.button?.__nekoIdleCat1PlaygroundDropState;
        if (realImpact && (state === current || state.impactBody) && !playground?.entryFall &&
            !state.pointerHeld && impactVelocityChange > 0) {
            const owner = state.impactBody || state;
            const contacts = owner.catWindowContacts || (owner.catWindowContacts = new Map());
            const key = `${windowKey}:${direction}`;
            const previous = contacts.get(key);
            if (!previous || previous.pending > 0) {
                contacts.set(key, { axis, position, pending: Math.max(previous?.pending || 0, impactVelocityChange) });
            } else previous.position = position;
        }
        refreshReducedMotion(state);
        if (impactVelocityChange < REST_SPEED || state.reduceMotion) return;
        state.deformationActive = window.NekoCollisionDeformation?.beginCollisionDeformation(state.button, {
            owner: KIND,
            direction,
            impactVelocityChange,
            startedAt: now(),
            reducedMotion: state.reduceMotion,
            visibleInsetRatios: state.hull,
        }) || state.deformationActive;
    }

    function collide(state: any, walls: Record<string, number> = {}): void {
        refreshReducedMotion(state);
        const b = state.bounds;
        for (const axis of [
            { position: 'x', velocity: 'vx', low: 'left', high: 'right' },
            { position: 'y', velocity: 'vy', low: 'top', high: 'bottom' },
        ]) {
            const { position, velocity, low, high } = axis;
            for (const side of [low, high]) {
                const sign = side === low ? 1 : -1;
                if ((state[position] - b[side]) * sign > CONTACT_EPSILON) continue;
                const wallSpeed = walls[side] || 0;
                const relative = (state[velocity] - wallSpeed) * sign;
                state[position] = b[side];
                if (relative < 0) {
                    const restitution = state.reduceMotion ? 0 : RESTITUTION;
                    const beforeVelocity = state[velocity];
                    state[velocity] = clampSpeed(wallSpeed - restitution * (state[velocity] - wallSpeed));
                    impact(state, Math.abs(state[velocity] - beforeVelocity),
                        side === 'top' ? 'up' : side === 'bottom' ? 'down' : side,
                        state.windowKey, position, b[side]);
                    if (side === 'bottom' && -relative < REST_SPEED && Math.abs(wallSpeed) < REST_SPEED) {
                        state.vy = 0;
                    }
                }
            }
        }
        const foot = state.y + state.size.height * (1 - state.hull.bottom);
        const support = state.borders.find((edge: any) => edge.axis === 'y' && Math.abs(foot - edge.line) <= CONTACT_EPSILON
            && state.x + state.size.width * (1 - state.hull.right) > edge.start
            && state.x + state.size.width * state.hull.left < edge.end);
        const floor = support ? support.line - state.size.height * (1 - state.hull.bottom) : b.bottom;
        state.grounded = (support || state.y >= b.bottom - CONTACT_EPSILON) && Math.abs(state.vy) < REST_SPEED;
        if (state.grounded) {
            state.y = floor;
            state.vy = 0;
        }
    }

    function step(state: any, dt: number): void {
        const previous = { x: state.x, y: state.y };
        state.vy = clampSpeed(state.vy + GRAVITY * dt);
        state.vx *= Math.exp(-(state.grounded ? 7 : 0.35) * dt);
        state.x += state.vx * dt;
        state.y += state.vy * dt;
        collide(state);
        collideBorders(state, previous, dt);
        if (state.grounded && Math.abs(state.vx) < 2) state.vx = 0;
    }

    function paused(state: any): boolean {
        const dragging = state.container.getAttribute('data-dragging');
        const body = getBody(state.button, false);
        return state.pointerHeld || dragging === 'pending' || dragging === 'true' || !!(body && body.dragging);
    }

    function requestFrame(state: any): void {
        if (current !== state || state.frame || paused(state)) return;
        if (getBody(state.button)) {
            if (typeof _startNekoIdleCat1PlaygroundPhysics === 'function') {
                _startNekoIdleCat1PlaygroundPhysics(state.button);
            }
            return;
        }
        state.frame = schedulePacedFrame((timestamp) => tick(state, timestamp));
    }

    function advancePhysics(state: any, timestamp: number): void {
        // Native facts and RAF callbacks share one monotonic simulation clock.
        // A fact can arrive after a RAF timestamp was assigned but before its
        // callback runs; never move the clock backwards or integrate twice.
        if (timestamp <= state.lastStepAt) return;
        const body = getBody(state.button);
        if (body && !body.dragging) {
            state.x = body.x; state.y = body.y;
            state.vx = clampSpeed(body.vx); state.vy = clampSpeed(body.vy);
            state.grounded = body.grounded;
        }
        let remaining = Math.min(MAX_FRAME_SECONDS, (timestamp - state.lastStepAt) / 1000);
        state.lastStepAt = timestamp;
        while (remaining > 0.000001) {
            const dt = Math.min(MAX_STEP_SECONDS, remaining);
            step(state, dt);
            remaining -= dt;
        }
    }

    function tick(state: any, timestamp: number): void {
        state.frame = 0;
        if (current !== state) return;
        if (!isCat(state.button, state.container) || isReturning(state.button)) {
            cancel(state.button);
            return;
        }
        if (paused(state)) return;
        advancePhysics(state, timestamp);
        if (!state.windowKey) adoptWindow(state);
        render(state);
        if (finishDesktopLanding(state)) return;
        // Resting needs no RAF and never blocks another action or its animation.
        // A new native-window fact wakes it when the box actually changes.
        if (!state.grounded || state.vx !== 0 || state.deformationActive) requestFrame(state);
    }

    function finishDesktopLanding(state: any): boolean {
        if (state.windowKey || !state.grounded || state.y !== state.bounds.bottom
            || state.vx !== 0 || state.deformationActive) return false;
        // An interrupted window interaction ends at the desktop floor.
        cancel(state.button);
        return true;
    }

    function cancel(button?: any): boolean {
        const state = current;
        if (!state || (button && state.button !== button)) return false;
        current = null;
        if (state.frame) cancelPacedFrame(state.frame);
        if (removalObserver) removalObserver.disconnect();
        removalObserver = null;
        state.button.classList.remove(ACTIVE_CLASS);
        window.NekoCollisionDeformation?.clearCollisionDeformation(state.button, KIND);
        const body = getBody(state.button);
        if (body && !body.dragging && !disposed && isCat(state.button, state.container)
            && !isReturning(state.button)) {
            // If a window disappears under a resting playground cat, hand it
            // back to the playground floor instead of leaving it suspended.
            body.grounded = false;
            if (typeof _startNekoIdleCat1PlaygroundPhysics === 'function') {
                _startNekoIdleCat1PlaygroundPhysics(state.button);
            }
        }
        // Leave the actual landing position for the next owner (drag/return/tier).
        publishMotionState(state);
        if (!disposed && isCat(state.button, state.container) && !isReturning(state.button)) {
            publishMovementState(state);
        }
        return true;
    }

    function resumePendingAdmission(admission: any): void {
        if (!admission || !playgroundActive) return;
        const body = getBody(admission.button);
        if (admission.body && body !== admission.body) return;
        if (body && !body.dragging && typeof _startNekoIdleCat1PlaygroundPhysics === 'function') {
            _startNekoIdleCat1PlaygroundPhysics(admission.button);
        }
    }

    function clearPendingAdmission(resume = true): any {
        const admission = pendingAdmission;
        pendingAdmission = null;
        if (resume) resumePendingAdmission(admission);
        return admission;
    }

    function attemptPendingAdmission(): boolean {
        const admission = pendingAdmission;
        if (!admission || !playgroundActive || !latest) return false;
        if (admission.kind === 'drag') {
            const body = getBody(admission.button);
            const drag = admission.container && dragMotions.get(admission.container);
            if ((!body || !body.dragging) && (!drag || !drag.moved)) {
                clearPendingAdmission(false);
                return false;
            }
        }
        // The admission point is the explicit pointer-release fact. The
        // Playground may advance the body while native sensing is busy; using
        // the body's later position here would reject a valid handoff or let
        // a throw claim a window after it has moved into one.
        const expected = {
            targetKind: KIND,
            sessionId: latest.sessionId,
            revision: latest.revision,
        };
        const started = startCandidate(expected, admission);
        pendingAdmission = null;
        if (!started) resumePendingAdmission(admission);
        return started;
    }

    function requestAdmission(button: any, body: any = null, options: Record<string, any> = {}): boolean {
        if (disposed || !playgroundActive || current || !button) return false;
        // A release after a confirmed empty scene is a completed failed
        // handoff, not a promise to retry when a future window appears. A new
        // drag remains eligible and will replace this fact once it starts.
        if ((options.kind || 'release') !== 'drag' && sceneUnavailable) {
            clearPendingAdmission(false);
            return false;
        }
        const container = _getNekoIdleReturnContainerFromButton(button);
        const measured = container && typeof container.getBoundingClientRect === 'function'
            ? rect(container.getBoundingClientRect()) : null;
        if (!container || !measured || (body && body !== getBody(button))) return false;
        pendingAdmission = {
            button, body, container,
            kind: options.kind || 'release',
            velocity: options.velocity,
            x: Number.isFinite(options.x) ? options.x
                : body && Number.isFinite(Number(body.x)) ? Number(body.x) : measured.x,
            y: Number.isFinite(options.y) ? options.y
                : body && Number.isFinite(Number(body.y)) ? Number(body.y) : measured.y,
        };
        if (latest) attemptPendingAdmission();
        return true;
    }

    function requestContainerAdmission(container: any, options: Record<string, any> = {}): boolean {
        if (!container) return false;
        for (const button of document.querySelectorAll('.neko-idle-return-btn')) {
            if (_getNekoIdleReturnContainerFromButton(button) !== container) continue;
            return requestAdmission(button, getBody(button), options);
        }
        return false;
    }

    function dragBody(button: any, body: any): boolean {
        if (!body || !body.dragging || body !== getBody(button)) return false;
        // Playground owns every pointer position while the pointer is held.
        // Gravity must not inspect the start point, path, or current window
        // bounds during that gesture. The final position is checked once on
        // releaseBody, after the body has left dragging state.
        if (current) {
            if (current.button === button) cancel(button);
        }
        return false;
    }

    function startCandidate(expected: any, admission: any): boolean {
        const candidate = getCandidate(admission);
        if (!candidate || (expected && (candidate.sessionId !== expected.sessionId
            || candidate.revision !== expected.revision || expected.targetKind !== KIND))) return false;
        const { exit, ...geometry } = candidate;
        const state: any = {
            ...geometry, x: geometry.size.x, y: geometry.size.y, vx: 0, vy: 0,
            grounded: false, deformationActive: false, frame: 0, pointerHeld: false,
            origin: screenOrigin(),
            lastStepAt: now(), lastSampleAt: now(),
            reduceMotion: prefersReducedMotion(),
        };
        current = state;
        pendingAdmission = null;
        state.button.classList.add(ACTIVE_CLASS);
        if (typeof MutationObserver === 'function' && state.container.parentNode) {
            removalObserver = new MutationObserver(() => {
                if (current !== state) return;
                if (!isCat(state.button, state.container)) { cancel(state.button); return; }
                if (paused(state)) return;
                const actual = rect(state.container.getBoundingClientRect());
                if (!actual) return;
                const body = getBody(state.button);
                if (actual.width !== state.size.width || actual.height !== state.size.height
                    || (body && body.visibleInsetRatios && body.visibleInsetRatios !== state.hull)) {
                    if (latest) updateBounds(state, latest);
                }
                // Tier/layout changes can bypass the shared movement helper.
                // Keep physics in control until landing, then allow horizontal walks.
                if (Math.abs(actual.x - state.x) > 0.6 || Math.abs(actual.y - state.y) > 0.6) {
                    applyPosition(state.container, actual.x, actual.y);
                }
            });
            removalObserver.observe(state.container.parentNode, { childList: true });
            removalObserver.observe(state.container, {
                attributes: true, attributeFilter: ['style', 'class', 'src', 'data-neko-idle-tier'], subtree: true,
            });
        }
        const body = getBody(state.button);
        if (body) { state.vx = clampSpeed(body.vx || 0); state.vy = clampSpeed(body.vy || 0); }
        collide(state);
        if (!body && admission.velocity) {
            Object.assign(state, admission.velocity, { grounded: false });
            collide(state);
        }
        ejectFromPinnedWindow(state, state.scene, exit);
        // Commit the explicit admission point before the Playground loop can
        // sample the body's pre-admission position on its next frame.
        render(state, { fromPlayground: true });
        requestFrame(state);
        return true;
    }

    function containerAt(scene: any[], state: any, size: any = null, origin: any = null): any {
        const measured = size || state.size;
        for (const target of scene) {
            if (target.collisionOnly === true) continue;
            const bounds = boundsFor(target.rect, measured, getBody(state.button), origin);
            if (!contains(bounds, state)) continue;
            return { target, bounds };
        }
        return null;
    }

    function adoptWindow(state: any): boolean {
        const container = containerAt(state.scene, state);
        if (!container) return false;
        state.windowKey = container.target.key;
        state.bounds = container.bounds;
        state.borders = buildBorders(state.scene, state.windowKey);
        state.lastSampleAt = now();
        collide(state);
        return true;
    }

    function continueAfterWindowClosed(state: any, result: any): void {
        if (!isCat(state.button, state.container) || isReturning(state.button)) {
            cancel(state.button);
            return;
        }
        const size = rect(state.container.getBoundingClientRect());
        const origin = screenOrigin();
        const body = getBody(state.button);
        const hull = body && body.visibleInsetRatios || insets;
        const bounds = desktopBounds(size, hull, origin);
        if (!bounds || !size) { cancel(state.button); return; }
        const scene = sceneFor(result);
        const signature = sceneSignature(scene);
        state.revision = result.revision;
        state.lastSampleAt = now();
        if (!state.windowKey && signature === state.sceneSignature && hull === state.hull
            && origin.x === state.origin.x && origin.y === state.origin.y
            && size.width === state.size.width && size.height === state.size.height
            && Object.keys(bounds).every(side => bounds[side] === state.bounds[side])) return;
        if (body && !body.dragging) {
            state.x = body.x; state.y = body.y;
            state.vx = clampSpeed(body.vx); state.vy = clampSpeed(body.vy);
        }
        state.x += state.origin.x - origin.x;
        state.y += state.origin.y - origin.y;
        Object.assign(state, { origin, size, bounds, hull,
            windowKey: '', grounded: false, scene, sceneSignature: signature });
        state.borders = buildBorders(state.scene, '');
        // Rebind the existing body rather than cancelling and rebuilding it:
        // Position, velocity, deformation and the simulation clock survive closure.
        adoptWindow(state);
        if (paused(state)) return;
        // Remove the old box before advancing. Otherwise a late native update
        // can still bounce the cat off a window that has already disappeared.
        collide(state);
        ejectFromPinnedWindow(state, scene);
        render(state);
        advancePhysics(state, now());
        render(state);
        requestFrame(state);
    }

    function updateBounds(state: any, result: any): void {
        const sampleAt = now();
        // Time spent at rest belongs to the old support. It must not become
        // accumulated falling time when that support is removed or replaced.
        if (state.grounded && state.vx === 0 && !state.deformationActive && !state.frame) state.lastStepAt = sampleAt;
        const scene = sceneFor(result);
        let target = scene.find(item => item.key === state.windowKey && item.collisionOnly !== true);
        if (!target) { continueAfterWindowClosed(state, result); return; }
        const size = rect(state.container.getBoundingClientRect());
        // One snapshot has to correct the cat and measure every window. The
        // old origin would otherwise miss the front window after the pet moves.
        // Physics still steps in the previous frame; only the containment probe
        // uses the corrected position.
        const origin = screenOrigin();
        const originDx = state.origin.x - origin.x;
        const originDy = state.origin.y - origin.y;
        const probe = originDx || originDy
            ? { ...state, x: state.x + originDx, y: state.y + originDy }
            : state;
        // Scene order is front to back. A window raised over the cat becomes
        // the container; the buried window must not keep the floor.
        const front = paused(state) ? null : containerAt(scene, probe, size, origin);
        const ownerChanged = !!(front && front.target.key !== state.windowKey);
        if (ownerChanged) {
            target = front.target;
            state.windowKey = target.key;
        }
        const next = ownerChanged ? front.bounds : boundsFor(target.rect, size, getBody(state.button), origin);
        if (!next || !size || !isCat(state.button, state.container) || isReturning(state.button)) {
            cancel(state.button);
            return;
        }
        const elapsed = (sampleAt - state.lastSampleAt) / 1000;
        state.lastSampleAt = sampleAt;
        state.revision = result.revision;
        const body = getBody(state.button);
        const hull = body && body.visibleInsetRatios || insets;
        const hullChanged = hull !== state.hull;
        const coordinateChange = origin.x !== state.origin.x || origin.y !== state.origin.y
            || size.width !== state.size.width || size.height !== state.size.height || hullChanged;
        const previous = state.bounds;
        const signature = sceneSignature(scene);
        const sceneChanged = signature !== state.sceneSignature || coordinateChange;
        const geometryChanged = coordinateChange || Object.keys(next).some((side) => next[side] !== previous[side]);
        if (sceneChanged) {
            const remainingKeys = new Set(scene.map(item => item.key));
            const borders = state.borders.filter((edge: any) => remainingKeys.has(edge.key));
            if (borders.length !== state.borders.length) {
                state.borders = borders;
                if (!paused(state)) {
                    collide(state);
                    if (body) body.grounded = state.grounded;
                }
            }
        }
        // Account for elapsed motion against the previous walls before applying
        // a fresh sample. Resetting lastStepAt here without stepping discards
        // most falling time when window updates arrive as often as RAFs.
        if (hullChanged && body && !body.dragging) {
            // The Playground already anchored the new art to the same support.
            // Do not integrate that corrected position against the old hull.
            state.x = body.x;
            state.y = body.y;
            state.vx = clampSpeed(body.vx);
            state.vy = clampSpeed(body.vy);
            state.grounded = body.grounded;
            state.lastStepAt = sampleAt;
        } else if ((geometryChanged || sceneChanged) && !paused(state)) advancePhysics(state, sampleAt);
        if (originDx || originDy) {
            state.x += originDx;
            state.y += originDy;
            const alignedBody = body && !body.dragging ? body : null;
            if (alignedBody) {
                if (Number.isFinite(alignedBody.x)) alignedBody.x += originDx;
                if (Number.isFinite(alignedBody.y)) alignedBody.y += originDy;
            }
        }
        state.origin = origin;
        state.size = size;
        state.hull = hull;
        state.bounds = next;
        const previousScene = state.scene;
        state.scene = scene;
        state.sceneSignature = signature;
        if (sceneChanged || ownerChanged) state.borders = buildBorders(scene, state.windowKey);
        if (paused(state)) return;
        if (!geometryChanged && !sceneChanged) return;
        const walls: Record<string, number> = {};
        for (const side of Object.keys(next)) {
            // A delayed reader or monitor/DPI jump is a bounds correction, never
            // a huge throw. Repeated unchanged samples cannot inject energy.
            walls[side] = !ownerChanged && !coordinateChange && elapsed >= 1 / 240 && elapsed <= MAX_SAMPLE_SECONDS
                ? clampSpeed((next[side] - previous[side]) / elapsed) : 0;
        }
        if (state.grounded && geometryChanged && !ownerChanged) {
            const floorVx = (walls.left + walls.right) / 2;
            state.vx = clampSpeed(state.vx + (floorVx - state.vx) * 0.45);
        }
        const before = { x: state.x, y: state.y };
        collide(state, walls);
        collideBorders(state, before, elapsed, coordinateChange ? null : previousScene, !coordinateChange);
        ejectFromPinnedWindow(state, scene);
        render(state);
        requestFrame(state);
    }

    function handleSensingResult(result: any): boolean {
        if (disposed) return false;
        if (result && latest && result.sessionId === latest.sessionId
            && Number(result.revision) <= latest.revision) return false;
        const pendingRead = result && result.status === 'pending' && result.reason === 'busy';
        const noWindows = result && result.status === 'unavailable'
            && ['no-window', 'no-window-on-model-display'].includes(result.reason);
        if (!result || !result.sessionId || !Number.isFinite(Number(result.revision))
            || (!pendingRead && !noWindows
                && (!['current', 'changed'].includes(result.status) || !rect(result.rect)))) {
            latest = null;
            if (result && result.sessionId) sceneUnavailable = true;
            clearPendingAdmission();
            cancel(null);
            releaseUnsupportedDesktopCats();
            return false;
        }
        if (pendingRead) {
            // Keep the explicit drag/release fact. The native reader is busy,
            // not empty; the eventual scene or no-window result decides it.
            if (!current) latest = null;
            sceneUnavailable = false;
            return false;
        }
        // A first gravity sample can legitimately report no windows while the
        // native enumeration is still in flight. Keep an explicit drag handoff
        // alive until a real scene arrives; consuming it here makes entry
        // timing-dependent and strands the cat outside the window.
        if (noWindows) {
            sceneUnavailable = true;
            if (current) {
                // An existing owner must keep its physical continuation when
                // the supporting window disappears. Only an unowned drag
                // treats the same sample as an in-flight read placeholder.
                latest = result;
                updateBounds(current, result);
            } else {
                latest = null;
                // A completed release cannot be replayed against a window
                // that appears later. An active drag remains eligible until
                // its own release event arrives.
                if (!pendingAdmission || pendingAdmission.kind !== 'drag') {
                    clearPendingAdmission(false);
                }
                // The desktop cat was never admitted. A minimized window must
                // not leave it grounded on the floor that just disappeared.
                releaseUnsupportedDesktopCats();
            }
            return false;
        }
        // Playground gravity requires the scene-capable session. A legacy
        // focused-window result must not be silently converted into a fake
        // gravity container.
        if (!noWindows && !Array.isArray(result.windows)) {
            latest = null;
            clearPendingAdmission();
            cancel(null);
            releaseUnsupportedDesktopCats();
            return false;
        }
        const previousScene = latest && Array.isArray(latest.windows) ? sceneFor(latest) : null;
        latest = result;
        sceneUnavailable = false;
        const state = current;
        if (!state) {
            attemptPendingAdmission();
            collideFreeDesktopCats(previousScene);
            releaseUnsupportedDesktopCats();
            return false;
        }
        if (state.sessionId !== result.sessionId
            || (!Array.isArray(result.windows) && Array.isArray(result.changes) && result.changes.includes('identity'))) {
            cancel(state.button);
            return false;
        }
        updateBounds(state, result);
        return false;
    }

    function recordDragPoint(drag: any, detail: any): void {
        _recordNekoIdleDragSample(drag, detail);
    }

    function releaseVelocity(drag: any, detail: any): any {
        if (!drag || !drag.moved || detail.reason !== 'return-ball-drag-end' || detail.dragCancelled) return null;
        // Completion can wait for RAFs or native viewport restoration. Measure
        // the throw at pointer release, not when that asynchronous work finishes.
        const releasedAt = Number.isFinite(detail.releasedAt) ? detail.releasedAt : Date.now();
        return _getNekoIdleDragReleaseVelocity(drag, releasedAt, false);
    }

    function reconcilePausedOwner(state: any): boolean {
        if (!state || !Array.isArray(state.scene)) return false;
        const body = getBody(state.button);
        const probe = body && !body.dragging ? { ...state, x: body.x, y: body.y } : state;
        const front = containerAt(state.scene, probe, state.size);
        if (!front || front.target.key === state.windowKey) return false;
        state.windowKey = front.target.key;
        state.bounds = front.bounds;
        state.borders = buildBorders(state.scene, state.windowKey);
        if (body && !body.dragging) {
            body.floorY = state.bounds.bottom;
            body.wallLeft = state.bounds.left;
            body.wallRight = state.bounds.right;
        }
        return true;
    }

    function handleManualMove(event: any): void {
        const detail = event && event.detail;
        if (!detail || !detail.container) return;
        if (detail.source === 'cat1-playground') return;
        const { container, reason } = detail;
        let drag = dragMotions.get(container);
        if (reason === 'return-ball-drag-start') {
            drag = { ..._createNekoIdleDragSampleSession(), sessionId: detail.dragSessionId };
            dragMotions.set(container, drag);
            recordDragPoint(drag, detail);
        } else if (drag && drag.sessionId !== detail.dragSessionId) {
            return;
        }
        if (reason === 'return-ball-drag-motion') {
            if (drag) {
                drag.moved = true;
                recordDragPoint(drag, detail);
            }
            return;
        }
        if (reason === 'return-ball-drag-end' || reason === 'return-ball-drag-cancel') {
            const velocity = releaseVelocity(drag, detail);
            dragMotions.delete(container);
            if (!current && reason === 'return-ball-drag-end' && drag && drag.moved && !detail.dragCancelled) {
                requestContainerAdmission(container, { velocity });
                return;
            }
            const state = current;
            if (!state || state.container !== container) return;
            state.pointerHeld = false;
            state.lastStepAt = now();
            // Playground already supplies its own pointer-release impulse.
            if (velocity && !getBody(state.button)) {
                Object.assign(state, velocity, { grounded: false });
            }
            // A window raised while the press froze owner selection is already
            // in the committed scene. Adopt it before the next sample arrives.
            reconcilePausedOwner(state);
            // Also reconcile a box moved during a stationary press, without
            // treating the accumulated displacement as a shake.
            collide(state);
            ejectFromPinnedWindow(state, state.scene);
            render(state);
            requestFrame(state);
            return;
        }
        const state = current;
        if (!state || container !== state.container) return;
        if (reason === 'return-ball-drag-start') {
            state.pointerHeld = true;
            if (state.frame) {
                if (typeof state.frame === 'function') {
                    try { state.frame(); } catch (_) {}
                } else {
                    window.cancelAnimationFrame(state.frame);
                }
            }
            state.frame = 0;
            publishMovementState(state);
        } else if (reason === 'return-ball-drag-active') {
            cancel(state.button);
        }
    }

    function handlePlayground(event: any): void {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
        const wasActive = playgroundActive;
        playgroundActive = detail.active === true;
        if (!playgroundActive) {
            latest = null;
            sceneUnavailable = false;
            dragMotions = new WeakMap();
            clearPendingAdmission(false);
            cancel(null);
            return;
        }
        if (!wasActive) {
            // Drop any legacy rect delivered before the sensing owner switches
            // the session to gravity; wait for the first gravity scene result.
            latest = null;
            sceneUnavailable = false;
            dragMotions = new WeakMap();
            clearPendingAdmission(false);
            if (current) cancel(null);
            return;
        }
        if (current && latest) updateBounds(current, latest);
        else attemptPendingAdmission();
    }

    function handleLifecycle(): void {
        if (_getNekoGoodbyeIdleAppearance() !== _NEKO_GOODBYE_IDLE_APPEARANCE_CAT || !playgroundActive) {
            dragMotions = new WeakMap();
        }
        if (_getNekoGoodbyeIdleAppearance() !== _NEKO_GOODBYE_IDLE_APPEARANCE_CAT) clearPendingAdmission(false);
        if (current && (!playgroundActive || !isCat(current.button, current.container)
            || isReturning(current.button))) cancel(null);
    }

    // A pinned app panel also blocks ordinary desktop walks. This is a position
    // constraint only: no gravity body, animation change, velocity or RAF starts.
    function constrainObstaclePosition(container: any, left: number, top: number): any {
        if (current || disposed || !latest || ![left, top].every(Number.isFinite)) return null;
        const scene = sceneFor(latest);
        const obstacles = new Set(scene.filter(item => item.collisionOnly === true).map(item => item.key));
        if (!obstacles.size) return null;
        const button = [...document.querySelectorAll('.neko-idle-return-btn')]
            .find(item => _getNekoIdleReturnContainerFromButton(item) === container);
        if (!isCat(button, container) || isReturning(button) || getBody(button)
            || ['true', 'pending'].includes(container.getAttribute('data-dragging'))) return null;
        const size = rect(container.getBoundingClientRect());
        if (!size) return null;
        const probe = { size, hull: insets, x: left, y: top, vx: 0, vy: 0, reduceMotion: true,
            bounds: { left: -Infinity, right: Infinity, top: -Infinity, bottom: Infinity },
            borders: buildBorders(scene, '').filter(edge => obstacles.has(edge.key)) };
        collideBorders(probe, size, 0);
        return { left: probe.x, top: probe.y, distance: Math.hypot(probe.x - size.x, probe.y - size.y) };
    }

    function playgroundOwner(container: any): any {
        const button: any = current && current.container === container ? current.button
            : [...document.querySelectorAll('.neko-idle-return-btn')]
                .find(item => _getNekoIdleReturnContainerFromButton(item) === container);
        const playground = button && button.__nekoIdleCat1PlaygroundDropState;
        return playground && playground.active
            ? { button, playground, body: getBody(button, false) }
            : null;
    }

    function constrainPlaygroundTarget(container: any, target: any, owner: any): any {
        const { button, playground, body } = owner;
        if (!target || !body || playground.released || body.dragging || playground.pointerBodyId === 'cat' ||
            !body.grounded || Math.abs(body.vx) > CONTACT_EPSILON || Math.abs(body.vy) > CONTACT_EPSILON ||
            !isCat(button, container) || isReturning(button) || !canWalk(button)) return null;
        const desiredLeft = Number(target.left);
        if (!Number.isFinite(desiredLeft)) return null;
        const size = { width: Number(body.width), height: Number(body.height) };
        const hull = body.visibleInsetRatios || insets;
        if (!(size.width > 0) || !(size.height > 0)) return null;
        const state = current && current.button === button ? current : null;
        const origin = screenOrigin();
        if (state && (state.origin.x !== origin.x || state.origin.y !== origin.y)) return null;
        const workLeft = typeof _getNekoIdleCat1PlaygroundViewportLeftPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportLeftPx() : 0;
        const workRight = typeof _getNekoIdleCat1PlaygroundViewportRightPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportRightPx() : window.innerWidth;
        const workTop = typeof _getNekoIdleCat1PlaygroundViewportTopPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportTopPx() : 0;
        const workBottom = typeof _getNekoIdleCat1PlaygroundViewportBottomPx === 'function'
            ? _getNekoIdleCat1PlaygroundViewportBottomPx() : window.innerHeight;
        const bounds = state ? state.bounds : boundsFor({
            x: origin.x + workLeft, y: origin.y + workTop,
            width: workRight - workLeft, height: workBottom - workTop
        }, size, body, origin);
        if (!bounds) return null;
        const scene = latest ? sceneFor(latest) : [];
        const borders = buildBorders(scene, state ? state.windowKey : null);
        const leftOffset = size.width * hull.left;
        const rightOffset = size.width * (1 - hull.right);
        const foot = body.y + size.height * (1 - hull.bottom);
        const intervals: [number, number][] = [];
        if (Math.abs(body.y - bounds.bottom) <= CONTACT_EPSILON) {
            intervals.push([bounds.left, bounds.right]);
        }
        for (const edge of borders) {
            if (edge.axis !== 'y' || Math.abs(foot - edge.line) > CONTACT_EPSILON) continue;
            const left = Math.max(bounds.left, edge.start - rightOffset + CONTACT_EPSILON);
            const right = Math.min(bounds.right, edge.end - leftOffset - CONTACT_EPSILON);
            if (left <= right) intervals.push([left, right]);
        }
        intervals.sort((a, b) => a[0] - b[0]);
        const connected: [number, number][] = [];
        for (const interval of intervals) {
            const previous = connected[connected.length - 1];
            if (previous && interval[0] <= previous[1]) previous[1] = Math.max(previous[1], interval[1]);
            else connected.push([...interval]);
        }
        const support = connected.find(([left, right]) =>
            body.x >= left - CONTACT_EPSILON && body.x <= right + CONTACT_EPSILON);
        if (!support) return null;
        const probe = {
            button, size, hull, bounds, borders,
            x: Math.max(support[0], Math.min(support[1], desiredLeft)),
            y: body.y, vx: 0, vy: 0, grounded: true, deformationActive: false
        };
        // Zero elapsed time makes this a swept geometric query: no impulse,
        // collision presentation, owner adoption or simulation clock changes.
        collideBorders(probe, { x: body.x, y: body.y }, 0);
        if (Math.abs(probe.y - body.y) > CONTACT_EPSILON ||
            probe.x < support[0] - CONTACT_EPSILON || probe.x > support[1] + CONTACT_EPSILON) return null;
        return { ...target, left: probe.x, top: body.y, distance: Math.abs(probe.x - body.x) };
    }

    function applyPosition(container: any, left: number, top: number): boolean {
        const state = current;
        if (!state) {
            const position = constrainObstaclePosition(container, left, top);
            if (!position) return false;
            Object.assign(container.style, { left: `${position.left}px`, top: `${position.top}px`,
                right: '', bottom: '', transform: 'none' });
            return true;
        }
        if (!state || state.container !== container || paused(state) || getBody(state.button)) return false;
        advancePhysics(state, now());
        const previous = { x: state.x, y: state.y };
        if (canWalk(state.button) && Number.isFinite(left)) state.x = left;
        collide(state);
        collideBorders(state, previous, 1 / 60);
        ejectFromPinnedWindow(state, state.scene);
        render(state);
        if (!state.grounded || state.vx !== 0 || state.deformationActive) requestFrame(state);
        return true;
    }

    function constrainTarget(container: any, target: any): any {
        const owner = playgroundOwner(container);
        if (owner) return constrainPlaygroundTarget(container, target, owner);
        const state = current;
        if (!state && target) {
            const position = constrainObstaclePosition(container, target.left, target.top);
            return position ? { ...target, ...position } : target;
        }
        if (!state || state.container !== container || !target || paused(state)) return target;
        const targetLeft = Number(target.left);
        const targetTop = Number(target.top);
        const probe = {
            ...state,
            x: Math.max(state.bounds.left, Math.min(state.bounds.right, Number.isFinite(targetLeft) ? targetLeft : state.x)),
            y: Math.max(state.bounds.top, Math.min(state.bounds.bottom, Number.isFinite(targetTop) ? targetTop : state.y)),
            vx: 0,
            vy: 0,
            grounded: false,
            deformationActive: false,
        };
        collideBorders(probe, state, 0);
        return {
            ...target,
            left: probe.x,
            top: probe.y,
            distance: Math.hypot(probe.x - state.x, probe.y - state.y),
        };
    }

    // Playground body collisions and throws retain their impulses; its normal
    // gravity integrator is skipped for this body while window physics owns it.
    function stepBody(button: any, body: any, timestamp: number): boolean {
        if (!playgroundActive) return false;
        const state = current;
        if (!state || state.button !== button || body !== getBody(button) || paused(state)) return false;
        if (body.visibleInsetRatios && body.visibleInsetRatios !== state.hull && latest) {
            updateBounds(state, latest);
        }
        const previous = { x: state.x, y: state.y };
        const elapsed = Math.max(0, (timestamp - state.lastStepAt) / 1000);
        state.x = body.x; state.y = body.y;
        state.vx = clampSpeed(body.vx); state.vy = clampSpeed(body.vy);
        state.grounded = body.grounded;
        advancePhysics(state, timestamp);
        collide(state);
        collideBorders(state, previous, elapsed);
        ejectFromPinnedWindow(state, state.scene);
        render(state, { fromPlayground: true });
        finishDesktopLanding(state);
        return true;
    }

    function syncBody(body: any): boolean {
        const state = current;
        if (!state || body !== getBody(state.button)) return false;
        if (body.dragging) return false;
        if (body.visibleInsetRatios && body.visibleInsetRatios !== state.hull && latest) {
            updateBounds(state, latest);
        }
        const previous = { x: state.x, y: state.y };
        state.x = body.x; state.y = body.y;
        state.vx = clampSpeed(body.vx); state.vy = clampSpeed(body.vy);
        collide(state);
        collideBorders(state, previous, 1 / 60);
        ejectFromPinnedWindow(state, state.scene);
        render(state);
        if (!state.grounded || state.vx !== 0 || state.deformationActive) requestFrame(state);
        return true;
    }

    // A cat resting on the desktop still meets window edges. Crossing one
    // bounces the body; it does not hand the cat to that window.
    function collideDesktopBody(
        button: any,
        body: any,
        dt?: any,
        previous?: any,
        previousScene: any[] | null = null,
    ): boolean {
        if (!playgroundActive || disposed || !body || body.dragging || body.id !== 'cat') return false;
        if (current && current.button === button) return false;
        if (!latest || !Array.isArray(latest.windows)) return false;
        const scene = sceneFor(latest);
        if (!scene.length) return false;
        const width = Number(body.width);
        const height = Number(body.height);
        if (!(width > 0) || !(height > 0)) return false;
        const before = previous && Number.isFinite(Number(previous.x)) && Number.isFinite(Number(previous.y))
            ? { x: Number(previous.x), y: Number(previous.y) }
            : { x: body.x, y: body.y };
        const probe = {
            x: body.x,
            y: body.y,
            vx: Number(body.vx) || 0,
            vy: Number(body.vy) || 0,
            size: { width, height },
            impactBody: body,
            hull: body.visibleInsetRatios || insets,
            borders: buildBorders(scene, null),
            bounds: { left: -Infinity, right: Infinity, top: -Infinity, bottom: Infinity },
            grounded: !!body.grounded,
            button,
            deformationActive: false,
            reduceMotion: prefersReducedMotion(),
        };
        const elapsed = Number.isFinite(Number(dt)) && Number(dt) > 0 ? Number(dt) : 1 / 60;
        collideBorders(probe, before, elapsed, previousScene, !!previousScene);
        settleWindowImpacts(probe);
        const ejected = ejectFromPinnedWindow(probe, scene);
        const hit = ejected || probe.x !== body.x || probe.y !== body.y || probe.vx !== body.vx || probe.vy !== body.vy;
        if (!hit) return false;
        body.x = probe.x;
        body.y = probe.y;
        body.vx = probe.vx;
        body.vy = probe.vy;
        if (probe.grounded || ejected) body.grounded = probe.grounded;
        return true;
    }

    function supportedByScene(body: any, scene: any[]): boolean {
        const width = Number(body.width);
        const height = Number(body.height);
        if (!(width > 0) || !(height > 0)) return false;
        const hull = body.visibleInsetRatios || insets;
        const foot = body.y + height * (1 - hull.bottom);
        const left = body.x + width * hull.left;
        const right = body.x + width * (1 - hull.right);
        return buildBorders(scene, null).some(edge => edge.axis === 'y'
            && Math.abs(foot - edge.line) <= CONTACT_EPSILON
            && right > edge.start && left < edge.end);
    }

    // A desktop cat can rest on a window without being admitted into it.
    // Minimizing that window removes the edge; grounded must not keep the cat
    // suspended above the work-area floor.
    function releaseUnsupportedDesktopCats(): void {
        if (!playgroundActive || current || typeof document === 'undefined'
            || typeof document.querySelectorAll !== 'function') return;
        const scene = latest && Array.isArray(latest.windows) ? sceneFor(latest) : [];
        document.querySelectorAll('.neko-idle-return-btn').forEach((button) => {
            const body = getBody(button);
            if (!body || !body.grounded) return;
            releaseUnsupportedDesktopCat(button, body, scene);
        });
    }

    function releaseUnsupportedDesktopCat(button: any, body: any, scene: any[]): void {
        const floor = Number(body.floorY);
        const unsupported = Number.isFinite(floor) && body.y < floor - CONTACT_EPSILON
            && !supportedByScene(body, scene);
        if (!unsupported) {
            lostDesktopSupport.delete(body);
            return;
        }
        if (body.dragging) {
            lostDesktopSupport.add(body);
            return;
        }
        lostDesktopSupport.delete(body);
        body.grounded = false;
        if (typeof _startNekoIdleCat1PlaygroundPhysics === 'function') {
            _startNekoIdleCat1PlaygroundPhysics(button);
        }
    }

    function releaseDeferredDesktopSupport(button: any, body: any): void {
        if (!body || body.dragging || !lostDesktopSupport.has(body)) return;
        lostDesktopSupport.delete(body);
        if (!body.grounded) return;
        const scene = latest && Array.isArray(latest.windows) ? sceneFor(latest) : [];
        const floor = Number(body.floorY);
        if (!Number.isFinite(floor) || body.y >= floor - CONTACT_EPSILON) return;
        if (supportedByScene(body, scene)) return;
        body.grounded = false;
        if (typeof _startNekoIdleCat1PlaygroundPhysics === 'function') {
            _startNekoIdleCat1PlaygroundPhysics(button);
        }
    }

    function collideFreeDesktopCats(previousScene: any[] | null): void {
        if (!playgroundActive || current || typeof document === 'undefined'
            || typeof document.querySelectorAll !== 'function') return;
        const sampleAt = now();
        const elapsed = lastFreeDesktopSceneAt > 0 ? (sampleAt - lastFreeDesktopSceneAt) / 1000 : 0;
        lastFreeDesktopSceneAt = sampleAt;
        document.querySelectorAll('.neko-idle-return-btn').forEach((button) => {
            const body = getBody(button);
            applyDesktopBodyCollision(button, body, elapsed, previousScene);
        });
    }

    function applyDesktopBodyCollision(
        button: any,
        body: any,
        elapsed?: any,
        previousScene?: any[] | null,
    ): void {
        if (!collideDesktopBody(button, body, elapsed, null, previousScene)) return;
        if (typeof _setNekoIdleCat1PlaygroundBodyPosition === 'function') {
            _setNekoIdleCat1PlaygroundBodyPosition(body, body.x, body.y, { force: true });
        }
        if (typeof _startNekoIdleCat1PlaygroundPhysics === 'function') {
            _startNekoIdleCat1PlaygroundPhysics(button);
        }
    }

    function releaseBody(button: any, body: any, options: Record<string, any> = {}): boolean {
        if (!playgroundActive || body !== getBody(button)) return false;
        let releaseBounds = current && current.bounds;
        if (current && current.button === button && body.visibleInsetRatios &&
            body.visibleInsetRatios !== current.hull) {
            // Releasing a stationary press may anchor a newly loaded art hull.
            // Test that same hull before syncBody updates the owner; advancing
            // physics here would clamp a genuinely outside release back inside.
            const owner = current.scene.find((item: any) => item.key === current.windowKey);
            releaseBounds = owner && boundsFor(owner.rect, rect(current.container.getBoundingClientRect()), body);
        }
        if (current && current.button === button
            && (!current.windowKey || !contains(releaseBounds, body))) {
            // The body was free during the gesture. Drop the old owner before
            // evaluating the final release point, otherwise collide() snaps
            // an out-of-window release back into the stale box.
            cancel(button);
        }
        if (!current && options.admit === true) {
            requestAdmission(button, body);
        } else if (options.admit !== true) {
            if (pendingAdmission && pendingAdmission.body === body) clearPendingAdmission(false);
        }
        if (current && current.button === button) {
            current.lastStepAt = now();
            reconcilePausedOwner(current);
        } else if (!current) {
            releaseDeferredDesktopSupport(button, body);
            applyDesktopBodyCollision(button, body);
        }
        return syncBody(body);
    }

    function getBounds(container: any): any {
        return current && current.container === container ? { ...current.bounds } : null;
    }

    function isDesktopSupported(body: any): boolean | null {
        if (!body || !latest || !Array.isArray(latest.windows)) return null;
        return supportedByScene(body, sceneFor(latest));
    }

    function isActive(button?: any): boolean {
        return !!(current && (!button || current.button === button));
    }

    function getState(): any {
        if (!current) return Object.freeze({ phase: 'idle', targetKind: KIND });
        return Object.freeze({
            phase: current.grounded ? 'resting' : 'falling', targetKind: KIND,
            sessionId: current.sessionId, revision: current.revision,
            windowKey: current.windowKey,
            x: current.x, y: current.y, vx: current.vx, vy: current.vy,
            bounds: Object.freeze({ ...current.bounds }), pointerHeld: current.pointerHeld,
        });
    }

    window.NekoDesktopWindowGravity = Object.freeze({
        isActive, isMoving, cancel, getState, applyPosition, constrainTarget, stepBody, syncBody, releaseBody, dragBody, getBounds,
        collideDesktopBody, isDesktopSupported,
        requestAdmission,
        canWalk, usesContinuousDrag,
        createDragSampleSession: _createNekoIdleDragSampleSession,
        recordDragSample: _recordNekoIdleDragSample,
        getReleaseVelocity: _getNekoIdleDragReleaseVelocity,
    });
    const unsubscribe = sensingContext.subscribe(handleSensingResult);
    handleSensingResult(sensingContext.getCurrent());
    window.addEventListener(MANUAL_MOVE_EVENT, handleManualMove);
    window.addEventListener(PLAYGROUND_EVENT, handlePlayground);
    window.addEventListener('neko:auto-goodbye:state-change', handleLifecycle);
    window.addEventListener('neko:cat-return-commit', cancelAll);
    window.addEventListener('neko:goodbye-state-cleared', cancelAll);
    window.addEventListener('pagehide', dispose);
    window.addEventListener('beforeunload', dispose);

    function cancelAll(): void {
        dragMotions = new WeakMap();
        sceneUnavailable = false;
        clearPendingAdmission(false);
        cancel(null);
    }

    function dispose(): void {
        if (disposed) return;
        disposed = true;
        cancelAll();
        latest = null;
        unsubscribe();
        window.removeEventListener(MANUAL_MOVE_EVENT, handleManualMove);
        window.removeEventListener(PLAYGROUND_EVENT, handlePlayground);
        window.removeEventListener('neko:auto-goodbye:state-change', handleLifecycle);
        window.removeEventListener('neko:cat-return-commit', cancelAll);
        window.removeEventListener('neko:goodbye-state-cleared', cancelAll);
        window.removeEventListener('pagehide', dispose);
        window.removeEventListener('beforeunload', dispose);
        delete window.NekoDesktopWindowGravity;
    }
}
