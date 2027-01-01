// Each lesson names the moment a real control takes focus. The renderer,
// composer and guide share a composition, but keep their own hit testing.
(function (root) {
    'use strict';
    const clamp = (n, lo, hi) => Math.max(lo, Math.min(n, hi));
    const same = (a, b) => a === b || (!!a && !!b && a.x === b.x && a.y === b.y && a.k === b.k);

    function side() {
        const rail = root.document.getElementById('live2d-floating-buttons');
        const previous = rail?.dataset.nkSide;
        if (previous === 'left' || previous === 'right') return previous;
        const center = root.live2dManager?.getModelScreenBounds?.()?.centerX;
        return center < root.innerWidth / 2 ? 'right' : 'left';
    }

    // Wheel zoom and drag belong to the app. In those shots aim the reply
    // below the *actual* head instead of putting the character back on a mark.
    function follow(width, height) {
        const head = root.Yui15Scene?.actor();
        if (!head || head.edge) return null;
        const margin = Math.min(.5, 240 / width);
        return {
            x: clamp((head.left + head.right) / (2 * width), margin, 1 - margin),
            y: clamp((head.bottom + 166) / height, .64, .81)
        };
    }

    function resolve(plan, toolbar) {
        const w = root.innerWidth, h = root.innerHeight;
        const mirror = toolbar === 'right';
        const point = p => p && (mirror ? {...p, x:1 - p.x} : p);
        const shot = point(plan.actor);
        // A narrow window has less horizontal room for the tool column
        // and an open menu. Keep the interactive side in reach.
        const narrow = clamp((1.45 - w / h) / .65, 0, 1);
        const scale = 1 - .2 * narrow;
        const actor = shot && {
            x:clamp(shot.x, .26 * narrow, 1 - .26 * narrow), y:shot.y, k:shot.k * scale
        };
        const close = plan.close && {
            k:plan.close.k * scale, dx:(mirror ? -1 : 1) * (plan.close.dx || 0), dy:plan.close.dy || 0
        };
        const bar = plan.bar?.followActor ? follow(w, h) : point(plan.bar);
        return {actor, close, bar, card:point(plan.card)};
    }

    function create(run) {
        const {view, signal} = run;
        const plan = root.Yui15Layouts[run.day];
        const chat = root.NekoYui15Chat;
        const rail = side();
        const layer = view.layer.dataset;
        let step, line, layout, resizeFrame, exiting;
        const camera = root.Yui15ActorFrame.create({
            signal, onRestore() { delete layer.frame; }
        });

        function compose(resize = false) {
            if (exiting || signal.aborted || !root.innerWidth || !root.innerHeight) return;
            const shot = resolve({...plan.base, ...step, ...line}, rail);
            const last = layout;
            layout = shot;
            if (!shot.actor) {
                if (camera.active) camera.restore();
            } else {
                const moving = !same(shot.actor, last?.actor) || !camera.active;
                if (moving) {
                    camera.place(shot.actor, last && !resize ? 440 : 0);
                    if (camera.active) layer.frame = rail;
                }
                const a = shot.close, b = last?.close;
                if ((a || b) && (moving || a?.k !== b?.k || a?.dx !== b?.dx || a?.dy !== b?.dy)) {
                    camera.approach(a || null, resize ? 0 : undefined);
                }
            }
            if (!same(shot.bar, last?.bar)) chat?.place?.(shot.bar || null);
            view.move();
        }
        root.addEventListener('resize', () => {
            if (exiting) return;
            root.cancelAnimationFrame(resizeFrame);
            resizeFrame = root.requestAnimationFrame(() => compose(true));
        }, {signal});
        signal.addEventListener('abort', () => {
            root.cancelAnimationFrame(resizeFrame);
            if (layout?.bar) chat?.place?.(null);
            delete layer.frame;
        }, {once:true});

        return {
            get layout() { return layout; },
            get moving() { return camera.moving; },
            step(key) {
                if (!key) return;
                step = plan.steps?.[key];
                line = null;
                compose();
            },
            line(id, inStep) {
                // The first bite can speak while the player keeps feeding.
                // Never reset that operation's camera or move its target.
                if (!inStep) step = null;
                line = plan.lines?.[String(id).split('-').pop()];
                compose();
            },
            exit(durationMs) {
                if (!exiting) {
                    root.cancelAnimationFrame(resizeFrame);
                    exiting = camera.exit(durationMs);
                }
                return exiting;
            },
            async release(waitFor) {
                if (!camera.active) return;
                if (exiting || !waitFor) return camera.restore();
                camera.place(null, 400);
                if (camera.active) await waitFor(() => !camera.active, 600);
                if (camera.active) camera.restore();
            }
        };
    }
    root.Yui15Framing = Object.freeze({create});
})(window);
