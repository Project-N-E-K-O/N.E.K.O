/**
 * The words of a plugin's own page, the plugin diagnosis page and the permission overview. Not in
 * the main packs (the first screen does not need them): they come with these pages, all eight
 * languages together, and are translated in a scope of their own that follows the console's language.
 */
import { usePageWords } from '@/i18n/pageWords'
import enUS from '@/i18n/plugin-detail/en-US'
import es from '@/i18n/plugin-detail/es'
import ja from '@/i18n/plugin-detail/ja'
import ko from '@/i18n/plugin-detail/ko'
import pt from '@/i18n/plugin-detail/pt'
import ru from '@/i18n/plugin-detail/ru'
import zhCN from '@/i18n/plugin-detail/zh-CN'
import zhTW from '@/i18n/plugin-detail/zh-TW'

export const PLUGIN_DETAIL_MESSAGES = { 'zh-CN': zhCN, 'zh-TW': zhTW, 'en-US': enUS, ja, ko, es, pt, ru }

/** `d(key, values)` for these pages' own words; call it in a component's setup. */
export function usePluginDetailWords() {
  return { d: usePageWords(PLUGIN_DETAIL_MESSAGES) }
}
