/**
 * The words of the plugins' Installed and Market tabs. Not in the main packs (the first screen
 * does not need them): they come with these pages, all eight languages together, and are
 * translated in a scope of their own that follows the console's language.
 */
import { useI18n } from 'vue-i18n'
import enUS from '@/i18n/plugin-console/en-US'
import es from '@/i18n/plugin-console/es'
import ja from '@/i18n/plugin-console/ja'
import ko from '@/i18n/plugin-console/ko'
import pt from '@/i18n/plugin-console/pt'
import ru from '@/i18n/plugin-console/ru'
import zhCN from '@/i18n/plugin-console/zh-CN'
import zhTW from '@/i18n/plugin-console/zh-TW'

export const PLUGIN_CONSOLE_MESSAGES = { 'zh-CN': zhCN, 'zh-TW': zhTW, 'en-US': enUS, ja, ko, es, pt, ru }

/** `w(key, values)` for these pages' own words; call it in a component's setup. */
export function usePluginConsoleWords() {
  const { t } = useI18n({
    useScope: 'local', inheritLocale: true, fallbackLocale: 'zh-CN', missingWarn: false, fallbackWarn: false,
    messages: PLUGIN_CONSOLE_MESSAGES,
  })
  return { w: t }
}
