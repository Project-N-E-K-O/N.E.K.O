import { expect, test, type Page } from '@playwright/test'
import {
  ADAPTER_ID,
  ADAPTER_NAME,
  PREVIEW_ORIGIN,
  appearanceTest,
  contrastFailures,
  installCardLayoutFixture,
  installMarketCatalogFixture,
} from './plugin-manager-test-helpers'
import { installSettingsFixture } from './settings-fixture'

// The titlebar offers a single day/night toggle between 晴窗 (light) and 星辉 (dark).
/** The overview, runs, logs and the rest are reached through the developer center (no sidebar entries of their own). */
async function openFromDeveloperCenter(page: Page, row: string) {
  await page.getByRole('button', { name: 'Developer center', exact: true }).click()
  await page.locator(`.dev-center [data-row="${row}"]`).click()
}

async function chooseTheme(page: Page, mode: 'light' | 'dark') {
  const html = page.locator('html')
  const isDarkNow = (await html.getAttribute('data-theme')) === 'dark'
  if (isDarkNow !== (mode === 'dark')) {
    await page.locator('.window-titlebar').getByTestId('theme-switcher').click()
  }
  if (mode === 'dark') {
    await expect(html).toHaveClass(/\bdark\b/)
    await expect(html).toHaveAttribute('data-theme', 'dark')
    await expect(html).toHaveAttribute('data-nk-palette', 'xinghui')
  } else {
    await expect(html).not.toHaveClass(/\bdark\b/)
    await expect(html).not.toHaveAttribute('data-theme', 'dark')
    await expect(html).toHaveAttribute('data-nk-palette', 'qingchuang')
  }
}

/** The Installed tab's "more" menu in the head; its items carry `data-action`. */
const headMore = (page: Page) => page.getByTestId('plugin-list-more-actions')
const menuItem = (page: Page, action: string) =>
  page.locator(`.action-menu__popper:visible .el-dropdown-menu__item[data-action="${action}"]`)
/** Closes an open menu the way a pointer does: a click on the entry's name. */
const clickAway = (page: Page) => page.locator('.console-page:not([aria-hidden="true"]) .console-head__title').click()

appearanceTest('keeps the head filter and its more menu in view in a narrow window and keeps typing in the search', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 320, height: 900 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.installed')).toBeVisible()
  // The light filter by state: its list opens inside the window and closes with Escape.
  const filter = page.getByTestId('installed-filter')
  await filter.click()
  const options = page.locator('.el-select-dropdown:visible')
  await expect(options).toBeVisible()
  await expect(options.locator('[data-filter]')).toHaveCount(5)
  const optionsBox = (await options.boundingBox())!
  expect(optionsBox.x).toBeGreaterThanOrEqual(0)
  expect(optionsBox.x + optionsBox.width).toBeLessThanOrEqual(320)
  await page.keyboard.press('Escape')
  await expect(options).toBeHidden()
  // "More" opens inside the window too.
  await headMore(page).click()
  const menu = page.locator('.action-menu__popper:visible')
  await expect(menu).toBeVisible()
  const menuBox = (await menu.boundingBox())!
  expect(menuBox.x).toBeGreaterThanOrEqual(0)
  expect(menuBox.x + menuBox.width).toBeLessThanOrEqual(320)
  expect(menuBox.y + menuBox.height).toBeLessThanOrEqual(900)
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  const input = page.getByPlaceholder('Search plugins')
  await input.click()
  await page.mouse.move(160, 880)
  await page.keyboard.type('still typing')
  await expect(input).toBeFocused()
  await expect(input).toHaveValue('still typing')
})

appearanceTest('the language menu waits for intent and respects cancellation while loading', async ({ page }) => {
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let loads = 0
  await page.route(/\/LanguageMenu-[\w-]+\.js$/, async route => {
    loads++
    await gate
    await route.continue()
  })
  await page.goto(PREVIEW_ORIGIN + '/ui/')
  const trigger = page.getByTestId('language-switcher')
  await expect(trigger).toBeVisible()
  expect(loads).toBe(0)
  await trigger.press('ArrowDown')
  await expect.poll(() => loads).toBe(1)
  await trigger.press('Escape')
  release()
  await expect(trigger).toHaveAttribute('aria-busy', 'false')
  await expect(page.getByRole('menuitem')).toHaveCount(0)
  await trigger.press('Enter')
  const chinese = page.getByRole('menuitem', { name: /简体中文/ })
  await expect(chinese).toBeVisible()
  await chinese.click()
  await expect(trigger).toHaveAccessibleName('选择语言')
  expect(loads).toBe(1)
})

appearanceTest('a failed language menu request can be retried without changing the current language', async ({ page }) => {
  let offline = true
  await page.route(/\/LanguageMenu-[\w-]+\.js$/, route => offline ? route.abort() : route.continue())
  await page.goto(PREVIEW_ORIGIN + '/ui/')
  const trigger = page.getByTestId('language-switcher')
  await trigger.click()
  await expect(page.locator('.el-message--error')).toBeVisible()
  await expect(trigger).toHaveText('EN')
  offline = false
  await trigger.click()
  await expect(page.getByRole('menuitem', { name: /简体中文/ })).toBeVisible()
})

appearanceTest('honors reduced motion in package import without changing its action', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await headMore(page).click()
  await menuItem(page, 'import').click()
  const dropzone = page.locator('.plugin-import-dropzone')
  await expect(dropzone).toBeVisible()
  await dropzone.hover()
  await expect(dropzone).toHaveCSS('transform', 'none')
  await expect(dropzone).toHaveCSS('transition-duration', '0s')
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(dropzone).not.toBeVisible()
})

appearanceTest(
  'keeps language, theme, the NekoPower switch and the original package toolbar usable after collapse',
  async ({ page }) => {
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    const titlebar = page.locator('.window-titlebar')
    const header = titlebar.locator('.header__actions')
    await expect(page.locator('.app-header, .header__title')).toHaveCount(0)
    await expect(header.getByTestId('language-switcher')).toBeVisible()
    const toolsBox = await header.boundingBox()
    const controlsBox = await titlebar.locator('.titlebar-controls').boundingBox()
    expect(toolsBox!.x + toolsBox!.width).toBeLessThan(controlsBox!.x)
    await page.getByRole('button', { name: 'Collapse sidebar', exact: true }).click()
    await page.getByRole('button', { name: 'Plugins', exact: true }).click()
    await expect(page.locator('.installed')).toBeVisible()
    await expect.poll(() => page.locator('.app-main').evaluate((element) => {
      const main = element.getBoundingClientRect()
      const installed = element.querySelector('.installed')!.getBoundingClientRect()
      // The plugins' tab sits on the stage under its entry's head and tabs, as wide as the stage (1120 at most).
      const stageElement = element.querySelector('.console-page--staged')!
      const stage = stageElement.getBoundingClientRect()
      const stageStyle = getComputedStyle(stageElement)
      const tabs = element.querySelector('.console-tabs')!.getBoundingClientRect()
      const sidebarElement = document.querySelector('.app-sidebar')!
      const sidebar = sidebarElement.getBoundingClientRect()
      const bodyElement = document.querySelector('.app-body')!
      const body = bodyElement.getBoundingClientRect()
      return [
        main.top - sidebar.top,
        main.bottom - sidebar.bottom,
        body.left - sidebar.right,
        sidebar.left,
        window.innerWidth - main.right,
        main.left - body.left,
        main.top - body.top,
        main.right - body.right,
        main.bottom - body.bottom,
        installed.left - (stage.left + parseFloat(stageStyle.paddingLeft)),
        stage.right - parseFloat(stageStyle.paddingRight) - installed.right,
        installed.top >= tabs.bottom ? 0 : installed.top - tabs.bottom,
        stage.width <= 1120 ? 0 : stage.width - 1120,
        Math.max(0, document.documentElement.scrollWidth - window.innerWidth),
      ].map(Math.round)
    })).toEqual([0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])

    await header.getByTestId('language-switcher').click()
    await page.getByRole('menuitem', { name: /简体中文/ }).click()
    await expect(page.locator('[data-yui-guide-id="sidebar-plugins"]')).toHaveAccessibleName('插件')
    await chooseTheme(page, 'dark')
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    await expect(header.getByTestId('theme-switcher')).toHaveAccessibleName('切换到晴窗')
    await header.getByTestId('language-switcher').click()
    await page.getByRole('menuitem', { name: /English/ }).click()
    await expect(header.getByTestId('theme-switcher')).toBeVisible()
    await expect(header.getByTestId('theme-switcher')).toHaveAccessibleName(
      'Switch to Sunlit Window'
    )

    // Refreshing the plugins moved into the Installed tab's "More" menu; the titlebar has NekoPower's switch.
    await expect(header.getByRole('button', { name: 'Refresh', exact: true })).toHaveCount(0)
    await expect(titlebar.getByRole('switch', { name: 'NekoPower', exact: true })).toBeVisible()

    // The head carries the search and "More" in one row beside the entry's name.
    const moreActions = headMore(page)
    const search = page.getByPlaceholder('Search plugins')
    await expect(moreActions).toBeInViewport()
    await expect(search).toBeInViewport()
    const head = page.locator('.console-page:not([aria-hidden="true"]) .console-head')
    await expect(head.getByTestId('plugin-list-more-actions')).toBeVisible()
    await expect(head.getByPlaceholder('Search plugins')).toBeVisible()
    // Packaging was the old list's side drawer: it is its own page now, reached from "More" (for now).
    await moreActions.click()
    await menuItem(page, 'packages').click()
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/packages`)
    await expect(page.locator('.package-manager')).toBeVisible()
    await openFromDeveloperCenter(page, 'overview')
    await expect(page.locator('.dashboard')).toBeVisible()
    await expect(header.getByTestId('language-switcher')).toBeVisible()
    await expect(header.getByTestId('theme-switcher')).toBeVisible()
    await expect(titlebar.getByRole('switch', { name: 'NekoPower', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Expand sidebar', exact: true })).toHaveAttribute(
      'aria-expanded',
      'false'
    )
  }
)

appearanceTest(
  'keeps the four entries and the developer center named, keyboard-reachable, and the adapters’ routes encoded',
  async ({ page }) => {
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    const sidebar = page.locator('.sidebar')
    for (const name of ['Familiars', 'Plugins', 'Knowledge base', 'Settings', 'Developer center']) {
      await expect(sidebar.getByRole('button', { name, exact: true })).toBeVisible()
    }
    // No custom navigation and no "More" group with four entries.
    await expect(page.getByTestId('sidebar-customize-toggle')).toHaveCount(0)
    await expect(page.getByTestId('sidebar-more-toggle')).toHaveCount(0)
    await expect(sidebar.getByRole('button', { name: 'Familiars', exact: true })).toHaveAttribute('aria-current', 'page')
    await installSettingsFixture(page)
    const settings = sidebar.getByRole('button', { name: 'Settings', exact: true })
    await settings.focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/settings`)
    await expect(settings).toHaveAttribute('aria-current', 'page')
    // The page shown (the one fading out after the click is aria-hidden until it is gone).
    const live = page.locator('.console-page:not([aria-hidden="true"])')
    await expect(live.locator('.console-head__title')).toHaveText('Settings')
    await expect(live.locator('.console-tabs [aria-current="page"]')).toHaveText('Common')

    await sidebar.getByRole('button', { name: 'Developer center', exact: true }).click()
    await expect(live.locator('.console-head__title')).toHaveText('Developer center')
    const adapterRow = page.locator('.dev-center .dev-row', { hasText: ADAPTER_NAME })
    await expect(adapterRow).toHaveAttribute('href', `/ui/adapter/${encodeURIComponent(ADAPTER_ID)}/ui`)
    await page.getByRole('button', { name: 'Collapse sidebar', exact: true }).click()
    await expect(sidebar.getByRole('button', { name: 'Developer center', exact: true })).toHaveAttribute('title', 'Developer center')
    await adapterRow.click()
    await expect(page).toHaveURL(
      `${PREVIEW_ORIGIN}/ui/adapter/${encodeURIComponent(ADAPTER_ID)}/ui`
    )
    await expect(page.locator('.adapter-ui')).toContainText(ADAPTER_NAME)
    // Still lit as the developer center's page: it leads back to the developer center.
    await expect(sidebar.getByRole('button', { name: 'Developer center', exact: true })).toHaveAttribute('aria-current', 'page')
  }
)

