import { expect, test, type Locator, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis, stubPluginPageApis } from './plugin-manager-test-helpers'

// Drives the real configuration editor against stubbed plugin APIs. The compact
// numeric field is covered here because its behaviour depends on the browser's
// treatment of the input element, which unit tests cannot reproduce.
const PLUGIN_ID = 'demo'
const NUMBER_FIELD = 'search.max_results'

async function stubConfigEditor(page: Page, modelCount = 0, bindingsReady = Promise.resolve()) {
  await stubCorePluginManagerApis(page)
  await stubPluginPageApis(page, PLUGIN_ID)
  await page.routeWebSocket('**/ws/**', () => {})
  await page.route('**/plugins?*', (route) =>
    route.fulfill({
      json: {
        plugins: [
          {
            id: PLUGIN_ID,
            name: 'Demo',
            version: '1.0.0',
            description: 'demo plugin',
            status: 'running',
          },
        ],
        message: '',
      },
    })
  )
  await page.route('**/plugin/*/surfaces*', (route) =>
    route.fulfill({ json: { surfaces: [], warnings: [] } })
  )
  // Queries on these paths bypass the core stubs and would reach the dev proxy.
  await page.route('**/plugin/status*', (route) =>
    route.fulfill({ json: { plugins: { [PLUGIN_ID]: { status: { status: 'running' } } } } })
  )
  await page.route('**/plugin/metrics*', (route) =>
    route.fulfill({
      json: {
        global: {
          total_cpu_percent: 0,
          total_memory_percent: 0,
          total_memory_mb: 0,
          total_threads: 0,
          active_plugins: 0,
        },
      },
    })
  )
  await page.route('**/plugin/metrics/*', (route) =>
    route.fulfill({ json: { plugin_id: PLUGIN_ID, history: [] } })
  )
  await page.route('**/plugin/*/logs*', (route) =>
    route.fulfill({ json: { plugin_id: PLUGIN_ID, lines: [], total: 0 } })
  )
  await page.route('**/api/model-config/plugins/*/bindings', async (route) => {
    await bindingsReady
    await route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        requirements: Object.fromEntries(
          Array.from({ length: modelCount }, (_, i) => [
            `usage_${i}`,
            {
              version: 0,
              label: `Model ${i}`,
              description: 'Text generation',
              required: true,
              capabilities: ['text'],
              slot_id: null,
              status: 'unbound',
            },
          ])
        ),
        bindings: {},
        ready: modelCount === 0,
      },
    })
  })
  await page.route('**/api/model-config/slots', (route) =>
    route.fulfill({ json: { schema_version: 1, slots: [] } })
  )
  // Registered after the generic config route so the specific paths win.
  await page.route('**/plugin/*/config', (route) =>
    route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        config: { plugin: { id: PLUGIN_ID }, search: { max_results: 8 } },
        last_modified: '2026-01-01T00:00:00Z',
      },
    })
  )
  await page.route('**/plugin/*/config/base/effective', (route) =>
    route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        config: {
          plugin: { id: PLUGIN_ID },
          search: { max_results: 8, duckduckgo_fallback_delay_seconds: 2 },
        },
      },
    })
  )
  await page.route('**/plugin/*/config/profiles', (route) =>
    route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        profiles_path: 'profiles',
        profiles_exists: false,
        config_profiles: null,
      },
    })
  )
  await page.route('**/plugin/*/config/application-state', (route) =>
    route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        config_state: 'matched',
      },
    })
  )
}

