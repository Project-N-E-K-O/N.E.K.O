import { expect, test } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis, stubPluginPageApis } from './plugin-manager-test-helpers'

// The first test stopped once on CI until the 30 s ran out, with nothing in the log to say where (#5036).
// A step that gets stuck now fails by itself, and the trace is kept with the failed run.
test.use({ actionTimeout: 15_000, navigationTimeout: 15_000, trace: 'retain-on-failure' })

const plugin = {
  id: 'runtime_snapshot_demo',
  name: 'Runtime snapshot demo',
  description: 'Metadata intentionally retains an older stopped status.',
  version: '1.0.0',
  type: 'plugin',
  status: 'stopped',
  runtime_enabled: true,
  runtime_auto_start: true,
  entries: [],
  list_actions: [],
}

test.beforeEach(async ({ page }) => {
  // Keep this a production-SPA test with isolated APIs; no live backend calls.
  await page.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (
      url.origin === PREVIEW_ORIGIN &&
      url.pathname.startsWith('/ui/') &&
      ['document', 'script', 'stylesheet', 'image', 'font'].includes(request.resourceType())
    ) {
      await route.continue()
    } else {
      await route.abort('blockedbyclient')
    }
  })
  await page.routeWebSocket('**/*', () => {})
  await stubCorePluginManagerApis(page)
  await page.addInitScript(() => {
    localStorage.setItem('locale', 'en-US')
    localStorage.setItem('neko-dark-mode', 'false')
  })
})

