import { expect, test, type Page } from '@playwright/test'

// Where playwright.boot.config.ts serves the built app (NEKO_E2E_PORT: another port, where two runs share a machine).
export const PREVIEW_ORIGIN = new URL(`http://127.0.0.1:${Number(process.env.NEKO_E2E_PORT) || 4173}`).origin

// The plugin list's API (GET /plugins?…). Matched on the path: a URL glob ending in "plugins?*"
// would also answer the page /ui/plugins?tab=… itself with JSON.
export const PLUGIN_LIST_API = (url: URL) => url.pathname === '/plugins'

export const ADAPTER_ID = 'adapter#appearance'
export const ADAPTER_NAME = 'Boundary adapter'
export const adapter = {
  id: ADAPTER_ID,
  name: ADAPTER_NAME,
  description: '',
  version: '1.0.0',
  type: 'adapter',
  status: 'stopped',
  runtime_enabled: true,
  runtime_auto_start: false,
  entries: [],
  list_actions: [],
}

export async function isolateAppearanceApis(page: Page) {
  const unexpectedRequests: string[] = []
  // Only the built application may reach the preview server. An unanticipated
  // API or external request must never fall through to Vite's backend proxy.
  await page.route('**/*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const staticResource = ['document', 'script', 'stylesheet', 'image', 'font'].includes(
      request.resourceType()
    )
    if (url.origin === PREVIEW_ORIGIN && url.pathname.startsWith('/ui/') && staticResource) {
      await route.continue()
      return
    }
    unexpectedRequests.push(`${request.method()} ${url.pathname}`)
    await route.abort('blockedbyclient')
  })
  await page.routeWebSocket('**/*', () => {})
  await stubCorePluginManagerApis(page)
  await page.route(PLUGIN_LIST_API, (route) =>
    route.fulfill({ json: { plugins: [adapter], message: '' } })
  )
  await page.route('**/plugin/status', (route) =>
    route.fulfill({ json: { plugins: { [ADAPTER_ID]: 'stopped' } } })
  )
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
    route.fulfill({ json: { bridge_token: 'appearance-test-token' } })
  )
  await page.route('**/market/oauth/status', (route) =>
    route.fulfill({ json: { authenticated: false, auth_state: 'disconnected' } })
  )
  await page.route('**/market/feedback?*', route =>
    route.fulfill({ status: 409, json: { detail: { code: 'market_auth_required' } } })
  )
  await page.route('**/market/installed*', (route) => route.fulfill({ json: { items: [] } }))
  await page.route('**/plugin-cli/plugins', (route) =>
    route.fulfill({ json: { plugins: [], plugin_refs: [], count: 0 } })
  )
  await page.route('**/plugin-cli/packages', (route) =>
    route.fulfill({ json: { packages: [], count: 0, target_dir: '' } })
  )
  await page.route('**/plugins/adapter%23appearance?*', (route) => route.fulfill({ json: adapter }))
  await page.route('**/plugin/adapter%23appearance/surfaces*', (route) =>
    route.fulfill({ json: { surfaces: [], warnings: [] } })
  )
  await page.route('**/plugin/adapter%23appearance/ui-info', (route) =>
    route.fulfill({ json: { has_ui: false, ui_path: null, static_dir: null, static_files: [] } })
  )
  await page.route('**/plugin/adapter%23appearance/ui/?*', (route) =>
    route.fulfill({ status: 404, contentType: 'text/html', body: 'No custom UI in this fixture' })
  )
  await page.route("**/console/platform-adapters", route => route.fulfill({ json: { adapters: [] } }))
  return unexpectedRequests
}

// The only writer of the stored locale: init scripts run in no guaranteed
// order, so a test needing another locale overrides this option instead.
export const appearanceTest = test.extend<{ appLocale: string; isolateNetwork: void }>({
  appLocale: ['en-US', { option: true }],
  isolateNetwork: [
    async ({ page, appLocale }, use) => {
      const requests = await isolateAppearanceApis(page)
      await page.addInitScript(locale => {
        window.localStorage.setItem('locale', locale)
        window.localStorage.setItem('neko-dark-mode', 'false')
      }, appLocale)
      await use()
      expect(requests, 'all HTTP requests must use explicit fixtures').toEqual([])
    },
    { auto: true },
  ],
})

