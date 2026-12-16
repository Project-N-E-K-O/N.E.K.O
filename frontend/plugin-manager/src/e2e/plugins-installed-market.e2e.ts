import { expect, type Page, type Route } from '@playwright/test'
import {
  PREVIEW_ORIGIN,
  appearanceTest,
  installMarketCatalogFixture,
  isolateAppearanceApis,
} from './plugin-manager-test-helpers'

/**
 * The plugins' Installed and Market tabs as a user meets them: what a card's switch does, its
 * "more" menu (a right click opens the same one), what needs a look, the head's "more", the market's
 * cards, drawer and install progress, and the old links that still have to land somewhere.
 * Every request is answered here (appearanceTest fails on any other).
 */

type Mutation = { action: string; body: unknown }

interface InstalledOptions {
  /** Answers the auto-start preference with this status instead of saving it. */
  autoStartStatus?: number
  /** The market's newest version of the market-installed plugin. */
  latest?: string
}

function plugin(id: string, name: string, extra: Record<string, unknown> = {}) {
  return {
    id, name, description: `${name} does one small thing.`, short_description: `${name} does one small thing`,
    version: '1.0.0', type: 'plugin', status: 'stopped', runtime_enabled: true, runtime_auto_start: false,
    entries: [], install_source: { source: 'builtin' }, list_actions: [], ...extra,
  }
}

/** Five installed plugins whose state the start / stop / auto-start requests really change. */
async function installedFixture(page: Page, options: InstalledOptions = {}) {
  const plugins = [
    plugin('mail', 'Mail helper', {
      list_actions: [{ id: 'quiz_now', kind: 'route', target: '/dev', label: 'Quiz me now' }],
    }),
    plugin('digest', 'Web digest', { status: 'running', runtime_auto_start: true }),
    plugin('peek', 'Screen peek', { status: 'crashed', runtime_auto_start: true }),
    plugin('table', 'Snap table', {
      status: 'running', runtime_auto_start: true,
      install_source: { source: 'market', source_detail: { plugin_market_id: '42', version: '1.0.0', channel: 'stable' } },
    }),
    plugin('bridge', 'Chat bridge', { type: 'adapter', status: 'running', runtime_auto_start: true }),
  ]
  const byId = new Map(plugins.map((entry) => [entry.id, entry]))
  const mutations: Mutation[] = []
  const statusOf = (entry: (typeof plugins)[number]) => ({
    plugin_id: entry.id, source: 'main_process_synthetic', status: { status: entry.status },
  })
  // Matched on the path: a URL glob ending in "plugins?*" would also answer the page /ui/plugins?tab=… itself.
  await page.route((url) => url.pathname === '/plugins', (route) => route.fulfill({ json: { plugins, message: '' } }))
  await page.route('**/plugin/status', (route) =>
    route.fulfill({ json: { plugins: Object.fromEntries(plugins.map((entry) => [entry.id, statusOf(entry)])) } })
  )
  await page.route('**/plugin/status?*', (route) => {
    const id = new URL(route.request().url()).searchParams.get('plugin_id') || ''
    const entry = byId.get(id)
    return route.fulfill({ json: entry ? statusOf(entry) : { plugins: {} } })
  })
  await page.route('**/plugin-permissions/pending', (route) =>
    route.fulfill({ json: { to_confirm: [], upgraded: [], inferred_high: [], inferred: [], first_use: [], incomplete: [] } })
  )
  await page.route('**/plugin/*/python-dependencies', (route) => route.fulfill({ json: { pending: false } }))
  await page.route('**/plugin/*/config/application-state', (route) => {
    const id = new URL(route.request().url()).pathname.split('/')[2]!
    return route.fulfill({ json: { plugin_id: id, config_state: 'matched' } })
  })
  await page.route(/\/plugin\/[^/]+\/(start|stop|auto-start)$/, (route: Route) => {
    const request = route.request()
    const [, , id, action] = new URL(request.url()).pathname.split('/')
    const entry = byId.get(id!)!
    const body = request.postDataJSON()
    mutations.push({ action: action!, body })
    if (action === 'auto-start') {
      if (options.autoStartStatus) return route.fulfill({ status: options.autoStartStatus, json: { detail: 'not now' } })
      entry.runtime_auto_start = body.auto_start
      return route.fulfill({ json: { success: true, plugin_id: id, auto_start: body.auto_start, message: '' } })
    }
    entry.status = action === 'stop' ? 'stopped' : 'running'
    return route.fulfill({ json: { success: true, plugin_id: id, message: '' } })
  })
  await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', (route) =>
    route.fulfill({ json: { items: [{ plugin_id: 42, channel: 'stable', version: options.latest ?? '2.0.0' }] } })
  )
  return { plugins, mutations }
}

/** What the server keeps of the download mirrors (asked before every market install). */
const DOWNLOAD_PREFERENCES = { mode: 'auto', specified_source_id: 'gh-proxy-com', specified_pypi_source_id: null, configured: true }

const card = (page: Page, id: string) => page.locator(`.plugin-tile[data-plugin-id="${id}"]`)
const visibleMenu = (page: Page) => page.locator('.action-menu__popper:visible')
const head = (page: Page) => page.locator('.console-page:not([aria-hidden="true"]) .console-head')
const currentTab = (page: Page) => page.locator('.console-page:not([aria-hidden="true"]) .console-tabs [aria-current="page"]')
const clickAway = (page: Page) => head(page).locator('.console-head__title').click()

appearanceTest('a card’s switch means using the plugin: on starts it for good, off stops it for good', async ({ page }) => {
  const { mutations } = await installedFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const toggle = card(page, 'mail').getByRole('switch', { name: 'Use Mail helper' })
  const switchControl = card(page, 'mail').getByTestId('plugin-tile-switch')
  await expect(toggle).not.toBeChecked()

  await switchControl.click()
  await expect(toggle).toBeChecked()
  await expect.poll(() => mutations).toEqual([
    { action: 'start', body: null },
    { action: 'auto-start', body: { auto_start: true } },
  ])
  await expect(page.locator('.el-message--success').last()).toHaveText('Mail helper is on, and starts with N.E.K.O from now on')
  await expect(card(page, 'mail')).toHaveAttribute('data-state', 'on')

  await switchControl.click()
  await expect(toggle).not.toBeChecked()
  await expect.poll(() => mutations.slice(2)).toEqual([
    { action: 'stop', body: null },
    { action: 'auto-start', body: { auto_start: false } },
  ])
  await expect(card(page, 'mail')).toHaveAttribute('data-state', 'off')
})

appearanceTest('when the second half of a switch fails, the first half is undone and the user is told', async ({ page }) => {
  const { mutations } = await installedFixture(page, { autoStartStatus: 500 })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const toggle = card(page, 'mail').getByRole('switch', { name: 'Use Mail helper' })
  await card(page, 'mail').getByTestId('plugin-tile-switch').click()
  await expect.poll(() => mutations.map((entry) => entry.action)).toEqual(['start', 'auto-start', 'stop'])
  await expect(toggle).not.toBeChecked()
  await expect(page.locator('.el-message--error', { hasText: 'Could not turn on Mail helper; nothing was changed' })).toBeVisible()
  await expect(card(page, 'mail')).toHaveAttribute('data-state', 'off')
})

