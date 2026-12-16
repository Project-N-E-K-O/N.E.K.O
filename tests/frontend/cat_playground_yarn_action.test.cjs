const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const { runtime, assertPositionSynced } = require('./cat_playground_small_move.test.cjs');

function setup(options = {}) {
  const r = runtime('cat1', options);
  const yarn = r.state.bodies.get('yarn');
  if (options.playground === false || !yarn) return r;
  r.context._updateNekoIdleCat1PlaygroundBodyBounds(yarn);
  Object.assign(yarn, { x: 400, y: yarn.floorY, vx: 0, vy: 0, grounded: true });
  r.context._setNekoIdleCat1PlaygroundBodyPosition(yarn, yarn.x, yarn.y);
  const target = r.context._getNekoIdleCat1PlaygroundYarnTarget(r.button);
  assert.ok(target, 'the real owner must provide a safe approach target');
  r.context._setNekoIdleCat1PlaygroundBodyPosition(r.body, target.left, target.top);
  return r;
}

function play(r, options = {}) {
  return r.context._playNekoIdleCat1PlayAction(r.button, {
    source: 'cat_mind', requestId: 'play-yarn-test', ...options,
  });
}
function playState(r) { return r.context._getNekoIdleCat1PlayActionState(r.button); }
function results(r) { return r.results().filter(value => value.actionId === 'cat1_play_yarn'); }
function asset(r) { return vm.runInContext('_NEKO_IDLE_CAT1_PLAY_ASSET_URL', r.context); }
function duration(r) { return r.duration(asset(r)); }
function visibilityMessages(r) {
  return r.events.filter(event => event.type === 'neko:idle-cat1-play-yarn-visibility');
}

test('PG play waits for the real image, keeps the full original GIF cycle and returns the same physical ball', async () => {
  const r = setup(), yarn = r.state.bodies.get('yarn'), phases = [];
  const before = { x: yarn.x, y: yarn.y, count: r.state.bodies.size, generation: r.state.yarnGeneration };
  assert.equal(play(r, { onAccepted: () => phases.push('accepted'), onStarted: () => phases.push('started') }), true);
  const lease = playState(r).playgroundYarnControl;
  assert.ok(lease); assert.equal(lease.yarnBody, yarn);
  assert.deepEqual(phases, ['accepted']); assert.equal(r.audios.length, 0);
  await r.advance(800);
  assert.equal(playState(r).timer, 0); assert.equal(results(r).length, 0);
  r.load(); await r.flush();
  assert.deepEqual(phases, ['accepted', 'started']);
  assert.ok(r.context._isNekoIdleAnimationRestartUrlForSource(r.art.src, asset(r)));
  await r.advance(duration(r) - 1); assert.equal(playState(r).active, true);
  await r.advance(1);
  assert.equal(playState(r).active, false); assert.equal(playState(r).playgroundYarnControl, null);
  assert.deepEqual(results(r).map(value => value.result), ['done']);
  assert.equal(r.state.bodies.get('yarn'), yarn); assert.equal(r.state.bodies.size, before.count);
  assert.equal(r.state.yarnGeneration, before.generation); assert.equal(yarn.x, before.x); assert.equal(yarn.y, before.y);
  assert.equal(r.state.active, true); assert.equal(r.state.released, false);
  assert.equal(visibilityMessages(r).length, 0, 'PG does not acquire the ordinary/native chat-ball visibility owner');
  assertPositionSynced(r);
});

test('real Playground physics frames preserve the active play art and held ball identity', async () => {
  const r = setup(), yarn = r.state.bodies.get('yarn');
  assert.equal(play(r), true); r.load(); await r.flush();
  const lease = playState(r).playgroundYarnControl, x = yarn.x, y = yarn.y;
  await r.runFrames(350);
  assert.equal(playState(r).active, true); assert.equal(playState(r).playgroundYarnControl, lease);
  assert.equal(r.state.bodies.get('yarn'), yarn); assert.equal(yarn.x, x); assert.equal(yarn.y, y);
  assert.equal(yarn.element.style.visibility, 'hidden');
  assert.ok(r.context._isNekoIdleAnimationRestartUrlForSource(r.art.src, asset(r)));
  assert.equal(results(r).length, 0); assertPositionSynced(r);
  r.context._cancelNekoIdleCat1PlayAction(r.button, {reason: 'test-end', animate: false});
  assert.notEqual(yarn.element.style.visibility, 'hidden');
});

for (const loaded of [false, true]) {
  test(`Visit cat-only returns the play ball styles before disposing its body (loaded: ${loaded})`, async () => {
    const r = setup(), yarn = r.state.bodies.get('yarn');
    r.context.document.removeEventListener = () => {};
    yarn.element.style.visibility = 'visible'; yarn.element.style.pointerEvents = 'auto';
    let replacementAccepted;
    r.window.addEventListener('neko:cat-mind:action-result', event => {
      if (event.detail.actionId === 'cat1_play_yarn') replacementAccepted = play(r);
    });
    assert.equal(play(r), true);
    if (loaded) { r.load(); await r.flush(); }
    assert.equal(yarn.element.style.visibility, 'hidden');
    assert.equal(r.context._switchNekoIdleCat1PlaygroundToVisitMode(), true);
    assert.equal(playState(r).active, false);
    assert.equal(yarn.actionControl, null);
    assert.equal(yarn.element.style.visibility, 'visible');
    assert.equal(yarn.element.style.pointerEvents, 'auto');
    assert.equal(r.state.bodies.has('yarn'), false);
    assert.equal(r.state.active, true);
    assert.equal(r.state.yarnEnabled, false);
    assert.equal(replacementAccepted, false, 'Visit handoff cannot acquire another play lease');
    r.load(); await r.advance(duration(r) + 100);
    assert.equal(results(r).length, 1);
    assert.notEqual(results(r)[0].result, 'done');
  });
}

