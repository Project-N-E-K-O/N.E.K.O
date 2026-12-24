<template>
  <div v-if="standing" class="daily" data-testid="daily-gauge">
    <GaugeRow :label="t('board.allowance.daily')" :value="shareWords(standing.share, locale)" :beside="standing.state === 'gone' ? '' : ` · ${t('board.pace.resets', { time: clockOf(daily.resets_at, locale) })}`" :share="standing.share" :pace="standing.elapsed" :said="said" />
    <dl v-if="parts" class="daily__parts">
      <div v-for="part in daily.parts" :key="part.of"><dt>{{ t(`board.allowance.parts.${part.of}`) }}</dt><dd>{{ t('board.of', { used: sayPart(part.of, part.used), limit: sayPart(part.of, part.limit) }) }}</dd></div>
    </dl>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import GaugeRow from './GaugeRow.vue'
import { amountWords, countWords, shareWords, standingOf } from './numbers'
import { clockOf, paceWords } from './pace'
import type { AllowancePart, DailyAllowance } from './types'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** What there is for a day, and whether it lasts. `parts`: with each of the things it is counted by. */
const props = withDefaults(defineProps<{ daily: DailyAllowance; parts?: boolean }>(), { parts: false })
const words = useWords()
const { t } = words
const { locale } = useI18n()
const now = useNow()
const standing = computed(() => standingOf(props.daily, now.value))
const said = computed(() => (standing.value ? paceWords(standing.value, props.daily, locale.value, words) : ''))
const sayPart = (of: AllowancePart, amount: number) => (of === 'requests' ? countWords(amount, locale.value) : amountWords(amount, locale.value))
</script>

<style scoped>
.daily { display: grid; row-gap: 10px; }
/* What it is counted by: parts of the line above, and set in under it. */
.daily__parts { display: grid; row-gap: 4px; margin: 0; padding-inline-start: 14px; border-inline-start: 1px solid var(--nk-line); }
.daily__parts > div { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; min-height: 20px; }
.daily__parts dt { color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.daily__parts dd { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
</style>
