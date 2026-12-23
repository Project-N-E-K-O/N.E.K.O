// Both surfaces permit synthetic tutorial clicks. Each host checks its own
// skip controls, movement events and forwarded activations before calling us.
export function blockGuideInteraction(event: Event): void {
  if (event.isTrusted === false) return
  if (event.cancelable !== false) event.preventDefault?.()
  event.stopImmediatePropagation?.()
  event.stopPropagation?.()
}

/** Touch and wheel listeners on window/document must not be implicitly passive. */
export function setGuideCaptureListeners(
  target: EventTarget,
  types: readonly string[],
  listener: EventListener,
  enabled: boolean,
): void {
  for (const type of types) {
    if (enabled) {
      const options = type.startsWith('touch') || type === 'wheel'
        ? { capture: true, passive: false } : true
      target.addEventListener(type, listener, options)
    } else {
      target.removeEventListener(type, listener, true)
    }
  }
}
