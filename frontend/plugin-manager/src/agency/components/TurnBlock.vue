<template>
  <section class="turn" :data-turn="view.id" :data-end="view.end ?? 'open'">
    <template v-if="between">
      <LineNote v-for="piece in lines" :key="piece.id" :entry="piece.entry" />
    </template>
    <template v-else>
      <BriefBubble v-for="brief in view.briefs" :key="brief.id" :from="fromWords(brief)" :time="momentWords(brief.at, now, locale)" :text="brief.text" :fresh="fresh" />
      <div class="turn__who">
        <FamiliarBadge size="lg" :avatar="row.avatar" :preset="row.preset" :runtime="row.runtime" :pose="view.end === null ? pose : 'idle'" />
        <span class="turn__name">{{ row.name }}</span>
        <span class="turn__time">{{ momentWords(view.at, now, locale) }}</span>
      </div>
      <div class="turn__body">
        <template v-if="view.loaded">
          <template v-for="(piece, index) in view.pieces" :key="piece.id">
              <ProcessGroup v-if="piece.kind === 'process'" :block="piece" :end="view.end" :waiting="waiting && index === lastProcess" />
              <ReplyBlock v-else-if="piece.kind === 'reply'" :text="piece.text" :draft="piece.draft" />
              <BriefBubble v-else-if="piece.kind === 'brief'" class="turn__aside" :from="fromWords(piece.entry)" :time="momentWords(piece.entry.at, now, locale)" :text="piece.entry.text" />
              <LineNote v-else :entry="piece.entry" />
            </template>
          <p v-if="writing" class="turn__writing"><i class="nk-star" /><span>{{ t('turn.writing') }}</span></p>
          <!-- What came of it: once it is over, or stopped at something. While it goes on the steps say it. -->
          <TurnTail v-if="view.end !== null" :view="view" :row="row" :latest="latest" />
        </template>
        <template v-else>
          <ProcessGroup v-if="view.outline?.steps" :block="null" :counted="countedOfOutline(view.outline)" :end="view.end" />
          <div v-if="view.outline?.has_reply" class="turn__wait" aria-hidden="true"><i /><i /></div>
          <p v-if="failed" class="turn__failed"><span>{{ t('turn.unreadable') }}</span><button type="button" class="textlink" @click="emit('again')">{{ t('turn.readAgain') }}</button></p>
        </template>
      </div>
    </template>
  </section>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import BriefBubble from './BriefBubble.vue'
import FamiliarBadge from './FamiliarBadge.vue'
import LineNote from './LineNote.vue'
import ProcessGroup from './ProcessGroup.vue'
import ReplyBlock from './ReplyBlock.vue'
import TurnTail from './TurnTail.vue'
import { momentWords } from '../format'
import { isBetween } from '../journal/journal'
import type { TurnHold } from '../journal/journal'
import { countedOfOutline } from '../journal/turns'
import type { LineBlock } from '../journal/turns'
import type { BriefEntry, SessionRow } from '../journal/types'
import { poseOf } from '../sessions/status'
import { useNow } from '../useNow'
import { useWords } from '../words'

/** One turn: what it was told, the process, what it said, and what came of it. */
const props = defineProps<{ hold: TurnHold; row: SessionRow; latest: boolean; fresh: boolean }>()
const emit = defineEmits<{ again: [] }>()
const { t } = useWords()
const { locale } = useI18n()
const now = useNow()
const view = computed(() => props.hold.view.value)
const failed = computed(() => props.hold.failed.value)
const between = computed(() => isBetween(props.hold.id))
const lines = computed(() => view.value.pieces.filter((piece): piece is LineBlock => piece.kind === 'line'))
const pose = computed(() => poseOf(props.row))
const waiting = computed(() => view.value.end === null && props.row.state === 'waiting_user')
const lastProcess = computed(() => view.value.pieces.map((piece) => piece.kind).lastIndexOf('process'))
const writing = computed(() => {
  const last = view.value.pieces[view.value.pieces.length - 1]
  return view.value.end === null && last?.kind === 'reply' && last.draft
})
function fromWords(brief: BriefEntry): string {
  if (brief.from === 'user') return t('turn.you')
  if (brief.from === 'lanlan') return t('turn.her', { name: props.row.lanlan_name ?? '' })
  if (brief.from === 'familiar') return brief.name ? t('turn.familiar', { name: brief.name }) : t('turn.someFamiliar')
  return t(brief.from === 'schedule' ? 'turn.schedule' : 'turn.host')
}
</script>

<style scoped>
.turn { padding-bottom: 26px; }
.turn > .brief + .brief { margin-top: 12px; }
.turn__who { display: flex; align-items: center; gap: 10px; margin-top: 14px; }
.turn__name { font: var(--nk-type-row); font-size: var(--nk-fs-sm); letter-spacing: var(--nk-type-row-track); color: var(--nk-ink); }
.turn__time { font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; color: var(--nk-ink-3); }
.turn__body { display: grid; grid-template-columns: minmax(0, 1fr); row-gap: 10px; margin: 8px 0 0 44px; }
.turn__aside { margin-left: -44px; }
.turn__writing { display: inline-flex; align-items: center; gap: 8px; margin: 0; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-3); }
.turn__writing .nk-star { width: 10px; height: 10px; color: var(--nk-primary); }
.turn__wait { display: grid; row-gap: 10px; padding: 6px 0; }
.turn__wait i { height: 10px; border-radius: 5px; background: var(--nk-groove); opacity: .5; }
.turn__wait i:last-child { width: 62%; }
.turn__failed { display: flex; gap: 10px; margin: 0; font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); color: var(--nk-ink-3); }
.textlink { padding: 0; border: 0; background: none; cursor: pointer; color: var(--nk-primary-ink); font: inherit; letter-spacing: inherit; }
.textlink:hover { text-decoration: underline; text-underline-offset: 3px; }
</style>
