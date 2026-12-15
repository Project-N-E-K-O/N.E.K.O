import { expect, test, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, contrastFailures, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import { detail, item, overview, plugin } from '../utils/privacyPage.fixtures'

type Options = {
  analysisStatus?: string
  running?: boolean
  locale?: 'en-US' | 'zh-CN'
  themeMode?: 'qingchuang' | 'xinghui'
  permissions?: Record<
    string,
    { declared: string | null; findings: Array<{ file: string; line: number }>; tier?: string }
  >
  blindSpots?: Array<{ type: string; file: string | null; line: number | null }>
  /**
   * The pending list's entry for the plugin: never decided, more after an
   * update, or high-risk items found for a plugin that declares nothing.
   */
  waiting?: 'to_confirm' | 'upgraded' | 'inferred_high' | null
  /** The pending list cannot be read. */
  pendingFails?: boolean
  /** An earlier plugin-wide denial. */
  denied?: boolean
}

async function fixture(page: Page, options: Options = {}) {
  const analysisStatus = options.analysisStatus ?? 'completed'
  let running = options.running ?? false
  const permissions = options.permissions ?? {}
  const blindSpots = options.blindSpots ?? []
  let denied = options.denied ?? false
  const states: Record<string, 'granted' | 'denied' | 'undecided'> = {}
  const calls = { decided: [] as Array<[string, string, string]>, started: 0, revoked: 0 }
  const record = () => ({
    plugin_id: 'consent_demo',
    version: '1.0.0',
    decision: denied ? 'denied' : null,
    decided_at: null,
    state: 'clear',
    analysis: {
      status: analysisStatus,
      version: '1.0.0',
      analyzed_at: '2026-11-10T09:00:00Z',
      capabilities: [],
      evidence: [],
      warnings: analysisStatus === 'failed' ? [{ code: 'analysis_failed' }] : [],
      permissions,
      blind_spots: blindSpots,
    },
  })
  await page.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (
      url.pathname.startsWith('/ui/') &&
      ['document', 'script', 'stylesheet', 'image', 'font'].includes(request.resourceType())
    ) {
      await route.continue()
    } else await route.fulfill({ json: {} })
  })
  await page.routeWebSocket('**/*', () => {})
  await page.addInitScript(
    ({ locale, themeMode }) => {
      localStorage.setItem('locale', locale ?? 'en-US')
      const dark = themeMode === 'xinghui'
      localStorage.setItem('neko-dark-mode', String(dark))
      if (dark) localStorage.setItem('neko-palette-dark', 'xinghui')
      else localStorage.setItem('neko-palette-light', 'qingchuang')
    },
    { locale: options.locale, themeMode: options.themeMode },
  )
  await stubCorePluginManagerApis(page)
  const plugin = () => ({
    id: 'consent_demo',
    name: 'Conversation reminder',
    version: '1.0.0',
    description: 'A consent example.',
    type: 'plugin',
    status: running ? 'running' : 'stopped',
    entries: [],
    consent: {
      state: 'confirm',
      decision: null,
      upgraded: false,
      blind_spots: blindSpots.length,
    },
  })
  await page.route('**/plugins?*', (route) =>
    route.fulfill({ json: { plugins: [plugin()], message: '' } })
  )
  await page.route('**/plugins/consent_demo?*', async (route) => {
    if (route.request().resourceType() === 'document') await route.fallback()
    else await route.fulfill({ json: { plugin: plugin() } })
  })
  await page.route('**/plugin/consent_demo/surfaces*', (route) =>
    route.fulfill({ json: { surfaces: [], warnings: [] } })
  )
  await page.route('**/plugin/status*', (route) =>
    route.fulfill({ json: { plugins: { consent_demo: running ? 'running' : 'stopped' } } })
  )
  await page.route('**/plugins/refresh', (route) =>
    route.fulfill({
      json: {
        success: true,
        added: [],
        updated: [],
        removed: [],
        removed_running: [],
        unchanged: ['consent_demo'],
        failed: [],
        scanned_count: 1,
      },
    })
  )
  await page.route('**/plugin-consent/plugins/consent_demo', async (route) => {
    if (route.request().method() === 'DELETE') {
      denied = false
      calls.revoked++
    }
    await route.fulfill({ json: record() })
  })
  const rows = () =>
    Object.entries(permissions).map(([permission, item]) => ({
      permission,
      tier: item.tier ?? 'high',
      reconcile: item.declared ? (item.findings.length ? 'matched' : 'unscanned') : 'undeclared',
      declared: item.declared
        ? { level: item.declared, reason: 'to fetch the weather', background: false, background_reason: null, hosts: [] }
        : null,
      scan: item.findings.length
        ? {
            files: new Set(item.findings.map((f) => f.file)).size,
            sites: item.findings.length,
            basis: 'direct',
            possible_only: false,
          }
        : null,
      state: states[permission] ?? 'undecided',
      condition: states[permission] === 'granted' ? 'in_use' : null,
      condition_basis: 'plugin_reported',
      anytime_allowed: true,
      legacy_any: false,
      enforced: true,
      usage_tracked: true,
      last_used: null,
      unused_30d: null,
    }))
  const panel = () => {
    const current = rows()
    const counted = blindSpots.filter((spot) => spot.type !== 'not_analyzed' && spot.file)
    const files = [...new Set(counted.map((spot) => spot.file as string))].map((file) => {
      const types: Record<string, number> = {}
      for (const spot of counted.filter((item) => item.file === file)) types[spot.type] = (types[spot.type] ?? 0) + 1
      return { file, count: Object.values(types).reduce((a, b) => a + b, 0), types, high_risk: false }
    })
    return {
      plugin_id: 'consent_demo',
      version: '1.0.0',
      source: { channel: 'local', fingerprint8: null, confirmed: true },
      grants_reset: null,
      checks_disabled: false,
      manifest: 'read',
      analysis: {
        status: analysisStatus,
        analyzer_version: '1',
        analyzed_at: '2026-11-10T09:00:00Z',
        declarations: 'declared',
      },
      counts: {
        total: current.length,
        granted: current.filter((row) => row.state === 'granted').length,
        denied: current.filter((row) => row.state === 'denied').length,
        undecided: current.filter((row) => row.state === 'undecided').length,
        undeclared_found: current.filter((row) => row.reconcile === 'undeclared').length,
      },
      rows: current,
      tiers: ['high', 'medium', 'low'].map((tier) => ({
        tier,
        count: current.filter((row) => row.tier === tier).length,
        collapsed: false,
      })),
      blind_spots: {
        files,
        counted: files.reduce((sum, file) => sum + file.count, 0),
        not_analyzed_files: blindSpots.filter((spot) => spot.type === 'not_analyzed').length,
      },
      developer: { findings: {}, blind_spots: [], not_analyzed: [], manifest_permissions: null },
    }
  }
  // Matched by path: the request carries ?locale=, which a glob would not match.
  await page.route((url) => url.pathname.endsWith('/plugin-permissions/plugins/consent_demo/panel'), (route) =>
    route.fulfill({ json: panel() })
  )
  await page.route('**/plugin-permissions/plugins/consent_demo/permissions/*', async (route) => {
    const request = route.request()
    const permission = decodeURIComponent(new URL(request.url()).pathname.split('/').pop()!)
    if (request.method() === 'DELETE') {
      // Back to undecided.
      delete states[permission]
      calls.decided.push([permission, 'undecided', ''])
    } else {
      const body = request.postDataJSON() as { state: 'granted' | 'denied'; condition: string }
      states[permission] = body.state
      calls.decided.push([permission, body.state, body.condition])
    }
    await route.fulfill({ json: panel() })
  })
  await page.route('**/plugin-permissions/pending', async (route) => {
    if (options.pendingFails) return route.fulfill({ status: 500, json: { detail: 'down' } })
    const undecided = rows().filter((row) => row.state === 'undecided')
    const items = undecided
      .filter((row) => options.waiting !== 'inferred_high' || row.tier === 'high')
      .map((row) => row.permission)
    const entry = options.waiting && items.length ? [{ plugin_id: 'consent_demo', items }] : []
    await route.fulfill({
      json: {
        to_confirm: options.waiting === 'to_confirm' ? entry : [],
        upgraded: options.waiting === 'upgraded' ? entry : [],
        inferred_high: options.waiting === 'inferred_high' ? entry : [],
        inferred:
          options.waiting === 'inferred_high'
            ? undecided.map((row) => ({ plugin_id: 'consent_demo', permission: row.permission }))
            : [],
        first_use: [],
        incomplete: [],
      },
    })
  })
  await page.route('**/plugin/consent_demo/start', async (route) => {
    running = true
    calls.started++
    await route.fulfill({ json: { success: true, plugin_id: 'consent_demo' } })
  })
  await page.route('**/plugin/consent_demo/stop', async (route) => {
    running = false
    await route.fulfill({ json: { success: true } })
  })
  return calls
}

