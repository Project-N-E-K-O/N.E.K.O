/** Complete synchronous fallback; optional locale bundles never gate app mount. */
import { createI18n } from 'vue-i18n'
import { reactive, ref, shallowRef } from 'vue'
import zhCN from './locales/zh-CN'
import zhCnElement from 'element-plus/dist/locale/zh-cn.mjs'
import { loadLocaleBundle } from './localeBundles'
import { loadPluginConsentMessages } from './pluginConsentBundles'
import { OptionalModuleError } from '@/utils/retryableModule'

export const SUPPORTED_LOCALES = ['zh-CN', 'zh-TW', 'en-US', 'ja', 'ko', 'ru', 'es', 'pt'] as const
export type AppLocale = (typeof SUPPORTED_LOCALES)[number]
export type LocaleSetting = AppLocale | 'auto'
const DEFAULT_LOCALE: AppLocale = 'zh-CN'

export function resolveLocaleFromBrowser(): AppLocale {
  const languages = navigator.languages?.length ? navigator.languages : [navigator.language]
  for (const lang of languages) {
    if (!lang) continue
    if (SUPPORTED_LOCALES.includes(lang as AppLocale)) return lang as AppLocale
    const langCode = lang.split('-')[0]?.toLowerCase() ?? ''
    if (langCode === 'en') return 'en-US'
    if (['ja', 'ko', 'ru', 'es', 'pt'].includes(langCode)) return langCode as AppLocale
    if (langCode === 'zh') {
      const upper = lang.toUpperCase()
      if (upper.includes('HANS')) return 'zh-CN'
      if (
        upper.includes('HANT') ||
        upper.includes('TW') ||
        upper.includes('HK') ||
        upper.includes('MO')
      )
        return 'zh-TW'
      return 'zh-CN'
    }
  }
  return DEFAULT_LOCALE
}
function readSetting(): LocaleSetting {
  try {
    const raw = localStorage.getItem('locale')
    if (raw === null || raw === 'auto') return 'auto'
    return SUPPORTED_LOCALES.includes(raw as AppLocale) ? (raw as AppLocale) : DEFAULT_LOCALE
  } catch {
    return 'auto'
  }
}
const RETRY_KEY = 'neko_locale_reload_retry'
function takeReloadRetry(): LocaleSetting | null {
  try {
    const raw = sessionStorage.getItem(RETRY_KEY)
    sessionStorage.removeItem(RETRY_KEY)
    return raw === 'auto' || SUPPORTED_LOCALES.includes(raw as AppLocale)
      ? (raw as LocaleSetting)
      : null
  } catch {
    return null
  }
}
const reloadRetry = takeReloadRetry()
const initialSetting = reloadRetry ?? readSetting()
const appliedSetting = ref<LocaleSetting>(DEFAULT_LOCALE)
export const elementLocale = shallowRef(zhCnElement)
export const localeLoadState = reactive<{
  pending: LocaleSetting | null
  error: string | null
  failedSetting: LocaleSetting | null
  reloadRequired: boolean
}>({ pending: null, error: null, failedSetting: null, reloadRequired: false })

const CONSENT_PREFIX = 'pluginConsent.'
const CONSENT_RETRY_MS = 10_000
const CONSENT_AUTO_RETRIES = 3
let consentRetrying = false
let consentRetryAfter = 0
let consentAutoRetries = 0
// One attempt at a time; after a failure none for a while, with a single
// warning. A timed-out load is tried again by itself once the pause ends (a
// few times), so text already on screen recovers without a re-render; a failed
// import is not, as the browser keeps failing it until the page reloads.
function retryConsentMessages() {
  if (consentRetrying || Date.now() < consentRetryAfter) return
  consentRetrying = true
  ensurePluginConsentMessages()
    .then(() => {
      consentAutoRetries = 0
    })
    .catch((error) => {
      consentRetryAfter = Date.now() + CONSENT_RETRY_MS
      console.warn('[i18n] plugin consent words failed to load', error)
      const timedOut = error instanceof OptionalModuleError && !error.reloadRequired
      if (timedOut && consentAutoRetries < CONSENT_AUTO_RETRIES) {
        consentAutoRetries++
        // The timer may fire a little before the pause's end by the clock.
        setTimeout(() => {
          consentRetryAfter = 0
          retryConsentMessages()
        }, CONSENT_RETRY_MS)
      }
    })
    .finally(() => {
      consentRetrying = false
    })
}
export const i18n = createI18n({
  legacy: false,
  locale: DEFAULT_LOCALE as string,
  fallbackLocale: DEFAULT_LOCALE,
  // Shallow copies: the consent words are added at the top level of a
  // dictionary, never into the imported language pack itself.
  messages: { 'zh-CN': { ...zhCN } } as Record<string, typeof zhCN>,
  // Safety net for a consent word asked for before its words have loaded
  // (the plugin pages and actions load them first, see
  // ensurePluginConsentMessages): load them, and the reactive text follows.
  missing: (locale, key) => {
    if (key.startsWith(CONSENT_PREFIX) && !hasConsentMessages(locale)) retryConsentMessages()
    // A missing handler replaces vue-i18n's own not-found warning.
    else if (import.meta.env.DEV) console.warn(`[i18n] Not found '${key}' key in '${locale}' locale messages.`)
  },
})
let generation = 0
let initialized = false
let failedPersist = true