appearanceTest('a card’s "more" and a right click open one menu, with what the plugin itself offers', async ({ page }) => {
  await installedFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const mail = card(page, 'mail')
  await mail.getByTestId('plugin-tile-more').click()
  const menu = visibleMenu(page)
  const items = () => menu.locator('.el-dropdown-menu__item').evaluateAll((nodes) => nodes.map((node) => node.getAttribute('data-action')))
  await expect(menu.locator('.el-dropdown-menu__item')).toHaveCount(8)
  const fromButton = await items()
  // Where to go, the process, what the plugin offers, then packing and removing it (removing last).
  expect(fromButton).toEqual(['open_detail', 'open_config', 'open_logs', 'start', 'reload', 'quiz_now', 'build', 'delete'])
  await expect(menu.locator('[data-action="delete"]')).toHaveClass(/action-menu__item--danger/)
  await clickAway(page)
  await expect(menu).toBeHidden()

  await mail.click({ button: 'right', position: { x: 60, y: 30 } })
  await expect(menu.locator('.el-dropdown-menu__item')).toHaveCount(8)
  expect(await items()).toEqual(fromButton)
  // Removing asks for a held press, as before.
  await menu.locator('[data-action="delete"]').click()
  await expect(page.locator('.danger-dialog').filter({ hasText: /Mail helper/ })).toBeVisible()
  await page.getByRole('button', { name: 'Cancel', exact: true }).click()

  // The plugin's own action does what it declares (here: a page of the app).
  await mail.getByTestId('plugin-tile-more').click()
  await visibleMenu(page).locator('[data-action="quiz_now"]').click()
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/dev`)
})

appearanceTest('what needs a look: a dot on the sidebar and one line, never a list popping up by itself', async ({ page }) => {
  await installedFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const plugins = page.locator('[data-yui-guide-id="sidebar-plugins"]')
  // The boot check found the update: a small dot on the plugins entry, said to screen readers too.
  await expect(plugins.getByTestId('nav-updates-dot')).toBeVisible({ timeout: 8000 })
  await expect(plugins).toHaveAccessibleName('Plugins · updates available')
  await expect(page.locator('.el-drawer:visible')).toHaveCount(0)

  const line = page.getByTestId('installed-attention')
  await expect(line).toContainText('1 plugin has an update')
  await expect(line).toContainText('1 plugin stopped by an error')
  // A plugin stopped by an error says only that, with a way to look into it.
  await expect(card(page, 'peek').locator('.state-dot')).toHaveText('Stopped')
  await expect(card(page, 'peek').getByTestId('plugin-tile-diagnose')).toHaveAttribute('href', '/ui/dev/plugin/peek')
  // An adapter is a card like the others, with a small tag.
  await expect(card(page, 'bridge').getByTestId('plugin-tile-adapter')).toHaveText('Adapter')

  await page.getByTestId('installed-attention-errors').click()
  await expect(page.locator('.plugin-tile')).toHaveCount(1)
  await expect(card(page, 'peek')).toBeVisible()
  await page.getByTestId('installed-filter').click()
  await page.locator('.el-select-dropdown:visible [data-filter="all"]').click()
  await expect(page.locator('.plugin-tile')).toHaveCount(5)

  await page.getByTestId('installed-attention-updates').click()
  const drawer = page.getByTestId('plugin-update-drawer')
  await expect(drawer).toBeVisible()
  await expect(drawer.locator('[data-plugin-id="table"]')).toContainText('Snap table')
  await expect(drawer.locator('[data-plugin-id="table"]')).toContainText('2.0.0')
  await page.locator('[data-drawer-close]:visible').click()
  await expect(drawer).toBeHidden()
})

appearanceTest('nothing to look at: no dot, no line', async ({ page }) => {
  await installedFixture(page, { latest: '1.0.0' })
  await page.route((url) => url.pathname === '/plugins', (route) => route.fulfill({ json: { plugins: [plugin('mail', 'Mail helper')], message: '' } }))
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(card(page, 'mail')).toBeVisible()
  await expect(page.getByTestId('nav-updates-dot')).toHaveCount(0)
  await expect(page.getByTestId('installed-attention')).toHaveCount(0)
})

appearanceTest('the head’s "more" keeps checking for updates, importing and packaging reachable', async ({ page }) => {
  await installedFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  const more = page.getByTestId('plugin-list-more-actions')

  // Checking for updates opens the list and says what it found.
  await more.click()
  await visibleMenu(page).locator('[data-action="checkUpdates"]').click()
  await expect(page.getByTestId('plugin-update-drawer')).toBeVisible()
  await page.locator('[data-drawer-close]:visible').click()

  // Packaging is the developer center's page; the menu leads there.
  await more.click()
  await visibleMenu(page).locator('[data-action="packages"]').click()
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/packages`)
  await expect(page.locator('.package-manager')).toBeVisible()
})

appearanceTest('a market card says "installed" in a foot as tall as the others’ with a button', async ({ page }) => {
  await installedFixture(page)
  const items = await installMarketCatalogFixture(page)
  const installed = items[1]!
  await page.route('**/market/installed*', (route) => route.fulfill({ json: { installed: [{
    plugin_id: 'tea', effective_source: 'market', effective_version: '1.0.0', market_installed: true,
    latest_install_source: { plugin_market_id: String(installed.id), channel: 'stable', version: '1.0.0', package_url: 'https://example.test/tea.zip' },
  }] } }))
  // What it has to offer an installed plugin is read from its versions.
  await page.route(`**/market/catalog/api/v1/plugins/${installed.id}/versions?*`, (route) => route.fulfill({ json: [
    { id: 1, plugin_id: installed.id, version: '1.0.0', channel: 'stable', changelog: '', is_latest: true, yanked_at: null, yanked_reason: null, created_at: '2026-12-01T00:00:00Z' },
  ] }))
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  const withWord = page.locator(`.market-tile[data-market-id="${installed.id}"]`)
  const withButton = page.locator(`.market-tile[data-market-id="${items[0]!.id}"]`)
  await expect(withWord.getByTestId('market-tile-action')).toHaveText(/Installed/)
  await expect(withButton.locator('button[data-testid="market-tile-action"]')).toBeVisible()
  const foot = async (tile: typeof withWord) => tile.locator('.console-card__foot').evaluate((node) => {
    const tags = node.querySelector('.market-tile__tags')!.getBoundingClientRect()
    return { height: node.getBoundingClientRect().height, tagsFromBottom: node.getBoundingClientRect().bottom - tags.top }
  })
  // Same row, so the feet share a bottom line: the same height puts the tags at the same height too.
  expect(await foot(withWord)).toEqual(await foot(withButton))
})

