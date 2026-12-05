/*
 * Song mood for the track that is audible right now.
 *
 * When a track becomes audible, ask the backend once (POST /api/music/mood)
 * for its whole-track mood. The backend caches by track, so a resume or a
 * second window costs no further model call. Only title, artist, NetEase id
 * and tags are sent: never a signed media URL, cover, playback id or chat.
 * Replies never wait for this; the listening expression simply starts with
 * the default pose and switches once a confident mood arrives.
 *
 * Reads the player through window.getMusicPlaybackSnapshot(); without it this
 * file stays idle.
 */
(function () {
    'use strict';
    if (window.nekoMusicMood) return;

    const REQUEST_TIMEOUT_MS = 21000;
    const MIN_CONFIDENCE = 0.6;
    const RETRY_DELAY_MS = 20000;
    const MAX_RETRIES = 3;
    let key = '', controller = null, result = null, state = 'idle';
    let changedAt = Date.now(), playbackId = '', retryTimer = null;

    function describe(track) {
        if (!track || typeof track !== 'object') return null;
        const id = Number(track.neteaseId);
        const neteaseId = Number.isSafeInteger(id) && id > 0 ? id : null;
        const name = String(track.name || '').slice(0, 200);
        const artist = String(track.artist || '').slice(0, 200);
        if (!neteaseId && !name) return null;
        const tags = Array.isArray(track.tags)
            ? track.tags.slice(0, 12).map(tag => String(tag).slice(0, 60)).filter(Boolean)
            : [];
        return { name, artist, netease_id: neteaseId, tags };
    }

    // The endpoint spends model quota, so it takes the shared local-mutation token.
    async function mutationHeaders(refresh) {
        const headers = { 'Content-Type': 'application/json' };
        const security = window.nekoLocalMutationSecurity;
        if (security && typeof security.getMutationHeaders === 'function') {
            try {
                if (refresh && typeof security.refreshToken === 'function') await security.refreshToken();
                Object.assign(headers, await security.getMutationHeaders());
            } catch (_) { /* the endpoint answers csrf_validation_failed; retried once below */ }
        }
        return headers;
    }

    async function requestMood(body, signal) {
        for (let attempt = 0; attempt < 2; attempt++) {
            const response = await fetch('/api/music/mood', {
                method: 'POST', headers: await mutationHeaders(attempt > 0),
                body: JSON.stringify(body), signal
            });
            let data = null;
            try { data = await response.json(); } catch (_) { data = null; }
            if (attempt === 0 && data && data.error_code === 'csrf_validation_failed') continue;
            if (!response.ok) throw new Error('classification unavailable');
            return data;
        }
        throw new Error('classification unavailable');
    }

    function notify() {
        window.dispatchEvent(new CustomEvent('neko-music-mood-change'));
    }

    // A rate-limited or failed request is not an answer: ask again for the
    // same track a little later, a few times at most. Timeouts and model
    // failures come back as answers the backend already caches for a while.
    function retryLater(token, body, attempt) {
        if (attempt >= MAX_RETRIES) return;
        retryTimer = window.setTimeout(() => {
            retryTimer = null;
            if (key === token) request(token, body, attempt + 1);
        }, RETRY_DELAY_MS);
    }

    function request(token, body, attempt) {
        const abort = new AbortController();
        controller = abort;
        const timer = window.setTimeout(() => abort.abort(), REQUEST_TIMEOUT_MS);
        requestMood(body, abort.signal).then(data => {
            if (controller !== abort || key !== token || abort.signal.aborted) return;
            result = data && typeof data === 'object' ? data : null;
            state = result ? 'ready' : 'unavailable'; changedAt = Date.now();
            if (result && result.reason === 'rate_limited') retryLater(token, body, attempt);
        }).catch(() => {
            if (controller !== abort) return;
            state = 'unavailable'; changedAt = Date.now();
            if (key === token && !abort.signal.aborted) retryLater(token, body, attempt);
        }).finally(() => {
            window.clearTimeout(timer);
            if (controller === abort) notify();
        });
    }

    function sync() {
        let snapshot = null;
        try { snapshot = window.getMusicPlaybackSnapshot?.() || null; } catch (_) { snapshot = null; }
        const body = snapshot && snapshot.audible ? describe(snapshot.track) : null;
        const nextKey = body ? JSON.stringify([String(snapshot.playbackId || ''), body]) : '';
        if (nextKey === key) return;
        if (controller) controller.abort();
        controller = null;
        if (retryTimer) { window.clearTimeout(retryTimer); retryTimer = null; }
        key = nextKey; result = null;
        playbackId = body ? String(snapshot.playbackId || '') : '';
        state = key ? 'pending' : 'idle'; changedAt = Date.now();
        notify();
        if (key) request(key, body, 0);
    }

    function category() {
        return result && typeof result.confidence === 'number' && result.confidence >= MIN_CONFIDENCE
            && typeof result.category === 'string' ? result.category : 'unknown';
    }

    window.nekoMusicMood = {
        sync,
        category,
        snapshot: () => ({ state, changedAt, result, playbackId })
    };
    window.addEventListener('neko-music-playback-change', sync);
    const timer = window.setInterval(sync, 1000);
    window.addEventListener('pagehide', event => {
        if (event.persisted) return;
        if (controller) controller.abort();
        if (retryTimer) window.clearTimeout(retryTimer);
        window.clearInterval(timer);
    });
})();
