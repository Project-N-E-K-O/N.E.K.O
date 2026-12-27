import { expect, test, type Response } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'

test('keeps the initial plugin manager payload within the cold-start budget', async ({
  request,
}) => {
  const indexResponse = await request.get(`${PREVIEW_ORIGIN}/ui/`)
  expect(indexResponse.ok()).toBe(true)
  const indexHtml = await indexResponse.text()
  const entryPath = indexHtml.match(/<script[^>]+src="([^"]+index-[^"]+\.js)"/)?.[1]
  const stylesheetPath = indexHtml.match(/<link[^>]+href="([^"]+index-[^"]+\.css)"/)?.[1]

  expect(entryPath).toBeTruthy()
  expect(stylesheetPath).toBeTruthy()

  const [entryResponse, stylesheetResponse] = await Promise.all([
    request.get(`${PREVIEW_ORIGIN}${entryPath}`),
    request.get(`${PREVIEW_ORIGIN}${stylesheetPath}`),
  ])
  expect(entryResponse.ok()).toBe(true)
  expect(stylesheetResponse.ok()).toBe(true)
  const [entryBody, stylesheetBody] = await Promise.all([
    entryResponse.body(),
    stylesheetResponse.body(),
  ])

  // The entry chunk is only the bootstrap: the messages, the libraries and
  // the views live in other chunks, which the route-wide budget below bounds.
  // Lowered from 760_000, a limit from when every locale shipped in the
  // entry; measured ~35.2 KB (+8% -> 38_000), raised to 40_000 (~38.6 KB
  // measured after adding the lazy /plugins/_runtime route, its consoleNav
  // tab entry, and Vite's preload manifest entries for the lazy RuntimeScheduler
  // and DeveloperAdvisoryList chunks; all views and 8-locale runtime-scheduler
  // words remain lazy-loaded off the initial route).
  expect(entryBody.byteLength).toBeLessThan(40_000)
  expect(stylesheetBody.byteLength).toBeLessThan(80_000)
})

