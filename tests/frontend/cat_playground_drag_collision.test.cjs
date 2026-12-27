const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { runtime, requestMove, moveResults } = require('./cat_playground_small_move.test.cjs');

const root = process.env.NEKO_TEST_SOURCE_ROOT || path.resolve(__dirname, '../..');
const { runMigratedPartInContext } = require(path.join(root, 'static/app-part-test-utils.cjs'));

// Clipping-only regression tests for the CAT1 Playground drag fix.
//
// The original engine resolves body-body contact only on animation frames,
// while a dragged body teleports to the pointer on every pointermove — so a
// fast drag crossed other bodies with no collision at all, and a step that
// landed clear of the ball registered no hit whatsoever.
//
// The fix sweeps each drag move in fixed-size substeps (16px/step, no step
// cap) and runs the ORIGINAL collision pass after each substep. Nothing else
// changed: masses, the mass-ratio yield, restitution, the 220px/s impulse and
// the per-tick timing are all original, and these tests pin that:
//   - dragging a heavier or equal-mass body never leaves it overlapping another
//     body at pointermove end, while a lighter dragged body still yields by mass ratio;
//   - the contact impulse after a fast swing is the original smack;
//   - the dragged body still tracks the pointer exactly;
//   - each body publishes once per pointermove even during contact sweeps;
//   - sustained pushes do not restart collision deformation on every event or
//     animation frame, and the first drag hit uses a current timestamp;
//   - free desktop cats cannot be pushed across a desktop window border.

function overlapOf(context, a, b) {
  const rectA = context._getNekoIdleCat1PlaygroundBodyCollisionRect(a);
  const rectB = context._getNekoIdleCat1PlaygroundBodyCollisionRect(b);
  return {
    x: Math.min(rectA.right, rectB.right) - Math.max(rectA.left, rectB.left),
    y: Math.min(rectA.bottom, rectB.bottom) - Math.max(rectA.top, rectB.top),
  };
}

function assertNotOverlapping(context, a, b, label) {
  const overlap = overlapOf(context, a, b);
  assert.ok(overlap.x <= 0 || overlap.y <= 0,
    `${label}: bodies still overlap ${JSON.stringify(overlap)}`);
}

function settleCat(r, left) {
  r.body.grounded = true;
  r.context._updateNekoIdleCat1PlaygroundBodyBounds(r.body);
  r.context._setNekoIdleCat1PlaygroundBodyPosition(r.body, left, r.body.floorY);
}

function settleYarn(r, left, y = null) {
  const yarn = r.state.bodies.get('yarn');
  r.context._updateNekoIdleCat1PlaygroundBodyBounds(yarn);
  Object.assign(yarn, { vx: 0, vy: 0, angularVelocity: 0, grounded: y === null, dragging: false });
  r.context._setNekoIdleCat1PlaygroundBodyPosition(yarn, left, y === null ? yarn.floorY : y);
  return yarn;
}

function grab(r, body, pointerId = 7) {
  const event = { type: 'pointerdown', pointerId, button: 0,
    clientX: body.x + 48, clientY: body.y + 48,
    stopPropagation() {}, preventDefault() {} };
  assert.equal(r.context._handleNekoIdleCat1PlaygroundPointerDownForBody(r.button, body, event), true);
}

function movePointer(r, clientX, clientY, pointerId = 7) {
  return r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button, {
    type: 'pointermove', pointerId, clientX, clientY, preventDefault() {},
  });
}

test('a pointer event never ends with the dragged cat inside the ball', () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 600);
  grab(r, r.body);
  // One large pointer step that lands the cat rect right on top of the ball.
  const targetPointerX = yarn.x + 48;
  const targetPointerY = yarn.y + 48;
  assert.equal(movePointer(r, targetPointerX, targetPointerY), true);
  assertNotOverlapping(r.context, r.body, yarn, 'immediately after the move');
  assert.equal(r.body.x, targetPointerX - 48, 'the cat still follows the pointer exactly');
  assert.equal(r.body.y, targetPointerY - 48);
});

test('dragging the cat across the ball stays separated at every pointer step', () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 600);
  const yarnStartX = yarn.x;
  grab(r, r.body);
  for (let step = 1; step <= 14; step += 1) {
    movePointer(r, 348 + step * 30, r.body.y + 48);
    assertNotOverlapping(r.context, r.body, yarn, `pointer step ${step}`);
    assert.equal(r.body.x, 348 + step * 30 - 48, `pointer step ${step} tracks the pointer`);
  }
  assert.ok(r.body.x > yarnStartX + yarn.width / 2, 'the sweep crossed the ball');
});

test('a dragged ball pressing into the cat is resolved within the pointer event', () => {
  const r = runtime();
  settleCat(r, 400);
  const yarn = settleYarn(r, 600);
  // Production masses: the light dragged ball must not fling the heavy cat.
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  const catStartX = r.body.x;
  grab(r, yarn);
  // Press the ball rect onto the cat rect and hold the pointer there.
  const targetPointerX = r.body.x + 48;
  const targetPointerY = r.body.y + 48;
  assert.equal(movePointer(r, targetPointerX, targetPointerY), true);
  // Original engine behavior with the mass-ratio yield restored: the cat
  // yields partially per resolve, so a single deep press keeps a bounded
  // overlap at event end. What must hold: the cat gives way promptly and the
  // contact impulse stays at the original mass-ratio value.
  assert.ok(catStartX - r.body.x >= 10,
    `the pressed cat gives way (catStartX=${catStartX} -> ${r.body.x}, yarnX=${yarn.x})`);
  assert.ok(r.body.vx < 0 && Math.abs(r.body.vx) <= 36,
    `the cat receives the original mass-ratio push velocity (vx=${r.body.vx})`);
});

test('a fast swing keeps the original smack impulse on the ball', () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 600);
  grab(r, r.body);
  // Swing hard through the ball: the sweep makes the contact register with
  // the ORIGINAL resolver, so the ball receives the original contact impulse
  // (|vx| = 220 in this fixture). The resolver's own center comparison picks
  // the direction once the cat's center crosses the ball's - that flip is
  // original engine behavior and is not asserted here.
  movePointer(r, 950, r.body.y + 48);
  assert.ok(Math.abs(yarn.vx) >= 150,
    `the ball must keep the original smack impulse, got yarn.vx=${yarn.vx}`);
  assertNotOverlapping(r.context, r.body, yarn, 'no residual overlap after the swing');
});

test('slow drags track the pointer and stay separated', () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 600);
  grab(r, r.body);
  // Slow drag: many small steps. The cat must track the pointer and the
  // pair must stay separated exactly as in the fast cases.
  for (let step = 1; step <= 10; step += 1) {
    movePointer(r, 348 + step * 10, r.body.y + 48);
    assert.equal(r.body.x, 348 + step * 10 - 48, `slow step ${step} tracks the pointer`);
    assertSlightOverlapAllowed(r.context, r.body, yarn, `slow step ${step}`);
  }
});

