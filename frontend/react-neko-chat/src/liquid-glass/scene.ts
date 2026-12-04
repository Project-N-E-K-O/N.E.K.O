/**
 * Theme-driven scene painter for the liquid-glass stage.
 *
 * Lens paints its demo artwork from fixed palettes. N.E.K.O instead paints
 * the *chat's own* background field — the CSS custom properties the theme
 * package emits (--nts-chat-bg, --nts-chat-gradient, optional image) — then
 * layers a Lens-inspired ribbon technique on a palette derived from those
 * colors. Material colors are also exported for the WebGL renderer.
 */

import type { Artwork, ScenePaintInfo } from './renderer';

export type Rgb = [number, number, number];

export interface GlassSceneTheme {
  dark: boolean;
  /** Base fill color (chat.background). */
  background: string;
  /** Gradient stops parsed from chat.gradient. */
  gradient: { angle: number; stops: Array<{ color: string; position: number }> };
  /** Optional background image URL (chat.image). */
  image: string | null;
  imageFit: 'cover' | 'contain';
  imagePosition: 'center' | 'top' | 'bottom' | 'left' | 'right';
  imageRepeat: 'no-repeat' | 'repeat' | 'repeat-x' | 'repeat-y';
  /** 0 darkens the image to black; 1 leaves it at its original brightness. */
  imageBrightness: number;
  /** Glass material fields (0-1) from the theme package. */
  refraction: number;
  dispersion: number;
  /** Shader blur radius is this value * 10 CSS pixels. */
  blur: number;
  /** Normalized RGB colors consumed by the WebGL material compositor. */
  tint: Rgb;
  highlight: Rgb;
  emission: Rgb;
}

/** Renderer-facing subset of GlassSceneTheme. */
export interface GlassMaterial {
  refraction: number;
  dispersion: number;
  blur: number;
  tint: Rgb;
  highlight: Rgb;
  emission: Rgb;
}

interface Rgba {
  r: number;
  g: number;
  b: number;
  a: number;
}

const FALLBACK_LIGHT: GlassSceneTheme = {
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
};

