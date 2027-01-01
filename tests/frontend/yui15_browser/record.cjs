'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { screencast, encode } = require('../live2d_chat_demo/encode.cjs');

// The finale plays inside its own same-origin player via Web Audio. Tee its
// actual master output without changing the original speaker graph or gain.
function observeFinale() {
  if (location.pathname !== '/static/tutorial/encounter/stage.html' || window === top) return;
  if (window.__yui15StageObserver) return;
  window.__yui15StageObserver = true;
  const connect = AudioNode.prototype.connect;
  AudioNode.prototype.connect = function (...args) {
    const result = connect.apply(this, args);
    if (args[0] === this.context.destination && top.__yui15AudioTap) {
      const copy = this.context.createMediaStreamDestination();
      connect.call(this, copy);
      top.__yui15AudioTap.add(copy.stream, 'stage');
    }
    return result;
  };
}

async function observeSound() {
  const context = new AudioContext({ sampleRate: 48000 });
  const program = `class Samples extends AudioWorkletProcessor {
    process(inputs, outputs) {
      const pcm = inputs[0]?.[0];
      if (pcm) {
        outputs[0][0].set(pcm);
        this.port.postMessage({at: currentFrame, pcm});
      }
      return true;
    }
  }
  registerProcessor('yui-browser-samples', Samples);`;
  const url = URL.createObjectURL(new Blob([program], { type: 'application/javascript' }));
  try { await context.audioWorklet.addModule(url); } finally { URL.revokeObjectURL(url); }
  const tap = new AudioWorkletNode(context, 'yui-browser-samples', {
    channelCountMode: 'explicit', channelCount: 1,
  });
  const events = [], samples = [], clocks = [], frames = [], sources = new Set();
  tap.port.onmessage = ({ data }) => samples.push(data);
  // Chromium switches a permanently silent output to a throttled clock after
  // 30s. Keep a copy audible to this muted, disposable browser only.
  tap.connect(context.destination);
  const add = (stream, type, media) => {
    const wire = track => {
      if (track.kind !== 'audio') return;
      const source = context.createMediaStreamSource(new MediaStream([track]));
      const gain = context.createGain();
      const update = () => { gain.gain.value = media?.muted ? 0 : media?.volume ?? 1; };
      update();
      media?.addEventListener('volumechange', update);
      source.connect(gain).connect(tap);
      sources.add(source);
      events.push({ ms: performance.now(), type });
      track.addEventListener('ended', () => {
        media?.removeEventListener('volumechange', update);
        sources.delete(source);
      });
    };
    stream.getAudioTracks().forEach(wire);
    stream.addEventListener('addtrack', e => wire(e.track));
  };
  const resume = () => { void context.resume(); };
  window.addEventListener('pointerdown', resume, { capture: true, once: true });
  window.__yui15AudioTap = { add };
  const seen = new WeakSet();
  let playingElement, playingClip;
  const original = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function (...args) {
    if (this instanceof HTMLAudioElement && !seen.has(this)) {
      seen.add(this);
      add(this.captureStream(), 'media', this);
      this.addEventListener('playing', () => {
        const path = new URL(this.currentSrc || this.src, location.href).pathname;
        const clip = path.match(/\/yui15\/[^/]+\/(\d+-\d+)\.mp3$/)?.[1];
        if (clip) { playingElement = this; playingClip = clip; }
        events.push({ type: 'playing', clip, ms: performance.now(), muted: this.muted, gain: this.volume });
      });
    }
    return original.apply(this, args);
  };
  let timer, observedModel, observedLine, lastOpen, observedAt, mouthIndex;
  // Cubism restores saved parameters immediately after drawing. Read the
  // actual open value after the active lesson has installed its pose handler.
  const readMouth = () => {
    if (mouthIndex < 0 || observedModel?.destroyed) return;
    lastOpen = observedModel.coreModel.getParameterValueByIndex(mouthIndex);
    observedAt = performance.now();
  };
  function watchLine(line, model) {
    if (line === observedLine && model === observedModel) return;
    observedModel?.off('beforeModelUpdate', readMouth);
    observedModel = model;
    observedLine = line;
    lastOpen = observedAt = undefined;
    if (!line || !model?.coreModel) return;
    mouthIndex = model.coreModel.getModel().parameters.ids.indexOf('ParamMouthOpenY');
    model.on('beforeModelUpdate', readMouth);
  }
  function sample() {
    const ms = performance.now();
    const stamp = context.getOutputTimestamp();
    if (stamp.contextTime > 0) clocks.push(stamp.performanceTime - stamp.contextTime * 1000);
    const guide = document.getElementById('yui15-guide')?.dataset;
    const line = guide?.line || (playingElement && !playingElement.paused && !playingElement.ended ? playingClip : undefined);
    const frame = { ms, ctx: context.currentTime, step: guide?.step, line };
    const manager = window.live2dManager;
    watchLine(line, line && manager?.currentModel?.internalModel);
    if (line) {
      if (observedAt != null && ms - observedAt < 160) frame.mouthOpen = lastOpen;
      frame.mouthValue = manager?.mouthValue;
      frame.t = playingClip === line ? playingElement.currentTime : 0;
    }
    frames.push(frame);
    timer = requestAnimationFrame(sample);
  }
  sample();
  window.__yui15AudioTap.finish = async () => {
    cancelAnimationFrame(timer);
    watchLine(null, null);
    HTMLMediaElement.prototype.play = original;
    window.removeEventListener('pointerdown', resume, true);
    tap.disconnect();
    tap.port.close();
    await context.close();
    delete window.__yui15AudioTap;
    if (!samples.length || !clocks.length) throw Error('No decoded tutorial samples or audio clock');
    const start = samples[0].at;
    const pcm = new Int16Array(samples.at(-1).at + samples.at(-1).pcm.length - start);
    for (const part of samples) {
      part.pcm.forEach((v, n) => { pcm[part.at - start + n] = Math.round(32767 * Math.max(-1, Math.min(1, v))); });
    }
    const bytes = new Uint8Array(pcm.buffer), chunks = [];
    for (let i = 0; i < bytes.length; i += 32768) {
      chunks.push(String.fromCharCode(...bytes.subarray(i, i + 32768)));
    }
    clocks.sort((a, b) => a - b);
    return {
      events, frames, sampleRate: context.sampleRate, timeOrigin: performance.timeOrigin,
      audioAt: clocks[Math.floor(clocks.length / 2)] + 1000 * start / context.sampleRate,
      clockSpreadMs: clocks[Math.floor(.95 * clocks.length)] - clocks[Math.floor(.05 * clocks.length)],
      audio: btoa(chunks.join('')),
    };
  };
}