// Exercise the production card/grid with short-only and mixed-content rows.
export async function installCardLayoutFixture(page: Page, count = 8) {
  const plugins = Array.from({ length: count }, (_, index) => ({
    id: `layout_${index}`,
    name: index < 4 ? ['猫娘小游戏', 'NEKO Live', 'RVC歌声合成', '微信集成'][index]! :
      'A deliberately long plugin name that must remain readable / 长名称插件',
    description: index % 2 ? 'A short description.' :
      '通过 OpenClaw API 连接微信个人号，支持扫码登录、消息监听和发送。A longer description for mixed content.',
    version: index === 5 ? '2026.10.21-preview-with-a-long-version-identifier' : '1.0.0',
    type: 'plugin',
    status: index % 2 ? 'stopped' : 'running',
    runtime_enabled: true,
    runtime_auto_start: index % 2 === 0,
    entry_count: index,
    entries: [],
    install_source: index === 1 ? {
      source: 'market',
      source_detail: { plugin_market_id: '42', version: '1.0.0', channel: 'stable' },
    } : index === 4 ? {
      source: 'imported',
      source_detail: { package_filename: 'a-long-imported-plugin-bundle.npkg', package_sha256: 'c'.repeat(64) },
    } : { source: 'builtin' },
    list_actions: index % 2 ? [] : [{ id: 'open_ui', kind: 'ui', requires_running: true }],
  }))
  await page.route(PLUGIN_LIST_API, route => route.fulfill({ json: { plugins, message: '' } }))
  await page.route('**/market/catalog/api/v1/plugins/latest-versions?*', route =>
    route.fulfill({ json: { items: [{ plugin_id: '42', version: '2.0.0' }] } })
  )
  await page.route('**/plugin/status', route => route.fulfill({ json: {
    plugins: Object.fromEntries(plugins.map(plugin => [plugin.id, {
      plugin_id: plugin.id,
      source: 'main_process_synthetic',
      status: { status: plugin.status },
    }])),
  } }))
}

/** One page of the market's catalog, in the shape the market sends (zones, downloads, a latest version). */
export const MARKET_CATALOG = [
  [101, 'quick_translate', 'Quick translate', 'Translates what you select', 'tool', ['translate'], 12840, true],
  [102, 'tea_timer', 'Tea timer', 'Tells you when the tea is ready', 'function', ['timer'], 2210, false],
  [103, 'board_games', 'Board games', 'Plays board games with you', 'game', ['games'], 8800, true],
  [104, 'bedtime_story', 'Bedtime story', 'Tells a short story every night', 'companion', [], 4410, false],
  [105, 'radio_cat', 'Cat radio', 'Plays songs she picks and talks about them', 'entertainment', ['music'], 3300, false],
  [106, 'ledger', 'Ledger', 'Keeps your accounts in one sentence', 'tool', [], 0, false],
] as const

export function marketCatalogItem([id, slug, name, description, zone, tags, downloads, featured]: (typeof MARKET_CATALOG)[number]) {
  return {
    id, slug, name, description, short_description: description, author_name: 'Example author',
    latest_version: {
      id: id * 10, version: '1.0.0', channel: 'stable', package_url: `https://market.example.test/p/${slug}.zip`,
      package_sha256: 'a'.repeat(64), payload_hash: null, created_at: '2026-12-01T00:00:00Z',
    },
    repo_url: `https://github.example.test/neko/${slug}`, zone_slug: zone, tags: [...tags], download_count: downloads,
    likes: 0, rating_average: 4.5, rating_count: 3, is_featured: featured,
    created_at: '2026-10-01T00:00:00Z', updated_at: '2026-12-01T00:00:00Z',
  }
}

