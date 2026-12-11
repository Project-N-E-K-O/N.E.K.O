/**
 * One page giving way to another under the same entry's head (a tab, or a link inside the page to
 * another of its tabs). The page motion pins the leaving page and sends its parent back to the top,
 * but under the head that parent (`.console-body`) does not scroll: the window's main area does.
 *
 * `rememberFrame` runs before the motion takes the leaving page out of the flow (`@before-leave`):
 * where the main area stood and where the page was seen. `backToTopKeepingFrame` runs once the motion
 * has pinned it (`@leave`, after the motion's own): the main area goes back to the top for the page
 * coming in (as it always did), and the leaving page stays at the frame that was on screen while it
 * fades, cut at the main area's bottom edge so it adds nothing to scroll. With the motion suppressed
 * (reduced motion, a hidden window) the page is already gone by then: only the scroll goes back.
 */
type Frame = { main: HTMLElement; scrolled: number; seenTop: number }
const frames = new WeakMap<Element, Frame>()

export function rememberFrame(page: Element) {
  const main = page.closest<HTMLElement>('.app-main')
  if (main) frames.set(page, { main, scrolled: main.scrollTop, seenTop: page.getBoundingClientRect().top })
}

export function backToTopKeepingFrame(page: Element) {
  const frame = frames.get(page)
  frames.delete(page)
  if (!frame || frame.scrolled <= 0) return
  const { main, seenTop } = frame
  if (!(page instanceof HTMLElement) || !page.isConnected) {
    main.scrollTop = 0
    return
  }
  const inSight = Math.max(0, Math.min(page.offsetHeight, main.getBoundingClientRect().bottom - seenTop))
  main.scrollTop = 0
  // Back where it was seen, whatever the scroll did to it meanwhile.
  const top = Number.parseFloat(page.style.top) || 0
  page.style.top = `${top + seenTop - page.getBoundingClientRect().top}px`
  page.style.height = `${inSight}px`
  page.style.overflow = 'hidden'
}

/** A whole page swapped at once (the motion suppressed): the next one starts at the top as well. */
export function mainBackToTop(page: Element) {
  const main = page.closest<HTMLElement>('.app-main')
  if (main) main.scrollTop = 0
}
