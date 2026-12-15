import { expect, test, type Page } from '@playwright/test'
import {
  PREVIEW_ORIGIN,
  collectVueResolutionWarnings,
  stubCorePluginManagerApis,
} from './plugin-manager-test-helpers'

async function stubPluginManagerApis(page: Page) {
  await stubCorePluginManagerApis(page)
  await page.route('**/plugins/refresh', (route) =>
    route.fulfill({
      json: {
        success: true,
        added: [],
        updated: [],
        removed: [],
        removed_running: [],
        unchanged: [],
        failed: [],
        scanned_count: 0,
      },
    })
  )
  await page.route('**/market/status', (route) =>
    route.fulfill({
      json: {
        market_url: 'https://market.example.test',
        market_web_url: 'https://market.example.test',
      },
    })
  )
  await page.route('**/market/bridge-token', (route) =>
    route.fulfill({
      json: { bridge_token: 'test-bridge-token' },
    })
  )
  await page.route('**/market/oauth/status', (route) =>
    route.fulfill({
      json: {
        authenticated: true,
        auth_state: 'connected',
        profile: { username: 'neko', display_name: 'Neko' },
      },
    })
  )
  await page.route('**/plugin/*/logs*', (route) =>
    route.fulfill({
      json: { plugin_id: 'demo', logs: [], total_lines: 0, returned_lines: 0 },
    })
  )
  await page.route('**/plugin/metrics/*', (route) =>
    route.fulfill({ json: { plugin_id: 'demo', metrics: null } })
  )
  await page.route('**/plugin/*/config/base', (route) =>
    route.fulfill({ json: { schema: {}, config: {} } })
  )
  await page.route('**/plugin/*/config/profiles', (route) =>
    route.fulfill({ json: { profiles: [], active_profile: null } })
  )
  await page.route('**/plugin/*/config', (route) =>
    route.fulfill({ json: { schema: {}, config: {} } })
  )
  await page.route('**/market/installed*', (route) => route.fulfill({ json: { installed: [] } }))
  await page.routeWebSocket('**/ws/**', () => {})
}

test.beforeEach(async ({ page }) => {
  await stubPluginManagerApis(page)
})

test('preserves the global message offset and overlay z-index', async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('neko-dark-mode', 'true')
  })
  // A message: refreshing the plugin list while the status read fails warns of a partial refresh.
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.installed')).toBeVisible()
  await page.route('**/plugin/status*', (route) => route.fulfill({ status: 500, json: { detail: 'unavailable' } }))
  await page.getByTestId('plugin-list-more-actions').click()
  await page.locator('.action-menu__popper:visible [data-action="refresh"]').click()

  // The failed read and the partial refresh each say so: the first message is the one at the top.
  const message = page.locator('.el-message').first()
  await expect(message).toBeVisible()
  await expect(message).toHaveCSS('top', '54px')
  expect(
    Number(await message.evaluate((element) => getComputedStyle(element).zIndex))
  ).toBeGreaterThan(12000)
  await expect(page.locator('html')).toHaveClass(/dark/)
})

test('resolves routed components and the loading directive in the market head', async ({
  page,
}) => {
  let finishAccountSummary: (() => void) | undefined
  const accountSummaryGate = new Promise<void>((resolve) => {
    finishAccountSummary = resolve
  })
  const resolutionWarnings = collectVueResolutionWarnings(page)
  await page.route('**/market/oauth/account-summary', async (route) => {
    await accountSummaryGate
    await route.fulfill({
      json: {
        authenticated: true,
        profile: { username: 'neko', display_name: 'Neko' },
        market: { plugins_count: 0, downloads_count: 0 },
      },
    })
  })

  // The market account sits in the Market tab's head now (it was on the plugin list's toolbar).
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  await expect(page.locator('.market-panel')).toBeVisible()
  await page.locator('[data-testid="market-account"][data-account="connected"]').click()

  const accountCard = page.locator('.market-account')
  await expect(accountCard).toBeVisible()
  await expect(accountCard.locator('.el-loading-mask')).toBeVisible()

  finishAccountSummary?.()
  await expect(accountCard.locator('.el-loading-mask')).toHaveCount(0)
  expect(resolutionWarnings).toEqual([])
})

