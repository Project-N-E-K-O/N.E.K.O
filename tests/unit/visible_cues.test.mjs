import assert from "node:assert/strict";
import test from "node:test";
import { observeVisibleCues } from "../../adapters/media/visible-cues.mjs";

const target = values => Object.assign(new EventTarget(), values);
const fire = (node, name, props) => node.dispatchEvent(Object.assign(new Event(name), props));
const row = (text, startTime = 1, endTime = 3) => ({ text, startTime, endTime });
const forbidden = () => assert.fail("unselected data was read");

class Video extends EventTarget {}

function setup(t, props = {}) {
    t.mock.timers.enable({ apis: ["setInterval"] });
    const old = globalThis.HTMLVideoElement;
    globalThis.HTMLVideoElement = Video;
    t.after(() => {
        if (old === undefined) delete globalThis.HTMLVideoElement;
        else globalThis.HTMLVideoElement = old;
    });
    const cue = row("已经播放");
    Object.defineProperty(cue, "id", { get: forbidden });
    const track = target({ mode: "showing", kind: "captions", activeCues: [cue] });
    Object.defineProperty(track, "cues", { get: forbidden });
    const other = target({ mode: "showing", kind: "subtitles" });
    Object.defineProperty(other, "activeCues", { get: forbidden });
    const tracks = target({ 0: other, 1: track, length: 2 });
    const doc = target({ hidden: false, defaultView: target() });
    const video = Object.assign(new Video(), {
        textTracks: tracks, ownerDocument: doc, isConnected: true, currentTime: 1,
        playbackRate: 1, readyState: 4, paused: false, seeking: false, ended: false, ...props,
    });
    for (const property of ["src", "currentSrc", "title", "play", "pause"]) {
        Object.defineProperty(video, property, { get: forbidden });
    }
    const frames = [];
    const start = (sink = item => frames.push(item)) => observeVisibleCues(video, track, sink);
    return { video, doc, track, tracks, cue, frames, start, tick: ms => t.mock.timers.tick(ms) };
}

test("requires a connected, loaded video and its own showing track", t => {
    const { video, track, tracks, start } = setup(t);
    assert.throws(() => observeVisibleCues({}, track, forbidden), TypeError);
    assert.throws(() => observeVisibleCues(video, target({ ...track }), forbidden), TypeError);
    for (const mode of ["hidden", "disabled"]) {
        track.mode = mode;
        assert.throws(() => start(), TypeError);
    }
    track.mode = "showing";
    track.kind = "metadata";
    assert.throws(() => start(), TypeError);
    track.kind = "subtitles";
    video.isConnected = false;
    assert.throws(() => start(), TypeError);
    video.isConnected = true;
    video.readyState = 0;
    assert.throws(() => start(), TypeError);
    video.readyState = 4;
    assert.equal(tracks[1], track);
    start()();
});

test("samples an already playing video, using local keys and no future text", t => {
    const { video, track, cue, frames, start, tick } = setup(t);
    const inaccessible = (startTime, endTime) => ({
        startTime, endTime, get text() { return forbidden(); },
    });
    track.activeCues = { 0: inaccessible(0, 1), 1: cue, 2: inaccessible(3, 4), length: 3 };
    const stop = start();
    assert.deepEqual(frames, [{
        kind: "resume", seq: 1, position: 1, rate: 1,
        cue: { key: "1", text: "已经播放", start: 1, end: 3 },
    }]);
    tick(124);
    assert.equal(frames.length, 1);
    video.currentTime = 1.2;
    tick(1);
    cue.text = "校正字幕";
    fire(track, "cuechange");
    assert.equal(frames[0].cue.text, "已经播放");
    assert.equal(frames[2].cue.text, "校正字幕");
    assert.equal(frames[2].cue.key, frames[0].cue.key);
    video.playbackRate = 2;
    fire(video, "ratechange");
    assert.equal(frames[3].rate, 2);
    track.activeCues = [cue];
    video.currentTime = 3;
    tick(125);
    assert.equal(frames[4].cue, null);
    track.activeCues = [row("校正字幕", 3, 4)];
    fire(track, "cuechange");
    assert.notEqual(frames[5].cue.key, frames[0].cue.key);
    stop();
    assert.deepEqual(frames.map(f => f.seq), [1, 2, 3, 4, 5, 6, 7]);
    assert.equal(frames[6].cue, null);
});

test("starting paused, seeking and buffering cannot publish skipped captions", t => {
    const { video, track, start, frames, tick } = setup(t, { paused: true });
    const stop = start();
    tick(500);
    assert.deepEqual(frames, []);
    video.paused = false;
    fire(video, "playing");
    fire(video, "waiting");
    track.activeCues = [{ startTime: 0, endTime: 9, get text() { return forbidden(); } }];
    tick(500);
    video.seeking = true;
    fire(video, "seeking");
    fire(track, "cuechange");
    video.currentTime = 6;
    track.activeCues = [row("着陆", 5, 7)];
    video.seeking = false;
    fire(video, "seeked");
    video.paused = true;
    fire(video, "pause");
    tick(250);
    stop();
    assert.deepEqual(frames.map(f => [f.kind, f.cue?.text]), [
        ["resume", "已经播放"], ["pause", undefined], ["resume", "着陆"],
        ["pause", undefined], ["revoke", undefined],
    ]);
});

