<template>
  <li class="step" :class="[`step--${tone}`, { 'is-open': open }]" :data-step="entry.type" :data-entry="entry.id" :data-kind="entry.type === 'tool' ? entry.tool_kind : undefined" :data-state="state">
    <component
      :is="opens ? 'button' : 'div'" v-if="!child" class="step__line" :type="opens ? 'button' : undefined" :aria-expanded="opens ? open : undefined"
      @click="opens && press()"
    >
      <NekoIcon :icon="icon" class="step__icon" />
      <span class="step__verb">{{ verb }}</span>
      <span v-if="subject" class="step__what" :class="{ 'is-code': code }">{{ subject }}</span>
      <span class="step__end" :class="{ 'is-asking': entry.type === 'ask' && entry.unsaid }">
        <span v-if="changed" class="pm"><span v-if="changed.added" class="plus">+{{ changed.added }}</span><span v-if="changed.deleted" class="minus">−{{ changed.deleted }}</span></span>
        <span v-for="word in ends" :key="word">{{ word }}</span>
      </span>
    </component>
    <FoldBox v-if="opens && !child" :open="open">
      <div class="step__more"><slot><StepDetail :entry="entry" /></slot></div>
    </FoldBox>
    <!-- Whom it sent out: each a way to that one. -->
    <component
      :is="one.session_id ? 'button' : 'div'" v-for="(one, at) in sent" :key="one.session_id || at" class="step__line" :class="{ 'step__line--one': !child }" :type="one.session_id ? 'button' : undefined" data-testid="step-sent"
      @click="one.session_id && router.push({ name: 'AgencySession', params: { session: one.session_id } })"
    >
      <FamiliarBadge size="sm" :avatar="one.avatar" :preset="one.preset" :runtime="one.runtime" :pose="poseOf(one)" class="step__cat" />
      <span class="step__verb">{{ child ? t('step.sentTo', { name: one.name }) : one.name }}</span>
      <span v-if="child && subject" class="step__what">{{ subject }}</span>
      <span class="step__end" :class="{ 'is-asking': one.state === 'waiting_user' }"><span>{{ t(`childStates.${one.state}`) }}</span></span>
    </component>
  </li>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRouter } from 'vue-router'
import {
  iconBulb, iconDiff, iconEdit, iconFile, iconGlobe, iconList, iconPuzzle, iconQuestion, iconSearch, iconTerminal, iconThink, iconUsers, iconWarning, iconWrench,
} from './icons'
import NekoIcon from '@/components/common/NekoIcon.vue'
import FamiliarBadge from './FamiliarBadge.vue'
import FoldBox from './FoldBox.vue'
import StepDetail from './StepDetail.vue'
import { useDetail } from '../detail'
import { clockWords, spanWords } from '../format'
import type { StepEntry } from '../journal/turns'
import type { StartedFamiliar, ToolKind } from '../journal/types'
import { useNow } from '../useNow'
import { useChosen } from '../useChosen'
import { useWords } from '../words'

/** One step of a process: what was done, to what, and what came of it at the end of the line. Pressed, it shows more. */
const props = defineProps<{ entry: StepEntry }>()
const { t, n, has } = useWords()
const { t: tt, te } = useI18n()
const router = useRouter()
const now = useNow()
const detail = useDetail()

