// Offline. Run the unpacked worker and isolated script against local doubles.
import { after, test } from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { spawnSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { importPairing } from "../../adapters/media/extension/pairing-store.mjs";
import { getEventListeners, setMaxListeners } from "node:events";
import { fileURLToPath } from "node:url";
import { runInNewContext } from "node:vm";

const root = mkdtempSync(join(tmpdir(), "neko-visible-"));
after(() => rmSync(root, { recursive: true, force: true }));
const out = join(root, "unpacked");
const media = new URL("../../adapters/media/", import.meta.url);
const build = () => spawnSync(process.execPath, [fileURLToPath(new URL("extension/build.mjs", media)), out]);
const first = build();
assert.equal(first.status, 0, first.stderr.toString());
const read = file => readFileSync(join(out, file), "utf8");
// The worker and player run unmodified apart from substituting their imports
// with the fixture's paired channel and profile storage.
const worker = read("worker.mjs").replace(/^import .*;$/gm, "");
const observer = read("observe.js");
const invitation = "abcd".repeat(8);
const preview = { kind: "preview", role: "纪云", invitation, expiresIn: 30000 };
const consent = { kind: "start", captions: true, analysis: true, invitation };
const choose = { ...consent, kind: "choose", revision: 1 };
const click = { ...consent, revision: 1 };
const flush = () => new Promise(resolve => setImmediate(resolve));

test("new directory only, eight complete locales, single reader and restricted host", () => {
    assert.notEqual(build().status, 0);
    const manifest = JSON.parse(read("manifest.json"));
    assert.deepEqual(manifest.permissions, ["activeTab", "scripting"]);
    assert.equal(manifest.incognito, "not_allowed");
    assert.equal(manifest.manifest_version, 3);
    assert.ok(read("paired-channel.mjs").length);
    assert.ok(read("pairing-store.mjs").length);
    for (const key of ["host_permissions", "content_scripts", "externally_connectable", "web_accessible_resources"]) {
        assert.equal(manifest[key], undefined);
    }
    assert.ok(observer.includes(readFileSync(new URL("visible-cues.mjs", media), "utf8")
        .replace("export function observeVisibleCues(", "function observeVisibleCues(")));
    assert.ok(observer.includes(readFileSync(new URL("extension/player.js", media), "utf8")));
    assert.doesNotMatch(observer, /window\.postMessage|innerHTML|WebSocket|fetch\(|getSelection\(|\.cues\b/);
    assert.match(manifest.content_security_policy.extension_pages, /connect-src ws:\/\/127\.0\.0\.1:48911$/);
    for (const locale of ["en", "zh_CN", "zh_TW", "ja", "ko", "pt_BR", "es", "ru"]) {
        const messages = JSON.parse(read("_locales/" + locale + "/messages.json"));
        for (const key of ["name", "description", "idle", "captions", "analysis", "start", "stop",
            "connecting", "sharing", "unsupported", "offline", "setup", "preview", "checking", "unpaired",
            "pair", "pairCode", "forget", "badPairing", "storageError", "reselect"]) {
            assert.ok(messages[key].message.trim());
            if (key === "start" || key === "sharing") assert.match(messages[key].message, /\{role\}/);
        }
    }
});

class Signal {
    listeners = new Set();
    addListener = fn => this.listeners.add(fn);
    removeListener = fn => this.listeners.delete(fn);
    emit = message => { for (const fn of this.listeners) fn(message); };
}

function portPair() {
    const pair = [0, 1].map(() => ({ onMessage: new Signal(), onDisconnect: new Signal() }));
    let closed = false;
    for (const [i, port] of pair.entries()) {
        port.postMessage = value => {
            assert.ok(!closed);
            pair[1 - i].onMessage.emit(structuredClone(value));
        };
        port.disconnect = () => {
            if (closed) return;
            closed = true;
            pair[1 - i].onDisconnect.emit();
        };
    }
    return pair;
}

class Element extends EventTarget {
    isConnected = true;
    style = {};
    dataset = {};
    checkVisibility() { return this.isConnected; }
    closest() { return null; }
    getBoundingClientRect() { return { left: 10, top: 20, right: 410, bottom: 270 }; }
    attachShadow({ mode }) {
        assert.equal(mode, "closed");
        return { append: node => { this.tag = node; } };
    }
    remove() { this.isConnected = false; }
}

function fixture({ incognito = false, count = 1, mode = "showing", paused = false, paired = true, refuse = false, failedSave = false, pending, blockedBegin = false } = {}) {
    const id = "test-extension", badge = [], messages = [], sockets = [], overlays = [];
    const workerPort = new Signal(), playerPort = new Signal();
    const scripts = [];
    const times = new Map(), paints = new Set();
    let now = 10000, reads = 0, injections = 0;
    const timer = (fn, ms) => { times.set(fn, ms); return fn; };
    const common = {
        Date: { now: () => now }, setTimeout: timer, setInterval: timer,
        clearInterval: fn => times.delete(fn), clearTimeout: fn => times.delete(fn),
    };
    const window = new EventTarget();
    window.navigation = Object.assign(new EventTarget(), { currentEntry: {} });
    const dialogs = [], popovers = [];
    const document = Object.assign(new EventTarget(), {
        hidden: false, defaultView: window, createElement: () => new Element(),
        querySelectorAll: selector => {
            assert.equal(selector, ":popover-open");
            return [...popovers];
        },
        getElementsByTagName: query => {
            if (query === "dialog") return dialogs;
            assert.equal(query, "video");
            return players;
        },
        documentElement: { append: host => overlays.push(host) },
    });
    const track = Object.assign(new EventTarget(), { kind: "subtitles", mode });
    let cues = [{ text: "already displayed", startTime: 0, endTime: 1 }];
    Object.defineProperties(track, {
        activeCues: { get() { reads++; return cues; } },
        cues: { get() { assert.fail("full track accessed"); } },
    });
    const video = Object.assign(new Element(), {
        ownerDocument: document, currentTime: 0.4, playbackRate: 1, readyState: 4, paused,
        textTracks: Object.assign(new EventTarget(), { 0: track, length: 1 }),
    });
    const players = Array(count).fill(video);
    let observer;
    const isolated = {
        MutationObserver: class {
            constructor(callback) { this.changed = callback; observer = this; }
            observe(node, options) {
                assert.deepEqual(JSON.parse(JSON.stringify(options)), { attributes: true, attributeFilter: ["src"] });
                this.node = node;
            }
            takeRecords() { return []; }
            disconnect() { this.node = null; }
        },
        ...common, document, window, HTMLVideoElement: Element, innerWidth: 900, innerHeight: 600,
        AbortController: class extends AbortController { constructor() { super(); setMaxListeners(0, this.signal); } },
        crypto: { randomUUID }, chrome: { runtime: { id, onConnect: playerPort } },
        requestAnimationFrame: fn => { paints.add(fn); return fn; },
        cancelAnimationFrame: fn => paints.delete(fn),
    };
    class Socket {
        static OPEN = 1;
        bufferedAmount = 0;
        sent = [];
        constructor(url) { this.url = url; sockets.push(this); }
        open() { this.readyState = 1; }
        send(text) { this.sent.push(JSON.parse(text)); }
        receive(value) { this.onmessage({ data: JSON.stringify(value) }); }
        close() { this.readyState = 3; this.onclose?.(); }
    }
    const chrome = {
        action: { setBadgeBackgroundColor() {}, setBadgeText: item => badge.push(item.text), setTitle() {} },
        i18n: { getMessage: key => key },
        runtime: { id, getURL: path => "chrome-extension://" + id + "/" + path, onConnect: workerPort },
        tabs: {
            onActivated: new Signal(), onDetached: new Signal(),
            query: async () => [{ id: 5, windowId: 1, incognito }],
            connect(tab, { documentId, name }) {
                assert.equal(tab, 5);
                assert.equal(documentId, "selected-document");
                const [local, remote] = portPair();
                if (blockedBegin) {
                    const send = local.postMessage;
                    local.postMessage = message => { if (message.kind !== "begin") send(message); };
                }
                queueMicrotask(() => {
                    if (playerPort.listeners.size) playerPort.emit(Object.assign(remote, { name, sender: { id } }));
                    else remote.disconnect();
                });
                return local;
            },
        },
        scripting: {
            async executeScript({ target, world, files }) {
                scripts.push(...files);
                injections++;
                assert.deepEqual(structuredClone(target), { tabId: 5 });
                assert.equal(world, "ISOLATED");
                const result = runInNewContext(read(files[0]), isolated);
                return [{ frameId: 0, documentId: "selected-document", result }];
            },
        },
    };
    let remembered = paired ? "saved" : null;
    const states = [];
    runInNewContext(worker, {
        ...common, WebSocket: Socket, chrome,
        importPairing: async code => code === "test-code" ? "new" : Promise.reject(),
        loadPairing: async () => remembered,
        savePairing: async key => {
            if (failedSave) throw Error("storage unavailable");
            if (pending) await pending;
            remembered = key;
        },
        forgetPairing: async () => { remembered = null; },
        async openPairedChannel(ws, key) {
            assert.ok(key);
            if (refuse) throw Error("cannot pair");
            ws.open();
            return ws;
        },
    });
    function attachPanel() {
        const [panel, controls] = portPair();
        controls.onMessage.addListener(state => { messages.push(state.status); states.push(state); });
        workerPort.emit(Object.assign(panel, { name: "panel", sender: { id, url: chrome.runtime.getURL("popup.html") } }));
        return controls;
    }
    let controls = attachPanel();
    async function select(captions = true, analysis = true) {
        await flush();
        const ws = sockets.at(-1);
        if (messages.at(-1) === "checking" && ws) ws.receive(preview);
        controls.postMessage({ ...choose, captions, analysis });
        await flush();
        return ws;
    }
    async function start(captions = true, analysis = true) {
        const ws = await select(captions, analysis);
        controls.postMessage({ ...click, captions, analysis });
        await flush();
        return ws;
    }
    return {
        claimed: () => remembered,
        closePanel: () => controls.disconnect(),
        reopen() { controls = attachPanel(); },
        post: message => controls.postMessage(message),
        state: () => states.at(-1),
        video, track, document, players, dialogs, sockets, paints, messages, badge, select, start, scripts, tabs: chrome.tabs, scripting: chrome.scripting,
        async ready() { const ws = await start(); ws.receive({ kind: "ready" }); return ws; },
        openPopover(node) {
            popovers.push(node);
            const event = new Event("beforetoggle");
            Object.defineProperties(event, { target: { value: node }, newState: { value: "open" } });
            document.dispatchEvent(event);
        },
        observer: () => observer,
        get reads() { return reads; }, get injections() { return injections; },
        get mounts() { return overlays.length; },
        get visible() { return overlays.filter(node => node.isConnected); },
        stop() { controls.postMessage({ kind: "stop" }); },
        tick(ms) { for (const [fn, delay] of times) if (delay === ms) fn(); },
        gap(at = 1.15) { video.currentTime = at; cues = []; track.dispatchEvent(new Event("cuechange")); },
        change(notify = true) {
            cues = [{ text: "next", startTime: 1.1, endTime: 3 }];
            video.currentTime = 1.2;
            if (notify) track.dispatchEvent(new Event("cuechange"));
        },
        paint(ms = 16) {
            now += ms;
            for (const fn of [...paints]) { paints.delete(fn); fn(); }
        },
    };
}

test("native file loading guards detach and never inspect a URL", async () => {
    for (const action of ["stop", "rewrite", "error", "reload", "loading"]) {
        const app = fixture();
        const node = Object.assign(new EventTarget(), {
            localName: "track", parentElement: app.video, track: app.track,
            readyState: 1, LOADING: 1, LOADED: 2, ERROR: 3,
        });
        Object.defineProperty(node, "src", { get() { assert.fail("URL accessed"); } });
        app.video.children = [node];
        const ws = await app.ready();
        const pending = app.observer();
        assert.equal(pending.node, node);
        if (action === "stop") app.stop();
        else if (action === "rewrite") pending.changed();
        else if (action === "error") node.dispatchEvent(new Event("error"));
        else {
            node.readyState = node.LOADED;
            node.dispatchEvent(new Event("load"));
            assert.equal(pending.node, null);
            assert.equal(ws.readyState, 1);
            if (action === "reload") node.dispatchEvent(new Event("load"));
            else {
                node.readyState = node.LOADING;
                app.tick(125);
            }
        }
        assert.equal(pending.node, null);
        assert.equal(ws.readyState, 3);
        for (const kind of ["load", "error"]) assert.equal(getEventListeners(node, kind).length, 0);
        const reads = app.reads;
        app.change();
        assert.equal(app.reads, reads);
    }
});

test("explicit dual consent, no private tabs, no ambiguous player or hidden track", async () => {
    const f = fixture();
    await f.start(false, true);
    await f.start(true, false);
    assert.equal(f.injections, 0);
    const ambiguous = fixture();
    const tracks = ambiguous.video.textTracks;
    tracks[1] = { kind: "captions", mode: "showing" };
    tracks.length++;
    await ambiguous.start();
    assert.equal(ambiguous.messages.at(-1), "unsupported");
    assert.equal(ambiguous.reads, 0);
    assert.equal(ambiguous.sockets[0].sent.length, 0);
    for (const options of [{ incognito: true }, { count: 0 }, { count: 2 }, { mode: "hidden" }]) {
        const app = fixture(options);
        await app.start();
        assert.equal(app.messages.at(-1), "unsupported");
        assert.equal(app.reads, 0);
        assert.ok(app.sockets.every(ws => ws.readyState === 3 && !ws.sent.length));
        if (options.incognito) assert.equal(app.injections, 0);
    }
});

test("only after ready, fresh sequence, idle only while paused, stop detaches", async () => {
    const app = fixture({ paused: true });
    const ws = await app.start();
    assert.equal(ws.url, "ws://127.0.0.1:48911/ws/companion/visible");
    assert.deepEqual(ws.sent, [consent]);
    assert.equal(app.reads, 0);
    assert.deepEqual(app.scripts, ["observe.js"]);
    ws.receive({ kind: "ready" });
    app.paint(10000);
    app.tick(125);
    assert.deepEqual(ws.sent.at(-1), { kind: "idle" });
    app.video.paused = false;
    app.video.dispatchEvent(new Event("playing"));
    app.paint(10000);
    app.tick(125);
    app.video.seeking = true;
    app.video.dispatchEvent(new Event("seeking"));
    app.paint(10000);
    app.tick(125);
    assert.deepEqual(ws.sent.map(x => x.kind), ["start", "idle", "resume", "frame", "pause", "idle"]);
    assert.deepEqual(ws.sent.slice(2, 5).map(x => x.seq), [1, 2, 3]);
    assert.equal(ws.sent[2].cue.text, "already displayed");
    assert.equal(ws.sent[2].at, 20000);
    assert.equal(app.badge.at(-1), "●");
    app.stop();
    const reads = app.reads;
    app.change();
    app.tick(125);
    assert.equal(app.reads, reads);
    assert.equal(ws.readyState, 3);
    assert.equal(app.badge.at(-1), "");
});

const line = { kind: "line", seq: 2, line: "<b>literal</b>" };
for (const phase of ["receive", "insert", "acknowledge"]) {
    test("a new active cue wins before cuechange at " + phase, async () => {
        const app = fixture();
        const ws = await app.ready();
        app.gap();
        if (phase === "receive") app.change(false);
        ws.receive(line);
        if (phase === "insert") app.change(false);
        app.paint();
        assert.equal(app.visible.length, Number(phase === "acknowledge"));
        if (phase === "acknowledge") app.change(false);
        app.paint();
        assert.equal(app.visible.length, 0);
        assert.equal(ws.sent.some(packet => packet.kind === "shown"), false);
        assert.equal(ws.sent.at(-1).cue, null);
    });
}

test("gap reaction uses closed shadow text and one receipt after paint, cancellation is scoped", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap();
    app.tick(125);
    ws.receive(line);
    app.paint();
    assert.equal(app.visible[0].tag.textContent, line.line);
    assert.equal(ws.sent.at(-1).kind, "frame");
    app.paint();
    assert.deepEqual(ws.sent.at(-1), { kind: "shown", phase: "mounted", seq: 2, at: 10032 });
    ws.receive(line);
    ws.receive({ kind: "cancel", seq: 1 });
    assert.equal(app.visible.length, 1);
    ws.receive({ kind: "cancel", seq: 2 });
    assert.equal(app.visible.length, 0);
    assert.equal(ws.sent.filter(x => x.kind === "shown").length, 1);
});

for (const loss of ["none", "hidden", "opacity", "seek", "rate", "stall", "lost-frame", "cue", "modal"]) {
    test("only uninterrupted visible time in the same gap proves reading: " + loss, async () => {
        const app = fixture();
        const ws = await app.ready();
        app.gap();
        ws.receive({ ...line, line: "灯先睡了！" });
        app.paint();
        app.paint();
        assert.equal(ws.sent.at(-1).phase, "mounted");
        for (let frame = 1; frame <= 30; frame++) {
            if (loss !== "stall") app.video.currentTime += .016;
            if (frame === 5) {
                if (loss === "modal") app.dialogs.push({ matches: q => q === ":modal" });
                if (loss === "hidden") app.document.hidden = true;
                if (loss === "opacity") app.visible[0].tag.checkVisibility = () => false;
                if (loss === "seek") app.video.currentTime += 1;
                if (loss === "rate") app.video.playbackRate = 2;
                if (loss === "cue") app.change(false);
            }
            app.paint(frame === 5 && loss === "lost-frame" ? 250 : 16);
            if (loss === "modal" && frame === 5) app.dialogs.length = 0;
            if (frame <= 20) assert.equal(ws.sent.at(-1).phase, "mounted");
        }
        const readable = ws.sent.filter(x => x.phase === "readable");
        assert.equal(readable.length, Number(loss === "none"));
        if (loss === "none") {
            assert.ok(readable[0].played >= 320 && readable[0].at - 10032 >= 320);
        }
        assert.equal(app.visible.length, Number(loss === "none"));
        app.stop();
    });
}

test("cancel before first paint never mounts a bubble, even without another sample", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap();
    ws.receive(line);
    assert.equal(app.paints.size, 1);
    assert.equal(app.mounts, 0);
    ws.receive({ kind: "cancel", seq: line.seq });
    assert.equal(app.paints.size, 0);
    app.paint();
    app.paint();
    assert.equal(app.mounts, 0);
    assert.ok(!ws.sent.some(x => x.kind === "shown"));
    assert.equal(app.sockets.length, 1);
    app.tick(125);
    assert.equal(ws.sent.at(-1).kind, "frame");
});

for (const action of ["change", "seek", "pause", "hide", "second-player", "cancel", "late", "disconnect", "stop"]) {
    test("no stale shown after " + action, async () => {
        const app = fixture();
        const ws = await app.ready();
        app.gap();
        ws.receive(line);
        app.paint();
        if (action === "change") app.change();
        if (action === "seek") app.video.dispatchEvent(new Event("seeking"));
        if (action === "pause") app.video.dispatchEvent(new Event("pause"));
        if (action === "hide") { app.document.hidden = true; app.document.dispatchEvent(new Event("visibilitychange")); }
        if (action === "second-player") app.players.push(new Element());
        if (action === "late") app.paint(500);
        if (action === "cancel") ws.receive({ kind: "cancel", seq: 2 });
        if (action === "stop") app.stop();
        if (action === "disconnect") ws.close();
        app.paint();
        assert.equal(app.visible.length, 0);
        assert.ok(!ws.sent.some(x => x.kind === "shown"));
        assert.equal(app.sockets.length, 1);
    });
}

test("handshake invalidated by replacement, no queued frames or automatic reconnect", async () => {
    const switched = fixture();
    const socket = await switched.start();
    switched.video.dispatchEvent(new Event("loadstart"));
    socket.receive({ kind: "ready" });
    assert.equal(switched.reads, 0);
    assert.equal(socket.readyState, 3);
    for (const reason of ["pending", "unknown"]) {
        const app = fixture();
        const ws = await app.ready();
        if (reason === "pending") { ws.bufferedAmount = 4097; app.tick(125); }
        else ws.receive({ kind: "unexpected" });
        app.tick(125);
        assert.equal(ws.readyState, 3);
        assert.equal(app.sockets.length, 1);
        assert.equal(ws.sent.length, 2);
    }
});

test("a selected player intermission vetoes the next caption before even reading it", async () => {
    for (const phase of ["start", "caption", "paint"]) {
        const app = fixture();
        let ad = phase === "start";
        app.video.closest = selector => {
            assert.equal(selector, ".html5-video-player");
            return { matches: () => ad };
        };
        if (ad) {
            await app.start();
            assert.equal(app.messages.at(-1), "unsupported");
            assert.equal(app.reads, 0);
            continue;
        }
        const ws = await app.ready();
        if (phase === "paint") {
            app.gap();
            ws.receive(line);
            app.paint();
        }
        const reads = app.reads;
        ad = true;
        if (phase === "paint") app.paint();
        else app.change();
        assert.equal(app.reads, reads);
        assert.equal(ws.readyState, 3);
        assert.equal(app.visible.length, 0);
        assert.ok(!ws.sent.some(x => x.kind === "shown"));
        ad = false;
        app.change();
        assert.equal(app.reads, reads);
    }
});

test("video-only fullscreen and SPA navigation stop before a receipt", async () => {
    const first = fixture();
    first.document.fullscreenElement = first.video;
    await first.start();
    assert.equal(first.messages.at(-1), "unsupported");
    assert.equal(first.reads, 0);
    for (const reason of ["fullscreen", "entry", "navigation event"]) {
        const app = fixture();
        const ws = await app.ready();
        app.gap();
        ws.receive(line);
        app.paint();
        const { document } = app;
        const { navigation } = document.defaultView;
        if (reason === "fullscreen") document.fullscreenElement = app.video;
        if (reason === "entry") navigation.currentEntry = {};
        if (reason === "navigation event") navigation.dispatchEvent(new Event("currententrychange"));
        app.paint();
        assert.equal(app.visible.length, 0);
        assert.equal(ws.readyState, 3);
        assert.ok(!ws.sent.some(x => x.kind === "shown"));
        const reads = app.reads;
        app.change();
        assert.equal(app.reads, reads);
    }
});

test("a small socket burst is allowed, a stale buffer closes without catch-up", async () => {
    const app = fixture();
    const ws = await app.ready();
    ws.bufferedAmount = 16;
    app.gap();
    assert.equal(ws.sent.at(-1).seq, 2);
    app.paint(301);
    app.tick(125);
    assert.equal(ws.readyState, 3);
    assert.equal(ws.sent.at(-1).seq, 2);
});

test("the popup requires both choices for each new sharing session", () => {
    const html = read("popup.html");
    for (const key of ["captions", "analysis"]) {
        assert.ok(html.includes('id="' + key + '" required'));
    }
    const [worker, panel] = portPair();
    const sent = [];
    worker.onMessage.addListener(message => sent.push(message));
    const nodes = Object.fromEntries(["captions", "analysis", "start", "choices", "status", "stop",
        "pairCode", "pairing", "forget", "extensionId"].map(id => [id, {}]));
    const form = nodes.choices;
    form.reset = () => { nodes.captions.checked = nodes.analysis.checked = false; };
    form.checkValidity = () => nodes.captions.checked && nodes.analysis.checked;
    const en = JSON.parse(read("_locales/en/messages.json"));
    runInNewContext(read("popup.mjs"), {
        document: { documentElement: {}, querySelectorAll: () => [], getElementById: id => nodes[id] },
        chrome: { i18n: { getMessage: key => en[key].message, getUILanguage: () => "en" }, runtime: { connect: () => panel } },
    });
    worker.postMessage({ status: "unpaired" });
    assert.ok(!nodes.pairing.hidden && form.hidden);
    nodes.pairing.checkValidity = () => true;
    nodes.pairCode.value = "test-code";
    nodes.pairing.onsubmit({ preventDefault() {} });
    assert.equal(nodes.pairCode.value, "");
    const role = "小花 <&> $&";
    worker.postMessage({ status: "preview", paired: true, role, invitation });
    assert.equal(nodes.start.textContent, "Watch with " + role);
    assert.ok(!form.hidden && nodes.pairing.hidden && !nodes.forget.hidden);
    nodes.captions.checked = true;
    form.onchange();
    assert.equal(nodes.start.disabled, true);
    nodes.analysis.checked = true;
    form.onchange();
    assert.equal(nodes.start.disabled, true);
    const bound = { kind: "bound", invitation, revision: 2 };
    worker.postMessage(bound);
    assert.equal(nodes.start.disabled, false);
    nodes.captions.checked = false;
    form.onchange();
    nodes.captions.checked = true;
    form.onchange();
    worker.postMessage(bound);
    assert.equal(nodes.start.disabled, true);
    worker.postMessage({ ...bound, revision: 4 });
    assert.equal(nodes.start.disabled, false);
    form.onsubmit({ preventDefault() {}, submitter: nodes.start });
    assert.equal(nodes.start.disabled, true);
    worker.postMessage({ status: "sharing", paired: true, role });
    assert.ok(nodes.status.textContent.includes(role));
    assert.ok(form.hidden && !nodes.stop.hidden);
    nodes.stop.onclick();
    worker.postMessage({ status: "idle", paired: true });
    assert.ok(form.hidden && nodes.stop.hidden && nodes.start.disabled);
    assert.equal(nodes.start.textContent, "");
    assert.ok(!nodes.captions.checked && !nodes.analysis.checked);
    nodes.forget.onclick();
    assert.deepEqual(sent, [
        { kind: "pair", code: "test-code" }, { ...choose, analysis: false }, { ...choose, revision: 2 },
        { ...choose, revision: 3, captions: false }, { ...choose, revision: 4 }, { ...click, revision: 4 },
        { kind: "stop" }, { kind: "forget" },
    ]);
});

test("tab switch stops even if the old document stays visible", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.tabs.onActivated.emit({ tabId: 6, windowId: 2 });
    assert.equal(ws.readyState, 1);
    app.tabs.onActivated.emit({ tabId: 6, windowId: 1 });
    assert.equal(ws.readyState, 3);
    const reads = app.reads;
    app.change();
    assert.equal(app.reads, reads);
    assert.equal(app.badge.at(-1), "");
});

