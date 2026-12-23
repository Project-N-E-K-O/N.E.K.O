# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Behavioral cover for overlapping ``startMicCapture()`` attempts.

``startAudioWorklet`` gained a per-attempt cancellation token and an unwind
path so a microphone start superseded mid-open cannot commit against a lease
the backend already revoked. Everything else that guards that machinery is a
STATIC test (``test_mic_lease_static.py``, ``test_app_websocket_static.py``)
-- source-level assertions that can pin which calls exist, but not what two
concurrent attempts do to each other.

They could not. ``startMicCapture`` has no re-entrancy guard and several of
its callers are fire-and-forget, so two attempts genuinely overlap -- and
every stage of the open window used to run through the module globals
(``S.stream`` / ``S.audioContext`` / ``S.micGainNode`` / ``S.inputAnalyser`` /
``S.workletNode``), which by then could belong to the OTHER attempt. Four
distinct defects came out of that one shape:

* the unwind reset the globals blindly, so a loser stopped the WINNER's
  tracks and nulled its context; the winner then threw on
  ``S.audioContext.sampleRate`` and the user had no microphone at all;
* the loser's post-await SETUP also ran through them: it built its worklet on
  the winner's context and spliced it into the winner's gain node -- two live
  worklets on one microphone, both uploading;
* ``S.stream`` was written before the token gate, so when the loser's
  ``getUserMedia`` settled last it took the slot and its unwind then nulled
  it, leaving the winner recording with ``S.stream === null`` -- nothing could
  stop those tracks again;
* the old-pipeline teardown at the top of ``startAudioWorklet`` was not
  token-gated, so an attempt superseded while still in ``getUserMedia`` came
  back and closed the winner's freshly published context.

The shape is now: build everything attempt-local, publish all five fields at
ONE point past the token gate, and tear down only what this attempt made.
These cases drive the real module under a stubbed browser and assert that.
The control case (one attempt, same harness) is asserted alongside, because a
harness that cannot commit a microphone would report the race as "fixed" for
the wrong reason.
"""

import json
import shutil
import textwrap
from pathlib import Path

import pytest

from tests.node_harness import run_node_script


APP_AUDIO_CAPTURE_PATH = (
    Path(__file__).resolve().parents[2] / "static" / "app" / "app-audio-capture.js"
)


_HARNESS = r"""
const { flatDomainScript } = require(require('node:path').join(process.cwd(), 'tests/helpers/flat-domain-source.cjs'));
const vm = require('node:vm');

const source = flatDomainScript(__APP_AUDIO_CAPTURE_PATH__);

function assert(cond, msg) {
  if (!cond) throw new Error('ASSERT: ' + msg);
}