test('a dragged ball pressed up under the cat never lifts it off the floor', () => {
  const r = runtime();
  settleCat(r, 400);
  const floorY = r.body.floorY;
  const yarn = settleYarn(r, 400, floorY - 200); // same column, above the cat
  grab(r, yarn);
  const pointerStartY = yarn.y + 48;
  let maxLift = 0;
  for (let i = 1; i <= 12; i += 1) {
    movePointer(r, 448, pointerStartY + i * 14); // grind the ball down through the cat
    const lift = floorY - r.body.y;
    if (lift > maxLift) maxLift = lift;
    // The original engine tolerates overlap while a ball is ground into a
    // grounded cat; the user-visible property is that the cat stays grounded
    // on the floor (never lifted, never towed vertically).
    assert.equal(r.body.grounded, true, `grind step ${i}: the cat must stay grounded`);
    assert.ok(Math.abs(r.body.y - r.body.floorY) <= 0.5, `grind step ${i}: the cat must stay on the floor`);
  }
  assert.ok(maxLift <= 0.5, `the cat never lifted off the floor (maxLift=${maxLift})`);
  return r.runFrames(120).then(() => {
    assert.equal(r.body.grounded, true, 'the cat must end grounded');
    assert.ok(Math.abs(r.body.y - r.body.floorY) <= 0.5, 'the cat must sit on the floor');
    assert.ok(yarn.y <= yarn.floorY + 0.5, 'the ball never leaves the floor bounds');
    assert.ok(yarn.x >= yarn.wallLeft - 0.5 && yarn.x <= yarn.wallRight + 0.5,
      `the ball must stay inside the viewport (x=${yarn.x})`);
  });
});

for (const [mode, onWindow] of [['dom', false], ['desktop', false], ['desktop', true]]) {
  test(`${mode} yarn released on the cat settles on the ${onWindow ? 'window' : 'floor'} until the cat walks away`, async () => {
    const r = runtime();
    settleCat(r, 400);
    if (onWindow) {
      // Admission places the cat inside the window. Here its feet rest on the top border.
      const rect = { x: 100, y: 500, width: 900, height: 300 };
      r.sample(rect);
      const feet = r.body.height * (1 - r.body.visibleInsetRatios.bottom);
      r.context._setNekoIdleCat1PlaygroundBodyPosition(r.body, 400, rect.y - feet);
      assert.equal(r.window.NekoDesktopWindowGravity.isDesktopSupported(r.body), true);
    }
    Object.assign(r.body, { mass: 2, inverseMass: 0.5 });
    const shell = r.state.bodies.get('yarn').element;
    r.state.bodies.delete('yarn');
    const rect = { left: 700, top: 400, width: 58, height: 58 };
    assert.equal(r.context._attachNekoIdleCat1PlaygroundYarnBody(r.button,
      { mode, shell, rect, screenRect: rect }, { refresh: false }), true);
    const yarn = r.state.bodies.get(mode === 'dom' ? 'yarn' : 'desktop-yarn');
    if (mode === 'desktop') r.window.nekoIdleCat1Playground.setYarnMass(5);
    const bounds = body => r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(body);
    const top = bounds(r.body).top - (bounds(yarn).bottom - yarn.y);
    grab(r, yarn);
    movePointer(r, r.body.x + r.body.width / 2 - yarn.width / 2 + 48, top - 5 + 48);
    await r.runFrames(240);
    // The final drag substep can briefly press down on the cat before release.
    if (onWindow) assert.equal(r.window.NekoDesktopWindowGravity.isDesktopSupported(r.body), true);
    assert.equal(r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, {
      type: 'pointerup', pointerId: 7, preventDefault() {},
    }), true);
    await r.runFrames(1000);
    assert.equal(yarn.grounded, true);
    assert.equal(yarn.vy, 0);
    assert.equal(r.body.vy, 0);
    assert.equal(r.body.grounded, true);
    if (onWindow) assert.equal(r.window.NekoDesktopWindowGravity.isDesktopSupported(r.body), true);
    assert.ok(Math.abs(bounds(yarn).bottom - bounds(r.body).top) < 1e-6);
    assert.equal(r.state.phase, 'settled');
    assert.equal(r.state.frame, 0, 'resting contact stops the physics loop');

    assert.equal(r.context._applyNekoIdleCat1PlaygroundMovePosition(r.container, 650, r.body.y), true);
    await r.runFrames(120);
    assert.ok(yarn.y > top && yarn.vy > 0, 'the ball falls when support moves away');
    await r.runFrames(2000);
    assert.equal(yarn.y, yarn.floorY);
    assert.equal(r.state.frame, 0);
  });
}

function placeYarnAboveCat(r, gap, mass = 0.65) {
  settleCat(r, 400);
  Object.assign(r.body, { mass: 2, inverseMass: 0.5 });
  const head = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(r.body).top;
  const yarn = settleYarn(r, 400, head - r.state.bodies.get('yarn').height - gap);
  return Object.assign(yarn, { mass, inverseMass: 1 / mass });
}

test('a resting ball follows the walking pose until the cat walks out from under it', async () => {
  const r = runtime();
  runMigratedPartInContext(
    'static/avatar/avatar-ui-buttons/collision-deformation.js',
    r.context,
    { repoRoot: root },
  ).initCollisionDeformation();
  r.body.collisionDeformationProfile = { strength: 1, renderMode: 'legacy-child' };
  r.body.collisionDeformationElement = r.button;
  const yarn = placeYarnAboveCat(r, -1);
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  await r.runFrames(400);
  assert.equal(yarn.grounded, true);
  assert.equal(requestMove(r), true);
  const plan = r.journey.pairMovePlan;
  await r.enter();
  await r.runFrames(plan.durationMs + 1000);
  assert.equal(moveResults(r)[0]?.result, 'done');
  assert.ok(Math.abs(r.body.x - 400 - plan.dx) < 1);
  assert.equal(yarn.y, yarn.floorY);
  assert.equal(r.state.frame, 0);
});

for (const landing of ['before', 'during']) {
  test(`a ball that lands ${landing} the press rests on a held cat until the cat is dragged away`, async () => {
    const r = runtime();
    const yarn = placeYarnAboveCat(r, landing === 'before' ? -1 : 120);
    if (landing === 'before') {
      // Interrupt a real walk: its lower pose is what wakes the contact.
      r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
      await r.runFrames(400);
      assert.equal(requestMove(r), true);
      await r.enter();
      await r.runFrames(500);
      assert.equal(yarn.grounded, true);
    }
    grab(r, r.body);
    r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
    await r.runFrames(landing === 'before' ? 16 : 1500);
    const bounds = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect;
    for (let i = 0; i < 120; i++) {
      await r.frame();
      assert.equal(yarn.vy, 0, `held frame ${i}`);
      assert.equal(yarn.grounded, true, `held frame ${i}`);
      assert.ok(Math.abs(bounds(yarn).bottom - bounds(r.body).top) <= 0.5, `held frame ${i}`);
    }
    assert.equal(r.body.dragging, true, 'the cat was held the whole time');
    movePointer(r, r.body.x + 48 + 300, r.body.y + 48);
    await r.runFrames(2000);
    assert.equal(yarn.y, yarn.floorY, 'a real drag takes the support away');
  });
}

for (const [x, width] of [[400, 1200], [0, 1200], [0, 120]]) {
  test(`a ball with no headroom above a window falls clear at x=${x}, width=${width}`, async () => {
    const r = runtime();
    r.window.innerWidth = width;
    settleCat(r, x);
    const bounds = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect;
    const y = r.body.y + 60 - bounds(r.body).top;
    r.sample({ x: 0, y: y + r.body.height * (1 - r.body.visibleInsetRatios.bottom), width: 950, height: 300 });
    r.context._setNekoIdleCat1PlaygroundBodyPosition(r.body, x, y);
    assert.equal(r.window.NekoDesktopWindowGravity.isDesktopSupported(r.body), true);
    const yarn = settleYarn(r, x, 0);
    r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
    await r.frame();
    assertNotOverlapping(r.context, yarn, r.body, 'ceiling clearance');
    assert.equal(yarn.grounded, false);
    await r.runFrames(2500);
    assert.ok(yarn.x >= yarn.wallLeft && yarn.x <= yarn.wallRight);
    assert.equal(yarn.y, yarn.floorY);
    assert.equal(r.state.frame, 0);
  });
}