// The consent words are not in any language pack (pluginConsentBundles.ts).
// Once something has asked for them, every dictionary committed from then on
// carries them, so that a language switch never drops them.
let consentWanted = false
function hasConsentMessages(locale: string) {
  return Object.hasOwn(i18n.global.getLocaleMessage(locale), 'pluginConsent')
}
/** Loads the consent words of the current language (and, in the background,
 * of the fallback language). Await it before showing a consent word outside
 * a plugin page. */
export async function ensurePluginConsentMessages(): Promise<void> {
  consentWanted = true
  const current = i18n.global.locale.value as AppLocale
  const loads = new Map(
    [...new Set([current, DEFAULT_LOCALE])]
      .filter((locale) => !hasConsentMessages(locale))
      .map((locale) => [locale, mergeConsentMessages(locale)] as const)
  )
  // A load not awaited below must not end as an unhandled rejection.
  for (const load of loads.values()) load.catch(() => {})
  // The current language's words are all a page needs; the fallback words
  // only stand in for them, so they are waited for only when those failed.
  const own = loads.get(current)
  if (!own || (await own.then(() => true, () => false))) return
  // Settle every language before failing: the fallback words may still
  // arrive after the current language's failed, and a one-shot message
  // (messageKeyReady) should then show them rather than the key.
  const results = await Promise.allSettled(loads.values())
  const reasons = results.flatMap((result) => (result.status === 'rejected' ? [result.reason] : []))
  // A timeout is retried later (retryConsentMessages), a failed import is
  // not: report a timeout when one language timed out, whatever the other did.
  const timeout = reasons.find((reason) => reason instanceof OptionalModuleError && !reason.reloadRequired)
  if (reasons.length) throw timeout ?? reasons[0]
}
async function mergeConsentMessages(locale: AppLocale) {
  const messages = await loadPluginConsentMessages(locale)
  // A language switch may have committed this dictionary meanwhile.
  if (!hasConsentMessages(locale)) i18n.global.mergeLocaleMessage(locale, { pluginConsent: messages })
}
/** How long anything waits for the consent words before going on without
 * them: the plugin pages (router), one-shot messages and a language switch.
 * The load itself goes on, and the missing handler fills the words in. */
export const CONSENT_GATE_MS = 3000
export async function withinConsentGate<T>(work: Promise<T>, otherwise: T): Promise<T> {
  let timer: ReturnType<typeof setTimeout> | undefined
  try {
    return await Promise.race([
      work,
      new Promise<T>((resolve) => {
        timer = setTimeout(() => resolve(otherwise), CONSENT_GATE_MS)
      }),
    ])
  } finally {
    clearTimeout(timer)
  }
}
/** Returns the key once its words are there, or after CONSENT_GATE_MS: the
 * consent words load on demand. Await it before a one-shot message
 * (ElMessage, a notification title) translates a key that may name a
 * consent word. */
export async function messageKeyReady(key: string): Promise<string> {
  if (key.startsWith(CONSENT_PREFIX))
    await withinConsentGate(ensurePluginConsentMessages().catch(() => {}), undefined)
  return key
}
/** te() for a consent word, for labels that fall back to a raw id. te() never
 * calls the missing handler, so the current language's words are asked for
 * here, even when te() finds the word in the fallback language. */