test("dragging the selected tab out or switching during injection cancels the selection", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.tabs.onDetached.emit(5);
    assert.equal(ws.readyState, 3);
    const race = fixture();
    let n = 5;
    race.tabs.query = async () => [{ id: n++, windowId: 1, incognito: false }];
    await race.start();
    assert.equal(race.sockets[0].readyState, 3);
    assert.equal(race.reads, 0);
});

test("fullscreen container of the selected player can show the next reaction", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap();
    ws.receive(line);
    const wrapper = new Element();
    wrapper.contains = video => video === app.video;
    wrapper.append = child => { wrapper.child = child; };
    app.document.fullscreenElement = wrapper;
    app.document.dispatchEvent(new Event("fullscreenchange"));
    app.paint();
    app.paint();
    assert.equal(wrapper.child, undefined);
    assert.equal(ws.readyState, 1);
    app.change();
    app.gap(3.2);
    ws.receive({ ...line, seq: ws.sent.at(-1).seq });
    app.paint();
    app.paint();
    assert.equal(wrapper.child.tag.textContent, line.line);
    assert.equal(ws.sent.at(-1).phase, "mounted");
    app.document.fullscreenElement = null;
    app.document.dispatchEvent(new Event("fullscreenchange"));
    assert.equal(wrapper.child.isConnected, false);
    assert.equal(ws.readyState, 1);
    app.stop();
});

