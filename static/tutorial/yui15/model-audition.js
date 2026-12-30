// The player is visiting the real expression picker. Keep the sidebar,
// popover and close button at their native positions throughout the visit.
(function (root) {
    'use strict';

    // The wardrobe places its controls on the right and renders the character
    // between the left navigation rail and the floating model controls.
    function wardrobe(width, height, controls, rail, modelHeight) {
        const left = Math.max(16, (rail?.right || 0) + 16);
        const right = Math.round(controls.left - 24);
        const room = right - left;
        if (room < 212 || height < 380) return null;
        const w = Math.floor(Math.min(room, 360, Math.max(246, width * .205)));
        const margin = Math.min(height * .156, room * .32);
        const stack = room < w + 2 * margin + 52;
        const cx = stack ? (left + right) / 2
            : Math.max(left + margin, Math.min(width * .345, right - w - margin - 22));
        return {
            actor: { x: cx / width, y: stack ? .32 : .353,
                k: Math.min(2.1, (stack ? 1.35 : 1.51) * height / modelHeight) },
            card: { x: right - w, w, y: Math.round(height * (stack ? .592 : .205)) }
        };
    }

    function compose(width, height, sidebar, modelHeight) {
        const gutter = 28;
        const left = Math.round(Math.max(sidebar.right + gutter, width * .164));
        const space = width - left - 16;
        if (space < 224 || height < 380 || !modelHeight) return null;
        const stack = space < 520;
        const w = Math.round(Math.min(space, 372, Math.max(260, width * .24)));
        const headRoom = Math.min(height * .18, space * .31);
        const target = stack ? left + space / 2
            : Math.max(width * .51, left + w + headRoom + gutter);
        const x = Math.min(target, width - headRoom - 24) / width;
        // Fit to the current, unmodified model, even for a user who previously
        // saved a large scale. Keep room below the chin for a stacked card.
        const k = Math.min(2.1, (stack ? 1.18 : 1.47) * height / modelHeight);
        return {
            actor: { x, y: stack ? .326 : .35, k },
            card: { x: stack ? Math.round(left + (space - w) / 2) : left, w,
                y: stack ? Math.round(height * .605) : Math.max(72, Math.round(height * .24)) }
        };
    }

    function create(visit) {
        const local = new AbortController();
        const {signal} = local;
        const stop = () => local.abort();
        const camera = root.Yui15ActorFrame.create({ signal, onRestore: stop });
        const capture = { capture: true, passive: true, signal };
        let model, size, pose, modelRatio;
        // Background drag in this manager is independent of the avatar's own
        // pointer handlers. Restore the view before either sees a manual edit.
        function manual(event) {
            if (!event.target?.closest?.('#expression-select-wrapper, #expression-dropdown, ' +
                '.salon-tools button[data-view="settings"], .salon-heading button[data-view="settings"], ' +
                '#play-expression-btn, [data-yui15-relay], #backToMainBtn, [data-neko-window-control]')) stop();
        }
        root.addEventListener('pointerdown', manual, capture);
        root.addEventListener('click', manual, capture);
        root.addEventListener('wheel', e => {
            if (e.target === root.live2dManager?.pixi_app?.view) stop();
        }, capture);
        root.addEventListener('keydown', e => { if (e.key === 'Escape') stop(); }, capture);
        root.addEventListener('pagehide', stop, { signal });
        visit.addEventListener('abort', stop, { once: true });

        function draw(card, target) {
            if (signal.aborted) return false;
            const manager = root.live2dManager;
            const sidebar = root.document.querySelector('aside.mm-sidebar')?.getBoundingClientRect();
            const type = root._modelManagerCurrentAvatarType;
            if ((model && manager?.currentModel !== model) || (type && type !== 'live2d')) {
                stop();
                return false;
            }
            if (!sidebar?.width) return false;
            const W = root.innerWidth, H = root.innerHeight;
            const tools = root.document.querySelector('.salon-tools')?.getBoundingClientRect();
            const wide = tools?.width > 0 && tools.left > 0 && tools.right <= sidebar.left;
            const rail = wide && root.document.querySelector('.holo-rail:not([hidden])')?.getBoundingClientRect();
            // On a cold launch the cat button can appear before the wardrobe
            // has framed the selected model. Keep the card available meanwhile.
            const ready = manager?.currentModel && manager.pixi_app &&
                !root.document.getElementById('expression-select-btn')?.disabled;
            if (ready && !modelRatio) {
                const app = manager.pixi_app;
                const height = manager.getModelScreenBounds?.()?.height;
                const ratio = app.view?.getBoundingClientRect().height / app.renderer?.screen?.height;
                if (height > 0 && ratio > 0 && H > 0) modelRatio = height * ratio / H;
            }
            const key = [W, H, Math.round(sidebar.right), wide && Math.round(tools.left)].join(',');
            if (key !== size) {
                const plan = wide ? wardrobe(W, H, tools, rail, (modelRatio || .87) * H)
                    : compose(W, H, sidebar, modelRatio * H);
                if (!plan) {
                    if (camera.active) stop();
                    return false;
                }
                if (ready && modelRatio && camera.place(plan.actor)) {
                    model = manager.currentModel;
                    size = key;
                }
                pose = plan.card;
            }
            if (!wide && !camera.active) return false;
            // Leave an expanded expression list in the browser's top layer
            // fully accessible even if a translated option is wider than usual.
            const menu = root.document.getElementById('expression-dropdown')?.getBoundingClientRect();
            // Until the original picker is enabled the wardrobe still has
            // a full figure at 35% of the window. Its eyes sit below the cat.
            let y = wide && !camera.active ? Math.max(pose.y, Math.round(H * .43)) : pose.y;
            const crossing = [target, menu].filter(box => box && box.right > pose.x - 10 &&
                box.left < pose.x + pose.w + 10 && box.bottom > y && box.top < y + card.offsetHeight);
            if (crossing.length) {
                const bottom = Math.max(...crossing.map(box => box.bottom));
                if (bottom + card.offsetHeight + 28 > H) return false;
                y = Math.round(bottom + 16);
            }
            Object.assign(card.style, {
                left: pose.x + 'px', top: y + 'px', right: 'auto', bottom: 'auto',
                width: pose.w + 'px', maxHeight: (H - y - 12) + 'px'
            });
            return true;
        }
        return { draw };
    }
    root.Yui15ModelAudition = Object.freeze({ create });
})(window);