appearanceTest(
  'uses compact navigation on narrow screens without overwriting desktop preference and honors reduced motion',
  async ({ page }) => {
    await page.addInitScript(() => {
      window.nekoWindowControl = {
        getPinState: () => ({ available: true, pinned: false }),
      }
    })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 600, height: 800 })
    await page.goto(`${PREVIEW_ORIGIN}/ui/`)
    await expect(page.locator('.sidebar')).toHaveClass(/sidebar--collapsed/)
    await expect(page.getByRole('button', { name: /^(Collapse|Expand) sidebar$/ })).toHaveCount(0)
    await expect(page.getByTestId('language-switcher')).toBeInViewport()
    await expect(page.getByTestId('theme-switcher')).toBeInViewport()
    await expect(page.getByRole('switch', { name: 'NekoPower', exact: true })).toBeInViewport()
    await page.getByRole('button', { name: 'Plugins', exact: true }).click()
    await expect(page.locator('.installed')).toBeVisible()
    await page.setViewportSize({ width: 1280, height: 800 })
    await expect(
      page.getByRole('button', { name: 'Collapse sidebar', exact: true })
    ).toHaveAttribute('aria-expanded', 'true')
    await page.getByRole('button', { name: 'Collapse sidebar', exact: true }).click()
    await expect
      .poll(() => page.evaluate(() => localStorage.getItem('neko-sidebar-collapsed')))
      .toBe('true')
    expect(
      await page.locator('.app-sidebar').evaluate((element) => element.getAnimations().length)
    ).toBe(0)
    await page.reload()
    await expect(page.getByRole('button', { name: 'Expand sidebar', exact: true })).toHaveAttribute(
      'aria-expanded',
      'false'
    )
    await page.setViewportSize({ width: 600, height: 800 })
    await page.setViewportSize({ width: 1280, height: 800 })
    await expect(page.getByRole('button', { name: 'Expand sidebar', exact: true })).toHaveAttribute(
      'aria-expanded',
      'false'
    )
    await page.setViewportSize({ width: 320, height: 800 })
    const titlebar = page.locator('.window-titlebar')
    await expect(titlebar.getByTestId('language-switcher')).toBeInViewport({ ratio: 1 })
    await expect(titlebar.getByTestId('theme-switcher')).toBeInViewport({ ratio: 1 })
    await expect(titlebar.getByRole('switch', { name: 'NekoPower', exact: true })).toBeInViewport({ ratio: 1 })
    for (const name of ['Pin window', 'Minimize', 'Maximize', 'Close']) {
      await expect(titlebar.getByRole('button', { name, exact: true })).toBeInViewport({ ratio: 1 })
    }
  }
)

test.describe('sidebar zh-CN label rendering', () => {
  appearanceTest.use({ appLocale: 'zh-CN' })
  appearanceTest('sidebar icons move only horizontally while the sidebar collapses and expands', async ({ page }) => {
    // CJK labels have a taller line box than the 20px icon, which used to set the row height.
    await page.setViewportSize({ width: 1280, height: 800 })
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
    await expect(page.locator('.sidebar .nav-item__icon')).toHaveCount(4)
    const sampleIconTops = (toggleLabel: RegExp) =>
      page.evaluate(async (label) => {
        const tops = () =>
          [...document.querySelectorAll('.nav-item__icon')].map((icon) => icon.getBoundingClientRect().top)
        const before = tops()
        const toggle = [...document.querySelectorAll<HTMLButtonElement>('button[aria-label]')].find((button) =>
          new RegExp(label).test(button.getAttribute('aria-label')!)
        )!
        toggle.click()
        const frames: number[][] = []
        const start = performance.now()
        while (performance.now() - start < 600) {
          await new Promise(requestAnimationFrame)
          frames.push(tops())
        }
        return { before, frames }
      }, toggleLabel.source)
    for (const label of [/收起/, /展开/]) {
      const { before, frames } = await sampleIconTops(label)
      for (const frame of frames) expect(frame).toEqual(before)
    }
  })
})

/**
 * Layout targets for the installed plugins' cards, expressed as relations rather than pixels:
 * - a card reads name, (tags), one line about it, then its foot (state, switch, "more"), in that order;
 * - cards in one grid row are as tall as each other and start their names and their feet on shared lines;
 * - the foot hugs the card bottom with one inset for every card;
 * - the controls sit at the trailing inset, as far from the right edge as the state is from the left;
 * - nothing is cut: no card scrolls sideways, every name and control stays inside its card, names are whole.
 * Returns human-readable violations so failures say what broke.
 */
async function expectOrderedCards(page: Page) {
  await expect.poll(() => page.locator('.plugin-tile').evaluateAll(cards => {
    const issues: string[] = []
    const rows = new Map<number, { name: string; top: number; height: number; nameTop: number; footTop: number }[]>()
    const bottomInsets: number[] = []
    for (const card of cards) {
      const nameElement = card.querySelector(':scope > .console-card__name')
      const name = nameElement?.textContent?.trim() || '?'
      const order = Array.from(card.children, child => child.className.split(' ')[0])
        .filter(part => part !== 'console-card__corner')
      const expected = ['console-card__name', 'console-card__meta', 'console-card__desc', 'console-card__below', 'console-card__foot']
        .filter(part => order.includes(part))
      if (!nameElement || order.join() !== expected.join() || order.at(-1) !== 'console-card__foot') {
        issues.push(`${name}: parts are ${order.join()}`)
        continue
      }
      const box = card.getBoundingClientRect()
      const foot = card.querySelector(':scope > .console-card__foot')!.getBoundingClientRect()
      const state = card.querySelector('.state-dot')!.getBoundingClientRect()
      const more = card.querySelector('[data-testid="plugin-tile-more"]')!.getBoundingClientRect()
      const toggle = card.querySelector('[data-testid="plugin-tile-switch"]')!.getBoundingClientRect()
      bottomInsets.push(box.bottom - foot.bottom)
      if (Math.abs((box.right - more.right) - (state.left - box.left)) > 1) issues.push(`${name}: controls are not at the trailing inset`)
      if (toggle.right > more.left + 1) issues.push(`${name}: switch overlaps "more"`)
      const centre = (rect: DOMRect) => rect.top + rect.height / 2
      if (Math.abs(centre(toggle) - centre(state)) > 1.5) issues.push(`${name}: switch is off the state's centre line`)
      // The corner art reaches past the card's corner on purpose (cut by its round edge); everything else stays in.
      for (const element of card.querySelectorAll(':scope > :not(.console-card__corner), :scope > :not(.console-card__corner) *')) {
        const bounds = element.getBoundingClientRect()
        if (bounds.width === 0 && bounds.height === 0) continue
        if (bounds.left < box.left - 1 || bounds.right > box.right + 1) {
          issues.push(`${name}: ${element.className.toString().split(' ')[0] || element.tagName} leaves the card`)
          break
        }
      }
      if (nameElement.scrollWidth > nameElement.clientWidth + 1) issues.push(`${name}: name is cut`)
      const key = Math.round(box.top)
      rows.set(key, [...(rows.get(key) || []), {
        name, top: box.top, height: box.height, nameTop: nameElement.getBoundingClientRect().top, footTop: foot.top,
      }])
    }
    for (const row of rows.values()) {
      for (const field of ['height', 'nameTop', 'footTop'] as const) {
        const values = row.map(card => card[field])
        if (Math.max(...values) - Math.min(...values) > 1) {
          issues.push(`row of ${row.map(card => card.name).join(', ')}: ${field} misaligned`)
        }
      }
    }
    if (bottomInsets.length && Math.max(...bottomInsets) - Math.min(...bottomInsets) > 1) {
      issues.push(`bottom insets differ: ${[...new Set(bottomInsets.map(Math.round))].join('/')}`)
    }
    return issues
  })).toEqual([])
}

