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
  const locales = ['en-US', 'zh-CN'] as const
  const scripts: Response[] = []
  page.on('response', (response) => {
    if (response.url().startsWith(PREVIEW_ORIGIN) && response.request().resourceType() === 'script')
      scripts.push(response)
  })
  await page.goto(`${PREVIEW_ORIGIN}/ui/`)
  await expect(page.locator('.power-home')).toBeVisible()
  // The sidebar names the privacy page from the first-screen words.
  await expect(page.getByRole('button', { name: 'Privacy', exact: true })).toBeVisible()
  const bodies = await Promise.all(scripts.map((response) => response.text()))
  // The page shows English; zh-CN is the fallback that always ships.
  for (const locale of locales) {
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
  await page.getByRole('button', { name: 'Privacy', exact: true }).click()
  await expect(
    page.getByRole('heading', { level: 1, name: allPluginConsentMessages['en-US'].privacy.title })
  ).toBeVisible()
  // The English heading can render while the fallback bundle is still in flight.
  await expect.poll(async () => {
    const later = await Promise.all(scripts.slice(before).map((response) => response.text()))
    return Object.fromEntries(locales.map((locale) => [
      locale, later.filter((body) => body.includes(probe(locale))).length,
    ]))
  }).toEqual({ 'en-US': 1, 'zh-CN': 1 })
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