test('preserves the configured Element Plus locale on plugin detail dialogs', async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('locale', 'ja')
    window.localStorage.setItem('neko-dark-mode', 'true')
  })
  await page.route('**/plugins?*', (route) =>
    route.fulfill({
      json: {
        plugins: [
          {
            id: 'demo',
            name: 'Demo',
            description: '',
            version: '1.0.0',
            type: 'plugin',
            status: 'running',
            runtime_enabled: true,
            runtime_auto_start: false,
            entries: [],
            list_actions: [],
          },
        ],
        message: '',
      },
    })
  )
  await page.route('**/plugin/status?*', (route) =>
    route.fulfill({ json: { status: 'running', plugin_id: 'demo' } })
  )
  await page.route('**/plugin/demo/surfaces?*', (route) =>
    route.fulfill({ json: { surfaces: [], warnings: [] } })
  )

  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/demo`)
  await expect(page.locator('.plugin-detail')).toBeVisible()
  await page.getByTestId('plugin-detail-more').click()
  await page.locator('.action-menu__popper:visible [data-action="reload"]').click()

  const messageBox = page.locator('.el-message-box')
  const overlay = page.locator('.el-overlay.is-message-box')
  await expect(messageBox).toBeVisible()
  await expect(overlay).toBeVisible()
  await expect(messageBox.getByRole('button', { name: 'キャンセル' })).toBeVisible()
  expect(
    Number(await overlay.evaluate((element) => getComputedStyle(element).zIndex))
  ).toBeGreaterThan(12000)
  expect(
    await messageBox.evaluate((element) => getComputedStyle(element).backgroundColor)
  ).not.toBe('rgb(255, 255, 255)')
  await messageBox.getByRole('button', { name: 'キャンセル' }).click()
  await expect(messageBox).toHaveCount(0)
})

test('renders every top-level route without unresolved Element Plus components', async ({
  page,
}) => {
  const resolutionWarnings = collectVueResolutionWarnings(page)

  const routes = [
    { path: '/', selector: '.power-home' },
    { path: '/familiars/space', selector: '.familiar-space' },
    { path: '/familiars/runtime', selector: '.familiar-runtime' },
    { path: '/plugins/_overview', selector: '.dashboard' },
    { path: '/plugins', selector: '.installed' },
    { path: '/runs', selector: '.runs-page' },
    { path: '/packages', selector: '.package-manager' },
    { path: '/logs/_server', selector: '.logs-page' },
    { path: '/market', selector: '.market-panel' },
    { path: '/adapter/demo/ui', selector: '.adapter-ui' },
    { path: '/dev', selector: '.dev-center' },
    { path: '/settings', selector: '[data-testid="settings-common"]' },
    { path: '/settings/advanced', selector: '[data-testid="settings-advanced"]' },
    { path: '/dev/plugin/demo', selector: '.diagnose' },
  ]

  for (const route of routes) {
    await page.goto(`${PREVIEW_ORIGIN}/ui${route.path}`)
    await expect(page.locator(route.selector)).toBeVisible()
  }

  expect(resolutionWarnings).toEqual([])
})

for (const initialAutoStart of [undefined, false]) {
  const initialPreference = initialAutoStart === undefined ? 'omitted' : 'false'

  test(`"start with N.E.K.O" stays apart from starting by hand when the preference is ${initialPreference}`, async ({
    page,
  }, testInfo) => {
    // Exercise the built UI and its HTTP contract. This stateful API stub does
    // not claim to verify backend persistence or launch a real plugin process.
    let autoStart: boolean | undefined = initialAutoStart
    let status = 'stopped'
    const mutations: Array<{ method: string; action: string; body: unknown }> = []
    const plugin = () => ({
      id: 'demo',
      name: 'Demo',
      description: '',
      version: '1.0.0',
      type: 'plugin',
      status,
      runtime_enabled: true,
      ...(autoStart === undefined ? {} : { runtime_auto_start: autoStart }),
      entries: [],
      list_actions: [],
    })

    await page.addInitScript(() => {
      window.localStorage.setItem('locale', 'en-US')
    })
    await page.route('**/plugins?*', (route) =>
      route.fulfill({ json: { plugins: [plugin()], message: '' } })
    )
    await page.route((url) => url.pathname === '/plugins/demo', (route) =>
      route.fulfill({ json: { plugin: plugin() } })
    )
    await page.route('**/plugin/status', (route) =>
      route.fulfill({ json: { plugins: { demo: { status, plugin_id: 'demo' } } } })
    )
    await page.route('**/plugin/status?*', (route) =>
      route.fulfill({ json: { status, plugin_id: 'demo' } })
    )
    await page.route('**/plugin/demo/surfaces?*', (route) =>
      route.fulfill({ json: { surfaces: [], warnings: [] } })
    )
    await page.route('**/plugin/demo/config/application-state', (route) =>
      route.fulfill({ json: { plugin_id: 'demo', config_state: 'matched' } })
    )
    await page.route('**/plugin/demo/config/base/effective', (route) =>
      route.fulfill({ json: { schema: {}, config: {} } })
    )
    await page.route('**/api/model-config/plugins/demo/bindings', (route) =>
      route.fulfill({ json: { plugin_id: 'demo', requirements: {}, bindings: {}, ready: true } })
    )
    await page.route(/\/plugin\/demo\/(start|stop|reload|auto-start)$/, (route) => {
      const request = route.request()
      const action = new URL(request.url()).pathname.split('/').pop()!
      const body = request.postDataJSON()
      mutations.push({ method: request.method(), action, body })
      if (action === 'auto-start') {
        autoStart = body.auto_start
      } else {
        status = action === 'stop' ? 'stopped' : 'running'
      }
      return route.fulfill({
        json: { success: true, plugin_id: 'demo', auto_start: autoStart, message: '' },
      })
    })

    // Started by hand, on its diagnosis page: that says nothing about the next time N.E.K.O starts.
    await page.goto(`${PREVIEW_ORIGIN}/ui/dev/plugin/demo`)
    await page.getByRole('button', { name: 'Start', exact: true }).click()
    await expect(page.getByRole('button', { name: 'Stop', exact: true })).toBeEnabled()
    await expect(page.locator('.el-message--success')).toHaveText('Plugin started successfully')
    expect(mutations).toEqual([{ method: 'POST', action: 'start', body: null }])

    // On its own page the choice is in "More".
    await page.getByTestId('diagnose-detail').click()
    await page.getByTestId('plugin-detail-state').click()
    await expect(page.locator('.plugin-bar').getByRole('switch')).toBeChecked()
    const choice = page.locator('.action-menu__popper:visible [data-action="autoStart"]')
    await page.getByTestId('plugin-detail-more').click()
    await expect(choice).toHaveAttribute('data-checked', 'false')
    await choice.click()
    await expect.poll(() => mutations).toEqual([
      { method: 'POST', action: 'start', body: null },
      { method: 'PUT', action: 'auto-start', body: { auto_start: true } },
    ])

    await page.reload()
    await expect(page.getByTestId('detail-state')).toHaveAttribute('data-state', 'on')
    await page.getByTestId('plugin-detail-more').click()
    await expect(choice).toHaveAttribute('data-checked', 'true')
    expect(mutations).toHaveLength(2)

    // Turned off there alone: the plugin goes on running, and is still in use.
    await choice.click()
    await expect.poll(() => mutations.at(-1)).toEqual({ method: 'PUT', action: 'auto-start', body: { auto_start: false } })
    // The answer was taken in (the choice shows it) before looking at what it did not do.
    await expect(page.locator('.el-message--success').last()).toContainText('Demo')
    await expect(page.locator('.action-menu__popper:visible')).toHaveCount(0)
    await page.getByTestId('plugin-detail-more').click()
    await expect(choice).toHaveAttribute('data-checked', 'false')
    await expect(page.getByTestId('detail-state')).toHaveAttribute('data-state', 'on')
    await page.getByTestId('plugin-detail-state').click()
    await expect(page.locator('.plugin-bar').getByRole('switch')).toBeChecked()
    expect(mutations).toHaveLength(3)
    await testInfo.attach(`auto-start-${initialPreference}-after-refresh`, {
      body: await page.screenshot(),
      contentType: 'image/png',
    })
  })
}

// Opening a list that ran out of the window used to scroll the whole page up: the focus moved into the
// list, and the browser brought it into view by moving the (overflow: hidden) page, title bar and all.
test('a card’s menu stays inside a low window and leaves the page where it is', async ({ page }) => {
  const plugins = Array.from({ length: 9 }, (_, index) => ({
    id: `demo-${index}`, name: `Demo ${index}`, description: '', version: '1.0.0', type: 'plugin',
    status: 'running', runtime_enabled: true, entries: [], list_actions: [],
  }))
  await page.route('**/plugins?*', (route) => route.fulfill({ json: { plugins, message: '' } }))
  await page.route('**/plugin/status', (route) =>
    route.fulfill({ json: { plugins: Object.fromEntries(plugins.map(({ id }) => [id, { status: 'running', plugin_id: id }])) } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const more = page.getByTestId('plugin-tile-more').nth(4)
  await expect(more).toBeVisible()
  for (const size of [{ width: 1024, height: 576 }, { width: 729, height: 360 }]) {
    await page.setViewportSize(size)
    await more.evaluate((element) => element.scrollIntoView({ block: 'center' }))
    await more.click()
    const menu = page.locator('.action-menu__popper:visible')
    await expect(menu).toBeVisible()
    const last = menu.locator('.el-dropdown-menu__item').last()
    // The keys work once the opened list has taken the focus.
    await expect.poll(() => menu.evaluate((element) => element.contains(document.activeElement))).toBe(true)
    await page.keyboard.press('End')
    await expect(last).toBeInViewport({ ratio: 1 })
    const box = (await menu.boundingBox())!
    expect(box.y, `top at ${size.height}`).toBeGreaterThanOrEqual(0)
    expect(box.y + box.height, `bottom at ${size.height}`).toBeLessThanOrEqual(size.height)
    expect(await page.evaluate(() => [document.documentElement.scrollTop, document.body.scrollTop])).toEqual([0, 0])
    await page.keyboard.press('Escape')
    await expect(menu).toHaveCount(0)
  }
})