for (const scenario of [
  { width: 1440, zoom: 1, fontSize: 16, locale: 'en-US' },
  { width: 1440, zoom: 1.5, fontSize: 16, locale: 'en-US' },
  { width: 960, zoom: 1, fontSize: 24, locale: 'en-US' },
  { width: 640, zoom: 1, fontSize: 16, locale: 'en-US' },
  { width: 320, zoom: 1, fontSize: 24, locale: 'en-US' },
  { width: 1440, zoom: 1, fontSize: 16, locale: 'zh-CN' },
  { width: 960, zoom: 1, fontSize: 24, locale: 'zh-CN' },
]) {
  const name = `cards stay ordered at ${scenario.width}px, zoom ${scenario.zoom}, text ${scenario.fontSize}px, ${scenario.locale}`
  test.describe(name, () => {
    appearanceTest.use({ appLocale: scenario.locale })
    appearanceTest(name, async ({ page }) => {
      await installCardLayoutFixture(page)
      await page.emulateMedia({ reducedMotion: 'reduce' })
      await page.setViewportSize({ width: scenario.width, height: 1000 })
      await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
      await expect(page.locator('.plugin-tile')).toHaveCount(8)
      await page.evaluate(({ zoom, fontSize }) => {
        document.documentElement.style.zoom = String(zoom)
        document.documentElement.style.fontSize = `${fontSize}px`
      }, scenario)
      await expectOrderedCards(page)
      // A card says whether the plugin is in use (its switch), not how it starts.
      await expect(page.locator('.installed')).not.toContainText(scenario.locale === 'zh-CN' ? '手动启动' : /manual start/i)
      await expect(page.locator('.installed')).not.toContainText(scenario.locale === 'zh-CN' ? '自动启动' : /auto start/i)
      const first = page.locator('.plugin-tile').first()
      // No imaginary second line under a short name: the line about it follows right below.
      const gap = await first.evaluate(card => {
        const title = card.querySelector('.console-card__name')!.getBoundingClientRect()
        const desc = card.querySelector('.console-card__desc')!.getBoundingClientRect()
        return desc.top - title.bottom
      })
      expect(gap).toBeGreaterThanOrEqual(4 * scenario.zoom)
      expect(gap).toBeLessThanOrEqual(12 * scenario.zoom)
      // A right click opens the card's own "more" menu, with what the plugin declares (here: its page).
      await first.click({ button: 'right', position: { x: 40, y: 40 } })
      const menu = page.locator('.action-menu__popper:visible')
      await expect(menu).toBeVisible()
      await expect(menu.locator('[data-action="open_detail"]')).toBeVisible()
      await expect(menu.locator('[data-action="open_ui"]')).toBeVisible()
      await clickAway(page)
      await expect(menu).toBeHidden()
    })
  })
}

appearanceTest('the installed head keeps its buttons in one row and fits narrow windows', async ({ page }) => {
  await installCardLayoutFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1600, height: 1000 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-tile')).toHaveCount(8)

  const head = page.locator('.console-page:not([aria-hidden="true"]) .console-head')
  const actions = head.locator('.console-head__actions')
  // The light filter, the search and "More", centred on one line.
  const centers = await actions.evaluate(element => [
    ...element.querySelectorAll('[data-testid="installed-filter"], [data-testid="installed-search"], [data-testid="plugin-list-more-actions"]'),
  ].map(child => {
    const rect = child.getBoundingClientRect()
    return Math.round(rect.top + rect.height / 2)
  }))
  expect(centers).toHaveLength(3)
  expect(Math.max(...centers) - Math.min(...centers)).toBeLessThanOrEqual(1)
  // Nothing lit in the head: no primary button competes with the page.
  await expect(head.locator('.el-button--primary:not(.is-plain)')).toHaveCount(0)
  // Multi-select, the four layouts and the filter rules went with the old workbench.
  await expect(page.locator('[data-yui-guide-id="plugin-list-multi-select"], [data-yui-guide-id="plugin-list-layout-mode"], [data-yui-guide-id="plugin-list-filter-rules"]')).toHaveCount(0)

  const moreActions = headMore(page)
  await expect(moreActions).toHaveAccessibleName('More')
  await moreActions.click()
  const menu = page.locator('.action-menu__popper:visible')
  await expect(menu.locator('.el-dropdown-menu__item')).toHaveText([
    /Check for updates/, /Import/, /Refresh/, /Reload all/, /Packaging/,
  ])
  // Reloading everything restarts running plugins only: with some running it can be chosen.
  await expect(menuItem(page, 'reloadAll')).not.toHaveClass(/is-disabled/)
  await clickAway(page)

  for (const width of [800, 520]) {
    await page.setViewportSize({ width, height: 1000 })
    expect(await head.evaluate(element => element.scrollWidth <= element.clientWidth + 1), `head at ${width}px`).toBe(true)
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth), `page at ${width}px`).toBe(true)
    await expect(moreActions).toBeInViewport()
  }
})

appearanceTest('in 星辉 the cards stay ordered and their menu stays reachable', async ({ page }) => {
  await installCardLayoutFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-tile')).toHaveCount(8)
  await chooseTheme(page, 'dark')
  await expectOrderedCards(page)
  const first = page.locator('.plugin-tile').first()
  await first.getByTestId('plugin-tile-more').click()
  await expect(page.locator('.action-menu__popper:visible [data-action="open_config"]')).toBeVisible()
  await clickAway(page)
})

appearanceTest('large card grids keep real track sizes when scrolling and filtering', async ({ page }) => {
  await installCardLayoutFixture(page, 84)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-tile')).toHaveCount(84)
  const last = page.locator('.plugin-tile').last()
  await last.scrollIntoViewIfNeeded()
  await expect(last.locator('[data-card-open]')).toBeInViewport()
  const height = await last.evaluate(card => card.getBoundingClientRect().height)
  expect(height).toBeGreaterThan(100)
  await page.getByPlaceholder('Search plugins').fill('NEKO Live')
  await expect(page.locator('.plugin-tile')).toHaveCount(1)
  await expect(page.locator('.plugin-tile [data-card-open]')).toHaveText('NEKO Live')
  expect(await page.locator('.plugin-tile').evaluate(card => card.scrollHeight <= card.clientHeight + 1)).toBe(true)
})

appearanceTest('contrast checks use the card surface below transparent content', async ({ page }) => {
  await installCardLayoutFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-tile')).toHaveCount(8)
  // The card is the surface under its words: the description has no fill of its own.
  const selector = '.plugin-tile .console-card__desc'
  const card = page.locator('.plugin-tile').first()
  await card.evaluate(element => {
    const card = element as HTMLElement
    const text = element.querySelector<HTMLElement>('.console-card__desc')!
    card.style.background = 'black'
    text.style.color = 'black'
  })
  const failures = await contrastFailures(page, [selector])
  expect(failures).toHaveLength(1)
  expect(failures[0]).toMatchObject({ selector, background: [0, 0, 0], ratio: 1 })

  // An opaque descendant still owns its own backdrop.
  await card.locator('.console-card__desc').evaluate(element => {
    (element as HTMLElement).style.backgroundColor = 'white'
  })
  expect(await contrastFailures(page, [selector])).toEqual([])

  // A translucent card fill must be composited over what is under the card.
  await card.evaluate(element => {
    element.querySelector<HTMLElement>('.console-card__desc')!.style.backgroundColor = 'transparent'
    const host = element.parentElement!
    host.style.backgroundColor = 'white'
    ;(element as HTMLElement).style.background = 'rgba(0, 0, 0, 0.5)'
  })
  const translucent = await contrastFailures(page, [selector], 7)
  expect(translucent).toHaveLength(1)
  expect(translucent[0]!.background).toEqual([127, 127, 127])

  // Translucent foreground color and element opacity must be composited over the backdrop.
  await card.evaluate(element => {
    const text = element.querySelector<HTMLElement>('.console-card__desc')!
    ;(element as HTMLElement).style.background = 'white'
    text.style.color = 'rgba(0, 0, 0, 0.2)'
    text.style.opacity = '1'
  })
  expect(await contrastFailures(page, [selector])).toHaveLength(1)

  await card.evaluate(element => {
    const text = element.querySelector<HTMLElement>('.console-card__desc')!
    text.style.color = 'black'
    text.style.opacity = '0.2'
  })
  expect(await contrastFailures(page, [selector])).toHaveLength(1)

  // Transparent gradient stops must still composite over the underlying surface (never allOpaque):
  // if `transparent` were ignored, white text on black would falsely score 21:1; composited over
  // the white card beneath it yields 1:1.
  await card.evaluate(element => {
    const text = element.querySelector<HTMLElement>('.console-card__desc')!
    ;(element as HTMLElement).style.background = 'white'
    text.style.opacity = '1'
    text.style.color = 'white'
    text.style.backgroundImage = 'linear-gradient(black, transparent)'
  })
  const transparentGradient = await contrastFailures(page, [selector])
  expect(transparentGradient).toHaveLength(1)
  expect(transparentGradient[0]!.ratio).toBeCloseTo(1, 2)

  // Ancestor group opacity (< 1) flattens BOTH the container's fill and its child text over the
  // outer backdrop: white text inside an opacity: 0.5 black box on a white card yields ~3.95:1.
  const footSelector = '.plugin-tile .state-dot__text'
  await card.evaluate(element => {
    const host = element as HTMLElement
    const foot = element.querySelector<HTMLElement>('.console-card__foot')!
    const text = element.querySelector<HTMLElement>('.state-dot__text')!
    host.style.background = 'white'
    foot.style.backgroundColor = 'black'
    foot.style.opacity = '0.5'
    text.style.color = 'white'
  })
  const groupOpacity = await contrastFailures(page, [footSelector])
  expect(groupOpacity).toHaveLength(1)
  expect(groupOpacity[0]!.ratio).toBeGreaterThan(3.5)
  expect(groupOpacity[0]!.ratio).toBeLessThan(4.3)
})

