import { expect, test, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, isolateAppearanceApis } from './plugin-manager-test-helpers'
import { installSettingsFixture } from './settings-fixture'

/** NekoPower's switch: the star of the brand in the titlebar, and the one in the settings. */

const serveSwitch = async (page: Page, enabled: boolean) => {
  await page.route('**/console/switches', (route) => route.fulfill({
    json: { success: true, switches: { enabled, flags: {}, gate: { ready: true }, capabilities: {}, model_images: { sees: true } } },
  }))
  await page.route('**/console/switch', (route) => {
    enabled = route.request().postDataJSON().enabled
    return route.fulfill({ json: { success: true } })
  })
}
const star = (page: Page) => page.getByTestId('power-switch')
const card = (page: Page) => page.getByTestId('power-card')

const layout = (page: Page) => page.evaluate(() => {
  const box = (selector: string) => {
    const element = document.querySelector(selector)
    if (!element?.checkVisibility({ visibilityProperty: true })) return null
    const r = element.getBoundingClientRect()
    return { left: r.left, right: r.right, top: r.top, bottom: r.bottom, height: r.height }
  }
  const room = box('.titlebar-power__room')!
  const note = box('.titlebar-power__note')
  const brand = box('[data-testid="power-switch"]')!
  const rail = box('.rail')!
  const regionOf = (selector: string) => getComputedStyle(document.querySelector(selector)!).getPropertyValue('-webkit-app-region')
  return {
    sidebar: box('.app-sidebar')!.right,
    brand,
    rail,
    name: box('.titlebar-text'),
    // Not shown where it does not fit: it is out of the one line there is for it.
    note: note && note.top < room.bottom ? note : null,
    title: box('.console-head__title'),
    actions: box('.titlebar-actions')!,
    pressed: !!document.elementFromPoint((rail.left + rail.right) / 2, (rail.top + rail.bottom) / 2)?.closest('[data-testid="power-switch"]'),
    // The window is dragged by the titlebar, except by what is pressed.
    drags: [regionOf('.window-titlebar'), regionOf('[data-testid="power-switch"]')],
  }
})

for (const locale of ['zh-CN', 'en-US', 'ja', 'es']) {
  test(`is whole in the sidebar's part of the titlebar, in a window of any width (${locale})`, async ({ page }) => {
    await isolateAppearanceApis(page)
    await serveSwitch(page, false)
    await page.addInitScript((language) => {
      localStorage.setItem('locale', language)
      // Every window button there can be: the titlebar at its fullest.
      ;(window as any).nekoWindowControl = { getPinState: async () => ({ ok: true, available: true, pinned: false }) }
    }, locale)
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(star(page)).toBeEnabled()
    await expect(page.getByTestId('power-off')).toBeVisible()
    await expect(page.locator('.titlebar-control--pin')).toBeVisible()
    for (const width of [1920, 1440, 1280, 900, 641, 600, 480, 400, 320]) {
      await page.setViewportSize({ width, height: 700 })
      await expect.poll(() => page.evaluate(() => innerWidth)).toBe(width)
      await expect.poll(() => page.evaluate(() => document.querySelector('.titlebar-power__lead')!.getAnimations().length + document.querySelector('.app-sidebar')!.getAnimations().length)).toBe(0)
      const at = await layout(page)
      const where = `${locale} ${width}`
      expect(at.pressed, where).toBe(true)
      expect(at.brand.height, where).toBeGreaterThanOrEqual(28)
      // Wholly on its own side of the line between the sidebar and the pages.
      expect(at.rail.left, where).toBeGreaterThanOrEqual(4)
      expect(Math.max(at.rail.right, at.name?.right ?? 0), where).toBeLessThanOrEqual(at.sidebar - 4)
      expect(!!at.name, where).toBe(width > 640)
      expect(at.actions.right, where).toBeLessThanOrEqual(width)
      // What off comes to: in line with the page under it, all of it or none of it.
      if (at.note) {
        expect(Math.abs(at.note.left - at.title!.left), where).toBeLessThanOrEqual(1)
        expect(at.note.right, where).toBeLessThanOrEqual(at.actions.left - 12)
      }
      if (width >= 1280 && locale === 'zh-CN') expect(at.note, where).not.toBeNull()
      if (width <= 480) expect(at.note, where).toBeNull()
      expect(at.drags, where).toEqual(['drag', 'no-drag'])
    }
  })
}