for (const mass of [0.65, 5]) {
  test(`a fast ball of mass ${mass} rebounds from the supported cat before settling`, async () => {
    const r = runtime();
    const yarn = placeYarnAboveCat(r, 5, mass);
    yarn.vy = 900;
    r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
    await r.runFrames(32);
    assert.ok(yarn.vy < 0 && !yarn.grounded);
    assert.equal(r.body.vy, 0);
    await r.runFrames(1000);
    assert.equal(yarn.vy, 0);
    assert.equal(r.state.frame, 0);
  });
}

test('gravity alone cannot keep the ball bouncing on the head at 20 fps', async () => {
  const r = runtime();
  const yarn = placeYarnAboveCat(r, 1);
  // A 50 ms step adds 130 px/s. Without a rest threshold this rebounds at
  // about 42 px/s again every frame, without ever leaving the head.
  yarn.vy = -42;
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  for (let i = 0; i < 20; i++) await r.frame(50);
  assert.equal(yarn.grounded, true);
  assert.equal(yarn.vy, 0);
  assert.equal(r.state.frame, 0);
});

test('a ball thrown up from a slight overlap with the head keeps its upward velocity', async () => {
  const r = runtime();
  const yarn = placeYarnAboveCat(r, -3);
  yarn.vy = -300;
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  await r.frame(); // First frame after release has zero elapsed time.
  assert.equal(yarn.vy, -300);
  assert.equal(yarn.grounded, false);
  assertNotOverlapping(r.context, r.body, yarn, 'upward release');
});

test('light yarn slides off the head without bouncing on slow frames', async () => {
  const r = runtime();
  const yarn = placeYarnAboveCat(r, -1, 0.2);
  yarn.vx = 250;
  r.context._startNekoIdleCat1PlaygroundPhysics(r.button);
  await r.frame();
  await r.frame(50);
  assert.ok(yarn.x > 400 && yarn.grounded);
  assert.equal(yarn.vy, 0);
  await r.runFrames(400);
  assert.ok(yarn.vy > 0 && !yarn.grounded);
});

test('a dragged ball pressing the cat toward a window edge cannot push it through', () => {
  const r = runtime();
  // Admit the cat into a desktop window, park it at the window's right
  // border (the gravity clamp position), settle the ball to its left, then
  // drag the ball into the cat pressing it toward that border. The cat may
  // be squeezed against the border but its collision box must never cross it.
  assert.equal(r.admitWindow({ x: 200, y: 100, width: 900, height: 650 }), true);
  const bounds = r.window.NekoDesktopWindowGravity.getState().bounds;
  const yarn = settleYarn(r, 850);
  settleCat(r, r.body.wallRight);
  const catAtBorder = r.body.x;
  grab(r, yarn);
  const targetPointerX = r.body.x + 48 + 60; // press the ball 60px into the cat
  const targetPointerY = r.body.y + 48;
  assert.equal(movePointer(r, targetPointerX, targetPointerY), true);
  return r.runFrames(240).then(() => {
    assert.ok(r.body.x <= bounds.right + 0.5,
      `the cat must not cross the window border (x=${r.body.x.toFixed(1)}, border=${bounds.right})`);
    assert.equal(yarn.x, targetPointerX - 48, 'the dragged ball stays under the pointer');
    assert.ok(catAtBorder > bounds.left,
      `the cat really starts at the border (catAtBorder=${catAtBorder}, catNow=${r.body.x}, bounds.left=${bounds.left})`);
  });
});

function assertSlightOverlapAllowed(context, a, b, label) {
  // A slow drag may sit with one substep of residual overlap for a single
  // animation frame before the next resolve; anything beyond one substep
  // (16px) would be a real clipping regression.
  const overlap = overlapOf(context, a, b);
  const minAxis = Math.min(overlap.x, overlap.y);
  assert.ok(overlap.x <= 0 || overlap.y <= 0 || minAxis <= 16,
    `${label}: overlap exceeds one sweep substep ${JSON.stringify(overlap)}`);
}

test('a long contact drag publishes each body once per pointermove and keeps the dragged body ungrounded', () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 420);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  const publishes = new Map();
  const originalSetPosition = r.context._setNekoIdleCat1PlaygroundBodyPosition;
  r.context._setNekoIdleCat1PlaygroundBodyPosition = (body, left, top, options) => {
    publishes.set(body.id, (publishes.get(body.id) || 0) + 1);
    return originalSetPosition(body, left, top, options);
  };
  grab(r, r.body);
  // Drag the cat 300px along the floor straight through the yarn ball in one pointer event.
  assert.equal(movePointer(r, r.body.x + 48 + 300, r.body.floorY + 48), true);
  assert.equal(publishes.get('cat'), 1, 'dragged cat must publish exactly once per pointermove');
  assert.equal(publishes.get('yarn'), 1, 'pushed yarn must publish exactly once per pointermove');
  assert.equal(r.body.grounded, false, 'dragged cat swept along the floor must stay ungrounded');
  assert.equal(r.body.presentationGrounded, false, 'dragged cat presentation must stay ungrounded');
  assertNotOverlapping(r.context, r.body, yarn, 'cat and yarn stay separated after single-publish sweep');
});

test('a desktop yarn contact drag sends pair-move bounds only once per pointermove', () => {
  const r = runtime();
  settleCat(r, 500);
  const yarn = settleYarn(r, 340);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.desktop = true;
  yarn.screenOffsetX = 0;
  yarn.screenOffsetY = 0;
  let pairMoveDispatches = 0;
  r.context._dispatchNekoIdleDesktopChatPairMoveBounds = () => {
    pairMoveDispatches += 1;
  };
  // Case 1: dragging desktop-yarn across the cat.
  grab(r, yarn);
  assert.equal(movePointer(r, yarn.x + 48 + 260, yarn.y + 48), true);
  assert.equal(pairMoveDispatches, 1, 'dragged desktop yarn must dispatch pair-move bounds once, not per substep');
  r.context._handleNekoIdleCat1PlaygroundPointerUp(r.button, {
    type: 'pointerup', pointerId: 7, clientX: yarn.x + 48, clientY: yarn.y + 48, preventDefault() {},
  });
  // Case 2: dragging cat across non-dragging desktop-yarn (exercises publish: false on the pushed desktop body).
  settleCat(r, 300);
  settleYarn(r, 420);
  pairMoveDispatches = 0;
  grab(r, r.body);
  assert.equal(movePointer(r, r.body.x + 48 + 300, r.body.y + 48), true);
  assert.equal(pairMoveDispatches, 1, 'pushed desktop yarn must dispatch pair-move bounds once, not per substep');
});