const FALLBACK_DARK: GlassSceneTheme = {
  dark: true,
  background: '#12253c',
  gradient: {
    angle: 160,
    stops: [
      { color: 'rgba(48,105,152,0.42)', position: 0 },
      { color: 'rgba(91,98,168,0.38)', position: 1 },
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
  tint: [0.14, 0.24, 0.35],
  highlight: [1, 1, 1],
  emission: [0.32, 0.73, 0.51],
};

function cssVar(style: CSSStyleDeclaration, name: string): string {
  return style.getPropertyValue(name).trim();
}

/** Split a CSS list on top-level commas (rgba(...) has commas inside parens). */
function splitTopLevel(value: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let current = '';
  for (const ch of value) {
    if (ch === '(') depth++;
    if (ch === ')') depth--;
    if (ch === ',' && depth === 0) {
      parts.push(current.trim());
      current = '';
    } else {
      current += ch;
    }
  }
  if (current.trim()) parts.push(current.trim());
  return parts;
}

export function parseGradient(value: string): { angle: number; stops: Array<{ color: string; position: number }> } | null {
  if (!value || value === 'none') return null;
  const match = /^linear-gradient\((.*)\)$/i.exec(value.replace(/\s+/g, ' ').trim());
  if (!match) return null;
  const parts = splitTopLevel(match[1]);
  const first = parts[0] ?? '';
  const angleMatch = /^([+-]?(?:\d+(?:\.\d+)?|\.\d+))deg$/i.exec(first);
  // CSS defaults an omitted linear-gradient angle to 180deg. The backend
  // accepts that form even though the bundled Lens theme spells out 165deg.
  const angle = angleMatch ? Number(angleMatch[1]) : 180;
  if (!Number.isFinite(angle)) return null;
  if (angleMatch) parts.shift();
  if (parts.length < 2 || parts.length > 8) return null;
  const parsed = parts.map(part => {
    const positionMatch = /^(.*?)\s+([\d.]+)%$/.exec(part);
    return {
      color: positionMatch ? positionMatch[1] : part,
      position: positionMatch ? Number(positionMatch[2]) / 100 : null,
    };
  });
  if (parsed.some(stop => stop.position !== null && !Number.isFinite(stop.position))) return null;
  if (parsed[0].position === null) parsed[0].position = 0;
  if (parsed[parsed.length - 1].position === null) parsed[parsed.length - 1].position = 1;
  // CSS fixes the first/last omitted stops at 0%/100%, then distributes each
  // consecutive run of omitted positions between its nearest fixed stops.
  for (let start = 1; start < parsed.length;) {
    if (parsed[start].position !== null) {
      start++;
      continue;
    }
    let end = start;
    while (end < parsed.length && parsed[end].position === null) end++;
    const from = parsed[start - 1].position as number;
    const to = parsed[end].position as number;
    for (let index = start; index < end; index++) {
      parsed[index].position = from + (to - from) * (index - start + 1) / (end - start + 1);
    }
    start = end + 1;
  }
  // CSS fixes up explicitly decreasing stops after omitted positions have
  // been distributed: a stop may not precede the stop before it.
  let previousPosition = Number.NEGATIVE_INFINITY;
  for (const stop of parsed) {
    if ((stop.position as number) < previousPosition) stop.position = previousPosition;
    previousPosition = stop.position as number;
  }
  const stops = parsed.map(stop => ({ color: stop.color, position: stop.position as number }));
  return { angle, stops };
}

export function parseColor(value: string): Rgba | null {
  if (!value) return null;
  const normalized = value.replace(/\s+/g, ' ').trim().toLowerCase();
  if (normalized === 'transparent') return { r: 0, g: 0, b: 0, a: 0 };
  const hex = /^#(?:([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})?|([0-9a-f])([0-9a-f])([0-9a-f])([0-9a-f])?)$/i.exec(normalized);
  if (hex) {
    const r = parseInt(hex[1] ?? hex[5] + hex[5], 16);
    const g = parseInt(hex[2] ?? hex[6] + hex[6], 16);
    const b = parseInt(hex[3] ?? hex[7] + hex[7], 16);
    // hex[4] is already the full two-digit alpha — doubling it produced
    // values far above 1 (#8080 → 129).
    const a = hex[4] ? parseInt(hex[4], 16) / 255 : hex[8] ? parseInt(hex[8], 16) / 15 : 1;
    return { r, g, b, a };
  }
  const fn = /^(rgba?|hsla?)\((.*)\)$/i.exec(normalized);
  if (!fn) return null;
  const name = fn[1];
  const body = fn[2];
  let parts = splitTopLevel(body);
  if (parts.length === 1) {
    parts = body.replace(/\//g, ' / ').trim().split(/\s+/).filter(part => part !== '/');
  }
  if (parts.length < 3 || parts.length > 4) return null;
  const alphaPart = parts[3]?.replace(/\s/g, '');
  const alpha = alphaPart === undefined
    ? 1
    : alphaPart.endsWith('%') ? Number(alphaPart.slice(0, -1)) / 100 : Number(alphaPart);
  if (!Number.isFinite(alpha)) return null;
  const channel = (part: string, maximum: number): number => {
    const value = Number(part.replace('%', ''));
    return part.endsWith('%') ? value * maximum / 100 : value;
  };
  if (name.startsWith('rgb')) {
    const rgb = parts.slice(0, 3).map(part => channel(part, 255));
    if (rgb.some(value => !Number.isFinite(value))) return null;
    return { r: rgb[0], g: rgb[1], b: rgb[2], a: alpha };
  }
  const hue = Number(parts[0].replace(/deg$/, ''));
  const saturation = channel(parts[1], 1);
  const lightness = channel(parts[2], 1);
  if (![hue, saturation, lightness].every(Number.isFinite)) return null;
  const h = ((hue % 360) + 360) % 360 / 360;
  const s = Math.min(1, Math.max(0, saturation));
  const l = Math.min(1, Math.max(0, lightness));
  const q = l < 0.5 ? l * (1 + s) : l + s - l * s;
  const p = 2 * l - q;
  const hueChannel = (t: number): number => {
    let value = t;
    if (value < 0) value += 1;
    if (value > 1) value -= 1;
    if (value < 1 / 6) return p + (q - p) * 6 * value;
    if (value < 1 / 2) return q;
    if (value < 2 / 3) return p + (q - p) * (2 / 3 - value) * 6;
    return p;
  };
  return {
    r: hueChannel(h + 1 / 3) * 255,
    g: hueChannel(h) * 255,
    b: hueChannel(h - 1 / 3) * 255,
    a: alpha,
  };
}

export function toCssColor(color: Rgba): string {
  return `rgba(${Math.round(color.r)},${Math.round(color.g)},${Math.round(color.b)},${color.a})`;
}

export function mixColors(a: Rgba, b: Rgba, t: number): Rgba {
  return {
    r: a.r + (b.r - a.r) * t,
    g: a.g + (b.g - a.g) * t,
    b: a.b + (b.b - a.b) * t,
    a: a.a + (b.a - a.a) * t,
  };
}

function normalizedRgb(value: string | undefined, fallback: Rgb): Rgb {
  const parsed = value ? parseColor(value) : null;
  if (!parsed || parsed.a <= 0) return fallback;
  const component = (channel: number): number => Math.min(1, Math.max(0, channel / 255));
  return [component(parsed.r), component(parsed.g), component(parsed.b)];
}

/** Copy only the material fields the renderer consumes. */
export function glassMaterialFromTheme(theme: GlassSceneTheme): GlassMaterial {
  return {
    refraction: theme.refraction,
    dispersion: theme.dispersion,
    blur: theme.blur,
    tint: theme.tint,
    highlight: theme.highlight,
    emission: theme.emission,
  };
}

/** Parse the theme's glass material out of the CSS custom properties. */
export function readGlassSceneTheme(root: Document | HTMLElement = document): GlassSceneTheme {
  const style = getComputedStyle(root instanceof Document ? root.documentElement : root);
  const dark = root instanceof Document
    ? root.documentElement.dataset.theme === 'dark'
    : root.closest?.('[data-theme="dark"]') != null;
  const fallback = dark ? FALLBACK_DARK : FALLBACK_LIGHT;
  const gradient = parseGradient(cssVar(style, '--nts-chat-gradient'))
    ?? parseGradient(cssVar(style, '--chat-theme-gradient'))
    ?? fallback.gradient;
  const background = cssVar(style, '--nts-chat-bg') || fallback.background;
  const imageValue = cssVar(style, '--nts-chat-bg-image');
  const imageMatch = imageValue ? /^url\(["']?([^"')]+)["']?\)$/.exec(imageValue) : null;
  const image = imageMatch ? imageMatch[1] : null;
  const numberVar = (name: string, fallbackValue: number): number => {
    const raw = cssVar(style, name);
    const parsed = raw === '' ? Number.NaN : Number(raw);
    return Number.isFinite(parsed) ? Math.min(1, Math.max(0, parsed)) : fallbackValue;
  };
  const choiceVar = <T extends string>(name: string, allowed: readonly T[], fallbackValue: T): T => {
    const value = cssVar(style, name);
    return allowed.includes(value as T) ? value as T : fallbackValue;
  };
  // The shader consumes a material tint, not the chat-wide CSS tint. Prefer
  // the panel surface colour so the built-in package reproduces Lens exactly.
  const tintValue = cssVar(style, '--nts-panel-glass-tint')
    || cssVar(style, '--nts-bubble-glass-tint')
    || cssVar(style, '--nts-glass-tint');
  const rimValue = cssVar(style, '--nts-glass-rim');
  const highlightValue = cssVar(style, '--nts-glass-highlight');
  const emissionValue = cssVar(style, '--nts-panel-glow-color');
  return {
    dark,
    background,
    gradient,
    image,
    imageFit: choiceVar('--nts-chat-bg-fit', ['cover', 'contain'] as const, fallback.imageFit),
    imagePosition: choiceVar('--nts-chat-bg-position', ['center', 'top', 'bottom', 'left', 'right'] as const, fallback.imagePosition),
    imageRepeat: choiceVar('--nts-chat-bg-repeat', ['no-repeat', 'repeat', 'repeat-x', 'repeat-y'] as const, fallback.imageRepeat),
    imageBrightness: numberVar('--nts-chat-bg-image-brightness', fallback.imageBrightness),
    refraction: numberVar('--nts-glass-lens', fallback.refraction),
    dispersion: numberVar('--nts-glass-dispersion', fallback.dispersion),
    // Lens fog is a material parameter, not the CSS backdrop-filter radius.
    // Current v2 packages do not emit --nts-glass-fog, so the faithful default
    // is .24; custom CSS may still provide the variable explicitly.
    blur: numberVar('--nts-glass-fog', fallback.blur),
    tint: normalizedRgb(tintValue, fallback.tint),
    highlight: normalizedRgb(highlightValue, fallback.highlight),
    emission: normalizedRgb(emissionValue, normalizedRgb(rimValue, fallback.emission)),
  };
}

interface ImageCacheEntry {
  image: HTMLImageElement;
  // The cache must not keep a renderer alive while an image is pending. The
  // artwork closure owns its callback; the cache only holds a weak reference.
  listeners: Set<{ deref(): (() => void) | undefined }>;
}

const imageCache = new Map<string, ImageCacheEntry>();
const MAX_IMAGE_CACHE_ENTRIES = 8;
const MAX_REPEAT_DRAW_CALLS = 4096;
// WeakRef is available in the WebGL2 browsers this renderer targets. Keep a
// strong-listener fallback for older embedded WebViews and test environments.
const WeakImageListener = (globalThis as unknown as {
  WeakRef?: new (target: object) => { deref(): (() => void) | undefined };
}).WeakRef;

function rememberImage(src: string, entry: ImageCacheEntry): void {
  // Map insertion order doubles as LRU order: a cache hit moves to the end.
  imageCache.delete(src);
  imageCache.set(src, entry);
  while (imageCache.size > MAX_IMAGE_CACHE_ENTRIES) {
    let oldestCompleted: string | undefined;
    for (const [cachedSrc, cached] of imageCache) {
      // Never evict an in-flight entry: its listeners still need the load or
      // error callback. Pending images may temporarily overflow the cap.
      if (cachedSrc !== src && cached.image.complete) {
        oldestCompleted = cachedSrc;
        break;
      }
    }
    if (oldestCompleted === undefined) break;
    imageCache.delete(oldestCompleted);
  }
}

function loadImage(src: string, onLoad?: () => void): { image: HTMLImageElement | null; unsubscribe: () => void } {
  const noop = () => {};
  let cached = imageCache.get(src);
  if (cached?.image.complete) {
    if (cached.image.naturalWidth > 0) {
      rememberImage(src, cached);
      return { image: cached.image, unsubscribe: noop };
    }
    // A failed image must not leave listeners attached forever or block a
    // later theme from retrying the same URL.
    imageCache.delete(src);
    cached.listeners.clear();
    cached = undefined;
  } else if (cached) {
    rememberImage(src, cached);
  }
  if (!cached) {
    const image = new Image();
    image.decoding = 'async';
    cached = { image, listeners: new Set() };
    const entry = cached;
    image.addEventListener('load', () => {
      if (imageCache.get(src) === entry || !imageCache.has(src)) rememberImage(src, entry);
      const listeners = [...entry.listeners];
      entry.listeners.clear();
      for (const listener of listeners) listener.deref()?.();
    }, { once: true });
    image.addEventListener('error', () => {
      if (imageCache.get(src) === entry) imageCache.delete(src);
      // The fallback scene is already painted. Notifying here would ask the
      // renderer to retry the same failed URL immediately and can loop on 404.
      entry.listeners.clear();
    }, { once: true });
    image.src = src;
    rememberImage(src, entry);
  }
  if (!onLoad || cached.image.complete) {
    return {
      image: cached.image.complete && cached.image.naturalWidth > 0 ? cached.image : null,
      unsubscribe: noop,
    };
  }
  const listener = WeakImageListener
    ? new WeakImageListener(onLoad)
    : { deref: () => onLoad };
  cached.listeners.add(listener);
  return {
    image: null,
    unsubscribe: () => {
      cached.listeners.delete(listener);
    },
  };
}

function rgba(color: Rgb, alpha: number): string {
  return `rgba(${color.map(channel => Math.round(channel * 255)).join(',')},${alpha})`;
}

function drawThemeImage(
  ctx: CanvasRenderingContext2D,
  theme: GlassSceneTheme,
  width: number,
  height: number,
  onImageLoad?: () => void,
): (() => void) | undefined {
  if (!theme.image) return undefined;
  const { image, unsubscribe } = loadImage(theme.image, onImageLoad);
  let painted = false;
  if (image && image.naturalWidth > 0 && image.naturalHeight > 0) {
    const scale = theme.imageFit === 'contain'
      ? Math.min(width / image.naturalWidth, height / image.naturalHeight)
      : Math.max(width / image.naturalWidth, height / image.naturalHeight);
    const iw = image.naturalWidth * scale;
    const ih = image.naturalHeight * scale;
    const x = theme.imagePosition === 'left' ? 0
      : theme.imagePosition === 'right' ? width - iw : (width - iw) / 2;
    const y = theme.imagePosition === 'top' ? 0
      : theme.imagePosition === 'bottom' ? height - ih : (height - ih) / 2;
    const repeatX = theme.imageRepeat === 'repeat' || theme.imageRepeat === 'repeat-x';
    const repeatY = theme.imageRepeat === 'repeat' || theme.imageRepeat === 'repeat-y';
    if (!repeatX && !repeatY) {
      ctx.drawImage(image, x, y, iw, ih);
      painted = true;
    } else {
      // A pattern is rasterized by the canvas in one fill. The old nested
      // loop could issue millions of synchronous draws for a 1px-wide image
      // with contain + repeat.
      let pattern: CanvasPattern | null = null;
      try {
        pattern = ctx.createPattern(image, repeatX && repeatY ? 'repeat' : repeatX ? 'repeat-x' : 'repeat-y');
        pattern?.setTransform({ a: scale, b: 0, c: 0, d: scale, e: x, f: y } as DOMMatrix);
      } catch {
        pattern = null;
      }
      if (pattern) {
        ctx.fillStyle = pattern;
        ctx.fillRect(0, 0, width, height);
        painted = true;
      } else {
        const startX = repeatX ? ((x % iw) + iw) % iw - iw : x;
        const startY = repeatY ? ((y % ih) + ih) % ih - ih : y;
        const tilesX = repeatX ? Math.max(0, Math.ceil((width - startX) / iw)) : 1;
        const tilesY = repeatY ? Math.max(0, Math.ceil((height - startY) / ih)) : 1;
        // Older WebViews may not expose pattern transforms. Reject extreme
        // repeat layouts there instead of blocking the main thread.
        if (tilesX * tilesY <= MAX_REPEAT_DRAW_CALLS) {
          for (let tileX = startX; tileX < width; tileX += iw) {
            for (let tileY = startY; tileY < height; tileY += ih) {
              ctx.drawImage(image, tileX, tileY, iw, ih);
            }
          }
          painted = true;
        }
      }
    }
  }
  // Match the CSS shade layer: it is above the image (and base fill) but
  // below the theme gradient. A missing image does not emit that CSS layer.
  if (painted && theme.imageBrightness < 1) {
    ctx.fillStyle = `rgba(0,0,0,${1 - theme.imageBrightness})`;
    ctx.fillRect(0, 0, width, height);
  }
  return unsubscribe;
}

/** A palette of six colors from the theme's own gradient and fill. */
export function paletteFromTheme(theme: GlassSceneTheme): string[] {
  const stops = theme.gradient.stops;
  const first = parseColor(stops[0]?.color) ?? { r: 186, g: 216, b: 255, a: 0.32 };
  const last = parseColor(stops[stops.length - 1]?.color) ?? { r: 255, g: 214, b: 182, a: 0.26 };
  const base = parseColor(theme.background) ?? { r: 247, g: 248, b: 250, a: 1 };
  const opaque = (c: Rgba, alpha: number): Rgba => ({ r: c.r, g: c.g, b: c.b, a: alpha });
  const lifted = theme.dark ? (c: Rgba): Rgba => c : (c: Rgba): Rgba => mixColors(c, { r: 255, g: 255, b: 255, a: c.a }, 0.18);
  const deepened = theme.dark ? (c: Rgba): Rgba => mixColors(c, { r: 6, g: 16, b: 32, a: c.a }, 0.35) : (c: Rgba): Rgba => mixColors(c, { r: 40, g: 56, b: 84, a: c.a }, 0.10);
  return [
    toCssColor(deepened(base)),
    toCssColor(opaque(lifted(mixColors(base, first, 0.45)), 0.9)),
    toCssColor(opaque(lifted(first), 0.85)),
    toCssColor(opaque(mixColors(first, last, 0.5), 0.85)),
    toCssColor(opaque(last, 0.85)),
    toCssColor(opaque(deepened(mixColors(last, base, 0.5)), 0.9)),
  ];
}

/**
 * Paint the chat background field: base fill, optional image, theme gradient
 * overlay, then the Lens-inspired ribbon/glow technique over the derived palette.
 */
export interface ThemeArtwork extends Artwork {
  /** Cancel the pending image notification owned by this artwork. */
  dispose(): void;
}

export function paintThemeScene(theme: GlassSceneTheme, onImageLoad?: () => void): ThemeArtwork {
  let unsubscribeImage: (() => void) | undefined;
  const artwork = ((ctx: CanvasRenderingContext2D, { width: w, height: h, dpr }: ScenePaintInfo) => {
    // setScene may repaint the same artwork repeatedly while an image loads.
    // Only the latest paint should request the follow-up repaint.
    unsubscribeImage?.();
    unsubscribeImage = undefined;
    const p = paletteFromTheme(theme);
    // Base fill from the angle of the theme gradient.
    const angle = ((theme.gradient.angle - 90) * Math.PI) / 180;
    const cx = w / 2;
    const cy = h / 2;
    const len = Math.abs(w * Math.cos(angle)) + Math.abs(h * Math.sin(angle));
    const dx = (Math.cos(angle) * len) / 2;
    const dy = (Math.sin(angle) * len) / 2;
    const base = ctx.createLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy);
    base.addColorStop(0, p[0]);
    base.addColorStop(0.5, p[1]);
    base.addColorStop(1, p[5]);
    ctx.fillStyle = base;
    ctx.fillRect(0, 0, w, h);
    // Optional theme background image, using chat.image_* layout fields.
    unsubscribeImage = drawThemeImage(ctx, theme, w, h, onImageLoad);
    // The theme gradient rides on top of the base so both windows agree on hue.
    const overlay = ctx.createLinearGradient(cx - dx, cy - dy, cx + dx, cy + dy);
    for (const stop of theme.gradient.stops) {
      try {
        overlay.addColorStop(Math.min(1, Math.max(0, stop.position)), stop.color);
      } catch {
        // Invalid stops are skipped; the palette gradient already shows.
      }
    }
    ctx.fillStyle = overlay;
    ctx.fillRect(0, 0, w, h);
    // Lens-inspired ribbon geometry with the derived palette.
    const ribbon = (offset: number, color1: string, color2: string) => {
      const contour = new Path2D();
      contour.moveTo(-w * 0.1, h * (0.98 + offset));
      contour.bezierCurveTo(w * 0.13, h * (0.39 + offset), w * 0.48, h * (0.86 + offset), w * 1.1, h * (-0.32 + offset));
      const shape = new Path2D(contour);
      shape.lineTo(w * 1.15, h * 1.4);
      shape.lineTo(-w * 0.1, h * 1.4);
      shape.closePath();
      const g = ctx.createLinearGradient(w * 0.05, h * 0.1, w * 0.87, h * 0.92);
      g.addColorStop(0, color1);
      g.addColorStop(0.48, color2);
      g.addColorStop(1, p[5]);
      ctx.save();
      ctx.shadowColor = rgba(theme.tint, theme.dark ? 0.18 : 0.12);
      ctx.shadowBlur = 27 * dpr;
      ctx.shadowOffsetY = -7 * dpr;
      ctx.fillStyle = g;
      ctx.fill(shape);
      ctx.restore();
      ctx.save();
      ctx.clip(shape);
      ctx.filter = `blur(${15 * dpr}px)`;
      ctx.strokeStyle = rgba(theme.highlight, theme.dark ? 0.14 : 0.28);
      ctx.lineWidth = 37 * dpr;
      ctx.stroke(contour);
      ctx.filter = 'none';
      ctx.strokeStyle = rgba(theme.highlight, 0.15);
      ctx.lineWidth = 1.2 * dpr;
      ctx.stroke(contour);
      const roll = ctx.createLinearGradient(0, h * (0.25 + offset), w * 0.7, h * (1.08 + offset));
      roll.addColorStop(0, '#ffffff00');
      roll.addColorStop(0.45, '#ffffff00');
      roll.addColorStop(0.72, rgba(theme.tint, 0.08));
      roll.addColorStop(1, rgba(theme.highlight, 0.11));
      ctx.fillStyle = roll;
      ctx.fill(shape);
      ctx.restore();
    };
    ribbon(-0.31, p[1], p[2]);
    ribbon(-0.10, p[2], p[3]);
    ribbon(0.18, p[3], p[4]);
    ribbon(0.44, p[4], p[5]);
    const glow = ctx.createRadialGradient(w * 0.12, h * 0.08, 0, w * 0.12, h * 0.08, w * 0.85);
    glow.addColorStop(0, rgba(theme.highlight, theme.dark ? 0.15 : 0.33));
    glow.addColorStop(1, '#ffffff00');
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, w, h);
  }) as ThemeArtwork;
  artwork.dispose = () => {
    unsubscribeImage?.();
    unsubscribeImage = undefined;
  };
  return artwork;
}
