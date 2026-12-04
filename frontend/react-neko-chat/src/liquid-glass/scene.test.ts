import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  glassMaterialFromTheme,
  paintThemeScene,
  parseColor,
  parseGradient,
  paletteFromTheme,
  readGlassSceneTheme,
  toCssColor,
  type GlassSceneTheme,
} from './scene';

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

function sceneTheme(overrides: Partial<GlassSceneTheme> = {}): GlassSceneTheme {
  return {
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
    imageFit: 'cover',
    imagePosition: 'center',
    imageRepeat: 'no-repeat',
    imageBrightness: 1,
    refraction: 0.9,
    dispersion: 0.65,
    blur: 0.24,
    tint: [0.97, 0.985, 1],
    highlight: [1, 1, 1],
    emission: [0.32, 0.73, 0.51],
    ...overrides,
  };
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

  it('defaults an omitted angle to 180deg and distributes omitted stop positions', () => {
    const parsed = parseGradient('linear-gradient(#123456, hsl(210, 40%, 50%), rgba(1, 2, 3, 0.5))');
    expect(parsed).toEqual({
      angle: 180,
      stops: [
        { color: '#123456', position: 0 },
        { color: 'hsl(210, 40%, 50%)', position: 0.5 },
        { color: 'rgba(1, 2, 3, 0.5)', position: 1 },
      ],
    });
  });

  it('distributes omitted positions between their nearest fixed stops', () => {
    const parsed = parseGradient('linear-gradient(red, green 20%, blue, white 80%, black)');
    expect(parsed!.stops.map(stop => stop.position)).toEqual([0, 0.2, 0.5, 0.8, 1]);
  });

  it('fixes up explicitly decreasing stop positions like CSS', () => {
    const parsed = parseGradient('linear-gradient(red 0%, green 80%, blue 20%, white 100%)');
    expect(parsed!.stops.map(stop => stop.position)).toEqual([0, 0.8, 0.8, 1]);
  });

  it('rejects non-linear, empty and out-of-range stop counts', () => {
    expect(parseGradient('none')).toBeNull();
    expect(parseGradient('radial-gradient(circle, red, blue)')).toBeNull();
    expect(parseGradient('')).toBeNull();
    expect(parseGradient('linear-gradient(#fff)')).toBeNull();
    expect(parseGradient('linear-gradient(#fff, #000, #111, #222, #333, #444, #555, #666, #777)')).toBeNull();
  });
});

describe('parseColor', () => {
  it('reads hex, short hex, rgba and percent alpha', () => {
    expect(parseColor('#2875ed')).toEqual({ r: 40, g: 117, b: 237, a: 1 });
    expect(parseColor('#abc')).toEqual({ r: 170, g: 187, b: 204, a: 1 });
    expect(parseColor('rgba(35, 62, 89, 0.55)')).toEqual({ r: 35, g: 62, b: 89, a: 0.55 });
    expect(parseColor('rgb(1 2 3 / 50%)')).toEqual({ r: 1, g: 2, b: 3, a: 0.5 });
  });

  it('reads four-digit hex, transparent, hsl and hsla forms emitted by the backend', () => {
    expect(parseColor('#f008')).toEqual({ r: 255, g: 0, b: 0, a: 8 / 15 });
    expect(parseColor('transparent')).toEqual({ r: 0, g: 0, b: 0, a: 0 });
    expect(parseColor('hsl(120, 100%, 50%)')).toEqual({ r: 0, g: 255, b: 0, a: 1 });
    const hsla = parseColor('hsla(240, 100%, 50%, 0.25)')!;
    expect(hsla.r).toBeCloseTo(0);
    expect(hsla.g).toBeCloseTo(0);
    expect(hsla.b).toBeCloseTo(255);
    expect(hsla.a).toBe(0.25);
  });

  it('round-trips through toCssColor', () => {
    const color = parseColor('#2875ed')!;
    expect(toCssColor(color)).toBe('rgba(40,117,237,1)');
  });
});

