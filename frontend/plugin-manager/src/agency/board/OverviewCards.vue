<template>
  <div class="cards">
    <BoardCard v-if="task" :title="t('board.overview.task')" :open="task.steps.length > 0 || planned" data-testid="board-task" @open="emit('panel', 'task')">
      <template v-if="task.steps.length" #side>{{ t('board.of', { used: done, limit: task.steps.length }) }}</template>
      <p class="cards__told">{{ task.told || row.commission?.title }}</p>
      <StepList v-if="shown.shown.length" :steps="shown.shown" />
      <p v-if="shown.more" class="cards__more">{{ n('board.overview.moreSteps', shown.more) }}</p>
      <p class="cards__note">{{ spent }}</p>
    </BoardCard>

    <!-- TRY: the two proposals side by side in one build; the one that is not taken goes. -->
    <div v-if="trying === 'rows'" class="cards__quiet">
      <QuietPart v-if="task?.files.length" v-model:open="opened.changes" :icon="iconDiff" :title="t('board.overview.changes')" :said="n('board.overview.files', task.files.length)" data-testid="board-changes">
        <ul class="cards__files">
          <li v-for="file in task.files.slice(0, ROOM)" :key="file.path"><span class="cards__path" @pointerenter="titleWhenCut">{{ file.path }}</span><FileLines :file="file" /></li>
        </ul>
        <button type="button" class="cards__all" data-testid="board-changes-all" @click="emit('panel', 'changes')">{{ t('board.overview.all') }}</button>
      </QuietPart>

      <QuietPart v-if="helpers.length" v-model:open="opened.helpers" :icon="iconPaw" :title="t('board.overview.helpers')" :said="helping.said" :tone="helping.tone" data-testid="board-helpers">
        <ul class="cards__helpers">
          <li v-for="helper in helpers" :key="helper.commission_id">
            <button type="button" class="helper helper--quiet" :disabled="!helper.session_id" :data-helper="helper.session_id" @click="helper.session_id && emit('go', helper.session_id)">
              <span class="helper__name">{{ helper.name }}<small v-if="kindOf(helper.kind).tag">{{ kindOf(helper.kind).short }}</small></span>
              <span v-if="helper.tokens !== null" class="helper__used">{{ amountWords(helper.tokens, locale) }}</span>
              <span class="helper__state">{{ helper.state }}</span>
            </button>
          </li>
        </ul>
      </QuietPart>

      <QuietPart v-if="task?.made.length" v-model:open="opened.made" :icon="iconGift" :title="t('board.overview.made')" :said="n('board.overview.pieces', task.made.length)" :tone="fresh ? 'new' : 'plain'" data-testid="board-made">
        <MadeList :commission="commission" :made="task.made.slice(0, ROOM)" small />
        <button type="button" class="cards__all" data-testid="board-made-all" @click="emit('panel', 'made')">{{ t('board.overview.all') }}</button>
      </QuietPart>

      <QuietPart v-if="using" v-model:open="opened.usage" :icon="iconChart" :title="t('board.overview.usage')" :said="using.said" :tone="using.tone" data-testid="board-usage">
        <div class="cards__gauges">
          <template v-if="meter?.allowance?.commission">
            <GaugeRow v-if="meter.allowance.commission.limit" :label="t('board.thisTask')" :value="amountWords(meter.allowance.commission.used, locale)" :beside="` / ${amountWords(meter.allowance.commission.limit, locale)}`" :share="shareOf(meter.allowance.commission.used, meter.allowance.commission.limit)" />
            <p v-else class="cards__plain"><span>{{ t('board.thisTask') }}</span><strong>{{ amountWords(meter.allowance.commission.used, locale) }}</strong></p>
          </template>
          <DailyGauge v-if="meter?.allowance?.daily" :daily="meter.allowance.daily" />
        </div>
        <button type="button" class="cards__all" data-testid="board-usage-all" @click="emit('usage')">{{ t('board.toUsage') }}</button>
      </QuietPart>
    </div>

    <template v-else>
      <PlainPart v-if="task?.files.length" :title="t('board.overview.changes')" :beside="n('board.overview.files', task.files.length)" open data-testid="board-changes" @open="emit('panel', 'changes')">
        <p class="cards__one"><span class="cards__path" @pointerenter="titleWhenCut">{{ task.files[0]!.path }}</span><FileLines :file="task.files[0]!" /></p>
      </PlainPart>
      <PlainPart v-if="helpers.length" :title="t('board.overview.helpers')" :beside="n('board.overview.count', helpers.length)" data-testid="board-helpers">
        <p class="cards__one"><span class="helper__name">{{ helpers[0]!.name }}</span><span class="helper__state">{{ helpers[0]!.state }}</span></p>
      </PlainPart>
      <PlainPart v-if="task?.made.length" :title="t('board.overview.made')" :beside="n('board.overview.pieces', task.made.length)" open data-testid="board-made" @open="emit('panel', 'made')">
        <p class="cards__one"><span class="cards__path" @pointerenter="titleWhenCut">{{ task.made[0]!.name }}</span></p>
      </PlainPart>
      <PlainPart v-if="using" :title="t('board.overview.usage')" :beside="using.said" open data-testid="board-usage" @open="emit('usage')">
        <p v-if="meter?.allowance?.commission?.limit" class="cards__one"><span class="helper__name">{{ t('board.thisTask') }}</span><span class="helper__used">{{ t('board.of', { used: amountWords(meter.allowance.commission.used, locale), limit: amountWords(meter.allowance.commission.limit, locale) }) }}</span></p>
      </PlainPart>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChart, iconDiff, iconGift, iconPaw } from 'virtual:neko-icons'
