<template>
  <section class="turn" :data-turn="view.id" :data-end="view.end ?? 'open'">
    <template v-if="between">
      <template v-for="entry in hold.entries.value" :key="entry.id">
        <LineNote v-if="(entry.type === 'notice' || entry.type === 'compacted') && !isQueued(entry)" :entry="entry" />
        <!-- It waits for its turn, and goes into that as it begins. (What its familiar may have by now is told once more, and is not to be had back. Its session may be at another one meanwhile.) -->
        <ol v-else-if="entry.type === 'brief' && entry.asked" class="turn__asked"><StepRow :entry="answered(entry)" /></ol>
        <BriefBubble v-else-if="entry.type === 'brief'" :data-entry="entry.id" :from="fromWords(entry)" :time="momentWords(entry.at, now, locale)" :text="entry.text">
          <WaitLine v-if="queued" :word="t('notice.queued')" :back="entry.from === 'user' && (entry.given === true || entry.unheard === true)" :busy="taking" data-testid="brief-queued" @back="emit('back', entry)" />
          <WaitLine v-else-if="isUnheard(entry)" :word="t('turn.unheard')" back :busy="taking" data-testid="brief-unheard" @back="emit('back', entry)" />
          <WaitLine v-else-if="entry.unsaid" v-bind="unsaidOf(entry)" data-testid="brief-unsaid" @back="emit('again-said', [entry.text])" />
        </BriefBubble>
      </template>
    </template>
    <template v-else>
      <template v-for="brief in view.briefs" :key="brief.id">
        <ol v-if="brief.asked" class="turn__asked"><StepRow :entry="answered(brief)" /></ol>
        <BriefBubble v-else :data-entry="brief.id" :from="fromWords(brief)" :time="momentWords(brief.at, now, locale)" :text="brief.text" :fresh="fresh">
          <WaitLine v-if="isUnheard(brief)" :word="t('turn.unheard')" back :busy="taking" data-testid="brief-unheard" @back="emit('back', brief)" />
          <WaitLine v-else-if="brief.unsaid" v-bind="unsaidOf(brief)" data-testid="brief-unsaid" @back="emit('again-said', [brief.text])" />
        </BriefBubble>
      </template>
      <SpeakerLine class="turn__who" :row="row" :at="view.at" :live="view.end === null && lastWho < 0" />
      <div class="turn__body">
        <template v-if="view.loaded">
          <template v-for="(piece, index) in view.pieces" :key="piece.id">
              <ProcessGroup v-if="piece.kind === 'process'" :block="piece" :end="view.end" :waiting="waiting && index === lastProcess" />
              <ReplyBlock v-else-if="piece.kind === 'reply'" :data-entry="[piece.id, ...(piece.also ?? [])].join(' ')" :text="piece.text" :draft="piece.draft" />
              <BriefBubble v-else-if="piece.kind === 'brief'" class="turn__aside" :data-entry="piece.id" :from="fromWords(piece.entry)" :time="momentWords(piece.entry.at, now, locale)" :text="piece.entry.text">
                <WaitLine v-if="isUnheard(piece.entry)" :word="t('turn.unheard')" back :busy="taking" data-testid="brief-unheard" @back="emit('back', piece.entry)" />
                <WaitLine v-else-if="piece.entry.unsaid" v-bind="unsaidOf(piece.entry)" data-testid="brief-unsaid" @back="emit('again-said', [piece.entry.text])" />
              </BriefBubble>
              <SpeakerLine v-else-if="piece.kind === 'who'" class="turn__again" :row="row" :at="piece.at" :live="view.end === null && index === lastWho" />
              <LineNote v-else :entry="piece.entry" :under="view.pieces[index - 1]?.kind === 'process'" />
            </template>
          <StillLine v-if="still" class="turn__still" :still="still" />
          <p v-else-if="writing" class="turn__writing"><i class="nk-star" /><span>{{ t('turn.writing') }}</span></p>
          <p v-else-if="view.retrying" class="turn__writing turn__retrying" role="status" data-testid="turn-retrying"><i class="nk-star" /><span>{{ t('turn.retrying', { kind: kindOf(row.runtime).full ?? t('kind.house') }) }}</span></p>
          <!-- What came of it: once it is over, or stopped at something. While it goes on the steps say it. -->
          <TurnTail v-if="view.end !== null" :view="view" :row="row" :latest="latest" @again-said="emit('again-said', $event)" />
        </template>
        <template v-else>
          <ProcessGroup v-if="view.outline?.steps" :block="null" :counted="countedOfOutline(view.outline)" :end="view.end" />
          <div v-if="view.outline?.has_reply" class="turn__wait" aria-hidden="true"><i /><i /></div>
        </template>
        <!-- Also under what was read before: that may be out of date. -->
        <p v-if="failed" class="turn__failed"><span>{{ t('turn.unreadable') }}</span><button type="button" class="textlink" @click="emit('again')">{{ t('turn.readAgain') }}</button></p>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import BriefBubble from './BriefBubble.vue'
