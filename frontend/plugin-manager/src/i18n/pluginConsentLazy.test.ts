// @vitest-environment happy-dom
/**
 * The consent words are not part of the first screen: no language pack
 * carries them, and they load on demand (pluginConsentBundles.ts). These
 * tests pin that every language still gets its own words — after a language
 * switch, when a plugin page is opened directly, and through the missing
 * handler — and that the first screen does not load them.
 */
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { allPluginConsentMessages } from '@/i18n/plugin-consent/testing'
import type { AppLocale } from '@/i18n'

// Every test cold-loads a fresh module graph (language packs, and the router in
// the plugin pages group); whichever runs first can pass the default 5s on a
// busy CI runner.
vi.setConfig({ testTimeout: 30_000 })

const here = dirname(fileURLToPath(import.meta.url))
const LOCALES = Object.keys(allPluginConsentMessages) as AppLocale[]
const PROBE = 'pluginConsent.privacy.title'
const words = (locale: AppLocale) => allPluginConsentMessages[locale].privacy.title

const empty = { default: { render: () => null } }
vi.mock('@/components/layout/AppLayout.vue', () => empty)
vi.mock('@/views/PowerHome.vue', () => empty)
vi.mock('@/views/PluginList.vue', () => empty)
vi.mock('@/views/PluginDetail.vue', () => empty)
vi.mock('@/views/PrivacyOverview.vue', () => empty)
vi.mock('@/views/PackageManager.vue', () => empty)
vi.mock('@/views/KnowledgeManager.vue', () => empty)

type I18nModule = typeof import('@/i18n')
// Each test gets a fresh i18n module: whether the words were asked for is
// module state.
async function freshI18n(): Promise<I18nModule> {
  vi.resetModules()
  return import('@/i18n')
}
function loaded(mod: I18nModule, locale: AppLocale) {
  return mod.i18n.global.te(PROBE, locale)
}
const flushPromises = () => new Promise((resolve) => setTimeout(resolve, 0))
const t = (mod: I18nModule) => mod.i18n.global.t as (key: string) => string

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
})
afterEach(() => {
  vi.restoreAllMocks()
})

describe('first screen', () => {
  it.each(LOCALES)('the %s pack does not import the consent words', (locale) => {
    const source = readFileSync(resolve(here, `locales/${locale}.ts`), 'utf8')
    expect(source).not.toMatch(/plugin-consent/)
  })

  it('starts without the consent words, but with the sidebar entry for the privacy page', async () => {
    const mod = await freshI18n()
    for (const locale of LOCALES) {
      await expect(mod.setLocale(locale)).resolves.toBe(true)
      expect(loaded(mod, locale), locale).toBe(false)
      expect(t(mod)('nav.privacy'), locale).toBe(words(locale))
    }
    expect(loaded(mod, 'zh-CN')).toBe(false)
  })
})