describe('readGlassSceneTheme', () => {
  it('maps non-default package vars onto material and image-layout fields', () => {
    stubComputedStyle({
      '--nts-chat-bg': '#101820',
      '--nts-chat-gradient': 'linear-gradient(42deg, #123456 5%, hsl(210, 40%, 50%) 35%, rgba(1, 2, 3, 0.5) 95%)',
      '--nts-chat-bg-image': 'url("/api/theme-packages/image/abc123/waves.png")',
      '--nts-chat-bg-fit': 'contain',
      '--nts-chat-bg-position': 'right',
      '--nts-chat-bg-repeat': 'repeat-y',
      '--nts-chat-bg-image-brightness': '0.42',
      '--nts-glass-lens': '0.31',
      '--nts-glass-dispersion': '0.22',
      '--nts-glass-tint': 'hsl(120, 100%, 50%)',
      '--nts-panel-glass-tint': 'hsl(120, 100%, 50%)',
      '--nts-glass-fog': '0.72',
      '--nts-glass-rim': 'rgb(12, 34, 56)',
      '--nts-glass-highlight': '#80ff40',
      '--nts-panel-glow-color': '#ff4000',
    }, true);
    const theme = readGlassSceneTheme();
    expect(theme.dark).toBe(true);
    expect(theme.background).toBe('#101820');
    expect(theme.gradient!.angle).toBe(42);
    expect(theme.gradient!.stops.map(stop => stop.position)).toEqual([0.05, 0.35, 0.95]);
    expect(theme.image).toBe('/api/theme-packages/image/abc123/waves.png');
    expect(theme.imageFit).toBe('contain');
    expect(theme.imagePosition).toBe('right');
    expect(theme.imageRepeat).toBe('repeat-y');
    expect(theme.imageBrightness).toBe(0.42);
    expect(theme.refraction).toBe(0.31);
    expect(theme.dispersion).toBe(0.22);
    expect(theme.blur).toBe(0.72);
    expect(theme.tint).toEqual([0, 1, 0]);
    expect(theme.highlight).toEqual([128 / 255, 1, 64 / 255]);
    expect(theme.emission).toEqual([1, 64 / 255, 0]);
    expect(glassMaterialFromTheme(theme)).toEqual({
      refraction: 0.31,
      dispersion: 0.22,
      blur: 0.72,
      tint: [0, 1, 0],
      highlight: [128 / 255, 1, 64 / 255],
      emission: [1, 64 / 255, 0],
    });
  });

  it('prefers panel tint, then bubble tint, then the chat tint', () => {
    stubComputedStyle({
      '--nts-panel-glass-tint': '#ff0000',
      '--nts-bubble-glass-tint': '#00ff00',
      '--nts-glass-tint': '#0000ff',
    }, false);
    expect(readGlassSceneTheme().tint).toEqual([1, 0, 0]);
    stubComputedStyle({
      '--nts-bubble-glass-tint': '#00ff00',
      '--nts-glass-tint': '#0000ff',
    }, false);
    expect(readGlassSceneTheme().tint).toEqual([0, 1, 0]);
    stubComputedStyle({ '--nts-glass-tint': '#0000ff' }, false);
    expect(readGlassSceneTheme().tint).toEqual([0, 0, 1]);
  });

  it('treats transparent material colors as no override', () => {
    stubComputedStyle({
      '--nts-glass-tint': 'transparent',
      '--nts-glass-rim': 'rgba(1, 2, 3, 0)',
      '--nts-glass-highlight': '#fff0',
    }, false);
    const theme = readGlassSceneTheme();
    expect(theme.tint).toEqual([0.97, 0.985, 1]);
    expect(theme.highlight).toEqual([1, 1, 1]);
  });

  it('uses the Lens material fog instead of CSS backdrop-filter blur', () => {
    stubComputedStyle({ '--nts-chat-blur': 'blur(18px)', '--nts-glass-filter': 'blur(18px)' }, false);
    expect(readGlassSceneTheme().blur).toBe(0.24);
    stubComputedStyle({ '--nts-glass-fog': '0.99' }, false);
    expect(readGlassSceneTheme().blur).toBe(0.99);
  });

  it.each([false, true])('preserves no gradient when vars are missing (dark: %s)', dark => {
    stubComputedStyle({}, dark);
    const theme = readGlassSceneTheme();
    expect(theme.dark).toBe(dark);
    expect(theme.gradient).toBeNull();
    expect(theme.refraction).toBeGreaterThan(0);
    expect(theme.imageFit).toBe('cover');
    expect(theme.imagePosition).toBe('center');
    expect(theme.imageRepeat).toBe('no-repeat');
    expect(theme.imageBrightness).toBe(1);
    expect(theme.refraction).toBe(0.9);
    expect(theme.dispersion).toBe(0.65);
    expect(theme.blur).toBe(0.24);
  });

  it.each(['none', ''])('preserves no gradient when the package gradient is %j', value => {
    stubComputedStyle({ '--nts-chat-gradient': value }, false);
    expect(readGlassSceneTheme().gradient).toBeNull();
  });

  it('accepts a valid gradient from either package variable', () => {
    stubComputedStyle({
      '--chat-theme-gradient': 'linear-gradient(90deg, red, blue)',
    }, false);
    expect(readGlassSceneTheme().gradient).toEqual({
      angle: 90,
      stops: [
        { color: 'red', position: 0 },
        { color: 'blue', position: 1 },
      ],
    });
  });

  it('extracts background image urls and rejects none', () => {
    stubComputedStyle({ '--nts-chat-bg-image': 'url("/api/theme-packages/image/abc123/waves.png")' }, false);
    expect(readGlassSceneTheme().image).toBe('/api/theme-packages/image/abc123/waves.png');
    stubComputedStyle({ '--nts-chat-bg-image': 'none' }, false);
    expect(readGlassSceneTheme().image).toBeNull();
  });
});

