const test = require('node:test');
const assert = require('node:assert/strict');
const { runtime, attachRealMind } = require('./cat_playground_small_move.test.cjs');

function setup(playground = true) {
  const r = runtime('cat1', {playground, catOnly: true});
  r.document.removeEventListener = () => {};
  r.context._ensureNekoIdleReturnPresentationBridge();
  attachRealMind(r);
  r.random(.5);
  return r;
}

async function drop(r, h = 500) {
  const {context: c, button, body: b} = r;
  const point = (type, x, y) => ({type, pointerId: 7, button: 0, isPrimary: true,
    clientX: x + 48, clientY: y + 48, screenX: x + 48, screenY: y + 48,
    preventDefault(){}, stopPropagation(){}});
  const {x, y} = b;
  assert(c._handleNekoIdleCat1PlaygroundPointerDownForBody(button, b, point('pointerdown', x, y)));
  for (let j = 1; j <= 25; j++) {
    await r.advance(20);
    c._handleNekoIdleCat1PlaygroundPointerMove(button, point('pointermove', x, y - h * j / 25));
  }
  await r.advance(150);
  c._handleNekoIdleCat1PlaygroundPointerUp(button, point('pointerup', b.x, b.y));
  for (let k = 0; k < 500; k++) {
    await r.frame(1000 / 60);
    if (b.grounded && !b.dragging && Math.abs(b.vx) <= .5 && Math.abs(b.vy) <= .5) return;
    assert.ok(!button.__nekoCatReaction, 'no visual during a rebound');
  }
  assert.fail('cat did not settle');
}

test('actual drops show one reaction over the sad idle without changing support or scheduler', async () => {
  for (const [count, duration] of [[1, 4040], [2, 6040], [3, 5040]]) {
    const r = setup();
    const mind = r.window.nekoCatMind;
    const base = r.art.src;
    for (let i = 1; i <= count; ++i) {
      await drop(r);
      const { image } = r.button.__nekoCatReaction;
      assert.ok(image.src.includes('cat-idle-cat1-sad-' + i + '.webp'));
      const { x, y, visibleInsetRatios } = r.body;
      r.load(image);
      assert.equal(image.parentNode, r.button);
      const insets = r.window.NekoCatResourceRegistry.getAppearanceVisibleInsets;
      assert.equal(parseFloat(image.style.top) / 100, insets(image.src).bottom - insets(base).bottom);
      assert.equal(r.art.style.opacity, '0');
      assert.equal(r.art.src, base.replace('cat-idle-cat1.webp', 'cat-idle-cat1-sad.webp'));
      r.context._syncNekoIdleCat1PlaygroundCatGeometry(r.button);
      assert.equal(r.body.x, x);
      assert.equal(r.body.y, y);
      assert.equal(r.body.visibleInsetRatios, visibleInsetRatios);
      assert.equal(mind.getState().emotions.sad, 30 * i);
      assert.equal(r.visualState().active, false);
      await r.advance(160);
    }
    const current = r.button.__nekoCatReaction;
    await r.advance(duration - 161);
    assert.equal(current.image.parentNode, r.button);
    await r.advance(1);
    assert.equal(current.image.parentNode, null);
    assert.equal(r.art.style.opacity, '');
    assert.equal(mind.getAppearanceState().name, 'sad');
    assert.equal(r.button.__nekoCatReactionCauses, null);
    assert.equal(r.events.filter(e => e.type === 'neko:cat-mind:action-request').length, 0);
    await drop(r, 80);
    assert.ok(!r.button.__nekoCatReaction, 'neutral gesture cannot replay residual sadness');
  }
});

test('gravity waits for the end of deformation and consumes a busy recovery only once', async () => {
  const r = setup();
  r.controls.collisionActive = true;
  await drop(r);
  assert.ok(!r.button.__nekoCatReaction);
  assert.ok(r.button.__nekoCatReactionCauses.has('sad'));
  r.controls.collisionActive = false;
  r.art.__nekoIdleTransitionTo = 'another-owner';
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  await r.frame();
  assert.ok(!r.button.__nekoCatReaction);
  assert.equal(r.button.__nekoCatReactionCauses, null);
  r.art.__nekoIdleTransitionTo = '';
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  await r.frame();
  assert.ok(!r.button.__nekoCatReaction);
});