describe('ensurePluginConsentMessages', () => {
  it.each(LOCALES)('loads the %s words and the fallback words', async (locale) => {
    const mod = await freshI18n()
    await expect(mod.setLocale(locale)).resolves.toBe(true)
    await mod.ensurePluginConsentMessages()
    expect(t(mod)(PROBE)).toBe(words(locale))
    expect(loaded(mod, 'zh-CN')).toBe(true)
    // Only the current language and the fallback load.
    for (const other of LOCALES.filter((l) => l !== locale && l !== 'zh-CN'))
      expect(loaded(mod, other), other).toBe(false)
  })

  it.each(LOCALES.filter((l) => l !== 'zh-CN'))(
    'keeps the words through a switch to %s, in the same commit as the language',
    async (locale) => {
      const mod = await freshI18n()
      await mod.ensurePluginConsentMessages()
      const switching = mod.setLocale(locale)
      await expect(switching).resolves.toBe(true)
      expect(mod.i18n.global.locale.value).toBe(locale)
      expect(t(mod)(PROBE)).toBe(words(locale))
      // And back: replacing the fallback dictionary keeps its words too.
      await expect(mod.setLocale('zh-CN')).resolves.toBe(true)
      expect(t(mod)(PROBE)).toBe(words('zh-CN'))
    }
  )

  it('does not wait for the fallback words once the current language has its own', async () => {
    const mod = await freshI18n()
    await mod.setLocale('en-US')
    const bundles = await import('@/i18n/pluginConsentBundles')
    const real = bundles.loadPluginConsentMessages
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockImplementation((locale) =>
      locale === 'zh-CN' ? new Promise(() => {}) : real(locale)
    )
    await mod.ensurePluginConsentMessages()
    expect(t(mod)(PROBE)).toBe(words('en-US'))
    expect(loaded(mod, 'zh-CN')).toBe(false)
  })

  it('covers a language switch that was already loading when the words were asked for', async () => {
    const mod = await freshI18n()
    const switching = mod.setLocale('ja')
    await mod.ensurePluginConsentMessages()
    await expect(switching).resolves.toBe(true)
    expect(mod.i18n.global.locale.value).toBe('ja')
    expect(t(mod)(PROBE)).toBe(words('ja'))
  })

  it('tries a failed consent load once per language switch', async () => {
    const mod = await freshI18n()
    await mod.ensurePluginConsentMessages()
    const bundles = await import('@/i18n/pluginConsentBundles')
    const load = vi.spyOn(bundles, 'loadPluginConsentMessages').mockRejectedValue(new Error('offline'))
    await expect(mod.setLocale('ja')).resolves.toBe(true)
    expect(load.mock.calls.filter(([locale]) => locale === 'ja')).toHaveLength(1)
  })

  it('holds a language switch back for a bounded time only when its consent words stall', async () => {
    const mod = await freshI18n()
    await mod.ensurePluginConsentMessages()
    const bundles = await import('@/i18n/pluginConsentBundles')
    const real = bundles.loadPluginConsentMessages
    let release!: () => void
    const stalled = new Promise<void>((resolve) => { release = resolve })
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockImplementation((locale) =>
      locale === 'ru' ? stalled.then(() => real(locale)) : real(locale)
    )
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    let switched: Promise<boolean>
    try {
      switched = mod.setLocale('ru')
      await vi.advanceTimersByTimeAsync(2900)
      expect(mod.i18n.global.locale.value).toBe('zh-CN')
      await vi.advanceTimersByTimeAsync(200)
      await expect(switched).resolves.toBe(true)
    } finally {
      vi.useRealTimers()
    }
    expect(mod.i18n.global.locale.value).toBe('ru')
    expect(loaded(mod, 'ru')).toBe(false)
    // The same load arrives later and is merged by itself.
    release()
    await vi.waitFor(() => expect(loaded(mod, 'ru')).toBe(true))
    expect(t(mod)(PROBE)).toBe(words('ru'))
  })

  it('commits words that came after the gate but before the language pack', async () => {
    const mod = await freshI18n()
    await mod.ensurePluginConsentMessages()
    const bundles = await import('@/i18n/pluginConsentBundles')
    const packs = await import('@/i18n/localeBundles')
    const realWords = bundles.loadPluginConsentMessages
    const realPack = packs.loadLocaleBundle
    let releaseWords!: () => void
    let releasePack!: () => void
    const words_ = new Promise<void>((resolve) => { releaseWords = resolve })
    const pack = new Promise<void>((resolve) => { releasePack = resolve })
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockImplementation((locale) =>
      locale === 'es' ? words_.then(() => realWords(locale)) : realWords(locale)
    )
    vi.spyOn(packs, 'loadLocaleBundle').mockImplementation((locale) =>
      locale === 'es' ? pack.then(() => realPack(locale)) : realPack(locale)
    )
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    let switched: Promise<boolean>
    try {
      switched = mod.setLocale('es')
      await vi.advanceTimersByTimeAsync(3100)
    } finally {
      vi.useRealTimers()
    }
    releaseWords()
    await flushPromises()
    expect(mod.i18n.global.locale.value).toBe('zh-CN')
    releasePack()
    await expect(switched).resolves.toBe(true)
    // In the same commit: no missing handler or retry involved.
    expect(loaded(mod, 'es')).toBe(true)
    expect(t(mod)(PROBE)).toBe(words('es'))
  })

  it('does not merge late words into a language switched away from', async () => {
    const mod = await freshI18n()
    await mod.ensurePluginConsentMessages()
    const bundles = await import('@/i18n/pluginConsentBundles')
    const real = bundles.loadPluginConsentMessages
    let release!: () => void
    const stalled = new Promise<void>((resolve) => { release = resolve })
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockImplementation((locale) =>
      locale === 'ru' ? stalled.then(() => real(locale)) : real(locale)
    )
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const switched = mod.setLocale('ru')
      await vi.advanceTimersByTimeAsync(3100)
      await expect(switched).resolves.toBe(true)
    } finally {
      vi.useRealTimers()
    }
    await expect(mod.setLocale('ja')).resolves.toBe(true)
    release()
    await flushPromises()
    expect(loaded(mod, 'ru')).toBe(false)
    expect(loaded(mod, 'ja')).toBe(true)
  })

  it('keeps the words a dictionary already has when a switch back to it cannot load them', async () => {
    const mod = await freshI18n()
    await mod.ensurePluginConsentMessages()
    const bundles = await import('@/i18n/pluginConsentBundles')
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockRejectedValue(new Error('offline'))
    await expect(mod.setLocale('en-US')).resolves.toBe(true)
    await expect(mod.setLocale('zh-CN')).resolves.toBe(true)
    expect(loaded(mod, 'zh-CN')).toBe(true)
    expect(t(mod)(PROBE)).toBe(words('zh-CN'))
  })

  it('does not hold a language switch back when its consent words fail to load', async () => {
    const mod = await freshI18n()
    await mod.ensurePluginConsentMessages()
    const bundles = await import('@/i18n/pluginConsentBundles')
    const real = bundles.loadPluginConsentMessages
    const load = vi
      .spyOn(bundles, 'loadPluginConsentMessages')
      .mockImplementation((locale) =>
        locale === 'ko' ? Promise.reject(new Error('offline')) : real(locale)
      )
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    await expect(mod.setLocale('ko')).resolves.toBe(true)
    expect(mod.i18n.global.locale.value).toBe('ko')
    expect(loaded(mod, 'ko')).toBe(false)
    // The missing handler asks again once a consent word is shown.
    load.mockImplementation(real)
    t(mod)(PROBE)
    await vi.waitFor(() => expect(loaded(mod, 'ko')).toBe(true))
    expect(t(mod)(PROBE)).toBe(words('ko'))
  })
})

