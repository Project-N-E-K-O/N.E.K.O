/** Told to a window that is there: come to the front (as static/common_dialogs.js has it). */
const RESTORE_WINDOW = 'neko:restore-window'

/** To the front. On the desktop `focus()` does nothing to another window: only the shell raises one, and a window asks it for itself. */
export function front(window_: Window): void {
  window_.postMessage({ type: RESTORE_WINDOW }, window.location.origin)
  window_.focus()
}

/** Has this window come when it is asked for, the console and the agency alike: by what opened it (the main page has another origin) or by one of its own. */
export function comeWhenAsked(): void {
  window.addEventListener('message', async (event) => {
    if (event.data?.type !== RESTORE_WINDOW) return
    if (event.origin !== window.location.origin && !(event.source && event.source === window.opener)) return
    try {
      await window.nekoWindowControl?.restore?.()
    } catch {
      // The shell of another version: it stays where it is.
    }
  })
}
