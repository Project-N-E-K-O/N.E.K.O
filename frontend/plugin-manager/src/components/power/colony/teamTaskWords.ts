/**
 * The words of the list a team shares and of the split of a team, for the components that show them.
 *
 * They are not in the power packs: the first screen would carry them in two languages (the fallback
 * and the active one) for something that is opened now and then. They come with these components,
 * which are loaded when the list or the split is opened, all eight languages together: a language
 * switch while one is open then needs nothing more. The components translate them in a scope of
 * their own that follows the page's language; everything else they say comes from the power packs.
 */
import { inject, provide } from 'vue'
import type { InjectionKey } from 'vue'
import { useI18n } from 'vue-i18n'
import enUS from '@/i18n/team-tasks/en-US'
import es from '@/i18n/team-tasks/es'
import ja from '@/i18n/team-tasks/ja'
import ko from '@/i18n/team-tasks/ko'
import pt from '@/i18n/team-tasks/pt'
import ru from '@/i18n/team-tasks/ru'
import zhCN from '@/i18n/team-tasks/zh-CN'
import zhTW from '@/i18n/team-tasks/zh-TW'

/** Every language, under the one key the components ask for (`teamTasks.<word>`). */
export const TEAM_TASK_MESSAGES = {
  'zh-CN': { teamTasks: zhCN }, 'zh-TW': { teamTasks: zhTW }, 'en-US': { teamTasks: enUS },
  ja: { teamTasks: ja }, ko: { teamTasks: ko }, es: { teamTasks: es }, pt: { teamTasks: pt }, ru: { teamTasks: ru },
}

type Translate = (key: string, named?: Record<string, unknown>) => string
const WORDS: InjectionKey<Translate> = Symbol('team task words')

/**
 * Return what translates the words of the list, in the page's language (Chinese where the page
 * speaks one these do not have), and hand it to the components inside (`injectTeamTaskWords`).
 */
export function useTeamTaskWords(): Translate {
  const { t } = useI18n({
    useScope: 'local', inheritLocale: true, fallbackLocale: 'zh-CN', messages: TEAM_TASK_MESSAGES,
    missingWarn: false, fallbackWarn: false,
  })
  const words = ((key: string, named?: Record<string, unknown>) => (named ? t(key, named) : t(key))) as Translate
  provide(WORDS, words)
  return words
}

/** Return what the component around this one translates the words of the list with. */
export function injectTeamTaskWords(): Translate {
  const words = inject(WORDS, null)
  return words ?? useTeamTaskWords()
}