test("unrelated fullscreen and hidden containers cannot start or acknowledge", async () => {
    for (const hidden of [true, false]) {
        const app = fixture();
        const wrapper = new Element();
        wrapper.contains = () => hidden;
        wrapper.checkVisibility = () => !hidden;
        app.document.fullscreenElement = wrapper;
        await app.start();
        assert.equal(app.reads, 0);
        assert.ok(app.sockets.every(ws => ws.readyState === 3 && !ws.sent.length));
    }
});


test("native gap counts transport time and waits out a brief blank before mounting", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap(1.0625);
    ws.receive(line);
    app.paint();
    assert.equal(app.mounts, 0);
    // The delay includes one nominal frame beyond the 125 ms sample.
    // Even if the wall timer fires, the media clock must clear that floor.
    app.video.currentTime = 1.125;
    app.tick(80);
    app.paint();
    assert.equal(app.mounts, 0);
    app.video.currentTime = 1.14;
    app.paint();
    assert.equal(app.mounts, 0);
    assert.equal(ws.sent.some(packet => packet.kind === "shown"), false);
    app.video.currentTime = 1.142;
    app.paint();
    assert.equal(app.mounts, 1);
    assert.equal(ws.sent.some(packet => packet.kind === "shown"), false);
    app.paint();
    assert.equal(ws.sent.filter(x => x.kind === "shown").length, 1);
    app.stop();
    assert.equal(app.paints.size, 0);
});

