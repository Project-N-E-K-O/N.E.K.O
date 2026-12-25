/** Moments and spans as the agency says them. */
import type { Counted } from './journal/turns'
import type { Words } from './words'

/** How long ago, in one unit: a few minutes are "6 分", not "6 分 12 秒". */
export function agoWords(at: number, now: number, { t, n }: Pick<Words, 't' | 'n'>): string {
  const seconds = Math.max(0, now - at)
  if (seconds < 60) return t('time.now')
  if (seconds < 3600) return n('time.minutes', Math.floor(seconds / 60))
  if (seconds < 86400) return n('time.hours', Math.floor(seconds / 3600))
  return n('time.days', Math.floor(seconds / 86400))
}
/** How long something took: tenths of a second for what was short. */
export function spanWords(seconds: number, { t, n }: Pick<Words, 't' | 'n'>): string {
  const whole = Math.max(0, seconds)
  if (whole < 10) return n('time.seconds', Math.round(whole * 10) / 10)
  if (whole < 60) return n('time.seconds', Math.round(whole))
  if (whole < 3600) return t('time.minutesSeconds', { minutes: Math.floor(whole / 60), seconds: Math.floor(whole % 60) })
  return t('time.hoursMinutes', { hours: Math.floor(whole / 3600), minutes: Math.floor((whole % 3600) / 60) })
}
/** Of what goes on: `0:18`, `12:05`, `1:02:09`. */
export function clockWords(seconds: number): string {
  const whole = Math.max(0, Math.floor(seconds))
  const two = (value: number) => String(value).padStart(2, '0')
  const hours = Math.floor(whole / 3600)
  const minutes = Math.floor((whole % 3600) / 60)
  return hours ? `${hours}:${two(minutes)}:${two(whole % 60)}` : `${minutes}:${two(whole % 60)}`
}
/** What was done, in one line: `看了 4 个文件，搜了 2 次`. */
export function doneWords({ named, more }: { named: readonly Counted[]; more: boolean }, { t, n }: Pick<Words, 't' | 'n'>): string {
  const words = named.map(({ kind, count }) => n(`process.${kind}`, count)).join(t('process.and'))
  return more ? t('process.more', { list: words }) : words || t('process.none')
}
/** The time of day; with the day before it when that is not today. */
export function momentWords(at: number, now: number, locale: string): string {
  // Another program may not say when it was.
  if (at <= 0) return ''
  const then = new Date(at * 1000)
  const today = new Date(now * 1000)
  const time = then.toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit', hour12: false })
  return then.toDateString() === today.toDateString() ? time : `${then.toLocaleDateString(locale, { month: 'numeric', day: 'numeric' })} ${time}`
}
