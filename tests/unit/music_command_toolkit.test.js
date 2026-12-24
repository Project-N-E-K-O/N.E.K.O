'use strict';
// The toolkit tool's music_command handling in static/app/app-websocket.js:
// a play goes through music_play_url's cross-window arbitration with its own
// source, and a stop stops the owner, voids a play still waiting for that
// arbitration, and voids a play already inside the player's start pipeline.
const { readWebSocketSource } = require('../support/websocket-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const WS_SOURCE = readWebSocketSource();

function slice(startMarker, endMarker) {
    const start = WS_SOURCE.indexOf(startMarker);
    const end = WS_SOURCE.indexOf(endMarker, start);
    assert.ok(start > 0 && end > start, 'markers found: ' + startMarker);
    return WS_SOURCE.slice(start, end);
}

function commandHarness({ player = null } = {}) {
    const calls = { plays: [], cancelQueued: 0, cancelPending: 0, destroyed: [], events: [] };
    const win = {
        dispatchEvent: event => calls.events.push(event.type),
        getMusicPlayerInstance: () => player,
        destroyMusicPlayer: (...args) => calls.destroyed.push(args),
        cancelQueuedMusicDispatch: () => { calls.cancelQueued += 1; },
        cancelPendingMusicMediaReady: () => { calls.cancelPending += 1; },
    };
    const source = slice('    var _musicCommandStopGeneration = 0;', '    // 多窗口分发形态下同一条 WS 消息会被');
    const ctx = vm.createContext({
        window: win,
        CustomEvent,
        console,
        handleMusicPlayUrlResponse: (response, options) => calls.plays.push({ response, options }),
    });
    const handle = vm.runInContext(`(function(){ var _jukeboxSupersedeGeneration = 0; ${source}\n return handleMusicCommandResponse; })()`, ctx);
    return { handle, calls, win };
}

test('a play goes through the play-url arbitration as a toolkit play', () => {
    const { handle, calls } = commandHarness();
    handle({ type: 'music_command', op: 'play', url: '/api/music/play/netease/1', name: 'n', artist: 'a', request_id: 'r1' });
    assert.equal(calls.plays.length, 1);
    assert.equal(calls.plays[0].options.source, 'toolkit');
    assert.equal(calls.plays[0].options.isCurrent(), true);
    handle({ type: 'music_command', op: 'play', name: 'no url' });
    assert.equal(calls.plays.length, 1);
});

test('a stop voids a play still waiting, cancels the start pipeline and stops the owner', () => {
    const { handle, calls } = commandHarness({ player: {} });
    handle({ type: 'music_command', op: 'play', url: '/u', request_id: 'r1' });
    const waiting = calls.plays[0].options;
    handle({ type: 'music_command', op: 'stop', request_id: 'r2' });
    assert.equal(waiting.isCurrent(), false);
    assert.equal(calls.cancelQueued, 1);
    assert.equal(calls.cancelPending, 1);
    assert.deepEqual(calls.destroyed, [[true, true, true]]);
    // A later play is current again.
    handle({ type: 'music_command', op: 'play', url: '/u', request_id: 'r3' });
    assert.equal(calls.plays[1].options.isCurrent(), true);
});

test('a stop in a window without the player still voids a pipeline in flight but destroys nothing', () => {
    const { handle, calls } = commandHarness({ player: null });
    handle({ type: 'music_command', op: 'stop' });
    assert.equal(calls.cancelPending, 1);
    assert.deepEqual(calls.events, ['neko:music-stop'], 'a countdown may exist before there is a player');
    assert.deepEqual(calls.destroyed, []);
});

test('a play voided before dispatch is never handed to the player', async () => {
    const source = slice('    async function dispatchMusicPlayUrlResponse(response, reason, playOptions) {', '    function handleMusicPlayUrlResponse(');
    const dispatched = [];
    const ctx = vm.createContext({
        window: { dispatchMusicPlay: async (track, options) => { dispatched.push({ track, options }); return true; } },
        console,
        getMusicPlayUrlClaimKey: () => 'k',
        claimMusicPlayUrl: () => 't',
        isJukeboxPlaying: () => false,
        handleJukeboxControlResponse: () => {},
    });
    const dispatch = vm.runInContext(`(function(){ var _jukeboxSupersedeGeneration = 0; ${source}\n return dispatchMusicPlayUrlResponse; })()`, ctx);
    assert.equal(await dispatch({ url: '/u', name: 'n', artist: 'a' }, 'websocket', { source: 'toolkit', isCurrent: () => false }), false);
    assert.equal(dispatched.length, 0);
    assert.equal(await dispatch({ url: '/u', name: 'n', artist: 'a' }, 'websocket', { source: 'toolkit', isCurrent: () => true }), true);
    assert.equal(dispatched[0].options.source, 'toolkit');
    // Plugin plays keep their own source.
    await dispatch({ url: '/p', name: 'n', artist: 'a' }, 'websocket');
    assert.equal(dispatched[1].options.source, 'music_play_url');
});

test('a toolkit play carries its request id in the cross-window claim key', () => {
    const source = slice('    function getMusicPlayUrlClaimKey(response) {', '    function hasMusicPlayUrlClaim(key) {');
    const key = vm.runInContext(`(function(){ ${source}\n return getMusicPlayUrlClaimKey; })()`, vm.createContext({}));
    assert.notEqual(key({ url: '/u', name: 'n', artist: 'a', request_id: 'r1' }), key({ url: '/u', name: 'n', artist: 'a', request_id: 'r2' }));
    assert.equal(key({ url: '/u', name: 'n', artist: 'a' }), JSON.stringify(['/u', 'n', 'a']));
});

test('a new connection voids a toolkit play still waiting for the arbitration timers', () => {
    const body = slice('    function connectWebSocket() {', 'S._conversationLanguageHydration = hydrateConversationLanguage(');
    const cancelAt = body.indexOf('window.cancelQueuedMusicDispatch();');
    const voidAt = body.indexOf('cancelPendingMusicCommand();');
    assert.match(WS_SOURCE, /function cancelPendingMusicCommand\(\) \{\s*_musicCommandStopGeneration\+\+;/);
    assert.ok(cancelAt > 0 && voidAt > cancelAt, 'the connection switch bumps the toolkit play generation');
    // The bump is what the arrival check compares against.
    const { handle, calls } = commandHarness();
    handle({ op: 'play', url: '/u' });
    const { isCurrent } = calls.plays[0].options;
    assert.equal(isCurrent(), true);
});

function jukeboxHarness(win) {
    const forwarded = [];
    const source = slice('    var _musicCommandStopGeneration = 0;', '    // 多窗口分发形态下同一条 WS 消息会被');
    const ctx = vm.createContext({
        window: win,
        console,
        handleMusicPlayUrlResponse: () => {},
        handleJukeboxControlResponse: (msg) => forwarded.push(msg),
    });
    const handle = vm.runInContext(`(function(){ var _jukeboxSupersedeGeneration = 0; ${source}\n return handleMusicCommandResponse; })()`, ctx);
    return { handle, forwarded };
}

test('a stop reaches a jukebox that has its own player or a standalone owner window', () => {
    for (const State of [{ player: {}, isPlaying: true }, { player: {}, isPaused: true }]) {
        const own = jukeboxHarness({ Jukebox: { State } });
        own.handle({ op: 'stop' });
        assert.equal(own.forwarded.length, 1);
        assert.equal(own.forwarded[0].command.action, 'stop');
    }

    const owner = jukeboxHarness({ __nekoJukeboxLoader: { hasControlOwner: () => true } });
    owner.handle({ op: 'stop' });
    assert.equal(owner.forwarded.length, 1);

    // No jukebox playing: nothing is loaded or forwarded just to stop nothing.
    const none = jukeboxHarness({ __nekoJukeboxLoader: { hasControlOwner: () => false } });
    none.handle({ op: 'stop' });
    assert.equal(none.forwarded.length, 0);
});

test('a stop voids a jukebox play still waiting for its shards without loading them', () => {
    const forwarded = [];
    const source = slice('    var _musicCommandStopGeneration = 0;', '    // 多窗口分发形态下同一条 WS 消息会被');
    const ctx = vm.createContext({
        window: { __nekoJukeboxLoader: { hasControlOwner: () => false } },
        console,
        handleMusicPlayUrlResponse: () => {},
        handleJukeboxControlResponse: (msg) => forwarded.push(msg),
    });
    const api = vm.runInContext(`(function(){ var _jukeboxSupersedeGeneration = 0; ${source}
        return { handle: handleMusicCommandResponse, generation: function () { return _jukeboxSupersedeGeneration; } }; })()`, ctx);
    api.handle({ op: 'stop' });
    assert.equal(api.generation(), 1);
    assert.equal(forwarded.length, 0);
});

test('a stop voids a first jukebox play still resolving, without stopping an idle jukebox', () => {
    let voided = 0;
    const cancels = [];
    const { handle, forwarded } = jukeboxHarness({
        __nekoJukeboxLoader: { hasControlOwner: () => false },
        Jukebox: {
            State: { player: null },
            voidPendingPlay: () => { voided += 1; },
            // Would move playRequestId and abort an idle restore under way.
            cancelActivePlayback: (options) => cancels.push(options),
        },
    });
    handle({ type: 'music_command', op: 'stop' });
    assert.deepEqual(forwarded, []);
    assert.equal(voided, 1);
    assert.deepEqual(cancels, []);
});

test('voiding a pending jukebox play cancels its preflight but not an idle restore', () => {
    const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'jukebox', 'jukebox', 'transport.js'), 'utf8');
    const start = source.indexOf('  voidPendingPlay: function() {');
    const end = source.indexOf('  isPlayCancelEpochCurrent: function(cancelEpoch) {', start);
    assert.ok(start > 0 && end > start);
    const Jukebox = { State: { playCancelEpoch: 3, playRequestId: 7 } };
    const methods = vm.runInContext(`({ ${source.slice(start, end)} })`, vm.createContext({ Jukebox }));
    methods.voidPendingPlay();
    assert.equal(Jukebox.State.playCancelEpoch, 4);
    assert.equal(Jukebox.State.playRequestId, 7);
});