appearanceTest('dark surfaces and accent controls remain legible and restore the light palette', async ({ page }) => {
  await installCardLayoutFixture(page)
  // Nothing outdated: the attention line stays away from the controls under inspection.
  await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', route =>
    route.fulfill({ json: { items: [{ plugin_id: '42', version: '1.0.0' }] } })
  )
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-tile')).toHaveCount(8)
  const palette = () => page.evaluate(() => {
    const readSurface = (el: Element, pseudo?: string) => {
      const style = getComputedStyle(el, pseudo || null)
      const bg = style.backgroundImage !== 'none' ? style.backgroundImage : style.backgroundColor
      return [bg, style.color]
    }
    const root = document.querySelector('.app-root')!
    return [
      readSurface(root, '::before'),
      readSurface(root),
      readSurface(document.querySelector('.plugin-tile')!),
      readSurface(document.querySelector('.installed-head__search .el-input__wrapper')!),
      readSurface(document.querySelector('.plugin-tile .console-card__desc')!),
    ]
  })
  // Text colours ease between themes, so palettes are told apart by rendered surfaces (incl. glass gradients).
  const backgrounds = (colors: string[][]) => colors.map(([background]) => background)
  const surfaces = async () => backgrounds(await palette())
  const lightPalette = await palette()
  const header = page.locator('.window-titlebar')
  await chooseTheme(page, 'dark')

  const readable = async (
    selectors: string[],
    options?: Parameters<typeof contrastFailures>[3],
  ) => {
    // Element Plus tags interpolate their foreground/background on a theme
    // change; assert the settled palette rather than sampling the first frame.
    await expect.poll(() => contrastFailures(page, selectors, 4.5, options)).toEqual([])
  }
  const cardSelectors = [
    '.plugin-tile .console-card__name',
    '.plugin-tile .console-card__desc',
    '.plugin-tile .state-dot__text',
    '.console-head__status',
    '.console-tabs__tab.is-current',
  ]
  await readable(cardSelectors)
  const darkPalette = await palette()
  expect(backgrounds(darkPalette)).not.toEqual(backgrounds(lightPalette))
  expect(new Set(darkPalette.slice(0, 4).map(([background]) => background)).size).toBeGreaterThanOrEqual(3)

  // The card's menu (a right click opens the same one): a plain surface, words readable on it.
  await page.locator('.plugin-tile').first().click({ button: 'right', position: { x: 40, y: 40 } })
  const contextMenu = page.locator('.action-menu__popper:visible')
  await expect(contextMenu).toBeVisible()
  await expect(contextMenu).toHaveCSS('backdrop-filter', 'none')
  await readable(['.action-menu__popper .action-menu__label'])
  await clickAway(page)
  await expect(contextMenu).toBeHidden()

  await openFromDeveloperCenter(page, 'overview')
  const primary = page.locator('.dashboard-hero__guide')
  await expect(primary).toBeVisible()
  await readable(['.dashboard-hero__guide'])
  await primary.hover()
  await readable(['.dashboard-hero__guide'])

  await header.getByTestId('language-switcher').click()
  await expect(page.getByRole('menuitem', { name: /English/ })).toBeVisible()
  await readable(['.el-dropdown-menu__item'])
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: 'Plugins', exact: true }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await chooseTheme(page, 'light')
  await page.mouse.move(0, 0)
  await expect.poll(surfaces).toEqual(backgrounds(lightPalette))
  await readable(cardSelectors)
})

