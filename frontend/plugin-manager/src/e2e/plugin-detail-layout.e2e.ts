import { chromium, devices, expect, test, type Page, type Route } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis, stubPluginPageApis } from './plugin-manager-test-helpers'

/**
 * 插件自己的两页的几何回归：详情页（一条栏，下面是插件自己的面板或者一张纸的详情）和
 * 开发者中心的插件诊断页（日志占满窗口，别的页签由外层滚动）。
 *
 * 为什么必须有这条：这些东西坏了**不会报错**，只会静默变形 ——
 *   * 面板没有贴边铺满，或者伸出窗口被裁掉；
 *   * 换一边的时候栏跟着动了，或者插件自己的页面被重新加载；
 *   * 点了导航，那一节的标题压在栏下面。
 * 只有真实布局引擎量得出来，jsdom / happy-dom 没有布局。
 */

const PLUGIN_ID = 'layout_demo'
/** 详情页的两边 */
const PANEL = '[data-surface-slot="panel"]'
const DETAIL = '[data-page-scroll]'

/** 入口点比一屏长：用来证明长内容由外层滚动、没有被裁 */
const MANY_ENTRIES = Array.from({ length: 40 }, (_, index) => ({
  id: `entry_${index}`,
  name: `entry_${index}`,
  description: `第 ${index} 个入口点，用来把这一页撑得比一屏长。`,
}))

// 两个 panel + 两个 guide：每一节里都有选哪一个的页签
const SURFACES = [
  { id: 'panel_main', kind: 'panel', mode: 'static', title: 'Panel', url: '/stub-panel.html', available: true },
  { id: 'panel_extra', kind: 'panel', mode: 'static', title: 'Panel 2', url: '/stub-panel.html', available: true },
  { id: 'guide_main', kind: 'guide', mode: 'static', title: 'Guide', url: '/stub-guide.html', available: true },
  { id: 'guide_extra', kind: 'guide', mode: 'static', title: 'Guide 2', url: '/stub-guide.html', available: true },
]

const LOGS = Array.from({ length: 200 }, (_, index) => ({
  timestamp: `2026-01-01T00:00:${String(index % 60).padStart(2, '0')}`,
  level: 'INFO',
  message: `日志第 ${index} 行，用来让内层滚动条有内容可滚。`,
}))

async function stubLayoutPluginApis(page: Page, logs: typeof LOGS = LOGS, embeddedHeight = 0, name = '布局样本') {
  await stubCorePluginManagerApis(page)
  await stubPluginPageApis(page, PLUGIN_ID)
  // 后注册的 route 先生效：覆盖 helpers 里的空插件列表
  await page.route('**/plugins?*', (route) =>
    route.fulfill({
      json: {
        plugins: [
          {
            id: PLUGIN_ID,
            name,
            description: '用于布局回归的样本插件。',
            version: '1.0.0',
            type: 'plugin',
            status: 'running',
            entries: MANY_ENTRIES,
          },
        ],
        message: '',
      },
    }),
  )
  await page.route('**/plugin/status*', (route) =>
    route.fulfill({ json: { plugins: { [PLUGIN_ID]: 'running' } } }),
  )
  await page.route(`**/plugin/${PLUGIN_ID}/surfaces*`, (route) =>
    route.fulfill({ json: { surfaces: SURFACES, warnings: [] } }),
  )
  // 日志只从这条流来，没有别的接口
  await page.routeWebSocket((url) => url.pathname === `/ws/logs/${PLUGIN_ID}`, (socket) => {
    socket.send(JSON.stringify({ type: 'initial', logs, total_lines: logs.length, log_file: 'layout_demo.log' }))
  })
  await page.route('**/stub-panel.html', (route) =>
    route.fulfill({
      contentType: 'text/html',
      body: `<!doctype html><html><body style="margin:0"><div style="height:${embeddedHeight}px">panel</div><script>window.panelToken = Math.random()</script></body></html>`,
    }),
  )
  await page.route('**/stub-guide.html', (route) =>
    route.fulfill({ contentType: 'text/html', body: `<!doctype html><html><body style="margin:0"><div style="height:${embeddedHeight}px">guide</div></body></html>` }),
  )
}

type OpenOptions = { width?: number; embeddedHeight?: number; query?: string; name?: string }

