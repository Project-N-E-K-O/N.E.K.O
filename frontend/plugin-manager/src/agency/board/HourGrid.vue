<template>
  <figure class="hours" data-testid="hour-grid">
    <figcaption class="hours__top">
      <div class="nk-tabs hours__by" role="group" :aria-label="t('board.usage.show')">
        <button type="button" :aria-pressed="measure === 'requests'" data-measure="requests" @click="measure = 'requests'">{{ t('board.usage.byRequests') }}</button>
        <button type="button" :aria-pressed="measure === 'tokens'" data-measure="tokens" @click="measure = 'tokens'">{{ t('board.usage.byAmount') }}</button>
      </div>
      <p class="hours__said" role="status">{{ said }}</p>
      <span class="hours__key" aria-hidden="true">{{ t('board.usage.little') }}<i v-for="depth in 5" :key="depth" :style="{ background: `var(--nk-heat-${depth})` }" />{{ t('board.usage.much') }}</span>
    </figcaption>
    <div class="hours__grid" role="group" tabindex="0" :aria-label="t('board.usage.span', { count: days.length })" @pointerover="point" @pointerleave="hot = null" @focus="hot ??= newest()" @blur="hot = null" @keydown="step">
      <template v-for="(day, at) in days" :key="day.day">
        <span class="hours__day" :class="{ 'is-hot': hot?.day === at }">{{ dayWords(day.day, days, locale, words) }}<small>{{ dateWords(day.day, locale) }}</small></span>
        <span class="hours__row" role="img" :aria-label="`${dayWords(day.day, days, locale, words, 'long')} ${say(sumOf(day, measure))}`">
          <i v-for="(hour, index) in day.hours" :key="index" :data-at="`${at}:${index}`" :class="{ 'is-later': at === days.length - 1 && index > nowHour, 'is-now': at === days.length - 1 && index === nowHour, 'is-hot': hot?.day === at && hot.hour === index }" :style="{ background: `var(--nk-heat-${depths[at]![index]})` }"><b v-if="star && star.day === day.day && star.hour === index" class="nk-star hours__peak" /></i>
        </span>
        <span class="hours__sum" :class="{ 'is-none': !sumOf(day, measure) }">{{ sumOf(day, measure) ? say(sumOf(day, measure)) : '' }}</span>
      </template>
      <span class="hours__axis" aria-hidden="true"><b v-for="hour in [0, 6, 12, 18]" :key="hour" :style="{ gridColumn: hour + 1 }">{{ hour }}</b></span>
    </div>
  </figure>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { dateWords, dayWords, depthsOf, sumOf } from './days'
import type { Measure } from './days'
import { amountWords, requestWords } from './numbers'
import type { UsageDay, UsageOverview } from './types'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** A row for each day, a square for each hour: the deeper, the more was used in it. `star`: the hour she speaks of, if she speaks of one. `hint`: said in place of how much it was, where nothing was used yet. */
const props = withDefaults(defineProps<{ days: readonly UsageDay[]; total: UsageOverview['total']; star?: { day: string; hour: number } | null; hint?: string }>(), { star: null, hint: '' })
const words = useWords()
const { t } = words
const { locale } = useI18n()
const now = useNow()
const measure = ref<Measure>('requests')
const depths = computed(() => depthsOf(props.days, measure.value))
const nowHour = computed(() => new Date(now.value * 1000).getHours())
const say = (amount: number) => (measure.value === 'requests' ? requestWords(amount, locale.value, words) : amountWords(amount, locale.value))
const hot = ref<{ day: number; hour: number } | null>(null)
const newest = () => ({ day: props.days.length - 1, hour: nowHour.value })
/** One line for all squares: how much in the one that is pointed at, or in all of them. */
const said = computed(() => {
  if (props.hint) return props.hint
  if (!hot.value) return t('board.usage.sum', { requests: requestWords(props.total.requests, locale.value, words), amount: amountWords(props.total.tokens, locale.value) })
  const day = props.days[hot.value.day]!
  const hour = day.hours[hot.value.hour]!
  const when = t('board.usage.cell', { day: dayWords(day.day, props.days, locale.value, words), hour: hot.value.hour })
  return `${when} · ${t('board.usage.sum', { requests: requestWords(hour.requests, locale.value, words), amount: amountWords(hour.tokens, locale.value) })}`
})
function point(event: PointerEvent) {
  const at = (event.target as HTMLElement).dataset?.at?.split(':').map(Number)
  if (at) hot.value = { day: at[0]!, hour: at[1]! }
}
const STEPS: Record<string, readonly [day: number, hour: number]> = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }
/** With the keys, from square to square. */
function step(event: KeyboardEvent) {
  const by = STEPS[event.key]
  if (!by) return
  event.preventDefault()
  const from = hot.value ?? newest()
  hot.value = { day: Math.min(props.days.length - 1, Math.max(0, from.day + by[0])), hour: Math.min(23, Math.max(0, from.hour + by[1])) }
}
</script>

<style scoped>
.hours { margin: 0; }
.hours__top { display: flex; align-items: center; gap: 18px; margin-bottom: 18px; }
.hours__by { flex: none; border-bottom: 0; }
:root .hours__by.nk-tabs > button { height: 34px; padding: 0 12px; font: var(--nk-type-hint); }
:root .hours__by.nk-tabs > button:first-child { margin-inline-start: -12px; }
:root .hours__by.nk-tabs > button::after { left: 12px; right: 12px; }
.hours__said { flex: 1; min-width: 0; margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-hint); font-variant-numeric: tabular-nums; letter-spacing: var(--nk-type-hint-track); }
.hours__key { display: inline-flex; flex: none; align-items: center; gap: 4px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.hours__key i { width: 12px; height: 12px; border-radius: 4px; }
.hours__key i:first-of-type { margin-inline-start: 6px; }
.hours__key i:last-of-type { margin-inline-end: 6px; }
.hours__grid { display: grid; grid-template-columns: max-content minmax(0, 1fr) max-content; align-items: center; column-gap: 18px; row-gap: 0; border-radius: var(--nk-r-ctl); }
.hours__day { display: inline-flex; align-items: baseline; gap: 8px; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); white-space: nowrap; }
.hours__day small { color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
.hours__day.is-hot { color: var(--nk-primary-ink); }
.hours__row { display: grid; grid-template-columns: repeat(24, minmax(0, 1fr)); }
/* The squares touch, so that the pointer is never between two; what is seen of each is smaller. */
.hours__row i { display: grid; place-items: center; height: var(--hour-h, 32px); border: 2px solid transparent; border-radius: 9px; background-clip: padding-box !important; }
.hours__row i.is-hot { border-color: var(--nk-ink-2); }
.hours__row i.is-later { opacity: .45; }
.hours__row i.is-now { box-shadow: inset 0 0 0 1.5px var(--nk-primary); }
.hours__peak { width: 14px; height: 14px; color: var(--nk-surface-solid); pointer-events: none; }
.hours__sum { color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); text-align: end; letter-spacing: 0; }
.hours__axis { grid-column: 2; display: grid; grid-template-columns: repeat(24, minmax(0, 1fr)); margin-top: 6px; color: var(--nk-ink-3); }
.hours__axis b { padding-inline-start: 2px; font: var(--nk-type-value); font-size: var(--nk-fs-xs); font-weight: 400; letter-spacing: 0; }
</style>
