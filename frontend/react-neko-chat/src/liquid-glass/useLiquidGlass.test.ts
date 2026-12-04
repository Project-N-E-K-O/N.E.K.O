import { beforeEach, describe, expect, it } from 'vitest';
import { LIQUID_GLASS_CHANNEL, LIQUID_GLASS_STORAGE_KEY, readLiquidGlassEnabled } from './useLiquidGlass';

describe('readLiquidGlassEnabled', () => {
  beforeEach(() => {
    window.localStorage.removeItem(LIQUID_GLASS_STORAGE_KEY);
  });

  it('defaults to enabled', () => {
    expect(readLiquidGlassEnabled()).toBe(true);
  });

  it('honors the explicit opt-out written by the settings switch', () => {
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '0');
    expect(readLiquidGlassEnabled()).toBe(false);
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, '1');
    expect(readLiquidGlassEnabled()).toBe(true);
  });

  it('treats a corrupted value as enabled', () => {
    window.localStorage.setItem(LIQUID_GLASS_STORAGE_KEY, 'garbage');
    expect(readLiquidGlassEnabled()).toBe(true);
  });
});

describe('liquid glass channel contract', () => {
  it('uses the channel name the settings page posts to', () => {
    expect(LIQUID_GLASS_CHANNEL).toBe('neko:liquid-glass');
    expect(LIQUID_GLASS_STORAGE_KEY).toBe('neko.liquidGlass.webgl');
  });
});