/** The plugin page's switch, on the card out of its state: turning it on starts the plugin, with the review before it. */
async function flipUse(page: Page) {
  await page.getByTestId('plugin-detail-state').click()
  await page.getByTestId('plugin-detail-switch').click()
  await expect(page.getByTestId('plugin-start-remember')).not.toBeChecked()
  await page.locator('.el-message-box:visible .el-button--primary').click()
}
/** The permission answered for one item: what is chosen in its row. */
async function answer(page: Page, permission: string, choice: 'Allow' | "Don't allow" | 'Not decided yet') {
  const select = page.locator(`.perm-tab [data-test="state-${permission}"]`)
  await select.click()
  // This select's own list: the one of the select before it may still be fading out.
  const list = await select.getByRole('combobox').getAttribute('aria-controls')
  await page.locator(`[id="${list}"]`).getByRole('option', { name: choice, exact: true }).click()
}

const NET = 'system.network:connect'
const ENV = 'system.env:read'
const SPAWN = 'system.process:spawn'
const FS_WRITE = 'system.fs:write'
const FS_READ = 'system.fs:read'
const MODELS_INVOKE = 'plugin_sdk.models:invoke'
const WAITING = {
  [NET]: { declared: 'require', findings: [{ file: 'main.py', line: 12 }] },
  [ENV]: { declared: null, findings: [{ file: 'main.py', line: 20 }] },
}