for (const tier of ['cat1', 'cat2', 'cat3']) {
  test(`${tier}: Visit takes over the existing Playground without recreating the cat body`, () => {
    const r = setup(), body = r.body, token = r.state.token;
    r.context.document.removeEventListener = () => {};
    r.button.setAttribute('data-neko-idle-tier', tier);
    r.container.setAttribute('data-neko-idle-tier', tier);
    assert.equal(r.context._switchNekoIdleCat1PlaygroundToVisitMode(), true);
    assert.equal(r.state.bodies.get('cat'), body);
    assert.equal(r.state.token, token);
    assert.equal(r.state.active, true);
    assert.equal(r.state.yarnEnabled, false);
    assert.equal(r.state.bodies.size, 1);
    assert.equal(r.button.getAttribute('data-neko-idle-tier'), tier);
  });
}

for (const tier of ['cat2', 'cat3']) {
  test(`${tier}: Visit takeover does not open a new ordinary Playground entry`, () => {
    const r = runtime(tier, { playground: false });
    assert.equal(r.context._getNekoIdleCat1PlaygroundEntryButton(), null);
    assert.equal(r.context._switchNekoIdleCat1PlaygroundToVisitMode(), false);
    assert.equal(r.state.active, false);
  });
}

for (const failure of ['error', 'timeout', 'started rejected']) {
  test(`PG play ${failure} restores its physical ball without a successful terminal`, async () => {
    const r = setup(), yarn = r.state.bodies.get('yarn'), phases = [];
    assert.equal(play(r, { onAccepted: () => phases.push('accepted'), onStarted: () => {
      phases.push('started'); return failure === 'started rejected' ? false : undefined;
    } }), true);
    if (failure === 'timeout') await r.advance(5000);
    else if (failure === 'error') { r.fail(); await r.flush(); }
    else { r.load(); await r.flush(); }
    assert.equal(playState(r).active, false); assert.equal(playState(r).sourceLoadCleanup, null);
    assert.equal(playState(r).entryTimer, 0); assert.equal(playState(r).timer, 0);
    assert.equal(playState(r).playgroundYarnControl, null); assert.equal(r.state.bodies.get('yarn'), yarn);
    assert.equal(results(r).length, 1); assert.notEqual(results(r)[0].result, 'done');
    assert.equal(results(r)[0].detail.durationMs, 0);
    assert.deepEqual(phases, failure === 'started rejected' ? ['accepted', 'started'] : ['accepted']);
    r.load(); await r.advance(duration(r) + 100);
    assert.equal(results(r).length, 1); assert.equal(r.audios.length, 0);
  });
}

for (const loaded of [false, true]) for (const [label, interrupt] of [
  ['cat dragging', r => { r.state.draggingBodyId = 'cat'; r.body.dragging = true; }],
  ['support lost', r => { r.body.grounded = false; }],
  ['tier changed', r => { r.button.setAttribute('data-neko-idle-tier', 'cat2'); }],
  ['ball removed', r => { r.state.bodies.delete('yarn'); }],
  ['ball replaced', r => { r.state.bodies.set('yarn', { ...r.state.bodies.get('yarn') }); }],
  ['session replaced', r => { r.button.__nekoIdleCat1PlaygroundDropState = { ...r.state }; }],
  ['exit', r => { r.state.released = true; r.state.releaseReason = 'test-exit'; }],
]) {
  test(`PG ${loaded ? 'playing' : 'loading'} ${label} cancels play once and old callbacks cannot restore a lost ball`, async () => {
    const r = setup(), yarn = r.state.bodies.get('yarn');
    assert.equal(play(r), true);
    if (loaded) { r.load(); await r.flush(); }
    const audio = r.audios.at(-1);
    interrupt(r); const currentBall = r.state.bodies.get('yarn');
    r.monitor(); await r.flush();
    assert.equal(playState(r).active, false); assert.equal(playState(r).playgroundYarnControl, null);
    assert.equal(results(r).length, 1); assert.notEqual(results(r)[0].result, 'done');
    assert.equal(r.state.bodies.get('yarn'), currentBall);
    if (currentBall === yarn && label !== 'session replaced') {
      assert.notEqual(yarn.element.style.visibility, 'hidden');
      assert.notEqual(yarn.element.style.pointerEvents, 'none');
    }
    if (audio) { audio.end(); assert.equal(audio.paused, true); }
    r.load(); await r.advance(duration(r) + 100);
    assert.equal(results(r).length, 1); assert.equal(r.state.bodies.get('yarn'), currentBall);
    if (label === 'ball replaced') assert.notEqual(currentBall, yarn);
  });
}

test('a routed ball pointer releases the play owner before the normal ball gesture takes over', async () => {
  const r = setup(), yarn = r.state.bodies.get('yarn');
  assert.equal(play(r), true); r.load(); await r.flush();
  assert.equal(r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, yarn, {
    pointerId: 51, clientX: yarn.x + 24, clientY: yarn.y + 24,
    button: 0, isPrimary: true, preventDefault() {}, stopPropagation() {},
  }), true);
  assert.equal(playState(r).active, false); assert.equal(yarn.actionControl, null);
  assert.equal(r.state.pointerBodyId, yarn.id); assert.equal(r.state.draggingBodyId, '');
  assert.notEqual(yarn.element.style.visibility, 'hidden');
  assert.equal(results(r).length, 1); assert.notEqual(results(r)[0].result, 'done');
  r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, {type: 'pointercancel', pointerId: 51});
  assert.equal(r.state.bodies.get(yarn.id), yarn); assert.equal(results(r).length, 1);
});

