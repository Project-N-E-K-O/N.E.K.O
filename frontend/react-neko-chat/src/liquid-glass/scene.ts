/**
 * Theme-driven scene painter for the liquid-glass stage.
 *
 * Lens paints its demo artwork from fixed palettes. N.E.K.O instead paints
 * the *chat's own* background field — the same CSS custom properties the
 * theme package emits (--nts-chat-bg, --nts-chat-gradient, optional image) —
 * then layers the Lens ribbon technique on a palette derived from those
 * colors, so the WebGL scene and the CSS fallback show the same world.
 */

import type { Artwork, ScenePaintInfo } from './renderer';

export interface GlassSceneTheme {
  dark: boolean;
  /** Base fill color (chat.background). */
  background: string;
  /** Gradient stops parsed from chat.gradient. */
  gradient: { angle: number; stops: Array<{ color: string; position: number }> };
  /** Optional background image URL (chat.image). */
  image: string | null;
  /** Glass material fields (0-1) from the theme package. */
  refraction: number;
  dispersion: number;
  blur: number;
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
  refraction: 0.85,
  dispersion: 0.65,
  blur: 0.24,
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
  refraction: 0.8,
  dispersion: 0.55,
  blur: 0.24,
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
  const match = /^linear-gradient\(\s*([\d.]+)deg\s*,\s*(.+)\)$/.exec(value.replace(/\s+/g, ' ').trim());
  if (!match) return null;
  const angle = Number(match[1]);
  if (!Number.isFinite(angle)) return null;
  const stops = splitTopLevel(match[2]).map(part => {
    const segments = part.split(/\s+(?![^(]*\))/);
    const color = segments[0] || part;
    const position = Number(segments[1]?.replace('%', ''));
    return {
      color,
      position: Number.isFinite(position) ? position / 100 : Number.NaN,
    };
  }).filter(stop => stop.position === stop.position); // drop NaN
  if (stops.length < 2) return null;
  return { angle, stops };
}

export function parseColor(value: string): Rgba | null {
  if (!value) return null;
  const hex = /^#(?:([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})?|([0-9a-f])([0-9a-f])([0-9a-f]))$/i.exec(value.trim());
  if (hex) {
    const r = parseInt(hex[1] ?? hex[5] + hex[5], 16);
    const g = parseInt(hex[2] ?? hex[6] + hex[6], 16);
    const b = parseInt(hex[3] ?? hex[7] + hex[7], 16);
    // hex[4] is already the full two-digit alpha — doubling it produced
    // values far above 1 (#8080 → 129).
    const a = hex[4] ? parseInt(hex[4], 16) / 255 : 1;
    return { r, g, b, a };
  }
  const rgb = /^rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s/]+([\d.%]+))?\s*\)$/.exec(value.replace(/\s+/g, ' ').trim());
  if (rgb) {
    const a = rgb[4] === undefined ? 1 : rgb[4].endsWith('%') ? Number(rgb[4].slice(0, -1)) / 100 : Number(rgb[4]);
    return { r: Number(rgb[1]), g: Number(rgb[2]), b: Number(rgb[3]), a: Number.isFinite(a) ? a : 1 };
  }
  return null;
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

/** Parse the theme's glass material out of the CSS custom properties. */
export function readGlassSceneTheme(root: Document | HTMLElement = document): GlassSceneTheme {
  const style = getComputedStyle(root instanceof Document ? root.documentElement : root);
  const dark = root instanceof Document
    ? root.documentElement.dataset.theme === 'dark'
    : root.closest?.('[data-theme="dark"]') !== null;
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
  return {
    dark,
    background,
    gradient,
    image,
    refraction: numberVar('--nts-glass-thickness', fallback.refraction),
    dispersion: numberVar('--nts-glass-dispersion', fallback.dispersion),
    blur: numberVar('--nts-glass-fog', fallback.blur),
  };
}

const imageCache = new Map<string, HTMLImageElement>();

function loadImage(src: string, onLoad: () => void): HTMLImageElement | null {
  const cached = imageCache.get(src);
  if (cached?.complete && cached.naturalWidth > 0) return cached;
  if (!cached) {
    const image = new Image();
    image.decoding = 'async';
    image.addEventListener('load', onLoad, { once: true });
    image.src = src;
    imageCache.set(src, image);
  }
  return null;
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
 * overlay, then the Lens ribbon/glow technique over the derived palette.
 */
export function paintThemeScene(theme: GlassSceneTheme, onImageLoad?: () => void): Artwork {
  return (ctx: CanvasRenderingContext2D, { width: w, height: h, dpr }: ScenePaintInfo) => {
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
    // Optional theme background image, drawn cover-fit beneath the ribbons.
    if (theme.image && onImageLoad) {
      const image = loadImage(theme.image, onImageLoad);
      if (image) {
        const scale = Math.max(w / image.naturalWidth, h / image.naturalHeight);
        const iw = image.naturalWidth * scale;
        const ih = image.naturalHeight * scale;
        ctx.drawImage(image, (w - iw) / 2, (h - ih) / 2, iw, ih);
      }
    }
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
    // Lens ribbon technique, verbatim geometry with the derived palette.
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
      ctx.shadowColor = theme.dark ? '#0b23484a' : '#38486830';
      ctx.shadowBlur = 27 * dpr;
      ctx.shadowOffsetY = -7 * dpr;
      ctx.fillStyle = g;
      ctx.fill(shape);
      ctx.restore();
      ctx.save();
      ctx.clip(shape);
      ctx.filter = `blur(${15 * dpr}px)`;
      ctx.strokeStyle = theme.dark ? '#bce9ff24' : '#ffffff45';
      ctx.lineWidth = 37 * dpr;
      ctx.stroke(contour);
      ctx.filter = 'none';
      ctx.strokeStyle = '#ffffff25';
      ctx.lineWidth = 1.2 * dpr;
      ctx.stroke(contour);
      const roll = ctx.createLinearGradient(0, h * (0.25 + offset), w * 0.7, h * (1.08 + offset));
      roll.addColorStop(0, '#ffffff00');
      roll.addColorStop(0.45, '#ffffff00');
      roll.addColorStop(0.72, '#324e7e13');
      roll.addColorStop(1, '#ffffff1c');
      ctx.fillStyle = roll;
      ctx.fill(shape);
      ctx.restore();
    };
    ribbon(-0.31, p[1], p[2]);
    ribbon(-0.10, p[2], p[3]);
    ribbon(0.18, p[3], p[4]);
    ribbon(0.44, p[4], p[5]);
    const glow = ctx.createRadialGradient(w * 0.12, h * 0.08, 0, w * 0.12, h * 0.08, w * 0.85);
    glow.addColorStop(0, theme.dark ? '#ffffff26' : '#ffffff55');
    glow.addColorStop(1, '#ffffff00');
    ctx.fillStyle = glow;
    ctx.fillRect(0, 0, w, h);
  };
}
