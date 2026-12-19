/** Local coordinates only. The Electron host owns virtual screen and crop transforms. */
export type GuideRect = Pick<DOMRect, 'left' | 'top' | 'width' | 'height'>

export function measureGuideTarget(element: Element | null): DOMRect | null {
  const rect = element && typeof element.getBoundingClientRect === 'function'
    ? element.getBoundingClientRect() : null
  return rect && rect.width > 0 && rect.height > 0 ? rect : null
}

export function guideTargetCenter(rect: GuideRect) {
  return { x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }
}

/** A negative padding produces a spotlight inset. Preserve subpixel precision
 * for the global overlay. A local SVG mask instead needs outward rounding and
 * viewport clipping, including zero-sized cutouts for offscreen targets.
 */
export function spotlightBounds(
  rect: GuideRect,
  padding: number,
  viewport?: { width: number; height: number },
): GuideRect {
  const x = rect.left - padding
  const y = rect.top - padding
  if (!viewport) {
    return {
      left: x,
      top: y,
      width: Math.max(0, rect.width + padding * 2),
      height: Math.max(0, rect.height + padding * 2),
    }
  }
  const left = Math.max(0, Math.floor(x))
  const top = Math.max(0, Math.floor(y))
  const right = Math.min(viewport.width, Math.ceil(rect.left + rect.width + padding))
  const bottom = Math.min(viewport.height, Math.ceil(rect.top + rect.height + padding))
  return { left, top, width: Math.max(0, right - left), height: Math.max(0, bottom - top) }
}
