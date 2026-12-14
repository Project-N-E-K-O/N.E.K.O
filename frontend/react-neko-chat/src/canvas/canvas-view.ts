import type { CanvasView } from './contracts';

// The desk owns the camera. A display is only a clipped projection of it.
export function screenToCanvas(point: { x: number; y: number }, view?: CanvasView) {
  return { x: (point.x - (view?.x || 0)) / (view?.zoom || 1), y: (point.y - (view?.y || 0)) / (view?.zoom || 1) };
}
export function canvasBounds(bounds: { x: number; y: number; width: number; height: number } | undefined, view?: CanvasView) {
  return bounds && { ...screenToCanvas(bounds, view), width: bounds.width / (view?.zoom || 1), height: bounds.height / (view?.zoom || 1) };
}
