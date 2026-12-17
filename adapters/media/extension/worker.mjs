// A click creates a single document-bound channel. No page messages, storage,
// background tab enumeration, network discovery, reconnect or replay queue.
const HOST = "ws://127.0.0.1:48911/ws/companion/visible";
const panels = new Set();
let active, status = "idle";

function announce(next) {
    status = next;
    const text = next === "sharing" ? "●" : next === "connecting" ? "…" : next === "idle" ? "" : "!";
    chrome.action.setBadgeText({ text });
    chrome.action.setTitle({ title: chrome.i18n.getMessage(next) });
    for (const panel of panels) {
        // The popup may have closed just before its disconnect event.
        try { panel.postMessage(next); }
        catch { panels.delete(panel); }
    }
}

function stop(run, next = "idle") {
    if (active !== run) return;
    active = null;
    clearTimeout(run.timeout);
    clearInterval(run.idle);
    run.port?.disconnect();
    run.socket?.close();
    announce(next);
}

function send(run, message) {
    if (active !== run) return;
    const ws = run.socket;
    // Adjacent cuechange/timer samples can share one browser write. Allow a
    // short burst only, with no application queue or catch-up after a stall.
    const now = Date.now();
    if (!ws.bufferedAmount) run.drainedAt = now;
    if (ws.readyState !== WebSocket.OPEN || ws.bufferedAmount > 4096 || now - run.drainedAt > 300) {
        return stop(run, "offline");
    }
    try { ws.send(JSON.stringify(message)); }
    catch { stop(run, "offline"); }
}

function open(run) {
    const ws = run.socket = new WebSocket(HOST);
    ws.onclose = ws.onerror = () => stop(run, "offline");
    ws.onopen = () => {
        if (Date.now() >= run.deadline) return stop(run, "offline");
        send(run, { kind: "start", captions: true, analysis: true });
    };
    ws.onmessage = ({ data }) => {
        if (active !== run) return;
        try {
            if (typeof data !== "string" || data.length > 2048) return stop(run, "offline");
            const reply = JSON.parse(data);
            if (!run.ready) {
                if (reply.kind !== "ready" || Object.keys(reply).length !== 1 || Date.now() >= run.deadline) {
                    return stop(run, "offline");
                }
                run.ready = true;
                clearTimeout(run.timeout);
                run.port.postMessage({ kind: "begin" });
                announce("sharing");
                run.idle = setInterval(() => {
                    if (run.paused) send(run, { kind: "idle" });
                }, 10000);
                return;
            }
            if (!Number.isSafeInteger(reply.seq) || reply.seq < 1 || reply.seq > run.seq) {
                return stop(run, "offline");
            }
            if (reply.kind === "cancel" && Object.keys(reply).length === 2) {
                run.port.postMessage(reply);
            } else if (reply.kind === "line" && Object.keys(reply).length === 3 &&
                    typeof reply.line === "string" && reply.line.trim() && reply.line.length <= 256) {
                run.port.postMessage(reply);
            } else stop(run, "offline");
        } catch { stop(run, "offline"); }
    };
}

function forward(run, frame) {
    if (active !== run) return;
    if (frame.kind === "selected") {
        if (!run.socket) return open(run);
        return stop(run, "unsupported");
    }
    const age = Date.now() - frame.at;
    if (!run.ready || !Number.isSafeInteger(frame.at) || age < 0 || age > 300) {
        return stop(run, "offline");
    }
    if (frame.kind === "shown") return send(run, frame);
    if (!["resume", "frame", "pause"].includes(frame.kind) || frame.seq !== run.seq + 1) {
        return stop(run, "offline");
    }
    run.seq = frame.seq;
    run.paused = frame.kind === "pause";
    send(run, frame);
}

async function start() {
    if (active) return;
    const run = active = { seq: 0, paused: true, ready: false };
    announce("connecting");
    run.deadline = Date.now() + 10000;
    run.timeout = setTimeout(() => stop(run, "offline"), 10000);
    try {
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (active !== run) return;
        if (!tab?.id || !Number.isInteger(tab.windowId) || tab.incognito !== false) return stop(run, "unsupported");
        run.tabId = tab.id;
        run.windowId = tab.windowId;
        const [target] = await chrome.scripting.executeScript({
            target: { tabId: tab.id }, world: "ISOLATED",
            files: ["observe.js"],
        });
        if (active !== run) return;
        if (target?.frameId !== 0 || !target.documentId || !target.result) return stop(run, "unsupported");
        const [selected] = await chrome.tabs.query({ active: true, windowId: tab.windowId });
        if (active !== run) return;
        if (selected?.id !== tab.id) return stop(run);
        const port = run.port = chrome.tabs.connect(tab.id, { documentId: target.documentId, name: target.result });
        port.onDisconnect.addListener(() => stop(run));
        port.onMessage.addListener(frame => {
            try { forward(run, frame); }
            catch { stop(run, "offline"); }
        });
    } catch { stop(run, "unsupported"); }
}

// Some windows keep reporting a visible document when the active tab
// changes. Pin the original tab independently of the page's visibility.
chrome.tabs.onActivated.addListener(({ tabId, windowId }) => {
    if (active && (!active.tabId || (windowId === active.windowId && tabId !== active.tabId))) stop(active);
});
chrome.tabs.onDetached.addListener(tabId => {
    if (active?.tabId === tabId) stop(active);
});

chrome.runtime.onConnect.addListener(panel => {
    if (panel.name !== "panel" || panel.sender?.id !== chrome.runtime.id ||
            panel.sender.url !== chrome.runtime.getURL("popup.html") || panel.sender.tab?.incognito) return;
    panels.add(panel);
    panel.onDisconnect.addListener(() => panels.delete(panel));
    panel.onMessage.addListener(message => {
        if (message.kind === "stop" && active) stop(active);
        if (message.kind === "start" && message.captions === true && message.analysis === true &&
            Object.keys(message).length === 3) void start();
    });
    panel.postMessage(status);
});
chrome.action.setBadgeBackgroundColor({ color: "#6142ae" });
announce("idle");