test('a stop takes the jukebox stop path when its song plays on the shared player', () => {
    for (const State of [{ player: null, isPlaying: true }, { player: null, isVMDPlaying: true }]) {
        let voided = 0;
        const { handle, forwarded } = jukeboxHarness({
            __nekoJukeboxLoader: { hasControlOwner: () => false },
            Jukebox: { State, voidPendingPlay: () => { voided += 1; } },
        });
        handle({ type: 'music_command', op: 'stop' });
        assert.equal(forwarded.length, 1);
        assert.equal(forwarded[0].command.action, 'stop');
        assert.equal(voided, 0);
    }
});

test('a second stop after the jukebox stopped its own player leaves the idle restore alone', () => {
    // stopPlayback keeps State.player; a restore in progress waits on playRequestId.
    const State = { player: {}, isPlaying: false, isPaused: false, isVMDPlaying: false, playCancelEpoch: 0, playRequestId: 5 };
    const { handle, forwarded } = jukeboxHarness({
        __nekoJukeboxLoader: { hasControlOwner: () => false },
        Jukebox: {
            State,
            voidPendingPlay: () => { State.playCancelEpoch += 1; },
            cancelActivePlayback: () => { State.playRequestId += 1; },
        },
    });
    handle({ type: 'music_command', op: 'stop' });
    assert.deepEqual(forwarded, []);
    assert.equal(State.playRequestId, 5);
    assert.equal(State.playCancelEpoch, 1);
});

