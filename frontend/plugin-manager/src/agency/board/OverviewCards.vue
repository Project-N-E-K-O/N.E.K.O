<template>
  <div class="cards">
    <BoardCard v-if="task" :title="t('board.overview.task')" :open="task.steps.length > 0 || planned" data-testid="board-task" @open="emit('panel', 'task')">
      <template v-if="task.steps.length" #side>{{ t('board.of', { used: done, limit: task.steps.length }) }}</template>
      <p class="cards__told">{{ task.told || row.commission?.title }}</p>
      <StepList v-if="shown.shown.length" :steps="shown.shown" />
      <p v-if="shown.more" class="cards__more">{{ n('board.overview.moreSteps', shown.more) }}</p>
      <p class="cards__note">{{ spent }}</p>
    </BoardCard>

    <BoardCard v-if="task?.files.length" :title="t('board.overview.changes')" open data-testid="board-changes" @open="emit('panel', 'changes')">
      <template v-if="lines" #side><FileLines :file="{ status: 'modified', ...lines }" class="cards__lines" /></template>
      <ul class="cards__files">
        <li v-for="file in task.files.slice(0, ROOM)" :key="file.path"><NekoIcon :icon="iconFile" class="cards__icon" /><span class="cards__path" @pointerenter="titleWhenCut">{{ file.path }}</span><FileLines :file="file" /></li>
      </ul>
      <p v-if="task.files.length > ROOM" class="cards__more">{{ n('board.overview.moreFiles', task.files.length - ROOM) }}</p>
    </BoardCard>

    <BoardCard v-if="helpers.length" :title="t('board.overview.helpers')" :beside="n('board.overview.count', helpers.length)" data-testid="board-helpers">
      <ul class="cards__helpers">
        <li v-for="helper in helpers" :key="helper.commission_id">
          <button type="button" class="helper" :disabled="!helper.session_id" :data-helper="helper.session_id" @click="helper.session_id && emit('go', helper.session_id)">
            <FamiliarBadge size="sm" :avatar="helper.row?.avatar ?? helper.preset" :preset="helper.preset" :runtime="helper.kind" :pose="helper.row ? poseOf(helper.row) : helper.over ? 'idle' : 'working'" />
            <span class="helper__name">{{ helper.name }}<small v-if="kindOf(helper.kind).tag">{{ kindOf(helper.kind).short }}</small></span>
            <span v-if="helper.tokens !== null" class="helper__used">{{ amountWords(helper.tokens, locale) }}</span>
            <span class="helper__state">{{ helper.state }}</span>
          </button>
        </li>
      </ul>
    </BoardCard>

    <BoardCard v-if="task?.made.length" :title="t('board.overview.made')" :beside="String(task.made.length)" open data-testid="board-made" @open="emit('panel', 'made')">
      <MadeList :commission="commission" :made="task.made.slice(0, ROOM)" small />
      <p v-if="task.made.length > ROOM" class="cards__more">{{ n('board.overview.moreMade', task.made.length - ROOM) }}</p>
    </BoardCard>

    <BoardCard v-if="meter?.allowance?.commission || meter?.allowance?.daily" :title="t('board.overview.usage')" open data-testid="board-usage" @open="emit('usage')">
      <div class="cards__gauges">
        <template v-if="meter.allowance.commission">
          <GaugeRow v-if="meter.allowance.commission.limit" :label="t('board.thisTask')" :value="amountWords(meter.allowance.commission.used, locale)" :beside="` / ${amountWords(meter.allowance.commission.limit, locale)}`" :share="shareOf(meter.allowance.commission.used, meter.allowance.commission.limit)" />
          <p v-else class="cards__plain"><span>{{ t('board.thisTask') }}</span><strong>{{ amountWords(meter.allowance.commission.used, locale) }}</strong></p>
        </template>
        <DailyGauge v-if="meter.allowance.daily" :daily="meter.allowance.daily" />
      </div>
    </BoardCard>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconFile } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import { titleWhenCut } from '@/utils/cutTitle'