test('a pending cat press preserves an existing PG play cycle and audio-off does not restart it', async () => {
  const r = setup(); assert.equal(play(r), true); r.load(); await r.flush();
  const token = playState(r).token, timer = playState(r).timer;
  r.state.pointerBodyId = 'cat'; r.body.dragging = true;
  r.monitor(); assert.equal(playState(r).active, true); assert.equal(playState(r).token, token);
  assert.equal(playState(r).timer, timer);
  r.context.setNekoIdleCatAudioEnabled(false); await r.flush();
  assert.equal(playState(r).active, true); assert.equal(playState(r).timer, timer);
  await r.advance(duration(r));
  assert.deepEqual(results(r).map(value => value.result), ['done']);
});

test('pending during PG play image loading keeps the accepted run and starts its full original cycle', async () => {
  const r = setup(), phases = [];
  assert.equal(play(r, { onAccepted: () => phases.push('accepted'), onStarted: () => phases.push('started') }), true);
  assert.equal(r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, r.body, {
    pointerId: 41, clientX: r.body.x + 48, clientY: r.body.y + 48,
    button: 0, isPrimary: true, preventDefault() {}, stopPropagation() {},
  }), true);
  await r.advance(700); r.load(); await r.flush();
  assert.deepEqual(phases, ['accepted', 'started']); assert.equal(playState(r).active, true);
  await r.advance(duration(r) - 1); assert.equal(results(r).length, 0);
  r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, {type: 'pointercancel', pointerId: 41});
  await r.advance(1); assert.deepEqual(results(r).map(value => value.result), ['done']);
  assert.equal(playState(r).playgroundYarnControl, null);
});

for (const at of ['accepted', 'started']) {
  test(`PG ${at} callback may cancel and replace play without the old run owning the new lease`, async () => {
    const r = setup(); let replacement;
    const options = { [at === 'accepted' ? 'onAccepted' : 'onStarted']: () => {
      r.context._cancelNekoIdleCat1PlayAction(r.button, { reason: 'replace-play', animate: false });
      assert.equal(play(r, { requestId: 'replacement-play' }), true);
      replacement = playState(r).playgroundYarnControl;
      return false;
    } };
    assert.equal(play(r, options), true);
    if (at === 'started') { r.load(); await r.flush(); }
    assert.ok(replacement); assert.equal(playState(r).playgroundYarnControl, replacement);
    assert.equal(results(r).length, 1); assert.notEqual(results(r)[0].result, 'done');
    r.load(); await r.flush(); await r.advance(duration(r));
    assert.deepEqual(results(r).map(value => value.result), ['cancelled', 'done']);
    assert.equal(results(r).at(-1).detail.requestId, 'replacement-play');
  });
}

test('ordinary play keeps its immediate start, original ball visibility protocol and GIF completion', async () => {
  const r = setup({ playground: false }), phases = [];
  assert.equal(play(r, { onAccepted: () => phases.push('accepted'), onStarted: () => phases.push('started') }), true);
  await r.flush(); assert.deepEqual(phases, ['accepted', 'started']);
  assert.equal(playState(r).playgroundYarnControl, null); assert.equal(playState(r).entryTimer, 0);
  assert.equal(visibilityMessages(r)[0].detail.hidden, true);
  await r.advance(duration(r) - 1); assert.equal(playState(r).active, true);
  await r.advance(1); assert.deepEqual(results(r).map(value => value.result), ['done']);
  assert.equal(visibilityMessages(r).at(-1).detail.hidden, false);
});

test('catOnly and unsafe or distant PG balls cannot start the play runner', () => {
  const only = runtime('cat1', { catOnly: true }); assert.equal(play(only), false);
  const far = runtime('cat1'); assert.equal(play(far), false);
  const unstable = setup(); unstable.state.bodies.get('yarn').vx = 20;
  assert.equal(play(unstable), false); assert.equal(results(unstable).length, 0);
});

for (const handoff of ['replacement PG play', 'exit to ordinary play']) {
  test(`a social-result callback can hand off to ${handoff} before old PG play preparation completes`, async () => {
    const r = setup(), yarn = r.state.bodies.get('yarn');
    r.context._syncNekoIdleCat1AmbientSoundForTier('cat1');
    const voiceToken = vm.runInContext('_nekoIdleCat1AmbientSoundState.token', r.context);
    assert.equal(r.context._playNekoIdleCat1AmbientSound(voiceToken, {
      source: 'cat_mind', requestId: 'preparation-voice',
    }), true);
    await r.flush();
    let handedOff = false, replacementRun, replacementControl;
    r.window.addEventListener('neko:cat-mind:action-result', event => {
      if (handedOff || event.detail.actionId !== 'cat1_social_ping') return;
      handedOff = true;
      if (handoff === 'exit to ordinary play') {
        r.context._releaseNekoIdleCat1PlaygroundDropLifecycle(r.button, 'test-owner-handoff');
      }
      assert.equal(play(r, { requestId: 'replacement-play' }), true);
      replacementRun = playState(r).catMindRunId;
      replacementControl = playState(r).playgroundYarnControl;
    });
    assert.equal(play(r, { requestId: 'superseded-play' }), false);
    assert.equal(handedOff, true);
    assert.equal(playState(r).active, true, 'old preparation cannot deactivate the replacement run');
    assert.equal(playState(r).catMindRunId, replacementRun);
    assert.equal(playState(r).playgroundYarnControl, replacementControl);
    if (handoff === 'replacement PG play') {
      assert.ok(replacementControl); assert.equal(yarn.actionControl, replacementControl);
      r.load(); await r.flush();
    } else {
      assert.equal(r.state.active, false); assert.equal(replacementControl, null);
      assert.equal(visibilityMessages(r).at(-1).detail.hidden, true);
    }
    await r.flush();
    await r.advance(duration(r));
    assert.equal(playState(r).active, false);
    assert.deepEqual(results(r).map(value => [value.result, value.detail.requestId]), [['done', 'replacement-play']]);
    assert.equal(yarn.actionControl || null, null);
    assert.notEqual(yarn.element.style.visibility, 'hidden');
    if (handoff === 'exit to ordinary play') assert.equal(visibilityMessages(r).at(-1).detail.hidden, false);
  });
}

