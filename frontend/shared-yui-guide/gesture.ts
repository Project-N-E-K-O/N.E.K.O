// Sample displacement in screen coordinates so dragging across window boundaries
// does not register a direction change. Small moves accumulate until the next sample.
const DEFAULT_INTERRUPT_SHAKE_WINDOW_MS = 1100
const DEFAULT_INTERRUPT_SHAKE_MIN_DISTANCE = 50
const DEFAULT_INTERRUPT_SHAKE_MIN_SPAN_MS = 600
const DEFAULT_INTERRUPT_SHAKE_MIN_SUSTAINED_SPEED = 1100
const DEFAULT_INTERRUPT_SHAKE_REQUIRED_REVERSALS = 8
const DEFAULT_INTERRUPT_SHAKE_REVERSE_DOT_THRESHOLD = 0

type InterruptShakeVector = {
  dx: number
  dy: number
  distance: number
}

type InterruptShakeMotion = {
  lastX: number | null
  lastY: number | null
  lastAt: number
  lastVector: InterruptShakeVector | null
  reversals: Array<{ at: number; distance: number }>
}

export function createInterruptShakeMotion(): InterruptShakeMotion {
  return {
    lastX: null,
    lastY: null,
    lastAt: 0,
    lastVector: null,
    reversals: [],
  }
}

function isInterruptShakeReversal(previousVector: InterruptShakeVector | null, currentVector: InterruptShakeVector) {
  if (!previousVector) {
    return false
  }

  const denominator = previousVector.distance * currentVector.distance
  if (!Number.isFinite(denominator) || denominator <= 0) {
    return false
  }

  const dot = (
    previousVector.dx * currentVector.dx
    + previousVector.dy * currentVector.dy
  ) / denominator
  return Number.isFinite(dot) && dot <= DEFAULT_INTERRUPT_SHAKE_REVERSE_DOT_THRESHOLD
}

function isInterruptShakeReady(reversals: Array<{ at: number; distance: number }>) {
  if (reversals.length < DEFAULT_INTERRUPT_SHAKE_REQUIRED_REVERSALS) {
    return false
  }

  const first = reversals[0]
  const last = reversals[reversals.length - 1]
  if (!first || !last) {
    return false
  }
  const spanMs = last.at - first.at
  if (!Number.isFinite(spanMs) || spanMs < DEFAULT_INTERRUPT_SHAKE_MIN_SPAN_MS) {
    return false
  }

  const totalDistance = reversals.slice(1).reduce((sum, item) => sum + item.distance, 0)
  const sustainedSpeed = totalDistance / Math.max(0.001, spanMs / 1000)
  return sustainedSpeed >= DEFAULT_INTERRUPT_SHAKE_MIN_SUSTAINED_SPEED
}


export function getInterruptShakePoint(
  event: Pick<MouseEvent, 'screenX' | 'screenY' | 'clientX' | 'clientY'>,
  now: number,
) {
  const screen = Number.isFinite(event.screenX) && Number.isFinite(event.screenY)
  return {
    x: screen ? event.screenX : event.clientX,
    y: screen ? event.screenY : event.clientY,
    at: now,
  }
}

export function trackInterruptShakeMotion(
  motion: InterruptShakeMotion,
  point: ReturnType<typeof getInterruptShakePoint>,
  onReversal?: (streak: number) => void,
): InterruptShakeVector | null {
  if (
    motion.lastX === null || motion.lastY === null
    || !Number.isFinite(motion.lastX) || !Number.isFinite(motion.lastY)
  ) {
    motion.lastX = point.x
    motion.lastY = point.y
    motion.lastAt = point.at
    return null
  }

  const dx = point.x - motion.lastX
  const dy = point.y - motion.lastY
  const distance = Math.hypot(dx, dy)
  if (!Number.isFinite(distance) || distance < DEFAULT_INTERRUPT_SHAKE_MIN_DISTANCE) return null

  const vector = { dx, dy, distance }
  let shakeReady = false
  if (point.at > motion.lastAt && isInterruptShakeReversal(motion.lastVector, vector)) {
    const cutoff = point.at - DEFAULT_INTERRUPT_SHAKE_WINDOW_MS
    motion.reversals = motion.reversals.filter((item) => item.at >= cutoff)
    motion.reversals.push({ at: point.at, distance })
    onReversal?.(motion.reversals.length)
    shakeReady = isInterruptShakeReady(motion.reversals)
  }

  motion.lastX = point.x
  motion.lastY = point.y
  motion.lastAt = point.at
  motion.lastVector = vector
  return shakeReady ? vector : null
}