async function openPage(page: Page, viewportHeight: number, query: string, ready: string, { width = 1280, embeddedHeight = 0, name }: OpenOptions) {
  await page.setViewportSize({ width, height: viewportHeight })
  await stubLayoutPluginApis(page, LOGS, embeddedHeight, name)
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}${query}`, { waitUntil: 'load' })
  await page.waitForSelector(ready, { timeout: 15_000 })
  await page.evaluate(() => document.getElementById('plugin-manager-boot-shell')?.remove())
}
/** 插件详情页，停在面板那一边（这个插件在运行，所以默认就是） */
const openPanel = (page: Page, viewportHeight: number, options: OpenOptions = {}) =>
  openPage(page, viewportHeight, options.query ?? '', `${PANEL} iframe:visible`, options)
/** 停在详情那一边，教程已经在纸上 */
const openDetail = (page: Page, viewportHeight: number, options: OpenOptions = {}) =>
  openPage(page, viewportHeight, options.query ?? '?tab=detail', '#guide iframe:visible', options)

/** 开发者中心的插件诊断页 */
async function openDiagnose(page: Page, viewportHeight: number, tab: string, logs: typeof LOGS = LOGS) {
  await page.setViewportSize({ width: 1000, height: viewportHeight })
  await stubLayoutPluginApis(page, logs)
  await page.goto(`${PREVIEW_ORIGIN}/ui/dev/plugin/${PLUGIN_ID}?tab=${tab}`, { waitUntil: 'load' })
  await page.waitForSelector(`.diagnose__section[data-section="${tab}"]`, { timeout: 15_000 })
  // 量之前日志要真的在屏幕上，不然量到的是空列表
  if (tab === 'logs') {
    await expect(page.locator('.log-viewer')).toContainText('layout_demo.log')
    await expect(page.locator('.log-item')).toHaveCount(logs.length)
  }
  await page.evaluate(() => document.getElementById('plugin-manager-boot-shell')?.remove())
}

// ── 面板：栏下面整块都是它 ───────────────────────────────────────────────────
for (const [width, height] of [[1280, 1340], [1280, 768], [2200, 1200], [860, 900], [480, 900], [900, 420]] as const) {
  test(`[${width}×${height}] 面板贴边铺满栏下面的全部，外层不滚`, async ({ page }) => {
    await openPanel(page, height, { width, embeddedHeight: 2400 })
    const m = await page.evaluate((panel) => {
      const box = (selector: string) => {
        const rect = document.querySelector(selector)!.getBoundingClientRect()
        return { left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom }
      }
      const main = document.querySelector('.app-main')!
      const iframe = [...document.querySelectorAll<HTMLElement>(`${panel} iframe`)].find((element) => element.offsetParent !== null)!.getBoundingClientRect()
      return {
        scrolls: [main.scrollHeight - main.clientHeight, main.scrollWidth - main.clientWidth],
        sidebar: box('.app-sidebar').right,
        bar: box('.plugin-bar'),
        tabs: box(`${panel} .section-tabs`),
        iframe: { left: iframe.left, right: iframe.right, top: iframe.top, bottom: iframe.bottom },
      }
    }, PANEL)
    expect(m.scrolls).toEqual([0, 0])
    const near = (a: number, b: number, what: string) => expect(Math.abs(a - b), what).toBeLessThanOrEqual(1)
    near(m.iframe.left, m.sidebar, '左边没贴着侧栏')
    near(m.iframe.right, width, '右边没贴着窗口')
    near(m.iframe.bottom, height, '下面没到窗口底')
    // 这个插件有两块面板：中间只隔着选哪一块的页签
    near(m.tabs.top, m.bar.bottom, '栏下面空了一块')
    near(m.iframe.top, m.tabs.bottom, '页签下面空了一块')
    expect(m.bar.right).toBeLessThanOrEqual(width)
  })
}

test('换一边：栏一动不动，两边叠着换，插件自己的页面不重载，详情滚到哪还在哪', async ({ page }) => {
  // 名字长到要截断：栏上少一样、多一样，名字都会跟着变宽变窄，切换就挪了
  await openPanel(page, 768, { name: '名字特别长、栏里怎么都放不下、只好截断的那一种插件' })
  const token = () => page.locator(`${PANEL} iframe`).first().contentFrame().locator('body').evaluate(() => (window as Window & { panelToken?: number }).panelToken)
  const before = await token()
  expect(before).toBeGreaterThan(0)
  // 每一帧记一次：栏里每样东西在哪，两边各有多亮
  type Swap = { bars: string[]; pairs: Array<[number, number]>; stop: boolean }
  const record = () => page.evaluate(([panel, detail]) => {
    const state = window as Window & { swap?: Swap }
    state.swap = { bars: [], pairs: [], stop: false }
    const lit = (selector: string) => {
      const element = document.querySelector<HTMLElement>(selector)
      return element && element.offsetParent !== null ? Number(getComputedStyle(element).opacity) : 0
    }
    const sample = () => {
      const bar = document.querySelector('.plugin-bar')!
      const places = [bar, ...bar.querySelectorAll('a, h1, .state-dot, [role="tablist"], [role="tab"], button, .el-switch')].filter((element) => !element.matches('.plugin-bar__enlarge')).map((element) => {
        const rect = element.getBoundingClientRect()
        return [rect.left, rect.top, rect.width, rect.height].map(Math.round).join(',')
      }).join(' ')
      if (state.swap!.bars.at(-1) !== places) state.swap!.bars.push(places)
      state.swap!.pairs.push([lit(panel!), lit(detail!)])
      if (!state.swap!.stop) requestAnimationFrame(sample)
    }
    requestAnimationFrame(sample)
  }, [PANEL, DETAIL])
  const recorded = () => page.evaluate(() => {
    const state = (window as Window & { swap?: Swap }).swap!
    state.stop = true
    return state
  })

  for (const round of [1, 2]) {
    await record()
    await page.locator('.plugin-bar [data-tab="detail"]').click()
    await expect(page).toHaveURL(/\?tab=detail$/)
    await expect(page.locator(PANEL)).toBeHidden()
    const there = await recorded()
    expect(there.bars, `第 ${round} 次换到详情，栏动了`).toHaveLength(1)
    // 详情没有可放大的
    await expect(page.getByTestId('focus-enter')).toBeHidden()
    expect(there.pairs.some(([a, b]) => a > 0 && b > 0), '两边没有叠着换').toBe(true)
    expect(Math.min(...there.pairs.map(([a, b]) => Math.max(a, b))), '中间空了一下').toBeGreaterThan(0.3)
    if (round === 1) await page.locator(DETAIL).evaluate((element) => { element.scrollTop = 300 })
    await expect.poll(() => page.locator(DETAIL).evaluate((element) => element.scrollTop), { message: '详情没停在原来滚到的地方' }).toBe(300)

    await record()
    await page.locator('.plugin-bar [data-tab="panel"]').click()
    await expect(page).toHaveURL(/\?tab=panel$/)
    await expect(page.locator(DETAIL)).toBeHidden()
    const back = await recorded()
    expect(back.bars, `第 ${round} 次换回面板，栏动了`).toHaveLength(1)
    await expect(page.getByTestId('focus-enter')).toBeVisible()
    expect(await token(), '插件自己的页面被重新加载了').toBe(before)
  }
  // 后退一步一步退回去
  await page.goBack()
  await expect(page.locator(DETAIL)).toBeVisible()
  await page.goBack()
  await expect(page.locator(PANEL)).toBeVisible()
  expect(await token()).toBe(before)
  // 刷新停在地址写的那一边
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}?tab=detail`)
  await page.reload()
  await expect(page.locator(DETAIL)).toBeVisible()
  await expect(page.locator(PANEL)).toHaveCount(0)
})

test('放大查看：面板占满窗口，回来还在原处，里面的页面一次都没重载', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await openPanel(page, 768)
  const iframe = page.locator(`${PANEL} iframe`).first()
  const token = () => iframe.contentFrame().locator('body').evaluate(() => (window as Window & { panelToken?: number }).panelToken)
  const before = { token: await token(), box: await iframe.boundingBox() }
  expect(before.token).toBeGreaterThan(0)

  await page.getByTestId('focus-enter').click()
  await expect(page.getByTestId('focus-bar')).toBeVisible()
  await expect(page.locator('.app-sidebar')).toBeHidden()
  await expect.poll(async () => (await page.locator(PANEL).boundingBox())!.width).toBe(1280)
  const focused = (await page.locator(PANEL).boundingBox())!
  const main = (await page.locator('.app-main').boundingBox())!
  expect(Math.abs(focused.y - main.y)).toBeLessThanOrEqual(1)
  expect(Math.abs(focused.y + focused.height - 768)).toBeLessThanOrEqual(1)

  // 盖在下面的东西用键盘也够不着：焦点只落在面板、退出按钮和标题栏上
  await page.getByTestId('focus-exit').focus()
  for (let press = 0; press < 12; press += 1) {
    await page.keyboard.press('Tab')
    const stray = await page.evaluate((panel) => {
      const at = document.activeElement
      return !!at?.closest('.plugin-bar, .plugin-detail__stage') && !at.closest(panel) ? at.outerHTML.slice(0, 120) : null
    }, PANEL)
    expect(stray).toBeNull()
  }

  await page.getByTestId('focus-exit').click()
  await expect(page.locator('.app-sidebar')).toBeVisible()
  await expect.poll(() => iframe.boundingBox()).toEqual(before.box)
  expect(await token(), '面板里的页面被重新加载了').toBe(before.token)
})

// ── 嵌在纸里的教程 ──────────────────────────────────────────────────────────
for (const height of [1340, 768, 560]) {
  test(`[h=${height}] 嵌在纸里的教程填满自己那块，窗口里还留着滚页面的地方`, async ({ page }) => {
    await openDetail(page, height)
    const m = await page.evaluate((detail) => {
      const scroller = document.querySelector<HTMLElement>(detail)!
      const slot = document.querySelector<HTMLElement>('#guide .surface-slot')!
      const frame = [...slot.querySelectorAll<HTMLElement>('.hosted-surface-frame')].find((element) => element.offsetParent !== null)!
      const box = (element: Element) => {
        const rect = element.getBoundingClientRect()
        return { top: rect.top, bottom: rect.bottom, left: rect.left, right: rect.right, height: rect.height }
      }
      return {
        sideways: scroller.scrollWidth - scroller.clientWidth,
        window: scroller.clientHeight,
        paper: box(document.querySelector('[data-yui-guide-id="plugin-detail-card"]')!),
        slot: box(slot),
        frame: box(frame),
        iframe: box(frame.querySelector('iframe')!),
      }
    }, DETAIL)
    expect(m.sideways, '嵌进来的页面把详情撑出了横向滚动').toBeLessThanOrEqual(1)
    expect(m.frame.left).toBeGreaterThanOrEqual(m.paper.left)
    expect(m.frame.right).toBeLessThanOrEqual(m.paper.right)
    expect(Math.abs(m.slot.bottom - m.frame.bottom), '没填满自己那块').toBeLessThanOrEqual(1)
    expect(m.iframe.bottom, '里面那页伸出了边框').toBeLessThanOrEqual(m.frame.bottom)
    expect(m.iframe.height, '矮得没法用').toBeGreaterThanOrEqual(200)
    // 鼠标停在教程外面才好滚整页：它不能占满整个窗口
    expect(m.window - m.slot.height, '窗口里没有留滚页面的地方').toBeGreaterThanOrEqual(100)
  })
}

