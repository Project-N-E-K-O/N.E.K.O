/**
 * The agency's own words, in all eight languages, coming with its pages. The window asks for them
 * once and hands them on: a component of which there are hundreds does not keep a copy each.
 */
import { inject, provide } from 'vue'
import type { InjectionKey } from 'vue'
import { useI18n } from 'vue-i18n'
import enUS from '@/i18n/agency/en-US'
import es from '@/i18n/agency/es'
import ja from '@/i18n/agency/ja'
import ko from '@/i18n/agency/ko'
import pt from '@/i18n/agency/pt'
import ru from '@/i18n/agency/ru'
import zhCN from '@/i18n/agency/zh-CN'
import zhTW from '@/i18n/agency/zh-TW'
import kindsEnUS from '@/i18n/agency-kinds/en-US'
import kindsEs from '@/i18n/agency-kinds/es'
import kindsJa from '@/i18n/agency-kinds/ja'
import kindsKo from '@/i18n/agency-kinds/ko'
import kindsPt from '@/i18n/agency-kinds/pt'
import kindsRu from '@/i18n/agency-kinds/ru'
import kindsZhCN from '@/i18n/agency-kinds/zh-CN'
import kindsZhTW from '@/i18n/agency-kinds/zh-TW'

export const AGENCY_WORDS = {
  'zh-CN': { ...zhCN, kinds: kindsZhCN }, 'zh-TW': { ...zhTW, kinds: kindsZhTW }, 'en-US': { ...enUS, kinds: kindsEnUS }, ja: { ...ja, kinds: kindsJa },
  ko: { ...ko, kinds: kindsKo }, ru: { ...ru, kinds: kindsRu }, es: { ...es, kinds: kindsEs }, pt: { ...pt, kinds: kindsPt },
} as const

export interface Words {
  t: (key: string, values?: Record<string, unknown>) => string
  /** With how many: `{count}` is the number, and the form of the word goes by it. */
  n: (key: string, count: number, values?: Record<string, unknown>) => string
  has: (key: string) => boolean
}
const WORDS: InjectionKey<Words> = Symbol('the agency’s words')

/** Of `one | few | many`: which is said of a number in Russian. */
export function russianForm(count: number, forms: number): number {
  if (forms < 3) return count === 1 ? 0 : 1
  const ten = Math.abs(count) % 100
  const one = ten % 10
  if (ten > 10 && ten < 20) return 2
  if (one > 1 && one < 5) return 1
  return one === 1 ? 0 : 2
}

function make(): Words {
  const composer = useI18n({
    useScope: 'local', inheritLocale: true, fallbackLocale: 'zh-CN', missingWarn: false, fallbackWarn: false,
    messages: Object.fromEntries(Object.entries(AGENCY_WORDS).map(([locale, words]) => [locale, { ...words }])),
    pluralRules: { ru: russianForm },
  } as never) as unknown as {
    t: (key: string, values?: Record<string, unknown>, options?: { plural: number }) => string
    te: (key: string) => boolean
  }
  return {
    t: (key, values) => composer.t(key, values ?? {}),
    n: (key, count, values) => composer.t(key, { ...values, count, n: count }, { plural: count }),
    has: (key) => composer.te(key),
  }
}
/** For the window: makes them, and hands them to everything in it. */
export function provideWords(): Words {
  const words = make()
  provide(WORDS, words)
  return words
}
export const useWords = (): Words => inject(WORDS, null) ?? make()
