// @vitest-environment happy-dom
import { afterEach, describe, expect, it } from 'vitest'
import { backToTopKeepingFrame, mainBackToTop, rememberFrame } from './tabScroll'

/**
 * A tab giving way to another under its entry's head: the main area goes back to the top for the
 * page coming in (as it did before the head), the leaving page holds the frame that was on screen.
 */

const rect = (top: number, height: number) => ({ top, bottom: top + height, left: 0, right: 800, width: 800, height, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

/** The main area shows 54..954 of the window; the page sits 210px into its content, 2400px tall. */
function shell(scrolled: number) {
  const main = document.createElement('main')
  main.className = 'app-main'
  const body = document.createElement('div')
  const page = document.createElement('div')
  body.append(page)
  main.append(body)
  document.body.append(main)
  let scrollTop = scrolled
  Object.defineProperty(main, 'scrollTop', { get: () => scrollTop, set: (value: number) => { scrollTop = value }, configurable: true })
  main.getBoundingClientRect = () => rect(54, 900)
  // Where the page is drawn follows the scroll and its own `top` (once the motion has pinned it).
  page.getBoundingClientRect = () => rect(54 + 210 - scrollTop + (Number.parseFloat(page.style.top) || 0) - 30, 2400)
  Object.defineProperty(page, 'offsetHeight', { value: 2400, configurable: true })
  return { main, page }
}

afterEach(() => { document.body.innerHTML = '' })

describe('a tab giving way to another under its head', () => {
  it('sends the main area back to the top and holds the leaving page where it was seen', () => {
    const { main, page } = shell(700)
    page.style.top = '30px' // as the motion pins it: at its place in the body, which does not scroll
    rememberFrame(page)
    const seen = page.getBoundingClientRect().top
    backToTopKeepingFrame(page)
    expect(main.scrollTop).toBe(0)
    expect(page.getBoundingClientRect().top).toBe(seen)
    // Only what was in sight (down to the main area's bottom edge): nothing more to scroll.
    expect(page.style.height).toBe(`${954 - seen}px`)
    expect(page.style.overflow).toBe('hidden')
  })

  it('still goes back to the top when the leaving page was taken out at once (reduced motion)', () => {
    const { main, page } = shell(800)
    rememberFrame(page)
    page.remove() // the suppressed motion is done at once: Vue takes the page out before the next hook
    backToTopKeepingFrame(page)
    expect(main.scrollTop).toBe(0)
  })

  it('leaves a page at the top as it is', () => {
    const { main, page } = shell(0)
    page.style.top = '30px'
    rememberFrame(page)
    backToTopKeepingFrame(page)
    expect(main.scrollTop).toBe(0)
    expect(page.style.top).toBe('30px')
    expect(page.style.height).toBe('')
  })

  it('does nothing outside the console’s main area', () => {
    const page = document.createElement('div')
    page.style.top = '12px'
    document.body.append(page)
    rememberFrame(page)
    backToTopKeepingFrame(page)
    mainBackToTop(page)
    expect(page.style.top).toBe('12px')
  })
})

describe('a whole page swapped at once', () => {
  it('starts the next one at the top', () => {
    const { main, page } = shell(500)
    mainBackToTop(page)
    expect(main.scrollTop).toBe(0)
  })
})
