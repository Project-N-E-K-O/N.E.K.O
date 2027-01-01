// Window-local observation for Yui's guided visits. Navigation always belongs to the
// original controls. No selector, URL, script, field value or DOM snapshot crosses windows.
(function (root) {
    'use strict';
    if (root !== root.top || root.NekoYui15Relay) return;

    const routes = new Map([
        ['/settings_window', 'settings'], ['/memory_browser', 'memory'],
        ['/character_card_manager', 'character'], ['/chara_manager', 'character'],
        ['/model_manager', 'model'], ['/l2d', 'model'], ['/card_maker', 'card_maker']
    ]);
    // Match the desktop manager-window policy, including reused /model_manager/ windows.
    const page = routes.get(location.pathname.replace(/\/+$/, ''));
    const params = new URLSearchParams(location.search);
    if (params.has('yui15_practice') || (page === 'card_maker' && (params.get('mode') !== 'maker'
        || params.get('auto_save_default') === '1' || params.get('fallback_default_on_close') === '1'))) return;

    const one = selector => document.querySelector(selector);
    const exists = selector => () => !!one(selector);
    const shown = node => node && node.isConnected && node.getClientRects().length &&
        !node.closest('[hidden], [inert], [aria-hidden="true"]') &&
        node.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true });
    function exposed(node) {
        if (!shown(node) || document.hidden) return false;
        const r = node.getBoundingClientRect();
        const x = (Math.max(0, r.left) + Math.min(innerWidth, r.right)) / 2;
        const y = (Math.max(0, r.top) + Math.min(innerHeight, r.bottom)) / 2;
        if (x < 0 || x >= innerWidth || y < 0 || y >= innerHeight) return false;
        // Ignore the guide's decoration, but not the page's own dialogs or
        // clipping. Hidden text is not a completed three-second reading step.
        const hit = document.elementsFromPoint(x, y).find(el => !el.closest('[data-yui15-relay], #yui15-guide'));
        return !!hit && node.contains(hit);
    }
    const settings = '#neko-settings-window ';
    const panel = '#catgirl-panel-wrapper[data-catgirl-name]';
    const profile = '#memory-panel-profile ';
    const impression = profile + '.profile-row[role="button"]';
    const candy = '.sticker-placed.selected:is([src*="/avatar-tools/lollipop/"], [src*="lollipop-primary-icon.png"], [src*="lollipop-tertiary-icon.png"])';
    // In the wide wardrobe both the cat icon and the text link open the
    // native Live2D settings. The left emotion editor changes mappings.
    const modelSettings = 'body:has(#sidebar.mode-live2d) .salon-tools button[data-view="settings"], ' +
        '#sidebar.mode-live2d .salon-heading button[data-view="settings"]';
    const availableExpression = '#expression-dropdown .dropdown-item[role="option"][data-value$=".exp3.json" i]' +
        ':not([aria-disabled="true"],[disabled],.disabled)';
    const starEyes = '[data-value="xxy.exp3.json" i], [data-value$="/xxy.exp3.json" i], [data-value$="%2fxxy.exp3.json" i]';
    function locateExpression(first) {
        const menu = one('#expression-dropdown');
        if (!shown(menu)) return null;
        const select = one('#expression-select');
        const items = Array.from(menu.querySelectorAll(availableExpression)).filter(item => {
            const option = select?.options[item.dataset.optionIndex];
            return shown(item) && !option?.matches(':disabled, [hidden]') && getComputedStyle(item).pointerEvents !== 'none';
        });
        const preferred = items.find(item => item.matches(starEyes));
        // Reveal the suggestion once. Never pull the list back when the user scrolls.
        if (first && preferred) preferred.scrollIntoView({ block: 'center', inline: 'nearest', behavior: 'instant' });
        const bounds = menu.getBoundingClientRect();
        const inside = item => {
            const r = item.getBoundingClientRect();
            if (r.width <= 0 || r.height <= 0 || r.top < Math.max(0, bounds.top) ||
                r.bottom > Math.min(innerHeight, bounds.bottom)) return false;
            // The guide card is repositioned after finding the row. It must not hide its
            // own target during that first layout or when the menu flips to the other side.
            const hit = document.elementsFromPoint(r.left + r.width / 2, r.top + r.height / 2)
                .find(element => !element.closest('[data-yui15-relay]'));
            return !!hit && item.contains(hit);
        };
        return preferred && inside(preferred) ? preferred : items.find(inside);
    }
    const close = selector => ({ selector, close: true });
    const view = selector => ({ selector, view: true });
    const selected = (selector, state) => ({ selector, ready: exists(selector + state) });
    const menu = id => selected(settings + '[data-nk-nav="' + id + '"]', '[aria-current="page"]');
    const edge = (key, enabled) => ({
        selector: settings + ':is(.nk-setrow, .nk-check):has([data-neko-setting="' + key + '"])',
        // The switch paints optimistically. Only accept an acknowledged setting.
        ready: () => !root.NekoSettingsStore?.isPending?.(key) && root.NekoSettingsStore?.get(key) === enabled
    });
    const tab = id => selected('#memory-tab-' + id, '[aria-selected="true"]');
    const targets = {
        settings: {
            chat: menu('chat'), voice: menu('voice'), avatar: menu('avatar'), character: menu('character'),
            privacy: menu('privacy'), appearance: menu('appearance'), social: menu('social'), advanced: menu('advanced'),
            frequencyLow: view(settings + '[role="radio"]:has([data-i18n="avatarMenu.settings.chat.freqLow"])'),
            topics: view(settings + '.nk-topics'),
            card: { selector: settings + '.nk-set__card:has([data-i18n="avatarMenu.settings.character.card"])' },
            model: { selector: settings + '.nk-set__card:has([data-i18n="avatarMenu.settings.character.modelHint"])' },
            edgePeek: edge('edgePeekEnabled', true), edgeUnlock: edge('edgePeekLockEnabled', false),
            close: close(settings + '.nk-titlebar .nk-winbtn--close')
        },
        character: {
            profile: selected('#master-profile-header', '[aria-expanded="true"]'),
            nickname: view('#master-form textarea:is([name="昵称"],[name="暱稱"],[name="昵稱"],[name="Nickname"],[name="ニックネーム"],' +
                '[name="닉네임"],[name="Прозвище"],[name="Apelido"],[name="Apodo"])'),
            currentCard: {
                selector: '.chara-card-item.active .card-avatar, .chara-list-item.active .list-name',
                any: '.chara-card-item.active, .chara-list-item.active',
                exclude: 'button.card-action-btn, .card-hide-corner, [disabled]',
                ready: () => {
                    const open = one(panel);
                    const name = one('.chara-card-item.active .card-name, .chara-list-item.active .list-name');
                    return shown(open) && !!name && name.textContent === open.dataset.catgirlName;
                }
            },
            maker: { selector: panel + ' button[data-i18n="character.editCardFace"]', hover: '.catgirl-panel-card-image' },
            panelClose: { selector: panel + ' .panel-close-btn', after: () => !shown(one(panel)) },
            close: close('.neko-window-control-btn.close-btn')
        },
        model: {
            // Compact windows and reused managers may already expose this row.
            modelSettings: { selector: modelSettings, any: modelSettings,
                ready: () => !!shown(one('#expression-select-btn')) },
            expression: { selector: '#expression-select-btn', loading: '#expression-select-btn:disabled' },
            pickExpression: { locate: locateExpression, any: availableExpression,
                ready: () => !!one('#expression-select option:checked[value$=".exp3.json" i]:not(:disabled, [hidden])') &&
                    !shown(one('#expression-dropdown')) },
            preview: { selector: '#play-expression-btn', snapshot: () => root._expressionPreviewRestoreTimer,
                after: previous => !!root._expressionPreviewRestoreTimer && root._expressionPreviewRestoreTimer !== previous },
            close: close('#backToMainBtn, [data-neko-window-control="close"]')
        },
        memory: {
            profile: tab('profile'), recent: tab('recent'), imprint: tab('imprint'), history: tab('history'),
            aboutYou: selected(profile + '[data-profile-toc="about_you"]', '[aria-current="true"]'),
            impression: { selector: impression + '[aria-expanded="false"]', any: impression,
                ready: () => Array.from(document.querySelectorAll(impression + '[aria-expanded="true"]')).some(exposed) },
            why: { selector: profile + '.profile-item.is-current [data-profile-focus^="act:"][data-profile-focus$=":why"]',
                after: exists('#memory-lineage-drawer:not([hidden])') },
            sourceClose: { selector: '#memory-lineage-drawer:not([hidden]) #memory-lineage-drawer-close',
                after: () => !shown(one('#memory-lineage-drawer')) },
            close: close('button.close-page-btn')
        },
        card_maker: {
            lollipop: { selector: '#sticker-grid .sticker-item:is([data-sticker-src*="/avatar-tools/lollipop/"],' +
                '[data-sticker-src*="lollipop-primary-icon.png"])', exclude: '.sticker-variant-toggle-btn',
                snapshot: () => one(candy), after: old => !!one(candy) && one(candy) !== old },
            drag: { selector: candy, drag: true },
            variant: { selector: '#sticker-switch-variant-btn', snapshot: () => one(candy)?.src,
                after: old => old && one(candy) && old !== one(candy).src },
            close: close('#back-btn, [data-neko-window-control="close"]')
        }
    };
    function targetOf(route, name) {
        if (typeof route === 'string' && typeof name === 'string' &&
            Object.hasOwn(targets, route) && Object.hasOwn(targets[route], name)) return targets[route][name];
    }

    const revision = document.currentScript?.src ? new URL(document.currentScript.src).search : '';
    function presentation(options, inline, stop) {
        if (typeof inline === 'function') {
            // Reuse the caption's own placement and ring when settings stay on the home page.
            return {
                draw(el, clickable) { inline(el, clickable); return !!el; },
                remove() { inline(null); }
            };
        }
        // Use the existing click-guide artwork, without starting its tutorial or loading its state.
        const styles = [];
        for (const href of ['/static/css/yui-guide.css', '/static/tutorial/click-guide/click-guide.css']) {
            if (one('link[rel="stylesheet"][href^="' + href + '"]')) continue;
            const link = document.createElement('link');
            link.rel = 'stylesheet';
            link.href = href + revision;
            document.head.append(link);
            styles.push(link);
        }
        const layer = document.createElement('div');
        layer.className = 'click-guide-layer';
        layer.dataset.yui15Relay = '';
        document.body.append(layer);
        // NekoUI.floatMenu puts the list in the browser's top layer, above every z-index.
        // A second manual popover keeps the ring above it without dismissing the list.
        if (options.target === 'pickExpression' && layer.showPopover && one('#expression-dropdown:popover-open')) {
            layer.setAttribute('popover', 'manual');
            Object.assign(layer.style, {
                position: 'fixed', inset: '0', width: '100%', height: '100%', margin: '0', padding: '0',
                border: 'none', overflow: 'visible', background: 'transparent', pointerEvents: 'none', color: 'inherit'
            });
            layer.showPopover();
        }
        let ring;
        function highlight() {
            if (layer.isConnected) ring = root.NekoClickGuide?.createHighlight?.(layer);
        }
        let script;
        if (root.NekoClickGuide?.createHighlight) highlight();
        else {
            script = document.createElement('script');
            script.src = '/static/tutorial/click-guide/highlight.js' + revision;
            script.onload = highlight;
            script.onerror = () => stop(false);
            document.head.append(script);
        }
        // The home window already carries the lesson caption and skip action.
        let card;
        if (!inline) {
            const add = (parent, tag, css, text) => {
                const node = document.createElement(tag);
                node.className = css;
                if (text) node.textContent = text;
                parent.append(node);
                return node;
            };
            card = add(layer, 'section', 'click-guide-card nk-popup nk-popup--sm nk-glass--sky');
            // During a cold wardrobe load the highlighter can arrive after
            // the popup. Avoid a stray frame over the native close button.
            if (options.audition) card.style.visibility = 'hidden';
            card.setAttribute('role', 'region');
            card.setAttribute('aria-label', options.title);
            const head = add(card, 'header', 'nk-popup__head');
            add(head, 'i', 'nk-star nk-star--mark');
            add(head, 'h2', 'nk-popup__title', options.title);
            add(add(card, 'div', 'nk-card nk-popup__body'), 'p', '', options.body);
            const footer = add(card, 'div', 'click-guide-actions nk-popup__foot');
            const skip = add(footer, 'button', 'nk-btn nk-btn--ghost nk-btn--sm click-guide-skip',
                options.skipLabel || root.t?.('tutorial.buttons.skip') || '×');
            skip.type = 'button';
            skip.onclick = () => stop(false);
            for (const type of ['pointerdown', 'mousedown', 'click']) {
                card.addEventListener(type, event => event.stopPropagation());
            }
        }
        return {
            draw(el, clickable) {
                if (!ring) return false;
                if (!el) { ring.update(null); return false; }
                const r = el.getBoundingClientRect();
                const rect = {
                    left: Math.max(0, r.left - 6), right: Math.min(innerWidth, r.right + 6),
                    top: Math.max(0, r.top - 6), bottom: Math.min(innerHeight, r.bottom + 6)
                };
                if (rect.right <= rect.left || rect.bottom <= rect.top) { ring.update(null); return false; }
                const cursor = clickable && (r.width < 180 || r.height < 64) ? {
                    x: Math.min(rect.right + 8, innerWidth - 17) - rect.left,
                    y: Math.min(rect.bottom + 8, innerHeight - 17) - rect.top
                } : undefined;
                ring.update(rect, undefined, el, false, clickable, 'target', true, cursor);
                if (card && !options.audition?.frame?.draw(card, rect)) {
                    if (options.audition) {
                        card.style.width = '';
                        card.style.maxHeight = '';
                    }
                    const right = innerWidth - rect.right > rect.left;
                    const below = innerHeight - rect.bottom > rect.top;
                    card.style.left = right ? 'auto' : '12px';
                    card.style.right = right ? '12px' : 'auto';
                    card.style.top = below ? 'auto' : '12px';
                    card.style.bottom = below ? '12px' : 'auto';
                }
                if (card && options.audition) card.style.visibility = '';
                return true;
            },
            remove() {
                layer.remove();
                script?.remove();
                styles.forEach(link => link.remove());
            }
        };
    }

    // Observe trusted input in capture, then verify the business UI after it has handled the event.
    function observe(options, inline, finish) {
        const spec = targetOf(options.page, options.target);
        const viewOnly = spec.view || options.view;
        const listeners = new AbortController();
        const listen = (type, fn) => root.addEventListener(type, fn, { capture: true, signal: listeners.signal });
        let frame, overlay, target, drag, attempted, last, seenAt, delivered = false;
        let missingSince = performance.now(), painted = false;
        function reportCard(visible) {
            if (inline || painted === visible) return;
            painted = visible;
            options.onCard?.(visible);
        }
        function done(success) {
            if (delivered) return;
            delivered = true;
            cancelAnimationFrame(frame);
            listeners.abort();
            overlay?.remove();
            finish(success, options.cardClick);
        }
        function leave() {
            done(!!(spec.close && attempted));
        }
        listen('pagehide', leave);
        if (options.page === 'settings') listen('neko-settings-window-closed', leave);
        listen('keydown', event => {
            if (event.isTrusted && event.key === 'Escape') done(false);
            if ((options.page === 'settings' || spec.any) && ['Enter', ' '].includes(event.key)) activate(event);
        });
        function activate(event) {
            if (viewOnly || !event.isTrusted || spec.drag || event.target.closest?.(spec.exclude || '[disabled]')) return;
            // The page may become interactive before the first spotlight
            // frame, including a button just revealed by hover.
            const direct = spec.selector && event.target.closest?.(spec.selector);
            if (!target?.contains(event.target) && !(direct && (!last || direct === last))
                && !(spec.any && event.target.closest?.(spec.any))) return;
            attempted = { before: spec.snapshot?.(), at: performance.now() };
            if (options.page === 'settings' && options.target === 'card') options.cardClick = Date.now();
            if (options.page === 'character' && options.target === 'maker') options.openedMaker = true;
            if (!spec.ready && !spec.after && !spec.close) done(true);
        }
        listen('click', activate);
        if (spec.drag && !viewOnly) {
            listen('pointerdown', event => {
                if (!event.isTrusted || event.button !== 0 || event.target !== target) return;
                drag = { node: target, id: event.pointerId, left: target.style.left, top: target.style.top };
            });
            listen('pointercancel', () => { drag = null; });
            listen('pointerup', event => {
                if (!event.isTrusted || !drag || event.pointerId !== drag.id) return;
                if (drag.node === target && (target.style.left !== drag.left || target.style.top !== drag.top)) done(true);
                drag = null;
            });
        }
        function tick(now) {
            if (delivered) return;
            if (attempted && spec.after?.(attempted.before)) return done(true);
            // A real close may be refused by a confirmation dialog.
            if (attempted && now - attempted.at > options.timeout) return done(false);
            // Selected on arrival is fine. Once prompted, only accept a trusted action.
            const checkState = !viewOnly && (!last || attempted);
            if (checkState && spec.any && spec.ready()) return done(true);
            const node = spec.locate ? spec.locate(!last) : Array.from(document.querySelectorAll(spec.selector))
                .find(el => !el.matches(':disabled, [aria-disabled="true"]') &&
                    (shown(el) || (spec.hover && shown(el.closest(spec.hover)))));
            if (!node || (options.page === 'card_maker' && document.body.classList.contains('card-maker-loading'))) {
                target = null;
                seenAt = null;
                overlay?.draw(null);
                reportCard(false);
                // Cold Live2D startup can keep an otherwise visible picker
                // disabled well after the window itself has finished loading.
                const loading = spec.loading && shown(one(spec.loading));
                const timeout = loading ? Math.max(options.timeout, 24000) : options.timeout;
                if (now - missingSince >= timeout) return done(false);
            } else {
                if (checkState && spec.ready?.()) return done(true);
                if (node !== last) {
                    // Loading the highlighter itself takes at least one more
                    // frame. Give the newly enabled picker that first paint.
                    if (!last) missingSince = now;
                    last = node;
                    seenAt = null;
                    if (!spec.locate) node.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'instant' });
                }
                overlay ||= presentation(options, inline, done);
                // The edit button only appears on hover. Point to its actual card first.
                const anchor = shown(node) ? node : node.closest(spec.hover);
                const visible = overlay.draw(anchor, !viewOnly && anchor === node) && (!viewOnly || exposed(anchor));
                target = visible && anchor === node ? node : null;
                reportCard(visible && !document.hidden);
                if (visible) {
                    missingSince = now;
                    seenAt ??= now;
                    if (viewOnly && now - seenAt >= 3000) return done(true);
                } else {
                    seenAt = null;
                    if (now - missingSince >= options.timeout) return done(false);
                }
            }
            frame = requestAnimationFrame(tick);
        }
        frame = requestAnimationFrame(tick);
        return exiting => exiting === true ? leave() : done(false);
    }

    // Electron may return only a shared-window proxy. Discover the matching top-level
    // page on this origin, select one respondent, then address each step by a fresh id.
    const channelName = 'neko:yui15:relay';
    const token = () => crypto.getRandomValues(new Uint32Array(4)).join('-');
    const idOK = id => typeof id === 'string' && /^[0-9-]{7,44}$/.test(id);
    function request(input) {
        if (!input || !targetOf(input.page, input.target)) return null;
        const text = value => typeof value === 'string' ? value.slice(0, 1200) : '';
        return { page: input.page, target: input.target, title: text(input.title), body: text(input.body),
            skipLabel: text(input.skipLabel), view: input.event === 'view' || input.view === true,
            timeout: Number.isFinite(input.timeout) ? Math.max(100, Math.min(input.timeout, 30000)) : 6000 };
    }
    // Keep the old page tour parked across consecutive steps and intervening narration.
    // The existing page manager remembers its own position; we never mark it skipped or seen.
    let visit;
    function visitId(signal) {
        if (!signal) return;
        if (visit?.signal === signal) return visit.id;
        visit?.end();
        const id = token();
        const notices = new BroadcastChannel(channelName);
        const pulse = setInterval(() => notices.postMessage({ kind: 'visit', id }), 3000);
        function end() {
            clearInterval(pulse);
            signal.removeEventListener('abort', end);
            notices.postMessage({ kind: 'release', id });
            notices.close();
            visit = null;
        }
        signal.addEventListener('abort', end, { once: true });
        visit = { id, signal, end };
        return id;
    }

    // These two scripts are needed only in a model window the player reached
    // through the fifth lesson. Other visits keep their ordinary placement.
    function startAudition() {
        const visit = { controller: new AbortController() };
        const load = (name, key) => {
            if (root[key]) return Promise.resolve();
            return new Promise((resolve, reject) => {
                const script = document.createElement('script');
                script.src = '/static/tutorial/yui15/' + name + '.js' + revision;
                script.onload = () => { script.remove(); resolve(); };
                script.onerror = () => { script.remove(); reject(); };
                document.head.append(script);
            });
        };
        Promise.all([load('actor-frame', 'Yui15ActorFrame'), load('model-audition', 'Yui15ModelAudition')])
            .then(() => {
                if (!visit.controller.signal.aborted) visit.frame = root.Yui15ModelAudition.create(visit.controller.signal);
            }).catch(() => visit.controller.abort()); // The regular relay remains usable.
        return visit;
    }

    function parkedTour() {
        const key = 'data-neko-click-guide-inspection';
        const html = document.documentElement;
        const notify = () => root.dispatchEvent(new CustomEvent('neko:click-guide-window-inspection'));
        let owner, timer, audition;
        function endAudition() {
            audition?.controller.abort();
            audition = null;
        }
        function release(unloading) {
            endAudition();
            clearTimeout(timer);
            if (owner && html.getAttribute(key) === owner) {
                html.removeAttribute(key);
                if (!unloading) notify();
            }
            owner = null;
        }
        function hold(id) {
            if (!idOK(id) || (owner && owner !== id)) return;
            if (!owner) {
                owner = id;
                if (['character', 'model', 'memory'].includes(page) && !html.hasAttribute(key)) {
                    html.setAttribute(key, owner);
                    notify();
                }
            }
            clearTimeout(timer);
            timer = setTimeout(release, 18000);
        }
        function update(kind, id) {
            if (owner !== id) return;
            if (kind === 'release') release();
            if (kind === 'visit') hold(id);
        }
        function preview(id, begin) {
            if (page !== 'model' || !owner || owner !== id) return;
            if (begin && !audition) audition = startAudition();
            return audition;
        }
        return { hold, update, release, preview, endAudition,
            available: id => !owner || owner === id, owned: id => !!owner && owner === id };
    }

    // Only a fresh, untouched manager can follow its maker back home. A
    // reused manager keeps its own page tour, drafts and window lifetime.
    const cardVisits = new WeakMap();
    function watchCardManager() {
        const watch = new AbortController();
        let changed = false;
        const keep = event => {
            if (!event.isTrusted) return;
            if (event.type === 'click' && event.target.closest?.(
                targets.character.currentCard.any + ', ' + targets.character.maker.selector)) return;
            changed = true;
            watch.abort();
        };
        for (const type of ['beforeinput', 'input', 'change', 'compositionstart', 'drop', 'click']) {
            root.addEventListener(type, keep, { capture: true, signal: watch.signal });
        }
        return {
            eligible(since) {
                return !changed && Number.isFinite(since) && performance.timeOrigin >= since &&
                    performance.getEntriesByType?.('navigation')?.[0]?.type === 'navigate' &&
                    root.history.length === 1 && !Array.from(document.querySelectorAll(
                        'dialog[open], [aria-modal="true"], .modal')).some(shown) &&
                    !root.hasUnsavedNewCatgirlDraft?.();
            },
            stop() { watch.abort(); }
        };
    }

    async function returnFromCard(signal) {
        const record = cardVisits.get(signal);
        cardVisits.delete(signal);
        if (!record?.manager || visit?.signal !== signal || signal.aborted) return;
        const id = visit.id, client = record.manager;
        const channel = new BroadcastChannel(channelName);
        try {
            return await new Promise(resolve => {
                const timer = setTimeout(done, 950);
                function done(closed) {
                    clearTimeout(timer);
                    signal.removeEventListener('abort', done);
                    resolve(closed === true);
                }
                signal.addEventListener('abort', done, { once: true });
                channel.onmessage = ({data}) => {
                    if (data?.kind === 'card-returned' && data.id === id && data.client === client) done(data.closed);
                };
                channel.postMessage({kind:'return-from-maker', id, client});
            });
        } finally { channel.close(); }
    }

    let receiver;
    function receive() {
        if (!page || !root.BroadcastChannel || receiver) return;
        const channel = new BroadcastChannel(channelName);
        const client = token();
        const tour = parkedTour();
        const manager = page === 'character' ? watchCardManager() : null;
        let active, receipt, returned, card;
        const send = (kind, id, extra) => channel.postMessage({ kind, id, client, ...extra });
        channel.onmessage = ({ data }) => {
            if (!idOK(data?.id)) return;
            const { kind, id } = data;
            tour.update(kind, id);
            if (kind === 'find' && data.page === page && !active && !document.hidden && tour.available(data.visit)) {
                send('offer', id, { focused: document.hasFocus(), owned: tour.owned(data.visit),
                    born: page === 'settings' ? performance.timeOrigin : undefined });
                return;
            }
            if (data.client !== client) return;
            if (kind === 'return-from-maker' && manager && tour.owned(id)) {
                // Do not click the generic back link: it can navigate a reused
                // tab. Window.close respects the page's normal unload checks.
                if (!active && card?.owner === id && manager.eligible(card.since)) {
                    returned = id;
                    card = null;
                    root.close();
                } else send('card-returned', id, {closed:false});
                return;
            }
            // Opening another native window can defer the owner's message queue.
            // A retry may only confirm the same completed step, never perform it again.
            if (receipt?.id === id && (kind === 'ping' || kind === 'show')) {
                send('result', id, { ok: receipt.ok, cardClick: receipt.cardClick });
                return;
            }
            // Two homes can discover the same idle window before either
            // prompt arrives. Recheck its owner before showing anything.
            if (kind === 'show' && active?.id !== id && (active || document.hidden || !tour.available(data.visit))) {
                send('result', id, { ok: false });
                return;
            }
            if (kind === 'show' && !active) {
                const options = request(data.options);
                if (options?.page !== page) return;
                receipt = null;
                tour.hold(data.visit);
                if (page === 'model') options.audition = tour.preview(data.visit,
                    options.target === 'modelSettings' && data.audition === true);
                // Only drop the duplicate instruction in the home window
                // once the child has painted the actual highlight and card.
                options.onCard = shown => send('card', id, { shown });
                active = { id };
                active.cancel = observe(options, false, (ok, cardClick) => {
                    clearTimeout(active.timer);
                    if (options.audition && (!ok || options.target === 'close')) tour.endAudition();
                    active = null;
                    if (ok && options.openedMaker && manager?.eligible(data.cardClick)) {
                        card = {owner:data.visit, since:data.cardClick};
                    }
                    receipt = { id, ok, cardClick };
                    send('result', id, { ok, cardClick });
                });
            }
            if (active?.id !== id) return;
            if (kind === 'cancel') active.cancel();
            if (kind === 'ping' || kind === 'show') {
                clearTimeout(active.timer);
                active.timer = setTimeout(active.cancel, 15000);
                send('alive', id);
            }
        };
        receiver = () => {
            active?.cancel(true);
            if (returned) send('card-returned', returned, {closed:true});
            manager?.stop();
            tour.release(true);
            channel.close();
            receiver = null;
        };
    }

    const auditionVisits = new WeakSet();
    let cancel;
    function wait(input) {
        const options = request(input);
        if (!options || input.signal?.aborted || input.runSignal?.aborted) return Promise.resolve(false);
        cancel?.();
        return new Promise(resolve => {
            const id = token();
            const channel = root.BroadcastChannel && new BroadcastChannel(channelName);
            const offers = new Map();
            let owner;
            const started = Date.now();
            let timer, client, lastAlive, local;
            const abort = () => finish(false);
            cancel = abort;
            function finish(ok, cardClick) {
                if (cancel !== abort) return;
                cancel = null;
                clearTimeout(timer);
                input.signal?.removeEventListener('abort', abort);
                input.runSignal?.removeEventListener('abort', abort);
                if (client) channel.postMessage({ kind: 'cancel', id, client });
                channel?.close();
                local?.();
                if (ok === true && input.runSignal && !options.view) {
                    if (input.cardVisit && options.page === 'settings' && options.target === 'card'
                        && Number.isFinite(cardClick)) cardVisits.set(input.runSignal, { since:cardClick });
                    if (options.page === 'character' && options.target === 'maker') {
                        const record = cardVisits.get(input.runSignal);
                        if (record) record.manager = client;
                    }
                }
                if (ok === true && !options.view && input.runSignal && root.NekoYui15?.day === 5 &&
                    options.page === 'settings' && options.target === 'model') {
                    auditionVisits.add(input.runSignal);
                }
                resolve(ok === true);
            }
            input.signal?.addEventListener('abort', abort, { once: true });
            input.runSignal?.addEventListener('abort', abort, { once: true });
            function select(value) {
                client = value;
                lastAlive = Date.now();
                const message = { kind: 'show', id, client, options, visit: owner };
                if (options.page === 'character' && options.target === 'maker') {
                    message.cardClick = cardVisits.get(input.runSignal)?.since;
                }
                if (options.page === 'settings') input.onRemote?.(offers.get(client)?.born);
                if (options.page === 'model' && options.target === 'modelSettings' &&
                    auditionVisits.delete(input.runSignal)) message.audition = true;
                channel.postMessage(message);
            }
            if (channel) channel.onmessage = ({ data }) => {
                if (data?.id !== id || !idOK(data.client) || cancel !== abort) return;
                if (!client && data.kind === 'offer') {
                    offers.set(data.client, {focused:!!data.focused, born:data.born});
                    if (data.owned) select(data.client);
                } else if (data.client === client) {
                    if (data.kind === 'result') finish(data.ok, data.cardClick);
                    if (data.kind === 'alive') lastAlive = Date.now();
                    if (data.kind === 'card') input.onCard?.(data.shown === true);
                }
            };
            function poll() {
                if (client) {
                    if (Date.now() - lastAlive > 10000) return finish(false);
                    channel.postMessage({ kind: 'ping', id, client });
                    timer = setTimeout(poll, 1500);
                    return;
                }
                if (options.page === 'settings' && shown(one('#neko-settings-window'))) {
                    const point = typeof input.point === 'function' ? input.point : true;
                    local = observe(options, point, finish);
                    return;
                }
                const focused = Array.from(offers).filter(([, offer]) => offer.focused);
                if (focused.length === 1) select(focused[0][0]);
                else if (offers.size === 1) select(offers.keys().next().value);
                else if (Date.now() - started >= options.timeout) return finish(false);
                else if (channel) {
                    offers.clear();
                    owner ??= visitId(input.runSignal);
                    channel.postMessage({ kind: 'find', id, page: options.page, visit: owner });
                }
                timer = setTimeout(poll, 150);
            }
            poll();
        });
    }

    root.NekoYui15Relay = Object.freeze({ wait, returnFromCard });
    receive();
    root.addEventListener('pageshow', receive);
    root.addEventListener('pagehide', () => {
        cancel?.();
        visit?.end();
        receiver?.();
    });
})(window);