test("a native cue that becomes active before cuechange retires an acknowledged line", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap();
    ws.receive(line);
    app.paint();
    app.paint();
    assert.equal(ws.sent.at(-1).kind, "shown");
    const sent = ws.sent.length;
    const reads = app.reads;
    app.paint();
    assert.equal(app.visible.length, 1);
    app.change(false);
    app.paint();
    assert.equal(app.visible.length, 0);
    assert.equal(app.paints.size, 0);
    assert.equal(ws.sent.length, sent);
    assert.equal(app.reads, reads + 2);
});

for (const [clock, position, age] of [["transport", 1.15, 410], ["media", 2.24, 16]]) {
    test("no first mount without time to acknowledge on the " + clock + " clock", async () => {
        const app = fixture();
        const ws = await app.ready();
        app.gap(position);
        ws.receive(line);
        app.paint(age);
        app.paint();
        assert.equal(app.mounts, 0);
        assert.equal(app.paints.size, 0);
        assert.ok(!ws.sent.some(packet => packet.kind === "shown"));
        app.stop();
    });
}

test("a paused player loses its hold when a second player appears, without reading captions", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.video.paused = true;
    app.video.dispatchEvent(new Event("pause"));
    assert.equal(ws.sent.at(-1).hold, true);
    const reads = app.reads;
    const sent = ws.sent.length;
    app.tick(125);
    assert.equal(ws.readyState, 1);
    app.players.push(new Element());
    app.tick(125);
    assert.equal(ws.readyState, 3);
    app.players.pop();
    app.video.paused = false;
    app.video.dispatchEvent(new Event("playing"));
    app.tick(125);
    assert.equal(app.reads, reads);
    assert.equal(ws.sent.length, sent);
});