test('a grab invalidates the previous image load, error never hides the base image', async () => {
  const r = setup();
  await drop(r);
  const first = r.button.__nekoCatReaction;
  const stale = first.image.onload;
  await drop(r);
  const next = r.button.__nekoCatReaction;
  stale();
  assert.equal(r.button.__nekoCatReaction, next);
  assert.ok(!first.image.parentNode);
  r.fail(next.image);
  assert.ok(!r.button.__nekoCatReaction);
  assert.notEqual(r.art.style.opacity, '0');
});

for (const end of ['comfort', 'owner', 'tier', 'exit', 'gravity-off']) {
  test('a reaction yields to ' + end + ' without restoring stale art', async () => {
    const r = setup();
    await drop(r);
    const m = r.window.nekoCatMind;
    const { image } = r.button.__nekoCatReaction;
    r.load(image);
    assert.equal(image.parentNode, r.button);
    if (end === 'comfort') m.observe({type: 'cat_local_text_received', detail: {requestId: 'chat'}});
    if (end === 'owner') r.context._setNekoIdleReturnArtSource(r.art, 'owner.webp', 'cat1', {animate: false});
    if (end === 'tier') m.observe({type: 'tier_changed', tier: 'cat2'});
    if (end === 'exit') m.reset('exit');
    if (end === 'gravity-off') r.context._releaseNekoIdleCat1PlaygroundDropLifecycle(r.button, 'test');
    assert.ok(!r.button.__nekoCatReaction);
    assert.equal(image.parentNode, null);
    assert.notEqual(r.art.style.opacity, '0');
    await r.advance(6500);
    if (end === 'owner') assert.equal(r.art.src, 'owner.webp');
  });
}

for (const playground of [false, true]) {
  test('anger never borrows a sad asset or queues a retry (gravity ' + playground + ')', async () => {
    const r = setup(playground);
    const m = r.window.nekoCatMind;
    for (let i = 0; i < 2; i++) {
      const detail = {activityId: 'rapid' + i, pathDistancePx: 160};
      for (const type of ['drag_start', 'rapid_drag', 'drag_end']) m.observe({type, tier: 'cat1', detail});
      if (playground) r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
      await r.frame();
    }
    assert.equal(m.getAppearanceState().name, 'angry');
    // The scheduler may already own the art. No reaction may replace it.
    assert.doesNotMatch(r.art.src, /cat1-sad/);
    assert.equal(r.images.some(image => image.className?.includes('neko-cat-reaction')), false);
    assert.notEqual(r.art.style.opacity, '0');
    assert.ok(!r.button.__nekoCatReaction);
    assert.equal(r.button.__nekoCatReactionCauses, null);
  });
}

test('partial relief that changes the winning mood refreshes the idle loop', async () => {
  const r = setup(false);
  const m = r.window.nekoCatMind;
  const base = r.art.src;
  m.recordCatImpact(2400);
  await r.flush();
  r.context._discardNekoCatReaction(r.button);
  for (let i = 1; i <= 2; i++) {
    const detail = {activityId: 'rapid-' + i, pathDistancePx: 160};
    for (const type of ['drag_start', 'rapid_drag', 'drag_end']) m.observe({type, tier: 'cat1', detail});
    await r.flush();
    r.context._discardNekoCatReaction(r.button);
  }
  assert.deepEqual({...m.getState().emotions}, {happy: 0, angry: 28, sad: 30});
  r.context._refreshNekoCat1IdleMood(r.button);
  assert.equal(r.art.src, base.replace('cat-idle-cat1.webp', 'cat-idle-cat1-sad.webp'));
  m.recordYarnInteraction(false, r.now());
  assert.deepEqual({...m.getState().emotions}, {happy: 4, angry: 26, sad: 26});
  assert.equal(m.getAppearanceState().name, 'angry');
  assert.equal(r.art.src, base.replace('cat-idle-cat1.webp', 'cat-idle-cat1-angry.webp'));
});