// 教程里面自己会滚，外面的纸也会滚：鼠标放在教程上，先滚里面，滚到底了再接着滚外面。
// 教程里没东西可滚的，直接滚外面 —— 不然鼠标一落在上面，页面就滚不动了。
for (const { name, embeddedHeight } of [
  { name: '内容比框长', embeddedHeight: 1400 },
  { name: '内容放得下', embeddedHeight: 0 },
]) {
  test(`教程${name}时，鼠标停在教程上滚轮不会卡住`, async ({ page }) => {
    await openDetail(page, 768, { embeddedHeight })
    const frame = page.locator('#guide .hosted-surface-frame').first()
    await frame.scrollIntoViewIfNeeded()
    const box = (await frame.boundingBox())!
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
    const inner = () => frame.locator('iframe').contentFrame().locator('html').evaluate((html) => ({ top: html.scrollTop, room: html.scrollHeight - html.clientHeight }))
    const outer = () => page.locator(DETAIL).evaluate((element) => element.scrollTop)
    const start = await outer()

    if (embeddedHeight) {
      expect((await inner()).room, '这个样本的教程必须自己能滚').toBeGreaterThan(400)
      await page.mouse.wheel(0, 120)
      await expect.poll(async () => (await inner()).top).toBeGreaterThan(0)
      expect(await outer(), '教程里还能滚时，外面不动').toBe(start)
      await page.mouse.wheel(0, 5000)
      await expect.poll(async () => { const { top, room } = await inner(); return room - top }).toBeLessThanOrEqual(1)
      // 一次连着的滚动只归一个滚动区：停一下再滚才算新的一次
      await page.waitForTimeout(800)
    } else {
      expect((await inner()).room, '这个样本的教程必须放得下').toBe(0)
    }
    await page.mouse.wheel(0, 240)
    await expect.poll(outer, { message: '教程滚到底之后，页面接不上' }).toBeGreaterThan(start)
  })
}

/** 打开一页，等到「连不上了」的横幅出来 */
async function openDisconnected(page: Page, path: string, ready: string) {
  await page.clock.install()
  await page.setViewportSize({ width: 1000, height: 768 })
  await stubLayoutPluginApis(page)
  await page.route('**/health', (route) => route.fulfill({ status: 503, json: { status: 'offline' } }))
  await page.goto(`${PREVIEW_ORIGIN}${path}`, { waitUntil: 'load' })
  // The service is gone: the titlebar's NekoPower switch, read every few seconds on every page,
  // no longer gets an answer from it either (an answer would count as the service being back).
  await page.route('**/console/switches', (route) => route.abort('connectionrefused'))
  await expect(page.locator(ready).first()).toBeVisible()
  // Successful initial API reads reset the health failure count. Allow three
  // subsequent failed checks, letting each fetch settle before the next one.
  for (let check = 0; check < 3; check += 1) {
    const healthResponse = page.waitForResponse((response) => new URL(response.url()).pathname === '/health')
    await page.clock.runFor(10_100)
    await (await healthResponse).finished()
  }
  await expect(page.locator('.connection-banner')).toBeVisible()
}

test('断连横幅在的时候放大查看，面板从横幅下面开始', async ({ page }) => {
  await openDisconnected(page, `/ui/plugins/${PLUGIN_ID}`, PANEL)
  await page.getByTestId('focus-enter').click()
  await page.clock.runFor(1000)
  const banner = (await page.locator('.connection-banner').boundingBox())!
  await expect.poll(async () => (await page.locator(PANEL).boundingBox())!.y).toBeGreaterThanOrEqual(banner.y + banner.height - 1)
  const panel = (await page.locator(PANEL).boundingBox())!
  expect(Math.abs(panel.y + panel.height - 768)).toBeLessThanOrEqual(1)
})

test('surface 运行时告警占用自己的高度，iframe 底部不会被裁切', async ({ page }) => {
  await openPanel(page, 768)
  const frame = page.locator(`${PANEL} .hosted-surface-frame`).first()
  await frame.locator('iframe').contentFrame().locator('body').evaluate(() => {
    parent.postMessage({
      type: 'neko-hosted-surface-error',
      payload: { message: 'A recoverable control error; the surface remains usable.', fatal: false },
    }, location.origin)
  })
  const alert = frame.locator('.hosted-surface-frame__runtime-alert')
  await expect(alert).toBeVisible()
  const geometry = await frame.evaluate((element) => {
    const host = element.getBoundingClientRect()
    const iframe = element.querySelector('iframe')!.getBoundingClientRect()
    const alert = element.querySelector('.hosted-surface-frame__runtime-alert')!.getBoundingClientRect()
    return { bottomGap: host.bottom - iframe.bottom, overlaps: alert.bottom > iframe.top, height: iframe.height }
  })
  expect(geometry.bottomGap, 'alert pushed the iframe below the clipped surface').toBeGreaterThanOrEqual(0)
  expect(geometry.bottomGap).toBeLessThanOrEqual(2)
  expect(geometry.overlaps).toBe(false)
  expect(geometry.height).toBeGreaterThan(200)

  await alert.locator('.el-alert__close-btn').click()
  await expect(alert).toHaveCount(0)
  const gap = await frame.evaluate((element) => element.getBoundingClientRect().bottom - element.querySelector('iframe')!.getBoundingClientRect().bottom)
  expect(gap).toBeLessThanOrEqual(2)
})