appearanceTest('old links to the plugins land where their things are now', async ({ page }) => {
  await installedFixture(page)
  await installMarketCatalogFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  // The packaging drawer of the old list.
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins?tab=packages`)
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/packages`)
  await expect(page.locator('.package-manager')).toBeVisible()
  // The list and the market, each a tab of the plugins' entry.
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(currentTab(page)).toHaveText('Installed')
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  await expect(currentTab(page)).toHaveText('Market')
  await expect(page.locator('.market-panel')).toBeVisible()
})

async function desktopHandoffs(page: Page) {
  const { plugins } = await installedFixture(page, { latest: '1.0.0' })
  const items = await installMarketCatalogFixture(page, 3)
  const lookups: number[] = []
  const installs: string[] = []
  const running = new Set<number>()
  const failed = new Set<number>()
  await page.route('**/market/installed*', route => route.fulfill({ json: {
    installed: items.filter(item => plugins.some(entry => entry.id === item.slug)).map(item => ({
      plugin_id: item.slug, market_installed: true, effective_source: 'market', effective_version: '1.0.0',
      latest_install_source: { plugin_market_id: String(item.id), channel: 'stable', version: '1.0.0' },
    })),
  } }))
  for (const item of items) {
    const endpoint = `**/market/catalog/api/v1/plugins/${item.id}`
    await page.route(endpoint, route => {
      lookups.push(item.id)
      return route.fulfill({ json: item })
    })
    await page.route(`${endpoint}/versions?*`, route => route.fulfill({ json: [
      item.latest_version, { ...item.latest_version, id: item.id * 10 + 1, version: '0.9.0' },
    ] }))
    await page.route(`**/market/tasks/task-${item.id}`, route => {
      const status = running.has(item.id) ? 'downloading' : failed.has(item.id) ? 'failed' : 'completed'
      if (status === 'completed' && !plugins.some(entry => entry.id === item.slug)) {
        plugins.push(plugin(item.slug, item.name, { install_source: { source: 'market' } }))
      }
      return route.fulfill({ json: {
        task_id: `task-${item.id}`, status, stage: status === 'downloading' ? 'download' : status,
        progress: status === 'completed' ? 1 : 0.4,
        result: status === 'completed' ? { install: { plugin_id: item.slug } } : null,
      } })
    })
  }
  await page.route('**/market/download-preferences', route => route.fulfill({ json: DOWNLOAD_PREFERENCES }))
  await page.route('**/market/install', route => {
    const { plugin_id, version } = route.request().postDataJSON()
    installs.push(`${plugin_id}@${version}`)
    return route.fulfill({ json: { task_id: `task-${plugin_id}` } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.getByTestId('installed-search')).toBeVisible()
  const open = async (...targets: Array<[number, string?]>) => {
    const results = await page.evaluate(requests => Promise.all(requests.map(detail => {
      const event = new CustomEvent('neko:market-handoff', { detail }) as CustomEvent & {
        navigationAccepted?: Promise<boolean>
      }
      window.dispatchEvent(event)
      return event.navigationAccepted
    })), targets.map(([pluginId, version = '1.0.0']) => ({ pluginId, version })))
    expect(results).toEqual(targets.map(() => true))
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/plugins`)
  }
  const confirm = page.getByRole('button', { name: 'Install to N.E.K.O.' })
  const expectPrompt = async (name: string, version = '1.0.0') => {
    await expect(page.locator('.market-handoff-dialog__name')).toHaveText(name)
    await expect(page.locator('.market-handoff-dialog__versions')).toContainText(version)
    await expect(confirm).toBeEnabled()
    await expect(page.getByRole('dialog')).toHaveCount(1)
  }
  return { open, confirm, expectPrompt, installs, lookups, running, failed }
}

appearanceTest('an invalid version cannot open the latest release or block the next link', async ({ page }) => {
  const { open, expectPrompt, lookups, installs } = await desktopHandoffs(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins?marketPluginId=101&marketVersion=1..0`)
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.getByTestId('installed-search')).toBeVisible()
  await open([102, '0.9.0'])
  await expectPrompt('Tea timer', '0.9.0')
  expect(lookups).toEqual([102])
  expect(installs).toEqual([])
})

appearanceTest('a sustained task outage releases the next link and keeps the original task across reloads', async ({ page }) => {
  const { open, confirm, expectPrompt, installs } = await desktopHandoffs(page)
  let reads = 0
  let offline = true
  let cancellations = 0
  await page.route('**/market/tasks/task-101/cancel', route => {
    cancellations++
    return route.fulfill({ status: 503, json: { detail: 'busy' } })
  })
  await page.route('**/market/tasks/task-101', route => {
    if (!offline) return route.fallback()
    reads++
    return route.fulfill({ status: 503, json: { detail: 'busy' } })
  })
  await open([101])
  await expectPrompt('Quick translate')
  await confirm.click()
  await expect.poll(() => reads).toBeGreaterThan(0)
  await open([102])
  await page.getByRole('button', { name: 'Cancel install' }).click()
  await expect.poll(() => cancellations).toBe(1)
  await page.getByRole('button', { name: 'Install silently' }).click()
  await expect(page.locator('.market-handoff-dialog__name')).toHaveText('Tea timer', { timeout: 20_000 })
  await expectPrompt('Tea timer')
  expect(reads).toBe(15)
  expect(installs).toEqual(['101@1.0.0'])
  await confirm.click()
  const paused = page.getByTestId('market-paused-install')
  await expect(paused).toContainText('Quick translate', { timeout: 10_000 })
  await expect(card(page, 'tea_timer')).toBeVisible()
  await page.reload()
  await expect(paused).toBeVisible()
  offline = false
  await paused.getByRole('button', { name: 'Check install status' }).click()
  await expect(card(page, 'quick_translate')).toBeVisible()
  await expect(paused).toHaveCount(0)
  expect(installs).toEqual(['101@1.0.0', '102@1.0.0'])
})

appearanceTest('a repeated desktop link checks the paused task before showing the next confirmation', async ({ page }) => {
  const { open, expectPrompt, installs, lookups } = await desktopHandoffs(page)
  await page.evaluate(() => sessionStorage.setItem('neko_market_paused_tasks', JSON.stringify([
    { owner: 'handoff', taskId: 'task-101', context: { pluginId: 'market-101', name: 'Quick translate', mode: 'install', toVersion: '1.0.0' } },
  ])))
  await page.reload()
  await expect(page.getByTestId('market-paused-install')).toBeVisible()
  await open([101], [102])
  await expect(card(page, 'quick_translate')).toBeVisible()
  await expectPrompt('Tea timer')
  expect(lookups).toEqual([102])
  expect(installs).toEqual([])
})

appearanceTest('a paused card resumes the same task and dismissing another never cancels it', async ({ page }) => {
  const { installs } = await desktopHandoffs(page)
  const writes: string[] = []
  page.on('request', request => {
    if (request.method() === 'POST' && request.url().includes('/market/tasks/')) writes.push(request.url())
  })
  await page.evaluate(() => sessionStorage.setItem('neko_market_paused_tasks', JSON.stringify([
    { owner: 'panel', taskId: 'task-101', context: { pluginId: 'market-101', name: 'Quick translate', mode: 'install', toVersion: '1.0.0' } },
    { owner: 'panel', taskId: 'task-102', context: { pluginId: 'market-102', name: 'Tea timer', mode: 'install', toVersion: '1.0.0' } },
  ])))
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  const paused = page.getByTestId('market-paused-install')
  await expect(paused).toHaveCount(2)
  await page.locator('.market-tile[data-market-id="101"]').getByTestId('market-tile-action').click()
  await expect(paused).toHaveCount(1)
  await expect(paused).toContainText('Tea timer')
  await paused.getByRole('button', { name: 'Stop tracking' }).click()
  await expect(paused).toHaveCount(0)
  expect(installs).toEqual([])
  expect(writes).toEqual([])
})

for (const owner of ['handoff', 'panel'] as const) {
  appearanceTest(`a historical completion cannot swallow a fresh ${owner} install after removal`, async ({ page }) => {
    const { open, expectPrompt, confirm, installs } = await desktopHandoffs(page)
    await page.route('**/market/tasks/past', route => route.fulfill({ json: {
      task_id: 'past', status: 'completed', stage: 'completed', result: { install: { plugin_id: 'quick_translate' } },
    } }))
    await page.evaluate(surface => sessionStorage.setItem('neko_market_paused_tasks', JSON.stringify([{
      owner: surface, taskId: 'past', context: { pluginId: 'market-101', name: 'Quick translate', mode: 'install', toVersion: '1.0.0' },
    }])), owner)
    if (owner === 'handoff') await page.reload()
    else await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
    await expect(page.getByTestId('market-paused-install')).toBeVisible()
    if (owner === 'handoff') {
      await open([101])
      await expectPrompt('Quick translate')
      expect(installs).toEqual([])
      await confirm.click()
    } else {
      await page.locator('.market-tile[data-market-id="101"]').getByTestId('market-tile-action').click()
    }
    await expect.poll(() => installs).toEqual(['101@1.0.0'])
    await expect(page.getByTestId('market-paused-install')).toHaveCount(0)
    if (owner === 'handoff') await expect(card(page, 'quick_translate')).toBeVisible()
    else await expect(page.locator('.market-tile[data-market-id="101"]')).toContainText('Installed')
  })
}

for (const latest of ['2.0.0', '3.0.0']) {
  appearanceTest(`a paused upgrade stays reachable and cannot hide the current ${latest} update`, async ({ page }) => {
    await installedFixture(page, { latest })
    const writes: string[] = []
    page.on('request', request => {
      if (request.method() === 'POST' && request.url().includes('/market/')) writes.push(request.url())
    })
    await page.addInitScript(() => sessionStorage.setItem('neko_market_paused_tasks', JSON.stringify([{
      owner: 'float', taskId: 'past', context: {
        pluginId: 'table', name: 'Snap table', mode: 'upgrade', channel: 'stable', fromVersion: '1.0.0', toVersion: '2.0.0',
      },
    }])))
    await page.route('**/market/installed*', route => route.fulfill({ json: { installed: [{
      plugin_id: 'table', effective_source: 'market', effective_version: '1.0.0',
      latest_install_source: { plugin_market_id: '42', version: '1.0.0', channel: 'stable' },
    }] } }))
    let canceled = false
    await page.route('**/market/tasks/past', route => route.fulfill({ json: {
      task_id: 'past', status: canceled ? 'canceled' : latest === '2.0.0' ? 'completed' : 'awaiting_confirmation',
      stage: 'verify', upgrade_preview: !canceled && latest === '3.0.0'
        ? { current_version: '1.0.0', target_version: '2.0.0', permission_changes: [], lock_changed: false } : null,
    } }))
    await page.route('**/market/tasks/past/cancel', route => {
      canceled = true
      return route.fulfill({ json: { task_id: 'past', status: 'canceled', stage: 'verify' } })
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
    await page.getByTestId('installed-attention-updates').click()
    const drawer = page.getByTestId('plugin-update-drawer')
    const row = drawer.locator('[data-plugin-id="table"]')
    await expect(row).toContainText(latest)
    const check = drawer.getByRole('button', { name: 'Check install status' })
    await check.click()
    if (latest === '3.0.0') {
      await expect(drawer.locator('.upgrade-preview')).toContainText('2.0.0')
      expect(writes).toEqual([])
      await drawer.locator('.upgrade-preview').getByRole('button', { name: 'Cancel' }).click()
      await expect.poll(() => canceled).toBe(true)
    }
    await expect(check).toHaveCount(0)
    const refreshed = page.waitForResponse(response => response.url().includes('/plugins/latest-versions'))
    await page.getByTestId('plugin-update-recheck').click()
    await refreshed
    await expect(page.getByTestId('plugin-update-recheck')).toBeEnabled()
    await expect(row).toContainText('1.0.0')
    await expect(row).toContainText(latest)
    expect(writes.map(url => new URL(url).pathname)).toEqual(canceled ? ['/market/tasks/past/cancel'] : [])
  })
}

for (const code of ['market_bundle_upgrade_unsupported', 'upgrade_rollback_completed']) {
  appearanceTest(`resumed ${code} stays on the failed release only`, async ({ page }) => {
    const options = { latest: '2.0.0' }
    await installedFixture(page, options)
    const writes: string[] = []
    page.on('request', request => {
      if (request.method() === 'POST' && request.url().includes('/market/')) writes.push(request.url())
    })
    await page.addInitScript(() => sessionStorage.setItem('neko_market_paused_tasks', JSON.stringify([{
      owner: 'float', taskId: 'past', context: {
        pluginId: 'table', marketId: '42', name: 'Snap table', mode: 'upgrade', channel: 'stable',
        fromVersion: '1.0.0', toVersion: '2.0.0',
      },
    }])))
    await page.route('**/market/tasks/past', route => route.fulfill({ json: {
      task_id: 'past', status: 'failed', stage: 'verify', error_code: code,
    } }))
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
    await page.getByTestId('installed-attention-updates').click()
    const drawer = page.getByTestId('plugin-update-drawer')
    const row = drawer.locator('[data-plugin-id="table"]')
    const button = row.locator('.update-item__button')
    const note = row.locator('.update-item__note')
    const manual = code === 'market_bundle_upgrade_unsupported'
    const expectVerdict = async () => {
      await expect(note).toContainText(manual ? 'single-plugin packages' : 'rolled back')
      if (manual) await expect(button).toBeDisabled()
      else await expect(button).toBeEnabled()
    }
    const recheck = async () => {
      const response = page.waitForResponse(res => res.url().includes('/plugins/latest-versions'))
      await page.getByTestId('plugin-update-recheck').click()
      await response
      await expect(page.getByTestId('plugin-update-recheck')).toBeEnabled()
    }
    await row.getByRole('button', { name: 'Check install status' }).click()
    await expectVerdict()
    await recheck()
    await expectVerdict()
    options.latest = '3.0.0'
    await recheck()
    await expect(row).toContainText('3.0.0')
    await expect(note).toHaveCount(0)
    await expect(button).toBeEnabled()
    expect(writes).toEqual([])
  })
}

async function pauseWithFullStorage(page: Page) {
  const actions = await desktopHandoffs(page)
  const { open, expectPrompt, confirm } = actions
  let offline = true
  await page.route('**/market/tasks/task-101', route => offline
    ? route.fulfill({ status: 503, json: { detail: 'busy' } }) : route.fallback())
  await open([101])
  await expectPrompt('Quick translate')
  await confirm.click()
  await page.getByRole('button', { name: 'Install silently' }).click()
  await page.evaluate(() => {
    const original = Storage.prototype.setItem
    Storage.prototype.setItem = function (key, value) {
      if (key === 'neko_market_paused_tasks') {
        Storage.prototype.setItem = original
        throw new DOMException('full', 'QuotaExceededError')
      }
      return original.call(this, key, value)
    }
  })
  await expect(page.getByTestId('market-paused-install')).toBeVisible({ timeout: 20_000 })
  expect(await page.evaluate(() => sessionStorage.getItem('neko_market_handoff_pending'))).toBeTruthy()
  offline = false
  return actions
}

appearanceTest('quota failure keeps the original desktop recovery through a reload', async ({ page }) => {
  const { installs } = await pauseWithFullStorage(page)
  await page.reload()
  await expect(card(page, 'quick_translate')).toBeVisible()
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('neko_market_handoff_pending'))).toBeNull()
  expect(installs).toEqual(['101@1.0.0'])
})

appearanceTest('quota failure keeps the first task reachable after another desktop install finishes', async ({ page }) => {
  const { open, expectPrompt, confirm, installs } = await pauseWithFullStorage(page)
  await open([102])
  await expectPrompt('Tea timer')
  await confirm.click()
  await expect(card(page, 'tea_timer')).toBeVisible()
  await expect.poll(() => page.evaluate(() => sessionStorage.getItem('neko_market_handoff_pending'))).toBeNull()
  await page.reload()
  const paused = page.getByTestId('market-paused-install')
  await expect(paused).toHaveCount(1)
  await expect(paused).toContainText('Quick translate')
  await paused.getByRole('button', { name: 'Check install status' }).click()
  await expect(card(page, 'quick_translate')).toBeVisible()
  await expect(paused).toHaveCount(0)
  await page.reload()
  await expect(card(page, 'quick_translate')).toBeVisible()
  await expect(paused).toHaveCount(0)
  expect(await page.evaluate(() => Object.keys(sessionStorage).filter(key =>
    key.startsWith('neko_market_handoff_pending') || key === 'neko_market_paused_tasks'))).toEqual([])
  expect(installs).toEqual(['101@1.0.0', '102@1.0.0'])
})

appearanceTest('a new card install cannot displace an old task during a slow recovery check', async ({ page }) => {
  const { installs, running } = await desktopHandoffs(page)
  running.add(101)
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  const first = page.locator('.market-tile[data-market-id="101"]')
  const second = page.locator('.market-tile[data-market-id="102"]').getByTestId('market-tile-action')
  await first.getByTestId('market-tile-action').click()
  await expect(first.getByTestId('market-tile-progress')).toContainText('40%')
  const original = await page.evaluate(() => {
    const id = sessionStorage.getItem('neko_market_panel_pending')!
    const key = `neko_market_panel_pending:${id}`
    const record = JSON.parse(sessionStorage.getItem(key)!)
    sessionStorage.setItem(key, JSON.stringify({ ...record, savedAt: Date.now() - 61 * 60_000 }))
    return id
  })
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  let checking = false
  await page.route('**/market/tasks/task-101', async route => {
    checking = true
    await gate
    await route.fallback()
  }, { times: 1 })
  try {
    await page.reload()
    await expect.poll(() => checking).toBe(true)
    await second.click()
    await expect(page.getByText(/An installation is already in progress/)).toBeVisible()
    expect(installs).toEqual(['101@1.0.0'])
    const pending = () => page.evaluate(() => sessionStorage.getItem('neko_market_panel_pending'))
    expect(await pending()).toBe(original)
    release()
    await expect(first.getByTestId('market-tile-progress')).toContainText('40%')
    running.clear()
    await expect.poll(pending).toBeNull()
    await second.click()
    await expect.poll(() => installs).toEqual(['101@1.0.0', '102@1.0.0'])
  } finally {
    release()
  }
})

appearanceTest('a reload resumes both the market card and the delayed desktop dialog without resubmitting', async ({ page }) => {
  const { installs, running } = await desktopHandoffs(page)
  running.add(101)
  running.add(102)
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  const tile = page.locator('.market-tile[data-market-id="101"]')
  await tile.getByTestId('market-tile-action').click()
  await expect(tile.getByTestId('market-tile-progress')).toContainText('40%')
  // An earlier desktop submission lost its tracker before the card install.
  await page.evaluate(() => {
    const requestId = 'a'.repeat(32)
    const context = { pluginId: 'market-102', name: 'Tea timer', mode: 'install', toVersion: '1.0.0' }
    sessionStorage.setItem('neko_market_handoff_pending', requestId)
    sessionStorage.setItem(`neko_market_handoff_pending:${requestId}`, JSON.stringify({ requestId, taskId: 'task-102', context }))
  })
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/MarketHandoffDialog-*.js', async route => {
    await gate
    await route.continue()
  })
  try {
    await page.reload({ waitUntil: 'domcontentloaded' })
    await expect(tile.getByTestId('market-tile-progress')).toContainText('40%')
    const loaded = page.waitForResponse('**/MarketHandoffDialog-*.js')
    release()
    await loaded
    await expect(page.getByTestId('deferred-panel-loading')).toHaveCount(0)
    await expect(page.getByRole('dialog')).toHaveCount(0)
    running.delete(101)
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('Tea timer')
    await expect(dialog).toContainText('40%')
    running.delete(102)
    await dialog.getByRole('button', { name: 'Close', exact: true }).click()
    await expect(dialog).toHaveCount(0)
    expect(installs).toEqual(['101@1.0.0'])
  } finally {
    release()
  }
})