test('a mood change hidden by a playing reaction refreshes the idle loop when it ends', async () => {
  const r = setup(false);
  const m = r.window.nekoCatMind;
  const base = r.art.src;
  for (let i = 1; i <= 2; i++) {
    const detail = {activityId: 'rapid-' + i, pathDistancePx: 160};
    for (const type of ['drag_start', 'rapid_drag', 'drag_end']) m.observe({type, tier: 'cat1', detail});
    await r.flush();
    r.context._discardNekoCatReaction(r.button);
  }
  m.recordCatImpact(2400);
  await r.flush();
  const reaction = r.button.__nekoCatReaction;
  assert.ok(reaction, 'sad reaction is playing');
  r.load(reaction.image);
  assert.deepEqual({...m.getState().emotions}, {happy: 0, angry: 28, sad: 30});
  m.recordYarnInteraction(false, r.now());
  assert.equal(m.getAppearanceState().name, 'angry');
  assert.equal(r.button.__nekoCatReaction, reaction);
  await r.advance(10000);
  assert.ok(!r.button.__nekoCatReaction);
  assert.equal(r.art.src, base.replace('cat-idle-cat1.webp', 'cat-idle-cat1-angry.webp'));
});

test('a failed sad idle falls back to the versioned base and later sad reactions still show', async () => {
  const fs = require('node:fs');
  const path = require('node:path');
  const vm = require('node:vm');
  const source = fs.readFileSync(path.join(__dirname, '..', '..',
    'static/avatar/avatar-ui-buttons/methods-return.js'), 'utf8');
  const start = source.indexOf('const _NEKO_IDLE_RETURN_ART_RETRY_DELAYS_MS');
  const end = source.indexOf('Object.assign(AvatarButtonMixin.methods', start);
  assert.ok(start >= 0 && end > start);
  const r = setup(false);
  vm.runInContext(source.slice(start, end), r.context);
  r.context._installNekoIdleReturnArtLoadRetry(r.art, r.button);
  const m = r.window.nekoCatMind;
  const base = r.art.src;
  m.recordCatImpact(2400);
  await r.flush();
  r.context._discardNekoCatReaction(r.button);
  assert.equal(r.art.src, base.replace('cat-idle-cat1.webp', 'cat-idle-cat1-sad.webp'));
  r.fail();
  assert.equal(r.art.src, base);
  m.recordCatImpact(2400);
  await r.flush();
  const reaction = r.button.__nekoCatReaction;
  assert.ok(reaction, 'the fallback base still owns the idle loop');
  r.load(reaction.image);
  assert.equal(reaction.image.parentNode, r.button);
});

test('relief while already happy keeps a pending hiss; relief from sadness keeps it too', async () => {
  for (const negative of [false, true]) {
    const r = setup(true);
    const m = r.window.nekoCatMind;
    if (negative) {
      m.recordCatImpact(2400);
      await r.flush();
      assert.equal(m.getAppearanceState().name, 'sad');
    }
    const causes = new Set(negative ? ['sad', 'hiss'] : ['hiss']);
    r.button.__nekoCatReactionCauses = causes;
    const seen = r.events.length;
    m.recordYarnInteraction(false, r.now());
    m.observe({type: 'cat_local_text_received', tier: 'cat1', detail: {requestId: 'chat'}});
    assert.equal(m.getAppearanceState().name, 'happy');
    // Only a relief that ends a negative mood reports 'calm'.
    assert.deepEqual(r.events.slice(seen).filter(e => e.type === 'neko:cat-mind:emotion-feedback')
      .map(e => e.detail.cause), negative ? ['', 'calm'] : ['', '']);
    assert.equal(r.button.__nekoCatReactionCauses, causes);
    assert.deepEqual([...causes], ['hiss']);
  }
});

test('an idle mood timer that wakes 1ms early re-arms instead of leaving the mood art stuck', async () => {
  const r = setup(false);
  const m = r.window.nekoCatMind;
  const base = r.art.src;
  const setTimer = r.context.setTimeout;
  let early = 0;
  // A long monotonic timer may fire before Date.now() reaches its target.
  r.context.setTimeout = (callback, ms, ...rest) =>
    setTimer(callback, ms >= 60000 ? (early++, ms - 1) : ms, ...rest);
  m.recordCatImpact(2400);
  await r.flush();
  r.context._discardNekoCatReaction(r.button);
  assert.equal(r.art.src, base.replace('cat-idle-cat1.webp', 'cat-idle-cat1-sad.webp'));
  await r.advance(90000 + 50);
  assert.ok(early >= 1);
  assert.equal(m.getAppearanceState().name, 'happy');
  assert.equal(r.art.src, base);
  r.context.setTimeout = setTimer;
});

