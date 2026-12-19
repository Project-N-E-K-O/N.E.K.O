/**
 * The default texts of the hosted panel components (ui-kit/runtime.js), in the language of the
 * interface. They come with the panel renderer, which loads when a panel opens, and not with the
 * first screen. The panel's iframe cannot load a language pack, so it is handed the words of its
 * own language (uiKitBundle.ts).
 */
import type { AppLocale } from '@/i18n'
import type { HostedUiKitMessages } from '@/i18n/hosted-ui-kit/en-US'
import enUS from '@/i18n/hosted-ui-kit/en-US'
import es from '@/i18n/hosted-ui-kit/es'
import ja from '@/i18n/hosted-ui-kit/ja'
import ko from '@/i18n/hosted-ui-kit/ko'
import pt from '@/i18n/hosted-ui-kit/pt'
import ru from '@/i18n/hosted-ui-kit/ru'
import zhCN from '@/i18n/hosted-ui-kit/zh-CN'
import zhTW from '@/i18n/hosted-ui-kit/zh-TW'

const packs: Record<AppLocale, HostedUiKitMessages> = {
  'zh-CN': zhCN,
  'zh-TW': zhTW,
  'en-US': enUS,
  ja,
  ko,
  ru,
  es,
  pt,
}

/** The words of one language. A language we do not have, and any word one lacks, is English. */
export function uiKitWords(locale: string): HostedUiKitMessages {
  const own: Partial<HostedUiKitMessages> = Object.hasOwn(packs, locale) ? packs[locale as AppLocale] : {}
  const words = { ...enUS }
  for (const name of Object.keys(words) as (keyof HostedUiKitMessages)[]) words[name] = own[name] || words[name]
  return words
}