describe('missing handler', () => {
  it('loads the words when one is shown before they have loaded', async () => {
    const mod = await freshI18n()
    await mod.setLocale('ru')
    expect(t(mod)(PROBE)).toBe(PROBE)
    await vi.waitFor(() => expect(loaded(mod, 'ru')).toBe(true))
    expect(t(mod)(PROBE)).toBe(words('ru'))
  })

  it('asks once for a whole render, and not again right after a failure', async () => {
    const mod = await freshI18n()
    await mod.setLocale('ja')
    const bundles = await import('@/i18n/pluginConsentBundles')
    const load = vi.spyOn(bundles, 'loadPluginConsentMessages').mockRejectedValue(new Error('offline'))
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const keys = ['privacy.title', 'privacy.subtitle', 'privacy.loading', 'saveFailed'].map((k) => `pluginConsent.${k}`)
    keys.forEach((key) => t(mod)(key))
    await flushPromises()
    expect(load.mock.calls.filter(([locale]) => locale === 'ja')).toHaveLength(1)
    expect(warn.mock.calls.filter(([text]) => String(text).includes('consent words failed'))).toHaveLength(1)
    // Within the cool-down a later render does not ask again.
    keys.forEach((key) => t(mod)(key))
    await flushPromises()
    expect(load.mock.calls.filter(([locale]) => locale === 'ja')).toHaveLength(1)
  })

  it('tries a timed-out load again by itself once the pause ends, so shown text recovers', async () => {
    const mod = await freshI18n()
    await mod.setLocale('ja')
    const bundles = await import('@/i18n/pluginConsentBundles')
    const { OptionalModuleError } = await import('@/utils/retryableModule')
    const real = bundles.loadPluginConsentMessages
    const load = vi
      .spyOn(bundles, 'loadPluginConsentMessages')
      .mockRejectedValueOnce(new OptionalModuleError('Optional module loading timed out', false))
      .mockImplementation(real)
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    try {
      t(mod)(PROBE)
      await vi.advanceTimersByTimeAsync(0)
      expect(loaded(mod, 'ja')).toBe(false)
      await vi.advanceTimersByTimeAsync(10_000)
    } finally {
      vi.useRealTimers()
    }
    await vi.waitFor(() => expect(loaded(mod, 'ja')).toBe(true))
    expect(load.mock.calls.filter(([locale]) => locale === 'ja').length).toBeGreaterThanOrEqual(2)
  })

  it('still retries by itself when one language timed out and the other failed to import', async () => {
    const mod = await freshI18n()
    await mod.setLocale('ja')
    const bundles = await import('@/i18n/pluginConsentBundles')
    const { OptionalModuleError } = await import('@/utils/retryableModule')
    const real = bundles.loadPluginConsentMessages
    let first = true
    const load = vi.spyOn(bundles, 'loadPluginConsentMessages').mockImplementation((locale) => {
      if (locale === 'ja') return Promise.reject(new OptionalModuleError(new Error('import failed'), true))
      if (first) {
        first = false
        return Promise.reject(new OptionalModuleError('Optional module loading timed out', false))
      }
      return real(locale)
    })
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    try {
      t(mod)(PROBE)
      await vi.advanceTimersByTimeAsync(0)
      expect(loaded(mod, 'zh-CN')).toBe(false)
      await vi.advanceTimersByTimeAsync(10_000)
    } finally {
      vi.useRealTimers()
    }
    // The fallback words recover; the shown text follows them.
    await vi.waitFor(() => expect(loaded(mod, 'zh-CN')).toBe(true))
    expect(t(mod)(PROBE)).toBe(words('zh-CN'))
    expect(load.mock.calls.filter(([locale]) => locale === 'zh-CN').length).toBeGreaterThanOrEqual(2)
  })

  it('does not try a failed import again by itself: only a reload recovers it', async () => {
    const mod = await freshI18n()
    await mod.setLocale('ja')
    const bundles = await import('@/i18n/pluginConsentBundles')
    const { OptionalModuleError } = await import('@/utils/retryableModule')
    const load = vi
      .spyOn(bundles, 'loadPluginConsentMessages')
      .mockRejectedValue(new OptionalModuleError(new Error('import failed'), true))
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'Date'] })
    try {
      t(mod)(PROBE)
      await vi.advanceTimersByTimeAsync(60_000)
    } finally {
      vi.useRealTimers()
    }
    expect(load.mock.calls.filter(([locale]) => locale === 'ja')).toHaveLength(1)
  })

  it('leaves other missing keys alone, still warning about them', async () => {
    const mod = await freshI18n()
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    t(mod)('nothing.here')
    await flushPromises()
    expect(loaded(mod, 'zh-CN')).toBe(false)
    expect(warn).toHaveBeenCalledWith(expect.stringContaining("'nothing.here'"))
  })
})