appearanceTest('the market categories frame only the selection and keep a keyboard focus ring', async ({ page }) => {
  await installMarketCatalogFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1600, height: 900 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  await expect(page.locator('.market-tile')).toHaveCount(6)
  const marked = () => page.evaluate(() => {
    const items = [...document.querySelectorAll('[data-testid="market-categories"] .el-radio-button')]
    const inner = (item: Element) => getComputedStyle(item.querySelector('.el-radio-button__inner')!)
    const isLit = (s: CSSStyleDeclaration) =>
      s.backgroundImage !== 'none' ||
      (s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent')
    return {
      lit: items.filter(item => isLit(inner(item))).map(item => item.getAttribute('data-category')),
      outlined: items.filter(item => inner(item).outlineStyle !== 'none').map(item => item.getAttribute('data-category')),
    }
  })
  // All, Recommended, then the market's zones that have plugins.
  await expect(page.locator('[data-testid="market-categories"] .el-radio-button')).toHaveCount(7)
  await expect.poll(marked).toEqual({ lit: ['all'], outlined: [] })
  // A click lights only the chosen one and leaves no focus ring; the grid narrows to it.
  await page.locator('[data-testid="market-categories"] [data-category="zone:game"]').click()
  await page.mouse.move(0, 0)
  await expect.poll(marked).toEqual({ lit: ['zone:game'], outlined: [] })
  await expect(page.locator('.market-tile')).toHaveCount(1)
  // The keyboard moves the selection and shows where the focus is.
  await page.locator('[data-testid="market-categories"] [data-category="zone:game"] .el-radio-button__original-radio').focus()
  await page.keyboard.press('ArrowRight')
  const focused = await page.locator('[data-testid="market-categories"] .el-radio-button.is-active').getAttribute('data-category')
  expect(focused).not.toBe('zone:game')
  await expect.poll(marked).toEqual({ lit: [focused], outlined: [focused] })
})

appearanceTest(
  'enforces 晴窗/星辉 theme color purity, font-weight <= 500, and zero-shift hover feedback',
  async ({ page }) => {
    await installCardLayoutFixture(page)
    await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', route =>
      route.fulfill({ json: { items: [{ plugin_id: '42', version: '1.0.0' }] } })
    )
    await page.route('**/plugins/layout_0?*', async (route) => {
      if (route.request().resourceType() === 'document') {
        await route.fallback()
        return
      }
      await route.fulfill({
        json: {
          id: 'layout_0',
          name: 'NEKO Demo Plugin',
          description: 'Demo plugin for detail surface theme verification.',
          version: '1.0.0',
          sdk_version: '0.2.0',
          type: 'plugin',
          status: 'running',
          runtime_enabled: true,
          runtime_auto_start: true,
          entries: [],
          list_actions: [],
        },
      })
    })
    await page.route('**/plugin/layout_0/**', route =>
      route.fulfill({ json: { surfaces: [], warnings: [], entries: [], has_ui: false } })
    )
    await page.route('**/plugin/status?*', route =>
      route.fulfill({ json: { plugins: { layout_0: { status: { status: 'running' } } } } })
    )
    await page.route('**/plugin/metrics/**', route => route.fulfill({ json: { metrics: null } }))
    await page.route('**/plugin-permissions/**', route => route.fulfill({ json: {} }))
    await page.route('**/api/model-config/**', route => route.fulfill({ json: { bindings: [] } }))
    await page.setViewportSize({ width: 1280, height: 900 })
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
    await expect(page.locator('.plugin-tile')).toHaveCount(8)

    const auditThemePage = (theme: 'light' | 'dark') =>
      page.evaluate((mode) => {
        const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!
        ctx.fillStyle = 'rgba(0, 0, 0, 0)'
        const resolveColor = (raw: string) => {
          ctx.clearRect(0, 0, 1, 1)
          ctx.save()
          ctx.fillStyle = raw
          ctx.fillRect(0, 0, 1, 1)
          ctx.restore()
          const [r, g, b, a] = ctx.getImageData(0, 0, 1, 1).data
          return { r: r!, g: g!, b: b!, a: a! / 255, raw }
        }
        const parseColors = (text: string) =>
          (String(text).match(/(?:rgba?|hsla?|oklab|oklch|lab|lch|color)\([^()]+\)/gi) || []).map(
            resolveColor
          )
        const isForbiddenHue = (c: { r: number; g: number; b: number; a: number }) => {
          if (!(c.a >= 0.15)) return false
          const r = c.r / 255
          const g = c.g / 255
          const b = c.b / 255
          const max = Math.max(r, g, b)
          const min = Math.min(r, g, b)
          const l = (max + min) / 2
          const d = max - min
          if (d < 0.08) return false
          const s = d / (1 - Math.abs(2 * l - 1))
          let h =
            max === r ? ((g - b) / d) % 6 : max === g ? (b - r) / d + 2 : (r - g) / d + 4
          h = (h * 60 + 360) % 360
          // Matches docs/design/ui-overhaul/tools/design-lint.cjs hue gates:
          // 晴窗 (light): no gold/yellow UI chrome; 星辉 (dark): no sky-blue UI chrome.
          if (mode === 'light') return h >= 30 && h <= 58 && s >= 0.45 && l >= 0.35 && l <= 0.92
          return h >= 183 && h <= 215 && s >= 0.4 && l >= 0.3 && l <= 0.92
        }

        const colorViolations: string[] = []
        const weightViolations: string[] = []
        const root = document.querySelector('.app-root')
        if (!root) return { colorViolations: ['missing .app-root'], weightViolations }

        for (const node of [root, ...root.querySelectorAll('*')]) {
          if (
            node.tagName === 'IMG' ||
            node.tagName === 'CANVAS' ||
            node.closest('.colony-figure, .familiar-figure')
          ) {
            continue
          }
          const rect = node.getBoundingClientRect()
          if (rect.width < 1 || rect.height < 1) continue
          const cs = getComputedStyle(node)
          if (cs.display === 'none' || cs.visibility === 'hidden' || Number(cs.opacity) === 0) {
            continue
          }

          const isSvg = node instanceof SVGElement
          const ownText = isSvg
            ? ''
            : Array.from(node.childNodes)
                .filter((child) => child.nodeType === Node.TEXT_NODE)
                .map((child) => child.textContent || '')
                .join('')
                .trim()

          // Visible UI text must never exceed font-weight 500.
          if (ownText && /[\p{L}\p{N}]/u.test(ownText) && Number(cs.fontWeight) > 500) {
            const cls = String(node.className || '').split(/\s+/).filter(Boolean).slice(0, 2).join('.')
            weightViolations.push(`${node.tagName.toLowerCase()}${cls ? '.' + cls : ''}(${cs.fontWeight}):${ownText.slice(0, 20)}`)
          }

          // Exempt semantic warning tokens and status dots from day-gold hue gate (the console's
          // state dots and the Installed tab's "worth a look" dot are status dots too).
          // Stars (.nk-star) are strictly NOT exempt: 晴窗 forbids gold stars.
          const semanticExempt =
            mode === 'light' &&
            Boolean(
              node.closest(
                '.el-tag--warning, .el-alert--warning, .nk-status--warn, .nk-accent-card--warn, [data-tier="medium"], .status-dot, .state-dot__dot, .installed__attention-dot'
              )
            )
          if (semanticExempt) continue

          for (const pseudo of ['', '::before', '::after'] as const) {
            const ps = pseudo ? getComputedStyle(node, pseudo) : cs
            if (ps.display === 'none' || ps.visibility === 'hidden' || Number(ps.opacity) === 0) {
              continue
            }
            if (pseudo && (ps.content === 'none' || ps.content === 'normal')) continue
            const values = [
              ['bg', ps.backgroundColor],
              ['grad', ps.backgroundImage],
              ['shadow', ps.boxShadow],
              ['color', ownText || isSvg || pseudo ? ps.color : ''],
              ['fill', isSvg && ps.fill && ps.fill !== 'none' ? ps.fill : ''],
              ['stroke', isSvg && ps.stroke && ps.stroke !== 'none' ? ps.stroke : ''],
              ['borderTop', parseFloat(ps.borderTopWidth) > 0 && ps.borderTopStyle !== 'none' ? ps.borderTopColor : ''],
              ['borderRight', parseFloat(ps.borderRightWidth) > 0 && ps.borderRightStyle !== 'none' ? ps.borderRightColor : ''],
              ['borderBottom', parseFloat(ps.borderBottomWidth) > 0 && ps.borderBottomStyle !== 'none' ? ps.borderBottomColor : ''],
              ['borderLeft', parseFloat(ps.borderLeftWidth) > 0 && ps.borderLeftStyle !== 'none' ? ps.borderLeftColor : ''],
              ['outline', parseFloat(ps.outlineWidth) > 0 && ps.outlineStyle !== 'none' ? ps.outlineColor : ''],
            ] as const
            for (const [prop, val] of values) {
              if (!val || val === 'none') continue
              for (const c of parseColors(val)) {
                if (isForbiddenHue(c)) {
                  const cls = String((node as HTMLElement).className || '').split(/\s+/).filter(Boolean).slice(0, 2).join('.')
                  colorViolations.push(`${node.tagName.toLowerCase()}${cls ? '.' + cls : ''}${pseudo} ${prop}=${c.raw}`)
                }
              }
            }
          }
        }
        return { colorViolations, weightViolations }
      }, theme)

    const assertZeroShiftHover = async (locatorSelector: string, styleSelector: string) => {
      const target = page.locator(locatorSelector).first()
      await expect(target).toBeVisible()
      // Wait for finite page/card entrance animations (e.g. 晴窗 14px nk-rise) to finish first.
      await page.waitForFunction(() =>
        document.getAnimations().every(
          (a) => a.playState !== 'running' || a.effect?.getComputedTiming().iterations === Infinity
        )
      )
      await page.mouse.move(0, 0)
      const readNormalizedState = () =>
        target.evaluate((el, childSel) => {
          const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!
          ctx.fillStyle = 'rgba(0, 0, 0, 0)'
          const toRgba = (raw: string) => {
            ctx.clearRect(0, 0, 1, 1)
            ctx.save()
            ctx.fillStyle = raw
            ctx.fillRect(0, 0, 1, 1)
            ctx.restore()
            return Array.from(ctx.getImageData(0, 0, 1, 1).data)
          }
          const splitLayers = (value: string) => {
            const parts: string[] = []
            let depth = 0
            let start = 0
            for (let i = 0; i < value.length; i++) {
              if (value[i] === '(') depth++
              else if (value[i] === ')') depth--
              else if (value[i] === ',' && depth === 0) {
                parts.push(value.slice(start, i).trim())
                start = i + 1
              }
            }
            const tail = value.slice(start).trim()
            if (tail) parts.push(tail)
            return parts
          }
          const normalizeShadow = (shadow: string) => {
            if (!shadow || shadow === 'none') return 'none'
            const visible = splitLayers(shadow).filter((layer) => {
              const colorToken = layer.match(/(?:rgba?|hsla?|oklab|oklch|lab|lch|color)\([^()]+\)/i)?.[0]
              if (colorToken && toRgba(colorToken)[3]! === 0) return false
              const lengths = (layer.match(/-?(?:\d+\.?\d*|\.\d+)px/g) || []).map(parseFloat)
              return lengths.some((px) => Math.abs(px) > 0)
            })
            return visible.length ? visible.join(', ') : 'none'
          }
          const normalizeFilter = (filter: string) => {
            if (!filter || filter === 'none') return 'none'
            const cleaned = filter
              .replace(/\b(?:brightness|opacity|contrast|saturate)\(\s*1(?:\.0+)?\s*\)/g, '')
              .replace(/\bblur\(\s*0(?:px)?\s*\)/g, '')
              .trim()
            return cleaned || 'none'
          }
          const rect = el.getBoundingClientRect()
          const styled = childSel ? el.querySelector(childSel) ?? el : el
          const s = getComputedStyle(styled)
          return {
            top: rect.top,
            left: rect.left,
            visual: [
              toRgba(s.backgroundColor).join(','),
              toRgba(s.borderTopColor).join(','),
              normalizeShadow(s.boxShadow),
              normalizeFilter(s.filter),
            ].join('|'),
          }
        }, styleSelector)

      const before = await readNormalizedState()
      await target.hover()
      await expect.poll(async () => (await readNormalizedState()).visual).not.toBe(before.visual)
      // Wait for all finite hover transitions/animations to settle before checking geometry shift.
      await target.evaluate(async (el, childSel) => {
        const styled = childSel ? el.querySelector(childSel) ?? el : el
        const anims = [...el.getAnimations(), ...(styled !== el ? styled.getAnimations() : [])].filter(
          (a) => a.effect?.getComputedTiming().iterations !== Infinity
        )
        await Promise.allSettled(anims.map((a) => a.finished))
        await new Promise((resolve) => requestAnimationFrame(resolve))
      }, styleSelector)
      const after = await readNormalizedState()
      expect(after.visual).not.toBe(before.visual)
      expect(Math.abs(after.top - before.top)).toBe(0)
      expect(Math.abs(after.left - before.left)).toBe(0)
      await page.mouse.move(0, 0)
    }

    for (const mode of ['light', 'dark'] as const) {
      await chooseTheme(page, mode)
      await page.mouse.move(0, 0)
      await expect.poll(() => auditThemePage(mode)).toEqual({
        colorViolations: [],
        weightViolations: [],
      })
      // Window controls must stay borderless and transparent at rest (no UA white button chrome).
      // Locate structurally (not by `.nk-winbtn`) so removing `.nk-winbtn` cannot vacuously pass.
      const windowControls = page.locator('.window-titlebar .titlebar-controls button')
      await expect(windowControls).toHaveCount(3)
      expect(
        await windowControls.evaluateAll((buttons) =>
          buttons.map((button) => ({
            label: button.getAttribute('aria-label'),
            borderTopWidth: getComputedStyle(button).borderTopWidth,
            backgroundColor: getComputedStyle(button).backgroundColor,
          }))
        )
      ).toEqual([
        { label: 'Minimize', borderTopWidth: '0px', backgroundColor: 'rgba(0, 0, 0, 0)' },
        { label: 'Maximize', borderTopWidth: '0px', backgroundColor: 'rgba(0, 0, 0, 0)' },
        { label: 'Close', borderTopWidth: '0px', backgroundColor: 'rgba(0, 0, 0, 0)' },
      ])
      // The installed head's light filter is a quiet select: no frame at rest.
      expect(
        await page.locator('[data-testid="installed-filter"] .el-select__wrapper').evaluate((wrapper) => {
          const s = getComputedStyle(wrapper)
          return s.backgroundColor === 'rgba(0, 0, 0, 0)' && s.boxShadow === 'none'
        })
      ).toBe(true)
      // Segmented controls (on the packaging page, reached from "More" for now) keep full pill radius on first/last items.
      await page.getByTestId('plugin-list-more-actions').click()
      await page.locator('.action-menu__popper:visible [data-action="packages"]').click()
      await expect(page.locator('.package-manager .wb-segmented').first()).toBeVisible()
      expect(
        await page.locator('.package-manager .wb-segmented :is(.el-radio-button, .el-checkbox-button):is(:first-child, :last-child) :is(.el-radio-button__inner, .el-checkbox-button__inner)').evaluateAll((items) =>
          items.length > 0 &&
          items.every((item) => {
            const s = getComputedStyle(item)
            return (
              parseFloat(s.borderTopLeftRadius) >= 100 &&
              parseFloat(s.borderBottomLeftRadius) >= 100 &&
              parseFloat(s.borderTopRightRadius) >= 100 &&
              parseFloat(s.borderBottomRightRadius) >= 100
            )
          })
        )
      ).toBe(true)
      await expect.poll(() => auditThemePage(mode)).toEqual({
        colorViolations: [],
        weightViolations: [],
      })
      await page.getByRole('button', { name: 'Plugins', exact: true }).click()
      await expect(page.locator('.plugin-tile')).toHaveCount(8)
      await assertZeroShiftHover('.plugin-tile', '')
      await assertZeroShiftHover('.nav-item:not(.nav-item--active)', '')

      // Anti-mutation checks aligned with PR #4629 round-2 review:
      // 1) Secondary button hover in light mode must NOT apply a bright cyan (#40c5f1) border.
      // 2) Tonal & danger hover on real DOM buttons in light mode must genuinely darken composited background luminance.
      // 3) Danger active/hover in dark mode must maintain >= 4.5:1 text contrast.
      // 4) Input placeholder must keep opacity: 1 and >= 4.5:1 contrast.
      // 5) Dropdown motion variable --nk-drop-shift must stay strictly negative.
      const hoverAndTokenChecks = await page.evaluate((currentMode) => {
        const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!
        ctx.fillStyle = 'rgba(0, 0, 0, 0)'
        const parseRgba = (raw: string): [number, number, number, number] => {
          ctx.clearRect(0, 0, 1, 1)
          ctx.save()
          ctx.fillStyle = raw
          ctx.fillRect(0, 0, 1, 1)
          ctx.restore()
          const [r, g, b, a] = Array.from(ctx.getImageData(0, 0, 1, 1).data)
          return [r!, g!, b!, a! / 255]
        }
        const over = (
          fg: [number, number, number, number],
          bg: [number, number, number]
        ): [number, number, number] => [
          fg[0] * fg[3] + bg[0] * (1 - fg[3]),
          fg[1] * fg[3] + bg[1] * (1 - fg[3]),
          fg[2] * fg[3] + bg[2] * (1 - fg[3]),
        ]
        const lum = ([r, g, b]: [number, number, number]) => {
          const lin = (v: number) => {
            const c = v / 255
            return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
          }
          return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
        }
        const ratio = (a: [number, number, number], b: [number, number, number]) => {
          const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x)
          return (hi! + 0.05) / (lo! + 0.05)
        }

        const rootStyle = getComputedStyle(document.documentElement)
        const dropShiftPx = parseFloat(rootStyle.getPropertyValue('--nk-drop-shift'))

        const baseSurface: [number, number, number] = currentMode === 'dark' ? [23, 22, 59] : [255, 255, 255]
        const dangerActive = over(parseRgba(rootStyle.getPropertyValue('--nk-danger-active-bg')), baseSurface)
        const dangerActiveInk = over(parseRgba(rootStyle.getPropertyValue('--nk-danger-active-ink')), dangerActive)

        const searchInput = document.querySelector('.installed-head__search input.el-input__inner')
        const phStyle = searchInput ? getComputedStyle(searchInput, '::placeholder') : null
        const inputWrap = searchInput?.closest('.el-input__wrapper')
        const inputBg = inputWrap
          ? over(parseRgba(getComputedStyle(inputWrap).backgroundColor), baseSurface)
          : baseSurface
        const phContrast = phStyle ? ratio(over(parseRgba(phStyle.color), inputBg), inputBg) : 0
        const bodyFont = getComputedStyle(document.body).fontFamily
        const inputFontMatchesBody = searchInput ? getComputedStyle(searchInput).fontFamily === bodyFont : false
        const probeBtn = document.createElement('button')
        document.body.appendChild(probeBtn)
        const bareBtnFontMatchesBody = getComputedStyle(probeBtn).fontFamily === bodyFont
        probeBtn.remove()

        return {
          dropShiftPx,
          dangerActiveContrast: ratio(dangerActiveInk, dangerActive),
          placeholderOpacity: phStyle ? phStyle.opacity : null,
          placeholderContrast: phContrast,
          inputFontMatchesBody,
          bareBtnFontMatchesBody,
        }
      }, mode)
      expect(hoverAndTokenChecks.dropShiftPx).toBeLessThan(0)
      expect(hoverAndTokenChecks.dangerActiveContrast).toBeGreaterThanOrEqual(4.5)
      expect(hoverAndTokenChecks.placeholderOpacity).toBe('1')
      expect(hoverAndTokenChecks.placeholderContrast).toBeGreaterThanOrEqual(4.5)
      expect(hoverAndTokenChecks.inputFontMatchesBody).toBe(true)
      expect(hoverAndTokenChecks.bareBtnFontMatchesBody).toBe(true)

      // Real-DOM hover contract on secondary, tonal, and danger buttons (mutation-proof).
      await page.evaluate(() => {
        document.getElementById('nk-hover-probe')?.remove()
        const host = document.createElement('div')
        host.id = 'nk-hover-probe'
        host.style.cssText = 'position:fixed;right:12px;bottom:12px;z-index:9999;display:flex;gap:8px;padding:8px;background:#fff;border-radius:12px;'
        for (const [kind, cls] of [
          ['secondary', 'el-button'],
          ['tonal', 'el-button el-button--primary is-plain'],
          ['danger', 'el-button el-button--danger'],
        ] as const) {
          const btn = document.createElement('button')
          btn.type = 'button'
          btn.className = cls
          btn.dataset.probeKind = kind
          btn.textContent = kind
          host.appendChild(btn)
        }
        document.body.appendChild(host)
      })
      try {
        const readBtnVisual = (kind: string) =>
          page.locator(`#nk-hover-probe button[data-probe-kind="${kind}"]`).evaluate((el) => {
            const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true })!
            ctx.fillStyle = 'rgba(0, 0, 0, 0)'
            const parseRgba = (raw: string): [number, number, number, number] => {
              ctx.clearRect(0, 0, 1, 1)
              ctx.save()
              ctx.fillStyle = raw
              ctx.fillRect(0, 0, 1, 1)
              ctx.restore()
              const [r, g, b, a] = Array.from(ctx.getImageData(0, 0, 1, 1).data)
              return [r!, g!, b!, a! / 255]
            }
            const over = (fg: [number, number, number, number], bg: [number, number, number]): [number, number, number] => [
              fg[0] * fg[3] + bg[0] * (1 - fg[3]),
              fg[1] * fg[3] + bg[1] * (1 - fg[3]),
              fg[2] * fg[3] + bg[2] * (1 - fg[3]),
            ]
            const lum = ([r, g, b]: [number, number, number]) => {
              const lin = (v: number) => {
                const c = v / 255
                return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
              }
              return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b)
            }
            const s = getComputedStyle(el)
            const bgRgba = parseRgba(s.backgroundColor)
            return {
              bgRaw: s.backgroundColor,
              borderRaw: s.borderTopColor,
              lumOnWhite: lum(over(bgRgba, [255, 255, 255])),
              filter: s.filter,
            }
          })
        for (const kind of ['secondary', 'tonal', 'danger'] as const) {
          await page.mouse.move(0, 0)
          const btn = page.locator(`#nk-hover-probe button[data-probe-kind="${kind}"]`)
          const rest = await readBtnVisual(kind)
          await btn.hover()
          await expect.poll(async () => {
            const cur = await readBtnVisual(kind)
            return `${cur.bgRaw}|${cur.filter}`
          }).not.toBe(`${rest.bgRaw}|${rest.filter}`)
          await btn.evaluate(async (el) => {
            await Promise.allSettled(el.getAnimations().map((a) => a.finished))
          })
          const hovered = await readBtnVisual(kind)
          if (mode === 'light') {
            if (kind === 'secondary') {
              expect(hovered.borderRaw).not.toBe('rgb(64, 197, 241)')
            } else {
              expect(hovered.bgRaw).not.toBe(rest.bgRaw)
              expect(hovered.lumOnWhite).toBeLessThan(rest.lumOnWhite - 0.01)
            }
          } else if (kind !== 'secondary') {
            expect(hovered.bgRaw).not.toBe(rest.bgRaw)
          }
        }
      } finally {
        await page.mouse.move(0, 0)
        await page.evaluate(() => document.getElementById('nk-hover-probe')?.remove())
      }

      await openFromDeveloperCenter(page, 'overview')
      await expect(page.locator('.dashboard')).toBeVisible()
      const dashboardTitleTrackPx = await page.locator('.dashboard-hero__title').evaluate((el) => {
        const ls = parseFloat(getComputedStyle(el).letterSpacing)
        return Number.isNaN(ls) ? 0 : ls
      })
      expect(dashboardTitleTrackPx).toBeLessThanOrEqual(2.2)
      await expect.poll(() => auditThemePage(mode)).toEqual({
        colorViolations: [],
        weightViolations: [],
      })

      // Also audit the plugin's own page via SPA navigation (avoiding page.goto, which would
      // re-run addInitScript and reset neko-dark-mode).
      await page.getByRole('button', { name: 'Plugins', exact: true }).click()
      await expect(page.locator('.plugin-tile')).toHaveCount(8)
      await page.locator('.plugin-tile').first().locator('[data-card-open]').click()
      await expect(page.locator('.plugin-detail .detail-paper')).toBeVisible()
      await page.getByTestId('plugin-detail-state').click()
      await expect(page.locator('.plugin-detail .plugin-bar .el-switch')).toBeVisible()
      await expect.poll(() => auditThemePage(mode)).toEqual({
        colorViolations: [],
        weightViolations: [],
      })
      if (mode === 'dark') {
        expect(
          await page.locator('.plugin-detail .detail-paper').evaluate((el) => getComputedStyle(el).backgroundColor)
        ).not.toBe('rgb(255, 255, 255)')
      }

      await page.getByRole('button', { name: 'Plugins', exact: true }).click()
      await expect(page.locator('.plugin-tile')).toHaveCount(8)
    }
  }
)

