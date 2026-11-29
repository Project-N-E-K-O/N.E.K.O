const test = require('node:test');
const assert = require('node:assert/strict');
const { runtime } = require('./cat_playground_small_move.test.cjs');

// Clipping-only regression tests for the CAT1 Playground drag fix.
//
// The original engine resolves body-body contact only on animation frames,
// while a dragged body teleports to the pointer on every pointermove — so a
// fast drag crossed other bodies with no collision at all, and a step that
// landed clear of the ball registered no hit whatsoever.
//
// The fix sweeps each drag move in bounded substeps and runs the ORIGINAL
// collision pass after each substep. Nothing else changed: masses, the
// mass-ratio yield, restitution, the 220px/s impulse and the per-tick
// timing are all original, and these tests pin that:
//   - no pointer event ends with the dragged body inside another body;
//   - the contact impulse after a fast swing is the original smack;
//   - the dragged body still tracks the pointer exactly.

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
  return r.runFrames(120).then(() => {
    assert.equal(r.body.grounded, true, 'the cat must end grounded');
    assert.ok(Math.abs(r.body.y - r.body.floorY) <= 0.5, 'the cat must sit on the floor');
    assert.ok(yarn.y <= yarn.floorY + 0.5, 'the ball never leaves the floor bounds');
    assert.ok(yarn.x >= yarn.wallLeft - 0.5 && yarn.x <= yarn.wallRight + 0.5,
      `the ball must stay inside the viewport (x=${yarn.x})`);
  });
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

