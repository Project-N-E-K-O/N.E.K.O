<template>
  <div class="tpanel">
    <section><h3>{{ t('board.overview.asked') }}</h3><p class="tpanel__told">{{ task.told }}</p><p class="tpanel__note">{{ spent }}</p></section>
    <section v-if="task.steps.length">
      <h3>{{ t('board.overview.plan') }}</h3>
      <ol class="tpanel__steps">
        <li v-if="task.before.length">
          <button type="button" class="tstep tstep--before" data-testid="task-before" @click="emit('show', { turn: task.before[0]!.turn!, entry: task.before[0]!.id })">
            <i /><span class="tstep__what"><b>{{ t('board.overview.before') }}</b><small>{{ didWords(task.before) }}</small></span><span />
          </button>
        </li>
        <li v-for="step in task.steps" :key="step.text" :aria-current="step.since !== null ? 'step' : undefined">
          <component
            :is="step.place ? 'button' : 'div'" class="tstep" :type="step.place ? 'button' : undefined" :data-step="step.status" :data-at="step.since !== null || undefined"
            :title="step.place ? t('board.overview.look') : undefined" @click="step.place && emit('show', step.place)"
          >
            <i class="nk-pawmark" :class="{ 'is-on': step.status === 'completed' }" aria-hidden="true" />
            <span class="tstep__what"><b>{{ step.text }}</b><small v-if="lineOf(step)">{{ lineOf(step) }}</small></span>
            <span class="tstep__time">{{ timeOf(step) }}<i v-if="longest > 0 && secondsOf(step) > 0" :style="{ width: `${secondsOf(step) / longest * 100}%` }" aria-hidden="true" /></span>
          </component>
        </li>
      </ol>
      <template v-if="task.past.length">
        <button type="button" class="tpanel__past" :aria-expanded="opened" data-testid="task-past" @click="opened = !opened"><NekoIcon :icon="iconChevRight" class="tpanel__chev" :class="{ 'is-open': opened }" />{{ n('board.overview.changed', task.past.length) }}</button>
        <FoldBox :open="opened">
          <div v-for="(was, index) in task.past" :key="index" class="past">
            <p>{{ t('board.overview.was', { time: momentWords(was.until, now, locale) }) }}</p>
            <ol><li v-for="step in was.steps" :key="step.text" :class="{ 'is-dropped': step.dropped }"><span>{{ step.text }}</span><small v-if="step.dropped">{{ t('board.overview.dropped') }}</small></li></ol>
          </div>
        </FoldBox>
      </template>
    </section>
    <section v-if="plan"><h3>{{ t('board.overview.agreed') }}</h3><ProseText :text="plan" /></section>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { iconChevRight } from 'virtual:neko-icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import type { Place, TaskStep, TaskView } from './task'
import FoldBox from '../components/FoldBox.vue'
import ProseText from '../components/ProseText'
import { clockWords, doneWords, momentWords, spanWords } from '../format'
import { countSteps, namedKinds } from '../journal/turns'
import type { ToolEntry } from '../journal/types'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** Step by step: how long each took, and what it did in it. Pressed, the conversation goes to where that was. `plan`: the one the user agreed to. */
const props = defineProps<{ task: TaskView; plan: string }>()
const emit = defineEmits<{ show: [place: Place] }>()
const words = useWords()
const { t, n } = words
const { locale } = useI18n()
const now = useNow()
const opened = ref(false)
const didWords = (did: readonly ToolEntry[]) => doneWords(namedKinds(countSteps(did)), words)
const secondsOf = (step: TaskStep) => (step.seconds ?? 0) + (step.since === null ? 0 : Math.max(0, now.value - step.since))
const longest = computed(() => Math.max(0, ...props.task.steps.map(secondsOf)))
/** Of the one it is at, what it does right now; of the others, what it did. */
function lineOf(step: TaskStep): string {
  const running = step.since === null ? undefined : [...step.did].reverse().find((entry) => entry.state === 'running' && entry.tool_kind !== 'agent')
  if (running) return `${t(`step.doing.${running.tool_kind}`)} ${running.subject}`
  return step.did.length ? didWords(step.did) : ''
}
const timeOf = (step: TaskStep) => (step.since !== null ? clockWords(secondsOf(step)) : step.seconds !== null && step.seconds >= 1 ? spanWords(step.seconds, words) : '')
const spent = computed(() => [props.task.acts ? n('board.overview.steps', props.task.acts) : '', props.task.from ? spanWords((props.task.to ?? now.value) - props.task.from, words) : ''].filter(Boolean).join(' · '))
</script>

