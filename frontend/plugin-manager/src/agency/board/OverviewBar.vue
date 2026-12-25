<template>
  <aside class="over" :data-panel="panel ?? undefined" :aria-label="t('board.overview.title')" data-testid="overview" @keydown.esc="back">
    <Transition name="over-swap">
      <div v-if="!panel" key="cards" class="over__layer over__scroll" data-page-scroll>
        <OverviewCards :row="row" :task="task" :meter="meter" :planned="Boolean(plan)" :fresh="fresh" @panel="open" @go="emit('go', $event)" @usage="emit('usage')" @view="(at, asFile) => emit('view', { commission, made: task!.made, at, file: asFile })" />
      </div>
      <section v-else :key="file ? `file:${viewed!.commission}/${file.id}` : panel" class="over__layer over__panel" :class="{ 'is-file': file }" :aria-label="file ? file.name : t(`board.overview.${panel}`)">
        <header class="over__head">
          <button ref="crumb" type="button" class="over__crumb" data-testid="overview-back" @click="back">{{ t('board.overview.title') }}</button>
          <NekoIcon :icon="iconChevRight" class="over__sep" />
          <template v-if="file">
            <h2 class="over__file" @pointerenter="titleWhenCut">{{ file.name }}</h2>
            <FileFolder :commission="viewed!.commission" :item="file.id" />
          </template>
          <h2 v-else>{{ t(`board.overview.${panel}`) }}</h2>
        </header>
        <FileView v-if="file" :commission="viewed!.commission" :item="file" />
        <div v-else class="over__scroll over__in" data-page-scroll>
          <TaskPanel v-if="panel === 'task' && task" :task="task" :plan="plan" @show="emit('show', $event)" />
          <ChangesPanel v-else-if="panel === 'changes' && task" :row="row" :commission="commission" :task="task" />
          <MadeList v-else-if="viewed || task" :key="viewed?.commission ?? commission" :commission="viewed?.commission ?? commission" :made="viewed?.made ?? task!.made" :at="viewed?.at" @open="(at, asFile) => emit('view', { commission: viewed?.commission ?? commission, made: viewed?.made ?? task!.made, at, file: asFile })" />
        </div>
      </section>
    </Transition>
  </aside>
</template>

<script setup lang="ts">
import { computed, nextTick, ref, watch } from 'vue'
import { iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { getCommissionPlan } from '@/api/console'
import { titleWhenCut } from '@/utils/cutTitle'
import ChangesPanel from './ChangesPanel.vue'
import FileFolder from './FileFolder.vue'
import FileView from './FileView.vue'
import MadeList from './MadeList.vue'
import OverviewCards from './OverviewCards.vue'
import TaskPanel from './TaskPanel.vue'
import { useReread } from './reread'
import type { Place, TaskView } from './task'
import type { SessionMeter } from './types'
import type { Viewed } from '../here'
import type { SessionRow } from '../journal/types'
import { useWords } from '../words'

/** Beside the conversation: what came of the work. One of its parts can take all of the place. `viewed`: what was opened of what was handed over, in whichever turn. */
type Panel = 'task' | 'changes' | 'made'
const props = defineProps<{ row: SessionRow; task: TaskView | null; meter: SessionMeter | null; fresh: boolean; viewed?: Viewed | null }>()
const panel = defineModel<Panel | null>('panel', { default: null })
const emit = defineEmits<{ go: [session: string]; usage: []; leave: []; show: [place: Place]; view: [what: Viewed] }>()
const { t } = useWords()
const commission = computed(() => props.row.commission?.id ?? '')
/** The file that was opened, which has the place to itself. */
const file = computed(() => (panel.value === 'made' && props.viewed?.file ? props.viewed.made.find((each) => each.id === props.viewed!.at) : undefined))
const crumb = ref<HTMLButtonElement | null>(null)
/** The keys go to the part that was opened: from there Esc leads back. */
async function focus() {
  await nextTick()
  crumb.value?.focus({ preventScroll: true })
}
defineExpose({ focus })
function open(which: Panel) {
  panel.value = which
  void focus()
}
function back() {
  if (panel.value) panel.value = null
  else emit('leave')
}
/** The plan the user agreed to, where there was one. */
const plan = ref('')
/** One was put to the user, and is not agreed to as far as is known: that is written down a moment after they answered, so it is looked at again with whatever it does next, and after a while. */
const proposed = ref(false)
watch(commission, (now, before) => {
  // Another thing in hand: what was opened of the last one is over.
  if (before) panel.value = null
  plan.value = ''
  proposed.value = false
}, { flush: 'sync' })
useReread(
  () => [commission.value, props.row.commission?.status, proposed.value && props.task?.acts].join('|'),
  () => (commission.value ? getCommissionPlan(commission.value) : null),
  (found) => {
    const agreed = found.available && found.approved_at != null
    plan.value = agreed ? found.content : ''
    proposed.value = found.available && !agreed
    // At work again, they may have agreed to it this moment.
    return proposed.value && props.row.commission?.status === 'working'
  },
)
</script>

<style scoped>
/* Two in the same place while one takes the other's: a part is as high as what is in it, the cards take all there is. */
.over { position: relative; display: grid; grid-template: minmax(0, 1fr) / minmax(0, 1fr); min-width: 0; min-height: 0; overflow: hidden; outline: none; }
.over__layer { grid-area: 1 / 1; min-width: 0; min-height: 0; }
.over__scroll { overflow-y: auto; padding: 4px 20px 20px 4px; }
.over__panel { display: grid; grid-template-rows: auto minmax(0, 1fr); align-self: start; max-height: calc(100% - 20px); margin: 4px 20px 16px 4px; border-radius: var(--nk-r-card); background: var(--nk-surface-solid); box-shadow: 0 0 0 .75px var(--nk-card-edge), var(--nk-card-shadow); }
/* A file has all the height there is, and what it is shown in scrolls. */
.over__panel.is-file { align-self: stretch; }
.is-file :deep(.fview__pdf) { width: calc(100% - 24px); height: calc(100% - 12px); margin: 0 12px; }
.over__head { display: flex; align-items: baseline; gap: 8px; padding: 14px 22px 10px; }
.over__crumb { flex: none; }
.over__head .over__file { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: 500 var(--nk-fs-md)/28px var(--nk-font); letter-spacing: var(--nk-type-row-track); }
.over__head h2 { margin: 0; color: var(--nk-ink); font: var(--nk-type-card); letter-spacing: var(--nk-type-card-track); }
.over__crumb { height: 28px; margin-inline: -8px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: calc(var(--nk-ls) * .1em); }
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