async function openConfigEditor(page: Page, modelCount = 0) {
  await page.addInitScript(() => window.localStorage.setItem('locale', 'zh-CN'))
  await stubConfigEditor(page, modelCount)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=config`)
  const field = page.locator(`input[aria-label="${NUMBER_FIELD}"]`)
  await expect(field).toBeVisible()
  return field
}

test('declining a market handoff preserves the unsaved configuration and reports cancellation', async ({ page }) => {
  const field = await openConfigEditor(page)
  await field.fill('9')
  await expect(page.locator('.config-footer .status-dot.dirty')).toBeVisible()
  const originalUrl = page.url()
  const accepted = page.evaluate(() => {
    const event = new CustomEvent('neko:market-handoff', {
      detail: { pluginId: '13', version: '1.0.1' },
    }) as CustomEvent & { navigationAccepted?: Promise<boolean> }
    window.dispatchEvent(event)
    return event.navigationAccepted
  })
  await page.locator('.el-message-box:visible .el-button:not(.el-button--primary)').click()
  expect(await accepted).toBe(false)
  await expect(page).toHaveURL(originalUrl)
  await expect(field).toHaveValue('9')
  await expect(page.locator('.config-footer .status-dot.dirty')).toBeVisible()
})

test('keeps every keystroke of a negative decimal number', async ({ page }) => {
  const field = await openConfigEditor(page)

  await field.click()
  await field.press('Control+a')
  await field.pressSequentially('-1.5')

  // A native number input reports "-" and "-1." as sanitised values, so the field
  // used to drop the sign and the decimal point instead of keeping them.
  await expect(field).toHaveValue('-1.5')
  await expect(page.locator('.config-footer .status-dot.dirty')).toBeVisible()
})

test('normalises an unfinished number when the field loses focus', async ({ page }) => {
  const field = await openConfigEditor(page)

  await field.click()
  await field.press('Control+a')
  await field.pressSequentially('2.5')
  await expect(field).toHaveValue('2.5')

  // An unfinished exponent is kept while typing, but it cannot be stored: the model
  // stays at the last committed number and blur restores it in the field.
  await field.press('End')
  await field.pressSequentially('e')
  await expect(field).toHaveValue('2.5e')
  await field.blur()
  await expect(field).toHaveValue('2.5')
})

test('saving a profile keeps the existing form visible during refresh', async ({ page }) => {
  await page.addInitScript(() => window.localStorage.setItem('locale', 'zh-CN'))
  await stubConfigEditor(page)
  let saved = false
  let refreshStarted = false
  let releaseRefresh!: () => void
  const refresh = new Promise<void>((resolve) => {
    releaseRefresh = resolve
  })
  await page.route('**/plugin/*/config/profiles', async (route) => {
    if (saved) {
      refreshStarted = true
      await refresh
    }
    await route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        profiles_path: 'profiles',
        profiles_exists: true,
        config_profiles: {
          active: 'default',
          files: { default: { path: 'profiles/default.toml', resolved_path: null, exists: true } },
        },
      },
    })
  })
  await page.route('**/plugin/*/config/profiles/*', (route) => {
    if (route.request().method() === 'PUT') saved = true
    return route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        profile: {
          name: 'default',
          path: 'profiles/default.toml',
          resolved_path: null,
          exists: true,
        },
        config: { search: { max_results: saved ? 9 : 8 } },
      },
    })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=config`)
  const field = page.locator(`input[aria-label="${NUMBER_FIELD}"]`)
  await expect(field).toBeVisible()
  await field.fill('9')
  await page.getByTestId('config-save').click()
  await expect.poll(() => refreshStarted).toBe(true)
  try {
    await expect(field).toBeVisible()
    await expect(field).toHaveValue('9')
    await expect(page.locator('.plugin-config-editor .el-skeleton')).toHaveCount(0)
  } finally {
    releaseRefresh()
  }
  await expect(page.locator('.plugin-config-editor')).toHaveAttribute('aria-busy', 'false')
  await expect(field).toHaveValue('9')
})

// Check clipping and hit testing: toBeVisible alone also passes for controls
// painted outside an overflow:hidden ancestor.
async function expectReachable(control: Locator) {
  await expect
    .poll(() =>
      control.evaluate((element) => {
        const rect = element.getBoundingClientRect()
        let top = 0,
          left = 0,
          right = innerWidth,
          bottom = innerHeight
        for (let parent = element.parentElement; parent; parent = parent.parentElement) {
          const style = getComputedStyle(parent),
            bounds = parent.getBoundingClientRect()
          if (/(auto|scroll|hidden|clip)/.test(style.overflowY)) {
            top = Math.max(top, bounds.top)
            bottom = Math.min(bottom, bounds.bottom)
          }
          if (/(auto|scroll|hidden|clip)/.test(style.overflowX)) {
            left = Math.max(left, bounds.left)
            right = Math.min(right, bounds.right)
          }
        }
        const hit = document.elementFromPoint(
          rect.left + rect.width / 2,
          rect.top + rect.height / 2
        )
        return (
          rect.top >= top - 2 &&
          rect.bottom <= bottom + 2 &&
          rect.left >= left - 2 &&
          rect.right <= right + 2 &&
          !!hit &&
          element.contains(hit)
        )
      })
    )
    .toBe(true)
}