// ── 还不知道先看哪一边的时候：栏先稳住，两边都不先闪一下 ─────────────────────
test('插件的界面还没读到时只有那条栏，读到以后直接是面板，详情一下都没出现过', async ({ page }) => {
  let release = () => {}
  const surfaces = new Promise<void>((resolve) => { release = resolve })
  await page.setViewportSize({ width: 1280, height: 800 })
  await stubLayoutPluginApis(page)
  await page.route(`**/plugin/${PLUGIN_ID}/surfaces*`, async (route) => {
    await surfaces
    await route.fulfill({ json: { surfaces: SURFACES, warnings: [] } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}`)
  // 栏里该有的都有了（插件读到了），只差它有没有界面
  await expect(page.getByTestId('plugin-detail-state')).toBeVisible()
  await expect(page.getByTestId('surfaces-loading')).toBeVisible()
  await expect(page.locator(DETAIL)).toHaveCount(0)
  const places = () => page.evaluate(() => ['.plugin-bar', '.plugin-bar h1', '.plugin-bar .plugin-bar__state', '[data-yui-guide-id="plugin-detail-back"]', '[data-testid="plugin-detail-more"]'].map((selector) => {
    const rect = document.querySelector(selector)!.getBoundingClientRect()
    return [selector, Math.round(rect.right), Math.round(rect.top)].join(' ')
  }))
  const waiting = await places()
  await page.evaluate((detail) => {
    const state = window as Window & { flashed?: boolean }
    state.flashed = false
    new MutationObserver(() => { if (document.querySelector(detail)) state.flashed = true }).observe(document.body, { childList: true, subtree: true })
  }, DETAIL)
  release()
  await expect(page.locator(`${PANEL} iframe:visible`)).toBeVisible()
  expect(await places(), '读到以后栏挪了').toEqual(waiting)
  expect(await page.evaluate(() => (window as Window & { flashed?: boolean }).flashed), '详情先闪了一下').toBe(false)
})

// ── 窄窗口的那条栏 ──────────────────────────────────────────────────────────
for (const [width, locale] of [[1440, 'zh-CN'], [1280, 'zh-CN'], [1280, 'en-US'], [1280, 'ja'], [1280, 'ru'], [860, 'zh-CN'], [640, 'ru'], [480, 'zh-CN'], [480, 'ru'], [375, 'zh-CN'], [375, 'pt']] as const) {
  test(`[w=${width} ${locale}] 栏里放得下：页签始终在，放不下的动作进了「更多」`, async ({ page }) => {
    await page.addInitScript((value) => window.localStorage.setItem('locale', value), locale)
    await openPanel(page, 800, { width })
    const bar = (await page.locator('.plugin-bar').boundingBox())!
    const shown = page.locator('.plugin-bar :is(a, h1, .plugin-bar__state, [role="tab"], .plugin-bar__enlarge, .action-menu__trigger):visible')
    const boxes = await shown.evaluateAll((elements) => elements.map((element) => {
      const rect = element.getBoundingClientRect()
      return { name: element.className || element.tagName, left: rect.left, right: rect.right, top: rect.top, bottom: rect.bottom }
    }))
    for (const box of boxes) {
      expect(box.left, `${box.name} 伸出了左边`).toBeGreaterThanOrEqual(bar.x - 1)
      expect(box.right, `${box.name} 伸出了右边`).toBeLessThanOrEqual(bar.x + bar.width + 1)
    }
    // 谁也不压着谁
    const sorted = [...boxes].filter((box) => box.right > box.left).sort((a, b) => a.left - b.left)
    for (let at = 1; at < sorted.length; at += 1) expect(sorted[at]!.left, `${sorted[at]!.name} 压着 ${sorted[at - 1]!.name}`).toBeGreaterThanOrEqual(sorted[at - 1]!.right - 1)
    await expect(page.locator('.plugin-bar [role="tab"]')).toHaveCount(2)
    await expect(page.locator('.plugin-bar [role="tab"]').first()).toBeVisible()
    expect((await page.locator('.plugin-bar h1').boundingBox())!.width, '名字一个字都看不见').toBeGreaterThan(24)
    // 状态挨着名字，页签在它后面；宽的时候页签在栏的正中间，窄了就跟着状态排
    const name = (await page.locator('.plugin-bar h1').boundingBox())!
    const state = (await page.getByTestId('plugin-detail-state').boundingBox())!
    expect(state.x - (name.x + name.width), '状态没挨着名字').toBeLessThanOrEqual(16)
    // 连着看一会儿：居不居中不能自己来回变
    const lefts = await page.evaluate(() => new Promise<number[]>((resolve) => {
      const seen: number[] = []
      const sample = () => {
        seen.push(Math.round(document.querySelector('.plugin-bar [role="tablist"]')!.getBoundingClientRect().left))
        if (seen.length < 40) requestAnimationFrame(sample)
        else resolve([...new Set(seen)])
      }
      sample()
    }))
    expect(lefts, '页签自己挪来挪去').toHaveLength(1)
    const tabs = (await page.locator('.plugin-bar [role="tablist"]').boundingBox())!
    const off = tabs.x + tabs.width / 2 - (bar.x + bar.width / 2)
    if (width >= 1280) expect(Math.abs(off), '页签不在正中间').toBeLessThanOrEqual(1)
    else expect(tabs.x - (state.x + state.width), '页签没跟着状态排').toBeLessThanOrEqual(20)
    // 当前那个下面的线压在栏的底边上
    const ink = (await page.locator('.plugin-bar .section-tabs__ink').boundingBox())!
    expect(Math.abs(ink.y + ink.height - (bar.y + bar.height)), '线没落在栏的底边上').toBeLessThanOrEqual(1)
    const word = (await page.locator('.plugin-bar [role="tab"][aria-selected="true"] > span').first().boundingBox())!
    expect([Math.abs(ink.x - word.x), Math.abs(ink.width - word.width)].every((by) => by <= 1), '线和字不一样宽').toBe(true)

    // 栏上没有的，「更多」里有
    await page.getByTestId('plugin-detail-more').click()
    const menu = page.locator('.action-menu__popper:visible')
    await expect(menu.locator('[data-action="enlarge"]')).toHaveCount(await page.locator('.plugin-bar [data-testid="focus-enter"]:visible').count() ? 0 : 1)
    if (width <= 480) {
      await menu.locator('[data-action="enlarge"]').click()
      await expect(page.getByTestId('focus-bar')).toBeVisible()
    }
  })
}

for (const width of [1280, 560, 375]) {
  test(`[w=${width}] 状态小字点开是一张小卡：键盘能开能关，不伸出那条栏`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await openPanel(page, 800, { width })
    const state = page.getByTestId('plugin-detail-state')
    const card = page.getByTestId('plugin-use-card')
    await state.focus()
    await page.keyboard.press('Enter')
    await expect(card).toBeFocused()
    await expect(state).toHaveAttribute('aria-expanded', 'true')
    const [bar, box] = [(await page.locator('.plugin-bar').boundingBox())!, (await card.boundingBox())!]
    expect(box.x, '小卡伸出了左边').toBeGreaterThanOrEqual(bar.x)
    expect(box.x + box.width, '小卡伸出了右边').toBeLessThanOrEqual(bar.x + bar.width)
    expect(box.y, '小卡压着栏').toBeGreaterThanOrEqual(bar.y + bar.height)
    // 小尖角指着状态
    const tip = await card.evaluate((element) => element.getBoundingClientRect().left + parseFloat(getComputedStyle(element, '::before').left) + 5)
    const chip = (await state.boundingBox())!
    expect(tip, '小尖角没指着状态').toBeGreaterThan(chip.x)
    expect(tip, '小尖角没指着状态').toBeLessThan(chip.x + chip.width)
    await page.keyboard.press('Tab')
    await expect(card.getByRole('switch')).toBeFocused()
    // 键盘停在开关上时，读屏念得出它是管什么的
    await expect(card.getByRole('switch')).toHaveAccessibleName(await card.locator('.use-card__row > span').innerText())
    await page.keyboard.press('Escape')
    await expect(card).toHaveCount(0)
    await expect(state).toBeFocused()
    // 点进插件自己的页面，也算点了别处
    await state.click()
    await expect(card).toBeVisible()
    await page.locator(`${PANEL} iframe:visible`).click({ position: { x: 20, y: 400 } })
    await expect(card).toHaveCount(0)
  })
}

// ── 页内导航 ───────────────────────────────────────────────────────────────
const currentNav = (page: Page) => page.locator('.page-nav [aria-current="location"]')

for (const width of [1280, 900]) {
  test(`[w=${width}] 页内导航：点哪一节就停在哪一节，标题不被吸顶的东西盖住`, async ({ page }) => {
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await openDetail(page, 768, { width })
    await expect(currentNav(page)).toHaveAttribute('data-nav', 'intro')

    for (const id of ['settings', 'guide', 'permissions']) {
      await page.locator(`.page-nav [data-nav="${id}"]`).click()
      await expect(currentNav(page)).toHaveAttribute('data-nav', id)
      const place = await page.evaluate(([target, detail]) => {
        const rect = (selector: string) => document.querySelector(selector)!.getBoundingClientRect()
        const nav = rect('.page-nav')
        const row = getComputedStyle(document.querySelector('.page-nav__list')!).display === 'flex'
        const scroller = document.querySelector(detail!)!
        return {
          row,
          bar: rect('.plugin-bar').bottom,
          navTop: nav.top,
          // 一行的时候它也停在上面，标题要在它下面
          clear: Math.max(rect('.plugin-bar').bottom, row ? nav.bottom : 0),
          title: rect(`#${target} .detail-sec__title`).top,
          atEnd: scroller.scrollTop + scroller.clientHeight >= scroller.scrollHeight - 2,
        }
      }, [id, DETAIL])
      expect(place.row).toBe(width < 1000)
      expect(place.navTop, '导航被栏盖住了').toBeGreaterThanOrEqual(place.bar)
      expect(place.title, `「${id}」的标题被盖住了`).toBeGreaterThanOrEqual(place.clear)
      if (!place.atEnd) expect(place.title - place.clear, `「${id}」没停到上面`).toBeLessThan(100)
    }

    // 自己滚：到底是最后一节，回到顶是第一节
    await page.locator(DETAIL).hover({ position: { x: 24, y: 300 } })
    await page.mouse.wheel(0, 20_000)
    await expect(currentNav(page)).toHaveAttribute('data-nav', 'diagnose')
    await page.mouse.wheel(0, -20_000)
    await expect(currentNav(page)).toHaveAttribute('data-nav', 'intro')
    expect(await page.locator(DETAIL).evaluate((element) => element.scrollWidth - element.clientWidth)).toBeLessThanOrEqual(1)
    // 滚的是栏下面那一块，窗口的主区不动
    expect(await page.locator('.app-main').evaluate((element) => element.scrollHeight - element.clientHeight)).toBe(0)
  })
}

