<template>
  <div class="oline" :class="{ 'is-over': row.missing }">
    <!-- What opens it is the line; what else can be done stands at its end, beside it and not in it. -->
    <button type="button" class="oline__open" :data-outside="row.id" :aria-label="aloud" @click="emit('open')">
      <KindTag :kind="row.runtime" class="oline__tag" />
      <span class="oline__title">{{ row.title || t('outside.untitled') }}</span>
      <span v-if="note" class="oline__note">{{ note }}</span>
      <span v-if="account" class="oline__note">{{ account }}</span>
      <span class="oline__time">{{ row.updated_at ? agoWords(row.updated_at, now, words) : '' }}</span>
    </button>
    <ActionMenu class="oline__more" size="sm" :items="items" :label="t('outside.more')" testid="outside-more" @select="emit('act', $event)" />
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { iconBox, iconEdit, iconEye, iconEyeOff, iconTrash } from 'virtual:neko-icons'
import ActionMenu from '@/components/console/ActionMenu.vue'
import KindTag from '../components/KindTag.vue'
import { agoWords } from '../format'
import { kindOf } from '../kinds'
import { useWords } from '../words'
import type { OutsideKind, OutsideRow } from './types'

/** One session of another program: which, what it is called, when it last moved. */
const props = defineProps<{ row: OutsideRow; can: OutsideKind | null; account: string; now: number }>()
const emit = defineEmits<{ open: []; act: [what: string] }>()
const words = useWords()
const { t } = words
const note = computed(() => (props.row.missing ? t('outside.gone') : props.row.only_read ? t('outside.onlyRead') : ''))
const aloud = computed(() => [props.row.title || t('outside.untitled'), kindOf(props.row.runtime).full, props.account, note.value, props.row.updated_at ? agoWords(props.row.updated_at, props.now, words) : ''].filter(Boolean).join(', '))
/** Said of what its own program will not know. */
const here = computed(() => t('outside.act.here'))
const items = computed(() => {
  const { row, can } = props
  const there = !row.only_read && !row.missing
  return [
    { id: 'rename', label: t('outside.act.rename'), icon: iconEdit, note: there && can?.renames ? undefined : here.value },
    ...(there && can?.archives ? [{ id: row.archived ? 'unarchive' : 'archive', label: t(row.archived ? 'outside.act.unarchive' : 'outside.act.archive'), icon: iconBox }] : []),
    { id: row.hidden ? 'show' : 'hide', label: t(row.hidden ? 'outside.act.show' : 'outside.act.hide'), icon: row.hidden ? iconEye : iconEyeOff, note: here.value },
    ...(row.missing || (there && can?.deletes) ? [{ id: 'delete', label: t('outside.act.delete'), icon: iconTrash, danger: true, divided: true }] : []),
  ]
})
</script>

<style scoped>
.oline { position: relative; display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; border-radius: var(--nk-r-ctl); transition: background var(--nk-t-base) var(--nk-ease); }
.oline:is(:hover, :focus-within) { background: color-mix(in srgb, var(--nk-card) 72%, transparent); }
.oline__open { display: flex; align-items: center; gap: 12px; min-width: 0; height: 44px; padding: 0 4px 0 12px; border: 0; border-radius: inherit; background: none; cursor: pointer; text-align: start; color: var(--nk-ink); }
.oline__tag { position: static; flex: none; }
.oline__title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font: var(--nk-type-row); font-weight: 400; letter-spacing: var(--nk-type-row-track); }
.oline__note { flex: none; max-width: 14em; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--nk-ink-3); font: var(--nk-type-note); letter-spacing: var(--nk-type-note-track); }
.oline__time { flex: none; min-width: 4.5em; text-align: end; color: var(--nk-ink-2); font: var(--nk-type-value); font-size: var(--nk-fs-xs); letter-spacing: 0; white-space: nowrap; }
.oline__more { margin-inline: 2px 8px; opacity: 0; transition: opacity var(--nk-t-fast) var(--nk-ease); }
.oline:is(:hover, :focus-within) .oline__more { opacity: 1; }
.is-over .oline__title { color: var(--nk-ink-2); }
@media (hover: none) { .oline__more { opacity: 1; } }
</style>
