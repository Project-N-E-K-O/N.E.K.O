/*
 * One observation of the avatar's listening expression, taken right before a
 * typed message is sent while music is audible. The backend offers it to the
 * reply only through the toolkit tool's music.status action and revalidates
 * it against the player's state when the action runs.
 *
 * In the Electron chat window the model lives in another window: the request
 * crosses over the existing chat-mirror bridge (window.__nekoBroadcastChatMirror
 * out, the 'neko:listening-context' event in) and waits at most
 * RESPONSE_WAIT_MS. No storage, polling or model calls.
 *
 * Without the music snapshot API (window.getMusicPlaybackSnapshot) nothing is
 * captured.
 */
(function () {
    'use strict';
    if (window.nekoListeningContext) return;

    const RESPONSE_WAIT_MS = 150;
    const MAX_PACKET_AGE_MS = 30000;
    const EXPRESSION = /^expressions\/listening(?:-(joyful|tender|calm|sad|intense))?\.exp3\.json$/;
    // Non-standard hand parameter ids are only known for these audited rigs.
    const YUI_RIGS = ['yui-origin', 'yui-lolita', 'yui-sister'];
    const pending = new Map(), captures = new WeakMap();
    let revision = 0, key = '';

    function character() { return String(window.lanlan_config?.lanlan_name || ''); }

    function playback() {
        let state = null;
        try { state = window.getMusicPlaybackSnapshot?.() || null; } catch (_) { state = null; }
        const next = state && state.audible ? String(state.playbackId || '') : '';
        if (next !== key) {
            key = next; revision++;
            for (const job of pending.values()) job.finish(null);
        }
        return next ? state : null;
    }

    function parameter(core, id) {
        try {
            const value = core.getParameterValueById(id);
            return typeof value === 'number' && Number.isFinite(value) ? value : null;
        } catch (_) { return null; }
    }

    function headVisible(manager, model) {
        let rect = null;
        try { rect = manager.getHeadScreenRectInfo?.()?.rect || null; } catch (_) { rect = null; }
        return !!(model && model.visible !== false && model.renderable !== false
            && !(typeof model.worldAlpha === 'number' && model.worldAlpha <= 0.1)
            && document.visibilityState === 'visible' && rect && rect.width >= 4 && rect.height >= 4
            && rect.left + rect.width > 0 && rect.top + rect.height > 0
            && rect.left < window.innerWidth && rect.top < window.innerHeight);
    }

    // What the model shows now. Only the expression this feature put on, and
    // only while it is the visible transient expression, counts as evidence.
    function observe(requestId) {
        const playing = playback();
        if (!playing) return null;
        window.nekoMusicMood?.sync();
        const listening = window.nekoMusicListening?.snapshot?.();
        const manager = window.live2dManager;
        const model = manager?.currentModel;
        const core = model?.internalModel?.coreModel;
        const facts = [];
        let expression = null;
        if (listening && listening.source === 'music' && listening.playbackId === playing.playbackId
            && EXPRESSION.test(listening.expression || '') && core
            && typeof core.getParameterValueById === 'function' && headVisible(manager, model)) {
            expression = listening.expression;
            const mouth = parameter(core, 'ParamMouthForm');
            const tilt = parameter(core, 'ParamAngleZ');
            if (mouth !== null && mouth >= 0.35) facts.push('smile');
            if (mouth !== null && mouth <= -0.5) facts.push('sad_face');
            if (tilt !== null && Math.abs(tilt) >= 6) facts.push('head_tilt');
            if (YUI_RIGS.includes(manager.modelName)) {
                if ((parameter(core, 'Param76') || 0) >= 0.8) facts.push('hand_near_mouth');
                if ((parameter(core, 'Param74') || 0) >= 0.8) facts.push('heart_hands');
                if ((parameter(core, 'Param75') || 0) >= 0.8 || (parameter(core, 'Param77') || 0) >= 0.8) facts.push('raised_palm');
            }
        }
        return {
            version: 1,
            request_id: requestId,
            character_name: character(),
            captured_at: Date.now(),
            playback_id: String(playing.playbackId || ''),
            expression,
            facts
        };
    }

    function remember(snapshot) {
        if (snapshot) captures.set(snapshot, revision);
        return snapshot;
    }

    function capture(requestId) {
        const playing = playback();
        if (!playing || !character() || typeof requestId !== 'string' || !requestId) return Promise.resolve(null);
        if (window.live2dManager?.currentModel) return Promise.resolve(remember(observe(requestId)));
        if (typeof window.__nekoBroadcastChatMirror !== 'function' || !window.crypto?.randomUUID) {
            return Promise.resolve(null);
        }
        return new Promise(resolve => {
            const nonce = window.crypto.randomUUID();
            const job = {
                character: character(), playbackId: String(playing.playbackId || ''), requestId,
                finish(value) {
                    window.clearTimeout(job.timer);
                    pending.delete(nonce);
                    resolve(remember(value));
                }
            };
            job.timer = window.setTimeout(() => job.finish(null), RESPONSE_WAIT_MS);
            pending.set(nonce, job);
            window.__nekoBroadcastChatMirror({
                type: 'listening_context_request', nonce, requestId,
                playbackId: job.playbackId, characterName: job.character
            });
        });
    }

    window.addEventListener('neko:listening-context', ({ detail: data }) => {
        if (!data || typeof data.nonce !== 'string' || data.nonce.length > 100) return;
        if (data.type === 'listening_context_request') {
            if (!character() || data.characterName !== character()) return;
            if (!window.live2dManager?.currentModel || typeof data.requestId !== 'string' || data.requestId.length > 128) return;
            const snapshot = observe(data.requestId);
            window.__nekoBroadcastChatMirror?.({
                type: 'listening_context_response', target: data.sender, nonce: data.nonce,
                characterName: character(),
                snapshot: snapshot && snapshot.playback_id === data.playbackId ? snapshot : null
            });
        } else if (data.type === 'listening_context_response') {
            const job = pending.get(data.nonce);
            if (!job || data.characterName !== job.character) return;
            const current = playback(), value = data.snapshot;
            const age = value ? Date.now() - value.captured_at : -1;
            job.finish(character() === job.character && current && String(current.playbackId || '') === job.playbackId
                && value && value.character_name === job.character && value.playback_id === job.playbackId
                && value.request_id === job.requestId && age >= 0 && age < 1000 ? value : null);
        }
    });
    window.addEventListener('neko-music-playback-change', playback);
    window.addEventListener('pagehide', () => { for (const job of pending.values()) job.finish(null); });

    window.nekoListeningContext = {
        async capture(requestId) {
            try { return await capture(requestId); } catch (_) { return null; }
        },
        // The captured packet, if the same track is still audible.
        forMessage(snapshot) {
            const current = playback();
            return snapshot && snapshot.character_name === character() && captures.get(snapshot) === revision
                && current && String(current.playbackId || '') === snapshot.playback_id
                && Date.now() - snapshot.captured_at <= MAX_PACKET_AGE_MS ? snapshot : null;
        }
    };
})();