import BoardCard from './BoardCard.vue'
import DailyGauge from './DailyGauge.vue'
import FileLines from './FileLines.vue'
import GaugeRow from './GaugeRow.vue'
import MadeList from './MadeList.vue'
import StepList from './StepList.vue'
import FamiliarBadge from '../components/FamiliarBadge.vue'
import { amountWords, shareOf } from './numbers'
import { linesOf, stepsShown } from './task'
import type { TaskView } from './task'
import type { SessionMeter } from './types'
import { spanWords } from '../format'
import type { SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { poseOf, statusOf } from '../sessions/status'
import { useAgencyStore } from '../store'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** What came of its work so far, part by part. A part with nothing in it is not there, and one that has said all it has does not open. `planned`: the user agreed to a plan of it. */
const props = defineProps<{ row: SessionRow; task: TaskView | null; meter: SessionMeter | null; planned: boolean }>()
const emit = defineEmits<{ panel: [which: 'task' | 'changes' | 'made']; go: [session: string]; usage: [] }>()
const words = useWords()
const { t, n, has } = words
const { locale } = useI18n()
const store = useAgencyStore()
const now = useNow()
const ROOM = 4
const STEPS = 7
const commission = computed(() => props.row.commission?.id ?? '')
const done = computed(() => props.task?.steps.filter((step) => step.status === 'completed').length ?? 0)
const shown = computed(() => stepsShown(props.task?.steps ?? [], STEPS))
const spent = computed(() => {
  const { task } = props
  if (!task) return ''
  const long = task.from ? spanWords((task.to ?? now.value) - task.from, words) : ''
  return [task.acts ? n('board.overview.steps', task.acts) : '', long].filter(Boolean).join(' · ')
})
const lines = computed(() => linesOf(props.task?.files ?? []))
const OVER = new Set(['done', 'failed', 'blocked', 'cancelled'])
const helpers = computed(() => (props.meter?.helpers ?? []).map((helper) => {
  const row = helper.session_id ? store.rowOf(helper.session_id) : null
  // Its row tells how it is doing now, as long as it is still at this.
  const mine = row?.commission?.id === helper.commission_id ? row : null
  const over = OVER.has(helper.status)
  const status = mine ? statusOf(mine) : helper.status
  return { ...helper, row: mine, over, state: has(`status.${status}`) ? t(`status.${status}`) : t(over ? 'status.idle' : 'status.working') }
}))
</script>

<style scoped>
.cards { display: grid; row-gap: 14px; }
.cards p, .cards ul { margin: 0; padding: 0; list-style: none; }
.cards__told { display: -webkit-box; margin-bottom: 12px !important; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.cards__note, .cards__more { margin-top: 12px !important; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.cards__told + .cards__note { margin-top: 0 !important; }
.cards__more { margin-top: 8px !important; color: var(--nk-ink-3); }
.cards__lines { font-size: var(--nk-fs-sm); }
.cards__files { display: grid; row-gap: 5px; }
.cards__files li { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 22px; }
.cards__icon { width: 14px; height: 14px; color: var(--nk-ink-3); }
.cards__path { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: 400 12.5px/1.5 var(--nk-font-mono); letter-spacing: 0; }
.cards__gauges { display: grid; row-gap: 16px; padding-top: 4px; }
.cards__plain { display: flex; justify-content: space-between; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.cards__plain strong { color: var(--nk-ink); font: var(--nk-type-value); }
.helper { display: flex; align-items: center; gap: 10px; width: calc(100% + 16px); min-height: 40px; margin-inline: -8px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; transition: background var(--nk-t-fast) var(--nk-ease); }
.helper:not(:disabled):hover { background: var(--nk-primary-soft); }
.helper:disabled { cursor: default; }
.helper__name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-row-track); }
.helper__name small { margin-inline-start: 8px; color: var(--nk-ink-2); font: 400 11.5px/1 var(--nk-font-mono); letter-spacing: 0; }
.helper__used { flex: none; color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
.helper__state { flex: none; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
@media (prefers-reduced-motion: reduce) { .helper { transition: none; } }
</style>
