// 读样式库的时长变量（晴窗、星辉各一套），读不到用兜底值；开了「减少动效」是 0
export function readCompactMotionMs(name: string, fallback: number): number {
  if (typeof window === 'undefined' || typeof window.getComputedStyle !== 'function') return fallback;
  if (prefersReducedMotion()) return 0;
  const raw = window.getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  if (!raw) return fallback;
  const value = Number.parseFloat(raw);
  if (!Number.isFinite(value)) return fallback;
  return raw.endsWith('ms') ? value : raw.endsWith('s') ? value * 1000 : value;
}

export function prefersReducedMotion(): boolean {
  return typeof window !== 'undefined'
    && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
}

export function readCompactEasing(): string {
  if (typeof window === 'undefined' || typeof window.getComputedStyle !== 'function') return 'ease';
  return window.getComputedStyle(document.documentElement).getPropertyValue('--nk-ease').trim() || 'ease';
}
