// The body is the desktop, not a reliable subtitle anchor. Convert from
// the model's logical PIXI space to the part of the avatar actually on screen.
(function (root) {
    'use strict';
    const doc = root.document;
    const version = new URL(doc.currentScript.src, root.location.href).search;
    const clamp = (x, a, b) => Math.max(a, Math.min(b, x));
    const defined = r => r && Number.isFinite(r.left + r.top + r.right + r.bottom)
        && r.right > r.left && r.bottom > r.top;
    const area = (a, b) => Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left))
        * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));

    function room(signal) {
        if (signal.aborted) return;
        const img = doc.createElement('img');
        img.className = 'y15-room';
        img.setAttribute('aria-hidden', 'true');
        img.alt = '';
        img.draggable = false;
        // The desktop normally ignores clicks on transparent pixels of
        // the full-window model. An opaque room must not expose whatever
        // application happens to be behind the pet. Use a non-modal input
        // region so the separate chat can still win at its own controls.
        let input, host;
        if (root.nekoChatSurfaceProtocol) {
            input = doc.createElement('div');
            input.className = 'neko-dialog y15-room-input';
            input.setAttribute('aria-hidden', 'true');
            doc.body.appendChild(input);
            const live = doc.getElementById('live2d-container');
            if (live && !live.classList.contains('neko-dialog')) {
                host = live;
                host.classList.add('neko-dialog','y15-room-host');
            }
        }
        function leave() {
            img.onerror = null;
            img.remove();
            input?.remove();
            if (host?.classList.contains('y15-room-host')) host.classList.remove('neko-dialog','y15-room-host');
            host = null;
        }
        img.onerror = leave;
        img.src = '/static/assets/tutorial/yui15/morning.webp' + version;
        doc.body.appendChild(img);
        signal.addEventListener('abort', leave, {once:true});
        return img;
    }

    // Keep both the room and its input shield mounted until the camera
    // arrives. The owner removes them together on abort, including on skip.
    function leave(element, duration, signal) {
        if (!element?.animate || signal.aborted || doc.hidden ||
            root.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
        let animation;
        try {
            animation = element.animate([
                {opacity:root.getComputedStyle(element).opacity},
                {opacity:0}
            ], {duration, fill:'forwards', easing:'ease-in-out'});
        } catch { return; }
        return new Promise(resolve => {
            const timer = root.setTimeout(finish, duration + 120);
            function finish() {
                root.clearTimeout(timer);
                signal.removeEventListener('abort', finish);
                resolve();
            }
            signal.addEventListener('abort', finish, {once:true});
            animation.finished.then(finish, finish);
        });
    }

    function actor(manager = root.live2dManager) {
        // Goodbye replaces the avatar with its real recall button. The
        // regular model can still have geometry but no longer speaks here.
        if (root.NekoYui15?.day === 4) {
            for (const kitten of doc.querySelectorAll('[id$="-btn-return"]')) {
                const box = kitten.getBoundingClientRect();
                if (!defined(box) || kitten.hidden ||
                    kitten.checkVisibility?.({opacityProperty:true,visibilityProperty:true}) === false) continue;
                return {left:box.left,top:box.top,right:box.right,bottom:box.bottom,edge:true};
            }
        }
        const model = manager?.currentModel, app = manager?.pixi_app;
        if (!model || model.destroyed || model.visible === false || !app?.view) return null;
        const screen = app.renderer?.screen, canvas = app.view.getBoundingClientRect();
        if (!defined(canvas) || !screen?.width || !screen.height) return null;
        const sx = canvas.width / screen.width, sy = canvas.height / screen.height;
        const shown = root.NekoLive2DPresenceMotion?.presentedView?.(model);
        function project(rect) {
            const k = shown?.scale || 1;
            const x = value => canvas.left + (value * k + (shown?.x || 0)) * sx;
            const y = value => canvas.top + (value * k + (shown?.y || 0)) * sy;
            return {left:x(rect.left), top:y(rect.top), right:x(rect.right), bottom:y(rect.bottom)};
        }
        const info = manager.getBubbleAnchorGeometryInfo?.();
        const rect = info?.bubbleHeadRect || info?.headRect || manager.getHeadScreenRectInfo?.()?.rect;
        if (manager.isLive2DPeekActive?.()) {
            // The host bounds include the entire reveal path (almost a
            // screen tall), not just the visible face. Clip to the head.
            const edge = manager.getLive2DPeekHostStageInfo?.()?.visibleBounds;
            if (defined(edge)) {
                // A rotated, cropped model can yield an upright proxy for
                // speech bubbles several hundred pixels above the real face.
                const raw = manager.getHeadScreenRectInfo?.()?.rect;
                const seen = defined(raw) && area(raw,edge) ? raw : rect;
                if (defined(seen) && area(seen,edge) > 0) {
                    const face = {left:Math.max(seen.left,edge.left),right:Math.min(seen.right,edge.right),
                        top:Math.max(seen.top,edge.top),bottom:Math.min(seen.bottom,edge.bottom)};
                    return {...project(face),edge:true};
                }
                return {...project(edge),edge:true};
            }
        }
        if (defined(rect)) return project(rect);
        const b = info?.bounds || manager.getModelScreenBounds?.();
        if (!defined(b)) return null;
        const cx = (b.left + b.right) / 2, w = (b.right - b.left) * .23;
        return project({ left:cx - w, right:cx + w, top:b.top, bottom:b.top + (b.bottom - b.top) * .31 });
    }

    const rail = '#live2d-floating-buttons :is(button,[role="button"])';
    const avoid = '.y15-panel,.y15-skip-corner,.y15-nameplate,' + rail + ',' +
        '#live2d-lock-icon,.y15-props iframe,.nk-quick,.y15-confirm[open],' +
        '.yui15-d06-mug,.yui15-d06-practice :is(.nkm-star,.nkh-row,.nkh-stop)';
    function obstacles() {
        const boxes = [...(root.NekoYui15Chat?.obstacles?.() || [])];
        for (const node of doc.querySelectorAll(avoid)) {
            const r = node.getBoundingClientRect();
            if (defined(r) && !node.hidden && node.checkVisibility?.({visibilityProperty:true}) !== false) boxes.push(r);
        }
        return boxes;
    }
    // Prefer the dress immediately below the face, then the free shoulder.
    // Neither the desktop bottom edge nor a hidden web composer is a speaker.
    function place(head, w, h, W, H, boxes) {
        const p = 12, gutter = 10;
        const cx = head ? (head.left + head.right) / 2 : W * .5;
        const gap = head ? Math.max(23, (head.bottom - head.top) * .145) : 0;
        const top = head?.edge ? (head.top + head.bottom - h) / 2 : head ? head.bottom + gap : H * .7;
        const near = clamp(cx - w / 2, p, W - p - w);
        const other = cx < W * .5 ? 1 : -1;
        const dx = head ? (head.right - head.left) / 2 + w / 2 + 15 : 0;
        let best, score = Infinity;
        function check(x, y, cost) {
            x = clamp(x, p, W - p - w);
            y = clamp(y, p, H - p - h);
            const r = { left:x - gutter, top:y - gutter, right:x + w + gutter, bottom:y + h + gutter };
            const overlap = boxes.reduce((sum, b) => sum + area(r, b), 0);
            const penalty = cost + overlap * 120 + (head ? area(r,head) * 200 : 0) +
                Math.abs(x - near) + Math.abs(y - top) * .8;
            if (penalty < score) { score = penalty; best = { x, y }; }
        }
        if (!head?.edge) check(near, top, 0);
        if (head) {
            check(near,head.bottom + 14,head.edge ? 100 : 18);
            if (!head.edge) check(near,top + h + p,30);
            for (const sign of [other, -other]) {
                const x = cx + sign * dx - w / 2;
                check(x,head.edge ? top : head.bottom - h,head.edge ? 0 : 32);
                check(x,head.top,46);
            }
        }
        for (const b of boxes) {
            check(near, b.top - h - 12, 80);
            check(near, b.bottom + 12, 80);
            check(b.left - w - 12, top, 28);
            check(b.right + 12, top, 28);
        }
        check(near,H - h - p,150);
        check(near,p,155);
        return best;
    }

    // No perpetual animation loop. Poll the actual pose only during a line.
    function follow(el, signal) {
        let frame, previous, measured, boxes, refresh = 0;
        const reduced = root.matchMedia?.('(prefers-reduced-motion: reduce)');
        function step(ms) {
            if (signal.aborted || el.hidden || !el.isConnected) return;
            const W = root.innerWidth, H = root.innerHeight;
            let head;
            try { head = actor(); } catch (_) { /* A model can be replaced mid-line. */ }
            if (!measured || W !== measured.W || H !== measured.H || ms >= refresh) {
                boxes = obstacles();
                if (!measured || W !== measured.W || H !== measured.H) {
                    // Keep a single line width throughout the push-in. A long
                    // translation can wrap on the dress rather than jump below
                    // the last tool as the actor approaches the microphone.
                    const cx = head && (head.left + head.right) / 2;
                    let left = 12, right = W - 12;
                    if (head && !head.edge) {
                        for (const node of doc.querySelectorAll(rail)) {
                            const r = node.getBoundingClientRect();
                            if (!defined(r) || r.bottom < head.top || node.hidden) continue;
                            if (r.right <= cx) left = Math.max(left, r.right + 16);
                            if (r.left >= cx) right = Math.min(right, r.left - 16);
                        }
                    }
                    const space = Math.floor(right - left);
                    el.style.maxWidth = space >= 176 ? 'min(21em,' + space + 'px)' : '';
                }
                measured = { w:el.offsetWidth, h:el.offsetHeight, W, H };
                refresh = ms + 110;
            }
            const p = place(head,measured.w,measured.h,W,H,boxes);
            if (previous && !reduced?.matches) {
                const speed = Math.min(1, 1 - Math.exp(-Math.max(0,ms - previous.ms) / 78));
                // Snap across an intervening control. For nearby motion, damp
                // camera bob so a sentence can be read while the actor moves.
                if (Math.abs(p.x - previous.x) < 120 && Math.abs(p.y - previous.y) < 105) {
                    p.x = previous.x + speed * (p.x - previous.x);
                    p.y = previous.y + speed * (p.y - previous.y);
                }
            }
            const x = Math.round(p.x), y = Math.round(p.y);
            if (!previous || x !== Math.round(previous.x) || y !== Math.round(previous.y)) {
                el.style.transform = 'translate3d(' + x + 'px,' + y + 'px,0)';
            }
            previous = {...p, ms};
            frame = root.requestAnimationFrame(step);
        }
        // The lesson and the first meeting set text and hidden at every cue.
        // Keep that lifetime separate from whether the composer covers it.
        let active = false;
        function present(newCue) {
            if (signal.aborted) return;
            const hide = !active || root.NekoYui15Chat?.inputVisible?.() === true;
            if (!newCue && el.hidden === hide) return;
            root.cancelAnimationFrame(frame);
            previous = measured = null;
            el.hidden = hide;
            if (!hide) step(root.performance.now());
        }
        function update() {
            active = !el.hidden && !!el.textContent;
            present(true);
        }
        root.addEventListener('yui15-chat-geometry', () => {
            refresh = 0;
            present(false);
        }, {signal});
        signal.addEventListener('abort', () => root.cancelAnimationFrame(frame), {once:true});
        return update;
    }

    root.Yui15Scene = Object.freeze({ room, leave, actor, follow });
})(window);