test('an orphaned yarn lease cannot reveal the persistent DOM now held by a newer body', () => {
  const r = setup(), oldBody = r.state.bodies.get('yarn');
  oldBody.element.style.visibility = 'visible'; oldBody.element.style.pointerEvents = 'auto';
  assert.equal(play(r), true);
  const oldLease = playState(r).playgroundYarnControl;
  const newControl = {};
  const newBody = { ...oldBody, actionControl: newControl };
  r.state.token += 1;
  r.state.bodies.set('yarn', newBody);
  assert.equal(oldBody.actionControl, oldLease);
  assert.equal(r.context._releaseNekoIdleCat1PlaygroundYarnControl(r.button, oldLease), false);
  assert.equal(newBody.actionControl, newControl);
  assert.equal(newBody.element.style.visibility, 'hidden');
  assert.equal(newBody.element.style.pointerEvents, 'none');
});

test('an old yarn removal cannot dispose a new desktop generation installed by its terminal callback', async () => {
  const r = runtime(), old = r.state.bodies.get('yarn');
  // The VM host needs the standard document event-removal boundary when the
  // actual attach controller installs and retires its pointer listeners.
  r.context.document.removeEventListener = () => {};
  r.context._updateNekoIdleCat1PlaygroundBodyBounds(old);
  Object.assign(old, { x: 400, y: old.floorY, vx: 0, vy: 0, grounded: true, dragging: false });
  r.context._setNekoIdleCat1PlaygroundBodyPosition(old, old.x, old.y);
  const target = r.context._getNekoIdleCat1PlaygroundYarnTarget(r.button);
  r.context._setNekoIdleCat1PlaygroundBodyPosition(r.body, target.left, target.top);
  let replacement, terminalCount = 0;
  assert.equal(r.context._playNekoIdleCat1PlayAction(r.button, { onTerminal() {
    terminalCount += 1;
    assert.equal(r.context._attachNekoIdleCat1PlaygroundYarnBody(r.button, {
      mode: 'desktop', rect: { left: 600, top: 800, width: 58, height: 58 },
      screenRect: { left: 600, top: 800, width: 58, height: 58 },
    }, { refresh: false }), true);
    replacement = r.state.bodies.get('desktop-yarn');
    assert.ok(replacement);
  } }), true);
  const oldLease = r.context._getNekoIdleCat1PlayActionState(r.button).playgroundYarnControl;
  await r.enter();
  r.context._removeNekoIdleCat1PlaygroundYarnBody(r.button);
  assert.equal(terminalCount, 1);
  assert.equal(r.state.bodies.has('yarn'), false);
  assert.equal(r.state.bodies.get('desktop-yarn'), replacement);
  assert.equal(r.state.targetMode, 'desktop');
  assert.equal(replacement.element.isConnected, true);
  assert.equal(r.context._releaseNekoIdleCat1PlaygroundYarnControl(r.button, oldLease), false);
  assert.equal(r.state.bodies.get('desktop-yarn'), replacement);
});

// Uses the action suite's existing setup/playState/results/duration helpers
// and the same production App/renderer runtime as the movement regressions.
const { attachRealMind } = require('./cat_playground_small_move.test.cjs');

function appPlayRuntime({ far = false } = {}) {
  const r = setup();
  if (far) r.context._setNekoIdleCat1PlaygroundBodyPosition(r.body, 100, r.body.floorY);
  attachRealMind(r);
  r.random(.5);
  return r;
}

function offerPlayYarn(r) {
  r.window.nekoCatMind.observe({
    type: 'chat_yarn_drag_completed', tier: 'cat1', source: 'app-play-regression', timestamp: r.now(),
    detail: {
      userInitiated: true, startedFarFromCat: true, endedNearCat: true,
      startDistanceToCatPx: 320, endDistanceToCatPx: 20,
      directApproachDistancePx: 300, pathDistancePx: 310, movementThresholdPx: 24,
    },
  });
}