appearanceTest('an upgrade overtaken by another window needs fresh downgrade consent', async ({ page, context }) => {
  const other = await context.newPage()
  const unexpected = await isolateAppearanceApis(other)
  let installed = '1.0.0'
  const applied: string[] = []
  const attempts: Array<[string, string, string]> = []
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  const openWindow = async (win: Page, target: string) => {
    await installedFixture(win, { latest: '1.0.0' })
    const item = (await installMarketCatalogFixture(win, 1))[0]!
    const latest = { ...item.latest_version, version: '3.0.0' }
    const endpoint = `**/market/catalog/api/v1/plugins/${item.id}`
    await win.route(endpoint, route => route.fulfill({ json: { ...item, latest_version: latest } }))
    await win.route(`${endpoint}/versions?*`, route => route.fulfill({ json: [latest, { ...latest, version: '2.0.0' }] }))
    await win.route('**/market/installed*', route => route.fulfill({ json: { installed: [{
      plugin_id: item.slug, effective_version: installed, effective_source: 'market',
      latest_install_source: { plugin_market_id: String(item.id), version: installed, channel: 'stable' },
    }] } }))
    await win.route('**/market/download-preferences', route => route.fulfill({ json: DOWNLOAD_PREFERENCES }))
    await win.route('**/market/install', async route => {
      const { mode, version, expected_current_version: expected } = route.request().postDataJSON()
      attempts.push([mode, expected, version])
      if (win === page) await delayed
      if (expected !== installed) {
        return route.fulfill({ status: 409, json: { detail: { code: 'plugin_upgrade_plan_changed' } } })
      }
      installed = version
      applied.push(version)
      return route.fulfill({ json: { task_id: 'accepted' } })
    })
    await win.route('**/market/tasks/accepted', route => route.fulfill({ json: {
      task_id: 'accepted', status: 'completed', stage: 'completed', progress: 1,
      result: { install: { plugin_id: item.slug } },
    } }))
    await win.goto(`${PREVIEW_ORIGIN}/ui/plugins?marketPluginId=${item.id}&marketVersion=${target}`)
    await win.getByRole('button', { name: 'Confirm Upgrade' }).click()
  }
  try {
    await openWindow(page, '2.0.0')
    await expect.poll(() => attempts.length).toBe(1)
    await openWindow(other, '3.0.0')
    await expect.poll(() => applied).toEqual(['3.0.0'])
    await expect(other.getByRole('dialog')).toHaveCount(0)
    release()
    const downgrade = page.getByRole('button', { name: 'Confirm Downgrade' })
    await expect(downgrade).toBeEnabled()
    await expect(page.locator('.market-handoff-dialog__versions')).toContainText('3.0.0')
    await expect(page.locator('.market-handoff-dialog__versions')).toContainText('2.0.0')
    expect(applied).toEqual(['3.0.0'])
    expect(attempts).toEqual([['upgrade', '1.0.0', '2.0.0'], ['upgrade', '1.0.0', '3.0.0']])
    await downgrade.click()
    await expect.poll(() => applied).toEqual(['3.0.0', '2.0.0'])
    expect(attempts[2]).toEqual(['reinstall', '3.0.0', '2.0.0'])
    await expect(page.getByRole('dialog')).toHaveCount(0)
    expect(unexpected).toEqual([])
  } finally {
    release()
    await other.close()
  }
})

