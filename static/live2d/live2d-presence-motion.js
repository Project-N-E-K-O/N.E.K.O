// Temporary camera for the main Live2D model. The host supplies smooth
// weights via apply({ near, side }); reset() separates successive gestures.
(function (global) {
    'use strict';

    const owners = new WeakMap();
    const inputViews = new WeakMap();
    const toModel = (v, x, y) => ({ x: (x - v.x) / v.scale, y: (y - v.y) / v.scale });

    // PIXI handles a press before the canvas capture listener, whereas the
    // ordinary wheel handler runs after it. Both saw the same rendered frame.
    function inputPoint(model, event, x, y) {
        const saved = inputViews.get(event);
        const active = owners.get(model.internalModel);
        const view = saved?.model === model ? saved.view : active?.model === model && active.shown;
        if (view) return toModel(view, x, y);
    }

    // By pointertap the model may already have moved back. Sample the native
    // hit areas on pointerdown alongside the user-defined ones.
    function press(model, event, x, y) {
        const point = inputPoint(model, event, x, y);
        if (!point) return;
        const hitTest = owners.get(model.internalModel)?.hitTest || model.hitTest;
        try { point.hitAreas = hitTest?.call(model, point.x, point.y) || []; }
        catch (_) { point.hitAreas = []; }
        return point;
    }

    const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
    const valid = r => r && [r.left, r.right, r.top, r.bottom].every(Number.isFinite)
        && r.right > r.left && r.bottom > r.top;
    const matrix = m => m && [m.a, m.b, m.c, m.d, m.tx, m.ty].every(Number.isFinite);

    // The renderer can be larger than the desktop window, or CSS-scaled.
    // Translate visible controls into the same logical coordinates as the head.
    function controls(manager, renderer, lesson) {
        const nodes = global.document?.querySelectorAll?.(
            '#live2d-floating-buttons, #live2d-lock-icon, #react-chat-window-root .compact-chat-surface-frame' +
            (lesson ? ', #yui15-guide .y15-panel, #yui15-guide .y15-caption, #yui15-guide .yui15-d13-clock' : ''));
        if (!nodes?.length) return [];
        const canvas = manager.pixi_app.view?.getBoundingClientRect?.();
        if (!valid(canvas)) return [];
        const sx = renderer.screen.width / (canvas.right - canvas.left);
        const sy = renderer.screen.height / (canvas.bottom - canvas.top);
        const result = [];
        for (const node of nodes) {
            const r = node.getBoundingClientRect();
            if (!valid(r) || node.checkVisibility?.({ opacityProperty: true, visibilityProperty: true }) === false) continue;
            result.push({ left: (r.left - canvas.left) * sx, right: (r.right - canvas.left) * sx,
                top: (r.top - canvas.top) * sy, bottom: (r.bottom - canvas.top) * sy });
        }
        return result;
    }

    // Sample once per gesture, not per frame. A head hit area often excludes
    // both ears. Include the upper silhouette (hair and headwear, too).
    function framing(manager, renderer, lesson, seated) {
        const screen = renderer.screen;
        const { width, height } = global.getLive2DDesktopDefaultViewport?.(renderer) || screen;
        if (!(width > 0 && height > 0 && Number.isFinite(width + height))) return null;
        const bounds = manager.getModelScreenBounds?.() || manager.currentModel.getBounds?.();
        if (!valid(bounds)) return null;
        const head = manager.getHeadScreenRectInfo?.()?.rect;
        const rects = manager.getModelDrawableScreenRects?.() || [];
        let left = Infinity, right = -Infinity, top = Infinity;
        const bottom = valid(head) ? head.bottom : bounds.top + .38 * (bounds.bottom - bounds.top);
        for (const r of rects) {
            if (!valid(r) || r.top > bottom) continue;
            top = Math.min(top, r.top);
            left = Math.min(left, r.left);
            right = Math.max(right, r.right);
        }
        if (!Number.isFinite(top)) ({ left, right, top } = bounds);
        if (valid(head)) {
            top = Math.min(top, head.top);
            left = Math.min(left, head.left);
            right = Math.max(right, head.right);
        }
        if (right <= 0 || left >= width || top >= height || bottom <= 0 || bottom <= top) return null;
        const cx = valid(head) ? (head.left + head.right) / 2 : (left + right) / 2;
        const cy = valid(head) ? (head.top + head.bottom) / 2 : (top + bottom) / 2;
        const pad = clamp((bottom - top) * .085, 10, 36);
        // A deliberately cropped pose may already straddle an edge. Do not
        // jump while entering, or crop it further when the user is zoomed in.
        let l = Math.min(pad, left), r = Math.max(width - pad, right);
        // Leave a gap at face height, without pushing a deliberately
        // overlapping pose to the opposite side or moving any control.
        const face = valid(head) ? head : { left, right, top, bottom };
        for (const ui of controls(manager, renderer, lesson)) {
            if (ui.bottom < face.top - pad || ui.top > face.bottom + pad) continue;
            if ((ui.left + ui.right) / 2 < cx) {
                l = Math.max(l, left - Math.max(0, face.left - ui.right - 12));
            } else {
                r = Math.min(r, right + Math.max(0, ui.left - face.right - 12));
            }
        }
        const u = Math.min(pad, top), b = Math.max(height - pad, bottom);
        // During the first meeting the sofa is stationary. Frame the upper
        // body at the cushion, allowing a little room on the spare side.
        if (seated) {
            const zoom = Math.min(clamp(.282 * height / (bottom - top), 1, 1.91),
                Math.max(1, (r - l) / (right - left)), Math.max(1, (b - u) / (bottom - top)));
            return (near, side, bob) => {
                const scale = 1 + (zoom - 1) * near;
                const target = clamp(cx, width * .14, width * .86);
                const x = (1 - scale) * cx + near * (target - cx) + .025 * width * side;
                const y = (1 - scale) * cy + near * (.38 * height - cy) + .078 * height * bob;
                return { scale, width, height,
                    x:clamp(x, l - scale * left, r - scale * right),
                    y:clamp(y, u - scale * top, b - scale * bottom) };
            };
        }
        // A small full-body actor needs a closer shot than an already framed portrait.
        // Limit the zoom to the space around the upper silhouette, as for everyday gestures.
        const limit = lesson && valid(head) ? clamp(.30 + 148 / (head.right - head.left), 1.24, 1.95) : 1.19;
        const zoom = Math.min(limit, (r - l) / (right - left), (b - u) / (bottom - top));
        return (near, side, bob) => {
            const scale = 1 + (zoom - 1) * near;
            const shift = Math.min(width * .14, (right - left) * .46);
            return {
                scale,
                x: clamp((1 - scale) * cx + side * shift, l - scale * left, r - scale * right),
                y: clamp((1 - scale) * cy + (near * .045 + bob * (lesson ? .16 : .071)) * (bottom - top), u - scale * top, b - scale * bottom),
                width, height
            };
        };
    }

    function ownsLesson(manager, session) {
        if (!global.isInTutorial || !global.NekoYui15?.active || session.cancelled || session.owner !== 'yui15') return false;
        const avatarId = manager.getAvatarPerformanceAvatarIds?.()[0] || 'main-live2d';
        return global.AvatarPerformance?.getDefaultCoordinator?.()?.getActiveSession({avatarId, capability: 'motion'}) === session;
    }

    function blocked(manager, model, lesson) {
        if (!model || model.destroyed || model.internalModel?.destroyed || model.visible === false
            || manager._isLoadingModel || manager._isModelReadyForInteraction === false) return 'model';
        if (manager.isLocked || manager.isLive2DEffectiveLocked?.() || manager.isLive2DPeekActive?.()
            || manager._live2DPeekState?.active) return 'locked';
        if (manager._isDraggingModel || model.dragging || manager._touchGestures?.active
            || manager._isHandlingTouchInteraction || global.isLive2DHostModelDragActive?.()) return 'input';
        if (manager._isSnapping || manager._live2DActiveSnapAnimation || manager._snapCheckTimer
            || manager._live2DPendingWheelSave || manager._live2DPendingReset || manager._pendingDisplaySwitch
            || manager._live2DReleaseGeometry || global.__nekoNiriPetPhysicalCrop?.isActive?.()
            || global.isLive2DReturnBallViewportSize?.(global.innerWidth, global.innerHeight)) return 'layout';
        const classes = global.document?.body?.classList;
        if (lesson && !ownsLesson(manager, lesson)) return 'stage';
        if ((!lesson && (global.isInTutorial || global.isNekoHomeTutorialInteractionLocked?.()))
            || global.isNekoClickGuideActive || global.nekoYuiGuideFaceForwardLock || global.nekoGalStage?.state?.()?.began
            || classes?.contains('neko-gal-curtain-on') || classes?.contains('yui-taking-over')
            || classes?.contains('yui-guide-home-ui-suppressed') || classes?.contains('neko-main-ui-hidden-by-model-manager')
            || classes?.contains('neko-model-hidden-by-manager-overlap') || manager._visitCaptureActive) return 'stage';
        if (global._nekoModelReturnEnterContainer || global._nekoAvatarPerformanceFrameContainer) {
            const container = global.document?.getElementById?.('live2d-container');
            if (container && (global._nekoModelReturnEnterContainer === container
                || (global._nekoAvatarPerformanceFrameContainer === container && container.style?.transform
                    && container.style.transform !== 'none'))) return 'stage';
        }
        return '';
    }

    // PIXI's bundled Live2DModel builds M = projection * world * local before
    // every draw. Apply a uniform screen-space adjustment to M, conjugated by
    // the same projection. Signed axes, DPR and the renderer origin survive.
    function paint(raw, self, args, projection, view) {
        const m = self.drawingMatrix;
        const { a, b, c, d, tx, ty } = m;
        const { scale, x, y } = view;
        try {
            m.a = a * scale; m.b = b * scale;
            m.c = c * scale; m.d = d * scale;
            m.tx = tx * scale + (1 - scale) * projection.tx + projection.a * x + projection.c * y;
            m.ty = ty * scale + (1 - scale) * projection.ty + projection.b * x + projection.d * y;
            return raw.apply(self, args);
        } finally {
            m.a = a; m.b = b; m.c = c; m.d = d; m.tx = tx; m.ty = ty;
        }
    }

    // Only transform transient input reads. The geometry used for persistence,
    // native display selection, lock buttons and subsequent drags is untouched.
    function inputRect(rect, view) {
        const { scale, x, y, width, height } = view;
        const left = Math.max(0, rect.left * scale + x);
        const top = Math.max(0, rect.top * scale + y);
        const right = Math.min(width, rect.right * scale + x);
        const bottom = Math.min(height, rect.bottom * scale + y);
        if (left >= right || top >= bottom) return null;
        return { ...rect, left, top, right, bottom, width: right - left, height: bottom - top,
            centerX: (left + right) / 2, centerY: (top + bottom) / 2 };
    }

    function create(manager, { canPlay, onCancel, lesson, seated = false } = {}) {
        let current = null, cancelled = false, destroyed = false;

        function release() {
            if (!current) return;
            const session = current;
            current = null;
            owners.delete(session.internal);
            for (const remove of session.cleanup.reverse()) {
                try { remove(); } catch (_) { /* A retiring PIXI model can already be disposed. */ }
            }
        }

        function cancel(reason) {
            const wasActive = !!current;
            cancelled = true;
            release();
            if (wasActive) {
                try { onCancel?.(reason); } catch (_) { /* Do not interrupt PIXI or the input owner. */ }
            }
            return false;
        }

        function reason() {
            try {
                const s = current;
                if (s && (manager.currentModel !== s.model || manager.pixi_app?.renderer !== s.renderer
                    || s.model.internalModel !== s.internal)) return 'model';
                if (s && (s.model.x !== s.x || s.model.y !== s.y || s.model.scale?.x !== s.sx
                    || s.model.scale?.y !== s.sy || s.model.rotation !== s.rotation
                    || s.renderer.screen.width !== s.w || s.renderer.screen.height !== s.h)) return 'layout';
                return blocked(manager, manager.currentModel, lesson) || (canPlay && !canPlay() ? 'host' : '');
            } catch (_) { return 'host'; }
        }

        function install(model, internal, renderer, camera) {
            const s = current = {
                model, internal, renderer, camera, cleanup: [], pending: null, shown: null, hitTest: model.hitTest,
                x: model.x, y: model.y, sx: model.scale?.x, sy: model.scale?.y, rotation: model.rotation,
                w: renderer.screen.width, h: renderer.screen.height
            };
            owners.set(internal, s);
            function wrap(target, name, factory) {
                const old = target[name];
                if (typeof old !== 'function') return;
                const own = Object.prototype.hasOwnProperty.call(target, name);
                const fn = factory(old);
                target[name] = fn;
                s.cleanup.push(() => {
                    if (target[name] !== fn) return;
                    if (own) target[name] = old;
                    else delete target[name];
                });
            }
            wrap(internal, 'draw', raw => function (...args) {
                // Profiling, thumbnails and offscreen captures render the original.
                if (current !== s || this !== internal || !s.pending
                    || renderer.renderTexture?.current || renderer.objectRenderer?.renderingToScreen === false
                    || (args[0] && renderer.gl && args[0] !== renderer.gl)) return raw.apply(this, args);
                const veto = reason();
                const projection = renderer.globalUniforms?.uniforms?.projectionMatrix;
                if (current !== s) return raw.apply(this, args);
                if (veto || !matrix(projection) || !matrix(internal.drawingMatrix)) {
                    cancel(veto || 'projection');
                    return raw.apply(this, args);
                }
                s.shown = s.pending;
                return paint(raw, this, args, projection, s.shown);
            });
            wrap(model, 'containsPoint', raw => function (point) {
                const v = current === s && s.shown;
                return raw.call(this, v ? toModel(v, point.x, point.y) : point);
            });
            wrap(model, 'hitTest', raw => function (x, y) {
                const v = current === s && s.shown;
                return v ? raw.call(this, (x - v.x) / v.scale, (y - v.y) / v.scale) : raw.call(this, x, y);
            });
            wrap(manager, 'getModelInputRegionRects', raw => function (...args) {
                const rects = raw.apply(this, args);
                const v = current === s && this.currentModel === model && s.shown;
                return v ? rects.map(r => inputRect(r, v)).filter(Boolean) : rects;
            });
            const interrupt = event => {
                if (current !== s) return;
                if (event.type === 'neko:live2d-peek-changed' && event.detail?.active === false) return;
                // Answering in a separate compact window blurs the pet.
                // Keep this shot until the meeting hands back the stage.
                if (seated && event.type === 'blur') return;
                if (s.shown && (event.type === 'wheel' || event.type === 'pointerdown' || event.type === 'touchstart')) {
                    inputViews.set(event, { model, view: s.shown });
                }
                cancel(event.type);
            };
            const listen = (target, names) => {
                if (!target?.addEventListener) return;
                for (const name of names) {
                    target.addEventListener(name, interrupt, { capture: true, passive: true });
                    s.cleanup.push(() => target.removeEventListener(name, interrupt, true));
                }
            };
            listen(manager.pixi_app.view || renderer.view, ['pointerdown', 'touchstart', 'wheel', 'webglcontextlost']);
            listen(global, ['blur', 'resize', 'pagehide', 'electron-display-changed', 'live2d-goodbye-click',
                'neko:live2d-peek-changed']);
            if (model.once && model.off) {
                const retire = () => cancel('model');
                model.once('destroy', retire);
                s.cleanup.push(() => model.off('destroy', retire));
            }
        }

        function apply({ near = 0, side = 0, bob = 0 } = {}) {
            if (destroyed || cancelled) return false;
            if (!Number.isFinite(near) || !Number.isFinite(side) || !Number.isFinite(bob)) return cancel('frame');
            near = clamp(near, 0, 1); side = clamp(side, -1, 1); bob = clamp(bob, -1, 1);
            // Eyes and shoulders can start before the first camera movement.
            // Returning true also authorizes the face for this frame.
            const veto = reason();
            if (veto) return cancel(veto);
            if (!near && !side && !bob) { release(); return true; }
            if (!current) {
                const model = manager.currentModel;
                const internal = model.internalModel;
                const renderer = manager.pixi_app?.renderer;
                if (!renderer?.screen || !internal?.draw || owners.has(internal)) return false;
                try {
                    const camera = framing(manager, renderer, lesson, seated);
                    if (!camera) return false;
                    install(model, internal, renderer, camera);
                } catch (_) { return cancel('geometry'); }
            }
            current.pending = current.camera(near, side, bob);
            return true;
        }

        return {
            // A new gesture calls reset(). Check ownership and input vetoes
            // before the face controller spends its cooldown or skips a motion.
            canStart() {
                const m = manager.currentModel;
                return !destroyed && !reason() && !!manager.pixi_app?.renderer?.screen
                    && typeof m?.internalModel?.draw === 'function'
                    && (!owners.has(m.internalModel) || owners.get(m.internalModel) === current);
            },
            apply,
            reset() { release(); cancelled = false; },
            destroy() { destroyed = true; release(); }
        };
    }

    // Companion captions need the frame the model just drew, including
    // temporary camera moves, without touching its stored size or position.
    function presentedView(model) {
        const owner = owners.get(model?.internalModel);
        if (!owner?.shown || owner.model !== model) return null;
        const { x, y, scale } = owner.shown;
        return { x, y, scale };
    }

    global.NekoLive2DPresenceMotion = Object.freeze({ create, inputPoint, press, presentedView });
})(window);