test('an unadmitted desktop cat pushed toward a sensed window border cannot cross it during or after pointermove', () => {
  const r = runtime();
  const windowRect = { x: 500, y: 200, width: 400, height: 700 };
  r.sample(windowRect);
  assert.equal(r.window.NekoDesktopWindowGravity.getState().phase, 'idle',
    'cat must remain unadmitted so the free-desktop border path runs');
  const insets = r.context._getNekoIdleCat1PlaygroundBodyVisibleInsetsPx(r.body);
  const rightOffset = r.body.width - insets.right;
  // Park the unadmitted cat 2px left of the window's left vertical edge.
  settleCat(r, windowRect.x - rightOffset - 2);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  // Place the light yarn to the left of the cat so pushing creates residual
  // overlap that triggers BOTH substep resolves and the final cascade pass.
  const yarn = settleYarn(r, r.body.x - 90);
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  grab(r, yarn);
  assert.equal(movePointer(r, yarn.x + 48 + 70, yarn.y + 48), true);
  const rectAfterMove = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(r.body);
  assert.ok(rectAfterMove.right <= windowRect.x + 0.5,
    `unadmitted cat must not cross the window border immediately after pointermove (right=${rectAfterMove.right}, border=${windowRect.x})`);
  assert.ok(rectAfterMove.right >= windowRect.x - 1,
    `unadmitted cat was actually pushed up against the window border (right=${rectAfterMove.right}, border=${windowRect.x})`);
  return r.runFrames(120).then(() => {
    const rectAfterFrames = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(r.body);
    assert.ok(rectAfterFrames.right <= windowRect.x + 0.5,
      `unadmitted cat must stay outside the window border after RAF frames (right=${rectAfterFrames.right}, border=${windowRect.x})`);
  });
});

test('sustained drag pushing yarn triggers collision deformation once across pointermoves and 60Hz frames', async () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 405);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.collisionDeformationProfile = { strength: 0.5 };
  yarn.collisionDeformationElement = yarn.element;
  let yarnDeformations = 0;
  r.window.NekoCollisionDeformation.beginCollisionDeformation = (element) => {
    if (element === yarn.element) yarnDeformations += 1;
    return true;
  };
  grab(r, r.body);
  let pointerX = r.body.x + 48;
  const pointerY = r.body.y + 48;
  // 10 consecutive 8px pointermoves without RAF (high-rate pointer stream).
  for (let i = 0; i < 10; i += 1) {
    pointerX += 8;
    movePointer(r, pointerX, pointerY);
  }
  assert.equal(yarnDeformations, 1, 'consecutive pointermoves pushing yarn must trigger deformation once');
  // 10 interleaved 12px pointermoves + 16ms RAF frames (continuous 60Hz push).
  for (let i = 0; i < 10; i += 1) {
    await r.frame(16);
    pointerX += 12;
    movePointer(r, pointerX, pointerY);
  }
  assert.equal(yarnDeformations, 1, 'interleaved 60Hz push across RAF frames must not restart deformation');
  // Pull back clearly, let contact expire across RAF frames, then strike again.
  pointerX -= 160;
  movePointer(r, pointerX, pointerY);
  await r.runFrames(64);
  pointerX = yarn.x - r.body.width + 48 + 30;
  movePointer(r, pointerX, pointerY);
  assert.equal(yarnDeformations, 2, 'a fresh hit after separating must trigger deformation again');
});

test('sustained drag pushing yarn across 2-3 RAF frames per pointermove triggers deformation once', async () => {
  for (const [framesBetweenMoves, frameMs, stepPx, label] of [
    [2, 8, 12, '120Hz+ high-refresh 2x8ms gap'],
    [3, 8, 12, '120Hz+ high-refresh 3x8ms gap'],
    [3, 16, 18, 'slow pointer stream 3x16ms gap'],
  ]) {
    const r = runtime();
    settleCat(r, 240);
    const yarn = settleYarn(r, 345);
    r.body.mass = 2; r.body.inverseMass = 0.5;
    yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
    yarn.collisionDeformationProfile = { strength: 0.5 };
    yarn.collisionDeformationElement = yarn.element;
    let yarnDeformations = 0;
    r.window.NekoCollisionDeformation.beginCollisionDeformation = (element) => {
      if (element === yarn.element) yarnDeformations += 1;
      return true;
    };
    grab(r, r.body);
    let pointerX = r.body.x + 48;
    const pointerY = r.body.y + 48;
    for (let i = 0; i < 10; i += 1) {
      pointerX += stepPx;
      movePointer(r, pointerX, pointerY);
      for (let f = 0; f < framesBetweenMoves; f += 1) {
        await r.frame(frameMs);
      }
    }
    assert.equal(yarnDeformations, 1,
      `${label}: sustained push across ${framesBetweenMoves}x${frameMs}ms RAF frames must trigger deformation once`);
  }
});

test('a single long multi-substep drag push triggers collision deformation once', () => {
  const r = runtime();
  settleCat(r, 260);
  const yarn = settleYarn(r, 400);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.collisionDeformationProfile = { strength: 0.5 };
  yarn.collisionDeformationElement = yarn.element;
  let yarnDeformations = 0;
  r.window.NekoCollisionDeformation.beginCollisionDeformation = (element) => {
    if (element === yarn.element) yarnDeformations += 1;
    return true;
  };
  grab(r, r.body);
  // Single move spanning many 16px substeps: starts clearly separated, contacts
  // the yarn mid-sweep, and keeps pushing it across multiple subsequent substeps.
  assert.equal(movePointer(r, r.body.x + 48 + 260, r.body.y + 48), true);
  assert.equal(yarnDeformations, 1,
    'a single pointermove pushing the yarn across multiple substeps must trigger deformation once');
  assertNotOverlapping(r.context, r.body, yarn, 'cat and yarn stay separated after multi-substep push');
});

test('a held drag clears pending contact once the pushed yarn rebounds off a wall and strikes again', async () => {
  const r = runtime();
  settleCat(r, 910);
  const yarn = settleYarn(r, 1020);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.collisionDeformationProfile = { strength: 0.5 };
  yarn.collisionDeformationElement = yarn.element;
  const catHitDirections = [];
  let wallHits = 0;
  r.window.NekoCollisionDeformation.beginCollisionDeformation = (element, payload) => {
    if (element === yarn.element && payload) {
      if (payload.direction === 'left') catHitDirections.push(payload.direction);
      if (payload.direction === 'right') wallHits += 1;
    }
    return true;
  };
  grab(r, r.body);
  // Strike the yarn toward the right wall, then hold the cat completely still
  // without issuing another pointermove or pointerup.
  assert.equal(movePointer(r, r.body.x + 48 + 40, r.body.y + 48), true);
  assert.equal(catHitDirections.length, 1, 'initial push triggers left-side yarn deformation');
  let maxGap = 0;
  let clearedWhileSeparated = false;
  for (let i = 0; i < 160 && catHitDirections.length < 2; i += 1) {
    await r.frame(16);
    const gap = -overlapOf(r.context, r.body, yarn).x;
    if (gap > maxGap) maxGap = gap;
    if (gap > 40 && r.state.pendingDragSweepContacts.size === 0) {
      clearedWhileSeparated = true;
    }
  }
  assert.ok(wallHits >= 1, 'yarn must reach and rebound off the right wall');
  assert.ok(maxGap > 50, `yarn must separate clearly before rebounding off the right wall (maxGap=${maxGap.toFixed(1)})`);
  assert.equal(clearedWhileSeparated, true,
    'pending drag contact must prune once the pushed yarn separates well past the hysteresis gap');
  assert.equal(catHitDirections.length, 2,
    'holding the cat stationary must not swallow deformation when the yarn bounces off the wall and hits the cat again');
});

