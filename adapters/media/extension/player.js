// Checking both choices pins the only visible video and its single native track.
// The observer starts after the companion accepts this specific document.
function visible(node) {
    if (!node.isConnected || document.hidden || !node.checkVisibility({
        checkOpacity: true, checkVisibilityCSS: true, opacityProperty: true, visibilityProperty: true,
    })) return false;
    const r = node.getBoundingClientRect();
    return Math.min(innerWidth, r.right) > Math.max(0, r.left)
        && Math.min(innerHeight, r.bottom) > Math.max(0, r.top);
}
// A new history entry may reuse both video and track.
const entry = window.navigation?.currentEntry;
// Keep a live collection. A site can reveal a second player on top of
// the first without changing its track, source or navigation entry.
const videos = document.getElementsByTagName("video");
// A modal makes the rest of the document inert. A covered bubble can
// still pass checkVisibility(). Consult only modal state, never dialog text.
const dialogs = document.getElementsByTagName("dialog");
function modalOpen() {
    for (const dialog of dialogs) if (dialog.matches(":modal")) return true;
    return false;
}

function solePlayer() {
    let found;
    for (const node of videos) {
        if (!visible(node)) continue;
        if (found) return null;
        found = node;
    }
    return found;
}
const video = solePlayer();
// A player can splice an ad into the same video and subtitle track. Ask
// only the selected player's nearest shell about explicit playback state.
// This local veto never authorizes another source or a later programme.
function intermission() {
    return video.closest(".html5-video-player")?.matches(".ad-showing, .ad-interrupting");
}
// When a wrapper enters fullscreen the bubble has to travel with it.
// A fullscreen <video> is a replaced element and cannot host visible HTML.
function surface() {
    const root = document.fullscreenElement;
    if (!root) return document.documentElement;
    return root !== video && root.contains(video) && visible(root) ? root : null;
}
if (!video || intermission() || modalOpen() || !surface()) return null;
function tracks() {
    return Array.from(video.textTracks).filter(t =>
        t.mode === "showing" && (t.kind === "subtitles" || t.kind === "captions"));
}
const shown = tracks();
if (shown.length !== 1 || video.error || video.ended || video.readyState < 1) return null;
// Pin the stream and source elements, never the address. A site can
// replace the source before the first media event reaches this listener.
const stream = video.srcObject;
// A MediaStream can retain its identity while its video tracks change.
// Pin references only, without depending on track order or audio changes.
const videoTracks = stream?.getVideoTracks ? new Set(stream.getVideoTracks()) : null;
const sources = Array.from(video.children || []).filter(node => node.localName === "source");
function sameSource() {
    if (video.ended || video.srcObject !== stream || writes.takeRecords().length) return false;
    if (videoTracks) {
        const now = stream.getVideoTracks();
        if (now.length !== videoTracks.size || now.some(t => !videoTracks.has(t))) return false;
    }
    let count = 0;
    for (const node of video.children || []) {
        if (node.localName === "source" && node !== sources[count++]) return false;
    }
    return count === sources.length;
}
const track = shown[0];
// Replacing a <track> file preserves TextTrack identity and mode in Chromium.
// Bind only its owner, never the address, complete cue list or another track.
const file = Array.from(video.children || []).find(node =>
    node.localName === "track" && node.track === track);
let fileState = file?.readyState;
if (file && fileState === file.ERROR) return null;
const name = crypto.randomUUID();
const lifetime = new AbortController();
let port, stopObserver, bubble, lastEnd, lastRate, offered = false;
const ticks = new Map();
function resetGap() {
    ticks.clear();
    hide();
    lastEnd = undefined;
    offered = false;
}

function hide() {
    if (!bubble) return;
    cancelAnimationFrame(bubble.paint);
    clearTimeout(bubble.timer);
    bubble.host?.remove();
    bubble = undefined;
}

function close() {
    if (lifetime.signal.aborted) return;
    lifetime.abort();
    clearTimeout(expire);
    chrome.runtime.onConnect.removeListener(accept);
    hide();
    ticks.clear();
    stopObserver?.();
    port?.disconnect();
}

function current() {
    if (!surface() || modalOpen() || window.navigation?.currentEntry !== entry || solePlayer() !== video || intermission() ||
        !sameSource() ||
        (file && (file.parentElement !== video || file.readyState !== fileState))) {
        close();
        return false;
    }
    const selected = tracks();
    return !lifetime.signal.aborted && video.ownerDocument === document
        && selected.length === 1 && selected[0] === track;
}

