/**
 * One page giving way to another under the same entry's head (a tab, or a link inside the page to
 * another of its tabs). The page motion pins the leaving page and sends its parent back to the top,
 * but under the head that parent (`.console-body`) does not scroll: the window's main area does.
 *
 * Call it on the leaving page once the motion has pinned it: the main area goes back to the top for
 * the page coming in (as it always did), and the leaving page stays at the frame that was on screen
 * while it fades, cut at the main area's bottom edge so it adds nothing to scroll.
 */
export function backToTopKeepingFrame(page: HTMLElement) {
  const main = page.closest<HTMLElement>('.app-main')
  const scrolled = main?.scrollTop ?? 0
  if (!main || scrolled <= 0) return
  const shown = main.getBoundingClientRect()
  const box = page.getBoundingClientRect()
  const inSight = Math.max(0, Math.min(page.offsetHeight, shown.bottom - box.top))
  page.style.top = `${(Number.parseFloat(page.style.top) || 0) - scrolled}px`
  page.style.height = `${inSight}px`
  page.style.overflow = 'hidden'
  main.scrollTop = 0
}
