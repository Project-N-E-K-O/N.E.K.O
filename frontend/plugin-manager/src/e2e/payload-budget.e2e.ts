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
  // entry; measured ~35.2 KB, +8%.
  expect(entryBody.byteLength).toBeLessThan(38_000)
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

  // Raised from 905_000 (#4391) to 925_000 (~910.4 KB measured, +1.6%): the
  // zh-CN fallback and active en-US power locale packs each grew ~3 KB with
  // the 12-category remote-unlock and governance approval copy, while
  // RemoteUnlockCard, ChannelsTab, SettingChangesTab and AskBox stay lazy-loaded.
  expect(scriptBytes).toBeLessThan(925_000)
  expect(stylesheetBytes).toBeLessThan(120_000)
})
