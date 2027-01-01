// The pet owns the lesson. Only the real React chat surface owns practice
// input. Never relay drafts, callbacks, message blocks or real chat state.
(() => {
    'use strict';
    if (window !== window.top || !['/', '/chat', '/chat_full'].includes(location.pathname)) return;
    // A standalone chat page may mount or reload during the lesson. Use the
    // existing visibility watch to warm the optional bridge. A repeated probe
    // also covers pages opened immediately after the last line.
    const entry = document.currentScript?.src;
    let bridge;
    function prepareAfterBridge() {
        if (!entry || bridge) return;
        const src = new URL('after-bridge.js', entry);
        src.search = new URL(entry).search;
        bridge = document.createElement('script');
        bridge.src = src.href;
        bridge.onerror = () => { bridge.remove(); bridge = null; };
        document.head.appendChild(bridge);
    }
    const byId = id => document.getElementById(id);
    const actionNames = new Set(['view','history','fold','send','choice','inspiration','export','tools','lollipop','paw','drop']);
    const token = s => typeof s === 'string' && s.length > 0 && s.length <= 192;
    const text = s => typeof s === 'string' && s.length <= 2048;
    const uid = () => window.appChatAvatarState?.getIdentity?.()?.uid || window.nekoWindowRole?.pinnedUid;
    const bus = () => window.nekoCrossWindowBus;
    // The pet page and the compact window have different bootstrap classes.
    const desktop = () => window.__NEKO_IS_ELECTRON_PET__ === true
        || document.body.classList.contains('neko-electron-runtime');
    const blocked = () => window.nekoWindowRole?.leaving || window.appState?.isSwitchingCatgirl
        || window.appState?.voiceChatActive || window.appState?.isRecording
        || window.nekoTheaterRuntime?.blocksOrdinaryChat?.() || window.newUserIcebreaker?.getActiveSession?.()
        || window.nekoTerminalControl?.isReadonly?.() || window.nekoTerminalControl?.isHandoverPending?.();
    function input(p) {
        if (!p || !token(p.runId) || !token(p.stepId) || !actionNames.has(p.action)) return null;
        const data = {runId:p.runId, stepId:p.stepId, action:p.action};
        if (p.fixedDraft === true) data.fixedDraft = true;
        if (p.action === 'view' && p.onlyIfExpanded === true) data.onlyIfExpanded = true;
        for (const key of ['draft','expected']) {
            if (p[key] === undefined) continue;
            if (!text(p[key])) return null;
            data[key] = p[key];
        }
        if (p.messages !== undefined) {
            if (!Array.isArray(p.messages) || p.messages.length > 24 ||
                p.messages.some(m => !['user','assistant'].includes(m?.role) || !text(m.text))) return null;
            data.messages = p.messages.map(({role,text,time}) => ({
                role, text, time: typeof time === 'string' && /^\d\d:\d\d(:\d\d)?$/.test(time) ? time : '',
            }));
        }
        if (p.choices !== undefined) {
            if (!Array.isArray(p.choices) || p.choices.length > 3 ||
                p.choices.some(c => !token(c?.id) || !text(c.text) || !c.text.trim())) return null;
            data.choices = p.choices.map(({id,text}) => ({id,text}));
        }
        if (p.action === 'choice' && !data.choices?.length) return null;
        return data;
    }
    const response = ({runId,stepId,action}, reason, details={}) => {
        const result = {ok:!reason,runId,stepId,action};
        if (reason) result.reason = reason;
        if (['enter','button','escape','preview','visible'].includes(details.method)) result.method = details.method;
        if (action === 'choice' && token(details.choiceId)) result.choiceId = details.choiceId;
        if (action === 'send' && typeof details.matched === 'boolean') result.matched = details.matched;
        return result;
    };
    let local = null;
    // Do not reopen a finished exercise when an old probe and its answer
    // arrive together after a window resumes. Remember no practice content.
    const finished = new Set();
    function retire(visit) {
        if (!visit) return;
        finished.add(visit);
        if (finished.size > 32) finished.delete(finished.values().next().value);
    }
    function leave(runId, theater = false) {
        const session = local;
        if (!session || session.runId !== runId) return;
        local = null;
        retire(session.visit);
        session.cancel?.(theater ? 'theater' : 'cancelled');
        session.abort.abort();
        if (!theater && session.wasHidden && !session.overlay.hidden) session.host.closeWindow?.({reason:'programmatic'});
        const restoreBall = session.wasMinimized && !theater && !session.wasHidden && !session.overlay.hidden &&
            !window.appState?.isSwitchingCatgirl && !window.nekoWindowRole?.leaving && session.uid === uid() &&
            session.host === window.reactChatWindowHost && session.host.getChatSurfaceMode?.() === 'compact';
        session.surface?.close(session.root, runId, !theater && !restoreBall);
        session.root.removeAttribute('data-yui15-practice');
        delete session.overlay.dataset.yui15Action;
        if (restoreBall) session.host.setChatSurfaceMode?.('minimized');
        else if (!theater && session.previousFocus?.isConnected) session.previousFocus.focus({preventScroll:true});
    }
    function protect(s) {
        const options = {signal:s.abort.signal,capture:true};
        const stop = e => { e.preventDefault(); e.stopImmediatePropagation(); };
        window.addEventListener('keydown', e => {
            if (e.key === 'Escape' && s.surface?.drop(s.runId)) stop(e);
        }, options);
        // Header actions belong to the host, outside the React root. Export
        // must open the practice preview, never the host's history exporter.
        window.addEventListener('click', e => {
            const button = e.target.closest?.('#react-chat-window-header-actions button');
            if (!button || button.id === 'reactChatWindowCloseButton') return;
            stop(e);
            if (button.id === 'exportConversationButton') s.surface?.export(s.runId);
        }, options);
        for (const name of ['drop','paste']) window.addEventListener(name, e => {
            if (s.overlay.contains(e.target) && (name === 'drop' || e.clipboardData?.files?.length)) stop(e);
        }, options);
        window.addEventListener('react-chat-window:closed', () => {
            s.wasHidden = false;
            leave(s.runId);
        }, options);
    }
    function play(step, ready, ticket) {
        const host = window.reactChatWindowHost;
        const root = byId('react-chat-window-root'), overlay = byId('react-chat-window-overlay');
        // A passive preview borrows an existing surface. Never bring back a
        // window the user closed or minimized during bundle loading.
        const inactive = () => step.onlyIfExpanded && (blocked() || overlay?.hidden ||
            host !== window.reactChatWindowHost || host?.getChatSurfaceMode?.() === 'minimized' ||
            byId('react-chat-window-shell')?.matches('.is-minimized,.neko-e-collapsed,[data-chat-surface-mode="minimized"]') ||
            root?.querySelector('.audio-message-cancel,[data-audio-message-active="true"]'));
        const fail = () => response(step, inactive() ? 'inactive' : 'unavailable');
        if (!host?.openWindow || !root || !overlay || blocked() || inactive() || local && local.runId !== step.runId ||
            root.querySelector('.audio-message-cancel,[data-audio-message-active="true"]')) return Promise.resolve(fail());
        if (!local) {
            local = {runId:step.runId,uid:uid(),host,root,overlay,wasHidden:overlay.hidden,previousFocus:document.activeElement,
                wasMinimized:!desktop() && host.getChatSurfaceMode?.() === 'minimized', abort:new AbortController()};
            root.setAttribute('data-yui15-practice','');
            protect(local);
        }
        const s = local;
        s.cancel?.();
        s.step = step;
        s.cue = null;
        const valid = () => local === s && s.step === step;
        return new Promise(resolve => {
            // React can acknowledge a drop, or a fast click, while the
            // desktop is still confirming the expansion. Keep only the small
            // result and let cancellation win until the surface is ready.
            let mounted = false, early = null;
            s.cancel = (reason = 'cancelled') => resolve(response(step,reason));
            const finish = details => {
                if (!valid()) return;
                const result = response(step,null,details);
                if (!mounted) {
                    early ??= result;
                    return;
                }
                delete overlay.dataset.yui15Action;
                s.measure?.();
                resolve(result);
            };
            (async () => {
                await host.ensureBundleLoaded?.();
                if (!valid()) return;
                if (inactive()) throw Error('practice-inactive');
                s.surface = window.NekoChatWindow?.practice;
                if (!s.surface || !s.surface.open(root,step,finish)) throw Error('practice-unavailable');
                overlay.dataset.yui15Action = step.action;
                if (overlay.hidden || host.getChatSurfaceMode?.() === 'minimized') {
                    if (step.onlyIfExpanded) throw Error('practice-inactive');
                    const result = await host.openWindow({source:'tutorial', requireExpanded:true});
                    if (!valid()) return;
                    if (result?.opened === false) throw Error('practice-closed');
                }
                const until = performance.now()+3000;
                while (valid() && (overlay.hidden || root.querySelector('[data-yui15-step]')?.dataset.yui15Step !== step.stepId)) {
                    if (performance.now() >= until) throw Error('practice-unmounted');
                    await new Promise(r => setTimeout(r,30));
                }
                if (!valid()) return;
                mounted = true;
                s.cue = {ticket, stepId:step.stepId, seq:0};
                ready?.();
                if (!valid()) return;
                if (early) {
                    delete overlay.dataset.yui15Action;
                    resolve(early);
                    return;
                }
                if (step.action === 'view') finish({});
                if (step.action === 'send') root.querySelector('textarea.composer-input')?.focus({preventScroll:true});
                if (['history','fold'].includes(step.action) && !root.querySelector('.compact-history-visibility-handle')) {
                    if (step.action === 'history' && root.querySelector('main[data-chat-surface-mode="full"]')) {
                        finish({method:'visible'});
                    } else resolve(fail());
                }
            })().catch(() => {
                if (!valid()) return;
                resolve(fail());
                leave(s.runId);
            });
        });
    }

    const channel = 'yui15_practice';
    const id = () => crypto.randomUUID?.() || crypto.getRandomValues(new Uint32Array(4)).join('-');
    const heartbeatMs = 3000, expiryMs = 15000;
    const sender = id => Number.isSafeInteger(id) && id > 0 || token(id);
    function publish(payload, targetScope) {
        try { return !!bus()?.publish('interpage', {action:channel, ...payload}, {targetScope})?.ok; }
        catch { return false; }
    }

    // Only the pet schedules a lesson. The desktop may initially have a full
    // window, a yarn ball or no /chat document. Prepare a temporary compact
    // presentation through the native controller, without changing the user's
    // preference. Use a fresh owner for each visit, even within one lesson.
    let remote = null;
    // Geometry is optional. Never publish DOM nodes, labels or the shell's
    // full snapshot (it includes unrelated controls and native hit targets).
    const maxRects = 16;
    const contains = (a, b) => a[0] <= b[0] && a[1] <= b[1] && a[2] >= b[2] && a[3] >= b[3];
    const validRect = r => Array.isArray(r) && r.length === 4 &&
        r.every(n => Number.isFinite(n) && Math.abs(n) < 1e6) && r[2] > r[0] && r[3] > r[1];
    function boxes(x = 0, y = 0, scale = 1, snapshot = window.__nekoCompactInteractionGeometry) {
        const overlay = byId('react-chat-window-overlay');
        if (!overlay || overlay.hidden || window.reactChatWindowHost?.getChatSurfaceMode?.() === 'minimized') return [];
        const rects = [];
        const add = r => {
            if (!r || ![r.left, r.top, r.width, r.height].every(Number.isFinite) || r.width <= 0 || r.height <= 0) return;
            const box = [Math.floor(x + r.left * scale), Math.floor(y + r.top * scale),
                Math.ceil(x + (r.left + r.width) * scale), Math.ceil(y + (r.top + r.height) * scale)];
            if (!validRect(box)) return;
            if (rects.some(a => contains(a, box))) return;
            for (let i = rects.length - 1; i >= 0; i--) if (contains(box, rects[i])) rects.splice(i, 1);
            if (rects.length < maxRects) rects.push(box);
        };
        if (!desktop() && window.reactChatWindowHost?.getChatSurfaceMode?.() === 'full') {
            add(byId('react-chat-window-shell')?.getBoundingClientRect());
            if (rects.length) return rects;
        }
        const items = snapshot?.surfaceItems;
        const placed = document.documentElement.hasAttribute('data-yui15-placed');
        if (Array.isArray(items)) for (const item of items) {
            // In a directed shot these are empty carriers, not painted
            // controls. Keep the concrete bubbles, scrollbar and inputs.
            if (placed && (item?.kind === 'surfaceShell' ||
                (item?.kind === 'history' && item.id === 'history:native' &&
                    item.interactive === false && item.hitRect == null))) continue;
            add(item?.visualRect);
        }
        if (!rects.length) {
            const selector = '.compact-chat-surface-frame,.compact-chat-choice-anchor,.compact-export-preview-region,#react-chat-window-root .composer-input';
            for (const el of document.querySelectorAll(selector)) {
                if (!el.closest('[hidden]') && el.checkVisibility?.({visibilityProperty:true,opacityProperty:true}) !== false) {
                    add(el.getBoundingClientRect());
                }
            }
        }
        return rects;
    }
    // Screen DIPs. A hosted WebContentsView can have a different origin
    // from its BrowserWindow. The view's bounds take precedence over screenX.
    function screenBoxes() {
        const geometry = window.nekoChatSurfaceProtocol?.getGeometry?.()
            || window.__nekoSameWindowChat?.getGeometry?.() || window.nekoDesktopHost?.chatSurface?.getGeometry?.();
        const bounds = geometry?.bounds || window.__nekoDesktopCompactLayout?.windowBounds;
        // A preview can replace the history panel without resizing the window.
        // Refresh the renderer's own rectangles only on a coalesced publication.
        return boxes(bounds?.x ?? bounds?.left ?? window.screenX, bounds?.y ?? bounds?.top ?? window.screenY,
            geometry?.zoomFactor || 1, window.__nekoGetCompactInteractionGeometry?.());
    }
    function observeBoxes(s, ticket) {
        s.geometryTicket = ticket;
        s.lastBoxes = '[]';
        if (!s.measure) {
            let timer;
            const signal = s.abort.signal;
            s.measure = () => {
                if (timer || signal.aborted) return;
                timer = setTimeout(() => {
                    timer = null;
                    if (local !== s || s.uid !== uid() || blocked()) return;
                    let rects;
                    try { rects = screenBoxes(); } catch { return; }
                    const key = JSON.stringify(rects);
                    if (key === s.lastBoxes) return;
                    if (publish({kind:'geometry',ticket:s.geometryTicket,runId:s.runId,visit:s.visit,uid:s.uid,rects}, 'pet')) {
                        s.lastBoxes = key;
                    }
                }, 80);
            };
            for (const name of ['neko:compact-interaction-geometry-change','neko:desktop-compact-layout-change',
                'neko:same-window-chat-view-shift','resize']) window.addEventListener(name, s.measure, {signal});
            signal.addEventListener('abort', () => clearTimeout(timer), {once:true});
        }
        s.measure();
    }
    let idleBox, petOrigin;
    // Electron's screenX/Y can describe the wrong carrier (including 0,0 for
    // an offscreen pet). Reuse the edge-peek snapshot. Captions and camera
    // placement read the same origin without a per-frame native round trip.
    function petViewport(snapshot, origin) {
        if (snapshot?.version !== 2 || !origin) return;
        const crop = snapshot.crop;
        const bounds = crop?.enabled ? crop.geometryVerified && crop.virtualBounds : snapshot.window?.actualBounds;
        if (!bounds || bounds.x !== origin.x || bounds.y !== origin.y) return;
        const {x, y, width, height} = bounds;
        const rect = [x, y, x + width, y + height];
        if (!validRect(rect)) return;
        // Native bounds are already in screen DIP. Browser zoom changes the
        // CSS viewport, not its normalized points. Reject mixed resize frames.
        if (!crop?.enabled && (!innerWidth || !innerHeight ||
            Math.abs(width / innerWidth - height / innerHeight) > 3 / Math.min(innerWidth, innerHeight))) return;
        return rect;
    }
    function trackOrigin() {
        const screen = window.electronScreen;
        if (!desktop() || !screen?.getDesktopCoordinateSnapshot) return;
        let revision = 0, timer;
        async function refresh(cached) {
            clearTimeout(timer);
            const request = ++revision;
            let point, snapshot;
            try {
                const peek = cached && await window.refreshLive2DPeekDisplayContext?.();
                if (!peek) snapshot = await screen.getDesktopCoordinateSnapshot();
                point = peek ? {x:peek.screenX, y:peek.screenY} : snapshot?.renderer?.screenOrigin;
            } catch { /* Older hosts still provide browser coordinates. */ }
            if (request !== revision) return;
            const before = petOrigin;
            petOrigin = Number.isFinite(point?.x) && Number.isFinite(point?.y)
                ? {x:point.x, y:point.y, sx:window.screenX, sy:window.screenY, viewport:petViewport(snapshot, point)} : null;
            if (petOrigin?.viewport || before?.viewport) receivePlacement?.refresh?.();
            if ((remote?.rects?.length || idleBox?.rects?.length) &&
                ((before?.x ?? window.screenX) !== (petOrigin?.x ?? window.screenX) ||
                 (before?.y ?? window.screenY) !== (petOrigin?.y ?? window.screenY))) {
                window.dispatchEvent(new Event('yui15-chat-geometry'));
            }
        }
        const reset = () => { ++revision; clearTimeout(timer); petOrigin = null; };
        if (window.refreshLive2DPeekDisplayContext) void refresh(true);
        window.addEventListener('neko:tutorial-started', e => { if (e.detail?.yui15) void refresh(false); });
        window.addEventListener('neko:yui15-seat-start', () => refresh(false));
        window.addEventListener('electron-display-changed', () => refresh(false));
        window.addEventListener('resize', () => {
            if (!remote && !window.NekoYui15?.active && !window.NekoYui15?.seatActive) return reset();
            ++revision;
            clearTimeout(timer);
            timer = setTimeout(() => refresh(false), 120);
        });
        window.addEventListener('pagehide', reset);
    }
    function idleLayout({detail: d}) {
        if (!desktop()) return;
        const time = d?.timestamp ?? Date.now();
        if (!Number.isFinite(time) || time < (idleBox?.time ?? 0) || time > Date.now() + 1000) return;
        const r = d?.available !== false && !d?.minimized && d?.visible && d.screenRect;
        const box = r && [r.left, r.top, r.left + r.width, r.top + r.height];
        idleBox = {time, uid:uid(), rects:validRect(box) ? [box] : []};
    }
    // The compact bar stays on screen while React swaps the textarea for
    // a prompt, reply, or message. Its transparent shell and history can
    // outlive the bar, so measure only the painted frame or its controls.
    function composerHere() {
        const overlay = byId('react-chat-window-overlay');
        const shell = byId('react-chat-window-shell');
        if (document.querySelector('#neko-encounter.playing[open]')) return false;
        const role = document.body.dataset.chatHostKind;
        if (role === 'compact' || role === 'full') {
            const snapshot = window.nekoChatSurfaceProtocol?.getLatestSnapshot?.() ||
                window.nekoDesktopHost?.chatSurface?.getLatestSnapshot?.();
            if (snapshot?.visible === false || snapshot?.surfaceMode && snapshot.surfaceMode !== role ||
                role === 'compact' && (snapshot?.compactPresentation && snapshot.compactPresentation !== 'expanded' ||
                    window.nekoChatWindow?.isCollapsed?.() === true)) return false;
        }
        const root = byId('react-chat-window-root');
        if (!overlay || overlay.hidden || !root || document.visibilityState === 'hidden' ||
            shell?.matches('.is-minimized,.neko-e-collapsed,[data-chat-surface-mode="minimized"]') ||
            window.reactChatWindowHost?.getChatSurfaceMode?.() === 'minimized') return false;
        const selector = '.compact-chat-surface-frame,[data-compact-hit-region-id="capsule:text"],textarea.composer-input';
        for (const el of root.querySelectorAll(selector)) {
            if (el.closest('[hidden],[aria-hidden="true"]') ||
                el.checkVisibility?.({opacityProperty:true,visibilityProperty:true}) === false) continue;
            const r = el.getBoundingClientRect();
            // A folded yarn ball has no room for the two end controls.
            if (el.matches('.compact-chat-surface-frame') && r.width < 112) continue;
            if (el.matches('textarea') && el.closest('[data-compact-voice="true"],[data-audio-message-active="true"]')) continue;
            if (r.width > 0 && r.height > 0 && r.bottom > 0 && r.right > 0 && r.left < innerWidth && r.top < innerHeight) return true;
        }
        return false;
    }
    function observeInput(signal, notify) {
        const overlay = byId('react-chat-window-overlay');
        if (!overlay) return;
        let last;
        function sample(force = false) {
            if (signal.aborted) return;
            const next = composerHere();
            if (force || next !== last) notify(next);
            last = next;
        }
        const update = () => sample();
        // React swaps the input with a capsule without necessarily resizing.
        // Never observe character data, input events or the value attribute.
        function watchStage() {
            const encounter = byId('neko-encounter');
            if (encounter) observer.observe(encounter, {attributes:true, attributeFilter:['open','class']});
        }
        const observer = new MutationObserver(changes => {
            if (changes.some(change => change.target === document.body)) watchStage();
            update();
        });
        observer.observe(overlay, {subtree:true, childList:true, attributes:true, attributeFilter:[
            'hidden','aria-hidden','class','data-compact-chat-state','data-compact-voice','data-chat-surface-mode','data-audio-message-active'
        ]});
        if (!desktop()) {
            observer.observe(document.body, {childList:true});
            watchStage();
        }
        signal.addEventListener('abort', () => observer.disconnect(), {once:true});
        document.addEventListener('visibilitychange', update, {signal});
        for (const name of ['resize','react-chat-window:opened','react-chat-window:closed',
            'neko:chat-surface-state-snapshot','neko:compact-interaction-geometry-change','neko:desktop-compact-layout-change']) {
            window.addEventListener(name, update, {signal});
        }
        overlay.addEventListener('transitionend', update, {signal});
        overlay.addEventListener('animationend', update, {signal});
        sample();
        return sample;
    }

    // A lesson or the first meeting may speak before any practice step opens,
    // including when the user has kept a separate full chat window.
    const inputAction = 'yui15_input_visible';
    function inputMessage(payload, targetScope) {
        try { bus()?.publish('interpage', {action:inputAction, ...payload}, {targetScope}); }
        catch { /* The next probe can reconnect during a window transition. */ }
    }
    // Only the active host may hand its own layout back. A parked, hidden or
    // minimized composer is never opened here. Give a native reopen a short
    // grace period after the lesson's visibility watch has ended.
    let returnEffect, placedBar;
    function fadeBack(w, ms, placementId) {
        const shell = byId('react-chat-window-shell');
        const motion = window.matchMedia?.('(prefers-reduced-motion: reduce)');
        const snapshot = window.nekoChatSurfaceProtocol?.getLatestSnapshot?.();
        if (!shell?.animate || motion?.matches || snapshot?.hostDragActive ||
            window.__nekoDesktopCompactLayout?.dragging || shell.classList.contains('is-dragging') ||
            shell.dataset.yui15Dock === 'moved' || document.body.classList.contains('react-chat-window-resizing')) return;
        const shown = composerHere();
        const move = placedBar?.();
        if (move && (move.id !== placementId || move.sender !== w.owner)) return;
        if (shown && !move?.restore) return;
        if (!shown && move?.restore) move.restore();

        returnEffect?.abort();
        const life = returnEffect = new AbortController(), {signal} = life;
        const owner = uid();
        let animation, timer, started = false;
        function stop() { life.abort(); }
        function clear() {
            if (!animation) return;
            animation.onfinish = animation.oncancel = null;
            animation.cancel();
            animation = null;
        }
        function valid() {
            return !signal.aborted && !motion?.matches && owner === uid() && shell.isConnected &&
                !window.nekoWindowRole?.leaving && !window.appState?.isSwitchingCatgirl;
        }
        signal.addEventListener('abort', () => {
            if (returnEffect === life) returnEffect = null;
            clearTimeout(timer);
            clear();
        }, {once:true});
        for (const event of ['pagehide','neko-character-switch-settled','neko:theater-before-draft',
            'neko:compact-surface-drag-grab','neko:compact-surface-resize-request',
            'neko:tutorial-skipped','neko:tutorial-ended-without-completion']) {
            window.addEventListener(event, stop, {signal});
        }
        for (const event of ['input','keydown','pointerdown','wheel']) {
            shell.addEventListener(event, stop, {capture:true,passive:true,signal});
        }
        for (const name of ['neko:compact-surface-layout-change','neko:desktop-compact-layout-change']) {
            window.addEventListener(name, e => { if (e.detail?.dragging) stop(); }, {signal});
        }
        motion?.addEventListener?.('change', stop, {signal});
        window.addEventListener('chat-avatar-display-updated', () => { if (owner !== uid()) stop(); }, {signal});
        timer = setTimeout(stop, ms + (shown ? 180 : 1500));
        // WAAPI leaves authored opacity, transforms and pointer targets alone.
        // Hide the anchor swap for one layout pass without holding up cleanup.
        function animate(out) {
            if (!valid()) return stop();
            try {
                clear();
                const hidden = {opacity:0};
                animation = shell.animate(out ? [{},hidden] : [hidden,{}], {
                    duration: Math.min(240, ms * (out ? .35 : .43)),
                    easing: out ? 'ease-in' : 'ease-out', fill: out ? 'forwards' : 'backwards',
                    delay: out || !shown ? 0 : 24
                });
                animation.oncancel = stop;
                animation.onfinish = out ? () => {
                    if (!valid() || !move.restore()) return stop();
                    animate(false);
                } : stop;
            } catch (_) { stop(); }
        }
        if (shown && !desktop() && shell.dataset.chatSurfaceMode === 'compact' &&
            !document.querySelector('body > [data-compact-choice-placement]')) {
            // The Web bar lives in this viewport. Return its native anchor in
            // the same task, then animate only the transient visual difference.
            const from = shell.getBoundingClientRect();
            if (!move.restore() || !valid()) return stop();
            const to = shell.getBoundingClientRect();
            const dx = from.left - to.left, dy = from.top - to.top;
            if (!to.width || !to.height || Math.hypot(dx,dy) < 1) return stop();
            try {
                animation = shell.animate([{translate:dx + 'px ' + dy + 'px'}, {}], {
                    duration:ms, easing:'cubic-bezier(.45,0,.35,1)', composite:'add'
                });
                animation.onfinish = animation.oncancel = stop;
            } catch (_) { stop(); }
        } else if (shown) animate(true);
        else observeInput(signal, visible => {
            if (!visible || started) return;
            started = true;
            animate(false);
        });
    }
    function returning(durationMs = 560) {
        const w = inputWatch;
        if (!w || w.signal.aborted || w.returned || !(durationMs > 0 && Number.isFinite(durationMs)) ||
            window.matchMedia?.('(prefers-reduced-motion: reduce)')?.matches) return;
        w.returned = true;
        const ms = Math.min(durationMs, 1000);
        const placementId = placedBar?.()?.id;
        if (!desktop()) return fadeBack(w, ms, placementId);
        if (w.uid && w.uid === uid()) inputMessage({
            watch:w.watch, uid:w.uid, returnMs:ms, placementId
        }, 'chat');
    }

    let visibleInput = false, inputWatch;
    function inputVisible() {
        return desktop() ? visibleInput && inputWatch?.uid === uid() : composerHere();
    }
    function visibility(value) {
        if (value === visibleInput) return;
        visibleInput = value;
        window.dispatchEvent(new Event('yui15-chat-geometry'));
    }
    function stopInput() {
        inputWatch?.abort();
        inputWatch = null;
        visibility(false);
    }
    function startInput(signal) {
        returnEffect?.abort();
        stopInput();
        if (signal?.aborted) return;
        const w = inputWatch = new AbortController();
        signal?.addEventListener('abort', () => { if (w === inputWatch) stopInput(); }, {once:true});
        if (!desktop()) return observeInput(w.signal, visibility);
        const watch = id(), shown = new Map();
        w.watch = watch;
        const start = Date.now();
        let timer, unsubscribe, connected = false;
        function accept({payload:p, senderRole:role, senderId}) {
            if (w !== inputWatch || p?.action !== inputAction || p.watch !== watch || p.uid !== w.uid ||
                p.uid !== uid() || !sender(senderId) || !['compact-chat','full-chat'].includes(role) ||
                typeof p.visible !== 'boolean') return;
            if (!connected) {
                connected = true;
                clearTimeout(timer);
                timer = setTimeout(probe, heartbeatMs);
            }
            if (p.visible) shown.set(role, {senderId, at:Date.now()});
            else if (shown.get(role)?.senderId === senderId) shown.delete(role);
            visibility(shown.size > 0);
        }
        function probe() {
            clearTimeout(timer);
            if (w.signal.aborted) return;
            if (w.uid && w.uid !== uid()) return stopInput();
            if (!unsubscribe && token(uid()) && bus()?.subscribe) {
                w.uid = uid();
                unsubscribe = bus().subscribe('interpage', accept);
            }
            for (const [role,item] of shown) {
                if (Date.now() - item.at >= heartbeatMs * 2) shown.delete(role);
            }
            visibility(shown.size > 0);
            timer = setTimeout(probe, connected || Date.now() - start > 2000 ? heartbeatMs : 180);
            if (unsubscribe) inputMessage({watch,uid:w.uid}, 'chat');
        }
        w.probe = probe;
        w.signal.addEventListener('abort', () => {
            clearTimeout(timer);
            unsubscribe?.();
            if (w.uid) inputMessage({watch,uid:w.uid,stop:true}, 'chat');
        }, {once:true});
        probe();
    }
    function serveInput(p, owner) {
        if (!token(p.watch) || !token(p.uid) || p.uid !== uid()) return;
        if (p.returnMs !== undefined) {
            const w = inputWatch;
            if (!w || w.owner !== owner || w.watch !== p.watch || w.uid !== p.uid || w.returned || p.stop ||
                !Number.isFinite(p.returnMs) || p.returnMs <= 0 || p.returnMs > 1000) return;
            w.returned = true;
            fadeBack(w, p.returnMs, p.placementId);
            return;
        }
        if (inputWatch?.owner === owner && inputWatch.watch === p.watch) {
            if (p.stop) return stopInput();
            inputWatch.sample?.(true);
        } else {
            if (p.stop) return;
            returnEffect?.abort();
            stopInput();
            const w = inputWatch = new AbortController();
            Object.assign(w, {owner, watch:p.watch, uid:p.uid});
            const send = visible => inputMessage({watch:w.watch,uid:w.uid,visible}, 'pet');
            w.sample = observeInput(w.signal, value => send(w.uid === uid() && value));
            w.signal.addEventListener('abort', () => {
                clearTimeout(w.timer);
                send(false);
            }, {once:true});
        }
        clearTimeout(inputWatch.timer);
        inputWatch.timer = setTimeout(stopInput, expiryMs);
    }
    function obstacles() {
        if (!desktop()) return boxes().map(([left,top,right,bottom]) => ({left,top,right,bottom}));
        const now = Date.now();
        if (idleBox && (idleBox.uid !== uid() || now - idleBox.time > 10000)) idleBox = null;
        const active = remote?.uid && remote.uid === uid() && now - remote.lastAlive <= expiryMs;
        const rects = (active && remote.rects) || idleBox?.rects;
        if (!rects?.length) return [];
        // A cropped pet's viewport origin can differ from the native window.
        const crop = window.__nekoNiriPetPhysicalCrop?.getState?.();
        const virtual = crop?.enabled && crop.virtualBounds;
        const offset = crop?.enabled || crop?.active;
        const origin = petOrigin && petOrigin.sx === window.screenX && petOrigin.sy === window.screenY ? petOrigin : null;
        const x = virtual?.x ?? origin?.x ?? window.screenX - (offset && crop.offsetX || 0);
        const y = virtual?.y ?? origin?.y ?? window.screenY - (offset && crop.offsetY || 0);
        return rects.map(([l,t,r,b]) => ({left:l-x,top:t-y,right:r-x,bottom:b-y}));
    }

    function relay(r, action, extra = {}) {
        const bridge = window.nekoTutorialOverlay;
        if (typeof bridge?.relayToChat !== 'function') return false;
        try {
            bridge.relayToChat({action, tutorialRunId:r.visit, requestId:r.visit, timestamp:Date.now(), ...extra});
            return true;
        } catch { return false; }
    }
    function unlockExpansion(r) {
        if (!r.expansionLocked) return true;
        if (!relay(r, placementAction, {fixed:false, reason:'yui15-expand-ball'})) return false;
        r.expansionLocked = false;
        return true;
    }
    function close(runId) {
        leave(runId);
        const r = remote;
        if (!r || r.runId !== runId) return;
        remote = null;
        clearInterval(r.timer);
        r.abort.abort();
        try { r.unsubscribe?.(); } catch { /* A disposed IPC bus must not prevent native release. */ }
        r.pending?.finish(response(r.pending.step, 'cancelled'));
        if (r.prepared) publish({kind:'close', uid:r.uid, runId, visit:r.visit}, 'chat');
        if (r.native) {
            unlockExpansion(r);
            relay(r, 'yui_guide_restore_compact_chat', {restoreFromPrepareSnapshot:true, wasCollapsed:r.wasCollapsed});
            relay(r, 'yui_guide_tutorial_lifecycle_ended', {reason:'yui15-release'});
            return r.beforePractice;
        }
    }
    function unavailable(r, interrupted = false) {
        if (remote !== r) return;
        if (r.pending) r.pending.finish(response(r.pending.step, 'unavailable'));
        close(r.runId);
        if (interrupted) window.NekoYui15?.cancel?.();
    }
    function addressed(r, kind, fields) {
        return publish({kind, uid:r.uid, runId:r.runId, visit:r.visit, ...fields}, 'chat');
    }
    // A completed step can still display a line. Never reopen it, resolve
    // its action, or read the user's editor to produce that line.
    function paintCue(s, value) {
        if (!s.root.isConnected || s.host !== window.reactChatWindowHost ||
            s.surface !== window.NekoChatWindow?.practice || s.step.stepId !== s.cue.stepId) return false;
        try {
            return s.surface?.setCue?.(s.root, {runId:s.runId, stepId:s.cue.stepId, text:value}) === true;
        } catch { return false; }
    }
    function cue(runId, value) {
        const native = desktop();
        const s = native ? remote : local;
        const line = s?.cue;
        if (!line || s.runId !== runId || s.uid !== uid() || !text(value) || blocked() ||
            native && (!s.receiver || Date.now() - s.lastAlive > expiryMs)) return false;
        if (line.last === value) return true;
        const ok = native ? addressed(s, 'cue', {
            ticket:line.ticket, stepId:line.stepId, seq:++line.seq, text:value
        }) : paintCue(s, value);
        if (ok) line.last = value;
        return ok;
    }
    function receive(r, envelope) {
        const p = envelope?.payload;
        if (remote !== r || envelope?.senderRole !== 'compact-chat' || p?.action !== channel ||
            p.uid !== r.uid || uid() !== r.uid || p.visit !== r.visit || p.runId !== r.runId ||
            !sender(envelope.senderId) || (r.receiver != null ? envelope.senderId !== r.receiver : p.kind !== 'available')) return;
        if (p.kind === 'left') return unavailable(r, true);
        if (p.kind === 'alive') { r.lastAlive = Date.now(); return; }
        if (p.kind === 'geometry') {
            if (token(p.ticket) && p.ticket === r.geometryTicket && Array.isArray(p.rects) &&
                p.rects.length <= maxRects && p.rects.every(validRect)) {
                r.rects = p.rects;
                const key = JSON.stringify(p.rects);
                if (key !== r.geometryKey) {
                    r.geometryKey = key;
                    window.dispatchEvent(new Event('yui15-chat-geometry'));
                }
            }
            return;
        }
        const req = r.pending;
        if (!req || p.ticket !== req.ticket) return;
        const {step, ticket} = req;
        if (p.kind === 'available' && !req.sent) {
            if (r.receiver == null) receivePlacement.prepared();
            r.receiver = envelope.senderId;
            r.geometryTicket = null;
            r.rects = null;
            req.sent = r.sent = true;
            r.lastAlive = Date.now();
            if (!addressed(r, 'open', {ticket, step})) unavailable(r);
            return;
        }
        if (!req.sent) return;
        if (p.kind === 'ready') {
            if (req.ready) return;
            req.ready = true;
            r.cue = {ticket, stepId:step.stepId, seq:0};
            // A temporary compact window may have just taken over from full chat.
            inputWatch?.probe?.();
            r.geometryTicket = ticket;
            r.lastAlive = Date.now();
            return;
        }
        const result = p.result;
        if (p.kind !== 'result' || result?.stepId !== step.stepId ||
            result.runId !== step.runId || result.action !== step.action) return;
        if (result.ok === true && !req.ready) return;
        if (result.ok === true && step.action === 'choice' && !step.choices.some(c => c.id === result.choiceId)) return;
        if (result.reason === 'theater') return unavailable(r, true);
        const reason = step.onlyIfExpanded && result.reason === 'inactive' ? 'inactive' : 'unavailable';
        req.finish(response(step, result.ok === true ? null : reason, result));
    }
    function startVisit(r) {
        const request = r.pending;
        // Read before the native takeover can replace the user's presentation.
        const passive = request.step.onlyIfExpanded;
        const api = window.nekoChatSurfaceProtocol;
        if (!passive && (!api?.dispatchCommand || !window.nekoTutorialOverlay?.relayToChat)) return prepareVisit(r);
        Promise.resolve(api?.dispatchCommand?.({kind:'get-snapshot'})).then(reply => {
            if (remote !== r) return;
            if (request !== r.pending) return startVisit(r);
            const s = reply?.accepted && reply.snapshot;
            const changed = api !== window.nekoChatSurfaceProtocol || uid() !== r.uid || blocked();
            const busy = s?.ownerLease || s?.hostDragActive || s?.suppressions?.length || s?.activeGameRoute?.active;
            if (!passive) {
                if (changed) return unavailable(r);
                const fromBall = !busy && s?.visible === true && s.hostKind === 'pet' &&
                    s.surfaceMode === 'compact' && s.basePresentation === 'minimized' &&
                    s.compactPresentation === 'minimized-self-ball';
                return prepareVisit(r, fromBall);
            }
            if (changed || busy || s?.surfaceMode === 'full' || s?.basePresentation === 'minimized' ||
                s?.compactPresentation?.startsWith('minimized')) {
                request.finish(response(request.step,'inactive'));
                return close(r.runId);
            }
            if (!s?.visible || s.surfaceMode !== 'compact' || s.compactPresentation !== 'expanded' ||
                s.basePresentation !== 'expanded') return unavailable(r);
            prepareVisit(r);
        }).catch(() => unavailable(r));
    }
    function prepareVisit(r, fromBall = false) {
        r.unsubscribe = bus().subscribe('interpage', envelope => receive(r, envelope));
        const prepared = () => {
            r.lastAlive = Date.now();
            r.prepared = true;
            let sequence = 0;
            r.timer = setInterval(() => {
                if (remote !== r) return;
                if (uid() !== r.uid || blocked() || Date.now() - r.lastAlive > expiryMs) return unavailable(r, true);
                if (r.heartbeat) relay(r, 'yui_guide_compact_chat_heartbeat', {sequence:++sequence});
                if (r.sent) addressed(r, 'ping');
            }, heartbeatMs);
        };
        if (!window.nekoTutorialOverlay?.relayToChat) return prepared();
        r.native = true;
        r.beforePractice = window.NekoYui15Cover?.beforePractice?.(r.visit, r.uid, blocked);
        window.addEventListener('neko:yui-guide:compact-chat-ready', ({detail}) => {
            if (remote !== r || detail?.requestId !== r.visit ||
                (detail.tutorialRunId && detail.tutorialRunId !== r.visit)) return;
            if (detail.ready !== true) return unavailable(r, !!r.prepared);
            if (r.prepared) return;
            if (!unlockExpansion(r)) return unavailable(r);
            r.heartbeat = detail.ownerHeartbeat === true;
            r.wasCollapsed = detail.wasCollapsed === true;
            prepared();
        }, {signal:r.abort.signal});
        relay(r, 'yui_guide_tutorial_lifecycle_started', {page:'home', source:'yui15'});
        // Same-window expansion normally saves the ball's bottom edge as
        // the new bar anchor. Protect only that transition. Release on the
        // matching native ready, before React receives an interactive step.
        if (fromBall) {
            r.expansionLocked = true;
            if (!relay(r, placementAction, {fixed:true, reason:'yui15-expand-ball'})) return unavailable(r);
        }
        if (!relay(r, 'yui_guide_prepare_compact_chat', {ownerHeartbeat:true, reason:'yui15'})) unavailable(r);
    }
    function open(value) {
        const step = input(value);
        if (!step) return Promise.resolve(response(value || {}, 'unavailable'));
        if (!desktop()) return play(step);
        if (blocked() || (remote && remote.runId !== step.runId))
            return Promise.resolve(response(step, step.onlyIfExpanded ? 'inactive' : 'unavailable'));
        const r = remote ||= {runId:step.runId, visit:'yui15-' + id(), abort:new AbortController()};
        r.cue = null;
        if (r.pending) r.pending.finish(response(r.pending.step, 'cancelled'));
        return new Promise(resolve => {
            const deadline = Date.now() + 12000;
            let poll;
            const req = r.pending = { step, ticket:id(), finish(result) {
                clearTimeout(poll);
                if (r.pending === req) r.pending = null;
                resolve(result);
            }};
            // A cold /chat can be visible before its role and bus are bound.
            // Poll only the readiness probe. Never replay a step or user input.
            function visit() {
                if (remote !== r || req !== r.pending || req.ready) return;
                if (blocked() || Date.now() >= deadline) return unavailable(r);
                try {
                    if (!r.uid && token(uid()) && bus()?.subscribe) {
                        r.uid = uid();
                        startVisit(r);
                    }
                    if (r.uid && uid() !== r.uid) return unavailable(r, true);
                    if (r.prepared && !req.sent) addressed(r, 'probe', {ticket:req.ticket});
                } catch { return unavailable(r); }
                if (remote === r && r.pending === req && !req.ready) poll = setTimeout(visit, 180);
            }
            visit();
        });
    }
    function listen() {
        const full = location.pathname === '/chat_full';
        if (!desktop() || document.body.dataset.chatHostKind !== (full ? 'full' : 'compact')) return;
        let disposed = false, offer, retry, unsubscribe;
        window.addEventListener('pagehide', () => {
            disposed = true;
            clearTimeout(retry);
            if (typeof unsubscribe === 'function') unsubscribe();
        }, {once:true});
        const until = Date.now() + expiryMs;
        function attach() {
            if (disposed) return;
            if (bus()?.subscribe) unsubscribe = bus().subscribe('interpage', receiveStep);
            else if (Date.now() < until) retry = setTimeout(attach, 180);
        }
        attach();
        function receiveStep(envelope) {
            if (disposed) return;
            const p = envelope?.payload;
            if (envelope?.senderRole !== 'pet' || !sender(envelope.senderId)) return;
            if ((p?.action === inputAction && !p.stop) ||
                (p?.action === 'yui15_after_chat' && p.kind === 'probe')) prepareAfterBridge();
            if (p?.action === inputAction) return serveInput(p, envelope.senderId);
            if (full) return;
            if (p?.action === placementAction) return receivePlacement?.(envelope);
            if (p?.action !== channel || !token(p.uid) || p.uid !== uid() || !token(p.visit) || !token(p.runId)) return;
            const matches = record => record?.runId === p.runId && record.uid === p.uid &&
                record.visit === p.visit && record.owner === envelope.senderId;
            const owned = matches(local);
            const send = (kind, result) => publish({kind, result, ticket:p.ticket, uid:p.uid, visit:p.visit, runId:p.runId}, 'pet');
            if (p.kind === 'close') {
                if (matches(offer)) {
                    retire(p.visit);
                    offer = null;
                }
                if (owned) leave(p.runId);
                return;
            }
            if (p.kind === 'ping') {
                if (!owned) return send('left');
                local.lastPing = Date.now();
                local.measure?.();
                return send('alive');
            }
            if (p.kind === 'cue') {
                const line = owned && local.cue;
                if (!line || p.ticket !== line.ticket || p.stepId !== line.stepId || blocked() ||
                    !text(p.text) || !Number.isSafeInteger(p.seq) || p.seq <= line.seq ||
                    Date.now() - local.lastPing > expiryMs) return;
                line.seq = p.seq;
                paintCue(local, p.text);
                return;
            }
            if (finished.has(p.visit) || local && !owned || !token(p.ticket) || local?.accepted?.has(p.ticket)) return;
            if (offer && Date.now() - offer.at > expiryMs) offer = null;
            if (offer?.visit === p.visit && !matches(offer)) return;
            if (p.kind === 'probe') {
                if (!blocked() && window.reactChatWindowHost?.openWindow) {
                    offer = {ticket:p.ticket, visit:p.visit, owner:envelope.senderId, uid:p.uid, runId:p.runId, at:Date.now()};
                    send('available');
                }
                return;
            }
            const step = input(p.step);
            if (p.kind !== 'open' || !step || p.runId !== step.runId || !matches(offer) || offer.ticket !== p.ticket) return;
            offer = null;
            const job = play(step, () => {
                send('ready');
                if (local?.step === step) observeBoxes(local, p.ticket);
            }, p.ticket);
            if (local?.runId === p.runId) {
                const s = local;
                (s.accepted ||= new Set()).add(p.ticket);
                if (!s.visit) {
                    s.visit = p.visit;
                    s.owner = envelope.senderId;
                    s.lastPing = Date.now();
                    const timer = setInterval(() => {
                        if (local === s && Date.now() - s.lastPing > expiryMs) leave(s.runId);
                    }, heartbeatMs);
                    s.abort.signal.addEventListener('abort', () => clearInterval(timer), {once:true});
                }
            }
            job.then(result => send('result', result));
        }
    }
    window.addEventListener('neko:theater-before-draft', () => {
        // The host reads the restored DOM in the same task. Do not hide the
        // chat window while the real theater is taking ownership.
        if (local) leave(local.runId, true);
        if (window.NekoYui15?.day !== 15) window.NekoYui15?.cancel?.();
    });
    window.addEventListener('chat-avatar-display-updated', () => {
        if (inputWatch?.uid && inputWatch.uid !== uid()) stopInput();
        if (local?.uid && local.uid !== uid()) leave(local.runId);
        if (remote?.uid && remote.uid !== uid()) unavailable(remote, true);
    });
    for (const name of ['pagehide','neko:tutorial-completed','neko:tutorial-skipped','neko:tutorial-ended-without-completion']) {
        window.addEventListener(name, () => {
            if (name === 'pagehide' && local?.visit) {
                publish({kind:'left', uid:local.uid, runId:local.runId, visit:local.visit}, 'pet');
            }
            if (name === 'pagehide' || location.pathname === '/') stopInput();
            if (local) leave(local.runId);
            if (remote) close(remote.runId);
        });
    }
    if (location.pathname === '/chat_full') {
        window.addEventListener('pageshow', e => { if (e.persisted) listen(); });
        listen();
        return;
    }
    if (location.pathname === '/') {
        trackOrigin();
        for (const event of ['neko:tutorial-started','neko:yui15-finale-started']) {
            window.addEventListener(event, e => { if (e.detail?.yui15) startInput(); });
        }
        window.addEventListener('neko:yui15-seat-start', e => startInput(e.detail?.signal));
        window.addEventListener('neko:idle-chat-compact-surface-state', idleLayout);
        window.addEventListener('neko:idle-chat-minimized-state', e => { if (e.detail?.minimized) idleLayout(e); });
        window.addEventListener('pagehide', () => { idleBox = null; });
        window.NekoYui15Chat = Object.freeze({open,close,cue,obstacles,inputVisible,returning,place:target => receivePlacement(target)});
    }
    const placementAction = 'yui_guide_set_compact_chat_fixed_layout';
    const receivePlacement = installPlacement();
    if (location.pathname === '/chat') {
        window.addEventListener('pageshow', e => { if (e.persisted) listen(); });
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded',listen,{once:true});
        else listen();
    }

    // Move only the chat bar. Keep the avatar controls and saved chat geometry intact.
    function installPlacement() {
        const reason = 'yui15-clearance', chair = 'yui15-sofa';
        const host = () => window.reactChatWindowHost;
        const style = css => {
            const sheet = document.createElement('style');
            sheet.textContent = css;
            document.head.append(sheet);
            return () => sheet.remove();
        };

        const directed = 'yui15-position';
        const point = p => [p?.x,p?.y].every(n => Number.isFinite(n) && n >= 0 && n <= 1);

        // Retain the real native anchor. The driver measures interactive DOM
        // children for its input regions, independently of the shell position.
        // A scene may place the bar even when the user has a saved anchor.
        function frameBar(target, onDrag) {
            const ctrl = new AbortController();
            const {signal} = ctrl;
            const sheet = document.createElement('style');
            const native = desktop();
            let frame;
            document.head.append(sheet);
            document.documentElement.setAttribute('data-yui15-placed','');
            function align() {
                if (frame) cancelAnimationFrame(frame);
                frame = null;
                if (signal.aborted || host()?.getChatSurfaceMode?.() !== 'compact') return;
                const shell = document.querySelector('#react-chat-window-root .compact-chat-surface-shell');
                const input = shell?.querySelector('.compact-chat-surface-frame');
                const bar = input?.getBoundingClientRect();
                if (!bar?.width || !bar.height) return;
                const r = shell.getBoundingClientRect();
                const layout = native && window.__nekoDesktopCompactLayout;
                const geometry = native && window.nekoChatSurfaceProtocol?.getGeometry?.();
                const area = layout?.workArea, viewport = layout?.windowBounds;
                if (native && (!area || !viewport)) return;
                const zoom = geometry?.zoomFactor;
                const scale = Number.isFinite(zoom) && zoom > 0 ? zoom : 1;
                const room = native ? [area.x, area.y, area.x + area.width, area.y + area.height]
                    : [0, 0, innerWidth, innerHeight];
                const intersect = (a,b) => [Math.max(a[0],b[0]), Math.max(a[1],b[1]),
                    Math.min(a[2],b[2]), Math.min(a[3],b[3])];
                const pet = native && target.viewport;
                let overlap = pet && intersect(room, pet);
                // A full-view WebContentsView has a fixed page. Its frame
                // follows measured content, so never clamp to that frame or
                // to the initial size of a resizable standalone chat.
                const page = geometry?.fullView === true && geometry.bounds;
                if (page && overlap) {
                    const bounds = [page.x, page.y, page.x + page.width, page.y + page.height];
                    if (validRect(bounds)) overlap = intersect(overlap, bounds);
                }
                // Only aim inside the pet when the entire bar and both
                // resize handles can fit on the chat's current display.
                const fits = overlap && overlap[2] - overlap[0] >= (r.width + 24) * scale &&
                    overlap[3] - overlap[1] >= (r.height + 24) * scale;
                const limits = fits ? overlap : room, stage = fits ? pet : room;
                function axis(i, ratio, size, center, origin) {
                    const aim = stage[i] + (stage[i+2] - stage[i]) * ratio - center * scale;
                    const edge = Math.max(limits[i] + 12 * scale, Math.min(aim, limits[i+2] - (size + 12) * scale));
                    return Math.round((edge - origin) / scale);
                }
                // The frame sits below the shell's grab strip. Offset metrics
                // ignore our own CSS translation and cannot feed back into it.
                const midY = fits && input.offsetParent === shell && input.offsetHeight
                    ? input.offsetTop + input.offsetHeight / 2 : r.height / 2;
                const x = axis(0, target.x, r.width, r.width / 2, native ? viewport.x : 0);
                const reserve = fits && page && shell.dataset.compactToolLayerOpen === 'true'
                    ? parseFloat(document.documentElement.style.getPropertyValue('--compact-tool-hang-below-reserve')) : 0;
                const below = Number.isFinite(reserve) && reserve > 0 ? reserve : 0;
                const y = axis(1, target.y, r.height + below, midY, native ? viewport.y : 0);
                if (![x,y].every(Number.isFinite)) return;
                const left = '--compact-surface-left:' + x + 'px !important;';
                const top = '--compact-surface-top:' + y + 'px !important;';
                // Native restore can rebase the shell and swap the capsule
                // width twice before the next animation frame. Use its live
                // variables so the first painted input is already centered.
                const dx = fits ? 'calc(' + (x + r.width / 2) + 'px - var(--desktop-compact-surface-left,' +
                    r.left + 'px) - var(--compact-surface-active-width,' + r.width + 'px) / 2)' : (x-r.left) + 'px';
                const css = (native
                    ? '.compact-chat-surface-shell > * {translate:' + dx + ' ' + (y-r.top) + 'px !important}' +
                      '[data-compact-geometry-item="history"],[data-compact-geometry-item="historyHandle"] {' +
                      '--desktop-compact-surface-left:' + x + 'px !important;--desktop-compact-surface-top:' + y + 'px !important}'
                    : 'body,#react-chat-window-shell[data-chat-surface-mode="compact"] {' + left + top + '}') +
                    'body > [data-compact-choice-placement] {' +
                    '--compact-choice-surface-left:' + x + 'px !important;' +
                    '--compact-choice-surface-top:' + y + 'px !important;' +
                    '--compact-choice-surface-height:' + r.height + 'px !important}';
                if (sheet.textContent === css) return;
                sheet.textContent = css;
                window.dispatchEvent(new Event('resize'));
            }
            function schedule() {
                if (!frame && !signal.aborted) frame = requestAnimationFrame(align);
            }
            function dispose() {
                if (signal.aborted) return;
                ctrl.abort();
                if (frame) cancelAnimationFrame(frame);
                sheet.remove();
                document.documentElement.removeAttribute('data-yui15-placed');
                window.dispatchEvent(new Event('resize'));
            }
            function manual(e) {
                if (e.detail?.dragging || e.type === 'neko:compact-surface-drag-grab') {
                    onDrag();
                    dispose();
                }
            }
            for (const name of ['resize','react-chat-window:opened','neko:desktop-compact-layout-change',
                'neko:compact-interaction-geometry-change','neko:compact-surface-height-change']) {
                window.addEventListener(name, schedule, {signal});
            }
            for (const name of ['neko:compact-surface-drag-grab','neko:compact-surface-layout-change',
                'neko:desktop-compact-layout-change']) window.addEventListener(name, manual, {signal});
            window.addEventListener('neko:compact-surface-resize-request', e => {
                if (e.detail?.phase === 'end') { onDrag(); dispose(); }
            }, {signal,capture:true});
            align();
            return { dispose, move(next) { target = next; align(); } };
        }

        // The desktop preload and the Web host keep independent anchors.
        // Leave a user's position in charge, even during the first frame.
        function userPlaced() {
            const key = desktop() ? 'neko.reactChatWindow.desktopCompactSurfacePosition'
                : 'neko.reactChatWindow.compactSurfacePosition';
            try { return !!localStorage.getItem(key); }
            catch { return true; }
        }
        if (location.pathname === '/chat') {
            if (document.body.dataset.chatHostKind !== 'compact' ||
                !document.body.classList.contains('neko-electron-runtime')) return;

            const layout = () => window.__nekoDesktopCompactLayout;
            const changed = 'neko:desktop-compact-layout-change';
            let owner, removeHint, pendingLeft;
            function place(left) {
                removeHint?.();
                const bounds = layout()?.windowBounds;
                if (!Number.isFinite(bounds?.x) || !Number.isFinite(left)) return;
                // Let the native driver measure the requested screen coordinate
                // once. It computes the real window, choice portal and hit regions.
                const clear = style('#react-chat-window-root * {--desktop-compact-surface-left:' +
                    Math.round(left - bounds.x) + 'px !important}');
                function measured(e) {
                    if (Math.abs(e.detail?.surfaceScreenRect?.left - left) < 2) release();
                }
                function release() {
                    clearTimeout(timer);
                    clear();
                    window.removeEventListener(changed, measured);
                    removeHint = null;
                    pendingLeft = null;
                }
                const timer = setTimeout(release, 800);
                pendingLeft = left;
                removeHint = release;
                window.addEventListener(changed, measured);
                window.dispatchEvent(new Event('resize'));
            }
            function restore(origin, left = origin.left) {
                const next = layout();
                if (uid() !== origin.uid || userPlaced() || next?.dragging ||
                    next?.workArea?.x !== origin.x || next.workArea.width !== origin.width ||
                    host()?.getChatSurfaceMode?.() !== 'compact') return;
                if (next.surfaceScreenRect?.left !== left) place(left);
            }
            function position() {
                if (!owner || owner.directed || owner.origin || host()?.getChatSurfaceMode?.() !== 'compact') return;
                const l = layout(), bar = l?.surfaceScreenRect, area = l?.workArea;
                if (!bar || !area || l.dragging || userPlaced()) return;
                const left = area.x + Math.min(72, Math.round(area.width * .06));
                if (![bar.left, bar.width, area.x, area.width].every(Number.isFinite) ||
                    bar.width <= 0 || area.width <= 0 ||
                    (owner.seat ? bar.left + bar.width <= area.x + area.width * .43
                        : bar.left + bar.width / 2 <= area.x + area.width / 2) ||
                    left + bar.width > area.x + area.width / 2) return;
                owner.origin = {uid:uid(), left:pendingLeft ?? bar.left, x:area.x, width:area.width};
                owner.left = left;
                place(left);
            }
            function stop() {
                const origin = owner?.origin, framing = owner?.framing;
                owner = null;
                framing?.dispose();
                removeHint?.();
                if (origin) restore(origin);
            }
            placedBar = () => {
                const s = owner;
                if (!s || s.manual || !s.framing && !s.origin) return;
                return {id:s.id, sender:s.sender, restore() {
                    if (owner !== s || s.manual) return false;
                    stop();
                    return true;
                }};
            };
            // A native temporary close can discard an unsaved measured anchor
            // and rebuild the bar under the avatar. Keep this coordinate local.
            let covered;
            function cover(sender, p) {
                if (!token(p.uid) || p.uid !== uid() || !token(p.tutorialRunId)) return;
                if (p.fixed === true) {
                    if (covered && (covered.id === p.tutorialRunId || covered.sender !== sender)) return;
                    const l = layout(), area = l?.workArea;
                    const left = pendingLeft ?? l?.surfaceScreenRect?.left;
                    if (!area || !Number.isFinite(left) || l.dragging || userPlaced() ||
                        host()?.getChatSurfaceMode?.() !== 'compact') return;
                    // A lesson may already have moved the bar. Its temporary
                    // left edge must never become the user's restore point.
                    const origin = owner?.origin || {uid:p.uid, left, x:area.x, width:area.width};
                    covered = {sender, uid:p.uid, id:p.tutorialRunId, origin, owner:owner?.origin ? owner : null};
                } else if (p.fixed === false && covered?.sender === sender &&
                    covered.uid === p.uid && covered.id === p.tutorialRunId) {
                    const saved = covered;
                    covered = null;
                    if (p.restore !== true) return;
                    if (owner?.origin) {
                        // The meeting can start before the tray's reopen reply.
                        // Only a new owner needs to inherit the earlier origin.
                        if (owner !== saved.owner) owner.origin = saved.origin;
                        restore(owner.origin, owner.left);
                    } else restore(saved.origin);
                }
            }
            function receive({senderId, payload: p}) {
                if (p.reason === 'yui15-cover') return cover(senderId, p);
                if (![reason,chair,directed].includes(p.reason) || !token(p.tutorialRunId)) return;
                if (owner && (owner.sender !== senderId || owner.id !== p.tutorialRunId)) return;
                if (p.reason === directed) {
                    if (p.fixed === false && owner?.directed) return stop();
                    if (p.fixed !== true || !point(p.center) || !token(p.uid) || p.uid !== uid()) return;
                    const s = owner ||= {sender:senderId, id:p.tutorialRunId, directed:true};
                    if (s.manual || !s.directed) return;
                    const target = {x:p.center.x, y:p.center.y, viewport:validRect(p.viewport) ? p.viewport : null};
                    if (s.framing) s.framing.move(target);
                    else s.framing = frameBar(target, () => { s.manual = true; });
                    return;
                }
                if (p.fixed === true) {
                    owner ||= {sender:senderId, id:p.tutorialRunId, seat:p.reason === chair};
                    position();
                } else if (p.fixed === false && owner) stop();
            }
            for (const type of ['pagehide','neko:theater-before-draft','neko-character-switch-settled']) {
                window.addEventListener(type, () => { covered = null; });
            }
            window.addEventListener(changed, position);
            window.addEventListener('react-chat-window:opened', position);
            window.addEventListener('pagehide', stop);
            window.addEventListener('neko:theater-before-draft', stop);
            window.addEventListener('neko-character-switch-settled', stop);
            return receive;
        }

        // The native fixed-layout relay also locks pointer events in the input
        // shell. Use the app's existing interpage route so typing stays available.
        let current, generation = 0;
        function sendScene(session, center, force = false) {
            try {
                const viewport = center && petOrigin?.sx === window.screenX && petOrigin?.sy === window.screenY
                    ? petOrigin?.viewport : null;
                const actor = uid();
                const key = JSON.stringify([actor, center, viewport]);
                if (!force && center && session.lastPlacement === key) return true;
                const sent = !!window.nekoCrossWindowBus?.publish('interpage', {
                    action:placementAction, reason:directed, tutorialRunId:session.id, uid:actor,
                    fixed:!!center, center, ...(viewport ? {viewport} : {}), timestamp:Date.now()
                }, {targetScope:'chat'})?.ok;
                session.lastPlacement = sent && center ? key : null;
                return sent;
            } catch { return false; }
        }
        function place(center) {
            if (center !== null && !point(center)) return false;
            if (!current && center === null) return true;
            const s = current ||= {id:id(), primed:true};
            if (s.manual && center) return false;
            s.directed = true;
            if (!center || !s.center) {
                s.restore?.();
                s.restore = s.framing = s.center = null;
            }
            if (!center) return true;
            s.center = {x:center.x,y:center.y};
            if (desktop()) {
                s.restore = () => sendScene(s, null);
                sendScene(s, s.center);
            } else if (s.framing) {
                s.framing.move(s.center);
            } else {
                s.framing = frameBar(s.center, () => { s.manual = true; });
                s.restore = s.framing.dispose;
            }
            return true;
        }
        // A newly created /chat can still lack its identity at native ready.
        // Send the current centre again only on the first matching offer.
        place.refresh = (force = false) => {
            if (!inputWatch?.returned && current?.center && !current.manual) sendScene(current, current.center, force);
        };
        place.prepared = () => place.refresh(true);
        function check() {
            if (!current || current.restore || current.directed) return;
            const actor = window.live2dManager?.getModelScreenBounds?.();
            if (!actor || actor.centerX < innerWidth / 2 || innerWidth < 960) return;
            const rects = obstacles();
            // The first meeting uses the middle of the desk for the
            // empty cushion. The first-run centred bar would hide the pillow.
            if (!rects.some(r => r.bottom > actor.top && r.top < actor.bottom &&
                (current.seat ? r.right > innerWidth * .43 : (r.left + r.right) / 2 > innerWidth / 2 &&
                    r.right > actor.left && r.left < actor.right))) return;
            if (desktop()) {
                const tutorialRunId = current.id, purpose = current.seat ? chair : reason;
                function relay(fixed) {
                    try {
                        return window.nekoCrossWindowBus?.publish('interpage',
                            {action:placementAction, reason:purpose, tutorialRunId, fixed, timestamp:Date.now()}, {targetScope:'chat'});
                    } catch { return null; }
                }
                if (relay(true)?.ok) current.restore = () => relay(false);
            } else if (host()?.getChatSurfaceMode?.() === 'compact' && !userPlaced()) {
                // Resize reads its persistent anchor from documentElement.
                // Scope the visual offset to the body and the two portals.
                current.restore = style(
                    'body, #react-chat-window-shell[data-chat-surface-mode="compact"] {' +
                    '--compact-surface-left:clamp(24px,6vw,72px) !important}' +
                    'body > [data-compact-choice-placement] {--compact-choice-surface-left:clamp(24px,6vw,72px) !important}');
            }
        }
        // While the camera is active, leave room for the toolbar. When it
        // releases for wheel zoom or dragging, the model returns to the side
        // it occupied before the first shot. Leave that side clear instead.
        function fullPanel() {
            const shell = byId('react-chat-window-shell');
            if (desktop() || !shell || shell.classList.contains('is-dragging') ||
                document.body.classList.contains('react-chat-window-resizing')) return;
            // A press alone must not undock the window. The Web host hands
            // position to the user on a drag and size on an actual resize.
            shell.dataset.yui15Dock = 'fixed';
            const full = '#react-chat-window-shell[data-chat-surface-mode="full"]' +
                ':not(.is-minimized):not(.is-collapsing):not(.is-expanding)';
            const panel = full + '[data-yui15-dock="fixed"]';
            const homeX = window.live2dManager?.getModelScreenBounds?.()?.centerX;
            const homeRight = Number.isFinite(homeX) ? homeX >= innerWidth / 2 :
                byId('live2d-floating-buttons')?.dataset.nkSide !== 'right';
            const left = '{left:16px !important;right:auto !important}';
            const right = '{left:auto !important;right:16px !important}';
            const size = 'max-width:clamp(268px,32vw,430px) !important;max-height:calc(100vh - 88px) !important';
            const clear = style(panel + '{inset:72px 16px auto auto !important;transform:none !important;' + size + '}' +
                'body:has(#live2d-floating-buttons[data-nk-side="right"]) ' + panel + left +
                'body:has(#yui15-guide:not([data-frame])) ' + panel + (homeRight ? left : right) +
                full + '[data-yui15-dock="moved"]{' + size + '}');
            return () => {
                const moved = shell.dataset.yui15Dock === 'moved';
                delete shell.dataset.yui15Dock;
                clear();
                if (moved && shell.matches(full)) host()?.ensureChatSurfaceVisible?.();
            };
        }
        function stop() {
            const session = current;
            current = null;
            session?.releasePanel?.();
            session?.restore?.();
        }
        placedBar = () => {
            const s = current;
            if (!s || s.manual) return;
            if (desktop()) return {id:s.id};
            const mode = host()?.getChatSurfaceMode?.();
            if (mode === 'compact' ? !s.restore : mode !== 'full' || !s.releasePanel) return;
            return {id:s.id, restore() {
                if (current !== s || s.manual) return false;
                stop();
                return true;
            }};
        };
        function start(signal) {
            if (signal?.aborted) return;
            if (!current?.primed) stop();
            const session = current ||= {id: 'yui15-placement-' + Date.now() + '-' + (++generation)};
            session.primed = false;
            session.seat = !!signal;
            session.releasePanel = fullPanel();
            signal?.addEventListener('abort', () => { if (session === current) stop(); }, {once:true});
            check();
        }
        if (!desktop()) {
            // Drag coordinates are supplied by the user. A width-only resize
            // keeps the host's original edge until the gesture has finished.
            window.addEventListener('neko:compact-surface-layout-change', e => {
                if (!current?.directed && e.detail?.dragging) stop();
            });
            window.addEventListener('neko:compact-surface-resize-request', e => {
                if (!current?.directed && e.detail?.phase === 'end') stop();
            }, true);
        }
        window.addEventListener('neko:tutorial-started', e => { if (e.detail?.yui15) start(); });
        window.addEventListener('neko:yui15-seat-start', e => start(e.detail?.signal));
        for (const name of ['pagehide','neko:theater-before-draft','neko-character-switch-settled','neko:tutorial-completed',
            'neko:tutorial-skipped','neko:tutorial-ended-without-completion']) window.addEventListener(name, stop);
        for (const name of ['yui15-chat-geometry','neko:compact-interaction-geometry-change',
            'neko:idle-chat-compact-surface-state']) window.addEventListener(name, check);
        return place;
    }
})();
