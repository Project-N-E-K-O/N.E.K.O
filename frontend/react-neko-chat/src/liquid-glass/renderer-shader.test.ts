import { describe, expect, it } from 'vitest';
import rendererSource from './renderer.ts?raw';

describe('Lens shader parity contract', () => {
  it('keeps the Lens bevel and optical thickness formulas', () => {
    expect(rendererSource).toContain('min(min(b.x,b.y)*.48,19.*uScale)');
    expect(rendererSource).toContain('(18.+uRefraction*57.)*uScale');
    expect(rendererSource).not.toContain('uThickness');
  });

  it('does not reintroduce adaptive tint or the extra concentric rim', () => {
    expect(rendererSource).not.toContain('adaptive');
    expect(rendererSource).not.toContain('rimX');
    expect(rendererSource).not.toContain('uRimColor');
    expect(rendererSource).toContain('c = mix(c,tint,clamp(uTint+uBlur*.12+uCompare*.11+uDark*.10,0.,.95));');
  });
});