function drag(r, activityId, { rapid = false, distance = 50, interruptedYarn = false } = {}) {
  const mind = r.window.nekoCatMind;
  const detail = {activityId, pathDistancePx: distance};
  mind.observe({type: 'drag_start', tier: 'cat1', detail});
  if (interruptedYarn) r.window.dispatchEvent({type: 'neko:return-ball-manual-move',
    detail: {reason: 'return-ball-drag-active', activityId, interruptedYarn}});
  if (rapid) mind.observe({type: 'rapid_drag', tier: 'cat1', detail});
  mind.observe({type: 'drag_end', tier: 'cat1', detail});
  return detail;
}

async function recover(r, playground) {
  // Match a real release: ordinary clicks are suppressed, a thrown cat
  // cannot run a scheduled move between release and its first stable frame.
  if (playground) r.body.grounded = false;
  else r.container.setAttribute('data-neko-return-click-suppressed', 'true');
  await r.flush();
  await r.advance(0);
  if (playground) {
    r.body.grounded = true;
    r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  } else r.container.removeAttribute('data-neko-return-click-suppressed');
  await r.frame();
}

for (const playground of [false, true]) {
  for (const last of ['rapid', 'drag interrupt', 'take yarn']) {
    test('only provocation while already angry triggers hiss: ' + last + ', gravity ' + playground, async () => {
      const r = setup(playground);
      const m = r.window.nekoCatMind;
      for (let i = 1; i <= 2; i++) {
        drag(r, 'rapid-' + i, {rapid: true});
        await recover(r, playground);
        assert.notEqual(r.visualState().actionKey, 'hiss');
        await r.advance(1484);
      }
      assert.equal(m.getAppearanceState().name, 'angry');
      if (last === 'take yarn') m.recordYarnInteraction(true, r.now());
      else drag(r, 'last', {rapid: last === 'rapid', interruptedYarn: last === 'drag interrupt'});
      await recover(r, playground);
      assert.equal(r.visualState().actionKey, 'hiss');
      assert.equal(m.getState().emotions.angry, last === 'rapid' ? 39 : 41);
      assert.equal(r.stretchState().active, false);
      assert.ok(!r.button.__nekoCatReaction);
      assert.equal(r.events.filter(e => e.type === 'neko:cat-mind:action-request').length, 0);
    });
  }

  test('six real mixed gestures, no double charge or late replay, gravity ' + playground, async () => {
    const r = setup(playground);
    const m = r.window.nekoCatMind;
    const presentation = r.window.NekoCatIdlePresentation;
    const requests = [];
    r.window.NekoCatIdlePresentation = {
      ...presentation,
      requestCat1Hiss(options) {
        requests.push(options.interaction);
        assert.equal(options.button, r.button);
        return presentation.requestCat1Hiss(options);
      },
    };
    const detail = drag(r, 'one');
    m.observe({type: 'drag_cancelled', tier: 'cat1', detail});
    drag(r, 'zero', {distance: 0});
    for (let i = 0; i < 4; i++) assert.equal(m.recordCatBodyPoke(), false);
    drag(r, 'six');
    if (playground) {
      r.controls.collisionActive = true;
      m.recordCatImpact(2400);
      await recover(r, true);
      assert.notEqual(r.visualState().actionKey, 'hiss');
      assert.ok(r.button.__nekoCatReactionCauses.has('hiss'));
      r.controls.collisionActive = false;
    }
    await recover(r, playground);
    assert.equal(r.visualState().actionKey, 'hiss');
    assert.ok(!r.button.__nekoCatReaction);
    assert.deepEqual(requests, ['recovery']);
    assert.equal(m.getState().emotions.sad, playground ? 30 : 0);
    r.load();
    r.context._cancelNekoIdleCat1VisualAction(r.button, {reason: 'return-ball-drag-active'});
    for (let i = 0; i < 6; i++) assert.equal(m.recordCatBodyPoke(), false);
    assert.ok(!r.button.__nekoCatReactionCauses);
  });
}

test('CAT1 poke window is inclusive, expires, resets on tier or mode change and respects playback cooldown', async () => {
  const r = setup(false);
  const m = r.window.nekoCatMind;
  const poke = () => m.recordCatBodyPoke();
  assert.equal(poke(), false);
  await r.advance(5001);
  for (let i = 0; i < 5; i++) assert.equal(poke(), false);
  await r.advance(5000);
  assert.equal(poke(), true);
  r.window.dispatchEvent({type: 'neko:idle-cat1-playground-state', detail: {active: true, reason: 'acquire'}});
  for (let i = 0; i < 5; i++) assert.equal(poke(), false);
  for (const tier of ['cat2', 'cat3', 'cat1']) {
    m.observe({type: 'tier_changed', tier});
    for (let i = 0; i < (tier === 'cat1' ? 5 : 8); i++) assert.equal(poke(), false);
  }
  assert.equal(poke(), true);
  m.confirmCatHissPlayback();
  await r.advance(89999);
  for (let i = 0; i < 6; i++) assert.equal(poke(), false);
  await r.advance(1);
  for (let i = 0; i < 6; i++) assert.equal(poke(), i === 5);
});