// Reproduce the opening of the fixed-clock five-need reference. A provider
// accepting a request is insufficient: check actual starts in both modes.
for (const [layout, options, activity] of [
  ['ordinary near chat', { playground: false, nearChat: true }, 'cat1_play_yarn'],
  ['ordinary expanded chat', { playground: false }, 'cat1_small_move'],
  ['Playground with yarn', {}, 'cat1_play_yarn'],
  ['Playground catOnly', { catOnly: true }, 'cat1_small_move'],
]) {
  function positionChat(r) {
    if (!options.nearChat) return;
    Object.assign(r.expandedChat.style, { left: '550px', top: '400px' });
    Object.assign(r.container.style, { left: '450px', top: '400px' });
    r.expandedChat.classList.add('is-minimized');
    Object.assign(r.journey, {
      substate: vm.runInContext('_NEKO_IDLE_RETURN_SUBACTION_CAT1_CHAT_FOLLOW.idleSubstate', r.context),
      targetKind: vm.runInContext('_NEKO_IDLE_CAT1_TARGET_KIND_MINIMIZED_SIDE', r.context),
      actionSettled: true,
    });
  }

  function assertOpening(starts, expected) {
    expected.forEach(([id, minute], index) => {
      assert.equal(starts[index]?.[0], id, JSON.stringify(starts));
      assert.ok(Math.abs(starts[index][1] - minute) <= 1.001, JSON.stringify(starts));
    });
  }

  async function collectStarts(steps, input = 'quiet') {
    const r = setup(options);
    const origin = r.now();
    r.window.__NEKO_CAT_MIND_DEBUG__ = true;
    const starts = [];
    let requests = 0;
    r.window.addEventListener('neko:cat-mind:action-request', () => requests++);
    r.window.addEventListener('neko:cat-mind:state-change', event => {
      if (event.detail.reason !== 'action-started') return;
      const { actionId, startedAt } = r.window.nekoCatMind.getState().activeAction;
      starts.push([actionId, (startedAt - origin) / 60000]);
    });
    positionChat(r);
    r.random(.5);
    r.context._syncNekoIdleCat1AmbientSoundForTier('cat1');
    attachRealMind(r);
    await r.advance(0);
    for (let step = 1; step <= steps; step++) {
      positionChat(r);
      const target = origin + step * 30000;
      await r.advance(target - r.now() - 1);
      const observe = (type, detail = {}) => r.window.nekoCatMind.observe({
        type, timestamp: r.now(), tier: 'cat1', source: 'app-play-regression', detail,
      });
      if (input === 'drag' && step % 4 === 0) {
        observe('drag_start');
        observe('drag_end', {
          activityId: 'drag-' + step, pathDistancePx: 110, displacementPx: 85, durationMs: 850,
        });
      } else if (input === 'daily') {
        if (step % 4 === 0) observe('cat_hover_reaction');
        if (step === 12) {
          observe('chat_minimized_moved_far');
          observe('drag_start');
          observe('drag_end', {
            activityId: 'daily-drag', pathDistancePx: 110, displacementPx: 85, durationMs: 850,
          });
        }
      } else if (input === 'text' && step % 2 === 0) {
        observe('cat_local_text_received', { requestId: 'text-' + step });
      }
      await r.advance(1);
      if (requests === r.results().length && !r.frames.size) continue;
      await r.enter();
      if (input === 'daily' && starts.at(-1)?.[0] === 'cat1_social_ping') {
        await r.advance(600);
        observe('thought_bubble_pop');
      }
      if (r.frames.size) await r.runFrames(3500);
      await r.advance(Math.max(0, target + 7180 - r.now()));
      for (const audio of r.audios) if (!audio.ended && !audio.paused) audio.end();
      await r.advance(11000);
    }

    return starts;
  }

  test(`${layout} continuous chat keeps a reply, a move, then a game when possible`, async () => {
    const starts = await collectStarts(12, 'text');
    // Real renderer receives text just before a clock tick. f86eea398:
    // reply at minute 2, walk at 3, play at 5 if a ball is reachable.
    const expected = [['cat1_social_ping', 2], ['cat1_small_move', 3]];
    expected.push([activity === 'cat1_play_yarn' ? activity : 'cat1_social_ping', 5]);
    assertOpening(starts, expected);
  });

  if (activity === 'cat1_play_yarn') {
    test(`${layout} repeated dragging keeps the first move ahead of the snack`, async () => {
      const starts = await collectStarts(20, 'drag');
      const expected = [
        ['cat1_play_yarn', 2], ['cat1_social_ping', 4], ['cat1_small_move', 6],
        ['cat1_eat_snack', 7.5], ['cat1_play_yarn', 8],
      ];
      assertOpening(starts, expected);
    });

    test(`${layout} daily interaction keeps the move and ball game ahead of the snack`, async () => {
      const starts = await collectStarts(22, 'daily');
      // f86eea398, ordinary and gravity, with a ball in reach.
      const expected = [['cat1_social_ping', 3.5], ['cat1_small_move', 6], ['cat1_play_yarn', 9.5]];
      assertOpening(starts, expected);
    });
  }

  test(`${layout} quiet opening and long-term activity follow the five-need baseline`, async () => {
    const starts = await collectStarts(360);
    // f86eea398, with the old 13-minute appearance excluded from both sides.
    const expected = [
      ['cat1_social_ping', 3.5], ['cat1_small_move', 7], ['cat1_eat_snack', 10.5],
      [activity, 12], ['cat1_social_ping', 15.5], ['cat1_small_move', 19],
    ];
    const opening = starts.filter(([, minute]) => minute <= 20);
    assert.equal(opening.length, expected.length, JSON.stringify(opening));
    expected.forEach(([action, minute], i) => {
      assert.equal(opening[i][0], action, JSON.stringify(opening));
      assert.ok(Math.abs(opening[i][1] - minute) <= 1, JSON.stringify(opening));
    });

    // Check each hour separately. A normal first hour can hide later starvation
    // of movement, with extra snacks and pings maintaining the total count.
    const plays = starts.filter(([id]) => id === 'cat1_play_yarn');
    if (activity === 'cat1_play_yarn') {
      assert.ok(plays.some(([, minute]) => minute > 60), JSON.stringify(plays));
    } else {
      assert.equal(plays.length, 0);
    }
    for (let hour = 0; hour < 3; hour++) {
      const actions = starts.filter(([, t]) => t > hour * 60 && t <= (hour + 1) * 60).map(([id]) => id);
      assert.ok(actions.length >= 12 && actions.length <= 20, JSON.stringify(actions));
      assert.ok(actions.includes('cat1_small_move'), JSON.stringify(actions));
      assert.ok(actions.includes('cat1_eat_snack'), JSON.stringify(actions));
      assert.ok(actions.includes('cat1_social_ping'), JSON.stringify(actions));
    }
  });

  for (const input of ['minute chat', 'hover and drag']) {
    test(`${layout} first action after ${input}`, async () => {
      const r = setup(options);
      positionChat(r);
      r.random(.5);
      r.context._syncNekoIdleCat1AmbientSoundForTier('cat1');
      attachRealMind(r);
      await r.advance(0);
      const mind = r.window.nekoCatMind;
      const observe = (type, detail = {}) => mind.observe({
        type, detail, tier: 'cat1', source: 'app-play-regression', timestamp: r.now(),
      });
      const origin = r.now();
      const chat = input === 'minute chat';
      const steps = chat ? 4 : 2;
      for (let step = 1; step <= steps; step++) {
        await r.advance(29999);
        if (!chat) observe('cat_hover_reaction');
        if (step % 2 === 0) {
          if (chat) observe('cat_local_text_received', { requestId: 'text-' + step });
          else {
            observe('drag_start');
            observe('drag_end', {
              activityId: 'drag-' + step, pathDistancePx: 110, displacementPx: 85, durationMs: 850,
            });
          }
        }
        await r.advance(1);
        if (step < steps) assert.deepEqual(Object.keys(mind.getState().actionCooldowns), []);
      }
      await r.enter();
      const action = mind.getState().activeAction;
      assert.equal(action?.actionId, chat ? 'cat1_social_ping' : activity);
      assert.ok(Math.abs(action.startedAt - origin - steps * 30000) <= 1000);
    });
  }
}