import { titleWhenCut } from '@/utils/cutTitle'
import BoardCard from './BoardCard.vue'
import DailyGauge from './DailyGauge.vue'
import FileLines from './FileLines.vue'
import GaugeRow from './GaugeRow.vue'
import MadeList from './MadeList.vue'
import PlainPart from './PlainPart.vue'
import QuietPart from './QuietPart.vue'
import StepList from './StepList.vue'
import { amountWords, shareOf, shareWords, standingOf, toneOf } from './numbers'
import { opened } from './overview'
import { stepsShown } from './task'
import type { TaskView } from './task'
import type { SessionMeter } from './types'
import { spanWords } from '../format'
import type { SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { statusOf } from '../sessions/status'
import { useAgencyStore } from '../store'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** What came of its work so far, part by part. A part with nothing in it is not there, and one that has said all it has does not open. `planned`: the user agreed to a plan of it. `fresh`: it handed over something the user has not looked at. */
const props = defineProps<{ row: SessionRow; task: TaskView | null; meter: SessionMeter | null; planned: boolean; fresh: boolean }>()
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
const OVER = new Set(['done', 'failed', 'blocked', 'cancelled'])
const helpers = computed(() => (props.meter?.helpers ?? []).map((helper) => {
  const row = helper.session_id ? store.rowOf(helper.session_id) : null
  // Its row tells how it is doing now, as long as it is still at this.
  const mine = row?.commission?.id === helper.commission_id ? row : null
  const over = OVER.has(helper.status)
  const status = mine ? statusOf(mine) : helper.status
  return { ...helper, status, state: has(`status.${status}`) ? t(`status.${status}`) : t(over ? 'status.idle' : 'status.working') }
}))
const trying = localStorage.getItem('neko-try-overview') ?? 'rows'
/** Of its helpers: the ones that need the user before all else, then how many are at it. */
const helping = computed<{ said: string; tone: 'plain' | 'warn' }>(() => {
  const many = (...of: string[]) => helpers.value.filter(({ status }) => of.includes(status)).length
  const [asking, stuck, busy] = [many('waiting', 'waiting_user'), many('failed', 'blocked'), many('working', 'helpers')]
  if (asking) return { said: n('board.overview.asking', asking), tone: 'warn' }
  if (stuck) return { said: n('board.overview.stuck', stuck), tone: 'warn' }
  return { said: n(busy ? 'board.overview.busy' : 'board.overview.count', busy || helpers.value.length), tone: 'plain' }
})
/** The number that stands under the input too; where the day is what runs out, that one. */
const using = computed<{ said: string; tone: 'plain' | 'warn' } | null>(() => {
  const { commission: task, daily } = props.meter?.allowance ?? {}
  const today = daily ? standingOf(daily, now.value) : null
  if (!task && !today) return null
  const share = task?.limit ? Math.min(1, shareOf(task.used, task.limit)) : 0
  const short = toneOf(share) === 'plain'
  const said = !task || (short && today && toneOf(today.share) !== 'plain') ? t('board.overview.today', { share: shareWords(today!.share, locale.value) }) : task.limit ? shareWords(share, locale.value) : amountWords(task.used, locale.value)
  return { said, tone: short && (!today || toneOf(today.share) === 'plain') ? 'plain' : 'warn' }
})
</script>

<style scoped>
.cards { display: grid; row-gap: 14px; }
.cards p, .cards ul { margin: 0; padding: 0; list-style: none; }
.cards__told { display: -webkit-box; margin-bottom: 12px !important; overflow: hidden; -webkit-box-orient: vertical; -webkit-line-clamp: 2; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.cards__note, .cards__more { margin-top: 12px !important; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.cards__told + .cards__note { margin-top: 0 !important; }
.cards__more { margin-top: 8px !important; color: var(--nk-ink-3); }
/* What it did comes as a card, what came of it as lines under that. */
.cards__quiet { display: grid; }
.cards__all { margin-top: 10px; padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.cards__all:hover { color: var(--nk-hover-ink); text-decoration: underline; text-underline-offset: 3px; }
.cards__one { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 22px; }
.cards__files { display: grid; row-gap: 5px; }
.cards__files li { display: flex; align-items: center; gap: 8px; min-width: 0; min-height: 22px; }
.cards__path { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: 400 12.5px/1.5 var(--nk-font-mono); letter-spacing: 0; }
.cards__gauges { display: grid; row-gap: 16px; padding-top: 4px; }
.cards__plain { display: flex; justify-content: space-between; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.cards__plain strong { color: var(--nk-ink); font: var(--nk-type-value); }
.helper { display: flex; align-items: center; gap: 10px; width: calc(100% + 16px); min-height: 40px; margin-inline: -8px; padding: 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; text-align: start; transition: background var(--nk-t-fast) var(--nk-ease); }
/* Among the lines: no higher than one. */
.helper--quiet { min-height: 28px; }
.helper:not(:disabled):hover { background: var(--nk-primary-soft); }
.helper:disabled { cursor: default; }
.helper__name { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); font: var(--nk-type-hint); letter-spacing: var(--nk-type-row-track); }
.helper__name small { margin-inline-start: 8px; color: var(--nk-ink-2); font: 400 11.5px/1 var(--nk-font-mono); letter-spacing: 0; }
.helper__used { flex: none; color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; }
.helper__state { flex: none; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
@media (prefers-reduced-motion: reduce) { .helper { transition: none; } }
</style>
