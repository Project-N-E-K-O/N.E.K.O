// A desktop chat can be a separate native window or a WebContentsView
// above the pet's DOM. Neither a z-index nor a transparent DOM mask will
// get it out of the way of a lesson that owns a native pointer target.
(() => {
    'use strict';
    if (window.__NEKO_IS_ELECTRON_PET__ !== true || window !== window.top) return;
    const holds = new Set();
    let hidden, tray, pending = Promise.resolve();

    // Only touch this host's visible compact view. Never take an activity
    // lease, a user's closed window or a different presentation.
    const ordinary = s => s?.surfaceMode === 'compact' && !s.ownerLease &&
        !s.activeGameRoute?.active && !s.suppressions?.length;
    const same = (mark, api, s) => mark.api === api && s?.hostSession === mark.host &&
        s?.epoch === mark.epoch && s?.basePresentation === mark.base;
    // Save the transient anchor in /chat before the native close discards
    // the measured bar. A paired release only authorizes the same chat to
    // restore it when the host really reopened the original surface.
    let sequence = 0;
    const identity = () => window.appChatAvatarState?.getIdentity?.()?.uid || window.nekoWindowRole?.pinnedUid;
    function rememberBar(mark) {
        const bus = window.nekoCrossWindowBus;
        if (mark.base !== 'expanded' || !bus?.publish) return;
        const uid = identity();
        if (!uid) return;
        const tutorialRunId = 'yui15-cover-' + Date.now() + '-' + (++sequence);
        function relay(fixed, restore) {
            try {
                return bus.publish('interpage', {
                    action:'yui_guide_set_compact_chat_fixed_layout', reason:'yui15-cover',
                    tutorialRunId, uid, fixed, restore, timestamp:Date.now()
                }, {targetScope:'chat'})?.ok;
            } catch { return false; }
        }
        if (relay(true, false)) mark.finish = restore => {
            delete mark.finish;
            relay(false, restore === true && identity() === uid && bus === window.nekoCrossWindowBus);
        };
    }
    async function within(task, ms) {
        let timer;
        try {
            return await Promise.race([task, new Promise(resolve => {
                timer = setTimeout(resolve, ms);
            })]);
        } catch { return null; }
        finally { clearTimeout(timer); }
    }
    // Ask before the native takeover can expand a ball or replace full chat.
    // The IPC read runs alongside preparation, never on the input path.
    const handoffs = new WeakMap();
    async function beforePractice(visit, uid, blocked) {
        const ticket = {};
        const api = window.nekoChatSurfaceProtocol;
        try {
            const reply = await within(api.dispatchCommand({kind:'get-snapshot'}), 500);
            const s = reply?.snapshot;
            if (reply?.accepted && ordinary(s) && s.visible && s.basePresentation === 'expanded' &&
                s.compactPresentation === 'expanded' && !s.hostDragActive) {
                handoffs.set(ticket, {api, host:s.hostSession, base:s.basePresentation, epoch:s.epoch,
                    leaseId:'tutorial:' + visit, uid, blocked});
            }
        } catch { /* An absent host cannot authorize a post-practice close. */ }
        return ticket;
    }
    // The chat renderer releases its lease asynchronously after the Pet
    // relays restore. Only follow that exact visit, never a new owner.
    async function afterPractice(ticket, release, api, inspect) {
        const previous = handoffs.get(ticket);
        if (!previous) return;
        handoffs.delete(ticket);
        const active = () => holds.has(release) && api === window.nekoChatSurfaceProtocol &&
            previous.api === api && previous.uid === identity() && !previous.blocked();
        const deadline = Date.now() + 700;
        for (const delay of [0, 24, 48, 96, 192, 240]) {
            if (!active() || Date.now() + delay >= deadline) return;
            if (delay) await new Promise(resolve => setTimeout(resolve, delay));
            if (!active() || Date.now() >= deadline) return;
            const reply = await inspect(Math.min(500, deadline - Date.now()));
            const s = reply?.snapshot;
            if (!reply?.accepted || !active() || !same(previous, api, s) || s.surfaceMode !== 'compact' ||
                !s.visible || s.compactPresentation !== 'expanded' || s.hostDragActive ||
                s.activeGameRoute?.active || s.suppressions?.length) return;
            if (!s.ownerLease) return reply;
            if (s.ownerLease.owner !== 'tutorial' || s.ownerLease.leaseId !== previous.leaseId) return;
        }
    }
    async function reconcile(previous, release) {
        if (!!holds.size === !!hidden) return;
        const api = window.nekoChatSurfaceProtocol;
        if (!api?.dispatchCommand) { hidden?.finish?.(); hidden = null; return; }
        const send = command => Promise.resolve().then(() =>
            api === window.nekoChatSurfaceProtocol && api.dispatchCommand(command));
        const inspect = (ms = 500) => within(send({kind:'get-snapshot'}), ms);
        let result = previous && holds.size ? await afterPractice(previous, release, api, inspect) : await inspect();
        if ((!result?.accepted || !result.snapshot) && hidden && !holds.size) result = await inspect();
        const state = result?.accepted && result.snapshot;
        if (!state || api !== window.nekoChatSurfaceProtocol) {
            if (!holds.size) { hidden?.finish?.(); hidden = null; }
            return;
        }
        if (holds.size) {
            if (hidden || !ordinary(state) || !state.visible || state.compactPresentation === 'hidden') return;
            const mark = { api, host:state.hostSession, base:state.basePresentation, epoch:state.epoch };
            // A late successful close is still ours. Compensate after
            // cancellation even if the caller has stopped waiting for IPC.
            if (state.compactPresentation === 'expanded') rememberBar(mark);
            const close = send({kind:'request-close', reason:'programmatic'}).then(reply => {
                const s = reply?.snapshot;
                if (!reply?.accepted || s?.visible !== false || !same(mark, api, s) ||
                    api !== window.nekoChatSurfaceProtocol || hidden) return mark.finish?.();
                hidden = mark;
                if (!holds.size) sync();
            }).catch(() => mark.finish?.());
            await within(close, 750);
        } else if (hidden) {
            const saved = hidden;
            hidden = null;
            if (!ordinary(state) || state.visible || !same(saved, api, state)) return saved.finish?.();
            // Auto respects a user close or hide-all even if it happens
            // between this snapshot and the actual native command.
            const reopen = send({kind:'request-open', source:'auto', requireExpanded:false}).then(reply => {
                const opened = reply?.snapshot;
                saved.finish?.(reply?.accepted && api === window.nekoChatSurfaceProtocol &&
                    same(saved, api, opened) && ordinary(opened) && opened.visible === true);
                // An acknowledgement after the timeout may overlap the next panel.
                if (reply?.accepted && holds.size && api === window.nekoChatSurfaceProtocol) sync();
            }).catch(() => saved.finish?.());
            await within(reopen, 750);
        }
    }
    function settled() { return within(pending, 1500); }
    function sync(previous, release) {
        pending = pending.then(() => reconcile(previous, release)).catch(() => {});
    }
    function hold(signal, previous) {
        if (signal?.aborted) return;
        function release() {
            if (!holds.delete(release)) return settled();
            signal?.removeEventListener('abort', release);
            sync();
            return settled();
        }
        holds.add(release);
        signal?.addEventListener('abort', release, {once:true});
        sync(previous, release);
        return release;
    }
    window.addEventListener('neko:day1-systray-intro-opening', () => { tray ||= hold(); });
    window.addEventListener('neko:day1-systray-intro-closed', () => { tray?.(); tray = null; });
    window.addEventListener('pagehide', () => {
        tray = null;
        for (const release of holds) release();
    });
    window.NekoYui15Cover = Object.freeze({hold, settled, beforePractice});
})();