for (const playground of [false, true]) {
  test('a right-click hiss ignores only the release click guard, gravity ' + playground, () => {
    const r = setup(playground);
    const hiss = () => r.window.NekoCatIdlePresentation.requestCat1Hiss({ button: r.button, interaction: 'contextmenu' });
    if (playground) r.context._suppressNekoIdleCat1PlaygroundClick(r.button, 'cat');
    else r.container.setAttribute('data-neko-return-click-suppressed', 'true');
    r.container.setAttribute('data-neko-model-cat-transitioning', 'cat-to-model');
    assert.equal(hiss(), false);
    r.container.removeAttribute('data-neko-model-cat-transitioning');
    r.container.setAttribute('data-dragging', 'true');
    assert.equal(hiss(), false);
    r.container.removeAttribute('data-dragging');
    assert.equal(hiss(), true);
    if (playground) assert.equal(r.button.__nekoIdleCat1PlaygroundDropState.suppressClickBodyId, 'cat');
    else assert.equal(r.container.getAttribute('data-neko-return-click-suppressed'), 'true');
  });

  test('explicit hiss preview does not start interaction cooldown, gravity ' + playground, () => {
    const r = setup(playground);
    assert.equal(r.window.NekoCatIdlePresentation.requestCat1Hiss(), true);
    r.load();
    assert.equal(r.visualState().actionKey, 'hiss');
    r.context._cancelNekoIdleCat1VisualAction(r.button);
    for (let i = 0; i < 6; i++) assert.equal(r.window.nekoCatMind.recordCatBodyPoke(), i === 5);
  });

  test('only same-button context menu art yields, and only after preflight, gravity ' + playground, () => {
    const r = setup(playground);
    const c = r.context;
    for (const contextMenu of [false, true]) {
      assert.equal(c._playNekoIdleCat1VisualAction(r.button, 'stroke', {contextMenu}), true);
      const src = r.art.src;
      const token = r.visualState().token;
      const api = r.window.NekoCatIdlePresentation;
      assert.equal(api.requestCat1Hiss(), false);
      assert.equal(api.requestCat1Hiss({ button: r.button, interaction: 'recovery' }), false);
      assert.equal(api.requestCat1Wave({ button: r.button, interaction: 'contextmenu' }), false);
      r.window.NekoCatMindYarnObservationAdapter = {getGateSnapshot: () => ({yarnSettling: true})};
      assert.equal(r.window.NekoCatIdlePresentation.requestCat1Hiss({ button: r.button, interaction: 'contextmenu' }), false);
      assert.equal(r.art.src, src);
      assert.equal(r.visualState().token, token);
      r.window.NekoCatMindYarnObservationAdapter = null;
      assert.equal(r.window.NekoCatIdlePresentation.requestCat1Hiss({ button: r.button, interaction: 'contextmenu' }), contextMenu);
      assert.equal(r.visualState().actionKey, contextMenu ? 'hiss' : 'stroke');
      c._cancelNekoIdleCat1VisualAction(r.button);
    }
  });

  test('exit while hiss is loading invalidates its playback and cooldown, gravity ' + playground, () => {
    const r = setup(playground);
    const m = r.window.nekoCatMind;
    r.art.complete = false;
    assert.equal(r.window.NekoCatIdlePresentation.requestCat1Hiss({ button: r.button, interaction: 'contextmenu' }), true);
    if (playground) r.context._releaseNekoIdleCat1PlaygroundDropLifecycle(r.button, 'test');
    else m.observe({type: 'tier_changed', tier: 'cat2'});
    assert.equal(r.visualState().active, false);
    r.load();
    if (!playground) m.observe({type: 'tier_changed', tier: 'cat1'});
    for (let i = 0; i < 6; i++) assert.equal(m.recordCatBodyPoke(), i === 5);
  });
}