for (const locale of ['ru', 'ja'] as const) {
  test.describe(`${locale} responsive overflow guardrails`, () => {
    appearanceTest.use({ appLocale: locale })
    appearanceTest(
      `keeps the head, cards, and detail tables free of horizontal overflow in ${locale}`,
      async ({ page }) => {
        await installCardLayoutFixture(page)
        await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', route =>
          route.fulfill({ json: { items: [{ plugin_id: '42', version: '1.0.0' }] } })
        )
        await page.route('**/plugins/layout_0?*', async (route) => {
          if (route.request().resourceType() === 'document') {
            await route.fallback()
            return
          }
          await route.fulfill({
            json: {
              id: 'layout_0',
              name: 'NEKO Demo Plugin',
              description: 'Demo plugin for responsive table overflow verification.',
              version: '1.0.0',
              type: 'plugin',
              status: 'running',
              runtime_enabled: true,
              runtime_auto_start: true,
              entries: [
                {
                  id: 'demo.trigger.long_action',
                  name: 'Run primary demonstration action',
                  description: 'Verifies table action columns fit cleanly without overflowing.',
                  kind: 'action',
                },
              ],
              list_actions: [],
            },
          })
        })
        await page.route('**/plugin/layout_0/**', route =>
          route.fulfill({ json: { surfaces: [], warnings: [], entries: [], has_ui: false } })
        )
        await page.route('**/plugin/status*', route =>
          route.fulfill({ json: { plugins: { layout_0: { status: { status: 'running' } } } } })
        )
        await page.route('**/plugin/metrics/**', route => route.fulfill({ json: { metrics: null } }))
        await page.route('**/plugin-permissions/**', route => route.fulfill({ json: {} }))
        await page.route('**/api/model-config/**', route => route.fulfill({ json: { bindings: [] } }))
        await page.emulateMedia({ reducedMotion: 'reduce' })

        for (const width of [720, 1280]) {
          await page.setViewportSize({ width, height: 900 })
          await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
          await expect(page.locator('.plugin-tile')).toHaveCount(8)
          expect(
            await page.evaluate(() => ({
              docOverflow: document.documentElement.scrollWidth - window.innerWidth,
              headerOverflow: (() => {
                const h = document.querySelector('.console-page:not([aria-hidden="true"]) .console-head')
                return h ? h.scrollWidth - h.clientWidth : 0
              })(),
              headActionsOverflow: [...document.querySelectorAll('.console-head__actions, .installed-head')].some(
                (el) => el.scrollWidth > el.clientWidth + 1
              ),
              // The corner art reaches past the card's corner on purpose; the words and controls must not.
              cardOverflow: [...document.querySelectorAll('.plugin-tile')].some((card) => {
                const box = card.getBoundingClientRect()
                return [...card.querySelectorAll(':scope > :not(.console-card__corner), :scope > :not(.console-card__corner) *')].some((el) => {
                  const r = el.getBoundingClientRect()
                  return (r.width > 0 || r.height > 0) && (r.left < box.left - 1 || r.right > box.right + 1)
                })
              }),
              attentionOverflow: [...document.querySelectorAll('.installed__attention')].some(
                (el) => el.scrollWidth > el.clientWidth + 1
              ),
              titlebarSeamOverflow: (() => {
                const brand = document.querySelector('.window-titlebar [data-testid="power-switch"]')!
                const sidebar = document.querySelector('.app-sidebar')!
                return brand.getBoundingClientRect().right > sidebar.getBoundingClientRect().right + 1
              })(),
              titlebarBrandTruncated: (() => {
                const text = document.querySelector('.titlebar-text') as HTMLElement | null
                return text ? text.scrollWidth > text.clientWidth + 1 : true
              })(),
            }))
          ).toEqual({
            docOverflow: 0,
            headerOverflow: 0,
            headActionsOverflow: false,
            cardOverflow: false,
            attentionOverflow: false,
            titlebarSeamOverflow: false,
            titlebarBrandTruncated: false,
          })

          // The entry table of the plugin's diagnosis page must keep both the table scroll container and row actions
          // unclipped without causing document horizontal overflow.
          await page.goto(`${PREVIEW_ORIGIN}/ui/dev/plugin/layout_0?tab=entries`)
          await expect(page.locator('.diagnose')).toBeVisible()
          const entryRow = page.locator('.entry-list .el-table__row', {
            hasText: 'Run primary demonstration action',
          })
          await expect(entryRow).toBeVisible()
          await expect
            .poll(() =>
              entryRow.evaluate((row) => {
                const actionBtn = row.querySelector('button')
                const scrollWrap = row.closest('.el-scrollbar__wrap, .el-table__body-wrapper')
                if (!actionBtn || !scrollWrap) return null
                const btnRect = actionBtn.getBoundingClientRect()
                const wrapRect = scrollWrap.getBoundingClientRect()
                return {
                  docOverflow: document.documentElement.scrollWidth > window.innerWidth + 1,
                  tableOverflow: scrollWrap.scrollWidth > scrollWrap.clientWidth + 1,
                  btnClippedByWrap: btnRect.right > wrapRect.right + 1,
                  btnClippedByViewport: btnRect.right > window.innerWidth + 1,
                }
              })
            )
            .toEqual({
              docOverflow: false,
              tableOverflow: false,
              btnClippedByWrap: false,
              btnClippedByViewport: false,
            })
        }
      }
    )
  })
}

