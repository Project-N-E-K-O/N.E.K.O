<template>
  <article class="kcard" :data-kind="kind.kind">
    <header class="kcard__head">
      <h4>{{ names.full ?? t('kind.house') }}</h4><KindTag :kind="kind.kind" class="kcard__tag" />
      <span class="kcard__sum">{{ kind.requests === null ? t('board.usage.untold') : t('board.usage.sum', { requests: requestWords(kind.requests, locale, words), amount: amountWords(kind.tokens ?? 0, locale) }) }}</span>
    </header>
    <div class="kcard__body">
      <div class="kcard__done">
        <p class="kcard__name kcard__facts"><span v-for="fact in facts" :key="fact">{{ fact }}</span></p>
        <div class="kcard__cells"><button v-for="task in tasks" :key="task.id" type="button" class="cell" :data-outcome="task.outcome" :disabled="!task.session_id" :aria-label="wordsOf(task)" :title="wordsOf(task)" @click="task.session_id && emit('go', task.session_id)" /></div>
        <DailyGauge v-if="daily" class="kcard__daily" :daily="daily" />
      </div>
      <div v-if="kind.requests" class="kcard__days">
        <p class="kcard__name">{{ t('board.usage.perDay') }}</p>
        <div class="bars" role="img" :aria-label="perDay.map((day) => `${day.name} ${amountWords(day.tokens, locale)}`).join('，')">
          <span v-for="day in perDay" :key="day.day" class="bars__one" :title="`${day.name} · ${amountWords(day.tokens, locale)}`"><i :style="{ height: `${day.share * 100}%` }" /><b>{{ day.tag }}</b></span>
        </div>
      </div>
    </div>
  </article>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import DailyGauge from './DailyGauge.vue'
import { dayWords, weekdayWords } from './days'
import { amountWords, requestWords, shareOf, shareWords } from './numbers'
import type { DailyAllowance, UsageDay, UsageKind } from './types'
import KindTag from '../components/KindTag.vue'
import { momentWords } from '../format'
import { kindOf } from '../kinds'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** One kind of familiar: how its things went, a square for each, and what it used day by day. */
const props = withDefaults(defineProps<{ kind: UsageKind; days: readonly UsageDay[]; daily?: DailyAllowance | null }>(), { daily: null })
const emit = defineEmits<{ go: [session: string] }>()
const words = useWords()
const { t } = words
const { locale } = useI18n()
const now = useNow()
const names = computed(() => kindOf(props.kind.kind))
const tasks = computed(() => [...props.kind.recent].sort((a, b) => a.at - b.at))
const success = computed(() => {
  const { done, failed } = props.kind.outcomes
  return done + failed ? done / (done + failed) : null
})
const wordsOf = (task: UsageKind['recent'][number]) => `${task.title} · ${t(`board.usage.outcomes.${task.outcome}`)} · ${momentWords(task.at, now.value, locale.value)}`
const perDay = computed(() => {
  const amounts = props.days.map((day) => ({ day: day.day, name: dayWords(day.day, props.days, locale.value, words), tokens: day.kinds[props.kind.kind]?.tokens ?? 0 }))
  const most = Math.max(1, ...amounts.map((day) => day.tokens))
  // Under a bar there is room for three characters: where “yesterday” is longer, the day of the week stands there as for the others.
  return amounts.map((day) => ({ ...day, tag: day.name.length > 3 ? weekdayWords(day.day, locale.value) : day.name, share: day.tokens / most }))
})
const money = computed(() => (props.kind.cost ? new Intl.NumberFormat(locale.value, { style: 'currency', currency: props.kind.cost.currency }).format(props.kind.cost.amount) : ''))
const facts = computed(() => [
  success.value === null ? t('board.usage.noTasks') : t('board.usage.success', { share: shareWords(success.value, locale.value) }),
  ...(props.kind.read && props.kind.cached !== null ? [t('board.usage.reused', { share: shareWords(shareOf(props.kind.cached, props.kind.read), locale.value) })] : []),
  ...(props.kind.cost ? [t('board.usage.cost', { amount: money.value })] : []),
])
</script>

<style scoped>
.kcard { padding: 18px 22px 20px; border-radius: var(--nk-r-card); background: var(--nk-card); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
.kcard__head { display: flex; align-items: baseline; gap: 10px; min-width: 0; }
.kcard h4 { margin: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-page-title-track); }
.kcard__tag { flex: none; align-self: center; position: static; }
.kcard__sum { margin-inline-start: auto; flex: none; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.kcard__body { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 280px); gap: 6px 36px; margin-top: 12px; }
.kcard__name { margin: 0 0 10px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.kcard__cells { display: flex; flex-wrap: wrap; gap: 4px; }
.cell { position: relative; width: 16px; height: 16px; padding: 0; border: 0; border-radius: 5px; background: var(--nk-groove); cursor: pointer; }
.cell:disabled { cursor: default; }
.cell:not(:disabled):hover { outline: 1.5px solid var(--nk-ink-2); outline-offset: 1px; }
.cell[data-outcome="done"] { background: var(--nk-primary); }
/* Not by its color alone: a stroke through it as well. */
.cell[data-outcome="failed"] { background: linear-gradient(135deg, transparent calc(50% - 1px), var(--nk-surface-solid) 0, var(--nk-surface-solid) calc(50% + 1px), transparent 0), var(--nk-danger); }
.bars { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); column-gap: 8px; height: 68px; }
.bars__one { display: grid; grid-template-rows: minmax(0, 1fr) auto; row-gap: 5px; }
.bars__one i { align-self: end; width: min(100%, 22px); min-height: 1px; margin-inline: auto; border-radius: 4px 4px 0 0; background: var(--nk-primary); }
.bars__one b { overflow: hidden; text-align: center; white-space: nowrap; color: var(--nk-ink-3); font: var(--nk-type-note); font-size: 11px; line-height: 1.3; letter-spacing: 0; }
.kcard__facts { display: flex; flex-wrap: wrap; gap: 0 20px; }
.kcard__daily { max-width: 420px; margin-top: 18px; }
</style>