test('keeps the complete initial route script and stylesheet payload bounded', async ({ page }) => {
  await stubCorePluginManagerApis(page)
  const scriptResponses: Response[] = []
  const stylesheetResponses: Response[] = []
  page.on('response', (response) => {
    if (!response.url().startsWith(PREVIEW_ORIGIN)) return
    const resourceType = response.request().resourceType()
    if (resourceType === 'script') scriptResponses.push(response)
    if (resourceType === 'stylesheet') stylesheetResponses.push(response)
  })

  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('.app-root')).toBeVisible()
  await expect(page.locator('.power-home')).toBeVisible()

  for (const response of [...scriptResponses, ...stylesheetResponses]) {
    expect(response.ok(), `${response.status()} ${response.url()}`).toBe(true)
  }

  const [scripts, stylesheets] = await Promise.all([
    Promise.all(scriptResponses.map((response) => response.body())),
    Promise.all(stylesheetResponses.map((response) => response.body())),
  ])
  const scriptBytes = scripts.reduce((total, body) => total + body.byteLength, 0)
  const stylesheetBytes = stylesheets.reduce((total, body) => total + body.byteLength, 0)

  // Raised from 885_000 (~820.4 KB measured in #4226 after #4192/#4214) to
  // 905_000 (~891.9 KB measured, +1.5%): the zh-CN fallback and active en-US
  // packs each grew ~7 KB with the self-settings copy (#4391) plus ~3 KB of
  // ask metadata helpers, while SettingChangesTab and AskBox stay lazy-loaded.
  // Raised to 930_000 in #3652 (~916.5 KB measured; ~5.5 KB per pack for
  // Python package dependency copy), to 940_000 in #4446 (~922 KB combined;
  // ~3 KB per pack for 12-category remote-unlock & governance approval copy),
  // and to 950_000 in #4642 (~941.5 KB combined after #4641 added ~1.5 KB of
  // PR-delivery copy to zh-CN/en-US plus ~2.5 KB for 晴窗/星辉 flash & palette
  // sync bootstrap), and to 960_000 / 130_000 in Round 3 (~953.0 KB JS and
  // ~123.1 KB CSS measured after #4650 + grouped sidebar layout state, edge
  // collapse handle, footer customize button & 8-locale copy; SidebarLayoutEditor
  // stays lazy-loaded at ~5.5 KB JS + 6.2 KB CSS), and to 966_000 with the team
  // task list (~963.8 KB measured, +6.1 KB over main at 957.6 KB after #4660:
  // the activity feed's team split toggle and "only this team" filter, the
  // colony's team-list button, and the one shared loader of the team views; the
  // list panel, the split and their 8-locale words stay lazy-loaded, ~0.2 KB per
  // pack stays eager), and to 972_000 after #4664 (~966.8 KB measured, +3.0 KB
  // from 5 new @element-plus/icons-vue icons in PluginList.vue landing in the
  // single shared icons module while all 30 dual-mode card motifs remain
  // lazy-loaded off the initial route), and to 985_000 with the floating
  // scrollbars (~979.0 KB measured, +13.1 KB over main at 965.9 KB after
  // #4734: the floating scrollbar section of static/neko-ui.js, sliced at
  // build time into virtual:neko-floatbar.js and loaded as its own ~13.0 KB
  // chunk right after mount, so the entry above only grows by the import
  // itself), and to 995_000 / 138_000 with the colony canvas on the home page
  // (~992.1 KB JS / ~135.0 KB CSS measured, +14.2 KB / +8.1 KB over main at
  // 977.9 / 126.9 KB after #4742: the layout that draws the colony standing
  // still on the first screen (hexagonal cells, relaxation, pads), its words
  // in the two packs, and the canvas's and the question bubble's styles; the
  // frame loop that moves it (~25 KB) loads after the first screen, and so does
  // the familiars' artwork (~96 KB), also where an empty colony shows a sleeper:
  // a plain stand-in first), and to 998_000 with the knowledge base's redesign
  // (~994.5 KB measured, +2.4 KB over main at 992.1 KB after #4744: its three
  // tabs in the console's nav, and the list of chunks its page, its buttons in
  // the head and its diagnostics load; all of those stay lazy-loaded;
  // ~989.9 KB JS / ~134.6 KB CSS since NekoPower's switch is the brand's star,
  // the card it asks from and its words lazy-loaded as well), and to 1_005_000
  // after #4778 (runtime advisor nav/standby wiring), #4824 (the hover-scroll
  // section of static/neko-ui.js sliced into the same post-mount
  // virtual:neko-floatbar.js chunk, growing it from ~13.0 KB to ~18.0 KB),
  // #4827 (TitlebarPower refresh guard), and #4830 (~998.3 KB JS / ~136.6 KB
  // CSS measured), while RemoteUnlockCard, ChannelsTab, SettingChangesTab,
  // AskBox, RuntimeScheduler, DeveloperAdvisoryList, and the authoring
  // dependency page stay lazy-loaded. The stylesheet budget is raised to
  // 140_000 (+2.0 KB) with the shared icon registry (static/avatar/
  // avatar-ui-icons.js, read at build time into virtual:neko-icons and drawn by
  // NekoIcon.vue): measured before / after, entry 38_710 / 39_025 JS and
  // 58_590 / 61_343 CSS, whole route 1_000_655 / 986_036 JS (-14.6 KB: the
  // @element-plus/icons-vue components gone, each icon carried by the chunk of
  // the file drawing it) and 136_604 / 138_789 CSS (+2.2 KB: the base .nk-icon
  // rules and the entry icon's two layers, cut-paper and line, which the
  // sidebar's entry icons need on the first screen). The icon motion section
  // of neko-ui.css (~10.7 KB) waits for the first pointer move or key press
  // (src/main.ts) and stays off the first screen. The stylesheet budget is
  // raised to 142_000 (+2.0 KB) after #5154 (140_079 CSS measured on main): the
  // shared Element Plus skins, the sidebar and the home page's familiar cards
  // gained rules that fit long translated labels. The script budget was passed
  // by a little after #4882 and #5244 (1_006_846 measured on main) and stays as
  // it is: the words of the storage card's lists and dialogs (~12 KB in the two
  // packs) come with the settings' pages now, 997_146 measured in #5251.
  expect(scriptBytes).toBeLessThan(1_005_000)
  expect(stylesheetBytes).toBeLessThan(142_000)
})

test('leaves the icon motion styles out until the pointer really moves', async ({ page }) => {
  await stubCorePluginManagerApis(page)
  const iconMotion = () => page.evaluate(() =>
    performance.getEntriesByType('resource').some((entry) => entry.name.includes('icon-motion')))

  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('.power-home')).toBeVisible()
  // Chromium sends this by itself when the page is laid out under a pointer at rest
  // (always on headless Linux), so it says nothing about the person using the page.
  await page.locator('.power-home').dispatchEvent('pointerover')
  await page.waitForTimeout(300)
  expect(await iconMotion()).toBe(false)

  await page.mouse.move(200, 200)
  await expect.poll(iconMotion).toBe(true)
})
