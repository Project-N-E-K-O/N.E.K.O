import { openPairedChannel } from "./paired-channel.mjs";
import { importPairing, loadPairing, savePairing, forgetPairing } from "./pairing-store.mjs";

// The two checkboxes pin one player. Only the subsequent click on the
// named role can start sharing. No reconnect or automatic reselection.
const HOST = "ws://127.0.0.1:48911/ws/companion/visible";
const panels = new Set();
let active, status = "idle", paired = false;

function update(panel) {
    const state = { status, paired };
    if (status === "preview") {
        if (active.panel === panel) {
            state.role = active.role;
            state.invitation = active.invitation;
        } else state.status = "reselect";
    }
    if (status === "sharing" || status === "connecting") state.role = active.role;
    try { panel.postMessage(state); }
    catch { panels.delete(panel); }
}

function announce(next) {
    status = next;
    const text = next === "sharing" ? "●" : ["checking", "connecting"].includes(next) ? "…"
        : ["idle", "unpaired", "preview"].includes(next) ? "" : "!";
    chrome.action.setBadgeText({ text });
    chrome.action.setTitle({ title: chrome.i18n.getMessage(next === "sharing" ? "name" : next) });
    for (const panel of panels) update(panel);
}

function stop(run, next = "idle") {
    if (active !== run) return;
    active = null;
    clearTimeout(run.timeout);
    run.choice?.port?.disconnect();
    (run.socket || run.transport)?.close();
    announce(next);
}

