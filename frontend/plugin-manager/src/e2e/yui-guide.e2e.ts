import { expect, test } from '@playwright/test'
import { PREVIEW_ORIGIN, isolateAppearanceApis } from './plugin-manager-test-helpers'

test('lazy dashboard guide highlights the trigger and releases the page after skip', async ({ page }) => {
  await isolateAppearanceApis(page)
  const scripts: string[] = []
  page.on('request', request => {
    if (/\/assets\/yui-guide-runtime-.*\.js/.test(request.url())) scripts.push(request.url())
  })
  await page.goto(PREVIEW_ORIGIN + '/ui/plugins/_overview')
  const button = page.locator('[data-yui-guide-id="plugin-dashboard-guide-button"]')
  await expect(button).toBeVisible()
  expect(scripts).toHaveLength(0)

  for (let round = 0; round < 2; round++) {
    await button.click()
    const overlay = page.locator('#yui-guide-plugin-dashboard-runtime')
    await expect(overlay).toHaveCount(1)
    const spotlight = overlay.locator('.yui-guide-plugin-spotlight.is-visible')
    await expect(spotlight).toBeVisible()
    const target = await button.boundingBox()
    const focus = await spotlight.boundingBox()
    expect(target).not.toBeNull()
    expect(focus).not.toBeNull()
    expect(focus!.x).toBeLessThanOrEqual(target!.x)
    expect(focus!.x + focus!.width).toBeGreaterThanOrEqual(target!.x + target!.width)
    await overlay.locator('[data-yui-plugin-dashboard-skip-control]').click()
    await expect(overlay).toHaveCount(0)
    await expect(page.locator('body')).not.toHaveClass(/yui-taking-over/)
    await expect(page.locator('#yui-guide-plugin-dashboard-runtime-style')).toHaveCount(0)
  }
  expect(scripts).toHaveLength(1)
})

test('a real opener can start and terminate its own handoff but stale sessions cannot dismiss it', async ({ page }) => {
  await isolateAppearanceApis(page)
  await page.goto(PREVIEW_ORIGIN + '/ui/')
  const next = page.waitForEvent('popup')
  await page.evaluate(() => { window.open('about:blank', 'guide-test') })
  const child = await next
  await isolateAppearanceApis(child)
  await child.goto(PREVIEW_ORIGIN + '/ui/plugins/_overview')
  await expect(child.locator('[data-yui-guide-id="sidebar-plugins"]')).toBeVisible()

  const send = (action: 'start' | 'terminate', sessionId: string) => page.evaluate(
    ({ action, sessionId }) => {
      const child = window.open('', 'guide-test')
      if (!child) throw new Error('missing dashboard window')
      child.postMessage({
        type: 'neko:yui-guide:plugin-dashboard:' + action,
        sessionId,
        closeWindow: false,
        payload: { closeOnDone: false },
      }, window.location.origin)
    },
    { action, sessionId },
  )

  const overlay = child.locator('#yui-guide-plugin-dashboard-runtime')
  await send('start', 'current')
  await expect(overlay).toBeVisible()
  await send('terminate', 'stale')
  await expect(overlay.locator('.yui-guide-plugin-spotlight.is-visible')).toBeVisible()
  await send('terminate', 'current')
  await expect(overlay).toHaveCount(0)
  await expect(child.locator('body')).not.toHaveClass(/yui-taking-over/)
  await child.close()
})