test('a plugin with nothing waiting starts without a dialog', async ({ page }) => {
  const calls = await fixture(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo?tab=permissions`)
  const permissions = page.locator('.perm-tab')
  // Nothing to decide: one sentence instead of empty tiers and an empty table.
  await expect(permissions.locator('[data-test="no-permission"]')).toHaveText('This plugin needs no extra permissions.')
  await expect(permissions.locator('[data-test="summary"]')).toHaveCount(0)
  await expect(permissions.locator('.perm-head')).toHaveCount(0)
  await expect(permissions.getByRole('button', { name: 'Decide item by item' })).toHaveCount(0)
  await flipUse(page)
  await expect.poll(() => calls.started).toBe(1)
  await expect(page.locator('[data-test="permission-dialog"]')).toHaveCount(0)
})

test('used permissions and blind spots are disclosed instead of nothing found', async ({
  page,
}, testInfo) => {
  await fixture(page, {
    permissions: {
      [NET]: { declared: null, findings: [{ file: 'main.py', line: 12 }] },
    },
    blindSpots: [
      { type: 'dynamic_import', file: 'main.py', line: 30 },
      { type: 'not_analyzed', file: 'vendor/big.py', line: null },
    ],
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo?tab=permissions`)
  const permissions = page.locator('.perm-tab')
  await expect(permissions.locator(`[data-test="row-${NET}"]`)).toContainText('Connect to the internet')
  await expect(permissions).toContainText('The plugin does not say why it needs this')
  await expect(permissions).toContainText('1 file(s) the scan cannot see into')
  await expect(permissions).toContainText('1 more test and interface file(s) are outside the scan')
  await page.screenshot({ path: testInfo.outputPath('blind-spots-detail.png'), fullPage: true })

  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins`)
  await expect(page.locator('[data-testid="plugin-blind-spots"]').first()).toHaveText(
    'Partly unconfirmable',
  )
  await expect(page.locator('[data-testid="plugin-permission-review"]')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('blind-spots-list.png'), fullPage: true })
})

test('before the first start: answers are saved one by one and Start is always there', async ({
  page,
}, testInfo) => {
  const calls = await fixture(page, { permissions: WAITING, waiting: 'to_confirm' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
  await flipUse(page)
  const dialog = page.getByRole('dialog', { name: 'Before starting “Conversation reminder”' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('Connect to the internet')
  await expect(dialog).toContainText('Not declared, found by the scan')
  await expect(page.locator('.el-overlay').last()).toHaveCSS('opacity', '1')
  await page.screenshot({ path: testInfo.outputPath('first-start-dialog.png'), fullPage: true })
  await dialog.locator(`[data-test="dialog-allow-${NET}"]`).click()
  await expect.poll(() => calls.decided).toEqual([[NET, 'granted', 'anytime']])
  const start = dialog.getByRole('button', { name: 'Start (1 not decided yet)' })
  await expect(start).toBeEnabled()
  expect(calls.started).toBe(0)
  await start.click()
  await expect(dialog).toBeHidden()
  await expect.poll(() => calls.started).toBe(1)
})

test('a plugin that declares nothing is asked about the high-risk items the scan found', async ({
  page,
}, testInfo) => {
  const calls = await fixture(page, {
    permissions: {
      [SPAWN]: { declared: null, findings: [{ file: 'main.py', line: 8 }] },
      [FS_WRITE]: { declared: null, findings: [{ file: 'main.py', line: 14 }] },
      [FS_READ]: { declared: null, findings: [{ file: 'main.py', line: 20 }], tier: 'medium' },
    },
    waiting: 'inferred_high',
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
  await flipUse(page)
  const dialog = page.getByRole('dialog', { name: 'Before starting “Conversation reminder”' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toContainText('This plugin has no usable permission declaration.')
  await expect(dialog.locator(`[data-test="dialog-item-${SPAWN}"]`)).toContainText('Not declared, found by the scan')
  await expect(dialog.locator(`[data-test="dialog-item-${FS_WRITE}"]`)).toContainText('Not declared, found by the scan')
  await expect(dialog.locator(`[data-test="dialog-item-${FS_READ}"]`)).toHaveCount(0)
  await expect(page.locator('.el-overlay').last()).toHaveCSS('opacity', '1')
  await page.screenshot({ path: testInfo.outputPath('undeclared-start-dialog.png'), fullPage: true })
  await dialog.locator(`[data-test="dialog-refuse-${SPAWN}"]`).click()
  await expect.poll(() => calls.decided).toEqual([[SPAWN, 'denied', 'in_use']])
  const start = dialog.getByRole('button', { name: 'Start (1 not decided yet)' })
  await expect(start).toBeEnabled()
  await start.click()
  await expect(dialog).toBeHidden()
  await expect.poll(() => calls.started).toBe(1)
})

test('a plugin that declares nothing, with only medium and low items found, starts without a dialog', async ({
  page,
}) => {
  const calls = await fixture(page, {
    permissions: { [FS_READ]: { declared: null, findings: [{ file: 'main.py', line: 20 }], tier: 'medium' } },
    waiting: 'inferred_high',
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
  await flipUse(page)
  await expect.poll(() => calls.started).toBe(1)
  await expect(page.locator('[data-test="permission-dialog"]')).toHaveCount(0)
})

for (const themeMode of ['qingchuang', 'xinghui'] as const) {
  test(`inferred permissions are readable in the ${themeMode} theme`, async ({ page }, testInfo) => {
    await fixture(page, {
      locale: 'zh-CN',
      themeMode,
      permissions: {
        [SPAWN]: { declared: null, findings: [{ file: 'main.py', line: 8 }] },
        [FS_WRITE]: { declared: null, findings: [{ file: 'main.py', line: 14 }] },
      },
      waiting: 'inferred_high',
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
    const html = page.locator('html')
    await expect(html).toHaveAttribute('data-nk-palette', themeMode)
    if (themeMode === 'xinghui') {
      await expect(html).toHaveClass(/\bdark\b/)
      await expect(html).toHaveAttribute('data-theme', 'dark')
    } else {
      await expect(html).not.toHaveClass(/\bdark\b/)
      await expect(html).not.toHaveAttribute('data-theme', 'dark')
    }
    await flipUse(page)

    const content = '[data-test="permission-dialog"][data-kind="inferred"]'
    const dialog = page.getByRole('dialog').filter({ has: page.locator(content) })
    await expect(dialog).toContainText('这个插件没有可用的权限声明。')
    await expect(page.locator('.el-overlay').last()).toHaveCSS('opacity', '1')
    await dialog.screenshot({ path: testInfo.outputPath(`permission-dialog-${themeMode}.png`), animations: 'disabled' })
    const selectors = [SPAWN, FS_WRITE].flatMap((permission) => {
      const row = `${content} [data-test="dialog-item-${permission}"]`
      return [
        `${row} .perm-dialog__item-head strong`,
        `${row} [data-test="undeclared"]`,
        `${row} .perm-dialog__line`,
      ]
    })
    await expect.poll(() => contrastFailures(page, selectors)).toEqual([])
  })

  test(`all declared risk tiers are readable in the ${themeMode} theme`, async ({ page }) => {
    await fixture(page, {
      themeMode,
      permissions: {
        [NET]: { declared: 'require', findings: [{ file: 'main.py', line: 8 }] },
        [FS_READ]: { declared: 'require', findings: [{ file: 'main.py', line: 14 }], tier: 'medium' },
        [MODELS_INVOKE]: { declared: 'require', findings: [{ file: 'main.py', line: 20 }], tier: 'low' },
      },
      waiting: 'to_confirm',
    })
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
    await flipUse(page)

    const dialog = '[data-test="permission-dialog"][data-kind="first"]'
    await expect(page.locator(dialog)).toBeVisible()
    const selectors = ['high', 'medium', 'low'].flatMap((tier) => {
      const section = `${dialog} [data-tier="${tier}"]`
      return [
        `${section} .perm-dialog__item-head strong`,
        `${section} [data-test="required"]`,
        `${section} .perm-dialog__line`,
      ]
    })
    await expect.poll(() => contrastFailures(page, selectors)).toEqual([])
  })

  test(`permission pages show readable warning text in the ${themeMode} theme`, async ({ page }) => {
    await fixture(page, { themeMode, permissions: WAITING, waiting: 'to_confirm' })
    await page.route('**/plugin-permissions/privacy', (route) => route.fulfill({ json: overview() }))
    await page.route('**/plugin-permissions/privacy/memory', (route) =>
      route.fulfill({ json: detail({ plugins: [plugin({ items: [item({ unused_30d: true })] })] }) }),
    )

    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo?tab=permissions`)
    const summary = '[data-test="summary"]'
    await expect(page.locator(summary)).toBeVisible()
    const row = `[data-test="row-${ENV}"]`
    // The sheet may still be fading in.
    await expect.poll(() => contrastFailures(page, [
      summary, `${summary} .perm-summary__count`, `${summary} [data-test="decide-items"]`,
      '.perm-tier[data-tier="high"]', `${row} .perm-line__name`, `${row} .perm-cell__line`,
    ])).toEqual([])

    // The sheet keeps clear of the sidebar's shadow.
    const leftGap = await page.evaluate(() => {
      const sidebar = document.querySelector('.app-sidebar')!.getBoundingClientRect()
      const card = document.querySelector('[data-yui-guide-id="plugin-detail-card"]')!.getBoundingClientRect()
      return card.left - sidebar.right
    })
    expect(leftGap, 'PluginDetail card clipped by sidebar shadow').toBeGreaterThanOrEqual(16)

    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/_privacy`)
    // Each kind of data opens on the plugins that can use it.
    await page.locator('[data-test="fold-memory"] summary').click()
    const suggestion = '[data-test="suggest-off"]'
    await expect(page.locator(suggestion)).toBeVisible()
    expect(await contrastFailures(page, [suggestion])).toEqual([])
    const privacyGap = await page.evaluate(() => {
      const sidebar = document.querySelector('.app-sidebar')!.getBoundingClientRect()
      const content = document.querySelector('.privacy-page > *')!.getBoundingClientRect()
      return content.left - sidebar.right
    })
    expect(privacyGap, 'PrivacyOverview card clipped by sidebar shadow').toBeGreaterThanOrEqual(16)
  })
}

test('"Don\'t start" sends no start', async ({ page }) => {
  const calls = await fixture(page, { permissions: WAITING, waiting: 'to_confirm' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
  await flipUse(page)
  await page.getByRole('button', { name: 'Don\'t start', exact: true }).click()
  await expect(page.locator('[data-test="permission-dialog"]')).toHaveCount(0)
  expect(calls.started).toBe(0)
  expect(calls.decided).toEqual([])
})

test('items still to decide after earlier decisions: only those items, then start', async ({ page }) => {
  const calls = await fixture(page, { permissions: WAITING, waiting: 'upgraded' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
  await flipUse(page)
  const dialog = page.getByRole('dialog', { name: '“Conversation reminder” has permissions not decided yet' })
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: 'Not now', exact: true }).click()
  expect(calls.started).toBe(0)
  await flipUse(page)
  await dialog.getByRole('button', { name: /^Start/ }).click()
  await expect.poll(() => calls.started).toBe(1)
})

test('a pending list that cannot be read starts the plugin', async ({ page }) => {
  const calls = await fixture(page, { permissions: WAITING, waiting: 'to_confirm', pendingFails: true })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo`)
  await flipUse(page)
  await expect.poll(() => calls.started).toBe(1)
  await expect(page.locator('[data-test="permission-dialog"]')).toHaveCount(0)
})