function deadline(run, ms, failure) {
    clearTimeout(run.timeout);
    run.deadline = Date.now() + ms;
    run.timeout = setTimeout(() => stop(run, failure), ms);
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

function validPreview(reply) {
    return reply.kind === "preview" && Object.keys(reply).length === 4 &&
        typeof reply.role === "string" && reply.role.trim() &&
        typeof reply.invitation === "string" && /^[a-f0-9]{32}$/.test(reply.invitation) &&
        Number.isInteger(reply.expiresIn) && reply.expiresIn > 0 && reply.expiresIn <= 60000;
}

async function receive(run, data) {
    if (active !== run) return;
    if (typeof data !== "string" || data.length > 2048) return stop(run, "offline");
    const reply = JSON.parse(data);
    const reselect = reply.kind === "reselect" && Object.keys(reply).length === 1;
    if (status === "checking") {
        if (Date.now() >= run.deadline || (!reselect && !validPreview(reply))) return stop(run, "offline");
        const expires = reselect ? 0 : Date.now() + reply.expiresIn;
        if (run.newKey) {
            // The first authenticated business reply completes pairing. Even
            // a missing invitation is a successful pairing, never consent.
            run.saving = true;
            try { await savePairing(run.newKey); }
            catch { return stop(run, "storageError"); }
            run.newKey = null;
            run.saving = false;
            paired = true;
            // Storage completion survives the preview's timeout, consent does not.
            if (active !== run) {
                if (!active) announce("reselect");
                return;
            }
        }
        if (reselect || run.closed || Date.now() >= expires) return stop(run, "reselect");
        run.role = reply.role;
        run.invitation = reply.invitation;
        deadline(run, expires - Date.now(), "reselect");
        return announce("preview");
    }
    // Never silently replace the role which the user saw.
    if (reselect || reply.kind === "preview") return stop(run, "reselect");
    if (!run.ready) {
        if (!run.requested || reply.kind !== "ready" || Object.keys(reply).length !== 1 ||
                Date.now() >= run.deadline) return stop(run, "reselect");
        run.ready = true;
        // Leave the startup deadline armed until the player actually observes.
        run.choice.port.postMessage({ kind: "begin" });
        return;
    }
    if (!Number.isSafeInteger(reply.seq) || reply.seq < 1 || reply.seq > run.seq) return stop(run, "offline");
    if (reply.kind === "cancel" && Object.keys(reply).length === 2) {
        run.choice.port.postMessage(reply);
    } else if (reply.kind === "line" && Object.keys(reply).length === 3 &&
            typeof reply.line === "string" && reply.line.trim() && reply.line.length <= 256) {
        run.choice.port.postMessage(reply);
    } else stop(run, "offline");
}

async function preview(panel, code) {
    if (active) return;
    const run = active = { panel, seq: 0, paused: true };
    announce("checking");
    deadline(run, 10000, "offline");
    try {
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (active !== run) return;
        if (!tab?.id || !Number.isInteger(tab.windowId) || tab.incognito !== false) return stop(run, "unsupported");
        run.tabId = tab.id;
        run.windowId = tab.windowId;
        let key;
        if (code === undefined) {
            try { key = await loadPairing(); }
            catch { return stop(run, "storageError"); }
        } else {
            try { key = run.newKey = await importPairing(code); }
            catch { return stop(run, "badPairing"); }
        }
        if (active !== run) return;
        if (!key) {
            paired = false;
            return stop(run, "unpaired");
        }
        paired = !run.newKey;
        run.transport = new WebSocket(HOST);
        const socket = await openPairedChannel(run.transport, key);
        if (active !== run) return socket.close();
        run.socket = socket;
        socket.onclose = socket.onerror = () => {
            if (run.saving) run.closed = true;
            else stop(run, run.newKey ? "badPairing" : "offline");
        };
        socket.onmessage = ({ data }) => {
            if (run.saving) { run.closed = true; return; }
            receive(run, data).catch(() => stop(run, "offline"));
        };
    } catch { stop(run, run.newKey ? "badPairing" : "offline"); }
}

function forward(run, frame) {
    if (active !== run) return;
    if (frame.kind === "selected") {
        if (status !== "connecting" || run.requested || Date.now() >= run.deadline) return stop(run, "reselect");
        run.requested = true;
        return send(run, { kind: "start", invitation: run.invitation, captions: true, analysis: true });
    }
    const now = Date.now();
    const age = now - frame.at;
    if (!run.ready || now >= run.deadline || !Number.isSafeInteger(frame.at) || age < 0 || age >= 300) {
        return stop(run, "offline");
    }
    if (frame.kind === "observing") {
        // A live player reports every ten seconds, even while paused.
        deadline(run, 15000, "offline");
        if (status === "connecting") return announce("sharing");
        if (run.paused) send(run, { kind: "idle" });
        return;
    }
    if (frame.kind === "shown") return send(run, frame);
    if (!["resume", "frame", "pause"].includes(frame.kind) || frame.seq !== run.seq + 1) {
        return stop(run, "offline");
    }
    // The first resume transfers ownership from built-in viewing. Never
    // enqueue it behind an earlier write that hasn't drained yet.
    if (!run.seq && frame.kind === "resume" && run.socket.bufferedAmount) return stop(run, "offline");
    run.seq = frame.seq;
    run.paused = frame.kind === "pause";
    send(run, frame);
}

async function choose(run, message) {
    // Withdrawing either choice releases the old player, including an
    // in-flight connection. Rechecking binds a new one on the same invite.
    const previous = run.choice;
    run.choice = null;
    previous?.port?.disconnect();
    if (message.captions !== true || message.analysis !== true) return;
    const choice = run.choice = { revision: message.revision };
    const current = () => active === run && run.choice === choice;
    try {
        // A slow tab check must not delay connecting the player to its
        // cancellation path. Only enable the button once both are ready.
        const tabCheck = chrome.tabs.query({ active: true, lastFocusedWindow: true }).catch(() => []);
        const [target] = await chrome.scripting.executeScript({
            target: { tabId: run.tabId }, world: "ISOLATED", injectImmediately: true,
            files: ["observe.js"],
        });
        if (target?.frameId !== 0 || !target.documentId || !target.result) {
            if (current()) stop(run, "unsupported");
            return;
        }
        // Even a late selection should release its local listeners promptly.
        const port = choice.port = chrome.tabs.connect(run.tabId, {
            documentId: target.documentId, name: target.result,
        });
        if (!current()) return port.disconnect();
        port.onDisconnect.addListener(() => { if (current()) stop(run, "reselect"); });
        port.onMessage.addListener(async frame => {
            if (!current()) return;
            try {
                if (frame.kind === "bound") {
                    const [tab] = await tabCheck;
                    if (!current()) return;
                    if (tab?.id !== run.tabId || tab.windowId !== run.windowId) return stop(run, "reselect");
                    if (status !== "preview" || choice.bound || Date.now() >= run.deadline) return stop(run, "reselect");
                    choice.bound = true;
                    run.panel.postMessage({ kind: "bound", invitation: run.invitation, revision: choice.revision });
                } else forward(run, frame);
            } catch { stop(run, "offline"); }
        });
    } catch { if (current()) stop(run, "unsupported"); }
}

async function start(run, message) {
    const choice = run.choice;
    if (!choice?.bound || message.revision !== choice.revision) return;
    announce("connecting");
    deadline(run, Math.min(10000, run.deadline - Date.now()), "reselect");
    try {
        const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
        if (active !== run) return;
        if (tab?.id !== run.tabId || tab.windowId !== run.windowId) return stop(run, "reselect");
        // Recheck the pinned player, never pick another one on this click.
        choice.port.postMessage({ kind: "confirm" });
    } catch { stop(run, "reselect"); }
}

// Some windows keep reporting a visible document when the active tab
// changes. Pin the original tab independently of the page's visibility.
chrome.tabs.onActivated.addListener(({ tabId, windowId }) => {
    if (active?.panel && (!active.tabId || (windowId === active.windowId && tabId !== active.tabId))) stop(active);
});
chrome.tabs.onDetached.addListener(tabId => {
    if (active?.tabId === tabId) stop(active);
});

async function forget() {
    if (active) stop(active);
    const run = active = {};
    announce("checking");
    try {
        await forgetPairing();
        paired = false;
        stop(run, "unpaired");
    } catch { stop(run, "storageError"); }
}

chrome.runtime.onConnect.addListener(panel => {
    if (panel.name !== "panel" || panel.sender?.id !== chrome.runtime.id ||
            panel.sender.url !== chrome.runtime.getURL("popup.html") || panel.sender.tab?.incognito) return;
    panels.add(panel);
    panel.onDisconnect.addListener(() => {
        panels.delete(panel);
        if (active?.panel === panel && ["preview", "checking"].includes(status)) stop(active);
    });
    panel.onMessage.addListener(message => {
        if (message.kind === "forget" && (paired || status === "storageError")) return void forget();
        if (message.kind === "stop" && active) return stop(active);
        if (message.kind === "pair" && !active && !paired && typeof message.code === "string") {
            return void preview(panel, message.code);
        }
        if (status !== "preview" || active.panel !== panel) return;
        if (message.invitation !== active.invitation || Date.now() >= active.deadline) return stop(active, "reselect");
        if (message.kind === "choose") void choose(active, message);
        if (message.kind === "start" && message.captions === true && message.analysis === true) {
            void start(active, message);
        }
    });
    if (active) update(panel);
    else void preview(panel);
});
chrome.action.setBadgeBackgroundColor({ color: "#6142ae" });
announce("idle");
