<template>
  <!-- At the end of the line under the input: how much it remembers, how fast it is, how much is left. A kind that tells none of the three has none of them. -->
  <div v-if="meter && (meter.context || meter.speed || meter.allowance)" class="numbers" data-testid="small-numbers">
    <el-popover v-model:visible="shown.context.value" trigger="click" placement="top" :width="344" popper-class="agency-pop" :persistent="false" :popper-options="KEEP_IN">
      <template #reference>
        <button type="button" class="number" :aria-label="aloud.context" data-testid="number-context"><i class="nk-ring" :style="{ '--p': contextShare * 100 }" :data-tone="nearly ? 'high' : undefined" /><span class="nk-num"><template v-if="meter.context"><template v-for="(piece, at) in piecesOf(t('board.context.short', { share: strong(shareWords(contextShare, locale)) }))" :key="at"><template v-if="piece.strong">{{ piece.text }}</template><small v-else class="number__beside number__what">{{ piece.text }}</small></template></template><template v-else>{{ t('board.unknown') }}</template></span></button>
      </template>
      <ContextCard :session="session" :context="meter.context" @usage="emit('usage')" />
    </el-popover>
    <el-popover v-model:visible="shown.speed.value" trigger="click" placement="top" :width="344" popper-class="agency-pop" :persistent="false" :popper-options="KEEP_IN">
      <template #reference>
        <button type="button" class="number" :aria-label="aloud.speed" data-testid="number-speed"><NekoIcon :icon="iconBolt" :size="16" /><span class="nk-num">{{ rate === null ? t('board.unknown') : rateWords(rate, locale) }}<small v-if="rate !== null">{{ t('board.perSecond') }}</small></span></button>
      </template>
      <SpeedCard :speed="meter.speed" @usage="emit('usage')" />
    </el-popover>
    <el-popover v-model:visible="shown.allowance.value" trigger="click" placement="top-end" :width="344" popper-class="agency-pop" :persistent="false" :popper-options="KEEP_IN">
      <template #reference>
        <button type="button" class="number" :aria-label="aloud.allowance" data-testid="number-allowance"><i class="nk-ring" :style="{ '--p': taskShare * 100 }" :data-tone="tone === 'plain' ? undefined : tone" /><span v-if="own" class="nk-num"><template v-for="(piece, at) in piecesOf(t('kinds.low.left', { share: strong(shareWords(leftIn(own) / 100, locale)) }))" :key="at"><template v-if="piece.strong">{{ piece.text }}</template><small v-else class="number__beside">{{ piece.text }}</small></template></span><span v-else class="nk-num">{{ taskWords }}<small v-if="task">{{ t('board.ofTask') }}</small></span></button>
      </template>
      <AllowanceCard :allowance="meter.allowance" @usage="emit('usage')" />
    </el-popover>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useEventListener } from '@vueuse/core'
import { useI18n } from 'vue-i18n'
import { iconBolt } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import AllowanceCard from './AllowanceCard.vue'
import ContextCard from './ContextCard.vue'
import SpeedCard from './SpeedCard.vue'
import { amountWords, rateWords, shareOf, shareWords, toneOf } from './numbers'
import type { SessionMeter } from './types'
import { strong, piecesOf } from '../strong'
import { isNearly, leftIn, tightest } from '../summon/accounts'
import { useNow } from '../useNow'
import { useWords } from '../words'

const props = defineProps<{ session: string; meter: SessionMeter | null }>()
const emit = defineEmits<{ usage: [] }>()
const { t } = useWords()
const { locale } = useI18n()
/** A card stays a little away from the edges of the window. */
const KEEP_IN = { modifiers: [{ name: 'preventOverflow', options: { padding: 12 } }] }

type Card = 'context' | 'speed' | 'allowance'
const opened = ref<Card | null>(null)
/** One card at a time, by the mouse or by the keys. */
const cardOf = (name: Card) => computed({ get: () => opened.value === name, set: (on) => { if (on) opened.value = name; else if (opened.value === name) opened.value = null } })
const shown = { context: cardOf('context'), speed: cardOf('speed'), allowance: cardOf('allowance') }
/** Escape puts it away, and does nothing else then: not what it means to a question that stands beside it. */
useEventListener(window, 'keydown', (event) => {
  if (event.key !== 'Escape' || !opened.value) return
  event.stopPropagation()
  if (document.activeElement?.closest('.agency-pop')) document.querySelector<HTMLElement>(`[data-testid="number-${opened.value}"]`)?.focus()
  opened.value = null
}, { capture: true })

const contextShare = computed(() => (props.meter?.context ? Math.min(1, shareOf(props.meter.context.used, props.meter.context.window)) : 0))
/** It is about to gather up what was said. */
const nearly = computed(() => {
  const context = props.meter?.context
  return Boolean(context?.compact_at && context.used >= context.compact_at * 0.95)
})
const rate = computed(() => props.meter?.speed?.last?.rate ?? props.meter?.speed?.turn?.rate ?? null)
const task = computed(() => props.meter?.allowance?.commission ?? null)
/** Of a kind that does not say what one thing used: what is left of the account it works with. */
const now = useNow()
const own = computed(() => (now.value && !task.value && props.meter?.allowance?.own ? tightest(props.meter.allowance.own) : null))
const taskShare = computed(() => (own.value ? Math.min(1, own.value.used_percent! / 100) : task.value?.limit ? Math.min(1, shareOf(task.value.used, task.value.limit)) : 0))
const tone = computed(() => (own.value && isNearly(own.value) && taskShare.value < 1 ? 'high' : toneOf(taskShare.value)))
const taskWords = computed(() => (!task.value ? t('board.unknown') : task.value.limit ? shareWords(taskShare.value, locale.value) : amountWords(task.value.used, locale.value)))
const aloud = computed(() => {
  const unknown = (what: string) => t('board.aloud.unknown', { what: t(`board.${what}.title`) })
  return {
    context: props.meter?.context ? t('board.aloud.context', { share: shareWords(contextShare.value, locale.value) }) : unknown('context'),
    speed: rate.value !== null ? t('board.aloud.speed', { rate: rateWords(rate.value, locale.value) }) : unknown('speed'),
    allowance: own.value ? t('kinds.low.left', { share: shareWords(leftIn(own.value) / 100, locale.value) }) : !task.value && props.meter?.allowance?.own ? t('kinds.low.unknown') : task.value ? t('board.aloud.allowance', { share: taskWords.value }) : unknown('allowance'),
  }
})
</script>

<style scoped>
.numbers { display: flex; flex: none; align-items: center; gap: 8px; margin-inline-start: auto; }
.number { display: inline-flex; align-items: center; gap: 7px; height: 28px; padding: 0 6px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); transition: background var(--nk-t-fast) var(--nk-ease); }
.number:hover, .number[aria-expanded="true"] { background: var(--nk-primary-soft); }
.number .nk-num { font-size: 13px; font-weight: 500; line-height: 1; white-space: nowrap; }
.number .number__beside { margin-inline-start: 0; white-space: pre; }
/* The first to go where the line is short: the ring and the card say it as well. */
@container (max-width: 600px) { .number .number__what { display: none; } }
.number small { margin-inline-start: 4px; font: var(--nk-type-hint); font-size: var(--nk-fs-xs); letter-spacing: calc(var(--nk-ls) * .06em); }
</style>