test('"Decide item by item" in the permissions part opens the dialog without starting', async ({
  page,
}, testInfo) => {
  const calls = await fixture(page, { permissions: WAITING, waiting: 'to_confirm' })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo?tab=permissions`)
  await page.locator('.perm-tab').getByRole('button', { name: 'Decide item by item' }).click()
  const dialog = page.getByRole('dialog', { name: 'Permissions “Conversation reminder” needs' })
  await expect(dialog).toBeVisible()
  await dialog.locator(`[data-test="dialog-refuse-${ENV}"]`).click()
  await expect.poll(() => calls.decided).toEqual([[ENV, 'denied', 'in_use']])
  await page.screenshot({ path: testInfo.outputPath('decide-items-dialog.png'), fullPage: true })
  await dialog.getByRole('button', { name: /^Done/ }).click()
  await expect(dialog).toBeHidden()
  expect(calls.started).toBe(0)
})

test('an earlier plugin-wide denial can be withdrawn in the permissions part', async ({ page }) => {
  const calls = await fixture(page, { denied: true })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo?tab=permissions`)
  const line = page.locator('[data-test="legacy-consent"]')
  await expect(line).toContainText('Denied')
  await line.getByRole('button', { name: 'Withdraw decision' }).click()
  await expect.poll(() => calls.revoked).toBe(1)
  await expect(line).toHaveCount(0)
})

