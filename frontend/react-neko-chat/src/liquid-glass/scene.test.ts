import { afterEach, describe, expect, it, vi } from 'vitest';
import { parseColor, parseGradient, paletteFromTheme, readGlassSceneTheme, toCssColor } from './scene';

function stubComputedStyle(vars: Record<string, string>, dark: boolean) {
  const getComputedStyle = vi.fn(() => ({
    getPropertyValue: (name: string) => vars[name] ?? '',
  }));
  vi.stubGlobal('getComputedStyle', getComputedStyle);
  const root = document.createElement('html');
  if (dark) root.dataset.theme = 'dark';
  vi.spyOn(document, 'documentElement', 'get').mockReturnValue(root);
  return root;
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('parseGradient', () => {
  it('parses the theme package gradient format', () => {
    const parsed = parseGradient('linear-gradient(165deg, rgba(181,216,255,0.32) 0%, rgba(255,214,182,0.26) 100%)');
    expect(parsed).not.toBeNull();
    expect(parsed!.angle).toBe(165);
    expect(parsed!.stops).toHaveLength(2);
    expect(parsed!.stops[0].color).toBe('rgba(181,216,255,0.32)');
    expect(parsed!.stops[0].position).toBe(0);
    expect(parsed!.stops[1].position).toBe(1);
  });

  it('parses multi-stop gradients with internal commas', () => {
    const parsed = parseGradient('linear-gradient(90deg, rgb(1, 2, 3) 0%, #fff 25%, rgba(0,0,0,0.5) 100%)');
    expect(parsed!.stops).toHaveLength(3);
    expect(parsed!.stops[1].color).toBe('#fff');
    expect(parsed!.stops[1].position).toBe(0.25);
  });

  it('rejects non-linear or empty values', () => {
    expect(parseGradient('none')).toBeNull();
    expect(parseGradient('radial-gradient(circle, red, blue)')).toBeNull();
    expect(parseGradient('')).toBeNull();
  });
});

describe('parseColor', () => {
  it('reads hex, short hex, rgba and percent alpha', () => {
    expect(parseColor('#2875ed')).toEqual({ r: 40, g: 117, b: 237, a: 1 });
    expect(parseColor('#abc')).toEqual({ r: 170, g: 187, b: 204, a: 1 });
    expect(parseColor('rgba(35, 62, 89, 0.55)')).toEqual({ r: 35, g: 62, b: 89, a: 0.55 });
    expect(parseColor('rgb(1 2 3 / 50%)')).toEqual({ r: 1, g: 2, b: 3, a: 0.5 });
  });

  it('round-trips through toCssColor', () => {
    const color = parseColor('#2875ed')!;
    expect(toCssColor(color)).toBe('rgba(40,117,237,1)');
  });
});

describe('readGlassSceneTheme', () => {
  it('maps the liquid-glass-lens theme package vars onto the scene theme', () => {
    stubComputedStyle({
      '--nts-chat-bg': '#f7f8fa',
      '--nts-chat-gradient': 'linear-gradient(165deg, rgba(181,216,255,0.32) 0%, rgba(255,214,182,0.26) 100%)',
      '--nts-glass-thickness': '0.85',
      '--nts-glass-dispersion': '0.65',
    }, false);
    const theme = readGlassSceneTheme();
    expect(theme.dark).toBe(false);
    expect(theme.background).toBe('#f7f8fa');
    expect(theme.refraction).toBe(0.85);
    expect(theme.dispersion).toBe(0.65);
    expect(theme.image).toBeNull();
  });

  it('detects dark mode and falls back when vars are missing', () => {
    stubComputedStyle({}, true);
    const theme = readGlassSceneTheme();
    expect(theme.dark).toBe(true);
    expect(theme.gradient.stops).toHaveLength(2);
    expect(theme.refraction).toBeGreaterThan(0);
  });

  it('extracts background image urls', () => {
    stubComputedStyle({ '--nts-chat-bg-image': 'url("/api/theme-packages/image/abc123/waves.png")' }, false);
    expect(readGlassSceneTheme().image).toBe('/api/theme-packages/image/abc123/waves.png');
  });
});

describe('paletteFromTheme', () => {
  it('derives six paintable colors from the theme gradient', () => {
    const theme = {
      dark: false,
      background: '#f7f8fa',
      gradient: {
        angle: 165,
        stops: [
          { color: 'rgba(181,216,255,0.32)', position: 0 },
          { color: 'rgba(255,214,182,0.26)', position: 1 },
        ],
      },
      image: null,
      refraction: 0.85,
      dispersion: 0.65,
      blur: 0.24,
    };
    const palette = paletteFromTheme(theme);
    expect(palette).toHaveLength(6);
    for (const color of palette) expect(parseColor(color)).not.toBeNull();
  });
});
