import { afterAll } from 'vitest'

/**
 * Setup for every test file: once the file is over, the timers it left armed are dropped.
 *
 * Unmounting the app under test does not end everything it started. An ElMessage toast is
 * mounted on document.body with a 3s auto-close timer, an animation settles itself some
 * hundred milliseconds later, a copied label resets after a moment. The worker outlives
 * happy-dom for a while, so such a timer can still fire with `document` and
 * `requestAnimationFrame` gone. Every test has passed by then, and the run fails all the
 * same, on an unhandled error, every so often.
 */
type Timer = ReturnType<typeof setTimeout>
type Arm = (...args: unknown[]) => Timer

const armed = new Set<Timer>()
const clear = globalThis.clearTimeout // Also ends an interval. Not a fake one: the file may end with those on.
const timers = globalThis as unknown as Record<'setTimeout' | 'setInterval', Arm>

for (const name of ['setTimeout', 'setInterval'] as const) {
  const arm = timers[name]
  const tracked: Arm = (...args) => {
    const timer = arm(...args)
    armed.add(timer)
    return timer
  }
  // Keeps what hangs on the function itself, such as the promisified form.
  timers[name] = Object.defineProperties(tracked, Object.getOwnPropertyDescriptors(arm))
}

export function dropLeftoverTimers() {
  armed.forEach((timer) => clear(timer))
  armed.clear()
}

// Registered before any hook of the test file, so it runs after all of them.
afterAll(dropLeftoverTimers)