test('没保存的改动：换到面板再回来还在，「详情」上有个小点', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await openDetail(page, 768, { query: '?tab=config' })
  const field = page.locator('input[aria-label="greeting"]')
  await field.fill('good evening')
  const mark = page.locator('.plugin-bar [data-tab="detail"] .section-tabs__mark')
  await expect(mark).toBeVisible()
  await expect(page.locator('.config-footer')).toBeVisible()
  await page.locator('.plugin-bar [data-tab="panel"]').click()
  await expect(page.locator(`${PANEL} iframe:visible`)).toBeVisible()
  // 保存条只在详情那一边
  await expect(page.locator('.config-footer')).toBeHidden()
  await expect(mark).toBeVisible()
  await page.locator('.plugin-bar [data-tab="detail"]').click()
  await expect(field).toHaveValue('good evening')
  await page.getByTestId('config-undo').click()
  await expect(mark).toHaveCount(0)
})

test('没在运行的插件先看详情，顶上一句话说打开就能看面板', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  let running = false
  await page.setViewportSize({ width: 1280, height: 768 })
  await stubLayoutPluginApis(page)
  const status = () => ({ plugin_id: PLUGIN_ID, source: 'main_process_synthetic', status: { status: running ? 'running' : 'stopped' } })
  await page.route('**/plugin/status*', (route) =>
    route.fulfill({ json: new URL(route.request().url()).searchParams.has('plugin_id') ? status() : { plugins: { [PLUGIN_ID]: status() } } }),
  )
  await page.route('**/plugin-permissions/pending', (route) => route.fulfill({ json: { to_confirm: [], upgraded: [], inferred_high: [], inferred: [], first_use: [], incomplete: [] } }))
  await page.route(new RegExp(`/plugin/${PLUGIN_ID}/(start|auto-start)$`), (route) => {
    running = true
    return route.fulfill({ json: { success: true, plugin_id: PLUGIN_ID, auto_start: true } })
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}`)
  const hint = page.getByTestId('panel-hint')
  await expect(hint).toBeVisible()
  await expect(page.locator(DETAIL)).toBeVisible()
  // 面板没看到之前，不去加载插件自己的页面
  await expect(page.locator(PANEL)).toHaveCount(0)
  const places = await page.evaluate(() => ['[data-testid="panel-hint"]', '[data-yui-guide-id="plugin-detail-card"]'].map((selector) => document.querySelector(selector)!.getBoundingClientRect().top))
  expect(places[0], '提示要在纸的上面').toBeLessThan(places[1]!)
  await page.getByTestId('panel-hint-on').click()
  await expect(page.getByTestId('plugin-start-remember')).not.toBeChecked()
  await page.locator('.el-message-box:visible .el-button--primary').click()
  await expect(page.locator(`${PANEL} iframe:visible`)).toBeVisible()
  await expect(page).toHaveURL(/\?tab=panel$/)
})

test('没有面板的插件没有切换，直接是那张纸', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 768 })
  await stubLayoutPluginApis(page)
  await page.route(`**/plugin/${PLUGIN_ID}/surfaces*`, (route) => route.fulfill({ json: { surfaces: [], warnings: [] } }))
  for (const query of ['', '?tab=panel']) {
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}${query}`)
    await expect(page.locator(DETAIL)).toBeVisible()
    await expect(page.locator('.plugin-bar h1')).toBeVisible()
    await expect(page.locator('.plugin-bar [role="tab"]')).toHaveCount(0)
    await expect(page.getByTestId('focus-enter')).toHaveCount(0)
  }
})