describe('hasConsentWord', () => {
  it('asks for missing words, which te() alone never does', async () => {
    const mod = await freshI18n()
    await mod.setLocale('pt')
    expect(mod.hasConsentWord(PROBE)).toBe(false)
    await vi.waitFor(() => expect(loaded(mod, 'pt')).toBe(true))
    expect(mod.hasConsentWord(PROBE)).toBe(true)
    expect(mod.hasConsentWord('pluginConsent.capabilities.unknown.title')).toBe(false)
  })

  it('asks for the current language\'s words even when the fallback has the word', async () => {
    const mod = await freshI18n()
    await mod.ensurePluginConsentMessages()
    const bundles = await import('@/i18n/pluginConsentBundles')
    const real = bundles.loadPluginConsentMessages
    const load = vi.spyOn(bundles, 'loadPluginConsentMessages')
    // The switch went on without its words (a stalled load, or one that failed).
    load.mockRejectedValueOnce(new Error('offline'))
    await expect(mod.setLocale('en-US')).resolves.toBe(true)
    expect(loaded(mod, 'en-US')).toBe(false)
    load.mockImplementation(real)
    expect(mod.hasConsentWord(PROBE)).toBe(true)
    await vi.waitFor(() => expect(loaded(mod, 'en-US')).toBe(true))
    expect(t(mod)(PROBE)).toBe(words('en-US'))
  })

  it('counts the fallback words, which t() shows', async () => {
    const mod = await freshI18n()
    await mod.setLocale('ko')
    const bundles = await import('@/i18n/pluginConsentBundles')
    const real = bundles.loadPluginConsentMessages
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockImplementation((locale) =>
      locale === 'ko' ? Promise.reject(new Error('offline')) : real(locale)
    )
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    await mod.ensurePluginConsentMessages().catch(() => {})
    expect(loaded(mod, 'ko')).toBe(false)
    expect(mod.hasConsentWord(PROBE)).toBe(true)
    expect(t(mod)(PROBE)).toBe(words('zh-CN'))
  })
})

describe('permission dialog', () => {
  it('preloads without waiting for the words, so a start never skips the dialog', async () => {
    await freshI18n()
    const bundles = await import('@/i18n/pluginConsentBundles')
    const load = vi.spyOn(bundles, 'loadPluginConsentMessages').mockReturnValue(new Promise(() => {}))
    const { PermissionStartDialog } = await import('@/components/plugin/permissionStartDialog')
    const module = await PermissionStartDialog.preload()
    expect(module.default).toBeTruthy()
    // The words were asked for alongside.
    expect(load).toHaveBeenCalled()
  })
})

