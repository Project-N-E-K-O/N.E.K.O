<template>
  <div ref="box" class="process" :data-open="open" data-testid="process">
    <button type="button" class="process__head" :aria-expanded="open" :disabled="!block" @click="toggle">
      <NekoIcon :icon="iconChevRight" class="process__chev" :class="{ 'is-open': open }" />
      <span class="process__what">{{ title }}</span>
      <template v-if="when"><i class="process__dot" /><span class="process__when">{{ when }}</span></template>
    </button>
    <FoldBox v-if="block" :open="open">
      <ol class="process__steps">
        <li v-if="before > 0" class="process__before"><button type="button" class="textlink" data-testid="process-before" @click="all = true">{{ n('process.before', before) }}</button></li>
        <StepRow v-for="step in shown" :key="step.id" :entry="step" />
      </ol>
    </FoldBox>
  </div>
</template>

<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FoldBox from './FoldBox.vue'
import StepRow from './StepRow.vue'
import { useDetail } from '../detail'
import { spanWords } from '../format'
import { countSteps, namedKinds, spanOf } from '../journal/turns'
import type { Counted, ProcessBlock } from '../journal/turns'
import type { TurnEnd } from '../journal/types'
import { useChosen } from '../useChosen'
import { useWords } from '../words'

/**
 * What was thought and done between two replies, in one line: how many of what, and how long it
 * took. Open while the turn goes on (its last steps); it folds by itself the moment the turn ends
 * well. Not one the user opened, nor one that was stopped or went wrong, nor one the keyboard is in.
 */
const props = defineProps<{
  block: ProcessBlock | null
  /** Of a turn whose entries are not read yet: what its table of contents says. */
  counted?: Counted[]
  end: TurnEnd | null
  /** It waits for the user. */
  waiting?: boolean
}>()
const { t, n } = useWords()
const LAST = 6
const detail = useDetail()
/** Over, and over well: nothing of it needs to stay open. */
const settled = computed(() => props.end === 'done' || props.end === 'closed')

const counts = computed(() => namedKinds(props.block ? countSteps(props.block.steps) : props.counted ?? []))
const title = computed(() => {
  if (counts.value.named.length === 1 && counts.value.named[0]!.kind === 'thinking') return t('process.thought')
  const words = counts.value.named.map(({ kind, count }) => n(`process.${kind}`, count)).join(t('process.and'))
  return counts.value.more ? t('process.more', { list: words }) : words || t('process.none')
})
const when = computed(() => {
  if (!props.block) return ''
  if (props.waiting) return t('process.waiting')
  const { from, to } = spanOf(props.block.steps)
  if (to === null && props.end === null) return t('process.going')
  const took = (to ?? from) - from
  return took >= 1 ? spanWords(took, { t, n }) : ''
})

const chosen = useChosen(() => props.block?.id ?? '')
const allChosen = useChosen(() => `${props.block?.id ?? ''}:all`)
const all = computed({ get: () => allChosen.value ?? false, set: (value) => { allChosen.value = value } })
const box = ref<HTMLElement | null>(null)
const open = computed(() => Boolean(props.block) && (chosen.value ?? (detail.value === 'full' || !settled.value)))
watch(() => props.end, (end) => {
  if (end === 'done' && chosen.value === null && box.value?.querySelector('.process__steps')?.contains(document.activeElement)) chosen.value = true
}, { flush: 'pre' })
function toggle() {
  chosen.value = !open.value
}
const steps = computed(() => (props.block?.steps ?? []).filter((step) => detail.value !== 'brief' || step.type !== 'thinking'))
/** Folded by itself and opened by the user it shows everything; while it goes on, the last few. */
const cut = computed(() => !all.value && !settled.value && steps.value.length > LAST)
const before = computed(() => (cut.value ? steps.value.length - LAST : 0))
const shown = computed(() => (cut.value ? steps.value.slice(-LAST) : steps.value))
</script>

<style scoped>
.process__head {
  display: inline-flex; align-items: center; gap: 8px; max-width: 100%; min-height: 28px; margin-left: -8px; padding: 0 10px 0 8px; border: 0; border-radius: var(--nk-r-row);
  background: none; cursor: pointer; text-align: start; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track);
  transition: background var(--nk-t-fast) var(--nk-ease), color var(--nk-t-fast) var(--nk-ease);
}
.process__head:hover:not(:disabled) { background: var(--nk-primary-soft); color: var(--nk-hover-ink); }
.process__head:disabled { cursor: default; }
.process__chev { width: 14px; height: 14px; stroke-width: 2; transition: rotate var(--nk-t-base) var(--nk-ease); }
.process__chev.is-open { rotate: 90deg; }
.process__dot { flex: none; width: 3px; height: 3px; border-radius: 50%; background: var(--nk-ink-3); opacity: .6; }
.process__when { flex: none; font: var(--nk-type-value); letter-spacing: 0; color: var(--nk-ink-3); }
.process__steps { position: relative; margin: 2px 0 0 -1px; padding: 2px 0 2px 14px; list-style: none; }
.process__steps::before { content: ""; position: absolute; left: 6px; top: 6px; bottom: 6px; width: 1px; background: var(--nk-line); }
.process__before { min-height: 28px; padding-left: 4px; display: flex; align-items: center; }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.textlink:hover { color: var(--nk-hover-ink); text-decoration: underline; text-underline-offset: 3px; }
@media (prefers-reduced-motion: reduce) { .process__chev, .process__head { transition: none; } }
</style>
