<template>
  <MeterCard
    :title="t('board.context.title')" :big="context ? shareWords(shareOf(context.used, context.window), locale) : t('board.unknown')" :unit="context ? t('board.context.used') : ''"
    :side="context ? t('board.of', { used: say(context.used), limit: say(context.window) }) : ''" :note="context ? t('board.measured') : ''" data-testid="context-card" @usage="emit('usage')"
  >
    <p v-if="!context" class="none">{{ t('board.untold') }}</p>
    <template v-else>
      <PartRows v-if="rows.length" :parts="rows" />
      <span v-else class="nk-gauge" :style="{ '--p': `${shareOf(context.used, context.window) * 100}%`, '--p-inv': context.window / Math.max(1, context.used) }"><i class="nk-gauge__fill" /></span>
      <PartRows v-if="reuse.length" class="reuse" :parts="reuse" />
      <p v-if="context.compact_at" class="compacts">{{ t('board.context.compacts', { amount: say(context.compact_at) }) }}</p>
    </template>
  </MeterCard>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, shallowRef, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import MeterCard from './MeterCard.vue'
import PartRows from './PartRows.vue'
import type { Part } from './PartRows.vue'
import { getContextParts } from './client'
import { amountWords, shareOf, shareWords } from './numbers'
import type { MeterContext, SessionContext } from './types'
import { useWords } from '../words'

/** How much it can still remember, and what is in there. */
const props = defineProps<{ session: string; context: MeterContext | null }>()
const emit = defineEmits<{ usage: [] }>()
const { t } = useWords()
const { locale } = useI18n()
const say = (amount: number) => amountWords(amount, locale.value)

const found = shallowRef<SessionContext | null>(null)
/** Worked out for the kinds the host itself gathers up. For those their places are kept until it comes, so that the card does not grow. */
const expected = computed(() => props.context?.compact_at !== null)
const failed = shallowRef(false)
/** Anew with every request of its: what stands in the card is of one moment. An answer that comes late is of no use. */
let asked = 0
watch(() => props.context && [props.context.used, props.context.window, props.context.cached].join('/'), async (at) => {
  const mine = ++asked
  if (!at) return
  try {
    const parts = await getContextParts(props.session)
    if (mine !== asked) return
    found.value = parts
    failed.value = false
  } catch {
    // Better none than those of before: they would not add up to the number over them.
    if (mine === asked) failed.value = true
  }
}, { immediate: true })
onBeforeUnmount(() => { asked += 1 })
const rows = computed<Part[]>(() => {
  const parts = found.value?.parts
  if (failed.value || (found.value && !parts) || (!parts && !expected.value)) return []
  const together = parts?.rules === null
  return ([
    { key: 'messages', label: t('board.context.messages'), color: 'main', amount: parts?.messages ?? null },
    { key: 'tools', label: t('board.context.tools'), color: '2', amount: parts?.tools ?? null },
    ...(together ? [] : [{ key: 'rules', label: t('board.context.rules'), color: '3' as const, amount: parts?.rules ?? null }]),
    { key: 'brief', label: t(together ? 'board.context.briefAndRules' : 'board.context.brief'), color: '5', amount: parts?.brief ?? null },
    { key: 'free', label: t('board.context.free'), color: 'free', amount: parts?.free ?? null },
    { key: 'reserve', label: t('board.context.reserve'), color: 'kept', amount: parts?.reserve ?? null },
  ] satisfies Part[])
})
const reuse = computed<Part[]>(() => {
  const { cached, fresh } = props.context ?? {}
  if (cached == null || fresh == null || !(cached + fresh)) return []
  return [
    { key: 'cached', label: t('board.context.cached'), color: '1', amount: cached },
    { key: 'fresh', label: t('board.context.fresh'), color: 'main', amount: fresh },
  ]
})
</script>

<style scoped>
.none, .compacts { margin: 0; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.reuse { margin-top: 14px; padding-top: 14px; border-top: 1px solid var(--nk-line); }
.compacts { margin-top: 12px; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
</style>