test('a stop ends the native bridge facade dance, also one still loading, without loading the jukebox', () => {
    for (const State of [{ pendingAnimationRequestId: 3 }, { isVMDPlaying: true, isPlaying: true }, {}]) {
        const stops = [];
        const { handle, forwarded } = jukeboxHarness({
            __nekoJukeboxLoader: { hasControlOwner: () => false },
            Jukebox: { __nativeBridgeFacade: true, State, stopVMD: (skip) => stops.push(skip) },
        });
        handle({ type: 'music_command', op: 'stop' });
        assert.deepEqual(forwarded, []);
        assert.deepEqual(stops, [false]);
    }
});

test('the native bridge facade stopVMD voids a loading dance and leaves an idle restore alone', () => {
    const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'jukebox', 'jukebox-loader.js'), 'utf8');
    const start = source.indexOf('      stopVMD: function(skipIdleRestore) {');
    const end = source.indexOf('        var modelType = facade.getModelType();', start);
    assert.ok(start > 0 && end > start);
    const body = source.slice(start, end) + '        return "stopped_playing"; } })';
    function run(State) {
        let restores = 0;
        const facade = { State, getModelType: () => 'mmd', restoreIdleAnimation: () => { restores += 1; } };
        const methods = vm.runInContext(`({ ${body}`, vm.createContext({ facade, window: {} }));
        methods.stopVMD(false);
        return restores;
    }
    // A dance still loading: its request is voided and the idle pose comes back.
    const loading = { playRequestId: 4, pendingAnimationRequestId: 4, isVMDPlaying: false };
    assert.equal(run(loading), 1);
    assert.equal(loading.playRequestId, 5);
    // Nothing playing or loading (an idle restore may be under way): untouched.
    const idle = { playRequestId: 4, pendingAnimationRequestId: null, isVMDPlaying: false };
    assert.equal(run(idle), 0);
    assert.equal(idle.playRequestId, 4);
});

