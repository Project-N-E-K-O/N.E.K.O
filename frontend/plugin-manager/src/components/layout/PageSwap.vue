<template>
  <Transition :css="false" @enter="enter" @leave="leave" @enter-cancelled="enterCancelled">
    <slot />
  </Transition>
</template>

<script setup lang="ts">
/**
 * One whole page giving way to another (the sidebar's entries, and the pages opened from them):
 * no overlap and no movement, only opacity. The shell around stays where it is.
 *
 * 1. The new page is put on top of the old one at 1% (painted, not seen, not reachable) and left
 *    there until the screen runs smoothly again: a page that takes long to draw for the first time
 *    would otherwise stall the old one halfway out and pop in.
 * 2. The old page fades out where it stands (it speeds up as it goes), two or three frames stay
 *    empty, the new page fades in (quick at first). One step after the other, never on one clock:
 *    a stall in between delays what follows instead of overlapping the two pages.
 * 3. Chosen again meanwhile: the page on its way out goes at once, and only the last one chosen
 *    comes in. With reduced motion, or in a hidden window, the pages are swapped at once.
 *
 * Numbers are in PAGE_SWAP (shares of --nk-t-base); the two curves are --console-ease-exit and
 * --console-ease-enter (variables.css). Written down in redesign-lessons.md 八 and pr-pitfalls.md.
 */
import { motionSuppressed, pinInScrollport } from '@/motion/runtime'
import { mainBackToTop } from './tabScroll'

const PAGE_SWAP = { out: 0.28, gap: 0.1, gapMin: 34, in: 0.5, faint: 0.01, settleFrame: 34, settleWait: 700 }

type Leaving = { el: HTMLElement; done: () => void; fade?: Animation }
let leaving: Leaving[] = []
let run = 0

function timing() {
  const style = getComputedStyle(document.documentElement)
  const raw = style.getPropertyValue('--nk-t-base').trim()
  const base = raw.endsWith('ms') ? parseFloat(raw) : (parseFloat(raw) * 1000 || 300)
  return {
    out: Math.round(base * PAGE_SWAP.out),
    gap: Math.max(PAGE_SWAP.gapMin, Math.round(base * PAGE_SWAP.gap)),
    in: Math.round(base * PAGE_SWAP.in),
    exit: style.getPropertyValue('--console-ease-exit').trim() || 'ease-in',
    enter: style.getPropertyValue('--console-ease-enter').trim() || 'ease-out',
  }
}

function dropLeaving() {
  for (const page of leaving) {
    page.fade?.cancel()
    page.done()
  }
  leaving = []
}

function leave(element: Element, done: () => void) {
  const page = element as HTMLElement
  // Only the last page chosen comes in: one still on its way out goes at once.
  dropLeaving()
  if (motionSuppressed()) {
    // Swapped at once: the next page starts at the top all the same (the pin below would do it).
    mainBackToTop(page)
    done()
    return
  }
  // Held where it is seen (the scroll goes back to the top for the next page), out of reach.
  pinInScrollport(page)
  page.inert = true
  page.setAttribute('aria-hidden', 'true')
  page.style.zIndex = '0'
  leaving.push({ el: page, done })
}

function enterCancelled(element: Element) {
  // Chosen away from before it was fully in: it leaves from what is on screen now.
  const page = element as HTMLElement
  const opacity = getComputedStyle(page).opacity
  for (const animation of page.getAnimations?.() ?? []) animation.cancel()
  page.style.opacity = opacity
}

function enter(element: Element, done: () => void) {
  const page = element as HTMLElement
  const mine = ++run
  if (motionSuppressed() || !leaving.length || typeof page.animate !== 'function') {
    dropLeaving()
    done()
    return
  }
  const time = timing()
  page.style.position = 'relative'
  page.style.zIndex = '1'
  page.style.opacity = String(PAGE_SWAP.faint)
  page.inert = true
  let finished = false
  const finish = () => {
    if (finished) return
    finished = true
    // Chosen away from meanwhile: the page is on its way out now, and the next swap has it.
    if (mine !== run) return
    dropLeaving()
    for (const animation of page.getAnimations()) animation.cancel()
    page.style.removeProperty('opacity')
    page.style.removeProperty('position')
    page.style.removeProperty('z-index')
    page.inert = false
    done()
  }
  let started = false
  const start = () => {
    if (started || mine !== run) return
    started = true
    const fades = leaving.map((old) => {
      old.fade = old.el.animate(
        [{ opacity: getComputedStyle(old.el).opacity }, { opacity: 0 }],
        { duration: time.out, easing: time.exit, fill: 'forwards' },
      )
      return old.fade.finished
    })
    void Promise.all(fades).then(() => {
      if (mine !== run) return
      dropLeaving()
      const blankFrom = performance.now()
      let frames = 0
      const blank = () => {
        if (mine !== run) return
        frames += 1
        if (frames < 2 || performance.now() - blankFrom < time.gap) {
          requestAnimationFrame(blank)
          return
        }
        page.inert = false
        const fadeIn = page.animate(
          [{ opacity: PAGE_SWAP.faint }, { opacity: 1 }],
          { duration: time.in, easing: time.enter, fill: 'forwards' },
        )
        page.style.removeProperty('opacity')
        void fadeIn.finished.then(finish, () => {})
      }
      requestAnimationFrame(blank)
    }, () => {})
    // A window put in the background stops the animations: done all the same.
    setTimeout(finish, time.out + time.gap + time.in + 900)
  }
  // Wait for the screen to run smoothly: two frames at least, the last one under 34 ms.
  let frames = 0
  let last = performance.now()
  const settle = () => {
    if (started || mine !== run) return
    const now = performance.now()
    frames += 1
    if (frames >= 2 && now - last < PAGE_SWAP.settleFrame) {
      start()
      return
    }
    last = now
    requestAnimationFrame(settle)
  }
  requestAnimationFrame(settle)
  setTimeout(start, PAGE_SWAP.settleWait)
}
</script>