describe('paintThemeScene', () => {
  function canvasStub(naturalWidth = 100, naturalHeight = 200, options: { pattern?: boolean } = {}) {
    class FakeImage {
      complete = true;
      naturalWidth = naturalWidth;
      naturalHeight = naturalHeight;
      decoding = '';
      src = '';
      addEventListener() {}
    }
    vi.stubGlobal('Image', FakeImage);
    vi.stubGlobal('Path2D', class {
      moveTo() {}
      bezierCurveTo() {}
      lineTo() {}
      closePath() {}
    });
    const drawImage = vi.fn();
    const pattern = { setTransform: vi.fn() };
    const createPattern = vi.fn(() => options.pattern === false ? null : pattern);
    const fills: Array<{ style: unknown; args: number[] }> = [];
    const gradients: Array<{ addColorStop: ReturnType<typeof vi.fn> }> = [];
    const ctx = {
      drawImage,
      createPattern,
      fillRect: vi.fn((...args: number[]) => fills.push({ style: ctx.fillStyle, args })),
      createLinearGradient: vi.fn(() => {
        const gradient = { addColorStop: vi.fn() };
        gradients.push(gradient);
        return gradient;
      }),
      createRadialGradient: vi.fn(() => ({ addColorStop: vi.fn() })),
      save: vi.fn(),
      restore: vi.fn(),
      clip: vi.fn(),
      stroke: vi.fn(),
      fill: vi.fn(),
    } as unknown as CanvasRenderingContext2D;
    return { ctx, drawImage, fills, createPattern, pattern, gradients };
  }

  it('honors contain/right image placement and image brightness', () => {
    const { ctx, drawImage, fills } = canvasStub();
    const theme = sceneTheme({
      image: '/contain-right.png',
      imageFit: 'contain',
      imagePosition: 'right',
      imageBrightness: 0.5,
    });
    paintThemeScene(theme)(ctx, { width: 300, height: 200, dpr: 1, scene: 'lens' });
    expect(drawImage).toHaveBeenCalledWith(expect.anything(), 200, 0, 100, 200);
    expect(fills).toContainEqual({ style: 'rgba(0,0,0,0.5)', args: [0, 0, 300, 200] });
  });

  it('renders a valid theme gradient overlay', () => {
    const { ctx, gradients } = canvasStub();
    paintThemeScene(sceneTheme())(ctx, { width: 300, height: 200, dpr: 1, scene: 'lens' });
    expect(gradients[1].addColorStop).toHaveBeenNthCalledWith(1, 0, 'rgba(181,216,255,0.32)');
    expect(gradients[1].addColorStop).toHaveBeenNthCalledWith(2, 1, 'rgba(255,214,182,0.26)');
  });

  it('skips the gradient overlay when the theme has no gradient', () => {
    const { ctx, gradients } = canvasStub();
    paintThemeScene(sceneTheme({ gradient: null }))(
      ctx,
      { width: 300, height: 200, dpr: 1, scene: 'lens' },
    );
    // One base gradient and two gradients per ribbon; no overlay is emitted.
    expect(gradients).toHaveLength(9);
  });

  it('honors repeat-y and top placement', () => {
    const { ctx, drawImage, createPattern, pattern, fills } = canvasStub(100, 50);
    const theme = sceneTheme({
      image: '/repeat-y.png',
      imageFit: 'contain',
      imagePosition: 'top',
      imageRepeat: 'repeat-y',
    });
    paintThemeScene(theme)(ctx, { width: 100, height: 200, dpr: 1, scene: 'lens' });
    expect(drawImage).not.toHaveBeenCalled();
    expect(createPattern).toHaveBeenCalledWith(expect.anything(), 'repeat-y');
    expect(pattern.setTransform).toHaveBeenCalledWith({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 });
    expect(fills).toContainEqual({ style: pattern, args: [0, 0, 100, 200] });
  });

  it('uses one pattern fill for extreme contain/repeat aspect ratios', () => {
    const { ctx, drawImage, createPattern, pattern, fills } = canvasStub(1, 1_000_000);
    const theme = sceneTheme({
      image: '/extreme-tall-repeat.png',
      imageFit: 'contain',
      imageRepeat: 'repeat',
    });
    paintThemeScene(theme)(ctx, { width: 100, height: 100, dpr: 1, scene: 'lens' });
    expect(drawImage).not.toHaveBeenCalled();
    expect(createPattern).toHaveBeenCalledOnce();
    expect(pattern.setTransform).toHaveBeenCalledWith(expect.objectContaining({ a: 0.0001, d: 0.0001 }));
    expect(fills).toContainEqual({ style: pattern, args: [0, 0, 100, 100] });
  });

  it('rejects extreme repeats when canvas patterns are unavailable', () => {
    const { ctx, drawImage, fills } = canvasStub(1, 1_000_000, { pattern: false });
    const theme = sceneTheme({
      image: '/extreme-tall-no-pattern.png',
      imageFit: 'contain',
      imageRepeat: 'repeat',
      imageBrightness: 0.5,
    });
    paintThemeScene(theme)(ctx, { width: 100, height: 100, dpr: 1, scene: 'lens' });
    expect(drawImage).not.toHaveBeenCalled();
    expect(fills.some(fill => fill.style === 'rgba(0,0,0,0.5)')).toBe(false);
  });

  it('draws repeat-x fallback tiles in only one row when patterns are unavailable', () => {
    const { ctx, drawImage, createPattern } = canvasStub(100, 50, { pattern: false });
    const theme = sceneTheme({
      image: '/repeat-x-no-pattern.png',
      imageFit: 'contain',
      imagePosition: 'center',
      imageRepeat: 'repeat-x',
    });
    paintThemeScene(theme)(ctx, { width: 300, height: 100, dpr: 1, scene: 'lens' });
    expect(createPattern).toHaveBeenCalledWith(expect.anything(), 'repeat-x');
    expect(drawImage.mock.calls).toEqual([
      [expect.anything(), -150, 0, 200, 100],
      [expect.anything(), 50, 0, 200, 100],
      [expect.anything(), 250, 0, 200, 100],
    ]);
  });

  it('draws repeat-y fallback tiles in only one column when patterns are unavailable', () => {
    const { ctx, drawImage, createPattern } = canvasStub(50, 100, { pattern: false });
    const theme = sceneTheme({
      image: '/repeat-y-no-pattern.png',
      imageFit: 'contain',
      imagePosition: 'center',
      imageRepeat: 'repeat-y',
    });
    paintThemeScene(theme)(ctx, { width: 100, height: 300, dpr: 1, scene: 'lens' });
    expect(createPattern).toHaveBeenCalledWith(expect.anything(), 'repeat-y');
    expect(drawImage.mock.calls).toEqual([
      [expect.anything(), 0, -150, 100, 200],
      [expect.anything(), 0, 50, 100, 200],
      [expect.anything(), 0, 250, 100, 200],
    ]);
  });
});