// One sandbox per scenario: the module keeps its cancellation generation in
// module scope, so scenarios must not share an instance.
function loadModule() {
  const streams = [];
  const contexts = [];
  const workletNodes = [];
  const nodes = [];
  // Gates for the two real await points inside the open window, so an attempt
  // can be parked at either one: audioWorklet.addModule() (a network fetch)
  // and getUserMedia() (device open / permission).
  let addModuleGate = Promise.resolve();
  let getUserMediaGate = Promise.resolve();
  // getUserMedia 调用序号 -> 返回一条 readyState 已是 ended 的音轨。
  const endedTrackOnGetUserMediaCall = new Set();
  const getUserMediaCalls = [];
  const getUserMediaFailures = [];
  const statusToasts = [];
  const removedStorageKeys = [];
  let selectionChangeOnGetUserMediaCall = null;
  let invalidateOnGetUserMediaCall = null;
  // Blink caps hardware AudioContexts per document (~6), so `new AudioContext()`
  // genuinely throws in the field once starts have leaked.
  let captureContextThrows = false;
  let runDeferredTimeouts = false;
  // When set, timers are recorded instead of dropped so a case can fire one
  // by hand (e.g. the settings mic-test watchdog).
  let capturedTimeouts = null;

  class FakeMediaStream {
    constructor(id, track) {
      this.id = id;
      this.track = track;
    }
    getTracks() { return [this.track]; }
    getAudioTracks() { return [this.track]; }
  }

  function makeStream() {
    const track = {
      stopped: false,
      enabled: true,
      muted: false,
      readyState: 'live',
      label: 'mic',
      stop() { this.stopped = true; this.readyState = 'ended'; },
    };
    const stream = new FakeMediaStream(streams.length + 1, track);
    streams.push(stream);
    return stream;
  }

  // Nodes remember the context they were built on and what they are CURRENTLY
  // wired into, so a test can ask "whose graph is this node in right now?" --
  // the question the duplicate-worklet defect turns on.
  //
  // disconnect() really removes, per CodeRabbit: a no-op stub makes `connected`
  // grow-only, which both flags a connect-then-correctly-disconnect
  // implementation as a duplicate AND leaves the assertions unable to tell
  // "never connected" from "connected then torn down" -- so the loser's
  // teardown could be deleted outright and stay green.
  function trackNode(node) {
    nodes.push(node);
    return node;
  }

  function makeNode(context, extra) {
    return trackNode(Object.assign(
      {
        context,
        connected: [],
        connect(target) { this.connected.push(target); },
        disconnect(target) {
          if (target === undefined) { this.connected.length = 0; return; }
          const at = this.connected.indexOf(target);
          if (at >= 0) this.connected.splice(at, 1);
        },
      },
      extra || {},
    ));
  }

  class FakeAudioContext {
    constructor(options) {
      // Only the CAPTURE context takes options ({sampleRate: 48000}); the TTS
      // playback context is constructed bare, so this fails just the one the
      // scenario is about.
      if (options && captureContextThrows) {
        throw new Error('AudioContext construction failed');
      }
      this.state = 'running';
      this.sampleRate = 48000;
      contexts.push(this);
      this.id = contexts.length;
      this.audioWorklet = { addModule: () => addModuleGate };
    }
    close() { this.state = 'closed'; return Promise.resolve(); }
    createMediaStreamSource() { return makeNode(this, { __kind: 'source' }); }
    createGain() { return makeNode(this, { __kind: 'gain', gain: { value: 0 } }); }
    createAnalyser() {
      return makeNode(this, {
        __kind: 'analyser', fftSize: 0, smoothingTimeConstant: 0,
        // A steady mid-level signal, so any sample of this analyser is non-zero.
        getFloatTimeDomainData(buffer) { buffer.fill(0.5); },
      });
    }
    resume() { return Promise.resolve(); }
  }

  const element = () => ({
    classList: { add() {}, remove() {}, contains: () => false },
    disabled: false,
    style: {},
    setAttribute() {},
    removeAttribute() {},
  });

  const appState = {
    isRecording: false, isPlaying: false, isMicMuted: false,
    stream: null, audioContext: null, workletNode: null, micGainNode: null,
    inputAnalyser: null, audioPlayerContext: null, microphoneGainDb: 0,
    selectedMicrophoneId: null, socket: null, voiceInputRouteBlocked: false,
    gameVoiceSttGateActive: false,
  };

  const sandbox = {
    // Every console method the module can reach, not just the ones the
    // passing path uses: a missing one turns a real assertion failure into a
    // TypeError, which still reddens but reports the wrong cause.
    console: { log() {}, info() {}, warn() {}, error() {}, debug() {},
               dir() {}, trace() {}, table() {}, group() {}, groupEnd() {} },
    // Every module-scope timer here is a deferred UI/permission side effect
    // (mic permission pre-request, floating list render). Suppressing them
    // keeps the harness to the capture pipeline and lets node exit cleanly.
    setTimeout: (callback, delay) => {
      if (capturedTimeouts) {
        const timer = { callback, delay, cleared: false };
        capturedTimeouts.push(timer);
        return timer;
      }
      if (runDeferredTimeouts) Promise.resolve().then(callback);
      return 0;
    },
    clearTimeout: (timer) => {
      if (timer && typeof timer === 'object') timer.cleared = true;
    },
    setInterval: () => 0,
    clearInterval: () => {},
    requestAnimationFrame: () => 0,
    cancelAnimationFrame: () => {},
    AudioContext: FakeAudioContext,
    AudioWorkletNode: class {
      constructor(context) {
        this.context = context;
        this.__kind = 'worklet';
        this.connected = [];
        this.port = { onmessage: null, postMessage() {} };
        workletNodes.push(this);
        nodes.push(this);
      }
      connect(target) { this.connected.push(target); }
      disconnect(target) {
        if (target === undefined) { this.connected.length = 0; return; }
        const at = this.connected.indexOf(target);
        if (at >= 0) this.connected.splice(at, 1);
      }
    },
    MediaStream: FakeMediaStream,
    WebSocket: { OPEN: 1 },
    CustomEvent: class { constructor(type, init) { this.type = type; Object.assign(this, init || {}); } },
    localStorage: {
      getItem: () => null,
      setItem() {},
      removeItem(key) { removedStorageKeys.push(key); },
    },
    fetch: async () => ({ ok: true }),
    navigator: {
      mediaDevices: {
        getUserMedia: async (constraints) => {
          getUserMediaCalls.push(constraints);
          const callNumber = getUserMediaCalls.length;
          await getUserMediaGate;
          if (
            selectionChangeOnGetUserMediaCall
            && selectionChangeOnGetUserMediaCall.callNumber === callNumber
          ) {
            appState.selectedMicrophoneId = selectionChangeOnGetUserMediaCall.deviceId;
            selectionChangeOnGetUserMediaCall = null;
          }
          if (invalidateOnGetUserMediaCall === callNumber) {
            sandbox.window.invalidatePendingMicStart();
            invalidateOnGetUserMediaCall = null;
          }
          if (getUserMediaFailures.length > 0) {
            throw getUserMediaFailures.shift();
          }
          const stream = makeStream();
          if (endedTrackOnGetUserMediaCall.delete(callNumber)) stream.track.readyState = 'ended';
          return stream;
        },
        enumerateDevices: async () => [],
        addEventListener() {},
      },
      permissions: { query: async () => ({ state: 'granted', addEventListener() {} }) },
    },
    document: {
      documentElement: element(),
      head: { appendChild() {} },
      body: { appendChild() {} },
      getElementById: () => null,
      createElement: () => element(),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
  };
  // The floating mic button is the observable half of the caller-side UI
  // restore: both the commit path and the unwind path drive it.
  const micButtonStates = [];
  const composerHiddenStates = [];
  sandbox.window = {
    appState,
    appConst: {},
    // Identity so a test can read back which dB the publish actually applied.
    appUtils: { isMobile: () => false, dbToLinear: (db) => db },
    AudioContext: FakeAudioContext,
    addEventListener() {}, dispatchEvent() {},
    showStatusToast(...args) { statusToasts.push(args); }, t: (key) => key,
    localStorage: sandbox.localStorage,
    syncFloatingMicButtonState(on) { micButtonStates.push(on); },
    syncVoiceChatComposerHidden(hidden) { composerHiddenStates.push(hidden); },
  };
  sandbox.globalThis = sandbox;

  vm.createContext(sandbox);
  vm.runInContext(source, sandbox, { filename: 'app-audio-capture.js' });

  return {
    mod: sandbox.window.appAudioCapture,
    win: sandbox.window,
    S: appState,
    streams,
    contexts,
    workletNodes,
    nodes,
    micButtonStates,
    composerHiddenStates,
    getUserMediaCalls,
    statusToasts,
    removedStorageKeys,
    // `addModule: () => addModuleGate` reads the gate at CALL time, so an
    // attempt already parked keeps awaiting the promise it captured even
    // after `unpark()` swaps the gate for the next attempt. That is what lets
    // the winner commit FIRST and the loser unwind after it -- the ordering
    // the caller-side UI guard exists for.
    parkAddModule() {
      let release;
      const parked = new Promise((resolve) => { release = resolve; });
      addModuleGate = parked;
      return release;
    },
    unparkAddModule() {
      addModuleGate = Promise.resolve();
    },
    parkGetUserMedia() {
      let release;
      const parked = new Promise((resolve) => { release = resolve; });
      getUserMediaGate = parked;
      return release;
    },
    parkAudioPlayerSetup() {
      let release;
      const parked = new Promise((resolve) => { release = resolve; });
      sandbox.window.ensureAudioPlayerContext = async () => {
        await parked;
        if (!appState.audioPlayerContext) {
          appState.audioPlayerContext = new FakeAudioContext();
        }
        return appState.audioPlayerContext;
      };
      return release;
    },
    unparkGetUserMedia() {
      getUserMediaGate = Promise.resolve();
    },
    failCaptureContext() {
      captureContextThrows = true;
    },
    endTrackOnGetUserMediaCall(callNumber) {
      endedTrackOnGetUserMediaCall.add(callNumber);
    },
    failNextGetUserMedia(error) {
      getUserMediaFailures.push(error || new Error('getUserMedia failed'));
    },
    changeSelectionOnGetUserMediaCall(callNumber, deviceId) {
      selectionChangeOnGetUserMediaCall = { callNumber, deviceId };
    },
    invalidateStartOnGetUserMediaCall(callNumber) {
      invalidateOnGetUserMediaCall = callNumber;
    },
    enableDeferredTimeouts() {
      runDeferredTimeouts = true;
    },
    captureTimeouts() {
      capturedTimeouts = [];
      return capturedTimeouts;
    },
    // stopProactiveChatSchedule is the LAST thing on the success path, so this
    // throws only after the pipeline has committed and published.
    failAfterCommit() {
      sandbox.window.stopProactiveChatSchedule = () => {
        throw new Error('post-commit failure');
      };
    },
    failAddModule(error) {
      addModuleGate = Promise.reject(error || new Error('addModule failed'));
      // Nothing awaits this rejection until the module does; keep node from
      // reporting it as unhandled in the meantime.
      addModuleGate.catch(() => {});
    },
  };
}

async function settle(times) {
  for (let i = 0; i < (times || 60); i += 1) await Promise.resolve();
}

async function raceCase() {
  const env = loadModule();

  // #1 parks inside startAudioWorklet, where the real one awaits addModule().
  const releaseFirst = env.parkAddModule();
  const first = env.mod.startMicCapture();
  await settle();
  assert(env.streams.length === 1, 'attempt #1 should have opened a device');
  assert(env.S.stream === null,
         'an in-flight attempt must stay invisible in S.stream until it wins');

  // #2 overlaps -- a device-change restore, or the session_started auto-start.
  // It does NOT park, so it runs all the way to its commit while #1 is still
  // suspended: the loser then unwinds against a fully live winner, which is
  // the ordering both halves of the fix have to survive.
  env.unparkAddModule();
  const second = env.mod.startMicCapture();
  await settle();
  const secondStarted = await second;
  assert(secondStarted === true, 'the winning attempt must report capture success');
  assert(env.S.stream === env.streams[1], 'attempt #2 should have published its stream');
  assert(env.S.isRecording === true, 'attempt #2 should have committed');
  assert(env.micButtonStates[env.micButtonStates.length - 1] === true,
         'attempt #2 should have lit the floating mic button');
  // The publish is all-or-nothing: a field left out of it is a live pipeline
  // the rest of the module cannot see. S.inputAnalyser in particular drives
  // silence detection and the volume meter, so dropping it yields a working
  // mic with a frozen meter -- silent, and exactly the symptom this module
  // works hard elsewhere to avoid.
  assert(env.S.audioContext !== null && env.S.micGainNode !== null
         && env.S.inputAnalyser !== null && env.S.workletNode !== null,
         'the winning publish must include every graph field');
  assert(env.S.micGainNode.context === env.S.audioContext
         && env.S.inputAnalyser.context === env.S.audioContext,
         'every published node must belong to the published context');
  assert(env.S.isPlaying === false,
         'committing releases the focus-mode playback guard');

  // Only now let the superseded attempt resume and unwind.
  releaseFirst();
  const firstObservedPipeline = await first;
  assert(firstObservedPipeline === true,
         'a superseded attempt must observe and preserve the winning pipeline');

  assert(env.streams[0].getTracks()[0].stopped === true,
         'the superseded attempt must stop its OWN stream');
  assert(env.streams[1].getTracks()[0].stopped === false,
         "the superseded attempt must not stop the winner's stream");
  assert(env.S.stream === env.streams[1],
         "S.stream must still be the winner's stream, not null");
  assert(env.S.audioContext !== null && env.S.audioContext.state === 'running',
         "the winner's AudioContext must survive the loser's unwind");
  assert(env.S.isRecording === true,
         'the winner must still be recording after the loser unwinds');
  assert(env.S.workletNode !== null && env.S.micGainNode !== null,
         "the winner's graph nodes must not be cleared by the loser");
  assert(env.micButtonStates[env.micButtonStates.length - 1] === true,
         'the loser must not paint "not recording" over the recording winner');

  // Codex P2. Scoping only the TEARDOWN is not enough: the loser resumes from
  // addModule() and does all its post-await graph SETUP through the shared
  // globals too, which by then are the winner's. It built its worklet on the
  // winner's context, overwrote S.workletNode, and spliced itself into the
  // winner's gain node -- two live worklets on one microphone, both uploading,
  // and the winner's own node orphaned where no teardown would ever find it.
  assert(env.S.workletNode.context === env.S.audioContext,
         "S.workletNode must belong to the winner's own AudioContext");
  const winnerWorklets = env.S.micGainNode.connected.filter((t) => t && t.__kind === 'worklet');
  assert(winnerWorklets.length === 1,
         'exactly one worklet may hang off the winning gain node, found ' + winnerWorklets.length);
  assert(winnerWorklets[0] === env.S.workletNode,
         'the worklet in the winning graph must be the one S.workletNode names');
  env.workletNodes.forEach((node) => {
    assert(node === env.S.workletNode || node.context !== env.S.audioContext,
           "no abandoned worklet may be left alive on the winner's context");
  });

  // The loser's own node must be silenced, not merely left out of S.*: its
  // processor can already have a frame in flight, and the handler closes over
  // S.socket / S.isRecording, both of which the WINNER has now made live. An
  // unsilenced loser therefore uploads duplicate PCM into the winner's turn.
  const loserWorklets = env.workletNodes.filter((n) => n !== env.S.workletNode);
  assert(loserWorklets.length === 1, 'the superseded attempt should have built one worklet');
  assert(loserWorklets[0].port.onmessage === null,
         "the superseded worklet's port handler must be cleared, not left armed");
  assert(env.contexts.some((c) => c !== env.S.audioContext && c.state === 'closed'),
         "the superseded attempt must close its own context");
  // Now that disconnect() really removes, "torn down" is distinguishable from
  // "never wired up": every gain node except the winner's must have been
  // unwired by discardOwnPipeline, so deleting that teardown reddens here
  // rather than passing because the loser happened to stay out of S.*.
  env.nodes
    .filter((n) => n.__kind === 'gain' && n !== env.S.micGainNode)
    .forEach((gain) => {
      assert(gain.connected.length === 0,
             "a superseded attempt's gain node must be disconnected, not left wired");
    });
}

async function streamPublishOrderCase() {
  // The stream used to be written by startMicCapture BEFORE the token gate,
  // i.e. outside the publish point -- and that write lands after an await, so
  // it was unordered with respect to the token. When the loser's getUserMedia
  // settles LAST it wrote S.stream last, and its unwind then legitimately saw
  // `S.stream === mediaStream` and nulled it, leaving the winner recording
  // with S.stream === null: stopRecording's `if (S.stream)` never stops those
  // tracks (OS mic indicator lit for the life of the page) and the
  // `S.stream && S.audioContext && S.workletNode` liveness probes read dead
  // against a live pipeline and open a second microphone on top of it.
  const env = loadModule();

  // #1 (older token) parks in getUserMedia -- a cold device open.
  const releaseGum = env.parkGetUserMedia();
  const first = env.mod.startMicCapture();
  await settle();
  assert(env.streams.length === 0, 'attempt #1 should still be waiting on the device');

  // #2 (newer token) opens against a now-warm device and commits.
  env.unparkGetUserMedia();
  const second = env.mod.startMicCapture();
  await settle();
  await second;
  assert(env.S.isRecording === true, 'attempt #2 should have committed');
  const winnerStream = env.S.stream;
  const winnerContext = env.S.audioContext;
  assert(winnerStream !== null, 'the winner published its stream');

  // Only NOW does the loser's device open finish -- so its stream write, if
  // there were one, would land last.
  releaseGum();
  const firstObservedPipeline = await first;
  assert(firstObservedPipeline === true,
         'the late loser must observe and preserve the winning pipeline');

  assert(env.S.stream === winnerStream,
         "a loser whose getUserMedia settles last must not take over S.stream");
  assert(winnerStream.getTracks()[0].stopped === false,
         "the winner's tracks must survive the late loser");
  assert(env.S.audioContext === winnerContext,
         "the winner's context must survive the late loser");
  assert(env.S.isRecording === true, 'the winner must still be recording');
  assert(env.micButtonStates[env.micButtonStates.length - 1] === true,
         'a getUserMedia loser must not paint "not recording" over the winner');
  const loserStream = env.streams.find((s) => s !== winnerStream);
  assert(loserStream && loserStream.getTracks()[0].stopped === true,
         'the late loser must still stop its own device');
}

async function controlCase() {
  const env = loadModule();
  const release = env.parkAddModule();
  const only = env.mod.startMicCapture();
  await settle();
  release();
  await only;

  assert(env.S.isRecording === true, 'a lone attempt must commit');
  assert(env.S.stream === env.streams[0], 'a lone attempt must keep its stream');
  assert(env.streams[0].getTracks()[0].stopped === false,
         'a lone attempt must not stop its own tracks');
  assert(env.micButtonStates[env.micButtonStates.length - 1] === true,
         'a lone attempt must light the floating mic button');
}

async function failClosedCase() {
  // The unwind's OTHER trigger, which must keep working: the backend
  // fail-closed the route while this single attempt was opening. Nothing
  // superseded it, so it owns every global it touches and must leave the
  // window fully torn down.
  const env = loadModule();
  const release = env.parkAddModule();
  const only = env.mod.startMicCapture();
  await settle();
  env.S.voiceInputRouteBlocked = true;
  // S.isPlaying is the focus-mode playback guard. Clearing it is part of
  // COMMITTING ("the user opened the mic, let their voice through"), so an
  // attempt that never commits must leave it alone -- otherwise a superseded
  // or fail-closed start silences the guard mid-TTS for whoever does own the
  // microphone.
  env.S.isPlaying = true;
  release();
  await only;

  assert(env.S.isPlaying === true,
         'an attempt that never commits must not clear the playback guard');

  // Asserted on work the attempt actually DID, not on fields that were never
  // written: with the pipeline attempt-local, `S.stream === null` and
  // `S.audioContext === null` are the harness's own starting state, so on
  // their own they would restate the fixture rather than cover the unwind.
  // contexts[] also holds S.audioPlayerContext (the TTS playback context that
  // startMicCapture creates on first use), so select the capture ones.
  const captureContexts = env.contexts.filter((c) => c !== env.S.audioPlayerContext);
  assert(captureContexts.length === 1, 'the attempt should have created one capture context');
  assert(captureContexts[0].state === 'closed',
         'a fail-closed unwind must close the context it created');
  assert(env.streams.length === 1 && env.streams[0].getTracks()[0].stopped === true,
         'a fail-closed unwind must stop the device it opened');
  assert(env.S.isRecording === false, 'a fail-closed route must not commit');
  assert(env.S.stream === null && env.S.audioContext === null,
         'a fail-closed attempt must never publish');
  assert(env.micButtonStates[env.micButtonStates.length - 1] === false,
         'a fail-closed unwind must restore the pre-start mic button');
}

async function restartThenFailClosedCase() {
  // The `S.audioContext === null` branch in discardOwnPipeline only does work
  // when a PREVIOUS pipeline was published and then torn down by the top of
  // startAudioWorklet -- which is the case a cold fail-closed start cannot
  // reach, and the reason the case above cannot cover it.
  const env = loadModule();
  await env.mod.startMicCapture();
  assert(env.S.isRecording === true, 'the first start should commit');
  const firstContext = env.S.audioContext;
  assert(env.S.inputAnalyser !== null, 'the first start published its analyser');

  const release = env.parkAddModule();
  const restart = env.mod.startMicCapture();
  await settle();
  assert(firstContext.state === 'closed',
         'the restart should have closed the previous context on entry');
  assert(env.S.audioContext === null && env.S.inputAnalyser === null
         && env.S.micGainNode === null && env.S.workletNode === null,
         'closing the previous pipeline must clear every handle to it, not just two');

  env.S.voiceInputRouteBlocked = true;
  release();
  await restart;

  assert(env.S.audioContext === null && env.S.micGainNode === null
         && env.S.inputAnalyser === null && env.S.workletNode === null,
         'after a fail-closed restart no stale graph handle may remain');
  const restartContext = env.contexts.filter((c) => c !== env.S.audioPlayerContext).pop();
  assert(restartContext !== firstContext && restartContext.state === 'closed',
         'the fail-closed restart must close its own context too');
}

async function addModuleFailureCase() {
  // The other way out of the try: addModule() rejects (worklet script 404s,
  // offline, CSP). Nothing was published, so this graph is unreachable from
  // S.* -- if the catch does not discard it, the AudioContext and the
  // microphone track leak with no later attempt able to find them.
  const env = loadModule();
  env.failAddModule(new Error('boom'));
  // A real setup failure must PROPAGATE, not look like a benign supersession:
  // returning falsy let app-buttons.js sail into its success path -- toast,
  // proactive vision, neko:voice-session-started -- with no capture pipeline
  // behind it, and never reach the error path that sends end_session.
  let workletThrew = null;
  try {
    await env.mod.startMicCapture();
  } catch (err) {
    workletThrew = err;
  }

  assert(workletThrew, 'a worklet setup failure must reach the session starter');
  assert(workletThrew.voiceWorkletSetupFailed === true,
         'a real setup failure must be distinguishable from an intentional cancellation');
  assert(env.S.isRecording === false, 'a failed addModule must not commit');
  const own = env.contexts.filter((c) => c !== env.S.audioPlayerContext).pop();
  assert(own, 'the attempt should have created a capture context');
  assert(own.state === 'closed', "a failed attempt must close its own AudioContext");
  assert(env.streams[0].getTracks()[0].stopped === true,
         'a failed attempt must stop its own microphone track');
  assert(env.S.stream === null, 'a failed attempt must drop its own stream reference');
  assert(env.S.audioContext === null, 'a failed attempt must not publish its context');
}

async function gainChangedDuringOpenCase() {
  // The published gain node is created before addModule() awaits, and the
  // attempt is deliberately absent from S.micGainNode for that whole window --
  // so setMicrophoneGain's poke at S.micGainNode lands on nothing. Unless the
  // publish re-reads S.microphoneGainDb, the slider and localStorage would show
  // the new dB while the live microphone stayed at the old one until the next
  // restart.
  const env = loadModule();
  const release = env.parkAddModule();
  const only = env.mod.startMicCapture();
  await settle();
  env.S.microphoneGainDb = 7;
  release();
  await only;

  assert(env.S.isRecording === true, 'the attempt should have committed');
  assert(env.S.micGainNode.gain.value === 7,
         'the committed graph must carry the gain set during the open window, got '
         + env.S.micGainNode.gain.value);
}

async function preWorkletSetupFailureCase() {
  // Codex P2. getUserMedia() succeeds, then `new AudioContext()` (or the
  // source/gain/analyser wiring) throws -- all of it BEFORE the try whose
  // catch runs discardOwnPipeline(). The stream is attempt-local and not yet
  // published, and `const ownStream` inside the try block is invisible to
  // `catch (err)`, so nothing could stop its tracks: the UI reported a failed
  // start while the browser microphone stayed live.
  const env = loadModule();
  env.failCaptureContext();

  let threw = false;
  try {
    await env.mod.startMicCapture();
  } catch (_) {
    threw = true;
  }

  assert(threw, 'startMicCapture should rethrow the setup failure');
  assert(env.streams.length === 1, 'the device was opened before the failure');
  assert(env.streams[0].getTracks()[0].stopped === true,
         'a start that fails before the worklet must still release the device it opened');
  assert(env.S.stream === null, 'a failed start must not publish its stream');
  assert(env.S.isRecording === false, 'a failed start must not commit');
}

async function postCommitFailureCase() {
  // The other side of releasing the stream on failure: once the attempt has
  // COMMITTED, its stream is the live microphone and belongs to the pipeline,
  // so a throw from the success path below the commit must not stop it. This
  // is what the `S.stream !== ownStream` guard on that release buys.
  const env = loadModule();
  env.failAfterCommit();

  let threw = false;
  try {
    await env.mod.startMicCapture();
  } catch (_) {
    threw = true;
  }

  assert(threw, 'the post-commit failure should propagate');
  // The catch clears S.isRecording for its own reasons, so the commit is
  // evidenced by the published pipeline rather than by that flag.
  assert(env.S.audioContext !== null && env.S.workletNode !== null,
         'the pipeline committed and published before the failure');
  assert(env.S.stream !== null, 'the committed stream stays published');
  assert(env.S.stream.getTracks()[0].stopped === false,
         'a failure AFTER the commit must not stop the live microphone');
}

async function stopRecordingCancelsAnInFlightStartCase() {
  // S.isRecording only flips at the very END of startAudioWorklet, so every
  // "stop the mic" path -- the user pressing stop, the server's auto_close_mic,
  // a websocket close -- hit stopRecording's `if (!S.isRecording) return` and
  // left an in-flight start to commit afterwards: the UI flipped back to
  // recording and the client re-claimed a lease the backend had just released.
  // Only the text-takeover and blocked-route aborts bumped the token.
  const env = loadModule();
  const release = env.parkAddModule();
  const attempt = env.mod.startMicCapture();
  await settle();
  assert(env.S.isRecording === false, 'the start has not committed yet');

  env.mod.stopRecording({ notifyServer: false });
  release();
  const started = await attempt;

  assert(env.S.isRecording === false,
         'a stop during the open window must cancel the start, not be overwritten by it');
  assert(env.streams[0].getTracks()[0].stopped === true,
         'the cancelled start must release the device it opened');
  assert(env.S.stream === null, 'a cancelled start must not publish its stream');
  assert(started === false,
         'stopRecording cancellation must propagate to the outer voice starter');
}

async function playbackSetupCancellationAvoidsMicrophoneOpenCase() {
  const env = loadModule();
  const release = env.parkAudioPlayerSetup();
  const attempt = env.mod.startMicCapture();
  await settle();
  assert(env.getUserMediaCalls.length === 0,
         'microphone acquisition must wait for playback sink setup');

  env.mod.stopRecording({ notifyServer: false });
  release();
  const started = await attempt;

  assert(started === false,
         'a start cancelled during playback setup must remain cancelled');
  assert(env.getUserMediaCalls.length === 0,
         'a cancelled playback setup must not open or prompt for the microphone');
  assert(env.streams.length === 0,
         'no microphone stream may be created after playback-setup cancellation');
  assert(env.micButtonStates[env.micButtonStates.length - 1] === false,
         'playback-setup cancellation must restore the microphone UI');
}

async function stalePlaybackSetupCancellationPreservesNewerPendingUiCase() {
  const env = loadModule();
  const release = env.parkAudioPlayerSetup();
  const olderAttempt = env.mod.startMicCapture();
  await settle();
  const newerAttempt = env.mod.startMicCapture();
  await settle();

  assert(env.composerHiddenStates.length === 2,
         'both pending starts should claim the shared composer UI');
  assert(env.composerHiddenStates.every((hidden) => hidden === true),
         'pending starts must keep the composer hidden before playback setup resolves');

  release();
  const [olderStarted, newerStarted] = await Promise.all([
    olderAttempt,
    newerAttempt,
  ]);

  assert(olderStarted === false,
         'the older playback-setup continuation must remain cancelled');
  assert(newerStarted === true && env.S.isRecording === true,
         'the newer pending start must commit normally');
  assert(env.composerHiddenStates.every((hidden) => hidden === true),
         'the stale cancellation must not restore the newer start\'s composer');
  assert(env.micButtonStates[env.micButtonStates.length - 1] === true,
         'the newer committed start must keep the floating microphone UI active');
}

async function entryTeardownReconcilesIsRecordingCase() {
  // The entry teardown closes the previous pipeline before the token gate. It
  // used to leave S.isRecording true, describing a microphone that no longer
  // exists -- and if the new attempt then unwound, the caller's UI restore was
  // skipped precisely BECAUSE S.isRecording was true.
  const env = loadModule();
  await env.mod.startMicCapture();
  assert(env.S.isRecording === true, 'the first start committed');
  const firstContext = env.S.audioContext;

  const release = env.parkAddModule();
  const restart = env.mod.startMicCapture();
  await settle();

  assert(firstContext.state === 'closed', 'the restart closed the previous pipeline');
  assert(env.S.isRecording === false,
         'the flag must not claim a live microphone once its pipeline is closed');

  release();
  await restart;
  assert(env.S.isRecording === true, 'a successful restart still ends up recording');
}

async function staleRecordingFlagDoesNotMasqueradeAsWinnerCase() {
  // The device-switch path can leave the recording flag true while its old
  // graph is already gone and the replacement is opening. A second selection
  // change cancels that replacement; the stale flag alone must not be mistaken
  // for a concurrently committed winning pipeline.
  const env = loadModule();
  env.S.isRecording = true;
  env.S.selectedMicrophoneId = 'first-device';
  env.changeSelectionOnGetUserMediaCall(1, 'newer-device');

  const started = await env.mod.startMicCapture();

  assert(started === false,
         'a stale recording flag without a live pipeline must not report success');
  assert(env.S.isRecording === false,
         'cancelled replacement capture must reconcile the stale recording flag');
  assert(env.S.stream === null && env.S.audioContext === null && env.S.workletNode === null,
         'cancelled replacement capture must leave no published pipeline');
  assert(env.micButtonStates[env.micButtonStates.length - 1] === false,
         'cancelled replacement capture must restore the mic UI');
}

async function rapidDeviceSwitchRetriesLatestSelectionCase() {
  const env = loadModule();
  await env.mod.startMicCapture();
  assert(env.S.isRecording === true, 'the initial microphone must be live');

  env.enableDeferredTimeouts();
  const releaseFirstSwitchOpen = env.parkGetUserMedia();
  const firstSwitch = env.mod.selectMicrophone('first-device');
  await settle();
  assert(env.getUserMediaCalls.length === 2,
         'the first switch must be opening its replacement device');

  // This call updates and persists the latest selection, then observes the
  // switch lock and leaves the in-flight owner responsible for the retry.
  const secondSwitch = env.mod.selectMicrophone('latest-device');
  await settle();
  assert(env.S.selectedMicrophoneId === 'latest-device',
         'the second selection must become authoritative immediately');

  releaseFirstSwitchOpen();
  await firstSwitch;
  await secondSwitch;

  assert(env.S.isRecording === true,
         'the switch owner must restore capture after retrying the latest selection');
  assert(env.S.selectedMicrophoneId === 'latest-device',
         'the retry must preserve the latest selected device');
  assert(env.getUserMediaCalls.length === 3,
         'one cancelled replacement must be followed by exactly one retry');
  assert(env.getUserMediaCalls[1].audio.deviceId.exact === 'first-device',
         'the cancelled switch attempt must target the original selection');
  assert(env.getUserMediaCalls[2].audio.deviceId.exact === 'latest-device',
         'the retry must open the newest selected microphone');
  assert(env.streams[0].getTracks()[0].stopped === true,
         'the switch must stop the previously committed microphone');
  assert(env.streams[1].getTracks()[0].stopped === true,
         'the superseded replacement attempt must stop its own microphone');
  assert(env.S.stream === env.streams[env.streams.length - 1],
         'the latest retry stream must be the committed pipeline');
  assert(env.S.stream.getTracks()[0].stopped === false,
         'the latest selected microphone must remain live');
}

async function rapidDeviceSwitchBackRetriesFinalSelectionCase() {
  const env = loadModule();
  await env.mod.startMicCapture();
  assert(env.S.isRecording === true, 'the initial microphone must be live');

  env.enableDeferredTimeouts();
  const releaseFirstSwitchOpen = env.parkGetUserMedia();
  const firstSwitch = env.mod.selectMicrophone('first-device');
  await settle();
  assert(env.getUserMediaCalls.length === 2,
         'the first switch-back attempt must be opening device A');

  const secondSwitch = env.mod.selectMicrophone('latest-device');
  const thirdSwitch = env.mod.selectMicrophone('first-device');
  await settle();
  assert(env.S.selectedMicrophoneId === 'first-device',
         'the final switch-back selection must become authoritative');

  releaseFirstSwitchOpen();
  await firstSwitch;
  await secondSwitch;
  await thirdSwitch;

  assert(env.S.isRecording === true,
         'the switch owner must restore capture after an A -> B -> A sequence');
  assert(env.S.selectedMicrophoneId === 'first-device',
         'the retry must preserve the final switch-back selection');
  assert(env.getUserMediaCalls.length === 3,
         'an intermediate selection change must cancel and retry even when the final id matches');
  assert(env.getUserMediaCalls[1].audio.deviceId.exact === 'first-device',
         'the cancelled switch-back attempt must target the initial device A selection');
  assert(env.getUserMediaCalls[2].audio.deviceId.exact === 'first-device',
         'the retry must reopen the final device A selection');
  assert(env.streams[0].getTracks()[0].stopped === true,
         'the original microphone must be stopped when the switch-back begins');
  assert(env.streams[1].getTracks()[0].stopped === true,
         'the superseded switch-back attempt must stop its own microphone');
  assert(env.S.stream === env.streams[env.streams.length - 1],
         'the switch-back retry stream must be the committed pipeline');
  assert(env.S.stream.getTracks()[0].stopped === false,
         'the final selected microphone must remain live');
}

async function selectedMicrophoneFallbackCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'missing-device';
  const selectedError = new Error('selected microphone missing');
  selectedError.name = 'NotFoundError';
  env.failNextGetUserMedia(selectedError);

  const started = await env.mod.startMicCapture();

  assert(env.getUserMediaCalls.length === 2,
         'a failed selected microphone must be followed by exactly one default-device attempt');
  assert(env.getUserMediaCalls[0].audio.deviceId.exact === 'missing-device',
         'the first attempt must keep the selected microphone exact constraint');
  assert(env.getUserMediaCalls[1].audio.deviceId === undefined,
         'the fallback attempt must omit deviceId so the browser uses the system default');
  assert(env.S.selectedMicrophoneId === null,
         'a successful fallback must switch the in-memory setting to system default');
  assert(env.removedStorageKeys.includes('neko_selected_microphone'),
         'a successful fallback must clear the persisted selected-device id');
  assert(env.S.isRecording === true,
         'a successful default-device fallback must continue the voice start');
  assert(started === true,
         'a committed capture must report success to the outer voice starter');

  const fallbackToast = env.statusToasts.find((args) => args[0] === 'app.microphoneFallbackToDefault');
  assert(fallbackToast, 'a successful fallback must show the main-page status toast');
  assert(fallbackToast[1] === 6000,
         'the fallback toast must stay visible long enough to be read');
  assert(fallbackToast[2] && fallbackToast[2].important === true,
         'the fallback toast must use the important/primary notification level');
}

async function selectedAndDefaultMicrophoneFailureCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'missing-device';
  const selectedError = new Error('selected microphone missing');
  selectedError.name = 'NotFoundError';
  const defaultError = new Error('default microphone unavailable');
  defaultError.name = 'NotReadableError';
  env.failNextGetUserMedia(selectedError);
  env.failNextGetUserMedia(defaultError);

  let thrown = null;
  try {
    await env.mod.startMicCapture();
  } catch (error) {
    thrown = error;
  }

  assert(thrown === defaultError,
         'when both devices fail, the default microphone error must reach the caller');
  assert(env.getUserMediaCalls.length === 2,
         'a selected-device failure must make only one default-device fallback attempt');
  assert(env.getUserMediaCalls[1].audio.deviceId === undefined,
         'the second failed attempt must still target the system default');
  assert(env.S.selectedMicrophoneId === 'missing-device',
         'an unsuccessful fallback must not silently rewrite the saved selection');
  assert(!env.removedStorageKeys.includes('neko_selected_microphone'),
         'an unsuccessful fallback must not clear the persisted device selection');
  assert(env.S.isRecording === false,
         'the capture pipeline must remain stopped when the default device also fails');
  assert(!env.statusToasts.some((args) => args[0] === 'app.microphoneFallbackToDefault'),
         'the success fallback toast must not appear when the default device also fails');
  assert(env.statusToasts.some((args) => args[0] === 'app.micAccessDenied'),
         'the existing microphone error must be shown when the default device also fails');
}

async function selectedMicrophoneReadFailureFallsBackCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'unreadable-device';
  const selectedError = new Error('selected microphone cannot start');
  selectedError.name = 'NotReadableError';
  env.failNextGetUserMedia(selectedError);

  const started = await env.mod.startMicCapture();

  assert(started === true,
         'a selected-device read failure may recover through the system default');
  assert(env.getUserMediaCalls.length === 2,
         'an unreadable selected device must make exactly one default fallback attempt');
  assert(env.getUserMediaCalls[1].audio.deviceId === undefined,
         'the read-failure fallback must omit deviceId and use the system default');
  assert(env.S.selectedMicrophoneId === null,
         'a successful read-failure fallback must commit the system default selection');
  assert(env.removedStorageKeys.includes('neko_selected_microphone'),
         'a successful read-failure fallback must clear the persisted selection');
  const fallbackToast = env.statusToasts.find((args) => args[0] === 'app.microphoneFallbackToDefault');
  assert(fallbackToast && fallbackToast[2] && fallbackToast[2].important === true,
         'a successful read-failure fallback must show the important fallback notice');
}

async function selectedMicrophoneConstraintFailureFallsBackCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'incompatible-device';
  const selectedError = new Error('selected microphone cannot satisfy constraints');
  selectedError.name = 'OverconstrainedError';
  env.failNextGetUserMedia(selectedError);

  const started = await env.mod.startMicCapture();

  assert(started === true,
         'a selected-device constraint failure may recover through the system default');
  assert(env.getUserMediaCalls.length === 2,
         'a constraint failure must make exactly one default fallback attempt');
  assert(env.getUserMediaCalls[1].audio.deviceId === undefined,
         'the constraint-failure fallback must omit deviceId and use the system default');
  assert(env.S.selectedMicrophoneId === null,
         'a successful constraint fallback must commit the system default selection');
  assert(env.removedStorageKeys.includes('neko_selected_microphone'),
         'a successful constraint fallback must clear the persisted selection');
  const fallbackToast = env.statusToasts.find((args) => args[0] === 'app.microphoneFallbackToDefault');
  assert(fallbackToast && fallbackToast[2] && fallbackToast[2].important === true,
         'a successful constraint fallback must show the important fallback notice');
}

