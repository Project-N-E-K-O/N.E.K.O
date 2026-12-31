// A user-opened rehearsal in the app shell. The exported file player never
// receives the app ticket, the character identity or a mutation capability.
(() => {
    'use strict';
    if (window !== window.top || !['http:', 'https:'].includes(location.protocol)) return;

    const $ = id => document.getElementById(id);
    const origin = location.origin;
    const episode = 'rain-v1';
    const stagePath = '/static/tutorial/encounter/stage.html';
    const msg = key => window.t?.('tutorialEncounter.' + key);
    const theaterActive = () => window.nekoTheaterRuntime?.isActive?.()
        || window.nekoGalCurtain?.state?.()?.active || window.nekoGalStage?.state?.()?.began;
    const ordinary = () => !window.isInTutorial && !window.isNekoHomeTutorialPending
        && !window.newUserIcebreaker?.getActiveSession?.()
        && !window.nekoTheaterRuntime?.blocksOrdinaryChat?.()
        && !theaterActive()
        && !window.nekoTerminalControl?.isReadonly?.()
        && !window.nekoTerminalControl?.isHandoverPending?.()
        && !window.nekoWindowRole?.leaving && !window.appState?.isSwitchingCatgirl
        && !window.appState?.voiceChatActive && !window.appState?.isRecording;

    function identity() {
        const name = window.appState?.lanlan_name || window.lanlan_config?.lanlan_name;
        const avatar = window.appChatAvatarState?.getIdentity?.();
        const role = window.nekoWindowRole;
        if (!name || (avatar?.name && avatar.name !== name)
            || (role?.pinnedName && (role.pinnedName !== name || !role.pinnedUid))
            || (avatar?.uid && role?.pinnedUid && avatar.uid !== role.pinnedUid)) return null;
        return { name, uid: avatar?.uid || role?.pinnedUid, epoch: avatar?.identityEpoch };
    }

    const chatTimeout = 3000;
    async function openText(stamp = Date.now()) {
        const host = window.reactChatWindowHost;
        const owner = identity();
        const allowed = () => {
            const now = identity();
            return Date.now() - stamp < chatTimeout && ordinary() && !!now
                && now.uid === owner?.uid && now.name === owner?.name && now.epoch === owner?.epoch
                && !$('neko-encounter');
        };
        if (!allowed() || !host?.openWindow) return false;
        const result = await host.openWindow({ source: 'user', requireExpanded: true, desiredCompactState: 'input' });
        // Desktop reports "opened" as soon as the request is delegated. Even
        // after expansion, the compact surface can still be showing its capsule.
        if (result?.opened === false || (await result?.promise)?.accepted === false || !allowed()) return false;
        if (host.getChatSurfaceMode?.() === 'compact') host.setCompactChatState?.('input');
        while (allowed()) {
            const input = $('react-chat-window-root')?.querySelector('textarea.composer-input:enabled:not([readonly])');
            if (input?.getClientRects().length && !input.closest('[hidden],[inert]')) {
                input.focus({ preventScroll: true });
                return document.activeElement === input;
            }
            await new Promise(resolve => setTimeout(resolve, 32));
        }
        return false;
    }

    // The pet owns the WS, but only /chat owns the desktop compact composer.
    // This relay may open that composer. It can never submit a turn or a ticket.
    function listenChat() {
        if (!document.body.classList.contains('neko-electron-runtime')
            || document.body.dataset.chatHostKind !== 'compact') return;
        const bus = window.nekoCrossWindowBus;
        if (!bus?.subscribe) return;
        let last = '';
        bus.subscribe('interpage', async envelope => {
            const p = envelope?.payload;
            if (p?.action !== 'tutorial_encounter_open_chat' || envelope.senderRole !== 'pet'
                || !p.runId || p.runId === last || !p.uid || identity()?.uid !== p.uid) return;
            last = p.runId;
            let opened = false;
            try { opened = await openText(envelope.timestamp); } catch (_) {}
            bus.publish('interpage', { action: 'tutorial_encounter_chat_ready', runId: p.runId, opened },
                { targetScope: 'pet' });
        });
    }
    if (location.pathname === '/chat') {
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', listenChat, { once: true });
        else listenChat();
        return;
    }
    if (location.pathname !== '/') return;

    let current = null, launchCount = 0;
    function snapshot() {
        const person = identity();
        const socket = window.appState?.socket;
        if (!person || !ordinary() || !socket || socket.readyState !== WebSocket.OPEN) return null;
        const control = window.nekoTerminalControl;
        const query = new URLSearchParams(control?.urlQuery?.());
        const tid = query.get('tid'), pid = query.get('pid');
        if (!tid || !pid) return null;
        return { ...person, tid, pid, socket, scope: control.actionScope?.(), attempt: window.appState._switchAttemptCounter };
    }
    function valid(run) {
        return current === run && !run.abort.signal.aborted && sameOwner(run);
    }
    function sameOwner(run) {
        const now = snapshot();
        const was = run.owner;
        return !!now && ['socket', 'name', 'tid', 'pid', 'scope', 'attempt'].every(k => now[k] === was[k])
            && (!was.uid || now.uid === was.uid) && (!run.uid || !now.uid || run.uid === now.uid)
            && (was.epoch == null || now.epoch === was.epoch);
    }
    function muted() {
        const volume = window.appVolume;
        const settings = window.NekoSettingsStore;
        return settings?.get?.('disableTts') === true || ['voice', 'sfx'].some(k => {
            const channel = volume?.[k];
            const key = k === 'voice' ? 'speaker' : 'sfx';
            return channel?.isMuted?.() === true || channel?.get?.() === 0
                || settings?.get?.(key + 'Muted') === true || settings?.get?.(key + 'Volume') === 0;
        });
    }
    function language(requested) {
        const code = requested || window.i18next?.resolvedLanguage || window.i18next?.language || document.documentElement.lang;
        if (/^zh/i.test(code)) return /tw|hk|hant/i.test(code) ? 'zh-TW' : 'zh-CN';
        const base = code.toLowerCase().split('-')[0];
        return ['en','ja','ko','es','pt','ru'].includes(base) ? base : 'zh-CN';
    }
    async function post(run, action, fields) {
        const headers = new Headers(await window.nekoLocalMutationSecurity.getMutationHeaders());
        headers.set('Content-Type', 'application/json');
        if (!headers.get('X-CSRF-Token') || !valid(run)) throw Error('expired');
        const { name, tid, pid } = run.owner;
        const result = await fetch('/api/icebreaker/tutorial-theater/' + action, {
            method: 'POST', credentials: 'same-origin', mode: 'same-origin', redirect: 'error',
            headers, signal: run.abort.signal,
            body: JSON.stringify({ lanlan_name: name, tid, pid, ...fields })
        });
        const data = await result.json();
        if (!valid(run) || !result.ok || data?.ok !== true || data.lanlan_name !== name
            || typeof data.character_uid !== 'string' || !data.character_uid
            || (run.owner.uid && run.owner.uid !== data.character_uid)) throw Error('unavailable');
        return data;
    }

    function openDesktopChat(run) {
        const bus = window.nekoCrossWindowBus;
        if (!bus?.subscribe || !bus.publish) return false;
        return new Promise(resolve => {
            const close = opened => { clearTimeout(timer); off(); resolve(opened); };
            const timer = setTimeout(() => close(false), chatTimeout);
            const off = bus.subscribe('interpage', envelope => {
                const p = envelope?.payload;
                if (envelope.senderRole === 'compact-chat' && p?.action === 'tutorial_encounter_chat_ready'
                    && p.runId === run.id) close(p.opened === true);
            });
            const receipt = bus.publish('interpage', {
                action: 'tutorial_encounter_open_chat', uid: run.uid, runId: run.id
            }, { targetScope: 'chat' });
            if (!receipt?.ok) close(false);
        });
    }

    // Keep the full-screen dialog modal until the ordinary actor has returned.
    // These two renders can be in very different places, so never blend faces.
    function fadeToDesk(dialog, frame, signal) {
        const motion = window.matchMedia?.('(prefers-reduced-motion: no-preference)');
        if (!motion?.matches || document.hidden || !dialog.animate) return;
        const timing = { duration:560, fill:'both' };
        const cut = .52;
        return new Promise(resolve => {
            const animations = [];
            function release() {
                clearTimeout(limit);
                signal.removeEventListener('abort', release);
                motion.removeEventListener?.('change', release);
                for (const animation of animations) {
                    animation.onfinish = animation.oncancel = null;
                    animation.cancel();
                }
                dialog.classList.remove('encounter-returning');
                frame.inert = false;
                resolve();
            }
            // A suspended animation timeline must not strand the native chat.
            const limit = setTimeout(release, timing.duration + 150);
            signal.addEventListener('abort', release, { once:true });
            motion.addEventListener?.('change', release, { once:true });
            try {
                for (const id of ['live2d-container', 'vrm-container', 'mmd-container', 'pngtuber-container']) {
                    const actor = $(id);
                    if (!actor?.getClientRects().length) continue;
                    animations.push(actor.animate([
                        { opacity:0 }, { opacity:0, offset:cut, easing:'cubic-bezier(.12,.65,.3,1)' },
                        { opacity:getComputedStyle(actor).opacity }
                    ], timing));
                }
                frame.inert = true;
                dialog.classList.add('encounter-returning');
                const curtain = dialog.animate([
                    { opacity:1, easing:'cubic-bezier(.4,0,.9,.8)' }, { opacity:0, offset:cut }, { opacity:0 }
                ], timing);
                animations.push(curtain);
                curtain.onfinish = curtain.oncancel = release;
            } catch (_) { release(); }
        });
    }

    function element(tag, cls, text) {
        const node = document.createElement(tag);
        if (cls) node.className = cls;
        if (text) node.textContent = text;
        return node;
    }

    function open() {
        if (window.NekoYui15?.active || window.NekoYui15Schedule?.active) return;
        // Do not pause a live call's vision stream for an unavailable rehearsal.
        const state = window.appState;
        if (state?.voiceChatActive || state?.isRecording || state?.voiceStartPending || window.isMicStarting) {
            window.showStatusToast?.(msg('requiresTextChat'), 3500);
            return;
        }
        launch();
    }

    function playFinale({ signal, lang, runId, muted } = {}) {
        return new Promise(resolve => launch({ signal, lang, runId, muted, resolve }));
    }

    function suppressInterruptions(active) {
        window.dispatchEvent(new CustomEvent('neko:home-tutorial-features-suppressed', {
            detail: { active, source: 'tutorial-encounter' }
        }));
    }

    function launch(finale) {
        if (current || window.isInTutorial || window.isNekoHomeTutorialPending || !window.t
            || (finale && (finale.signal?.aborted || !ordinary()))) {
            finale?.resolve({ status:'cancelled' });
            return;
        }
        const id = finale?.runId || Array.from(crypto.getRandomValues(new Uint8Array(16)),
            byte => byte.toString(16).padStart(2, '0')).join('');
        const run = { id, launch: ++launchCount, abort: new AbortController(), phase: 'intro' };
        const signal = run.abort.signal;
        // A hosted compact view is above even the top-layer DOM dialog.
        window.NekoYui15Cover?.hold(signal);
        const dialog = element('dialog', 'nk dialog-overlay');
        dialog.id = 'neko-encounter';
        dialog.setAttribute('aria-label', msg('entry'));
        const card = element('section', 'nk-popup nk-glass--sky');
        const head = element('header', 'nk-popup__head');
        const title = element('h2','nk-popup__title',msg('entry'));
        head.append(element('i','nk-star nk-star--mark'), title);
        const body = element('div', 'nk-card nk-popup__body');
        const status = element('p', '', msg('intro'));
        status.setAttribute('role','status');
        body.append(status);
        const footer = element('footer','nk-popup__foot');
        const cancel = element('button','nk-btn nk-btn--ghost',msg('cancel'));
        const start = element('button','nk-btn nk-btn--primary',msg('open'));
        const close = element('button','encounter-close','×');
        close.setAttribute('aria-label',msg('cancel'));
        close.hidden = true;
        footer.append(cancel, start);
        card.append(head, body, footer);
        dialog.append(card, close);
        document.body.append(dialog);
        current = run;
        let frame, stageDocument, timer;
        let watched = false, selectorRequested = false;

        // Read only the already accepted document, never a later navigation or reload.
        function stageState() {
            try {
                const child = frame?.contentWindow;
                if (child && child.document === stageDocument && child.location.href === frame.src)
                    return child.candy?.state?.();
            } catch (_) {}
            return null;
        }
        // Only the scheduled finale uses this layout. Its accepted, same-origin
        // frame already sizes a 1600 x 900 stage for the current viewport.
        function presentFinale() {
            const desk = stageDocument.getElementById('desk');
            const caption = stageDocument.getElementById('caption');
            const help = stageDocument.getElementById('help');
            const style = document.querySelector('link[rel="stylesheet"][href*="/static/tutorial/encounter-host.css"]');
            dialog.classList.add('encounter-finale');
            const tools = stageDocument.getElementById('tools');
            if (style && desk) {
                desk.classList.add('encounter-finale');
                stageDocument.head.append(style.cloneNode());
                if (tools) {
                    // Keep the player's own controls and listeners in its document.
                    // Moving them out of the transformed desk avoids double scaling.
                    tools.classList.add('encounter-tools');
                    stageDocument.body.append(tools);
                    const size = new ResizeObserver(() => {
                        tools.style.setProperty('--exit-width', close.offsetWidth + 'px');
                    });
                    size.observe(close, { box:'border-box' });
                    signal.addEventListener('abort', () => size.disconnect(), { once:true });
                }
            }
            // The practice bar fades out after the reply. It is still visible
            // when the next line starts, even though it no longer accepts taps.
            if (desk && caption) {
                const practice = stageDocument.getElementById('iceHost');
                const panel = practice?.querySelector('iframe');
                let local = false;
                function updateInput() {
                    desk.classList.toggle('encounter-input', local || !!window.NekoYui15Chat?.inputVisible?.());
                }
                function checkPractice() {
                    const showing = panel?.style.visibility === 'visible' && Number(practice.style.opacity) > 0;
                    if (showing === local) return;
                    local = showing && !!panel.contentDocument?.querySelector('textarea.composer-input')?.getClientRects().length;
                    updateInput();
                }
                const inputs = new MutationObserver(checkPractice);
                if (practice) inputs.observe(practice, { attributeFilter:['style'], subtree:true });
                signal.addEventListener('abort', () => inputs.disconnect(), { once:true });
                window.addEventListener('yui15-chat-geometry', updateInput, { signal });
                checkPractice();
                updateInput();
            }
            function update(changes) {
                // Match the host's palette without recolouring the play.
                const root = document.documentElement;
                if (tools && (!changes || changes.some(change => change.target === root))) {
                    tools.dataset.theme = root.dataset.theme || 'light';
                    tools.dataset.nkPalette = root.dataset.nkPalette || '';
                }
                const state = stageState();
                if (!state) return;
                const label = state.finishedStory ? msg('cancel') : window.t('tutorial15.skip');
                close.classList.toggle('encounter-skip', !state.finishedStory);
                if (label !== close.textContent) {
                    close.textContent = label;
                    close.setAttribute('aria-label', label);
                }
                if (caption && !caption.hidden) caption.dataset.line = state.id;
            }
            const observer = new MutationObserver(update);
            if (caption) observer.observe(caption, { childList:true, attributeFilter:['hidden'] });
            if (help) observer.observe(help, { attributeFilter:['hidden'] });
            if (tools) observer.observe(document.documentElement, { attributeFilter:['data-theme','data-nk-palette'] });
            signal.addEventListener('abort', () => observer.disconnect(), { once:true });
            update();
        }
        function dispose(outcome, chat = false) {
            if (current !== run) return;
            current = null;
            clearTimeout(timer);
            run.abort.abort();
            finale?.signal?.removeEventListener('abort', interrupt);
            window.removeEventListener('pagehide', interrupt);
            frame?.remove();
            try {
                dialog.close();
                dialog.remove();
            } finally {
                if (!current) suppressInterruptions(false);
                finale?.resolve(chat ? { status:outcome, chat:true } : { status:outcome });
            }
        }
        function interrupt() { dispose('cancelled'); }
        function leave() {
            if (finale && run.phase !== 'failed' && run.owner && !valid(run)) return interrupt();
            if (stageState()?.finishedStory === true) watched = true;
            dispose(watched ? 'completed' : run.phase === 'failed' ? 'cancelled' : 'skipped');
        }
        function failed() {
            if (current !== run || signal.aborted) return;
            if (finale && run.owner && !valid(run)) return interrupt();
            clearTimeout(timer);
            run.abort.abort();
            run.phase = 'failed';
            frame?.remove();
            dialog.classList.remove('playing', 'selector-retry');
            card.hidden = false;
            start.hidden = close.hidden = true;
            title.textContent = msg('entry');
            status.textContent = msg('unavailable');
            cancel.textContent = msg('cancel');
            cancel.onclick = leave;
            cancel.focus();
        }

        // The player has finished line 1512. Use the same selector as the
        // settings arrow. Browsing never toggles invitations or starts a show.
        function showSelector() {
            const s = stageState();
            if (!valid(run)) return interrupt();
            if (!s?.done || s.name !== 'end' || s.finishedStory !== true || s.voice || !['one','two'].includes(s.answer)
                || s.paused || s.continued || s.returning) return;
            watched = selectorRequested = true;
            let opened = false;
            try { opened = window.nekoTheaterMarket?.open?.() === true; } catch (_) {}
            if (opened) {
                backToCurtain();
                return;
            }
            // A browser may require a fresh click after the spoken invitation.
            run.phase = 'selector-retry';
            dialog.classList.add('selector-retry');
            title.textContent = msg('selectorTitle');
            status.textContent = msg('selectorFailed') + ' ' + msg('selectorHint');
            cancel.textContent = msg('selectorBack');
            cancel.onclick = () => {
                backToCurtain();
                frame.focus();
            };
            start.textContent = msg('selectorOpen');
            start.onclick = showSelector;
            start.hidden = card.hidden = false;
            start.focus();
        }
        function backToCurtain() {
            run.phase = 'playing';
            card.hidden = true;
            dialog.classList.remove('selector-retry');
        }
        function timeout(ms) {
            clearTimeout(timer);
            timer = setTimeout(failed, ms);
        }
        function reply(ok) {
            frame.contentWindow?.postMessage({ type:'neko:tutorial-curtain-result', runId:run.id, ok }, origin);
        }
        async function receive(event) {
            if (event.origin !== origin || !frame || event.source !== frame.contentWindow
                || current !== run || event.data?.runId !== run.id) return;
            const { type, choice } = event.data;
            if (type === 'neko:tutorial-leave') { leave(); return; }
            if (run.phase !== 'playing' || event.data.episode !== episode) return;
            if (finale && type === 'neko:tutorial-selector' && !selectorRequested) {
                showSelector();
                return;
            }
            if (type !== 'neko:tutorial-curtain' || !['a','b'].includes(choice)) return;
            const state = stageState();
            // Finishing the last line alone must never open the composer.
            if (state?.finishedStory !== true || state.returning !== true || state.paused || state.continued
                || !['invitation','end'].includes(state.name)
                || state.answer !== (choice === 'a' ? 'one' : 'two')) return;
            watched = true;
            run.phase = 'finishing';
            timeout(12000);
            try {
                const done = await post(run, 'finish', {
                    ticket: run.ticket, character_uid: run.uid, choice, completed: true
                });
                if (done.status !== 'pending' || done.character_uid !== run.uid || !valid(run)) throw Error('expired');
            } catch (_) {
                if (current === run) {
                    reply(false);
                    setTimeout(failed, 0);
                }
                return;
            }
            clearTimeout(timer);
            run.phase = 'accepted';
            reply(true);
            // Let the child's result event run before destroying its browsing context.
            setTimeout(async () => {
                if (current !== run) return;
                if (!valid(run)) { failed(); return; }
                if (finale) {
                    await fadeToDesk(dialog, frame, signal);
                    if (current !== run) return;
                    if (!valid(run)) { failed(); return; }
                    window.NekoYui15Chat?.returning?.(560);
                }
                dispose('completed', true);
                try {
                    await window.NekoYui15Cover?.settled();
                    const opened = await (window.__NEKO_IS_ELECTRON_PET__ ? openDesktopChat(run) : openText());
                    if (opened) {
                        // The curtain is already disposed. Recheck the owner after
                        // chat actually has focus, without extending the lesson.
                        if (finale && run.launch === launchCount && sameOwner(run)) {
                            window.dispatchEvent(new CustomEvent('neko:yui15-curtain-chat', {
                                detail: { branch: choice.toUpperCase(), runId: run.id, uid: run.uid }
                            }));
                        }
                        return;
                    }
                } catch (_) {}
                window.showStatusToast?.(msg('openChat'), 4500);
            }, 32);
        }
        async function begin() {
            if (run.phase !== 'intro') return;
            run.phase = 'loading';
            start.hidden = true;
            status.textContent = msg('loading');
            timeout(30000);
            try {
                run.owner = snapshot();
                if (!run.owner) throw Error('unavailable');
                const data = await post(run, 'begin', { character_uid:run.owner.uid });
                if (!valid(run) || typeof data.ticket !== 'string' || !data.ticket) throw Error('expired');
                run.ticket = data.ticket;
                run.uid = data.character_uid;
                if (!valid(run)) throw Error('expired');
                const url = new URL(stagePath, origin);
                url.search = new URLSearchParams({
                    lang:language(finale?.lang), embed:'1', runId:run.id, muted:muted() || finale?.muted ? '1' : '0'
                });
                if (finale) url.searchParams.set('finale', '1');
                url.hash = '15';
                frame = element('iframe');
                frame.title = msg('entry');
                frame.allow = "camera 'none'; microphone 'none'; display-capture 'none'; geolocation 'none'";
                frame.referrerPolicy = 'no-referrer';
                frame.addEventListener('load', async () => {
                    try {
                        const child = frame.contentWindow;
                        if (!child || child.location.href !== url.href || !child.candy?.ready) throw Error('unavailable');
                        await child.candy.ready;
                        if (current !== run || signal.aborted) return;
                        if (run.phase !== 'loading' || !valid(run)) throw Error('expired');
                        clearTimeout(timer);
                        stageDocument = child.document;
                        run.phase = 'playing';
                        dialog.classList.add('playing');
                        if (finale) presentFinale();
                        card.hidden = true;
                        close.hidden = false;
                        child.focus();
                    } catch (_) { failed(); }
                }, { signal });
                window.addEventListener('message', receive, { signal });
                frame.src = url.href;
                dialog.append(frame);
            } catch (_) { failed(); }
        }
        start.onclick = begin;
        close.onclick = cancel.onclick = leave;
        dialog.addEventListener('cancel', event => { event.preventDefault(); leave(); });
        dialog.addEventListener('close', leave);
        window.addEventListener('neko:action-scope-changed', () => {
            if (run.owner && !valid(run)) failed();
        }, { signal });
        window.addEventListener('neko:tutorial-started', interrupt, { signal });
        window.addEventListener('pagehide', interrupt, { once:true });
        if (finale) {
            finale.signal?.addEventListener('abort', interrupt, { once:true });
            // Hand the screen back immediately if the user starts a real performance.
            const yieldToTheater = () => {
                if (selectorRequested && theaterActive()) dispose('completed');
            };
            window.addEventListener('neko:theater-stage', yieldToTheater, { signal });
            // On desktop the chat window owns the runtime and the pet paints the curtain.
            window.addEventListener('neko:gal-stage', yieldToTheater, { signal });
            window.addEventListener('focus', yieldToTheater, { signal });
        }
        // Manual menu and query launches have no scheduler. Keep this
        // dialog's lifetime independent of the scheduled finale's own hold.
        suppressInterruptions(true);
        if (current !== run) return;
        try { dialog.showModal(); }
        catch (_) { interrupt(); return; }
        if (finale) void begin();
    }

    window.NekoTutorialEncounter = Object.freeze({ open, playFinale });
    if (new URLSearchParams(location.search).get('encounter') === episode) {
        document.addEventListener('DOMContentLoaded', () => {
            const button = element('button','nk-btn nk-btn--secondary',msg('entry'));
            button.id = 'neko-encounter-entry';
            button.dataset.i18n = 'tutorialEncounter.entry';
            button.onclick = open;
            if (!button.textContent) {
                button.hidden = true;
                window.addEventListener('localechange', () => {
                    button.textContent = msg('entry');
                    button.hidden = false;
                }, { once:true });
            }
            document.body.append(button);
        }, { once:true });
    }
})();