test('a toolkit play stops a jukebox playing on its own before the hand-over; a voided one does not', async () => {
    const source = slice('    async function dispatchMusicPlayUrlResponse(response, reason, playOptions) {', '    function handleMusicPlayUrlResponse(');
    function harness(jukeboxPlaying, jukebox) {
        const events = [];
        const ctx = vm.createContext({
            window: {
                dispatchMusicPlay: async () => { events.push('dispatch'); return true; },
                Jukebox: jukebox || { voidPendingPlay: () => events.push('jukebox:void') },
            },
            console,
            getMusicPlayUrlClaimKey: () => 'k',
            claimMusicPlayUrl: () => 't',
            isJukeboxPlaying: () => jukeboxPlaying,
            handleJukeboxControlResponse: (msg) => events.push('jukebox:' + msg.command.action),
        });
        const api = vm.runInContext(`(function(){ var _jukeboxSupersedeGeneration = 0; ${source}
            return { dispatch: dispatchMusicPlayUrlResponse, generation: function () { return _jukeboxSupersedeGeneration; } }; })()`, ctx);
        return { dispatch: api.dispatch, generation: api.generation, events };
    }
    const track = { url: '/u', name: 'n', artist: 'a' };
    // The jukebox stops through getPlayer(), which prefers music_ui's player
    // once it exists: the stop must come before the hand-over.
    const played = harness(true);
    assert.equal(await played.dispatch(track, 'websocket', { source: 'toolkit', isCurrent: () => true }), true);
    assert.deepEqual(played.events, ['jukebox:stop', 'dispatch']);

    const voided = harness(true);
    await voided.dispatch(track, 'websocket', { source: 'toolkit', isCurrent: () => false });
    assert.deepEqual(voided.events, []);

    assert.equal(voided.generation(), 0);

    // Not playing yet, maybe still resolving its song: the pending jukebox play and any
    // queued jukebox command are voided before the hand-over, playRequestId is left alone.
    const idle = harness(false);
    await idle.dispatch(track, 'websocket', { source: 'toolkit', isCurrent: () => true });
    assert.deepEqual(idle.events, ['jukebox:void', 'dispatch']);
    assert.equal(idle.generation(), 1);

    // The native bridge facade has no song to void.
    const facade = harness(false, { __nativeBridgeFacade: true, voidPendingPlay: () => assert.fail('voided the facade') });
    await facade.dispatch(track, 'websocket', { source: 'toolkit', isCurrent: () => true });
    assert.deepEqual(facade.events, ['dispatch']);

    // A plugin's music_play_url keeps its old behaviour.
    const plugin = harness(true);
    await plugin.dispatch(track, 'websocket');
    assert.deepEqual(plugin.events, ['dispatch']);
    assert.equal(plugin.generation(), 0);
});

test('the jukebox auto-advance gives up when a stop moved the cancel epoch meanwhile', () => {
    const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'jukebox', 'jukebox', 'transport.js'), 'utf8');
    const scheduled = source.indexOf('const scheduledCancelEpoch = Jukebox.State.playCancelEpoch;');
    const check = source.indexOf('if (!Jukebox.isPlayCancelEpochCurrent(scheduledCancelEpoch)) {', scheduled);
    const playCall = source.indexOf('Jukebox.playSong(nextSong.id', scheduled);
    assert.ok(scheduled > 0 && check > scheduled && playCall > check, 'the timer checks the epoch before playing');
    const guard = source.slice(check, source.indexOf('}', check) + 1);
    assert.match(guard, /restoreRandomQueue\(\);\s*Jukebox\.settleIdleRestore\(\);\s*return;/);
});