async function nonDeviceMicrophoneErrorDoesNotFallbackCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'selected-device';
  const permissionError = new Error('microphone permission denied');
  permissionError.name = 'NotAllowedError';
  env.failNextGetUserMedia(permissionError);

  let thrown = null;
  try {
    await env.mod.startMicCapture();
  } catch (error) {
    thrown = error;
  }

  assert(thrown === permissionError,
         'a permission error must be propagated without changing its identity');
  assert(env.getUserMediaCalls.length === 1,
         'a permission error must not trigger a system-default device request');
  assert(env.S.selectedMicrophoneId === 'selected-device',
         'a non-device error must preserve the selected microphone');
  assert(!env.removedStorageKeys.includes('neko_selected_microphone'),
         'a non-device error must preserve the persisted selection');
  assert(!env.statusToasts.some((args) => args[0] === 'app.microphoneFallbackToDefault'),
         'a non-device error must not show the successful fallback notice');
}

async function fallbackWorkletFailureDoesNotHideSetupErrorCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'missing-device';
  const selectedError = new Error('selected microphone missing');
  selectedError.name = 'NotFoundError';
  env.failNextGetUserMedia(selectedError);
  env.failAddModule(new Error('worklet setup failed'));

  let thrown = null;
  try {
    await env.mod.startMicCapture();
  } catch (error) {
    thrown = error;
  }

  assert(thrown && thrown.voiceWorkletSetupFailed === true,
         'a worklet failure after opening the default device must reach the caller');
  assert(env.S.selectedMicrophoneId === 'missing-device',
         'the default selection must not commit before the full pipeline commits');
  assert(!env.removedStorageKeys.includes('neko_selected_microphone'),
         'a worklet failure must not clear the persisted device selection');
  assert(!env.statusToasts.some((args) => args[0] === 'app.microphoneFallbackToDefault'),
         'an important fallback-success toast must not hide a later setup failure');
  assert(env.statusToasts.some((args) => args[0] === 'app.audioWorkletFailed'),
         'the accurate worklet setup error must remain visible');
}

async function fallbackOwnershipChangeCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'missing-device';
  const selectedError = new Error('selected microphone missing');
  selectedError.name = 'NotFoundError';
  env.failNextGetUserMedia(selectedError);
  env.changeSelectionOnGetUserMediaCall(2, 'new-device');

  const started = await env.mod.startMicCapture();

  assert(started === false,
         'an ownership change during fallback must cancel the stale start');
  assert(env.getUserMediaCalls.length === 2,
         'the ownership race should happen after opening the default fallback');
  assert(env.streams.length === 1,
         'only the successful default fallback should have produced a stream');
  assert(env.streams[0].getTracks()[0].stopped === true,
         'the stale default fallback stream must be torn down');
  assert(env.S.selectedMicrophoneId === 'new-device',
         'the newer microphone selection must remain authoritative');
  assert(!env.removedStorageKeys.includes('neko_selected_microphone'),
         'an ownership cancellation must not clear the persisted device selection');
  assert(env.S.stream === null && env.S.isRecording === false,
         'the stale fallback must never commit as the live capture pipeline');
  assert(!env.statusToasts.some((args) => args[0] === 'app.microphoneFallbackToDefault'),
         'a stale fallback must not announce a successful device switch');
  assert(!env.statusToasts.some((args) => args[0] === 'app.micAccessDenied'),
         'an ownership cancellation must not be reported as a device error');
}

async function fallbackTokenInvalidationCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'missing-device';
  const selectedError = new Error('selected microphone missing');
  selectedError.name = 'NotFoundError';
  env.failNextGetUserMedia(selectedError);
  env.invalidateStartOnGetUserMediaCall(2);

  const started = await env.mod.startMicCapture();

  assert(env.streams.length === 1,
         'the invalidation race should happen after the default stream opens');
  assert(env.streams[0].getTracks()[0].stopped === true,
         'a fallback owned by a stale start token must be torn down');
  assert(env.S.stream === null && env.S.isRecording === false,
         'a token-invalidated fallback must not commit');
  assert(env.S.selectedMicrophoneId === 'missing-device',
         'a cancelled fallback must leave the saved device selection unchanged');
  assert(!env.removedStorageKeys.includes('neko_selected_microphone'),
         'a token-invalidated fallback must not clear the persisted device selection');
  assert(!env.statusToasts.some((args) => args[0] === 'app.microphoneFallbackToDefault'),
         'a token-invalidated fallback must not announce a successful device switch');
  assert(!env.statusToasts.some((args) => args[0] === 'app.micAccessDenied'),
         'a normal token invalidation must remain a benign cancellation');
  assert(started === false,
         'a token-invalidated fallback must propagate cancellation');
}