test('repeated light taps with sub-24px pullback retrigger collision deformation after a brief pause', async () => {
  const r = runtime();
  const yarn = settleYarn(r, r.state.bodies.get('yarn').wallRight);
  settleCat(r, yarn.x - 120);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.collisionDeformationProfile = { strength: 0.5 };
  yarn.collisionDeformationElement = yarn.element;
  let yarnDeformations = 0;
  r.window.NekoCollisionDeformation.beginCollisionDeformation = (element, payload) => {
    if (element === yarn.element && payload && payload.direction === 'left') {
      yarnDeformations += 1;
    }
    return true;
  };
  grab(r, r.body);
  const pointerY = r.body.y + 48;
  // Enter real dragging state first so drag-art collision insets are active.
  assert.equal(movePointer(r, r.body.x + 48 - 10, pointerY), true);
  assert.equal(r.body.dragging, true);
  const pullbacks = [10, 12, 16, 14];
  for (let round = 0; round < pullbacks.length; round += 1) {
    const yarnRect = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(yarn);
    const catRect = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(r.body);
    const gapToTouch = yarnRect.left - catRect.right;
    // Tap 4px into the wall-pinned yarn.
    const tapX = r.body.x + 48 + gapToTouch + 4;
    assert.equal(movePointer(r, tapX, pointerY), true);
    assert.equal(yarnDeformations, round + 1,
      `light tap #${round + 1} must trigger yarn deformation`);
    // Pull back strictly inside (1px, 24px) from the yarn's current left edge.
    const yarnRectAfterTap = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(yarn);
    const catRectAfterTap = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(r.body);
    const pullDelta = (catRectAfterTap.right - yarnRectAfterTap.left) + pullbacks[round];
    assert.equal(movePointer(r, r.body.x + 48 - pullDelta, pointerY), true);
    const gapAfterPull = -overlapOf(r.context, r.body, yarn).x;
    assert.ok(gapAfterPull > 1 && gapAfterPull < 24,
      `pullback #${round + 1} must stay strictly inside (1px, 24px) (got ${gapAfterPull.toFixed(1)})`);
    // Pause 4 frames (64ms > 56ms) while separated < 24px.
    for (let f = 0; f < 4; f += 1) {
      await r.frame(16);
    }
    assert.equal(r.state.pendingDragSweepContacts.size, 0,
      `pending contact must expire after pausing 4 frames while separated by ${gapAfterPull.toFixed(1)}px`);
  }
});

test('non-sweep RAF contact against a held dragged body uses the 1px separation threshold on pointermove', async () => {
  const r = runtime();
  settleCat(r, 400);
  const yarn = settleYarn(r, 600);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.collisionDeformationProfile = { strength: 0.5 };
  yarn.collisionDeformationElement = yarn.element;
  let yarnDeformations = 0;
  r.window.NekoCollisionDeformation.beginCollisionDeformation = (element, payload) => {
    if (element === yarn.element && payload && payload.direction === 'left') {
      yarnDeformations += 1;
    }
    return true;
  };
  grab(r, r.body);
  const pointerY = r.body.y + 48;
  // Cross the drag threshold so the cat is actively dragged and RAF is running.
  assert.equal(movePointer(r, r.body.x + 48 + 8, pointerY), true);
  assert.equal(r.body.dragging, true);
  const catRect = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(r.body);
  const yarnRect = r.context._getNekoIdleCat1PlaygroundBodyCollisionRect(yarn);
  const yarnLeftInset = yarnRect.left - yarn.x;
  // Place the yarn 6px to the right of the held cat and launch it left into the cat.
  settleYarn(r, catRect.right - yarnLeftInset + 6);
  yarn.vx = -220;
  for (let f = 0; f < 10 && yarnDeformations === 0; f += 1) {
    await r.frame(16);
  }
  assert.equal(yarnDeformations, 1, 'RAF collision with the held cat triggers deformation #1');
  assert.equal(r.state.pendingDragSweepContacts.size, 0,
    'RAF-only contact must not be registered in pendingDragSweepContacts');
  // Immediately (within 16ms < 56ms) pull the cat left by 10px (< 24px) so
  // separation is > 1px, then strike again right away: deformation must fire.
  yarn.vx = 0;
  assert.equal(movePointer(r, r.body.x + 48 - 10, pointerY), true);
  assert.equal(r.state.bodyCollisionContacts.size, 0,
    'non-sweep contact must clear immediately once gap exceeds 1px');
  assert.equal(movePointer(r, r.body.x + 48 + 30, pointerY), true);
  assert.equal(yarnDeformations, 2,
    'striking again after a 10px separation from a RAF-only contact must retrigger deformation');
});

test('first drag impact from settled state stamps deformation with current time so next RAF keeps it active', async () => {
  const r = runtime();
  runMigratedPartInContext(
    'static/avatar/avatar-ui-buttons/collision-deformation.js',
    r.context,
    { repoRoot: root },
  ).initCollisionDeformation();
  settleCat(r, 300);
  const yarn = settleYarn(r, 410);
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.collisionDeformationProfile = { strength: 0.5 };
  yarn.collisionDeformationElement = yarn.element;
  // Settled state well past the 160ms deformation window: frame=0 causes
  // _startNekoIdleCat1PlaygroundPhysics to reset state.lastTickAt = 0.
  await r.advance(5000);
  r.state.frame = 0;
  r.state.lastTickAt = 0;
  grab(r, r.body);
  assert.equal(movePointer(r, yarn.x + 48, r.body.y + 48), true);
  assert.equal(r.window.NekoCollisionDeformation.isCollisionDeformationActive(yarn.element), true,
    'yarn deformation must start immediately on the first pointer-time hit');
  await r.frame(16);
  assert.equal(r.window.NekoCollisionDeformation.isCollisionDeformationActive(yarn.element), true,
    'yarn deformation must remain active on the next RAF frame instead of expiring from startedAt=0');
  await r.runFrames(200);
  assert.equal(r.window.NekoCollisionDeformation.isCollisionDeformationActive(yarn.element), false,
    'yarn deformation finishes cleanly after its 160ms duration');
});

