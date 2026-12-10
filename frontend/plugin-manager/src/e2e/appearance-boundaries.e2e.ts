import { expect, test, type Page } from '@playwright/test'
import {
  ADAPTER_ID,
  ADAPTER_NAME,
  PREVIEW_ORIGIN,
  appearanceTest,
  contrastFailures,
  installCardLayoutFixture,
} from './plugin-manager-test-helpers'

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

appearanceTest('keeps narrow rules in view and does not interrupt typing when hover dismissal runs', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 320, height: 900 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const trigger = page.locator('[data-yui-guide-id="plugin-list-filter-rules"]')
  await trigger.focus()
  await page.keyboard.press('Enter')
  const panel = page.locator('.wb-filter-rules-dropdown')
  await expect(panel).toBeVisible()
  await expect(panel.getByRole('button').first()).toBeFocused()
  await expect(panel).toHaveCSS('transform', 'none')
  const bounds = await panel.boundingBox()
  expect(bounds!.x).toBeGreaterThanOrEqual(8)
  expect(bounds!.x + bounds!.width).toBeLessThanOrEqual(312)
  expect(bounds!.y).toBeGreaterThanOrEqual(8)
  expect(bounds!.y + bounds!.height).toBeLessThanOrEqual(892)
  await page.keyboard.press('Escape')
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')
  await expect(trigger).toBeFocused()

  await trigger.click()
  const input = page.getByPlaceholder('Filter plugins')
  await page.keyboard.press('Tab')
  await expect(input).toBeFocused()
  // Well away from the rules (the trigger and the panel with a 40px margin): above them, or below
  // when they reach the top. In a window this narrow the panel is as wide as the page.
  const triggerBox = (await trigger.boundingBox())!
  const panelBox = (await page.locator('.wb-filter-rules-dropdown').boundingBox())!
  const above = Math.min(triggerBox.y, panelBox.y) - 60
  const below = Math.max(triggerBox.y + triggerBox.height, panelBox.y + panelBox.height) + 60
  await page.mouse.move(160, above > 0 ? above : Math.min(899, below))
  await expect(trigger).toHaveAttribute('aria-expanded', 'false')
  await expect(input).toBeFocused()
  await page.keyboard.type('still typing')
  await expect(input).toHaveValue('still typing')
})