export function hasConsentWord(key: string): boolean {
  if (!hasConsentMessages(i18n.global.locale.value)) retryConsentMessages()
  return i18n.global.te(key)
}
async function applySetting(setting: LocaleSetting, persist: boolean): Promise<boolean> {
  if (setting !== 'auto' && !SUPPORTED_LOCALES.includes(setting)) return false
  const seq = ++generation
  const target = setting === 'auto' ? resolveLocaleFromBrowser() : setting
  localeLoadState.pending = setting
  localeLoadState.error = null
  localeLoadState.failedSetting = null
  localeLoadState.reloadRequired = false
  try {
    // A failed or slow consent load does not hold the language back: the
    // dictionary is committed without those words, which a slow load merges
    // when it ends; after a failure the missing handler retries them.
    // Words that come after the gate: kept for this switch's commit if it has
    // not happened yet, else merged when they come, if the switch committed
    // and they are still missing (no render or retry needed).
    let arrived: Awaited<ReturnType<typeof loadPluginConsentMessages>> | null = null
    const consentFor = () => {
      const load = loadPluginConsentMessages(target)
      load.then(
        (messages) => {
          arrived = messages
          if (i18n.global.locale.value === target && !hasConsentMessages(target))
            i18n.global.mergeLocaleMessage(target, { pluginConsent: messages })
        },
        () => {}
      )
      return withinConsentGate(load.catch(() => null), null)
    }
    const triedConsent = consentWanted
    const [bundle, firstConsent] = await Promise.all([
      target === DEFAULT_LOCALE
        ? { messages: zhCN, element: zhCnElement }
        : loadLocaleBundle(target as Exclude<AppLocale, 'zh-CN'>),
      triedConsent ? consentFor() : null,
    ])
    if (seq !== generation) return false
    // The consent words may have been asked for while the pack was loading.
    // No await unless they were: one would let that request slip past. A load
    // that already failed is not repeated here (the missing handler retries),
    // so a switch waits for at most one consent gate.
    let consent = firstConsent
    if (!triedConsent && consentWanted) {
      consent = await consentFor()
      if (seq !== generation) return false
    }
    // Without fresh words, take late ones or those the dictionary already has.
    consent ??= arrived ?? (i18n.global.getLocaleMessage(target) as { pluginConsent?: typeof consent }).pluginConsent ?? null
    const messages = consent ? { ...bundle.messages, pluginConsent: consent } : { ...bundle.messages }
    // One synchronous commit. No visible locale changes before BOTH app and
    // Element dictionaries are ready; Vue batches their reactive consumers.
    i18n.global.setLocaleMessage(target, messages as typeof zhCN)
    elementLocale.value = bundle.element
    i18n.global.locale.value = target
    appliedSetting.value = setting
    document.documentElement.lang = target
    if (persist) {
      try {
        localStorage.setItem('locale', setting)
      } catch {
        /* session-only preference */
      }
    }
    return true
  } catch (error) {
    if (seq !== generation) return false
    localeLoadState.error = error instanceof Error ? error.message : String(error)
    localeLoadState.failedSetting = setting
    localeLoadState.reloadRequired = error instanceof OptionalModuleError && error.reloadRequired
    failedPersist = persist
    return false
  } finally {
    if (seq === generation) localeLoadState.pending = null
  }
}

/** Invoked once from main, without awaiting before mount. Startup failure keeps
 * the persisted preference so the user can retry instead of silently losing it. */
export function initializeLocale(): Promise<boolean> | undefined {
  if (initialized) return
  initialized = true
  return applySetting(initialSetting, reloadRetry !== null)
}
export function setLocale(setting: LocaleSetting): Promise<boolean> {
  return applySetting(setting, true)
}
export function retryLocale(): Promise<boolean> {
  return localeLoadState.failedSetting === null
    ? Promise.resolve(false)
    : applySetting(localeLoadState.failedSetting, failedPersist)
}
/** Explicit user action only. Keep the failed target in a one-shot tab-local
 * record; durable preferences are still committed only after a successful load. */
export function reloadLocalePage() {
  try {
    if (localeLoadState.failedSetting !== null)
      sessionStorage.setItem(RETRY_KEY, localeLoadState.failedSetting)
  } catch {
    /* storage denied: normal reload can still recover the saved locale */
  }
  window.location.reload()
}

/** Applied preference, not an uncommitted in-flight selection. */
export function getLocaleSetting(): LocaleSetting {
  return appliedSetting.value
}
export function getLocale(): AppLocale {
  const value = i18n.global.locale.value
  return SUPPORTED_LOCALES.includes(value as AppLocale) ? (value as AppLocale) : DEFAULT_LOCALE
}
