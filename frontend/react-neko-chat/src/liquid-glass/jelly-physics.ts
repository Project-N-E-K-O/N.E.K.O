/**
 * Jelly physics — ported verbatim from the Lens design system
 * (design-systems/lens/lab/design-system/internal/jelly-physics.js, MIT-style
 * demo source). A bounded-timestep damped spring; the target may change at
 * any time. `jellyMatrix` stretches along the motion axis and compresses
 * across it, preserving area apart from lift.
 */

export const clamp = (value: number, min: number, max: number): number =>
  Math.max(min, Math.min(max, value));

export class Spring {
  value: number;
  velocity = 0;
  target: number;

  constructor(value = 0) {
    this.value = value;
    this.target = value;
  }

  step(dt: number, stiffness = 220, damping = 20): number {
    let remaining = Math.min(Math.max(dt, 0), 0.08);
    while (remaining > 0) {
      const h = Math.min(remaining, 1 / 180);
      this.velocity += ((this.target - this.value) * stiffness - this.velocity * damping) * h;
      this.value += this.velocity * h;
      remaining -= h;
    }
    if (Math.abs(this.velocity) < 0.025 && Math.abs(this.target - this.value) < 0.005) {
      this.value = this.target;
      this.velocity = 0;
    }
    return this.value;
  }

  snap(value: number = this.target): void {
    this.value = this.target = value;
    this.velocity = 0;
  }

  get moving(): boolean {
    return Math.abs(this.velocity) > 0.025 || Math.abs(this.target - this.value) > 0.005;
  }
}

/** Stretch along motion, compress across it, preserving area apart from lift. */
export function jellyMatrix(stretch: number, angle: number, lift = 1): [number, number, number, number] {
  const along = 1 + clamp(stretch, -0.2, 0.34);
  const across = 1 / along;
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  return [
    (along * c * c + across * s * s) * lift,
    (along - across) * c * s * lift,
    (along - across) * c * s * lift,
    (along * s * s + across * c * c) * lift,
  ];
}

export function boundDrag(
  x: number,
  y: number,
  box: { left: number; top: number; right: number; bottom: number },
  viewport: { width: number; height: number },
  padding = 16,
): { x: number; y: number } {
  return {
    x: clamp(x, padding - box.left, viewport.width - padding - box.right),
    y: clamp(y, padding - box.top, viewport.height - padding - box.bottom),
  };
}
