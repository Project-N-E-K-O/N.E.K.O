import type { Standing } from './numbers'
import { shareWords } from './numbers'
import type { DailyAllowance } from './types'
import type { Words } from '../words'

/** The time of day, as it is written where the user is: the day begins at `00:00`. */
export const clockOf = (at: number, locale: string) => new Date(at * 1000).toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })

/** In one sentence, whether what there is for a day lasts at the pace it is used. `short`: whether it does is said beside it already. */
export function paceWords(standing: Standing, daily: DailyAllowance, locale: string, { t }: Pick<Words, 't'>, short = false): string {
  if (standing.state === 'gone') {
    const again = t('board.pace.again', { time: clockOf(daily.resets_at, locale) })
    return short ? again : t('board.pace.gone', { again })
  }
  if (standing.state === 'fast' && standing.goneAt !== null) return t('board.pace.fast', { ahead: shareWords(standing.ahead, locale), time: clockOf(standing.goneAt, locale) })
  const pace = t(standing.state === 'slow' ? 'board.pace.slow' : 'board.pace.even')
  return short ? pace : t('board.pace.lasts', { pace })
}
