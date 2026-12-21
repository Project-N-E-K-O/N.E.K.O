/**
 * The words of the knowledge base's pages that came with their redesign. Not in the main packs (the
 * first screen does not need them): they come with these pages, all eight languages together, and
 * are translated in a scope of their own that follows the console's language.
 */
import { useI18n } from 'vue-i18n'
import enUS from '@/i18n/knowledge-console/en-US'
import es from '@/i18n/knowledge-console/es'
import ja from '@/i18n/knowledge-console/ja'
import ko from '@/i18n/knowledge-console/ko'
import pt from '@/i18n/knowledge-console/pt'
import ru from '@/i18n/knowledge-console/ru'
import zhCN from '@/i18n/knowledge-console/zh-CN'
import zhTW from '@/i18n/knowledge-console/zh-TW'

export const KNOWLEDGE_CONSOLE_MESSAGES = { 'zh-CN': zhCN, 'zh-TW': zhTW, 'en-US': enUS, ja, ko, es, pt, ru }

/** `w(key, values)` for these pages' own words; call it in a component's setup. */
export function useKnowledgeWords() {
  const { t } = useI18n({
    useScope: 'local', inheritLocale: true, fallbackLocale: 'zh-CN', missingWarn: false, fallbackWarn: false,
    messages: KNOWLEDGE_CONSOLE_MESSAGES,
  })
  return { w: t }
}