test('旧链接照旧能用：面板的停在面板，别的停在详情里对应的那一节，搬走的转到诊断页', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  for (const [query, section] of [['?tab=config', 'settings'], ['?tab=permissions', 'permissions'], ['?tab=guide', 'guide'], ['?tab=info', 'intro']] as const) {
    await openDetail(page, 768, { query })
    await expect(page.locator(PANEL)).toHaveCount(0)
    await expect(currentNav(page)).toHaveAttribute('data-nav', section)
    // 停住以后还停着：上面的东西慢慢加载出来，不会把它推走
    await expect.poll(() => page.locator(`#${section} .detail-sec__title`).evaluate((title, detail) => {
      const top = title.getBoundingClientRect().top - document.querySelector(detail)!.getBoundingClientRect().top
      return top >= 0 && top < 640
    }, DETAIL)).toBe(true)
  }
  for (const query of ['?tab=panel', '?tab=ui']) {
    await openPanel(page, 768, { query })
    await expect(page.locator(DETAIL)).toHaveCount(0)
  }
  await openPanel(page, 768, { query: '?tab=panel&surface=panel_extra' })
  await expect(page.locator(`${PANEL} .section-tabs [aria-selected="true"]`)).toHaveAttribute('data-tab', 'panel_extra')
  // 页面开着时换地址：从详情跳到面板
  await openDetail(page, 768, { query: '?tab=permissions' })
  await page.evaluate(() => { history.pushState({}, '', location.pathname + '?tab=panel'); dispatchEvent(new PopStateEvent('popstate', { state: {} })) })
  await expect(page.locator(`${PANEL} iframe:visible`)).toBeVisible()

  for (const [path, tab] of [[`/ui/plugins/${PLUGIN_ID}?tab=entries`, 'entries'], [`/ui/plugins/${PLUGIN_ID}?tab=metrics`, 'metrics'], [`/ui/logs/${PLUGIN_ID}`, 'logs']] as const) {
    await page.goto(`${PREVIEW_ORIGIN}${path}`)
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/dev/plugin/${PLUGIN_ID}?tab=${tab}`)
    await expect(page.locator('.diagnose__section')).toHaveAttribute('data-section', tab)
  }
})

// ── 插件诊断 ───────────────────────────────────────────────────────────────
function measureDiagnose(page: Page) {
  return page.evaluate(() => {
    const main = document.querySelector('.app-main') as HTMLElement
    const viewer = document.querySelector('.log-viewer')
    const box = (element: Element | null) => {
      if (!element) return null
      const rect = element.getBoundingClientRect()
      return { top: Math.round(rect.top), bottom: Math.round(rect.bottom) }
    }
    return {
      overflow: main.scrollHeight - main.clientHeight,
      sideways: main.scrollWidth - main.clientWidth,
      main: box(main)!,
      viewer: box(viewer),
      paper: box(viewer?.closest('.diagnose__paper') ?? null),
      scrollable: viewer
        ? Array.from(viewer.querySelectorAll('*')).some((node) => node.scrollHeight > (node as HTMLElement).clientHeight + 1)
        : false,
    }
  })
}

for (const height of [1340, 768, 2000]) {
  test(`[h=${height}] 日志占满窗口剩下的地方，外层不滚`, async ({ page }) => {
    await openDiagnose(page, height, 'logs')
    const m = await measureDiagnose(page)
    expect(m.overflow, '外层出现了滚动').toBe(0)
    expect(m.viewer!.bottom - m.viewer!.top, '日志太矮').toBeGreaterThanOrEqual(300)
    expect(m.viewer!.top - m.paper!.top, '日志上方有缝').toBeLessThanOrEqual(1)
    expect(m.paper!.bottom - m.viewer!.bottom, '日志下方有缝').toBeLessThanOrEqual(1)
    expect(m.main.bottom - m.viewer!.bottom, '窗口下面空了一大块').toBeLessThanOrEqual(64)
    expect(m.scrollable, '日志列表不再可滚').toBe(true)
  })
}

test('断连横幅在的时候，日志只占剩下的地方', async ({ page }) => {
  await openDisconnected(page, `/ui/dev/plugin/${PLUGIN_ID}`, '.log-item')
  await page.clock.runFor(400)
  const m = await measureDiagnose(page)
  expect(m.overflow, '横幅让外层出现了滚动').toBe(0)
  expect(m.viewer!.bottom).toBeLessThanOrEqual(m.main.bottom)
  expect(m.paper!.bottom - m.viewer!.bottom).toBeLessThanOrEqual(1)
  expect(m.scrollable).toBe(true)
})

// 矮到放不下：由外层滚动兜住，日志底部滚得到
for (const height of [620, 400]) {
  test(`[h=${height}] 矮窗里日志仍然可用，底部滚得到`, async ({ page }) => {
    await openDiagnose(page, height, 'logs')
    const m = await measureDiagnose(page)
    expect(m.viewer!.bottom - m.viewer!.top, '日志被压到不可用').toBeGreaterThanOrEqual(200)
    const reachable = await page.evaluate(() => {
      const main = document.querySelector('.app-main') as HTMLElement
      main.scrollTop = main.scrollHeight
      return document.querySelector('.log-viewer')!.getBoundingClientRect().bottom <= main.getBoundingClientRect().bottom + 1
    })
    expect(reachable).toBe(true)
  })
}

test('空日志时日志那块不塌陷', async ({ page }) => {
  await openDiagnose(page, 1340, 'logs', [])
  const m = await measureDiagnose(page)
  expect(m.overflow).toBe(0)
  expect(m.viewer!.bottom - m.viewer!.top).toBeGreaterThanOrEqual(300)
})

test('超长单行日志不撑破布局', async ({ page }) => {
  await openDiagnose(page, 1340, 'logs', [{ timestamp: '2026-01-01T00:00:00', level: 'INFO', message: 'X'.repeat(4000) }])
  const m = await measureDiagnose(page)
  expect(m.sideways, '超长单行把页面撑出了横向滚动').toBeLessThanOrEqual(1)
  expect(m.overflow).toBe(0)
})

test('比一屏长的页签（入口点）由外层滚动，内容没有被裁', async ({ page }) => {
  await openDiagnose(page, 1340, 'entries')
  const m = await measureDiagnose(page)
  expect(m.overflow, '外层不可滚，内容多半被压扁或裁掉了').toBeGreaterThan(0)
  const lastVisible = await page.evaluate(() => {
    const main = document.querySelector('.app-main') as HTMLElement
    main.scrollTop = main.scrollHeight
    return document.querySelector('.diagnose__paper')!.getBoundingClientRect().bottom <= main.getBoundingClientRect().bottom + 1
  })
  expect(lastVisible, '滚到底也看不到入口点列表末尾').toBe(true)
})

test('换页签时旧的留在原地淡出、新的从旁边进来，不会空一下', async ({ page }) => {
  await openDiagnose(page, 900, 'logs')
  await page.evaluate(() => {
    const state = window as Window & { swap?: { most: number; least: number; oldMoved: number; stop: boolean } }
    const old = document.querySelector('.diagnose__section')!
    const left = old.getBoundingClientRect().left
    state.swap = { most: 0, least: 9, oldMoved: 0, stop: false }
    const sample = () => {
      const count = document.querySelectorAll('.diagnose__section').length
      state.swap!.most = Math.max(state.swap!.most, count)
      state.swap!.least = Math.min(state.swap!.least, count)
      if (old.isConnected) state.swap!.oldMoved = Math.max(state.swap!.oldMoved, Math.abs(old.getBoundingClientRect().left - left))
      if (!state.swap!.stop) requestAnimationFrame(sample)
    }
    requestAnimationFrame(sample)
  })
  await page.locator('.diagnose .section-tabs [data-tab="info"]').click()
  await expect(page.locator('.diagnose__section')).toHaveCount(1)
  await expect(page.locator('.diagnose__section')).toHaveAttribute('data-section', 'info')
  const swap = await page.evaluate(() => {
    const state = (window as Window & { swap?: { most: number; least: number; oldMoved: number; stop: boolean } }).swap!
    state.stop = true
    return state
  })
  expect(swap.most, '新旧两块没有重叠着换').toBe(2)
  expect(swap.least, '中间空了一下').toBe(1)
  expect(swap.oldMoved, '旧的那块被挪动了').toBeLessThanOrEqual(1)
})

for (const sample of [
  { locale: 'pt', phase: 'resources', width: 280 },
  { locale: 'ru', phase: 'context', width: 320 },
] as const) {
  test(`[slow narrow] ${sample.locale} ${sample.phase} 短面板提示不重叠，顶部和日志按钮可滚动到达`, async ({ page }) => {
    await page.setViewportSize({ width: 640, height: 620 })
    await page.addInitScript((locale) => window.localStorage.setItem('locale', locale), sample.locale)
    await page.clock.install()
    await stubLayoutPluginApis(page)
    await page.route(`**/plugin/${PLUGIN_ID}/surfaces*`, (route) => route.fulfill({ json: {
      surfaces: [{ id: 'panel_main', kind: 'panel', mode: 'hosted-tsx', entry: 'ui/panel.tsx', available: true }],
      warnings: [],
    } }))
    let release!: () => void
    const pending = new Promise<void>((resolve) => { release = resolve })
    let waiting!: () => void
    const requestWaiting = new Promise<void>((resolve) => { waiting = resolve })
    const heldHandlers: Array<Promise<void>> = []
    const fulfill = async (route: Route, phase: typeof sample.phase, payload: unknown) => {
      let finished!: () => void
      const completion = new Promise<void>((resolve) => { finished = resolve })
      if (sample.phase === phase) { heldHandlers.push(completion); waiting() }
      try {
        if (sample.phase === phase) await pending
        await route.fulfill({ json: payload })
      } finally { finished() }
    }
    await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/source*`, (route) => fulfill(route, 'resources', {
      source: 'export default function Panel() { return <div>ready</div> }', dependencies: [],
    }))
    await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/context*`, (route) => fulfill(route, 'context', {
      state: {}, actions: [], entries: [],
    }))
    try {
      await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}`, { waitUntil: 'load' })
      await page.waitForSelector(PANEL, { timeout: 15_000 })
      await page.evaluate(() => document.getElementById('plugin-manager-boot-shell')?.remove())
      // Constrain the real PluginDetail host, rather than mounting a standalone
      // copy of HostedSurfaceFrame. Short embedded hosts need inner scrolling.
      await page.addStyleTag({ content: `${PANEL} { width: ${sample.width}px; height: 300px; inset: 0 auto auto 0; }` })
      await requestWaiting
      await page.clock.runFor(3000)
      const placeholder = page.getByTestId('surface-placeholder')
      await expect(page.getByTestId('surface-load-slow')).toBeVisible()
      await expect(placeholder).toHaveAttribute('data-load-phase', sample.phase)
      const boxes = await placeholder.evaluate((element) => {
        const slow = element.querySelector('[data-testid="surface-load-slow"]')!.getBoundingClientRect()
        const actions = element.querySelector('.hosted-surface-frame__load-actions')!.getBoundingClientRect()
        return { slowBottom: slow.bottom, actionsTop: actions.top }
      })
      expect(boxes.slowBottom, '换行后的慢加载文案与按钮区域重叠').toBeLessThanOrEqual(boxes.actionsTop + 1)
      const titleReachable = await placeholder.evaluate((element) => {
        element.scrollTop = 0
        const box = element.getBoundingClientRect()
        const title = element.querySelector('h3')!.getBoundingClientRect()
        return title.top >= box.top && title.bottom <= box.bottom
      })
      expect(titleReachable, '滚动到顶部仍看不到阶段标题').toBe(true)
      await placeholder.evaluate((element) => { element.scrollTop = element.scrollHeight })
      const logsReachable = await page.getByTestId('surface-open-logs').evaluate((button) => {
        const box = button.closest('[data-testid="surface-placeholder"]')!.getBoundingClientRect()
        const target = button.getBoundingClientRect()
        return target.top >= box.top && target.bottom <= box.bottom && target.left >= box.left && target.right <= box.right
      })
      expect(logsReachable, '滚动到底仍无法到达日志按钮').toBe(true)
      await page.getByTestId('surface-open-logs').click()
      await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/dev/plugin/${PLUGIN_ID}?tab=logs`)
      await expect(page.locator('.log-viewer')).toBeVisible()
    } finally {
      release()
      await Promise.all(heldHandlers)
    }
  })
}

test('[phase actions] 阶段切换保留已出现按钮、焦点和日志入口', async ({ page }) => {
  await page.setViewportSize({ width: 1000, height: 768 })
  await page.clock.install()
  await stubLayoutPluginApis(page)
  await page.route(`**/plugin/${PLUGIN_ID}/surfaces*`, (route) => route.fulfill({ json: {
    surfaces: [{ id: 'panel_main', kind: 'panel', mode: 'hosted-tsx', entry: 'ui/panel.tsx', available: true }],
    warnings: [],
  } }))
  let releaseSource!: () => void
  let releaseContext!: () => void
  const source = new Promise<void>((resolve) => { releaseSource = resolve })
  const context = new Promise<void>((resolve) => { releaseContext = resolve })
  let sourceWaiting!: () => void
  let contextWaiting!: () => void
  const sourceRequested = new Promise<void>((resolve) => { sourceWaiting = resolve })
  const contextRequested = new Promise<void>((resolve) => { contextWaiting = resolve })
  const handlers: Array<Promise<void>> = []
  const hold = async (route: Route, wait: Promise<void>, ready: () => void, payload: unknown) => {
    let finished!: () => void
    handlers.push(new Promise<void>((resolve) => { finished = resolve }))
    ready()
    try { await wait; await route.fulfill({ json: payload }) } finally { finished() }
  }
  await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/source*`, (route) => hold(route, source, sourceWaiting, {
    source: 'export default function Panel() { return <div>ready</div> }', dependencies: [],
  }))
  await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/context*`, (route) => hold(route, context, contextWaiting, {
    state: {}, actions: [], entries: [],
  }))
  try {
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}`, { waitUntil: 'load' })
    await sourceRequested
    await page.clock.runFor(5000)
    const retry = page.getByTestId('surface-retry')
    await expect(retry).toBeVisible()
    const originalButton = await retry.elementHandle()
    await retry.focus()
    releaseSource()
    await contextRequested
    await expect(page.getByTestId('surface-placeholder')).toHaveAttribute('data-load-phase', 'context')
    await expect(page.getByTestId('surface-load-slow')).toHaveCount(0)
    expect(await originalButton!.evaluate((button) => button.isConnected)).toBe(true)
    await expect(retry).toBeFocused()
    await page.getByTestId('surface-open-logs').click()
    await expect(page).toHaveURL(`${PREVIEW_ORIGIN}/ui/dev/plugin/${PLUGIN_ID}?tab=logs`)
    await expect(page.locator('.log-viewer')).toBeVisible()
  } finally {
    releaseSource()
    releaseContext()
    await Promise.all(handlers)
  }
})