appearanceTest('desktop links arriving during a slow first load survive in order, with one prompt per version', async ({ page }) => {
  const { open, expectPrompt, installs, lookups } = await desktopHandoffs(page)
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/MarketHandoffDialog-*.js', async route => {
    await gate
    await route.continue()
  })
  try {
    await open([101])
    await expect(page.getByTestId('deferred-panel-loading')).toBeVisible()
    await open([102])
    await open([101])
    await open([102])
    await open([101, '0.9.0'])
    expect(lookups).toEqual([])
  } finally {
    release()
  }
  await expectPrompt('Quick translate')
  await page.keyboard.press('Escape')
  await expectPrompt('Tea timer')
  await page.keyboard.press('Escape')
  await expectPrompt('Quick translate', '0.9.0')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  expect(lookups).toEqual([101, 102, 101])
  expect(installs).toEqual([])
})

appearanceTest('three desktop installs require three confirmations even with links during progress and confirmation', async ({ page }) => {
  const { open, confirm, expectPrompt, installs, lookups, running } = await desktopHandoffs(page)
  running.add(101)
  await open([101])
  await expectPrompt('Quick translate')
  await confirm.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('40%')
  await page.getByRole('button', { name: 'Install silently' }).click()
  await expect(dialog).toBeHidden()
  await open([102])
  await open([101])
  await expect(dialog).toContainText('40%')
  expect(lookups).toEqual([101])
  running.clear()
  await expectPrompt('Tea timer')
  await open([103])
  await open([102])
  await open([103])
  await expectPrompt('Tea timer')
  expect(lookups).toEqual([101, 102])
  expect(installs).toEqual(['101@1.0.0'])
  await confirm.click()
  await expectPrompt('Board games')
  expect(installs).toEqual(['101@1.0.0', '102@1.0.0'])
  await confirm.click()
  await expect(card(page, 'board_games')).toHaveClass(/installed__located/, { timeout: 10000 })
  await expect(dialog).toHaveCount(0)
  for (const id of ['quick_translate', 'tea_timer', 'board_games']) await expect(card(page, id)).toBeVisible()
  expect(installs).toEqual(['101@1.0.0', '102@1.0.0', '103@1.0.0'])
  expect(lookups).toEqual([101, 102, 103])
})

