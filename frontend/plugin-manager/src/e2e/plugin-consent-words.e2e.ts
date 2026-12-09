import { expect, test, type Page, type Response } from '@playwright/test'
import { PREVIEW_ORIGIN, stubCorePluginManagerApis } from './plugin-manager-test-helpers'
import { allPluginConsentMessages } from '../i18n/plugin-consent/testing'

// The consent words load on demand (src/i18n/pluginConsentBundles.ts): not
// with the first screen, but before a plugin page or the consent dialog shows.

function leaves(value: unknown): string[] {
  if (typeof value === 'string') return [value]
  if (value === null || typeof value !== 'object') return []
  return Object.values(value).flatMap(leaves)
}
// The longest plain sentence of a language: placeholders and quotes may be
// rewritten by the minifier, plain words are not.
function probe(locale: keyof typeof allPluginConsentMessages) {
  const plain = leaves(allPluginConsentMessages[locale]).filter((text) => !/[{}'"`\\|@]/.test(text))
  return plain.sort((a, b) => b.length - a.length)[0]!
}

test('the first screen carries no consent words', async ({ page }) => {
  await stubCorePluginManagerApis(page)
  const scripts: Response[] = []
  page.on('response', (response) => {
    if (response.url().startsWith(PREVIEW_ORIGIN) && response.request().resourceType() === 'script')
      scripts.push(response)
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('.power-home')).toBeVisible()
  // The sidebar names the privacy page from the first-screen words once the
  // Plugins parent group expands (without navigating or loading consent words).
  const sidebar = page.locator('.sidebar')
  const pluginsSubmenuToggle = sidebar.locator('[data-submenu-toggle="/plugins"]')
  await expect(pluginsSubmenuToggle).toHaveAttribute('aria-expanded', 'false')
  await pluginsSubmenuToggle.click()
  await expect(pluginsSubmenuToggle).toHaveAttribute('aria-expanded', 'true')
  const privacyButton = sidebar.getByRole('button', { name: 'Privacy', exact: true })
  await expect(privacyButton).toBeVisible()
  const bodies = await Promise.all(scripts.map((response) => response.text()))
  // The page shows English; zh-CN is the fallback that always ships.
  for (const locale of ['en-US', 'zh-CN'] as const) {
    const sentence = probe(locale)
    expect(sentence.length, locale).toBeGreaterThan(20)
    const carriers = scripts.filter((_, index) => bodies[index]!.includes(sentence))
    expect(carriers.map((response) => response.url()), locale).toEqual([])
  }

  // Control: the same probes are found once a plugin page loads the words, so
  // the check above cannot pass because the build rewrote the sentences.
  const before = scripts.length
  await page.route('**/plugin-permissions/**', (route) =>
    route.fulfill({ status: 500, json: { detail: 'unavailable' } })
  )
  await privacyButton.click()
  await expect(
    page.getByRole('heading', { level: 1, name: allPluginConsentMessages['en-US'].privacy.title })
  ).toBeVisible()
  // ensurePluginConsentMessages awaits only the active locale (en-US) before
  // rendering and loads the fallback locale (zh-CN) in the background, so poll
  // until both deferred script responses have landed.
  const bodyCache = new Map<Response, Promise<string>>()
  const readBody = (response: Response) => {
    let pending = bodyCache.get(response)
    if (!pending) {
      pending = response.text()
      bodyCache.set(response, pending)
    }
    return pending
  }
  for (const locale of ['en-US', 'zh-CN'] as const) {
    const sentence = probe(locale)
    await expect
      .poll(
        async () => {
          const later = await Promise.all(scripts.slice(before).map(readBody))
          return later.filter((body) => body.includes(sentence)).length
        },
        { message: locale }
      )
      .toBe(1)
  }
})

async function openPrivacyPage(page: Page, locale: string) {
  await page.addInitScript((value) => window.localStorage.setItem('locale', value), locale)
  await stubCorePluginManagerApis(page)
  await page.route('**/plugin-permissions/**', (route) =>
    route.fulfill({ status: 500, json: { detail: 'unavailable' } })
  )
  await page.goto(`${PREVIEW_ORIGIN}/ui/plugins/_privacy`)
}

for (const locale of ['ja', 'ru', 'zh-TW'] as const) {
  test(`the privacy page opened directly shows its ${locale} words`, async ({ page }) => {
    await openPrivacyPage(page, locale)
    const words = allPluginConsentMessages[locale].privacy
    await expect(page.getByRole('heading', { level: 1, name: words.title })).toBeVisible()
    await expect(page.getByText(words.loadFailed)).toBeVisible()
    await expect(page.locator('body')).not.toContainText('pluginConsent.')
  })
}

test('switching language on the privacy page brings that language\'s words', async ({ page }) => {
  await openPrivacyPage(page, 'es')
  await expect(
    page.getByRole('heading', { level: 1, name: allPluginConsentMessages.es.privacy.title })
  ).toBeVisible()
  for (const [locale, label] of [['ko', '한국어'], ['pt', 'Português'], ['zh-CN', '简体中文']] as const) {
    await page.getByTestId('language-switcher').click()
    await page.getByRole('menuitem', { name: label }).click()
    await expect(
      page.getByRole('heading', { level: 1, name: allPluginConsentMessages[locale].privacy.title })
    ).toBeVisible()
    await expect(page.getByText(allPluginConsentMessages[locale].privacy.loadFailed)).toBeVisible()
    await expect(page.locator('body')).not.toContainText('pluginConsent.')
  }
})