test('a stop cancelled on arrival restores the idle pose once, after the queued stop', () => {
    const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'jukebox', 'jukebox', 'transport.js'), 'utf8');
    function cut(startMarker, endMarker) {
        const start = source.indexOf(startMarker);
        const end = source.indexOf(endMarker, start);
        assert.ok(start > 0 && end > start, 'markers found: ' + startMarker);
        return source.slice(start, end);
    }
    const body = cut('  settleIdleRestore: function() {', '  isPlayCancelEpochCurrent: function(cancelEpoch) {')
        + cut('  stopPlayback: function(options = {}) {', '  _resetToNoneMode: function() {');
    const restores = [];
    const State = {
        isPlaying: true, isPaused: false, isVMDPlaying: true, idleRestorePending: false,
        playCancelEpoch: 0, playRequestId: 3, currentSong: { name: 's' }, audioElement: null,
    };
    const Jukebox = {
        State,
        getPlayer: () => null,
        getModelType: () => 'live2d',
        clearRandomQueue: () => {},
        updateStoppedStatus: () => {},
        // The real restore takes playRequestId when it starts and gives up once it moves.
        restoreIdleAnimation: () => { State.idleRestorePending = false; restores.push(State.playRequestId); },
    };
    Object.assign(Jukebox, vm.runInContext(`({ ${body} })`, vm.createContext({ Jukebox, window: {} })));

    // Arrival: the sound and the dance stop now, the restore is left owed.
    Jukebox.cancelActivePlayback({ silenceAudio: true, deferIdleRestore: true });
    assert.equal(State.isVMDPlaying, false);
    assert.equal(State.idleRestorePending, true);
    assert.deepEqual(restores, []);
    // The queued stop (executeControl) moves playRequestId, then settles the restore.
    State.playRequestId += 1;
    Jukebox.stopPlayback();
    assert.deepEqual(restores, [State.playRequestId]);

    // Without a queued stop behind it (next / previous / play), the cancel restores at once as before.
    State.isVMDPlaying = true;
    Jukebox.cancelActivePlayback({ silenceAudio: true });
    assert.equal(restores.length, 2);
});

test('a stop that went to the owner window settles an idle restore left owed locally', async () => {
    const source = slice('    function handleJukeboxControlResponse(response) {', '    function cancelPendingMusicCommand(');
    let settled = 0;
    const cancels = [];
    const win = {
        Jukebox: {
            cancelActivePlayback: (options) => cancels.push(options),
            settleIdleRestore: () => { settled += 1; },
        },
    };
    const ctx = vm.createContext({ window: win, console, Promise });
    const handle = vm.runInContext(`(function(){
        var _jukeboxSupersedeGeneration = 0;
        var _jukeboxControlQueue = Promise.resolve();
        function isSecondaryJukeboxControlSurface() { return false; }
        function dispatchJukeboxControl(payload) {
            return payload.query === 'fail' ? Promise.reject(new Error('owner gone')) : Promise.resolve({ ok: true, forwarded: true });
        }
        ${source}
        return function (msg) { handleJukeboxControlResponse(msg); return _jukeboxControlQueue; };
    })()`, ctx);
    await handle({ type: 'jukebox_control', command: { action: 'stop' } });
    assert.equal(cancels.length, 1);
    assert.equal(cancels[0].deferIdleRestore, true);
    assert.equal(settled, 1);
    // A stop whose dispatch failed settles it as well.
    await handle({ type: 'jukebox_control', command: { action: 'stop', query: 'fail' } });
    assert.equal(settled, 2);
    // Other actions keep restoring on cancel and do not settle afterwards.
    await handle({ type: 'jukebox_control', command: { action: 'play', query: 'x' } });
    assert.equal(cancels[2].deferIdleRestore, false);
    assert.equal(settled, 2);
});

test('the standalone owner restores the idle pose on the cancel signal, not behind its serve queue', () => {
    const source = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'jukebox', 'jukebox', 'transport.js'), 'utf8');
    const start = source.indexOf('        Jukebox.State.controlOwnerPending = keep;');
    const end = source.indexOf("      if (data.type !== 'jukebox_control_request') return;", start);
    assert.ok(start > 0 && end > start);
    const handler = source.slice(start, end);
    assert.match(handler, /Jukebox\.cancelActivePlayback\(\{ silenceAudio: !cancelIsRelative \}\);/);
    assert.doesNotMatch(handler, /deferIdleRestore:/);
});