appearanceTest('a burst of desktop links preserves a failure until acknowledged and skips only the cancelled request', async ({ page }) => {
  const { open, expectPrompt, confirm, installs, failed, lookups } = await desktopHandoffs(page)
  failed.add(101)
  await open([101], [101], [102], [103])
  await expectPrompt('Quick translate')
  await confirm.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('Install failed')
  await expect(dialog).toContainText('Quick translate')
  expect(lookups).toEqual([101])
  await dialog.locator('.el-dialog__footer').getByRole('button', { name: 'Close' }).click()
  await expectPrompt('Tea timer')
  await page.keyboard.press('Escape')
  await expectPrompt('Board games')
  await confirm.click()
  await expect(card(page, 'board_games')).toHaveClass(/installed__located/, { timeout: 10000 })
  expect(installs).toEqual(['101@1.0.0', '103@1.0.0'])
  expect(lookups).toEqual([101, 102, 103])
})

appearanceTest('closing a slow handoff loader drops that lookup and allows a later link', async ({ page }) => {
  await installedFixture(page)
  const [first, second] = await installMarketCatalogFixture(page, 2)
  const lookups: number[] = []
  for (const item of [first!, second!]) {
    const endpoint = `**/market/catalog/api/v1/plugins/${item.id}`
    await page.route(endpoint, route => {
      lookups.push(item.id)
      return route.fulfill({ json: item })
    })
    await page.route(`${endpoint}/versions?*`, route => route.fulfill({ json: [item.latest_version] }))
  }
  let release!: () => void
  const gate = new Promise<void>(resolve => { release = resolve })
  await page.route('**/MarketHandoffDialog-*.js', async route => {
    await gate
    await route.continue()
  })
  try {
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins?marketPluginId=${first!.id}`, { waitUntil: 'domcontentloaded' })
    const loader = page.locator('.consent-loader-host > .deferred-panel')
    await expect(loader).toBeInViewport()
    await loader.getByRole('button', { name: 'Close' }).click()
    await expect(loader).toHaveCount(0)
  } finally {
    release()
  }
  await page.evaluate(pluginId => {
    window.dispatchEvent(new CustomEvent('neko:market-handoff', { detail: { pluginId } }))
  }, String(second!.id))
  await expect(page.locator('.market-handoff-dialog__name')).toHaveText(second!.name)
  expect(lookups).toEqual([second!.id])
})

appearanceTest('a desktop handoff asks first, then locates the new card on the Installed tab', async ({ page }) => {
  const { plugins } = await installedFixture(page, { latest: '1.0.0' })
  const item = (await installMarketCatalogFixture(page, 1))[0]!
  const release = item.latest_version
  const endpoint = `**/market/catalog/api/v1/plugins/${item.id}`
  await page.route(endpoint, route => route.fulfill({ json: item }))
  await page.route(`${endpoint}/versions?*`, route => route.fulfill({ json: [release] }))
  await page.route('**/market/download-preferences', route => route.fulfill({ json: DOWNLOAD_PREFERENCES }))
  const installs: Array<Record<string, unknown>> = []
  await page.route('**/market/install', route => {
    installs.push(route.request().postDataJSON())
    plugins.push(plugin(item.slug, item.name, { install_source: { source: 'market' } }))
    return route.fulfill({ json: { task_id: 'handoff' } })
  })
  await page.route('**/market/tasks/handoff', route => route.fulfill({ json: {
    task_id: 'handoff', status: 'completed', stage: 'completed', progress: 1,
    result: { install: { plugin_id: item.slug } },
  } }))
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins?marketPluginId=${item.id}&marketVersion=${release.version}`)
  const confirm = page.getByRole('button', { name: 'Install to N.E.K.O.' })
  await expect(confirm).toBeVisible()
  await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/plugins`)
  await page.keyboard.press('Escape')
  await expect(confirm).toBeHidden()
  await page.getByTestId('installed-search').fill('no-such-plugin')
  const accepted = await page.evaluate(detail => {
    const event = new CustomEvent('neko:market-handoff', { detail }) as CustomEvent & {
      navigationAccepted?: Promise<boolean>
    }
    window.dispatchEvent(event)
    return event.navigationAccepted
  }, {
    pluginId: String(item.id), version: release.version,
  })
  expect(accepted).toBe(true)
  await expect(confirm).toBeVisible()
  expect(installs).toHaveLength(0)
  await confirm.click()
  await expect(card(page, item.slug)).toHaveClass(/installed__located/, { timeout: 10000 })
  await expect(card(page, item.slug)).toBeInViewport()
  expect(installs).toHaveLength(1)
  expect(installs[0]).toMatchObject({ plugin_id: String(item.id), version: release.version, mode: 'install' })
})

appearanceTest('a lost handoff response is recovered once, including across navigation and a reload', async ({ page }) => {
  await installedFixture(page)
  const item = (await installMarketCatalogFixture(page, 1))[0]!
  const endpoint = `**/market/catalog/api/v1/plugins/${item.id}`
  await page.route(endpoint, route => route.fulfill({ json: item }))
  await page.route(`${endpoint}/versions?*`, route => route.fulfill({ json: [item.latest_version] }))
  await page.route('**/market/download-preferences', route => route.fulfill({ json: DOWNLOAD_PREFERENCES }))
  const submissions: string[] = []
  await page.route('**/market/install', route => {
    submissions.push(route.request().postDataJSON().client_request_id)
    return route.abort('connectionreset')
  })
  let found = false
  await page.route('**/market/tasks/by-request/*', route => {
    expect(route.request().url().split('/').pop()).toBe(submissions[0])
    return found ? route.fulfill({ json: { task_id: 'active' } }) : route.fulfill({ status: 404 })
  })
  let failed = false
  await page.route('**/market/tasks/active', route => route.fulfill({ json: {
    task_id: 'active', status: failed ? 'failed' : 'downloading', stage: 'download', progress: 0.4,
  } }))
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins?marketPluginId=${item.id}&marketVersion=${item.latest_version.version}`)
  await page.getByRole('button', { name: 'Install to N.E.K.O.' }).click()
  const check = page.getByRole('button', { name: 'Check install status' })
  await expect(check).toBeVisible()
  expect(await page.getByRole('dialog').count()).toBe(1)
  expect(submissions[0]).toMatch(/^[a-f0-9]{32}$/)
  found = true
  await check.click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText('40%')
  await page.getByRole('button', { name: 'Install silently' }).click()
  await page.locator('a[href="/ui/market"]').first().click()
  await expect(page.locator('.market-handoff-resume')).toContainText('40%')
  await page.reload()
  await expect(dialog).toContainText('40%')
  await page.getByRole('button', { name: 'Install silently' }).click()
  await expect(dialog).toBeHidden()
  failed = true
  await expect(dialog).toContainText('Install failed')
  await expect(dialog).toContainText(item.name)
  await expect(dialog).toContainText(item.latest_version.version)
  expect(submissions).toHaveLength(1)
})