function sample(observation) {
    if (lifetime.signal.aborted) return;
    const { kind, seq, rate, cue, position } = observation;
    // Frames are guarded before reading. Pauses can also arrive directly.
    if (kind === "revoke" || (kind === "pause" && !current())) return close();
    const at = Date.now();
    if (kind !== "frame" || cue || rate !== lastRate) {
        resetGap();
        lastEnd = cue?.end;
    }
    lastRate = rate;
    // Only a tick in the uninterrupted gap AFTER a caption can authorize a line.
    // Keep just timing, never prior captions. A seek or new cue retires the gap.
    if (!offered && !cue && position >= lastEnd && position < lastEnd + 1.25 * rate) {
        ticks.set(seq, { at, position, rate, parent: surface() });
        if (ticks.size > 8) ticks.delete(ticks.keys().next().value);
    }
    port.postMessage({ ...observation, at });
}

// cuechange may be queued behind our message or either paint callback.
// Confirm the gap against the current player, without reading the next text.
function stillBlank() {
    try { return currentCue(track, video.currentTime) === null; }
    catch { return false; }
}

function present({ seq, line }) {
    const tick = ticks.get(seq);
    if (!tick || offered) return;
    const fresh = (reserveSeconds = 0) => {
        const age = Date.now() - tick.at;
        return age >= 0 && age + reserveSeconds * 1000 < 425 && ticks.get(seq) === tick
            && current() && tick.parent === surface()
            && !video.paused && !video.seeking && !video.ended && video.readyState >= 3
            && video.playbackRate === tick.rate && video.currentTime >= tick.position
            && video.currentTime + reserveSeconds * tick.rate < lastEnd + 1.25 * tick.rate
            && stillBlank();
    };
    if (!fresh()) return;
    offered = true;
    const item = bubble = { seq };
    // A native bubble can paint before the next frame acknowledges it.
    // Leave one nominal 60 Hz frame after the blank observer interval
    // and inside both deadlines. Count transport time already played.
    const frameSeconds = 1 / 60;
    const confirmedAt = lastEnd + (0.125 + frameSeconds) * tick.rate;
    const remaining = (confirmedAt - video.currentTime) * 1000 / tick.rate;
    if (remaining > 0) item.timer = setTimeout(schedule, Math.ceil(remaining));
    else schedule();

    function schedule() {
        if (bubble !== item) return;
        item.paint = requestAnimationFrame(() => {
            if (bubble !== item) return;
            if (!fresh(frameSeconds)) return hide();
            if (video.currentTime < confirmedAt) return schedule();
            insert();
        });
    }

    // A paint consumes the opportunity but says nothing about reading time.
    // The two ordered receipts let the host distinguish these outcomes.
    const needed = Math.min(1800, Math.max(320, 40 * Array.from(line).length));
    function checkBlank() {
        if (bubble !== item) return;
        const now = Date.now();
        const position = video.currentTime;
        const played = Math.floor(1000 * (position - item.position) / tick.rate);
        const age = now - item.at;
        // A missing paint interval, a stalled clock or a discontinuity cannot
        // be repaired by waiting longer. Native text is never read here.
        if (!onScreen() || !current() ||
            video.paused || video.seeking || video.ended || video.readyState < 3 ||
            video.playbackRate !== tick.rate || position < item.lastPosition ||
            now < item.lastFrame || now - item.lastFrame > 200 || Math.abs(played - age) > 150 ||
            track.activeCues?.length !== 0) return hide();
        item.lastFrame = now;
        item.lastPosition = position;
        // Require actual playback and visible time, not just a DOM insertion.
        if (!item.confirmed && age >= needed + 32 && played >= needed) {
            item.confirmed = true;
            port.postMessage({ kind: "shown", phase: "readable", seq, at: now, played });
        }
        item.paint = requestAnimationFrame(checkBlank);
    }

    function onScreen() {
        if (tick.parent !== surface() || modalOpen() || !visible(item.host) || !visible(item.tag)) return false;
        const box = item.tag.getBoundingClientRect();
        // The bubble is click-through, so elementFromPoint would skip it.
        // Use only open layers' geometry, including pointer-events:none.
        const overlaps = layer => {
            if (!visible(layer)) return false;
            const r = layer.getBoundingClientRect();
            return r.left < box.right && r.right > box.left && r.top < box.bottom && r.bottom > box.top;
        };
        for (const dialog of dialogs) if (dialog.matches("[open]") && overlaps(dialog)) return false;
        for (const popover of item.popovers) if (popover.matches?.(":popover-open") && overlaps(popover)) return false;
        const player = video.getBoundingClientRect();
        return box.left >= Math.max(0, player.left) && box.right <= Math.min(innerWidth, player.right)
            && box.top >= Math.max(0, player.top) && box.bottom <= Math.min(innerHeight, player.bottom);
    }

    function insert() {
        const host = item.host = document.createElement("div");
        host.dataset.nekoReaction = "";
        const bounds = video.getBoundingClientRect();
        const left = Math.max(0, bounds.left) + 12;
        const top = Math.max(0, bounds.top) + 12;
        const width = Math.min(360, Math.min(bounds.right, innerWidth) - left - 12);
        if (width < 64) return hide();
        host.style.cssText = "all:initial!important;position:fixed!important;pointer-events:none!important;"
            + "z-index:2147483647!important;display:block!important;"
            + "left:" + left + "px!important;top:" + top + "px!important;"
            + "max-width:" + width + "px!important;";
        const tag = item.tag = document.createElement("div");
        tag.style.cssText = "color:#fff;background:#221f35ee;padding:9px 14px;border-radius:14px;"
            + "font:600 16px/1.45 system-ui,sans-serif;overflow-wrap:anywhere;box-shadow:0 3px 14px #15102144";
        tag.textContent = line;
        host.attachShadow({ mode: "closed" }).append(tag);
        // Snapshot once per bubble and notice new popovers between receipts.
        item.popovers = new Set(document.querySelectorAll(":popover-open"));
        tick.parent.append(host);
        item.paint = requestAnimationFrame(() => {
            if (bubble !== item) return;
            if (!fresh() || !onScreen()) return hide();
            item.at = item.lastFrame = Date.now();
            item.position = item.lastPosition = video.currentTime;
            port.postMessage({ kind: "shown", phase: "mounted", seq, at: item.at });
            item.timer = setTimeout(hide, 2700);
            item.paint = requestAnimationFrame(checkBlank);
        });
    }
}