test("a hidden player does not enable any fallback source", async () => {
    const app = fixture();
    app.video.isConnected = false;
    await app.start();
    assert.deepEqual(app.scripts, ["observe.js"]);
    assert.ok(app.sockets.every(ws => ws.readyState === 3 && !ws.sent.length));
    assert.equal(app.reads, 0);
});

test("fullscreen entry between cue and first paint cannot inherit a pending line", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap();
    ws.receive(line);
    const wrapper = new Element();
    wrapper.contains = video => video === app.video;
    wrapper.append = () => assert.fail("a stale bubble was mounted");
    app.document.fullscreenElement = wrapper; // Event not yet dispatched.
    app.paint();
    app.paint();
    assert.equal(ws.sent.some(x => x.kind === "shown"), false);
    app.stop();
});

test("a bubble clipped by its player never counts as displayed", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap();
    ws.receive(line);
    app.paint();
    app.visible[0].tag.getBoundingClientRect = () => ({ left: 15, top: 30, right: 200, bottom: 300 });
    app.paint();
    assert.equal(app.visible.length, 0);
    assert.equal(ws.sent.some(x => x.kind === "shown"), false);
    app.stop();
});

test("a new playback rate invalidates the previous gap", async () => {
    const app = fixture();
    const ws = await app.ready();
    app.gap();
    app.video.playbackRate = 1.5;
    app.video.dispatchEvent(new Event("ratechange"));
    ws.receive(line);
    app.paint();
    app.paint();
    assert.equal(ws.sent.at(-1).rate, 1.5);
    assert.equal(app.mounts, 0);
    app.stop();
});

