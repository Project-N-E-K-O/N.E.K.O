import { expect, test, type Locator, type Page } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'

// Drives the real configuration editor against stubbed plugin APIs. The compact
// numeric field is covered here because its behaviour depends on the browser's
// treatment of the input element, which unit tests cannot reproduce.
const PLUGIN_ID = 'demo'
const NUMBER_FIELD = 'search.max_results'

async function stubConfigEditor(page: Page, modelCount = 0, bindingsReady = Promise.resolve()) {
  await stubCorePluginManagerApis(page)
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

test('the configuration view keeps every sidebar entry inside the narrow rail it asks for', async ({ page }) => {
  // Between 641 and 760px the configuration view narrows the sidebar to a rail on its own (the sidebar
  // itself collapses only at 640px): the entries and the developer center at its foot show icons only.
  await page.setViewportSize({ width: 700, height: 700 })
  await openConfigEditor(page)
  await expect(page.locator('.sidebar')).not.toHaveClass(/sidebar--collapsed/)
  await waitForResponsiveLayout(page)
  const rail = await page.evaluate(() => {
    const sidebar = document.querySelector('.app-sidebar')!.getBoundingClientRect()
    const middle = sidebar.left + sidebar.width / 2
    // Each icon sits in the middle of the rail, inside its own button (squeezed, it is pushed aside).
    const offCentre = [...document.querySelectorAll('.sidebar :is(.nav-item__icon, .nav-dev__icon)')].flatMap((icon) => {
      const box = icon.getBoundingClientRect()
      const own = icon.parentElement!.getBoundingClientRect()
      const ok = box.width > 0 && Math.abs(box.left + box.width / 2 - middle) <= 1
        && box.left >= own.left - 0.5 && box.right <= own.right + 0.5
      return ok ? [] : [`${icon.parentElement!.getAttribute('data-section')}: icon ${Math.round(box.left)}-${Math.round(box.right)} in ${Math.round(own.left)}-${Math.round(own.right)}`]
    })
    const shownLabels = [...document.querySelectorAll('.sidebar :is(.nav-item__label, .nav-dev__label)')]
      .filter((label) => label.getBoundingClientRect().width > 1).length
    return { width: Math.round(sidebar.width), offCentre, shownLabels }
  })
  expect(rail).toEqual({ width: 64, offCentre: [], shownLabels: 0 })
  // The names stay with the buttons for screen readers and on hover.
  await expect(page.locator('.sidebar .nav-dev')).toHaveAccessibleName('开发者中心')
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

test('switching to configuration does not animate the detail card layout', async ({ page }) => {
  await page.addInitScript(() => window.localStorage.setItem('locale', 'zh-CN'))
  await stubConfigEditor(page)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=info`)
  await expect(page.locator('[data-yui-guide-id="plugin-detail-card"]')).toBeVisible()

  type Sampling = Window & { flexAnimated?: boolean; stopSampling?: boolean; sampled?: boolean }
  // Sample until told to stop rather than for a fixed time: the click below may first wait
  // for actionability, and a sampler that ended before the switch would pass vacuously.
  await page.evaluate(() => {
    const state = window as Sampling
    state.flexAnimated = false
    state.stopSampling = false
    state.sampled = false
    const sample = () => {
      const card = document.querySelector('[data-yui-guide-id="plugin-detail-card"]')
      if (
        card?.getAnimations().some((animation) => {
          const effect = animation.effect
          return (
            effect instanceof KeyframeEffect &&
            effect.getKeyframes().some((frame) => 'flexGrow' in frame)
          )
        })
      ) {
        state.flexAnimated = true
      }
      if (state.stopSampling) state.sampled = true
      else requestAnimationFrame(sample)
    }
    requestAnimationFrame(sample)
  })
  await page.getByRole('tab', { name: '配置' }).click()
  await expect(page.locator('.plugin-config-editor')).toBeVisible()
  await page.waitForTimeout(650)
  await page.evaluate(() => {
    ;(window as Sampling).stopSampling = true
  })
  await page.waitForFunction(() => (window as Sampling).sampled === true)
  expect(await page.evaluate(() => (window as Sampling).flexAnimated)).toBe(false)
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
  await page.getByRole('button', { name: '保存方案', exact: true }).click()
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

// Wait for responsive sidebar transitions (e.g. crossing the 640px/760px
// breakpoints) and the subsequent ResizeObserver + rAF layout measurement.
// Crossing 640px toggles `.app-sidebar--collapsed` asynchronously via
// matchMedia + Vue before the CSS width transition starts, so waiting for
// frames before checking getAnimations() ensures a newly triggered transition
// is never missed.
async function waitForResponsiveLayout(page: Page) {
  await page.evaluate(async () => {
    const nextFrame = () =>
      new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
    const sidebar = document.querySelector<HTMLElement>('.app-sidebar')
    const finiteAnimations = () =>
      (sidebar?.getAnimations() ?? []).filter(
        (animation) => animation.effect?.getComputedTiming().iterations !== Infinity
      )
    let previousWidth = sidebar?.getBoundingClientRect().width ?? -1
    for (let pass = 0; pass < 10; pass++) {
      await nextFrame()
      await nextFrame()
      const animations = finiteAnimations()
      if (animations.length) {
        await Promise.allSettled(animations.map((animation) => animation.finished))
        previousWidth = sidebar?.getBoundingClientRect().width ?? -1
        continue
      }
      const width = sidebar?.getBoundingClientRect().width ?? -1
      if (pass >= 1 && Math.abs(width - previousWidth) < 0.5) {
        break
      }
      previousWidth = width
    }
    await nextFrame()
    await nextFrame()
  })
}

for (const modelCount of [0, 1, 6]) {
  test(`configuration controls remain reachable with ${modelCount} model requirements`, async ({
    page,
  }) => {
    await page.setViewportSize({ width: 1440, height: 1000 })
    const field = await openConfigEditor(page, modelCount)
    await expect(page.locator('.model-bindings__row')).toHaveCount(modelCount)
    await field.fill('9')
    const editor = page.locator('.plugin-config-editor')
    const save = page.getByRole('button', { name: '保存方案', exact: true })
    for (const size of [
      { width: 1440, height: 1000 },
      { width: 1280, height: 720 },
      { width: 800, height: 600 },
      { width: 640, height: 450 },
      { width: 1440, height: 1000 },
    ]) {
      await page.setViewportSize(size)
      await waitForResponsiveLayout(page)
      await field.evaluate((element) => (element as HTMLElement).focus({ preventScroll: true }))
      await expectReachable(field)
      await expect
        .poll(() =>
          page
            .locator('[data-yui-guide-id="plugin-main"]')
            .evaluate((element) => element.scrollWidth - element.clientWidth)
        )
        .toBeLessThanOrEqual(2)
      if (await editor.evaluate((element) => element.classList.contains('page-scroll'))) {
        await save.scrollIntoViewIfNeeded()
      }
      await expectReachable(save)
      await expect(field).toHaveValue('9')
      if (modelCount > 0) {
        const selection = page.locator('.model-bindings__selection .el-select').last()
        await selection.scrollIntoViewIfNeeded()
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

test('remeasures when model requirements arrive and disappear after layout', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 720 })
  await page.addInitScript(() => window.localStorage.setItem('locale', 'zh-CN'))
  let release!: () => void
  const ready = new Promise<void>((resolve) => {
    release = resolve
  })
  await stubConfigEditor(page, 6, ready)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=config`)
  const editor = page.locator('.plugin-config-editor')
  const field = page.locator(`input[aria-label="${NUMBER_FIELD}"]`)
  await expect(field).toBeVisible()
  await expect(editor).not.toHaveClass(/page-scroll/)
  release()
  await expect(page.locator('.model-bindings__row')).toHaveCount(6)
  await expect(editor).toHaveClass(/page-scroll/)
  await field.evaluate((element) => (element as HTMLElement).focus({ preventScroll: true }))
  await expectReachable(field)
  await field.fill('9')
  await page.route('**/api/model-config/plugins/*/bindings', (route) =>
    route.fulfill({
      json: { plugin_id: PLUGIN_ID, requirements: {}, bindings: {}, ready: true },
    })
  )
  await page.locator('.model-bindings__actions button').click()
  await expect(page.locator('.model-bindings')).toHaveCount(0)
  await expect(editor).not.toHaveClass(/page-scroll/)
  await expect(field).toHaveValue('9')
  await expectReachable(page.getByRole('button', { name: '保存方案', exact: true }))
})

test('keeps the scrolled save footer reachable while a responsive sidebar transition settles', async ({
  page,
}) => {
  await page.setViewportSize({ width: 800, height: 600 })
  const field = await openConfigEditor(page, 0)
  await field.fill('9')
  const editor = page.locator('.plugin-config-editor')
  const save = page.getByRole('button', { name: '保存方案', exact: true })

  // Cross the 760px sidebar-collapse breakpoint and immediately scroll to Save
  // while the sidebar width transition is still running and the field stays focused.
  await page.setViewportSize({ width: 640, height: 450 })
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
      )
  )
  await expect(editor).toHaveClass(/page-scroll/)
  await field.evaluate((element) => (element as HTMLElement).focus({ preventScroll: true }))
  await save.scrollIntoViewIfNeeded()
  await expectReachable(save)

  // Once the sidebar width transition finishes and fires ResizeObserver, the layout
  // must not yank scroll back up to the off-screen focused field.
  await waitForResponsiveLayout(page)
  await expectReachable(save)
})
