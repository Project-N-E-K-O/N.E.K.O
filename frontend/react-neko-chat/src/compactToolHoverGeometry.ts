type Bounds = Pick<DOMRectReadOnly, 'left' | 'top' | 'right' | 'bottom'>;

const TOOL_ROW_HOVER_BOTTOM_PADDING = 12;

function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(value, max));
}

export function isPointInCompactInputPill(x: number, y: number, bounds: Bounds): boolean {
  const radius = Math.min(bounds.right - bounds.left, bounds.bottom - bounds.top) / 2;
  if (radius <= 0) return false;
  const centerX = clamp(x, bounds.left + radius, bounds.right - radius);
  const centerY = clamp(y, bounds.top + radius, bounds.bottom - radius);
  return Math.hypot(x - centerX, y - centerY) <= radius;
}

export function isPointInCompactToolRowHoverRegion(
  x: number,
  y: number,
  frame: Bounds,
  row: Bounds,
): boolean {
  return row.bottom > row.top && frame.right > frame.left
    && x >= frame.left && x <= frame.right
    && y >= frame.bottom && y <= row.bottom + TOOL_ROW_HOVER_BOTTOM_PADDING;
}