for (const layer of ["dialog", "popover"]) {
    for (const when of ["before mount", "after mount", "beside"]) {
        test(`${layer} ${when} gates visible receipts`, async () => {
            const app = fixture();
            const ws = await app.ready();
            const cover = new Element();
            cover.matches = selector => selector === (layer === "dialog" ? "[open]" : ":popover-open");
            if (when === "beside") {
                cover.getBoundingClientRect = () => ({ left: 411, right: 600, top: 30, bottom: 200 });
            }
            const show = () => {
                if (layer === "dialog") app.dialogs.push(cover);
                else app.openPopover(cover);
            };
            app.gap();
            ws.receive(line);
            if (when !== "after mount") show();
            app.paint();
            app.paint();
            if (when === "after mount") show();
            for (let frame = 0; frame < 40; frame++) {
                app.video.currentTime += 0.016;
                app.paint();
            }
            const receipts = ws.sent.filter(x => x.kind === "shown").map(x => x.phase);
            const expected = when === "before mount" ? [] : when === "after mount" ? ["mounted"] : ["mounted", "readable"];
            assert.deepEqual(receipts, expected);
            assert.equal(app.visible.length, Number(when === "beside"));
            app.stop();
        });
    }
}

test("the extension imports a non-exportable key for this profile", async () => {
    const key = await importPairing("A".repeat(43));
    assert.equal(key.extractable, false);
    assert.equal(key.algorithm.name, "HKDF");
    assert.deepEqual(key.usages, ["deriveKey"]);
    await assert.rejects(importPairing("invalid"));
});

test("pairing persists only after the paired host replies and does not start playback", async () => {
    const app = fixture({ paired: false });
    await flush();
    assert.equal(app.state().status, "unpaired");
    assert.equal(app.sockets.length, 0);
    app.post({ kind: "pair", code: "test-code" });
    await flush();
    assert.equal(app.claimed(), null);
    const ws = app.sockets[0];
    ws.receive({ kind: "reselect" });
    ws.close();
    await flush();
    assert.equal(app.claimed(), "new");
    assert.equal(app.state().status, "reselect");
    assert.ok(app.state().paired);
    assert.equal(app.reads + app.injections, 0);
    app.closePanel();
    app.reopen();
    await flush();
    const next = app.sockets[1];
    next.receive(preview);
    assert.equal(app.state().role, preview.role);
    assert.equal(app.reads + app.injections, 0);
    await app.start();
    next.receive({ kind: "ready" });
    assert.equal(app.state().status, "sharing");
    app.closePanel();
    app.reopen();
    assert.equal(app.sockets.length, 2);
    assert.equal(app.state().status, "sharing");
    assert.equal(app.state().role, preview.role);
    app.post({ kind: "forget" });
    await flush();
    assert.equal(app.claimed(), null);
    assert.equal(next.readyState, 3);
    assert.equal(app.state().status, "unpaired");
    assert.equal(app.state().role, undefined);
});

for (const reason of ["handshake", "missing", "storage", "early-ready"]) {
    test("no pairing or playback on " + reason, async () => {
        const app = fixture({ paired: false, refuse: reason === "handshake", failedSave: reason === "storage" });
        await flush();
        app.post({ kind: "pair", code: "test-code" });
        await flush();
        const ws = app.sockets[0];
        if (reason === "missing") ws.close();
        if (reason === "storage") ws.receive(preview);
        if (reason === "early-ready") ws.receive({ kind: "ready" });
        await flush();
        assert.equal(app.claimed(), null);
        assert.equal(ws.readyState, 3);
        assert.equal(app.injections + app.reads, 0);
    });
}