test('is switched on at a press and off from its card, and nothing on the page moves', async ({ page }) => {
  await isolateAppearanceApis(page)
  await serveSwitch(page, false)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(star(page)).toHaveAttribute('aria-checked', 'false')
  await expect(page.getByTestId('power-off')).toBeVisible()
  await expect(page.locator('.console-head')).toBeVisible()
  const places = () => page.evaluate(() => ['.app-main', '.console-head', '.titlebar-actions', '[data-testid="power-switch"]']
    .map((selector) => JSON.stringify(document.querySelector(selector)!.getBoundingClientRect())))
  const before = await places()
  await star(page).click()
  await expect(star(page)).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('.titlebar-power__note')).toHaveCount(0)
  expect(await places()).toEqual(before)
  await star(page).click()
  await expect(card(page)).toBeVisible()
  // Over the pages, all of it: it does not lie on the sidebar.
  const [box, sidebar] = await Promise.all([card(page).boundingBox(), page.locator('.app-sidebar').boundingBox()])
  expect(box!.x).toBeGreaterThanOrEqual(sidebar!.x + sidebar!.width)
  expect(await page.evaluate(() => {
    const r = document.querySelector('[data-testid="power-card"]')!.getBoundingClientRect()
    return [[r.left + 30, r.top + 30], [r.right - 30, r.bottom - 8]].every(([x, y]) => document.elementFromPoint(x!, y!)?.closest('[data-testid="power-card"]'))
  })).toBe(true)
  await expect(star(page)).toHaveAttribute('aria-checked', 'true')
  await page.getByTestId('power-card-sleep').click()
  await expect(star(page)).toHaveAttribute('aria-checked', 'false')
  await expect(card(page)).toHaveCount(0)
  await expect(page.getByTestId('power-off')).toBeVisible()
  expect(await places()).toEqual(before)
})

test('everyone asleep is woken from the familiars’ own head as well', async ({ page }) => {
  await isolateAppearanceApis(page)
  await serveSwitch(page, false)
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.getByTestId('console-status')).toHaveText('Everyone is asleep')
  await page.getByTestId('console-wake').click()
  await expect(star(page)).toHaveAttribute('aria-checked', 'true')
  await expect(page.getByTestId('console-wake')).toHaveCount(0)
})

test('keeps the keyboard where it is: when it does not take, and through the card', async ({ page }) => {
  await isolateAppearanceApis(page)
  await serveSwitch(page, false)
  let refuse = true
  // The read after a switch that did not take is slow, as it is on a busy machine: what is said then must not be pressed on in vain.
  let slowRead = false
  await page.route('**/console/switches', async (route) => {
    if (slowRead) {
      slowRead = false
      // Longer than the gaps between the polls of what is waited for, so that one falls in it.
      await new Promise((done) => setTimeout(done, 800))
    }
    return route.fallback()
  })
  await page.route('**/console/switch', async (route) => {
    // Long enough for the browser to take the focus from what was disabled meanwhile.
    await new Promise((done) => setTimeout(done, 300))
    if (refuse) slowRead = true
    return refuse ? route.fulfill({ status: 502, json: { detail: { code: 'switch_failed' } } }) : route.fallback()
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(star(page)).toBeEnabled()
  await star(page).focus()
  await page.keyboard.press('Enter')
  await expect(page.getByTestId('power-error')).toBeVisible()
  // Read once, not waited for: free from the moment it is said.
  expect(await star(page).getAttribute('aria-busy')).toBe('false')
  await expect(star(page)).toBeFocused()
  refuse = false
  await page.keyboard.press('Enter')
  await expect(star(page)).toHaveAttribute('aria-checked', 'true')
  await expect(star(page)).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(card(page)).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(card(page)).toHaveCount(0)
  await expect(star(page)).toBeFocused()
  // Off, from the card: the first stop in it is its button.
  await page.keyboard.press('Enter')
  await expect(card(page)).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(page.getByTestId('power-card-sleep')).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(star(page)).toHaveAttribute('aria-checked', 'false')
  await expect(star(page)).toBeFocused()
})

for (const width of [1280, 420]) {
  test(`the switch in the settings is the same one, and asks as well (w=${width})`, async ({ page }) => {
    await isolateAppearanceApis(page)
    await installSettingsFixture(page)
    await serveSwitch(page, true)
    await page.setViewportSize({ width, height: 800 })
    await page.goto(`${PREVIEW_ORIGIN}/ui/settings`)
    const here = page.getByTestId('settings-power')
    const knob = here.getByRole('switch')
    await expect(knob).toHaveAttribute('aria-checked', 'true')
    // The first of the cards, and of the list beside them.
    await expect(page.locator('.setting-card').first()).toHaveAttribute('id', 'set-power')
    await expect(page.locator('.page-nav__btn').first()).toHaveAttribute('data-nav', 'set-power')
    await here.click()
    await expect(card(page)).toBeVisible()
    await expect(knob).toHaveAttribute('aria-checked', 'true')
    // Whole, over the cards after it.
    await expect.poll(() => page.evaluate(() => {
      const r = document.querySelector('[data-testid="power-card"]')!.getBoundingClientRect()
      return [[r.left + 24, r.top + 24], [r.right - 24, r.bottom - 8]].every(([x, y]) => x! > 0 && x! < innerWidth && !!document.elementFromPoint(x!, y!)?.closest('[data-testid="power-card"]'))
    })).toBe(true)
    await page.getByTestId('power-card-sleep').click()
    await expect(knob).toHaveAttribute('aria-checked', 'false')
    await expect(star(page)).toHaveAttribute('aria-checked', 'false')
    await expect(card(page)).toHaveCount(0)
    // And the other way round.
    await star(page).click()
    await expect(knob).toHaveAttribute('aria-checked', 'true')
  })
}
