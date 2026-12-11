import { expect, test, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, isolateAppearanceApis } from './plugin-manager-test-helpers'

/** NekoPower's switch in the titlebar, beside the brand that is its name. */

async function serveSwitch(page: Page, enabled: boolean) {
  await page.route('**/console/switches', (route) => route.fulfill({
    json: { success: true, switches: { enabled, flags: {}, gate: { ready: true }, capabilities: {}, model_images: { sees: true } } },
  }))
  await page.route('**/console/switch', (route) => {
    enabled = route.request().postDataJSON().enabled
    return route.fulfill({ json: { success: true } })
  })
}

const layout = (page: Page) => page.evaluate(() => {
  const box = (selector: string) => {
    const r = document.querySelector(selector)?.getBoundingClientRect()
    return r ? { left: r.left, right: r.right, top: r.top, height: r.height } : null
  }
  const pill = box('[data-testid="power-switch"]')!
  const line = document.querySelector('.titlebar-power__line')
  const lineShown = !!line && getComputedStyle(line).visibility === 'visible'
  const regionOf = (selector: string) => getComputedStyle(document.querySelector(selector)!).getPropertyValue('-webkit-app-region')
  return {
    width: innerWidth,
    pill,
    lineShown,
    line: lineShown ? box('.titlebar-power__line') : null,
    brand: document.querySelector('.titlebar-text')!.checkVisibility({ visibilityProperty: true }) ? box('.titlebar-text') : null,
    actions: box('.titlebar-actions')!,
    // What a press in the middle of the pill reaches.
    pressed: !!document.elementFromPoint((pill.left + pill.right) / 2, pill.top + pill.height / 2)?.closest('[data-testid="power-switch"]'),
    // The window is dragged by the titlebar, except by what is pressed.
    drags: [regionOf('.window-titlebar'), regionOf('[data-testid="power-switch"]')],
  }
})

// Off, with the line that says so; and never read, with the longest word there is in the pill.
for (const [locale, read] of [['en-US', true], ['es', true], ['es', false], ['zh-CN', true]] as const) {
  test(`stays whole and can be pressed in a window of any width (${locale}${read ? '' : ', not read'})`, async ({ page }) => {
    await isolateAppearanceApis(page)
    if (read) await serveSwitch(page, false)
    else await page.route('**/console/switches', (route) => route.fulfill({ status: 502, json: {} }))
    await page.addInitScript((language) => {
      localStorage.setItem('locale', language)
      // Every window button there can be: the titlebar at its fullest.
      ;(window as any).nekoWindowControl = { getPinState: async () => ({ ok: true, available: true, pinned: false }) }
    }, locale)
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.getByTestId('power-switch')).toBeEnabled({ enabled: read })
    await expect(page.getByTestId(read ? 'power-off' : 'power-error')).toBeVisible()
    await expect(page.locator('.titlebar-control--pin')).toBeVisible()
    for (const width of [1280, 1000, 800, 641, 600, 521, 480, 401, 400, 320]) {
      await page.setViewportSize({ width, height: 700 })
      await expect.poll(() => page.evaluate(() => innerWidth)).toBe(width)
      // The sidebar's width, and so the titlebar's left end, is moved there.
      await expect.poll(() => page.evaluate(() => document.querySelector('.titlebar-left')!.getAnimations().length)).toBe(0)
      // The line beside the switch is measured for the new width in the frame after.
      await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))))
      const at = await layout(page)
      const where = `${locale} ${width}`
      expect(at.pressed, where).toBe(true)
      expect(at.pill.left, where).toBeGreaterThanOrEqual(0)
      expect(at.pill.height, where).toBeGreaterThanOrEqual(28)
      expect(at.pill.right, where).toBeLessThanOrEqual(at.actions.left)
      expect(at.actions.right, where).toBeLessThanOrEqual(width)
      if (at.brand) expect(at.pill.left - at.brand.right, where).toBeGreaterThanOrEqual(8)
      // What off comes to: all of it, or none of it.
      if (at.line) expect(at.line.right, where).toBeLessThanOrEqual(at.actions.left)
      if (width === 1280) expect(at.lineShown, where).toBe(true)
      // (A warning may be cut short instead of going.)
      if (read && width <= 600) expect(at.lineShown, where).toBe(false)
      expect(at.drags, where).toEqual(['drag', 'no-drag'])
    }
  })
}

test('is switched on from the line beside it, and nothing on the page moves', async ({ page }) => {
  await isolateAppearanceApis(page)
  await serveSwitch(page, false)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const pill = page.getByTestId('power-switch')
  await expect(pill).toHaveAttribute('aria-checked', 'false')
  await expect(page.getByTestId('power-off')).toBeVisible()
  await expect(page.locator('.titlebar-left')).toHaveClass(/titlebar-left--off/)
  const places = () => page.evaluate(() => ['.app-main', '.console-head', '.titlebar-actions', '[data-testid="power-switch"]']
    .map((selector) => JSON.stringify(document.querySelector(selector)!.getBoundingClientRect())))
  await expect(page.locator('.console-head')).toBeVisible()
  const before = await places()
  await page.getByTestId('power-turn-on').click()
  await expect(pill).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('.titlebar-power__line')).toHaveCount(0)
  await expect(page.locator('.titlebar-left')).not.toHaveClass(/titlebar-left--off/)
  await page.mouse.move(640, 500)
  await expect.poll(places).toEqual(before)
  await pill.click()
  await expect(page.getByTestId('power-off')).toBeVisible()
  await page.mouse.move(640, 500)
  await expect.poll(places).toEqual(before)
})

test('keeps the keyboard where it is when the switch does not take, and hands it on when it does', async ({ page }) => {
  await isolateAppearanceApis(page)
  await serveSwitch(page, false)
  let refuse = true
  await page.route('**/console/switch', async (route) => {
    // Long enough for the browser to take the focus from a button that was disabled meanwhile.
    await new Promise((done) => setTimeout(done, 300))
    return refuse ? route.fulfill({ status: 502, json: { detail: { code: 'switch_failed' } } }) : route.fallback()
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  const pill = page.getByTestId('power-switch')
  const turnOn = page.getByTestId('power-turn-on')
  await turnOn.focus()
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('power-error')).toBeVisible()
  await expect(turnOn).toBeFocused()
  await pill.focus()
  await page.keyboard.press('Enter')
  await expect(pill).toHaveAttribute('aria-busy', 'true')
  await expect(page.getByTestId('power-error')).toHaveCount(0)
  await expect(page.getByTestId('power-error')).toBeVisible()
  await expect(pill).toBeFocused()
  refuse = false
  await turnOn.focus()
  await page.keyboard.press('Enter')
  await expect(pill).toHaveAttribute('aria-checked', 'true')
  await expect(pill).toBeFocused()
})