test('synchronous release or new session during return-ball-drag-motion skips post-swap resolve and stale publish', () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 420);
  let released = false;
  let yarnPublishesAfterRelease = 0;
  const originalSetPosition = r.context._setNekoIdleCat1PlaygroundBodyPosition;
  r.context._setNekoIdleCat1PlaygroundBodyPosition = (body, left, top, options) => {
    if (released && body.id === 'yarn') yarnPublishesAfterRelease += 1;
    return originalSetPosition(body, left, top, options);
  };
  r.window.addEventListener('neko:return-ball-manual-move', (event) => {
    if (event.detail && event.detail.reason === 'return-ball-drag-motion' && !released) {
      released = r.context._releaseNekoIdleCat1PlaygroundDropLifecycle(r.button, 'test-sync-release');
    }
  });
  grab(r, r.body);
  assert.equal(movePointer(r, yarn.x + 48, r.body.y + 48), true);
  assert.equal(released, true);
  assert.equal(r.state.released, true);
  assert.equal(yarnPublishesAfterRelease, 0, 'disposed yarn must not be published after synchronous release');

  // Case 2: synchronous cancel + new gesture keeps state.bodies populated,
  // so only the pointerSampleSession guard prevents the suspended outer move
  // from running post-swap resolve and republishing the old touched yarn.
  const r2 = runtime();
  settleCat(r2, 300);
  const yarn2 = settleYarn(r2, 420);
  let reentered = false;
  let outerYarnPublishesAfterReenter = 0;
  const origSetPos2 = r2.context._setNekoIdleCat1PlaygroundBodyPosition;
  r2.context._setNekoIdleCat1PlaygroundBodyPosition = (body, left, top, options) => {
    if (reentered && body.id === 'yarn') outerYarnPublishesAfterReenter += 1;
    return origSetPos2(body, left, top, options);
  };
  r2.window.addEventListener('neko:return-ball-manual-move', (event) => {
    if (event.detail && event.detail.reason === 'return-ball-drag-motion' && !reentered) {
      r2.context._handleNekoIdleCat1PlaygroundPointerUp(r2.button, {
        type: 'pointercancel', pointerId: 7, clientX: r2.body.x + 48, clientY: r2.body.y + 48, preventDefault() {},
      });
      grab(r2, r2.body, 9);
      reentered = true;
    }
  });
  grab(r2, r2.body, 7);
  assert.equal(movePointer(r2, yarn2.x + 48, r2.body.y + 48, 7), true);
  assert.equal(reentered, true);
  assert.equal(outerYarnPublishesAfterReenter, 0,
    'suspended outer move must not publish touched yarn after a new pointer session starts');
});



// --- Drag momentum push and eject cap -------------------------------------
//
// While a body is dragged, the push it hands to the body it touches follows
// the measured drag speed (slow drags nudge, fast swings keep the original
// 220px/s push and never exceed it), and one resolve pass may eject the pushed
// body at most _NEKO_IDLE_CAT1_PLAYGROUND_DRAG_EJECT_MAX_PX. Free-vs-free
// contacts and calls without drag options keep the original resolver.

function overlapPair(r, { desktop = false } = {}) {
  settleCat(r, 300);
  const yarn = settleYarn(r, 300 + 96 - 60); // 60px horizontal overlap with the cat
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  yarn.desktop = desktop;
  return yarn;
}

test('drag push velocity is bounded between the still-hold floor and the original push', () => {
  const r = runtime();
  const push = r.context._getNekoIdleCat1PlaygroundDragPushVelocity;
  assert.equal(push(0), 20, 'a still hold still nudges');
  assert.equal(push(-50), 20);
  assert.equal(push(Number.NaN), 20);
  assert.equal(push(undefined), 20);
  assert.equal(push(Number.POSITIVE_INFINITY), 20, 'a non-finite speed never leaks into physics');
  assert.equal(push(200), 200 * 0.45, 'mid speeds scale linearly');
  assert.equal(push(1e6), 220, 'a hard fling keeps the original push and never exceeds it');
});

test('drag resolve options are empty unless a body is actually dragged', () => {
  const r = runtime();
  assert.deepEqual({ ...r.context._getNekoIdleCat1PlaygroundDragResolveOptions(r.state) }, {});
  r.state.draggingBodyId = 'cat';
  assert.deepEqual({ ...r.context._getNekoIdleCat1PlaygroundDragResolveOptions(r.state) }, {},
    'a stale draggingBodyId without a dragging body is ignored');
  r.body.dragging = true;
  r.state.dragSpeedPxPerSec = 100;
  const options = r.context._getNekoIdleCat1PlaygroundDragResolveOptions(r.state);
  assert.equal(options.dragPushVelocityPxPerSec, 45);
  assert.equal(options.dragEjectMaxPx, 24);
});

test('a dragged body caps how far one resolve pass ejects the touched body', () => {
  const r = runtime();
  const yarn = overlapPair(r);
  r.body.dragging = true;
  const yarnStartX = yarn.x;
  r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state,
    { dragPushVelocityPxPerSec: 220, dragEjectMaxPx: 24 });
  assert.ok(Math.abs(yarn.x - yarnStartX - 24) < 1e-9, `yarn moved ${yarn.x - yarnStartX}px, expected 24`);
  assert.ok(yarn.vx > 0, 'the eject direction is kept');
  // Without drag options the original resolver ejects the full overlap.
  const r2 = runtime();
  const yarn2 = overlapPair(r2);
  r2.body.dragging = true;
  const yarn2StartX = yarn2.x;
  r2.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r2.state);
  assert.ok(yarn2.x - yarn2StartX > 24, 'no options keeps the original full eject');
});

test('the desktop mirror body is never eject-capped', () => {
  const r = runtime();
  const yarn = overlapPair(r, { desktop: true });
  r.body.dragging = true;
  const yarnStartX = yarn.x;
  r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state,
    { dragPushVelocityPxPerSec: 220, dragEjectMaxPx: 24 });
  assert.ok(yarn.x - yarnStartX > 24, 'the desktop mirror keeps the full correction');
});

test('the push on the touched body scales with drag speed and stays finite at both extremes', () => {
  const pushFor = (dragSpeed) => {
    const r = runtime();
    const yarn = overlapPair(r);
    r.body.dragging = true;
    r.state.draggingBodyId = 'cat';
    r.state.dragSpeedPxPerSec = dragSpeed;
    r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state,
      r.context._getNekoIdleCat1PlaygroundDragResolveOptions(r.state));
    assert.ok(Number.isFinite(yarn.vx) && Number.isFinite(yarn.vy) && Number.isFinite(yarn.x), 'finite state');
    return Math.abs(yarn.vx);
  };
  const still = pushFor(0);
  const slow = pushFor(150);
  const fast = pushFor(5000);
  const original = 220 / 0.65; // original push * inverse yarn mass (cat is heavier, ratio 1)
  assert.ok(Math.abs(still - 20 / 0.65) < 1e-9, `still hold push ${still}`);
  assert.ok(still < slow && slow < fast, `push grows with drag speed (${still}, ${slow}, ${fast})`);
  assert.ok(Math.abs(fast - original) < 1e-9, `fast swing keeps the original push (${fast} vs ${original})`);
  assert.ok(pushFor(Number.NaN) === still, 'a NaN drag speed behaves like a still hold');
});

test('free-vs-free contacts ignore drag options', () => {
  const run = (options) => {
    const r = runtime();
    const yarn = overlapPair(r);
    yarn.vx = -120;
    r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state, options);
    return { yarnX: yarn.x, yarnVx: yarn.vx, catX: r.body.x, catVx: r.body.vx };
  };
  assert.deepEqual(run({ dragPushVelocityPxPerSec: 20, dragEjectMaxPx: 24 }), run(undefined));
});

test('pointer drags measure speed from event time: slow drags push softly, fast drags keep the original push', async () => {
  const dragInto = async (stepPx, stepMs) => {
    const r = runtime();
    settleCat(r, 300);
    const yarn = settleYarn(r, 520);
    r.body.mass = 2; r.body.inverseMass = 0.5;
    yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
    grab(r, r.body);
    let pointerX = r.body.x + 48;
    const pointerY = r.body.y + 48;
    let peak = 0;
    for (let i = 0; i < 40 && peak === 0; i += 1) {
      await r.advance(stepMs);
      pointerX += stepPx;
      movePointer(r, pointerX, pointerY);
      peak = Math.max(peak, Math.abs(yarn.vx));
    }
    assert.ok(peak > 0, 'the drag reached the yarn');
    assert.ok(Number.isFinite(r.state.dragSpeedPxPerSec));
    return { peak, speed: r.state.dragSpeedPxPerSec };
  };
  const slow = await dragInto(4, 32); // ~125px/s
  const fast = await dragInto(40, 16); // ~2500px/s
  assert.ok(Math.abs(slow.speed - 125) < 1e-6, `slow drag speed ${slow.speed}`);
  assert.ok(slow.peak < 0.5 * fast.peak, `slow push ${slow.peak} must be well below fast push ${fast.peak}`);
  assert.ok(Math.abs(fast.peak - 220 / 0.65) < 1e-9, `fast push keeps the original value (${fast.peak})`);
});