async function fallbackOwnershipChangeDuringWorkletCase() {
  const env = loadModule();
  env.S.selectedMicrophoneId = 'missing-device';
  const selectedError = new Error('selected microphone missing');
  selectedError.name = 'NotFoundError';
  env.failNextGetUserMedia(selectedError);
  const release = env.parkAddModule();

  const pending = env.mod.startMicCapture();
  await settle();
  assert(env.streams.length === 1,
         'the default fallback should open before worklet setup is released');
  assert(env.S.stream === null,
         'the fallback must stay unpublished while worklet setup is pending');

  env.S.selectedMicrophoneId = 'new-device';
  release();
  const started = await pending;

  assert(env.streams[0].getTracks()[0].stopped === true,
         'a fallback that loses selection ownership during worklet setup must be torn down');
  assert(env.S.selectedMicrophoneId === 'new-device',
         'the newer microphone selection must remain authoritative');
  assert(!env.removedStorageKeys.includes('neko_selected_microphone'),
         'a worklet-window ownership change must not clear the persisted selection');
  assert(env.S.stream === null && env.S.isRecording === false,
         'the stale fallback must not publish after worklet setup');
  assert(started === false,
         'a selection-change cancellation must propagate to the outer voice starter');
  assert(!env.statusToasts.some((args) => args[0] === 'app.microphoneFallbackToDefault'),
         'a stale fallback must not announce a successful device switch');
  assert(!env.statusToasts.some((args) => args[0] === 'app.micAccessDenied'),
         'losing selection ownership during setup must remain a benign cancellation');
}

(async () => {
  await raceCase();
  await preWorkletSetupFailureCase();
  await postCommitFailureCase();
  await gainChangedDuringOpenCase();
  await streamPublishOrderCase();
  await controlCase();
  await failClosedCase();
  await restartThenFailClosedCase();
  await addModuleFailureCase();
  await stopRecordingCancelsAnInFlightStartCase();
  await playbackSetupCancellationAvoidsMicrophoneOpenCase();
  await stalePlaybackSetupCancellationPreservesNewerPendingUiCase();
  await entryTeardownReconcilesIsRecordingCase();
  await staleRecordingFlagDoesNotMasqueradeAsWinnerCase();
  await rapidDeviceSwitchRetriesLatestSelectionCase();
  await rapidDeviceSwitchBackRetriesFinalSelectionCase();
  await selectedMicrophoneFallbackCase();
  await selectedAndDefaultMicrophoneFailureCase();
  await selectedMicrophoneReadFailureFallsBackCase();
  await selectedMicrophoneConstraintFailureFallsBackCase();
  await nonDeviceMicrophoneErrorDoesNotFallbackCase();
  await fallbackWorkletFailureDoesNotHideSetupErrorCase();
  await fallbackOwnershipChangeCase();
  await fallbackTokenInvalidationCase();
  await fallbackOwnershipChangeDuringWorkletCase();
  console.log('HARNESS_OK');
})().catch((error) => {
  console.log('HARNESS_FAILED: ' + (error && error.message ? error.message : error));
  process.exitCode = 1;
});
"""


def _run_mic_capture_harness(script: str):
    node_path = shutil.which("node")
    if not node_path:
        pytest.skip("node is not installed; skipping mic-start race harness test")
    # run_node_script writes to a temp file rather than passing the harness on
    # the command line: Windows caps argv at 32767 characters and encodes it
    # under the locale codec instead of UTF-8.
    return run_node_script(
        node_path,
        script,
        cwd=str(Path(__file__).resolve().parents[2]),
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


@pytest.mark.unit
def test_superseded_mic_start_does_not_tear_down_the_winner_harness():
    # Mutation-verified, each against the assertion it is meant to protect:
    #   unwind scoping removed (unconditional S.stream/S.audioContext reset)
    #     -> "the superseded attempt must not stop the winner's stream"
    #   caller-side UI guard removed
    #     -> 'the loser must not paint "not recording" over the recording winner'
    #   unwind disabled entirely (`if (false)`)
    #     -> "the superseded attempt must stop its OWN stream"
    # so none of the three is carried by another's assertion.
    harness = textwrap.dedent(_HARNESS).replace(
        "__APP_AUDIO_CAPTURE_PATH__", json.dumps(str(APP_AUDIO_CAPTURE_PATH))
    )

    result = _run_mic_capture_harness(harness)
    assert result.returncode == 0, (
        "mic-start race harness failed\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    assert "HARNESS_OK" in result.stdout


_START_ATTRIBUTION_CASES = r"""
function receipt() {
  return { accepted: true, voiceStartEpoch: 1, captureToken: null, committed: false, outcome: 'pending' };
}

async function attributedCommitCase() {
  // A game-issued start parked in getUserMedia while its route ends, then
  // released: nothing on the route-exit path cancels it, and the capture
  // commits. The receipt must record that THIS attempt committed and that its
  // capture is the live one -- the fact the bridge's route_superseded reply
  // used to deny.
  const env = loadModule();
  const r = receipt();
  const release = env.parkGetUserMedia();
  env.mod.offerVoiceStartReceipt(r);
  const attempt = env.mod.startMicCapture();
  assert(env.mod.takeVoiceStartReceipt() === null,
         'startMicCapture must consume an offered receipt synchronously on entry');
  assert(typeof r.captureToken === 'number' && r.captureToken > 0,
         'the receipt must be bound to the attempt it describes before the first await');
  await settle();
  assert(r.committed === false, 'nothing has committed while getUserMedia is parked');
  release();
  assert((await attempt) === true, 'the attributed attempt should commit');
  assert(r.committed === true, 'the commit fact must be recorded on the attempt receipt');
  assert(env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === true,
         "the attributed attempt's capture is the live one");
  assert(env.mod.hostMicrophoneCaptureLive() === true, 'the host capture is live');

  // A device switch drops the graph but keeps S.isRecording set until the
  // replacement commits; the host snapshot must not read that as live.
  const keptStream = env.S.stream;
  const keptWorklet = env.S.workletNode;
  env.S.workletNode = null;
  env.S.stream = null;
  assert(env.S.isRecording === true && env.mod.hostMicrophoneCaptureLive() === false,
         'a recording flag without a live pipeline is not a live host capture');
  assert(env.mod.hostMicrophoneCaptureReopening() === true,
         'a released graph under a standing recording intent is a reopen');
  env.S.voiceInputRouteBlocked = true;
  assert(env.mod.hostMicrophoneCaptureReopening() === false,
         'a fail-closed route is not reopening anything');
  env.S.voiceInputRouteBlocked = false;
  // The game STT gate released the ordinary pipeline and the browser
  // recogniser now holds the microphone: live, not reopening.
  env.S.gameVoiceSttGateActive = true;
  // start() has returned (listening is set to guard a duplicate start) but
  // the recogniser has not confirmed onstart: the ordinary pipeline is
  // already gone and nothing is capturing yet.
  env.S.gameVoiceSttListening = true;
  env.S.gameVoiceSttCapturing = false;
  assert(env.mod.hostMicrophoneCaptureLive() === false
         && env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === false
         && env.mod.hostMicrophoneCaptureReopening() === true,
         'a recogniser that has not confirmed onstart is not a live capture');
  env.S.gameVoiceSttCapturing = true;
  assert(env.mod.hostMicrophoneCaptureLive() === true
         && env.mod.hostMicrophoneCaptureReopening() === false,
         'a listening game STT gate is a live host capture, not a reopen');
  assert(env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === true,
         "the gate took over this attempt's capture; no newer start published one");
  // Gate active but its recogniser not (yet / any longer) listening: that is
  // a restart in progress.
  env.S.gameVoiceSttListening = false;
  env.S.gameVoiceSttCapturing = false;
  assert(env.mod.hostMicrophoneCaptureLive() === false
         && env.mod.hostMicrophoneCaptureReopening() === true,
         'a game STT gate between recogniser runs is reopening');
  env.S.gameVoiceSttGateActive = false;
  env.S.workletNode = keptWorklet;
  env.S.stream = keptStream;
  // The device goes away: the graph is still published but its track ended.
  keptStream.getTracks()[0].readyState = 'ended';
  assert(env.mod.hostMicrophoneCaptureLive() === false
         && env.mod.hostMicrophoneCaptureReopening() === false,
         'an ended device is neither live nor reopening');
  keptStream.getTracks()[0].readyState = 'live';

  // Turning the microphone off keeps the history but not the liveness.
  env.mod.stopRecording({ notifyServer: false });
  assert(r.committed === true, 'a later stop must not erase that the attempt committed');
  assert(env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === false,
         'a stopped capture is no longer live');
  assert(env.mod.hostMicrophoneCaptureLive() === false, 'a stopped host capture is not live');
}