const ICONS: Record<ToolKind, typeof iconFile> = {
  read: iconFile, search: iconSearch, edit: iconEdit, write: iconDiff, shell: iconTerminal, web: iconGlobe, plugin: iconPuzzle,
  agent: iconUsers, ask: iconQuestion, todo: iconList, other: iconWrench,
}
const icon = computed(() => {
  const entry = props.entry
  if (entry.type === 'tool') return ICONS[entry.tool_kind] ?? iconWrench
  if (entry.type === 'thinking') return iconThink
  if (entry.type === 'plan') return iconList
  if (entry.type === 'ask') return iconQuestion
  return entry.type === 'notice' ? iconWarning : iconBulb
})
/** The familiars it sent out: of a team all of them. */
const sent = computed(() => (props.entry.type !== 'tool' ? [] : props.entry.children?.length ? props.entry.children : props.entry.child ? [props.entry.child] : []))
/** The one, where it is one: then it is what the line is about. Of several there is a line for each below that of the step. */
const child = computed(() => (sent.value.length === 1 ? sent.value[0]! : null))
function poseOf({ state: at }: StartedFamiliar) {
  if (at === 'waiting_user') return 'waiting'
  if (at === 'working' || at === 'compacting') return 'working'
  if (at === 'done') return 'success'
  if (at === 'failed') return 'unlanded'
  return at === 'asleep' ? 'sleeping' : 'idle'
}
/** `running`, `ok`, `failed`, `denied`, `interrupted`; or how a question stands. */
const state = computed(() => {
  const entry = props.entry
  if (entry.type === 'tool') return entry.state
  if (entry.type === 'thinking') return entry.ended_at === null ? 'running' : 'ok'
  if (entry.type === 'ask') return entry.state === 'open' ? 'waiting' : 'ok'
  return entry.type === 'notice' ? 'failed' : 'ok'
})
const tone = computed(() => (state.value === 'failed' || state.value === 'denied' ? 'bad' : state.value === 'running' ? 'run' : state.value === 'waiting' ? 'wait' : 'plain'))
const verb = computed(() => {
  const entry = props.entry
  if (entry.type === 'thinking') return t(entry.ended_at === null ? 'step.thinking' : 'step.thought')
  if (entry.type === 'plan') return t('step.planned')
  if (entry.type === 'report') return t('step.reported')
  if (entry.type === 'ask') return t(entry.state === 'open' ? 'step.waitsForYou' : 'step.asked')
  if (entry.type === 'notice') return entry.code.startsWith('outside_') ? t(`outside.notice.${entry.code.slice('outside_'.length)}`) : has(`notice.${entry.code}`) ? t(`notice.${entry.code}`, entry.params) : t('notice.other')
  if (entry.state === 'denied') return t('step.denied')
  // A command that failed was run all the same; of a file that could not be changed it is not to be said that it was.
  if (entry.state === 'failed' && has(`step.didNot.${entry.tool_kind}`)) return t(`step.didNot.${entry.tool_kind}`)
  return t(`step.${entry.state === 'running' ? 'doing' : 'did'}.${entry.tool_kind}`)
})
const subject = computed(() => {
  const entry = props.entry
  if (entry.type === 'tool') return child.value ? entry.subject : entry.detail && entry.tool_kind === 'plugin' ? `${entry.detail} · ${entry.subject}` : entry.subject
  // Where it is about nothing but one of our own tools, the host has only its name to say.
  if (entry.type === 'ask') return te(`power.ask.tools.${entry.summary}`) ? tt(`power.ask.tools.${entry.summary}`) : entry.summary
  return entry.type === 'report' ? entry.text : ''
})
/** Paths and commands stand in the letters they are typed in. */
const code = computed(() => (props.entry.type === 'tool' || props.entry.type === 'ask') && !child.value && ['read', 'edit', 'write', 'shell', 'search'].includes(props.entry.tool_kind ?? ''))
const changed = computed(() => {
  const entry = props.entry
  if (entry.type !== 'tool' || !entry.files?.length || entry.state !== 'ok') return null
  const added = entry.files.reduce((sum, file) => sum + (file.added ?? 0), 0)
  const deleted = entry.files.reduce((sum, file) => sum + (file.deleted ?? 0), 0)
  return added || deleted ? { added, deleted } : null
})
const ends = computed(() => {
  const entry = props.entry
  const words: string[] = []
  if (entry.type === 'ask') {
    if (entry.state === 'open') words.push(t('step.yourWord'))
    else if (entry.state === 'withdrawn') words.push(t('step.withdrawn'))
    else words.push(entry.choice && has(`ask.choices.${entry.choice}`) ? t(`ask.choices.${entry.choice}`) : entry.answer ?? '')
    if (entry.unsaid) words.push(t('turn.unsaid'))
    return words.filter(Boolean)
  }
  if (entry.type !== 'tool' && entry.type !== 'thinking') return words
  if (entry.type === 'tool') {
    if (sent.value.length) return [n('board.overview.count', sent.value.length)]
    if (entry.state === 'interrupted') words.push(t('step.interrupted'))
    if (entry.tool_kind === 'read' && entry.count) words.push(n('step.lines', entry.count))
    if (entry.tool_kind === 'search' && typeof entry.count === 'number') words.push(n('step.found', entry.count))
    if (entry.tool_kind === 'shell' && typeof entry.exit_code === 'number') words.push(t('step.exitCode', { code: entry.exit_code }))
  }
  if (entry.ended_at === null) {
    if (state.value === 'running') words.push(clockWords(now.value - entry.at))
    // Of what always takes a moment, and of what was not done, how long it took says nothing.
  } else if (entry.type === 'thinking' || (entry.state !== 'denied' && !['read', 'search', 'edit', 'write', 'todo'].includes(entry.tool_kind) && entry.ended_at - entry.at >= 1)) words.push(spanWords(entry.ended_at - entry.at, { t, n }))
  return words
})

