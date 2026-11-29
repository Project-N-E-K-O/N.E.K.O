import type { AppLocale } from './index'
import { retryableModule } from '@/utils/retryableModule'

type Messages = Record<string, unknown>
// The consent words are needed on the plugin pages and by a few plugin
// actions only, so no language pack carries them: each language loads its
// own module on first use. Explicit dynamic imports, one per language, so
// that no glob or barrel pulls the other languages along (see localeBundles.ts).
const loaders: Record<AppLocale, () => Promise<Messages>> = {
  'zh-CN': retryableModule(async () => (await import('./plugin-consent/zh-CN')).default),
  'zh-TW': retryableModule(async () => (await import('./plugin-consent/zh-TW')).default),
  'en-US': retryableModule(async () => (await import('./plugin-consent/en-US')).default),
  ja: retryableModule(async () => (await import('./plugin-consent/ja')).default),
  ko: retryableModule(async () => (await import('./plugin-consent/ko')).default),
  ru: retryableModule(async () => (await import('./plugin-consent/ru')).default),
  es: retryableModule(async () => (await import('./plugin-consent/es')).default),
  pt: retryableModule(async () => (await import('./plugin-consent/pt')).default),
}

export function loadPluginConsentMessages(locale: AppLocale): Promise<Messages> {
  return loaders[locale]()
}
