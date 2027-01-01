// A guide card and the same focus ring as the short click tour. The host
// application keeps receiving all pointer and keyboard events on its controls.
(function (root) {
    'use strict';
    const doc = root.document;
    function node(tag, className, parent, text) {
        const item = doc.createElement(tag);
        if (className) item.className = className;
        if (text != null) item.textContent = text;
        if (parent) parent.appendChild(item);
        return item;
    }
    function visible(el) {
        if (!el?.isConnected || !el.getBoundingClientRect) return false;
        const r = el.getBoundingClientRect();
        if (r.width < 1 || r.height < 1 || r.right < 0 || r.bottom < 0 ||
            r.left > root.innerWidth || r.top > root.innerHeight) return false;
        const style = root.getComputedStyle(el);
        return style.visibility !== 'hidden' && style.display !== 'none' && style.opacity !== '0'
            && !el.closest('[hidden],[inert]');
    }
    function find(selector) {
        return Array.from(doc.querySelectorAll(selector)).find(visible) || null;
    }
    function overlap(a, b) {
        if (!b) return 0;
        return Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left))
            * Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
    }

    function create(run) {
        const { day, tr, signal, replay } = run;
        // The desktop shell reserves the entire window for the old click tour.
        // Only this lesson's controls should acquire input over the desktop.
        const layer = node('section', 'y15-layer', doc.body);
        layer.id = 'yui15-guide';
        layer.dataset.day = String(day);
        layer.setAttribute('aria-label', tr('day'));
        const props = node('div', 'y15-props', layer);
        const focus = root.NekoClickGuide?.createHighlight?.(layer);
        focus?.update(null);
        const panel = node('section', 'click-guide-card nk-popup nk-popup--sm nk-glass--sky y15-panel neko-dialog', layer);
        const head = node('header', 'nk-popup__head', panel);
        node('i', 'nk-star nk-star--mark', head).setAttribute('aria-hidden', 'true');
        node('span', 'y15-progress', head, tr('day'));
        const body = node('div', 'nk-popup__body', panel);
        body.setAttribute('aria-live', 'polite');
        const flag = node('div', 'y15-flag', body);
        const title = node('h2', 'nk-popup__title', body);
        const copy = node('p', '', body);
        const status = node('p', 'click-guide-status', body);
        const foot = node('footer', 'nk-popup__foot click-guide-actions', panel);
        const subtitle = node('div', 'y15-caption', layer);
        subtitle.setAttribute('aria-live', 'polite');
        subtitle.hidden = true;
        let positionCaption, lastCard;
        let savedFocus = null, confirm = null, speaking = false, currentTarget = null, frame;

        function button(where, key, fn, secondary = false, label = null) {
            const el = node('button', 'nk-btn nk-btn--sm ' + (secondary ? 'nk-btn--ghost' : 'nk-btn--primary'), where,
                label ?? tr(key));
            el.type = 'button';
            el.dataset.yui15Action = key;
            el.addEventListener('click', event => {
                if (signal.aborted || !el.isConnected) return;
                event.stopPropagation();
                fn();
            });
            return el;
        }
        const mute = button(head, 'mute', () => {
            run.muted = !run.muted;
            run.performance?.setMuted(run.muted);
            soundLabel();
        }, true);
        function soundLabel() {
            mute.textContent = tr(run.muted ? 'sound' : 'mute');
            mute.setAttribute('aria-pressed', String(run.muted));
        }
        soundLabel();
        // Keep the episode control independent of both the moving card and
        // its per-step actions. Only the button owns a desktop input region.
        const skip = button(layer, 'skip', ask, true);
        skip.classList.add('y15-skip-corner', 'neko-dialog');
        skip.setAttribute('aria-haspopup', 'dialog');
        skip.title = tr(replay ? 'cancel' : 'skipDay');
        let stoppedAt = 0, held = 0;
        // The same clock covers the silences between lines and the visible props.
        const storyTime = () => (confirm ? stoppedAt : root.performance.now()) - held;
        const layoutEvents = ['resize', 'yui15-chat-geometry',
            'neko:compact-interaction-geometry-change', 'neko:idle-chat-compact-surface-state'];
        // A hosted chat view paints above even a modal in the pet document.
        // Keep a clear dialog still as bubbles move. If space is limited,
        // prioritize the footer so all decisions remain reachable.
        function placeConfirmation(event) {
            if (!confirm?.open) return;
            if (event?.type === 'resize') confirm.style.inset = '';
            const boxes = root.NekoYui15Chat?.obstacles?.();
            if (!boxes?.length) return;
            const { left, top, width, height } = confirm.getBoundingClientRect();
            if (!width || !height) return;
            const footer = confirm.querySelector('footer').getBoundingClientRect().top - top;
            function cost(x, y) {
                const area = { left: x - 10, right: x + width + 10, top: y - 10, bottom: y + height + 10 };
                const actions = { ...area, top: area.top + footer };
                return boxes.reduce((sum, b) => sum + overlap(area, b) + 100 * overlap(actions, b), 0);
            }
            let best = { x: left, y: top, cost: cost(left, top) };
            if (!best.cost) return;
            const W = root.innerWidth - width, H = root.innerHeight - height;
            for (const x of [W / 2, 16, W - 16]) {
                for (const y of [16, H / 2, H - 16]) {
                    const score = cost(x, y);
                    if (score < best.cost) best = { x, y, cost: score };
                }
            }
            if (best.x !== left || best.y !== top) {
                confirm.style.inset = Math.round(best.y) + 'px auto auto ' + Math.round(best.x) + 'px';
            }
        }
        function resume() {
            if (!confirm) return;
            held += root.performance.now() - stoppedAt;
            for (const name of layoutEvents) root.removeEventListener(name, placeConfirmation);
            const dialog = confirm;
            confirm = null;
            if (dialog.open) dialog.close();
            dialog.remove();
            if (signal.aborted) return;
            run.performance?.resume?.();
            layer.dispatchEvent(new Event('yui15-resume'));
            if (savedFocus?.isConnected) savedFocus.focus({ preventScroll: true });
        }
        function ask() {
            if (confirm || signal.aborted) return;
            stoppedAt = root.performance.now();
            savedFocus = doc.activeElement;
            run.performance?.pause?.();
            confirm = node('dialog', 'nk-popup nk-popup--sm nk-glass--sky y15-confirm dialog-overlay', layer);
            confirm.setAttribute('aria-label', tr('skipTitle'));
            const header = node('header', 'nk-popup__head', confirm);
            node('h2', 'nk-popup__title', header, tr('skipTitle'));
            const content = node('div', 'nk-popup__body', confirm);
            if (!replay) node('p', '', content, tr('skipHelp'));
            node('p', '', content, tr('stopHelp'));
            const buttons = node('footer', 'nk-popup__foot', confirm);
            if (!replay) {
                button(buttons, 'stop', () => run.end('cancelled', true), true);
                button(buttons, 'skip-day', () => run.end('skipped'), true, tr('skipDay'));
            }
            button(buttons, 'later', () => run.end('cancelled'), true, tr(replay ? 'cancel' : 'later'));
            const back = button(buttons, 'back', resume);
            confirm.addEventListener('cancel', e => { e.preventDefault(); resume(); });
            confirm.showModal();
            for (const name of layoutEvents) root.addEventListener(name, placeConfirmation);
            placeConfirmation();
            back.focus({ preventScroll: true });
        }
        doc.addEventListener('keydown', event => {
            if (layer.inert || event.defaultPrevented || event.key !== 'Escape' || event.isComposing || confirm || run.escapeOwned) return;
            if (event.target?.closest?.('input,textarea,select,[contenteditable="true"]')
                || doc.querySelector('dialog[open]') || find('#neko-settings-window,.nk-quick')) return;
            event.preventDefault();
            ask();
        }, { signal });

        // Prefer the side opposite the actor. Keep the actual active control,
        // compact composer and any scenery clear, even while a menu animates.
        function position(target) {
            if (layer.inert) return;
            const W = root.innerWidth, H = root.innerHeight;
            const w = panel.offsetWidth, h = panel.offsetHeight, pad = 22;
            if (!w || !h) return;
            const left = pad, right = Math.max(left, W - w - pad), middle = (left + right) / 2;
            const top = Math.min(72, Math.max(20, H - h - pad)), bottom = Math.max(top, H - h - pad);
            const bounds = root.live2dManager?.getModelScreenBounds?.();
            const first = (bounds?.centerX ?? W * .66) < W / 2 ? right : left;
            const obstacles = [
                [target, 100],
                [find('#react-chat-window-root .composer-input')?.getBoundingClientRect(), 27],
                [find('#neko-settings-window .nk-set__main')?.getBoundingClientRect(), 2]
            ];
            for (const box of root.NekoYui15Chat?.obstacles?.() || []) obstacles.push([box, 20]);
            const popups = '.nk-quick,.neko-mic-popup-surface,.neko-social-hub-layer:not([hidden]) .neko-social-hub-panel';
            for (const el of doc.querySelectorAll(popups)) {
                if (visible(el)) obstacles.push([el.getBoundingClientRect(), 30]);
            }
            for (const item of props.children) if (visible(item)) obstacles.push([item.getBoundingClientRect(), 4]);
            // In a framed scene anchor the card by its horizontal centre and
            // top edge. A close-up can share space with the dress, not the face.
            const card = run.framing?.layout?.card;
            const aim = Number.isFinite(card?.x) && Number.isFinite(card?.y)
                ? { x: card.x * W - w / 2, y: card.y * H } : null;
            if (aim) {
                let face;
                try { face = root.Yui15Scene?.actor?.(); } catch { /* The model can retire between steps. */ }
                // Leave four pixels at the cheeks instead of reserving the
                // whole card shadow against a moving hair silhouette.
                if (face) obstacles.push([{left: face.left + 10, right: face.right - 10,
                    top: face.top, bottom: face.bottom}, 50]);
                const controls = '#live2d-floating-buttons :is(button,[role="button"]),#live2d-lock-icon,' +
                    '.y15-skip-corner,.yui15-d01-ring,.yui15-d06-practice :is(.nkm-star,.nkh-row,.nkh-stop)';
                for (const el of doc.querySelectorAll(controls)) {
                    if (visible(el)) obstacles.push([el.getBoundingClientRect(), 50]);
                }
            } else if (bounds && Number.isFinite(bounds.centerX)) {
                const x = bounds.centerX;
                obstacles.push([{ left: x - 140, right: x + 140, top: 20, bottom: H * .65 }, 7]);
            }
            let best;
            function consider(x, y) {
                x = Math.round(Math.max(left, Math.min(right, x)));
                y = Math.round(Math.max(top, Math.min(bottom, y)));
                const rect = { left: x - 14, top: y - 14, right: x + w + 14, bottom: y + h + 14 };
                const penalty = obstacles.reduce((p, [r, weight]) => p + overlap(rect, r) * weight, 0);
                const distance = aim ? Math.hypot(x - aim.x, y - aim.y) : 0;
                if (!best || penalty < best.penalty || (penalty === best.penalty && distance < best.distance)) {
                    best = { penalty, distance, x, y };
                }
            }
            if (aim) {
                // Hold a nearby clear position even between steps. A temporary
                // obstruction across the centre must not pin us to the far side.
                if (lastCard && lastCard.ax === aim.x && lastCard.ay === aim.y &&
                    lastCard.width === w && lastCard.height === h) {
                    consider(lastCard.x, lastCard.y);
                    if (!best.penalty && best.distance < Math.min(160, W * .18) &&
                        best.x === lastCard.x && best.y === lastCard.y) return;
                }
                consider(aim.x, aim.y);
                if (best.penalty) {
                    consider(left, aim.y);
                    consider(right, aim.y);
                    consider(aim.x, top);
                    consider(aim.x, bottom);
                    for (const [r] of obstacles) {
                        if (!r) continue;
                        consider(r.right + 15, aim.y);
                        consider(r.left - w - 15, aim.y);
                        consider(aim.x, r.bottom + 15);
                        consider(aim.x, r.top - h - 15);
                    }
                }
            }
            if (!best || best.penalty) {
                for (const x of [first, middle, first === left ? right : left]) {
                    for (const y of [top, bottom, (top + bottom) / 2]) consider(x, y);
                }
            }
            lastCard = aim && { ax: aim.x, ay: aim.y, width: w, height: h, x: best.x, y: best.y };
            panel.style.left = Math.round(best.x) + 'px';
            panel.style.top = Math.round(best.y) + 'px';
        }
        function move() {
            root.cancelAnimationFrame(frame);
            frame = root.requestAnimationFrame(() => {
                if (!signal.aborted) position(currentTarget);
            });
        }
        function point(el, clickable = true) {
            if (!visible(el)) {
                focus?.update(null);
                if (currentTarget) { currentTarget = null; move(); }
                return;
            }
            const r = el.getBoundingClientRect();
            const large = r.width * r.height > root.innerWidth * root.innerHeight * .58;
            const zone = { left: r.left - 5, top: r.top - 5, right: r.right + 5, bottom: r.bottom + 5 };
            const cursor = clickable ? {
                x: Math.min(zone.right + 8, root.innerWidth - 18) - zone.left,
                y: Math.min(zone.bottom + 8, root.innerHeight - 18) - zone.top
            } : undefined;
            if (!large) focus?.update(zone, null, el, true, clickable, 'target', true, cursor);
            else focus?.update(null);
            if (!currentTarget || Math.abs(currentTarget.left - r.left) > 6 || Math.abs(currentTarget.top - r.top) > 6) {
                currentTarget = large ? null : r;
                if (!large) move();
            }
        }
        function paint(key, heading, details = '', tag = '') {
            layer.dataset.step = key || '';
            flag.hidden = !tag;
            flag.textContent = tag;
            title.textContent = heading || '';
            copy.textContent = details;
            copy.hidden = !details;
            panel.classList.toggle('y15-has-step', !!(heading || details || tag));
            status.textContent = '';
            foot.replaceChildren();
            // The start button is appended synchronously by the caller.
            // Measure it before first paint, not one frame after loading.
            if (key === 'intro') Promise.resolve().then(() => {
                if (!signal.aborted && layer.dataset.step === key) position(currentTarget);
            });
            move();
        }
        function sub(text) {
            const value = text || '';
            if (subtitle.textContent === value) return;
            subtitle.textContent = value;
            subtitle.hidden = !value;
            positionCaption ||= root.Yui15Scene?.follow(subtitle, signal);
            positionCaption?.();
            if (speaking !== !!value) {
                speaking = !!value;
                panel.classList.toggle('y15-speaking', speaking);
            }
            move();
        }
        const resize = new ResizeObserver(move);
        resize.observe(panel);
        for (const name of layoutEvents) root.addEventListener(name, move, { signal });
        signal.addEventListener('abort', () => {
            resize.disconnect();
            root.cancelAnimationFrame(frame);
            focus?.destroy();
            resume();
            layer.remove();
        }, { once: true });
        return {
            layer, panel, paint, sub, move, point, find, visible, storyTime,
            get paused() { return !!confirm; },
            caption(key, text) {
                if (key) layer.dataset.step = key;
                title.textContent = text?.[0] || '';
                copy.textContent = text?.[1] || '';
                copy.hidden = !copy.textContent;
                panel.classList.toggle('y15-has-step', !!text);
                move();
            },
            status(text) { status.textContent = text; move(); },
            action(key, fn, secondary, text) { return button(foot, key, fn, secondary, text); },
            prop(el) {
                // The practice document receives pointer events inside its own frame.
                // Do not give paper props or the full-screen prop layer an input region.
                if (el.tagName === 'IFRAME') el.classList.add('neko-dialog');
                props.appendChild(el);
                move();
                return () => { el.remove(); move(); };
            }
        };
    }
    root.Yui15View = { create, find, visible };
})(window);
