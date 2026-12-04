import { describe, expect, it } from 'vitest';
import { Spring, jellyMatrix } from './jelly-physics';

describe('Spring', () => {
  it('settles exactly on its target', () => {
    const spring = new Spring(0);
    spring.target = 5;
    for (let i = 0; i < 600; i += 1) spring.step(1 / 60, 260, 17);
    expect(spring.value).toBe(5);
    expect(spring.moving).toBe(false);
  });

  it('never explodes with large dt (bounded substeps)', () => {
    const spring = new Spring(0);
    spring.target = 1;
    spring.step(5, 220, 20);
    expect(Number.isFinite(spring.value)).toBe(true);
    expect(Math.abs(spring.value)).toBeLessThanOrEqual(1.001);
  });

  it('snap freezes position and velocity', () => {
    const spring = new Spring(0);
    spring.target = 3;
    spring.step(0.016, 260, 17);
    spring.snap();
    expect(spring.value).toBe(3);
    expect(spring.velocity).toBe(0);
  });
});

describe('jellyMatrix', () => {
  it('is identity at rest', () => {
    expect(jellyMatrix(0, 0)).toEqual([1, 0, 0, 1]);
  });

  it('stretches along motion and compresses across it (area preserved)', () => {
    const [a, , , d] = jellyMatrix(0.2, 0);
    expect(a).toBeGreaterThan(1);
    expect(d).toBeLessThan(1);
    expect(a * d).toBeCloseTo(1, 5);
  });

  it('clamps stretch into the Lens range', () => {
    const [a] = jellyMatrix(-10, 0);
    expect(a).toBeCloseTo(0.8, 5);
  });
});
