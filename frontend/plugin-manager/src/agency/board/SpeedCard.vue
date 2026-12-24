<template>
  <MeterCard
    :title="t('board.speed.title')" :big="now ? rateWords(now.rate, locale) : t('board.unknown')" :unit="now ? t('board.perSecond') : ''"
    :side="speed?.turn ? `${t('board.speed.turn')} ${rateWords(speed.turn.rate, locale)}` : ''" data-testid="speed-card" @usage="emit('usage')"
  >
    <p v-if="!speed" class="none">{{ t('board.untold') }}</p>
    <template v-else>
      <PartRows v-if="spent.length" :parts="spent" :say="(seconds) => spanWords(seconds, words)" />
      <dl v-if="speed.first_output_ms !== null" class="wait">
        <div><dt>{{ t('board.speed.first') }}</dt><dd>{{ t('board.speed.firstNow', { span: spanWords(speed.first_output_ms / 1000, words) }) }}<small v-if="speed.first_output_avg_ms !== null"> · {{ t('board.speed.firstAverage', { span: spanWords(speed.first_output_avg_ms / 1000, words) }) }}</small></dd></div>
      </dl>
      <div v-if="speed.recent.length > 1" class="recent">
        <h3>{{ t('board.speed.recent', { count: speed.recent.length }) }}</h3>
        <TrendLine :label="t('board.speed.rate')" :values="speed.recent.map((each) => each.rate)" color="var(--nk-primary)" :say="(rate) => rateWords(rate, locale)" :hot="hot" @hot="hot = $event" />
        <TrendLine :label="t('board.speed.reused')" :values="speed.recent.map((each) => each.reused)" :most="1" color="var(--nk-cat-1)" :say="(share) => shareWords(share, locale)" :hot="hot" @hot="hot = $event" />
      </div>
    </template>
  </MeterCard>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import MeterCard from './MeterCard.vue'
import PartRows from './PartRows.vue'
import type { Part } from './PartRows.vue'
import TrendLine from './TrendLine.vue'
import { rateWords, shareWords } from './numbers'
import type { MeterSpeed } from './types'
import { spanWords } from '../format'
import { useWords } from '../words'

/** How fast it writes, what it waited for, and how the last few requests went. */
const props = defineProps<{ speed: MeterSpeed | null }>()
const emit = defineEmits<{ usage: [] }>()
const words = useWords()
const { t } = words
const { locale } = useI18n()
const now = computed(() => props.speed?.last ?? props.speed?.turn ?? null)
const hot = ref<number | null>(null)
const spent = computed<Part[]>(() => {
  const { thinking_seconds: thinking, doing_seconds: doing } = props.speed ?? {}
  if (thinking == null || doing == null || !(thinking + doing)) return []
  return [
    { key: 'thinking', label: t('board.speed.thinking'), color: 'main', amount: thinking },
    { key: 'doing', label: t('board.speed.doing'), color: '2', amount: doing },
  ]
})
</script>

<style scoped>
.none { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.wait { margin: 14px 0 0; padding-top: 12px; border-top: 1px solid var(--nk-line); }
.wait > div { display: flex; align-items: baseline; justify-content: space-between; min-height: 22px; }
.wait dt { color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.wait dd { margin: 0; color: var(--nk-ink); font: var(--nk-type-value); letter-spacing: 0; }
.wait small { color: var(--nk-ink-2); font: inherit; font-weight: 400; }
.recent { margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--nk-line); }
.recent h3 { margin: 0 0 4px; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