for (const modelCount of [0, 1, 6]) {
  test(`configuration controls remain reachable with ${modelCount} model requirements`, async ({
    page,
  }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.setViewportSize({ width: 1440, height: 1000 })
    const field = await openConfigEditor(page, modelCount)
    await expect(page.locator('.model-bindings__row')).toHaveCount(modelCount)
    await field.fill('9')
    const save = page.getByTestId('config-save')
    for (const size of [
      { width: 1440, height: 1000 },
      { width: 1280, height: 720 },
      { width: 800, height: 600 },
      { width: 640, height: 450 },
      { width: 1440, height: 1000 },
    ]) {
      await page.setViewportSize(size)
      await expect
        .poll(() =>
          page
            .locator('[data-yui-guide-id="plugin-main"]')
            .evaluate((element) => element.scrollWidth - element.clientWidth)
        )
        .toBeLessThanOrEqual(2)
      // Brought into view from below and from above (as moving on with Tab does), the field is clear
      // of what sticks to the top of the page and of the bar at its bottom.
      for (const from of ['start', 'end'] as const) {
        await page.locator('[data-page-scroll]').evaluate((main, end) => { main.scrollTop = end ? main.scrollHeight : 0 }, from === 'end')
        // The bar is at the bottom of the window wherever the page is scrolled.
        await expectReachable(save)
        await field.evaluate((element) => element.scrollIntoView({ block: 'nearest' }))
        await expectReachable(field)
        await expectReachable(save)
      }
      await expect(field).toHaveValue('9')
      if (modelCount > 0) {
        const selection = page.locator('.model-bindings__row .el-select').last()
        await selection.evaluate((element) => element.scrollIntoView({ block: 'center' }))
        await expectReachable(selection)
        await selection.click()
        await page.keyboard.press('Escape')
        // Escape only starts the leave transition. Resizing while it runs can
        // leave the teleported dropdown open over the next size's controls.
        await expect
          .poll(() =>
            page
              .locator('.el-select__popper')
              .evaluateAll((poppers) =>
                poppers.every((popper) => getComputedStyle(popper).display === 'none')
              )
          )
          .toBe(true)
      }
    }
  })
}

test('model requirements that arrive late leave the edits and the bar alone', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.addInitScript(() => window.localStorage.setItem('locale', 'zh-CN'))
  let release!: () => void
  const ready = new Promise<void>((resolve) => {
    release = resolve
  })
  await stubConfigEditor(page, 6, ready)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=config`)
  const field = page.locator(`input[aria-label="${NUMBER_FIELD}"]`)
  await expect(field).toBeVisible()
  await field.fill('9')
  // A plugin that declares no model has no model part, and none in the navigation.
  await expect(page.locator('.page-nav [data-nav="models"]')).toBeHidden()
  release()
  await expect(page.locator('.model-bindings__row')).toHaveCount(6)
  await expect(page.locator('.page-nav [data-nav="models"]')).toBeVisible()
  await expect(field).toHaveValue('9')
  await expect(field).toBeFocused()
  await expectReachable(page.getByTestId('config-save'))
})

test('the bar says what is not saved, then what waits for a reload, then goes', async ({ page }) => {
  let saved = false
  let state: 'matched' | 'pending' = 'matched'
  let reloads = 0
  await page.addInitScript(() => window.localStorage.setItem('locale', 'zh-CN'))
  await stubConfigEditor(page)
  await page.route('**/plugin/*/config/profiles', (route) =>
    route.fulfill({
      json: {
        plugin_id: PLUGIN_ID, profiles_path: 'profiles', profiles_exists: true,
        config_profiles: { active: 'default', files: { default: { path: 'profiles/default.toml', resolved_path: null, exists: true } } },
      },
    })
  )
  await page.route('**/plugin/*/config/profiles/*', (route) => {
    if (route.request().method() === 'PUT') {
      saved = true
      state = 'pending'
    }
    return route.fulfill({
      json: {
        plugin_id: PLUGIN_ID,
        profile: { name: 'default', path: 'profiles/default.toml', resolved_path: null, exists: true },
        config: { search: { max_results: saved ? 9 : 8 } },
      },
    })
  })
  await page.route('**/plugin/*/config/application-state', (route) =>
    route.fulfill({ json: { plugin_id: PLUGIN_ID, config_state: state } })
  )
  await page.route(`**/plugin/${PLUGIN_ID}/reload`, (route) => {
    reloads += 1
    state = 'matched'
    return route.fulfill({ json: { success: true, plugin_id: PLUGIN_ID } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=config`)
  const field = page.locator(`input[aria-label="${NUMBER_FIELD}"]`)
  const bar = page.locator('.config-footer')
  await expect(field).toBeVisible()
  await expect(bar).toHaveCount(0)

  await field.fill('9')
  await expect(bar).toHaveAttribute('data-state', 'dirty')
  await page.getByTestId('config-undo').click()
  await expect(field).toHaveValue('8')
  await expect(bar).toHaveCount(0)

  await field.fill('9')
  await page.getByTestId('config-save').click()
  await expect(bar).toHaveAttribute('data-state', 'pending')
  await expect(bar).toContainText('已保存')
  await page.getByTestId('config-reload').click()
  await expect.poll(() => reloads).toBe(1)
  await expect(page.locator('.config-footer[data-state="pending"]')).toHaveCount(0)
  await expect(field).toHaveValue('9')
})
