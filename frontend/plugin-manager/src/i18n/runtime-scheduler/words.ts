import { useI18n } from 'vue-i18n'
import enUS from './en-US'
import es from './es'
import ja from './ja'
import ko from './ko'
import pt from './pt'
import ru from './ru'
import zhCN from './zh-CN'
import zhTW from './zh-TW'

export const runtimeSchedulerMessages = {
  'zh-CN': zhCN,
  'zh-TW': zhTW,
  'en-US': enUS,
  ja,
  ko,
  ru,
  es,
  pt,
} as const

export function useRuntimeSchedulerWords() {
  const { t: w } = useI18n({
    useScope: 'local',
    inheritLocale: true,
    fallbackLocale: 'en-US',
    missingWarn: false,
    fallbackWarn: false,
    messages: runtimeSchedulerMessages,
  })
  return { w }
}