for (const terminal of ['done', 'cancel-before-load', 'cancel-after-start']) {
  test(`real selector and Cat Mind play protocol: ${terminal}`, async () => {
    const r = appPlayRuntime(), mind = r.window.nekoCatMind;
    offerPlayYarn(r);
    await r.advance(0);
    const accepted = mind.getState();
    assert.equal(accepted.pendingActionRequest.actionId, 'cat1_play_yarn');
    assert.ok(accepted.pendingActionRequest.runId);
    assert.equal(accepted.activeAction, null);
    assert.equal(accepted.actionCooldowns.cat1_play_yarn, undefined);
    assert.ok(mind.getDebugSnapshot().actionIntentEvidence.cat1_play_yarn);
    const fieldsBefore = accepted.fields;

    if (terminal !== 'cancel-before-load') {
      r.load(); await r.flush();
      const started = mind.getState();
      assert.equal(started.activeAction.actionId, 'cat1_play_yarn');
      assert.equal(started.pendingActionRequest, null);
      assert.equal(started.actionCooldowns.cat1_play_yarn.fullCooldownMs, 600000);
      assert.equal(mind.getDebugSnapshot().actionIntentEvidence.cat1_play_yarn, undefined);
    }
    if (terminal === 'done') await r.advance(duration(r));
    else r.context._cancelNekoIdleCat1PlayAction(r.button, { reason: 'test-cancel', animate: false });

    const ended = mind.getState(), endedDebug = mind.getDebugSnapshot();
    assert.equal(results(r).length, 1);
    assert.equal(ended.activeAction, null);
    assert.equal(ended.pendingActionRequest, null);
    if (terminal === 'done') {
      assert.equal(results(r)[0].result, 'done');
      assert.ok(ended.fields.energy < fieldsBefore.energy);
      assert.ok(endedDebug.returnEpisode.activeChapter.activityKinds.includes('cat1_play_yarn'));
    } else {
      assert.notEqual(results(r)[0].result, 'done');
      assert.deepEqual(ended.fields, fieldsBefore, 'cancellation earns no completion feedback');
      assert.ok(!endedDebug.returnEpisode.activeChapter.activityKinds.includes('cat1_play_yarn'));
      if (terminal === 'cancel-before-load') {
        assert.ok(endedDebug.actionIntentEvidence.cat1_play_yarn);
        assert.equal(ended.actionCooldowns.cat1_play_yarn, undefined);
      }
    }

    // This deliberately adds a second raw event; the real consumer must reject
    // its already settled run rather than apply the same completion feedback.
    const settledFields = mind.getState().fields;
    r.window.dispatchEvent({ type: 'neko:cat-mind:action-result', detail: results(r)[0] });
    assert.deepEqual(mind.getState().fields, settledFields);
    r.load(); await r.flush();
    assert.equal(results(r).length, 2, 'one production terminal plus the explicitly injected replay only');
  });
}

