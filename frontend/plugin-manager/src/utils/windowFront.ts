import { isLoopbackOrigin } from '@/powerDeepLink'

/** Told to a window that is there: come to the front (as static/common_dialogs.js has it). */
const RESTORE_WINDOW = 'neko:restore-window'

/** To the front. On the desktop `focus()` does nothing to another window: only the shell raises one, and a window asks it for itself. */
export function front(window_: Window): void {
  window_.postMessage({ type: RESTORE_WINDOW }, window.location.origin)
  window_.focus()
}

/**
 * The main page has another origin: another port of this machine. `window.opener` alone does not tell it: opened again by
 * its name, a window has whoever did so last for its opener, and the main page goes on asking the one it opened first.
 */
function mayAsk({ source, origin }: MessageEvent): boolean {
  if (source && source === window.opener) return true
  if (isLoopbackOrigin(origin) && isLoopbackOrigin(window.location.origin)) return true
  try {
    return new URL(origin).hostname === window.location.hostname
  } catch {
    return false
  }
}

/** Has the shell raise this window. In a browser it stays where it is. */
export async function come(): Promise<void> {
  try {
    await window.nekoWindowControl?.restore?.()
  } catch {
    // The shell of another version: it stays where it is.
  }
}

/** Has this window come when it is asked for, the console and the agency alike. */
export function comeWhenAsked(): void {
  window.addEventListener('message', (event) => {
    if (event.data?.type === RESTORE_WINDOW && mayAsk(event)) void come()
  })
}