appearanceTest('the market: pages, the head, a card opening its drawer, and an install shown on its card across a reload', async ({ page }) => {
  await installedFixture(page, { latest: '1.0.0' })
  const items = await installMarketCatalogFixture(page, 14)
  const first = items[0]!
  await page.route(`**/market/catalog/api/v1/plugins/${first.id}`, (route) => route.fulfill({ json: first }))
  // The versions come back as a plain list.
  await page.route(`**/market/catalog/api/v1/plugins/${first.id}/versions?*`, (route) => route.fulfill({ json: [
    { id: 2, plugin_id: first.id, version: '1.0.0', channel: 'stable', changelog: 'First release', is_latest: true, yanked_at: null, yanked_reason: null, created_at: '2026-12-01T00:00:00Z' },
  ] }))
  await page.route(`**/market/catalog/api/v1/plugins/${first.id}/readme`, (route) =>
    route.fulfill({ json: { availability: 'available', content: '## Quick translate\n\nSelect, then read.' } })
  )
  let task = { task_id: 'resume-me', status: 'running', stage: 'download', progress: 0.42, downloaded_bytes: 4_200_000, total_bytes: 10_000_000 }
  await page.route('**/market/tasks/resume-me', (route) => route.fulfill({ json: task }))
  await page.route('**/market/download-preferences', (route) => route.fulfill({ json: DOWNLOAD_PREFERENCES }))
  const installs: Array<Record<string, unknown>> = []
  await page.route('**/market/install', (route) => {
    installs.push(route.request().postDataJSON())
    return route.fulfill({ json: { task_id: 'resume-me' } })
  })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)

  // Twelve to a page, then a pager.
  await expect(page.locator('.market-tile')).toHaveCount(12)
  await expect(page.getByTestId('market-count')).toHaveText('14 plugins')
  await page.locator('.console-pager [data-pager="next"]').click()
  await expect(page.locator('.market-tile')).toHaveCount(2)
  await page.locator('.console-pager [data-pager="prev"]').click()
  // "Downloads" says what the number is.
  await expect(page.locator(`.market-tile[data-market-id="${first.id}"]`)).toContainText('12.8k downloads')
  // The account, the channel and the market in a browser sit in the head.
  await expect(head(page).getByTestId('market-account')).toHaveText(/Sign in/)
  await expect(head(page).getByTestId('market-channel')).toBeVisible()
  await expect(head(page).getByTestId('market-open-browser')).toBeVisible()

  // The card opens a drawer: about, versions, comments, feedback.
  await page.locator(`.market-tile[data-market-id="${first.id}"] [data-card-open]`).click()
  const drawer = page.locator('.el-drawer.market-plugin-drawer')
  await expect(drawer.getByRole('tab')).toHaveText(['About', /^Versions/, 'Comments', 'Feedback'])
  await expect(drawer.locator('[data-section="readme"]')).toContainText('Select, then read.')
  await drawer.getByRole('tab', { name: /^Versions/ }).click()
  await expect(drawer.locator('[data-section="versions"]')).toContainText('First release')
  await drawer.locator('[data-drawer-close]').click()
  await expect(drawer).toBeHidden()

  // Installing shows its progress on the card it is for, with a way to cancel.
  const tile = page.locator(`.market-tile[data-market-id="${first.id}"]`)
  await tile.getByTestId('market-tile-action').click()
  const progress = tile.getByTestId('market-tile-progress')
  await expect(progress).toBeVisible()
  await expect(progress).toContainText('42%')
  await expect(progress.getByTestId('market-tile-progress-cancel')).toBeVisible()
  expect(installs).toHaveLength(1)
  expect(installs[0]).toMatchObject({ plugin_id: String(first.id), mode: 'install', version: '1.0.0' })
  // A reload of the window does not lose it: the card picks the running install up again.
  await page.reload()
  await expect(progress).toBeVisible()
  await expect(progress).toContainText('42%')
  expect(installs).toHaveLength(1)
  // Once it is done the card stops showing it, and nothing is kept for the next reload.
  task = { ...task, status: 'failed', stage: 'download', progress: 0.42 }
  await expect(progress).toBeHidden({ timeout: 8000 })
  expect(await page.evaluate(() => sessionStorage.getItem('neko_market_install_task'))).toBeNull()
})