test.describe('round-2 polish anti-mutation contracts (zh-CN)', () => {
  appearanceTest.use({ appLocale: 'zh-CN' })

  appearanceTest(
    'enforces a one-row head, de-pilled cards, card menu proportions, the packaging page, view left clearance, and 4A dashboard',
    async ({ page }) => {
      await installCardLayoutFixture(page)
      await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', (route) =>
        route.fulfill({ json: { items: [{ plugin_id: '42', version: '1.0.0' }] } })
      )
      await page.route('**/plugins/layout_0?*', async (route) => {
        if (route.request().resourceType() === 'document') {
          await route.fallback()
          return
        }
        await route.fulfill({
          json: {
            id: 'layout_0',
            name: '猫娘小游戏',
            description: '反变异验证插件。',
            version: '1.0.0',
            sdk_version: '0.3.2',
            type: 'plugin',
            status: 'running',
            runtime_enabled: true,
            runtime_auto_start: true,
            entries: [],
            list_actions: [],
          },
        })
      })
      await page.route('**/plugin/layout_0/**', (route) =>
        route.fulfill({ json: { surfaces: [], warnings: [], entries: [], has_ui: false } })
      )
      await page.route('**/plugin/status*', (route) =>
        route.fulfill({ json: { plugins: { layout_0: { status: { status: 'running' } } } } })
      )
      await page.route('**/plugin/metrics/**', (route) => route.fulfill({ json: { metrics: null } }))
      await page.route('**/plugin-permissions/**', (route) => route.fulfill({ json: {} }))
      await page.route('**/api/model-config/**', (route) => route.fulfill({ json: { bindings: [] } }))
      await page.route('**/plugin/_server/logs*', (route) =>
        route.fulfill({ json: { logs: [], total_lines: 0, returned_lines: 0 } })
      )
      await page.route('**/server/logs*', (route) =>
        route.fulfill({ json: { logs: [], total_lines: 0, returned_lines: 0 } })
      )
      await page.emulateMedia({ reducedMotion: 'reduce' })
      await page.setViewportSize({ width: 1280, height: 900 })
      await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
      await expect(page.locator('.plugin-tile')).toHaveCount(8)

      // Top titlebar: concise brand without N.E.K.O. prefix, zero truncation, and all 5 top-right buttons
      // conform to the repo-wide ghost `.nk-winbtn` spec (30x30 circles, transparent/borderless at rest, 6px gap).
      const titlebarAudit = await page.evaluate(() => {
        const titlebar = document.querySelector('.window-titlebar') as HTMLElement | null
        const star = document.querySelector('.window-titlebar .star')
        const text = document.querySelector('.titlebar-text') as HTMLElement | null
        const headerActions = document.querySelector('.window-titlebar .header__actions') as HTMLElement | null
        const controls = document.querySelector('.window-titlebar .titlebar-controls') as HTMLElement | null
        const buttons = [
          ...document.querySelectorAll('.window-titlebar .header__actions button, .window-titlebar .titlebar-controls button'),
        ]
        return {
          titlebarHeight: titlebar ? Math.round(titlebar.getBoundingClientRect().height) : 0,
          starSize: star ? Math.round(star.getBoundingClientRect().width) : 0,
          brandFontSize: text ? Math.round(parseFloat(getComputedStyle(text).fontSize)) : 0,
          brandText: text?.textContent?.trim() ?? '',
          brandTruncated: text ? text.scrollWidth > text.clientWidth + 1 : true,
          headerGap: headerActions ? getComputedStyle(headerActions).columnGap : '',
          controlsGap: controls ? getComputedStyle(controls).columnGap : '',
          buttonCount: buttons.length,
          allGhostWinbtn: buttons.every((btn) => {
            const cs = getComputedStyle(btn)
            const rect = btn.getBoundingClientRect()
            return (
              btn.classList.contains('nk-winbtn') &&
              Math.round(rect.width) === 30 &&
              Math.round(rect.height) === 30 &&
              cs.backgroundColor === 'rgba(0, 0, 0, 0)' &&
              cs.borderTopWidth === '0px' &&
              parseFloat(cs.borderTopLeftRadius) >= 15
            )
          }),
        }
      })
      expect(titlebarAudit).toEqual({
        titlebarHeight: 54,
        starSize: 26,
        brandFontSize: 20,
        brandText: '喵能力',
        brandTruncated: false,
        headerGap: '6px',
        controlsGap: '6px',
        buttonCount: 5,
        allGhostWinbtn: true,
      })

      // R3（选项B）：中缝收起把手静止隐藏、悬停显现；二级菜单树形展开/收起；顶层收纳至侧栏直达「更多 ⌄」。
      const edgeToggle = page.locator('.sidebar-edge-toggle')
      await page.mouse.move(700, 400)
      await expect(edgeToggle).toHaveCSS('opacity', '0')
      await page.mouse.move(100, 420)
      await expect(edgeToggle).toHaveCSS('opacity', '1')

      // 四项加开发者中心：没有二级菜单、「更多」和自定义导航；当前项点亮带星角，开发者中心压在栏底。
      await expect(page.locator('.sidebar-nav .nav-item')).toHaveCount(4)
      await expect(page.locator('[data-submenu-toggle], [data-testid="sidebar-customize-toggle"], [data-testid="sidebar-more-toggle"]')).toHaveCount(0)
      await expect(page.locator('.nav-item--active.nk-starcorner')).toHaveAttribute('data-section', 'plugins')
      const footBelowEntries = await page.evaluate(() => {
        const entries = document.querySelector('.sidebar-nav')!.getBoundingClientRect()
        const foot = document.querySelector('.sidebar-foot')!.getBoundingClientRect()
        const sidebar = document.querySelector('.app-sidebar')!.getBoundingClientRect()
        return foot.top >= entries.bottom - 1 && Math.abs(foot.bottom - sidebar.bottom) <= 1
      })
      expect(footBelowEntries).toBe(true)

      // #1 & R3: 页头一行：筛选、搜索、「更多」同一中线；没有旧的分组页签和分组标题，适配器不另起一段。
      const headAudit = await page.evaluate(() => {
        const actions = document.querySelector('.console-page:not([aria-hidden="true"]) .console-head__actions')
        const centers = actions
          ? [...actions.querySelectorAll('[data-testid="installed-filter"], [data-testid="installed-search"], [data-testid="plugin-list-more-actions"]')]
            .map((el) => { const r = el.getBoundingClientRect(); return r.top + r.height / 2 })
          : []
        return {
          controls: centers.length,
          centerSpread: centers.length ? Math.max(...centers) - Math.min(...centers) : 99,
          sectionHeaders: [...document.querySelectorAll('.grid-section__header, .wb-group-filter')].length,
        }
      })
      expect(headAudit.controls).toBe(3)
      expect(headAudit.centerSpread, '页头的筛选、搜索、更多不在一条中线上').toBeLessThanOrEqual(1.5)
      expect(headAudit.sectionHeaders, '已安装页又出现了分组页签或分组标题').toBe(0)

      // #8/#9: 卡片去胶囊：状态是透明无边框的小圆点加字、圆点 8×8，卡片上没有版本、来源、自动启动这些胶囊。
      const cardAudit = await page.locator('.plugin-tile').first().evaluate((card) => {
        const state = card.querySelector('.state-dot')!
        const stateStyle = getComputedStyle(state)
        const dot = card.querySelector('.state-dot__dot')!.getBoundingClientRect()
        return {
          stateBg: stateStyle.backgroundColor,
          stateBorder: stateStyle.borderTopWidth,
          dotWidth: Math.round(dot.width),
          dotHeight: Math.round(dot.height),
          pills: card.querySelectorAll('.el-tag, .plugin-version-tag, .source-tag, .plugin-start-mode').length,
        }
      })
      expect(cardAudit).toEqual({
        stateBg: 'rgba(0, 0, 0, 0)',
        stateBorder: '0px',
        dotWidth: 8,
        dotHeight: 8,
        pills: 0,
      })

      // #3: 卡片菜单（右键打开同一个）无 28x28 图标底盒（透明、不大于 18x18）、文字字号 >= 14px。
      await page.locator('.plugin-tile').first().click({ button: 'right', position: { x: 40, y: 40 } })
      const cardMenu = page.locator('.action-menu__popper:visible')
      await expect(cardMenu).toBeVisible()
      const menuAudit = await cardMenu.evaluate((menu) => {
        const icons = [...menu.querySelectorAll('.action-menu__icon')]
        const labels = [...menu.querySelectorAll('.action-menu__label')]
        return {
          iconCount: icons.length,
          allCompactTransparentIcons: icons.every((el) => {
            const box = el.getBoundingClientRect()
            const cs = getComputedStyle(el)
            return box.width <= 18 && box.height <= 18 && cs.backgroundColor === 'rgba(0, 0, 0, 0)'
          }),
          minLabelFontPx: Math.min(...labels.map((el) => parseFloat(getComputedStyle(el).fontSize))),
        }
      })
      expect(menuAudit.iconCount).toBeGreaterThan(0)
      expect(menuAudit.allCompactTransparentIcons, '卡片菜单图标恢复了厚底盒').toBe(true)
      expect(menuAudit.minLabelFontPx, '卡片菜单文字过小').toBeGreaterThanOrEqual(14)
      await page.locator('.console-page:not([aria-hidden="true"]) .console-head__title').click()
      await expect(cardMenu).toBeHidden()

      // #4 (3A): 插件打包从列表的侧栏挪成自己的一页（暂从「更多」进）：只有一个标题、无 staging 黑话、高级选项默认折叠。
      await page.getByTestId('plugin-list-more-actions').click()
      await page.locator('.action-menu__popper:visible [data-action="packages"]').click()
      await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/packages`)
      const pkg = page.locator('.package-manager')
      await expect(pkg).toBeVisible()
      const pkgAudit = await pkg.evaluate((root) => ({
        titleCount: root.querySelectorAll('.pkg-header__title').length,
        fullText: root.textContent ?? '',
        advancedOpenByDefault: (root.querySelector('details.pkg-advanced') as HTMLDetailsElement | null)?.open ?? true,
      }))
      expect(pkgAudit.titleCount).toBeLessThanOrEqual(1)
      expect(pkgAudit.fullText).not.toContain('包管理')
      expect(pkgAudit.fullText.toLowerCase()).not.toContain('staging')
      expect(pkgAudit.advancedOpenByDefault, '高级选项应默认折叠').toBe(false)

      // #7 (4A): 新版仪表盘简报无重复统计、无旧灰底小方盒、四列一体带 + 双水平进度轨 + 3 条快捷导航。
      await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/_overview`)
      await expect(page.locator('.dashboard')).toBeVisible()
      await expect(page.locator('.dashboard .meter-bar[role="progressbar"]')).toHaveCount(2)
      const dashAudit = await page.locator('.dashboard').evaluate((root) => ({
        legacyBoxCount: root.querySelectorAll('.gauge-card, .metric-mini').length,
        statCells: root.querySelectorAll('.stats-strip .stat-cell').length,
        meterBars: root.querySelectorAll('.meter-bar[role="progressbar"]').length,
        quickRows: root.querySelectorAll('.quick-nav .quick-row').length,
        serverTagCount: root.querySelectorAll('.dashboard-server .el-tag').length,
      }))
      expect(dashAudit).toEqual({
        legacyBoxCount: 0,
        statCells: 4,
        meterBars: 2,
        quickRows: 3,
        serverTagCount: 0,
      })

      // #5: 各视图卡片左缘与侧栏右缘保留 >= 16px（标准 20px）呼吸距，避免侧栏激活阴影压边。
      for (const route of [
        { path: '/ui/plugins/layout_0', selector: '[data-yui-guide-id="plugin-detail-card"]' },
        { path: '/ui/logs/_server', selector: '.logs-page > *' },
        { path: `/ui/adapter/${encodeURIComponent(ADAPTER_ID)}/ui`, selector: '.adapter-ui > *' },
      ]) {
        await page.goto(`${PREVIEW_ORIGIN}${route.path}`)
        await expect(page.locator(route.selector).first()).toBeVisible()
        const leftGap = await page.evaluate((sel) => {
          const sidebar = document.querySelector('.app-sidebar')!.getBoundingClientRect()
          const target = document.querySelector(sel)!.getBoundingClientRect()
          return target.left - sidebar.right
        }, route.selector)
        expect(leftGap, `${route.path} 左侧呼吸距不足（可能被侧栏阴影遮挡）`).toBeGreaterThanOrEqual(16)
      }
    }
  )
})