for (const reason of ["seeking", "waiting", "ended", "moved"]) {
    test(`a stationary pause survives ticks but loses its receipt on ${reason}`, t => {
        const { video, start, frames, tick } = setup(t);
        const stop = start();
        video.paused = true;
        fire(video, "pause");
        tick(250);
        assert.equal(frames.at(-1).hold, true);
        if (reason === "moved") video.currentTime += 0.1;
        else fire(video, reason);
        tick(250);
        assert.deepEqual(frames.map(f => [f.kind, f.hold]), [
            ["resume", undefined], ["pause", true], ["pause", undefined],
        ]);
        stop();
    });
}

test("ambiguous, timed, missing or malformed evidence suspends the run", t => {
    const { track, cue, start, frames } = setup(t);
    const stop = start();
    for (const invalid of [
        [cue, row("同时")], null, { length: 1 }, [null], [row("<00:00:02.400>提前")], [row(" ")],
        [row("x".repeat(513))], [row("未知", 1, Infinity)], [row(null)],
    ]) {
        track.activeCues = invalid;
        fire(track, "cuechange");
        assert.equal(frames.at(-1).kind, "pause");
        assert.equal(frames.at(-1).cue, null);
        track.activeCues = [];
        fire(track, "cuechange");
        assert.equal(frames.at(-1).kind, "resume");
    }
    stop();
});

for (const [why, end] of Object.entries({
    stop: ({ stop }) => stop(),
    emptied: ({ video }) => fire(video, "emptied"),
    reload: ({ video }) => fire(video, "loadstart"),
    detached: ({ video, tick }) => { video.isConnected = false; tick(125); },
    hidden: ({ doc }) => { doc.hidden = true; fire(doc, "visibilitychange"); },
    leave: ({ doc }) => fire(doc.defaultView, "pagehide"),
    hideTrack: ({ track, tracks }) => { track.mode = "hidden"; fire(tracks, "change"); },
    removeTrack: ({ track, tracks }) => fire(tracks, "removetrack", { track }),
    replaceTrack: ({ tracks, tick }) => { tracks.length = 1; tick(125); },
})) {
    test(`${why} revokes once and subsequent callbacks are inert`, t => {
        const ctx = setup(t);
        const { video, track, frames, tick } = ctx;
        const stop = ctx.start();
        end({ ...ctx, stop });
        assert.deepEqual(frames.map(f => f.kind), ["resume", "revoke"]);
        fire(video, "playing");
        fire(track, "cuechange");
        tick(500);
        stop();
        assert.equal(frames.length, 2);
        assert.equal(frames.at(-1).cue, null);
    });
}

test("a broken sink cannot leave the sampling timer running", t => {
    const { tick, start, track } = setup(t);
    let calls = 0;
    assert.throws(() => start(() => { calls++; throw Error("closed"); }), /closed/);
    tick(1000);
    fire(track, "cuechange");
    assert.equal(calls, 1);
});

test("an active native cue on a new clock needs no manual alignment", t => {
    const { video, track, frames } = setup(t);
    const stop = observeVisibleCues(video, track, frame => frames.push(frame));
    fire(video, "seeking");
    video.currentTime = 10;
    track.activeCues = [row("new", 9, 12)];
    fire(video, "seeked");
    assert.equal(frames.at(-1).cue.text, "new");
    assert.equal(frames.at(-1).kind, "resume");
    stop();
});

test("native WebVTT shares decoded plain text without mounting a fragment", t => {
    const { track, cue, frames, start } = setup(t);
    cue.text = "A &amp; B";
    cue.getCueAsHTML = () => ({ textContent: "A & B" });
    const stop = start();
    assert.equal(frames.at(-1).cue.text, "A & B");
    for (const value of [" ", "x".repeat(513), null]) {
        cue.getCueAsHTML = () => ({ textContent: value });
        fire(track, "cuechange");
        assert.equal(frames.at(-1).kind, "pause");
        cue.getCueAsHTML = () => ({ textContent: "A & B" });
        fire(track, "cuechange");
    }
    stop();
});

test("markup and timed words are rejected before WebVTT parsing", t => {
    const { track, cue, frames, start } = setup(t);
    const stop = start();
    const parse = t.mock.fn(() => ({ textContent: "should not parse" }));
    cue.getCueAsHTML = parse;
    for (const raw of ["<b>bold &amp; plain</b>", "now &amp; <00:00:02.500>later"]) {
        cue.text = raw;
        fire(track, "cuechange");
        assert.equal(frames.at(-1).kind, "pause");
    }
    assert.equal(parse.mock.callCount(), 0);
    stop();
});