const opens = computed(() => {
  const entry = props.entry
  if (detail.value === 'brief') return false
  if (entry.type === 'thinking') return Boolean(entry.text.trim())
  if (entry.type === 'tool') return Boolean(entry.args.trim() || entry.result.trim() || entry.files?.some((file) => file.patch) || entry.links?.length)
  if (entry.type === 'notice') return Boolean(entry.detail)
  return entry.type === 'ask' ? Boolean(entry.answer) : entry.type === 'plan'
})
// What went wrong is shown without being asked for; the user's own hand counts from then on.
const chosen = useChosen(() => props.entry.id)
const open = computed(() => opens.value && (chosen.value ?? (props.entry.type === 'thinking' ? detail.value === 'full' : props.entry.type === 'tool' && props.entry.state === 'failed')))
const press = () => { chosen.value = !open.value }
</script>

<style scoped>
.step { list-style: none; }
.step__line {
  display: flex; align-items: center; gap: 10px; width: 100%; min-height: 30px; padding: 0 0 0 4px; border: 0; border-radius: var(--nk-r-row); background: none;
  text-align: start; color: var(--nk-ink-2); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track);
}
button.step__line { cursor: pointer; transition: background var(--nk-t-fast) var(--nk-ease); }
button.step__line:hover { background: var(--nk-primary-soft); }
.step__icon { width: 15px; height: 15px; color: var(--nk-ink-3); }
.step__verb { flex: none; color: var(--nk-ink); }
.step__what { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink); }
.step__what.is-code { font: 400 12.5px/1.4 var(--nk-font-mono); letter-spacing: 0; }
.step__cat { margin: 2px -3px 2px -10px; }
/* The one thing it does right now, or waits for: one line of all these. (Whom it sent out is at work beside it.) */
.step--run:not([data-kind="agent"]) > .step__line { background: var(--nk-primary-soft); }
.step--wait > .step__line { background: var(--nk-warn-soft); }
:is(.step--run:not([data-kind="agent"]), .step--wait) > .step__line > .step__what { font-weight: 500; }
:is(.step--run:not([data-kind="agent"]), .step--wait) > .step__line > .step__end { padding-inline-end: 8px; font-size: var(--nk-fs-sm); }
/* The mark of its kind hangs below the head: the line is as high as both. */
.step__line:has(> .step__cat > .nk-ktag) { min-height: 40px; }
/* One of several, under the step that sent them: its head stands where the words above it begin. */
.step__line--one { padding-inline-start: 39px; }
.step__end { display: inline-flex; flex: none; align-items: center; gap: 10px; margin-inline-start: auto; padding-inline: 6px 0; font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; font-variant-numeric: tabular-nums; color: var(--nk-ink-3); }
/* An answer may be as long as what was asked: neither pushes the other out, and all of it is there once the line is opened. A short one is whole, however long that was. */
.step[data-step="ask"] > .step__line > .step__end { max-width: 50%; }
.step[data-step="ask"] > .step__line > .step__end > span { flex: none; white-space: nowrap; }
.step[data-step="ask"] > .step__line > .step__end > span:first-child { flex: 0 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; }
.plus { color: var(--nk-ok); }
.minus { color: var(--nk-danger); }
.pm { display: inline-flex; gap: 5px; }
.step--run .step__verb { color: var(--nk-primary-ink); }
.step--run:not([data-kind="agent"]) > .step__line > .step__end { color: var(--nk-primary-ink); }
.step--wait :is(.step__verb, .step__end), .step__end.is-asking { color: var(--nk-warn); }
.step--bad :is(.step__verb, .step__icon) { color: var(--nk-danger); }
.step__more { padding: 4px 0 8px 29px; }
</style>