describe('theme image cache', () => {
  function installImageStub() {
    class FakeImage {
      static instances: FakeImage[] = [];
      complete = false;
      naturalWidth = 0;
      naturalHeight = 0;
      decoding = '';
      src = '';
      private listeners = { load: new Set<() => void>(), error: new Set<() => void>() };

      constructor() {
        FakeImage.instances.push(this);
      }

      addEventListener(type: 'load' | 'error', listener: () => void) {
        this.listeners[type].add(listener);
      }

      emitLoad() {
        this.complete = true;
        this.naturalWidth = 10;
        this.naturalHeight = 10;
        this.emit('load');
      }

      emitError() {
        this.complete = true;
        this.emit('error');
      }

      private emit(type: 'load' | 'error') {
        const listeners = [...this.listeners[type]];
        this.listeners[type].clear();
        listeners.forEach(listener => listener());
      }
    }
    vi.stubGlobal('Image', FakeImage);
    vi.stubGlobal('Path2D', class {
      moveTo() {}
      bezierCurveTo() {}
      lineTo() {}
      closePath() {}
    });
    return FakeImage;
  }

  function paintContext() {
    const gradient = { addColorStop: vi.fn() };
    const fills: Array<{ style: unknown; args: number[] }> = [];
    const fillRect = vi.fn((...args: number[]) => fills.push({ style: ctx.fillStyle, args }));
    const ctx = {
      drawImage: vi.fn(),
      fillRect,
      createLinearGradient: vi.fn(() => gradient),
      createRadialGradient: vi.fn(() => gradient),
      save: vi.fn(),
      restore: vi.fn(),
      clip: vi.fn(),
      stroke: vi.fn(),
      fill: vi.fn(),
    } as unknown as CanvasRenderingContext2D;
    return { ctx, fillRect, fills };
  }

  function paintImage(src: string, onImageLoad?: () => void, overrides: Partial<GlassSceneTheme> = {}) {
    const context = paintContext();
    paintThemeScene(sceneTheme({ image: src, ...overrides }), onImageLoad)(
      context.ctx,
      { width: 100, height: 100, dpr: 1, scene: 'lens' },
    );
    return context;
  }

  const hasBrightnessShade = (fills: Array<{ style: unknown }>) =>
    fills.some(fill => fill.style === 'rgba(0,0,0,0.6)');

  it('does not paint the brightness shade for a pending or failed image', () => {
    const FakeImage = installImageStub();
    const pending = paintImage('/pending-brightness.png', undefined, { imageBrightness: 0.4 });
    expect(hasBrightnessShade(pending.fills)).toBe(false);
    FakeImage.instances[0].emitError();
    expect(hasBrightnessShade(pending.fills)).toBe(false);
  });

  it('paints the brightness shade after the image successfully loads', () => {
    const FakeImage = installImageStub();
    const { ctx, fills } = paintContext();
    const info = { width: 100, height: 100, dpr: 1, scene: 'lens' };
    const artwork = paintThemeScene(
      sceneTheme({ image: '/loaded-brightness.png', imageBrightness: 0.4 }),
      () => artwork(ctx, info),
    );
    artwork(ctx, info);
    expect(hasBrightnessShade(fills)).toBe(false);
    FakeImage.instances[0].emitLoad();
    expect(hasBrightnessShade(fills)).toBe(true);
  });

  it('replaces the pending listener when the same artwork is repainted', () => {
    const FakeImage = installImageStub();
    const { ctx } = paintContext();
    const onImageLoad = vi.fn();
    const artwork = paintThemeScene(sceneTheme({ image: '/repaint-pending.png' }), onImageLoad);
    const info = { width: 100, height: 100, dpr: 1, scene: 'lens' };
    artwork(ctx, info);
    artwork(ctx, info);
    FakeImage.instances[0].emitLoad();
    expect(onImageLoad).toHaveBeenCalledOnce();
  });

  it('can unsubscribe a pending image listener when the artwork is disposed', () => {
    const FakeImage = installImageStub();
    const { ctx } = paintContext();
    const onImageLoad = vi.fn();
    const artwork = paintThemeScene(sceneTheme({ image: '/dispose-pending.png' }), onImageLoad);
    artwork(ctx, { width: 100, height: 100, dpr: 1, scene: 'lens' });
    artwork.dispose();
    FakeImage.instances[0].emitLoad();
    expect(onImageLoad).not.toHaveBeenCalled();
  });

  it('bounds the cache to eight LRU entries', () => {
    const FakeImage = installImageStub();
    for (let index = 0; index < 8; index += 1) {
      paintImage(`/lru-${index}.png`);
      FakeImage.instances[index].emitLoad();
    }
    expect(FakeImage.instances).toHaveLength(8);

    paintImage('/lru-0.png');
    expect(FakeImage.instances).toHaveLength(8); // refresh LRU recency
    paintImage('/lru-8.png');
    expect(FakeImage.instances).toHaveLength(9);
    paintImage('/lru-0.png');
    expect(FakeImage.instances).toHaveLength(9); // still cached under LRU
    paintImage('/lru-1.png');
    expect(FakeImage.instances).toHaveLength(10); // FIFO would have kept this
  });

  it('drops failed images so a later paint retries the URL', () => {
    const FakeImage = installImageStub();
    const onImageLoad = vi.fn();
    const { fillRect } = paintImage('/retry-after-error.png', onImageLoad);
    const paintsBeforeError = fillRect.mock.calls.length;
    FakeImage.instances[0].emitError();
    expect(fillRect).toHaveBeenCalledTimes(paintsBeforeError);
    expect(onImageLoad).not.toHaveBeenCalled();
    paintImage('/retry-after-error.png', onImageLoad);
    expect(FakeImage.instances).toHaveLength(2);
    FakeImage.instances[1].emitLoad();
    expect(onImageLoad).toHaveBeenCalledOnce();
  });
});

describe('paletteFromTheme', () => {
  it('derives six paintable colors from the theme gradient', () => {
    const palette = paletteFromTheme(sceneTheme());
    expect(palette).toHaveLength(6);
    for (const color of palette) expect(parseColor(color)).not.toBeNull();
  });
});
