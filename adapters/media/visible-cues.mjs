// Only the selected, visible native track. No lookup of the full cue list,
// video address, media bytes, page text or past/future captions.
function currentCue(track, position) {
    const active = track.activeCues;
    if (!active || !Number.isSafeInteger(active.length) || active.length < 0) return undefined;
    let match = null;
    for (let i = 0; i < active.length; i++) {
        const cue = active[i];
        if (!cue) return undefined;
        const { startTime: start, endTime: end } = cue;
        if (!Number.isFinite(start) || start < 0 || !Number.isFinite(end) || end <= start) {
            return undefined;
        }
        if (position < start || position >= end) continue;
        if (match) return undefined;
        match = cue;
    }
    return match; // null means no caption (never proof of silence), undefined means unknown.
}

export function observeVisibleCues(video, track, emit, checkSource = null, observed = null) {
    if (typeof HTMLVideoElement === "undefined" || !(video instanceof HTMLVideoElement)
        || typeof emit !== "function") {
        throw new TypeError("A selected video and a synchronous sink are required");
    }
    if (checkSource !== null && typeof checkSource !== "function") throw new TypeError("Invalid source guard");
    const doc = video.ownerDocument;
    const tracks = video.textTracks;
    const keys = new WeakMap();
    const lifetime = new AbortController();
    let nextKey = 0;
    let seq = 0;
    let live = false;
    let waiting = false;
    let heldAt = null;
    let timer;

    function selected() {
        return video.isConnected && video.ownerDocument === doc && !doc.hidden
            && !video.error && video.readyState > 0 && tracks === video.textTracks
            && track?.mode === "showing" && ["captions", "subtitles"].includes(track.kind)
            && Array.prototype.includes.call(tracks, track);
    }
    if (!selected()) throw new TypeError("A visible caption source on this video is required");

    function detach() {
        clearInterval(timer);
        lifetime.abort();
    }

    function send(kind, position = 0, rate = 1, cue = null) {
        live = kind === "resume" || kind === "frame";
        if (live) heldAt = null;
        try {
            const frame = { kind, seq: ++seq, position, rate, cue };
            if (kind === "pause" && heldAt !== null) frame.hold = true;
            emit(frame);
        } catch (error) {
            detach();
            throw error;
        }
    }

    function stop() {
        if (lifetime.signal.aborted) return;
        detach();
        send("revoke");
    }

    function pause(still = false) {
        if (lifetime.signal.aborted) return;
        // A viewer can freeze a moment to ask about it. A seek while
        // already paused must still invalidate the earlier receipt.
        const hold = still && video.paused && !video.seeking && !video.ended
            && !waiting && video.readyState >= 3 && Number.isFinite(video.currentTime);
        if (!live && heldAt === null) return;
        if (!live && hold && video.currentTime === heldAt) return;
        heldAt = live && hold ? video.currentTime : null;
        send("pause");
    }

    function sample() {
        if (lifetime.signal.aborted) return;
        // Reject a replaced player even while playback is paused.
        if (!selected() || (checkSource && !checkSource())) return stop();
        if (waiting || video.paused || video.seeking || video.ended || video.readyState < 3) {
            return pause(true);
        }
        const position = video.currentTime;
        const rate = video.playbackRate;
        if (!Number.isFinite(position) || position < 0 || !Number.isFinite(rate) || rate <= 0 || rate > 16) {
            return pause();
        }

        const active = currentCue(track, position);
        if (active === undefined) return pause();
        let cue = null;
        if (active) {
            // Keep plain text only. In particular a WebVTT timestamp tag can
            // divide one active cue into words that have yet to be revealed.
            const raw = active.text;
            if (typeof raw !== "string" || raw.length > 512 || raw.includes("<")) return pause();
            // Native WebVTT exposes the encoded source in .text. Ask the
            // browser for the rendered string, never insert its fragment.
            let text = raw;
            if (raw.includes("&")) {
                try { text = active.getCueAsHTML().textContent; }
                catch { return pause(); }
            }
            if (typeof text !== "string" || !text.trim() || text.length > 512) return pause();
            if (!keys.has(active)) keys.set(active, String(++nextKey));
            cue = { key: keys.get(active), text, start: active.startTime, end: active.endTime };
        }
        send(live ? "frame" : "resume", position, rate, cue);
    }

    const on = (target, name, fn) => target.addEventListener(name, fn, { signal: lifetime.signal });
    for (const event of ["emptied", "loadstart", "abort", "error"]) on(video, event, stop);
    on(video, "pause", () => pause(true));
    for (const event of ["seeking", "ended"]) on(video, event, () => pause());
    for (const event of ["playing", "canplay", "seeked"]) {
        on(video, event, () => { waiting = false; sample(); });
    }
    on(video, "waiting", () => { waiting = true; pause(); });
    on(video, "ratechange", sample);
    on(track, "cuechange", sample);
    on(tracks, "change", sample);
    on(tracks, "removetrack", event => event.track === track ? stop() : sample());
    on(doc, "visibilitychange", sample);
    on(doc.defaultView, "pagehide", stop);

    function poll() {
        // Publish clock changes first. A resumed player must not send
        // a heartbeat for the previous pause ahead of its first frame.
        sample();
        if (!lifetime.signal.aborted) observed?.();
    }

    timer = setInterval(poll, 125);
    poll();
    return stop;
}
