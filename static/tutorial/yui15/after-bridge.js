// A lesson may offer a local conversation starter to an already visible
// composer. The editor, its contents and the send action stay in that page.
(() => {
    'use strict';
    if (window !== window.top || !['/', '/chat', '/chat_full'].includes(location.pathname)) return;

    const home = location.pathname === '/';
    const desktop = () => window.__NEKO_IS_ELECTRON_PET__ === true ||
        document.body?.classList.contains('neko-electron-runtime');
    const hostMode = location.pathname === '/chat_full' ? 'full' : 'compact';
    const channel = 'yui15_after_chat';
    const closed = 'neko:yui15-after-close';
    const reasons = new Set(['edit', 'picked', 'dismissed', 'busy', 'hidden']);
    const timeout = 1800, pulse = 1500, probeInterval = 125;
    const token = s => typeof s === 'string' && s.length > 0 && s.length <= 192;
    const sender = s => token(s) || Number.isSafeInteger(s) && s > 0;
    const validId = s => typeof s === 'string' && /^yui-after-[a-f0-9]{24}$/.test(s);
    const validText = s => typeof s === 'string' && s.length <= 512;
    const mountEvent = 'neko:yui15-story-mounted';
    const mountTimeout = 3000;
    const nodes = new Set(['root','A','B','AA','AB','BA','BB']);
    function sessionDay(id) {
        const match = token(id) && /^icebreaker-yui15-([1-9]|1[0-5])-(?:A|B|ear|cushion|other|default|photo|declined|one|both)-[a-f0-9]{32}$/.exec(id);
        return match ? Number(match[1]) : null;
    }
    function message(value) {
        if (!validId(value?.id) || !Number.isInteger(value.day) || value.day < 1 || value.day > 15 ||
            !['open','one','fold'].includes(value.mode) || !validText(value.line) ||
            !Array.isArray(value.replies) || value.replies.length !== 2 ||
            ![value.replies[0], value.replies[1]].every(s => validText(s) && s.trim())) return null;
        const {id, day, line, replies, mode} = value;
        const data = {id, day, line, replies:[replies[0], replies[1]], mode};
        if (value.probeOnly === true) {
            if (sessionDay(value.sessionId) !== day) return null;
            return {...data, probeOnly:true, sessionId:value.sessionId};
        }
        if (value.sessionId !== undefined || value.probeOnly !== undefined && value.probeOnly !== false) return null;
        return data;
    }
    function identity() {
        const avatar = window.appChatAvatarState?.getIdentity?.();
        const role = window.nekoWindowRole;
        const uid = avatar?.uid || role?.pinnedUid;
        if (!token(uid) || role?.pinnedUid && uid !== role.pinnedUid ||
            role?.pinnedName && avatar?.name && role.pinnedName !== avatar.name) return null;
        return {uid, epoch:avatar?.identityEpoch};
    }
    // Only the renderer accepting the ordinary submit sees the gap before
    // stream_data (e.g. while starting a text session), then its WS receipt.
    // Retain only the local request identity. Practice and candy bypass submit.
    let submitting;
    function textPending(who) {
        const at = window.appState?.pendingTextTurnSubmitAt;
        if (at && Date.now() - at < 15000) return true;
        return submitting?.uid === who.uid && submitting.epoch === who.epoch &&
            (Date.now() - submitting.at < 15000 || !!window.appButtons?._textSessionStartPromise);
    }
    function ordinary(s) {
        const who = identity();
        const state = window.appState;
        const active = window.newUserIcebreaker?.getActiveSession?.();
        return who?.uid === s.uid && who.epoch === s.epoch && !window.nekoWindowRole?.leaving &&
            (!home || !state?.socket || state.socket.readyState === 1) &&
            !textPending(who) && !state?.isSwitchingCatgirl && !state?.voiceChatActive && !state?.isRecording &&
            !window.nekoTerminalControl?.isReadonly?.() && !window.nekoTerminalControl?.isHandoverPending?.() &&
            !window.nekoTheaterRuntime?.blocksOrdinaryChat?.() &&
            (!active || !!s.sessionId && active.sessionId === s.sessionId);
    }
    function visible(snapshot, mode) {
        // Full selection suppresses the *compact* window. Likewise a
        // playground ball suppression only applies to a minimized ball.
        return snapshot?.visible === true && snapshot.surfaceMode === mode &&
            (mode === 'full' || mode === 'compact' && snapshot.compactPresentation === 'expanded') &&
            !snapshot.suppressions?.some(reason => reason !== 'cat-playground-ball' &&
                !(mode === 'full' && reason === 'full-selected')) &&
            !snapshot.ownerLease && !snapshot.activeGameRoute?.active;
    }
    function surface() {
        const host = window.reactChatWindowHost;
        const root = document.getElementById('react-chat-window-root');
        const overlay = document.getElementById('react-chat-window-overlay');
        const mode = host?.getChatSurfaceMode?.();
        if (!overlay || overlay.hidden || !root || root.hasAttribute('data-yui15-practice') ||
            root.closest('[hidden],[inert]') || document.visibilityState === 'hidden' ||
            !['compact','full'].includes(mode) || host?.getPendingChatSurfaceMode?.() === 'minimized') return;
        if (!home) {
            const state = window.nekoChatSurfaceProtocol?.getLatestSnapshot?.() ||
                window.nekoDesktopHost?.chatSurface?.getLatestSnapshot?.();
            if (mode !== hostMode || mode === 'compact' && window.nekoChatWindow?.isCollapsed?.() ||
                state && !visible(state, mode)) return;
        }
        // A capsule has no textarea. React owns draft, IME, permission,
        // overlap and actual hit/paint checks for both composer modes.
        const api = window.NekoChatWindow?.afterChat;
        if (api?.show && api.close) return api;
    }

    let current, unsubscribe, retry;
    const retired = new Set();
    function publish(s, kind, fields) {
        try {
            const sent = s.bus?.publish('interpage', {action:channel, kind, uid:s.uid, id:s.id,
                ...(s.ticket ? {ticket:s.ticket} : {}), ...fields}, {targetScope:home ? 'chat' : 'pet'});
            if (kind === 'probe' && sent?.ack) Promise.resolve(sent.ack).then(ack => {
                if (Array.isArray(ack?.deliveredRoles) && !ack.deliveredRoles.includes(s.peerRole)) peerIdle(s);
            }, () => {});
            return !!sent?.ok;
        } catch { return false; }
    }
    function remove(api, id) {
        try { api?.close(id); } catch { /* The renderer may have unmounted. */ }
    }
    // A successful probe only says that React can accept the prompt. Each
    // node still needs a fresh acknowledgement from the selected composer.
    function mounted(id, node, signal, turn) {
        const s = current;
        const previous = s?.turn || 0;
        if (turn === undefined) turn = previous + 1;
        if (!s?.shown || !s.sessionId || s.id !== id || s.waiter || !nodes.has(node) ||
            !Number.isSafeInteger(turn) || turn <= previous || signal?.aborted || !ordinary(s) || s.api && surface() !== s.api) return Promise.resolve(false);
        return new Promise(resolve => {
            s.turn = turn;
            const abort = () => finish(false);
            const report = event => acknowledge(s,event.detail);
            const timer = setTimeout(abort, mountTimeout);
            function finish(ok) {
                if (s.waiter?.finish !== finish) return;
                s.waiter = null;
                clearTimeout(timer);
                signal?.removeEventListener('abort', abort);
                if (s.api) window.removeEventListener(mountEvent,report);
                if (!ok && s.bus && current === s) publish(s,'unwatch',{turn});
                resolve(ok);
            }
            s.waiter = {node,turn,finish};
            signal?.addEventListener('abort',abort,{once:true});
            if (s.api) window.addEventListener(mountEvent,report);
            else if (!publish(s,'watch',{sessionId:s.sessionId,storyNode:node,turn,since:Date.now()})) abort();
        });
    }
    function acknowledge(s, receipt) {
        if (current !== s || !s.shown || !s.sessionId || receipt?.sessionId !== s.sessionId ||
            !nodes.has(receipt.storyNode) || typeof receipt.ok !== 'boolean' ||
            !Number.isSafeInteger(receipt.turn) || receipt.turn <= 0) return;
        if (!ordinary(s) || s.api && surface() !== s.api) return stop(s,'hidden');
        const {sessionId,storyNode,ok,turn} = receipt;
        if (home) {
            if (s.waiter?.node !== storyNode || s.waiter.turn !== turn) return;
            if (ok) {
                s.mountedNode = storyNode;
                s.mountedTurn = turn;
            }
            return s.waiter.finish(ok);
        }
        if (turn > (s.turn || 0)) {
            // React can paint before the watch arrives, including when the
            // same node reopens. Only retain the actual renderer turn, never
            // assign a delayed receipt the turn of a newer subscription.
            s.early ??= new Map();
            if (!(s.early.get(storyNode)?.turn >= turn)) {
                s.early.set(storyNode,{sessionId,storyNode,ok,turn,at:Date.now()});
            }
            return;
        }
        if (s.watch?.turn !== turn || s.watch.node !== storyNode || Date.now() > s.watch.until) return;
        s.watch = null;
        if (ok) {
            s.mountedNode = storyNode;
            s.mountedTurn = turn;
        }
        if (!publish(s,'mounted',{sessionId,storyNode,ok,turn})) stop(s,'hidden');
    }
    function advanceTurn(s,turn) {
        s.turn = turn;
        for (const [node,early] of s.early || []) {
            if (early.turn <= turn) s.early.delete(node);
        }
    }
    function storySubmit(detail) {
        return current?.shown && current.sessionId && current.sessionId === detail?.sessionId &&
            current.mountedNode && current.mountedNode === detail?.storyNode;
    }
    // A reopened question can reuse the same node. Only the visible owner's
    // last acknowledged turn may extend the idle timer. Never forward input.
    function storyActivity(s, detail) {
        if (current !== s || !storySubmit(detail) || s.mountedTurn !== s.turn ||
            detail.storyTurn !== s.turn || !ordinary(s) || s.api && surface() !== s.api) return;
        const fields = {sessionId:s.sessionId, storyNode:s.mountedNode, storyTurn:s.mountedTurn};
        if (home) window.dispatchEvent(new CustomEvent('neko:yui15-story-activity', {detail:fields}));
        else publish(s,'activity',fields);
    }
    function stop(s, reason, fromReact = false) {
        if (!s || current !== s) return;
        current = null;
        retired.add(s.id);
        if (retired.size > 32) retired.delete(retired.values().next().value);
        clearTimeout(s.deadline);
        clearTimeout(s.probe);
        clearInterval(s.timer);
        s.waiter?.finish(false);
        if (s.onMount) window.removeEventListener(mountEvent,s.onMount);
        s.signal?.removeEventListener('abort', s.abort);
        s.unsubscribe?.();
        if (!fromReact) remove(s.api, s.id);
        if (home && s.bus) publish(s, 'close');
        if (!home && reason) publish(s, 'closed', {reason});
        s.resolve?.(false);
        if (home && reason && !fromReact) {
            window.dispatchEvent(new CustomEvent(closed, {detail:{id:s.id, reason}}));
        }
    }
    function activate(s) {
        clearTimeout(s.deadline);
        s.shown = true;
        if (!home && s.api && s.sessionId) {
            s.onMount = event => acknowledge(s,event.detail);
            window.addEventListener(mountEvent,s.onMount);
        }
        s.last = Date.now();
        s.timer = setInterval(() => {
            if (current !== s) return;
            if (!ordinary(s) || s.api && surface() !== s.api ||
                s.bus && (window.nekoCrossWindowBus !== s.bus || Date.now() - s.last > pulse * 3)) {
                return stop(s, 'hidden');
            }
            if (home && s.bus) publish(s, 'ping');
        }, pulse);
        s.resolve?.(true);
    }
    async function present(s, data) {
        s.api = surface();
        let shown = false;
        try { shown = await s.api?.show(data) === true; } catch { /* Busy or unloaded. */ }
        if (current !== s) {
            if (shown) remove(s.api, s.id);
            return;
        }
        if (!shown || Date.now() >= s.until || !ordinary(s) || surface() !== s.api) {
            if (!home) publish(s, 'visible', {ok:false});
            return stop(s);
        }
        if (!home && !publish(s, 'visible', {ok:true})) return stop(s);
        activate(s);
    }

    // A probe contains no copy. The accepting document creates a single-use
    // ticket. A replayed offer cannot attach to a reloaded chat window.
    function receiveChat({senderId, senderRole, payload:p}) {
        if (senderRole !== 'pet' || !sender(senderId) || p?.action !== channel || !validId(p.id)) return;
        if (p.kind === 'probe') {
            if (retired.has(p.id) || !token(p.uid) || !['compact','full'].includes(p.host) ||
                !Number.isSafeInteger(p.until) || p.until <= Date.now() || p.until > Date.now() + timeout) return;
            const who = identity();
            // Both chat pages receive the probe. A send in the just-hidden
            // page must still veto the handoff to the newly selected page.
            const pending = who?.uid === p.uid && textPending(who);
            if (pending || p.host !== hostMode) {
                publish({uid:p.uid, id:p.id, bus:window.nekoCrossWindowBus}, pending ? 'submitting' : 'idle');
                return;
            }
            if (p.sessionId !== undefined && !sessionDay(p.sessionId)) return;
            const sessionId = p.sessionId;
            if (current || who?.uid !== p.uid || !ordinary({...who,sessionId}) || !surface()) return;
            const s = current = {...who, sessionId, id:p.id, owner:senderId, until:p.until, bus:window.nekoCrossWindowBus,
                ticket:crypto.randomUUID()};
            s.deadline = setTimeout(() => stop(s), s.until - Date.now());
            if (!publish(s, 'ready')) stop(s);
            return;
        }
        const s = current;
        if (!s || s.owner !== senderId || s.uid !== p.uid || s.id !== p.id) return;
        if (p.kind === 'close' && (p.ticket === s.ticket || !s.api && !p.ticket)) return stop(s);
        if (p.ticket !== s.ticket || !ordinary(s)) return;
        if (p.kind === 'ping' && s.shown) {
            s.last = Date.now();
            publish(s, 'alive');
        } else if (p.kind === 'watch' && s.shown && s.sessionId && s.sessionId === p.sessionId &&
            nodes.has(p.storyNode) && Number.isSafeInteger(p.turn) && p.turn > (s.turn || 0) &&
            Number.isSafeInteger(p.since) && p.since <= Date.now() && Date.now() - p.since < mountTimeout) {
            const early = s.early?.get(p.storyNode);
            advanceTurn(s,p.turn);
            s.watch = {node:p.storyNode,turn:p.turn,until:p.since + mountTimeout};
            if (early?.turn === p.turn && early.at >= p.since) acknowledge(s,early);
        } else if (p.kind === 'unwatch' && s.sessionId && s.shown &&
            Number.isSafeInteger(p.turn) && p.turn >= (s.turn || 0)) {
            // Cancellation can beat the original subscription across IPC.
            advanceTurn(s,p.turn);
            s.watch = null;
        } else if (p.kind === 'offer' && !s.api && Date.now() < s.until) {
            const data = message(p);
            if (data && data.sessionId === s.sessionId) void present(s, data);
        }
    }
    function listen() {
        if (!desktop() || document.body?.dataset.chatHostKind !== hostMode || unsubscribe) return;
        const until = Date.now() + 12000;
        function attach() {
            const bus = window.nekoCrossWindowBus;
            if (bus?.subscribe) unsubscribe = bus.subscribe('interpage', receiveChat);
            else if (Date.now() < until) retry = setTimeout(attach, 200);
        }
        attach();
    }
    function peerIdle(s) {
        if (current !== s || s.offered) return;
        s.peerIdle = true;
        if (!s.ticket) return;
        clearTimeout(s.probe);
        s.offered = true;
        if (Date.now() >= s.until || !ordinary(s) || !publish(s, 'offer', s.data)) stop(s);
    }
    function receivePet(s, {senderId, senderRole, payload:p}) {
        if (current !== s || !sender(senderId) || p?.action !== channel || p.id !== s.id || p.uid !== s.uid) return;
        if (p.kind === 'submitting' && !s.shown && Date.now() < s.until &&
            (senderRole === 'compact-chat' || senderRole === 'full-chat')) return stop(s);
        if (p.kind === 'idle' && senderRole === s.peerRole) return peerIdle(s);
        if (senderRole !== s.host + '-chat' || !token(p.ticket)) return;
        if (p.kind === 'ready' && !s.ticket && Date.now() < s.until && ordinary(s)) {
            s.owner = senderId;
            s.ticket = p.ticket;
            clearTimeout(s.probe);
            // Old shells without deliveredRoles and unloaded peers cannot
            // block a ready composer for more than one usual probe interval.
            if (s.peerIdle) peerIdle(s);
            else s.probe = setTimeout(() => peerIdle(s), probeInterval);
            return;
        }
        if (senderId !== s.owner || p.ticket !== s.ticket) return;
        if (p.kind === 'closed' && reasons.has(p.reason)) return stop(s, p.reason);
        if (!ordinary(s)) return stop(s, 'busy');
        if (p.kind === 'mounted') return acknowledge(s,p);
        if (p.kind === 'activity') return storyActivity(s,p);
        if (p.kind === 'alive' && s.shown) s.last = Date.now();
        if (p.kind === 'visible' && s.offered && !s.shown) {
            if (p.ok === true && Date.now() < s.until) activate(s);
            else stop(s);
        }
    }

    async function prepare(s, data) {
        if (!ordinary(s)) return stop(s);
        if (!desktop()) {
            if (surface()) return present(s, data);
            if (document.getElementById('react-chat-window-overlay')?.hidden ||
                window.reactChatWindowHost?.getChatSurfaceMode?.() === 'minimized') return stop(s);
        } else {
            const bus = window.nekoCrossWindowBus;
            const api = window.nekoChatSurfaceProtocol;
            if (api?.dispatchCommand && bus?.subscribe) {
                const reply = await api.dispatchCommand({kind:'get-snapshot'});
                if (current !== s) return;
                const state = reply?.accepted && reply.snapshot;
                if (!ordinary(s) || api !== window.nekoChatSurfaceProtocol || bus !== window.nekoCrossWindowBus ||
                    !visible(state, state?.surfaceMode)) return stop(s);
                s.host = state.surfaceMode;
                s.bus = bus;
                s.data = data;
                s.peerRole = s.host === 'compact' ? 'full-chat' : 'compact-chat';
                s.unsubscribe = bus.subscribe('interpage', envelope => receivePet(s, envelope));
                const probe = () => {
                    if (current !== s || s.ticket) return;
                    if (!ordinary(s) || !publish(s, 'probe', {host:s.host, until:s.until,
                        ...(s.sessionId ? {sessionId:s.sessionId} : {})})) return stop(s);
                    if (!s.ticket) s.probe = setTimeout(probe, probeInterval);
                };
                return probe();
            }
        }
        s.probe = setTimeout(() => prepare(s, data).catch(() => stop(s)), 100);
    }
    function offer(value, signal) {
        const data = message(value), who = identity();
        if (!data || !who || current || retired.has(data.id) || signal?.aborted) return Promise.resolve(false);
        return new Promise(resolve => {
            const s = current = {...who, id:data.id, sessionId:data.sessionId, signal, resolve, until:Date.now()+timeout};
            s.abort = () => stop(s);
            signal?.addEventListener('abort', s.abort, {once:true});
            s.deadline = setTimeout(s.abort, timeout);
            prepare(s, data).catch(() => stop(s));
        });
    }
    function close(id) { if (current?.id === id) stop(current); }
    window.addEventListener('neko:yui15-story-edit', ({detail}) => {
        if (current?.api) storyActivity(current,detail);
    });
    window.addEventListener(closed, ({detail:d}) => {
        if (current?.api && d?.id === current.id && reasons.has(d.reason)) stop(current, d.reason, true);
    });
    window.addEventListener('react-chat-window:submit', ({detail}) => {
        if (storySubmit(detail)) return;
        const who = identity();
        if (!who || window.NekoYui15?.active || window.NekoYui15?.seatActive ||
            (!current?.sessionId && window.newUserIcebreaker?.getActiveSession?.()) ||
            window.nekoTheaterRuntime?.blocksOrdinaryChat?.() ||
            document.getElementById('react-chat-window-root')?.hasAttribute('data-yui15-practice')) return;
        submitting = {...who, at:Date.now(), requestId:detail?.requestId};
        stop(current, current?.shown ? 'edit' : 'busy');
    });
    window.addEventListener('neko:user-content-sent', ({detail}) => {
        if (storySubmit(detail)) return;
        // Synchronous sends may fire before the host's submit event in this
        // same task. The app's own pending flag takes over before the microtask.
        const id = detail?.requestId;
        queueMicrotask(() => {
            if (submitting && submitting.requestId === id) submitting = null;
        });
        if (!home || current?.sessionId) stop(current, current?.shown ? 'edit' : 'busy');
    });
    window.addEventListener('chat-avatar-display-updated', () => {
        if (current && !ordinary(current)) stop(current, 'busy');
    });
    window.addEventListener('neko:theater-before-draft', () => stop(current, 'busy'));
    window.addEventListener('react-chat-window:closed', () => {
        if (current?.api) stop(current, 'hidden');
    });
    window.addEventListener('pagehide', () => {
        submitting = null;
        stop(current, 'hidden');
        clearTimeout(retry);
        unsubscribe?.();
        unsubscribe = null;
    });
    if (home) window.Yui15AfterBridge = Object.freeze({offer, mounted, close});
    else {
        window.addEventListener('pageshow', e => { if (e.persisted) listen(); });
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', listen, {once:true});
        else listen();
    }
})();