async function attributedTakeoverCase() {
  // The attributed attempt is parked in getUserMedia while an UNattributed
  // start (the host's own route-exit resume) commits first. The loser returns
  // true to protect the winner, and S.isRecording is true -- neither may be
  // read as "this command's capture committed".
  const env = loadModule();
  const r = receipt();
  const release = env.parkGetUserMedia();
  env.mod.offerVoiceStartReceipt(r);
  const first = env.mod.startMicCapture();
  await settle();
  env.unparkGetUserMedia();
  const second = env.mod.startMicCapture();
  await settle();
  assert((await second) === true && env.S.isRecording === true, 'the unattributed start should win');
  release();
  assert((await first) === true, 'the superseded loser reports the live winner (existing behaviour)');
  assert(r.committed === false,
         'a superseded attempt must not be recorded as committed because someone else is recording');
  assert(env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === false,
         "the live capture is not the attributed attempt's");
  assert(env.mod.micStartTokenOwnsLiveCapture(r.captureToken + 1) === true,
         "the winner's own token owns the live capture");
}

async function attributedFailureCases() {
  // A worklet failure BEFORE the publish: no commit.
  let env = loadModule();
  let r = receipt();
  env.failAddModule(new Error('boom'));
  env.mod.offerVoiceStartReceipt(r);
  let threw = false;
  try { await env.mod.startMicCapture(); } catch (_) { threw = true; }
  assert(threw && r.committed === false, 'a pre-commit worklet failure must not record a commit');

  // A throw AFTER the publish: the capture did commit, whatever the caller
  // does with the error next.
  env = loadModule();
  r = receipt();
  env.failAfterCommit();
  env.mod.offerVoiceStartReceipt(r);
  threw = false;
  try { await env.mod.startMicCapture(); } catch (_) { threw = true; }
  assert(threw && r.committed === true, 'a post-commit failure still committed');
}

async function receiptDoesNotLeakCase() {
  // An offered receipt is consumed by the next startMicCapture even when it
  // refuses before minting a generation, so it cannot attach to a later,
  // unrelated start (the user's own press, or the route-exit resume).
  const env = loadModule();
  const r = receipt();
  env.S.voiceInputRouteBlocked = true;
  env.mod.offerVoiceStartReceipt(r);
  assert((await env.mod.startMicCapture()) === false, 'a blocked route refuses the start');
  env.S.voiceInputRouteBlocked = false;
  assert((await env.mod.startMicCapture()) === true, 'the next, unattributed start commits');
  assert(r.captureToken === null && r.committed === false,
         'a receipt consumed by a refused start must not describe a later one');
}

async function gameSttGateConfirmsBeforeLiveCase() {
  // The real gate: start() returning is not a live capture. The ordinary
  // pipeline is released synchronously, but the recogniser only holds the
  // microphone once it fires onstart (#3871 review).
  const env = loadModule();
  const r = receipt();
  env.mod.offerVoiceStartReceipt(r);
  assert((await env.mod.startMicCapture()) === true, 'the attributed start should commit');
  const recognisers = [];
  env.win.SpeechRecognition = class {
    constructor() { recognisers.push(this); }
    start() {}
    stop() { if (this.onend) this.onend(); }
    abort() {}
  };
  env.S.gameVoiceSttGateActive = true;
  assert(env.mod.startGameVoiceSttGate() === true, 'the gate should start');
  assert(env.S.stream === null, 'the gate releases the ordinary pipeline');
  assert(env.S.gameVoiceSttListening === true, 'start() returned: the duplicate-start guard is set');
  assert(env.mod.hostMicrophoneCaptureLive() === false
         && env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === false
         && env.mod.hostMicrophoneCaptureReopening() === true,
         'before onstart the host is reopening, not capturing');
  recognisers[0].onstart();
  assert(env.mod.hostMicrophoneCaptureLive() === true
         && env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === true
         && env.mod.hostMicrophoneCaptureReopening() === false,
         "after onstart the recogniser holds this attempt's microphone");
  // Audio capture ends before the service does: no longer live, while the
  // duplicate-start guard stays set until onend.
  recognisers[0].onaudioend();
  assert(env.mod.hostMicrophoneCaptureLive() === false
         && env.mod.micStartTokenOwnsLiveCapture(r.captureToken) === false
         && env.S.gameVoiceSttListening === true,
         'after audioend the recogniser no longer holds the microphone');
  // The recogniser ends (the gate schedules a restart): no longer live.
  recognisers[0].onend();
  assert(env.mod.hostMicrophoneCaptureLive() === false
         && env.mod.hostMicrophoneCaptureReopening() === true,
         'a recogniser between runs is reopening, not live');
  // onend without a preceding onstart (start rejected asynchronously) must
  // not leave a confirmed flag behind either.
  env.mod.startGameVoiceSttGate();
  recognisers[recognisers.length - 1].onend();
  assert(env.S.gameVoiceSttCapturing === false, 'an unconfirmed recogniser that ended left capture confirmed');
  // Stopping a confirmed gate: stop() detaches the recogniser first, so its
  // onend is ignored as stale -- the gate itself must clear the flag.
  env.mod.startGameVoiceSttGate();
  recognisers[recognisers.length - 1].onstart();
  assert(env.S.gameVoiceSttCapturing === true, 'the restarted recogniser confirmed');
  recognisers[0].onaudioend();
  assert(env.S.gameVoiceSttCapturing === true,
         "a superseded recogniser's audioend must not clear the current one's capture");
  // Muting pauses capture on purpose: neither live nor reopening.
  env.S.isMicMuted = true;
  assert(env.mod.hostMicrophoneCaptureLive() === false
         && env.mod.hostMicrophoneCaptureReopening() === false,
         'a muted STT gate is not reopening its capture');
  // Outside the gate, a muted device switch (stream dropped) still reopens.
  const gateWasActive = env.S.gameVoiceSttGateActive;
  const streamBefore = env.S.stream;
  env.S.gameVoiceSttGateActive = false;
  env.S.stream = null;
  assert(env.S.isRecording === true && env.mod.hostMicrophoneCaptureReopening() === true,
         'a muted ordinary device switch is still reported as reopening');
  env.S.gameVoiceSttGateActive = gateWasActive;
  env.S.stream = streamBefore;
  env.S.isMicMuted = false;
  env.mod.stopGameVoiceSttGate({ restoreOrdinaryMic: false });
  assert(env.S.gameVoiceSttCapturing === false, 'stopping the gate must clear the confirmed flag');
}

(async () => {
  await attributedCommitCase();
  await gameSttGateConfirmsBeforeLiveCase();
  await attributedTakeoverCase();
  await attributedFailureCases();
  await receiptDoesNotLeakCase();
  console.log('HARNESS_OK');
})().catch((error) => {
  console.log('HARNESS_FAILED: ' + (error && error.message ? error.message : error));
  process.exitCode = 1;
});
"""


@pytest.mark.unit
def test_game_issued_start_records_its_own_commit_harness():
    # #3003: a start a mini-game issued can commit after its route ended. The
    # bridge's report depends on a per-attempt commit fact recorded at the real
    # publish point -- not on startMicCapture's return value or S.isRecording,
    # both of which read true for a superseded attempt.
    prelude = textwrap.dedent(_HARNESS).split("(async () => {", 1)[0]
    harness = (prelude + textwrap.dedent(_START_ATTRIBUTION_CASES)).replace(
        "__APP_AUDIO_CAPTURE_PATH__", json.dumps(str(APP_AUDIO_CAPTURE_PATH))
    )
    result = _run_mic_capture_harness(harness)
    assert result.returncode == 0, (
        "start-attribution harness failed\n"
        f"stdout:\n{result.stdout}\n"
        f"stderr:\n{result.stderr}"
    )
    assert "HARNESS_OK" in result.stdout
