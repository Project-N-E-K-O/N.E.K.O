<template>
  <aside class="over" :data-panel="panel ?? undefined" :aria-label="t('board.overview.title')" data-testid="overview" @keydown.esc="back">
    <Transition name="over-swap">
      <div v-if="!panel" key="cards" class="over__layer over__scroll" data-page-scroll>
        <OverviewCards :row="row" :task="task" :meter="meter" @panel="open" @go="emit('go', $event)" @usage="emit('usage')" />
      </div>
      <section v-else :key="panel" class="over__layer over__panel" :aria-label="t(`board.overview.${panel}`)">
        <header class="over__head">
          <button ref="crumb" type="button" class="over__crumb" data-testid="overview-back" @click="back">{{ t('board.overview.title') }}</button>
          <NekoIcon :icon="iconChevRight" class="over__sep" />
          <h2>{{ t(`board.overview.${panel}`) }}</h2>
        </header>
        <div class="over__scroll over__in" data-page-scroll>
          <TaskPanel v-if="panel === 'task' && task" :commission="commission" :task="task" />
          <ChangesPanel v-else-if="panel === 'changes' && task" :row="row" :commission="commission" :task="task" />
          <MadeList v-else-if="task" :commission="commission" :made="task.made" />
        </div>
      </section>
    </Transition>
  </aside>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import ChangesPanel from './ChangesPanel.vue'
import MadeList from './MadeList.vue'
import OverviewCards from './OverviewCards.vue'
import TaskPanel from './TaskPanel.vue'
import type { TaskView } from './task'
import type { SessionMeter } from './types'
import type { SessionRow } from '../journal/types'
import { useWords } from '../words'

/** Beside the conversation: what came of the work. One of its parts can take all of the place. */
type Panel = 'task' | 'changes' | 'made'
const props = defineProps<{ row: SessionRow; task: TaskView | null; meter: SessionMeter | null }>()
const panel = defineModel<Panel | null>('panel', { default: null })
const emit = defineEmits<{ go: [session: string]; usage: []; leave: [] }>()
const { t } = useWords()
const commission = computed(() => props.row.commission?.id ?? '')
const crumb = ref<HTMLButtonElement | null>(null)
async function open(which: Panel) {
  panel.value = which
  await nextTick()
  crumb.value?.focus({ preventScroll: true })
}
function back() {
  if (panel.value) panel.value = null
  else emit('leave')
}
// Another thing in hand: what was opened of the last one is over.
watch(commission, () => { panel.value = null })
</script>

<style scoped>
.over { position: relative; min-width: 0; min-height: 0; overflow: hidden; outline: none; }
.over__layer { position: absolute; inset: 0; }
.over__scroll { overflow-y: auto; padding: 4px 20px 20px 4px; }
.over__panel { display: grid; grid-template-rows: auto minmax(0, 1fr); margin: 4px 20px 16px 4px; border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
.over__head { display: flex; align-items: baseline; gap: 8px; padding: 14px 22px 10px; }
.over__head h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.over__crumb { height: 28px; margin-inline-start: -8px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); }
.over__crumb:hover { background: var(--nk-primary-soft); color: var(--nk-hover-ink); }
.over__sep { align-self: center; width: 13px; height: 13px; color: var(--nk-ink-3); }
.over__in { min-height: 0; padding: 8px 22px 24px; }
/* Sideways in the same place: the new one comes a little way in, the old one goes where it stands. */
.over-swap-enter-active { transition: opacity var(--nk-t-base) var(--nk-ease), translate var(--nk-t-base) var(--nk-ease); }
.over-swap-leave-active { transition: opacity calc(var(--nk-t-base) * .4) var(--nk-ease); }
.over-swap-enter-from { opacity: 0; translate: var(--nk-side-shift) 0; }
.over-swap-leave-to { opacity: 0; }
@media (prefers-reduced-motion: reduce) { .over-swap-enter-active, .over-swap-leave-active { transition: none; } }
</style>