for (const terminal of ['done', 'cancelled']) {
  test(`real PG journey handoff to local play: ${terminal}`, async () => {
    const r = appPlayRuntime({ far: true }), mind = r.window.nekoCatMind;
    offerPlayYarn(r);
    r.random(0); // Existing zero-delay approach and 25% local play branch.
    r.context._syncNekoIdleCat1Journey(r.button);
    assert.ok(r.journey.playgroundJourney);
    await r.enter();
    for (let index = 0; index < 800 && !r.context._isNekoIdleCat1PlayActionActive(r.button); index++) {
      await r.frame();
    }
    assert.equal(r.context._isNekoIdleCat1PlayActionActive(r.button), true);
    assert.equal(r.journey.playgroundJourney, null);
    assert.equal(r.journey.pairMovePlan, null);
    assert.equal(r.journey.walkFinishResolution, 'play');
    assert.equal(r.decision('cat1_play_yarn').allowed, false, 'the local runner retains exclusive presentation ownership');
    assert.equal(mind.getState().actionCooldowns.cat1_play_yarn, undefined);
    assert.ok(mind.getDebugSnapshot().actionIntentEvidence.cat1_play_yarn);
    const fieldsBefore = mind.getState().fields, token = playState(r).token;
    r.load(); await r.flush();
    if (terminal === 'done') await r.advance(duration(r));
    else r.context._cancelNekoIdleCat1PlayAction(r.button, { reason: 'test-local-cancel', animate: false });

    const settled = mind.getState(), settledDebug = mind.getDebugSnapshot();
    assert.equal(settled.actionCooldowns.cat1_play_yarn, undefined);
    assert.ok(!settledDebug.returnEpisode.activeChapter.activityKinds.includes('cat1_play_yarn'));
    if (terminal === 'done') {
      assert.ok(settled.fields.energy < fieldsBefore.energy);
      assert.equal(settledDebug.actionIntentEvidence.cat1_play_yarn, undefined);
    } else {
      assert.deepEqual(settled.fields, fieldsBefore);
      assert.ok(settledDebug.actionIntentEvidence.cat1_play_yarn);
    }
    r.context._finishNekoIdleCat1PlayAction(r.button, token);
    r.load(); await r.flush();
    assert.deepEqual(mind.getState().fields, settled.fields);
    const terminals = r.events.filter(event => event.type === 'neko:cat-mind:observation' &&
      event.detail.type === `cat1_local_play_${terminal}`);
    assert.equal(terminals.length, 1);
  });
}

test('play provider diagnostics read actual PG yarn facts without mutating geometry, random or scheduled work', () => {
  const r = appPlayRuntime(), yarn = r.state.bodies.get('yarn');
  const snapshot = () => JSON.stringify({
    cat: [r.body.x, r.body.y, r.body.vx, r.body.vy, r.body.grounded],
    yarn: [yarn.x, yarn.y, yarn.vx, yarn.vy, yarn.grounded],
    journey: [r.journey.substate, r.journey.targetKind, r.journey.actionSettled,
      r.journey.pendingWalkTimer, r.journey.frame],
    frames: r.frames.size, timers: r.timers.size, writes: r.writes.length, random: r.randomCalls(),
  });
  const before = snapshot();
  for (let index = 0; index < 10; index++) {
    const decision = r.decision('cat1_play_yarn');
    assert.equal(decision.allowed, true);
    assert.equal(decision.detail.facts.nearChat, true);
    assert.equal(decision.detail.facts.playYarnCapability, true);
    assert.ok(decision.detail.checks.filter(check => ['near_chat', 'play_yarn_capability'].includes(check.id))
      .every(check => check.passed));
  }
  assert.equal(snapshot(), before);
  yarn.vx = 20;
  const rejected = r.decision('cat1_play_yarn');
  assert.equal(rejected.allowed, false);
  assert.equal(rejected.detail.facts.playYarnCapability, false);
  assert.equal(rejected.detail.facts.nearChat, false);
});

for (const [label, change] of [
  ['hidden', yarn => { yarn.element.style.visibility = 'hidden'; }],
  ['rotating', yarn => { yarn.rotationEnabled = true; yarn.angularVelocity = 1; }],
]) {
  test(`an otherwise settled ${label} physical ball cannot grant a new play or pair target`, () => {
    const r = setup(), yarn = r.state.bodies.get('yarn');
    const before = { x: yarn.x, y: yarn.y, writes: r.writes.length, frames: r.frames.size, draws: r.randomCalls() };
    change(yarn);
    assert.equal(r.context._getNekoIdleCat1PlaygroundYarnTarget(r.button), null);
    assert.equal(r.context._getNekoIdleCat1PlaygroundPairMoveTarget(r.button, {left: r.body.x + 150, top: r.body.y}), null);
    assert.equal(play(r), false);
    assert.deepEqual({x: yarn.x, y: yarn.y, writes: r.writes.length, frames: r.frames.size, draws: r.randomCalls()}, before);
  });
}

test('real interrupted play charges only the displayed fraction, excluding loading', async () => {
  const r = appPlayRuntime(), mind = r.window.nekoCatMind;
  offerPlayYarn(r);
  await r.advance(0);
  await r.advance(75);
  r.load();
  await r.flush();
  const before = mind.getState().fields;
  await r.advance(duration(r) * .75);
  r.context._cancelNekoIdleCat1PlayAction(r.button, { reason: 'test-cancel', animate: false });
  const after = mind.getState().fields;
  assert.ok(Math.abs(after.satiety - (before.satiety - 4.470675)) < 1e-9);
  assert.ok(Math.abs(after.energy - (before.energy - 6.525525)) < 1e-9);
  assert.equal(after.interaction_need, before.interaction_need);
  r.window.dispatchEvent({ type: 'neko:cat-mind:action-result', detail: results(r)[0] });
  assert.deepEqual(mind.getState().fields, after);
});