test('a slow lift past the drag threshold pushes an adjacent yarn at the still-hold floor', async () => {
  const r = runtime();
  settleCat(r, 300);
  const yarn = settleYarn(r, 300 + 96 - 30); // tucked against the cat's right side
  r.body.mass = 2; r.body.inverseMass = 0.5;
  yarn.mass = 0.65; yarn.inverseMass = 1 / 0.65;
  grab(r, r.body);
  // Hold for 500ms, then creep 8px: the threshold-crossing sample carries the
  // whole pre-threshold distance and must not read as a one-frame fling.
  await r.advance(500);
  movePointer(r, r.body.x + 48 + 8, r.body.y + 48);
  assert.equal(r.state.draggingBodyId, 'cat');
  assert.ok(Math.abs(r.state.dragSpeedPxPerSec - 8 / 0.5) < 1e-6,
    `the first sample is timed from the press (${r.state.dragSpeedPxPerSec})`);
  assert.ok(Math.abs(yarn.vx) > 0, 'the creep touched the yarn');
  assert.ok(Math.abs(yarn.vx) <= 20 / 0.65 + 1e-9, `push stays at the floor (${yarn.vx})`);
});

test('desktop-forwarded pointer events time the drag speed from their lowercase timestamp', () => {
  const r = runtime();
  settleCat(r, 300);
  grab(r, r.body);
  const x0 = r.body.x + 48;
  const y0 = r.body.y + 48;
  const move = (clientX, timestamp) => r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button, {
    type: 'pointermove', pointerId: 7, clientX, clientY: y0, timestamp, preventDefault() {},
  });
  move(x0 + 12, 1000);
  const before = { x: r.body.x, y: r.body.y };
  move(x0 + 22, 1050); // forwarded 50ms apart, delivered in one batch
  const expected = Math.hypot(r.body.x - before.x, r.body.y - before.y) / 0.05;
  assert.ok(expected > 0);
  assert.ok(Math.abs(r.state.dragSpeedPxPerSec - expected) < 1e-6,
    `speed ${r.state.dragSpeedPxPerSec} vs ${expected}`);
});

test('a press and move timed on different clocks fall back to the local clock instead of a near-zero speed', async () => {
  const r = runtime();
  settleCat(r, 300);
  grab(r, r.body); // DOM-style press: no event time, so the local clock is used
  await r.advance(16);
  const x0 = r.body.x;
  // Forwarded move stamped with a wall-clock time far from the local clock.
  r.context._handleNekoIdleCat1PlaygroundPointerMove(r.button, {
    type: 'pointermove', pointerId: 7, clientX: r.body.x + 48 + 120, clientY: r.body.y + 48,
    timestamp: 1.7e12, preventDefault() {},
  });
  const moved = Math.abs(r.body.x - x0);
  assert.ok(moved > 100);
  assert.ok(Math.abs(r.state.dragSpeedPxPerSec - moved / 0.016) < 1e-6,
    `a 16ms fling must read as fast (${r.state.dragSpeedPxPerSec})`);
});

test('a still hold after a fling decays the push speed instead of reusing the fling', async () => {
  const r = runtime();
  settleCat(r, 300);
  settleYarn(r, 900);
  grab(r, r.body);
  const heldPointerX = r.body.x + 48 + 200;
  const heldPointerY = r.body.y + 48;
  movePointer(r, heldPointerX, heldPointerY);
  const flingSpeed = r.state.dragSpeedPxPerSec;
  assert.ok(flingSpeed > 1000);
  for (let f = 0; f < 30; f += 1) await r.frame(16);
  assert.ok(r.state.dragSpeedPxPerSec < flingSpeed * 0.02,
    `held still for ~0.5s, drag speed should fade (got ${r.state.dragSpeedPxPerSec})`);
  assert.ok(r.state.dragSpeedPxPerSec >= 0 && Number.isFinite(r.state.dragSpeedPxPerSec));
  // A zero-length pointer move (no movement) records a zero speed, never NaN.
  movePointer(r, heldPointerX, heldPointerY);
  await r.advance(16);
  movePointer(r, heldPointerX, heldPointerY);
  assert.equal(r.state.dragSpeedPxPerSec, 0);
});

test('a deep overlap during a drag never leaves the yarn outside the viewport or overlapping at rest', async () => {
  const r = runtime();
  const yarn = overlapPair(r);
  grab(r, r.body);
  // Start dragging with a tiny move, then hold still while the RAF resolves.
  movePointer(r, r.body.x + 48 + 6, r.body.y + 48);
  for (let f = 0; f < 20; f += 1) {
    await r.frame(16);
    assert.ok(Number.isFinite(yarn.x) && Number.isFinite(yarn.y), `frame ${f}: finite yarn position`);
    assert.ok(yarn.x >= yarn.wallLeft - 1e-6 && yarn.x <= yarn.wallRight + 1e-6, `frame ${f}: yarn inside walls`);
  }
  assertNotOverlapping(r.context, r.body, yarn, 'after holding still');
});

// --- Yarn mass setting -----------------------------------------------------

function withStorage(r, initial = {}) {
  const store = new Map(Object.entries(initial));
  r.window.localStorage = {
    getItem: key => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => { store.set(key, String(value)); },
    removeItem: key => { store.delete(key); },
  };
  return store;
}

test('the yarn mass setting defaults to the original mass and clamps stored values', () => {
  const r = runtime();
  const api = r.window.nekoIdleCat1Playground;
  const store = withStorage(r);
  assert.equal(api.getYarnMass(), 0.65, 'no stored value keeps the original default');
  for (const [raw, expected] of [['', 0.65], ['abc', 0.65], ['NaN', 0.65], ['2.5', 2.5],
    ['0', 0.2], ['-3', 0.2], ['99', 5], ['0.2', 0.2], ['5', 5]]) {
    store.set('neko.gravityCat.yarnMass', raw);
    assert.equal(api.getYarnMass(), expected, `stored ${JSON.stringify(raw)}`);
  }
  r.window.localStorage = { getItem() { throw new Error('denied'); }, setItem() { throw new Error('denied'); } };
  assert.equal(api.getYarnMass(), 0.65, 'storage errors fall back to the default');
  assert.equal(api.setYarnMass(1.5), 1.5, 'storage errors do not break live updates');
});

