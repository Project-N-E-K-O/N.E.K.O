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
import findEnUS from '@/i18n/agency-find/en-US'
import findEs from '@/i18n/agency-find/es'
import findJa from '@/i18n/agency-find/ja'
import findKo from '@/i18n/agency-find/ko'
import findPt from '@/i18n/agency-find/pt'
import findRu from '@/i18n/agency-find/ru'
import findZhCN from '@/i18n/agency-find/zh-CN'
import findZhTW from '@/i18n/agency-find/zh-TW'
import kindsEnUS from '@/i18n/agency-kinds/en-US'
import kindsEs from '@/i18n/agency-kinds/es'
import kindsJa from '@/i18n/agency-kinds/ja'
import kindsKo from '@/i18n/agency-kinds/ko'
import kindsPt from '@/i18n/agency-kinds/pt'
import kindsRu from '@/i18n/agency-kinds/ru'
import kindsZhCN from '@/i18n/agency-kinds/zh-CN'
import kindsZhTW from '@/i18n/agency-kinds/zh-TW'
import outsideEnUS from '@/i18n/agency-outside/en-US'
import outsideEs from '@/i18n/agency-outside/es'
import outsideJa from '@/i18n/agency-outside/ja'
import outsideKo from '@/i18n/agency-outside/ko'
import outsidePt from '@/i18n/agency-outside/pt'
import outsideRu from '@/i18n/agency-outside/ru'
import outsideZhCN from '@/i18n/agency-outside/zh-CN'
import outsideZhTW from '@/i18n/agency-outside/zh-TW'

export const AGENCY_WORDS = {
  'zh-CN': { ...zhCN, rail: findZhCN, kinds: kindsZhCN, outside: outsideZhCN }, 'zh-TW': { ...zhTW, rail: findZhTW, kinds: kindsZhTW, outside: outsideZhTW },
  'en-US': { ...enUS, rail: findEnUS, kinds: kindsEnUS, outside: outsideEnUS }, ja: { ...ja, rail: findJa, kinds: kindsJa, outside: outsideJa },
  ko: { ...ko, rail: findKo, kinds: kindsKo, outside: outsideKo }, ru: { ...ru, rail: findRu, kinds: kindsRu, outside: outsideRu },
  es: { ...es, rail: findEs, kinds: kindsEs, outside: outsideEs }, pt: { ...pt, rail: findPt, kinds: kindsPt, outside: outsidePt },
} as const

export interface Words {
  t: (key: string, values?: Record<string, unknown>) => string
  /** With how many: `{count}` is the number, and the form of the word goes by it. */
  n: (key: string, count: number, values?: Record<string, unknown>) => string
  has: (key: string) => boolean
  /** A sentence in which something stands out: between `**` in our own words, never in what is put into them. */
  said: (key: string, values?: Record<string, unknown>, count?: number) => Said[]
}
/** A piece of a sentence. */
export interface Said {
  text: string
  strong: boolean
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

/** Stands for an asterisk of a value while the sentence is taken apart. */
/** Stands for an asterisk of a name's own: a character that none of the names has. */
function starFor(values: readonly string[]): string {
  let code = 0xe000
  while (values.some((value) => value.includes(String.fromCharCode(code)))) code += 1
  return String.fromCharCode(code)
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
  const t: Words['t'] = (key, values) => composer.t(key, values ?? {})
  const n: Words['n'] = (key, count, values) => composer.t(key, { ...values, count, n: count }, { plural: count })
  return {
    t,
    n,
    has: (key) => composer.te(key),
    said(key, values = {}, count) {
      // A name may have asterisks of its own: those are not ours.
      const star = starFor(Object.values(values).map(String))
      const kept = Object.fromEntries(Object.entries(values).map(([name, value]) => [name, String(value).replaceAll('*', star)]))
      return (count === undefined ? t(key, kept) : n(key, count, kept)).split('**')
        .map((text, at) => ({ text: text.replaceAll(star, '*'), strong: at % 2 === 1 })).filter((piece) => piece.text)
    },
  }
}
/** For the window: makes them, and hands them to everything in it. */
export function provideWords(): Words {
  const words = make()
  provide(WORDS, words)
  return words
}
export const useWords = (): Words => inject(WORDS, null) ?? make()