// Follow the page selected by the test, without stitching in drawings,
// window lookalikes or desktop screenshots. CDP timestamps have a common
// epoch. Capture audio once from the original application's playback bus.
async function captureWindows(session) {
  const {page, context, origin, report} = session;
  const sources = new Map([[page, await screencast(page)]]);
  const changes = [{at:0, page}];
  const switchTo = target => {
    if (changes.at(-1).page !== target) changes.push({at: Date.now(), page:target});
  };
  session.focusWindow = async target => {
    assert(target.context() === context && new URL(target.url()).origin === origin, 'Expected a local practice window');
    if (!sources.has(target)) {
      const size = {width:1600, height:900};
      await target.setViewportSize(size);
      // A real popup may use resizeTo() during launch. The Chromium compositor
      // then captures the smaller native surface despite a full emulated viewport.
      const cdp = await context.newCDPSession(target);
      try {
        const {windowId} = await cdp.send('Browser.getWindowForTarget');
        await cdp.send('Browser.setContentsSize', {windowId, ...size});
      } finally { await cdp.detach(); }
      await target.evaluate(() => document.fonts.ready);
      await target.waitForTimeout(160);
      sources.set(target, await screencast(target));
      target.once('close', () => {
        if (changes.at(-1).page === target) switchTo(page);
      });
    }
    await target.bringToFront();
    switchTo(target);
  };
  return async () => {
    delete session.focusWindow;
    if (sources.size === 1) return sources.get(page)();
    const videos = new Map();
    for (const [target, stop] of sources) videos.set(target, await stop());
    const frames = [];
    report.views = [];
    for (const [i, change] of changes.entries()) {
      const end = changes[i+1]?.at ?? Infinity;
      const part = videos.get(change.page).filter(f => f.epoch >= change.at && f.epoch < end);
      frames.push(...part);
      report.views.push({path:new URL(change.page.url()).pathname, frames:part.length});
    }
    assert(Array.from(sources.keys()).every(target => changes.some((entry,i) =>
      entry.page === target && report.views[i].frames > 0)), 'A selected window had no frames');
    return frames;
  };
}

// Read the Cubism parameter, independent of the submitted volume envelope.
// Day 4's meow comes from the recall button while the Live2D actor is hidden.
function summarizeMouth(frames, clips) {
  return clips.map(({ clip, ms }, i) => {
    const next = clips[i + 1]?.ms ?? Infinity;
    const list = frames.filter(f => f.line === clip && f.ms >= ms && f.ms < next);
    const values = list.map(f => f.mouthOpen).filter(Number.isFinite);
    const requested = list.map(f => f.mouthValue).filter(Number.isFinite);
    const low = values.length ? Math.min(...values) : 0;
    const high = values.length ? Math.max(...values) : 0;
    const openFrames = values.filter(value => value > .08).length;
    const round = n => Math.round(n * 1000) / 1000;
    return {
      clip, frames: values.length, low: round(low), high: round(high), range: round(high - low),
      peakRequest: round(Math.max(0, ...requested)), openFrames,
      enough: clip === '1-404' ? null : high - low > .08 && openFrames >= 2,
    };
  });
}

async function record(session, exercise, fps = 30) {
  const { page, out, report } = session;
  assert([30, 60].includes(fps));
  assert(!fs.existsSync(path.join(out, 'chat.mp4')), 'Use a new output directory');
  await page.addInitScript(observeFinale);
  await page.evaluate(observeSound);
  for (const frame of page.frames()) {
    if (new URL(frame.url() || 'about:blank').pathname === '/static/tutorial/encounter/stage.html') {
      await frame.evaluate(observeFinale);
    }
  }
  const stop = await captureWindows(session);
  await page.waitForTimeout(650);
  await exercise(session);
  await page.waitForTimeout(850);
  const images = await stop();
  const trace = await page.evaluate(() => window.__yui15AudioTap.finish());
  assert(trace.clockSpreadMs < 130, 'Browser audio clock drifted ' + trace.clockSpreadMs + ' ms');
  const playing = trace.events.filter(event => event.clip && !event.muted && event.gain > 0);
  for (const line of new Set(trace.frames.map(frame => frame.line).filter(Boolean))) {
    assert(playing.some(event => event.clip === line), 'No playback for ' + line);
  }
  report.mouth = summarizeMouth(trace.frames, playing);
  await encode(out, images, trace, fps);
  assert(trace.capture.firstAudioMs != null, 'Silent tutorial track');
  report.capture = { ...trace.capture, clockSpreadMs: trace.clockSpreadMs, clips: playing.map(event => event.clip) };
  fs.writeFileSync(path.join(out, 'timing.json'), JSON.stringify(trace) + '\n');
}

module.exports = { record };
