<template>
  <div class="note" :class="[`note--${entry.type}`, entry.type === 'notice' && `is-${entry.level}`, under && 'note--under']" :data-notice="entry.type === 'notice' ? entry.code : 'compacted'">
    <button v-if="more" type="button" class="note__line" :aria-expanded="open" @click="open = !open"><span>{{ words }}</span></button>
    <p v-else class="note__line"><span>{{ words }}</span></p>
    <FoldBox v-if="more" :open="open"><p class="note__more nk-selectable">{{ more }}</p></FoldBox>
  </div>
</template>

<script setup lang="ts">
import { computed, ref } from 'vue'
import FoldBox from './FoldBox.vue'
import type { CompactedEntry, NoticeEntry } from '../journal/types'
import { useWords } from '../words'

/** A word from the house in the middle of the talk: it was woken, a limit was reached, what came before was summed up. */
/** `under`: it follows the steps, and stands in line with them. */
const props = defineProps<{ entry: NoticeEntry | CompactedEntry; under?: boolean }>()
const { t, has } = useWords()
const open = ref(false)
const words = computed(() => {
  const entry = props.entry
  if (entry.type === 'compacted') return t('notice.compacted')
  if (entry.code === 'child_result' && has(`kinds.came.${entry.params?.status}`)) return t(`kinds.came.${entry.params?.status}`, entry.params)
  if (entry.code.startsWith('outside_')) return t(`outside.notice.${entry.code.slice('outside_'.length)}`)
  return has(`notice.${entry.code}`) ? t(`notice.${entry.code}`, entry.params) : entry.detail || t('notice.other')
})
const more = computed(() => (props.entry.type === 'compacted' ? props.entry.summary : props.entry.detail !== words.value ? props.entry.detail ?? '' : ''))
</script>

<style scoped>
.note { text-align: center; }
.note__line { max-width: 100%; margin: 0; padding: 2px 10px; border: 0; border-radius: var(--nk-r-row); background: none; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
button.note__line { cursor: pointer; }
button.note__line:hover { color: var(--nk-hover-ink); }
.is-warn .note__line { color: var(--nk-warn); }
.is-error .note__line { color: var(--nk-danger); }
.note--compacted > .note__line { display: flex; align-items: center; gap: 12px; width: 100%; padding-inline: 0; }
.note--compacted > .note__line::before, .note--compacted > .note__line::after { content: ""; flex: 1; height: 1px; background: var(--nk-line); }
.note__more { margin: 6px auto 0; max-width: 560px; text-align: start; white-space: pre-wrap; color: var(--nk-ink-2); font: var(--nk-type-hint); line-height: 1.7; letter-spacing: var(--nk-type-hint-track); }
/* What came back is read, not glanced at: it stands where the talk does, its words right below. */
[data-notice="child_result"] { margin-inline-start: -10px; text-align: start; }
[data-notice="child_result"].note--under { margin-inline-start: 0; padding-inline-start: 32px; }
[data-notice="child_result"] .note__line { color: var(--nk-ink-2); }
[data-notice="child_result"] .note__more { margin: 2px 0 0; padding-inline-start: 10px; max-width: none; color: var(--nk-ink); }
</style>