function accept(connection) {
    if (connection.name !== name || connection.sender?.id !== chrome.runtime.id) return;
    chrome.runtime.onConnect.removeListener(accept);
    port = connection;
    port.onDisconnect.addListener(close);
    if (!current()) return close();
    clearTimeout(expire); // The worker now owns the invitation timeout.
    let confirmed = false;
    port.onMessage.addListener(message => {
        try {
            if (message.kind === "confirm" && !confirmed && current()) {
                confirmed = true;
                port.postMessage({ kind: "selected" });
            } else if (message.kind === "begin" && confirmed && !stopObserver && current()) {
                // Piggyback on the existing observer. A stalled page must
                // not look like a paused player just because the worker runs.
                let nextPulse = 0;
                stopObserver = observeVisibleCues(video, track, sample, current, () => {
                    const now = Date.now();
                    if (now >= nextPulse) {
                        nextPulse = now + 10000;
                        port.postMessage({ kind: "observing", at: now });
                    }
                });
                if (lifetime.signal.aborted) stopObserver();
            } else if (message.kind === "cancel") {
                ticks.delete(message.seq);
                if (bubble?.seq === message.seq) hide();
            } else if (message.kind === "line" && stopObserver) present(message);
            else close();
        } catch { close(); }
    });
    // A withdrawn choice can disconnect before this handler is called.
    try { port.postMessage({ kind: "bound" }); }
    catch { close(); }
}

// A source or track replacement while waiting for ready invalidates the choice.
const expire = setTimeout(close, 12000);
const options = { signal: lifetime.signal };
if (videoTracks) {
    const changed = event => { if (event.track?.kind === "video") close(); };
    stream.addEventListener("addtrack", changed, options);
    stream.addEventListener("removetrack", changed, options);
}
const writes = new MutationObserver(close);
for (const node of [video, ...sources]) {
    writes.observe(node, { attributes: true, attributeFilter: ["src"] });
}
lifetime.signal.addEventListener("abort", () => writes.disconnect(), { once: true });
if (file) {
    // A settled track can receive a same-value src write without reloading.
    // Only guard writes during an unfinished first load, before it is pinned.
    let loading;
    if (fileState === file.LOADING) {
        loading = new MutationObserver(close);
        loading.observe(file, { attributes: true, attributeFilter: ["src"] });
        lifetime.signal.addEventListener("abort", () => loading.disconnect(), { once: true });
    }
    file.addEventListener("load", () => {
        if (fileState !== file.LOADING || loading.takeRecords().length) return close();
        loading.disconnect();
        fileState = file.LOADED;
    }, options);
    file.addEventListener("error", close, options);
}
for (const event of ["loadstart", "emptied", "abort", "error", "ended"]) video.addEventListener(event, close, options);
window.addEventListener("pagehide", close, options);
window.navigation?.addEventListener("currententrychange", close, options);
document.addEventListener("beforetoggle", event => {
    if (event.newState === "open") bubble?.popovers?.add(event.target);
}, { ...options, capture: true });
document.addEventListener("fullscreenchange", () => {
    resetGap();
    if (!current()) close();
}, options);
document.addEventListener("visibilitychange", close, options);
video.textTracks.addEventListener("change", () => { if (!current()) close(); }, options);
chrome.runtime.onConnect.addListener(accept);
return name;