<style scoped>
.tpanel { display: grid; row-gap: 26px; }
.tpanel section { min-width: 0; }
h3 { margin: 0 0 10px; color: var(--nk-ink-2); font: var(--nk-type-group); letter-spacing: var(--nk-type-group-track); }
.tpanel__told { margin: 0; color: var(--nk-ink); font: var(--nk-type-hint); font-size: var(--nk-fs-md); line-height: 1.75; letter-spacing: var(--nk-type-hint-track); white-space: pre-wrap; overflow-wrap: anywhere; }
.tpanel__note { margin: 8px 0 0; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.tpanel__steps { display: grid; row-gap: 2px; margin: 0 -10px; padding: 0; list-style: none; }
.tstep { display: grid; grid-template-columns: 20px minmax(0, 1fr) 92px; column-gap: 12px; align-items: start; width: 100%; padding: 9px 10px; border: 0; border-radius: var(--nk-r-row); background: none; text-align: start; color: var(--nk-ink-2); transition: background var(--nk-t-fast) var(--nk-ease); }
button.tstep { cursor: pointer; }
button.tstep:hover { background: var(--nk-primary-soft); }
.tstep > .nk-pawmark { margin-top: 1px; }
.tstep__what { display: grid; row-gap: 3px; min-width: 0; }
.tstep b { color: var(--nk-ink); font: var(--nk-type-hint); line-height: 22px; letter-spacing: var(--nk-type-hint-track); overflow-wrap: anywhere; }
.tstep[data-step="pending"]:not([data-at]) b, .tstep--before b { color: var(--nk-ink-2); }
.tstep small { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.tstep[data-at] .nk-pawmark { border-color: var(--nk-primary); box-shadow: 0 0 0 4px var(--nk-primary-soft); }
/* How long, and a line as long beside the others. */
.tstep__time { display: grid; row-gap: 7px; color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); font-variant-numeric: tabular-nums; line-height: 22px; letter-spacing: 0; white-space: nowrap; }
.tstep__time i { height: 3px; min-width: 3px; border-radius: 3px; background: var(--nk-primary); }
.tpanel__past { display: inline-flex; align-items: center; gap: 8px; min-height: 28px; margin: 10px 0 0 -8px; padding: 0 10px 0 8px; border: 0; border-radius: var(--nk-r-row); background: none; cursor: pointer; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); transition: background var(--nk-t-fast) var(--nk-ease); }
.tpanel__past:hover { background: var(--nk-primary-soft); color: var(--nk-hover-ink); }
.tpanel__chev { width: 13px; height: 13px; stroke-width: 2; transition: rotate var(--nk-t-base) var(--nk-ease); }
.tpanel__chev.is-open { rotate: 90deg; }
.past { margin: 6px 0 0 5px; padding: 2px 0 4px 17px; border-inline-start: 1px solid var(--nk-line); color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.past p { margin: 0 0 6px; color: var(--nk-ink-2); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.past ol { display: grid; row-gap: 4px; margin: 0; padding: 0; list-style: none; }
.past li { display: flex; align-items: baseline; gap: 12px; }
.past li span { min-width: 0; overflow-wrap: anywhere; }
.past li.is-dropped span { text-decoration: line-through; text-decoration-thickness: 1px; }
.past small { flex: none; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
@media (prefers-reduced-motion: reduce) { .tstep, .tpanel__past, .tpanel__chev { transition: none; } }
</style>
