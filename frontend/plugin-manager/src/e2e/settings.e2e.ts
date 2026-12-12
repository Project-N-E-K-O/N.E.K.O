import { expect, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, appearanceTest } from './plugin-manager-test-helpers'
import { installSettingsFixture } from './settings-fixture'

/**
 * The settings' two pages as a user meets them: the list of cards beside them, the old links that
 * now lead to a card, and the two tabs giving way to one another under one head.
 * Every request is answered here (appearanceTest fails on any other).
 */

const head = (page: Page) => page.locator('.console-page:not([aria-hidden="true"]) .console-head__title')
const current = (page: Page) => page.locator('.page-nav [aria-current="location"]')
/** How far the top of a card is below the top of what scrolls. */
const cardTop = (page: Page, id: string) => page.evaluate((card) => {
  const main = document.querySelector('.app-main')!.getBoundingClientRect()
  return Math.round(document.getElementById(`set-${card}`)!.getBoundingClientRect().top - main.top)
}, id)

for (const [from, to, id] of [
  ['/familiars/runtime?tab=builtin', '/settings#builtin', 'builtin'],
  ['/familiars/runtime?tab=permissions', '/settings#permissions', 'permissions'],
  ['/familiars/runtime?tab=places', '/settings#storage', 'storage'],
  ['/familiars/runtime?tab=roles', '/settings/advanced#models', 'models'],
  ['/familiars/runtime?tab=window', '/settings/advanced#context', 'context'],
  ['/familiars/runtime?tab=channels', '/settings/advanced#channels', 'channels'],
  ['/familiars/mcp', '/settings/advanced#tools', 'tools'],
] as const) {
  appearanceTest(`the old link ${from} opens the settings at its card`, async ({ page }) => {
    await installSettingsFixture(page)
    await page.goto(`${PREVIEW_ORIGIN}/ui${from}`)
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui${to}`)
    await expect(head(page)).toHaveText('Settings')
    await expect(current(page)).toHaveAttribute('data-nav', `set-${id}`)
    // Come to rest at the top (the first card of a page has the page's head over it).
    if (id !== 'builtin' && id !== 'models') await expect.poll(() => cardTop(page, id)).toBeLessThan(40)
    await expect.poll(() => cardTop(page, id)).toBeGreaterThanOrEqual(0)
  })
}

appearanceTest('a link to the last card stays at it while the cards above are still loading in', async ({ page }) => {
  await installSettingsFixture(page)
  // The permissions arrive late and push everything under them down.
  let answer = () => {}
  const late = new Promise<void>((resolve) => { answer = resolve })
  await page.route('**/console/permissions', async (route) => {
    await late
    await route.fallback()
  })
  await page.setViewportSize({ width: 1280, height: 600 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/familiars/runtime?tab=settings`)
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/settings#changes`)
  await expect(page.locator('#set-changes .change')).toHaveCount(5)
  await expect.poll(() => cardTop(page, 'changes')).toBeLessThan(40)
  const before = await page.locator('.app-main').evaluate((main) => main.scrollTop)
  answer()
  await expect(page.locator('#set-permissions [data-permission-group]')).toHaveCount(4)
  await expect.poll(() => page.locator('.app-main').evaluate((main) => main.scrollTop)).toBeGreaterThan(before + 100)
  await expect.poll(() => cardTop(page, 'changes')).toBeLessThan(40)
  expect(await cardTop(page, 'changes')).toBeGreaterThanOrEqual(0)

  // Once the person scrolls, the page is theirs: nothing pulls it back.
  await page.mouse.move(700, 400)
  await page.mouse.wheel(0, -900)
  await expect(current(page)).not.toHaveAttribute('data-nav', 'set-changes')
  const scrolled = () => page.locator('.app-main').evaluate((main) => main.scrollTop)
  let away = -1
  await expect.poll(async () => { const last = away; away = await scrolled(); return away === last }).toBe(true)
  await page.locator('#set-changes').evaluate((card) => { (card as HTMLElement).style.paddingBottom = '300px' })
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  expect(await scrolled()).toBe(away)
})

