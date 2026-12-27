/** The days of the usage page: their names, their hours, how deep the color of one is. */
import type { UsageDay, UsageOverview } from './types'
import type { Words } from '../words'

/** `2026-12-24` at noon where the user is: a day of the calendar, whatever the clock does in it. */
const noonOf = (day: string) => {
  const [year, month, date] = day.split('-').map(Number)
  return new Date(year!, month! - 1, date!, 12)
}
const weekday = new Map<string, Intl.DateTimeFormat>()
export const weekdayWords = (day: string, locale: string, style: 'short' | 'long' = 'short') => {
  const key = `${locale}:${style}`
  const format = weekday.get(key) ?? new Intl.DateTimeFormat(locale, { weekday: style })
  weekday.set(key, format)
  return format.format(noonOf(day))
}
export const dateWords = (day: string, locale: string) => noonOf(day).toLocaleDateString(locale, { month: 'numeric', day: 'numeric' })
/** Today and yesterday by their names, the others by the day of the week. `days`: all that are shown, the last is today. */
export function dayWords(day: string, days: readonly UsageDay[], locale: string, { t }: Pick<Words, 't'>, style: 'short' | 'long' = 'short'): string {
  const back = days.length - 1 - days.findIndex((each) => each.day === day)
  return back === 0 ? t('board.usage.today_') : back === 1 ? t('board.usage.yesterday') : weekdayWords(day, locale, style)
}
export type DayPart = 'night' | 'morning' | 'noon' | 'afternoon' | 'evening'
export const partOf = (hour: number): DayPart => (hour < 6 ? 'night' : hour < 11 ? 'morning' : hour < 13 ? 'noon' : hour < 18 ? 'afternoon' : 'evening')

/** At the head of a sentence: most languages with letters write the days of the week small. */
export const heading = (words: string, locale: string) => words.charAt(0).toLocaleUpperCase(locale) + words.slice(1)

/** A title inside a sentence of hers: so much of it that the sentence stays on one line. A character of Chinese takes the room of two. */
export function brief(title: string, locale: string, room = 18): string {
  const letters = [...new Intl.Segmenter(locale).segment(title.trim())].map(({ segment }) => segment)
  let taken = 0
  const kept = letters.findIndex((letter) => (taken += letter.charCodeAt(0) > 0x2e80 ? 2 : 1) > room)
  // Not in the middle of a clause that has only begun.
  return kept < 0 ? letters.join('') : `${letters.slice(0, kept).join('').replace(/[\s,，、。.;；:：]+\S{0,3}$/u, '')}…`
}

export type Measure = 'requests' | 'tokens'
/**
 * How deep each hour is, 0 (nothing) to 5. By rank among the hours in which something was used, not by amount: one hour with
 * ten times as much as any other would leave all the rest in the palest color.
 */
export function depthsOf(days: readonly UsageDay[], measure: Measure): number[][] {
  const used = [...new Set(days.flatMap((day) => day.hours.map((hour) => hour[measure])).filter((amount) => amount > 0))].sort((a, b) => a - b)
  const steps = Math.min(5, used.length)
  const depth = new Map(used.map((amount, index) => [amount, 5 - steps + 1 + Math.floor((index / used.length) * steps)]))
  return days.map((day) => day.hours.map((hour) => depth.get(hour[measure]) ?? 0))
}
export const sumOf = (day: UsageDay, measure: Measure) => day.hours.reduce((sum, hour) => sum + hour[measure], 0)

/** How the days shown compare with as many before them. */
export function againstBefore({ total, before }: Pick<UsageOverview, 'total' | 'before'>): 'nothing' | 'first' | 'more' | 'less' | 'same' {
  if (!total.requests) return 'nothing'
  if (!before.requests) return 'first'
  const ratio = before.tokens ? total.tokens / before.tokens : 1
  return ratio > 1.15 ? 'more' : ratio < 0.85 ? 'less' : 'same'
}
