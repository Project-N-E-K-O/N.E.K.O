import { expect, type Page } from '@playwright/test'
import { placeAsk } from '../components/power/colony/useAskPlacement'

/** Move through the real keyboard handler, after the authoritative host layout has arrived. */
export async function moveFamiliar(page: Page, id: string, target: { x: number; y: number }) {
  await page.locator(`[data-cat="${id}"]`).evaluate(async (el: HTMLElement, target) => {
    for (const [axis, property, backward, forward] of [
      ['x', 'left', 'ArrowLeft', 'ArrowRight'],
      ['y', 'top', 'ArrowUp', 'ArrowDown'],
    ] as const) {
      for (let step = 0; step < 40; step++) {
        const current = parseFloat(el.style[property]) / 100
        if (Math.abs(current - target[axis]) < 0.016) break
        el.dispatchEvent(
          new KeyboardEvent('keydown', {
            key: current > target[axis] ? backward : forward,
            bubbles: true,
          })
        )
        await Promise.resolve()
      }
    }
  }, target)
}

/** Apply simultaneous obstacles in one render so there is no intermediate valid card position. */
export async function moveFamiliars(page: Page, targets: Record<string, { x: number; y: number }>) {
  await page.evaluate((targets) => {
    for (const [id, target] of Object.entries(targets)) {
      const el = document.querySelector<HTMLElement>(`[data-cat="${id}"]`)!
      for (const [axis, property, backward, forward] of [
        ['x', 'left', 'ArrowLeft', 'ArrowRight'],
        ['y', 'top', 'ArrowUp', 'ArrowDown'],
      ] as const) {
        const steps = Math.round((target[axis] - parseFloat(el.style[property]) / 100) / 0.03)
        for (let step = 0; step < Math.abs(steps); step++)
          el.dispatchEvent(
            new KeyboardEvent('keydown', { key: steps < 0 ? backward : forward, bubbles: true })
          )
      }
    }
  }, targets)
}

/** Calculate whether the actual rendered geometry offers a fresh card position. */
export async function availableCardSpot(page: Page, id: string) {
  const facts = await page.locator(`[data-cat="${id}"]`).evaluate((cat: HTMLElement, id) => {
    const host = cat.closest<HTMLElement>('[data-territory]')!,
      rect = host.getBoundingClientRect()
    const local = (el: Element) => {
      const box = el.getBoundingClientRect()
      return {
        left: box.left - rect.left,
        right: box.right - rect.left,
        top: box.top - rect.top,
        bottom: box.bottom - rect.top,
      }
    }
    const anchor = local(cat)
    const bubble = [...host.querySelectorAll<HTMLElement>('[data-ask-of]')]
      .find((el) => el.dataset.askOf === id)!
      .querySelector<HTMLElement>('[data-ask-bubble]')!
    const blockers = [
      ...host
        .closest('[data-testid="colony-field"]')!
        .querySelectorAll<HTMLElement>(
          '[data-cat], [data-ask-label], [data-ask-fallback], .land-name'
        ),
    ]
      .filter(
        (el) =>
          el.dataset.cat !== id &&
          el.dataset.askLabel !== id &&
          el.dataset.askFallback !== id &&
          el.offsetWidth &&
          getComputedStyle(el).visibility !== 'hidden'
      )
      .map(local)
    return {
      anchor: {
        x: (anchor.left + anchor.right) / 2,
        y: (anchor.top + anchor.bottom) / 2,
        leader: cat.classList.contains('cat--lead'),
      },
      box: { width: bubble.offsetWidth, height: bubble.offsetHeight },
      bounds: { width: host.clientWidth, height: host.clientHeight },
      blockers,
    }
  }, id)
  return (
    placeAsk(facts.anchor, facts.box, facts.bounds, facts.blockers) ??
    placeAsk(facts.anchor, facts.box, facts.bounds, facts.blockers, 128)
  )
}

/** Observe a real placement measurement rather than sleeping for a guessed sampling period. */
export async function waitForPlacementSample(page: Page) {
  const probe = await page.evaluateHandle(() => {
    let count = 0
    const original = Element.prototype.getBoundingClientRect
    Element.prototype.getBoundingClientRect = function () {
      if (this.hasAttribute('data-territory')) count++
      return original.call(this)
    }
    return {
      count: () => count,
      restore: () => {
        Element.prototype.getBoundingClientRect = original
      },
    }
  })
  try {
    await expect.poll(() => probe.evaluate((probe) => probe.count())).toBeGreaterThan(0)
  } finally {
    await probe.evaluate((probe) => probe.restore())
    await probe.dispose()
  }
}

export async function relativeCardRect(page: Page, id: string) {
  return page.locator(`[data-ask-of="${id}"] [data-ask-bubble]`).evaluate((el) => {
    const box = el.getBoundingClientRect(),
      host = el.closest('[data-territory]')!.getBoundingClientRect()
    return {
      left: box.left - host.left,
      top: box.top - host.top,
      right: box.right - host.left,
      bottom: box.bottom - host.top,
    }
  })
}