describe('messageKeyReady', () => {
  it('resolves a consent key once its words are there, for a one-shot message', async () => {
    const mod = await freshI18n()
    await mod.setLocale('ko')
    const key = 'pluginConsent.errors.writeFailed'
    await expect(mod.messageKeyReady(key)).resolves.toBe(key)
    expect(t(mod)(key)).toBe(allPluginConsentMessages.ko.errors.writeFailed)
  })

  it('passes other keys through without loading the consent words', async () => {
    const mod = await freshI18n()
    await expect(mod.messageKeyReady('market.installFailed')).resolves.toBe('market.installFailed')
    expect(loaded(mod, 'zh-CN')).toBe(false)
  })

  it('uses the fallback words when the current language fails before the fallback has loaded', async () => {
    const mod = await freshI18n()
    await mod.setLocale('en-US')
    const bundles = await import('@/i18n/pluginConsentBundles')
    const real = bundles.loadPluginConsentMessages
    let releaseFallback!: () => void
    const fallbackGate = new Promise<void>((resolve) => { releaseFallback = resolve })
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockImplementation((locale) =>
      locale === 'en-US'
        ? Promise.reject(new Error('offline'))
        : fallbackGate.then(() => real(locale))
    )
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    const key = 'pluginConsent.errors.writeFailed'
    const ready = mod.messageKeyReady(key)
    await flushPromises()
    releaseFallback()
    await expect(ready).resolves.toBe(key)
    expect(t(mod)(key)).toBe(allPluginConsentMessages['zh-CN'].errors.writeFailed)
  })

  it('waits for slow words for a bounded time only', async () => {
    const mod = await freshI18n()
    const bundles = await import('@/i18n/pluginConsentBundles')
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockReturnValue(new Promise(() => {}))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      let done = false
      const ready = mod.messageKeyReady('pluginConsent.saveFailed').then((key) => {
        done = true
        return key
      })
      await vi.advanceTimersByTimeAsync(2900)
      expect(done).toBe(false)
      await vi.advanceTimersByTimeAsync(200)
      await expect(ready).resolves.toBe('pluginConsent.saveFailed')
    } finally {
      vi.useRealTimers()
    }
  })

  it('still resolves when the words fail to load', async () => {
    const mod = await freshI18n()
    const bundles = await import('@/i18n/pluginConsentBundles')
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockRejectedValue(new Error('offline'))
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    await expect(mod.messageKeyReady('pluginConsent.saveFailed')).resolves.toBe('pluginConsent.saveFailed')
  })
})

describe('plugin pages', () => {
  async function freshRouter(locale: AppLocale) {
    const mod = await freshI18n()
    await mod.setLocale(locale)
    const { default: router } = await import('@/router')
    return { mod, router }
  }

  it.each([
    ['/plugins/_privacy', 'es'],
    ['/plugins/demo', 'pt'],
    ['/plugins', 'zh-TW'],
    ['/packages', 'en-US'],
  ] as const)('%s opens with the %s words already loaded', async (path, locale) => {
    const { mod, router } = await freshRouter(locale)
    await router.push(path)
    expect(router.currentRoute.value.path).toBe(path)
    expect(t(mod)(PROBE)).toBe(words(locale))
  })

  it('the privacy page title comes from the first-screen words', async () => {
    const { router } = await freshRouter('ja')
    await router.push('/plugins/_privacy')
    expect(document.title.startsWith(`${words('ja')} - `)).toBe(true)
  })

  it.each(['/', '/knowledge'])('%s does not load the consent words', async (path) => {
    const { mod, router } = await freshRouter('en-US')
    await router.push(path)
    await flushPromises()
    expect(loaded(mod, 'en-US')).toBe(false)
    expect(loaded(mod, 'zh-CN')).toBe(false)
  })

  it('a slow load holds a plugin page for a bounded time only', async () => {
    const { mod, router } = await freshRouter('en-US')
    const bundles = await import('@/i18n/pluginConsentBundles')
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockReturnValue(new Promise(() => {}))
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const navigation = router.push('/plugins/_privacy')
      await vi.advanceTimersByTimeAsync(2900)
      expect(router.currentRoute.value.path).not.toBe('/plugins/_privacy')
      await vi.advanceTimersByTimeAsync(200)
      await navigation
      expect(router.currentRoute.value.path).toBe('/plugins/_privacy')
      expect(loaded(mod, 'en-US')).toBe(false)
    } finally {
      vi.useRealTimers()
    }
  })

  it('a plugin page still opens when the words fail to load', async () => {
    const { mod, router } = await freshRouter('en-US')
    const bundles = await import('@/i18n/pluginConsentBundles')
    vi.spyOn(bundles, 'loadPluginConsentMessages').mockRejectedValue(new Error('offline'))
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    await router.push('/plugins/_privacy')
    expect(router.currentRoute.value.path).toBe('/plugins/_privacy')
    expect(loaded(mod, 'en-US')).toBe(false)
  })
})