test('nested runtime snapshots update list, detail and lifecycle buttons despite stale metadata', async ({
  page,
}) => {
  // Every visit of the plugin's page reads these too. Unanswered, a visit puts an error message over
  // the buttons, and the next click waits seconds for it to go.
  await stubPluginPageApis(page, plugin.id)
  await page.route('**/plugins?*', (route) =>
    route.fulfill({ json: { plugins: [plugin], message: '' } })
  )
  await page.route(`**/plugins/${plugin.id}?*`, (route) => route.fulfill({ json: plugin }))
  await page.route('**/plugins/refresh', (route) =>
    route.fulfill({
      json: {
        success: true,
        added: [],
        updated: [],
        removed: [],
        removed_running: [],
        unchanged: [plugin.id],
        failed: [],
        scanned_count: 1,
      },
    })
  )
  await page.route(`**/plugin/${plugin.id}/surfaces*`, (route) =>
    route.fulfill({ json: { surfaces: [], warnings: [] } })
  )
  await page.route('**/market/status', (route) => route.fulfill({ json: { market_url: null } }))
  let runtimeStatus = 'stopped'
  let runtimeSource = 'main_process_synthetic'
  await page.route('**/plugin/status*', (route) => {
    const status = { plugin_id: plugin.id, source: runtimeSource, status: { status: runtimeStatus } }
    const single = new URL(route.request().url()).searchParams.has('plugin_id')
    return route.fulfill({ json: single ? status : { plugins: { [plugin.id]: status } } })
  })

  const initialStatus = page.waitForResponse(
    (response) => new URL(response.url()).pathname === '/plugin/status'
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  // Not its `finished()`: that never settles when the page drops the request after the headers.
  await initialStatus
  // The card says the state with a dot and a word; `data-state` is which one it shows.
  const card = page.locator(`.plugin-tile[data-plugin-id="${plugin.id}"]`)
  const opener = card.locator('[data-card-open]')
  await expect(opener).toHaveText(plugin.name)
  await expect(card.locator('.state-dot')).toHaveAttribute('data-state', 'off')

  runtimeStatus = 'running'
  // Refreshing is the Installed tab's own ("More" menu in its head); the titlebar has no refresh any more.
  await page.getByTestId('plugin-list-more-actions').click()
  await page.locator('.action-menu__popper:visible [data-action="refresh"]').click()
  await expect(card.locator('.state-dot')).toHaveAttribute('data-state', 'on')
  await expect(card.getByRole('switch')).toBeChecked()
  await opener.click()
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/plugins/${plugin.id}`)
  const detailState = page.getByTestId('detail-state')
  await expect(detailState).toHaveAttribute('data-state', 'on')
  await page.getByTestId('plugin-detail-state').click()
  await expect(page.locator('.plugin-detail .plugin-bar').getByRole('switch')).toBeChecked()

  // The page reads its plugin's state each time it opens.
  const reopenDetail = async () => {
    await page.locator('[data-yui-guide-id="plugin-detail-back"]').click()
    await opener.click()
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/plugins/${plugin.id}`)
  }
  runtimeStatus = 'stopped'
  await reopenDetail()
  await expect(detailState).toHaveAttribute('data-state', 'off')
  // A stopped process may leave a cached business report behind. It must not
  // say the plugin runs, nor show the report's own words.
  for (const reported of ['running', 'idle']) {
    runtimeSource = 'child_process'
    runtimeStatus = reported
    const statusRead = page.waitForResponse((response) => new URL(response.url()).pathname.startsWith('/plugin/status'))
    await reopenDetail()
    await statusRead
    await expect(detailState).toHaveAttribute('data-state', 'off')
    await expect(detailState).toHaveText('Stopped')
  }
  // The same on its diagnosis page, whose buttons start and stop it as they are.
  runtimeSource = 'main_process_synthetic'
  runtimeStatus = 'running'
  await page.goto(`${PREVIEW_ORIGIN}/ui/dev/plugin/${plugin.id}`)
  const raw = page.locator('.diagnose .plugin-actions')
  await expect(raw.getByRole('button', { name: 'Stop', exact: true })).toBeVisible()
  await expect(raw.getByRole('button', { name: 'Start', exact: true })).toHaveCount(0)
  runtimeSource = 'child_process'
  await page.reload()
  await expect(raw.getByRole('button', { name: 'Start', exact: true })).toBeVisible()
  await expect(raw.getByRole('button', { name: 'Stop', exact: true })).toHaveCount(0)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${plugin.id}`)
  await page.locator('[data-yui-guide-id="plugin-detail-back"]').click()
  // The stale report does not make the card say it runs. Its switch says "in use": the plugin is set
  // to start with N.E.K.O (runtime_auto_start), so it is stopped now, not off.
  await expect(card.locator('.state-dot')).toHaveAttribute('data-state', 'off')
  await expect(card.locator('.state-dot')).toHaveText('Stopped')
  await expect(card.getByRole('switch')).toBeChecked()
})

test('the market tab shows install again after the plugin was removed on the installed tab', async ({
  page,
}) => {
  let installed = true
  let projectionRequests = 0
  let catalogRequests = 0
  await page.route('**/plugins?*', (route) =>
    route.fulfill({ json: { plugins: installed ? [plugin] : [], message: '' } })
  )
  await page.route('**/plugins/refresh', (route) =>
    route.fulfill({
      json: {
        success: true,
        added: [],
        updated: [],
        removed: installed ? [] : [plugin.id],
        removed_running: [],
        unchanged: installed ? [plugin.id] : [],
        failed: [],
        scanned_count: installed ? 1 : 0,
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
    route.fulfill({ json: { bridge_token: 'state-test-token' } })
  )
  await page.route('**/market/oauth/status', (route) =>
    route.fulfill({ json: { authenticated: false, auth_state: 'disconnected' } })
  )
  await page.route('**/market/installed*', (route) => {
    projectionRequests += 1
    return route.fulfill({
      json: {
        installed: installed
          ? [
              {
                plugin_id: plugin.id,
                effective_source: 'market',
                effective_version: '1.0.0',
                market_installed: true,
                latest_install_source: {
                  plugin_market_id: '15',
                  channel: 'stable',
                  version: '1.0.0',
                  package_url: 'https://example.test/demo.zip',
                },
              },
            ]
          : [],
      },
    })
  })
  await page.route('**/market/catalog/api/v1/plugins?*', (route) => {
    catalogRequests += 1
    return route.fulfill({
      json: {
        items: [
          {
            id: 15,
            slug: plugin.id,
            name: plugin.name,
            description: '',
            author_name: 'Test',
            latest_version: {
              version: '2.0.0',
              channel: 'stable',
              package_url: 'https://example.test/demo.zip',
              package_sha256: 'abc',
              payload_hash: null,
              created_at: '2026-10-21T00:00:00Z',
            },
            created_at: '2026-10-21T00:00:00Z',
            updated_at: '2026-10-21T00:00:00Z',
          },
        ],
        total: 1,
        page: 1,
        page_size: 8,
      },
    })
  })
  await page.route('**/market/catalog/api/v1/plugins/15/versions?*', (route) =>
    route.fulfill({ json: { items: [] } })
  )

  // Refreshing reads the registry again (the plugin may have been removed elsewhere).
  const triggerListRefresh = async () => {
    const refreshResponse = page.waitForResponse(
      (response) => new URL(response.url()).pathname === '/plugins/refresh'
    )
    const statusResponse = page.waitForResponse(
      (response) => new URL(response.url()).pathname === '/plugin/status'
    )
    await page.getByTestId('plugin-list-more-actions').click()
    const refreshItem = page.locator('.action-menu__popper:visible [data-action="refresh"]')
    await expect(refreshItem).toBeVisible()
    await refreshItem.click()
    await Promise.all([refreshResponse, statusResponse])
  }
  const tab = (name: string) => page.locator('.console-tabs').getByRole('link', { name, exact: true })

  // The market is a tab of the plugins now (it was a drawer of the list): it reads what is installed when shown.
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  const card = page.locator('.market-tile[data-market-id="15"]')
  await expect(card.getByRole('button', { name: /Update to v2\.0\.0/ })).toBeVisible()
  expect(projectionRequests).toBeGreaterThanOrEqual(1)

  // Removed outside the market, reconciled through the Installed tab's refresh.
  await tab('Installed').click()
  await expect(page.locator(`.plugin-tile[data-plugin-id="${plugin.id}"]`)).toBeVisible()
  installed = false
  await triggerListRefresh()
  await expect(page.locator('.plugin-tile')).toHaveCount(0)
  const projectionBefore = projectionRequests
  await tab('Market').click()
  await expect(card.getByRole('button', { name: 'Install', exact: true })).toBeEnabled()
  await expect(card.getByRole('button', { name: /Update to v2\.0\.0/ })).toHaveCount(0)
  // The installed projection was read again for this showing, not served stale.
  expect(projectionRequests).toBeGreaterThan(projectionBefore)
  expect(catalogRequests).toBeGreaterThanOrEqual(1)
})
