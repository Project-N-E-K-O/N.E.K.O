// The desktop is already back. Only the next real message can continue this
// episode; never send on behalf of the player, or restore a closed composer.
(() => {
    'use strict';
    if (window !== window.top || location.pathname !== '/' || window.Yui15AfterChat) return;

    const base = '/static/tutorial/yui15/after/';
    const query = new URL(document.currentScript.src, location.href).search;
    const locales = ['zh-CN','zh-TW','en','ja','ko','ru','es','pt'];
    const variants = {1:['ear','cushion','other'],7:['photo','declined'],13:['both','one'],15:['A','B']};
    const openingPose = [null,'listen','shy','peek','listen','bounce','ask','peek','listen',
        'ask','peek','shy','giggle','listen','listen','blush'];
    let visit, waiting, current, shownFor, lastCandy;
    const language = () => {
        const code = window.i18n?.language || window.i18next?.language || document.documentElement.lang || 'en';
        if (/^zh/i.test(code)) return /tw|hant|hk/i.test(code) ? 'zh-TW' : 'zh-CN';
        const short = code.toLowerCase().split('-')[0];
        return locales.includes(short) ? short : 'en';
    };
    function owner() {
        const state = window.appState, control = window.nekoTerminalControl;
        const avatar = window.appChatAvatarState?.getIdentity?.();
        const name = state?.lanlan_name || window.lanlan_config?.lanlan_name;
        if (!name || !avatar?.uid || (avatar.name && avatar.name !== name) ||
            window.nekoWindowRole?.pinnedUid || window.nekoWindowRole?.pinnedName ||
            window.nekoWindowRole?.leaving || state?.isSwitchingCatgirl ||
            !state?.socket || state.socket.readyState !== 1 ||
            control?.isReadonly?.() || control?.isHandoverPending?.()) return null;
        const page = new URLSearchParams(control?.urlQuery?.());
        const tid = page.get('tid'), pid = page.get('pid');
        if (!tid || !pid) return null;
        return {name, uid:avatar.uid, epoch:avatar.identityEpoch, tid, pid,
            socket:state.socket, attempt:state._switchAttemptCounter, scope:control?.actionScope?.()};
    }
    function same(identity) {
        const now = owner();
        return !!now && !!identity && Object.keys(now).every(key => now[key] === identity[key]);
    }
    function ordinary(s) {
        const active = window.newUserIcebreaker?.getActiveSession?.();
        const ownStory = !!s?.sessionId && active?.sessionId === s.sessionId;
        const state = window.appState;
        // A just-sent message can already have cleared the editor, before
        // either a response or the first voiced chunk has arrived.
        const awaitingReply = state?.pendingTextTurnSubmitAt && Date.now() - state.pendingTextTurnSubmitAt < 15000;
        return !awaitingReply && !window.isInTutorial && !window.NekoYui15?.active && !window.NekoYui15?.seatActive &&
            (!active || ownStory) && !window.nekoTheaterRuntime?.isActive?.() &&
            !window.nekoTheaterRuntime?.blocksOrdinaryChat?.() && !window.nekoGalStage?.state?.()?.began &&
            !state?.voiceChatActive && !state?.isRecording && (ownStory ||
            !state?.isPlaying && !state?.assistantSpeechActiveTurnId) && !window.isMicStarting &&
            !document.querySelector('#neko-day1-systray-intro-modal,#neko-encounter');
    }
    function live(s) { return current === s && !s.signal.aborted && s.lang === language() && same(s.owner) && ordinary(s); }

    function settle() {
        if (!waiting) return;
        clearTimeout(waiting.timer);
        waiting = null;
        window.dispatchEvent(new CustomEvent('neko:yui15-after-chat-settled'));
    }
    function reserve(day) {
        if (waiting) clearTimeout(waiting.timer);
        waiting = {day, timer:setTimeout(settle, day === 1 ? 65000 : 6500)};
    }

    // The service resolves the script and branch itself. No voice, suggestion,
    // typed characters or assistant text is included in either request.
    async function transition(s, action, completed) {
        const {name,uid,tid,pid} = s.owner;
        const withdrawing = completed === false;
        const headers = new Headers(await window.nekoLocalMutationSecurity.getMutationHeaders());
        // On switch the renderer may already have dropped its avatar identity.
        // Withdraw only that old ticket. The server checks the original scope.
        if (!headers.get('X-CSRF-Token') || (!withdrawing && (!same(s.owner) || current !== s))) return;
        headers.set('Content-Type','application/json');
        const fields = {lanlan_name:name, character_uid:uid, tid, pid, day:s.day, branch:s.branch};
        if (action === 'finish') Object.assign(fields, {ticket:s.ticket,completed});
        const response = await fetch('/api/icebreaker/tutorial-chat/' + action, {
            method:'POST', headers, credentials:'same-origin', mode:'same-origin', redirect:'error',
            body:JSON.stringify(fields), signal:withdrawing || action === 'begin' ? AbortSignal.timeout(2500) : s.signal
        });
        if (!response.ok) return;
        const result = await response.json();
        if (result?.ok && result.character_uid === uid && result.lanlan_name === name) return result;
    }

    async function json(file, signal, directory = base) {
        const response = await fetch(directory + file + '.json' + query, {signal, credentials:'same-origin', mode:'same-origin'});
        if (response.ok) return response.json();
    }
    function withdraw(s) {
        if (s.ticket && !s.withdrawing) {
            s.withdrawing = true;
            void transition(s, 'finish', false).catch(() => {});
        }
    }
    function stop(s, keep = false) {
        if (!s || current !== s) return;
        current = null;
        clearTimeout(s.limit);
        s.controller.abort();
        try { window.Yui15AfterBridge?.close(s.id); } catch { /* The target may have unmounted. */ }
        if (!keep) withdraw(s);
        settle();
    }
    function interrupt() {
        visit = null;
        stop(current);
        settle();
    }
    const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

    async function offer(s) {
        const {day,branch,signal,sessionId,lang} = s;
        const key = String(day).padStart(2,'0');
        // Finish the visual return before asking the visible editor for its
        // empty-slot check. There is no off-screen speech or audio prefetch.
        const [sheet, tree] = await Promise.all([
            json(key,signal), json(key,signal,'/static/tutorial/icebreaker/episodes/'),
            window.NekoYui15Cover?.settled?.(), delay(day === 1 ? 420 : day === 15 ? 150 : 260)
        ]);
        const local = sheet?.[lang];
        const item = branch === 'default' ? local : local?.[branch];
        const nodes = tree?.[lang]?.[branch];
        if (!live(s) || !item || !nodes || !window.newUserIcebreaker?.startStory) return stop(s);
        if (day !== 15) {
            const lease = await transition(s,'begin');
            if (!lease?.ticket) return stop(s);
            s.ticket = lease.ticket;
            if (!live(s)) {
                withdraw(s);
                return stop(s);
            }
        }
        const mode = day <= 6 ? 'open' : day <= 9 ? 'one' : 'fold';
        const visible = await window.Yui15AfterBridge.offer({
            id:s.id, day, line:item.line || '', replies:item.replies, mode, probeOnly:true, sessionId
        }, signal);
        if (!visible || !live(s)) return stop(s);
        // The curtain has its own explicit consent and already owns the turn.
        if (day !== 15) {
            const receipt = await transition(s,'finish',true);
            if (receipt?.status !== 'pending' || !live(s)) return stop(s);
        }
        if (s.editing) return stop(s,true);
        const {name,uid,tid,pid} = s.owner;
        const opened = await window.newUserIcebreaker.startStory({
            fields:{lanlan_name:name, character_uid:uid, tid, pid, day, branch, session_id:sessionId},
            rows:{root:{...item, pose:openingPose[day]}, ...nodes}, mode, signal,
            silent:s.textOnly || s.muted, alreadySaid:day === 13 || day === 15 || branch === 'other',
            current:() => live(s),
            mounted:(node,turn) => window.Yui15AfterBridge.mounted(s.id, node, signal, turn),
            ready() {
                clearTimeout(s.limit);
                s.confirmed = true;
                shownFor = {uid, name, date:new Date().toDateString()};
                settle();
            },
            voicing(active) { s.speaking = active; },
            end(reason, edited) {
                // An unfinished reply may outlive the options. Keep its original
                // one-turn expiry, but withdraw unattended offers as before.
                const draftIdle = reason === 'icebreaker_story_idle' && edited === true;
                stop(s, s.confirmed && (draftIdle || ['icebreaker_handoff','icebreaker_free_text_release',
                    'icebreaker_story_dismissed','icebreaker_story_unavailable'].includes(reason)));
            }
        });
        if (!opened) stop(s);
    }
    function start(day, branch, muted, textOnly = false) {
        if (current || !window.Yui15AfterBridge || !Number.isInteger(day) || day < 1 || day > 15 ||
            !(variants[day] || ['default']).includes(branch) || !ordinary()) return false;
        const identity = owner();
        if (!identity || (visit?.owner && !same(visit.owner))) return false;
        const controller = new AbortController();
        const id = 'yui-after-' + Array.from(crypto.getRandomValues(new Uint8Array(12)),
            x => x.toString(16).padStart(2,'0')).join('');
        const nonce = Array.from(crypto.getRandomValues(new Uint8Array(16)),
            x => x.toString(16).padStart(2,'0')).join('');
        const sessionId = 'icebreaker-yui15-' + day + '-' + branch + '-' + nonce;
        const s = current = {day,branch,id,sessionId,textOnly,lang:language(),muted:muted === true,
            owner:identity,controller,signal:controller.signal};
        visit = null;
        reserve(day);
        s.limit = setTimeout(() => stop(s),5500);
        void offer(s).catch(() => stop(s));
        return true;
    }
    function before({detail:d}) {
        interrupt();
        shownFor = null;
        if (d?.yui15 && !d.replay && d.page === 'home') visit = {day:d.day,owner:owner()};
    }
    window.addEventListener('neko:tutorial-started', before);
    window.addEventListener('neko:yui15-finale-started', before);
    window.addEventListener('neko:tutorial-completed', ({detail:d}) => {
        if (d?.yui15 && !d.replay && d.endState?.completed && visit?.day === d.day) {
            // Declining the interruption exercise means the player is leaving
            // to answer the door. Keep the ordinary editor, with no prompt or greeting.
            if (d.quietReturn === true) {
                if (same(visit.owner)) {
                    shownFor = {uid:visit.owner.uid,name:visit.owner.name,date:new Date().toDateString(),quiet:true};
                }
                interrupt();
                return;
            }
            visit.done = true;
            reserve(d.day);
        }
    });
    window.addEventListener('neko:yui15-day-chat', ({detail:d}) => {
        if (d?.day === visit?.day && visit?.done && waiting?.day === d.day && d.day >= 2 && d.day <= 14 &&
            !start(d.day,d.branch,d.muted,d.textOnly === true)) interrupt();
    });
    window.addEventListener('neko:yui15-candy-chat', event => {
        const d = event.detail;
        if (typeof d?.sessionId !== 'string' || d.sessionId === lastCandy ||
            !d.sessionId.startsWith('icebreaker-day1-candy-') || d.sessionId.endsWith('-preview')) return;
        if (d.lanlanName === owner()?.name && start(1,d.branch,window.NekoYui15?.muted)) {
            lastCandy = d.sessionId;
            event.preventDefault();
        }
    });
    window.addEventListener('neko:yui15-curtain-chat', ({detail:d}) => {
        if (visit?.day === 15 && visit.done && waiting?.day === 15 && d?.uid === owner()?.uid &&
            !start(15,d.branch,window.NekoYui15?.muted)) interrupt();
    });
    window.addEventListener('neko:new-user-icebreaker-ended', () => {
        if (waiting?.day === 1 && !current) interrupt();
    });
    window.addEventListener('neko:yui15-after-close', ({detail:d}) => {
        const s = current;
        if (!s || d?.id !== s.id) return;
        if (d.reason === 'edit' || d.reason === 'picked') {
            if (!s.confirmed) { s.editing = true; return; }
            return stop(s,true);
        }
        stop(s);
    });
    window.addEventListener('neko:user-content-sent', () => {
        // A real submission wins, including a send during cover restoration.
        // The submitted turn, not a later one, may still consume a confirmed scene.
        if (current?.confirmed) stop(current, true);
        else interrupt();
    });
    window.addEventListener('neko-assistant-turn-start', e => {
        if (e.detail?.source !== 'new_user_icebreaker') interrupt();
    });
    for (const name of ['pagehide','neko:theater-before-draft','neko:voice-session-started',
        'neko:new-user-icebreaker-reset','neko-character-switch-settled','neko:tutorial-skipped',
        'neko:tutorial-ended-without-completion']) window.addEventListener(name, interrupt);
    for (const name of ['neko:action-scope-changed','chat-avatar-display-updated','neko:theater-stage','localechange']) {
        window.addEventListener(name, () => {
            if (current && !live(current)) interrupt();
        });
    }
    window.addEventListener('neko-character-switch-settled', () => { shownFor = null; });
    window.Yui15AfterChat = Object.freeze({
        get pending() { return !!waiting; },
        get presented() { return !shownFor?.quiet && this.suppressGreeting; },
        get suppressGreeting() {
            if (!shownFor || shownFor.date !== new Date().toDateString()) return false;
            const who = owner();
            return who?.uid === shownFor.uid && who?.name === shownFor.name;
        },
        get speaking() { return !!current?.speaking; },
    });
})();
