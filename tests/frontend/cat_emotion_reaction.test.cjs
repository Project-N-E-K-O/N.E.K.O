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

test('actual drops show one reaction at rest, without changing support, art or scheduler', async () => {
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
      assert.equal(r.art.src, base);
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
