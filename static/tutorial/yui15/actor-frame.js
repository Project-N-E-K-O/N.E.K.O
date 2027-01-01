// The tutorial borrows the PIXI parent. The model's own position and scale
// are Live2D's persistent desktop layout, including during a wheel gesture.
(function (root) {
    'use strict';
    const owners = new WeakSet();
    const retirementEvents = ['neko-live2d-model-retiring', 'destroy'];
    const read = stage => ({ x:stage.x, y:stage.y, sx:stage.scale.x, sy:stage.scale.y });
    const equal = (a, b) => a.x === b.x && a.y === b.y && a.sx === b.sx && a.sy === b.sy;
    const finite = p => Object.values(p).every(Number.isFinite);
    const reduced = () => root.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches;

    // A wide return can travel most of the desktop. Ramp speed over the
    // first and last fifths, cruising through the middle at 1.25× average
    // instead of sprinting through half the screen in just a few frames.
    function returnProgress(p) {
        const ramp = .2;
        const edge = Math.min(p, 1 - p);
        if (edge >= ramp) return (p - ramp / 2) / (1 - ramp);
        const u = edge / ramp;
        const distance = ramp * u * u * u * (1 - .5 * u) / (1 - ramp);
        return p < .5 ? distance : 1 - distance;
    }

    function write(stage, p) {
        stage.scale.set(p.sx, p.sy);
        stage.position.set(p.x, p.y);
    }

    function freeze(s, on) {
        const m = s.manager;
        if (on && !s.token) {
            const tokens = m._floatingButtonsPositionFreezeTokens ||= new Set();
            // Leave a non-token lock (from another host) untouched.
            if (m._freezeFloatingButtonsPosition && !tokens.size) return;
            s.token = {};
            tokens.add(s.token);
            m._freezeFloatingButtonsPosition = true;
        } else if (!on && s.token) {
            const tokens = m._floatingButtonsPositionFreezeTokens;
            if (tokens?.delete(s.token)) m._freezeFloatingButtonsPosition = tokens.size > 0;
            s.token = null;
        }
    }

    function refresh({manager, model}) {
        manager._ensureModelWorldTransform?.(model);
        model.getBounds();
        if (!manager._freezeFloatingButtonsPosition) {
            manager._floatingButtonsTicker?.();
            manager._lockIconTicker?.();
        }
    }

    // Sample the full head before moving the PIXI parent. The separate
    // facial camera projects only the drawing and must never feed back here.
    function measureHead(s) {
        const body = root.document?.body;
        if (root !== root.top || !root.NekoYui15 || !body || body.dataset?.chatHostKind ||
            !['/', '/index.html'].includes(root.location?.pathname)) return;
        try {
            const info = s.manager.getHeadDetectionGeometryInfo?.();
            const rect = info?.headRect, anchor = info?.rawHeadAnchor, scale = s.model.scale?.y;
            if (!rect || info.reliableHeadRect === false ||
                ![rect.width, rect.height, scale].every(n => Number.isFinite(n) && n > 0) ||
                !Number.isFinite(anchor?.x) || !Number.isFinite(anchor?.y)) return;
            s.headUnit = rect.height / scale;
            return anchor;
        } catch (_) { /* Optional geometry. Keep the authored shot without correction. */ }
    }

    function fit(s, canvas, screen) {
        // Native desktop sizing is constrained by .75H or .60W. Its usual
        // head is ~12.5% of that reference height, including narrow windows.
        // Leave normal zoom choices alone and bound only extreme saved sizes.
        if (!s.headUnit) return 1;
        const h = s.headUnit * s.model.scale?.y * canvas.height / screen.height;
        if (!(h > 0 && Number.isFinite(h))) return 1;
        const reference = Math.min(root.innerHeight, .8 * root.innerWidth);
        const correction = Math.max(.09 * reference, Math.min(.165 * reference, h)) / h;
        return Number.isFinite(correction) && correction > 0 ? correction : 1;
    }

    function create({ signal, onRestore } = {}) {
        let current, disposed = false, frame, resizeFrame, exiting;

        function release(reason) {
            const s = current;
            if (!s) return false;
            current = null;
            if (s.finishExit) {
                clearTimeout(s.deadline);
                s.finishExit();
            }
            root.cancelAnimationFrame(frame);
            root.cancelAnimationFrame(resizeFrame);
            frame = resizeFrame = null;
            s.listeners.abort();
            for (const event of retirementEvents) {
                try { s.model.off?.(event, retire); } catch (_) { /* Model already destroyed. */ }
            }
            freeze(s, false);
            s.unpin?.();
            owners.delete(s.stage);
            try {
                if (!s.stage.destroyed && s.app.stage === s.stage && equal(read(s.stage), s.last)) {
                    write(s.stage, s.original);
                    if (!s.model.destroyed && s.manager.currentModel === s.model) refresh(s);
                }
            } catch (_) { /* The outgoing renderer may already have torn down its transforms. */ }
            onRestore?.(reason);
            return false;
        }
        function restore() { return release('restore'); }
        function stop(reason) {
            disposed = true;
            signal?.removeEventListener('abort', dispose);
            release(reason);
        }
        function dispose() { stop('dispose'); }
        function retire() { release('model'); }
        // Later step and resize notifications must not recapture a user drag.
        function yieldInput() { stop('input'); }

        function listen(s) {
            const {manager, app, model} = s;
            const options = {signal:s.listeners.signal, passive:true};
            const capture = {...options, capture:true};
            let down;
            // Registered after the native listener. Let its hit test see the
            // painted actor. It snapshots only the model, then checks snap on a timer.
            app.view.addEventListener?.('wheel', () => {
                if (s.wheel !== manager._live2DWheelZoomGeneration) yieldInput();
            }, options);
            app.view.addEventListener?.('pointerdown', e => {
                if (manager._live2DDragGeneration !== s.drag) return yieldInput(); // second finger
                if (manager._isDraggingModel) down = {id:e.pointerId, x:e.clientX, y:e.clientY};
            }, options);
            root.addEventListener('pointermove', e => {
                if (!down || e.pointerId !== down.id || !manager._isDraggingModel) return;
                const r = app.view.getBoundingClientRect(), screen = app.renderer.screen;
                // Match setupDragAndDrop's renderer-space threshold. The native
                // local grab point survives restoring the parent before its move.
                if (Math.hypot((e.clientX - down.x) * screen.width / r.width,
                    (e.clientY - down.y) * screen.height / r.height) > 10) yieldInput();
            }, capture);
            for (const type of ['pointerup','pointercancel']) {
                root.addEventListener(type, e => { if (e.pointerId === down?.id) down = null; }, capture);
            }
            function reframe() {
                if (current !== s || exiting) return;
                root.cancelAnimationFrame(resizeFrame);
                resizeFrame = root.requestAnimationFrame(() => {
                    if (current === s && s.base) position(s.base, s.close, 0);
                });
            }
            root.addEventListener('resize', reframe, options);
            // The desktop host can update the renderer first and size the
            // canvas later, without another window resize. Ignore the initial
            // observation and CSS transforms used for the cat's entrance.
            if (typeof root.ResizeObserver === 'function') {
                let width = app.view.clientWidth, height = app.view.clientHeight;
                const observer = new root.ResizeObserver(() => {
                    if (current !== s) return;
                    const {clientWidth, clientHeight} = app.view;
                    if (width === clientWidth && height === clientHeight) return;
                    width = clientWidth;
                    height = clientHeight;
                    if (width && height) reframe();
                });
                observer.observe(app.view);
                options.signal.addEventListener('abort', () => observer.disconnect(), {once:true});
            }
            // The return button may restore a full desktop viewport before
            // commit. The native CSS entrance then scales the whole canvas.
            // Neither measurement describes the user's actual PIXI stage.
            root.addEventListener('neko:cat-return-commit', () => {
                const {width, height} = app.renderer.screen;
                s.returning = {width, height, x:model.x, y:model.y};
            }, options);
            function settle() {
                const start = s.returning;
                s.returning = null;
                if (!start || !valid(s) || manager._goodbyeClicked) return;
                const {width, height} = app.renderer.screen;
                // The host applies a dragged kitten's offset directly to the model.
                if (width === start.width && height === start.height &&
                    (model.x !== start.x || model.y !== start.y)) return yieldInput();
                if (s.deferredMs != null && s.base) {
                    root.cancelAnimationFrame(resizeFrame);
                    position(s.base, s.close, s.deferredMs);
                }
            }
            root.addEventListener('neko:cat-return-complete', settle, options);
            root.addEventListener('neko:cat-return-abort', settle, options);
            root.addEventListener('pagehide', dispose, options);
            root.addEventListener('neko-character-switch-settled', retire, options);
            root.addEventListener('neko-live2d-model-ready', () => {
                if (manager.currentModel !== model) retire();
            }, options);
            root.addEventListener('neko:live2d-peek-changed', e => { if (e.detail?.active) retire(); }, options);
            for (const event of retirementEvents) model.on?.(event, retire);
        }

        function acquire() {
            const manager = root.live2dManager;
            const model = manager?.currentModel, app = manager?.pixi_app, stage = app?.stage;
            if (!model || !stage || owners.has(stage) || model.parent !== stage ||
                model.destroyed || stage.destroyed || model.visible === false || !app.renderer?.screen ||
                !app.view?.getBoundingClientRect || !stage.scale?.set || !stage.position?.set ||
                manager._isDraggingModel || manager._isLoadingModel || manager._isSnapping ||
                manager._pendingDisplaySwitch || manager._live2DPendingWheelSave ||
                manager.isLive2DPeekActive?.() || root.__nekoNiriPetPhysicalCrop?.isActive?.()) return false;
            const original = read(stage);
            if (!finite(original) || !original.sx || !original.sy) return false;
            const s = current = {manager, model, app, stage, original, last:original,
                listeners:new AbortController(), wheel:manager._live2DWheelZoomGeneration,
                drag:manager._live2DDragGeneration};
            owners.add(stage);
            const rail = root.document?.getElementById('live2d-floating-buttons');
            if (rail) s.unpin = root.AvatarPopupUI?.pinToolbarSide?.(rail,
                manager.getModelScreenBounds?.()?.centerX ?? model.x, root.innerWidth);
            listen(s);
            return true;
        }

        function valid(s) {
            if (current !== s) return false;
            const {manager, model, app, stage} = s;
            if (manager !== root.live2dManager || model !== manager.currentModel || model.destroyed ||
                app !== manager.pixi_app || stage !== app.stage || stage.destroyed || model.parent !== stage) {
                return release('model');
            }
            if (!equal(read(stage), s.last)) return release('layout');
            if (exiting && (manager._isDraggingModel || manager._isSnapping || manager._pendingDisplaySwitch ||
                manager._goodbyeClicked || s.returning || manager.isLive2DPeekActive?.() ||
                root.__nekoNiriPetPhysicalCrop?.isActive?.())) return release('input');
            if (manager._live2DWheelZoomGeneration !== s.wheel || manager._live2DDragGeneration !== s.drag) {
                yieldInput();
                return false;
            }
            return true;
        }

        // Keep one neutral anchor across steps. On an actual renderer resize
        // undo the last parent transform before measuring a new anchor.
        function destination(s, base, close) {
            const {app, manager, model, original, last} = s;
            const r = app.view.getBoundingClientRect(), screen = app.renderer.screen;
            if (!(r.width > 0 && r.height > 0 && screen.width > 0 && screen.height > 0 &&
                root.innerWidth > 0 && root.innerHeight > 0)) return null;
            const size = [screen.width, screen.height, model.x, model.y, model.scale?.x, model.scale?.y];
            if (!s.size || size.some((v, i) => v !== s.size[i])) {
                manager._ensureModelWorldTransform?.(model);
                const head = (!s.size && measureHead(s)) || manager.getHeadScreenAnchor?.();
                if (!head) return null;
                s.anchorX = (head.x - last.x) * original.sx / last.sx;
                s.anchorY = (head.y - last.y) * original.sy / last.sy;
                s.size = size;
            }
            const k = (close?.k ?? base.k) * fit(s, r, screen);
            const cx = (root.innerWidth * (base.x + (close?.dx ?? 0)) - r.left) * screen.width / r.width;
            const cy = (root.innerHeight * (base.y + (close?.dy ?? 0)) - r.top) * screen.height / r.height;
            return {x:cx - k * s.anchorX, y:cy - k * s.anchorY, sx:k * original.sx, sy:k * original.sy};
        }

        function move(s, goal, ms, arc) {
            if (frame != null && s.goal && equal(s.goal, goal) && ms > 0) return true;
            root.cancelAnimationFrame(frame);
            s.goal = goal;
            const from = s.last;
            if (reduced() || !Number.isFinite(ms) || equal(from, goal)) ms = 0;
            const start = root.performance.now();
            function paint(now) {
                try {
                    if (!valid(s) || s.goal !== goal) return false;
                    if (exiting && (reduced() || root.NekoSettingsStore?.get?.('live2dPresenceEnabled') === false)) return restore();
                    const p = ms > 0 ? Math.max(0, Math.min(1, (now - start) / ms)) : 1;
                    frame = null;
                    if (p === 1 && !s.base) {
                        restore();
                        return true;
                    }
                    const t = exiting ? returnProgress(p) : p * p * p * (10 + p * (-15 + 6 * p));
                    const lerp = key => from[key] + (goal[key] - from[key]) * t;
                    const next = p === 1 ? goal : {
                        x:lerp('x'), y:lerp('y') - (arc ? Math.sin(Math.PI * p) * 16 : 0),
                        sx:lerp('sx'), sy:lerp('sy')
                    };
                    write(s.stage, next);
                    s.last = next;
                    if (p === 1 && !s.close) freeze(s, false);
                    refresh(s);
                    if (p < 1) frame = root.requestAnimationFrame(paint);
                    return true;
                } catch (_) { return release('layout'); }
            }
            if (ms > 0) frame = root.requestAnimationFrame(paint);
            else return paint(start);
            return true;
        }

        function position(base, close, ms) {
            if (disposed || signal?.aborted || exiting) return false;
            try {
                if (!current && (!base || !acquire())) return false;
                const s = current;
                if (!valid(s)) return false;
                if (base && s.base && (s.manager._goodbyeClicked || s.returning)) {
                    // A resize of the same pending shot is not a cut to it.
                    if (s.deferredMs == null || s.base !== base || s.close !== close) s.deferredMs = ms;
                    s.base = base;
                    s.close = close;
                    return true;
                }
                s.deferredMs = null;
                const goal = base ? destination(s, base, close) : s.original;
                if (!goal || !finite(goal) || goal.sx / s.original.sx <= 0) return release('layout');
                const arc = !!(close || s.close);
                if (close) freeze(s, true);
                s.base = base;
                s.close = close;
                return move(s, goal, ms, arc);
            } catch (_) { return release('layout'); }
        }
        function place(shot, transitionMs = 0) {
            if (shot && (![shot.x,shot.y,shot.k].every(Number.isFinite) || shot.k <= 0)) return false;
            return position(shot && {...shot}, null, transitionMs);
        }
        function approach(close, transitionMs = close ? 650 : 590) {
            if (!current?.base || (close && (reduced() || ![close.k,close.dx ?? 0,close.dy ?? 0].every(Number.isFinite)
                || close.k <= 0))) return false;
            return position(current.base, close && {...close}, transitionMs);
        }

        // Final handoff only. Intermediate zoom and drag steps can still use
        // place(null) and later acquire a new shot. No late step, resize or
        // stale animation may reacquire after this return to the desktop.
        function exit(durationMs = 560) {
            if (exiting) return exiting;
            const s = current;
            if (!s) return exiting = Promise.resolve();
            exiting = new Promise(resolve => { s.finishExit = resolve; });
            try {
                root.cancelAnimationFrame(resizeFrame);
                resizeFrame = null;
                s.base = s.close = s.goal = null;
                if (valid(s)) {
                    // Start at the last painted position, even halfway through a
                    // close-up. One ease for translation and scale keeps every
                    // point on its path to the original stage without overshoot.
                    const ms = root.NekoSettingsStore?.get?.('live2dPresenceEnabled') === false ? 0 : durationMs;
                    move(s, s.original, ms, false);
                    // A hidden or suspended canvas may not deliver another frame.
                    if (current === s) s.deadline = setTimeout(() => {
                        if (current === s) restore();
                    }, ms + 120);
                }
            } catch (_) { release('layout'); }
            return exiting;
        }

        signal?.addEventListener('abort', dispose, {once:true});
        return {
            place, approach, exit, restore, dispose,
            get active() { return !!current; },
            get moving() { return !!current?.goal && !equal(current.last, current.goal); }
        };
    }

    root.Yui15ActorFrame = Object.freeze({create});
})(window);