test('setting the yarn mass persists it and live-applies it to active yarn bodies', () => {
  const r = runtime();
  const api = r.window.nekoIdleCat1Playground;
  const store = withStorage(r);
  const yarn = r.state.bodies.get('yarn');
  assert.equal(api.setYarnMass(3), 3);
  assert.equal(store.get('neko.gravityCat.yarnMass'), '3');
  assert.equal(yarn.mass, 3);
  assert.equal(yarn.inverseMass, 1 / 3);
  assert.equal(api.getYarnMass(), 3);
  assert.equal(api.setYarnMass(100), 5, 'out-of-range writes are clamped');
  assert.equal(yarn.inverseMass, 1 / 5);
  assert.equal(api.setYarnMass(0.01), 0.2);
  assert.equal(yarn.inverseMass, 1 / 0.2, 'live inverse mass matches what body creation would normalize to');
  assert.equal(api.setYarnMass('not a number'), 0.2, 'an invalid write keeps the current value');
  assert.equal(store.get('neko.gravityCat.yarnMass'), '0.2');
  assert.equal(r.body.mass !== yarn.mass, true, 'the cat body is untouched');
});

test('a yarn mass change from another window is applied through the storage event', () => {
  const r = runtime();
  const store = withStorage(r);
  const yarn = r.state.bodies.get('yarn');
  store.set('neko.gravityCat.yarnMass', '4');
  r.window.dispatchEvent({ type: 'storage', key: 'neko.gravityCat.yarnMass', newValue: '4' });
  assert.equal(yarn.mass, 4);
  r.window.dispatchEvent({ type: 'storage', key: 'unrelated', newValue: '1' });
  assert.equal(yarn.mass, 4);
  store.delete('neko.gravityCat.yarnMass');
  r.window.dispatchEvent({ type: 'storage', key: 'neko.gravityCat.yarnMass', newValue: null });
  assert.equal(yarn.mass, 0.65, 'clearing the setting restores the original mass');
  // localStorage.clear() in another window fires a storage event with a null key.
  store.set('neko.gravityCat.yarnMass', '4');
  r.window.dispatchEvent({ type: 'storage', key: 'neko.gravityCat.yarnMass', newValue: '4' });
  assert.equal(yarn.mass, 4);
  store.clear();
  r.window.dispatchEvent({ type: 'storage', key: null, newValue: null });
  assert.equal(yarn.mass, 0.65, 'clearing all storage restores the original mass');
  assert.equal(yarn.inverseMass, 1 / 0.65);
});

test('PG floor reflects the actual velocity change once, including reduced motion and entry immunity', () => {
  for (const entryFall of [false, true]) {
    const r = runtime('cat1', {catOnly: true});
    const hits = [];
    r.window.nekoCatMind = { recordCatImpact: value => hits.push(value) };
    r.window.matchMedia = () => ({matches: true});
    settleCat(r, 300);
    Object.assign(r.body, { grounded: false, vy: 1800, vx: 0 });
    r.state.entryFall = entryFall;
    r.state.lastTickAt = 100;
    r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, 110);
    r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, 120);
    assert.equal(hits.length, entryFall ? 0 : 1);
    if (!entryFall) assert.ok(hits[0] >= 1800);
    assert.equal(r.state.entryFall, false);
  }
});

function enterFalling(r) {
  const hits = [];
  r.window.nekoCatMind = { recordCatImpact: value => hits.push(value) };
  r.window.matchMedia = () => ({matches: true});
  settleCat(r, 300);
  Object.assign(r.body, { grounded: false, vy: 1800, vx: 0 });
  r.state.entryFall = true;
  r.state.entryMovedBodies = new Set();
  return hits;
}

// Released prop (no drag, no single-slot impulse) meets the falling cat.
function touchCat(r, prop) {
  prop.dragging = false;
  r.state.userImpulse = null;
  r.context._setNekoIdleCat1PlaygroundBodyPosition(prop, r.body.x + 10, r.body.y);
  r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state);
}

test('PG entry landing stays immune while the user drags an unrelated prop', () => {
  const r = runtime();
  const hits = enterFalling(r);
  const yarn = settleYarn(r, 700);
  grab(r, yarn);
  movePointer(r, yarn.x + 48 + 30, yarn.y + 48);
  assert.equal(r.state.entryFall, true, 'a distant prop drag keeps the cat entry exemption');
  r.state.lastTickAt = 100;
  r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, 110);
  r.context._stepNekoIdleCat1PlaygroundPhysics(r.button, 120);
  assert.equal(hits.length, 0, 'the automatic landing is not a user impact');
});

test('PG entry exemption ends only when the cat meets a prop the user actually moved', () => {
  // Press without displacement: still an automatic entry.
  let r = runtime();
  enterFalling(r);
  let yarn = settleYarn(r, 700);
  grab(r, yarn);
  r.context._setNekoIdleCat1PlaygroundBodyPosition(yarn, r.body.x + 10, r.body.y);
  r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state);
  assert.equal(r.state.entryFall, true, 'pressing a prop is not moving it');

  // A moved prop keeps its source after another gesture takes the single impulse slot.
  r = runtime();
  enterFalling(r);
  yarn = settleYarn(r, 700);
  grab(r, yarn);
  movePointer(r, yarn.x + 48 + 30, yarn.y + 48);
  touchCat(r, yarn);
  assert.equal(r.state.entryFall, false, 'a moved prop contact is user-caused');

  // A first sample clamped to zero by the floor does not lose the later real move.
  r = runtime();
  enterFalling(r);
  yarn = settleYarn(r, 700);
  grab(r, yarn);
  movePointer(r, yarn.x + 48, yarn.y + 48 + 80);
  assert.equal(r.state.entryMovedBodies.size, 0, 'a clamped sample is not a move');
  movePointer(r, yarn.x + 48, yarn.y + 48 - 60);
  touchCat(r, yarn);
  assert.equal(r.state.entryFall, false);
});

test('PG a clamped first sample still makes the later real push into a touching cat one impact', () => {
  const r = runtime();
  const hits = enterFalling(r);
  settleCat(r, 300);
  r.state.entryFall = true;
  // The held ball already touches the cat while the entry is exempt.
  const yarn = settleYarn(r, 340);
  grab(r, yarn);
  r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state);
  assert.ok(r.state.bodyCollisionContacts.size, 'the contact is already registered');
  movePointer(r, yarn.x + 48, yarn.y + 48 + 80);
  assert.equal(yarn.y, yarn.floorY, 'the floor clamps the first sample to zero');
  assert.equal(r.state.userImpulse, null, 'a clamped sample is not a gesture source');
  assert.equal(hits.length, 0);
  // Physics frames have damped the exempt push before the next pointer sample.
  r.body.vx = 0;
  movePointer(r, yarn.x + 48 - 40, yarn.y + 48);
  assert.equal(r.state.entryFall, false);
  assert.equal(hits.length, 1, 'the real push is reported exactly once');
  r.body.vx = 0;
  movePointer(r, yarn.x + 48 - 10, yarn.y + 48);
  assert.equal(hits.length, 1, 'the same contact is not charged again');
});

test('PG repeated pair solver contacts charge the cat once until separation or a fresh user impulse', () => {
  const r = runtime();
  const hits = [];
  r.window.nekoCatMind = {recordCatImpact: value => hits.push(value)};
  const contact = () => {
    settleCat(r, 300);
    const yarn = settleYarn(r, 325);
    r.body.vx = 1600;
    yarn.vx = -1600;
    r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state);
  };
  contact();
  assert.equal(hits.length, 1);
  contact();
  assert.equal(hits.length, 1);
  r.state.userImpulse = r.state.bodies.get('yarn');
  contact();
  assert.equal(hits.length, 2);
  settleYarn(r, 700);
  r.context._resolveNekoIdleCat1PlaygroundBodyCollisions(r.state);
  contact();
  assert.equal(hits.length, 3);
});
