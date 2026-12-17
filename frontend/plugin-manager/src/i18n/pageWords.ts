/**
 * Words that come with a page instead of with the first screen: all eight languages together, in
 * the component's own scope, following the console's language.
 *
 * A component has one such scope. When two packs are asked for in one component (its own, and that
 * of something it uses in its setup), the second joins the first instead of being left out; their
 * top-level keys must differ.
 */
import { useI18n } from 'vue-i18n'

type Packs = Readonly<Record<string, object>>
/** The part of vue-i18n's composer used here (its own types are too deep for packs this size). */
interface PageComposer {
  t: (key: string, values?: Record<string, unknown>, plural?: number) => string
  getLocaleMessage?: (locale: string) => object
  setLocaleMessage?: (locale: string, messages: object) => void
}

export function usePageWords(packs: Packs) {
  const composer: PageComposer = useI18n({
    useScope: 'local', inheritLocale: true, fallbackLocale: 'zh-CN', missingWarn: false, fallbackWarn: false,
    // A copy: what joins below is this component's, not the pack's.
    messages: { ...packs },
  } as never) as unknown as PageComposer
  // A test's stand-in for `useI18n` has only `t`.
  if (composer.getLocaleMessage && composer.setLocaleMessage) {
    for (const [locale, pack] of Object.entries(packs)) {
      const here = composer.getLocaleMessage(locale)
      if (Object.keys(pack).some((key) => !(key in here))) {
        composer.setLocaleMessage(locale, { ...here, ...pack })
      }
    }
  }
  return composer.t
}