appearanceTest('a market that is not set up says so, and offers nothing to search or sign in to', async ({ page }) => {
  await installedFixture(page, { latest: '1.0.0' })
  await page.route('**/market/status', (route) => route.fulfill({ json: { market_url: '', market_web_url: '' } }))
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  await expect(page.getByTestId('market-not-configured')).toContainText('The plugin market is not set up')
  await expect(page.getByTestId('market-not-configured')).toContainText('NEKO_MARKET_API_URL')
  await expect(head(page).getByTestId('market-head-actions')).toHaveCount(0)
})

appearanceTest('the market search filters, clears and fits a narrow window', async ({ page }) => {
  await installedFixture(page, { latest: '1.0.0' })
  await installMarketCatalogFixture(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/market`)
  await expect(page.locator('.market-tile')).toHaveCount(6)
  // Narrowed after the page has loaded, so the live reflow is what gets checked.
  await page.setViewportSize({ width: 320, height: 1000 })
  const input = page.getByPlaceholder('Search the market')
  await expect(input).toBeInViewport()
  await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBe(0)
  await input.fill('Tea timer')
  await expect(page.locator('.market-tile')).toHaveCount(1)
  await expect(page.getByTestId('market-count')).toHaveText('1 plugin')
  await input.hover()
  await page.locator('.market-head__search .el-input__clear').click()
  await expect(input).toHaveValue('')
  await expect(page.locator('.market-tile')).toHaveCount(6)
  // The old search words still narrow the list (`zone:` and friends), with no rules panel to pick them from.
  await input.fill('zone:game')
  await expect(page.locator('.market-tile')).toHaveCount(1)
  await expect(page.locator('.wb-filter-rules-dropdown, .wb-filter-bar__rules-trigger')).toHaveCount(0)
})

appearanceTest('switching between Installed and Market keeps the head in place and never shows an empty page', async ({ page }) => {
  await installedFixture(page, { latest: '1.0.0' })
  await installMarketCatalogFixture(page)
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('.plugin-tile')).toHaveCount(5)
  await page.waitForFunction(() => document.getAnimations().every(animation =>
    animation.playState !== 'running' || animation.effect?.getComputedTiming().iterations === Infinity,
  ))
  for (const [from, to, tabName] of [['.installed', '.market-panel', 'Market'], ['.market-panel', '.installed', 'Installed']] as const) {
    const samples = await page.evaluate(async ({ from, to, tabName }) => {
      const headNode = document.querySelector('.console-page:not([aria-hidden="true"]) .console-head')!
      const tabsNode = document.querySelector('.console-page:not([aria-hidden="true"]) .console-tabs')!
      const link = [...tabsNode.querySelectorAll('a')].find((a) => a.textContent?.trim() === tabName)!
      const opacityOf = (element: Element | null) => {
        if (!element) return 0
        const box = element.getBoundingClientRect()
        if (box.width === 0 || box.height === 0) return 0
        let value = 1
        for (let node: Element | null = element; node; node = node.parentElement) value *= Number(getComputedStyle(node).opacity)
        return value
      }
      link.click()
      const frames: { sameHead: boolean; sameTabs: boolean; shown: number; from: number; to: number; path: string }[] = []
      const start = performance.now()
      while (performance.now() - start < 700) {
        await new Promise(requestAnimationFrame)
        const live = document.querySelector('.console-page:not([aria-hidden="true"])')!
        frames.push({
          sameHead: live.querySelector('.console-head') === headNode,
          sameTabs: live.querySelector('.console-tabs') === tabsNode,
          shown: Math.max(opacityOf(document.querySelector(from)), opacityOf(document.querySelector(to))),
          from: Math.round(opacityOf(document.querySelector(from)) * 100) / 100,
          to: Math.round(opacityOf(document.querySelector(to)) * 100) / 100,
          path: location.pathname,
        })
      }
      return frames
    }, { from, to, tabName })
    expect(samples.length).toBeGreaterThan(10)
    // The entry's head and its tabs are the same nodes throughout: only the page under them changes.
    expect(samples.every((frame) => frame.sameHead && frame.sameTabs), `${tabName}: head or tabs rebuilt`).toBe(true)
    // At no frame is the page under the tabs gone.
    expect(Math.min(...samples.map((frame) => frame.shown)), `${tabName}: an empty frame ${JSON.stringify(samples.slice(0, 40).map((f) => [f.from, f.to, f.path]))}`).toBeGreaterThan(0.05)
    await expect(page.locator(to)).toBeVisible()
  }
})