/** The market's catalog for the Market tab (with `count` plugins: repeated rows get new ids). */
export async function installMarketCatalogFixture(page: Page, count: number = MARKET_CATALOG.length) {
  const items = Array.from({ length: count }, (_, index) => {
    const row = MARKET_CATALOG[index % MARKET_CATALOG.length]!
    const item = marketCatalogItem(row)
    return index < MARKET_CATALOG.length ? item : { ...item, id: 1000 + index, slug: `${item.slug}_${index}`, name: `${item.name} ${index}` }
  })
  await page.route('**/market/catalog/api/v1/plugins?*', route =>
    route.fulfill({ json: { items, total: items.length, page: 1, page_size: 100, total_pages: 1 } })
  )
  return items
}

export function collectVueResolutionWarnings(page: Page) {
  const warnings: string[] = []
  page.on('console', (message) => {
    if (/Failed to resolve (component|directive)/.test(message.text())) {
      warnings.push(message.text())
    }
  })
  return warnings
}

export async function stubCorePluginManagerApis(page: Page) {
  await page.route('**/plugin-consent/notices*', (route) => route.fulfill({ json: [] }))
  // No plugin was ever refused as a whole, and none has a permission waiting for an answer.
  await page.route('**/plugin-consent/plugins/*', (route) =>
    route.fulfill({ json: { plugin_id: new URL(route.request().url()).pathname.split('/').pop(), decision: null, state: 'clear' } })
  )
  await page.route('**/plugin-permissions/pending', (route) =>
    route.fulfill({ json: { to_confirm: [], upgraded: [], inferred_high: [], inferred: [], first_use: [], incomplete: [] } })
  )
  await page.route('**/security/csrf-token', (route) =>
    route.fulfill({ json: { csrf_token: 'e2e-csrf-token' } })
  )
  await page.route('**/health', (route) => route.fulfill({ json: { status: 'ok' } }))
  // What the home page reads of the task agents: all of it switched off, nobody at work.
  await page.route('**/console/switches', (route) =>
    route.fulfill({
      json: {
        success: true,
        switches: { enabled: false, flags: {}, gate: { ready: true }, capabilities: {}, model_images: { sees: true } },
      },
    })
  )
  // Asked for once NekoPower is on: every disk has room.
  await page.route('**/console/storage/space', (route) =>
    route.fulfill({ json: { success: true, level: 'ok', low_bytes: 5 * 1024 ** 3, block_bytes: 3 * 1024 ** 3, disks: [] } })
  )
  await page.route('**/console/board*', (route) =>
    route.fulfill({ json: { success: true, revision: 'e2e', projects: [], loose: [] } })
  )
  await page.route('**/console/colony/layout*', (route) =>
    route.fulfill({ json: { success: true, positions: {} } })
  )
  // What happened among them: nothing yet.
  await page.route('**/console/timeline*', (route) =>
    route.fulfill({ json: { success: true, entries: [], next: 'e0.m0', more: false, latest: 'e0.m0' } })
  )
  await page.route('**/console/timeline/start', (route) =>
    route.fulfill({ json: { success: true, after: '', latest: 'e0.m0' } })
  )
  await page.route(PLUGIN_LIST_API, (route) => route.fulfill({ json: { plugins: [], message: '' } }))
  await page.route('**/plugin/status', (route) => route.fulfill({ json: { plugins: {} } }))
  await page.route('**/server/info', (route) =>
    route.fulfill({
      json: { sdk_version: 'test', plugins_count: 0, time: '2026-08-21T00:00:00Z' },
    })
  )
  await page.route('**/plugin/metrics', (route) =>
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
  await page.route('**/plugin/runtime/advisories*', (route) =>
    route.fulfill({
      json: {
        advisories: [],
        summary: {
          total: 0,
          active: 0,
          dismissed: 0,
          user_active: 0,
          developer_active: 0,
          estimated_savings_mb: 0,
        },
      },
    })
  )
}

/**
 * What a plugin's own page reads besides the plugin and its pages: one setting, no permissions, no
 * models. The page reads all of it at once, so a test about one part answers for the others too.
 */
export async function stubPluginPageApis(page: Page, id: string, config: Record<string, unknown> = { greeting: 'hello' }) {
  const answers: Record<string, unknown> = {
    [`/plugin/${id}/config`]: { plugin_id: id, config: { plugin: { id }, ...config }, last_modified: '2026-01-01T00:00:00Z' },
    [`/plugin/${id}/config/base/effective`]: { plugin_id: id, config: { plugin: { id }, ...config } },
    [`/plugin/${id}/config/profiles`]: { plugin_id: id, profiles_path: 'profiles', profiles_exists: false, config_profiles: null },
    [`/plugin/${id}/config/application-state`]: { plugin_id: id, config_state: 'matched' },
    [`/plugin-permissions/plugins/${id}/panel`]: {
      plugin_id: id, version: '1.0.0', source: { channel: 'local', fingerprint8: null, confirmed: true }, grants_reset: null,
      checks_disabled: false, manifest: 'read',
      analysis: { status: 'completed', analyzer_version: '1', analyzed_at: '2026-01-01T00:00:00Z', declarations: 'declared' },
      counts: { total: 0, granted: 0, denied: 0, undecided: 0, undeclared_found: 0 }, rows: [], tiers: [],
      blind_spots: { files: [], counted: 0, not_analyzed_files: 0 },
      developer: { findings: {}, blind_spots: [], not_analyzed: [], manifest_permissions: null },
    },
    [`/api/model-config/plugins/${id}/bindings`]: { plugin_id: id, requirements: {}, bindings: {}, ready: true },
    '/api/model-config/slots': { schema_version: 1, slots: [] },
    [`/plugin/metrics/${id}`]: { plugin_id: id, history: [] },
  }
  await page.route((url) => url.pathname in answers, (route) =>
    route.fulfill({ json: answers[new URL(route.request().url()).pathname] }),
  )
}

export type ContrastCheckOptions = {
  /**
   * Selectors explicitly permitted to use the documented 晴窗 (light) white-on-`--nk-lit`
   * exception (00-design-language §5.2, threshold 1.8 instead of `minimum`).
   * Defaults to empty so non-lit controls always enforce `minimum`.
   */
  allowDayLitWhiteSelectors?: readonly string[]
}

// Resolves the rendered text and background colours (including color-mix,
// linear-gradient stops, translucent ancestors, and CSS group opacity) in the browser,
// so default Element Plus styles cannot silently override intended contrast. For linear
// gradients we sample start, midpoint, and end stops and take the worst-case
// ratio (strictly anti-false-green).
export function contrastFailures(
  page: Page,
  selectors: string[],
  minimum = 4.5,
  options: ContrastCheckOptions = {},
) {
  const allowDayLitWhiteSelectors = [...(options.allowDayLitWhiteSelectors ?? [])]
  return page.evaluate(
    ({ selectors, minimum, allowDayLitWhiteSelectors }) => {
      const context = document.createElement('canvas').getContext('2d', {
        willReadFrequently: true,
      })!
      context.fillStyle = 'rgba(0, 0, 0, 0)'
      const rgba = (value: string) => {
        context.clearRect(0, 0, 1, 1)
        context.save()
        context.fillStyle = value
        context.fillRect(0, 0, 1, 1)
        context.restore()
        return Array.from(context.getImageData(0, 0, 1, 1).data)
      }
      const luminance = (rgb: number[]) =>
        rgb
          .slice(0, 3)
          .map((value) => {
            const v = value / 255
            return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4
          })
          .reduce((sum, value, index) => sum + value * [0.2126, 0.7152, 0.0722][index]!, 0)
      // Unpremultiplied Porter-Duff source-over where alpha is in [0, 1].
      const overRgba = (top: number[], bottom: number[]): number[] => {
        const ta = top[3]!
        const ba = bottom[3]!
        const outA = ta + ba * (1 - ta)
        if (outA <= 0) return [0, 0, 0, 0]
        return [
          (top[0]! * ta + bottom[0]! * ba * (1 - ta)) / outA,
          (top[1]! * ta + bottom[1]! * ba * (1 - ta)) / outA,
          (top[2]! * ta + bottom[2]! * ba * (1 - ta)) / outA,
          outA,
        ]
      }
      const extractLinearGradientBody = (bgImage: string): string | null => {
        const start = bgImage.indexOf('linear-gradient(')
        if (start < 0) return null
        let depth = 0
        for (let i = start + 'linear-gradient('.length; i < bgImage.length; i++) {
          if (bgImage[i] === '(') depth++
          else if (bgImage[i] === ')') {
            if (depth === 0) return bgImage.slice(start + 'linear-gradient('.length, i)
            depth--
          }
        }
        return null
      }
      const extractGradientStops = (bgImage: string): number[][] => {
        const body = extractLinearGradientBody(bgImage)
        if (!body) return []
        const rawColors =
          body.match(
            /(?:rgba?|hsla?|oklab|oklch|lab|lch|color)\([^)]*\)|#[0-9a-fA-F]{3,8}\b|\btransparent\b/gi
          ) || []
        // Keep transparent (alpha === 0) stops so gradients like linear-gradient(black, transparent)
        // never falsely evaluate as allOpaque and always composite over underlying backdrops.
        const parsed = rawColors.map((raw) => rgba(raw))
        if (!parsed.length) return []
        if (parsed.length === 1) return parsed
        // Sample start stop, midpoint(s), and end stop so worst-case contrast is checked.
        const samples: number[][] = [parsed[0]!]
        for (let i = 0; i < parsed.length - 1; i++) {
          const a = parsed[i]!
          const b = parsed[i + 1]!
          samples.push(a.map((v, idx) => Math.round((v + b[idx]!) / 2)))
          samples.push(b)
        }
        return samples
      }
      const nearColor = (a: number[], b: number[], tol = 10) =>
        Math.abs(a[0]! - b[0]!) <= tol &&
        Math.abs(a[1]! - b[1]!) <= tol &&
        Math.abs(a[2]! - b[2]!) <= tol
      const isDayLitGradient = (bgImage: string): boolean => {
        const stops = extractGradientStops(bgImage)
        if (stops.length < 2) return false
        const hasSkyBlue = stops.some((c) => nearColor(c, [64, 197, 241]))
        const hasSakuraPink = stops.some((c) => nearColor(c, [217, 182, 216]))
        return hasSkyBlue && hasSakuraPink
      }
      const collectChain = (element: Element): Element[] => {
        const chain: Element[] = []
        let cur: Element | null = element
        while (cur) {
          chain.push(cur)
          if (cur.classList.contains('plugin-card__content')) {
            const surface = cur.parentElement?.querySelector(':scope > .plugin-card__surface')
            if (surface) chain.push(surface)
          }
          cur = cur.parentElement
        }
        return chain
      }
      const dedupePairs = (
        pairs: Array<{ fg: number[]; bg: number[]; onDayLit: boolean }>,
      ) => {
        const seen = new Set<string>()
        const out: Array<{ fg: number[]; bg: number[]; onDayLit: boolean }> = []
        for (const p of pairs) {
          const key = `${p.onDayLit ? 1 : 0}|${p.fg.map((v, i) => (i === 3 ? Math.round(v * 1000) : Math.round(v))).join(',')}|${p.bg.map((v, i) => (i === 3 ? Math.round(v * 1000) : Math.round(v))).join(',')}`
          if (!seen.has(key)) {
            seen.add(key)
            out.push(p)
          }
        }
        return out
      }

      const isLightTheme = document.documentElement.getAttribute('data-theme') !== 'dark'
      const allowDayLitSet = new Set(allowDayLitWhiteSelectors)
      return selectors.flatMap((selector) => {
        const element = document.querySelector(selector)
        if (!element) return [{ selector, foreground: '', background: [], ratio: 0 }]
        const foreground = getComputedStyle(element).color
        const fgRgba = rgba(foreground)
        const chain = collectChain(element)

        // Composite text and background pixels bottom-up through each CSS stacking group
        // so container opacity (< 1) flattens BOTH the container's own background and its
        // child text onto the backdrop outside the container (physically exact Porter-Duff).
        let effOpacity = 1
        let pairs: Array<{ fg: number[]; bg: number[]; onDayLit: boolean }> = [
          {
            fg: [fgRgba[0]!, fgRgba[1]!, fgRgba[2]!, fgRgba[3]! / 255],
            bg: [0, 0, 0, 0],
            onDayLit: false,
          },
        ]

        for (const node of chain) {
          const cs = getComputedStyle(node)
          const rawOp = Number.parseFloat(cs.opacity)
          const nodeOp = Number.isFinite(rawOp) ? Math.max(0, Math.min(1, rawOp)) : 1
          effOpacity *= nodeOp

          const c = rgba(cs.backgroundColor)
          const bgColor = [c[0]!, c[1]!, c[2]!, c[3]! / 255]
          const stops = extractGradientStops(cs.backgroundImage)
          const nodeDayLit = stops.length > 0 && isDayLitGradient(cs.backgroundImage)
          const layers =
            stops.length > 0
              ? stops.map((s) => overRgba([s[0]!, s[1]!, s[2]!, s[3]! / 255], bgColor))
              : [bgColor]

          const nextPairs: Array<{ fg: number[]; bg: number[]; onDayLit: boolean }> = []
          for (const pair of pairs) {
            if (pair.fg[3]! >= 0.9999 && pair.bg[3]! >= 0.9999 && nodeOp >= 0.9999) {
              nextPairs.push(pair)
              continue
            }
            const activeLayers =
              pair.fg[3]! >= 0.9999 && pair.bg[3]! >= 0.9999 ? [[0, 0, 0, 0]] : layers
            for (const layer of activeLayers) {
              const fgOver = overRgba(pair.fg, layer)
              const bgOver = overRgba(pair.bg, layer)
              fgOver[3] = fgOver[3]! * nodeOp
              bgOver[3] = bgOver[3]! * nodeOp
              nextPairs.push({
                fg: fgOver,
                bg: bgOver,
                onDayLit: pair.onDayLit || (pair.bg[3]! < 0.9999 && nodeDayLit),
              })
            }
          }
          pairs = nextPairs.length > 12 ? dedupePairs(nextPairs) : nextPairs
        }

        const rootBackdrop = [0, 0, 0, 1]
        let worstRatio = Infinity
        let worstBg: number[] = [0, 0, 0]
        let worstOnDayLit = false
        for (const pair of pairs) {
          const renderedFg = overRgba(pair.fg, rootBackdrop).slice(0, 3)
          const renderedBg = overRgba(pair.bg, rootBackdrop).slice(0, 3)
          const fgLum = luminance(renderedFg)
          const bl = luminance(renderedBg)
          const ratio = (Math.max(fgLum, bl) + 0.05) / (Math.min(fgLum, bl) + 0.05)
          if (ratio < worstRatio) {
            worstRatio = ratio
            worstBg = renderedBg
            worstOnDayLit = pair.onDayLit
          }
        }
        const fgTotalAlpha = (fgRgba[3]! / 255) * effOpacity
        const isDocumentedDayLitWhite =
          allowDayLitSet.has(selector) &&
          isLightTheme &&
          worstOnDayLit &&
          fgTotalAlpha >= 0.98 &&
          nearColor(fgRgba, [255, 255, 255], 4)
        const threshold = isDocumentedDayLitWhite ? Math.min(minimum, 1.8) : minimum
        return worstRatio < threshold
          ? [{ selector, foreground, background: worstBg, ratio: worstRatio }]
          : []
      })
    },
    { selectors, minimum, allowDayLitWhiteSelectors }
  )
}