test('allowing, refusing and undoing in the permissions part moves nothing on the page', async ({ page }) => {
  const PUSH = 'plugin_sdk.main_agent.messages:push'
  const calls = await fixture(page, {
    permissions: {
      [NET]: { declared: 'ask', findings: [{ file: 'main.py', line: 12 }] },
      [ENV]: { declared: null, findings: [{ file: 'main.py', line: 20 }] },
      [PUSH]: { declared: null, findings: [{ file: 'main.py', line: 30 }] },
    },
    // "Decide item by item" shows while items wait and goes away once all are decided.
    waiting: 'to_confirm',
  })
  await page.setViewportSize({ width: 1280, height: 900 })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/consent_demo?tab=permissions`)
  const tab = page.locator('.perm-tab')
  await expect(tab.locator(`[data-test="row-${NET}"]`)).toBeVisible()
  // Every row and what comes after the table: none of them may move.
  const watched = [
    `[data-test="summary"]`,
    `[data-test="row-${NET}"]`,
    `[data-test="row-${ENV}"]`,
    `[data-test="row-${PUSH}"]`,
    `[data-test="developer"]`,
  ]
  const boxes = () =>
    Promise.all(watched.map(async (selector) => {
      const box = await tab.locator(selector).boundingBox()
      return box && { y: Math.round(box.y), height: Math.round(box.height) }
    }))
  // The parts above are still coming in when the page opens here: measured once they have settled.
  let before = await boxes()
  await expect.poll(async () => {
    const last = JSON.stringify(before)
    await page.waitForTimeout(300)
    before = await boxes()
    return JSON.stringify(before) === last
  }).toBe(true)
  expect(before.every(Boolean)).toBe(true)

  const step = async (action: () => Promise<void>, decided: number) => {
    await action()
    await expect.poll(() => calls.decided.length).toBe(decided)
    // The saved answer is shown (buttons unlocked again) before measuring.
    await expect(tab.locator(`[data-test="state-${ENV}"] .el-select__wrapper`)).not.toHaveClass(/is-disabled/)
    expect(await boxes()).toEqual(before)
  }
  // "When it may" shows once the item is allowed; its place is kept until then.
  await expect(tab.locator(`[data-test="condition-off-${NET}"]`)).toBeHidden()
  await step(() => answer(page, NET, 'Allow'), 1)
  await expect(tab.locator(`[data-test="condition-${NET}"]`)).toBeVisible()
  await step(() => answer(page, NET, "Don't allow"), 2)
  await expect(tab.locator(`[data-test="condition-${NET}"]`)).toHaveCount(0)
  await step(() => answer(page, ENV, 'Allow'), 3)
  await step(() => answer(page, ENV, "Don't allow"), 4)
  await expect(tab.locator('[data-test="decide-items"]')).toBeVisible()
  await step(() => answer(page, PUSH, 'Allow'), 5)
  await expect(tab.locator('[data-test="decide-items"]')).toHaveCount(0)
  await step(() => answer(page, PUSH, 'Not decided yet'), 6)
  expect(calls.decided.map(([permission, state]) => [permission, state])).toEqual([
    [NET, 'granted'], [NET, 'denied'], [ENV, 'granted'], [ENV, 'denied'], [PUSH, 'granted'], [PUSH, 'undecided'],
  ])
})