for (const reason of ["expired", "ambiguous", "replacement", "new-invitation", "tab", "close", "stale-click"]) {
    test("preview cannot transfer on " + reason, async () => {
        const app = fixture();
        await flush();
        const ws = app.sockets[0];
        app.post(consent);
        assert.equal(app.injections, 0);
        ws.receive(preview);
        assert.equal(app.state().invitation, invitation);
        if (reason === "expired") app.tick(preview.expiresIn);
        if (reason === "ambiguous") ws.receive({ kind: "reselect" });
        if (reason === "replacement") ws.receive({ ...preview, role: "other" });
        if (reason === "new-invitation") ws.receive({ ...preview, invitation: "a".repeat(32) });
        if (reason === "tab") app.tabs.onActivated.emit({ tabId: 66, windowId: 1 });
        if (reason === "close") app.closePanel();
        else app.post({ ...consent, invitation: reason === "stale-click" ? "b".repeat(32) : invitation });
        await flush();
        assert.equal(ws.readyState, 3);
        assert.equal(app.injections + app.reads, 0);
        assert.equal(ws.sent.length, 0);
    });
}

test("host rechecks the invitation after consent and before first caption", async () => {
    const app = fixture();
    const ws = await app.start();
    assert.equal(app.reads, 0);
    ws.receive({ kind: "reselect" });
    ws.receive({ kind: "ready" });
    app.tick(125);
    assert.equal(app.state().status, "reselect");
    assert.equal(app.state().role, undefined);
    assert.equal(app.reads, 0);
    assert.equal(ws.readyState, 3);
});

test("a queued first resume never starts sharing over a backed-up channel", async () => {
    const app = fixture({ paused: true });
    const ws = await app.ready();
    ws.bufferedAmount = 12;
    app.video.paused = false;
    app.video.dispatchEvent(new Event("playing"));
    assert.deepEqual(ws.sent, [consent]);
    assert.equal(ws.readyState, 3);
});

test("ready cannot claim a stalled video or keep it alive", async () => {
    const app = fixture({ blockedBegin: true });
    const ws = await app.ready();
    assert.equal(app.state().status, "connecting");
    assert.equal(app.reads, 0);
    app.tick(10000);
    assert.equal(ws.readyState, 3);
    assert.deepEqual(ws.sent, [consent]);
});

test("the worker alone cannot keep a frozen paused player alive", async () => {
    const app = fixture({ paused: true });
    const ws = await app.ready();
    assert.equal(app.state().status, "sharing");
    // Only the worker can run. No more 125 ms observer callbacks arrive.
    app.tick(10000);
    app.tick(15000);
    assert.deepEqual(ws.sent, [consent]);
    assert.equal(ws.readyState, 3);
});

test("pairing can commit after the preview expired without restoring that invitation", async () => {
    let complete;
    const pending = new Promise(resolve => { complete = resolve; });
    const app = fixture({ paired: false, pending });
    await flush();
    app.post({ kind: "pair", code: "test-code" });
    await flush();
    const ws = app.sockets[0];
    ws.receive(preview);
    app.tick(10000);
    assert.equal(ws.readyState, 3);
    assert.equal(app.state().paired, false);
    complete();
    await flush();
    assert.equal(app.claimed(), "new");
    assert.equal(app.state().paired, true);
    assert.equal(app.state().status, "reselect");
    assert.equal(app.state().invitation, undefined);
    app.post(consent);
    assert.equal(app.injections + app.reads, 0);
    app.post({ kind: "forget" });
    await flush();
    assert.equal(app.claimed(), null);
    assert.equal(app.state().status, "unpaired");
});


test("resuming after a long pause does not queue an idle ahead of the first frame", async () => {
    const app = fixture({ paused: true });
    const ws = await app.ready();
    app.paint(10000);
    app.video.paused = false;
    app.video.dispatchEvent(new Event("playing"));
    app.tick(125);
    assert.deepEqual(ws.sent.map(row => row.kind), ["start", "resume", "frame"]);
    assert.equal(ws.readyState, 1);
    app.stop();
});

for (const change of ["element", "stream", "source", "track"]) {
    test("a same-page " + change + " change during the first tab check requires reselection", async () => {
        const app = fixture();
        if (change === "stream") app.video.srcObject = {};
        if (change === "source") app.video.children = [{ localName: "source" }];
        await flush();
        const ws = app.sockets[0];
        ws.receive(preview);
        app.post(choose);
        // The page advances while the first asynchronous tab check is still pending.
        if (change === "element") app.players[0] = Object.assign(new Element(), app.video);
        if (change === "stream") app.video.srcObject = {};
        if (change === "source") app.video.children[0] = { localName: "source" };
        if (change === "track") {
            const next = Object.assign(new EventTarget(), { mode: "showing", kind: "subtitles" });
            Object.defineProperty(next, "activeCues", { get() { assert.fail("new track read"); } });
            app.video.textTracks[0] = next;
        }
        app.change(false);
        await flush();
        app.post(click);
        await flush();
        if (ws.readyState === 1) ws.receive({ kind: "ready" });
        app.tick(125);
        assert.equal(app.reads, 0);
        assert.equal(ws.sent.length, 0);
        assert.equal(ws.readyState, 3);
        assert.equal(app.state().status, "reselect");
    });
}

test("a source write while waiting for ready ends the selection without reading an address", async () => {
    const app = fixture();
    for (const name of ["src", "currentSrc"]) {
        Object.defineProperty(app.video, name, { get() { assert.fail("video URL read"); } });
    }
    const ws = await app.start();
    const pending = app.observer();
    assert.equal(pending?.node, app.video);
    pending.changed();
    assert.equal(ws.readyState, 3);
    assert.equal(app.state().status, "reselect");
    assert.equal(app.reads, 0);
    assert.equal(pending.node, null);
});

test("an ended video cannot resume as the next episode with the same player and track", async () => {
    const app = fixture();
    const ws = await app.ready();
    const reads = app.reads;
    app.video.ended = true;
    app.video.dispatchEvent(new Event("ended"));
    app.video.ended = false;
    app.change();
    app.tick(125);
    assert.equal(ws.readyState, 3);
    assert.equal(app.state().status, "reselect");
    assert.equal(app.reads, reads);
});