appearanceTest('the list beside the page stays in sight, follows the scroll and leads to a card', async ({ page }) => {
  await installSettingsFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/settings/advanced`)
  await expect(page.locator('.page-nav__btn')).toHaveText([
    'Roles and models', 'Context', 'External channels', 'Remote approval', 'External tools', 'Code projects', 'Download mirrors',
  ])
  await expect(current(page)).toHaveText('Roles and models')
  await page.locator('.page-nav__btn', { hasText: 'External tools' }).click()
  await expect(current(page)).toHaveText('External tools')
  await expect.poll(() => cardTop(page, 'tools')).toBeLessThan(40)
  await expect(page.locator('.page-nav')).toBeInViewport({ ratio: 1 })
  // The last card never reaches the top; at the end of the page it is the one marked all the same.
  await page.mouse.move(700, 500)
  await page.mouse.wheel(0, 20_000)
  await expect(current(page)).toHaveText('Download mirrors')
  await page.mouse.wheel(0, -20_000)
  await expect(current(page)).toHaveText('Roles and models')
})

appearanceTest('in a narrow window the list is one row over the page, its end fading out while it goes on', async ({ page }) => {
  await installSettingsFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 720, height: 800 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/settings/advanced`)
  const nav = page.locator('.page-nav')
  await expect(nav).toBeVisible()
  const tops = await page.locator('.page-nav__btn').evaluateAll((buttons) => buttons.map((button) => Math.round(button.getBoundingClientRect().top)))
  expect(new Set(tops).size).toBe(1)
  await expect(nav).toHaveClass(/page-nav--more/)
  // The two tabs over it fit without scrolling (there were eight).
  expect(await page.locator('.console-tabs').evaluate((bar) => bar.scrollWidth - bar.clientWidth)).toBeLessThanOrEqual(0)
  // At the end of the page the last one is marked, and brought into the row's sight.
  await page.mouse.move(400, 500)
  await page.mouse.wheel(0, 20_000)
  await expect(current(page)).toHaveText('Download mirrors')
  await expect(page.locator('.page-nav__btn', { hasText: 'Download mirrors' })).toBeInViewport({ ratio: 0.9 })
  await expect(nav).not.toHaveClass(/page-nav--more/)
  expect(await page.evaluate(() => {
    const main = document.querySelector('.app-main')!
    return Math.max(main.scrollWidth - main.clientWidth, document.documentElement.scrollWidth - innerWidth)
  })).toBeLessThanOrEqual(0)
})

appearanceTest('the two tabs give way to one another under one head, which stays', async ({ page }) => {
  await installSettingsFixture(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/settings`)
  await expect(page.locator('[data-testid="settings-common"]')).toBeVisible()
  await head(page).evaluate((title) => title.setAttribute('data-kept', 'yes'))
  await page.locator('.console-tabs__tab[data-tab="advanced"]').click()
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/settings/advanced`)
  await expect(page.locator('[data-testid="settings-advanced"]')).toBeVisible()
  await expect(page.locator('[data-testid="settings-common"]')).toHaveCount(0)
  await expect(head(page)).toHaveAttribute('data-kept', 'yes')
  await expect(current(page)).toHaveText('Roles and models')
})

appearanceTest('the download mirrors are chosen in the settings', async ({ page }) => {
  await installSettingsFixture(page)
  const saved: unknown[] = []
  await page.route('**/market/download-preferences', (route) => {
    if (route.request().method() === 'GET') return route.fallback()
    saved.push(route.request().postDataJSON())
    return route.fulfill({ json: { ...route.request().postDataJSON(), configured: true } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/settings/advanced#mirrors`)
  await page.getByTestId('mirrors-mode').click()
  await page.locator('.el-select-dropdown__item:visible', { hasText: 'Choose mirrors' }).click()
  await expect(page.getByTestId('mirrors-github')).toBeVisible()
  await expect(page.getByTestId('mirrors-pypi')).toBeVisible()
  await expect.poll(() => saved.length).toBeGreaterThan(0)
  expect(saved.at(-1)).toMatchObject({ mode: 'specified' })
})