test('[retry narrow] ru 短面板从错误页重试时重置滚动位置，阶段标题保持可见', async ({ page }) => {
  await page.setViewportSize({ width: 640, height: 620 })
  await page.addInitScript(() => window.localStorage.setItem('locale', 'ru'))
  await page.clock.install()
  await stubLayoutPluginApis(page)
  await page.route(`**/plugin/${PLUGIN_ID}/surfaces*`, (route) => route.fulfill({ json: {
    surfaces: [{ id: 'panel_main', kind: 'panel', mode: 'hosted-tsx', entry: 'ui/panel.tsx', available: true }],
    warnings: [],
  } }))
  let sourceRequests = 0
  let contextRequests = 0
  await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/source*`, (route) => {
    sourceRequests += 1
    return route.fulfill({ json: { source: 'export default function Panel() { return <div>ready</div> }', dependencies: [] } })
  })
  let release!: () => void
  const pending = new Promise<void>((resolve) => { release = resolve })
  let waiting!: () => void
  const retryWaiting = new Promise<void>((resolve) => { waiting = resolve })
  const heldHandlers: Array<Promise<void>> = []
  await page.route(`**/plugin/${PLUGIN_ID}/hosted-ui/context*`, async (route) => {
    contextRequests += 1
    if (contextRequests === 1) {
      await route.fulfill({ status: 500, json: { detail: 'Request failed for https://api.example.test/v1/chat/completions?deployment=independent-research-agent-local-build' } })
      return
    }
    let finished!: () => void
    heldHandlers.push(new Promise<void>((resolve) => { finished = resolve }))
    waiting()
    try {
      await pending
      await route.fulfill({ json: { state: {}, actions: [], entries: [] } })
    } finally { finished() }
  })
  try {
    await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/${PLUGIN_ID}`, { waitUntil: 'load' })
    await page.waitForSelector(PANEL, { timeout: 15_000 })
    await page.evaluate(() => document.getElementById('plugin-manager-boot-shell')?.remove())
    await page.addStyleTag({ content: `${PANEL} { width: 280px; height: 300px; inset: 0 auto auto 0; }` })
    await expect(page.getByTestId('surface-reload-page')).toBeVisible()
    const oldPlaceholder = await page.getByTestId('surface-placeholder').elementHandle()
    expect(oldPlaceholder).not.toBeNull()
    await oldPlaceholder!.evaluate((element) => { element.scrollTop = element.scrollHeight })
    expect(await oldPlaceholder!.evaluate((element) => element.scrollTop)).toBeGreaterThan(0)
    await page.getByTestId('surface-retry').click()
    await retryWaiting
    expect(sourceRequests).toBe(2)
    expect(contextRequests).toBe(2)
    const placeholder = page.getByTestId('surface-placeholder')
    await expect(placeholder).toHaveAttribute('data-load-phase', 'context')
    const titleState = () => placeholder.evaluate((element) => {
      const box = element.getBoundingClientRect()
      const title = element.querySelector('h3')!.getBoundingClientRect()
      return { scrollTop: element.scrollTop, visible: title.top >= box.top && title.bottom <= box.bottom }
    })
    // Do not scroll after retry: this guards the position the user actually sees.
    expect(await titleState()).toEqual({ scrollTop: 0, visible: true })
    expect(await oldPlaceholder!.evaluate((element) => element.isConnected), '重试应替换旧占位 DOM，避免继承错误页的滚动位置').toBe(false)
    const retryPlaceholder = await placeholder.elementHandle()
    await page.clock.runFor(3000)
    await expect(page.getByTestId('surface-load-slow')).toBeVisible()
    expect(await retryPlaceholder!.evaluate((element) => element.isConnected), '同一加载过程切换到慢提示无需替换占位 DOM').toBe(true)
    expect(await titleState()).toEqual({ scrollTop: 0, visible: true })
  } finally {
    release()
    await Promise.all(heldHandlers)
  }
})