for (const when of ["before ready", "during playback", "while paused"]) {
    test("changing the video track of the same stream stops sharing " + when, async () => {
        const app = fixture();
        const first = { kind: "video" };
        let videoTrack = first;
        const stream = app.video.srcObject = Object.assign(new EventTarget(), {
            getVideoTracks: () => [videoTrack],
        });
        const ws = await app.start();
        assert.deepEqual(ws.sent, [consent]);
        if (when !== "before ready") {
            ws.receive({ kind: "ready" });
            assert.equal(ws.sent[1].cue.text, "already displayed");
            stream.dispatchEvent(Object.assign(new Event("addtrack"), { track: { kind: "audio" } }));
            app.tick(125);
            assert.equal(ws.readyState, 1);
        }
        const reads = app.reads;
        videoTrack = { kind: "video" };
        if (when === "while paused") {
            app.video.paused = true;
            stream.dispatchEvent(Object.assign(new Event("removetrack"), { track: first }));
        } else if (when === "before ready") ws.receive({ kind: "ready" });
        else app.change(); // The next cue can precede the track event.
        assert.equal(ws.readyState, 3);
        assert.equal(app.state().status, "reselect");
        assert.equal(app.reads, reads);
        assert.equal(getEventListeners(stream, "removetrack").length, 0);
    });
}

test("both checks pin the video but only a click and ready can read a caption", async () => {
    const app = fixture();
    const ws = await app.select();
    assert.deepEqual(app.state(), { kind: "bound", invitation, revision: 1 });
    assert.equal(app.injections, 1);
    app.change();
    app.tick(125);
    app.tick(12000); // The preview outlives the short script connection timeout.
    assert.equal(app.reads, 0);
    assert.deepEqual(ws.sent, []);
    app.post(click);
    await flush();
    assert.deepEqual(ws.sent, [consent]);
    assert.equal(app.injections, 1);
    assert.equal(app.reads, 0);
    ws.receive({ kind: "ready" });
    assert.equal(ws.sent[1].cue.text, "next");
    app.stop();
});

for (const when of ["before", "immediately after"]) {
    test("the next episode " + when + " the click cannot inherit the two checks", async () => {
        const app = fixture();
        app.video.srcObject = {};
        // Reproduce browser scheduling: a script requested on click could
        // first run after the automatic transition, even on the same page.
        const inject = app.scripting.executeScript;
        app.scripting.executeScript = async options => {
            await Promise.resolve();
            return inject(options);
        };
        const ws = await app.select();
        if (when === "immediately after") app.post(click);
        app.video.srcObject = {};
        app.change(false);
        if (when === "before") app.post(click);
        await flush();
        if (ws.readyState === 1) ws.receive({ kind: "ready" });
        assert.equal(app.reads, 0);
        assert.deepEqual(ws.sent, []);
        assert.equal(ws.readyState, 3);
        assert.equal(app.state().status, "reselect");
        assert.equal(app.injections, 1);
    });
}

test("unchecking releases the old player and only the latest choice can start", async () => {
    const app = fixture();
    const ws = await app.select();
    app.post({ ...choose, analysis: false, revision: 2 });
    assert.equal(getEventListeners(app.video, "ended").length, 0);
    app.video.srcObject = {};
    app.post({ ...choose, revision: 3 });
    await flush();
    assert.equal(app.state().revision, 3);
    app.post(click);
    await flush();
    assert.deepEqual(ws.sent, []);
    app.post({ ...click, revision: 3 });
    await flush();
    assert.deepEqual(ws.sent, [consent]);
    assert.equal(app.reads, 0);
    app.stop();
});

test("a late tab check cannot restore an abandoned selection", async () => {
    const app = fixture();
    await flush();
    const ws = app.sockets[0];
    ws.receive(preview);
    const query = app.tabs.query;
    let complete;
    app.tabs.query = () => new Promise(resolve => { complete = resolve; });
    app.post(choose);
    app.post({ ...choose, captions: false, revision: 2 });
    app.tabs.query = query;
    app.post({ ...choose, revision: 3 });
    await flush();
    complete(await query());
    await flush();
    assert.deepEqual(app.state(), { kind: "bound", invitation, revision: 3 });
    assert.equal(app.reads, 0);
    assert.deepEqual(ws.sent, []);
    app.closePanel();
    assert.equal(ws.readyState, 3);
    assert.equal(getEventListeners(app.video, "ended").length, 0);
});

for (const reason of ["expired", "closed", "replacement", "episode ended"]) {
    test("a preselection is dropped on " + reason, async () => {
        const app = fixture();
        const ws = await app.select();
        if (reason === "expired") app.tick(preview.expiresIn);
        if (reason === "replacement") ws.receive({ ...preview, role: "other" });
        if (reason === "episode ended") app.video.dispatchEvent(new Event("ended"));
        if (reason === "closed") app.closePanel();
        else app.post(click);
        await flush();
        assert.equal(ws.readyState, 3);
        assert.deepEqual(ws.sent, []);
        assert.equal(app.reads, 0);
        assert.equal(getEventListeners(app.video, "ended").length, 0);
    });
}

test("withdrawing a choice during a slow tab check releases the local player immediately", async () => {
    const app = fixture();
    await flush();
    const ws = app.sockets[0];
    ws.receive(preview);
    const query = app.tabs.query;
    let complete;
    app.tabs.query = () => new Promise(resolve => { complete = resolve; });
    app.post(choose);
    await flush();
    assert.equal(getEventListeners(app.video, "ended").length, 1);
    app.post({ ...choose, analysis: false, revision: 2 });
    await flush();
    assert.equal(getEventListeners(app.video, "ended").length, 0);
    assert.equal(app.reads, 0);
    assert.deepEqual(ws.sent, []);
    assert.equal(app.state().status, "preview");
    app.tabs.query = query;
    app.post({ ...choose, revision: 3 });
    await flush();
    complete([]); // The abandoned check fails after a new selection succeeds.
    await flush();
    assert.deepEqual(app.state(), { kind: "bound", invitation, revision: 3 });
    assert.equal(app.reads, 0);
    app.closePanel();
});
