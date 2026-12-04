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
      '--nts-chat-gradient': 'linear-gradient(#123456, hsl(210, 40%, 50%), rgba(1, 2, 3, 0.5))',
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
    expect(theme.gradient.angle).toBe(180);
    expect(theme.gradient.stops.map(stop => stop.position)).toEqual([0, 0.5, 1]);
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

  it('uses panel and bubble tints only when chat tint is absent', () => {
    stubComputedStyle({
      '--nts-panel-glass-tint': '#ff0000',
      '--nts-bubble-glass-tint': '#00ff00',
    }, false);
    expect(readGlassSceneTheme().tint).toEqual([1, 0, 0]);
    stubComputedStyle({ '--nts-bubble-glass-tint': '#00ff00' }, false);
    expect(readGlassSceneTheme().tint).toEqual([0, 1, 0]);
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

  it('detects dark mode and falls back when vars are missing', () => {
    stubComputedStyle({}, true);
    const theme = readGlassSceneTheme();
    expect(theme.dark).toBe(true);
    expect(theme.gradient.stops).toHaveLength(2);
    expect(theme.refraction).toBeGreaterThan(0);
    expect(theme.imageFit).toBe('cover');
    expect(theme.imagePosition).toBe('center');
    expect(theme.imageRepeat).toBe('no-repeat');
    expect(theme.imageBrightness).toBe(1);
    expect(theme.refraction).toBe(0.9);
    expect(theme.dispersion).toBe(0.65);
    expect(theme.blur).toBe(0.24);
  });

  it('extracts background image urls and rejects none', () => {
    stubComputedStyle({ '--nts-chat-bg-image': 'url("/api/theme-packages/image/abc123/waves.png")' }, false);
    expect(readGlassSceneTheme().image).toBe('/api/theme-packages/image/abc123/waves.png');
    stubComputedStyle({ '--nts-chat-bg-image': 'none' }, false);
    expect(readGlassSceneTheme().image).toBeNull();
  });
});

describe('paintThemeScene', () => {
  function canvasStub(naturalWidth = 100, naturalHeight = 200) {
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
    const fills: Array<{ style: unknown; args: number[] }> = [];
    const gradient = { addColorStop: vi.fn() };
    const ctx = {
      drawImage,
      fillRect: vi.fn((...args: number[]) => fills.push({ style: ctx.fillStyle, args })),
      createLinearGradient: vi.fn(() => gradient),
      createRadialGradient: vi.fn(() => gradient),
      save: vi.fn(),
      restore: vi.fn(),
      clip: vi.fn(),
      stroke: vi.fn(),
      fill: vi.fn(),
    } as unknown as CanvasRenderingContext2D;
    return { ctx, drawImage, fills };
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

  it('honors repeat-y and top placement', () => {
    const { ctx, drawImage } = canvasStub(100, 50);
    const theme = sceneTheme({
      image: '/repeat-y.png',
      imageFit: 'contain',
      imagePosition: 'top',
      imageRepeat: 'repeat-y',
    });
    paintThemeScene(theme)(ctx, { width: 100, height: 200, dpr: 1, scene: 'lens' });
    expect(drawImage).toHaveBeenCalledWith(expect.anything(), 0, 0, 100, 50);
    expect(drawImage).toHaveBeenCalledWith(expect.anything(), 0, 50, 100, 50);
    expect(drawImage).toHaveBeenCalledWith(expect.anything(), 0, 100, 100, 50);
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

  function paintImage(src: string, onImageLoad?: () => void) {
    const gradient = { addColorStop: vi.fn() };
    const fillRect = vi.fn();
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
    paintThemeScene(sceneTheme({ image: src }), onImageLoad)(ctx, { width: 100, height: 100, dpr: 1, scene: 'lens' });
    return { fillRect };
  }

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