import LineNote from './LineNote.vue'
import ProcessGroup from './ProcessGroup.vue'
import ReplyBlock from './ReplyBlock.vue'
import SpeakerLine from './SpeakerLine.vue'
import StepRow from './StepRow.vue'
import StillLine from './StillLine.vue'
import TurnTail from './TurnTail.vue'
import WaitLine from './WaitLine.vue'
import { momentWords } from '../format'
import { isBetween, isQueued } from '../journal/journal'
import type { TurnHold } from '../journal/journal'
import { stillOf } from '../journal/still'
import { countedOfOutline } from '../journal/turns'
import type { AskEntry, BriefEntry, SessionRow } from '../journal/types'
import { kindOf } from '../kinds'
import { useAgencyStore } from '../store'
import { useNow } from '../useNow'
import { useWords } from '../words'

/**
 * One turn: what it was told, the process, what it said, and what came of it. Or what stands between two.
 * `queued`: what is said here waits for its turn. `taking`: it is being taken back. `since`: it is at work, from then on, and listened to.
 */
const props = defineProps<{ hold: TurnHold; row: SessionRow; latest: boolean; fresh: boolean; queued?: boolean; taking?: boolean; since?: number | null }>()
const emit = defineEmits<{ again: []; back: [entry: BriefEntry]; 'again-said': [texts: string[]] }>()
const { t } = useWords()
const { locale } = useI18n()
const now = useNow()
const view = computed(() => props.hold.view.value)
const failed = computed(() => props.hold.failed.value && !props.hold.loaded.value)
/** Between turns there is no process an error could be a step of: whatever is told there is a line. */
const between = computed(() => isBetween(props.hold.id))
const waiting = computed(() => view.value.end === null && props.row.state === 'waiting_user')
/** Of several lines with its name in one turn, the last is where it is now. */
const lastWho = computed(() => view.value.pieces.map((piece) => piece.kind).lastIndexOf('who'))
const lastProcess = computed(() => view.value.pieces.map((piece) => piece.kind).lastIndexOf('process'))
const writing = computed(() => {
  const last = view.value.pieces[view.value.pieces.length - 1]
  return view.value.end === null && last?.kind === 'reply' && last.draft
})
/** That it tries again says more. */
const still = computed(() => (props.latest && typeof props.since === 'number' && view.value.end === null && !view.value.retrying
  ? stillOf(props.hold.entries.value, { since: props.since, heard: props.hold.lastWord.value, now: now.value }) : null))
/** It is at work on what this was said to, and does not have it yet. (Of one that is over or stuck, nobody is about to hear it.) */
const AT_IT = new Set(['queued', 'working', 'waiting_user', 'resting'])
const isUnheard = (brief: BriefEntry) => brief.unheard === true && props.row.commission?.id === brief.commission && AT_IT.has(props.row.commission.status)
const store = useAgencyStore()
/**
 * It was said to something that ended without its familiar having it. Where that got done, nobody will tell it any more. Of a turn that
 * did not get done, the card at its end says how many there were and has the way back for all of them.
 */
function unsaidOf(brief: BriefEntry) {
  const { commission } = props.row
  const done = between.value ? commission?.id === brief.commission && commission.status === 'done' : view.value.end === 'done' || view.value.end === 'closed'
  const back = !props.row.archived && (between.value || done) && !store.isSaidSince(props.hold.id, brief.text)
  return { word: t('turn.unsaid'), tone: done ? 'said' as const : 'warn' as const, back, busy: store.isDrafted(props.row.id, [brief.text]) }
}
/** An answer that was carried along, shown with its question as it was where that was asked. */
const answered = (brief: BriefEntry): AskEntry => ({ ...brief, type: 'ask', question_id: '', kind: 'questions', summary: brief.asked ?? '', state: 'answered', ended_at: brief.at, answer: brief.text })
function fromWords(brief: BriefEntry): string {
  if (brief.from === 'user') return t('turn.you')
  if (brief.from === 'character') return t('turn.her', { name: props.row.lanlan_name ?? '' })
  if (brief.from === 'familiar') return brief.name ? t('turn.familiar', { name: brief.name }) : t('turn.someFamiliar')
  return t(brief.from === 'schedule' ? 'turn.schedule' : 'turn.host')
}
</script>

<style scoped>
.turn { padding-bottom: 26px; }
.turn > :is(.brief, .turn__asked) + :is(.brief, .turn__asked) { margin-top: 12px; }
.turn__asked { margin: 0 0 0 44px; padding: 0; }
.turn__who { margin-top: 14px; }
.turn__body { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 10px; margin: 8px 0 0 44px; }
.turn__aside, .turn__again { margin-left: -44px; }
.turn__writing { display: inline-flex; align-items: center; gap: 8px; margin: 0; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-3); }
.turn__writing .nk-star { width: 10px; height: 10px; color: var(--nk-primary); }
/* Not what it does every day: it stands out from the steps, and is one line still. */
.turn__retrying { color: var(--nk-warn); font: var(--nk-type-hint); letter-spacing: var(--nk-type-hint-track); }
.turn__retrying .nk-star { color: inherit; }
.turn__wait { display: grid; row-gap: 10px; padding: 6px 0; }
.turn__wait i { height: 10px; border-radius: 5px; background: var(--nk-groove); opacity: .5; }
.turn__wait i:last-child { width: 62%; }
.turn__failed { display: flex; gap: 10px; margin: 0; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-3); }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; }
.textlink:hover { text-decoration: underline; text-underline-offset: 3px; }
</style>
