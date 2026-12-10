// @vitest-environment happy-dom
import { afterEach, describe, expect, it } from 'vitest'
import { backToTopKeepingFrame } from './tabScroll'

/**
 * A tab giving way to another under its entry's head: the main area goes back to the top for the
 * page coming in (as it did before the head), the leaving page holds the frame that was on screen.
 */

const rect = (top: number, height: number) => ({ top, bottom: top + height, left: 0, right: 800, width: 800, height, x: 0, y: top, toJSON: () => ({}) }) as DOMRect

function shell(scrolled: number) {
  const main = document.createElement('main')
  main.className = 'app-main'
  const body = document.createElement('div')
  const page = document.createElement('div')
  body.append(page)
  main.append(body)
  document.body.append(main)
  main.scrollTop = scrolled
  Object.defineProperty(main, 'scrollTop', { value: scrolled, writable: true, configurable: true })
  // The main area shows 54..954 of the window; the leaving page is pinned 30px into the body.
  main.getBoundingClientRect = () => rect(54, 900)
  page.getBoundingClientRect = () => rect(54 + 180 + 30 - scrolled, 2400)
  Object.defineProperty(page, 'offsetHeight', { value: 2400, configurable: true })
  page.style.position = 'absolute'
  page.style.top = '30px'
  return { main, page }
}

afterEach(() => { document.body.innerHTML = '' })

describe('a tab giving way to another under its head', () => {
  it('sends the main area back to the top and holds the leaving page where it was seen', () => {
    const { main, page } = shell(700)
    const before = page.getBoundingClientRect().top
    backToTopKeepingFrame(page)
    expect(main.scrollTop).toBe(0)
    // Moved up by what was scrolled: on screen it stays at `before` once the content is back at the top.
    expect(page.style.top).toBe('-670px')
    // Only what was in sight (down to the main area's bottom edge): nothing more to scroll.
    expect(page.style.height).toBe(`${954 - before}px`)
    expect(page.style.overflow).toBe('hidden')
  })

  it('leaves a page at the top as it is', () => {
    const { main, page } = shell(0)
    backToTopKeepingFrame(page)
    expect(main.scrollTop).toBe(0)
    expect(page.style.top).toBe('30px')
    expect(page.style.height).toBe('')
  })

  it('does nothing outside the console’s main area', () => {
    const page = document.createElement('div')
    page.style.top = '12px'
    document.body.append(page)
    backToTopKeepingFrame(page)
    expect(page.style.top).toBe('12px')
  })
})