appearanceTest('honors reduced motion in rule choices and package import without changing their actions', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const trigger = page.locator('[data-yui-guide-id="plugin-list-filter-rules"]')
  await trigger.focus()
  await page.keyboard.press('Enter')
  const choice = page.locator('.wb-filter-rule-chip').first()
  await choice.hover()
  await expect(choice).toHaveCSS('transform', 'none')
  await expect(choice).toHaveCSS('transition-duration', '0s')
  await choice.click()
  await expect(page.getByPlaceholder('Filter plugins')).not.toHaveValue('')
  await page.getByTestId('plugin-list-more-actions').click()
  await page.locator('[data-yui-guide-id="plugin-list-import"]').click()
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
    await expect(page.locator('.plugin-workbench')).toBeVisible()
    await expect.poll(() => page.locator('.app-main').evaluate((element) => {
      const main = element.getBoundingClientRect()
      const workbench = element.querySelector('.plugin-workbench')!.getBoundingClientRect()
      // The plugins' tab sits on the stage under its entry's head and tabs, bound to the window's height.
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
        workbench.left - (stage.left + parseFloat(stageStyle.paddingLeft)),
        stage.right - parseFloat(stageStyle.paddingRight) - workbench.right,
        workbench.top >= tabs.bottom ? 0 : workbench.top - tabs.bottom,
        main.bottom - workbench.bottom,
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

    // Refreshing the plugins moved into the plugin list's "More" menu; the titlebar has NekoPower's switch.
    await expect(header.getByRole('button', { name: 'Refresh', exact: true })).toHaveCount(0)
    await expect(titlebar.getByRole('switch', { name: 'NekoPower', exact: true })).toBeVisible()

    const moreActions = page.getByTestId('plugin-list-more-actions')
    const filter = page.getByPlaceholder('Filter plugins')
    await expect(moreActions).toBeInViewport()
    await filter.fill('retain this filter')
    const moreBox = await moreActions.boundingBox()
    const filterBox = await filter.boundingBox()
    expect(moreBox!.y + moreBox!.height).toBeLessThanOrEqual(filterBox!.y)
    await moreActions.click()
    const packageToggle = page.locator('[data-yui-guide-id="plugin-list-package-panel-toggle"]')
    await expect(packageToggle).toBeVisible()
    await packageToggle.click()
    await expect(
      page.locator('.plugin-workbench__rail--package .package-manager--embedded')
    ).toBeVisible()
    await expect(page).toHaveURL(/\/ui\/plugins\?tab=packages$/)
    await expect(filter).toHaveValue('retain this filter')
    await moreActions.click()
    await expect(packageToggle).toBeVisible()
    await packageToggle.click()
    await expect(page.locator('.plugin-workbench__rail--package')).toHaveAttribute(
      'aria-hidden',
      'true'
    )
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
    // The settings' first tab reads the browser settings; how it shows them is not what this checks.
    await page.route('**/console/browser', (route) => route.fulfill({ status: 503, json: { detail: 'not in this fixture' } }))
    const settings = sidebar.getByRole('button', { name: 'Settings', exact: true })
    await settings.focus()
    await page.keyboard.press('Enter')
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/familiars/runtime?tab=builtin`)
    await expect(settings).toHaveAttribute('aria-current', 'page')
    // The page shown (the one fading out after the click is aria-hidden until it is gone).
    const live = page.locator('.console-page:not([aria-hidden="true"])')
    await expect(live.locator('.console-head__title')).toHaveText('Settings')
    await expect(live.locator('.console-tabs [aria-current="page"]')).toHaveText('Built-in abilities')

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
    await expect(page.locator('.plugin-workbench')).toBeVisible()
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
 * Layout targets for plugin cards, expressed as relations rather than pixels:
 * - a card is exactly three sections: header (name + state), body, footer;
 * - cards in one grid row start their header and body on shared lines;
 * - the footer content hugs the card bottom with one inset for every card,
 *   so an optional action never leaves an empty band at the bottom;
 * - metadata and the action share one centre line when they fit on one
 *   line, and the action always sits at the trailing inset.
 * Returns human-readable violations so failures say what broke.
 */
async function expectOrderedCards(page: Page) {
  await expect.poll(() => page.locator('.plugin-card').evaluateAll(cards => {
    const issues: string[] = []
    const visible = (element: Element) => {
      const box = element.getBoundingClientRect()
      return box.width > 0 && box.height > 0
    }
    const rows = new Map<number, { name: string; header: number; body: number; contentBottom: number }[]>()
    const bottomInsets: number[] = []
    for (const card of cards) {
      const name = card.querySelector('.plugin-name')?.textContent?.trim() || '?'
      const content = card.querySelector(':scope > .plugin-card__content')
      const sections = Array.from(content?.children ?? [], child => child.className.split(' ')[0])
      if (!content || sections.join() !== 'plugin-card-header,plugin-card-body,plugin-card-footer') {
        issues.push(`${name}: sections are ${sections.join()}`)
        continue
      }
      const [header, body] = Array.from(content.children, child => child.getBoundingClientRect())
      const box = card.getBoundingClientRect()
      const controls = Array.from(content.lastElementChild!.querySelectorAll(
        '.plugin-version-tag, .source-tag, [data-testid="plugin-open-ui"]'
      )).filter(visible).map(element => element.getBoundingClientRect())
      if (!controls.length) {
        issues.push(`${name}: footer has no visible controls`)
        continue
      }
      const contentBottom = Math.max(...controls.map(control => control.bottom))
      bottomInsets.push(box.bottom - contentBottom)
      const action = card.querySelector('.plugin-card-footer [data-testid="plugin-open-ui"]')
      const meta = card.querySelector('.plugin-card-footer__main')
      if (action && meta) {
        const actionBox = action.getBoundingClientRect()
        const metaBox = meta.getBoundingClientRect()
        const sameLine = actionBox.top < metaBox.bottom - 1
        const centre = (rect: DOMRect) => rect.top + rect.height / 2
        if (sameLine && Math.abs(centre(actionBox) - centre(metaBox)) > 1) {
          issues.push(`${name}: action is off the metadata centre line`)
        }
        if (Math.abs(box.right - actionBox.right - (metaBox.left - box.left)) > 1) {
          issues.push(`${name}: action is not at the trailing inset`)
        }
      }
      const key = Math.round(box.top)
      rows.set(key, [...(rows.get(key) || []), {
        name, header: header!.top, body: body!.top, contentBottom,
      }])
    }
    for (const row of rows.values()) {
      for (const field of ['header', 'body', 'contentBottom'] as const) {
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
      await expect(page.locator('.plugin-card')).toHaveCount(8)
      await page.evaluate(({ zoom, fontSize }) => {
        document.documentElement.style.zoom = String(zoom)
        document.documentElement.style.fontSize = `${fontSize}px`
      }, scenario)
      await expectOrderedCards(page)
      await expect(page.locator('.plugin-start-mode')).toHaveCount(4)
      await expect(page.locator('.plugin-start-mode svg[aria-hidden="true"]')).toHaveCount(4)
      await expect(page.locator('.plugin-entries')).toHaveCount(0)
      await expect(page.locator('.plugin-workbench')).not.toContainText(scenario.locale === 'zh-CN' ? '手动启动' : /manual start/i)
      const first = page.locator('.plugin-card').first()
      // Short-only rows must not reserve an imaginary second title line.
      const gap = await first.evaluate(card => {
        const title = card.querySelector('.plugin-name')!.getBoundingClientRect()
        const states = card.querySelector('.plugin-statuses')!
        const contentTop = Math.min(...Array.from(states.children, child => child.getBoundingClientRect().top))
        return contentTop - title.bottom
      })
      expect(gap).toBeGreaterThanOrEqual(7 * scenario.zoom)
      expect(gap).toBeLessThanOrEqual(9 * scenario.zoom)
      await expect(first.locator('footer [data-testid="plugin-open-ui"]')).toBeVisible()
      expect(await page.locator('.plugin-card').evaluateAll(cards => cards.every(card => {
        const box = card.getBoundingClientRect()
        return card.scrollWidth <= card.clientWidth + 1 &&
          [...card.querySelectorAll('.plugin-name__button, .plugin-start-mode, .plugin-version-tag, .plugin-ui-action')]
            .every(element => {
              const bounds = element.getBoundingClientRect()
              return bounds.left >= box.left && bounds.right <= box.right + 1 &&
                element.scrollWidth <= element.clientWidth + 1
            })
      }))).toBe(true)
      await page.locator('[data-yui-guide-id="plugin-list-multi-select"]').click()
      await expect(page.locator('.grid-section__select')).toHaveCount(8)
      await page.locator('.grid-section__select').first().click()
      await expect(page.locator('.grid-section__select').first()).toHaveAttribute('aria-pressed', 'true')
    })
  })
}

appearanceTest('workbench header keeps one action row and collapses labels when narrow', async ({ page }) => {
  await installCardLayoutFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  // 英文带文字的按钮行约 1202px；侧边栏展开时 1600px 视口给头部留出约 1304px。
  await page.setViewportSize({ width: 1600, height: 1000 })
  await page.route('**/plugin/metrics/**', route => route.fulfill({ json: { metrics: null } }))
  // Keep the boot update popup from covering the header actions.
  await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', route =>
    route.fulfill({ json: { items: [{ plugin_id: '42', version: '1.0.0' }] } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-card')).toHaveCount(8)

  const header = page.locator('.workbench-header')
  const actions = page.getByTestId('plugin-list-header-actions')
  // 控件高度不一、按中线对齐，所以按竖直中点判断是否同一行。
  const rowCenters = () => header.evaluate(element => [
    ...element.querySelectorAll('.workbench-header__market > *, .header-actions > .el-button, .header-actions > .el-dropdown'),
  ].map(child => {
    const rect = child.getBoundingClientRect()
    return `${child.className.toString().split(' ')[0]}:${Math.round(rect.top + rect.height / 2)}`
  }))
  const centers = await rowCenters()
  expect(new Set(centers.map(entry => entry.split(':')[1])).size, centers.join(' ')).toBe(1)
  // 1A 顶栏主次层次：整行顶栏只有「获取新插件」是点亮主按钮；右侧仅保留「多选」（两框一√图标）与「更多」（导入/打包/镜像源/刷新收进其中）。
  await expect(header.locator('.el-button--primary:not(.is-plain)')).toHaveCount(1)
  await expect(header.locator('[data-yui-guide-id="plugin-list-market-toggle"]')).toHaveClass(/el-button--primary/)
  await expect(header.locator('[data-yui-guide-id="plugin-list-market-toggle"]')).not.toHaveClass(/is-plain/)
  await expect(actions.locator('.el-button--primary:not(.is-plain)')).toHaveCount(0)
  await expect(actions.locator(':scope > .el-button')).toHaveCount(1)
  const multiSelectButton = actions.locator('[data-yui-guide-id="plugin-list-multi-select"]')
  await expect(multiSelectButton).toBeVisible()
  await expect(multiSelectButton.locator('svg.multi-select-icon')).toBeVisible()
  await expect(header.locator('[data-yui-guide-id="plugin-list-import"]')).toHaveCount(0)
  await expect(header.locator('[data-yui-guide-id="plugin-list-package-panel-toggle"]')).toHaveCount(0)
  await expect(header.locator('[data-yui-guide-id="plugin-list-mirror-source-toggle"]')).toHaveCount(0)
  await expect(header.locator('[data-yui-guide-id="plugin-list-refresh"]')).toHaveCount(0)

  const moreActions = page.getByTestId('plugin-list-more-actions')
  await expect(moreActions).toHaveAccessibleName('More')
  await moreActions.click()
  await expect(page.locator('[data-yui-guide-id="plugin-list-import"]')).toHaveAccessibleName('Import')
  await expect(page.locator('[data-yui-guide-id="plugin-list-package-panel-toggle"]')).toHaveAccessibleName('Plugin Packaging')
  await expect(page.locator('[data-yui-guide-id="plugin-list-mirror-source-toggle"]')).toHaveAccessibleName('Mirror Source')
  await expect(page.locator('[data-yui-guide-id="plugin-list-refresh"]')).toHaveAccessibleName('Refresh')
  const metricsItem = page.locator('[data-yui-guide-id="plugin-list-metrics-toggle"]')
  await expect(metricsItem).toHaveAccessibleName('Show Metrics')
  await expect(metricsItem.locator('.header-more-menu__check')).not.toHaveClass(/is-checked/)
  await metricsItem.click()
  await moreActions.click()
  await expect(metricsItem).toHaveAccessibleName('Hide Metrics')
  await expect(metricsItem.locator('.header-more-menu__check')).toHaveClass(/is-checked/)
  await page.keyboard.press('Escape')

  await page.setViewportSize({ width: 800, height: 1000 })
  expect(await header.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
  // 顶栏精简后在更窄的宽度才需要收起标签；验证窄窗收起后文字隐藏、无障碍名完备且零横向溢出。
  await page.setViewportSize({ width: 520, height: 1000 })
  await expect(header).toHaveClass(/workbench-header--compact/)
  await expect(multiSelectButton.locator('[data-motion-label]')).toBeHidden()
  await expect(multiSelectButton).toHaveAccessibleName('Multi-select')
  await expect(actions.locator('[data-yui-guide-id="plugin-list-import"]')).toHaveCount(0)
  expect(await header.evaluate(element => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
})

appearanceTest('card extras, themes and layout switches preserve aligned, reachable content', async ({ page }) => {
  await installCardLayoutFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.route('**/plugin/metrics/**', route => route.fulfill({ json: { metrics: {
    plugin_id: new URL(route.request().url()).pathname.split('/').pop(),
    timestamp: Date.now(), cpu_percent: 3.5, memory_mb: 128, num_threads: 4,
    pending_requests: 2, total_executions: 1234,
  } } }))
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-card')).toHaveCount(8)
  // 夹具带有可更新版本，启动时会弹出更新浮窗并盖住头部操作。
  await page.locator('.update-float__icon-btn[title="Close"]').click()
  const moreActions = page.getByTestId('plugin-list-more-actions')
  await moreActions.click()
  await page.locator('[data-yui-guide-id="plugin-list-metrics-toggle"]').click()
  await moreActions.click()
  await page.locator('[data-yui-guide-id="plugin-list-source-toggle"]').click()
  await expect(page.locator('.plugin-card .metrics-bar')).toHaveCount(8)
  await expect(page.locator('.plugin-card').first().locator('.metrics-bar')).toContainText('3.5%')
  await expect(page.locator('.plugin-card .source-detail-bar')).toHaveCount(8)
  await chooseTheme(page, 'dark')
  for (const [mode, label] of [
    ['single', 'Single'],
    ['double', 'Double'],
    ['list', 'List'],
    ['compact', 'Compact'],
  ] as const) {
    const switcherOption = page.locator(
      `[data-yui-guide-id="plugin-list-layout-mode"] [data-layout-mode="${mode}"]`
    )
    await expect(switcherOption).toHaveAttribute('aria-label', label)
    await expect(switcherOption.locator('svg.wb-layout-switcher__icon')).toBeVisible()
    await switcherOption.click()
    const entries = page.locator(mode === 'list' ? '.plugin-list-row-card' : '.plugin-card')
    await expect(entries).toHaveCount(8)
    await expect(entries.first().getByTestId('plugin-open-ui')).toBeVisible()
    expect(await entries.evaluateAll(cards => cards.every(card => card.scrollWidth <= card.clientWidth + 1))).toBe(true)
    if (mode !== 'list') {
      await expectOrderedCards(page)
      const first = entries.first()
      expect(await first.evaluate(card => {
        const footer = card.querySelector('footer')!.getBoundingClientRect()
        const extras = card.querySelector('.source-detail-bar')!.getBoundingClientRect()
        return footer.top >= extras.bottom
      })).toBe(true)
    }
  }
})

appearanceTest('large card grids keep real track sizes when scrolling and filtering', async ({ page }) => {
  await installCardLayoutFixture(page, 84)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-card')).toHaveCount(84)
  const last = page.locator('.plugin-card').last()
  await last.scrollIntoViewIfNeeded()
  await expect(last.getByTestId('plugin-details-button')).toBeInViewport()
  const height = await last.evaluate(card => card.getBoundingClientRect().height)
  expect(height).toBeGreaterThan(100)
  await page.getByPlaceholder('Filter plugins').fill('NEKO Live')
  await expect(page.locator('.plugin-card')).toHaveCount(1)
  await expect(page.getByTestId('plugin-details-button')).toHaveText('NEKO Live')
  expect(await page.locator('.plugin-card').evaluate(card => card.scrollHeight <= card.clientHeight + 1)).toBe(true)
})

appearanceTest('contrast checks use the card surface below transparent content', async ({ page }) => {
  await installCardLayoutFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-card')).toHaveCount(8)
  const selector = '.plugin-card .plugin-description'
  const card = page.locator('.plugin-card').first()
  await card.evaluate(element => {
    const card = element as HTMLElement
    const surface = element.querySelector<HTMLElement>('.plugin-card__surface')!
    const text = element.querySelector<HTMLElement>('.plugin-description')!
    card.style.backgroundColor = 'white'
    surface.style.backgroundColor = 'black'
    text.style.color = 'black'
  })
  const failures = await contrastFailures(page, [selector])
  expect(failures).toHaveLength(1)
  expect(failures[0]).toMatchObject({ selector, background: [0, 0, 0], ratio: 1 })

  // An opaque descendant still owns its own backdrop.
  await card.locator('.plugin-description').evaluate(element => {
    (element as HTMLElement).style.backgroundColor = 'white'
  })
  expect(await contrastFailures(page, [selector])).toEqual([])

  // A translucent surface must be composited over the card's ancestor fill.
  await card.evaluate(element => {
    element.querySelector<HTMLElement>('.plugin-description')!.style.backgroundColor = 'transparent'
    element.querySelector<HTMLElement>('.plugin-card__surface')!.style.backgroundColor = 'rgba(0, 0, 0, 0.5)'
  })
  const translucent = await contrastFailures(page, [selector], 7)
  expect(translucent).toHaveLength(1)
  expect(translucent[0]!.background).toEqual([127, 127, 127])

  // Translucent foreground color and element opacity must be composited over the backdrop.
  await card.evaluate(element => {
    const surface = element.querySelector<HTMLElement>('.plugin-card__surface')!
    const text = element.querySelector<HTMLElement>('.plugin-description')!
    surface.style.backgroundColor = 'white'
    text.style.color = 'rgba(0, 0, 0, 0.2)'
    text.style.opacity = '1'
  })
  expect(await contrastFailures(page, [selector])).toHaveLength(1)

  await card.evaluate(element => {
    const text = element.querySelector<HTMLElement>('.plugin-description')!
    text.style.color = 'black'
    text.style.opacity = '0.2'
  })
  expect(await contrastFailures(page, [selector])).toHaveLength(1)

  // Transparent gradient stops must still composite over the underlying surface (never allOpaque):
  // if `transparent` were ignored, white text on black would falsely score 21:1; composited over
  // the white surface beneath it yields 1:1.
  await card.evaluate(element => {
    const surface = element.querySelector<HTMLElement>('.plugin-card__surface')!
    const text = element.querySelector<HTMLElement>('.plugin-description')!
    surface.style.backgroundColor = 'white'
    text.style.opacity = '1'
    text.style.color = 'white'
    text.style.backgroundImage = 'linear-gradient(black, transparent)'
  })
  const transparentGradient = await contrastFailures(page, [selector])
  expect(transparentGradient).toHaveLength(1)
  expect(transparentGradient[0]!.ratio).toBeCloseTo(1, 2)

  // Ancestor group opacity (< 1) flattens BOTH the container's fill and its child text over the
  // outer backdrop: white text inside an opacity: 0.5 black box on a white card yields ~3.95:1.
  await card.evaluate(element => {
    const host = element as HTMLElement
    const surface = element.querySelector<HTMLElement>('.plugin-card__surface')!
    const content = element.querySelector<HTMLElement>('.plugin-card__content')!
    const text = element.querySelector<HTMLElement>('.plugin-description')!
    host.style.backgroundColor = 'white'
    surface.style.backgroundColor = 'transparent'
    content.style.backgroundColor = 'black'
    content.style.opacity = '0.5'
    text.style.backgroundColor = 'transparent'
    text.style.backgroundImage = 'none'
    text.style.color = 'white'
    text.style.opacity = '1'
  })
  const groupOpacity = await contrastFailures(page, [selector])
  expect(groupOpacity).toHaveLength(1)
  expect(groupOpacity[0]!.ratio).toBeGreaterThan(3.5)
  expect(groupOpacity[0]!.ratio).toBeLessThan(4.3)
})

appearanceTest('dark surfaces and accent controls remain legible and restore the light palette', async ({ page }) => {
  await installCardLayoutFixture(page)
  // Keep the boot update popup from covering the controls under inspection.
  await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', route =>
    route.fulfill({ json: { items: [{ plugin_id: '42', version: '1.0.0' }] } })
  )
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-card')).toHaveCount(8)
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
      readSurface(document.querySelector('.plugin-card__surface')!),
      readSurface(document.querySelector('.wb-filter-bar')!),
      readSurface(document.querySelector('.plugin-description')!),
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
  const dayLitSegmentSelectors = [
    '.market-trigger.el-button--primary:not(.is-plain)',
  ]
  const cardSelectors = [
    '.plugin-description', '.plugin-start-mode', '.plugin-version-tag', '.status-tag',
    '.plugin-ui-action',
    '.wb-group-tabs .el-checkbox-button.is-checked .el-checkbox-button__inner',
    '.wb-layout-group .el-radio-button.is-active .el-radio-button__inner',
    ...dayLitSegmentSelectors,
  ]
  await readable(cardSelectors)
  const darkPalette = await palette()
  expect(backgrounds(darkPalette)).not.toEqual(backgrounds(lightPalette))
  expect(new Set(darkPalette.slice(0, 4).map(([background]) => background)).size).toBeGreaterThanOrEqual(3)

  await page.locator('.plugin-card').first().click({ button: 'right' })
  const contextMenu = page.locator('.context-menu')
  await expect(contextMenu).toBeVisible()
  await expect(contextMenu).toHaveCSS('background-image', 'none')
  await expect(contextMenu).toHaveCSS('backdrop-filter', 'none')
  await readable(['.context-menu__item'])
  await page.keyboard.press('Escape')
  await expect(contextMenu).not.toBeVisible()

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
  await readable(cardSelectors, { allowDayLitWhiteSelectors: dayLitSegmentSelectors })
})

appearanceTest('segmented controls frame only the selection and keep a keyboard focus ring', async ({ page }) => {
  await installCardLayoutFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1600, height: 900 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-card')).toHaveCount(8)
  // 2A 去胶囊：分组筛选用无外框底线页签，布局切换用紧凑图标按钮，两者均不再使用 .wb-segmented 药丸壳。
  await expect(page.locator('.wb-group-filter .wb-segmented')).toHaveCount(0)
  await expect(page.locator('.wb-layout-switcher .wb-segmented')).toHaveCount(0)

  const marked = () => page.evaluate(() => {
    const groupItems = [...document.querySelectorAll('.wb-group-tabs .el-checkbox-button')]
    const layoutItems = [...document.querySelectorAll('.wb-layout-group .el-radio-button')]
    const inner = (item: Element) => getComputedStyle(item.querySelector(':is(.el-radio-button__inner, .el-checkbox-button__inner)')!)
    const after = (item: Element) => getComputedStyle(item.querySelector(':is(.el-radio-button__inner, .el-checkbox-button__inner)')!, '::after')
    const label = (item: Element) => item.textContent!.replace(/\s+/g, ' ').trim()
    const isLit = (s: CSSStyleDeclaration) =>
      s.backgroundImage !== 'none' ||
      (s.backgroundColor !== 'rgba(0, 0, 0, 0)' && s.backgroundColor !== 'transparent')
    return {
      underlinedGroups: groupItems.filter(item => parseFloat(after(item).opacity) > 0.5).map(label),
      activeLayouts: layoutItems.filter(item => isLit(inner(item))).map(item => item.getAttribute('data-layout-mode')),
      outlined: [...groupItems, ...layoutItems]
        .filter(item => inner(item).outlineStyle !== 'none')
        .map(item => item.getAttribute('data-layout-mode') || label(item)),
    }
  })
  const groups = page.locator('.wb-group-filter .el-checkbox-button')
  const pluginGroup = (await groups.nth(0).textContent())!.replace(/\s+/g, ' ').trim()
  const compactMode = await page.locator('.wb-layout-switcher .el-radio-button.is-active').getAttribute('data-layout-mode')

  // 全选态读作“未筛选”，因此底线页签保持安静无高亮底线，仅布局图标按钮标出当前态。
  await expect.poll(marked).toEqual({ underlinedGroups: [], activeLayouts: [compactMode], outlined: [] })

  // 取消勾选其中一个分组后，仅保留的筛选分组显示主色底线；鼠标点击不留焦点框。
  await groups.nth(1).click()
  await page.mouse.move(0, 0)
  await expect.poll(marked).toEqual({ underlinedGroups: [pluginGroup], activeLayouts: [compactMode], outlined: [] })
  await groups.nth(1).click()
  await page.mouse.move(0, 0)
  await expect.poll(marked).toEqual({ underlinedGroups: [], activeLayouts: [compactMode], outlined: [] })

  await page.locator('.wb-layout-switcher .el-radio-button__original-radio').last().focus()
  await page.keyboard.press('ArrowLeft')
  const focusedMode = await page.locator('.wb-layout-switcher .el-radio-button.is-active').getAttribute('data-layout-mode')
  await expect.poll(marked).toEqual({ underlinedGroups: [], activeLayouts: [focusedMode], outlined: [focusedMode] })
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
    await expect(page.locator('.plugin-card')).toHaveCount(8)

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

          // Exempt semantic warning tokens and status dots from day-gold hue gate.
          // Stars (.nk-star) are strictly NOT exempt: 晴窗 forbids gold stars.
          const semanticExempt =
            mode === 'light' &&
            Boolean(
              node.closest(
                '.el-tag--warning, .el-alert--warning, .nk-status--warn, .nk-accent-card--warn, [data-tier="medium"], .status-dot'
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
      // De-pilled filter tabs & icon layout switcher stay borderless/transparent on /ui/plugins,
      // while segmented controls (in PackageManagerPanel) preserve full pill radius on first/last items.
      expect(
        await page.locator('.wb-group-tabs, .wb-layout-group').evaluateAll((containers) =>
          containers.length === 2 &&
          containers.every((container) => {
            const s = getComputedStyle(container)
            return s.backgroundColor === 'rgba(0, 0, 0, 0)' && s.borderTopWidth === '0px'
          })
        )
      ).toBe(true)
      await page.getByTestId('plugin-list-more-actions').click()
      await page.locator('[data-yui-guide-id="plugin-list-package-panel-toggle"]').click()
      await expect(page.locator('.package-manager--embedded .wb-segmented')).toBeVisible()
      expect(
        await page.locator('.package-manager--embedded .wb-segmented :is(.el-radio-button, .el-checkbox-button):is(:first-child, :last-child) :is(.el-radio-button__inner, .el-checkbox-button__inner)').evaluateAll((items) =>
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
      await page.getByTestId('plugin-list-more-actions').click()
      await page.locator('[data-yui-guide-id="plugin-list-package-panel-toggle"]').click()
      await expect(page.locator('.plugin-workbench__rail--package')).toHaveAttribute('aria-hidden', 'true')
      await assertZeroShiftHover('.plugin-card', '.plugin-card__surface')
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

        const searchInput = document.querySelector('.wb-filter-bar input.el-input__inner')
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

      // Also audit Plugin Detail (<el-descriptions> + <el-switch>) via SPA navigation
      // (avoiding page.goto which would re-run addInitScript and reset neko-dark-mode).
      await page.getByRole('button', { name: 'Plugins', exact: true }).click()
      await expect(page.locator('.plugin-card')).toHaveCount(8)
      await page.locator('.plugin-card').first().getByTestId('plugin-details-button').click()
      await expect(page.locator('.plugin-detail .el-descriptions')).toBeVisible()
      await expect(page.locator('.plugin-detail [data-testid="plugin-auto-start-switch"]')).toBeVisible()
      await expect.poll(() => auditThemePage(mode)).toEqual({
        colorViolations: [],
        weightViolations: [],
      })
      if (mode === 'dark') {
        expect(
          await page.locator('.plugin-detail .el-descriptions').evaluate((el) => {
            const body = el.querySelector('.el-descriptions__body')!
            const label = el.querySelector('.el-descriptions__label')!
            return {
              bodyBg: getComputedStyle(body).backgroundColor,
              labelBg: getComputedStyle(label).backgroundColor,
            }
          })
        ).not.toMatchObject({ bodyBg: 'rgb(255, 255, 255)' })
      }

      await page.getByRole('button', { name: 'Plugins', exact: true }).click()
      await expect(page.locator('.plugin-card')).toHaveCount(8)
    }
  }
)

for (const locale of ['ru', 'ja'] as const) {
  test.describe(`${locale} responsive overflow guardrails`, () => {
    appearanceTest.use({ appLocale: locale })
    appearanceTest(
      `keeps segmented controls, cards, list rows, and detail tables free of horizontal overflow in ${locale}`,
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
          await expect(page.locator('.plugin-card')).toHaveCount(8)
          expect(
            await page.evaluate(() => ({
              docOverflow: document.documentElement.scrollWidth - window.innerWidth,
              headerOverflow: (() => {
                const h = document.querySelector('.workbench-header')
                return h ? h.scrollWidth - h.clientWidth : 0
              })(),
              segmentedOverflow: [...document.querySelectorAll('.wb-segmented, .wb-group-tabs, .wb-layout-group')].some(
                (el) => el.scrollWidth > el.clientWidth + 1
              ),
              cardOverflow: [...document.querySelectorAll('.plugin-card')].some(
                (el) => el.scrollWidth > el.clientWidth + 1
              ),
              titlebarSeamOverflow: (() => {
                const left = document.querySelector('.titlebar-left')
                const text = document.querySelector('.titlebar-text')
                const sidebar = document.querySelector('.app-sidebar')
                if (!left || !sidebar) return false
                const rightEdge = Math.max(
                  left.getBoundingClientRect().right,
                  text ? text.getBoundingClientRect().right : 0
                )
                return rightEdge > sidebar.getBoundingClientRect().right + 1
              })(),
              titlebarBrandTruncated: (() => {
                const text = document.querySelector('.titlebar-text') as HTMLElement | null
                return text ? text.scrollWidth > text.clientWidth + 1 : true
              })(),
            }))
          ).toEqual({
            docOverflow: 0,
            headerOverflow: 0,
            segmentedOverflow: false,
            cardOverflow: false,
            titlebarSeamOverflow: false,
            titlebarBrandTruncated: false,
          })

          // Switch to List layout and confirm list rows stay inside viewport width.
          await page.locator('[data-yui-guide-id="plugin-list-layout-mode"] .el-radio-button').first().click()
          await expect(page.locator('.plugin-list-row-card')).toHaveCount(8)
          expect(
            await page.evaluate(() => ({
              docOverflow: document.documentElement.scrollWidth - window.innerWidth,
              rowOverflow: [...document.querySelectorAll('.plugin-list-row-card')].some(
                (el) => el.scrollWidth > el.clientWidth + 1
              ),
            }))
          ).toEqual({ docOverflow: 0, rowOverflow: false })

          // Plugin detail entry table must keep both the table scroll container and row actions
          // unclipped without causing document horizontal overflow.
          await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/layout_0?tab=entries`)
          await expect(page.locator('.plugin-detail')).toBeVisible()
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
    'enforces count baseline alignment, de-pilled cards, context menu proportions, single-layer packaging drawer, view left clearance, and 4A dashboard',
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
      await expect(page.locator('.plugin-card')).toHaveCount(8)

      // Top titlebar: concise brand without N.E.K.O. prefix, zero truncation, and all 5 top-right buttons
      // conform to the repo-wide ghost `.nk-winbtn` spec (30x30 circles, transparent/borderless at rest, 6px gap).
      const titlebarAudit = await page.evaluate(() => {
        const titlebar = document.querySelector('.window-titlebar') as HTMLElement | null
        const star = document.querySelector('.window-titlebar .titlebar-star') as HTMLElement | null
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
        starSize: 20,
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

      // #1 & R3: 单行内联筛选条合并、WorkbenchGroupFilter 文字与 (count) 基线对齐（误差 <= 1.5px），
      // 且仅存在单一可见分组时不再紧贴页签下方重复渲染同名 GridSection 标题。
      const filterAndSectionAudit = await page.evaluate(() => {
        const bottomOf = (selector: string) => {
          const el = document.querySelector(selector)
          return el ? el.getBoundingClientRect().bottom : null
        }
        const gfLabel = bottomOf('.wb-group-filter__label')
        const gfCount = bottomOf('.wb-group-filter__count')
        const bar = document.querySelector('.plugin-workbench__main .wb-filter-bar')
        const leading = bar?.querySelector('.wb-filter-bar__leading')
        const controls = bar?.querySelector('.wb-filter-bar__controls')
        const footer = bar?.querySelector('.wb-filter-bar__footer')
        const sectionHeaders = [...document.querySelectorAll('.grid-section__header')].map((el) => el.textContent?.trim())
        return {
          groupFilterDiff: gfLabel !== null && gfCount !== null ? Math.abs(gfLabel - gfCount) : 99,
          inlineSingleRow: Boolean(
            leading && controls && footer &&
            Math.abs(leading.getBoundingClientRect().top - controls.getBoundingClientRect().top) <= 6 &&
            Math.abs(leading.getBoundingClientRect().top - footer.getBoundingClientRect().top) <= 6,
          ),
          sectionHeaders,
        }
      })
      expect(filterAndSectionAudit.groupFilterDiff, 'WorkbenchGroupFilter 汉字与计数基线错位').toBeLessThanOrEqual(1.5)
      expect(filterAndSectionAudit.inlineSingleRow, '桌面端筛选栏应合并为单行内联条').toBe(true)
      expect(filterAndSectionAudit.sectionHeaders, '单一可见分组不应重复渲染首组标题').toEqual([])

      // #8/#9: 卡片去胶囊（状态/版本/来源/自动启动均透明无边框、状态圆点 8×8、footer 用 · 分隔纯文本元信息）。
      const cardAudit = await page.locator('.plugin-card').first().evaluate((card) => {
        const statusTag = card.querySelector('.status-tag')!
        const statusStyle = getComputedStyle(statusTag)
        const dot = card.querySelector('.status-dot')!.getBoundingClientRect()
        const metaItems = [...card.querySelectorAll('.status-tag, .plugin-version-tag, .source-tag, .plugin-start-mode')]
        return {
          metaCount: metaItems.length,
          allDePilled: metaItems.every((el) => {
            const cs = getComputedStyle(el)
            return cs.backgroundColor === 'rgba(0, 0, 0, 0)' && cs.borderTopWidth === '0px'
          }),
          statusBg: statusStyle.backgroundColor,
          statusBorder: statusStyle.borderTopWidth,
          dotWidth: Math.round(dot.width),
          dotHeight: Math.round(dot.height),
          hasMetaSep: card.querySelectorAll('.plugin-meta-sep').length > 0,
        }
      })
      expect(cardAudit.metaCount).toBeGreaterThanOrEqual(3)
      expect(cardAudit).toMatchObject({
        allDePilled: true,
        statusBg: 'rgba(0, 0, 0, 0)',
        statusBorder: '0px',
        dotWidth: 8,
        dotHeight: 8,
        hasMetaSep: true,
      })

      // #3: 右键菜单无 28x28 图标底盒（透明 16x16）、文字字号 >= 14px。
      await page.locator('.plugin-card').first().click({ button: 'right' })
      await expect(page.locator('.context-menu')).toBeVisible()
      const menuAudit = await page.locator('.context-menu').evaluate((menu) => {
        const icons = [...menu.querySelectorAll('.context-menu__icon')]
        const labels = [...menu.querySelectorAll('.context-menu__label')]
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
      expect(menuAudit.allCompactTransparentIcons, '右键菜单图标恢复了厚底盒').toBe(true)
      expect(menuAudit.minLabelFontPx, '右键菜单文字过小').toBeGreaterThanOrEqual(14)
      await page.keyboard.press('Escape')

      // #4 (3A): 插件打包抽屉单层去套娃、无重复标题、无 el-tag 胶囊、无 staging 黑话、高级选项默认折叠。
      await page.getByTestId('plugin-list-more-actions').click()
      await page.locator('[data-yui-guide-id="plugin-list-package-panel-toggle"]').click()
      const pkg = page.locator('.plugin-workbench__rail--package .package-manager--embedded')
      await expect(pkg).toBeVisible()
      const pkgAudit = await pkg.evaluate((root) => ({
        titleCount: root.querySelectorAll('.pkg-header__title').length,
        titleText: root.querySelector('.pkg-header__title')?.textContent?.trim() ?? '',
        nestedCardCount: root.querySelectorAll('.el-card').length,
        elTagCount: root.querySelectorAll('.el-tag').length,
        fullText: root.textContent ?? '',
        advancedOpenByDefault: (root.querySelector('details.pkg-advanced') as HTMLDetailsElement | null)?.open ?? true,
      }))
      expect(pkgAudit.titleCount).toBe(1)
      expect(pkgAudit.titleText).toBe('插件打包')
      expect(pkgAudit.nestedCardCount, '打包抽屉重新引入了嵌套 el-card').toBe(0)
      expect(pkgAudit.elTagCount, '打包抽屉重新引入了 el-tag 胶囊计数').toBe(0)
      expect(pkgAudit.fullText).not.toContain('包管理')
      expect(pkgAudit.fullText.toLowerCase()).not.toContain('staging')
      expect(pkgAudit.advancedOpenByDefault, '高级选项应默认折叠').toBe(false)

      await pkg.locator('.pkg-advanced__summary').click()
      await expect(pkg.locator('details.pkg-advanced')).toHaveAttribute('open', '')
      await expect(pkg.locator('.pkg-advanced__body')).toContainText('保留打包临时目录')
      const switchWidth = await pkg.locator('.pkg-advanced__body .el-switch__core').evaluate(
        (el) => el.getBoundingClientRect().width
      )
      expect(switchWidth, '高级选项开关丢失标准肉球宽度').toBeGreaterThanOrEqual(44)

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