// ── 浮动滚动条：.app-main 在放不下和放得下之间来回切，版面不横移 ──────────────
// 控制台的滚动条是样式库的浮动滚动条（static/neko-ui.js + neko-ui.css「浮动滚动条」，
// 以 virtual:neko-floatbar.js 和核心样式切片送进来）。自带滚动条要占版面宽度，
// .app-main 在放得下和放不下的内容之间切换时，里面的东西会横着挪；在
// data-nk-scrollbar="float" 里自带的藏掉，换成指针下那个滚动区边上浮着的细滑块。
//
// 无头 Chromium 默认带 --hide-scrollbars：自带滚动条被藏、也不占宽度，下面什么都红不了。
// 这一组自己起一个去掉这个开关的浏览器（launchOptions 是整个 worker 的，不能只给一组改）。
// 插件诊断页就是控制台自己的长短一对：入口点比一屏长、由 .app-main 滚；日志撑满窗口、在自己里面滚。
test.describe('浮动滚动条', () => {
  async function withNativeScrollbars(run: (page: Page) => Promise<void>) {
    const executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
    const browser = await chromium.launch({
      headless: true,
      ...(executablePath ? { executablePath } : {}),
      ignoreDefaultArgs: ['--hide-scrollbars'],
    })
    try {
      const context = await browser.newContext({ ...devices['Desktop Chrome'] })
      await run(await context.newPage())
    } finally {
      await browser.close()
    }
  }

  async function openFloatbarPage(page: Page, { withoutFloatbarScript = false } = {}) {
    // 只有构建好的页面能到 preview：别的请求一律拦掉，不会经它的代理打到本机可能在跑的后端。
    // 先注册、优先级最低，下面 openDiagnose 里的桩照样生效。
    await page.route('**/*', (route) => {
      const url = new URL(route.request().url())
      if (withoutFloatbarScript && /neko-floatbar[^/]*\.js$/.test(url.pathname)) return route.abort('failed')
      if (url.origin === PREVIEW_ORIGIN && url.pathname.startsWith('/ui/')) return route.continue()
      return route.abort('blockedbyclient')
    })
    await page.routeWebSocket('**/*', () => {})
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await openDiagnose(page, 768, 'entries')
  }

  async function openFloatbarTab(page: Page, name: string) {
    const tab = page.locator(`.diagnose .section-tabs [data-tab="${name}"]`)
    await tab.click()
    await expect(tab).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('.diagnose__section')).toHaveCount(1)
    await expect(page.locator('.diagnose__section')).toHaveAttribute('data-section', name)
  }

  function readShell(page: Page) {
    return page.evaluate(async () => {
      for (let frame = 0; frame < 3; frame += 1) await new Promise(requestAnimationFrame)
      const edges = (selector: string) => {
        const rect = document.querySelector(selector)!.getBoundingClientRect()
        return { left: rect.left, right: rect.right }
      }
      const main = document.querySelector<HTMLElement>('.app-main')!
      return {
        scope: document.documentElement.getAttribute('data-nk-scrollbar'),
        overflows: main.scrollHeight > main.clientHeight + 1,
        clientWidth: main.clientWidth,
        gutter: main.offsetWidth - main.clientWidth,
        landmarks: {
          sidebar: edges('.app-sidebar'),
          titlebar: edges('.window-titlebar .titlebar-controls'),
          header: edges('.diagnose__head'),
          back: edges('.diagnose > .back-link'),
          actions: edges('.diagnose__actions'),
          tabs: edges('.diagnose .section-tabs'),
        },
      }
    })
  }

  // Arrive over the page header from the sidebar, so the pointer always enters a new element.
  async function pointAtHeader(page: Page) {
    const sidebar = (await page.locator('.app-sidebar').boundingBox())!
    const header = (await page.locator('.diagnose__head').boundingBox())!
    await page.mouse.move(sidebar.x + sidebar.width / 2, sidebar.y + sidebar.height / 2)
    await page.mouse.move(header.x + header.width / 2, header.y + header.height / 2, { steps: 4 })
  }

  test('.app-main 开始或停止滚动时，控制台版面不横移', async () => withNativeScrollbars(async (page) => {
    await openFloatbarPage(page)

    // This browser does draw native scrollbars that take width, or nothing here could fail.
    const nativeWidth = await page.evaluate(() => {
      const probe = document.createElement('div')
      probe.setAttribute('data-nk-scrollbar', 'native')
      probe.style.cssText = 'position:fixed;left:0;top:0;width:100px;height:50px;overflow:scroll;visibility:hidden'
      document.body.append(probe)
      const width = probe.offsetWidth - probe.clientWidth
      probe.remove()
      return width
    })
    expect(nativeWidth, 'native scrollbars must take width in this browser').toBeGreaterThan(0)

    await openFloatbarTab(page, 'entries')
    const long = await readShell(page)
    expect(long.overflows, 'the entry list must be longer than the window').toBe(true)
    expect(long.scope).toBe('float')
    expect(long.gutter).toBe(0)

    await openFloatbarTab(page, 'logs')
    const short = await readShell(page)
    expect(short.overflows, 'the log tab must fit the window').toBe(false)
    expect(short.scope).toBe('float')
    expect(short.gutter).toBe(0)
    expect(short.clientWidth).toBe(long.clientWidth)
    expect(short.landmarks).toEqual(long.landmarks)

    await openFloatbarTab(page, 'entries')
    const again = await readShell(page)
    expect(again.overflows).toBe(true)
    expect(again.clientWidth).toBe(long.clientWidth)
    expect(again.landmarks).toEqual(long.landmarks)

    // The pointer in the overflowing main area: the thumb floats over its right edge.
    const bar = page.locator('.nk-floatbar--y')
    await expect(async () => {
      await pointAtHeader(page)
      await expect(bar).toHaveClass(/\bis-on\b/, { timeout: 1_000 })
    }).toPass({ timeout: 10_000 })
    await expect(bar).toBeVisible()
    const mainBox = (await page.locator('.app-main').boundingBox())!
    const barBox = (await bar.boundingBox())!
    expect(Math.abs(barBox.x + barBox.width - (mainBox.x + mainBox.width))).toBeLessThanOrEqual(1)
    expect(barBox.y).toBeGreaterThanOrEqual(mainBox.y)
    expect(barBox.y + barBox.height).toBeLessThanOrEqual(mainBox.y + mainBox.height)
    const thumb = (await bar.locator('.nk-floatbar__thumb').boundingBox())!
    expect(thumb.height).toBeGreaterThan(0)
    expect(thumb.height).toBeLessThan(barBox.height)
    expect((await readShell(page)).landmarks).toEqual(long.landmarks)

    // Everything fits again: no thumb over the main area.
    await openFloatbarTab(page, 'logs')
    await pointAtHeader(page)
    await expect(page.locator('.nk-floatbar--y.is-on')).toHaveCount(0)
  }))

  test('画滑块的脚本没加载到时，自带滚动条回来', async () => withNativeScrollbars(async (page) => {
    const scriptRequests: string[] = []
    page.on('requestfailed', (request) => {
      if (/neko-floatbar/.test(request.url())) scriptRequests.push(request.url())
    })
    await openFloatbarPage(page, { withoutFloatbarScript: true })
    await openFloatbarTab(page, 'entries')
    await expect.poll(() => scriptRequests.length, { message: 'the floatbar chunk must have been requested and failed' }).toBeGreaterThan(0)
    // 不然整页藏着自带滚动条、又没有细圆头，长页面就没有能拖的滚动条了
    await expect(page.locator('html')).toHaveAttribute('data-nk-scrollbar', 'native')
    const shell = await readShell(page)
    expect(shell.overflows, 'the entry list must be longer than the window').toBe(true)
    expect(shell.gutter, 'the native scrollbar is back and takes its width').toBeGreaterThan(0)
    await expect(page.locator('.nk-floatbar')).toHaveCount(0)
  }))
})
