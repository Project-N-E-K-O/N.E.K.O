<template>
  <MeterCard
    :title="t('board.allowance.title')" :big="big" :unit="allowance?.commission ? t('board.allowance.used') : ''" :side="!task && allowance?.own ? signInName(allowance.own, words) : allowance?.commission?.limit ? t('board.of', { used: say(allowance.commission.used), limit: say(allowance.commission.limit) }) : ''"
    data-testid="allowance-card" @usage="emit('usage')"
  >
    <div class="stack">
      <GaugeRow v-if="task && task.limit" :label="task.title" :value="t('board.allowance.left', { amount: say(Math.max(0, task.limit - task.used)) })" :share="shareOf(task.used, task.limit)" />
      <template v-else-if="!task && allowance?.own"><OwnGauges :own="allowance.own" /><p v-if="!own || !paysBeside(allowance.own)" class="none">{{ t(own ? 'kinds.low.stops' : 'kinds.low.unknown') }}</p></template>
      <p v-else class="none">{{ task ? t('board.allowance.noLimit') : t(allowance ? 'board.allowance.nothing' : 'board.untold') }}</p>
      <DailyGauge v-if="allowance?.daily" :daily="allowance.daily" parts />
    </div>
  </MeterCard>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import DailyGauge from './DailyGauge.vue'
import GaugeRow from './GaugeRow.vue'
import MeterCard from './MeterCard.vue'
import OwnGauges from './OwnGauges.vue'
import { amountWords, shareOf, shareWords } from './numbers'
import type { SessionMeter } from './types'
import { leftIn, paysBeside, signInName, tightest } from '../summon/accounts'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** How much is left: of what one thing may use, or of the account it works with, and of what there is for a day. */
const props = defineProps<{ allowance: SessionMeter['allowance'] }>()
const emit = defineEmits<{ usage: [] }>()
const words = useWords()
const { t } = words
const { locale } = useI18n()
const say = (amount: number) => amountWords(amount, locale.value)
const task = computed(() => props.allowance?.commission ?? null)
/** Of a kind that does not say what one thing used: what is left of the account it works with. */
const now = useNow()
const own = computed(() => (now.value && !task.value && props.allowance?.own ? tightest(props.allowance.own) : null))
const big = computed(() => (own.value ? shareWords(leftIn(own.value) / 100, locale.value) : !task.value ? t('board.unknown') : task.value.limit ? shareWords(shareOf(task.value.used, task.value.limit), locale.value) : say(task.value.used)))
</script>

<style scoped>
.stack { display: grid; row-gap: 18px; }
.none { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
</style>