for (const moved of [false, true]) {
  test(`PG yarn press cancels play but emotional interruption requires displacement (moved ${moved})`, async () => {
    const r = appPlayRuntime(), mind = r.window.nekoCatMind, yarn = r.state.bodies.get('yarn');
    offerPlayYarn(r);
    await r.advance(0);
    r.load(); await r.flush();
    const before = mind.getState();
    const event = { pointerId: 52, clientX: yarn.x + 24, clientY: yarn.y + 24,
      button: 0, isPrimary: true, preventDefault() {}, stopPropagation() {} };
    assert.equal(r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, yarn, event), true);
    assert.equal(playState(r).active, false);
    if (moved) r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button,
      { ...event, type: 'pointermove', clientY: event.clientY - 60 });
    r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, { ...event, type: 'pointerup' });
    const after = mind.getState();
    assert.deepEqual(after.fields, before.fields);
    assert.equal(after.emotions.angry, moved ? 16 : 0);
    assert.equal(after.emotions.sad, 0);
  });
}

test('a cancelled gravity yarn gesture neither punishes interruption nor offers the ball', async () => {
  const r = appPlayRuntime(), mind = r.window.nekoCatMind, yarn = r.state.bodies.get('yarn');
  offerPlayYarn(r);
  await r.advance(0);
  r.load(); await r.flush();
  const before = mind.getState().emotions;
  const e = { pointerId: 52, clientX: yarn.x + 24, clientY: yarn.y + 24,
    button: 0, isPrimary: true, preventDefault() {}, stopPropagation() {} };
  assert.ok(r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, yarn, e));
  r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button, { ...e, type: 'pointermove', clientY: e.clientY - 60 });
  assert.ok(r.state.yarnGesture.interrupted);
  r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, { ...e, type: 'pointercancel' });
  assert.deepEqual(mind.getState().emotions, before);
  assert.equal(r.state.pendingOffer, null);
});

test('gravity exit releases both held and pending yarn references, including the last impulse', () => {
  for (const released of [false, true]) {
    const r = appPlayRuntime(), yarn = r.state.bodies.get('yarn');
    const e = { pointerId: 51, clientX: yarn.x + 20, clientY: yarn.y + 20,
      button: 0, isPrimary: true, preventDefault() {}, stopPropagation() {} };
    r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, yarn, e);
    r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button, { ...e, type: 'pointermove', clientX: e.clientX + 80 });
    if (released) r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, { ...e, type: 'pointerup' });
    assert.equal((released ? r.state.pendingOffer : r.state.yarnGesture).body, yarn);
    r.context._releaseNekoIdleCat1PlaygroundDropLifecycle(r.button, 'setting-off');
    for (const key of ['yarnGesture', 'pendingOffer', 'userImpulse']) assert.equal(r.state[key], null, key);
    r.context._acquireNekoIdleCat1PlaygroundDropLifecycle(r.button, { catOnly: true });
    assert.equal(r.state.yarnGesture, null);
    assert.equal(r.window.nekoCatMind.getState().emotions.happy, 10);
  }
});

test('a real PG offer rewards only the same ball after it settles at a valid target', () => {
  for (const outcome of ['near', 'far', 'replaced', 'cancelled', 'removed', 'tier', 'exit', 'return', 'reset']) {
    const r = appPlayRuntime(), mind = r.window.nekoCatMind, yarn = r.state.bodies.get('yarn');
    const point = {pointerId: 55, clientX: yarn.x + 20, clientY: yarn.y + 20,
      button: 0, isPrimary: true, preventDefault() {}, stopPropagation() {}};
    const from = {...point, clientX: point.clientX + 120};
    r.context._setNekoIdleCat1PlaygroundBodyPosition(yarn, 520, yarn.floorY);
    assert.equal(r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, yarn, from), true);
    r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button, {...point, type: 'pointermove'});
    r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button,
      {...point, type: outcome === 'cancelled' ? 'pointercancel' : 'pointerup'});
    assert.equal(mind.getState().emotions.happy, 10);
    if (outcome === 'replaced') yarn.yarnGeneration = (yarn.yarnGeneration || 0) + 1;
    if (outcome === 'removed') {
      r.context._removeNekoIdleCat1PlaygroundYarnBody(r.button);
      assert.equal(r.state.pendingOffer, null);
      assert.equal(r.state.userImpulse, null);
      continue;
    }
    if (['tier', 'exit', 'return', 'reset'].includes(outcome)) {
      assert.equal(r.state.pendingOffer.body, yarn);
      const motion = () => [yarn.x, yarn.y, yarn.vx, yarn.vy];
      const before = motion();
      if (outcome === 'tier') {
        mind.observe({ type: 'tier_changed', tier: 'cat2' });
        mind.observe({ type: 'tier_changed', tier: 'cat1' });
      } else {
        if (outcome === 'reset') mind.reset('test');
        else r.window.dispatchEvent({ type: 'neko:cat-local-active-change',
          detail: { active: false, returnCommitted: outcome === 'return', returnSource: 'live2d-return-click' } });
        r.window.dispatchEvent({ type: 'neko:cat-local-active-change',
          detail: { active: true, tier: 'cat1', timestamp: r.now() } });
      }
      assert.deepEqual(motion(), before);
      assert.equal(r.state.pendingOffer, null, outcome);
    }
    Object.assign(yarn, {vx: 0, vy: 0, grounded: true, angularVelocity: 0});
    r.context._setNekoIdleCat1PlaygroundBodyPosition(yarn, outcome === 'far' ? 700 : 400, yarn.floorY);
    r.state.lastTickAt = 100;
    for (const t of [110, 120]) r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, t);
    assert.equal(mind.getState().emotions.happy, outcome === 'near' ? 14 : 10, outcome);
    assert.equal(mind.getState().fields.energy, outcome === 'tier' ? 57.65 : 79.33333);
  }
});
