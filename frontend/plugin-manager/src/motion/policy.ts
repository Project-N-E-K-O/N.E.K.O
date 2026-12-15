/** Semantic presets aligned with 晴窗与星辉 (00-design-language.md §3).
 *
 * 晴窗（日间）：漫、缓、从下浮起，无回弹（--nk-ease: .45,.05,.25,1）。
 * 星辉（夜间）：点、快起慢收、面板/卡片出现不位移（--nk-rise-shift: 0）。
 */
export const motionPolicy = {
  easing: 'cubic-bezier(0.45, 0.05, 0.25, 1)',
  darkEasing: 'cubic-bezier(0.1, 0.8, 0.2, 1)',
  exitEasing: 'cubic-bezier(0.45, 0.05, 0.25, 1)',
  quickDuration: 140,
  darkQuickDuration: 90,
  staggerStep: 24,
  /** Grid/list item stagger cap (upstream: 7 × 18ms). Not the CSS
   * `--motion-stagger-max`, which caps the filter bar's chip cascade. */
  maxDelay: 120,
  maxItems: 12,
  /** Shared layout motion when a grid's column count changes or its width
   * steps; mirrors `--motion-duration-layout` / `--motion-ease-layout`. */
  reflowDuration: 480,
  reflowEasing: 'cubic-bezier(0.32, 0.72, 0, 1)',
  /** Per-item delay in reading order, so the grid moves as a wave. */
  reflowStagger: 16,
  reflowMaxDelay: 96,
  /** Width change within one resize observation that counts as a step. Above
   * the per-frame change of the sidebar transition or a dragged window edge
   * (≈50px), below the narrowest drawer (320px). */
  reflowStep: 120,
  largeList: 80,
} as const

export const motionPresets = {
  /* No vertical travel on page swaps: avoids transient scrollbar flash. */
  page: { duration: 260, darkDuration: 150, distance: 0, scale: 1, opacity: 0 },
  section: { duration: 360, darkDuration: 180, distance: 14, scale: 1, opacity: 0 },
  card: { duration: 360, darkDuration: 180, distance: 14, scale: 1, opacity: 0 },
  item: { duration: 260, darkDuration: 140, distance: 8, scale: 1, opacity: 0 },
  quiet: { duration: 200, darkDuration: 90, distance: 4, scale: 1, opacity: 0 },
} as const

export type MotionPreset = keyof typeof motionPresets

export function isStellarDarkTheme(): boolean {
  return typeof document !== 'undefined' && document.documentElement?.getAttribute('data-theme') === 'dark'
}

export function staggerDelay(index = 0) {
  return Math.min(Math.max(0, index) * motionPolicy.staggerStep, motionPolicy.maxDelay)
}

export function presetTiming(preset: MotionPreset, leaving = false): { duration: number; easing: string } {
  const dark = isStellarDarkTheme()
  if (leaving) {
    return {
      duration: dark ? motionPolicy.darkQuickDuration : motionPolicy.quickDuration,
      easing: dark ? motionPolicy.darkEasing : motionPolicy.exitEasing,
    }
  }
  const spec = motionPresets[preset]
  return {
    duration: dark ? spec.darkDuration : spec.duration,
    easing: dark ? motionPolicy.darkEasing : motionPolicy.easing,
  }
}

export function motionFrames(preset: MotionPreset, leaving = false): Keyframe[] {
  const spec = motionPresets[preset]
  const dark = isStellarDarkTheme()
  // 总纲 3.1 / 3.2：星辉面板与内容出现不位移（--nk-rise-shift: 0），晴窗浮起。
  const distance = dark ? 0 : spec.distance
  const from: Keyframe = { opacity: spec.opacity }
  const to: Keyframe = { opacity: 1 }
  if (distance !== 0 || spec.scale !== 1) {
    from.transform = `translate3d(0, ${leaving ? -distance : distance}px, 0) scale(${spec.scale})`
    to.transform = 'translate3d(0, 0, 0) scale(1)'
  } else if (dark && !leaving) {
    from.filter = 'brightness(0.65)'
    to.filter = 'brightness(1)'
  }
  return leaving ? [to, from] : [from, to]
}

/**
 * One tab's page giving way to another under the same head (pr-pitfalls.md「切页签、进出详情时，
 * 新旧两层叠着反向各挪一截」): the old page fades where it is during the first `out` share of
 * `--nk-t-base`, faster and faster; the new one is there from the first frame, brightening from
 * `from` while it slides in from the side of its tab, fast at first and soon still. Only the new
 * one moves; the shift is `--nk-t-base` / 30, kept within 4 to 12px (晴窗 12, 星辉 5). The curves
 * are the console's (`--console-ease-exit` / `--console-ease-enter`, shared with PageSwap).
 */
export const SIDE_SWAP = { out: 0.3, from: 0.35, shiftDivisor: 30, shiftMin: 4, shiftMax: 12 } as const

export function sideSwapMotion(leaving: boolean, direction: number): { frames: Keyframe[]; timing: { duration: number; easing: string } } {
  const style = getComputedStyle(document.documentElement)
  const raw = style.getPropertyValue('--nk-t-base').trim()
  const base = raw.endsWith('ms') ? parseFloat(raw) : (parseFloat(raw) * 1000 || 300)
  if (leaving) {
    return {
      frames: [{ opacity: 1 }, { opacity: 0 }],
      timing: { duration: Math.round(base * SIDE_SWAP.out), easing: style.getPropertyValue('--console-ease-exit').trim() || 'ease-in' },
    }
  }
  const sign = Math.sign(direction)
  const shift = Number.isFinite(sign) && sign !== 0
    ? Math.min(SIDE_SWAP.shiftMax, Math.max(SIDE_SWAP.shiftMin, base / SIDE_SWAP.shiftDivisor)) * sign
    : 0
  return {
    frames: shift !== 0
      ? [
          { opacity: SIDE_SWAP.from, transform: `translate3d(${shift}px, 0, 0)` },
          { opacity: 1, transform: 'translate3d(0, 0, 0)' },
        ]
      : [{ opacity: SIDE_SWAP.from }, { opacity: 1 }],
    timing: { duration: Math.round(base), easing: style.getPropertyValue('--console-ease-enter').trim() || 'ease-out' },
  }
}

