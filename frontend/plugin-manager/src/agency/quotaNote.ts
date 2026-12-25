/** That little is left of the account a familiar works with: said over its input until the user put it away, or it is full again. */
import { computed } from 'vue'
import type { ComputedRef } from 'vue'
import { useLocalStorage } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { shareWords } from './board/numbers'
import type { SessionMeter } from './board/types'
import type { SessionRow } from './journal/types'
import { kindOf } from './kinds'
import { useAgencyStore } from './store'
import { strong } from './strong'
import { backWords, hoursOf, leftIn, lowMeter, paysBeside, signInName } from './summon/accounts'
import { useNow } from './useNow'
import type { Words } from './words'

/** Which were put away, and until when. Of the account, not of one conversation: the others that work with it are as quiet then. */
const SEEN = 'neko-agency-quota-seen'

export function useQuotaNote(meter: () => SessionMeter | null, row: () => SessionRow | null, words: Words): { said: ComputedRef<string>; seen: () => void } {
  const { t } = words
  const { locale } = useI18n()
  const store = useAgencyStore()
  const now = useNow()
  const put = useLocalStorage<Record<string, number>>(SEEN, {})
  const own = computed(() => meter()?.allowance?.own ?? null)
  // (Full again while nothing new was read of it, there is nothing to say.)
  const low = computed(() => (now.value && own.value ? lowMeter(own.value) : null))
  const key = computed(() => `${meter()?.kind}/${own.value?.id}`)
  const said = computed(() => {
    // Stopped by it already, it says so itself, with what can be done about it.
    if (!own.value || !low.value || row()?.commission?.stuck_on_runtime?.code?.startsWith('account_') || (put.value[key.value] ?? 0) > now.value) return ''
    const kind = meter()!.kind
    const called = store.several.has(kind) ? signInName(own.value, words) : kindOf(kind).full ?? kind
    // Beside Chinese or Japanese, a word in Latin letters stands a little apart.
    const name = strong(called) + (/^(zh|ja)/.test(locale.value) && /[\w.)]$/.test(called) ? ' ' : '')
    const left = leftIn(low.value)
    const about = left ? t(hoursOf(low.value.window) === 168 ? 'kinds.low.week' : 'kinds.low.plain', { name, left: strong(shareWords(left / 100, locale.value)) }) : t(paysBeside(own.value) ? 'kinds.low.extra' : 'kinds.low.out', { name })
    return low.value.resets_at ? t('kinds.low.back', { said: about, when: backWords(low.value.resets_at, words, now.value) }) : about
  })
  function seen() {
    if (!low.value) return
    const until = low.value.resets_at ?? now.value + (hoursOf(low.value.window) || 24) * 3600
    put.value = { ...Object.fromEntries(Object.entries(put.value).filter(([, at]) => at > now.value)), [key.value]: until }
  }
  return { said, seen }
}
